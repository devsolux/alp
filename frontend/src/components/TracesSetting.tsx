import { LocalizedText } from '@/lib/i18n';

/** Traces are off until the user turns them on, so an empty list names the setting. */
export function TracesSetting() {
  return (
    <LocalizedText
      message="Traces are recorded only when {config} is set in config.toml. Restart the ALP server after you change it."
      slots={{ config: <code dir="ltr" className="font-mono text-xs">[traces] enabled = true</code> }}
    />
  );
}
