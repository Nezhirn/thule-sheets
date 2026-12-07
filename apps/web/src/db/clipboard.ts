/** Read clipboard data as literal cells. HTML never enters the spreadsheet or the page. */
export function clipboardRows(text: string, html: string): string[][] {
  const lines = text.replace(/\r\n?/g, '\n').replace(/\n$/, '').split('\n');
  // Copying a rendered table and copying its Markdown source should give the same data.
  const markdown = lines.map((line) => /^\s*\|(.+)\|\s*$/.exec(line)?.[1]);
  if (markdown.every((row) => row !== undefined) &&
      markdown[1]?.split('|').every((cell) => /^:?-{3,}:?$/.test(cell.trim()))) {
    return markdown.filter((_, i) => i !== 1).map((row) => row!.split('|').map((cell) => cell.trim()));
  }
  if (html) {
    const fragment = document.createElement('template');
    fragment.innerHTML = html;
    fragment.content.querySelectorAll('script, style').forEach((el) => el.remove());
    fragment.content.querySelectorAll('br').forEach((el) => el.replaceWith('\n'));
    const table = fragment.content.querySelector('table');
    if (table) {
      return Array.from(table.rows, (row) => Array.from(row.cells, (cell) => cell.textContent ?? ''));
    }
    if (!text) {
      return [[fragment.content.textContent ?? '']];
    }
  }
  return lines.map((line) => line.split('\t'));
}
