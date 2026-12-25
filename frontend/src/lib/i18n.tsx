import { DirectionProvider } from '@base-ui/react/direction-provider';
import { createContext, Fragment, useContext, useEffect, useLayoutEffect, useMemo, useSyncExternalStore, type ReactNode } from 'react';
import { fetchSystemLanguages, isTauri, setShellLanguage } from '@/lib/api';
import {
  applyDocumentLocale,
  localeDirection,
  resolveLocale,
  setSystemLanguages,
  translator,
  type Locale,
  type Translate,
} from '@/lib/locale';
import { useAppStore } from '@/lib/store';

const LocaleContext = createContext<{ locale: Locale; t: Translate }>({
  locale: 'en',
  t: translator('en'),
});

/** Reads the operating system's language list. Call it once before the first render. */
export async function loadSystemLanguages(): Promise<void> {
  setSystemLanguages(await fetchSystemLanguages());
}

function subscribeToDeviceLanguage(update: () => void): () => void {
  const refresh = () => { void loadSystemLanguages().then(update); };
  window.addEventListener('languagechange', refresh);
  // The system settings are another app, so coming back is when a change can show.
  if (isTauri()) window.addEventListener('focus', refresh);
  return () => {
    window.removeEventListener('languagechange', refresh);
    window.removeEventListener('focus', refresh);
  };
}

function getDeviceLocale(): Locale {
  return resolveLocale('system');
}

export function LanguageProvider({ children }: { children: ReactNode }) {
  const preference = useAppStore((state) => state.settings.language);
  const deviceLocale = useSyncExternalStore<Locale>(subscribeToDeviceLanguage, getDeviceLocale, () => 'en');
  const locale = preference === 'system' ? deviceLocale : preference;
  const direction = localeDirection(locale);
  const localization = useMemo(() => ({ locale, t: translator(locale) }), [locale]);

  useLayoutEffect(() => applyDocumentLocale(document.documentElement, locale), [locale]);
  useEffect(() => { void setShellLanguage(locale); }, [locale]);

  return (
    <LocaleContext.Provider value={localization}>
      <DirectionProvider direction={direction}>{children}</DirectionProvider>
    </LocaleContext.Provider>
  );
}

export function useLocale(): Locale {
  return useContext(LocaleContext).locale;
}

export function useTranslation(): Translate {
  return useContext(LocaleContext).t;
}

/** Render links and other inline elements in the order of the translated sentence. */
export function LocalizedText({ message, slots }: { message: string; slots: Record<string, ReactNode> }) {
  const t = useTranslation();
  return t(message).split(/(\{\w+\})/g).map((part, index) => {
    const name = part.slice(1, -1);
    return index % 2 !== 0 && Object.prototype.hasOwnProperty.call(slots, name)
      ? <Fragment key={index}>{slots[name]}</Fragment>
      : part;
  });
}
