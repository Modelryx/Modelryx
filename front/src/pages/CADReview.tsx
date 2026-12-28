import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { api } from '../workflow-api';
import { randomUUID } from '../uuid';
import { PageHeader } from '../components/PageHeader';
import { cadValue, factLabel, type DrawingOutcome } from './cad-format';
import { DrawingOutcomeNote } from './DrawingOutcomeNote';
import { RepresentationViewer } from './RepresentationViewer';
import './Preview.css';
import './CADEditPanel.css';

type CADSession = {
  id: string;
  revision_id: string;
  status: string;
  source_sha256: string;
};

type CADPlan = {
  operation: string;
  target_id: string;
  parameter: string;
  expected_value: unknown;
  new_value: unknown;
  unit: string | null;
  preview?: { summary?: string };
};

type CADExecution = {
  result: {
    output_sha256?: string;
    comparison?: { changed?: Record<string, { before?: unknown; after?: unknown }> };
    validation?: { engine?: string; passed?: boolean; checks?: string[] };
    diagnostics?: { warnings?: string[] };
    artifacts?: { drawing_pdf?: string };
    postconditions?: { drawing?: DrawingOutcome };
  };
};

type CADResult = { session: CADSession; plan: CADPlan; execution: CADExecution };
type CommitPlan = {
  id: string;
  status: string;
  operation: 'NEW_VERSION' | 'NEW_REVISION';
  revision_code: string;
  description: string | null;
  preview: Record<string, unknown>;
};

