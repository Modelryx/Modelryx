import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AssistantProposal } from '../api';
import { setServerUrl } from '../config';
import { ActionProposalCard } from './ActionProposalCard';

const proposal: AssistantProposal = {
  id: 'p1',
  evidence_id: 'T1',
  tool_name: 'update_item_properties',
  risk: 'MEDIUM',
  status: 'PENDING',
  preview: {
    title: 'Update PRB-100 properties',
    summary: 'Change category of PRB-100.',
    changes: { category: { before: null, after: 'Brackets' } },
    persistent_change: 'The item record changes; the edit is audited.',
  },
  expires_at: '2026-12-15T23:00:00Z',
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe('Prepared change card', () => {
  it('shows before and after values and applies only on Confirm', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'POST' && url.endsWith('/p1/confirm')) {
        const body = JSON.parse(String(init.body));
        expect(body.confirmed).toBe(true);
        expect(body.idempotency_key).toMatch(/^[0-9a-f-]{36}$/);
        return json({ status: 'SUCCEEDED', result: { fields: ['category'] }, error: {} });
      }
      return json({ ...proposal, status: 'PENDING' });
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<ActionProposalCard proposal={proposal} />);
    expect(screen.getByText('Needs your confirmation')).toBeInTheDocument();
    const row = screen.getByRole('row', { name: /Category/ });
    expect(row).toHaveTextContent('(empty)');
    expect(row).toHaveTextContent('Brackets');
    // Rendering only reads the proposal's current state.
    expect(fetchMock.mock.calls.every(([, init]) => (init?.method ?? 'GET') === 'GET')).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Applied.');
    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
  });

  it('cancels without changing anything', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
        json({ ...proposal, status: init?.method === 'POST' ? 'CANCELLED' : 'PENDING' })
      )
    );
    render(<ActionProposalCard proposal={proposal} />);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(await screen.findByRole('status')).toHaveTextContent('Cancelled. Nothing was changed.');
  });

  it('shows a stale proposal from a reopened conversation without buttons', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ ...proposal, status: 'STALE' }))
    );
    render(<ActionProposalCard proposal={proposal} />);
    expect(await screen.findByRole('status')).toHaveTextContent('The record changed');
    expect(screen.queryByRole('button', { name: 'Confirm' })).not.toBeInTheDocument();
  });

  it('lists the revisions a draft change affects', () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ ...proposal, status: 'PENDING' }))
    );
    render(
      <ActionProposalCard
        proposal={{
          ...proposal,
          tool_name: 'create_change_request',
          preview: {
            title: 'Open a draft engineering change',
            reason: 'Cracks reported',
            affected: [{ item_number: 'PRB-100', revision: 'A', impact: 'Web 3 mm to 4 mm' }],
          },
        }}
      />
    );
    expect(screen.getByText('Reason: Cracks reported')).toBeInTheDocument();
    expect(screen.getByText('PRB-100 revision A: Web 3 mm to 4 mm')).toBeInTheDocument();
  });

  it('shows the review details and the outcome of a review request', async () => {
    const review: AssistantProposal = {
      ...proposal,
      id: 'p2',
      tool_name: 'request_review',
      preview: {
        title: 'Request review of PRB-100 rev A',
        summary: 'Submit PRB-100 rev A (Bracket) for review.',
        review: {
          required_approvals: 2,
          reviewers: 'Mechanical reviewers',
          due_in_hours: 72,
          content_version: 3,
          comment: 'Ready for release',
        },
        replaces: 'The pending review of an older content version becomes stale.',
      },
    };
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
        init?.method === 'POST'
          ? json({ status: 'SUCCEEDED', result: { approval_id: 'a1' }, error: {} })
          : json({ ...review, status: 'PENDING' })
      )
    );
    render(<ActionProposalCard proposal={review} />);
    expect(screen.getByText('Mechanical reviewers')).toBeInTheDocument();
    expect(screen.getByText('Ready for release')).toBeInTheDocument();
    expect(screen.getByText('within 72 hours')).toBeInTheDocument();
    expect(screen.getByText(/older content version becomes stale/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('status')).toHaveTextContent('review was requested');
  });

  it('starts a drawing with the date of the user and points to its panel', async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method !== 'POST') return json({ ...proposal, status: 'PENDING' });
        bodies.push(JSON.parse(String(init.body)));
        return json({
          status: 'SUCCEEDED',
          result: { status: 'APPLYING', follow_path: '/items/i1/revisions/r1?section=cad-drawing' },
          error: {},
        });
      })
    );
    render(
      <MemoryRouter>
        <ActionProposalCard
          proposal={{
            ...proposal,
            tool_name: 'make_drawing',
            preview: { title: 'Make a drawing of PLATE-1 rev A', summary: 'An A3 sheet.' },
          }}
        />
      </MemoryRouter>
    );
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('status')).toHaveTextContent('is making the drawing');
    expect(bodies).toEqual([
      expect.objectContaining({
        confirmed: true,
        local_date: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/),
      }),
    ]);
    expect(screen.getByRole('link', { name: 'Follow the drawing' })).toHaveAttribute(
      'href',
      '/items/i1/revisions/r1?section=cad-drawing'
    );
  });

  const part: AssistantProposal = {
    ...proposal,
    tool_name: 'create_part',
    preview: {
      title: 'Make a new part: Motor plate',
      sizes: [
        { label: 'Width', value: '100 mm', assumed: false },
        { label: 'Hole: position', value: '(9, 9)', assumed: true },
      ],
      left_out: ['1 mm chamfers'],
    },
  };
  const ready = {
    status: 'READY',
    file_name: 'Motor plate.FCStd',
    can_check_in: true,
    detail: null,
    measured: { size_mm: [100, 60, 10.00000001] },
    files: { source: { url: '/api/v1/part-drafts/p1/files/source' } },
  };

  it('marks the assumed sizes of a new part and follows it until it is built', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === 'POST')
          return json({ status: 'SUCCEEDED', result: { part_draft_id: 'p1' }, error: {} });
        return String(input).includes('/part-drafts/p1')
          ? json(ready)
          : json({ ...part, status: 'PENDING' });
      })
    );
    setServerUrl('http://modelryx.test');
    vi.stubGlobal(
      'URL',
      Object.assign(URL, { createObjectURL: () => 'blob:x', revokeObjectURL: () => {} })
    );
    render(
      <MemoryRouter>
        <ActionProposalCard proposal={part} />
      </MemoryRouter>
    );
    expect(screen.getAllByText('assumed')).toHaveLength(1);
    expect(screen.getByRole('row', { name: /Hole: position/ })).toHaveTextContent('assumed');
    expect(screen.getByText(/Not included: 1 mm chamfers/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByText(/It measures 100 × 60 × 10 mm/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Look at it and check it in' })).toHaveAttribute(
      'href',
      `/new-parts/${part.id}`
    );
    fireEvent.click(screen.getByRole('button', { name: 'Download CAD file' }));
    await waitFor(() =>
      expect(vi.mocked(fetch).mock.calls.map(([url]) => String(url))).toContainEqual(
        expect.stringContaining('/api/v1/part-drafts/p1/files/source')
      )
    );
    expect(screen.queryByText('Applied.')).toBeNull();
  });

  it('shows a part of a reopened conversation, also one that failed or is gone', async () => {
    let draft: Response = json({ ...ready, status: 'FAILED', detail: 'No solid', files: {} });
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) =>
        String(input).includes('/part-drafts/p1') ? draft : json({ ...part, status: 'EXECUTED' })
      )
    );
    const { unmount } = render(<ActionProposalCard proposal={part} />);
    expect(await screen.findByText('The part could not be built: No solid')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Download CAD file' })).toBeNull();
    unmount();
    draft = json({ detail: 'Part draft not found' }, 404);
    render(<ActionProposalCard proposal={part} />);
    expect(await screen.findByText(/are deleted after a few days/)).toBeInTheDocument();
  });

  it('points to the revision after a confirmed CAD edit starts', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
        init?.method === 'POST'
          ? json({
              status: 'SUCCEEDED',
              result: {
                status: 'APPLYING',
                follow_path: '/items/i1/revisions/r1?section=cad-edit',
              },
              error: {},
            })
          : json({ ...proposal, status: 'PENDING' })
      )
    );
    render(
      <MemoryRouter>
        <ActionProposalCard
          proposal={{
            ...proposal,
            tool_name: 'edit_cad_parameter',
            preview: {
              title: 'Edit CAD model of PLATE-1 rev A',
              summary: 'Change Pad Length from 8 mm to 12 mm on PLATE-1 rev A.',
              changes: { length_mm: { before: '8 mm', after: '12 mm' } },
            },
          }}
        />
      </MemoryRouter>
    );
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    expect(await screen.findByRole('status')).toHaveTextContent('applying the change');
    expect(screen.getByRole('link', { name: 'Follow the CAD change' })).toHaveAttribute(
      'href',
      '/items/i1/revisions/r1?section=cad-edit'
    );
  });
});
