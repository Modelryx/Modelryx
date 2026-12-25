import { useState } from 'react';
import { Choices, ExportDialog } from '../components/ExportDialog';
import { CONTENTS, downloadBom, type BomContents } from './bomExport';
import type { Bom } from './RevisionViews';

/** Which BOM the file will have. */
function bomText(bom: Bom, older: boolean) {
  const { revision_code: code, lifecycle_state: state } = bom.assembly_revision;
  if (older)
    return `Older version of revision ${code}. Only its direct components are known exactly.`;
  if (state === 'WORKING') return `Working BOM of revision ${code}, can still change`;
  const superseded = state === 'SUPERSEDED' ? ', superseded by a newer revision' : '';
  return `${bom.release_root_id ? 'Released BOM' : 'BOM'} of revision ${code}${superseded}`;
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
  const [contents, setContents] = useState<BomContents>(older ? 'direct' : 'parts');
  return (
    <ExportDialog
      title="Export bill of materials"
      description={bomText(bom, older)}
      download={(format) =>
        downloadBom({
          path,
          itemNumber: bom.assembly_item.item_number,
          revisionCode: bom.assembly_revision.revision_code,
          contents,
          format,
          snapshotId,
        })
      }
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
