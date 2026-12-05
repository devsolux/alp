import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';
import { ErrorBoundary } from './components/ErrorBoundary';
import App from './App';
import { initApiBase } from './lib/api';
import { applyTextSize, applyTheme, type TextSize, type ThemeMode } from './lib/theme';
import { LanguageProvider } from '@/lib/i18n';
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
applyDocumentLocale(document.documentElement, resolveLocale(useAppStore.getState().settings.language));

// Fetch the API base URL from the Tauri backend before rendering.
// This ensures ALP_PORT is defined in one place (the Rust backend).
// In non-Tauri environments this is a no-op.
initApiBase().finally(() => {
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <LanguageProvider>
        <ErrorBoundary>
          <MotionConfig reducedMotion="user">
            <BrowserRouter>
              <App />
            </BrowserRouter>
          </MotionConfig>
        </ErrorBoundary>
      </LanguageProvider>
    </StrictMode>,
  );
});
