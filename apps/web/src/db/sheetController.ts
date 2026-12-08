/**
 * Shows a PostgreSQL table in a Univer sheet and turns cell edits into database changes.
 *
 * - Rows are fetched from the server in blocks as the user scrolls; sorting and filtering
 *   run on the server, so the sheet only ever holds a window of the table.
 * - Edits stay local until `save()`: changed cells, new rows (typed below the last row)
 *   and rows marked for deletion are highlighted and sent in one transaction.
 * - Edits that cannot be saved (primary key, generated columns, formulas, structure
 *   changes such as inserting columns) are rejected before Univer applies them.
 */
import { CommandType, type ICellData, type IColumnData, type IRange, type IStyleData } from '@univerjs/core';
import { UpdateRuleType } from '@univerjs/preset-sheets-data-validation';

import {
  api as http,
  ApiError,
  type DbChangeError,
  type DbChanges,
  type DbColumn,
  type DbTableInfo,
  type RowKey,
  type RowsRequest,
} from '../api/client';
import { displayColor } from '../editor/actions';
import { isInverted } from '../editor/inversion';
import type { FUniver } from '../editor/univer';
import { revealCell, SHEET_SCROLL_OPERATIONS } from '../editor/sheetCapacity';
import { clipboardRows } from './clipboard';
import { TableFormats, type CellStyles } from './tableFormats';

type Text = string | null;

const BLOCK = 500;
// Blank rows kept below the data for typing new rows.
const NEW_ROWS_BUFFER = 100;
const MAX_ROWS = 1_000_000;
const MAX_CHANGES = 5000;
const SHEET_ID = 'db';
const SET_RANGE_VALUES = 'sheet.mutation.set-range-values';
const SET_ROW_COUNT = 'sheet.mutation.set-worksheet-row-count';
const SET_NUMFMT = 'sheet.mutation.set.numfmt';
const REMOVE_NUMFMT = 'sheet.mutation.remove.numfmt';
const UPDATE_VALIDATION_RULE = 'data-validation.mutation.updateRule';
type CellMatrix = Record<number, Record<number, ICellData>>;
type FormatRanges = { ranges?: IRange[]; values?: Record<string, { ranges: IRange[] }> };
// Mutations a user may trigger on a database sheet. Anything else (insert/remove/move rows
// or columns, merges, sheet changes, rules) cannot be saved to the table.
const ALLOWED_MUTATIONS = new Set([
  SET_RANGE_VALUES,
  SET_NUMFMT,
  REMOVE_NUMFMT,
  'sheet.mutation.set-worksheet-col-width',
  'sheet.mutation.set-worksheet-row-height',
  'sheet.mutation.set-worksheet-row-auto-height',
  'sheet.mutation.set-worksheet-row-is-auto-height',
  'sheet.mutation.set-frozen',
]);

export interface Query {
  sort: RowsRequest['sort'];
  filters: RowsRequest['filters'];
}

export interface SheetState {
  loading: boolean;
  total: number;
  totalExact: boolean;
  truncated: boolean;
  edited: number;
  inserted: number;
  deleted: number;
  formatsDirty: boolean;
}

interface Column {
  info: DbColumn;
  numeric: boolean;
  /** Numbers a JS double cannot hold exactly (bigint, wide numeric): kept as text. */
  exact: boolean;
  /** Not editable in existing rows. */
  locked: boolean;
  /**
   * The column's own format, written into every cell: Univer reads number formats only from
   * the cell itself, so a column style alone neither formats values nor stops the editor from
   * turning typed text into numbers. A shared object, so cells reuse one style.
   */
  base: IStyleData;
}

export interface ControllerOptions {
  userId: string;
  connectionId: string;
  schema: string;
  table: string;
  meta: DbTableInfo;
  onState: (state: SheetState) => void;
  onNotice: (message: string, kind?: 'error' | 'success') => void;
}

function display(value: unknown): string {
  if (value === null || value === undefined) return '';
  return String(value);
}

function isSafeNumber(text: string): boolean {
  if (!/^-?\d{1,15}(\.\d+)?$/.test(text)) return false;
  const normalized = text.includes('.') ? text.replace(/0+$/, '').replace(/\.$/, '') : text;
  return String(Number(text)) === normalized;
}

// Types whose every value round-trips through a JS number.
const DOUBLE_TYPES = new Set(['int2', 'int4', 'float4', 'float8', 'oid']);
const RIGHT = 3;
/** Accent color of primary key column titles as it should appear on screen, per canvas mode. */
const PK_HEADER_COLOR = { dark: '#A78BFA', light: '#6D28D9' }; // HorizontalAlign.RIGHT

function columnFormat(info: DbColumn): { exact: boolean; base: IStyleData } {
  if (info.category !== 'N') return { exact: false, base: { n: { pattern: '@' } } };
  if (DOUBLE_TYPES.has(info.base_type)) return { exact: false, base: {} };
  const numeric = /^numeric\((\d+),\s*(\d+)\)$/.exec(info.type);
  if (numeric && Number(numeric[1]) <= 15) {
    const scale = Number(numeric[2]);
    return { exact: false, base: scale > 0 ? { n: { pattern: `0.${'0'.repeat(scale)}` } } : {} };
  }
  // bigint, numeric without precision or wider than a double, money, numeric domains:
  // digits are kept exactly as typed and as stored, right-aligned like numbers.
  return { exact: true, base: { n: { pattern: '@' }, ht: RIGHT } };
}

