import { CalendarDays, Contact, Hash, Link2, ListChecks, Mail } from 'lucide-react';
import { describe, expect, it } from 'vitest';

import { connectorIcon } from './connector-icons';

describe('connectorIcon', () => {
  it('gives every mail backend the mail icon', () => {
    for (const id of ['gmail', 'gmail_imap', 'imap', 'outlook']) {
      expect(connectorIcon(id)).toBe(Mail);
    }
  });

  it('gives the Apple sources their own icons instead of the fallback', () => {
    expect(connectorIcon('apple_calendar')).toBe(CalendarDays);
    expect(connectorIcon('apple_contacts')).toBe(Contact);
    expect(connectorIcon('slack')).toBe(Hash);
  });

  // Regression: Google Tasks fell back to the link icon.
  it('gives Google Tasks a task list icon', () => {
    expect(connectorIcon('google_tasks')).toBe(ListChecks);
  });

  it('falls back to a link icon for an unknown source', () => {
    expect(connectorIcon('unknown_source')).toBe(Link2);
  });
});
