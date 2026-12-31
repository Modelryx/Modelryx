import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { ChangeStagesPanel } from './ChangeStagesPanel';

const api = vi.hoisted(() => vi.fn());
vi.mock('../../api', () => ({ api }));

it('adds a stage, puts it first and saves the order', async () => {
  api.mockImplementation(async (path: string) =>
    path === '/approval-groups'
      ? [{ id: 'g1', name: 'Quality', path: 'Company / Quality', eligible_member_count: 1 }]
      : { stages: [{ name: 'Engineering', group_id: null, required_approvals: 1 }] }
  );
  const user = userEvent.setup();
  render(<ChangeStagesPanel />);
  await user.click(await screen.findByRole('button', { name: 'Add stage' }));
  await user.type(screen.getAllByLabelText('Name')[1], 'Quality');
  await user.selectOptions(screen.getAllByLabelText('Who decides')[1], 'g1');
  const approvals = screen.getAllByLabelText('Approvals needed')[1];
  await user.clear(approvals);
  await user.type(approvals, '2');
  expect(screen.getByText(/too few reviewers/)).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Move stage 2 up' }));
  await user.click(screen.getByRole('button', { name: 'Save stages' }));
  expect(api).toHaveBeenCalledWith('/admin/change-request-stages', 'PUT', {
    stages: [
      { name: 'Quality', group_id: 'g1', required_approvals: 2 },
      { name: 'Engineering', group_id: null, required_approvals: 1 },
    ],
  });
});
