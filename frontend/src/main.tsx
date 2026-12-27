import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';
import { ErrorBoundary } from './components/ErrorBoundary';
import { AboutDialog } from './components/AboutDialog';
import App from './App';
import { initApiBase, isTauri } from './lib/api';
import { applyTextSize, applyTheme, type TextSize, type ThemeMode } from './lib/theme';
import { LanguageProvider, loadSystemLanguages } from '@/lib/i18n';
import { applyDocumentLocale, resolveLocale } from '@/lib/locale';
import { useAppStore } from '@/lib/store';
import { MotionConfig } from 'motion/react';
import './index.css';

// Resolve the appearance before the first render so the window never
// flashes the wrong theme or text size.
function applyInitialAppearance() {
  let theme: ThemeMode = 'system';
  let textSize: TextSize = 'default';
  try {
    const raw = localStorage.getItem('alp-settings');
    const settings = raw ? JSON.parse(raw) : {};
    if (settings.theme === 'light' || settings.theme === 'dark') theme = settings.theme;
    if (settings.fontSize === 'small' || settings.fontSize === 'large') textSize = settings.fontSize;
  } catch { /* use the system appearance */ }
  applyTheme(theme);
  applyTextSize(textSize);
}

applyInitialAppearance();

// Ask the Tauri backend for the API base URL and the system's languages before
// rendering, so ALP_PORT is defined in one place (the Rust backend) and the first
// screen is already in the right language. In a browser this is a no-op.
Promise.all([initApiBase(), loadSystemLanguages()]).finally(() => {
  applyDocumentLocale(document.documentElement, resolveLocale(useAppStore.getState().settings.language));
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <LanguageProvider>
        <ErrorBoundary>
          <MotionConfig reducedMotion="user">
            <BrowserRouter>
              <App />
            </BrowserRouter>
            {/* Beside the app, so the menu opens it during setup too. */}
            {isTauri() && <AboutDialog />}
          </MotionConfig>
        </ErrorBoundary>
      </LanguageProvider>
    </StrictMode>,
  );
});
