import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchServerSettings,
  saveServerSettings,
  type ServerSettings,
  type ServerSettingsUpdate,
} from '@/lib/api';

export type ServerSettingsLoad =
  | { kind: 'loading' }
  | { kind: 'ready'; values: ServerSettings }
  | { kind: 'error'; message: string };

export interface ServerSettingsControl {
  load: ServerSettingsLoad;
  /** Saved keys the running server applies only after a restart. */
  restartRequired: (keyof ServerSettings)[];
  /**
   * Show `patch` at once and save it. With `debounce`, changes made in quick
   * succession (a slider being dragged) are saved together once they stop.
   * Resolves once saved, or with null when the save failed.
   */
  save: (patch: Partial<ServerSettings>, options?: { debounce?: boolean }) => Promise<ServerSettingsUpdate | null>;
  reload: () => Promise<void>;
}

const DEBOUNCE_MS = 400;

export interface ServerSettingsHandlers {
  /** After each successful save. */
  onSaved?: () => void;
  /** After a failed save, with the server's reason. */
  onError?: (message: string) => void;
}

/**
 * The settings the server keeps in config.toml (`/v1/settings`). Saves are
 * optimistic: the control moves at once and snaps back when the server
 * rejects the value.
 */
export function useServerSettings(apiUrl: string, handlers: ServerSettingsHandlers = {}): ServerSettingsControl {
  const [load, setLoad] = useState<ServerSettingsLoad>({ kind: 'loading' });
  const [restartRequired, setRestartRequired] = useState<(keyof ServerSettings)[]>([]);
  const confirmed = useRef<ServerSettings | null>(null);
  const pending = useRef<Partial<ServerSettings>>({});
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const waiting = useRef<Array<(result: ServerSettingsUpdate | null) => void>>([]);
  const handlersRef = useRef(handlers);
  useEffect(() => {
    handlersRef.current = handlers;
  });

  const reload = useCallback(async () => {
    setLoad({ kind: 'loading' });
    try {
      const values = await fetchServerSettings();
      confirmed.current = values;
      setLoad({ kind: 'ready', values: { ...values, ...pending.current } });
    } catch (error) {
      setLoad({ kind: 'error', message: error instanceof Error ? error.message : String(error) });
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload, apiUrl]);

  const flush = useCallback(async () => {
    timer.current = null;
    const patch = pending.current;
    const resolvers = waiting.current;
    pending.current = {};
    waiting.current = [];
    if (Object.keys(patch).length === 0) {
      resolvers.forEach((resolve) => resolve(null));
      return;
    }
    let result: ServerSettingsUpdate | null = null;
    try {
      result = await saveServerSettings(patch);
      const restart = result.restart_required;
      confirmed.current = result.values;
      setRestartRequired((keys) => [...new Set([...keys, ...restart])]);
      handlersRef.current.onSaved?.();
    } catch (error) {
      handlersRef.current.onError?.(error instanceof Error ? error.message : String(error));
    }
    // Show what the server holds, plus anything changed while this save ran.
    if (confirmed.current) {
      setLoad({ kind: 'ready', values: { ...confirmed.current, ...pending.current } });
    }
    resolvers.forEach((resolve) => resolve(result));
  }, []);

  // Leaving Settings within the debounce window still saves the change it showed.
  useEffect(() => () => {
    if (!timer.current) return;
    clearTimeout(timer.current);
    void flush();
  }, [flush]);

  const save = useCallback<ServerSettingsControl['save']>((patch, options = {}) => {
    pending.current = { ...pending.current, ...patch };
    setLoad((current) => current.kind === 'ready' ? { kind: 'ready', values: { ...current.values, ...patch } } : current);
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    const done = new Promise<ServerSettingsUpdate | null>((resolve) => waiting.current.push(resolve));
    if (options.debounce) {
      timer.current = setTimeout(() => { void flush(); }, DEBOUNCE_MS);
    } else {
      void flush();
    }
    return done;
  }, [flush]);

  return { load, restartRequired, save, reload };
}
