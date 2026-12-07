import type { FUniver } from './univer';

type Workbook = NonNullable<ReturnType<FUniver['getActiveWorkbook']>>;
export type Worksheet = ReturnType<Workbook['getActiveSheet']>;

export const SHEET_SCROLL_OPERATIONS = new Set([
  'sheet.operation.set-scroll',
  'sheet.operation.scroll-to-cell',
  'sheet.operation.scroll-to-range',
]);

/** A new workbook may be active before Univer has mounted its canvas controllers. */
export async function revealCell(api: FUniver, sheet: Worksheet, row: number, column: number): Promise<boolean> {
  const unitId = sheet.getWorkbook().getUnitId();
  const sheetId = sheet.getSheetId();
  for (let attempt = 0; attempt < 30; attempt += 1) {
    try {
      const current = api.getActiveWorkbook();
      if (current?.getId() !== unitId || current.getActiveSheet().getSheetId() !== sheetId) return false;
      if (sheet.getVisibleRange()) {
        sheet.scrollToCell(row, column);
        return true;
      }
    } catch {
      // The scroll renderer may still be mounting.
    }
    await new Promise((resolve) => window.setTimeout(resolve, 32));
  }
  return false;
}

/** Extend the blank grid in chunks without shifting data or adding undo entries. */
export function extendSheet(api: FUniver, sheet: Worksheet, row: number, column: number): void {
  const rows = sheet.getMaxRows();
  const columns = sheet.getMaxColumns();
  if (row >= 1_048_576 || column >= 16_384 || row < 0 || column < 0) return;
  const target = { unitId: sheet.getWorkbook().getUnitId(), subUnitId: sheet.getSheetId() };
  if (row >= rows - 12 && rows < 1_048_576) {
    api.syncExecuteCommand('sheet.mutation.set-worksheet-row-count', {
      ...target, rowCount: Math.min(1_048_576, Math.max(rows + 200, row + 13)),
    }, { onlyLocal: true });
  }
  if (column >= columns - 4 && columns < 16_384) {
    api.syncExecuteCommand('sheet.mutation.set-worksheet-column-count', {
      ...target, columnCount: Math.min(16_384, Math.max(columns + 26, column + 5)),
    }, { onlyLocal: true });
  }
}
