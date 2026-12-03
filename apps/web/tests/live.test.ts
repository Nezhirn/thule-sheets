import assert from 'node:assert/strict';
import test from 'node:test';

import { contiguousLastRev, isOwnOperation, shouldApplyServerOperation } from '../src/editor/liveRevision.ts';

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
type CellDoc = { value: string };

function applySetRangeValues(doc: CellDoc, params: Record<string, unknown>) {
  doc.value = String(params.value);
}

function replayAsTab(
  localValue: string,
  ownClientId: string,
  order: Array<{ rev: number; op: { id: string; params: Record<string, unknown>; client_id?: string } }>,
): string {
  const doc: CellDoc = { value: localValue };
  for (const item of order) {
    if (
      shouldApplyServerOperation(
        item.op.id,
        item.op.client_id,
        undefined,
        ownClientId,
      )
    ) {
      applySetRangeValues(doc, item.op.params);
    }
  }
  return doc.value;
}

test('two tabs editing one cell converge on the server order', () => {
  const a = { id: 'sheet.mutation.set-range-values', params: { value: 'A' }, client_id: 'tab-a' };
  const b = { id: 'sheet.mutation.set-range-values', params: { value: 'B' }, client_id: 'tab-b' };
  const order = [
    { rev: 1, op: a },
    { rev: 2, op: b },
  ];
  assert.equal(contiguousLastRev(0, order.map((item) => item.rev)), 2);

  // Both tabs applied their own optimistic edit first, then replay the same server order.
  assert.equal(replayAsTab('A', 'tab-a', order), 'B');
  assert.equal(replayAsTab('B', 'tab-b', order), 'B');

  // Whichever tab compacts the snapshot saves the same value.
  const savedByFirst = replayAsTab('A', 'tab-a', order);
  const savedBySecond = replayAsTab('B', 'tab-b', order);
  assert.equal(savedByFirst, savedBySecond);
  assert.equal(savedByFirst, order[1].op.params.value);

  const reverse = [
    { rev: 1, op: b },
    { rev: 2, op: a },
  ];
  assert.equal(replayAsTab('A', 'tab-a', reverse), 'A');
  assert.equal(replayAsTab('B', 'tab-b', reverse), 'A');
});

test('own structural mutations are not replayed', () => {
  assert.equal(
    shouldApplyServerOperation('sheet.mutation.insert-row', 'tab-a', undefined, 'tab-a'),
    false,
  );
  assert.equal(
    shouldApplyServerOperation('sheet.mutation.set-range-values', 'tab-a', undefined, 'tab-a'),
    true,
  );
  assert.equal(
    shouldApplyServerOperation('sheet.mutation.set-range-values', 'tab-b', undefined, 'tab-a'),
    true,
  );
});
