import { useState, type FormEvent } from 'react';
import {
  ArrowRight,
  ArrowUpRight,
  Boxes,
  Eye,
  EyeOff,
  LockKeyhole,
  Server,
  UserRound,
} from 'lucide-react';
import { api, login, type Session } from '../api';
import { clearAccessToken } from '../auth-session';
import { Button } from '../components/Button';
import { getServerUrl } from '../config';

// An HTTPS server also passes requests on to the API; the development setup has a port for each.
const defaultServerUrl = () =>
  location.protocol === 'https:'
    ? location.origin
    : `${location.protocol}//${location.hostname}:8000`;

export function SignIn({ onSession }: { onSession: (session: Session) => void }) {
  const [url, setUrl] = useState(() => getServerUrl() || defaultServerUrl());
  const [username, setUsername] = useState(() => localStorage.getItem('modelryx-username') || '');
  const [showPassword, setShowPassword] = useState(false);
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await login(url.trim(), username.trim(), password);
      localStorage.setItem('modelryx-username', username.trim());
      onSession(await api<Session>('/session'));
    } catch (reason) {
      clearAccessToken();
      setError(reason instanceof Error ? reason.message : 'Unable to sign in');
    } finally {
      setBusy(false);
    }
  };
  return (
    <main className="entry">
      <div className="entry-content">
        <div className="brand">
          <img width="36" height="36" src="/mark.svg" alt="" />
          Modelryx
        </div>
        <form className="entry-form" onSubmit={submit}>
          <h1>Welcome back</h1>
          <p>Sign in to your engineering workspace.</p>
          <label htmlFor="server">Server URL</label>
          <div className="entry-control">
            <Server />
            <input
              id="server"
              required
              type="url"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
            />
          </div>
          <label htmlFor="user">Username</label>
          <div className="entry-control">
            <UserRound />
            <input
              id="user"
              required
              autoComplete="username"
              placeholder="Enter your username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
            />
          </div>
          <label htmlFor="password">Password</label>
          <div className="entry-control">
            <LockKeyhole />
            <input
              id="password"
              type={showPassword ? 'text' : 'password'}
              required
              autoComplete="current-password"
              placeholder="Enter your password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
            <button
              type="button"
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              onClick={() => setShowPassword(!showPassword)}
            >
              {showPassword ? <EyeOff /> : <Eye />}
            </button>
          </div>
          {error && (
            <div role="alert" className="error">
              {error}
            </div>
          )}
          <Button type="submit" disabled={busy}>
            {busy ? 'Signing in…' : 'Sign in'}
            <ArrowRight size={18} />
          </Button>
        </form>
        <a className="licenses" href={`${import.meta.env.BASE_URL}third-party-licenses.txt`}>
          Open-source licenses <ArrowUpRight size={14} />
        </a>
      </div>
      <figure className="entry-art">
        <img src="/gearbox.png" alt="Exploded view of a planetary gearbox" />
        <figcaption>
          <Boxes size={21} />
          <div>
            Planetary gearbox<small>Exploded assembly</small>
          </div>
        </figcaption>
      </figure>
    </main>
  );
}
