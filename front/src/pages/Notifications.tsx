import { useEffect, useState } from 'react';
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
import { ListSearch, shortDate, ViewOptions } from '../components/ListTools';
import { api, type UserNotification } from '../workflow-api';

function notificationTarget(row: UserNotification) {
  if (row.entity_type === 'backup') return { label: 'Open operations', path: '/admin' };
  if (row.entity_type === 'staging_session' && row.entity_id)
    return {
      label: 'Open check-in',
      path: '/stages?stageId=' + encodeURIComponent(row.entity_id),
    };
  if (row.entity_type === 'change_request' && row.entity_id)
    return {
      label: 'Open request',
      path: '/change-requests/' + encodeURIComponent(row.entity_id),
    };
  const { item_id, revision_id, note_id } = row.details;
  if (typeof item_id !== 'string' || !item_id) return null;
  const item = '/items/' + encodeURIComponent(item_id);
  if (typeof revision_id === 'string' && typeof note_id === 'string')
    return {
      label: 'Open note',
      path: `${item}/revisions/${encodeURIComponent(revision_id)}?section=preview&note=${encodeURIComponent(note_id)}`,
    };
  return typeof revision_id === 'string' && revision_id
    ? { label: 'Open revision', path: item + '/revisions/' + encodeURIComponent(revision_id) }
    : { label: 'Open item', path: item };
}

export function Notifications() {
  const pageSize = 50;
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<{
    rows: UserNotification[];
    total: number;
    unread: number;
    offset: number;
  }>({ rows: [], total: 0, unread: 0, offset: 0 });
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const [revision, setRevision] = useState(0);
  const refresh = () => setRevision((value) => value + 1);
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError('');
    const timer = window.setTimeout(
      async () => {
        try {
          const params = new URLSearchParams({
            limit: String(pageSize),
            offset: String(offset),
            state: filter,
            q: query.trim(),
          });
          const result = await api<typeof page>('/me/notifications/page?' + params);
          if (!cancelled) {
            setPage(result);
            if (offset !== result.offset) setOffset(result.offset);
          }
        } catch (reason) {
          if (!cancelled)
            setError(reason instanceof Error ? reason.message : 'Unable to load notifications.');
        } finally {
          if (!cancelled) setLoading(false);
        }
      },
      query ? 200 : 0
    );
    return () => {
      window.clearTimeout(timer);
      cancelled = true;
    };
  }, [offset, filter, query, revision]);

  const markRead = async (row?: UserNotification) => {
    if (row?.read_at || saving) return;
    setSaving(true);
    setError('');
    try {
      if (row) await api('/me/notifications/' + encodeURIComponent(row.id) + '/read', 'POST', {});
      else await api('/me/notifications/read-all', 'POST', {});
      window.dispatchEvent(new Event('modelryx-notifications-changed'));
      refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Unable to update notifications.');
    } finally {
      setSaving(false);
    }
  };
  const { rows: visible, total, unread } = page;
  const count = filter === 'unread' ? unread : filter === 'read' ? total - unread : total;
  return (
    <section className="notifications-page">
      <PageHeader
        title="Notifications"
        actions={
          <>
            <Button variant="secondary" disabled={loading || saving} onClick={refresh}>
              <RefreshCw size={15} />
              Refresh
            </Button>
            <Button
              disabled={!unread || loading || saving || !!query.trim()}
              title={query.trim() ? 'Clear search to mark all notifications read' : undefined}
              onClick={() => void markRead()}
            >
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
            { key: 'all', label: 'All', count: total },
            { key: 'unread', label: 'Unread', count: unread },
            { key: 'read', label: 'Read', count: total - unread },
          ]}
          value={filter}
          onChange={(value) => {
            setFilter(value);
            setOffset(0);
          }}
        />
        <ListSearch
          label="Search notifications"
          value={query}
          onChange={(value) => {
            setQuery(value.slice(0, 200));
            setOffset(0);
          }}
          placeholder="Search notifications"
        />
      </div>
      {error && (
        <div className="section-error" role="alert">
          {error}
          <Button variant="secondary" onClick={refresh}>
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
      {!error && !loading && visible.length > 0 && (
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
      {!error && count > pageSize && (
        <nav className="dialog-actions" aria-label="Notification pages">
          <Button
            variant="secondary"
            disabled={loading || saving || !offset}
            onClick={() => setOffset(offset - pageSize)}
          >
            Previous
          </Button>
          <span>
            {offset + 1}–{Math.min(offset + pageSize, count)} of {count}
          </span>
          <Button
            variant="secondary"
            disabled={loading || saving || offset + pageSize >= count}
            onClick={() => setOffset(offset + pageSize)}
          >
            Next
          </Button>
        </nav>
      )}
    </section>
  );
}
