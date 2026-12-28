import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { Revision } from '../api';
import {
  REVISION_PANEL_TASKS,
  REVISION_TASKS,
  RevisionStatusAndActions,
} from './RevisionNavigation';

const revision = {
  id: 'r1',
  revision_code: 'B',
  cad_system: 'Inventor',
  native_format: 'ipt',
  state: 'READY',
  lifecycle_state: 'WORKING',
  approval_status: null,
  checkout_status: 'AVAILABLE',
  created_at: '2026-12-01T10:00:00Z',
} as Revision;

function stubLifecycleFetch() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const body = url.includes('content-snapshots')
        ? [{ id: 's1', sequence: 1 }]
        : url.includes('approval-groups')
          ? [{ id: 'g1', name: 'Design', path: 'Design', eligible_member_count: 1 }]
          : [];
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    })
  );
}

describe('Revision actions', () => {
  it('opens lifecycle actions through the callback instead of a task page', async () => {
    stubLifecycleFetch();
    const onLifecycleAction = vi.fn();
    render(
      <MemoryRouter>
        <RevisionStatusAndActions
          itemId="i1"
          revision={revision}
          basePath="/items/i1/revisions/r1"
          availability={{
            is_creator: true,
            can_review: false,
            can_release: true,
            release_blocker: null,
            can_generate: false,
            worker_configured: false,
          }}
          canEdit
          canReview={false}
          activeSection="overview"
          onLifecycleAction={onLifecycleAction}
        />
      </MemoryRouter>
    );
    const primary = await screen.findByRole('button', { name: 'Request approval' });
    await userEvent.click(primary);
    expect(onLifecycleAction).toHaveBeenCalledWith('approval');

    await userEvent.click(screen.getByRole('button', { name: /More/ }));
    await userEvent.click(screen.getByRole('menuitem', { name: 'Release revision' }));
    expect(onLifecycleAction).toHaveBeenLastCalledWith('release');
    expect(screen.queryByRole('link', { name: 'Release revision' })).not.toBeInTheDocument();
  });

  it('offers Make drawing only when the CAD worker can make one', async () => {
    stubLifecycleFetch();
    const view = (canMakeDrawing: boolean) => (
      <MemoryRouter>
        <RevisionStatusAndActions
          itemId="i1"
          revision={{ ...revision, cad_system: 'FreeCAD' }}
          basePath="/items/i1/revisions/r1"
          availability={{
            is_creator: false,
            can_review: false,
            can_release: false,
            release_blocker: null,
            can_generate: false,
            worker_configured: false,
            can_edit_cad: true,
            can_make_drawing: canMakeDrawing,
          }}
          canEdit
          canReview={false}
          activeSection="overview"
        />
      </MemoryRouter>
    );
    const { rerender } = render(view(true));
    await userEvent.click(await screen.findByRole('button', { name: /More/ }));
    expect(screen.getByRole('menuitem', { name: 'Make drawing' })).toHaveAttribute(
      'href',
      '/items/i1/revisions/r1?section=cad-drawing'
    );
    // Without this, the link opens an empty page.
    expect(REVISION_PANEL_TASKS).toContain('cad-drawing');
    expect(REVISION_PANEL_TASKS.every((task) => task in REVISION_TASKS)).toBe(true);
    rerender(view(false));
    expect(screen.queryByRole('menuitem', { name: 'Make drawing' })).not.toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Edit CAD dimensions' })).toBeInTheDocument();
  });

  it('offers Edit CAD dimensions only when CAD editing is available', async () => {
    stubLifecycleFetch();
    const availability = {
      is_creator: false,
      can_review: false,
      can_release: false,
      release_blocker: null,
      can_generate: false,
      worker_configured: false,
    };
    const view = (canEditCad: boolean) => (
      <MemoryRouter>
        <RevisionStatusAndActions
          itemId="i1"
          revision={{ ...revision, cad_system: 'FreeCAD' }}
          basePath="/items/i1/revisions/r1"
          availability={{ ...availability, can_edit_cad: canEditCad }}
          canEdit
          canReview={false}
          activeSection="overview"
        />
      </MemoryRouter>
    );
    const { rerender } = render(view(true));
    await userEvent.click(await screen.findByRole('button', { name: /More/ }));
    expect(screen.getByRole('menuitem', { name: 'Edit CAD dimensions' })).toHaveAttribute(
      'href',
      '/items/i1/revisions/r1?section=cad-edit'
    );
    rerender(view(false));
    expect(screen.queryByRole('menuitem', { name: 'Edit CAD dimensions' })).not.toBeInTheDocument();
  });
});
