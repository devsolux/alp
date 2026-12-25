import { Languages } from 'lucide-react';
import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import { LANGUAGES, localeDirection, localeTag, type LanguagePreference, type Locale } from '@/lib/locale';
import { useAppStore } from '@/lib/store';

const LOCALES = Object.keys(LANGUAGES) as Locale[];

export function LanguageSelect({ id, className, 'aria-describedby': describedBy, onSaved }: {
  id?: string;
  className: string;
  'aria-describedby'?: string;
  /** Called when the choice was saved. A failed save shows its own error. */
  onSaved?: () => void;
}) {
  const t = useTranslation();
  const preference = useAppStore((state) => state.settings.language);
  const updateSettings = useAppStore((state) => state.updateSettings);

  return (
    <select
      id={id}
      aria-describedby={describedBy}
      value={preference}
      onChange={(event) => {
        if (updateSettings({ language: event.currentTarget.value as LanguagePreference })) onSaved?.();
      }}
      className={className}
    >
      <option value="system">{t('Automatic')}</option>
      {LOCALES.map((locale) => (
        <option key={locale} value={locale} lang={localeTag(locale)} dir={localeDirection(locale)}>
          {LANGUAGES[locale]}
        </option>
      ))}
    </select>
  );
}

/** What the language setting does and, with Automatic, which language is active now. */
export function LanguageDescription() {
  const t = useTranslation();
  const locale = useLocale();
  const automatic = useAppStore((state) => state.settings.language === 'system');

  return (
    <>
      {t('Automatic uses the first supported language of your device or browser.')}
      {automatic && (
        <>
          {' '}
          <LocalizedText
            message="Active now: {language}"
            slots={{ language: <bdi lang={localeTag(locale)}>{LANGUAGES[locale]}</bdi> }}
          />
        </>
      )}
    </>
  );
}

export function SetupLanguageSelect() {
  const t = useTranslation();

  return (
    <label className="mx-auto mt-4 flex w-fit max-w-full flex-wrap items-center justify-center gap-2 text-sm text-fg-2">
      <span className="inline-flex items-center gap-1.5">
        <Languages size={16} aria-hidden="true" />
        {t('App language')}
      </span>
      <LanguageSelect className="h-8 max-w-full cursor-pointer rounded-lg border border-line-strong bg-field px-2.5 text-sm text-fg" />
    </label>
  );
}
