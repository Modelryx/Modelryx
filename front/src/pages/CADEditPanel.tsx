import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../workflow-api';
import { localDate } from '../local-date';
import { randomUUID } from '../uuid';
import { cadValue, factLabel, type DrawingOutcome } from './cad-format';
import { DrawingOutcomeNote } from './DrawingOutcomeNote';
import './CADEditPanel.css';

export type CADParameter = {
  name: string;
  label?: string | null;
  value: string | number | boolean | null;
  unit: string | null;
  editable: boolean;
};
export type CADFeature = {
  id: string;
  name: string | null;
  type: string;
  parameters: CADParameter[];
};
type CADInspection = {
  features: CADFeature[];
  material: string | null;
  mutation_ready: boolean;
};
type CADWorker = {
  worker_id: string;
  cad_system: string;
  available: boolean;
  operations?: string[];
};
type CADSession = {
  id: string;
  status: string;
  worker_id: string;
  error?: { message?: string };
};
type CADPlan = {
  id: string;
  session_id: string;
  expected_value: unknown;
  new_value: unknown;
  unit: string | null;
  preview: { summary?: string };
};
type CADExecution = {
  id: string;
  status: string;
  error: { message?: string };
  result: {
    comparison?: { changed?: Record<string, { before?: unknown; after?: unknown }> };
    postconditions?: { drawing?: DrawingOutcome };
  };
};

/**
 * One editable value: a feature parameter or sketch dimension, a drawing title block value
 * (``text``), or the document material.
 */
export type EditTarget = {
  key: string;
  featureId: string;
  featureName: string;
  parameter: string;
  label: string;
  value: number | string | null;
  unit: string | null;
  text?: boolean;
};

const TITLE_BLOCK = 'TITLE_BLOCK';
/** What AutoCAD accepts in one title block attribute: one line, at most 255 characters. */
const titleText = (text: string) =>
  text.length <= 255 && ![...text].some((char) => char.charCodeAt(0) < 32 || char === '\u007f');

const MATERIAL_KEY = 'document:material';
const POLL_MS = 2000;

export function editTargets(inspection: CADInspection): EditTarget[] {
  const targets: EditTarget[] = [];
  for (const feature of inspection.features) {
    for (const parameter of feature.parameters) {
      if (!parameter.editable) continue;
      if (feature.type === TITLE_BLOCK && typeof parameter.value === 'string') {
        targets.push({
          key: `${feature.id}:${parameter.name}`,
          featureId: feature.id,
          featureName: feature.name ?? 'Title block',
          parameter: parameter.name,
          label: parameter.label ?? parameter.name,
          value: parameter.value,
          unit: null,
          text: true,
        });
        continue;
      }
      if (typeof parameter.value !== 'number') continue;
      targets.push({
        key: `${feature.id}:${parameter.name}`,
        featureId: feature.id,
        featureName: feature.name ?? feature.id,
        parameter: parameter.name,
        label: parameter.label ?? parameter.name,
        value: parameter.value,
        unit: parameter.unit,
      });
    }
  }
  return targets;
}

const shown = cadValue;

function message(reason: unknown, fallback: string) {
  return reason instanceof Error ? reason.message : fallback;
}

type Step =
  | { kind: 'loading' }
  | { kind: 'unavailable'; reason: string }
  | { kind: 'pick' }
  | { kind: 'review'; plan: CADPlan }
  | { kind: 'running'; plan: CADPlan; executionId: string }
  | { kind: 'done'; sessionId: string; execution: CADExecution }
  | { kind: 'busy-session'; session: CADSession };

/**
 * Change a dimension or the material of a native CAD part. The change is applied by the CAD
 * worker to a working copy only after the user confirms the plan, and becomes a version or
 * revision only after a second confirmation on the review page. The task ``drawing`` adds a drawing
 * page to the part in the same way.
 */
