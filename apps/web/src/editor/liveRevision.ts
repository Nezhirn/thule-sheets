/**
 * Tracks the highest operation revision a client has fully applied.
 *
 * A client may only advance its revision across a contiguous run: applying revision 7
 * while 6 is missing would let its next snapshot overwrite the change that came with 6.
 */

export function contiguousLastRev(lastRev: number, revisions: number[]): number | null {
  let current = lastRev;
  for (const rev of [...revisions].sort((a, b) => a - b)) {
    if (!Number.isInteger(rev) || rev <= current) continue;
    if (rev !== current + 1) return null;
    current = rev;
  }
  return current;
}

/**
 * An operation is "own" only when its author matches this tab. Journal catch-up passes
 * no fallback (old rows have no author and must be applied); a live broadcast passes the
 * batch client id, because every operation in it came from that one tab.
 */
export function isOwnOperation(
  opClientId: string | undefined,
  fallbackClientId: string | undefined,
  ownClientId: string,
): boolean {
  return (opClientId ?? fallbackClientId) === ownClientId;
}
/** Mutations that assign cell content are idempotent: replaying an own operation at
 * its server position is safe and is required to follow the server's order. */
const REPLAYED_OWN_MUTATIONS = new Set([
  'sheet.mutation.set-range-values',
  'sheet.mutation.set-range-formula',
  'sheet.mutation.set-cell-value',
  'sheet.mutation.set-cell-formula',
]);

export function shouldApplyServerOperation(
  opId: string,
  opClientId: string | undefined,
  fallbackClientId: string | undefined,
  ownClientId: string,
): boolean {
  if (!isOwnOperation(opClientId, fallbackClientId, ownClientId)) return true;
  // Structural mutations (insert/delete row, resize) were already applied locally;
  // replaying them would duplicate the effect. Cell-value writes are replayed so both
  // tabs end up with the value of the operation that is last in the server order.
  return REPLAYED_OWN_MUTATIONS.has(opId);
}
