import { useTranslation } from '@/lib/i18n';
import { useEffect, useId, useRef, useState } from 'react';
import { NavLink, useLocation } from 'react-router';
import {
  BarChart3,
  BookOpen,
  Bot,
  ChevronDown,
  Database,
  PanelLeft,
  PanelLeftClose,
  Plug,
  Rocket,
  ScrollText,
  Search,
  Settings,
  SquarePen,
  Users,
  X,
  type LucideIcon,
} from 'lucide-react';
import { ConversationList } from './ConversationList';
import { useAppStore } from '../../lib/store';
import { useNewChat } from '../../hooks/useNewChat';
import { shortcutLabel } from '../../lib/platform';
import { cn } from '../../lib/utils';
import { AppIcon } from '../AppIcon';

interface NavEntry {
  path: string;
  icon: LucideIcon;
  label: string;
  shortcut?: string;
}

/** The sections of ALP beside the chats. They fold away to give the chats room. */
export const WORKSPACE_NAV: NavEntry[] = [
  { path: '/agents', icon: Bot, label: 'Agents' },
  { path: '/teams', icon: Users, label: 'Teams' },
  { path: '/mcp-servers', icon: Plug, label: 'MCP Servers' },
  { path: '/connectors', icon: Database, label: 'Connectors' },
  { path: '/skills', icon: BookOpen, label: 'Skills' },
  { path: '/dashboard', icon: BarChart3, label: 'Dashboard' },
  { path: '/logs', icon: ScrollText, label: 'Logs' },
];

const iconButton =
  'inline-flex size-8 shrink-0 items-center justify-center rounded-lg text-fg-2 transition-colors hover:bg-fill-2 hover:text-fg';

const ROW = 'group/nav flex h-8 w-full items-center gap-2.5 rounded-lg px-2.5 text-start text-sm transition-colors';
const rowState = (current: boolean) =>
  current ? 'bg-fill-2 font-medium text-fg' : 'text-fg-2 hover:bg-fill-2/60 hover:text-fg';
const glyph = (current: boolean) => (current ? 'text-tint' : 'text-fg-3 group-hover/nav:text-fg-2');

const HEADING = 'text-footnote font-semibold text-fg-3';

/** The sidebar floats over the content in a narrow window, so choosing something closes it. */
function closeOnNarrow() {
  if (window.innerWidth < 768) useAppStore.getState().setSidebarOpen(false);
}

function Shortcut({ keys }: { keys: string }) {
  return (
    <span dir="ltr" className="text-footnote text-fg-3" aria-hidden="true">
      {keys}
    </span>
  );
}

function NavItem({ path, icon: Icon, label, shortcut, className }: NavEntry & { className?: string }) {
  const t = useTranslation();
  return (
    <NavLink to={path} onClick={closeOnNarrow} className={({ isActive }) => cn(ROW, rowState(isActive), className)}>
      {({ isActive }) => (
        <>
          <Icon size={16} aria-hidden="true" className={glyph(isActive)} />
          <span className="flex-1 truncate">{t(label)}</span>
          {shortcut && <Shortcut keys={shortcutLabel(shortcut)} />}
        </>
      )}
    </NavLink>
  );
}

/** Starts a chat. Current while the chat on screen is a new one that no list entry stands for. */
function NewChatItem() {
  const t = useTranslation();
  const newChat = useNewChat();
  const { pathname } = useLocation();
  const activeId = useAppStore((s) => s.activeId);
  const isCurrent = pathname === '/' && activeId === null;
  return (
    <button
      type="button"
      onClick={() => {
        newChat();
        closeOnNarrow();
      }}
      aria-current={isCurrent ? 'page' : undefined}
      className={cn(ROW, rowState(isCurrent))}
    >
      <SquarePen size={16} aria-hidden="true" className={glyph(isCurrent)} />
      <span className="flex-1 truncate">{t('New Chat')}</span>
      <Shortcut keys={shortcutLabel('O', { shift: true })} />
    </button>
  );
}

/** The sections, under a heading that folds them. Folded, the current one stays visible. */
function WorkspaceNav() {
  const t = useTranslation();
  const listId = useId();
  const { pathname } = useLocation();
  const open = useAppStore((s) => s.workspaceNavOpen);
  const toggle = useAppStore((s) => s.toggleWorkspaceNav);
  const items = open
    ? WORKSPACE_NAV
    : WORKSPACE_NAV.filter(({ path }) => pathname === path || pathname.startsWith(`${path}/`));
  return (
    <nav aria-label={t('Workspace')} className="mt-3">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        aria-controls={listId}
        className={cn(HEADING, 'flex h-6 w-full items-center gap-1 rounded-md px-2.5 transition-colors hover:text-fg')}
      >
        {t('Workspace')}
        <ChevronDown size={12} aria-hidden="true" className={cn('transition-transform', !open && '-rotate-90 rtl:rotate-90')} />
      </button>
      <ul id={listId} className="mt-0.5 flex flex-col gap-px">
        {items.map((item) => (
          <li key={item.path}>
            <NavItem {...item} />
          </li>
        ))}
      </ul>
    </nav>
  );
}

