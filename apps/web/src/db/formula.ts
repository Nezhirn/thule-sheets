/**
 * Evaluates the formulas of computed columns of a database sheet.
 *
 * Univer does not recalculate formula cells of workbooks created on the fly (the sheet is
 * rebuilt on every filter change), so the value is computed here and written together with
 * the formula. The expression language mirrors the server-side translator of "save as
 * view": arithmetic, concatenation with &, comparisons and a small function whitelist.
 */

export class FormulaError extends Error {}

export interface EvalContext {
  /** Base column values of the row, text form, in sheet column order. */
  values: Array<string | null>;
  row: number;
}

type Node =
  | { kind: 'number'; value: number }
  | { kind: 'string'; value: string }
  | { kind: 'ref'; ref: string }
  | { kind: 'neg'; node: Node }
  | { kind: 'binary'; op: string; left: Node; right: Node }
  | { kind: 'call'; name: string; args: Node[] };

const CELL = /^\$?([A-Za-z]{1,3})\$?(\d{1,7})$/;
const FUNCTIONS = new Set([
  'IF', 'AND', 'OR', 'NOT', 'ROUND', 'ABS', 'CEIL', 'CEILING', 'FLOOR', 'SQRT', 'POWER',
  'MOD', 'LOWER', 'UPPER', 'TRIM', 'LEN', 'LENGTH', 'CONCAT', 'CONCATENATE', 'LEFT', 'RIGHT',
  'MID', 'SUBSTRING', 'COALESCE', 'IFNULL', 'TEXT',
]);

interface Token {
  kind: 'number' | 'string' | 'word' | 'op';
  value: string;
}

function tokenize(source: string): Token[] {
  const text = source.trim().replace(/^=/, '');
  const tokens: Token[] = [];
  let i = 0;
  while (i < text.length) {
    const char = text[i];
    if (/\s/.test(char)) {
      i += 1;
      continue;
    }
    if (/[0-9]/.test(char) || (char === '.' && /[0-9]/.test(text[i + 1] ?? ''))) {
      const match = /^\d+(?:\.\d*)?|\.\d+/.exec(text.slice(i));
      if (!match) throw new FormulaError('bad number');
      tokens.push({ kind: 'number', value: match[0] });
      i += match[0].length;
      continue;
    }
    if (char === '"' || char === "'") {
      const quote = char;
      i += 1;
      let value = '';
      while (i < text.length) {
        if (text[i] === quote) {
          if (text[i + 1] === quote) {
            value += quote;
            i += 2;
            continue;
          }
          i += 1;
          break;
        }
        value += text[i];
        i += 1;
      }
      tokens.push({ kind: 'string', value });
      continue;
    }
    const two = text.slice(i, i + 2);
    if (['<=', '>=', '<>', '!='].includes(two)) {
      tokens.push({ kind: 'op', value: two === '!=' ? '<>' : two });
      i += 2;
      continue;
    }
    if ('+-*/%^&<>=(),'.includes(char)) {
      tokens.push({ kind: 'op', value: char });
      i += 1;
      continue;
    }
    if (/[A-Za-z_$]/.test(char)) {
      const match = /^[A-Za-z_$][A-Za-z0-9_$]*/.exec(text.slice(i));
      if (!match) throw new FormulaError('bad reference');
      tokens.push({ kind: 'word', value: match[0] });
      i += match[0].length;
      continue;
    }
    throw new FormulaError(`Неподдерживаемый символ: ${char}`);
  }
  return tokens;
}

class Parser {
  private pos = 0;

  constructor(private readonly tokens: Token[]) {}

  private peek(): Token | undefined {
    return this.tokens[this.pos];
  }

  private take(): Token {
    const token = this.tokens[this.pos];
    if (!token) throw new FormulaError('Формула обрывается');
    this.pos += 1;
    return token;
  }

  private expect(value: string): void {
    if (this.take().value !== value) throw new FormulaError(`Ожидалось ${value}`);
  }

  parse(): Node {
    if (!this.tokens.length) throw new FormulaError('Пустая формула');
    const node = this.comparison();
    if (this.peek()) throw new FormulaError('Лишний фрагмент формулы');
    return node;
  }

  private comparison(): Node {
    let node = this.concat();
    const token = this.peek();
    if (token?.kind === 'op' && ['=', '<>', '<', '<=', '>', '>='].includes(token.value)) {
      this.pos += 1;
      node = { kind: 'binary', op: token.value, left: node, right: this.concat() };
    }
    return node;
  }

  private concat(): Node {
    let node = this.additive();
    while (this.peek()?.value === '&') {
      this.pos += 1;
      node = { kind: 'binary', op: '&', left: node, right: this.additive() };
    }
    return node;
  }

  private additive(): Node {
    let node = this.multiplicative();
    while (['+', '-'].includes(this.peek()?.value ?? '')) {
      const op = this.take().value;
      node = { kind: 'binary', op, left: node, right: this.multiplicative() };
    }
    return node;
  }