export function CADEditPanel({
  itemId,
  revisionId,
  cadSystem,
  task = 'edit',
  pollMs = POLL_MS,
}: {
  itemId: string;
  revisionId: string;
  cadSystem: string;
  task?: 'edit' | 'drawing';
  pollMs?: number;
}) {
  const [step, setStep] = useState<Step>({ kind: 'loading' });
  const [inspection, setInspection] = useState<CADInspection>();
  const [workerId, setWorkerId] = useState<string>();
  const [offersMaterial, setOffersMaterial] = useState(true);
  const [offersTitleBlock, setOffersTitleBlock] = useState(true);
  const [selected, setSelected] = useState('');
  const [value, setValue] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const sessionRef = useRef<CADSession>();
  const makingDrawing = task === 'drawing';
  const revisionPath = `/items/${encodeURIComponent(itemId)}/revisions/${encodeURIComponent(
    revisionId
  )}`;

  const load = useCallback(async () => {
    setStep({ kind: 'loading' });
    setError('');
    try {
      const [workers, found, sessions] = await Promise.all([
        api<CADWorker[]>('/cad/workers'),
        api<CADInspection>(`/item-revisions/${encodeURIComponent(revisionId)}/cad-inspection`),
        api<CADSession[]>(`/item-revisions/${encodeURIComponent(revisionId)}/cad-sessions`),
      ]);
      const worker = workers.find(
        (row) => row.available && row.cad_system.toLowerCase() === cadSystem.toLowerCase()
      );
      setInspection(found);
      setWorkerId(worker?.worker_id);
      // Older servers do not list operations; then material stays on offer as before.
      setOffersMaterial(!worker?.operations || worker.operations.includes('material.set'));
      // A worker can read the title block of a drawing without being able to change it.
      setOffersTitleBlock(!worker?.operations || worker.operations.includes('attribute.set_value'));
      if (!worker) {
        setStep({ kind: 'unavailable', reason: `No ${cadSystem} editing worker is available.` });
        return;
      }
      if (makingDrawing && !worker.operations?.includes('drawing.create')) {
        setStep({ kind: 'unavailable', reason: `The ${cadSystem} worker cannot make drawings.` });
        return;
      }
      const open = sessions.find((row) =>
        ['CREATED', 'OPENING', 'READY', 'EXECUTING', 'VERIFYING', 'READY_TO_REVIEW'].includes(
          row.status
        )
      );
      sessionRef.current = open?.status === 'READY' ? open : undefined;
      if (open && open.status !== 'READY') {
        setStep({ kind: 'busy-session', session: open });
        return;
      }
      setStep({ kind: 'pick' });
    } catch (reason) {
      setStep({ kind: 'unavailable', reason: message(reason, 'CAD editing is unavailable.') });
    }
  }, [cadSystem, revisionId, makingDrawing]);

  useEffect(() => {
    void load();
  }, [load]);

  const targets = (inspection ? editTargets(inspection) : []).filter(
    (row) => !row.text || offersTitleBlock
  );
  const target = targets.find((row) => row.key === selected);
  const editingMaterial = selected === MATERIAL_KEY;

  const discard = async (sessionId: string) => {
    try {
      await api(`/cad-sessions/${sessionId}/discard`, 'POST');
    } catch {
      // A session that already closed needs no discard.
    }
    if (sessionRef.current?.id === sessionId) sessionRef.current = undefined;
  };

  /** Open a working copy, unless there is one, and prepare the change in it. */
  const propose = async (body: unknown): Promise<CADPlan> => {
    if (!sessionRef.current) {
      sessionRef.current = await api<CADSession>(
        `/item-revisions/${encodeURIComponent(revisionId)}/cad-sessions`,
        'POST',
        { worker_id: workerId }
      );
      if (sessionRef.current.status !== 'READY') {
        throw new Error('The CAD working copy could not be prepared.');
      }
    }
    return api<CADPlan>(`/cad-sessions/${sessionRef.current.id}/plans`, 'POST', body);
  };

  const makeDrawing = async () => {
    if (!workerId) return;
    setBusy(true);
    setError('');
    try {
      // There is nothing to choose, so the button is also the confirmation.
      await start(await propose({ operation: 'drawing.create', date: localDate() }));
    } catch (reason) {
      setError(message(reason, 'Unable to make the drawing'));
      // Do not keep the revision checked out for a drawing that cannot be made.
      if (sessionRef.current) await discard(sessionRef.current.id);
    } finally {
      setBusy(false);
    }
  };

  const review = async () => {
    if (!workerId || (!target && !editingMaterial)) return;
    const body = editingMaterial
      ? { material: value.trim() }
      : target!.text
        ? { attribute: target!.parameter, text: value.trim() }
        : {
            target_id: target!.featureId,
            parameter: target!.parameter,
            value: Number(value),
            ...(target!.unit === 'mm' || target!.unit === 'deg' ? { unit: target!.unit } : {}),
          };
    setBusy(true);
    setError('');
    try {
      setStep({ kind: 'review', plan: await propose(body) });
    } catch (reason) {
      setError(message(reason, 'Unable to prepare the change'));
    } finally {
      setBusy(false);
    }
  };

  const cancel = async (plan: CADPlan) => {
    setBusy(true);
    try {
      await api(`/cad-plans/${plan.id}/cancel`, 'POST').catch(() => undefined);
      await discard(plan.session_id);
    } finally {
      setBusy(false);
      setStep({ kind: 'pick' });
    }
  };

  const start = async (plan: CADPlan) => {
    const execution = await api<CADExecution>(`/cad-plans/${plan.id}/confirm`, 'POST', {
      confirmed: true,
      idempotency_key: `cad-edit-${randomUUID()}`,
    });
    setStep({ kind: 'running', plan, executionId: execution.id });
  };

  const apply = async (plan: CADPlan) => {
    setBusy(true);
    setError('');
    try {
      await start(plan);
    } catch (reason) {
      setError(message(reason, 'Unable to start the change'));
    } finally {
      setBusy(false);
    }
  };

  // A change that was started elsewhere, such as in Ask Modelryx: follow it until it is ready.
  const followedId =
    step.kind === 'busy-session' && step.session.status !== 'READY_TO_REVIEW'
      ? step.session.id
      : undefined;
  useEffect(() => {
    if (!followedId) return;
    let stopped = false;
    const poll = async () => {
      try {
        const session = await api<CADSession>(`/cad-sessions/${followedId}`);
        if (stopped) return;
        if (session.status === 'READY_TO_REVIEW') {
          setStep({ kind: 'busy-session', session });
          return;
        }
        if (session.status === 'FAILED') {
          setError(session.error?.message ?? 'The CAD worker could not apply the change.');
          setStep({ kind: 'pick' });
          return;
        }
      } catch {
        // Try again; the Refresh button shows the reason if it stays away.
      }
      if (!stopped) timer = window.setTimeout(poll, pollMs);
    };
    let timer = window.setTimeout(poll, pollMs);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [followedId, pollMs]);

  const runningId = step.kind === 'running' ? step.executionId : undefined;
  const runningSession = step.kind === 'running' ? step.plan.session_id : undefined;
  useEffect(() => {
    if (!runningId || !runningSession) return;
    let stopped = false;
    const poll = async () => {
      try {
        const execution = await api<CADExecution>(`/cad-executions/${runningId}`);
        if (stopped) return;
        if (execution.status === 'SUCCEEDED') {
          setStep({ kind: 'done', sessionId: runningSession, execution });
          return;
        }
        if (execution.status === 'FAILED') {
          await discard(runningSession);
          if (stopped) return;
          setError(execution.error.message ?? 'The CAD worker could not apply the change.');
          setStep({ kind: 'pick' });
          return;
        }
      } catch (reason) {
        if (!stopped) setError(message(reason, 'Lost track of the change; refresh to check.'));
      }
      if (!stopped) timer = window.setTimeout(poll, pollMs);
    };
    let timer = window.setTimeout(poll, pollMs);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [runningId, runningSession, pollMs]);

  const reviewPath = (sessionId: string) =>
    `${revisionPath}/cad-sessions/${encodeURIComponent(sessionId)}`;

  if (step.kind === 'loading') return <p role="status">Loading CAD parameters…</p>;
  if (step.kind === 'unavailable')
    return (
      <p className="empty-panel" role="alert">
        {step.reason}
      </p>
    );
  if (step.kind === 'busy-session')
    return (
      <div className="cad-edit">
        <p role="status">
          {step.session.status === 'READY_TO_REVIEW'
            ? 'A verified CAD change is waiting for your review.'
            : `A CAD change is in progress (${step.session.status.toLowerCase()}).`}
        </p>
        <div className="cad-edit-actions">
          {step.session.status === 'READY_TO_REVIEW' && (
            <Link className="button button--primary button-link" to={reviewPath(step.session.id)}>
              Review and save
            </Link>
          )}
          {step.session.status === 'READY_TO_REVIEW' ? (
            <button
              type="button"
              className="button button--secondary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                await discard(step.session.id);
                setBusy(false);
                void load();
              }}
            >
              Discard it
            </button>
          ) : (
            <button type="button" className="button button--secondary" onClick={() => load()}>
              Refresh
            </button>
          )}
        </div>
      </div>
    );

  if (makingDrawing && step.kind === 'running')
    return (
      <div className="cad-edit">
        <p role="status">{cadSystem} is making the drawing. This can take a minute…</p>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </div>
    );

  if (step.kind === 'review' || step.kind === 'running') {
    const plan = step.plan;
    return (
      <div className="cad-edit">
        <h3>Check the change</h3>
        <p className="cad-edit-summary">{plan.preview.summary}</p>
        <dl className="revision-properties">
          <div>
            <dt>Now</dt>
            <dd>{shown(plan.expected_value, plan.unit)}</dd>
          </div>
          <div>
            <dt>After</dt>
            <dd>{shown(plan.new_value, plan.unit)}</dd>
          </div>
        </dl>
        <p className="muted">
          {cadSystem} applies the change to a working copy and checks{' '}
          {plan.preview.summary?.startsWith('Change title block')
            ? 'that the saved drawing holds the new value'
            : 'that the part still rebuilds'}
          . Nothing is saved to this revision until you review the result.
        </p>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {step.kind === 'running' ? (
          <p role="status">Applying the change in {cadSystem} and checking the result…</p>
        ) : (
          <div className="cad-edit-actions">
            <button
              type="button"
              className="button button--primary"
              disabled={busy}
              onClick={() => apply(plan)}
            >
              Apply in {cadSystem}
            </button>
            <button
              type="button"
              className="button button--secondary"
              disabled={busy}
              onClick={() => cancel(plan)}
            >
              Cancel
            </button>
          </div>
        )}
      </div>
    );
  }

  if (step.kind === 'done') {
    const changed = step.execution.result.comparison?.changed ?? {};
    return (
      <div className="cad-edit">
        <p role="status">
          {makingDrawing
            ? 'The drawing is ready for your review.'
            : `The change worked and ${cadSystem} saved it cleanly.`}
        </p>
        <DrawingOutcomeNote outcome={step.execution.result.postconditions?.drawing} />
        {Object.keys(changed).length > 0 && (
          <dl className="revision-properties">
            {Object.entries(changed).map(([name, fact]) => (
              <div key={name}>
                <dt>{factLabel(name)}</dt>
                <dd>
                  {shown(fact.before)} → {shown(fact.after)}
                </dd>
              </div>
            ))}
          </dl>
        )}
        <div className="cad-edit-actions">
          <Link className="button button--primary button-link" to={reviewPath(step.sessionId)}>
            Review and save
          </Link>
          <button
            type="button"
            className="button button--secondary"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              await discard(step.sessionId);
              setBusy(false);
              void load();
            }}
          >
            Discard
          </button>
        </div>
      </div>
    );
  }

  if (makingDrawing)
    return (
      <div className="cad-edit">
        <h2>Make drawing</h2>
        <p>
          {cadSystem} adds an A3 drawing page to a working copy of this part: three views, a 3D
          view, the overall size, holes, slots, pockets and radii.
        </p>
        <p className="muted">
          It is a draft to check and complete, not a drawing to manufacture from. A drawing that
          Modelryx made before is replaced, unless somebody changed it. Nothing is saved until you
          have reviewed the drawing.
        </p>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="cad-edit-actions">
          <button
            type="button"
            className="button button--primary"
            disabled={busy}
            onClick={makeDrawing}
          >
            {busy ? 'Starting…' : 'Make drawing'}
          </button>
        </div>
      </div>
    );

  const numeric = Number(value);
  const ready = editingMaterial
    ? /^[A-Za-z0-9][A-Za-z0-9 ._+()/-]*$/.test(value.trim()) &&
      value.trim().toLowerCase() !== (inspection?.material ?? '').toLowerCase()
    : target?.text
      ? titleText(value.trim()) && value.trim() !== String(target.value ?? '').trim()
      : !!target && value.trim() !== '' && Number.isFinite(numeric) && numeric !== target.value;
  return (
    <div className="cad-edit">
      <p className="muted">
        Pick a dimension, a title block value or the material, enter the new value, and check the
        change before {cadSystem} applies it.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {targets.length === 0 && (
        <p className="muted">
          This {offersMaterial ? 'part' : 'drawing'} has no values that can be edited safely. Named
          dimensions and parameters set by a plain number
          {offersMaterial
            ? ', and the lengths of pads and pockets,'
            : ' and title block values'}{' '}
          can be edited.
        </p>
      )}
      <fieldset className="cad-edit-targets">
        <legend>What to change</legend>
        {targets.map((row) => (
          <label key={row.key}>
            <input
              type="radio"
              name="cad-edit-target"
              checked={selected === row.key}
              onChange={() => {
                setSelected(row.key);
                setValue(String(row.value ?? ''));
              }}
            />{' '}
            {row.featureName} · {row.label}{' '}
            <span className="muted">({shown(row.value, row.unit)})</span>
          </label>
        ))}
        {offersMaterial && (
          <label>
            <input
              type="radio"
              name="cad-edit-target"
              checked={editingMaterial}
              onChange={() => {
                setSelected(MATERIAL_KEY);
                setValue(inspection?.material ?? '');
              }}
            />{' '}
            Material <span className="muted">({shown(inspection?.material)})</span>
          </label>
        )}
      </fieldset>
      {(target || editingMaterial) && (
        <label className="cad-edit-value">
          New{' '}
          {editingMaterial
            ? 'material'
            : `${target!.label}${target!.unit ? ` (${target!.unit})` : ''}`}
          <input
            type={editingMaterial || target?.text ? 'text' : 'number'}
            step="any"
            value={value}
            maxLength={255}
            onChange={(event) => setValue(event.target.value)}
          />
        </label>
      )}
      <div className="cad-edit-actions">
        <button
          type="button"
          className="button button--primary"
          disabled={busy || !ready}
          onClick={review}
        >
          Check the change
        </button>
      </div>
    </div>
  );
}
