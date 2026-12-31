import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { NotificationsPanel, type NotificationSettings } from './NotificationsPanel';

const api = vi.hoisted(() => vi.fn());
vi.mock('../../api', () => ({ api }));

const settings: NotificationSettings = {
  email: {
    configured: true,
    server: 'mail.example.com:587',
    sender: 'cad@example.com',
    web_url: null,
    active_users: 5,
    active_users_with_email: 3,
  },
  webhooks: [],
  failed_deliveries: 1,
  deliveries: [
    {
      id: 'd1',
      channel: 'webhook',
      receiver: 'ERP',
      event: 'revision.released',
      title: 'Released: PF-1 Rev A',
      status: 'FAILED',
      attempts: 6,
      last_error: 'The address answered HTTP 500',
      created_at: '2026-12-31T10:00:00Z',
      finished_at: '2026-12-31T19:00:00Z',
    },
  ],
};

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.setAttribute('open', '');
  };
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.removeAttribute('open');
  };
  api.mockReset();
  api.mockImplementation((path: string, method?: string) =>
    Promise.resolve(
      path === '/admin/notifications'
        ? settings
        : path.endsWith('/webhooks') && method === 'POST'
          ? { id: 'w1', name: 'ERP', secret: 'mxwh_once' }
          : { sent_to: 'ada@example.com' }
    )
  );
});

describe('NotificationsPanel', () => {
  it('adds a webhook and shows its secret once', async () => {
    render(<NotificationsPanel />);
    fireEvent.click(await screen.findByRole('button', { name: 'Add webhook' }));
    const dialog = screen.getByRole('dialog', { name: 'Add webhook' });
    fireEvent.change(within(dialog).getByLabelText('Name'), { target: { value: 'ERP' } });
    fireEvent.change(within(dialog).getByLabelText('Address'), {
      target: { value: 'https://erp.example.com/hook' },
    });
    for (const box of within(dialog).getAllByRole('checkbox')) fireEvent.click(box);
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('at least one event');
    fireEvent.click(within(dialog).getByLabelText('A revision is released'));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await screen.findByDisplayValue('mxwh_once')).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith('/admin/notifications/webhooks', 'POST', {
      name: 'ERP',
      url: 'https://erp.example.com/hook',
      events: ['revision.released'],
    });
    fireEvent.click(screen.getByRole('button', { name: 'Done' }));
    expect(screen.queryByDisplayValue('mxwh_once')).not.toBeInTheDocument();
  });

  it('tests the mail server and sends a failed delivery again', async () => {
    render(<NotificationsPanel />);
    expect(await screen.findByText(/3 of 5 active users/)).toBeInTheDocument();
    expect(screen.getByText('The address answered HTTP 500')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Send me a test email' }));
    expect(await screen.findByText('The test was sent to ada@example.com.')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Send again' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Send again' }));
    await waitFor(() =>
      expect(api).toHaveBeenCalledWith('/admin/notifications/deliveries/d1/retry', 'POST', {})
    );
  });
});
