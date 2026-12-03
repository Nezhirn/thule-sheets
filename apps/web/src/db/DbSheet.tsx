import { useQuery, useQueryClient } from '@tanstack/react-query';
import clsx from 'clsx';
import {
  ArrowDownAZ,
  ArrowUpAZ,
  Filter,
  FunctionSquare,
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
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useNavigate } from 'react-router';

import { api, type DbColumn, type DbTableInfo, type FilterOp, type RowsRequest } from '../api/client';
import {
  Button,
  Dialog,
  Field,
  Input,
  Menu,
  MenuContent,
  MenuItem,
  MenuSeparator,
  MenuTrigger,
  Select,
  Spinner,
  Tooltip,
  useToast,
} from '../components/ui';
import { commands, EMPTY_SELECTION, readSelection, type SelectionState } from '../editor/actions';
import { FormulaBar } from '../editor/FormulaBar';
import { useInversion } from '../editor/inversion';
import { InvertButton, Toolbar } from '../editor/Toolbar';
import { bootUniver, type FUniver } from '../editor/univer';
import { formatNumber } from '../lib/format';
import { useSaveShortcut, useUnsavedGuard } from '../lib/unsaved';
import { DbSheetController, type ComputedColumn, type Query, type SheetState } from './sheetController';

const READ_ONLY_REASONS: Record<NonNullable<DbTableInfo['read_only_reason']>, string> = {
  connection: 'Подключение только для чтения',
  not_a_table: 'Это представление — редактирование недоступно',
  no_primary_key: 'У таблицы нет первичного ключа — редактирование недоступно',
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
};

const VIEW_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,62}$/;

