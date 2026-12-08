import type { IStyleData } from '@univerjs/core';

export type Role = 'owner' | 'editor' | 'viewer';

export interface User {
  id: string;
  email: string;
  name: string;
}

export interface Workspace {
  id: string;
  name: string;
  icon: string;
  is_personal: boolean;
  role: Role;
}

export interface WorkbookItem {
  id: string;
  title: string;
  workspace_id: string;
  workspace_name: string;
  owner_name: string;
  updated_at: string;
  role: Role;
  favorite: boolean;
  viewed_at: string | null;
}

export interface WorkbookDetail {
  id: string;
  title: string;
  workspace_id: string;
  workspace_name: string;
  role: Role;
  favorite: boolean;
  // Incremented on every save; sent back as base_rev to detect concurrent saves.
  rev: number;
  saved_at: string;
  saved_by: string | null;
  saved_by_id: string | null;
  // Univer IWorkbookData
  snapshot: Record<string, unknown>;
  updated_at: string;
}

export interface SaveResult {
  rev: number;
  saved_at: string;
}

/** Body of a 409 response to a save: someone else saved a newer revision. */
export interface SaveConflict {
  message: string;
  rev: number;
  saved_at: string;
  saved_by: string | null;
  saved_by_id: string | null;
}

export interface Share {
  user_id: string;
  email: string;
  name: string;
  role: Role;
  source: 'workspace' | 'share';
}

export interface Version {
  id: string;
  rev: number;
  label: string | null;
  author: string | null;
  created_at: string;
}

export interface DbConnection {
  id: string;
  workspace_id: string;
  name: string;
  host: string;
  port: number;
  database: string;
  username: string;
  sslmode: string;
  read_only: boolean;
  created_at: string;
}

export interface DbConnectionInput {
  workspace_id: string;
  name: string;
  host: string;
  port: number;
  database: string;
  username: string;
  password: string;
  sslmode: string;
  read_only: boolean;
}

export interface DbTable {
  name: string;
  kind: 'table' | 'partitioned' | 'view' | 'materialized_view' | 'foreign';
  estimated_rows: number;
  comment: string | null;
}

export interface DbColumn {
  name: string;
  type: string;
  base_type: string;
  category: string;
  not_null: boolean;
  has_default: boolean;
  is_identity: boolean;
  is_generated: boolean;
  enum_values: string[] | null;
  comment: string | null;
  references: { schema: string; table: string; column: string } | null;
}

export interface DbTableInfo {
  schema: string;
  name: string;
  kind: DbTable['kind'];
  columns: DbColumn[];
  primary_key: string[];
  estimated_rows: number;
  editable: boolean;
  can_update: boolean;
  can_insert: boolean;
  can_delete: boolean;
  read_only_reason: 'connection' | 'not_a_table' | 'no_primary_key' | 'workspace' | null;
}

export type FilterOp =
  | 'eq'
  | 'neq'
  | 'lt'
  | 'lte'
  | 'gt'
  | 'gte'
  | 'contains'
  | 'not_contains'
  | 'starts_with'
  | 'is_null'
  | 'not_null';

export interface RowsRequest {
  offset: number;
  limit: number;
  filters: Array<{ column: string; op: FilterOp; value?: string | null }>;
  sort: Array<{ column: string; desc: boolean }>;
  /** Count the matching rows (default true); later blocks reuse the first block's count. */
  count?: boolean;
}

export type ExportFormat = 'xlsx' | 'csv' | 'json';

export interface TableExport {
  blob: Blob;
  rows: number;
  /** The table had more rows than one export holds; the file has the first `rows`. */
  truncated: boolean;
}

export interface RowsPage {
  rows: Array<Array<string | null>>;
  total: number;
  total_exact: boolean;
}

export type RowKey = Record<string, string | null>;

export interface DbCellFormat {
  row_key: string;
  column_name: string;
  style: IStyleData | null;
}

