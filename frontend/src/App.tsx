import { useEffect, useState, useCallback } from 'react';
import { Routes, Route, useNavigate } from 'react-router';
import { Layout } from './components/Layout';
import { ChatPage } from './pages/ChatPage';
import { DashboardPage } from './pages/DashboardPage';
import { SettingsPage } from './pages/SettingsPage';
import { GetStartedPage } from './pages/GetStartedPage';
import { AgentsPage } from './pages/AgentsPage';
import { DataSourcesPage } from './pages/DataSourcesPage';
import { McpServersPage } from './pages/McpServersPage';
import { LogsPage } from './pages/LogsPage';
import { CommandPalette } from './components/CommandPalette';
import { SetupScreen } from './components/SetupScreen';
import { Toaster } from './components/ui/sonner';
import { useAppStore } from './lib/store';
import { fetchServerInfo, fetchUsage, isTauri, loadAvailableModels } from './lib/api';
import { UpdateChecker } from './components/Desktop/UpdateChecker';
import { useNewChat } from './hooks/useNewChat';
import { hasModKey, shortcutKey } from './lib/platform';
import { applyTextSize, applyTheme, watchSystemTheme } from './lib/theme';
import { useLocale, useTranslation } from '@/lib/i18n';
import { localeDirection } from '@/lib/locale';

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

  // Poll the local token usage the ALP server counts from its own telemetry.
  useEffect(() => {
    const refresh = () => fetchUsage().then(setUsage).catch(() => {});
    refresh();
    const interval = setInterval(refresh, 30000);
    return () => clearInterval(interval);
  }, [setUsage]);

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
      <UpdateChecker />
      <Routes>
        <Route element={<Layout />}>
          <Route index element={<ChatPage />} />
          <Route path="dashboard" element={<DashboardPage />} />
          <Route path="settings" element={<SettingsPage />} />
          <Route path="get-started" element={<GetStartedPage />} />
          <Route path="mcp-servers" element={<McpServersPage />} />
          <Route path="data-sources" element={<DataSourcesPage />} />
          <Route path="agents" element={<AgentsPage />} />
          <Route path="logs" element={<LogsPage />} />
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