  private multiplicative(): Node {
    let node = this.unary();
    while (['*', '/', '%'].includes(this.peek()?.value ?? '')) {
      const op = this.take().value;
      node = { kind: 'binary', op, left: node, right: this.unary() };
    }
    return node;
  }

  private unary(): Node {
    const token = this.peek();
    if (token?.kind === 'op' && (token.value === '+' || token.value === '-')) {
      this.pos += 1;
      return token.value === '-' ? { kind: 'neg', node: this.unary() } : this.unary();
    }
    return this.power();
  }

  private power(): Node {
    const node = this.primary();
    if (this.peek()?.value === '^') {
      this.pos += 1;
      return { kind: 'binary', op: '^', left: node, right: this.unary() };
    }
    return node;
  }

  private primary(): Node {
    const token = this.take();
    if (token.kind === 'number') return { kind: 'number', value: Number(token.value) };
    if (token.kind === 'string') return { kind: 'string', value: token.value };
    if (token.kind === 'word') {
      if (this.peek()?.value === '(') {
        this.pos += 1;
        const args: Node[] = [];
        if (this.peek()?.value !== ')') {
          args.push(this.comparison());
          while (this.peek()?.value === ',') {
            this.pos += 1;
            args.push(this.comparison());
          }
        }
        this.expect(')');
        const name = token.value.toUpperCase();
        if (!FUNCTIONS.has(name)) throw new FormulaError(`Функция ${name} не поддерживается`);
        return { kind: 'call', name, args };
      }
      return { kind: 'ref', ref: token.value };
    }
    if (token.value === '(') {
      const node = this.comparison();
      this.expect(')');
      return node;
    }
    throw new FormulaError('Неожиданный фрагмент формулы');
  }
}

function columnIndex(letters: string): number {
  let index = 0;
  for (const char of letters.toUpperCase()) index = index * 26 + (char.charCodeAt(0) - 64);
  return index - 1;
}

function isNull(value: unknown): boolean {
  return value === null || value === undefined;
}

/** Numbers follow PostgreSQL: NULL stays NULL, empty text is NULL, bad text is NULL. */
function toNumber(value: unknown): number | null {
  if (isNull(value)) return null;
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'boolean') return value ? 1 : 0;
  const text = String(value).trim().replace(/\s/g, '').replace(',', '.');
  if (text === '') return null;
  const parsed = Number(text);
  return Number.isFinite(parsed) ? parsed : null;
}

function toText(value: unknown): string | null {
  if (isNull(value)) return null;
  if (typeof value === 'boolean') return value ? 'TRUE' : 'FALSE';
  return String(value);
}

/** SQL three-valued truthiness: NULL and empty are unknown. */
function sqlBool(value: unknown): boolean | null {
  if (isNull(value) || value === '') return null;
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value !== 0;
  const text = String(value).trim().toLowerCase();
  if (text === 'false' || text === 'f' || text === '0') return false;
  return true;
}

/**
 * ROUND with PostgreSQL/Excel semantics: halves go away from zero, so ROUND(-1.5) is -2.
 * The epsilon compensates for binary representations of decimal halves such as 1.005.
 */
function roundHalfAway(value: number, digits: number): number {
  const clamped = Math.max(-15, Math.min(15, Math.trunc(digits)));
  const factor = 10 ** clamped;
  const scaled = value * factor;
  const magnitude = Math.abs(scaled);
  const rounded = Math.round(magnitude + magnitude * 1e-15);
  return (scaled < 0 ? -rounded : rounded) / factor;
}

function evaluateNode(node: Node, ctx: EvalContext): unknown {
  switch (node.kind) {
    case 'number':
      return node.value;
    case 'string':
      return node.value;
    case 'ref': {
      const cell = CELL.exec(node.ref);
      if (cell) {
        const row = Number(cell[2]);
        if (row !== 1) throw new FormulaError('Ссылки на другие строки не поддерживаются');
        const index = columnIndex(cell[1]);
        if (index < 0 || index >= ctx.values.length) throw new FormulaError('Ссылка вне таблицы');
        return ctx.values[index];
      }
      const lowered = node.ref.toLowerCase();
      const index = ctx.values.findIndex((_, i) => `c${i + 1}` === lowered);
      if (index >= 0) return ctx.values[index];
      throw new FormulaError(`Неизвестный столбец ${node.ref}`);
    }
    case 'neg': {
      const value = toNumber(evaluateNode(node.node, ctx));
      return value === null ? null : -value;
    }
    case 'binary': {
      const left = evaluateNode(node.left, ctx);
      const right = evaluateNode(node.right, ctx);
      if (node.op === '&') {
        const a = toText(left);
        const b = toText(right);
        return a === null || b === null ? null : a + b;
      }
      if (node.op === '=' || node.op === '<>') {
        const a = toText(left);
        const b = toText(right);
        if (a === null || b === null) return null;
        return node.op === '=' ? a === b : a !== b;
      }
      const a = toNumber(left);
      const b = toNumber(right);
      if (a === null || b === null) return null;
      switch (node.op) {
        case '+':
          return a + b;
        case '-':
          return a - b;
        case '*':
          return a * b;
        case '/':
          return b === 0 ? null : a / b;
        case '%':
          return b === 0 ? null : a % b;
        case '^':
          return a ** b;
        case '<':
          return a < b;
        case '<=':
          return a <= b;
        case '>':
          return a > b;
        case '>=':
          return a >= b;
        default:
          throw new FormulaError('Неизвестный оператор');
      }
    }
    case 'call':
      return evaluateCall(node, ctx);
  }
}