export function Sidebar() {
  const t = useTranslation();
  const [searchQuery, setSearchQuery] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);

  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const toggleSidebar = useAppStore((s) => s.toggleSidebar);

  // Hiding and showing swap the button that was pressed for its counterpart, so
  // the keyboard focus follows. Focus that is already elsewhere stays there.
  const asideRef = useRef<HTMLElement>(null);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(sidebarOpen);
  useEffect(() => {
    if (wasOpen.current === sidebarOpen) return;
    wasOpen.current = sidebarOpen;
    const focused = document.activeElement;
    if (focused === document.body || asideRef.current?.contains(focused)) toggleRef.current?.focus();
  }, [sidebarOpen]);

  return (
    <>
      {/* Reopen control while the sidebar is hidden. */}
      {!sidebarOpen && (
        <button
          ref={toggleRef}
          type="button"
          onClick={toggleSidebar}
          aria-label={t('Show sidebar')}
          aria-expanded={false}
          aria-controls="app-sidebar"
          title={t('Show sidebar')}
          className={cn(iconButton, 'absolute top-3 start-3 z-15')}
        >
          <PanelLeft size={18} aria-hidden="true" className="rtl:-scale-x-100" />
        </button>
      )}

      <aside
        ref={asideRef}
        id="app-sidebar"
        aria-label={t('Sidebar')}
        // Hidden content must leave the tab order and the accessibility tree.
        inert={!sidebarOpen}
        className={cn(
          'absolute start-0 z-30 h-full shrink-0 overflow-hidden transition-[width] duration-200 ease-out md:relative md:start-auto',
          sidebarOpen ? 'w-[276px]' : 'w-0',
        )}
      >
        {/* A panel that floats above the window, as macOS draws its sidebars. */}
        <div className="h-full w-[276px] p-2">
          <div className="flex h-full flex-col overflow-hidden rounded-2xl border border-line bg-chrome shadow-sm max-md:glass-chrome max-md:shadow-overlay">
            <div className="flex h-10 shrink-0 items-center gap-2 pe-1.5 ps-3">
              <AppIcon size={20} />
              <span className="flex-1 text-title font-semibold tracking-tight">ALP</span>
              <button
                ref={sidebarOpen ? toggleRef : undefined}
                type="button"
                onClick={toggleSidebar}
                aria-label={t('Hide sidebar')}
                aria-expanded={true}
                aria-controls="app-sidebar"
                title={t('Hide sidebar')}
                className={iconButton}
              >
                <PanelLeftClose size={17} aria-hidden="true" className="rtl:-scale-x-100" />
              </button>
            </div>

            {/* Sections and chats scroll together, so a short window never squeezes the chats. */}
            <div className="min-h-0 flex-1 overflow-y-auto ps-2 pt-1 pb-2 [scrollbar-gutter:stable]">
              <NewChatItem />
              <WorkspaceNav />

              <section aria-labelledby="sidebar-chats" className="mt-4">
                <h2 id="sidebar-chats" className={cn(HEADING, 'px-2.5 pb-1.5')}>{t('Chats')}</h2>
                <div className="mb-2 flex h-8 items-center gap-2 rounded-lg bg-fill-2/70 px-2.5 focus-within:ring-2 focus-within:ring-ring">
                  <Search size={14} className="shrink-0 text-fg-2" aria-hidden="true" />
                  <input
                    ref={searchRef}
                    type="search"
                    dir="auto"
                    aria-label={t('Search chats')}
                    placeholder={t('Search')}
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Escape' && searchQuery) {
                        e.stopPropagation();
                        setSearchQuery('');
                      }
                    }}
                    className="min-w-0 flex-1 bg-transparent text-sm text-fg outline-none placeholder:text-fg-2 [&::-webkit-search-cancel-button]:hidden"
                  />
                  {searchQuery && (
                    <button
                      type="button"
                      aria-label={t('Clear search')}
                      onClick={() => {
                        setSearchQuery('');
                        searchRef.current?.focus();
                      }}
                      className="inline-flex size-6 shrink-0 items-center justify-center rounded-full text-fg-2 hover:bg-fill-2 hover:text-fg"
                    >
                      <X size={12} aria-hidden="true" />
                    </button>
                  )}
                </div>
                <ConversationList searchQuery={searchQuery} />
              </section>
            </div>

            <nav aria-label={t('App')} className="flex shrink-0 items-center gap-1 border-t border-line-subtle p-2">
              <NavItem path="/settings" icon={Settings} label="Settings" shortcut="," className="flex-1" />
              <NavLink
                to="/get-started"
                onClick={closeOnNarrow}
                aria-label={t('Get Started')}
                title={t('Get Started')}
                className={({ isActive }) => cn(iconButton, isActive && 'bg-fill-2 text-tint')}
              >
                <Rocket size={16} aria-hidden="true" />
              </NavLink>
            </nav>
          </div>
        </div>
      </aside>
    </>
  );
}
