import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowUpRight,
  Bell,
  CheckCheck,
  CircleCheck,
  Clock3,
  MailOpen,
  RefreshCw,
} from 'lucide-react';
import { Button } from '../components/Button';
import { PageHeader } from '../components/PageHeader';
import {
  ListSearch,
  matchesQuery,
  readable,
  shortDate,
  ViewOptions,
} from '../components/ListTools';
import { api, type UserNotification } from '../workflow-api';

function notificationTarget(row: UserNotification) {
  const { item_id, revision_id } = row.details;
  if (typeof item_id !== 'string' || !item_id) return null;
  const item = '/items/' + encodeURIComponent(item_id);
  return typeof revision_id === 'string' && revision_id
    ? { label: 'Open revision', path: item + '/revisions/' + encodeURIComponent(revision_id) }
    : { label: 'Open item', path: item };
}

export function Notifications() {
  const [rows, setRows] = useState<UserNotification[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const latest = useRef(0);
  const load = useCallback(async () => {
    const id = ++latest.current;
    setError('');
    setLoading(true);
    try {
      const result = await api<UserNotification[]>('/me/notifications?limit=100');
      if (id === latest.current) setRows(result);
    } catch (reason) {
      if (id === latest.current)
        setError(reason instanceof Error ? reason.message : 'Unable to load notifications.');
    } finally {
      if (id === latest.current) setLoading(false);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load]);

  const markRead = async (row?: UserNotification) => {
    if (row?.read_at || saving) return;
    setSaving(true);
    setError('');
    try {
      if (row) await api('/me/notifications/' + encodeURIComponent(row.id) + '/read', 'POST', {});
      else await api('/me/notifications/read-all', 'POST', {});
      window.dispatchEvent(new Event('modelryx-notifications-changed'));
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to update notifications.');
    } finally {
      setSaving(false);
    }
  };
  const unread = rows.filter((row) => !row.read_at).length;
  const visible = rows.filter(
    (row) =>
      (filter === 'all' || (filter === 'unread' ? !row.read_at : !!row.read_at)) &&
      matchesQuery(query, row.title, row.message, readable(row.kind))
  );
  return (
    <section className="notifications-page">
      <PageHeader
        title="Notifications"
        actions={
          <>
            <Button variant="secondary" disabled={loading || saving} onClick={() => void load()}>
              <RefreshCw size={15} />
              Refresh
            </Button>
            <Button disabled={!unread || loading || saving} onClick={() => void markRead()}>
              <CheckCheck size={16} />
              Mark all read
            </Button>
          </>
        }
      />
      <div className="list-tools">
        <ViewOptions
          label="Notification status"
          options={[
            { key: 'all', label: 'All', count: rows.length },
            { key: 'unread', label: 'Unread', count: unread },
            { key: 'read', label: 'Read', count: rows.length - unread },
          ]}
          value={filter}
          onChange={setFilter}
        />
        <ListSearch
          label="Search notifications"
          value={query}
          onChange={setQuery}
          placeholder="Search notifications"
        />
      </div>
      {error && (
        <div className="section-error" role="alert">
          {error}
          <Button variant="secondary" onClick={() => void load()}>
            Reload
          </Button>
        </div>
      )}
      {loading && <p role="status">Loading notifications…</p>}
      {!loading && !error && !visible.length && (
        <div className="list-empty">
          <CircleCheck size={26} />
          <h2>
            {query.trim()
              ? 'No matching notifications'
              : filter === 'read'
                ? 'No read notifications'
                : 'You’re all caught up'}
          </h2>
          <p>
            {query.trim()
              ? 'Try a different keyword or status.'
              : 'Workflow updates and checkout warnings will appear here.'}
          </p>
        </div>
      )}
      {visible.length > 0 && (
        <div className="notice-feed" aria-busy={loading || saving}>
          {visible.map((row) => {
            const target = notificationTarget(row);
            const { expires_at, due_at } = row.details;
            return (
              <article key={row.id} className="notice-entry" data-unread={!row.read_at}>
                <div className="notice-indicator">
                  {row.read_at ? <MailOpen size={17} /> : <Bell size={17} />}
                </div>
                <div className="notice-body">
                  <header>
                    <h2>{row.title}</h2>
                    {!row.read_at && <span className="unread-flag">New</span>}
                  </header>
                  <p>{row.message}</p>
                  <div className="notice-meta">
                    <time dateTime={row.created_at}>{shortDate(row.created_at)}</time>
                    {typeof expires_at === 'string' && (
                      <span>
                        <Clock3 size={13} />
                        Expires {shortDate(expires_at)}
                      </span>
                    )}
                    {typeof due_at === 'string' && (
                      <span>
                        <Clock3 size={13} />
                        Due {shortDate(due_at)}
                      </span>
                    )}
                  </div>
                </div>
                <div className="notice-links">
                  {target && (
                    <Link
                      className="line-action"
                      to={target.path}
                      onClick={() => void markRead(row)}
                    >
                      {target.label}
                      <ArrowUpRight size={14} />
                    </Link>
                  )}
                  {!row.read_at && (
                    <Button
                      variant="secondary"
                      disabled={saving || loading}
                      onClick={() => void markRead(row)}
                    >
                      Mark read
                    </Button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
      {rows.length === 100 && <p className="list-hint">Showing the latest 100 notifications.</p>}
    </section>
  );
}
