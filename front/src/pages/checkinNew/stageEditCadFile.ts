import { randomUUID } from '../../uuid';
import { api, authorizedFetch, serverApiUrl } from '../../workflow-api';
import { cadProfile, fileSha256, type StagingResult, withoutSaveNumber } from './model';

export async function stageEditCadFile(
  original: StagingResult,
  selected: File,
  itemType: string,
  onRollback: (staging: StagingResult) => void
): Promise<StagingResult> {
  const name = withoutSaveNumber(selected.name);
  const file =
    name === selected.name ? selected : new File([selected], name, { type: selected.type });
  const dot = file.name.lastIndexOf('.');
  if (dot <= 0 || !file.name.slice(dot + 1).trim()) {
    throw new Error('Choose a CAD file with a file extension.');
  }
  const artifacts = original.proposal.artifacts ?? [];
  const primary = artifacts.find(
    (artifact) =>
      artifact.is_primary &&
      artifact.relation_type === 'SPECIFICATION' &&
      !artifact.owner_staged_file_id
  );
  const oldId = primary?.files.find((entry) => entry.role === 'PRIMARY')?.staged_file_id;
  const old = original.files.find((entry) => entry.id === oldId);
  const logicalPath =
    old?.logical_path.toLowerCase() === file.name.toLowerCase()
      ? `${randomUUID()}/${file.name}`
      : file.name;
  const mime = file.type || 'application/octet-stream';
  const base = `/staging/${original.id}`;
  const stage = await api<StagingResult>(`${base}/files`, 'POST', {
    expected_snapshot_version: original.snapshot_version,
    logical_path: logicalPath,
    filename: file.name,
    byte_size: file.size,
    sha256: await fileSha256(file),
    mime_type: mime,
  });
  const added = stage.files.find((row) => row.logical_path === logicalPath);
  if (!added) throw new Error('The CAD file was not added to staging.');
  try {
    const upload = await authorizedFetch(serverApiUrl(added.upload_url), {
      method: 'PUT',
      headers: { 'Content-Type': mime },
      body: file,
    });
    if (!upload.ok) throw new Error(`Upload failed (${upload.status}).`);
    const profile = cadProfile(file.name, itemType === 'ASSEMBLY' ? 'ASSEMBLY' : 'PART');
    const retained = artifacts.filter((artifact) => artifact !== primary);
    return await api<StagingResult>(`${base}/proposal`, 'PUT', {
      ...original.proposal,
      expected_snapshot_version: stage.snapshot_version,
      replace_primary_file_id: oldId,
      revision: {
        ...original.proposal.revision,
        cad_system:
          profile.cadSystem === 'Unknown'
            ? original.proposal.revision?.cad_system
            : profile.cadSystem,
        native_format: profile.nativeFormat,
      },
      artifacts: [
        ...retained,
        {
          client_artifact_id: randomUUID(),
          existing_relation_id: null,
          owner_staged_file_id: null,
          artifact_type: profile.artifactType,
          name: file.name.replace(/\.[^.]+$/, ''),
          classification: 'AUTHORITATIVE',
          relation_type: 'SPECIFICATION',
          sequence: primary?.sequence ?? retained.length,
          is_primary: true,
          files: [
            { staged_file_id: added.id, reference_name: 'PRIMARY', role: 'PRIMARY' },
            ...(primary?.files.filter((entry) => entry.role !== 'PRIMARY') ?? []),
          ],
        },
      ],
    });
  } catch (error) {
    // Only roll back our unassigned upload if no other writer has changed the stage.
    const restored = await api<StagingResult>(
      `${base}/files/${added.id}?expected_snapshot_version=${stage.snapshot_version}`,
      'DELETE'
    ).catch(() => null);
    if (restored) onRollback(restored);
    throw error;
  }
}
