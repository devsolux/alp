// The chat's empty-state greeting follows the local time of day.

export type Greeting = 'Good morning' | 'Good afternoon' | 'Good evening';

/** The hours at which the greeting changes: morning, afternoon, evening. */
const MORNING = 5;
const AFTERNOON = 12;
const EVENING = 18;

/**
 * The greeting for `now` in local time. The small hours belong to the evening:
 * "Good morning" at half past midnight reads wrong.
 */
export function greetingFor(now: Date): Greeting {
  const hour = now.getHours();
  if (hour >= MORNING && hour < AFTERNOON) return 'Good morning';
  if (hour >= AFTERNOON && hour < EVENING) return 'Good afternoon';
  return 'Good evening';
}

/** Milliseconds from `now` until the greeting next changes. */
export function msUntilGreetingChanges(now: Date): number {
  const hour = now.getHours();
  const next = new Date(now);
  next.setMinutes(0, 0, 0);
  if (hour < MORNING) next.setHours(MORNING);
  else if (hour < AFTERNOON) next.setHours(AFTERNOON);
  else if (hour < EVENING) next.setHours(EVENING);
  else {
    // setDate keeps the wall-clock hour across a daylight-saving change.
    next.setDate(next.getDate() + 1);
    next.setHours(MORNING);
  }
  return next.getTime() - now.getTime();
}
