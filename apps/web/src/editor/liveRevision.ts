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
/** Structural edits are deferred to the server order in live mode. */
export function isStructuralMutation(opId: string): boolean {
  return /\.mutation\.(insert|delete|remove|move)-(rows?|cols?|columns?|sheets?)$/.test(opId);
}