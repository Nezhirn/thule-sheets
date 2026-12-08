import { useQuery } from '@tanstack/react-query';
import clsx from 'clsx';
import {
  ArrowDownAZ,
  ArrowUpAZ,
  Braces,
  Download,
  FileSpreadsheet,
  FileText,
  Filter,
  KeyRound,
  ListPlus,
  Lock,
  Plus,
  RefreshCw,
  Save,
  Trash2,
  Undo2,
  X,
} from 'lucide-react';
import { Popover } from 'radix-ui';
import { type ReactNode, useCallback, useEffect, useRef, useState } from 'react';

import { api, type DbTableInfo, type ExportFormat, type FilterOp, type RowsRequest } from '../api/client';
import {
  Button,
  Input,
  Menu,
  MenuContent,
  MenuItem,
  MenuLabel,
  MenuSeparator,
  MenuTrigger,
  Select,
  Spinner,
  Tooltip,
  useConfirm,
  useToast,
} from '../components/ui';
import { EMPTY_SELECTION, readSelection, type SelectionState } from '../editor/actions';
import { FormulaBar } from '../editor/FormulaBar';
import { useInversion } from '../editor/inversion';
import { Toolbar } from '../editor/Toolbar';
import { bootUniver, focusSheet as focusSheetIn, type FUniver } from '../editor/univer';
import { useAuth } from '../lib/auth';
import { downloadBlob } from '../lib/download';
import { formatNumber, rowsWord } from '../lib/format';
import { useSaveShortcut, useUnsavedGuard } from '../lib/unsaved';
import { DbSheetController, type Query, type SheetState } from './sheetController';

const READ_ONLY_REASONS: Record<NonNullable<DbTableInfo['read_only_reason']>, string> = {
  connection: 'Подключение только для чтения',
  not_a_table: 'Это представление — редактирование недоступно',
  no_primary_key: 'У таблицы нет первичного ключа — редактирование недоступно',
  workspace: 'У вас есть доступ только для чтения',
};

const FILTER_OPS: Array<{ op: FilterOp; label: string; noValue?: boolean }> = [
  { op: 'eq', label: '=' },
  { op: 'neq', label: '≠' },
  { op: 'lt', label: '<' },
  { op: 'lte', label: '≤' },
  { op: 'gt', label: '>' },
  { op: 'gte', label: '≥' },
  { op: 'contains', label: 'содержит' },
  { op: 'not_contains', label: 'не содержит' },
  { op: 'starts_with', label: 'начинается с' },
  { op: 'is_null', label: 'пусто (NULL)', noValue: true },
  { op: 'not_null', label: 'не пусто', noValue: true },
];

const EMPTY_STATE: SheetState = {
  loading: true,
  total: 0,
  totalExact: true,
  truncated: false,
  edited: 0,
  inserted: 0,
  deleted: 0,
  formatsDirty: false,
};

