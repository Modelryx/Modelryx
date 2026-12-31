import { useEffect, useRef, useState } from 'react';
import { NavLink, useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  Archive,
  Shapes,
  ClipboardCheck,
  Clock3,
  FilePlus2,
  FolderKanban,
  GitPullRequest,
  MessageSquarePlus,
  House,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  ScanSearch,
  Search,
  Settings2,
  Sparkles,
  Star,
  X,
  type LucideIcon,
} from 'lucide-react';
import type { Session } from '../api';
import { permissionsFor } from '../permissions';

function NavigationItem({
  to,
  icon: Icon,
  label,
}: {
  to: string;
  icon: LucideIcon;
  label: string;
}) {
  return (
    <NavLink to={to} title={label} aria-label={label} end={to === '/'}>
      <Icon size={17} aria-hidden="true" />
      <span>{label}</span>
    </NavLink>
  );
}

export function Navigation({ session }: { session: Session }) {
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('front-nav') === 'rail');
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const { key } = useLocation();
  useEffect(() => setMenuOpen(false), [key]);
  const { isAdmin, canEdit, canReview, canManageChanges } = permissionsFor(session);
  return (
    <nav
      className="sidebar"
      aria-label="Main navigation"
      data-collapsed={collapsed}
      data-menu-open={menuOpen}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && menuOpen) {
          setMenuOpen(false);
          menuButton.current?.focus();
        }
      }}
    >
      <button
        ref={menuButton}
        type="button"
        className="mobile-menu"
        aria-expanded={menuOpen}
        onClick={() => setMenuOpen(!menuOpen)}
      >
        {menuOpen ? <X size={17} /> : <Menu size={17} />}
        {menuOpen ? 'Close menu' : 'Menu'}
      </button>
      <NavigationItem to="/" icon={House} label="Home" />
      <div className="sidebar-label">Product data</div>
      <NavigationItem to="/library" icon={Archive} label="Library" />
      <NavigationItem to="/standard-parts" icon={Shapes} label="Standard parts" />
      <NavigationItem to="/engineering-search" icon={ScanSearch} label="Engineering search" />
      <NavigationItem to="/favorites" icon={Star} label="Favorites" />
      <NavigationItem to="/recent" icon={Clock3} label="Recent" />
      <div className="sidebar-label">My work</div>
      <NavigationItem to="/workspace" icon={FolderKanban} label="Workspace" />
      {canEdit && <NavigationItem to="/checkin" icon={FilePlus2} label="New item" />}
      <NavigationItem to="/change-requests" icon={MessageSquarePlus} label="Change requests" />
      {canManageChanges && (
        <NavigationItem
          to="/engineering-changes"
          icon={GitPullRequest}
          label="Engineering changes"
        />
      )}
      {canReview && <NavigationItem to="/reviews" icon={ClipboardCheck} label="Reviews" />}
      <NavigationItem to="/stages" icon={Activity} label="Processing" />
      <div className="sidebar-label">Tools</div>
      <NavigationItem to="/ai" icon={Sparkles} label="Ask Modelryx" />
      {!isAdmin && session.can_manage_groups && (
        <NavigationItem to="/admin" icon={Settings2} label="Organization" />
      )}
      {isAdmin && <NavigationItem to="/admin" icon={Settings2} label="Administration" />}
      <button
        type="button"
        className="nav-collapse"
        aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'}
        aria-expanded={!collapsed}
        onClick={() => {
          localStorage.setItem('front-nav', collapsed ? 'full' : 'rail');
          setCollapsed(!collapsed);
        }}
      >
        {collapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
        <span>Collapse sidebar</span>
      </button>
    </nav>
  );
}

export function GlobalSearch() {
  const navigate = useNavigate();
  const location = useLocation();
  const input = useRef<HTMLInputElement>(null);
  const [text, setText] = useState('');
  useEffect(() => {
    setText(
      location.pathname === '/library'
        ? (new URLSearchParams(location.search).get('text') ?? '')
        : ''
    );
  }, [location.pathname, location.search]);
  useEffect(() => {
    const focus = (event: KeyboardEvent) => {
      if (
        event.key !== '/' ||
        event.altKey ||
        event.metaKey ||
        event.ctrlKey ||
        event.defaultPrevented
      )
        return;
      if (
        event.target instanceof HTMLElement &&
        (event.target.isContentEditable ||
          event.target.closest('input,textarea,select,[role="dialog"],dialog'))
      )
        return;
      event.preventDefault();
      input.current?.focus();
    };
    document.addEventListener('keydown', focus);
    return () => document.removeEventListener('keydown', focus);
  }, []);
  return (
    <form
      className="global-search"
      role="search"
      aria-label="Product data"
      onSubmit={(event) => {
        event.preventDefault();
        navigate(
          text.trim() ? '/library?' + new URLSearchParams({ text: text.trim() }) : '/library'
        );
      }}
    >
      <button aria-label="Search Library">
        <Search size={17} />
      </button>
      <input
        ref={input}
        aria-label="Search items and files"
        aria-keyshortcuts="/"
        placeholder="Search items and files"
        value={text}
        maxLength={200}
        onChange={(event) => setText(event.target.value)}
      />
      {text ? (
        <button
          type="button"
          aria-label="Clear search"
          onClick={() => {
            setText('');
            input.current?.focus();
            if (
              location.pathname === '/library' &&
              new URLSearchParams(location.search).has('text')
            )
              navigate('/library');
          }}
        >
          <X size={16} />
        </button>
      ) : (
        <kbd>/</kbd>
      )}
    </form>
  );
}
