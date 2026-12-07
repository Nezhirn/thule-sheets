/**
 * Realtime collaboration over a websocket for one workbook.
 *
 * Local content mutations are sent as operations; the server orders them, assigns a
 * revision and broadcasts them to the other clients, which apply them immediately.
 * Persistence is decoupled: the page compacts the journal into a snapshot on a debounce
 * (see WorkbookPage), so editing never waits for a database write.
 */
import { CommandType } from '@univerjs/core';

import { contiguousLastRev, isOwnOperation, isStructuralMutation } from './liveRevision';
import { type LiveMeta, RowIndex, type SavedRowIds } from './liveRows';
import type { FUniver } from './univer';

export type LiveState = 'connecting' | 'on' | 'reconnecting' | 'off' | 'error';

export interface LiveStatus {
  state: LiveState;
  users: string[];
  message?: string;
}

export interface LiveOptions {
  workbookId: string;
  api: FUniver;
  /** Journal revision the loaded snapshot includes. */
  since: number;
  /** Revision of the saved snapshot the document is based on. */
  baseRev: number;
  onStatus: (status: LiveStatus) => void;
  /** Remote operations changed the document. */
  onRemoteChange: () => void;
  /** The server has a newer snapshot than this client; it must be reloaded. */
  onReload?: () => void;
  /** Another client compacted the journal; adopt its snapshot revision. */
  onServerRev?: (rev: number) => void;
  onNotice?: (message: string, kind?: 'error' | 'success') => void;
  /** Row ids persisted in the snapshot; new ids are generated for old snapshots. */
  rowIds?: SavedRowIds | null;
}

interface Operation {
  id: string;
  params: Record<string, unknown>;
  /** Author tab; journal rows written before this field was added do not have it. */
  client_id?: string;
}

const SEND_DELAY = 60;
const MAX_PENDING = 500;

/** Content mutations only: editor keystrokes and derived formula results are skipped. */
function changesContent(id: string): boolean {
  if (!id.includes('.mutation.')) return false;
  if (id.startsWith('doc.')) return false;
  if (id.startsWith('formula.mutation.') && !id.includes('defined-name')) return false;
  return !id.includes('mark-dirty');
}

export class LiveSession {
  private socket: WebSocket | null = null;
  private pending: Operation[] = [];
  private timer: number | undefined;
  private retry = 0;
  private retryTimer: number | undefined;
  private receiveChain: Promise<void> = Promise.resolve();
  private closed = false;
  private reloadPending = false;
  private disposers: Array<() => void> = [];
  private readonly clientId = crypto.randomUUID();
  private readonly rowIndex: RowIndex;
  private baseRev: number;
  lastRev: number;

  constructor(private readonly options: LiveOptions) {
    this.rowIndex = new RowIndex(this.options.api.getActiveWorkbook(), options.rowIds);
    this.lastRev = options.since;
    this.baseRev = options.baseRev;
    this.listen();
    this.connect();
  }

  get id(): string {
    return this.clientId;
  }

  get rowIds(): SavedRowIds {
    return this.rowIndex.toJSON();
  }

  private listen(): void {
    const { api } = this.options;
    const subscription = api.addEvent(api.Event.CommandExecuted, (event) => {
      if (event.type !== CommandType.MUTATION) return;
      if (!changesContent(event.id)) return;
      // Structural rows are queued by the BeforeCommandExecute guard; they are not
      // executed locally and must not be queued a second time here.
      if (isStructuralMutation(event.id)) return;
      const options = (event.options ?? {}) as { onlyLocal?: boolean; fromCollab?: boolean; fromChangeset?: boolean };
      if (options.onlyLocal || options.fromCollab || options.fromChangeset) return;
      const unitId = (event.params as { unitId?: string } | undefined)?.unitId;
      if (unitId && unitId !== api.getActiveWorkbook()?.getId()) return;
      const params = this.rowIndex.annotateCell(
        (event.params ?? {}) as Record<string, unknown>,
      );
      this.enqueue({ id: event.id, params });
    });
    this.disposers.push(() => subscription.dispose());
    // Structural edits are applied only when the server echoes them, so every tab sees
    // the same order. Cell edits keep their optimistic application but carry stable row
    // ids instead of positional indexes.
    const structuralGuard = api.addEvent(api.Event.BeforeCommandExecute, (event) => {
      if (!isStructuralMutation(event.id)) return;
      const options = (event.options ?? {}) as { fromCollab?: boolean };
      if (options.fromCollab) return;
      event.cancel = true;
      const params = (event.params ?? {}) as Record<string, unknown>;
      const prepared = event.id.endsWith('.insert-row')
        ? this.rowIndex.annotateInsert(params)
        : event.id.endsWith('.remove-rows')
          ? this.rowIndex.annotateRemove(params)
          : null;
      if (!prepared) {
        this.options.onNotice?.(
          'В live-режиме можно вставлять и удалять только строки; столбцы и листы меняйте до включения live',
          'error',
        );
        return;
      }
      this.enqueue({ id: event.id, params: prepared });
    });
    this.disposers.push(() => structuralGuard.dispose());
  }

