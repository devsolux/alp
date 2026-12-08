import { useEffect, useState } from 'react';
import { greetingFor, msUntilGreetingChanges, type Greeting } from '@/lib/greeting';

/**
 * The greeting for the current local time. It changes at the next boundary
 * while the chat stays open, and is checked again when the window comes back
 * into view, since a timer can wake late after the computer sleeps.
 */
export function useGreeting(): Greeting {
  const [greeting, setGreeting] = useState(() => greetingFor(new Date()));

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const refresh = () => {
      clearTimeout(timer);
      const now = new Date();
      setGreeting(greetingFor(now));
      // A second past the boundary, so a timer that fires early still lands in it.
      timer = setTimeout(refresh, msUntilGreetingChanges(now) + 1000);
    };
    const onVisible = () => {
      if (document.visibilityState === 'visible') refresh();
    };
    refresh();
    window.addEventListener('focus', refresh);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('focus', refresh);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, []);

  return greeting;
}