export interface DbChanges {
  updates: Array<{ pk: RowKey; values: Record<string, string | null>; expected: Record<string, string | null> }>;
  inserts: Array<{ values: Record<string, string | null> }>;
  deletes: Array<{ pk: RowKey; expected: Record<string, string | null> }>;
}

/** Error detail of a failed change batch: which statement failed. */
export interface DbChangeError {
  message?: string;
  sqlstate?: string;
  op?: 'update' | 'insert' | 'delete';
  index?: number;
  pk?: RowKey;
}

export interface QueryResult {
  columns: Array<{ name: string; type: string }>;
  rows: unknown[][];
  truncated: boolean;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public detail?: unknown,
  ) {
    super(message);
  }
}

const FIELD_LABELS: Record<string, string> = {
  port: 'Порт',
  host: 'Хост',
  database: 'База данных',
  username: 'Пользователь',
  name: 'Название',
  email: 'Email',
  password: 'Пароль',
  title: 'Название',
  sql: 'SQL',
};

// Server messages are English; the interface is Russian.
const MESSAGES: Record<string, string> = {
  'Cannot change your own role': 'Нельзя изменить собственную роль.',
  'Cannot remove yourself': 'Нельзя удалить себя из пространства.',
  'Cannot share with yourself': 'Нельзя открыть доступ самому себе.',
  'Connection is read-only': 'Подключение только для чтения.',
  'Connection not found': 'Подключение не найдено.',
  'Database is busy or not responding, try again': 'База данных занята или не отвечает. Повторите попытку.',
  'Email already registered': 'Этот email уже зарегистрирован.',
  'File is too large': 'Файл слишком большой.',
  'File is not a valid XLSX workbook': 'Файл не является книгой Excel (.xlsx).',
  'Insufficient permissions': 'Недостаточно прав.',
  'Invalid email or password': 'Неверный email или пароль.',
  'No changes': 'Нет изменений для сохранения.',
  'Not authenticated': 'Сессия истекла. Войдите снова.',
  'Only tables with a primary key can be edited': 'Редактировать можно только таблицы с первичным ключом.',
  'Personal workspace cannot be shared': 'Личным пространством нельзя поделиться.',
  'Primary key values cannot be NULL': 'Первичный ключ не может быть пустым.',
  'Query timed out': 'Запрос выполнялся слишком долго и был прерван.',
  'Row key must contain exactly the primary key columns': 'Строку не удалось определить по первичному ключу.',
  'Row was changed or deleted by someone else': 'Строку изменили или удалили, пока вы её редактировали.',
  'Snapshot cannot be exported': 'Не удалось выгрузить таблицу.',
  'Snapshot has no sheets': 'В книге нет листов.',
  'The statement returns no rows; only queries are allowed here': 'Здесь можно выполнять только запросы, которые возвращают строки (SELECT).',
  'Unsupported CSV encoding': 'Неподдерживаемая кодировка CSV: сохраните файл в UTF-8 или Windows-1251.',
  'Use .xlsx or .csv': 'Поддерживаются файлы .xlsx и .csv.',
  'User not found': 'Пользователь с таким email не найден.',
  'Version not found': 'Версия не найдена.',
  'Workbook has no worksheets': 'В книге нет листов.',
  'Workbook not found': 'Таблица не найдена.',
  'Workspace not found': 'Рабочее пространство не найдено.',
  'Connections to private network addresses are disabled': 'Подключения к адресам частной сети запрещены.',
};

