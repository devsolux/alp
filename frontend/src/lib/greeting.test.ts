import { describe, expect, it } from 'vitest';
import { greetingFor, msUntilGreetingChanges } from '@/lib/greeting';

const at = (hour: number, minute = 0) => new Date(2026, 11, 9, hour, minute);
const HOUR = 60 * 60 * 1000;

describe('greeting', () => {
  it.each([
    [0, 30, 'Good evening'],
    [4, 59, 'Good evening'],
    [5, 0, 'Good morning'],
    [11, 59, 'Good morning'],
    [12, 0, 'Good afternoon'],
    [17, 59, 'Good afternoon'],
    [18, 0, 'Good evening'],
    [23, 59, 'Good evening'],
  ])('greets %i:%i with %s', (hour, minute, greeting) => {
    expect(greetingFor(at(hour, minute))).toBe(greeting);
  });

  it('counts down to the next change, overnight included', () => {
    expect(msUntilGreetingChanges(at(4))).toBe(HOUR);
    expect(msUntilGreetingChanges(at(11, 30))).toBe(HOUR / 2);
    expect(msUntilGreetingChanges(at(12))).toBe(6 * HOUR);
    expect(msUntilGreetingChanges(at(23))).toBe(6 * HOUR);
  });

  it('lands in the next greeting when the countdown ends', () => {
    for (let hour = 0; hour < 24; hour++) {
      const now = at(hour, 15);
      const later = new Date(now.getTime() + msUntilGreetingChanges(now));
      expect(greetingFor(later)).not.toBe(greetingFor(now));
    }
  });
});