export function DbSheet({ connectionId, schema, table }: { connectionId: string; schema: string; table: string }) {
  const toast = useToast();
  const confirm = useConfirm();
  const userId = useAuth().user?.id;
  // The sheet is rebuilt whenever the table metadata changes, which drops unsaved edits,
  // so it is read once per visit (no cache across visits) and refreshed only by «Обновить».
  const info = useQuery({
    queryKey: ['table', connectionId, schema, table],
    queryFn: () => api.table(connectionId, schema, table),
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const meta = info.data;

  const container = useRef<HTMLDivElement>(null);
  const controller = useRef<DbSheetController | null>(null);
  const [univer, setUniver] = useState<FUniver | null>(null);
  const [state, setState] = useState<SheetState>(EMPTY_STATE);
  const [selection, setSelection] = useState<SelectionState>(EMPTY_SELECTION);
  const [query, setQuery] = useState<Query>({ sort: [], filters: [] });
  // Sort and filters to load when the sheet is (re)built for new metadata.
  const queryRef = useRef(query);
  const [saving, setSaving] = useState(false);
  const [zoom, setZoom] = useState(1);

  const dataDirty = state.edited + state.inserted + state.deleted > 0;
  const dirty = dataDirty || state.formatsDirty;
  const [inverted, toggleInverted] = useInversion(univer);
  useEffect(() => controller.current?.refreshHeaders(), [inverted, univer]);

  useEffect(() => {
    if (!meta || !container.current || !userId) return;
    const handle = bootUniver(container.current, { contextMenu: false, textFormatMarks: false });
    const ctrl = new DbSheetController(handle.api, {
      userId,
      connectionId,
      schema,
      table,
      meta,
      onState: setState,
      onNotice: (message, kind) => toast(message, kind),
    });
    controller.current = ctrl;
    // SelectionChanged is not wired for workbooks created after the first render (Univer 1.2),
    // so follow the selection operation instead.
    let frame = 0;
    const selectionSub = handle.api.addEvent(handle.api.Event.CommandExecuted, () => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        const sheet = handle.api.getActiveWorkbook()?.getActiveSheet();
        if (!sheet) return;
        setSelection(readSelection(handle.api));
        setZoom(sheet.getZoom());
      });
    });
    void ctrl.load(queryRef.current).then(() => setSelection(readSelection(handle.api)));
    setUniver(handle.api);
    return () => {
      selectionSub.dispose();
      cancelAnimationFrame(frame);
      ctrl.dispose();
      controller.current = null;
      setUniver(null);
      handle.dispose();
    };
  }, [meta, connectionId, schema, table, toast, userId]);

  const save = useCallback(async (): Promise<boolean> => {
    const ctrl = controller.current;
    // One save at a time: a second Ctrl+S would send the same new rows again.
    if (!ctrl || ctrl.isSaving) return false;
    setSaving(true);
    try {
      return await ctrl.save();
    } finally {
      setSaving(false);
    }
  }, []);

  const saveShortcut = useCallback(() => {
    if (controller.current?.dirty) void save();
  }, [save]);
  useSaveShortcut(saveShortcut, !!meta && (meta.can_update || meta.can_insert || meta.can_delete));
  const guard = useUnsavedGuard(dirty, save);

  /** Return keyboard focus to the sheet after a toolbar action. */
  function focusSheet() {
    if (container.current) focusSheetIn(container.current);
  }

  async function reload(next: Query = query, refreshMeta = false): Promise<boolean> {
    if (
      dataDirty &&
      !(await confirm({
        title: 'Отменить несохранённые изменения?',
        description: 'Изменённые, добавленные и удалённые строки будут сброшены.',
        confirmLabel: 'Сбросить',
      }))
    ) {
      return false;
    }
    void (async () => {
      if (refreshMeta) {
        const previous = queryRef.current;
        queryRef.current = next;
        const fresh = await info.refetch();
        // New columns or types: the effect rebuilds the sheet and loads `next` itself.
        if (fresh.data && fresh.data !== meta) {
          setQuery(next);
          return;
        }
        queryRef.current = previous;
      }
      const loaded = await controller.current?.load(next);
      if (loaded) {
        queryRef.current = next;
        setQuery(next);
      }
    })();
    return true;
  }

  if (info.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <Spinner />
      </div>
    );
  }
  // A failed refresh keeps the loaded metadata: the sheet and its edits stay on screen.
  if (!meta) {
    return <div className="p-6 text-[13px] text-bad">{(info.error as Error)?.message ?? 'Таблица недоступна'}</div>;
  }

  const editable = meta.can_update || meta.can_insert || meta.can_delete;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2 p-2">
      <div className="flex h-10 shrink-0 items-center gap-2 px-2">
        <div className="min-w-0 truncate">
          <span className="text-fg-muted">{schema}.</span>
          <span className="font-semibold">{table}</span>
        </div>
        <span className="shrink-0 text-[12px] text-fg-muted">
          {state.loading
            ? 'загрузка…'
            : `${state.totalExact ? '' : '≈ '}${formatNumber(state.total)} ${rowsWord(state.total)}${state.truncated ? ' (показан первый миллион)' : ''}`}
        </span>
        {meta.primary_key.length > 0 && (
          <span className="flex shrink-0 items-center gap-1 text-[12px] text-fg-subtle">
            <KeyRound className="size-3.5" /> {meta.primary_key.join(', ')}
          </span>
        )}
        {meta.read_only_reason && (
          // Short, so the table name keeps its room in the header; the reason is in the tooltip.
          <Tooltip label={READ_ONLY_REASONS[meta.read_only_reason]}>
            <span className="flex shrink-0 cursor-default items-center gap-1.5 rounded-md bg-white/[0.04] px-2 py-1 text-[12px] text-fg-muted">
              <Lock className="size-3.5" /> Только чтение
            </span>
          </Tooltip>
        )}

        <div className="ml-auto flex shrink-0 items-center gap-1.5">
          <SortControl meta={meta} query={query} onApply={(sort) => reload({ ...query, sort })} />
          <FilterControl meta={meta} query={query} onApply={(filters) => reload({ ...query, filters })} />
          {meta.can_insert && (
            <Tooltip label="Новые строки вводятся под последней строкой таблицы">
              <Button size="sm" variant="ghost" icon={<ListPlus className="size-4" />} disabled={saving || state.loading} onClick={() => {
                  void controller.current?.focusNewRow().then(focusSheet);
                }}>
                Строка
              </Button>
            </Tooltip>
          )}
          {meta.can_delete && (
            <Tooltip label="Пометить выделенные строки на удаление (повторно — снять пометку)">
              <Button
                size="sm"
                variant="ghost"
                icon={<Trash2 className="size-4" />}
                onClick={() => {
                  controller.current?.toggleDeleteSelection();
                  focusSheet();
                }}
              >
                Удалить строки
              </Button>
            </Tooltip>
          )}
          <Tooltip label="Перечитать таблицу из базы">
            <Button size="sm" variant="ghost" icon={<RefreshCw className="size-4" />} disabled={saving} onClick={() => void reload(query, true)}>
              Обновить
            </Button>
          </Tooltip>
          <ExportMenu connectionId={connectionId} schema={schema} table={table} query={query} unsaved={dirty} />
        </div>
      </div>

      <div className="shrink-0 rounded-2xl bg-white/[0.02] hairline">
        <Toolbar
          api={univer}
          selection={selection}
          readOnly={!editable || saving || state.loading}
          zoom={zoom}
          onZoom={(value) => {
            univer?.getActiveWorkbook()?.getActiveSheet().zoom(value);
            setZoom(value);
          }}
          inverted={inverted}
          onToggleInverted={() => {
            toggleInverted();
            focusSheet();
          }}
          database
        />
      </div>

      <div className="flex shrink-0 items-center gap-2">
        <div className="min-w-0 flex-1">
          <FormulaBar
            api={univer}
            selection={selection}
            readOnly={!editable || saving || state.loading}
            onCommit={(text) => controller.current?.setInput(text)}
          />
        </div>
        {editable && (
          <div className={clsx('flex shrink-0 items-center gap-2', !dirty && 'invisible')}>
            <span className="text-[12px] text-warn">
              {[
                state.edited && `изменено: ${state.edited}`,
                state.inserted && `новых: ${state.inserted}`,
                state.deleted && `к удалению: ${state.deleted}`,
                state.formatsDirty && 'оформление',
              ]
                .filter(Boolean)
                .join(' · ')}
            </span>
            <Button size="sm" variant="ghost" icon={<Undo2 className="size-4" />} disabled={saving || !dataDirty} onClick={() => void reload()}>
              Отменить
            </Button>
            <Button size="sm" variant="primary" icon={<Save className="size-4" />} loading={saving} onClick={() => void save()}>
              Сохранить
            </Button>
          </div>
        )}
      </div>

      <section className="relative flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl bg-[#101016] hairline">
        <div ref={container} className="univer-host min-h-0 flex-1" />
        {state.loading && (
          <div className="absolute inset-0 flex items-center justify-center bg-[#101016]/60">
            <Spinner className="size-6" />
          </div>
        )}
      </section>
      {guard}
    </div>
  );
}

