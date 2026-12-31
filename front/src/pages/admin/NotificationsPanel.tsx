import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { api } from '../../api';
import { ActionDialog } from '../../components/ActionDialog';
import { Button } from '../../components/Button';
import { AdminHeading } from './AdminHeading';

const EVENTS = {
  'review.requested': 'A review is requested',
  'revision.released': 'A revision is released',
  'processing.failed': 'Processing or a check-in fails',
  'change_request.submitted': 'A change request is submitted',
  'change_request.decided': 'A change request is approved or rejected',
};
type WebhookEvent = keyof typeof EVENTS;
const eventNames = Object.keys(EVENTS) as WebhookEvent[];

type Webhook = {
  id: string;
  name: string;
  url: string;
  events: WebhookEvent[];
  is_active: boolean;
  created_at: string;
};
type Delivery = {
  id: string;
  channel: 'email' | 'webhook';
  receiver: string;
  event: string;
  title: string;
  status: 'PENDING' | 'SENT' | 'FAILED' | 'SKIPPED';
  attempts: number;
  last_error: string | null;
  created_at: string;
  finished_at: string | null;
};
export type NotificationSettings = {
  email: {
    configured: boolean;
    server: string | null;
    sender: string | null;
    web_url: string | null;
    active_users: number;
    active_users_with_email: number;
  };
  webhooks: Webhook[];
  failed_deliveries: number;
  deliveries: Delivery[];
};

const BASE = '/admin/notifications';
const STATUS: Record<Delivery['status'], string> = {
  PENDING: 'Waiting',
  SENT: 'Sent',
  FAILED: 'Failed',
  SKIPPED: 'Not needed',
};

function errorText(reason: unknown): string {
  return reason instanceof Error ? reason.message : 'The request failed.';
}

