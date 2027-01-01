import { lazy, Suspense, useEffect, useState, useCallback, type ReactNode } from 'react';
import { Routes, Route, useNavigate } from 'react-router';
import { Loader2 } from 'lucide-react';
import { Layout } from './components/Layout';
import { ChatPage } from './pages/ChatPage';
import { CommandPalette } from './components/CommandPalette';
import { SetupScreen } from './components/SetupScreen';
import { Toaster } from './components/ui/sonner';
import { useAppStore } from './lib/store';
import { fetchServerInfo, fetchUsage, isTauri, loadAvailableModels, syncOperatorSession } from './lib/api';
import { useOperatorSession } from './lib/operator-session';
import { useNewChat } from './hooks/useNewChat';
import { hasModKey, shortcutKey } from './lib/platform';
import { watchDesktopServer } from './lib/server-watch';
import { applyTextSize, applyTheme, watchSystemTheme } from './lib/theme';
import { useLocale, useTranslation } from '@/lib/i18n';
import { localeDirection } from '@/lib/locale';

// Chat is the start page, so it ships in the main chunk with the shell. Every
// other page is its own chunk, fetched on first visit. The service worker
// precaches those chunks too, so they still open offline, and the desktop app
// loads them from its bundled files.
const DashboardPage = lazy(() => import('./pages/DashboardPage').then((m) => ({ default: m.DashboardPage })));
const SettingsPage = lazy(() => import('./pages/SettingsPage').then((m) => ({ default: m.SettingsPage })));
const GetStartedPage = lazy(() => import('./pages/GetStartedPage').then((m) => ({ default: m.GetStartedPage })));
const AgentsPage = lazy(() => import('./pages/AgentsPage').then((m) => ({ default: m.AgentsPage })));
const TeamsPage = lazy(() => import('./pages/TeamsPage').then((m) => ({ default: m.TeamsPage })));
const SkillsPage = lazy(() => import('./pages/SkillsPage').then((m) => ({ default: m.SkillsPage })));
const ConnectorsPage = lazy(() => import('./pages/ConnectorsPage').then((m) => ({ default: m.ConnectorsPage })));
const McpServersPage = lazy(() => import('./pages/McpServersPage').then((m) => ({ default: m.McpServersPage })));
const LogsPage = lazy(() => import('./pages/LogsPage').then((m) => ({ default: m.LogsPage })));

function PageLoading() {
  const t = useTranslation();
  return (
    <div role="status" className="flex items-center gap-3 p-4 text-sm text-fg-2">
      <Loader2 aria-hidden="true" size={16} className="animate-spin text-tint motion-reduce:animate-none" />
      {t('Loading…')}
    </div>
  );
}

// One boundary per route: the sidebar and toolbar stay put while a page's
// chunk loads, and only the page area shows the spinner.
function LazyPage({ children }: { children: ReactNode }) {
  return <Suspense fallback={<PageLoading />}>{children}</Suspense>;
}

