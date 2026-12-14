import { useState, type FormEvent } from 'react';
import { api } from '../../api';
import { ActionDialog } from '../../components/ActionDialog';
import { Button } from '../../components/Button';
import type { ExternalWorker } from './servers';

export type ServerAction =
  | { kind: 'add' }
  | { kind: 'default'; url: string }
  | { kind: 'edit' | 'remove' | 'toggle'; worker: ExternalWorker };

export function ServerDialog({
  action,
  registrations,
  onClose,
  onSaved,
}: {
  action: ServerAction;
  registrations: ExternalWorker[];
  onClose: () => void;
  onSaved: (message: string, key?: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const worker = 'worker' in action ? action.worker : undefined;
  const updating = action.kind === 'edit' || action.kind === 'add';
  const title =
    action.kind === 'add'
      ? 'Register server'
      : action.kind === 'edit'
        ? 'Edit registration'
        : action.kind === 'default'
          ? 'Default CAD worker'
          : action.kind === 'remove'
            ? 'Remove server'
            : worker?.enabled
              ? 'Disable server'
              : 'Enable server';
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const values = new FormData(event.currentTarget);
    const id = worker?.id ?? String(values.get('id') ?? '').trim();
    const url = String(values.get('url') ?? '').trim();
    if (action.kind === 'add' && registrations.some((row) => row.id === id)) {
      setError('This worker ID is already registered. Select that server to edit it.');
      return;
    }
    setBusy(true);
    setError('');
    try {
      if (action.kind === 'default') {
        await api('/admin/cad-workers', 'PUT', { worker_url: url || null });
        onSaved(url ? 'Default worker saved.' : 'Default worker disabled.');
      } else {
        const path = '/admin/external-workers/' + encodeURIComponent(id);
        if (action.kind === 'remove') {
          await api(path, 'DELETE');
          onSaved(id + ' removed.');
        } else {
          const enabled = action.kind === 'toggle' ? !action.worker.enabled : true;
          await api(path, 'PUT', {
            url: action.kind === 'toggle' ? action.worker.url : url,
            enabled,
          });
          onSaved(
            id +
              (action.kind === 'toggle' ? (enabled ? ' enabled.' : ' disabled.') : ' registered.'),
            'registered/' + id
          );
        }
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to save the server change.');
      setBusy(false);
    }
  };
  return (
    <ActionDialog
      title={title}
      onClose={() => {
        if (!busy) onClose();
      }}
    >
      <form className="server-form" onSubmit={submit}>
        {updating && (
          <>
            <p>
              Modelryx verifies the endpoint and detects its CAD system. Use a unique ID for each
              server.
            </p>
            <label>
              Worker ID
              <input
                name="id"
                required
                readOnly={!!worker}
                defaultValue={worker?.id}
                pattern="[a-z][a-z0-9_\-]{0,63}"
                title="Start with a lowercase letter. Use up to 64 lowercase letters, digits, underscores or hyphens."
                placeholder="inventor-02"
              />
            </label>
            <label>
              Worker URL
              <input
                name="url"
                type="url"
                required
                defaultValue={worker?.url}
                placeholder="http://cad-host:8090"
              />
            </label>
            {worker && !worker.enabled && <p>Saving this registration will enable the server.</p>}
          </>
        )}
        {action.kind === 'default' && (
          <>
            <p>
              Enabled matching registrations take precedence. Clear this URL and save to disable the
              default worker, including any environment default.
            </p>
            <label>
              Default CAD worker URL
              <input
                name="url"
                type="url"
                defaultValue={action.url}
                placeholder="http://cad-host:8090"
              />
            </label>
          </>
        )}
        {action.kind === 'remove' && (
          <p>
            Remove the registration for <strong>{action.worker.id}</strong> at {action.worker.url}?
            To use it again, register the server again.
          </p>
        )}
        {action.kind === 'toggle' && (
          <p>
            {action.worker.enabled ? 'Disable routing through' : 'Verify and enable'} the
            registration for <strong>{action.worker.id}</strong> at {action.worker.url}?
          </p>
        )}
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        <footer>
          <Button variant="secondary" disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button
            type="submit"
            variant={action.kind === 'remove' ? 'danger' : 'primary'}
            disabled={busy}
          >
            {busy
              ? 'Saving…'
              : action.kind === 'default'
                ? 'Save default'
                : action.kind === 'edit'
                  ? 'Save registration'
                  : title}
          </Button>
        </footer>
      </form>
    </ActionDialog>
  );
}
