import assert from 'node:assert/strict';
import test from 'node:test';

import {
  contiguousLastRev,
  isOwnOperation,
  isStructuralMutation,
} from '../src/editor/liveRevision.ts';
import { type LiveMeta, RowIndex } from '../src/editor/liveRows.ts';

test('contiguous revisions advance one by one', () => {
  assert.equal(contiguousLastRev(3, [4, 5, 6]), 6);
  assert.equal(contiguousLastRev(0, [1]), 1);
});

test('old and duplicate revisions are ignored', () => {
  assert.equal(contiguousLastRev(5, [3, 4, 5, 6]), 6);
  assert.equal(contiguousLastRev(5, []), 5);
});

test('out of order batches still apply in order', () => {
  assert.equal(contiguousLastRev(3, [5, 4]), 5);
});

test('a missing revision refuses to advance', () => {
  assert.equal(contiguousLastRev(3, [5]), null);
  assert.equal(contiguousLastRev(3, [4, 6]), null);
  assert.equal(contiguousLastRev(0, [2]), null);
});
test('journal operations from another tab are not own', () => {
  // The state message carries the connecting tab id, but the journal contains edits
  // from other tabs: they must be applied, not skipped.
  // State catch-up passes no fallback: an old journal row has no author.
  assert.equal(isOwnOperation(undefined, undefined, 'tab-a'), false);
  assert.equal(isOwnOperation('tab-b', undefined, 'tab-a'), false);
  assert.equal(isOwnOperation('tab-b', 'tab-a', 'tab-a'), false);
});

test('own operations are recognised per author', () => {
  assert.equal(isOwnOperation('tab-a', undefined, 'tab-a'), true);
  // A broadcast batch has one author; fall back to the batch id for old payloads.
  assert.equal(isOwnOperation(undefined, 'tab-a', 'tab-a'), true);
  assert.equal(isOwnOperation(undefined, 'tab-b', 'tab-a'), false);
});
function workbook(rows = 2) {
  return {
    getId: () => 'wb',
    getSheets: () => [{ getSheetId: () => 's', getMaxRows: () => rows }],
  };
}

function cellParams(row: number, value: string) {
  return { unitId: 'wb', subUnitId: 's', cellValue: { [String(row)]: { 0: { v: value } } } };
}

