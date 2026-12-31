import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import type { Revision } from '../api';
import {
  useRevisionLifecycle,
  type RevisionLifecycleAction,
  type RevisionReleaseBlocker,
} from './RevisionLifecycle';

/** A tab is a place: one or more views that belong together. A tab never runs a command. */
export type RevisionTab = { label: string; views: { id: string; label: string }[] };

export function revisionTabs(isAssembly: boolean, hasSizes = false): RevisionTab[] {
  return [
    { label: 'Overview', views: [{ id: 'overview', label: 'Overview' }] },
    {
      label: 'Model',
      views: [
        { id: 'preview', label: 'Model' },
        ...(hasSizes ? [{ id: 'sizes', label: 'Sizes' }] : []),
      ],
    },
    { label: 'Properties', views: [{ id: 'properties', label: 'Properties' }] },
    {
      label: 'Files',
      views: [
        { id: 'revision-files', label: 'Artifacts' },
        { id: 'revision-attachments', label: 'Attachments' },
      ],
    },
    {
      label: 'Structure',
      views: [
        { id: 'structure', label: 'BOM' },
        { id: 'relationships', label: 'Relationships' },
        ...(isAssembly ? [{ id: 'intelligence', label: 'BOM Intelligence' }] : []),
      ],
    },
    {
      label: 'Activity',
      views: [
        { id: 'stages', label: 'Processing' },
        { id: 'versions', label: 'Versions' },
        { id: 'history', label: 'History' },
      ],
    },
  ];
}

/** Commands open as their own task view, with a way back, instead of inside a tab. */
export const REVISION_TASKS: Record<string, string> = {
  compare: 'Compare revisions',
  edit: 'Edit revision',
  'cad-edit': 'Edit CAD dimensions',
  'cad-drawing': 'Make drawing',
  generate: 'Generate metadata & preview',
  review: 'Review',
  approval: 'Request approval',
  release: 'Release revision',
  withdraw: 'Withdraw review request',
};

/** The tasks that open in a panel beside the revision. The others open as a page. */
export const REVISION_PANEL_TASKS = ['edit', 'cad-edit', 'cad-drawing', 'generate', 'compare'];

export const snapshotViews = ['overview', 'versions', 'preview', 'structure', 'revision-files'];

export function revisionViewPath(basePath: string, view: string, versionId?: string) {
  const query = new URLSearchParams({
    ...(view === 'overview' ? {} : { section: view }),
    ...(versionId ? { version: versionId } : {}),
  }).toString();
  return query ? `${basePath}?${query}` : basePath;
}

/** Six flat tabs, and small view switches under a tab that holds more than one view. */
export function RevisionTabs({
  tabs,
  activeSection,
  basePath,
  versionId,
}: {
  tabs: RevisionTab[];
  activeSection: string;
  basePath: string;
  versionId?: string;
}) {
  const active = tabs.find((tab) => tab.views.some((view) => view.id === activeSection));
  return (
    <nav className="revision-tabs" aria-label="Revision sections">
      <div className="revision-tab-row">
        {tabs.map((tab) => (
          <Link
            key={tab.label}
            className="revision-tab"
            aria-current={tab === active ? 'page' : undefined}
            to={revisionViewPath(basePath, tab.views[0].id, versionId)}
          >
            {tab.label}
          </Link>
        ))}
      </div>
      {active && active.views.length > 1 && (
        <div className="revision-view-switch" aria-label={`${active.label} views`} role="group">
          {active.views.map((view) => (
            <Link
              key={view.id}
              aria-current={view.id === activeSection ? 'true' : undefined}
              to={revisionViewPath(basePath, view.id, versionId)}
            >
              {view.label}
            </Link>
          ))}
        </div>
      )}
    </nav>
  );
}

const words = (value: string | null | undefined) =>
  value
    ? value
        .toLowerCase()
        .replaceAll('_', ' ')
        .replace(/^./, (c) => c.toUpperCase())
    : '';

/** Lifecycle, processing and checkout as chips, always visible in the header. */
export function RevisionStatusChips({ revision, review }: { revision: Revision; review: string }) {
  const lifecycle = revision.lifecycle_state;
  return (
    <div className="revision-chips" aria-label="Revision status">
      <span className={`revision-chip revision-chip--${lifecycle.toLowerCase()}`}>
        {words(lifecycle)}
      </span>
      <span
        className={`revision-chip${revision.state.startsWith('READY') ? ' revision-chip--ok' : ''}`}
      >
        Processing: {words(revision.state)}
      </span>
      <span className="revision-chip">Checkout: {words(revision.checkout_status)}</span>
      {revision.approval_status && (
        <span className="revision-chip">Approval: {words(revision.approval_status)}</span>
      )}
      <span className="revision-chip-text">{review}</span>
    </div>
  );
}

type Availability = {
  is_creator: boolean;
  can_review: boolean;
  can_release: boolean;
  release_blocker: RevisionReleaseBlocker | null;
  can_generate: boolean;
  worker_configured: boolean;
  can_edit_cad?: boolean;
  can_make_drawing?: boolean;
};

type MenuEntry = { label: string; to?: string; onSelect?: () => void; disabledReason?: string };

/**
 * The revision's commands: one primary button that follows the lifecycle (review, release,
 * request approval or withdraw), Compare, and a More menu for the rest. Each opens its task view.
 */
