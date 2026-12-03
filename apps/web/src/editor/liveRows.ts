/**
 * Stable row identities for live editing.
 *
 * Row indexes move when another tab inserts or removes rows. Cell mutations therefore
 * carry the ID of the row at the sender, and each receiver translates that ID back to
 * its current index. Structural row operations are deferred to the server order, so
 * every tab applies the same insert/remove sequence.
 */

export type LiveKind = "cell" | "insert" | "remove";

export interface LiveMeta {
  kind: LiveKind;
  /** Original row index (as sent) -> stable row id. */
  rows?: Record<string, string>;
  /** Ids of inserted or removed rows. */
  ids?: string[];
  /** Neighbours of an insertion point, so a concurrent delete does not move it. */
  beforeRowId?: string;
  afterRowId?: string;
}

export interface WorksheetLike {
  getSheetId(): string;
  getMaxRows(): number;
}

export interface WorkbookLike {
  getId(): string;
  getSheets(): WorksheetLike[];
}

export interface SavedRowIds {
  version: 1;
  sheets: Record<string, string[]>;
}

export function snapshotWithRowIds<T extends object>(
  snapshot: T,
  rows: SavedRowIds | null,
): T {
  return rows ? { ...snapshot, __thuleRows: rows } : snapshot;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function stripMeta(params: Record<string, unknown>): Record<string, unknown> {
  const { __live: _meta, ...clean } = params;
  return clean;
}

export class RowIndex {
  private readonly sheets = new Map<string, string[]>();

  constructor(
    private readonly workbook: WorkbookLike | null | undefined,
    saved?: SavedRowIds | null,
  ) {
    if (!workbook) return;
    const unitId = workbook.getId();
    for (const sheet of workbook.getSheets()) {
      const sheetId = sheet.getSheetId();
      const key = this.key(unitId, sheetId);
      const stored = saved?.sheets[key];
      const size = Math.max(sheet.getMaxRows(), stored?.length ?? 0, 0);
      const ids = stored?.slice() ?? [];
      for (let index = ids.length; index < size; index += 1) {
        ids.push(this.initialId(unitId, sheetId, index));
      }
      this.sheets.set(key, ids);
    }
  }

  toJSON(): SavedRowIds {
    return {
      version: 1,
      sheets: Object.fromEntries(
        [...this.sheets.entries()].map(([key, ids]) => [key, ids.slice()]),
      ),
    };
  }

  private key(unitId: string, sheetId: string): string {
    return `${unitId}/${sheetId}`;
  }

  private initialId(unitId: string, sheetId: string, index: number): string {
    return `row:${unitId}:${sheetId}:${index}`;
  }

  private ids(unitId: string, sheetId: string, maxRows = 0): string[] {
    const key = this.key(unitId, sheetId);
    let rows = this.sheets.get(key);
    if (!rows) {
      const sheet = this.workbook?.getSheets().find((item) => item.getSheetId() === sheetId);
      const size = Math.max(sheet?.getMaxRows() ?? maxRows, 0);
      rows = Array.from({ length: size }, (_, index) =>
        this.initialId(unitId, sheetId, index),
      );
      this.sheets.set(key, rows);
    }
    return rows;
  }

  idAt(unitId: string, sheetId: string, index: number): string {
    const rows = this.ids(unitId, sheetId, index + 1);
    if (!rows[index]) rows[index] = `row:${unitId}:${sheetId}:lazy:${index}`;
    return rows[index];
  }

  indexOf(unitId: string, sheetId: string, rowId: string): number {
    return this.ids(unitId, sheetId).indexOf(rowId);
  }

  annotateCell(params: Record<string, unknown>): Record<string, unknown> {
    const cellValue = params.cellValue;
    if (!isRecord(cellValue)) return params;
    const unitId = String(params.unitId ?? "");
    const sheetId = String(params.subUnitId ?? "");
    if (!unitId || !sheetId) return params;
    const rowIds: Record<string, string> = {};
    for (const key of Object.keys(cellValue)) {
      const index = Number(key);
      if (Number.isInteger(index) && index >= 0) {
        rowIds[key] = this.idAt(unitId, sheetId, index);
      }
    }
    return { ...params, __live: { kind: "cell", rows: rowIds } satisfies LiveMeta };
  }

  rewriteCell(params: Record<string, unknown>): {
    params: Record<string, unknown>;
    skipped: boolean;
  } {
    const meta = params.__live as LiveMeta | undefined;
    const clean = stripMeta(params);
    if (!meta || meta.kind !== "cell" || !isRecord(params.cellValue)) {
      return { params: clean, skipped: false };
    }
    const unitId = String(params.unitId ?? "");
    const sheetId = String(params.subUnitId ?? "");
    const rewritten: Record<string, unknown> = {};
    let total = 0;
    let missing = 0;
    for (const [key, value] of Object.entries(params.cellValue)) {
      total += 1;
      const rowId = meta.rows?.[key];
      const index = rowId ? this.indexOf(unitId, sheetId, rowId) : Number(key);
      if (rowId && index < 0) {
        missing += 1;
        continue;
      }
      rewritten[String(index)] = value;
    }
    if (total > 0 && missing === total) return { params: clean, skipped: true };
    return { params: { ...clean, cellValue: rewritten }, skipped: false };
  }

  annotateInsert(params: Record<string, unknown>): Record<string, unknown> | null {
    if (!isRecord(params.range)) return null;
    const start = Number(params.range.startRow);
    const end = Number(params.range.endRow);
    const count = Number.isInteger(start) && Number.isInteger(end) ? end - start + 1 : 0;
    if (count <= 0) return null;
    const ids = Array.from({ length: count }, () => crypto.randomUUID());
    const unitId = String(params.unitId ?? "");
    const sheetId = String(params.subUnitId ?? "");
    const list = this.ids(unitId, sheetId);
    return {
      ...params,
      __live: {
        kind: "insert",
        ids,
        beforeRowId: list[start],
        afterRowId: start > 0 ? list[start - 1] : undefined,
      } satisfies LiveMeta,
    };
  }

  /** Resolve an insertion point by its neighbour ids, not by the original index. */
  insertStart(params: Record<string, unknown>, meta: LiveMeta): number {
    const unitId = String(params.unitId ?? "");
    const sheetId = String(params.subUnitId ?? "");
    const list = this.ids(unitId, sheetId);
    if (meta.beforeRowId) {
      const index = list.indexOf(meta.beforeRowId);
      if (index >= 0) return index;
    }
    if (meta.afterRowId) {
      const index = list.indexOf(meta.afterRowId);
      if (index >= 0) return index + 1;
    }
    const original = isRecord(params.range) ? Number(params.range.startRow) : 0;
    return Math.max(0, Math.min(Number.isFinite(original) ? original : 0, list.length));
  }

  applyInsert(params: Record<string, unknown>, meta: LiveMeta): void {
    if (!isRecord(params.range) || !meta.ids?.length) return;
    const list = this.ids(String(params.unitId ?? ""), String(params.subUnitId ?? ""));
    const start = Math.max(0, Math.min(Number(params.range.startRow), list.length));
    list.splice(start, 0, ...meta.ids);
  }

  annotateRemove(params: Record<string, unknown>): Record<string, unknown> | null {
    if (!isRecord(params.range)) return null;
    const start = Number(params.range.startRow);
    const end = Number(params.range.endRow);
    if (!Number.isInteger(start) || !Number.isInteger(end) || end < start) return null;
    const list = this.ids(String(params.unitId ?? ""), String(params.subUnitId ?? ""));
    const ids = list.slice(start, end + 1);
    return { ...params, __live: { kind: "remove", ids } satisfies LiveMeta };
  }

  /**
   * Rows to remove, resolved by id. Ids already gone are skipped, so a concurrent
   * removal of the same row becomes a no-op instead of deleting the next row.
   */
  removeRanges(
    params: Record<string, unknown>,
    meta: LiveMeta,
  ): Array<{ unitId: string; sheetId: string; range: Record<string, number> }> {
    const unitId = String(params.unitId ?? "");
    const sheetId = String(params.subUnitId ?? "");
    const list = this.ids(unitId, sheetId);
    const indexes = [
      ...new Set(
        (meta.ids ?? [])
          .map((id) => list.indexOf(id))
          .filter((index) => index >= 0),
      ),
    ].sort((a, b) => a - b);
    if (!indexes.length) return [];
    const original = isRecord(params.range) ? params.range : {};
    const startColumn = Number(original.startColumn ?? 0);
    const endColumn = Number(original.endColumn ?? 0);
    const ranges: Array<{ unitId: string; sheetId: string; range: Record<string, number> }> = [];
    let start = indexes[0];
    let previous = indexes[0];
    for (const index of indexes.slice(1)) {
      if (index !== previous + 1) {
        ranges.push({
          unitId,
          sheetId,
          range: { startRow: start, endRow: previous, startColumn, endColumn },
        });
        start = index;
      }
      previous = index;
    }
    ranges.push({
      unitId,
      sheetId,
      range: { startRow: start, endRow: previous, startColumn, endColumn },
    });
    // Remove from the bottom so earlier indexes stay valid between commands.
    return ranges.sort((a, b) => b.range.startRow - a.range.startRow);
  }

  applyRemoveRange(unitId: string, sheetId: string, startRow: number, endRow: number): void {
    const list = this.ids(unitId, sheetId);
    list.splice(Math.max(0, startRow), Math.max(0, endRow - startRow + 1));
  }
}