import { useEffect, useState } from 'react';
import { useAppStore } from '../lib/store';
import { fetchManagedAgents } from '../lib/api';

type PulseState = 'idle' | 'inferencing' | 'agent-active';

/**
 * A 2px activity line along the top edge of the window: cyan while a reply
 * streams, purple while an agent runs, absent when idle. It is decorative;
 * the chat announces streaming to assistive technology itself.
 */
export function SystemPulse({ apiReachable }: { apiReachable: boolean | null }) {
  const isStreaming = useAppStore((s) => s.streamState.isStreaming);
  const [hasRunningAgent, setHasRunningAgent] = useState(false);

  // Poll for running agents every 30s
  useEffect(() => {
    if (apiReachable === false) return;
    const check = () =>
      fetchManagedAgents()
        .then((agents) => setHasRunningAgent(agents.some((a) => a.status === 'running')))
        .catch(() => {});
    check();
    const interval = setInterval(check, 30000);
    return () => clearInterval(interval);
  }, [apiReachable]);

  let state: PulseState = 'idle';
  if (isStreaming) state = 'inferencing';
  if (hasRunningAgent) state = 'agent-active';

  if (apiReachable === false || state === 'idle') return null;

  const travel = state === 'agent-active';
  const color = travel ? 'var(--color-accent-purple)' : 'var(--color-accent)';

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-x-0 top-0 z-50 h-[2px]"
      style={{
        backgroundImage: travel
          ? `linear-gradient(90deg, transparent, ${color}, transparent)`
          : `linear-gradient(90deg, transparent 5%, ${color} 30%, ${color} 70%, transparent 95%)`,
        backgroundSize: travel ? '200% 100%' : '100% 100%',
        animation: travel ? 'pulse-travel 3s linear infinite' : 'pulse-glow 2s ease-in-out infinite',
      }}
    />
  );
}