export default function App() {
  const t = useTranslation();
  const locale = useLocale();
  const [setupDone, setSetupDone] = useState(!isTauri());
  const handleSetupReady = useCallback(() => setSetupDone(true), []);
  const setModels = useAppStore((s) => s.setModels);
  const setModelsLoading = useAppStore((s) => s.setModelsLoading);
  const setServerInfo = useAppStore((s) => s.setServerInfo);
  const setUsage = useAppStore((s) => s.setUsage);
  const settings = useAppStore((s) => s.settings);
  const commandPaletteOpen = useAppStore((s) => s.commandPaletteOpen);
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen);

  // Appearance: <html> always carries the resolved light or dark class, and
  // follows the system while the setting is "system".
  useEffect(() => {
    applyTheme(settings.theme);
    if (settings.theme !== 'system') return;
    return watchSystemTheme(() => applyTheme('system'));
  }, [settings.theme]);

  useEffect(() => {
    applyTextSize(settings.fontSize);
  }, [settings.fontSize]);

  // Sync overlay conversations into the main app
  const importOverlay = useAppStore((s) => s.importOverlayConversation);
  useEffect(() => {
    if (!isTauri()) return;
    importOverlay();
    const interval = setInterval(importOverlay, 5000);
    return () => clearInterval(interval);
  }, [importOverlay]);

  // The desktop app's server can end while the app runs. The setup screen then says so and
  // starts it again; until it has, nothing here may talk to whatever takes the port.
  useEffect(() => {
    if (!setupDone || !isTauri()) return;
    return watchDesktopServer(() => setSetupDone(false));
  }, [setupDone]);

  // Wait for desktop setup so a startup request cannot clear the models
  // SetupScreen loaded before handing off to chat.
  useEffect(() => {
    if (!setupDone) return;
    let cancelled = false;
    setModelsLoading(true);
    loadAvailableModels()
      .then((m) => {
        if (!cancelled) setModels(m);
      })
      // Preserve models already loaded by setup if this refresh fails.
      .catch(() => {})
      .finally(() => {
        if (!cancelled) setModelsLoading(false);
      });
    return () => { cancelled = true; };
  }, [setupDone, setModels, setModelsLoading]);

  // Fetch server info
  useEffect(() => {
    if (!setupDone) return;
    fetchServerInfo().then(setServerInfo).catch(() => {});
  }, [setupDone, setServerInfo]);

  // The operator session: drop one the server no longer knows and, in the
  // desktop app, sign in with the launcher's credential. Again when the API
  // server changes, and when the session expires, so the desktop app stays
  // signed in.
  const apiUrl = settings.apiUrl;
  const operatorExpiry = useOperatorSession((s) => s.session?.expiresAt ?? 0);
  useEffect(() => {
    if (!setupDone) return;
    void syncOperatorSession();
  }, [setupDone, apiUrl]);
  useEffect(() => {
    if (!setupDone || !operatorExpiry) return;
    // setTimeout runs at once for delays past 2^31 - 1 ms.
    const delay = Math.min(Math.max(0, operatorExpiry * 1000 - Date.now()) + 1000, 2 ** 31 - 1);
    const timer = setTimeout(() => { void syncOperatorSession(); }, delay);
    return () => clearTimeout(timer);
  }, [setupDone, operatorExpiry]);

  // Poll the local token usage the ALP server counts from its own telemetry.
  useEffect(() => {
    if (!setupDone) return;
    const refresh = () => fetchUsage().then(setUsage).catch(() => {});
    refresh();
    const interval = setInterval(refresh, 30000);
    return () => clearInterval(interval);
  }, [setupDone, setUsage]);

  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const navigate = useNavigate();
  const newChat = useNewChat();

  // Global keyboard shortcuts. ⌘ on macOS, Ctrl elsewhere.
  //   ⌘K  choose a model        ⌘,  Settings (HIG standard)
  //   ⌘I  system panel          ⇧⌘O new chat (⌘N too in the desktop app,
  //   ⌘.  stop generating            where the browser does not own it)
  useEffect(() => {
    if (!setupDone) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (!hasModKey(e) || e.altKey || e.isComposing) return;
      const key = shortcutKey(e);
      if (key === 'k' && !e.shiftKey) {
        e.preventDefault();
        setCommandPaletteOpen(!useAppStore.getState().commandPaletteOpen);
      } else if (key === 'i' && !e.shiftKey) {
        e.preventDefault();
        toggleSystemPanel();
      } else if (key === ',' && !e.shiftKey) {
        e.preventDefault();
        navigate('/settings');
      } else if ((key === 'o' && e.shiftKey) || (key === 'n' && !e.shiftKey && isTauri())) {
        e.preventDefault();
        newChat();
      } else if (key === '.' && !e.shiftKey && useAppStore.getState().streamState.isStreaming) {
        e.preventDefault();
        useAppStore.getState().stopStream();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [setupDone, setCommandPaletteOpen, toggleSystemPanel, navigate, newChat]);


  if (!setupDone) {
    return <SetupScreen onReady={handleSetupReady} />;
  }

  return (
    <>
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<ChatPage />} />
          <Route path="dashboard" element={<LazyPage><DashboardPage /></LazyPage>} />
          <Route path="settings" element={<LazyPage><SettingsPage /></LazyPage>} />
          <Route path="get-started" element={<LazyPage><GetStartedPage /></LazyPage>} />
          <Route path="mcp-servers" element={<LazyPage><McpServersPage /></LazyPage>} />
          <Route path="connectors" element={<LazyPage><ConnectorsPage /></LazyPage>} />
          <Route path="skills" element={<LazyPage><SkillsPage /></LazyPage>} />
          <Route path="agents" element={<LazyPage><AgentsPage /></LazyPage>} />
          <Route path="teams" element={<LazyPage><TeamsPage /></LazyPage>} />
          <Route path="logs" element={<LazyPage><LogsPage /></LazyPage>} />
        </Route>
      </Routes>
      {/* Top centre, below the 48 px toolbar: clear of the composer and its Send button. */}
      <Toaster
        position="top-center"
        offset={{ top: 56 }}
        dir={localeDirection(locale)}
        containerAriaLabel={t('Notifications')}
        toastOptions={{ closeButtonAriaLabel: t('Close') }}
      />
      {commandPaletteOpen && <CommandPalette />}
    </>
  );
}
