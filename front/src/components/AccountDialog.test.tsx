import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AccountDialog } from './AccountDialog';

const api = vi.hoisted(() => vi.fn());
vi.mock('../api', () => ({ api }));
vi.mock('../auth-session', () => ({ refreshAccessToken: vi.fn(() => Promise.resolve(true)) }));

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function (this: HTMLDialogElement) {
    this.setAttribute('open', '');
  };
  HTMLDialogElement.prototype.close = function (this: HTMLDialogElement) {
    this.removeAttribute('open');
  };
  api.mockReset();
});
afterEach(() => vi.clearAllMocks());

function renderDialog() {
  const props = { onClose: vi.fn(), onProfileSaved: vi.fn(), onPasswordChanged: vi.fn() };
  render(<AccountDialog {...props} />);
  return props;
}

describe('AccountDialog', () => {
  it('saves the display name', async () => {
    api.mockImplementation((path: string, method?: string) =>
      Promise.resolve(
        path === '/session'
          ? { subject: 'ada', display_name: 'Ada L.' }
          : method === 'PATCH'
            ? { username: 'ada', display_name: 'Ada L.' }
            : { username: 'ada', display_name: 'Ada' }
      )
    );
    const props = renderDialog();
    const profile = screen.getByRole('form', { name: 'Profile' });
    const input = await within(profile).findByDisplayValue('Ada');
    fireEvent.change(input, { target: { value: 'Ada L.' } });
    fireEvent.click(within(profile).getByRole('button', { name: 'Save name' }));
    await waitFor(() =>
      expect(props.onProfileSaved).toHaveBeenCalledWith({ subject: 'ada', display_name: 'Ada L.' })
    );
    expect(api).toHaveBeenCalledWith('/me/profile', 'PATCH', { display_name: 'Ada L.' });
  });

  it('saves the email address and the chosen topics', async () => {
    const profile = {
      username: 'ada',
      display_name: 'Ada',
      email: null,
      email_topics: ['reviews', 'releases'],
      email_available: true,
    };
    api.mockResolvedValue(profile);
    renderDialog();
    const form = await screen.findByRole('form', { name: 'Email notifications' });
    fireEvent.change(within(form).getByLabelText('Email address'), {
      target: { value: 'ada@example.com' },
    });
    fireEvent.click(within(form).getByLabelText(/^Releases/));
    fireEvent.click(within(form).getByLabelText(/^Notes/));
    fireEvent.submit(form);
    expect(await screen.findByText('Email settings saved.')).toBeInTheDocument();
    expect(api).toHaveBeenCalledWith('/me/profile', 'PATCH', {
      email: 'ada@example.com',
      email_topics: ['reviews', 'notes'],
    });
  });

  it('checks the confirmation before changing the password', async () => {
    api.mockResolvedValue({ username: 'ada', display_name: 'Ada' });
    const props = renderDialog();
    const form = screen.getByRole('form', { name: 'Change password' });
    fireEvent.change(within(form).getByLabelText('Current password'), {
      target: { value: 'old-password' },
    });
    fireEvent.change(within(form).getByLabelText('New password'), {
      target: { value: 'new-password' },
    });
    fireEvent.change(within(form).getByLabelText('Confirm new password'), {
      target: { value: 'different' },
    });
    fireEvent.submit(form);
    expect(await screen.findByRole('alert')).toHaveTextContent('do not match');
    expect(props.onPasswordChanged).not.toHaveBeenCalled();

    fireEvent.change(within(form).getByLabelText('Confirm new password'), {
      target: { value: 'new-password' },
    });
    fireEvent.submit(form);
    await waitFor(() => expect(props.onPasswordChanged).toHaveBeenCalled());
    expect(api).toHaveBeenCalledWith('/me/password', 'POST', {
      current_password: 'old-password',
      new_password: 'new-password',
    });
  });
});
