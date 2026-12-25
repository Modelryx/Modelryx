import {
  Activity,
  Files,
  GitBranch,
  Info,
  ListTree,
  Network,
  SlidersHorizontal,
} from 'lucide-react';
import { revisionViewPath } from './RevisionNavigation';
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import type { Item, Revision } from '../api';
import { useResource } from '../components/ResourceState';

type ActivityEntry = {
  id: string;
  action: string;
  changed_by: string;
  occurred_at: string;
};

type RevisionInsight = {
  code: string;
  severity: 'warning' | 'info';
  title: string;
  message: string;
  /** Without a revision for a library part that has no CAD file yet. */
  related: {
    item_id: string;
    revision_id: string | null;
    item_number: string;
    revision_code: string | null;
  }[];
};

type RevisionInsights = { insights?: RevisionInsight[] };

const KEY_PROPERTY_LIMIT = 6;
const ACTIVITY_LIMIT = 5;

function scalarEntries(values?: Record<string, unknown> | null) {
  return Object.entries(values ?? {}).filter(
    ([, value]) =>
      value !== null &&
      value !== undefined &&
      value !== '' &&
      (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean')
  );
}

function humanize(text: string) {
  return text.replaceAll('_', ' ').replaceAll('.', ' ');
}

/**
 * Model-first revision overview: the model image leads, with the identity, a few key
 * properties and recent activity beside it. Lifecycle, processing and checkout state are
 * shown by the status chips in the page header, so they are not repeated here.
 */
export function RevisionOverview({
  item,
  revision,
  basePath,
  versionId,
  thumbnail,
}: {
  item: Item;
  revision: Revision;
  basePath: string;
  versionId?: string;
  thumbnail: ReactNode;
}) {
  const activity = useResource<ActivityEntry[]>(`${basePath}/history`);
  // Fetched after the history so a slow or failed check never holds up the overview.
  const insightsResource = useResource<RevisionInsights>(`/ai${basePath}/insights`);
  const insights = Array.isArray(insightsResource.data?.insights)
    ? insightsResource.data.insights
    : [];
  const properties = scalarEntries(revision.metadata_json);
  const recent = [...(activity.data ?? [])]
    .sort((a, b) => b.occurred_at.localeCompare(a.occurred_at))
    .slice(0, ACTIVITY_LIMIT);
  const details: [string, ReactNode][] = [
    ['Item number', item.item_number],
    ['Type', humanize(item.item_type)],
    ['CAD system', revision.cad_system || '—'],
    ['Native format', revision.native_format || '—'],
    ['Created', new Date(revision.created_at).toLocaleDateString()],
  ];
  return (
    <div className="revision-overview">
      <div className="revision-overview-model">
        {thumbnail}
        <nav className="overview-links" aria-label="Revision shortcuts">
          {item.item_type === 'ASSEMBLY' && (
            <Link to={revisionViewPath(basePath, 'structure', versionId)}>
              <ListTree size={16} />
              BOM
            </Link>
          )}
          <Link to={revisionViewPath(basePath, 'relationships', versionId)}>
            <Network size={16} />
            Where used
          </Link>
          <Link to={revisionViewPath(basePath, 'revision-files', versionId)}>
            <Files size={16} />
            Files
          </Link>
          <Link to={revisionViewPath(basePath, 'versions', versionId)}>
            <GitBranch size={16} />
            Versions
          </Link>
        </nav>
      </div>
      <div className="revision-overview-side">
        <section className="overview-card" aria-labelledby="overview-details-title">
          <h3 id="overview-details-title">
            <Info size={16} />
            Details
          </h3>
          <dl className="overview-facts">
            {details.map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          {item.description && <p className="overview-description">{item.description}</p>}
        </section>
        <section className="overview-card" aria-labelledby="overview-properties-title">
          <header>
            <h3 id="overview-properties-title">
              <SlidersHorizontal size={16} />
              Key properties
            </h3>
            <Link to={revisionViewPath(basePath, 'properties', versionId)}>All properties</Link>
          </header>
          {properties.length ? (
            <dl className="overview-facts">
              {properties.slice(0, KEY_PROPERTY_LIMIT).map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{String(value)}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="overview-empty">No declared properties on this revision.</p>
          )}
        </section>
        {insights.length > 0 && (
          <section className="overview-card" aria-labelledby="overview-insights-title">
            <h3 id="overview-insights-title">Insights</h3>
            <ul className="overview-insights">
              {insights.map((insight) => (
                <li key={insight.code} data-severity={insight.severity}>
                  <strong>{insight.title}</strong>
                  <p>{insight.message}</p>
                  {insight.related.length > 0 && (
                    <p className="overview-insight-related">
                      {insight.related.map((related, index) => (
                        <span key={related.revision_id ?? related.item_id}>
                          {index > 0 && ', '}
                          {related.revision_id ? (
                            <Link to={`/items/${related.item_id}/revisions/${related.revision_id}`}>
                              {related.item_number} rev {related.revision_code}
                            </Link>
                          ) : (
                            <Link to={`/items/${related.item_id}`}>{related.item_number}</Link>
                          )}
                        </span>
                      ))}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          </section>
        )}
      </div>
      <section className="overview-card" aria-labelledby="overview-activity-title">
        <header>
          <h3 id="overview-activity-title">
            <Activity size={16} />
            Recent activity
          </h3>
          <Link to={revisionViewPath(basePath, 'history', versionId)}>Full history</Link>
        </header>
        {activity.loading ? (
          <p className="overview-empty" role="status">
            Loading activity…
          </p>
        ) : activity.error ? (
          <p className="overview-empty">Activity is unavailable.</p>
        ) : recent.length ? (
          <ol className="overview-activity">
            {recent.map((entry) => (
              <li key={entry.id}>
                <span>{humanize(entry.action)}</span>
                <small>
                  {entry.changed_by} · {new Date(entry.occurred_at).toLocaleString()}
                </small>
              </li>
            ))}
          </ol>
        ) : (
          <p className="overview-empty">No activity yet.</p>
        )}
      </section>
    </div>
  );
}