export function RevisionStatusAndActions({
  itemId,
  revision,
  basePath,
  availability,
  canEdit,
  canReview,
  activeSection,
  onLifecycleAction,
}: {
  itemId: string;
  revision: Revision;
  basePath: string;
  availability: Availability | undefined;
  canEdit: boolean;
  canReview: boolean;
  activeSection: string;
  /** Opens request approval, release or withdraw in a dialog over the page. */
  onLifecycleAction?: (action: RevisionLifecycleAction) => void;
}) {
  const lifecycle = useRevisionLifecycle({
    itemId,
    revision,
    canEdit,
    canRelease: !!availability?.can_release,
    releaseBlocker: availability?.release_blocker,
    isCreator: !!availability?.is_creator,
  });
  const task = (id: string) => `${basePath}?section=${id}`;
  const enabled = lifecycle.choices.filter((choice) => choice.enabled);
  const reviewable = canReview && !!availability?.can_review;
  const lifecycleEntry = (action: RevisionLifecycleAction, label: string): MenuEntry =>
    onLifecycleAction
      ? { label, onSelect: () => onLifecycleAction(action) }
      : { label, to: task(action) };
  const primary: MenuEntry | undefined = reviewable
    ? { label: 'Review', to: task('review') }
    : enabled[0]
      ? lifecycleEntry(enabled[0].action, enabled[0].label)
      : undefined;
  const more: MenuEntry[] = [];
  if (
    availability?.is_creator &&
    canEdit &&
    revision.lifecycle_state === 'WORKING' &&
    revision.checkout_status !== 'CHECKED_OUT_BY_OTHER'
  )
    more.push({ label: 'Edit revision', to: task('edit') });
  if (availability?.can_edit_cad && revision.checkout_status !== 'CHECKED_OUT_BY_OTHER')
    more.push({ label: 'Edit CAD dimensions', to: task('cad-edit') });
  if (availability?.can_make_drawing && revision.checkout_status !== 'CHECKED_OUT_BY_OTHER')
    more.push({ label: 'Make drawing', to: task('cad-drawing') });
  if (availability?.can_generate)
    more.push(
      availability.worker_configured
        ? { label: 'Generate metadata & preview', to: task('generate') }
        : {
            label: 'Generate metadata & preview',
            disabledReason: 'No matching CAD worker is configured',
          }
    );
  for (const choice of lifecycle.choices) {
    if (!reviewable && choice === enabled[0]) continue;
    more.push(
      choice.enabled
        ? lifecycleEntry(choice.action, choice.label)
        : { label: choice.label, disabledReason: 'Not available for this revision right now' }
    );
  }
  more.push({
    label: 'Request a change',
    to: `/change-requests/new?${new URLSearchParams({ item: itemId, revision: revision.id })}`,
  });
  if (lifecycle.releaseBlocker?.change_id)
    more.push({
      label: 'Open change order to release',
      to: `/engineering-changes/${encodeURIComponent(lifecycle.releaseBlocker.change_id)}`,
    });
  const blocker =
    lifecycle.releaseBlocker && !lifecycle.releaseBlocker.change_id
      ? lifecycle.releaseBlocker.message
      : undefined;
  return (
    <div className="revision-command-bar">
      <div>
        <RevisionStatusChips revision={revision} review={lifecycle.status} />
        {blocker && <p className="revision-blocker">{blocker}</p>}
      </div>
      <div className="revision-actions">
        {lifecycle.failed && (
          <button type="button" className="button button--ghost" onClick={lifecycle.retry}>
            Retry status
          </button>
        )}
        <Link
          className="button button--secondary button-link"
          aria-current={activeSection === 'compare' ? 'page' : undefined}
          to={`${task('compare')}&to=${encodeURIComponent(revision.id)}`}
        >
          Compare
        </Link>
        {more.length > 0 && <MoreMenu entries={more} />}
        {primary?.to && (
          <Link className="button button--primary button-link" to={primary.to}>
            {primary.label}
          </Link>
        )}
        {primary?.onSelect && (
          <button type="button" className="button button--primary" onClick={primary.onSelect}>
            {primary.label}
          </button>
        )}
      </div>
    </div>
  );
}

function MoreMenu({ entries }: { entries: MenuEntry[] }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      setOpen(false);
      buttonRef.current?.focus();
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    window.requestAnimationFrame(() =>
      ref.current?.querySelector<HTMLElement>('[role="menuitem"]:not(:disabled)')?.focus()
    );
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);
  return (
    <div className="revision-more" ref={ref}>
      <button
        ref={buttonRef}
        type="button"
        className="button button--secondary"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
      >
        More <span aria-hidden="true">▾</span>
      </button>
      {open && (
        <div className="revision-more-menu" role="menu" aria-label="More revision actions">
          {entries.map((entry) =>
            entry.to ? (
              <Link key={entry.label} role="menuitem" to={entry.to} onClick={() => setOpen(false)}>
                {entry.label}
              </Link>
            ) : entry.onSelect ? (
              <button
                key={entry.label}
                type="button"
                role="menuitem"
                onClick={() => {
                  setOpen(false);
                  entry.onSelect?.();
                }}
              >
                {entry.label}
              </button>
            ) : (
              <button
                key={entry.label}
                type="button"
                role="menuitem"
                disabled
                title={entry.disabledReason}
              >
                {entry.label}
                <small>{entry.disabledReason}</small>
              </button>
            )
          )}
        </div>
      )}
    </div>
  );
}
