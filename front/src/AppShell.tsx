import { lazy, useEffect, useState } from 'react';
import { Link, Navigate, NavLink, Route, Routes, useLocation } from 'react-router-dom';
import { api, type Session } from './api';
import { AssistantLauncher, AssistantPanel } from './assistant/AssistantPanel';
import { AssistantProvider } from './assistant/AssistantProvider';
import { AccountDialog } from './components/AccountDialog';
import { LazyPage, PageErrorBoundary } from './components/PageLoader';
import { BellIcon, MoonIcon, SunIcon, UserMenu } from './components/TopBar';
import { GlobalSearch, Navigation } from './components/WorkspaceNavigation';
import { Home } from './pages/Home';
import { Library, type LibraryPosition } from './pages/Library';
import { permissionsFor } from './permissions';
import { useTheme } from './theme';

const PersonalItems = lazy(() =>
  import('./pages/PersonalWork').then((module) => ({ default: module.PersonalItems }))
);
const Workspace = lazy(() =>
  import('./pages/PersonalWork').then((module) => ({ default: module.Workspace }))
);
const CheckinWorkflow = lazy(() =>
  import('./pages/checkinNew/CheckinWorkflow').then((module) => ({
    default: module.CheckinWorkflow,
  }))
);
const ClassificationReview = lazy(() =>
  import('./pages/classification/ClassificationReview').then((module) => ({
    default: module.ClassificationReview,
  }))
);
const ImportItems = lazy(() =>
  import('./pages/ImportItems').then((module) => ({ default: module.ImportItems }))
);
const ImportStandardParts = lazy(() =>
  import('./pages/classification/ImportStandardParts').then((module) => ({
    default: module.ImportStandardParts,
  }))
);
const StandardComponents = lazy(() =>
  import('./pages/classification/StandardComponents').then((module) => ({
    default: module.StandardComponents,
  }))
);
const AdvancedSearch = lazy(() =>
  import('./pages/AdvancedSearch').then((module) => ({ default: module.AdvancedSearch }))
);
const Reviews = lazy(() =>
  import('./pages/ReviewInbox').then((module) => ({ default: module.ReviewInbox }))
);
const ChangeRequests = lazy(() =>
  import('./pages/ChangeRequests').then((module) => ({
    default: module.ChangeRequestsPage,
  }))
);
const EngineeringChanges = lazy(() =>
  import('./pages/EngineeringChanges').then((module) => ({
    default: module.EngineeringChangesPage,
  }))
);
const Notifications = lazy(() =>
  import('./pages/Notifications').then((module) => ({ default: module.Notifications }))
);
const Assistant = lazy(() =>
  import('./pages/AiAssistant').then((module) => ({ default: module.AiAssistant }))
);
const Comparison = lazy(() =>
  import('./pages/Comparison').then((module) => ({ default: module.ComparisonPage }))
);
const AttachmentEditor = lazy(() =>
  import('./pages/EditItemAttachment').then((module) => ({
    default: module.EditItemAttachmentPage,
  }))
);
const ItemWorkspace = lazy(() =>
  import('./pages/ItemWorkspace').then((module) => ({ default: module.ItemWorkspace }))
);
const AdminConsole = lazy(() =>
  import('./pages/admin/AdminConsole').then((module) => ({ default: module.AdminConsole }))
);
const CADReview = lazy(() =>
  import('./pages/CADReview').then((module) => ({ default: module.CADReviewPage }))
);
const NewPart = lazy(() =>
  import('./pages/NewPart').then((module) => ({ default: module.NewPartPage }))
);
const McpConnections = lazy(() =>
  import('./pages/McpConnections').then((module) => ({ default: module.McpConnections }))
);
const StagesPage = lazy(() =>
  import('./pages/Stages').then((module) => ({ default: module.StagesPage }))
);

const NOTIFICATIONS_CHANGED_EVENT = 'modelryx-notifications-changed';

/** Unread notification count for the top bar, refreshed every minute and on change. */
function useUnreadNotifications() {
  const [unread, setUnread] = useState(0);
  useEffect(() => {
    let active = true;
    const refresh = () => {
      void api<{ unread: number }>('/me/notifications/unread-count')
        .then((result) => {
          if (active) setUnread(result.unread);
        })
        .catch(() => undefined);
    };
    refresh();
    const timer = window.setInterval(refresh, 60000);
    window.addEventListener(NOTIFICATIONS_CHANGED_EVENT, refresh);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener(NOTIFICATIONS_CHANGED_EVENT, refresh);
    };
  }, []);
  return unread;
}

