import { create } from 'zustand';
import {
  checkForDesktopUpdate,
  installDesktopUpdate,
  relaunchDesktopApp,
  type DesktopUpdate,
} from './api';

export type DesktopUpdatePhase = 'idle' | 'available' | 'downloading' | 'ready' | 'error';

/** How often the desktop app looks for a stable release while auto-update is on. */
export const UPDATE_CHECK_INTERVAL_MS = 30 * 60 * 1000;

const DISABLED_KEY = 'alp-auto-update-disabled';

/** Whether the background check is off. A check the user starts in Settings still runs. */
export function isAutoUpdateDisabled(): boolean {
  try {
    return localStorage.getItem(DISABLED_KEY) === '1';
  } catch {
    return false;
  }
}

export function setAutoUpdateDisabled(disabled: boolean): void {
  try {
    if (disabled) {
      localStorage.setItem(DISABLED_KEY, '1');
    } else {
      localStorage.removeItem(DISABLED_KEY);
    }
  } catch {
    // Private mode or a full quota: the choice lasts for this session only.
  }
}

/**
 * One update flow for the whole desktop app. The banner and Settings' "Check now" share it, so
 * a check started in Settings shows the same banner as the background check. The desktop shell
 * decides what an update is (a stable release newer than the running app) and installs only
 * the one its last check found.
 */
interface DesktopUpdateStore {
  phase: DesktopUpdatePhase;
  update: DesktopUpdate | null;
  /** Download progress from 0 to 100, or null while the size is unknown. */
  progress: number | null;
  /**
   * What went wrong, in English. The banner translates it when it renders, so it follows the
   * interface language. The app's own messages have translations: "Restart ALP to finish the
   * update." from here, and "Could not install the update" and "Updates are installed by the
   * desktop app only." from `installDesktopUpdate`. The shell's messages are shown as they are.
   */
  error: string | null;
  /** The user chose "Later" for the update on offer. */
  dismissed: boolean;
  /** Asks the shell for a stable update. Rejects when the check itself fails. */
  check: () => Promise<DesktopUpdate | null>;
  install: () => Promise<void>;
  relaunch: () => Promise<void>;
  dismiss: () => void;
}

export const useDesktopUpdate = create<DesktopUpdateStore>((set, get) => ({
  phase: 'idle',
  update: null,
  progress: null,
  error: null,
  dismissed: false,

  check: async () => {
    const { phase, update: current } = get();
    // A download in progress or an installed update waiting for a relaunch is not replaced.
    if (phase === 'downloading' || phase === 'ready') return current;
    const update = await checkForDesktopUpdate();
    // The user may have started the install while the check ran.
    const now = get();
    if (now.phase === 'downloading' || now.phase === 'ready') return now.update;
    if (update) {
      const same = current?.version === update.version;
      set({
        phase: 'available',
        update,
        error: null,
        dismissed: same && phase === 'available' ? now.dismissed : false,
      });
    } else {
      set({ phase: 'idle', update: null, error: null, dismissed: false });
    }
    return update;
  },

  install: async () => {
    if (get().phase !== 'available') return;
    set({ phase: 'downloading', progress: null, error: null });
    let total = 0;
    let received = 0;
    try {
      await installDesktopUpdate((event) => {
        if (event.event === 'started') {
          total = event.data.contentLength ?? 0;
          set({ progress: total > 0 ? 0 : null });
        } else if (event.event === 'progress') {
          received += event.data.chunkLength;
          if (total > 0) set({ progress: Math.min(100, Math.round((received / total) * 100)) });
        } else {
          set({ progress: 100 });
        }
      });
      set({ phase: 'ready', progress: 100 });
    } catch (e) {
      // The shell hands an update out once; the next check offers it again.
      set({ phase: 'error', error: e instanceof Error ? e.message : String(e) });
    }
  },

  relaunch: async () => {
    try {
      await relaunchDesktopApp();
    } catch {
      set({ phase: 'error', error: 'Restart ALP to finish the update.' });
    }
  },

  dismiss: () => {
    if (get().phase === 'error') {
      set({ phase: 'idle', update: null, error: null, dismissed: false });
    } else {
      set({ dismissed: true });
    }
  },
}));