/** Emails and webhooks: their state, the webhooks to call, and what was sent lately. */
export function NotificationsPanel() {
  const [settings, setSettings] = useState<NotificationSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [editing, setEditing] = useState<Webhook | 'new' | null>(null);
  const [formError, setFormError] = useState('');
  const [secret, setSecret] = useState<{ name: string; value: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setSettings(await api<NotificationSettings>(BASE));
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  async function run(action: () => Promise<string>) {
    if (busy) return;
    setBusy(true);
    setError('');
    setMessage('');
    try {
      setMessage(await action());
      await load();
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  }

  const test = (path: string) =>
    run(async () => {
      const result = await api<{ sent_to: string }>(BASE + path, 'POST', {});
      return `The test was sent to ${result.sent_to}.`;
    });

  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy || !editing) return;
    const data = new FormData(event.currentTarget);
    const events = data.getAll('events');
    if (!events.length) {
      setFormError('Choose at least one event.');
      return;
    }
    const body = { name: String(data.get('name')), url: String(data.get('url')), events };
    setBusy(true);
    setFormError('');
    setMessage('');
    try {
      if (editing === 'new') {
        const created = await api<Webhook & { secret: string }>(`${BASE}/webhooks`, 'POST', body);
        setSecret({ name: created.name, value: created.secret });
      } else {
        await api(`${BASE}/webhooks/${editing.id}`, 'PATCH', body);
        setMessage('Webhook saved.');
      }
      setEditing(null);
      await load();
    } catch (reason) {
      setFormError(errorText(reason));
    } finally {
      setBusy(false);
    }
  };

  const replaceSecret = (row: Webhook) => {
    if (!window.confirm(`Replace the secret of ${row.name}? The old one stops working now.`))
      return;
    void run(async () => {
      const result = await api<{ secret: string }>(`${BASE}/webhooks/${row.id}/secret`, 'POST', {});
      setSecret({ name: row.name, value: result.secret });
      return '';
    });
  };

  const remove = (row: Webhook) => {
    if (!window.confirm(`Delete the webhook ${row.name}? Calls that still wait are dropped.`))
      return;
    void run(async () => {
      await api(`${BASE}/webhooks/${row.id}`, 'DELETE');
      return `${row.name} was deleted.`;
    });
  };

  const email = settings?.email;
  const edited = editing === 'new' ? null : editing;
  return (
    <div className="admin-tab-panel">
      <div className="admin-stack notification-settings">
        <AdminHeading
          title="Notifications"
          description="Emails to people, and calls to other programs when something happens in Modelryx."
          loading={loading}
          refresh={load}
        />
        {message && <p role="status">{message}</p>}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {email && (
          <section aria-labelledby="notification-email">
            <header>
              <h3 id="notification-email">Email</h3>
              {email.configured && (
                <Button
                  variant="secondary"
                  disabled={busy}
                  onClick={() => void test('/test-email')}
                >
                  Send me a test email
                </Button>
              )}
            </header>
            {email.configured ? (
              <>
                <p>
                  Emails are sent from <strong>{email.sender}</strong> through {email.server}.{' '}
                  {email.active_users_with_email} of {email.active_users} active users have an email
                  address. People choose what they get under My account.
                </p>
                {!email.web_url && (
                  <p className="muted">
                    Emails have no links to Modelryx until <code>MODELRYX_WEB_URL</code> is set on
                    the server.
                  </p>
                )}
              </>
            ) : (
              <p>
                No mail server is set up, so no emails are sent. Set <code>MODELRYX_SMTP_HOST</code>{' '}
                and <code>MODELRYX_SMTP_FROM</code> in the server’s .env file.
              </p>
            )}
          </section>
        )}
        {settings && (
          <section aria-labelledby="notification-webhooks">
            <header>
              <h3 id="notification-webhooks">Webhooks</h3>
              <Button
                disabled={busy}
                onClick={() => {
                  setFormError('');
                  setEditing('new');
                }}
              >
                Add webhook
              </Button>
            </header>
            <p className="muted">
              A webhook reports every item, also those that only some projects can open.
            </p>
            {settings.webhooks.length === 0 ? (
              <p>No webhooks.</p>
            ) : (
              <div className="notification-table">
                <table className="glossary-table">
                  <thead>
                    <tr>
                      <th>Name</th>
                      <th>Address</th>
                      <th>Events</th>
                      <th>On</th>
                      <th aria-label="Actions" />
                    </tr>
                  </thead>
                  <tbody>
                    {settings.webhooks.map((row) => (
                      <tr key={row.id}>
                        <td>{row.name}</td>
                        <td className="notification-address">{row.url}</td>
                        <td>
                          {row.events.map((name) => (
                            <div key={name}>{EVENTS[name] ?? name}</div>
                          ))}
                        </td>
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`${row.name} is on`}
                            checked={row.is_active}
                            disabled={busy}
                            onChange={() =>
                              void run(async () => {
                                await api(`${BASE}/webhooks/${row.id}`, 'PATCH', {
                                  is_active: !row.is_active,
                                });
                                return `${row.name} is ${row.is_active ? 'off' : 'on'}.`;
                              })
                            }
                          />
                        </td>
                        <td>
                          <div className="notification-actions">
                            <Button
                              variant="secondary"
                              disabled={busy}
                              onClick={() => void test(`/webhooks/${row.id}/test`)}
                            >
                              Test
                            </Button>
                            <Button
                              variant="secondary"
                              disabled={busy}
                              onClick={() => {
                                setFormError('');
                                setEditing(row);
                              }}
                            >
                              Edit
                            </Button>
                            <Button
                              variant="secondary"
                              disabled={busy}
                              onClick={() => replaceSecret(row)}
                            >
                              New secret
                            </Button>
                            <Button variant="secondary" disabled={busy} onClick={() => remove(row)}>
                              Delete
                            </Button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}
        {settings && (
          <section aria-labelledby="notification-deliveries">
            <header>
              <h3 id="notification-deliveries">Recent deliveries</h3>
              {settings.failed_deliveries > 0 && (
                <span className="error">{settings.failed_deliveries} failed</span>
              )}
            </header>
            {settings.deliveries.length === 0 ? (
              <p>Nothing was sent yet.</p>
            ) : (
              <div className="notification-table">
                <table className="glossary-table">
                  <thead>
                    <tr>
                      <th>Time</th>
                      <th>To</th>
                      <th>Notification</th>
                      <th>State</th>
                      <th aria-label="Actions" />
                    </tr>
                  </thead>
                  <tbody>
                    {settings.deliveries.map((row) => (
                      <tr key={row.id}>
                        <td>{new Date(row.created_at).toLocaleString()}</td>
                        <td>
                          {row.receiver}
                          <br />
                          <span className="muted">
                            {row.channel === 'email' ? 'Email' : 'Webhook'}
                          </span>
                        </td>
                        <td>{row.title}</td>
                        <td>
                          {row.status === 'PENDING' && row.attempts > 0
                            ? `Waiting, tried ${row.attempts} time${row.attempts > 1 ? 's' : ''}`
                            : STATUS[row.status]}
                          {row.last_error && row.status !== 'SKIPPED' && (
                            <>
                              <br />
                              <span className="muted">{row.last_error}</span>
                            </>
                          )}
                        </td>
                        <td>
                          {row.status === 'FAILED' && (
                            <Button
                              variant="secondary"
                              disabled={busy}
                              onClick={() =>
                                void run(async () => {
                                  await api(`${BASE}/deliveries/${row.id}/retry`, 'POST', {});
                                  return 'It will be sent again.';
                                })
                              }
                            >
                              Send again
                            </Button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        )}
      </div>
      {editing && (
        <ActionDialog
          title={edited ? `Edit ${edited.name}` : 'Add webhook'}
          onClose={() => setEditing(null)}
        >
          <form onSubmit={(event) => void save(event)}>
            <label className="dialog-field">
              Name
              <input name="name" required maxLength={100} defaultValue={edited?.name} autoFocus />
            </label>
            <label className="dialog-field">
              Address
              <input
                name="url"
                type="url"
                required
                maxLength={2000}
                placeholder="https://"
                defaultValue={edited?.url}
              />
            </label>
            <fieldset className="choice-list">
              <legend>Call it when</legend>
              {eventNames.map((name) => (
                <label key={name}>
                  <input
                    type="checkbox"
                    name="events"
                    value={name}
                    defaultChecked={edited ? edited.events.includes(name) : true}
                  />
                  {EVENTS[name]}
                </label>
              ))}
            </fieldset>
            {formError && (
              <p className="error" role="alert">
                {formError}
              </p>
            )}
            <div className="dialog-actions">
              <Button variant="secondary" disabled={busy} onClick={() => setEditing(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy}>
                Save
              </Button>
            </div>
          </form>
        </ActionDialog>
      )}
      {secret && (
        <ActionDialog title={`Secret of ${secret.name}`} onClose={() => setSecret(null)}>
          <p>
            The receiver checks the signature of each call with this secret. Copy it now; it is not
            shown again.
          </p>
          <label className="dialog-field">
            Secret
            <input readOnly value={secret.value} onFocus={(event) => event.target.select()} />
          </label>
          <div className="dialog-actions">
            <Button onClick={() => setSecret(null)}>Done</Button>
          </div>
        </ActionDialog>
      )}
    </div>
  );
}