function NotFound() {
  return (
    <section className="not-found" aria-labelledby="not-found-title">
      <p className="not-found-code">404</p>
      <h1 id="not-found-title">Page not found</h1>
      <p>The address may be mistyped, or the page may have moved.</p>
      <div className="not-found-actions">
        <Link className="button button--primary button-link" to="/">
          Return home
        </Link>
        <Link className="button button--secondary button-link" to="/library">
          Open Library
        </Link>
      </div>
    </section>
  );
}

export function AppShell({
  session,
  signOut,
  onSessionChanged,
}: {
  session: Session;
  signOut: () => void;
  onSessionChanged: (session: Session) => void;
}) {
  const [accountOpen, setAccountOpen] = useState(false);
  const [positions] = useState(() => new Map<string, LibraryPosition>());
  const unread = useUnreadNotifications();
  const { theme, toggle } = useTheme();
  const dark = theme === 'dark';
  const location = useLocation();
  const { isAdmin, canEdit, canReview, canRelease } = permissionsFor(session);
  const itemWorkspace = (
    <LazyPage label="Loading item…">
      <ItemWorkspace
        isAdmin={isAdmin}
        canReview={canReview}
        canRelease={canRelease}
        canEdit={canEdit}
      />
    </LazyPage>
  );
  return (
    <AssistantProvider>
      <div className="app">
        <a className="skip-link" href="#main">
          Skip to content
        </a>
        <header className="topbar">
          <Link className="brand" to="/">
            <img width="32" height="32" src="/mark.svg" alt="" />{' '}
            <span className="brand-name">Modelryx</span>
          </Link>
          <GlobalSearch />
          <AssistantLauncher fullPage={location.pathname === '/ai'} />
          <div className="top-actions">
            <NavLink
              className="top-icon-button notification-link"
              to="/notifications"
              aria-label={unread > 0 ? `Notifications, ${unread} unread` : 'Notifications'}
              title="Notifications"
            >
              <BellIcon />
              {unread > 0 && (
                <span className="notification-badge" aria-hidden="true">
                  {unread > 99 ? '99+' : unread}
                </span>
              )}
            </NavLink>
            <button
              type="button"
              className="top-icon-button"
              aria-label={dark ? 'Switch to light mode' : 'Switch to dark mode'}
              title={dark ? 'Light mode' : 'Dark mode'}
              onClick={toggle}
            >
              {dark ? <SunIcon /> : <MoonIcon />}
            </button>
            <UserMenu
              name={session.display_name}
              signOut={signOut}
              openAccount={() => setAccountOpen(true)}
            />
          </div>
        </header>
        {accountOpen && (
          <AccountDialog
            onClose={() => setAccountOpen(false)}
            onProfileSaved={onSessionChanged}
            onPasswordChanged={() => {
              setAccountOpen(false);
              signOut();
            }}
          />
        )}
        <div className="shell">
          <Navigation session={session} />
          <main id="main" className="content">
            <PageErrorBoundary resetKey={location.pathname}>
              <Routes>
                <Route path="/" element={<Home session={session} />} />
                <Route
                  path="/engineering-search"
                  element={
                    <LazyPage>
                      <AdvancedSearch />
                    </LazyPage>
                  }
                />
                <Route
                  path="/library"
                  element={
                    <Library
                      key={location.key}
                      positions={positions}
                      username={session.subject}
                      isAdmin={isAdmin}
                      canCreate={canEdit}
                    />
                  }
                />
                <Route
                  path="/library/import"
                  element={
                    canEdit ? (
                      <LazyPage label="Loading import…">
                        <ImportItems />
                      </LazyPage>
                    ) : (
                      <Navigate to="/library" replace />
                    )
                  }
                />
                <Route
                  path="/standard-parts"
                  element={
                    <LazyPage label="Loading standard components…">
                      <StandardComponents
                        canClassify={canEdit}
                        canSetStatus={canReview || isAdmin}
                      />
                    </LazyPage>
                  }
                />
                <Route
                  path="/standard-parts/import"
                  element={
                    canEdit ? (
                      <LazyPage label="Loading import…">
                        <ImportStandardParts />
                      </LazyPage>
                    ) : (
                      <Navigate to="/standard-parts" replace />
                    )
                  }
                />
                <Route
                  path="/standard-parts/review"
                  element={
                    canEdit ? (
                      <LazyPage label="Loading unclassified items…">
                        <ClassificationReview />
                      </LazyPage>
                    ) : (
                      <Navigate to="/standard-parts" replace />
                    )
                  }
                />
                <Route
                  path="/checkin"
                  element={
                    canEdit ? (
                      <LazyPage label="Loading New Item…">
                        <CheckinWorkflow />
                      </LazyPage>
                    ) : (
                      <p role="alert">Creating items requires engineering access.</p>
                    )
                  }
                />
                <Route
                  path="/stages"
                  element={
                    <LazyPage label="Loading stages…">
                      <StagesPage isAdmin={isAdmin} />
                    </LazyPage>
                  }
                />
                <Route
                  path="/recent"
                  element={
                    <LazyPage>
                      <PersonalItems key="recent" kind="recent" />
                    </LazyPage>
                  }
                />
                <Route
                  path="/favorites"
                  element={
                    <LazyPage>
                      <PersonalItems key="favorites" kind="favorites" />
                    </LazyPage>
                  }
                />
                <Route
                  path="/workspace"
                  element={
                    <LazyPage>
                      <Workspace />
                    </LazyPage>
                  }
                />
                <Route
                  path="/connections/ai-tools"
                  element={
                    <LazyPage>
                      <McpConnections />
                    </LazyPage>
                  }
                />
                <Route
                  path="/notifications"
                  element={
                    <LazyPage>
                      <Notifications />
                    </LazyPage>
                  }
                />
                <Route
                  path="/reviews"
                  element={
                    <LazyPage>
                      <Reviews canReview={canReview} />
                    </LazyPage>
                  }
                />
                <Route
                  path="/ai"
                  element={
                    <LazyPage>
                      <Assistant />
                    </LazyPage>
                  }
                />
                <Route
                  path="/items/:itemId/attachments/edit"
                  element={
                    <LazyPage>
                      <AttachmentEditor />
                    </LazyPage>
                  }
                />
                <Route
                  path="/change-requests"
                  element={
                    <LazyPage>
                      <ChangeRequests />
                    </LazyPage>
                  }
                />
                <Route
                  path="/change-requests/new"
                  element={
                    <LazyPage>
                      <ChangeRequests create />
                    </LazyPage>
                  }
                />
                <Route
                  path="/change-requests/:requestId"
                  element={
                    <LazyPage>
                      <ChangeRequests />
                    </LazyPage>
                  }
                />
                <Route
                  path="/engineering-changes"
                  element={
                    <LazyPage>
                      <EngineeringChanges />
                    </LazyPage>
                  }
                />
                <Route
                  path="/engineering-changes/new"
                  element={
                    <LazyPage>
                      <EngineeringChanges create />
                    </LazyPage>
                  }
                />
                <Route
                  path="/engineering-changes/:changeId"
                  element={
                    <LazyPage>
                      <EngineeringChanges />
                    </LazyPage>
                  }
                />
                <Route
                  path="/items/:itemId/revisions/:revisionId/attachments/edit"
                  element={
                    <LazyPage>
                      <AttachmentEditor />
                    </LazyPage>
                  }
                />
                <Route
                  path="/items/:itemId/compare"
                  element={
                    <LazyPage>
                      <Comparison />
                    </LazyPage>
                  }
                />
                <Route
                  path="/items/:itemId/revisions/:revisionId/generate-preview"
                  element={<Navigate to="..?section=generate" relative="path" replace />}
                />
                <Route
                  path="/admin"
                  element={
                    <LazyPage label="Loading administration…">
                      <AdminConsole
                        isAdmin={isAdmin}
                        canManageGroups={session.can_manage_groups}
                        currentUsername={session.subject}
                      />
                    </LazyPage>
                  }
                />
                <Route
                  path="/items/:itemId/revisions/:revisionId/cad-sessions/:sessionId"
                  element={
                    <LazyPage label="Loading CAD result…">
                      <CADReview />
                    </LazyPage>
                  }
                />
                <Route
                  path="/new-parts/:draftId"
                  element={
                    <LazyPage label="Loading the new part…">
                      <NewPart />
                    </LazyPage>
                  }
                />
                <Route path="/items/:itemId" element={itemWorkspace} />
                <Route path="/items/:itemId/revisions/:revisionId" element={itemWorkspace} />
                <Route path="*" element={<NotFound />} />
              </Routes>
            </PageErrorBoundary>
          </main>
          <AssistantPanel hidden={location.pathname === '/ai'} />
        </div>
      </div>
    </AssistantProvider>
  );
}
