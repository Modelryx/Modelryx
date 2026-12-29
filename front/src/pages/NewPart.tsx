import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { api, downloadManagedFile } from '../api';
import { NewPartSizes } from '../assistant/NewPartDetails';
import { Button } from '../components/Button';
import { PageHeader } from '../components/PageHeader';
import { draftProgress, measuredSize, usePartDraft } from '../part-drafts';
import { cadValue } from './cad-format';
import { DraftModel } from './DraftModel';
import './NewPart.css';

/** A new part that is no Item yet: look at it, then take it to the check-in or discard it. */
export function NewPartPage() {
  const { draftId = '' } = useParams();
  // Another part must not start with the state of the one before it.
  return <NewPart key={draftId} draftId={draftId} />;
}

function NewPart({ draftId }: { draftId: string }) {
  const navigate = useNavigate();
  const { draft, error, refresh } = usePartDraft(draftId);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState('');

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setActionError('');
    try {
      await action();
    } catch (reason) {
      setActionError(reason instanceof Error ? reason.message : 'This did not work. Try again.');
    } finally {
      setBusy(false);
    }
  };
  const checkIn = () =>
    run(async () => {
      const { staging_id } = await api<{ staging_id: string }>(
        `/part-drafts/${encodeURIComponent(draftId)}/check-in`,
        'POST'
      );
      navigate(
        `/checkin?${new URLSearchParams({ resumeStageId: staging_id, taskName: draft?.name ?? '' })}`
      );
    });
  const discard = () => {
    if (!window.confirm('Discard this new part? This cannot be undone.')) return;
    void run(async () => {
      await api(`/part-drafts/${encodeURIComponent(draftId)}/discard`, 'POST');
      refresh();
    });
  };

  if (!draft)
    return (
      <section className="page">
        <PageHeader title="New part" />
        {error ? (
          <div className="section-error" role="alert">
            {error}
            <Button variant="secondary" onClick={refresh}>
              Retry
            </Button>
          </div>
        ) : (
          <p role="status">Loading the new part…</p>
        )}
      </section>
    );

  const { model, preview, source, step } = draft.files;
  const building = draft.status === 'QUEUED' || draft.status === 'RUNNING';
  const size = measuredSize(draft);
  const { volume_mm3: volume, holes } = draft.measured;
  const stem = draft.file_name.replace(/\.[^.]+$/, '');
  return (
    <section className="page new-part">
      <PageHeader
        title={draft.name}
        description={
          draft.status === 'READY'
            ? 'New part. It is no Item yet, and only you can see it.'
            : 'New part from a description.'
        }
      />
      <p role="status">{draftProgress(draft)}</p>
      {(error || actionError) && (
        <p className="error" role="alert">
          {actionError || error}
        </p>
      )}
      <div className="new-part-layout" data-model={Boolean(model)}>
        {model && (
          <DraftModel
            modelUrl={model.url}
            structureUrl={preview?.url}
            filename={`${stem}.glb`}
            cadSystem={/\.fcstd$/i.test(draft.file_name) ? 'FreeCAD' : undefined}
          />
        )}
        <section className="item-revision-panel new-part-facts" aria-labelledby="new-part-sizes">
          <h2 id="new-part-sizes">Sizes</h2>
          <NewPartSizes sizes={draft.sizes} leftOut={draft.left_out} />
          {(size || volume !== undefined) && (
            <>
              <h2>Measured in the CAD file</h2>
              <dl>
                {size && (
                  <div>
                    <dt>Overall size</dt>
                    <dd>{size}</dd>
                  </div>
                )}
                {volume !== undefined && (
                  <div>
                    <dt>Volume</dt>
                    <dd>{cadValue(volume, 'mm³')}</dd>
                  </div>
                )}
                {holes !== undefined && (
                  <div>
                    <dt>Holes</dt>
                    <dd>{holes}</dd>
                  </div>
                )}
              </dl>
            </>
          )}
        </section>
      </div>
      <div className="new-part-actions">
        {draft.can_check_in && (
          <Button disabled={busy} onClick={() => void checkIn()}>
            Continue to check-in
          </Button>
        )}
        {draft.item_id && (
          <Link className="button button--primary button-link" to={`/items/${draft.item_id}`}>
            Open the Item
          </Link>
        )}
        {source && (
          <Button
            variant="secondary"
            disabled={busy}
            onClick={() => void run(() => downloadManagedFile(source.url, draft.file_name))}
          >
            Download CAD file
          </Button>
        )}
        {step && (
          <Button
            variant="secondary"
            disabled={busy}
            onClick={() => void run(() => downloadManagedFile(step.url, `${stem}.step`))}
          >
            Download STEP file
          </Button>
        )}
        {(building || draft.status === 'READY' || draft.status === 'FAILED') && (
          <Button variant="secondary" disabled={busy} onClick={discard}>
            {building ? 'Stop and discard' : 'Discard'}
          </Button>
        )}
      </div>
      {draft.status === 'READY' && (
        <p className="muted">
          At the check-in you choose its number and project. Is something not right? Discard it and
          describe the part again in Ask Modelryx. Without a check-in it is deleted on{' '}
          {new Date(draft.expires_at).toLocaleDateString()}.
        </p>
      )}
    </section>
  );
}
