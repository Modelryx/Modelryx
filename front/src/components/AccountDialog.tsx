import { useEffect, useState, type FormEvent } from 'react';
import { api, type Session } from '../api';
import { refreshAccessToken } from '../auth-session';
import { ActionDialog } from './ActionDialog';
import { Button } from './Button';

type Profile = {
  username: string;
  display_name: string;
  // An older server sends none of these.
  email?: string | null;
  email_topics?: string[];
  email_available?: boolean;
};

const TOPICS = {
  reviews: 'Reviews: requests, decisions, overdue reviews and change requests',
  releases: 'Releases of my revisions and favorite items',
  processing: 'Failed processing and check-ins',
  checkouts: 'Checkouts that expire soon',
  notes: 'Notes on 3D models',
  system: 'Backup problems (administrators)',
};

function errorText(reason: unknown): string {
  return reason instanceof Error ? reason.message : String(reason);
}

/**
 * The signed-in person's own account: their display name and password. Changing the
 * password ends every session, so the caller signs the person out afterwards.
 */
export function AccountDialog({
  onClose,
  onProfileSaved,
  onPasswordChanged,
}: {
  onClose: () => void;
  /** Called with the re-read session, so the caller can show the new name. */
  onProfileSaved: (session: Session) => void;
  onPasswordChanged: () => void;
}) {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [displayName, setDisplayName] = useState('');
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    api<Profile>('/me/profile')
      .then((row) => {
        if (!active) return;
        setProfile(row);
        setDisplayName(row.display_name);
      })
      .catch((reason: unknown) => {
        if (active) setError(errorText(reason));
      });
    return () => {
      active = false;
    };
  }, []);

  const saveProfile = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setMessage('');
    setError('');
    try {
      const saved = await api<Profile>('/me/profile', 'PATCH', {
        display_name: displayName.trim(),
      });
      setProfile(saved);
      setDisplayName(saved.display_name);
      setMessage('Display name saved.');
      // The name travels in the access token, so take a fresh one before re-reading the session.
      await refreshAccessToken();
      onProfileSaved(await api<Session>('/session'));
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  };

  const saveEmail = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setMessage('');
    setError('');
    try {
      setProfile(
        await api<Profile>('/me/profile', 'PATCH', {
          email: String(data.get('email')),
          email_topics: data.getAll('topics'),
        })
      );
      setMessage('Email settings saved.');
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setBusy(false);
    }
  };

  const changePassword = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const data = new FormData(event.currentTarget);
    const next = String(data.get('new_password'));
    setMessage('');
    setError('');
    if (next !== String(data.get('confirm_password'))) {
      setError('The new passwords do not match.');
      return;
    }
    setBusy(true);
    try {
      await api('/me/password', 'POST', {
        current_password: String(data.get('current_password')),
        new_password: next,
      });
      onPasswordChanged();
    } catch (reason) {
      setError(errorText(reason));
      setBusy(false);
    }
  };

  return (
    <ActionDialog title="My account" onClose={onClose} className="account-dialog">
      {profile && (
        <p className="muted">
          Signed in as <strong>{profile.username}</strong>
        </p>
      )}
      <form aria-label="Profile" onSubmit={(event) => void saveProfile(event)}>
        <label className="dialog-field">
          Display name
          <input
            name="display_name"
            required
            maxLength={255}
            value={displayName}
            disabled={!profile}
            onChange={(event) => setDisplayName(event.target.value)}
          />
        </label>
        <div className="dialog-actions">
          <Button
            type="submit"
            disabled={
              busy || !profile || !displayName.trim() || displayName.trim() === profile.display_name
            }
          >
            Save name
          </Button>
        </div>
      </form>
      {profile?.email_topics && (
        <form aria-label="Email notifications" onSubmit={(event) => void saveEmail(event)}>
          <h3>Email notifications</h3>
          {!profile.email_available && (
            <p className="muted">
              This server does not send emails yet. An administrator can set up a mail server.
            </p>
          )}
          <label className="dialog-field">
            Email address
            <input
              name="email"
              type="email"
              maxLength={254}
              autoComplete="email"
              defaultValue={profile.email ?? ''}
            />
          </label>
          <fieldset className="choice-list">
            <legend>Send me emails about</legend>
            {Object.entries(TOPICS).map(([topic, label]) => (
              <label key={topic}>
                <input
                  type="checkbox"
                  name="topics"
                  value={topic}
                  defaultChecked={profile.email_topics?.includes(topic)}
                />
                {label}
              </label>
            ))}
          </fieldset>
          <div className="dialog-actions">
            <Button type="submit" disabled={busy}>
              Save email settings
            </Button>
          </div>
        </form>
      )}
      <form aria-label="Change password" onSubmit={(event) => void changePassword(event)}>
        <h3>Change password</h3>
        <label className="dialog-field">
          Current password
          <input name="current_password" type="password" required autoComplete="current-password" />
        </label>
        <label className="dialog-field">
          New password
          <input
            name="new_password"
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
          />
        </label>
        <label className="dialog-field">
          Confirm new password
          <input
            name="confirm_password"
            type="password"
            required
            minLength={8}
            autoComplete="new-password"
          />
        </label>
        <p className="muted">You will be signed out everywhere and sign in again.</p>
        <div className="dialog-actions">
          <Button type="submit" disabled={busy}>
            Change password
          </Button>
        </div>
      </form>
      <p role="status">{message}</p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <div className="dialog-actions">
        <Button variant="secondary" onClick={onClose} disabled={busy}>
          Close
        </Button>
      </div>
    </ActionDialog>
  );
}
