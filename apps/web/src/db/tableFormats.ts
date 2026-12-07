import type { IStyleData } from '@univerjs/core';

import { api, type DbCellFormat } from '../api/client';

export type CellStyles = Record<string, IStyleData>;

type TableAddress = { connectionId: string; schema: string; table: string };
type PendingCell = { key: string; column: string; style: IStyleData | null };
const BATCH_SIZE = 500;

/** Cache the formats for the loaded rows and save changed cells to the service database. */
export class TableFormats {
  private readonly rows = new Map<string, CellStyles>();
  private readonly hashes = new Map<string, Promise<string>>();
  private readonly pending = new Map<string, PendingCell>();
  private writing?: Promise<boolean>;
  private importing?: Promise<void>;
  private timer?: number;
  private disposed = false;

  constructor(
    private readonly table: TableAddress,
    private readonly legacyKey: string,
    private readonly onChange: () => void,
    private readonly onError: (message: string) => void,
  ) {}

  get dirty(): boolean {
    return this.pending.size > 0;
  }

  get(key: string): CellStyles | undefined {
    return this.rows.get(key);
  }

  async load(keys: string[]): Promise<void> {
    if (!keys.length) return;
    this.importing ??= this.importLegacy().catch(() => {
      this.importing = undefined;
      if (!this.disposed) this.onError('Не удалось перенести оформление из браузера.');
    });
    try {
      await this.importing;
      const hashes = await Promise.all(keys.map((key) => this.hash(key)));
      if (this.disposed) return;
      const previous = keys.map((key) => this.rows.get(key));
      const pending = new Set([...this.pending.values()].map(({ key }) => key));
      const { connectionId, schema, table } = this.table;
      const fetched = await api.tableFormats(connectionId, schema, table, [...new Set(hashes)]);
      const loaded = new Map<string, CellStyles>();
      for (const { row_key, column_name, style } of fetched) {
        if (!style) continue;
        const cells: CellStyles = loaded.get(row_key) ?? Object.create(null);
        cells[column_name] = style;
        loaded.set(row_key, cells);
      }
      keys.forEach((key, index) => {
        // Keep local changes, including a write acknowledged while this read was in flight.
        if (pending.has(key) || this.rows.get(key) !== previous[index]) return;
        const style = loaded.get(hashes[index]);
        if (style) this.rows.set(key, style);
        else this.rows.delete(key);
      });
    } catch {
      if (!this.disposed) this.onError('Не удалось загрузить оформление таблицы.');
    }
  }

  set(key: string, column: string, style: IStyleData | null): void {
    const current = this.rows.get(key) ?? {};
    const previous = Object.hasOwn(current, column) ? current[column] : null;
    if (JSON.stringify(previous) === JSON.stringify(style)) return;
    const updated = style ? { ...current, [column]: style } : { ...current };
    if (!style) delete updated[column];
    // Keep an empty object after a clear so a concurrent read can detect the change.
    this.rows.set(key, updated);
    this.pending.set(JSON.stringify([key, column]), { key, column, style });
    if (this.timer !== undefined) return;
    queueMicrotask(() => { if (!this.disposed) this.onChange(); });
    this.timer = window.setTimeout(() => void this.flush(), 120);
  }

  async flush(): Promise<boolean> {
    window.clearTimeout(this.timer);
    this.timer = undefined;
    if (this.writing) return this.writing;
    if (!this.dirty) return true;
    const { connectionId, schema, table } = this.table;
    this.writing = (async () => {
      while (this.dirty && !this.disposed) {
        const batch = [...this.pending.entries()].slice(0, BATCH_SIZE);
        const cells = await Promise.all(batch.map(async ([, { key, column, style }]) => ({
          row_key: await this.hash(key), column_name: column, style,
        })));
        if (this.disposed) return false;
        await api.saveTableFormats(connectionId, schema, table, cells);
        for (const [id, cell] of batch) {
          if (this.pending.get(id) === cell) this.pending.delete(id);
        }
      }
      return !this.dirty;
    })().catch(() => {
      if (!this.disposed) this.onError('Не удалось сохранить оформление. Нажмите «Сохранить», чтобы повторить.');
      return false;
    }).finally(() => {
      this.writing = undefined;
      if (!this.disposed) this.onChange();
    });
    return this.writing;
  }

  dispose(): void {
    this.disposed = true;
    window.clearTimeout(this.timer);
  }

  private hash(key: string): Promise<string> {
    let digest = this.hashes.get(key);
    if (!digest) {
      // Retain the old key format so existing browser formats can move to the database.
      const bytes = new TextEncoder().encode(`${this.legacyKey}\0${key}`);
      digest = crypto.subtle.digest('SHA-256', bytes).then((value) =>
        Array.from(new Uint8Array(value), (byte) => byte.toString(16).padStart(2, '0')).join(''),
      );
      this.hashes.set(key, digest);
    }
    return digest;
  }

  private async importLegacy(): Promise<void> {
    let raw: string | null;
    let legacy: Array<[string, CellStyles]>;
    try {
      raw = localStorage.getItem(this.legacyKey);
      if (!raw) return;
      legacy = JSON.parse(raw) as Array<[string, CellStyles]>;
      if (!Array.isArray(legacy)) return;
    } catch {
      return;
    }
    const cells: DbCellFormat[] = legacy.flatMap(([row_key, styles]) =>
      Object.entries(styles).map(([column_name, style]) => ({ row_key, column_name, style })),
    );
    const { connectionId, schema, table } = this.table;
    for (let offset = 0; offset < cells.length; offset += BATCH_SIZE) {
      await api.saveTableFormats(connectionId, schema, table, cells.slice(offset, offset + BATCH_SIZE), true);
    }
    try {
      if (localStorage.getItem(this.legacyKey) === raw) localStorage.removeItem(this.legacyKey);
    } catch {
      // An interrupted import is safe to repeat and preserves newer server styles.
    }
  }
}