function args(node: Node, ctx: EvalContext): unknown[] {
  return node.kind === 'call' ? node.args.map((arg) => evaluateNode(arg, ctx)) : [];
}

function evaluateCall(node: Node & { kind: 'call' }, ctx: EvalContext): unknown {
  const values = args(node, ctx);
  const num = values.map(toNumber);
  const text = values.map(toText);
  const nullArg = (index: number) => num[index] === null;
  switch (node.name) {
    case 'IF': {
      const condition = sqlBool(values[0]);
      return condition === true ? values[1] : values.length > 2 ? values[2] : null;
    }
    case 'AND': {
      const states = values.map(sqlBool);
      if (states.includes(false)) return false;
      return states.includes(null) ? null : true;
    }
    case 'OR': {
      const states = values.map(sqlBool);
      if (states.includes(true)) return true;
      return states.includes(null) ? null : false;
    }
    case 'NOT': {
      const state = sqlBool(values[0]);
      return state === null ? null : !state;
    }
    case 'ROUND':
      if (nullArg(0) || (values.length > 1 && nullArg(1))) return null;
      return roundHalfAway(
        num[0] as number,
        values.length > 1 ? (num[1] as number) : 0,
      );
    case 'ABS':
      return nullArg(0) ? null : Math.abs(num[0] as number);
    case 'CEIL':
    case 'CEILING':
      return nullArg(0) ? null : Math.ceil(num[0] as number);
    case 'FLOOR':
      return nullArg(0) ? null : Math.floor(num[0] as number);
    case 'SQRT':
      if (nullArg(0)) return null;
      return (num[0] as number) < 0 ? null : Math.sqrt(num[0] as number);
    case 'POWER':
      return nullArg(0) || nullArg(1) ? null : (num[0] as number) ** (num[1] as number);
    case 'MOD':
      return nullArg(0) || nullArg(1) || num[1] === 0
        ? null
        : (num[0] as number) % (num[1] as number);
    case 'LOWER':
      return text[0] === null ? null : text[0].toLowerCase();
    case 'UPPER':
      return text[0] === null ? null : text[0].toUpperCase();
    case 'TRIM':
      return text[0] === null ? null : text[0].trim();
    case 'LEN':
    case 'LENGTH':
      // PostgreSQL counts characters, JavaScript length counts UTF-16 units.
      return text[0] === null ? null : Array.from(text[0]).length;
    case 'CONCAT':
    case 'CONCATENATE':
      // The view renders CONCAT as SQL ||, which is NULL when any argument is NULL.
      return text.some((part) => part === null) ? null : text.join('');
    case 'LEFT':
    case 'RIGHT':
    case 'MID':
    case 'SUBSTRING': {
      if (text[0] === null || nullArg(1)) return null;
      const chars = Array.from(text[0]);
      const count = Math.trunc(num[1] as number);
      if (node.name === 'LEFT') {
        // PostgreSQL: a negative count drops that many characters from the right.
        const take = count >= 0 ? count : Math.max(0, chars.length + count);
        return chars.slice(0, take).join('');
      }
      if (node.name === 'RIGHT') {
        // Zero is empty; a negative count drops characters from the left.
        if (count === 0) return '';
        return chars.slice(-count).join('');
      }
      if (values.length > 2 && nullArg(2)) return null;
      const start = Math.max(0, count - 1);
      const length = values.length > 2 ? Math.max(0, Math.trunc(num[2] as number)) : undefined;
      return length === undefined
        ? chars.slice(start).join('')
        : chars.slice(start, start + length).join('');
    }
    case 'COALESCE':
    case 'IFNULL': {
      const found = values.find((value) => !isNull(value));
      return found === undefined ? null : found;
    }
    case 'TEXT':
      return text[0];
    default:
      throw new FormulaError('Функция не поддерживается');
  }
}

/** Evaluate a row formula; null when it cannot be computed. */
export function evaluateFormula(formula: string, ctx: EvalContext): unknown {
  try {
    return evaluateNode(new Parser(tokenize(formula)).parse(), ctx);
  } catch {
    return null;
  }
}