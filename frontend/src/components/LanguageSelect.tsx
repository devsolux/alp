import { Languages } from 'lucide-react';
import { useTranslation } from '@/lib/i18n';
import { LANGUAGES, type LanguagePreference } from '@/lib/locale';
import { useAppStore } from '@/lib/store';

export function LanguageSelect({ id, className, 'aria-describedby': describedBy, onSaved }: {
  id?: string;
  className: string;
  'aria-describedby'?: string;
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
        updateSettings({ language: event.currentTarget.value as LanguagePreference });
        onSaved?.();
      }}
      className={className}
    >
      <option value="system">{t('Automatic (device language)')}</option>
      {Object.entries(LANGUAGES).map(([locale, name]) => (
        <option key={locale} value={locale} lang={locale}>{name}</option>
      ))}
    </select>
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
