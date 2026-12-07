const money = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });
const percent = new Intl.NumberFormat('ru-RU', { style: 'percent', maximumFractionDigits: 0 });
const relative = new Intl.RelativeTimeFormat('ru-RU', { numeric: 'auto' });
const dateFmt = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', year: 'numeric' });
const timeFmt = new Intl.DateTimeFormat('ru-RU', { hour: '2-digit', minute: '2-digit' });

export function formatNumber(value: number): string {
  return money.format(value);
}

export function formatMoney(value: number): string {
  return `${money.format(value)} ₽`;
}

export function formatPercent(value: number): string {
  return percent.format(value);
}

export function formatWhen(iso: string): string {
  const date = new Date(iso);
  const diff = (date.getTime() - Date.now()) / 1000;
  const abs = Math.abs(diff);
  if (abs < 60) return 'только что';
  if (abs < 3600) return relative.format(Math.round(diff / 60), 'minute');
  if (abs < 86400) return relative.format(Math.round(diff / 3600), 'hour');
  if (abs < 86400 * 7) return relative.format(Math.round(diff / 86400), 'day');
  return dateFmt.format(date);
}

export function formatDateTime(iso: string): string {
  const date = new Date(iso);
  return `${dateFmt.format(date)}, ${timeFmt.format(date)}`;
}

const ROWS: [string, string, string] = ['строка', 'строки', 'строк'];
const COLUMNS: [string, string, string] = ['столбец', 'столбца', 'столбцов'];

/** Russian plural form for `n`: forms for 1, 2–4 and 5+ (1 строка, 3 строки, 11 строк). */
export function plural(n: number, forms: [string, string, string]): string {
  const mod10 = Math.abs(n) % 10;
  const mod100 = Math.abs(n) % 100;
  if (mod10 === 1 && mod100 !== 11) return forms[0];
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return forms[1];
  return forms[2];
}

export const rowsWord = (n: number) => plural(n, ROWS);
export const columnsWord = (n: number) => plural(n, COLUMNS);
