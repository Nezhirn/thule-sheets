import { deserializeRangeWithSheet } from '@univerjs/engine-formula';
import { ChevronDown, FunctionSquare } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';

import { commitInput, type SelectionState } from './actions';
import { revealCell, type Worksheet } from './sheetCapacity';
import { focusSheet, type FUniver } from './univer';

export function FormulaBar({
  api,
  selection,
  readOnly,
  onCommit,
  onJump,
}: {
  api: FUniver | null;
  selection: SelectionState;
  readOnly: boolean;
  onCommit?: (text: string) => void;
  onJump?: (sheet: Worksheet, row: number, column: number) => void;
}) {
  const [draft, setDraft] = useState(selection.input);
  const [address, setAddress] = useState(selection.address);
  const editing = useRef(false);
  const editingAddress = useRef(false);

  useEffect(() => {
    if (!editing.current) setDraft(selection.input);
    if (!editingAddress.current) setAddress(selection.address);
  }, [selection.input, selection.address]);

  function jump() {
    if (!api) return;
    const match = /^(?:'?(.+?)'?!)?([A-Za-z]+\d+(?::[A-Za-z]+\d+)?)$/.exec(address.trim());
    const workbook = api.getActiveWorkbook();
    if (!match || !workbook) {
      setAddress(selection.address);
      return;
    }
    const sheet = match[1] ? workbook.getSheetByName(match[1]) : workbook.getActiveSheet();
    if (!sheet) return;
    const ref = match[2].toUpperCase();
    const { range } = deserializeRangeWithSheet(ref);
    onJump?.(sheet, range.endRow, range.endColumn);
    if (range.startRow < 0 || range.startColumn < 0 ||
        range.endRow >= sheet.getMaxRows() || range.endColumn >= sheet.getMaxColumns()) {
      setAddress(selection.address);
      return;
    }
    if (sheet.getSheetId() !== workbook.getActiveSheet().getSheetId()) workbook.setActiveSheet(sheet);
    sheet.getRange(ref).activate();
    // activate() selects without scrolling; bring the target into view.
    void revealCell(api, sheet, range.startRow, range.startColumn);
    // Typing right after the jump goes into the target cell, as in other spreadsheets.
    focusSheet();
  }

  return (
    <div className="flex h-9 shrink-0 items-stretch gap-2">
      <label className="flex w-36 items-center gap-1 rounded-[10px] bg-white/[0.03] px-3 hairline focus-within:border-accent/60">
        <input
          value={address}
          onChange={(e) => {
            editingAddress.current = true;
            setAddress(e.target.value);
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') {
              editingAddress.current = false;
              jump();
            }
            if (e.key === 'Escape') setAddress(selection.address);
          }}
          onBlur={() => {
            editingAddress.current = false;
            setAddress(selection.address);
          }}
          aria-label="Адрес ячейки"
          className="min-w-0 flex-1 bg-transparent text-[14px] font-medium outline-none"
        />
        <ChevronDown className="size-3.5 text-fg-subtle" />
      </label>
      <div className="flex min-w-0 flex-1 items-center rounded-[10px] bg-white/[0.03] hairline focus-within:border-accent/60">
        <span className="flex h-full items-center border-r border-line px-3 text-fg-subtle">
          <FunctionSquare className="size-[18px]" strokeWidth={1.5} />
        </span>
        <input
          value={draft}
          readOnly={readOnly}
          onFocus={() => (editing.current = true)}
          onBlur={() => {
            editing.current = false;
            setDraft(selection.input);
          }}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && api && !readOnly) {
              if (onCommit) onCommit(draft);
              else commitInput(api, draft);
              editing.current = false;
              (e.target as HTMLInputElement).blur();
            }
            if (e.key === 'Escape') {
              setDraft(selection.input);
              (e.target as HTMLInputElement).blur();
            }
          }}
          aria-label="Строка формул"
          spellCheck={false}
          className="min-w-0 flex-1 bg-transparent px-3 font-mono text-[14px] outline-none"
        />
      </div>
    </div>
  );
}
