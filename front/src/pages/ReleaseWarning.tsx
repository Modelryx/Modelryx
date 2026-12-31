import { Link } from 'react-router-dom';
import './ReleaseWarning.css';

type ComponentRef = {
  item_id: string;
  item_number: string;
  item_name: string;
  revision_id: string;
  revision_code: string;
};

export type AvoidedStandardPart = ComponentRef & {
  standard_status: 'RESTRICTED' | 'OBSOLETE';
  /** A preferred or approved part with the same sizes, when one is known. */
  alternative: {
    item_id: string;
    item_number: string;
    item_name: string;
    revision_id: string | null;
    standard_status: 'PREFERRED' | 'APPROVED';
    described: string;
  } | null;
};

export type ReleaseWarningData = {
  components: ComponentRef[];
  /** Components that this user cannot open. */
  hidden_count: number;
  /** Restricted or obsolete standard parts at any level (part classification C4). */
  standard_parts?: AvoidedStandardPart[];
  standard_parts_hidden_count?: number;
};

const revisionLink = (row: { item_id: string; revision_id: string | null }) =>
  row.revision_id
    ? `/items/${encodeURIComponent(row.item_id)}/revisions/${encodeURIComponent(row.revision_id)}`
    : `/items/${encodeURIComponent(row.item_id)}`;

/**
 * What a release should know about its components: those still in work, and restricted or
 * obsolete standard parts. Neither stops the release.
 */
export function ReleaseWarning({ warning }: { warning?: ReleaseWarningData | null }) {
  if (!warning) return null;
  return (
    <>
      <InWork warning={warning} />
      <AvoidedParts
        parts={warning.standard_parts ?? []}
        hidden={warning.standard_parts_hidden_count ?? 0}
      />
    </>
  );
}

function InWork({ warning }: { warning: ReleaseWarningData }) {
  const { components, hidden_count: hidden } = warning;
  const count = components.length + hidden;
  if (!count) return null;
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
              <Link to={revisionLink(row)}>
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

function AvoidedParts({ parts, hidden }: { parts: AvoidedStandardPart[]; hidden: number }) {
  const count = parts.length + hidden;
  if (!count) return null;
  return (
    <section
      className="release-warning"
      aria-label="Restricted or obsolete standard parts"
      role="status"
    >
      <strong>
        {count} component{count === 1 ? ' is a' : 's are'} restricted or obsolete standard part
        {count === 1 ? '' : 's'}
      </strong>
      <p>
        You can release now. Obsolete parts should not be used in new designs, and restricted parts
        only with a reviewer’s agreement.
      </p>
      {parts.length > 0 && (
        <ul>
          {parts.map((row) => (
            <li key={row.revision_id}>
              <Link to={revisionLink(row)}>
                {row.item_number} · Revision {row.revision_code}
              </Link>{' '}
              {row.item_name}: {row.standard_status === 'OBSOLETE' ? 'Obsolete' : 'Restricted'}
              {row.alternative && (
                <>
                  . Use{' '}
                  <Link to={revisionLink(row.alternative)}>{row.alternative.item_number}</Link>{' '}
                  {row.alternative.item_name} (
                  {row.alternative.standard_status === 'PREFERRED' ? 'Preferred' : 'Approved'})
                  instead
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      {hidden > 0 && (
        <p>
          {hidden} {parts.length > 0 ? 'more ' : ''}
          {hidden === 1 ? 'is' : 'are'} in projects you cannot open.
        </p>
      )}
    </section>
  );
}