const PATTERNS: Array<[RegExp, (m: RegExpExecArray) => string]> = [
  [/^Unknown column '(.+)'$/, (m) => `Неизвестный столбец «${m[1]}».`],
  [/^Column '(.+)' is generated and cannot be written$/, (m) => `Столбец «${m[1]}» вычисляемый, его нельзя изменить.`],
  [/^Filter \w+ on '(.+)' needs a value$/, (m) => `Для фильтра по столбцу «${m[1]}» нужно значение.`],
  [/^Table (.+) not found$/, (m) => `Таблица ${m[1]} не найдена.`],
  [/^The database role has no (\w+) privilege on this table$/, (m) => `У роли базы данных нет права ${m[1]} на эту таблицу.`],
  [/^Cannot resolve host '(.+)'$/, (m) => `Не удалось найти хост «${m[1]}».`],
  [/^Cannot connect: (.*)$/s, (m) => `Не удалось подключиться к базе данных${m[1] ? `: ${m[1]}` : '.'}`],
  [/^Too many cells, the limit is (\d+)$/, (m) => `Слишком много ячеек: допускается не больше ${Number(m[1]).toLocaleString('ru-RU')}.`],
  [/^Workbook is too large, the limit is (\d+) cells$/, (m) => `Книга слишком большая: допускается не больше ${Number(m[1]).toLocaleString('ru-RU')} ячеек.`],
  [/^Malformed CSV/, () => 'Файл CSV повреждён или содержит слишком длинное поле.'],
  [/^permission denied/, (m) => `Недостаточно прав в базе данных: ${m.input}`],
  [/read-only transaction/, () => 'Подключение только для чтения.'],
];

// PostgreSQL errors of the user's database, by SQLSTATE. The server's own text follows:
// it names the constraint, column or key.
const SQLSTATES: Record<string, string> = {
  '23505': 'Такое значение уже есть',
  '23503': 'Нет связанной записи в другой таблице',
  '23502': 'Обязательное поле не заполнено',
  '23514': 'Значение не проходит проверку',
  '22001': 'Значение длиннее, чем допускает столбец',
  '22003': 'Число вне допустимого диапазона',
  '22P02': 'Неверный формат значения',
  '22007': 'Неверный формат даты или времени',
  '22008': 'Дата или время вне допустимого диапазона',
  '40001': 'Конфликт с другой транзакцией, повторите попытку',
  '40P01': 'Конфликт с другой транзакцией, повторите попытку',
  '42601': 'Синтаксическая ошибка в SQL',
  '42P01': 'Таблица не найдена',
  '42703': 'Столбец не найден',
  '42501': 'Недостаточно прав в базе данных',
  '25006': 'Подключение только для чтения',
  '57014': 'Запрос прерван по таймауту',
};

function translate(text: string): string {
  const exact = MESSAGES[text];
  if (exact) return exact;
  for (const [pattern, render] of PATTERNS) {
    const match = pattern.exec(text);
    if (match) return render(match);
  }
  return text;
}

export function errorMessage(status: number, detail: unknown): string {
  if (typeof detail === 'string') {
    // Not an API answer (a proxy page, a crash): its text means nothing to the user.
    if (/^\s*</.test(detail) || (status >= 500 && !detail.trim())) {
      return status >= 502 && status <= 504
        ? 'Сервер временно недоступен. Повторите попытку через минуту.'
        : `Ошибка сервера (${status}). Повторите попытку.`;
    }
    if (status === 413) return MESSAGES['File is too large'];
    return translate(detail);
  }
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const { message, sqlstate } = detail as { message: unknown; sqlstate?: string };
    const summary = sqlstate ? SQLSTATES[sqlstate] : undefined;
    return summary ? `${summary}. ${String(message)}` : translate(String(message));
  }
  if (Array.isArray(detail) && detail[0]?.loc) {
    // FastAPI validation error: name the offending field instead of showing the raw message.
    const field = detail[0].loc[detail[0].loc.length - 1];
    return `Некорректное значение поля «${FIELD_LABELS[field] ?? field}»`;
  }
  return status >= 500 ? `Ошибка сервера (${status}). Повторите попытку.` : `Ошибка ${status}`;
}

/** Fired when a request is rejected for an expired or missing session. */
export const UNAUTHORIZED_EVENT = 'thule:unauthorized';

const OFFLINE = 'Нет связи с сервером. Проверьте подключение к сети и повторите попытку.';

async function send(method: string, path: string, body?: unknown): Promise<Response> {
  const init: RequestInit = { method, credentials: 'same-origin', headers: {} };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    (init.headers as Record<string, string>)['Content-Type'] = 'application/json';
  }
  try {
    return await fetch(`/api${path}`, init);
  } catch {
    throw new ApiError(0, OFFLINE);
  }
}

