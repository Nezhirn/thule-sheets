import { Field, Select } from './ui';

export function WorkspaceIconSelect({ value, onChange }: { value: string; onChange: (icon: string) => void }) {
  const options = [
    ['folder', 'Папка'],
    ['home', 'Дом'],
    ['briefcase', 'Портфель'],
    ['chart', 'График'],
    ['education', 'Учёба'],
  ];
  return (
    <Field label="Иконка">
      <Select value={value} onChange={(event) => onChange(event.target.value)}>
        {!options.some(([id]) => id === value) && <option value={value}>Текущая</option>}
        {options.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
      </Select>
    </Field>
  );
}