const EXPORT_FORMATS: Array<{ format: ExportFormat; label: string; icon: ReactNode }> = [
  { format: 'xlsx', label: 'Excel', icon: <FileSpreadsheet className="size-4" /> },
  { format: 'csv', label: 'CSV', icon: <FileText className="size-4" /> },
  { format: 'json', label: 'JSON', icon: <Braces className="size-4" /> },
];

/** Download every row of the table (with the applied filters and sort) as a file. */
function ExportMenu({
  connectionId,
  schema,
  table,
  query,
  unsaved,
}: {
  connectionId: string;
  schema: string;
  table: string;
  query: Query;
  unsaved: boolean;
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  async function run(format: ExportFormat) {
    setBusy(true);
    try {
      const result = await api.exportTable(connectionId, schema, table, format, query);
      const name = `${schema === 'public' ? table : `${schema}.${table}`}.${format}`;
      downloadBlob(result.blob, name);
      const count = `${formatNumber(result.rows)} ${rowsWord(result.rows)}`;
      if (result.truncated) {
        toast(`${name}: первые ${count} — больше в один файл не помещается`, 'info');
      } else {
        toast(`${name}: ${count}`, 'success');
      }
    } catch (error) {
      toast((error as Error).message, 'error');
    } finally {
      setBusy(false);
    }
  }

  return (
    <Menu>
      <MenuTrigger asChild>
        <Button size="sm" variant="ghost" icon={<Download className="size-4" />} loading={busy}>
          {busy ? 'Готовим файл…' : 'Экспорт'}
        </Button>
      </MenuTrigger>
      <MenuContent align="end">
        <MenuLabel>Скачать как</MenuLabel>
        {EXPORT_FORMATS.map(({ format, label, icon }) => (
          <MenuItem key={format} icon={icon} shortcut={`.${format}`} onSelect={() => void run(format)}>
            {label}
          </MenuItem>
        ))}
        <MenuSeparator />
        <p className="max-w-[240px] px-2.5 pb-1.5 pt-1 text-[12px] leading-snug text-fg-subtle">
          {query.filters.length ? 'Строки, подходящие под фильтры' : 'Все строки таблицы'}
          {query.sort.length ? ', в текущей сортировке' : ''}.
          {unsaved && ' Несохранённые изменения в файл не попадут.'}
        </p>
      </MenuContent>
    </Menu>
  );
}

function SortControl({
  meta,
  query,
  onApply,
}: {
  meta: DbTableInfo;
  query: Query;
  onApply: (sort: RowsRequest['sort']) => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false);
  const current = query.sort[0];
  const [column, setColumn] = useState(current?.column ?? meta.columns[0]?.name ?? '');

  async function apply(desc: boolean | null) {
    if (await onApply(desc === null ? [] : [{ column, desc }])) setOpen(false);
  }

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger asChild>
        <Button
          size="sm"
          variant={current ? 'secondary' : 'ghost'}
          icon={current?.desc ? <ArrowUpAZ className="size-4" /> : <ArrowDownAZ className="size-4" />}
        >
          {current ? `${current.column} ${current.desc ? '↓' : '↑'}` : 'Сортировка'}
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="end" sideOffset={6} className="glass z-50 w-[280px] rounded-xl p-3 shadow-2xl hairline">
          <div className="mb-2 text-[12px] text-fg-muted">Сортировать по столбцу</div>
          <Select value={column} onChange={(e) => setColumn(e.target.value)}>
            {meta.columns.map((c) => (
              <option key={c.name} value={c.name}>
                {c.name}
              </option>
            ))}
          </Select>
          <div className="mt-3 flex gap-2">
            <Button size="sm" className="flex-1" icon={<ArrowDownAZ className="size-4" />} onClick={() => apply(false)}>
              По возрастанию
            </Button>
            <Button size="sm" className="flex-1" icon={<ArrowUpAZ className="size-4" />} onClick={() => apply(true)}>
              По убыванию
            </Button>
          </div>
          {current && (
            <Button size="sm" variant="ghost" className="mt-2 w-full" onClick={() => apply(null)}>
              Сбросить сортировку
            </Button>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

type Condition = { column: string; op: FilterOp; value: string };

function FilterControl({
  meta,
  query,
  onApply,
}: {
  meta: DbTableInfo;
  query: Query;
  onApply: (filters: RowsRequest['filters']) => Promise<boolean>;
}) {
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<Condition[]>([]);

  useEffect(() => {
    if (!open) return;
    const existing = query.filters.map((f) => ({ column: f.column, op: f.op, value: f.value ?? '' }));
    setRows(existing.length ? existing : [{ column: meta.columns[0]?.name ?? '', op: 'eq', value: '' }]);
  }, [open, query.filters, meta.columns]);

  function update(index: number, patch: Partial<Condition>) {
    setRows(rows.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  }

  async function apply(next: Condition[]) {
    const filters = next
      .filter((row) => row.column)
      .map((row) => {
        const noValue = FILTER_OPS.find((o) => o.op === row.op)?.noValue;
        return { column: row.column, op: row.op, value: noValue ? null : row.value };
      });
    if (await onApply(filters)) setOpen(false);
  }

  const active = query.filters.length;

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger asChild>
        <Button size="sm" variant={active ? 'secondary' : 'ghost'} icon={<Filter className="size-4" />}>
          {active ? `Фильтры: ${active}` : 'Фильтр'}
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="end" sideOffset={6} className="glass z-50 w-[520px] rounded-xl p-3 shadow-2xl hairline">
          <div className="mb-2 text-[12px] text-fg-muted">Показывать строки, где выполняются все условия</div>
          <div className="flex flex-col gap-2">
            {rows.map((row, index) => {
              const noValue = FILTER_OPS.find((o) => o.op === row.op)?.noValue;
              return (
                <div key={index} className="flex items-center gap-2">
                  <Select className="w-[150px]" value={row.column} onChange={(e) => update(index, { column: e.target.value })}>
                    {meta.columns.map((c) => (
                      <option key={c.name} value={c.name}>
                        {c.name}
                      </option>
                    ))}
                  </Select>
                  <Select className="w-[140px]" value={row.op} onChange={(e) => update(index, { op: e.target.value as FilterOp })}>
                    {FILTER_OPS.map((o) => (
                      <option key={o.op} value={o.op}>
                        {o.label}
                      </option>
                    ))}
                  </Select>
                  <Input
                    className={clsx('flex-1', noValue && 'invisible')}
                    value={row.value}
                    placeholder="значение"
                    onChange={(e) => update(index, { value: e.target.value })}
                    onKeyDown={(e) => e.key === 'Enter' && apply(rows)}
                  />
                  <button
                    aria-label="Убрать условие"
                    className="rounded-md p-1 text-fg-subtle hover:bg-hover hover:text-fg"
                    onClick={() => setRows(rows.filter((_, i) => i !== index))}
                  >
                    <X className="size-4" />
                  </button>
                </div>
              );
            })}
          </div>
          <div className="mt-3 flex items-center gap-2">
            <Button
              size="sm"
              variant="ghost"
              icon={<Plus className="size-4" />}
              onClick={() => setRows([...rows, { column: meta.columns[0]?.name ?? '', op: 'eq', value: '' }])}
            >
              Условие
            </Button>
            <div className="ml-auto flex gap-2">
              {active > 0 && (
                <Button size="sm" variant="ghost" onClick={() => apply([])}>
                  Сбросить
                </Button>
              )}
              <Button size="sm" variant="primary" onClick={() => apply(rows)}>
                Применить
              </Button>
            </div>
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