export function CADReviewPage() {
  const { itemId, revisionId, sessionId } = useParams();
  const navigate = useNavigate();
  const [result, setResult] = useState<CADResult>();
  const [commitPlan, setCommitPlan] = useState<CommitPlan>();
  const [revisionCode, setRevisionCode] = useState('');
  const [revisionDescription, setRevisionDescription] = useState('');
  const [publishOperation, setPublishOperation] = useState<'NEW_VERSION' | 'NEW_REVISION'>(
    'NEW_VERSION'
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!sessionId) return;
    api<CADResult>(`/cad-sessions/${sessionId}/result`)
      .then(setResult)
      .catch((reason) =>
        setError(reason instanceof Error ? reason.message : 'Unable to load CAD result')
      );
  }, [sessionId]);

  const discard = async () => {
    if (!sessionId || !confirm('Discard this verified CAD result? This cannot be undone.')) return;
    setBusy(true);
    setError('');
    try {
      await api(`/cad-sessions/${sessionId}/discard`, 'POST');
      navigate(`/items/${itemId}/revisions/${revisionId}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Discard failed');
    } finally {
      setBusy(false);
    }
  };

  const prepareCommit = async () => {
    if (!itemId || !sessionId) return;
    setBusy(true);
    setError('');
    try {
      const proposal = await api<CommitPlan>(`/cad-sessions/${sessionId}/commit-plans`, 'POST');
      setCommitPlan(proposal);
      setRevisionCode(proposal.revision_code);
      setRevisionDescription(proposal.description ?? '');
      setPublishOperation('NEW_VERSION');
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to prepare revision');
    } finally {
      setBusy(false);
    }
  };

  const confirmCommit = async () => {
    if (!commitPlan || !itemId || (publishOperation === 'NEW_REVISION' && !revisionCode.trim()))
      return;
    const resultLabel =
      publishOperation === 'NEW_VERSION'
        ? 'a new version of the selected revision'
        : `new revision ${revisionCode.trim()}`;
    if (!confirm(`Create ${resultLabel} from this verified CAD result?`)) return;
    setBusy(true);
    setError('');
    try {
      const committed = await api<{ revision_id: string }>(
        `/cad-commit-plans/${commitPlan.id}/confirm`,
        'POST',
        {
          confirmed: true,
          operation: publishOperation,
          revision_code: revisionCode.trim(),
          description: revisionDescription.trim() || null,
          idempotency_key: `cad-ui-${randomUUID()}`,
        }
      );
      navigate(`/items/${itemId}/revisions/${committed.revision_id}`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Revision commit failed');
    } finally {
      setBusy(false);
    }
  };

  if (!result && !error)
    return (
      <section className="page">
        <p>Loading CAD result…</p>
      </section>
    );
  const changed = result?.execution.result.comparison?.changed ?? {};
  const plan = result?.plan;
  const makingDrawing = plan?.operation === 'drawing.create';
  const hasDrawing = !!result?.execution.result.artifacts?.drawing_pdf;
  return (
    <section className="page cad-review">
      <p>
        <Link to={`/items/${itemId}/revisions/${revisionId}`}>← Back to the revision</Link>
      </p>
      <PageHeader
        title={makingDrawing ? 'Review drawing' : 'Review CAD change'}
        description={
          makingDrawing
            ? 'The CAD system added the drawing to a working copy of the part. Nothing is saved until you confirm below.'
            : 'The CAD system applied the change to a working copy and checked that the part rebuilds. Nothing is saved until you confirm below.'
        }
      />
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {result && plan && (
        <>
          <section className="item-revision-panel">
            <h2>{plan.preview?.summary ?? 'Requested change'}</h2>
            <DrawingOutcomeNote outcome={result.execution.result.postconditions?.drawing} />
            {!makingDrawing && (
              <table className="cad-review-table">
                <thead>
                  <tr>
                    <th scope="col">What</th>
                    <th scope="col">Before</th>
                    <th scope="col">After</th>
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <th scope="row">Requested value</th>
                    <td>{cadValue(plan.expected_value, plan.unit)}</td>
                    <td>{cadValue(plan.new_value, plan.unit)}</td>
                  </tr>
                  {Object.entries(changed).map(([name, value]) => (
                    <tr key={name}>
                      <th scope="row">{factLabel(name)}</th>
                      <td>{cadValue(value.before)}</td>
                      <td>{cadValue(value.after)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <p className="muted">
              Rebuild check:{' '}
              {result.execution.result.validation?.passed ? 'passed' : 'did not pass'}.
            </p>
            <details>
              <summary>Technical details</summary>
              <dl className="revision-properties">
                <div>
                  <dt>Operation</dt>
                  <dd>{plan.operation}</dd>
                </div>
                <div>
                  <dt>Target</dt>
                  <dd>
                    {plan.target_id}.{plan.parameter}
                  </dd>
                </div>
                <div>
                  <dt>Result SHA-256</dt>
                  <dd>{result.execution.result.output_sha256 ?? 'none'}</dd>
                </div>
              </dl>
            </details>
          </section>
          {hasDrawing && (
            <section className="item-revision-panel">
              <h2>Drawing</h2>
              <div className="preview-frame cad-drawing">
                <RepresentationViewer
                  representation={{
                    id: result.session.id,
                    kind: '2D',
                    filename: 'drawing.pdf',
                    media_type: 'application/pdf',
                    preview_url: `/cad-sessions/${result.session.id}/result/drawing`,
                  }}
                />
              </div>
            </section>
          )}
          {commitPlan && (
            <section className="item-revision-panel">
              <h2>Publish CAD result</h2>
              <fieldset>
                <legend>Result type</legend>
                <label>
                  <input
                    type="radio"
                    name="cad-publish-operation"
                    checked={publishOperation === 'NEW_VERSION'}
                    onChange={() => setPublishOperation('NEW_VERSION')}
                  />{' '}
                  Create new version
                </label>
                <p className="muted">
                  Add the next immutable version to the selected revision. The Item&apos;s current
                  revision does not change.
                </p>
                <label>
                  <input
                    type="radio"
                    name="cad-publish-operation"
                    checked={publishOperation === 'NEW_REVISION'}
                    onChange={() => setPublishOperation('NEW_REVISION')}
                  />{' '}
                  Create new revision
                </label>
                <p className="muted">
                  Create version 1 of a new revision and make it the Item&apos;s current revision.
                </p>
              </fieldset>
              {publishOperation === 'NEW_REVISION' && (
                <>
                  <p className="muted">
                    The suggested code follows the latest revision on the item. You may choose
                    another unused code.
                  </p>
                  <label htmlFor="cad-revision-code">Revision code</label>
                  <input
                    id="cad-revision-code"
                    value={revisionCode}
                    maxLength={50}
                    pattern="[A-Za-z0-9._-]+"
                    onChange={(event) => setRevisionCode(event.target.value)}
                  />
                  <label htmlFor="cad-revision-description">Description</label>
                  <textarea
                    id="cad-revision-description"
                    value={revisionDescription}
                    maxLength={10000}
                    rows={4}
                    placeholder="Describe the purpose and engineering intent of this revision"
                    onChange={(event) => setRevisionDescription(event.target.value)}
                  />
                </>
              )}
            </section>
          )}
          <div className="cad-edit-actions">
            {!commitPlan ? (
              <button
                type="button"
                className="button button--primary"
                disabled={busy}
                onClick={prepareCommit}
              >
                Save as new version or revision…
              </button>
            ) : (
              <button
                type="button"
                className="button button--primary"
                disabled={busy || (publishOperation === 'NEW_REVISION' && !revisionCode.trim())}
                onClick={confirmCommit}
              >
                {publishOperation === 'NEW_VERSION'
                  ? 'Confirm new version'
                  : `Confirm revision ${revisionCode.trim() || '—'}`}
              </button>
            )}
            <button
              type="button"
              className="button button--secondary"
              disabled={busy}
              onClick={discard}
            >
              Discard
            </button>
          </div>
        </>
      )}
    </section>
  );
}
