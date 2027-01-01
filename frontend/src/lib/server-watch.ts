import { getSetupStatus } from '@/lib/api';

const CHECK_INTERVAL_MS = 2000;

/**
 * Asks the desktop shell now and then whether its server still runs, and calls `onEnded`
 * once when the shell reports that it ended. Asks the shell only, never the server's port.
 * Returns a function that stops asking.
 */
export function watchDesktopServer(onEnded: () => void): () => void {
  let stopped = false;
  const stop = () => {
    stopped = true;
    clearInterval(interval);
  };
  const interval = setInterval(async () => {
    const status = await getSetupStatus();
    if (stopped || !status || status.server_ready || !status.error) return;
    stop();
    onEnded();
  }, CHECK_INTERVAL_MS);
  return stop;
}
