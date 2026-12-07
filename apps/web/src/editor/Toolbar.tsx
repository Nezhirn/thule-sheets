import clsx from 'clsx';
import {
  AlignCenter,
  AlignLeft,
  AlignRight,
  Baseline,
  Bold,
  ChevronDown,
  ChevronsRight,
  Contrast,
  Filter,
  Grid3x3,
  Italic,
  MoreHorizontal,
  PaintBucket,
  Paintbrush,
  Redo2,
  Search,
  Strikethrough,
  Underline,
  Undo2,
  WrapText,
} from 'lucide-react';
import { Popover } from 'radix-ui';
import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from 'react';

import { IconButton, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from '../components/ui';
import {
  commands,
  displayColor,
  FONT_FAMILIES,
  FONT_SIZES,
  NUMBER_FORMATS,
  PALETTE,
  type SelectionState,
} from './actions';
import type { FUniver } from './univer';

function Divider() {
  return <span className="mx-1.5 h-5 w-px shrink-0 bg-line-strong" />;
}

interface ToolGroup {
  key: string;
  content: ReactNode;
  /** Groups with a lower priority move into the overflow popover first. */
  priority: number;
}

/** The overflow button with the divider before it. */
const OVERFLOW_BUTTON_WIDTH = 47;

/** Keys of the groups to hide so that the rest fits into `available` pixels. */
function overflowing(groups: ToolGroup[], sizes: Map<string, number>, gap: number, available: number): string[] {
  const cost = (group: ToolGroup) => (sizes.get(group.key) ?? 0) + gap;
  let used = groups.reduce((sum, group) => sum + cost(group), 0);
  if (used <= available) return [];
  used += OVERFLOW_BUTTON_WIDTH + gap;
  const hidden: string[] = [];
  // Least important first; among equals, the one further right.
  const order = groups.map((group, index) => ({ group, index }));
  order.sort((a, b) => a.group.priority - b.group.priority || b.index - a.index);
  for (const { group } of order) {
    if (used <= available) break;
    hidden.push(group.key);
    used -= cost(group);
  }
  return hidden;
}

/**
 * Lays tool groups out in one row. Groups that do not fit move into the
 * "Другие инструменты" popover, least important first, so every tool stays reachable on
 * a laptop screen. `pinned` always stays at the end of the row.
 */
function OverflowToolbar({ groups, pinned }: { groups: ToolGroup[]; pinned: ReactNode }) {
  const row = useRef<HTMLDivElement>(null);
  const pinnedRef = useRef<HTMLDivElement>(null);
  const elements = useRef(new Map<string, HTMLDivElement>());
  const widths = useRef(new Map<string, number>());
  // Space-separated keys: a string, so an unchanged result does not re-render.
  const [hiddenKeys, setHiddenKeys] = useState('');
  const groupsRef = useRef(groups);
  groupsRef.current = groups;

  const fit = useCallback(() => {
    const host = row.current;
    if (!host) return;
    // Groups on screen are measured now; groups in the popover keep their last width.
    for (const [key, element] of elements.current) widths.current.set(key, element.offsetWidth);
    const style = getComputedStyle(host);
    const gap = parseFloat(style.columnGap) || 0;
    const available =
      host.clientWidth -
      parseFloat(style.paddingLeft) -
      parseFloat(style.paddingRight) -
      (pinnedRef.current?.offsetWidth ?? 0);
    setHiddenKeys(overflowing(groupsRef.current, widths.current, gap, available).join(' '));
  }, []);

  // Every render: cheap, and it settles after one pass because widths do not depend on what is hidden.
  useLayoutEffect(fit);
  useLayoutEffect(() => {
    const host = row.current;
    if (!host) return;
    const observer = new ResizeObserver(fit);
    observer.observe(host);
    return () => observer.disconnect();
  }, [fit]);

  const register = (key: string) => (element: HTMLDivElement | null) => {
    if (element) elements.current.set(key, element);
    else elements.current.delete(key);
  };
  const isHidden = new Set(hiddenKeys.split(' '));
  const shown = groups.filter((group) => !isHidden.has(group.key));
  const hidden = groups.filter((group) => isHidden.has(group.key));

  return (
    <div ref={row} className="flex h-12 min-w-0 items-center gap-0.5 overflow-hidden px-3 short:h-10">
      {shown.map((group, index) => (
        <div key={group.key} ref={register(group.key)} className="flex shrink-0 items-center gap-0.5">
          {index > 0 && <Divider />}
          {group.content}
        </div>
      ))}
      {hidden.length > 0 && (
        <div className="flex shrink-0 items-center gap-0.5">
          <Divider />
          <Popover.Root>
            <Popover.Trigger asChild>
              <IconButton label="Другие инструменты">
                <ChevronsRight className="size-[17px]" />
              </IconButton>
            </Popover.Trigger>
            <Popover.Portal>
              <Popover.Content
                align="end"
                sideOffset={6}
                className="glass z-50 flex max-w-[calc(100vw-32px)] flex-wrap items-center gap-0.5 rounded-xl p-1.5 shadow-2xl hairline"
              >
                {hidden.map((group, index) => (
                  <div key={group.key} className="flex shrink-0 items-center gap-0.5">
                    {index > 0 && <Divider />}
                    {group.content}
                  </div>
                ))}
              </Popover.Content>
            </Popover.Portal>
          </Popover.Root>
        </div>
      )}
      <div ref={pinnedRef} className="flex shrink-0 items-center">
        {pinned}
      </div>
    </div>
  );
}

function Dropdown({
  value,
  width,
  children,
  label,
}: {
  value: ReactNode;
  width: number;
  children: ReactNode;
  label: string;
}) {
  return (
    <Menu>
      <MenuTrigger asChild>
        <button
          aria-label={label}
          style={{ width }}
          className="flex h-8 shrink-0 items-center justify-between gap-2 rounded-lg bg-white/[0.03] px-2.5 text-[13px] text-fg hairline transition hover:bg-hover"
        >
          <span className="truncate">{value}</span>
          <ChevronDown className="size-3.5 shrink-0 text-fg-subtle" />
        </button>
      </MenuTrigger>
      <MenuContent>{children}</MenuContent>
    </Menu>
  );
}

function ColorPicker({
  label,
  icon,
  current,
  onPick,
  onReset,
  disabled,
  inverted,
}: {
  label: string;
  icon: ReactNode;
  current: string | null;
  onPick: (color: string) => void;
  onReset: () => void;
  disabled?: boolean;
  inverted: boolean;
}) {
  // Swatches show the color as the canvas renders it.
  const shown = (color: string) => (inverted ? displayColor(color) : color);
  return (
    <Popover.Root>
      <Popover.Trigger asChild>
        <IconButton label={label} disabled={disabled}>
          <span className="flex flex-col items-center">
            {icon}
            <span
              className="-mt-0.5 h-[3px] w-4 rounded-full"
              style={{ background: current ? shown(current) : 'transparent' }}
            />
          </span>
          <ChevronDown className="size-3 text-fg-subtle" />
        </IconButton>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content sideOffset={6} className="glass z-50 rounded-xl p-3 shadow-2xl hairline">
          <button
            onClick={onReset}
            className="mb-2 w-full rounded-md px-2 py-1 text-left text-[12px] text-fg-muted hover:bg-hover hover:text-fg"
          >
            Сбросить
          </button>
          <div className="grid grid-cols-8 gap-1.5">
            {PALETTE.map((color) => (
              <Popover.Close key={color} asChild>
                <button
                  aria-label={color}
                  title={color}
                  onClick={() => onPick(color)}
                  className={clsx(
                    'size-5 rounded-full ring-1 ring-white/10 transition hover:scale-110',
                    current?.toUpperCase() === color && 'ring-2 ring-accent',
                  )}
                  style={{ background: shown(color) }}
                />
              </Popover.Close>
            ))}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

export function Toolbar({
  api,
  selection,
  readOnly,
  zoom,
  onZoom,
  inverted,
  onToggleInverted,
  database = false,
}: {
  api: FUniver | null;
  selection: SelectionState;
  readOnly: boolean;
  zoom: number;
  onZoom: (value: number) => void;
  inverted: boolean;
  onToggleInverted: () => void;
  database?: boolean;
}) {
  const disabled = !api || readOnly;
  const call = (fn: (api: FUniver) => void) => () => api && fn(api);
  const format = NUMBER_FORMATS.find((f) => f.pattern === selection.numberFormat);

  const groups: ToolGroup[] = [
    {
      key: 'history',
      priority: 9,
      content: (
        <>
          <IconButton label="Отменить (Ctrl+Z)" disabled={disabled} onClick={call(commands.undo)}>
            <Undo2 className="size-[17px]" />
          </IconButton>
          <IconButton label="Повторить (Ctrl+Y)" disabled={disabled} onClick={call(commands.redo)}>
            <Redo2 className="size-[17px]" />
          </IconButton>
        </>
      ),
    },
    {
      key: 'tools',
      priority: 4,
      content: (
        <>
          <IconButton label="Копировать форматирование" disabled={disabled} onClick={call(commands.formatPainter)}>
            <Paintbrush className="size-[17px]" />
          </IconButton>
          <IconButton label="Найти и заменить (Ctrl+F)" disabled={!api} onClick={call(commands.find)}>
            <Search className="size-[17px]" />
          </IconButton>
        </>
      ),
    },
    {
      key: 'view',
      priority: 3,
      content: (
        <>
          <Dropdown label="Масштаб" width={84} value={`${Math.round(zoom * 100)}%`}>
            {[0.5, 0.75, 0.9, 1, 1.25, 1.5, 2].map((value) => (
              <MenuItem key={value} onSelect={() => onZoom(value)}>
                {Math.round(value * 100)}%
              </MenuItem>
            ))}
          </Dropdown>
          <InvertButton inverted={inverted} onToggle={onToggleInverted} disabled={!api} />
        </>
      ),
    },
    {
      key: 'font',
      priority: 7,
      content: (
        <>
          <Dropdown label="Шрифт" width={128} value={selection.fontFamily}>
            {FONT_FAMILIES.map((font) => (
              <MenuItem key={font} disabled={disabled} onSelect={() => api && commands.fontFamily(api, font)}>
                <span style={{ fontFamily: font }}>{font}</span>
              </MenuItem>
            ))}
          </Dropdown>
          <span className="w-1.5" />
          <Dropdown label="Размер шрифта" width={64} value={selection.fontSize}>
            {FONT_SIZES.map((size) => (
              <MenuItem key={size} disabled={disabled} onSelect={() => api && commands.fontSize(api, size)}>
                {size}
              </MenuItem>
            ))}
          </Dropdown>
        </>
      ),
    },
    {
      key: 'text',
      priority: 8,
      content: (
        <>
          <IconButton label="Жирный (Ctrl+B)" active={selection.bold} disabled={disabled} onClick={call(commands.bold)}>
            <Bold className="size-[17px]" strokeWidth={2.4} />
          </IconButton>
          <IconButton label="Курсив (Ctrl+I)" active={selection.italic} disabled={disabled} onClick={call(commands.italic)}>
            <Italic className="size-[17px]" />
          </IconButton>
          <IconButton
            label="Подчёркнутый (Ctrl+U)"
            active={selection.underline}
            disabled={disabled}
            onClick={call(commands.underline)}
          >
            <Underline className="size-[17px]" />
          </IconButton>
          <IconButton
            label="Зачёркнутый"
            active={selection.strike}
            disabled={disabled}
            onClick={() => api && commands.strike(api, !selection.strike)}
          >
            <Strikethrough className="size-[17px]" />
          </IconButton>
          <ColorPicker
            label="Цвет текста"
            icon={<Baseline className="size-[17px]" />}
            current={selection.color}
            disabled={disabled}
            onPick={(color) => api && commands.textColor(api, color)}
            onReset={call(commands.resetTextColor)}
            inverted={inverted}
          />
          <ColorPicker
            label="Цвет заливки"
            icon={<PaintBucket className="size-[17px]" />}
            current={selection.background}
            disabled={disabled}
            onPick={(color) => api && commands.background(api, color)}
            onReset={call(commands.resetBackground)}
            inverted={inverted}
          />
        </>
      ),
    },
    {
      key: 'borders',
      priority: 5,
      content: (
        <>
          <Menu>
            <MenuTrigger asChild>
              <IconButton label="Границы" disabled={disabled}>
                <Grid3x3 className="size-[17px]" />
                <ChevronDown className="size-3 text-fg-subtle" />
              </IconButton>
            </MenuTrigger>
            <MenuContent>
              {[
                ['all', 'Все границы'],
                ['outside', 'Внешние'],
                ['inside', 'Внутренние'],
                ['top', 'Сверху'],
                ['bottom', 'Снизу'],
                ['left', 'Слева'],
                ['right', 'Справа'],
              ].map(([type, label]) => (
                <MenuItem key={type} onSelect={() => api && commands.border(api, type)}>
                  {label}
                </MenuItem>
              ))}
              <MenuSeparator />
              <MenuItem onSelect={() => api && commands.border(api, 'none')}>Без границ</MenuItem>
            </MenuContent>
          </Menu>
        </>
      ),
    },
    {
      key: 'align',
      priority: 6,
      content: (
        <>
          <IconButton
            label="По левому краю"
            active={selection.hAlign === 'left'}
            disabled={disabled}
            onClick={() => api && commands.hAlign(api, 'left')}
          >
            <AlignLeft className="size-[17px]" />
          </IconButton>
          <IconButton
            label="По центру"
            active={selection.hAlign === 'center'}
            disabled={disabled}
            onClick={() => api && commands.hAlign(api, 'center')}
          >
            <AlignCenter className="size-[17px]" />
          </IconButton>
          <IconButton
            label="По правому краю"
            active={selection.hAlign === 'right'}
            disabled={disabled}
            onClick={() => api && commands.hAlign(api, 'right')}
          >
            <AlignRight className="size-[17px]" />
          </IconButton>
          <IconButton
            label="Переносить текст"
            active={selection.wrap}
            disabled={disabled}
            onClick={() => api && commands.wrap(api, !selection.wrap)}
          >
            <WrapText className="size-[17px]" />
          </IconButton>
        </>
      ),
    },
    {
      key: 'number',
      priority: 7,
      content: (
        <>
          <Dropdown label="Числовой формат" width={150} value={format?.label ?? selection.numberFormat}>
            {NUMBER_FORMATS.map((option) => (
              <MenuItem
                key={option.id}
                disabled={disabled}
                onSelect={() => api && commands.numberFormat(api, option.pattern)}
                shortcut={option.example}
              >
                {option.label}
              </MenuItem>
            ))}
            <MenuSeparator />
            <MenuItem disabled={disabled} onSelect={() => api && commands.addDecimal(api)}>
              Добавить знак после запятой
            </MenuItem>
            <MenuItem disabled={disabled} onSelect={() => api && commands.subtractDecimal(api)}>
              Убрать знак после запятой
            </MenuItem>
          </Dropdown>
        </>
      ),
    },
    {
      key: 'data',
      priority: 5,
      // Database tables have their own filter control above the sheet.
      content: database ? null : (
        <IconButton label="Фильтр" disabled={disabled} onClick={call(commands.toggleFilter)}>
          <Filter className="size-[17px]" />
        </IconButton>
      ),
    },
  ];

  return (
    <OverflowToolbar
      groups={groups.filter((group) => group.content !== null)}
      pinned={
        <Menu>
          <MenuTrigger asChild>
            <IconButton label="Ещё" disabled={!api}>
              <MoreHorizontal className="size-[17px]" />
            </IconButton>
          </MenuTrigger>
          <MenuContent align="end">
            {!database && (
              <>
                <MenuItem disabled={disabled} onSelect={call(commands.merge)}>Объединить ячейки</MenuItem>
                <MenuItem disabled={disabled} onSelect={call(commands.unmerge)}>Разъединить ячейки</MenuItem>
                <MenuSeparator />
              </>
            )}
            <MenuItem disabled={disabled} onSelect={() => api && commands.vAlign(api, 'top')}>
              По верхнему краю
            </MenuItem>
            <MenuItem disabled={disabled} onSelect={() => api && commands.vAlign(api, 'middle')}>
              По середине
            </MenuItem>
            <MenuItem disabled={disabled} onSelect={() => api && commands.vAlign(api, 'bottom')}>
              По нижнему краю
            </MenuItem>
            <MenuSeparator />
            {!database && (
              <>
                <MenuItem disabled={disabled} onSelect={call(commands.conditionalFormatting)}>Условное форматирование…</MenuItem>
                <MenuItem disabled={disabled} onSelect={call(commands.dataValidation)}>Проверка данных…</MenuItem>
              </>
            )}
            <MenuItem disabled={disabled} onSelect={call(commands.clearFormat)}>
              Очистить форматирование
            </MenuItem>
          </MenuContent>
        </Menu>
      }
    />
  );
}

/** Toggles color inversion of the sheet canvas (dark rendering of light documents). */
export function InvertButton({
  inverted,
  onToggle,
  disabled,
}: {
  inverted: boolean;
  onToggle: () => void;
  disabled?: boolean;
}) {
  return (
    <IconButton
      label={inverted ? 'Показать исходные цвета таблицы' : 'Инвертировать цвета таблицы'}
      active={!inverted}
      disabled={disabled}
      onClick={onToggle}
    >
      <Contrast className="size-[17px]" />
    </IconButton>
  );
}
