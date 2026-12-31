import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api } from '../../api';
import { Button } from '../../components/Button';
import { randomUUID } from '../../uuid';
import { AdminHeading } from './AdminHeading';

type Stage = { name: string; group_id: string | null; required_approvals: number };
type Group = { id: string; name: string; path: string; eligible_member_count: number };

const PATH = '/admin/change-request-stages';
const MAX_STAGES = 5;
const withKey = (stage: Stage) => ({ ...stage, key: randomUUID() });
const errorText = (reason: unknown) =>
  reason instanceof Error ? reason.message : 'The request failed.';

/** The approval stages that every change request goes through. */
export function ChangeStagesPanel() {
  const [stages, setStages] = useState<(Stage & { key: string })[] | null>(null);
  const [groups, setGroups] = useState<Group[]>([]);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');

  const load = useCallback(async () => {
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const [settings, options] = await Promise.all([
        api<{ stages: Stage[] }>(PATH),
        api<Group[]>('/approval-groups'),
      ]);
      setStages(settings.stages.map(withKey));
      setGroups(options);
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const change = (key: string, patch: Partial<Stage>) =>
    setStages((rows) => rows && rows.map((row) => (row.key === key ? { ...row, ...patch } : row)));
  const move = (index: number, step: number) =>
    setStages((rows) => {
      if (!rows) return rows;
      const next = [...rows];
      [next[index], next[index + step]] = [next[index + step], next[index]];
      return next;
    });
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!stages || busy) return;
    setBusy(true);
    setError('');
    setMessage('');
    try {
      const body = {
        stages: stages.map(({ name, group_id, required_approvals }) => ({
          name,
          group_id,
          required_approvals,
        })),
      };
      await api(PATH, 'PUT', body);
      setMessage('Saved. Requests that are in review keep the stages that they have.');
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="admin-tab-panel">
      <div className="admin-stack">
        <AdminHeading
          title="Change requests"
          description="Every change request is approved in these stages, one after another."
          loading={busy}
          refresh={load}
        />
        {stages && (
          <form className="change-stages" onSubmit={(event) => void save(event)}>
            {stages.map((stage, index) => {
              const group = groups.find((row) => row.id === stage.group_id);
              return (
                <fieldset key={stage.key}>
                  <legend>Stage {index + 1}</legend>
                  <label>
                    Name
                    <input
                      required
                      maxLength={60}
                      value={stage.name}
                      onChange={(event) => change(stage.key, { name: event.target.value })}
                    />
                  </label>
                  <label>
                    Who decides
                    <select
                      value={stage.group_id ?? ''}
                      onChange={(event) =>
                        change(stage.key, { group_id: event.target.value || null })
                      }
                    >
                      <option value="">Any reviewer</option>
                      {stage.group_id && !group && (
                        <option value={stage.group_id}>Group that is not active</option>
                      )}
                      {groups.map((row) => (
                        <option key={row.id} value={row.id}>
                          {row.path} ({row.eligible_member_count}{' '}
                          {row.eligible_member_count === 1 ? 'reviewer' : 'reviewers'})
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    Approvals needed
                    <input
                      type="number"
                      required
                      min={1}
                      max={5}
                      value={stage.required_approvals}
                      onChange={(event) =>
                        change(stage.key, { required_approvals: Number(event.target.value) })
                      }
                    />
                  </label>
                  <div className="admin-actions">
                    <Button
                      variant="secondary"
                      disabled={index === 0}
                      aria-label={`Move stage ${index + 1} up`}
                      onClick={() => move(index, -1)}
                    >
                      Up
                    </Button>
                    <Button
                      variant="secondary"
                      disabled={index === stages.length - 1}
                      aria-label={`Move stage ${index + 1} down`}
                      onClick={() => move(index, 1)}
                    >
                      Down
                    </Button>
                    <Button
                      variant="secondary"
                      disabled={stages.length === 1}
                      aria-label={`Remove stage ${index + 1}`}
                      onClick={() => setStages(stages.filter((row) => row !== stage))}
                    >
                      Remove
                    </Button>
                  </div>
                  {group && group.eligible_member_count < stage.required_approvals && (
                    <p className="error">
                      This group has too few reviewers, so no request can be submitted.
                    </p>
                  )}
                </fieldset>
              );
            })}
            {message && <p role="status">{message}</p>}
            <div className="admin-actions">
              <Button
                variant="secondary"
                disabled={stages.length >= MAX_STAGES}
                onClick={() =>
                  setStages([
                    ...stages,
                    withKey({ name: '', group_id: null, required_approvals: 1 }),
                  ])
                }
              >
                Add stage
              </Button>
              <Button type="submit" disabled={busy}>
                Save stages
              </Button>
            </div>
          </form>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}
