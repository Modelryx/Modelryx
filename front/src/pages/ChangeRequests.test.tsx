import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Impact } from './ChangeRequestImpact';
import { ChangeRequestsPage, type ChangeRequest, type Stage } from './ChangeRequests';

const api = vi.hoisted(() => vi.fn());
vi.mock('../workflow-api', () => ({ api }));
vi.mock('../api', () => ({ api }));

const stage = (values: Partial<Stage>): Stage => ({
  id: 's1',
  round: 1,
  position: 1,
  name: 'Engineering',
  group_name: 'Design',
  required_approvals: 1,
  status: 'PENDING',
  waiting_for: ['Ada'],
  decisions: [],
  ...values,
});
const request: ChangeRequest = {
  id: 'c1',
  number: 'CR-00007',
  title: 'Thicker bracket',
  priority: 'HIGH',
  status: 'IN_REVIEW',
  created_by_name: 'Grace',
  updated_at: '2026-12-31T10:00:00Z',
  reason: 'It bends',
  proposed_change: 'Make it 6 mm thick',
  round: 1,
  submitted_at: '2026-12-31T10:00:00Z',
  items: [
    {
      item_id: 'i1',
      item_number: 'PF-1',
      item_name: 'Bracket',
      revision_id: 'r1',
      revision_code: 'A',
      lifecycle_state: 'RELEASED',
      note: null,
    },
  ],
  stages: [stage({}), stage({ id: 's2', position: 2, name: 'Manufacturing', status: 'WAITING' })],
  earlier_stages: [],
  planned_stages: [],
  decide_stage_id: 's1',
  change_order: null,
  can_edit: false,
  can_return_to_draft: false,
  can_cancel: false,
  can_delete: false,
  can_make_order: false,
};
const impact: Impact = {
  items: [{ item_number: 'PF-1', revision_id: 'r1', newer_revisions: [] }],
  assemblies: [
    {
      item_id: 'i2',
      item_number: 'PF-2',
      item_name: 'Pump',
      revision_id: 'r2',
      revision_code: 'B',
      released: true,
      uses: [{ item_number: 'PF-1', quantity: 4, direct: true }],
    },
  ],
  changes: [],
  requests: [],
  approvals: [],
  checkouts: [],
  warnings: [],
  partial: false,
  ai_available: true,
  summary: null,
  summary_hidden: false,
};
const summary = {
  overview: [{ text: 'One released pump uses the bracket.', facts: ['Released assembly PF-2.'] }],
  effects: [],
  checks: [],
  left_out: 1,
  written_at: '2026-12-31T10:00:00Z',
  written_for: 'Grace',
  outdated: false,
};

let shown: ChangeRequest;
function open(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/change-requests" element={<ChangeRequestsPage />} />
        <Route path="/change-requests/new" element={<ChangeRequestsPage create />} />
        <Route path="/change-requests/:requestId" element={<ChangeRequestsPage />} />
      </Routes>
    </MemoryRouter>
  );
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.setAttribute('open', '');
  };
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.removeAttribute('open');
  };
  shown = request;
  api.mockReset();
  api.mockImplementation(async (path: string, method?: string) => {
    if (path.endsWith('/impact')) return impact;
    if (path.endsWith('/impact-summary')) return summary;
    if (path.endsWith('/submit'))
      return { ...request, decide_stage_id: null, updated_at: '2026-12-31T11:00:00Z' };
    if (path === '/items/i1') return { id: 'i1', item_number: 'PF-1', name: 'Bracket' };
    if (path === '/change-requests' && method === 'POST') return request;
    return shown;
  });
});

