import React, { useEffect } from 'react';
import { isTauri } from '../../lib/api';
import {
  UPDATE_CHECK_INTERVAL_MS,
  isAutoUpdateDisabled,
  setAutoUpdateDisabled,
  useDesktopUpdate,
} from '../../lib/desktop-update';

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
    <div style={styles.banner} role="status" aria-live="polite">
      {phase === 'available' && update && (
        <div style={styles.row}>
          <span>Update available: <strong>v{update.version}</strong></span>
          <div style={styles.actions}>
            <button style={styles.primaryBtn} onClick={() => void install()}>Download and install</button>
            <button style={styles.secondaryBtn} onClick={dismiss}>Later</button>
            <button style={styles.muteBtn} onClick={turnOffChecks}>Turn off automatic checks</button>
          </div>
        </div>
      )}

      {phase === 'downloading' && (
        <div style={styles.row}>
          <span>{progress === null ? 'Downloading update…' : `Downloading update… ${progress}%`}</span>
          <div style={styles.progressBar}>
            <div style={{ ...styles.progressFill, width: `${progress ?? 0}%` }} />
          </div>
        </div>
      )}

      {phase === 'ready' && (
        <div style={styles.row}>
          <span style={{ color: '#a6e3a1' }}>Update installed. Relaunch ALP to finish.</span>
          <div style={styles.actions}>
            <button style={styles.successBtn} onClick={() => void relaunch()}>Relaunch now</button>
            <button style={styles.secondaryBtn} onClick={dismiss}>Later</button>
          </div>
        </div>
      )}

      {phase === 'error' && (
        <div style={styles.row}>
          <span style={{ color: '#f38ba8' }}>Update error: {error}</span>
          <div style={styles.actions}>
            <button style={styles.secondaryBtn} onClick={dismiss}>Dismiss</button>
          </div>
        </div>
      )}
    </div>
  );
}

const styles: Record<string, React.CSSProperties> = {
  banner: {
    padding: '10px 24px',
    backgroundColor: '#181825',
    borderBottom: '1px solid #313244',
  },
  row: {
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: '16px',
    fontSize: '13px',
  },
  actions: {
    display: 'flex',
    gap: '8px',
    alignItems: 'center',
  },
  primaryBtn: {
    padding: '4px 14px',
    border: 'none',
    borderRadius: '4px',
    backgroundColor: '#89b4fa',
    color: '#1e1e2e',
    fontSize: '12px',
    fontWeight: 600,
    cursor: 'pointer',
  },
  successBtn: {
    padding: '4px 14px',
    border: 'none',
    borderRadius: '4px',
    backgroundColor: '#a6e3a1',
    color: '#1e1e2e',
    fontSize: '12px',
    fontWeight: 600,
    cursor: 'pointer',
  },
  secondaryBtn: {
    padding: '4px 14px',
    border: '1px solid #45475a',
    borderRadius: '4px',
    backgroundColor: 'transparent',
    color: '#a6adc8',
    fontSize: '12px',
    cursor: 'pointer',
  },
  muteBtn: {
    padding: '0',
    border: 'none',
    backgroundColor: 'transparent',
    color: '#585b70',
    fontSize: '11px',
    cursor: 'pointer',
    textDecoration: 'underline',
  },
  progressBar: {
    flex: 1,
    maxWidth: '300px',
    height: '6px',
    backgroundColor: '#313244',
    borderRadius: '3px',
    overflow: 'hidden',
  },
  progressFill: {
    height: '100%',
    backgroundColor: '#89b4fa',
    borderRadius: '3px',
    transition: 'width 0.3s ease',
  },
};
