import { useId, useState, type ReactNode } from 'react';
import { ActionDialog } from './ActionDialog';
import { Button } from './Button';
import { useRequest } from './useRequest';
import './ExportDialog.css';

export type ExportFormat = 'xlsx' | 'csv';
export type Choice<T> = { value: T; label: string; hint: string };

const FORMATS: Choice<ExportFormat>[] = [
  { value: 'xlsx', label: 'Excel', hint: 'Keeps item numbers such as 00123 as they are' },
  {
    value: 'csv',
    label: 'CSV',
    hint: 'For other programs. If your PC uses a decimal comma, choose Excel to open the file there',
  },
];

/** One of a few choices, each with a hint. */
export function Choices<T extends string>({
  legend,
  choices,
  value,
  onChange,
}: {
  legend: string;
  choices: Choice<T>[];
  value: T;
  onChange: (value: T) => void;
}) {
  const name = useId();
  return (
    <fieldset className="export-choices">
      <legend>{legend}</legend>
      {choices.map((choice) => (
        <label key={choice.value}>
          <input
            type="radio"
            name={name}
            checked={value === choice.value}
            onChange={() => onChange(choice.value)}
          />
          <span>
            {choice.label}
            <small>{choice.hint}</small>
          </span>
        </label>
      ))}
    </fieldset>
  );
}

/** Asks for the format of a file and saves it. Other choices about the file are its children. */
export function ExportDialog({
  title,
  description,
  submitLabel = 'Export',
  disabled = false,
  download,
  onClose,
  children,
}: {
  title: string;
  /** What the file will have. */
  description: ReactNode;
  submitLabel?: string;
  disabled?: boolean;
  download: (format: ExportFormat) => Promise<void>;
  onClose: () => void;
  children?: ReactNode;
}) {
  const [format, setFormat] = useState<ExportFormat>('xlsx');
  const { busy, error, run } = useRequest();
  return (
    <ActionDialog title={title} onClose={onClose}>
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          if (await run(() => download(format))) onClose();
        }}
      >
        {children}
        <Choices legend="Format" choices={FORMATS} value={format} onChange={setFormat} />
        <p className="section-description">{description}</p>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={busy || disabled}>
            {busy ? 'Exporting…' : submitLabel}
          </Button>
        </div>
      </form>
    </ActionDialog>
  );
}