describe('Change requests', () => {
  it('approves the open stage with a note', async () => {
    const user = userEvent.setup();
    open('/change-requests/c1');
    await user.click(await screen.findByRole('button', { name: 'Approve' }));
    const dialog = screen.getByRole('dialog', { name: 'Approve CR-00007: Engineering' });
    const confirm = within(dialog).getByRole('button', { name: 'Approve' });
    expect(confirm).toBeDisabled();
    await user.type(within(dialog).getByRole('textbox'), 'Checked the pump');
    await user.click(confirm);
    expect(api).toHaveBeenCalledWith('/change-requests/c1/decision', 'POST', {
      stage_id: 's1',
      decision: 'APPROVED',
      note: 'Checked the pump',
    });
  });

  it('shows the latest state after a decision is refused', async () => {
    const user = userEvent.setup();
    open('/change-requests/c1');
    await user.click(await screen.findByRole('button', { name: 'Approve' }));
    // The author returns it to draft while the dialog is open.
    shown = { ...request, status: 'DRAFT', stages: [], decide_stage_id: null };
    const answer = api.getMockImplementation()!;
    api.mockImplementation(async (path: string, method?: string) => {
      if (path.endsWith('/decision')) throw new Error('This stage no longer waits for a decision');
      return answer(path, method);
    });
    const dialog = screen.getByRole('dialog');
    await user.type(within(dialog).getByRole('textbox'), 'Checked');
    await user.click(within(dialog).getByRole('button', { name: 'Approve' }));
    expect(await screen.findByText('This stage no longer waits for a decision')).toBeVisible();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.queryByRole('button', { name: 'Approve' })).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('no longer waits');
  });

  it('opens a decision without the error of the last one', async () => {
    const user = userEvent.setup();
    const answer = api.getMockImplementation()!;
    api.mockImplementation(async (path: string, method?: string) => {
      if (path.endsWith('/decision')) throw new Error('Try again');
      return answer(path, method);
    });
    open('/change-requests/c1');
    await user.click(await screen.findByRole('button', { name: 'Approve' }));
    const dialog = screen.getByRole('dialog');
    await user.type(within(dialog).getByRole('textbox'), 'Checked');
    await user.click(within(dialog).getByRole('button', { name: 'Approve' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Try again');
    await waitFor(() =>
      expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeEnabled()
    );
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await user.click(screen.getByRole('button', { name: 'Reject' }));
    expect(within(screen.getByRole('dialog')).queryByRole('alert')).not.toBeInTheDocument();
  });

  it('lists what is affected and writes the summary only when asked', async () => {
    const user = userEvent.setup();
    open('/change-requests/c1');
    expect(await screen.findByText('Released assemblies (1)')).toBeInTheDocument();
    expect(api).not.toHaveBeenCalledWith('/change-requests/c1/impact-summary', 'POST');
    await user.click(screen.getByRole('button', { name: 'Write summary' }));
    expect(await screen.findByText('One released pump uses the bracket.')).toBeInTheDocument();
    expect(screen.getByText(/1 statement was left out/)).toBeInTheDocument();
  });

  it('writes the summary by itself after a request is submitted', async () => {
    const user = userEvent.setup();
    shown = {
      ...request,
      status: 'DRAFT',
      round: 0,
      stages: [],
      decide_stage_id: null,
      can_edit: true,
      planned_stages: [
        { name: 'Engineering', group_name: null, required_approvals: 2, reviewers: ['Ada', 'Bo'] },
      ],
    };
    open('/change-requests/c1');
    expect(await screen.findByText('Can decide: Ada, Bo · 2 approvals needed')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Submit for approval' }));
    expect(await screen.findByText('One released pump uses the bracket.')).toBeInTheDocument();
    expect(
      api.mock.calls.filter(([path]) => path === '/change-requests/c1/impact-summary')
    ).toHaveLength(1);
  });

  it('starts with the item and revision of the link', async () => {
    const user = userEvent.setup();
    open('/change-requests/new?item=i1&revision=r1');
    expect(await screen.findByRole('group', { name: 'PF-1 · Bracket' })).toBeInTheDocument();
    await user.type(screen.getByLabelText('Title'), 'Thicker bracket');
    await user.type(screen.getByLabelText('What is the problem?'), 'It bends');
    await user.type(screen.getByLabelText('What should change?'), 'Make it 6 mm thick');
    await user.click(screen.getByRole('button', { name: 'Save draft' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith('/change-requests', 'POST', {
        title: 'Thicker bracket',
        reason: 'It bends',
        proposed_change: 'Make it 6 mm thick',
        priority: 'NORMAL',
        items: [{ item_id: 'i1', revision_id: 'r1', note: null }],
      })
    );
  });
});