  private enqueue(op: Operation): void {
    this.pending.push(op);
    if (this.pending.length > MAX_PENDING) this.pending.splice(0, this.pending.length - MAX_PENDING);
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.flush(), SEND_DELAY);
  }

  private flush(): void {
    window.clearTimeout(this.timer);
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN || !this.pending.length) return;
    const ops = this.pending.splice(0, this.pending.length);
    try {
      this.socket.send(JSON.stringify({ type: 'ops', ops }));
    } catch {
      this.pending.unshift(...ops);
    }
  }

  private connect(): void {
    if (this.closed) return;
    const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
    const url = `${protocol}://${location.host}/api/workbooks/${encodeURIComponent(this.options.workbookId)}/live` +
      `?since=${this.lastRev}&base_rev=${this.baseRev}&client=${this.clientId}`;
    this.options.onStatus({ state: this.socket ? 'reconnecting' : 'connecting', users: [] });
    let socket: WebSocket;
    try {
      socket = new WebSocket(url);
    } catch {
      this.options.onStatus({ state: 'error', users: [], message: 'Не удалось открыть live-соединение' });
      return;
    }
    this.socket = socket;
    socket.onopen = () => {
      this.retry = 0;
      this.options.onStatus({ state: 'on', users: [] });
      this.flush();
    };
    socket.onmessage = (event) => {
      // Structural commands are async; process server messages strictly in order.
      this.receiveChain = this.receiveChain
        .then(() => this.receive(event.data as string))
        .catch(() => undefined);
    };
    socket.onclose = (event) => {
      if (this.closed) return;
      if (event.code === 4401 || event.code === 4403 || event.code === 4404 || event.code === 4409) {
        this.options.onStatus({
          state: 'off',
          users: [],
          message: event.reason || 'Live-режим недоступен',
        });
        return;
      }
      this.scheduleReconnect();
    };
    socket.onerror = () => {
      // onclose follows and schedules the retry.
    };
  }

  private scheduleReconnect(): void {
    if (this.closed || this.retry >= 6) {
      this.options.onStatus({ state: 'error', users: [], message: 'Соединение потеряно' });
      return;
    }
    this.options.onStatus({ state: 'reconnecting', users: [] });
    const delay = Math.min(5000, 400 * 2 ** this.retry);
    this.retry += 1;
    window.clearTimeout(this.retryTimer);
    this.retryTimer = window.setTimeout(() => this.connect(), delay);
  }

  private async receive(raw: string): Promise<void> {
    let message: Record<string, unknown>;
    try {
      message = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      return;
    }
    switch (message.type) {
      case 'state': {
        const users = Array.isArray(message.users) ? (message.users as string[]) : [];
        if (message.reload) {
          // Operations this client missed were compacted into a newer snapshot; applying
          // the journal alone would leave it behind and later overwrite that snapshot.
          this.requestReload('Перечитываю книгу', users);
          return;
        }
        this.options.onStatus({ state: 'on', users });
        await this.applyOps(
          message.ops as Array<{ rev: number; op: Operation }> | undefined,
          undefined,
          users,
        );
        break;
      }
      case 'ops': {
        await this.applyOps(
          message.ops as Array<{ rev: number; op: Operation }> | undefined,
          typeof message.client_id === 'string' ? message.client_id : undefined,
        );
        break;
      }
      case 'presence': {
        const users = Array.isArray(message.users) ? (message.users as string[]) : [];
        this.options.onStatus({ state: 'on', users });
        break;
      }
      case 'compacted': {
        const rev = Number(message.rev ?? 0);
        const opRev = Number(message.op_rev ?? 0);
        if (opRev > this.lastRev) {
          // The snapshot contains operations this tab never applied: adopting its numbers
          // would let a stale document pass the server checks later.
          this.requestReload('Пропущены правки — перечитываю книгу', []);
          return;
        }
        if (rev > 0) {
          this.baseRev = rev;
          this.options.onServerRev?.(rev);
        }
        break;
      }
      case 'access-revoked':
        this.closed = true;
        this.options.onStatus({
          state: 'off',
          users: [],
          message: 'Доступ к книге отозван',
        });
        try {
          this.socket?.close(1000, 'access revoked');
        } catch {
          // already closed
        }
        break;
      case 'live-off':
        this.closed = true;
        this.options.onStatus({ state: 'off', users: [], message: 'Live-режим выключен' });
        try {
          this.socket?.close(1000, 'live mode disabled');
        } catch {
          // already closed
        }
        break;
      case 'error':
        this.options.onNotice?.(String(message.message ?? 'Ошибка live-режима'), 'error');
        break;
      default:
        break;
    }
  }

  private async applyOps(
    ops: Array<{ rev: number; op: Operation }> | undefined,
    fallbackClientId: string | undefined,
    users: string[] = [],
  ): Promise<void> {
    if (!ops?.length) return;
    const items = ops.filter(
      (item): item is { rev: number; op: Operation } =>
        Boolean(item) && Boolean(item.op) && typeof item.rev === 'number',
    );
    if (!items.length) return;
    const next = contiguousLastRev(this.lastRev, items.map((item) => item.rev));
    if (next === null) {
      // A revision is missing: applying what we have would leave a hole that a later
      // snapshot could silently overwrite.
      this.requestReload('Пропущены правки — перечитываю книгу', users);
      return;
    }
    const { api } = this.options;
    let applied = false;
    for (const item of items.sort((a, b) => a.rev - b.rev)) {
      if (item.rev <= this.lastRev) continue;
      const params = item.op.params;
      const meta = params.__live as LiveMeta | undefined;
      const own = isOwnOperation(item.op.client_id, fallbackClientId, this.clientId);
      // Old structural operations were applied locally before server order existed;
      // skip their echo. New ones are deferred and always applied here.
      if (own && isStructuralMutation(item.op.id) && !meta) {
        this.lastRev = item.rev;
        continue;
      }
      let clean = params;
      if (meta?.kind === 'cell') {
        const rewritten = this.rowIndex.rewriteCell(params);
        if (rewritten.skipped) {
          // Every target row was removed earlier in the server order.
          this.lastRev = item.rev;
          continue;
        }
        clean = rewritten.params;
      } else if (meta) {
        const { __live: _meta, ...rest } = params;
        clean = rest;
      }
      if (meta?.kind === 'insert' && meta.ids?.length) {
        const original = params.range;
        const start = this.rowIndex.insertStart(params, meta);
        const range =
          original && typeof original === 'object'
            ? {
                ...(original as Record<string, unknown>),
                startRow: start,
                endRow: start + meta.ids.length - 1,
              }
            : { startRow: start, endRow: start + meta.ids.length - 1 };
        const insertParams = { ...clean, range };
        try {
          const ok = await api.executeCommand(item.op.id, insertParams, {
            fromCollab: true,
          });
          if (ok === false) throw new Error('операция не применена');
          this.rowIndex.applyInsert(insertParams, meta);
          applied = true;
        } catch (error) {
          this.options.onNotice?.(
            `Не удалось применить вставку: ${(error as Error).message}`,
            'error',
          );
          this.requestReload('Не удалось применить правку — перечитываю книгу', users);
          return;
        }
        this.lastRev = item.rev;
        continue;
      }
      if (meta?.kind === 'remove' && meta.ids) {
        const ranges = this.rowIndex.removeRanges(params, meta);
        if (!ranges.length) {
          // The rows were already removed earlier in the server order.
          this.lastRev = item.rev;
          continue;
        }
        try {
          for (const plan of ranges) {
            const removeParams = { ...clean, range: plan.range };
            const ok = await api.executeCommand(item.op.id, removeParams, {
              fromCollab: true,
            });
            if (ok === false) throw new Error('операция не применена');
            this.rowIndex.applyRemoveRange(
              plan.unitId,
              plan.sheetId,
              plan.range.startRow,
              plan.range.endRow,
            );
            applied = true;
          }
        } catch (error) {
          this.options.onNotice?.(
            `Не удалось применить удаление: ${(error as Error).message}`,
            'error',
          );
          this.requestReload('Не удалось применить правку — перечитываю книгу', users);
          return;
        }
        this.lastRev = item.rev;
        continue;
      }
      try {
        const ok = await api.executeCommand(item.op.id, clean, { fromCollab: true });
        if (ok === false) throw new Error('операция не применена');
        if (meta?.kind === 'insert') this.rowIndex.applyInsert(clean, meta);
        applied = true;
      } catch (error) {
        this.options.onNotice?.(
          `Не удалось применить правку: ${(error as Error).message}`,
          'error',
        );
        this.requestReload('Не удалось применить правку — перечитываю книгу', users);
        return;
      }
      this.lastRev = item.rev;
    }
    if (applied) this.options.onRemoteChange();
  }

  private requestReload(message: string, users: string[]): void {
    if (this.reloadPending || this.closed) return;
    this.reloadPending = true;
    this.closed = true;
    try {
      this.socket?.close(1000, 'reload');
    } catch {
      // already closed
    }
    this.options.onStatus({ state: 'reconnecting', users, message });
    this.options.onReload?.();
  }

  close(): void {
    this.closed = true;
    window.clearTimeout(this.timer);
    window.clearTimeout(this.retryTimer);
    this.flush();
    this.disposers.forEach((dispose) => dispose());
    this.disposers = [];
    try {
      this.socket?.close(1000, 'leaving');
    } catch {
      // already closed
    }
    this.socket = null;
  }
}