test('row ids survive an insert and address the same row on both tabs', () => {
  const first = new RowIndex(workbook());
  const second = new RowIndex(workbook());
  const target = first.idAt('wb', 's', 0);
  const cell = first.annotateCell(cellParams(0, 'edited'));
  const insert = first.annotateInsert({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(insert);
  const meta = insert.__live as LiveMeta;

  // Server order: insert first, then the cell edit created against old row 0.
  first.applyInsert(insert, meta);
  second.applyInsert(insert, meta);
  const firstCell = first.rewriteCell(cell).params.cellValue as Record<string, unknown>;
  const secondCell = second.rewriteCell(cell).params.cellValue as Record<string, unknown>;
  assert.deepEqual(firstCell, secondCell);
  assert.ok('1' in firstCell, 'the edited row moved to index 1');
  assert.equal(first.indexOf('wb', 's', target), 1);
});

test('row ids resolve before an insert in the reverse server order', () => {
  const first = new RowIndex(workbook());
  const second = new RowIndex(workbook());
  const cell = first.annotateCell(cellParams(1, 'edited'));
  const insert = first.annotateInsert({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(insert);
  const meta = insert.__live as LiveMeta;

  // Server order: cell edit first, row inserted after it.
  const firstCell = first.rewriteCell(cell).params.cellValue as Record<string, unknown>;
  const secondCell = second.rewriteCell(cell).params.cellValue as Record<string, unknown>;
  assert.deepEqual(firstCell, secondCell);
  assert.ok('1' in firstCell);
  first.applyInsert(insert, meta);
  second.applyInsert(insert, meta);
  assert.deepEqual(first.rewriteCell(cell).params.cellValue, second.rewriteCell(cell).params.cellValue);
});

test('removing a row drops edits that target it', () => {
  const rows = new RowIndex(workbook());
  const cell = rows.annotateCell(cellParams(0, 'edited'));
  const remove = rows.annotateRemove({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(remove);
  const meta = remove.__live as LiveMeta;
  for (const plan of rows.removeRanges(remove, meta)) {
    rows.applyRemoveRange(plan.unitId, plan.sheetId, plan.range.startRow, plan.range.endRow);
  }
  assert.equal(rows.rewriteCell(cell).skipped, true);
});

test('two tabs deleting the same row remove it only once', () => {
  const first = new RowIndex(workbook(3));
  const second = new RowIndex(workbook(3));
  const initial = [0, 1, 2].map((index) => first.idAt('wb', 's', index));
  const remove = first.annotateRemove({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(remove);
  const meta = remove.__live as LiveMeta;

  // Server order: first deletion, then the other tab's deletion of the same row.
  for (const plan of first.removeRanges(remove, meta)) {
    first.applyRemoveRange(plan.unitId, plan.sheetId, plan.range.startRow, plan.range.endRow);
  }
  assert.equal(first.removeRanges(remove, meta).length, 0);
  const secondPlan = second.removeRanges(remove, meta);
  assert.ok(secondPlan.length > 0);
  for (const plan of secondPlan) {
    second.applyRemoveRange(plan.unitId, plan.sheetId, plan.range.startRow, plan.range.endRow);
  }
  assert.equal(second.removeRanges(remove, meta).length, 0);
  assert.equal(first.toJSON().sheets['wb/s'].length, 2);
  assert.equal(second.toJSON().sheets['wb/s'].length, 2);
  assert.equal(first.idAt('wb', 's', 0), initial[1]);
  assert.equal(second.idAt('wb', 's', 0), initial[1]);
});

test('two inserts applied in server order keep the same row order', () => {
  const first = new RowIndex(workbook());
  const second = new RowIndex(workbook());
  const insertA = first.annotateInsert({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  const insertB = second.annotateInsert({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(insertA && insertB);
  for (const insert of [insertA, insertB]) {
    const meta = insert.__live as LiveMeta;
    first.applyInsert(insert, meta);
    second.applyInsert(insert, meta);
  }
  assert.equal(first.idAt('wb', 's', 0), second.idAt('wb', 's', 0));
  assert.equal(first.idAt('wb', 's', 1), second.idAt('wb', 's', 1));
});

test('structural edits are detected in live mode', () => {
  assert.equal(isStructuralMutation('sheet.mutation.insert-row'), true);
  assert.equal(isStructuralMutation('sheet.mutation.remove-row'), true);
  assert.equal(isStructuralMutation('sheet.mutation.remove-rows'), true);
  assert.equal(isStructuralMutation('sheet.mutation.insert-col'), true);
  assert.equal(isStructuralMutation('sheet.mutation.remove-col'), true);
  assert.equal(isStructuralMutation('sheet.mutation.move-columns'), true);
  assert.equal(isStructuralMutation('sheet.mutation.insert-sheet'), true);
  assert.equal(isStructuralMutation('sheet.mutation.set-range-values'), false);
  assert.equal(isStructuralMutation('sheet.mutation.set-worksheet-row-count'), false);
});
test('row ids survive a snapshot round-trip', () => {
  const first = new RowIndex(workbook());
  const insert = first.annotateInsert({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(insert);
  first.applyInsert(insert, insert.__live as LiveMeta);
  const restored = new RowIndex(workbook(), first.toJSON());
  assert.deepEqual(
    [0, 1, 2].map((index) => restored.idAt('wb', 's', index)),
    [0, 1, 2].map((index) => first.idAt('wb', 's', index)),
  );
});
test('an insert between two rows survives a concurrent delete above it', () => {
  const first = new RowIndex(workbook(3));
  const second = new RowIndex(workbook(3));
  const initial = [0, 1, 2].map((index) => first.idAt('wb', 's', index));
  const insert = first.annotateInsert({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 2, endRow: 2 },
  });
  const remove = first.annotateRemove({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(insert && remove);
  const insertMeta = insert.__live as LiveMeta;
  const removeMeta = remove.__live as LiveMeta;

  // Server order: removal first, then the insert that was placed after old row 1.
  for (const tab of [first, second]) {
    for (const plan of tab.removeRanges(remove, removeMeta)) {
      tab.applyRemoveRange(plan.unitId, plan.sheetId, plan.range.startRow, plan.range.endRow);
    }
  }
  const startFirst = first.insertStart(insert, insertMeta);
  const startSecond = second.insertStart(insert, insertMeta);
  assert.equal(startFirst, 1);
  assert.equal(startSecond, 1);
  for (const tab of [first, second]) {
    const start = tab.insertStart(insert, insertMeta);
    tab.applyInsert({ ...insert, range: { startRow: start, endRow: start } }, insertMeta);
  }
  assert.equal(first.idAt('wb', 's', 1), insertMeta.ids?.[0]);
  assert.equal(second.idAt('wb', 's', 1), insertMeta.ids?.[0]);
  assert.equal(first.idAt('wb', 's', 2), initial[2]);
  assert.equal(second.idAt('wb', 's', 2), initial[2]);
});
test('the same insert survives when it is delivered before the delete', () => {
  const first = new RowIndex(workbook(3));
  const second = new RowIndex(workbook(3));
  const insert = first.annotateInsert({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 2, endRow: 2 },
  });
  const remove = first.annotateRemove({
    unitId: 'wb',
    subUnitId: 's',
    range: { startRow: 0, endRow: 0 },
  });
  assert.ok(insert && remove);
  const insertMeta = insert.__live as LiveMeta;
  const removeMeta = remove.__live as LiveMeta;

  // Server order: insert at index 2, then removal of row 0 shifts it to 1.
  for (const tab of [first, second]) {
    const start = tab.insertStart(insert, insertMeta);
    tab.applyInsert({ ...insert, range: { startRow: start, endRow: start } }, insertMeta);
    for (const plan of tab.removeRanges(remove, removeMeta)) {
      tab.applyRemoveRange(plan.unitId, plan.sheetId, plan.range.startRow, plan.range.endRow);
    }
  }
  assert.equal(first.idAt('wb', 's', 1), insertMeta.ids?.[0]);
  assert.equal(second.idAt('wb', 's', 1), insertMeta.ids?.[0]);
});