function sameValue(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

export class DbSheetController {
  private readonly columns: Column[];
  private unitId = '';
  private query: Query = { sort: [], filters: [] };
  private generation = 0;
  private internal = false;
  private disposers: Array<() => void> = [];

  private total = 0;
  private totalExact = true;
  private truncated = false;
  private rowCount = 0;
  private loading = false;
  private loaded = new Set<number>();
  private pending = new Map<number, Promise<boolean>>();
  /** Server text of loaded rows, by sheet row. */
  private original = new Map<number, Text[]>();
  /** What was written into the cells for loaded rows (display form), by sheet row. */
  private shown = new Map<number, string[]>();
  private keys = new Map<number, RowKey>();
  /** Changed cells of existing rows: sheet row -> column -> current display value. */
  private edits = new Map<number, Map<number, string>>();
  /** Non-empty cells of new rows (at and below `total`). */
  private added = new Map<number, Map<number, string>>();
  private deleted = new Set<number>();
  /** Display styles follow database rows by primary key across sorting and reloads in this view. */
  private readonly formats: TableFormats;
  private draftFormats = new Map<number, CellStyles>();
  private markedRows = new Set<number>();
  private pasting = false;
  /** A save request is in flight: edits are refused so nothing typed meanwhile is lost. */
  private saving = false;
  /** Saved, but the sheet could not be re-read: it no longer matches the table. */
  private stale = false;
  /** While the count is an estimate: rows proven to exist, and an offset proven empty. */
  private knownRows = 0;
  private emptyFrom = Infinity;
  private seeking = false;
  private lastNotice = '';
  private lastNoticeAt = 0;

  constructor(
    private readonly api: FUniver,
    private readonly options: ControllerOptions,
  ) {
    const { meta } = options;
    const scope = JSON.stringify([options.userId, options.connectionId, options.schema, options.table, meta.primary_key]);
    this.formats = new TableFormats(
      options,
      `thule.pg-formats:${scope}`,
      () => this.emit(),
      (message) => this.notice(message, 'error'),
    );
    const pk = new Set(meta.primary_key);
    this.columns = meta.columns.map((info) => ({
      info,
      numeric: info.category === 'N',
      locked: !meta.can_update || pk.has(info.name) || info.is_generated,
      ...columnFormat(info),
    }));
    this.listen();
  }

  get dirty(): boolean {
    return this.dataDirty || this.formats.dirty;
  }

  private get dataDirty(): boolean {
    return this.edits.size > 0 || this.added.size > 0 || this.deleted.size > 0;
  }

  get canEdit(): boolean {
    const { meta } = this.options;
    return meta.can_update || meta.can_insert || meta.can_delete;
  }

  dispose(): void {
    this.generation += 1;
    this.formats.dispose();
    this.disposers.forEach((d) => d());
    this.disposers = [];
  }

  // ------------------------------------------------------------------ loading

  /** (Re)build the sheet for a query, discarding local changes. */
  async load(query: Query, scrollRow = 0): Promise<boolean> {
    const generation = ++this.generation;
    this.pending.clear();
    this.loading = true;
    this.emit();
    let first;
    try {
      first = await this.fetch(0, query);
      if (this.options.meta.primary_key.length) await this.formats.load(first.rows.map((row) => this.keyOf(row)));
    } catch (error) {
      if (generation !== this.generation) return false;
      this.loading = false;
      this.emit();
      this.notice((error as Error).message, 'error');
      return false;
    }
    if (generation !== this.generation) return false;

    this.query = query;
    this.reset();
    this.stale = false;
    this.knownRows = 0;
    this.emptyFrom = Infinity;
    this.totalExact = first.total_exact;
    this.truncated = first.total > MAX_ROWS;
    this.total = Math.min(first.total_exact ? first.total : Math.max(first.total, first.rows.length), MAX_ROWS);
    if (first.rows.length < BLOCK) {
      this.total = first.rows.length;
      this.totalExact = true;
    }
    if (!this.totalExact) this.knownRows = first.rows.length;
    this.rowCount = this.total + (this.options.meta.can_insert ? NEW_ROWS_BUFFER : 0);
    this.build(first.rows);
    this.loading = false;
    this.emit();
    if (scrollRow > 0) void this.scrollToRow(Math.min(scrollRow, Math.max(this.rowCount - 1, 0)));
    window.setTimeout(() => void this.ensureVisible(), 0);
    return true;
  }

  private reset(): void {
    this.loaded.clear();
    this.pending.clear();
    this.original.clear();
    this.shown.clear();
    this.keys.clear();
    this.edits.clear();
    this.added.clear();
    this.deleted.clear();
    this.draftFormats.clear();
    this.markedRows.clear();
  }

  private fetch(block: number, query = this.query) {
    const { connectionId, schema, table } = this.options;
    return http.rows(connectionId, schema, table, {
      offset: block * BLOCK,
      limit: BLOCK,
      sort: query.sort,
      filters: query.filters,
      count: block === 0,
    });
  }

  private build(firstRows: Text[][]): void {
    const previous = this.unitId ? this.api.getWorkbook(this.unitId) : null;
    if (previous) this.api.disposeUnit(this.unitId);
    this.unitId = `db-${crypto.randomUUID()}`;

    const cellData: Record<number, Record<number, ICellData>> = {};
    firstRows.forEach((row, r) => {
      cellData[r] = this.rowCells(row, this.formats.get(this.keyOf(row)));
      this.remember(r, row);
    });
    Object.assign(cellData, this.blankCells(Math.max(firstRows.length, this.total), this.rowCount));
    this.loaded.add(0);

    const columnData: Record<number, IColumnData> = {};
    this.columns.forEach((col, c) => {
      const sample = firstRows.slice(0, 200).reduce((max, row) => Math.max(max, (row[c] ?? '').length), 0);
      const chars = Math.max(col.info.name.length + 2, Math.min(sample, 40));
      columnData[c] = { w: Math.max(72, Math.min(360, chars * 8 + 24)), s: col.base };
    });

    const dataValidation = this.columns.flatMap((col, c) => {
      const values = col.info.enum_values ?? (col.info.category === 'B' ? ['true', 'false'] : null);
      if (!values) return [];
      return [
        {
          uid: `dv-${c}`,
          type: 'list',
          formula1: values.join(','),
          // The whole sheet; setRowCount() stretches it as the sheet grows.
          ranges: [{ startRow: 0, endRow: Math.max(this.rowCount, 1) - 1, startColumn: c, endColumn: c }],
          renderMode: 1,
          // Blank means NULL or the column default; the database validates the rest.
          allowBlank: true,
          showErrorMessage: true,
          errorStyle: 1,
        },
      ];
    });

    this.internal = true;
    try {
      this.api.createWorkbook({
        id: this.unitId,
        name: this.options.table,
        sheetOrder: [SHEET_ID],
        sheets: {
          [SHEET_ID]: {
            id: SHEET_ID,
            name: this.options.table,
            rowCount: Math.max(this.rowCount, 1),
            columnCount: Math.max(this.columns.length, 1),
            cellData,
            columnData,
            defaultRowHeight: 24,
          },
        },
        resources: dataValidation.length
          ? [{ name: 'SHEET_DATA_VALIDATION_PLUGIN', data: JSON.stringify({ [SHEET_ID]: dataValidation }) }]
          : [],
      });
    } finally {
      this.internal = false;
    }
    const workbook = this.api.getActiveWorkbook();
    workbook?.setEditable(this.canEdit);
    this.refreshHeaders();
  }

  /** Column titles, with primary key columns highlighted. Call again after the canvas inversion changes. */
  refreshHeaders() {
    if (!this.unitId) return;
    // Univer's dark mode inverts header colors too; the inversion is its own inverse, so the
    // pre-inverted color shows as the light accent on the dark canvas.
    const color = isInverted() ? displayColor(PK_HEADER_COLOR.dark) : PK_HEADER_COLOR.light;
    const pk = new Set(this.options.meta.primary_key);
    const columnsCfg: Record<number, string | { text: string; fontColor?: string }> = {};
    this.columns.forEach((col, c) => {
      columnsCfg[c] = pk.has(col.info.name) ? { text: col.info.name, fontColor: color } : col.info.name;
    });
    this.applyHeaders(columnsCfg, this.unitId);
  }

  /**
   * Column titles need the sheet renderer, which appears a few frames after creation.
   * Univer keeps header customization in a layout shared by every workbook of the instance,
   * so the row marks of the previous build are replaced here as well.
   */
  private applyHeaders(columnsCfg: Record<number, string | { text: string; fontColor?: string }>, unitId: string, attempt = 0) {
    if (unitId !== this.unitId) return;
    try {
      this.sheet()?.customizeColumnHeader({ columnsCfg });
      this.sheet()?.customizeRowHeader({ rowsCfg: this.rowMarks() });
    } catch {
      if (attempt < 50) window.setTimeout(() => this.applyHeaders(columnsCfg, unitId, attempt + 1), 50);
    }
  }

  private rowCells(row: Text[], styles?: CellStyles): Record<number, ICellData> {
    const cells: Record<number, ICellData> = {};
    this.columns.forEach((col, c) => {
      const personal = styles && Object.hasOwn(styles, col.info.name) ? styles[col.info.name] : null;
      cells[c] = { ...this.cellFor(col, row[c] ?? null), s: this.cellStyle(col, personal) };
    });
    return cells;
  }

  /** The column format with the user's own formatting of the cell on top. */
  private cellStyle(col: Column, personal: IStyleData | null): IStyleData | null {
    if (!personal) return Object.keys(col.base).length ? col.base : null;
    return { ...col.base, ...personal };
  }

  /** The user's own part of a cell style: what differs from the column format. */
  private personalStyle(col: Column, style: IStyleData | null | undefined): IStyleData | null {
    if (!style) return null;
    const base = col.base as Record<string, unknown>;
    const own = Object.fromEntries(
      Object.entries(style).filter(([key, value]) => value !== null && value !== undefined && !sameValue(value, base[key])),
    );
    return Object.keys(own).length ? (own as IStyleData) : null;
  }

  private cellFor(col: Column, text: Text): ICellData {
    if (text === null || text === '') return { v: null };
    if (col.numeric && !col.exact && isSafeNumber(text)) return { v: Number(text), t: 2 };
    return { v: text, t: 1 };
  }

  private remember(r: number, row: Text[]): void {
    this.original.set(r, row);
    this.shown.set(
      r,
      this.columns.map((col, c) => display(this.cellFor(col, row[c] ?? null).v)),
    );
    const { meta } = this.options;
    this.keys.set(
      r,
      Object.fromEntries(meta.primary_key.map((name) => [name, row[meta.columns.findIndex((c) => c.name === name)] ?? null])),
    );
  }

  private keyOf(row: Text[]): string {
    const { meta } = this.options;
    return JSON.stringify(
      Object.fromEntries(meta.primary_key.map((name) => [name, row[meta.columns.findIndex((c) => c.name === name)] ?? null])),
    );
  }

  private async ensureVisible(): Promise<void> {
    if (this.loading) return;
    const range = this.visibleRange();
    if (!range) return;
    if (this.totalExact && !this.truncated && this.options.meta.can_insert && range.endRow >= this.rowCount - 12) {
      this.setRowCount(Math.min(this.rowCount + NEW_ROWS_BUFFER, this.total + MAX_CHANGES));
    }
    if (this.total === 0) return;
    const from = Math.max(0, range.startRow - 100);
    // While the end of the table is unknown, keep probing the block after the estimate.
    const limit = this.totalExact ? this.total - 1 : this.total;
    const to = Math.min(limit, range.endRow + 200);
    const blocks = new Set<number>();
    for (let block = Math.floor(from / BLOCK); block <= Math.floor(to / BLOCK); block += 1) blocks.add(block);
    // Looking past an estimate that turned out too high: find where the rows really end.
    if (!this.totalExact && !this.seeking && from > limit) blocks.add(this.probeBlock());
    for (const block of blocks) {
      if (!this.loaded.has(block) && !this.pending.has(block)) void this.loadBlock(block);
    }
  }

  private loadBlock(block: number): Promise<boolean> {
    if (this.loaded.has(block)) return Promise.resolve(true);
    const current = this.pending.get(block);
    if (current) return current;
    const pending = this.fetchBlock(block);
    this.pending.set(block, pending);
    return pending;
  }

  private async fetchBlock(block: number): Promise<boolean> {
    const generation = this.generation;
    try {
      const page = await this.fetch(block);
      if (this.options.meta.primary_key.length) await this.formats.load(page.rows.map((row) => this.keyOf(row)));
      if (generation !== this.generation) return false;
      this.loaded.add(block);
      const start = block * BLOCK;
      if (!this.totalExact) this.refineTotal(start, page.rows.length);
      const cellValue: Record<number, Record<number, ICellData>> = {};
      page.rows.forEach((row, i) => {
        const r = start + i;
        if (r >= this.total) return;
        cellValue[r] = this.rowCells(row, this.formats.get(this.keyOf(row)));
        this.remember(r, row);
      });
      this.writeCells(cellValue);
      return true;
    } catch (error) {
      if (generation === this.generation) this.notice((error as Error).message, 'error');
      return false;
    } finally {
      if (generation === this.generation) this.pending.delete(block);
    }
  }

  /**
   * The row count is an estimate when counting timed out (it also ignores filters).
   * Each loaded block narrows it down: a partly filled block gives the exact end, a full
   * block proves rows up to its end exist, an empty block proves nothing starts there.
   */
  private refineTotal(start: number, rows: number): void {
    if (rows > 0 && rows < BLOCK) {
      this.knownRows = start + rows;
      this.emptyFrom = start + rows;
    } else if (rows === 0) {
      this.emptyFrom = Math.min(this.emptyFrom, start);
    } else {
      this.knownRows = Math.max(this.knownRows, start + BLOCK);
    }
    if (this.knownRows >= this.emptyFrom || this.knownRows >= MAX_ROWS) {
      this.truncated = this.knownRows > MAX_ROWS || (this.knownRows === MAX_ROWS && this.emptyFrom > MAX_ROWS);
      this.total = Math.min(this.knownRows, MAX_ROWS);
      this.totalExact = true;
      // Drop blank rows left over from probing past the end.
      this.fitRowCount();
    } else {
      this.total = Math.min(Math.max(this.total, this.knownRows), this.emptyFrom);
      this.growNewRowsTo(this.options.meta.can_insert ? this.total : this.total - NEW_ROWS_BUFFER);
    }
    this.emit();
    // The visible window may now reach rows that were outside the estimate.
    if (!this.seeking) window.setTimeout(() => void this.ensureVisible(), 0);
  }

  /** Next block to load when looking for the end: double past the known rows, then bisect. */
  private probeBlock(): number {
    const row = Number.isFinite(this.emptyFrom)
      ? Math.floor((this.knownRows + this.emptyFrom) / 2)
      : Math.max(this.total, this.knownRows * 2);
    return Math.floor(Math.min(row, MAX_ROWS) / BLOCK);
  }

  /** Load blocks until the real end of the table is known. Returns false on failure. */
  private async seekEnd(): Promise<boolean> {
    if (this.seeking) return false;
    const generation = this.generation;
    this.seeking = true;
    try {
      while (!this.totalExact) {
        const block = this.probeBlock();
        if (this.loaded.has(block)) return false;
        if (!(await this.loadBlock(block)) || generation !== this.generation) return false;
      }
      return true;
    } finally {
      this.seeking = false;
    }
  }

  /** Shrink the sheet to the data plus the blank rows for new ones. */
  private fitRowCount(): void {
    const lastNew = Math.max(-1, ...this.added.keys());
    const wanted = Math.max(this.total, lastNew + 1) + (this.options.meta.can_insert ? NEW_ROWS_BUFFER : 0);
    if (wanted >= this.rowCount) return;
    this.rowCount = Math.max(wanted, 1);
    this.internal = true;
    try {
      this.api.syncExecuteCommand(SET_ROW_COUNT, { unitId: this.unitId, subUnitId: SHEET_ID, rowCount: this.rowCount });
    } finally {
      this.internal = false;
    }
  }

  // ------------------------------------------------------------------ editing

  private listen(): void {
    const { api } = this;
    let scrollTimer: number | undefined;
    // Univer's Scroll/SelectionChanged facade events are not wired for workbooks created
    // after the first render, so scrolling is detected from the operations themselves.
    const subscriptions = [
      api.addEvent(api.Event.CommandExecuted, (event) => {
        if (!SHEET_SCROLL_OPERATIONS.has(event.id)) return;
        window.clearTimeout(scrollTimer);
        scrollTimer = window.setTimeout(() => void this.ensureVisible(), 120);
      }),
      api.addEvent(api.Event.BeforeSheetEditStart, (event) => {
        if (event.workbook.getId() !== this.unitId) return;
        const reason = this.lockReason(event.row, event.column);
        if (reason) {
          event.cancel = true;
          this.notice(reason);
        }
      }),
      api.addEvent(api.Event.BeforeClipboardPaste, (event) => {
        if (event.workbook.getId() !== this.unitId || event.workbook.isCellEditing()) return;
        if (!event.text && !event.html) return;
        event.cancel = true;
        void this.paste(event.text ?? '', event.html ?? '').catch((error: Error) => this.notice(error.message, 'error'));
      }),
      api.addEvent(api.Event.BeforeCommandExecute, (event) => {
        if (this.internal || event.type !== CommandType.MUTATION) return;
        const params = (event.params ?? {}) as { unitId?: string; cellValue?: Record<string, Record<string, ICellData | null>> };
        if (params.unitId !== this.unitId) return;
        if (event.id.startsWith('formula.') || event.id.startsWith('doc.')) return;
        if (!ALLOWED_MUTATIONS.has(event.id)) {
          event.cancel = true;
          this.notice('Структуру таблицы базы данных здесь изменить нельзя.');
          return;
        }
        if (event.id === SET_RANGE_VALUES) {
          const reason = this.checkValues(params.cellValue ?? {});
          if (reason) {
            event.cancel = true;
            this.notice(reason);
          }
        }
      }),
      api.addEvent(api.Event.CommandExecuted, (event) => {
        if (this.internal) return;
        const params = (event.params ?? {}) as { unitId?: string; cellValue?: CellMatrix } & FormatRanges;
        if (params.unitId !== this.unitId) return;
        if (event.id === SET_NUMFMT || event.id === REMOVE_NUMFMT) {
          this.rememberNumberFormats(params);
        }
        if (event.id !== SET_RANGE_VALUES || !params.cellValue) return;
        const touched: Array<[number, number]> = [];
        for (const [row, cols] of Object.entries(params.cellValue)) {
          for (const [col, cell] of Object.entries(cols ?? {})) {
            const r = Number(row);
            const c = Number(col);
            if (cell && 's' in cell) this.rememberFormat(r, c);
            if (cell === null || 'v' in cell || 'p' in cell) touched.push([r, c]);
          }
        }
        const generation = this.generation;
        if (touched.length) queueMicrotask(() => {
          if (generation === this.generation) this.afterEdit(touched);
        });
      }),
    ];
    this.disposers.push(() => {
      window.clearTimeout(scrollTimer);
      subscriptions.forEach((s) => s.dispose());
    });
  }

  private async paste(text: string, html: string): Promise<void> {
    const sheet = this.sheet();
    const target = sheet?.getActiveRange();
    if (!sheet || !target || this.pasting) return;
    if (this.loading || this.saving || this.stale) {
      this.notice('Дождитесь обновления таблицы перед вставкой.');
      return;
    }

    const startRow = target.getRow();
    const startColumn = target.getColumn();
    const rows = clipboardRows(text, html);
    if (!rows.length) return;
    const endRow = startRow + rows.length - 1;
    if (rows.length > MAX_CHANGES || endRow >= MAX_ROWS + MAX_CHANGES) {
      this.notice(`За один раз можно вставить до ${MAX_CHANGES} строк.`, 'error');
      return;
    }
    if (rows.some((row) => startColumn + row.length > this.columns.length)) {
      this.notice('Данные выходят за пределы столбцов таблицы.', 'error');
      return;
    }

    const generation = this.generation;
    this.pasting = true;
    try {
      // Resolve an estimated count before treating any clipboard rows as new records.
      if (!this.totalExact && endRow >= this.knownRows && !(await this.seekEnd())) {
        if (generation === this.generation) this.notice('Конец таблицы ещё загружается. Повторите вставку.');
        return;
      }
      if (generation !== this.generation) return;
      if (this.truncated && endRow >= this.total) {
        this.notice('Конец таблицы за пределами отображаемых строк.', 'error');
        return;
      }
      for (let block = Math.floor(startRow / BLOCK); block <= Math.floor(Math.min(endRow, this.total - 1) / BLOCK); block += 1) {
        if (!(await this.loadBlock(block)) || generation !== this.generation) return;
      }

      const value: CellMatrix = {};
      rows.forEach((row, i) => {
        const r = startRow + i;
        row.forEach((text, j) => {
          const c = startColumn + j;
          if (r >= this.total && text === '' && !this.added.get(r)?.has(c)) return;
          (value[r] ??= {})[c] = this.cellFor(this.columns[c], text);
        });
      });
      const reason = this.checkValues(value);
      if (reason) {
        this.notice(reason, 'error');
        return;
      }
      const last = Number(Object.keys(value).at(-1));
      if (!Number.isFinite(last)) return;
      if (last >= this.total + MAX_CHANGES) {
        this.notice(`За один раз можно добавить до ${MAX_CHANGES} строк.`, 'error');
        return;
      }
      if (last >= this.rowCount) this.growNewRowsTo(last);
      this.api.syncExecuteCommand('sheet.command.set-range-values', {
        unitId: this.unitId, subUnitId: SHEET_ID, value,
      });
    } finally {
      this.pasting = false;
    }
  }

  private lockReason(r: number, c: number): string | null {
    const col = this.columns[c];
    if (!col) return 'Вне таблицы.';
    if (this.saving) return 'Идёт сохранение — подождите секунду.';
    if (this.loading) return 'Таблица загружается.';
    if (this.stale) return 'Изменения сохранены, но таблицу не удалось перечитать. Нажмите «Обновить».';
    if (r >= this.total) {
      if (this.truncated) return 'Конец таблицы за пределами отображаемых строк.';
      if (!this.totalExact) return 'Конец таблицы ещё загружается — прокрутите ниже.';
      if (!this.options.meta.can_insert) return 'В эту таблицу нельзя добавлять строки.';
      if (col.info.is_generated) return `Столбец «${col.info.name}» вычисляется базой данных.`;
      return null;
    }
    if (!this.loaded.has(Math.floor(r / BLOCK))) return 'Строки ещё загружаются.';
    if (this.deleted.has(r)) return 'Строка помечена на удаление.';
    if (col.locked) {
      if (!this.options.meta.can_update) return 'Таблицу нельзя редактировать.';
      if (col.info.is_generated) return `Столбец «${col.info.name}» вычисляется базой данных.`;
      return `Столбец «${col.info.name}» входит в первичный ключ и не редактируется.`;
    }
    return null;
  }

  setInput(text: string): void {
    const target = this.sheet()?.getActiveRange();
    if (!target) return;
    const column = this.columns[target.getColumn()];
    if (!column) return;
    this.api.syncExecuteCommand('sheet.command.set-range-values', {
      unitId: this.unitId,
      subUnitId: SHEET_ID,
      range: {
        startRow: target.getRow(), endRow: target.getRow(),
        startColumn: target.getColumn(), endColumn: target.getColumn(),
      },
      value: this.cellFor(column, text),
    });
  }

  private checkValues(cellValue: Record<string, Record<string, ICellData | null>>): string | null {
    for (const [row, cols] of Object.entries(cellValue)) {
      for (const [col, cell] of Object.entries(cols ?? {})) {
        const changesValue = cell === null || 'v' in cell || 'p' in cell || 'f' in cell || 'si' in cell;
        if (!changesValue) continue;
        if (cell && (cell.f || cell.si)) return 'Формулы в таблицах базы данных не поддерживаются.';
        const r = Number(row);
        const c = Number(col);
        const reason = this.lockReason(r, c);
        if (!reason) continue;
        // Univer includes the old value when undoing a style change. A locked cell may
        // keep its current value, including when its appearance is changed.
        if (this.original.has(r) && !cell?.p && display(cell?.v) === display(this.sheet()?.getRange(r, c).getRawValue())) continue;
        return `Строка ${r + 1}. ${reason}`;
      }
    }
    return null;
  }

  private afterEdit(touched: Array<[number, number]>): void {
    const sheet = this.sheet();
    if (!sheet) return;
    const rows = new Set<number>();
    for (const [r, c] of touched) {
      if (!this.columns[c]) continue;
      const current = display(sheet.getRange(r, c).getRawValue());
      if (r < this.total) {
        const shown = this.shown.get(r)?.[c];
        if (shown === undefined) continue;
        const cells = this.edits.get(r) ?? new Map<number, string>();
        if (current === shown) cells.delete(c);
        else cells.set(c, current);
        if (cells.size) this.edits.set(r, cells);
        else this.edits.delete(r);
      } else {
        const cells = this.added.get(r) ?? new Map<number, string>();
        if (current === '') cells.delete(c);
        else cells.set(c, current);
        if (cells.size) this.added.set(r, cells);
        else this.added.delete(r);
      }
      rows.add(r);
    }
    this.growNewRows();
    this.markChanges(rows);
    this.emit();
  }

  /** Keep blank rows available below the last new row. */
  private growNewRows(): void {
    if (!this.options.meta.can_insert || this.truncated) return;
    const last = Math.max(this.total - 1, ...this.added.keys());
    this.setRowCount(Math.min(last + 1 + NEW_ROWS_BUFFER, this.total + MAX_CHANGES));
  }

  /** Empty cells that carry the column formats, so values typed into new rows keep them. */
  private blankCells(from: number, to: number): CellMatrix {
    const formatted = this.columns.flatMap((col, c) => (Object.keys(col.base).length ? [[c, col.base] as const] : []));
    const cells: CellMatrix = {};
    if (!formatted.length) return cells;
    for (let r = from; r < to; r += 1) {
      cells[r] = Object.fromEntries(formatted.map(([c, base]) => [c, { s: base }]));
    }
    return cells;
  }

  /** Grow the sheet; Univer clips validation ranges to the sheet size, so stretch them too. */
  private setRowCount(count: number): void {
    if (count <= this.rowCount) return;
    const previous = this.rowCount;
    this.rowCount = count;
    this.internal = true;
    try {
      this.api.syncExecuteCommand(SET_ROW_COUNT, { unitId: this.unitId, subUnitId: SHEET_ID, rowCount: count });
      this.writeCells(this.blankCells(previous, count));
      for (const rule of this.sheet()?.getDataValidations() ?? []) {
        // Rules are created per column with uid `dv-<column>` (see build()).
        const column = Number(/^dv-(\d+)$/.exec(rule.rule.uid)?.[1]);
        if (!Number.isInteger(column)) continue;
        // The mutation, not FDataValidation.setRanges(): the command behind setRanges() puts the
        // change on the undo stack (Ctrl+Z then hit "structure can't change") and, as a user
        // edit, makes Univer re-measure the height of every row in the column.
        this.api.syncExecuteCommand(UPDATE_VALIDATION_RULE, {
          unitId: this.unitId,
          subUnitId: SHEET_ID,
          ruleId: rule.rule.uid,
          payload: {
            type: UpdateRuleType.RANGE,
            payload: [{ startRow: 0, endRow: count - 1, startColumn: column, endColumn: column }],
          },
          source: 'patched',
        });
      }
    } finally {
      this.internal = false;
    }
  }

  private rememberFormat(r: number, c: number): void {
    const column = this.columns[c];
    if (!column || r >= this.rowCount) return;
    const range = this.sheet()?.getRange(r, c);
    if (!range) return;
    const format = this.personalStyle(column, range.getCellStyleData('cell'));
    const row = this.original.get(r);
    if (row && this.options.meta.primary_key.length) {
      this.formats.set(this.keyOf(row), column.info.name, format);
    } else if (r >= this.total && this.totalExact) {
      if (format) {
        this.draftFormats.set(r, { ...this.draftFormats.get(r), [column.info.name]: format });
        return;
      }
      const styles = { ...this.draftFormats.get(r) };
      delete styles[column.info.name];
      if (Object.keys(styles).length) this.draftFormats.set(r, styles);
      else this.draftFormats.delete(r);
    }
  }

  private rememberNumberFormats(params: FormatRanges): void {
    const ranges = params.ranges ?? Object.values(params.values ?? {}).flatMap(({ ranges }) => ranges);
    for (const range of ranges) {
      for (let r = range.startRow; r <= Math.min(range.endRow, this.rowCount - 1); r += 1) {
        for (let c = range.startColumn; c <= Math.min(range.endColumn, this.columns.length - 1); c += 1) {
          this.rememberFormat(r, c);
        }
      }
    }
  }

  private markChanges(rows: Iterable<number>): void {
    for (const r of rows) {
      if (this.deleted.has(r) || this.added.has(r) || this.edits.has(r)) this.markedRows.add(r);
      else this.markedRows.delete(r);
    }
    this.sheet()?.customizeRowHeader({ rowsCfg: this.rowMarks() });
  }

  private rowMarks(): Record<number, { text: string; fontColor: string }> {
    return Object.fromEntries([...this.markedRows].map((r) => {
      const [prefix, color] = this.deleted.has(r) ? ['×', '#F87171'] :
        this.added.has(r) ? ['+', '#34D399'] : ['•', '#FBBF24'];
      return [r, { text: `${prefix} ${r + 1}`, fontColor: color }];
    }));
  }

  private writeCells(cellValue: Record<number, Record<number, ICellData>>, overrideStyle = false): void {
    if (!Object.keys(cellValue).length) return;
    const nested = this.internal;
    this.internal = true;
    try {
      this.api.syncExecuteCommand(SET_RANGE_VALUES, {
        unitId: this.unitId,
        subUnitId: SHEET_ID,
        cellValue,
        isOverrideStyle: overrideStyle,
      });
    } finally {
      this.internal = nested;
    }
  }

  /** Mark the selected rows for deletion, or unmark them if all are marked already. */
  toggleDeleteSelection(): void {
    const range = this.sheet()?.getActiveRange();
    if (!range) return;
    const blocked = this.saving || this.stale ? this.lockReason(range.getRow(), 0) : null;
    if (blocked) {
      this.notice(blocked);
      return;
    }
    const start = range.getRow();
    const end = range.getLastRow();
    const existing: number[] = [];
    const fresh: number[] = [];
    for (let r = start; r <= Math.min(end, this.rowCount - 1); r += 1) {
      if (r < this.total) {
        if (this.loaded.has(Math.floor(r / BLOCK))) existing.push(r);
      } else if (this.added.has(r)) {
        fresh.push(r);
      }
    }
    if (existing.length && !this.options.meta.can_delete) {
      this.notice('Из этой таблицы нельзя удалять строки.');
      return;
    }
    const unmark = existing.length > 0 && existing.every((r) => this.deleted.has(r));
    for (const r of existing) {
      if (unmark) this.deleted.delete(r);
      else this.deleted.add(r);
    }
    // New rows are simply cleared.
    const clear: Record<number, Record<number, ICellData>> = {};
    for (const r of fresh) {
      this.added.delete(r);
      clear[r] = this.rowCells([], this.draftFormats.get(r));
    }
    this.writeCells(clear, true);
    this.markChanges([...existing, ...fresh]);
    this.emit();
  }

  /** Select the first blank row below the data for typing a new row. */
  async focusNewRow(): Promise<void> {
    const sheet = this.sheet();
    if (!sheet || !this.options.meta.can_insert || this.saving || this.loading || this.stale) return;
    if (this.truncated) {
      this.notice('Конец таблицы за пределами отображаемых строк.');
      return;
    }
    if (!this.totalExact) {
      // New rows go after the real end; find it first, then come back here.
      this.notice('Ищу конец таблицы…');
      if (await this.seekEnd()) await this.focusNewRow();
      return;
    }
    let r = this.total;
    while (this.added.has(r)) r += 1;
    if (r >= this.total + MAX_CHANGES) {
      this.notice('Сохраните добавленные строки, чтобы продолжить.');
      return;
    }
    this.growNewRowsTo(r);
    const preferred = this.columns.findIndex((col) => !col.info.is_generated && !col.info.is_identity && !col.info.has_default);
    const c = preferred >= 0 ? preferred : this.columns.findIndex((col) => !col.info.is_generated);
    if (c < 0) return;
    sheet.getRange(r, c).activate();
    void this.scrollToRow(r, c);
  }

  private growNewRowsTo(r: number): void {
    this.setRowCount(Math.min(r + NEW_ROWS_BUFFER, this.total + MAX_CHANGES));
  }

  // ------------------------------------------------------------------ saving

  private normalize(col: Column, value: string): Text {
    return value === '' && !col.info.not_null ? null : value;
  }

  private collect(): { changes: DbChanges; updateRows: number[]; insertRows: number[]; deleteRows: number[] } {
    const changes: DbChanges = { updates: [], inserts: [], deletes: [] };
    const updateRows: number[] = [];
    const insertRows: number[] = [];
    const deleteRows: number[] = [];
    for (const [r, cells] of this.edits) {
      if (this.deleted.has(r)) continue;
      const values: Record<string, Text> = Object.create(null);
      const expected: Record<string, Text> = Object.create(null);
      for (const [c, value] of cells) {
        const col = this.columns[c];
        values[col.info.name] = this.normalize(col, value);
        expected[col.info.name] = this.original.get(r)?.[c] ?? null;
      }
      changes.updates.push({ pk: this.keys.get(r) ?? {}, values, expected });
      updateRows.push(r);
    }
    for (const r of [...this.deleted].sort((a, b) => a - b)) {
      // The whole row as loaded: it is deleted only if nobody changed it since.
      const row = this.original.get(r) ?? [];
      const expected = Object.fromEntries(this.columns.map((col, c) => [col.info.name, row[c] ?? null]));
      changes.deletes.push({ pk: this.keys.get(r) ?? {}, expected });
      deleteRows.push(r);
    }
    for (const r of [...this.added.keys()].sort((a, b) => a - b)) {
      const values: Record<string, Text> = Object.create(null);
      for (const [c, value] of this.added.get(r) ?? []) values[this.columns[c].info.name] = value;
      changes.inserts.push({ values });
      insertRows.push(r);
    }
    return { changes, updateRows, insertRows, deleteRows };
  }

  get isSaving(): boolean {
    return this.saving;
  }

  async save(): Promise<boolean> {
    if (this.saving || this.pasting || this.loading) return false;
    if (!this.dataDirty) return this.formats.flush();
    const { changes, updateRows, insertRows, deleteRows } = this.collect();
    if (Object.values(changes).some((rows) => rows.length > MAX_CHANGES)) {
      this.notice(`За одно сохранение можно отправить до ${MAX_CHANGES} изменений каждого типа.`, 'error');
      return false;
    }
    const { connectionId, schema, table } = this.options;
    this.saving = true;
    let result;
    try {
      result = await http.applyChanges(connectionId, schema, table, changes);
    } catch (error) {
      this.saving = false;
      this.reportSaveError(error, updateRows, insertRows, deleteRows);
      return false;
    }
    this.saving = false;
    const parts = [
      updateRows.length && `изменено ${updateRows.length}`,
      insertRows.length && `добавлено ${insertRows.length}`,
      result.deleted && `удалено ${result.deleted}`,
    ].filter(Boolean);
    const summary = `Сохранено: ${parts.join(', ')}.`;
    if (insertRows.length || deleteRows.length) {
      for (const r of deleteRows) {
        const row = this.original.get(r);
        if (!row) continue;
        const key = this.keyOf(row);
        for (const column of Object.keys(this.formats.get(key) ?? {})) {
          this.formats.set(key, column, null);
        }
      }
      result.inserted.forEach((row, i) => {
        const key = this.keyOf(row);
        for (const [column, style] of Object.entries(this.draftFormats.get(insertRows[i]) ?? {})) {
          this.formats.set(key, column, style);
        }
      });
      // The changes are in the database now: forget them before re-reading, so a failed
      // reload can never send them twice. Row positions change, so reload the window.
      this.edits.clear();
      this.added.clear();
      this.deleted.clear();
      this.stale = true;
      this.emit();
      const top = this.visibleRange()?.startRow ?? 0;
      if (await this.load(this.query, top)) {
        this.notice(summary, 'success');
      } else {
        this.notice(`${summary} Таблицу не удалось перечитать — нажмите «Обновить».`, 'error');
      }
    } else {
      this.commitUpdates(updateRows, result.updated);
      this.notice(summary, 'success');
    }
    return this.formats.flush();
  }

  private commitUpdates(rows: number[], updated: Text[][]): void {
    const cellValue: Record<number, Record<number, ICellData>> = {};
    rows.forEach((r, i) => {
      const row = updated[i];
      if (!row) return;
      this.edits.delete(r);
      this.remember(r, row);
      cellValue[r] = this.rowCells(row, this.formats.get(this.keyOf(row)));
    });
    this.writeCells(cellValue, true);
    this.markChanges(rows);
    this.emit();
  }

  private reportSaveError(error: unknown, updateRows: number[], insertRows: number[], deleteRows: number[]): void {
    if (!(error instanceof ApiError)) {
      this.notice(`Не удалось сохранить: ${(error as Error).message}`, 'error');
      return;
    }
    const detail = (typeof error.detail === 'object' && error.detail ? error.detail : {}) as DbChangeError;
    if (error.status === 409 && detail.pk) {
      const key = JSON.stringify(detail.pk);
      const sameKey = (row: number) => JSON.stringify(this.keys.get(row)) === key;
      const r = updateRows.find(sameKey) ?? deleteRows.find(sameKey);
      const wasDelete = r !== undefined && this.deleted.has(r);
      if (r !== undefined) {
        this.deleted.delete(r);
        this.dropRowEdits(r);
      }
      const where = r !== undefined ? `Строку ${r + 1}` : 'Строку';
      this.notice(
        `${where} изменили или удалили в базе после загрузки. Ничего не сохранено. ` +
          (wasDelete
            ? 'Пометка на удаление снята и показано текущее значение — проверьте и сохраните снова.'
            : 'Её правки сняты и показано текущее значение — проверьте и сохраните снова.'),
        'error',
      );
      return;
    }
    const rows = { update: updateRows, insert: insertRows, delete: deleteRows };
    const r = detail.op !== undefined && detail.index !== undefined ? rows[detail.op][detail.index] : undefined;
    if (r !== undefined) void this.scrollToRow(r);
    const message = detail.sqlstate === '23505'
      ? 'Значение уже есть в таблице или повторяется в этой вставке (ограничение уникальности).'
      : error.message; // already localized by the API client
    this.notice(
      `Ничего не сохранено${r !== undefined ? `: строка ${r + 1}` : ''} — ${message}`,
      'error',
    );
  }

  /** Discard local edits of one row and show its current database values. */
  private dropRowEdits(r: number): void {
    this.edits.delete(r);
    const block = Math.floor(r / BLOCK);
    const generation = this.generation;
    void this.fetch(block).then((page) => {
      if (generation !== this.generation) return;
      const row = page.rows[r - block * BLOCK];
      const sameRow = row && this.keyOf(row) === JSON.stringify(this.keys.get(r));
      // If the row moved (sort or filter no longer match), show what was loaded before.
      const values = sameRow ? row : (this.original.get(r) ?? []);
      if (sameRow) this.remember(r, row);
      this.writeCells({ [r]: this.rowCells(values, this.formats.get(this.keyOf(values))) }, true);
      this.emit();
    }).catch(() => {
      if (generation !== this.generation) return;
      const values = this.original.get(r);
      if (values) this.writeCells({ [r]: this.rowCells(values, this.formats.get(this.keyOf(values))) }, true);
      this.notice('Не удалось перечитать строку. Нажмите «Обновить».', 'error');
    });
    this.markChanges([r]);
    this.emit();
  }

  // ------------------------------------------------------------------ helpers

  private sheet() {
    const workbook = this.unitId ? this.api.getActiveWorkbook() : null;
    return workbook && workbook.getId() === this.unitId ? workbook.getActiveSheet() : null;
  }

  private visibleRange() {
    try {
      return this.sheet()?.getVisibleRange();
    } catch {
      // Univer can expose the workbook before the render controllers are registered.
      return undefined;
    }
  }

  private async scrollToRow(row: number, column = 0): Promise<void> {
    const sheet = this.sheet();
    if (sheet) await revealCell(this.api, sheet, row, column);
  }

  private emit(): void {
    this.options.onState({
      loading: this.loading,
      total: this.total,
      totalExact: this.totalExact,
      truncated: this.truncated,
      edited: [...this.edits.keys()].filter((r) => !this.deleted.has(r)).length,
      inserted: this.added.size,
      deleted: this.deleted.size,
      formatsDirty: this.formats.dirty,
    });
  }

  private notice(message: string, kind?: 'error' | 'success'): void {
    const now = Date.now();
    if (message === this.lastNotice && now - this.lastNoticeAt < 2000) return;
    this.lastNotice = message;
    this.lastNoticeAt = now;
    this.options.onNotice(message, kind);
  }
}
