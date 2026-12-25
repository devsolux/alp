import { useTranslation } from '@/lib/i18n';
import { useEffect, useState } from 'react';
import { Outlet, useNavigate } from 'react-router';
import { CircleAlert } from 'lucide-react';
import { ApprovalBell } from './ApprovalBell';
import { Sidebar } from './Sidebar/Sidebar';
import { SystemPulse } from './SystemPulse';
import { useAppStore } from '../lib/store';
import { checkHealth } from '../lib/api';

export function Layout() {
  const t = useTranslation();
  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const setSidebarOpen = useAppStore((s) => s.setSidebarOpen);
  const [apiReachable, setApiReachable] = useState<boolean | null>(null);

  useEffect(() => {
    const check = () => checkHealth().then(setApiReachable);
    check();
    const interval = setInterval(check, 30000);
    const onFocus = () => check();
    window.addEventListener('focus', onFocus);
    return () => {
      clearInterval(interval);
      window.removeEventListener('focus', onFocus);
    };
  }, []);

  // A sidebar that overlays the content (narrow windows) closes with Escape.
  useEffect(() => {
    if (!sidebarOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && window.innerWidth < 768) setSidebarOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [sidebarOpen, setSidebarOpen]);

  const navigate = useNavigate();

  return (
    <div
      // Toolbars read this to leave room for the button that shows the sidebar.
      data-sidebar={sidebarOpen ? 'shown' : 'hidden'}
      className="group/app relative flex h-full w-full flex-col overflow-hidden bg-canvas text-fg"
    >
      <SystemPulse apiReachable={apiReachable} />

      {apiReachable === false && (
        <div
          role="alert"
          className="flex shrink-0 items-center gap-3 border-b border-danger/20 bg-danger/8 px-4 py-2 text-sm"
        >
          <CircleAlert size={16} className="shrink-0 text-danger" aria-hidden="true" />
          <span className="min-w-0 flex-1">
            {t('Can’t reach the ALP server. Check that it’s running, or change its address in Settings.')}
          </span>
          <button
            type="button"
            onClick={() => navigate('/settings')}
            className="shrink-0 rounded-md px-2 py-1 text-sm font-medium text-tint hover:bg-tint-soft"
          >
            {t('Open Settings')}
          </button>
        </div>
      )}

      <div className="relative flex min-h-0 flex-1">
        <Sidebar />
        {sidebarOpen && (
          <div
            aria-hidden="true"
            className="fixed inset-0 z-20 bg-black/30 md:hidden"
            onClick={() => setSidebarOpen(false)}
          />
        )}
        <main id="main" className="relative flex h-full min-w-0 flex-1 flex-col overflow-hidden">
          <Outlet />
        </main>
        <ApprovalBell />
      </div>
    </div>
  );
}
