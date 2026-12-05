import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import { useEffect } from 'react';
import { isTauri } from '../../lib/api';
import {
  UPDATE_CHECK_INTERVAL_MS,
  isAutoUpdateDisabled,
  setAutoUpdateDisabled,
  useDesktopUpdate,
} from '../../lib/desktop-update';
import { Button } from '@/components/ui/button';

/** Local development escape hatch: `VITE_ALP_NO_UPDATER=1 npm run tauri dev`. */
function updaterOffForDevelopment(): boolean {
  const flag = import.meta.env.VITE_ALP_NO_UPDATER;
  return flag === '1' || flag === 'true';
}

/**
 * The desktop app's update banner. It checks the stable channel at launch and every 30 minutes
 * while automatic checks are on, and shows what a check from Settings finds as well. Nothing is
 * downloaded until the user chooses to.
 */
export function UpdateChecker() {
  const t = useTranslation();
  const locale = useLocale();
  const phase = useDesktopUpdate((s) => s.phase);
  const update = useDesktopUpdate((s) => s.update);
  const progress = useDesktopUpdate((s) => s.progress);
  const error = useDesktopUpdate((s) => s.error);
  const dismissed = useDesktopUpdate((s) => s.dismissed);
  const install = useDesktopUpdate((s) => s.install);
  const relaunch = useDesktopUpdate((s) => s.relaunch);
  const dismiss = useDesktopUpdate((s) => s.dismiss);

  useEffect(() => {
    if (!isTauri() || updaterOffForDevelopment()) return;
    // The setting is read on every tick, so turning checks back on in Settings takes effect
    // without a restart.
    const backgroundCheck = () => {
      if (isAutoUpdateDisabled()) return;
      useDesktopUpdate.getState().check().catch(() => {
        // Offline, or GitHub is unreachable: the next check tries again.
      });
    };
    backgroundCheck();
    const interval = setInterval(backgroundCheck, UPDATE_CHECK_INTERVAL_MS);
    return () => clearInterval(interval);
  }, []);

  const turnOffChecks = () => {
    setAutoUpdateDisabled(true);
    dismiss();
  };

  if (phase === 'idle') return null;
  if (dismissed && (phase === 'available' || phase === 'ready')) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="border-b border-line bg-fill-1 px-6 py-2.5 text-callout text-fg"
    >
      {phase === 'available' && update && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <span>
            <LocalizedText
              message="ALP {version} is available."
              slots={{ version: <bdi className="font-semibold">{update.version}</bdi> }}
            />
          </span>
          <div className="flex items-center gap-2">
            <Button size="sm" onClick={() => void install()}>{t('Download and Install')}</Button>
            <Button variant="outline" size="sm" onClick={dismiss}>{t('Later')}</Button>
            <Button variant="ghost" size="sm" onClick={turnOffChecks}>{t('Turn Off Automatic Checks')}</Button>
          </div>
        </div>
      )}

      {phase === 'downloading' && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <span>{t('Downloading the update…')}</span>
          <div className="flex flex-1 items-center justify-end gap-3">
            <div
              role="progressbar"
              aria-label={t('Update download')}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={progress ?? undefined}
              className="h-1.5 w-full max-w-[300px] overflow-hidden rounded-full bg-fill-2"
            >
              <div
                className="h-full rounded-full bg-tint transition-[width] duration-300 motion-reduce:transition-none"
                style={{ width: `${progress ?? 0}%` }}
              />
            </div>
            {/* The percentage is for sighted users; the progress bar reports it to screen readers. */}
            <span aria-hidden="true" className="w-10 text-end text-xs text-fg-2 tabular-nums">
              {progress === null ? '' : (progress / 100).toLocaleString(locale, { style: 'percent' })}
            </span>
          </div>
        </div>
      )}

      {phase === 'ready' && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <span className="text-positive">{t('The update is installed. Relaunch ALP to finish.')}</span>
          <div className="flex items-center gap-2">
            <Button size="sm" onClick={() => void relaunch()}>{t('Relaunch Now')}</Button>
            <Button variant="outline" size="sm" onClick={dismiss}>{t('Later')}</Button>
          </div>
        </div>
      )}

      {phase === 'error' && (
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <span className="text-danger select-text">
            {/* t(error) translates the app's own messages (see desktop-update.ts); the shell's pass through. */}
            {error
              ? t('Couldn’t finish the update. {1}', { 1: t(error) })
              : t('Couldn’t finish the update.')}
          </span>
          <div className="flex items-center gap-2">
            <Button variant="outline" size="sm" onClick={dismiss}>{t('Dismiss')}</Button>
          </div>
        </div>
      )}
    </div>
  );
}
