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
