import { SpreadsheetSkeleton } from '@univerjs/preset-sheets-core';

/**
 * Longest text drawn in one cell. Excel likewise shows the first 1,024 characters in the grid
 * and the whole value in the formula bar. 2,000 characters on one line is wider than any
 * screen, even zoomed out, and wraps into dozens of lines in a wrapped cell.
 */
const DISPLAY_TEXT_LIMIT = 2000;

type FontCacheCell = Parameters<SpreadsheetSkeleton['_setFontStylesCache']>[2];

/** The cell as the grid draws it: long plain text is cut at the display limit. */
function displayCell(cell: FontCacheCell): FontCacheCell {
  const value = cell?.v;
  if (typeof value !== 'string' || value.length <= DISPLAY_TEXT_LIMIT || cell?.p) return cell;
  // Don't split an emoji or another character outside the BMP in half.
  const end = /[\uD800-\uDBFF]/.test(value[DISPLAY_TEXT_LIMIT - 1]) ? DISPLAY_TEXT_LIMIT - 1 : DISPLAY_TEXT_LIMIT;
  return { ...cell, v: `${value.slice(0, end)}…` };
}

let installed = false;

/**
 * Univer measures and draws a cell's whole text on every repaint, and keys its text layout
 * cache by that text. A table of 40 KB JSON values then stalls on each scroll step. The
 * grid's font cache now gets the cut text; the cell model keeps the full value, so the
 * editor, the formula bar, copy, find and saving see all of it.
 */
export function installLongTextRendering(): void {
  if (installed) return;
  installed = true;
  const skeleton = SpreadsheetSkeleton.prototype;
  const setFontStylesCache = skeleton._setFontStylesCache;
  // A Univer upgrade that renames the method leaves rendering as it was, only slower.
  if (typeof setFontStylesCache !== 'function') return;
  skeleton._setFontStylesCache = function (row, col, cell, style, hasMergeData) {
    setFontStylesCache.call(this, row, col, displayCell(cell), style, hasMergeData);
  };
}
