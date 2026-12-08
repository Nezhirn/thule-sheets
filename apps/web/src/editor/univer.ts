import { LocaleType, mergeLocales, type IWorkbookData } from '@univerjs/core';
import { UniverSheetsConditionalFormattingPreset } from '@univerjs/preset-sheets-conditional-formatting';
import cfRU from '@univerjs/preset-sheets-conditional-formatting/locales/ru-RU';
import { UniverSheetsCorePreset } from '@univerjs/preset-sheets-core';
import coreRU from '@univerjs/preset-sheets-core/locales/ru-RU';
import { UniverSheetsDataValidationPreset } from '@univerjs/preset-sheets-data-validation';
import dvRU from '@univerjs/preset-sheets-data-validation/locales/ru-RU';
import { UniverSheetsFilterPreset } from '@univerjs/preset-sheets-filter';
import filterRU from '@univerjs/preset-sheets-filter/locales/ru-RU';
import { UniverSheetsFindReplacePreset } from '@univerjs/preset-sheets-find-replace';
import findRU from '@univerjs/preset-sheets-find-replace/locales/ru-RU';
import { UniverSheetsHyperLinkPreset } from '@univerjs/preset-sheets-hyper-link';
import linkRU from '@univerjs/preset-sheets-hyper-link/locales/ru-RU';
import { UniverSheetsNotePreset } from '@univerjs/preset-sheets-note';
import noteRU from '@univerjs/preset-sheets-note/locales/ru-RU';
import { UniverSheetsSortPreset } from '@univerjs/preset-sheets-sort';
import sortRU from '@univerjs/preset-sheets-sort/locales/ru-RU';
import { createUniver, defaultTheme, type FUniver } from '@univerjs/presets';
import { CalculationMode } from '@univerjs/sheets-formula';

import { isInverted } from './inversion';
import { installLongTextRendering } from './longText';

import '@univerjs/preset-sheets-core/lib/index.css';
import '@univerjs/preset-sheets-conditional-formatting/lib/index.css';
import '@univerjs/preset-sheets-data-validation/lib/index.css';
import '@univerjs/preset-sheets-filter/lib/index.css';
import '@univerjs/preset-sheets-find-replace/lib/index.css';
import '@univerjs/preset-sheets-hyper-link/lib/index.css';
import '@univerjs/preset-sheets-note/lib/index.css';

export type { FUniver };

// Product accent: Univer's purple scale drives selection, focus rings and active controls.
const theme = { ...defaultTheme, primary: defaultTheme.purple };

export interface UniverHandle {
  api: FUniver;
  /** Hides the instance at once and tears it down on the next task. */
  dispose: () => void;
}

export interface BootOptions {
  /** Univer's own context menu (insert/delete rows, formatting). Off for database tables. */
  contextMenu?: boolean;
  /** Green "number stored as text" marks. Off for database tables, where text is intended. */
  textFormatMarks?: boolean;
}

export function bootUniver(container: HTMLElement, options: BootOptions = {}): UniverHandle {
  installLongTextRendering();
  // Each instance renders into its own element. A rebuild (new table metadata, a restored
  // version) boots the next instance while the previous one is still being torn down, and
  // that teardown, sharing the element, left the new grid blank.
  const host = document.createElement('div');
  host.className = 'univer-instance';
  container.appendChild(host);
  const { univer, univerAPI } = createUniver({
    locale: LocaleType.RU_RU,
    locales: {
      [LocaleType.RU_RU]: mergeLocales(coreRU, dvRU, cfRU, filterRU, sortRU, findRU, linkRU, noteRU),
    },
    theme,
    // Dark mode inverts canvas colors, so snapshots keep "light" colors and export as-is.
    // The user can switch inversion off (see inversion.ts).
    darkMode: isInverted(),
    presets: [
      UniverSheetsCorePreset({
        container: host,
        header: false,
        toolbar: false,
        formulaBar: false,
        footer: false,
        contextMenu: options.contextMenu ?? true,
        disableTextFormatMark: options.textFormatMarks === false,
        disableTextFormatAlert: options.textFormatMarks === false,
        // The green corner and the (!) icon on numeric-looking text come from sheets-ui.
        sheets: {
          disableForceStringMark: options.textFormatMarks === false,
          disableForceStringAlert: options.textFormatMarks === false,
        },
        formula: {
          // Snapshots carry cached values; force a pass so the dependency graph is built.
          initialFormulaComputing: CalculationMode.FORCED,
        },
      }),
      UniverSheetsDataValidationPreset(),
      UniverSheetsConditionalFormattingPreset(),
      UniverSheetsFilterPreset(),
      UniverSheetsSortPreset(),
      UniverSheetsFindReplacePreset(),
      UniverSheetsHyperLinkPreset(),
      UniverSheetsNotePreset(),
    ],
  });
  return {
    api: univerAPI,
    dispose: () => {
      host.style.display = 'none';
      // Univer schedules work after dispose in StrictMode remounts; defer the teardown.
      window.setTimeout(() => {
        univer.dispose();
        host.remove();
      }, 0);
    },
  };
}

export function createWorkbook(api: FUniver, snapshot: Record<string, unknown>) {
  return api.createWorkbook(snapshot as unknown as Partial<IWorkbookData>);
}

/**
 * Moves keyboard focus to the sheet inside `root`. Univer reads keystrokes from its hidden
 * cell editor; a disposed instance's host is hidden and skipped.
 */
export function focusSheet(root: ParentNode = document): void {
  const hosts = [...root.querySelectorAll<HTMLElement>('.univer-instance')].filter((host) => host.style.display !== 'none');
  const host = hosts.at(-1);
  const editor =
    host?.querySelector<HTMLElement>('[data-u-comp="editor"][id*="INTERNAL_EDITOR"]') ??
    host?.querySelector<HTMLElement>('[data-u-comp="editor"]');
  editor?.focus();
}
