import '@fontsource-variable/inter';
import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { api, type Session } from './api';
import { AppShell } from './AppShell';
import { AUTH_REQUIRED_EVENT, restoreSession, signOut } from './auth-session';
import { hasServerUrl } from './config';
import { SignIn } from './pages/SignIn';
import { applyTheme } from './theme';
import './tokens.css';
import './styles.css';
import './workspace.css';
import './work-lists.css';

function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [checking, setChecking] = useState(hasServerUrl);
  useEffect(() => {
    const reset = () => setSession(null);
    window.addEventListener(AUTH_REQUIRED_EVENT, reset);
    if (hasServerUrl())
      restoreSession()
        .then((restored) => (restored ? api<Session>('/session') : null))
        .then(setSession)
        .catch(() => setSession(null))
        .finally(() => setChecking(false));
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, reset);
  }, []);
  if (checking)
    return (
      <main className="signin">
        <p role="status">Validating session…</p>
      </main>
    );
  if (!session) return <SignIn onSession={setSession} />;
  return (
    <AppShell
      session={session}
      onSessionChanged={setSession}
      signOut={() => {
        void signOut().finally(() => setSession(null));
      }}
    />
  );
}

applyTheme();
createRoot(document.getElementById('root')!).render(
  <BrowserRouter>
    <App />
  </BrowserRouter>
);
