import { useTranslation } from '@/lib/i18n';
import { useRef, useState } from 'react';
import { NavLink } from 'react-router';
import {
  MessageSquare,
  BarChart3,
  Settings,
  Search,
  PanelLeftClose,
  PanelLeft,
  Rocket,
  Bot,
  ScrollText,
  Database,
  Plug,
  SquarePen,
  Cloud,
  X,
  BookOpen,
  Users,
  type LucideIcon,
} from 'lucide-react';
import { ConversationList } from './ConversationList';
import { useAppStore } from '../../lib/store';
import { useNewChat } from '../../hooks/useNewChat';
import { shortcutLabel } from '../../lib/platform';
import { hostOfModel } from '../../lib/model-location';
import { cn } from '../../lib/utils';
import { AppIcon } from '../AppIcon';
import { Kbd } from '../ui/kbd';

export const PRIMARY_NAV: { path: string; icon: LucideIcon; label: string }[] = [
  { path: '/', icon: MessageSquare, label: 'Chat' },
  { path: '/agents', icon: Bot, label: 'Agents' },
  { path: '/teams', icon: Users, label: 'Teams' },
  { path: '/mcp-servers', icon: Plug, label: 'MCP Server' },
  { path: '/connectors', icon: Database, label: 'Connectors' },
  { path: '/skills', icon: BookOpen, label: 'Skills' },
  { path: '/dashboard', icon: BarChart3, label: 'Dashboard' },
  { path: '/logs', icon: ScrollText, label: 'Logs' },
];

const FOOTER_NAV: { path: string; icon: LucideIcon; label: string; shortcut?: string }[] = [
  { path: '/get-started', icon: Rocket, label: 'Get Started' },
  { path: '/settings', icon: Settings, label: 'Settings', shortcut: ',' },
];

const iconButton =
  'inline-flex size-8 shrink-0 items-center justify-center rounded-md text-fg-2 transition-colors hover:bg-fill-2 hover:text-fg';

function NavItem({ path, icon: Icon, label, shortcut }: { path: string; icon: LucideIcon; label: string; shortcut?: string }) {
  const t = useTranslation();
  const closeOnNarrow = () => {
    if (window.innerWidth < 768) useAppStore.getState().setSidebarOpen(false);
  };
  return (
    <NavLink
      to={path}
      end={path === '/'}
      onClick={closeOnNarrow}
      className={({ isActive }) =>
        cn(
          'group/nav flex h-8 items-center gap-2.5 rounded-md px-2.5 text-sm transition-colors',
          isActive ? 'bg-fill-2 font-medium text-fg' : 'text-fg-2 hover:bg-fill-1 hover:text-fg',
        )
      }
    >
      {({ isActive }) => (
        <>
          <Icon size={16} aria-hidden="true" className={isActive ? 'text-tint' : 'text-fg-3 group-hover/nav:text-fg-2'} />
          <span className="flex-1 truncate">{t(label)}</span>
          {shortcut && (
            <span dir="ltr" className="text-footnote text-fg-3" aria-hidden="true">
              {shortcutLabel(shortcut)}
            </span>
          )}
        </>
      )}
    </NavLink>
  );
}

