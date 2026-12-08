import { Braces, Download, FileSpreadsheet, FileText } from 'lucide-react';
import { type ReactNode, useState } from 'react';

import type { ExportFormat, TableExport } from '../api/client';
import { Button, Menu, MenuContent, MenuItem, MenuLabel, MenuSeparator, MenuTrigger, useToast } from '../components/ui';
import { downloadBlob } from '../lib/download';
import { formatNumber, rowsWord } from '../lib/format';

const FORMATS: Array<{ format: ExportFormat; label: string; icon: ReactNode }> = [
  { format: 'xlsx', label: 'Excel', icon: <FileSpreadsheet className="size-4" /> },
  { format: 'csv', label: 'CSV', icon: <FileText className="size-4" /> },
  { format: 'json', label: 'JSON', icon: <Braces className="size-4" /> },
];

/** «Экспорт»: download rows as XLSX, CSV or JSON; the server builds the file. */
export function ExportMenu({
  fileName,
  load,
  note,
  variant = 'ghost',
}: {
  /** File name without the extension. */
  fileName: string;
  load: (format: ExportFormat) => Promise<TableExport>;
  /** What goes into the file, shown under the formats. */
  note: ReactNode;
  variant?: 'ghost' | 'secondary';
}) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  async function run(format: ExportFormat) {
    setBusy(true);
    try {
      const result = await load(format);
      const name = `${fileName}.${format}`;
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
        <Button size="sm" variant={variant} icon={<Download className="size-4" />} loading={busy}>
          {busy ? 'Готовим файл…' : 'Экспорт'}
        </Button>
      </MenuTrigger>
      <MenuContent align="end">
        <MenuLabel>Скачать как</MenuLabel>
        {FORMATS.map(({ format, label, icon }) => (
          <MenuItem key={format} icon={icon} shortcut={`.${format}`} onSelect={() => void run(format)}>
            {label}
          </MenuItem>
        ))}
        <MenuSeparator />
        <p className="max-w-[240px] px-2.5 pb-1.5 pt-1 text-[12px] leading-snug text-fg-subtle">{note}</p>
      </MenuContent>
    </Menu>
  );
}