export function DbSheet({ connectionId, schema, table }: { connectionId: string; schema: string; table: string }) {
  const toast = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const info = useQuery({
    queryKey: ['table', connectionId, schema, table],
    queryFn: () => api.table(connectionId, schema, table),
  });
  const meta = info.data;
  // Computed columns are remembered per table, so they survive a reload.
  const computedInfo = useQuery({
    queryKey: ['computed', connectionId, schema, table],
    queryFn: () => api.computedColumns(connectionId, schema, table),
  });

  const container = useRef<HTMLDivElement>(null);
  const controller = useRef<DbSheetController | null>(null);
  const computedRef = useRef<ComputedColumn[]>([]);
  const [univer, setUniver] = useState<FUniver | null>(null);
  const [state, setState] = useState<SheetState>(EMPTY_STATE);
  const [selection, setSelection] = useState<SelectionState>(EMPTY_SELECTION);
  const [query, setQuery] = useState<Query>({ sort: [], filters: [] });
  const [saving, setSaving] = useState(false);
  const [computed, setComputed] = useState<ComputedColumn[]>([]);
  const [computedDraft, setComputedDraft] = useState<ComputedColumn[]>([]);
  const [dialog, setDialog] = useState<null | 'computed' | 'view'>(null);
  const [viewName, setViewName] = useState('');
  const [viewError, setViewError] = useState('');

  const dirty = state.edited + state.inserted + state.deleted > 0;
  const [inverted, toggleInverted] = useInversion(univer);

  useEffect(() => {
    if (!meta || !container.current || computedInfo.status === 'pending') return;
    const saved = computedInfo.data ?? [];
    computedRef.current = saved;
    setComputed(saved);
    const handle = bootUniver(container.current, { contextMenu: false, textFormatMarks: false });
    const ctrl = new DbSheetController(handle.api, {
      connectionId,
      schema,
      table,
      meta,
      computed: saved,
      onState: setState,
      onNotice: (message, kind) => toast(message, kind),
    });
    controller.current = ctrl;
    // SelectionChanged is not wired for workbooks created after the first render (Univer 1.2),
    // so follow the selection operation instead.
    const selectionSub = handle.api.addEvent(handle.api.Event.CommandExecuted, (event) => {
      if (event.id === 'sheet.operation.set-selections') setSelection(readSelection(handle.api));
    });
    void ctrl.load({ sort: [], filters: [] }).then(() => setSelection(readSelection(handle.api)));
    setUniver(handle.api);
    return () => {
      selectionSub.dispose();
      ctrl.dispose();
      controller.current = null;
      setUniver(null);
      // Univer schedules work after dispose in StrictMode remounts; defer the teardown.
      window.setTimeout(() => handle.dispose(), 0);
    };
  }, [meta, connectionId, schema, table, computedInfo.status, toast]);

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
    requestAnimationFrame(() => {
      const host = container.current;
      // Univer reads keystrokes from its hidden cell editor element.
      const editor =
        host?.querySelector<HTMLElement>('[data-u-comp="editor"][id*="INTERNAL_EDITOR"]') ??
        host?.querySelector<HTMLElement>('[data-u-comp="editor"]');
      editor?.focus();
    });
  }

  function reload(next: Query = query) {
    if (dirty && !window.confirm('Несохранённые изменения будут потеряны. Продолжить?')) return false;
    setQuery(next);
    void controller.current?.load(next);
    return true;
  }

  function setZoom(value: number) {
    univer?.getActiveWorkbook()?.getActiveSheet()?.zoom(value);
    focusSheet();
  }

  function openComputed() {
    setComputedDraft(computed.length ? computed.map((c) => ({ ...c })) : [{ name: '', formula: '=' }]);
    setDialog('computed');
  }

  async function applyComputed() {
    const cleaned = computedDraft
      .map((column) => ({ name: column.name.trim(), formula: column.formula.trim() }))
      .filter((column) => column.name && column.formula && column.formula !== '=');
    const names = new Set<string>();
    for (const column of cleaned) {
      if (!VIEW_NAME.test(column.name)) {
        toast('Имя вычисляемого столбца: латиница, цифры и _, до 63 символов.', 'error');
        return;
      }
      if (meta?.columns.some((c: DbColumn) => c.name === column.name) || names.has(column.name)) {
        toast(`Столбец «${column.name}» уже существует.`, 'error');
        return;
      }
      names.add(column.name);
    }
    if (dirty && !window.confirm('Несохранённые изменения будут потеряны. Продолжить?')) return;
    try {
      await api.saveComputedColumns(connectionId, schema, table, cleaned);
    } catch (error) {
      toast((error as Error).message, 'error');
      return;
    }
    computedRef.current = cleaned;
    setComputed(cleaned);
    queryClient.setQueryData(['computed', connectionId, schema, table], cleaned);
    setDialog(null);
    if (controller.current) await controller.current.setComputed(cleaned);
    focusSheet();
  }

  function openView() {
    if (!computed.length) {
      toast('Сначала добавьте вычисляемые столбцы.', 'error');
      return;
    }
    setViewName(`${table}_view`.slice(0, 63));
    setViewError('');
    setDialog('view');
  }

  async function createView() {
    if (!VIEW_NAME.test(viewName)) {
      setViewError('Имя: латиница, цифры и _, до 63 символов.');
      return;
    }
    if (dirty) {
      setViewError('Сначала сохраните изменения данных.');
      return;
    }
    try {
      await api.createView(connectionId, schema, table, {
        name: viewName,
        columns: computed.map((column) => ({ name: column.name, formula: column.formula })),
      });
      void queryClient.invalidateQueries({ queryKey: ['tables', connectionId, schema] });
      toast(`Представление ${schema}.${viewName} создано.`, 'success');
      setDialog(null);
      navigate(`/db/${connectionId}/t/${encodeURIComponent(schema)}/${encodeURIComponent(viewName)}`);
    } catch (error) {
      setViewError((error as Error).message);
    }
  }

  if (info.isLoading) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <Spinner />
      </div>
    );
  }
  if (info.isError || !meta) {
    return <div className="p-6 text-[13px] text-bad">{(info.error as Error)?.message ?? 'Таблица недоступна'}</div>;
  }

  const editable = meta.can_update || meta.can_insert || meta.can_delete;
  const run = (fn: (api: FUniver) => void) => () => univer && fn(univer);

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
            : `${state.totalExact ? '' : '≈ '}${formatNumber(state.total)} строк${state.truncated ? ' (показан первый миллион)' : ''}`}
        </span>
        {meta.primary_key.length > 0 && (
          <span className="flex shrink-0 items-center gap-1 text-[12px] text-fg-subtle">
            <KeyRound className="size-3.5" /> {meta.primary_key.join(', ')}
          </span>
        )}
        {meta.read_only_reason && (
          <span className="flex shrink-0 items-center gap-1.5 rounded-md bg-white/[0.04] px-2 py-1 text-[12px] text-fg-muted">
            <Lock className="size-3.5" /> {READ_ONLY_REASONS[meta.read_only_reason]}
          </span>
        )}

        <div className="ml-auto flex shrink-0 items-center gap-1.5">
          <SortControl meta={meta} query={query} onApply={(sort) => reload({ ...query, sort })} />
          <FilterControl meta={meta} query={query} onApply={(filters) => reload({ ...query, filters })} />
          {meta.can_insert && (
            <Tooltip label="Добавить строку под данными">
              <Button size="sm" variant="ghost" icon={<ListPlus className="size-4" />} onClick={() => {
                  void controller.current?.addRow();
                  focusSheet();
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
            <Button size="sm" variant="ghost" icon={<RefreshCw className="size-4" />} disabled={saving} onClick={() => reload()}>
              Обновить
            </Button>
          </Tooltip>
          <InvertButton
            inverted={inverted}
            disabled={!univer}
            onToggle={() => {
              toggleInverted();
              focusSheet();
            }}
          />
        </div>
      </div>

      {/* Menu bar: the same editor commands as a workbook, table structure stays blocked. */}
      <div className="rounded-2xl bg-white/[0.02] hairline">
        <nav className="flex h-10 items-center gap-1 border-b border-line px-3 text-[14px]">
          <TopMenu label="Правка">
            <MenuItem disabled={!univer} onSelect={run(commands.undo)} shortcut="Ctrl+Z">
              Отменить
            </MenuItem>
            <MenuItem disabled={!univer} onSelect={run(commands.redo)} shortcut="Ctrl+Y">
              Повторить
            </MenuItem>
            <MenuSeparator />
            <MenuItem disabled={!univer} onSelect={run(commands.find)} shortcut="Ctrl+F">
              Найти и заменить
            </MenuItem>
            <MenuItem disabled={!editable} onSelect={run(commands.clearContent)} shortcut="Del">
              Очистить содержимое
            </MenuItem>
          </TopMenu>
          <TopMenu label="Вид">
            <MenuItem disabled={!univer} onSelect={run((a) => commands.freezeRows(a, 1))}>
              Закрепить первую строку
            </MenuItem>
            <MenuItem disabled={!univer} onSelect={run(commands.freezeToSelection)}>
              Закрепить до выделенной ячейки
            </MenuItem>
            <MenuItem disabled={!univer} onSelect={run(commands.unfreeze)}>
              Снять закрепление
            </MenuItem>
            <MenuSeparator />
            <MenuItem disabled={!univer} onSelect={run(commands.toggleGridlines)}>
              Показать / скрыть сетку
            </MenuItem>
            <MenuItem onSelect={toggleInverted}>
              {inverted ? 'Показать исходные цвета таблицы' : 'Инвертировать цвета таблицы'}
            </MenuItem>
          </TopMenu>
          <TopMenu label="Формат">
            <MenuItem disabled={!editable} onSelect={run((a) => commands.numberFormat(a, '#,##0 "₽"'))}>
              Рубли
            </MenuItem>
            <MenuItem disabled={!editable} onSelect={run((a) => commands.numberFormat(a, '0%'))}>
              Процент
            </MenuItem>
            <MenuItem disabled={!editable} onSelect={run((a) => commands.numberFormat(a, 'dd.mm.yyyy'))}>
              Дата
            </MenuItem>
            <MenuItem disabled={!editable} onSelect={run((a) => commands.numberFormat(a, '@'))}>
              Текст
            </MenuItem>
            <MenuSeparator />
            <MenuItem disabled={!editable} onSelect={run((a) => commands.wrap(a, true))}>
              Переносить текст
            </MenuItem>
            <MenuItem disabled={!editable} onSelect={run(commands.clearFormat)}>
              Очистить форматирование
            </MenuItem>
          </TopMenu>
          <TopMenu label="Данные">
            <MenuItem disabled={!editable} onSelect={run(commands.sortAsc)}>
              Сортировка А → Я
            </MenuItem>
            <MenuItem disabled={!editable} onSelect={run(commands.sortDesc)}>
              Сортировка Я → А
            </MenuItem>
            <MenuItem disabled={!editable} onSelect={run(commands.toggleFilter)}>
              Создать / убрать фильтр
            </MenuItem>
            <MenuSeparator />
            <MenuItem onSelect={openComputed}>
              <span className="flex items-center gap-2">
                <FunctionSquare className="size-4" /> Вычисляемые столбцы…
              </span>
            </MenuItem>
            <MenuItem disabled={!computed.length || !meta.view_creation} onSelect={openView}>
              Сохранить как представление…
            </MenuItem>
          </TopMenu>
        </nav>
        <Toolbar
          api={univer}
          selection={selection}
          readOnly={!editable}
          zoom={1}
          onZoom={setZoom}
          inverted={inverted}
          onToggleInverted={toggleInverted}
        />
      </div>

      {editable && (
        <div className="flex shrink-0 items-center gap-2">
          <div className="min-w-0 flex-1">
            <FormulaBar api={univer} selection={selection} readOnly={!editable} />
          </div>
          <div className={clsx('flex shrink-0 items-center gap-2', !dirty && 'invisible')}>
            <span className="text-[12px] text-warn">
              {[
                state.edited && `изменено: ${state.edited}`,
                state.inserted && `новых: ${state.inserted}`,
                state.deleted && `к удалению: ${state.deleted}`,
              ]
                .filter(Boolean)
                .join(' · ')}
            </span>
            <Button size="sm" variant="ghost" icon={<Undo2 className="size-4" />} disabled={saving} onClick={() => reload()}>
              Отменить
            </Button>
            <Button size="sm" variant="primary" icon={<Save className="size-4" />} loading={saving} onClick={() => void save()}>
              Сохранить
            </Button>
          </div>
        </div>
      )}

      <section className="relative flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl bg-[#101016] hairline">
        <div ref={container} className="univer-host min-h-0 flex-1" />
        {state.loading && (
          <div className="absolute inset-0 flex items-center justify-center bg-[#101016]/60">
            <Spinner className="size-6" />
          </div>
        )}
      </section>
      {guard}

      <ComputedDialog
        open={dialog === 'computed'}
        onOpenChange={(open) => setDialog(open ? 'computed' : null)}
        columns={computedDraft}
        onChange={setComputedDraft}
        onApply={() => void applyComputed()}
        hasEdits={dirty}
      />
      <Dialog
        open={dialog === 'view'}
        onOpenChange={(open) => setDialog(open ? 'view' : null)}
        title="Сохранить как представление"
        description="Вычисляемые столбцы станут столбцами представления в базе данных. Сама таблица не меняется."
        footer={
          <>
            <Button variant="ghost" onClick={() => setDialog(null)}>
              Отмена
            </Button>
            <Button variant="primary" onClick={() => void createView()} disabled={!computed.length}>
              Создать представление
            </Button>
          </>
        }
      >
        <div className="flex flex-col gap-4">
          <Field label="Имя представления">
            <Input value={viewName} onChange={(e) => setViewName(e.target.value)} placeholder="items_view" />
          </Field>
          <div className="rounded-xl bg-white/[0.03] p-3 text-[13px] text-fg-muted">
            {computed.map((column) => (
              <div key={column.name} className="flex justify-between gap-3 py-0.5">
                <span className="font-medium text-fg">{column.name}</span>
                <span className="truncate font-mono text-[12px]">{column.formula}</span>
              </div>
            ))}
          </div>
          {viewError && <p className="text-[13px] text-bad">{viewError}</p>}
        </div>
      </Dialog>
    </div>
  );
}

function ComputedDialog({
  open,
  onOpenChange,
  columns,
  onChange,
  onApply,
  hasEdits,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  columns: ComputedColumn[];
  onChange: (columns: ComputedColumn[]) => void;
  onApply: () => void;
  hasEdits: boolean;
}) {
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Вычисляемые столбцы"
      description="Формула задаётся для первой строки данных и опирается на столбцы таблицы: =C1*D1. Определения сохраняются для этой таблицы и восстанавливаются при открытии."
      footer={
        <>
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Отмена
          </Button>
          <Button variant="primary" onClick={onApply}>
            Применить
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        {columns.map((column, index) => (
          <div key={index} className="flex items-start gap-2">
            <Input
              className="w-[150px]"
              value={column.name}
              placeholder="total"
              onChange={(e) =>
                onChange(columns.map((c, i) => (i === index ? { ...c, name: e.target.value } : c)))
              }
            />
            <Input
              className="flex-1 font-mono"
              value={column.formula}
              placeholder="=C1*D1"
              onChange={(e) =>
                onChange(columns.map((c, i) => (i === index ? { ...c, formula: e.target.value } : c)))
              }
            />
            <button
              aria-label="Убрать столбец"
              className="mt-2 rounded-md p-1 text-fg-subtle hover:bg-hover hover:text-fg"
              onClick={() => onChange(columns.filter((_, i) => i !== index))}
            >
              <X className="size-4" />
            </button>
          </div>
        ))}
        <Button
          size="sm"
          variant="ghost"
          icon={<Plus className="size-4" />}
          onClick={() => onChange([...columns, { name: '', formula: '=' }])}
        >
          Ещё столбец
        </Button>
        <p className="text-[12px] text-fg-subtle">
          Поддерживаются арифметика, склейка через &amp;, IF, ROUND, LOWER, UPPER, CONCAT и другие
          функции. Ссылки на другие строки не допускаются. Пустые значения (NULL) остаются NULL,
          как в SQL, а ROUND округляет половину от нуля. «Сохранить как представление» дополнительно
          создаст view в базе.
        </p>
        {hasEdits && (
          <p className="text-[12px] text-warn">
            Несохранённые изменения данных будут потеряны: лист перечитается из базы.
          </p>
        )}
      </div>
    </Dialog>
  );
}

function TopMenu({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Menu>
      <MenuTrigger asChild>
        <button className="h-8 rounded-lg px-3 text-fg/90 transition hover:bg-hover hover:text-fg data-[state=open]:bg-hover">
          {label}
        </button>
      </MenuTrigger>
      <MenuContent>{children}</MenuContent>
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
  onApply: (sort: RowsRequest['sort']) => boolean;
}) {
  const [open, setOpen] = useState(false);
  const current = query.sort[0];
  const [column, setColumn] = useState(current?.column ?? meta.columns[0]?.name ?? '');

  function apply(desc: boolean | null) {
    if (onApply(desc === null ? [] : [{ column, desc }])) setOpen(false);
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
  onApply: (filters: RowsRequest['filters']) => boolean;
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

  function apply(next: Condition[]) {
    const filters = next
      .filter((row) => row.column)
      .map((row) => {
        const noValue = FILTER_OPS.find((o) => o.op === row.op)?.noValue;
        return { column: row.column, op: row.op, value: noValue ? null : row.value };
      });
    if (onApply(filters)) setOpen(false);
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