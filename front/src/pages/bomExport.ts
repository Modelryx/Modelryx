import { downloadManagedFile } from '../api';
import type { Choice, ExportFormat } from '../components/ExportDialog';

export type BomContents = 'parts' | 'structure' | 'direct';

export const CONTENTS: (Choice<BomContents> & { file: string })[] = [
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
/** Saves a BOM under the same name that the server gives the file. */
export function downloadBom({
  path,
  itemNumber,
  revisionCode,
  contents,
  format,
  snapshotId,
}: {
  /** Of the item revision in the API, without `/api/v1`. */
  path: string;
  itemNumber: string;
  revisionCode: string;
  contents: BomContents;
  format: ExportFormat;
  snapshotId?: string;
}) {
  const query = new URLSearchParams({ contents, format });
  if (snapshotId) query.set('snapshot_id', snapshotId);
  const { file } = CONTENTS.find((choice) => choice.value === contents)!;
  const name = `${itemNumber}_${revisionCode}_${file}`.replace(/[^\p{L}\p{N}_.-]+/gu, '-');
  return downloadManagedFile(`/api/v1${path}/bom/export?${query}`, `${name}.${format}`);
}
