import assert from 'node:assert/strict';
import test from 'node:test';

import { evaluateFormula } from '../src/db/formula.ts';

const row = (values: Array<string | null>) => ({ values, row: 0 });

test('ROUND follows PostgreSQL: halves go away from zero', () => {
  assert.equal(evaluateFormula('=ROUND(-1.5)', row([])), -2);
  assert.equal(evaluateFormula('=ROUND(1.5)', row([])), 2);
  assert.equal(evaluateFormula('=ROUND(-2.5)', row([])), -3);
  assert.equal(evaluateFormula('=ROUND(2.5)', row([])), 3);
  assert.equal(evaluateFormula('=ROUND(1.005, 2)', row([])), 1.01);
  assert.equal(evaluateFormula('=ROUND(-1.005, 2)', row([])), -1.01);
  assert.equal(evaluateFormula('=ROUND(2.675, 2)', row([])), 2.68);
});

test('arithmetic and concatenation match SQL types', () => {
  assert.equal(evaluateFormula('=C1*D1', row([null, null, '2', '9.99'])), 19.98);
  assert.equal(evaluateFormula('=C1+D1', row([null, null, '2', '3'])), 5);
  assert.equal(evaluateFormula('=B1 & " pcs"', row([null, 'Молоток'])), 'Молоток pcs');
});

test('NULL propagates like SQL instead of becoming zero or an empty string', () => {
  assert.equal(evaluateFormula('=C1*D1', row([null, null, null, '9.99'])), null);
  assert.equal(evaluateFormula('=C1+D1', row([null, null, '2', null])), null);
  assert.equal(evaluateFormula('=B1 & " pcs"', row([null, null])), null);
  assert.equal(evaluateFormula('=C1 > 1', row([null, null, null])), null);
  assert.equal(evaluateFormula('=CONCAT(B1, "x")', row([null, null])), null);
  assert.equal(evaluateFormula('=COALESCE(C1, 0)', row([null, null, null])), 0);
});

test('string functions match PostgreSQL edge cases', () => {
  assert.equal(evaluateFormula('=RIGHT("abcde", 0)', row([])), '');
  assert.equal(evaluateFormula('=RIGHT("abcde", -2)', row([])), 'cde');
  assert.equal(evaluateFormula('=RIGHT("abcde", 2)', row([])), 'de');
  assert.equal(evaluateFormula('=LEFT("abcde", 0)', row([])), '');
  assert.equal(evaluateFormula('=LEFT("abcde", -2)', row([])), 'abc');
  assert.equal(evaluateFormula('=MID("abcde", 2, 0)', row([])), '');
  assert.equal(evaluateFormula('=LEN("😀")', row([])), 1);
});

test('division and modulo by zero yield NULL', () => {
  assert.equal(evaluateFormula('=C1/D1', row([null, null, '1', '0'])), null);
  assert.equal(evaluateFormula('=MOD(C1, D1)', row([null, null, '1', '0'])), null);
});