async function readBody(response: Response): Promise<unknown> {
  return response.headers.get('content-type')?.includes('application/json') ? response.json() : response.text();
}

function failure(response: Response, path: string, data: unknown): ApiError {
  if (response.status === 401 && !path.startsWith('/auth/')) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  const detail = typeof data === 'object' && data ? (data as { detail?: unknown }).detail : data;
  return new ApiError(response.status, errorMessage(response.status, detail), detail);
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const response = await send(method, path, body);
  if (response.status === 204) return undefined as T;
  const data = await readBody(response);
  if (!response.ok) throw failure(response, path, data);
  return data as T;
}

/** A file from an export endpoint, with the row count the server reports. */
async function download(path: string, body: unknown): Promise<TableExport> {
  const response = await send('POST', path, body);
  if (!response.ok) throw failure(response, path, await readBody(response));
  let blob: Blob;
  try {
    blob = await response.blob();
  } catch {
    throw new ApiError(0, 'Загрузка файла прервалась. Повторите попытку.');
  }
  return {
    blob,
    rows: Number(response.headers.get('X-Export-Rows') ?? 0),
    truncated: response.headers.get('X-Export-Truncated') === 'true',
  };
}

const enc = encodeURIComponent;

function query(params: Record<string, string | number | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

export const api = {
  me: () => request<User>('GET', '/auth/me'),
  login: (email: string, password: string) =>
    request<User>('POST', '/auth/login', { email, password }),
  register: (email: string, name: string, password: string) =>
    request<User>('POST', '/auth/register', { email, name, password }),
  logout: () => request<void>('POST', '/auth/logout'),

  workspaces: () => request<Workspace[]>('GET', '/workspaces'),
  createWorkspace: (name: string, icon = 'folder') =>
    request<Workspace>('POST', '/workspaces', { name, icon }),
  updateWorkspace: (id: string, name: string, icon: string) =>
    request<Workspace>('PATCH', `/workspaces/${id}`, { name, icon }),
  deleteWorkspace: (id: string) => request<void>('DELETE', `/workspaces/${id}`),

  workbooks: (params: { view?: string; workspace_id?: string; q?: string }) =>
    request<WorkbookItem[]>('GET', `/workbooks${query(params)}`),
  createWorkbook: (workspace_id: string, title: string, template: 'blank' | 'finance') =>
    request<WorkbookDetail>('POST', '/workbooks', { workspace_id, title, template }),
  workbook: (id: string) => request<WorkbookDetail>('GET', `/workbooks/${id}`),
  updateWorkbook: (id: string, patch: { title?: string; workspace_id?: string }) =>
    request<WorkbookDetail>('PATCH', `/workbooks/${id}`, patch),
  deleteWorkbook: (id: string) => request<void>('DELETE', `/workbooks/${id}`),
  setFavorite: (id: string, favorite: boolean) =>
    request<void>(favorite ? 'PUT' : 'DELETE', `/workbooks/${id}/favorite`),
  saveSnapshot: (id: string, baseRev: number, snapshot: unknown, force = false) =>
    request<SaveResult>('PUT', `/workbooks/${id}/snapshot`, { base_rev: baseRev, snapshot, force }),
  shares: (id: string) => request<Share[]>('GET', `/workbooks/${id}/shares`),
  share: (id: string, email: string, role: 'viewer' | 'editor') =>
    request<Share>('PUT', `/workbooks/${id}/shares`, { email, role }),
  unshare: (id: string, userId: string) => request<void>('DELETE', `/workbooks/${id}/shares/${userId}`),
  versions: (id: string) => request<Version[]>('GET', `/workbooks/${id}/versions`),
  createVersion: (id: string, label: string | null) =>
    request<Version>('POST', `/workbooks/${id}/versions`, { label }),
  restoreVersion: (id: string, versionId: string) =>
    request<SaveResult>('POST', `/workbooks/${id}/versions/${versionId}/restore`),
  importFile: (workspaceId: string, file: File) => {
    const form = new FormData();
    form.set('workspace_id', workspaceId);
    form.set('file', file);
    return request<{ id: string; title: string }>('POST', '/workbooks/import', form);
  },
  exportFile: async (id: string, format: 'xlsx' | 'csv', snapshot: unknown, sheetId?: string) => {
    const response = await fetch(`/api/workbooks/${id}/export${query({ format, sheet_id: sheetId })}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ snapshot }),
    });
    if (!response.ok) throw new ApiError(response.status, 'Не удалось экспортировать файл');
    return response.blob();
  },

  connections: (workspace_id?: string) =>
    request<DbConnection[]>('GET', `/connections${query({ workspace_id })}`),
  testConnection: (data: DbConnectionInput) =>
    request<{ ok: boolean; server_version?: string; error?: string }>('POST', '/connections/test', data),
  testSavedConnection: (id: string) =>
    request<{ ok: boolean; server_version?: string; error?: string }>('POST', `/connections/${id}/test`),
  createConnection: (data: DbConnectionInput) => request<DbConnection>('POST', '/connections', data),
  updateConnection: (id: string, data: Partial<Omit<DbConnectionInput, 'password'>> & { password?: string | null }) =>
    request<DbConnection>('PATCH', `/connections/${id}`, data),
  deleteConnection: (id: string) => request<void>('DELETE', `/connections/${id}`),
  schemas: (id: string) => request<string[]>('GET', `/connections/${id}/schemas`),
  tables: (id: string, schema: string) =>
    request<DbTable[]>('GET', `/connections/${id}/schemas/${enc(schema)}/tables`),
  table: (id: string, schema: string, table: string) =>
    request<DbTableInfo>('GET', `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}`),
  rows: (id: string, schema: string, table: string, body: RowsRequest) =>
    request<RowsPage>('POST', `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/rows`, body),
  /** All rows for these filters and sort, as a file; the server builds it before answering. */
  exportTable: (
    id: string,
    schema: string,
    table: string,
    format: ExportFormat,
    body: Pick<RowsRequest, 'filters' | 'sort'>,
  ) => download(`/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/export${query({ format })}`, body),
  tableFormats: (id: string, schema: string, table: string, row_keys: string[]) =>
    request<DbCellFormat[]>(
      'POST',
      `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/formats/read`,
      { row_keys },
    ),
  saveTableFormats: (id: string, schema: string, table: string, cells: DbCellFormat[], import_legacy = false) =>
    request<void>(
      'PATCH',
      `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/formats`,
      { cells, import_legacy },
    ),
  updateRows: (
    id: string,
    schema: string,
    table: string,
    changes: Array<{
      pk: Record<string, string | null>;
      values: Record<string, string | null>;
      expected?: Record<string, string | null>;
    }>,
  ) =>
    request<{ rows: Array<Array<string | null>> }>(
      'PATCH',
      `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/rows`,
      { changes },
    ),
  /** Saves table-editor changes in one transaction: all of them or none. */
  applyChanges: (id: string, schema: string, table: string, changes: DbChanges) =>
    request<{ updated: Array<Array<string | null>>; inserted: Array<Array<string | null>>; deleted: number }>(
      'POST',
      `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/rows/apply`,
      changes,
    ),
  insertRow: (id: string, schema: string, table: string, values: Record<string, string | null>) =>
    request<{ row: Array<string | null> }>(
      'POST',
      `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/rows/insert`,
      { values },
    ),
  deleteRows: (id: string, schema: string, table: string, keys: Array<Record<string, string | null>>) =>
    request<{ deleted: number }>(
      'POST',
      `/connections/${id}/schemas/${enc(schema)}/tables/${enc(table)}/rows/delete`,
      { keys },
    ),
  query: (id: string, sql: string, limit?: number) =>
    request<QueryResult>('POST', `/connections/${id}/query`, { sql, limit }),
  /** Run the query again on the server and get all its rows as a file. */
  exportQuery: (id: string, sql: string, format: ExportFormat) =>
    download(`/connections/${id}/query/export${query({ format })}`, { sql }),
};
