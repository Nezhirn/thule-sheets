import assert from 'node:assert/strict';
import test from 'node:test';

import { contiguousLastRev, isOwnOperation } from '../src/editor/liveRevision.ts';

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