export function Sidebar() {
  const t = useTranslation();
  const [searchQuery, setSearchQuery] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);

  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const toggleSidebar = useAppStore((s) => s.toggleSidebar);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const models = useAppStore((s) => s.models);
  const serverInfo = useAppStore((s) => s.serverInfo);
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen);
  const modelLoading = useAppStore((s) => s.modelLoading);
  const deepResearch = useAppStore((s) => s.deepResearch);
  const newChat = useNewChat();

  const modelName = selectedModel || serverInfo?.model || '';
  const host = modelName ? hostOfModel(models, modelName) : null;
  const modelStatus = modelLoading
    ? t('Loading model…')
    : deepResearch
      ? t('Deep Research')
      : host
        ? t(host.label)
        : modelName
          ? ''
          : t('No model selected');

  return (
    <>
      {/* Reopen control while the sidebar is hidden. */}
      {!sidebarOpen && (
        <button
          type="button"
          onClick={toggleSidebar}
          aria-label={t('Show sidebar')}
          aria-expanded={false}
          aria-controls="app-sidebar"
          title={t('Show sidebar')}
          className={cn(iconButton, 'fixed top-2.5 start-2.5 z-30 bg-canvas/90 shadow-sm ring-1 ring-line')}
        >
          <PanelLeft size={18} aria-hidden="true" className="rtl:-scale-x-100" />
        </button>
      )}

      <aside
        id="app-sidebar"
        aria-label={t('Sidebar')}
        // Hidden content must leave the tab order and the accessibility tree.
        inert={!sidebarOpen}
        className={cn(
          'fixed start-0 z-30 flex h-full shrink-0 flex-col overflow-hidden bg-chrome transition-[width] duration-200 ease-out md:relative md:start-auto',
          sidebarOpen ? 'w-[268px] border-e border-line' : 'w-0',
        )}
      >
        <div className="flex h-full w-[268px] flex-col">
          {/* Title row */}
          <div className="flex items-center gap-2 px-3 pt-3 pb-2">
            <AppIcon size={22} />
            <span className="flex-1 text-[15px] font-semibold tracking-tight">ALP</span>
            <button
              type="button"
              onClick={newChat}
              aria-label={t('New chat')}
              title={t('New chat ({1})', { 1: shortcutLabel('O', { shift: true }) })}
              className={iconButton}
            >
              <SquarePen size={17} aria-hidden="true" />
            </button>
            <button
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

          {/* Model: what answers next, and where it runs. */}
          <div className="px-3 pb-3">
            <button
              type="button"
              onClick={() => setCommandPaletteOpen(true)}
              aria-label={t('Choose a model. Current: {1}{2}', { 1: modelName || t('none'), 2: modelStatus ? `, ${modelStatus}` : '' })}
              className="group/model flex w-full items-center gap-2.5 rounded-lg border border-line bg-elevated px-2.5 py-2 text-start shadow-sm transition-colors hover:bg-fill-1"
            >
              <span className="relative flex size-7 shrink-0 items-center justify-center rounded-md bg-tint-soft" aria-hidden="true">
                {host && host.location !== 'local' ? (
                  <Cloud size={14} className="text-tint" />
                ) : (
                  <span
                    className={cn(
                      'size-2 rounded-full bg-tint',
                      modelLoading && 'animate-pulse',
                    )}
                  />
                )}
              </span>
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium text-fg">
                  {modelName ? <bdi>{modelName}</bdi> : t('Choose a model')}
                </span>
                {modelStatus && (
                  <span className={cn('block truncate text-footnote', modelLoading || deepResearch ? 'text-tint' : 'text-fg-3')}>
                    {modelStatus}
                  </span>
                )}
              </span>
              <Kbd className="group-hover/model:bg-elevated" aria-hidden="true">{shortcutLabel('K')}</Kbd>
            </button>
          </div>

          <nav aria-label={t('Main')} className="flex flex-col gap-0.5 px-2">
            {PRIMARY_NAV.map((item) => (
              <NavItem key={item.path} {...item} />
            ))}
          </nav>

          {/* Chats */}
          <div className="mt-4 flex items-center justify-between px-4 pb-1.5">
            <h2 className="text-footnote font-semibold text-fg-3">{t('Chats')}</h2>
          </div>
          <div className="px-3 pb-2">
            <div className="flex h-8 items-center gap-2 rounded-md border border-line bg-canvas/60 px-2.5 focus-within:border-tint focus-within:ring-2 focus-within:ring-ring/25">
              <Search size={14} className="shrink-0 text-fg-3" aria-hidden="true" />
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
                className="min-w-0 flex-1 bg-transparent text-sm text-fg outline-none placeholder:text-fg-3 [&::-webkit-search-cancel-button]:hidden"
              />
              {searchQuery && (
                <button
                  type="button"
                  aria-label={t('Clear search')}
                  onClick={() => {
                    setSearchQuery('');
                    searchRef.current?.focus();
                  }}
                  className="inline-flex size-5 items-center justify-center rounded-full text-fg-3 hover:bg-fill-2 hover:text-fg"
                >
                  <X size={12} aria-hidden="true" />
                </button>
              )}
            </div>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-2">
            <ConversationList searchQuery={searchQuery} />
          </div>

          <nav aria-label={t('App')} className="flex flex-col gap-0.5 border-t border-line px-2 py-2">
            {FOOTER_NAV.map((item) => (
              <NavItem key={item.path} {...item} />
            ))}
          </nav>
        </div>
      </aside>
    </>
  );
}
