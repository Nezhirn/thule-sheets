import assert from 'node:assert/strict';
import test from 'node:test';

import { contiguousLastRev } from '../src/editor/liveRevision.ts';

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
