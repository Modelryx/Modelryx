import { Link } from 'react-router-dom';
import './ReleaseWarning.css';

export type ReleaseWarningData = {
  components: {
    item_id: string;
    item_number: string;
    item_name: string;
    revision_id: string;
    revision_code: string;
  }[];
  /** Components that this user cannot open. */
  hidden_count: number;
};

/** Components of a release that are not released themselves. It does not stop the release. */
export function ReleaseWarning({ warning }: { warning?: ReleaseWarningData | null }) {
  if (!warning) return null;
  const { components, hidden_count: hidden } = warning;
  const count = components.length + hidden;
  return (
    <section className="release-warning" aria-label="Components in work" role="status">
      <strong>
        {count} component{count === 1 ? ' is' : 's are'} still in work
      </strong>
      <p>
        You can release now. The release keeps the exact versions used today, but{' '}
        {count === 1 ? 'this component' : 'these components'} can still change afterwards.
      </p>
      {components.length > 0 && (
        <ul>
          {components.map((row) => (
            <li key={row.revision_id}>
              <Link
                to={`/items/${encodeURIComponent(row.item_id)}/revisions/${encodeURIComponent(row.revision_id)}`}
              >
                {row.item_number} · Revision {row.revision_code}
              </Link>{' '}
              {row.item_name}
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 && (
        <p>
          {hidden} {components.length > 0 ? 'more ' : ''}
          {hidden === 1 ? 'is' : 'are'} in projects you cannot open.
        </p>
      )}
    </section>
  );
}
