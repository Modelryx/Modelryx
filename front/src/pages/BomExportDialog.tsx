import { useState } from 'react';
import { downloadManagedFile } from '../api';
import { Choices, ExportDialog, type Choice, type ExportFormat } from '../components/ExportDialog';
import type { Bom } from './RevisionViews';

type Contents = 'parts' | 'structure' | 'direct';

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
function fileName(bom: Bom, contents: Contents, format: ExportFormat) {
  const part = CONTENTS.find((choice) => choice.value === contents)!.file;
  const stem = `${bom.assembly_item.item_number}_${bom.assembly_revision.revision_code}_${part}`;
  return `${stem.replace(/[^\p{L}\p{N}_.-]+/gu, '-')}.${format}`;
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
  const download = (format: ExportFormat) => {
    const query = new URLSearchParams({ contents, format });
    if (snapshotId) query.set('snapshot_id', snapshotId);
    return downloadManagedFile(
      `/api/v1${path}/bom/export?${query}`,
      fileName(bom, contents, format)
    );
  };
  return (
    <ExportDialog
      title="Export bill of materials"
      description={bomText(bom, older)}
      download={download}
      onClose={onClose}
    >
      <Choices
        legend="Contents"
        choices={older ? CONTENTS.filter((choice) => choice.value === 'direct') : CONTENTS}
        value={contents}
        onChange={setContents}
      />
    </ExportDialog>
  );
}
