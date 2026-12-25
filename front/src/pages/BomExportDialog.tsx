import { useState } from 'react';
import { downloadManagedFile } from '../api';
import { ActionDialog } from '../components/ActionDialog';
import { Button } from '../components/Button';
import { useRequest } from '../components/useRequest';
import type { Bom } from './RevisionViews';
import './BomExportDialog.css';

type Contents = 'parts' | 'structure' | 'direct';
type Format = 'xlsx' | 'csv';
type Choice<T> = { value: T; label: string; hint: string };

const CONTENTS: (Choice<Contents> & { file: string })[] = [
  {
    value: 'parts',
    label: 'Parts list',
    hint: 'Every part once, with its total quantity',
    file: 'parts-list',
  },
  { value: 'structure', label: 'Structure', hint: 'All levels', file: 'structure' },
  {
    value: 'direct',
    label: 'Direct components',
    hint: 'The first level only',
    file: 'components',
  },
];
const FORMATS: Choice<Format>[] = [
  { value: 'xlsx', label: 'Excel', hint: 'Keeps item numbers such as 00123 as they are' },
  {
    value: 'csv',
    label: 'CSV',
    hint: 'For other programs. If your PC uses a decimal comma, choose Excel to open the file there',
  },
];

/** Which BOM the file will have. */
function bomText(bom: Bom, older: boolean) {
  const { revision_code: code, lifecycle_state: state } = bom.assembly_revision;
  if (older)
    return `Older version of revision ${code}. Only its direct components are known exactly.`;
  if (state === 'WORKING') return `Working BOM of revision ${code}, can still change`;
  const superseded = state === 'SUPERSEDED' ? ', superseded by a newer revision' : '';
  return `${bom.release_root_id ? 'Released BOM' : 'BOM'} of revision ${code}${superseded}`;
}

/** The same name that the server gives the file. */
function fileName(bom: Bom, contents: Contents, format: Format) {
  const part = CONTENTS.find((choice) => choice.value === contents)!.file;
  const stem = `${bom.assembly_item.item_number}_${bom.assembly_revision.revision_code}_${part}`;
  return `${stem.replace(/[^\p{L}\p{N}_.-]+/gu, '-')}.${format}`;
}

function Choices<T extends string>({
  legend,
  name,
  choices,
  value,
  onChange,
}: {
  legend: string;
  name: string;
  choices: Choice<T>[];
  value: T;
  onChange: (value: T) => void;
}) {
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

export function BomExportDialog({
  bom,
  path,
  snapshotId,
  onClose,
}: {
  bom: Bom;
  /** Of the item revision in the API, without `/api/v1`. */
  path: string;
  /** Set for a version that is not the current one. */
  snapshotId?: string;
  onClose: () => void;
}) {
  // A released version stays complete, also when a newer version followed it.
  const older = !!snapshotId && !bom.release_root_id;
  const [contents, setContents] = useState<Contents>(older ? 'direct' : 'parts');
  const [format, setFormat] = useState<Format>('xlsx');
  const { busy, error, run } = useRequest();
  const download = () => {
    const query = new URLSearchParams({ contents, format });
    if (snapshotId) query.set('snapshot_id', snapshotId);
    return downloadManagedFile(
      `/api/v1${path}/bom/export?${query}`,
      fileName(bom, contents, format)
    );
  };
  return (
    <ActionDialog title="Export bill of materials" onClose={onClose}>
      <form
        onSubmit={async (event) => {
          event.preventDefault();
          if (await run(download)) onClose();
        }}
      >
        <Choices
          legend="Contents"
          name="bom-export-contents"
          choices={older ? CONTENTS.filter((choice) => choice.value === 'direct') : CONTENTS}
          value={contents}
          onChange={setContents}
        />
        <Choices
          legend="Format"
          name="bom-export-format"
          choices={FORMATS}
          value={format}
          onChange={setFormat}
        />
        <p className="section-description">{bomText(bom, older)}</p>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={busy}>
            {busy ? 'Exporting…' : 'Export'}
          </Button>
        </div>
      </form>
    </ActionDialog>
  );
}
