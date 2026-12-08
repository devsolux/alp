import {
  Bell,
  Bike,
  CalendarDays,
  Cloud,
  CloudSun,
  Contact,
  FileSpreadsheet,
  FileText,
  Hash,
  HeartPulse,
  Link2,
  ListChecks,
  ListTodo,
  Mail,
  MessageCircle,
  MessagesSquare,
  Moon,
  Music,
  Newspaper,
  Presentation,
  Rss,
  StickyNote,
} from 'lucide-react';
import { describe, expect, it } from 'vitest';

import { SOURCE_CATALOG } from '@/types/connectors';
import { connectorIcon } from './connector-icons';

describe('connectorIcon', () => {
  it('gives every mail backend the mail icon', () => {
    for (const id of ['gmail', 'gmail_imap', 'imap', 'outlook', 'apple_mail']) {
      expect(connectorIcon(id)).toBe(Mail);
    }
  });

  it('gives the Apple connectors their own icons instead of the fallback', () => {
    expect(connectorIcon('apple_calendar')).toBe(CalendarDays);
    expect(connectorIcon('apple_contacts')).toBe(Contact);
    expect(connectorIcon('apple_notes')).toBe(StickyNote);
    expect(connectorIcon('imessage')).toBe(MessageCircle);
    expect(connectorIcon('apple_reminders')).toBe(ListTodo);
    expect(connectorIcon('icloud_drive')).toBe(Cloud);
    expect(connectorIcon('apple_music')).toBe(Music);
    expect(connectorIcon('apple_health')).toBe(HeartPulse);
    expect(connectorIcon('slack')).toBe(Hash);
  });

  // Regression: Google Tasks fell back to the link icon.
  it('gives Google Tasks a task list icon', () => {
    expect(connectorIcon('google_tasks')).toBe(ListChecks);
  });

  it('gives Google Chat, Docs, Sheets and Slides their own icons', () => {
    expect(connectorIcon('gchat')).toBe(MessagesSquare);
    expect(connectorIcon('gdocs')).toBe(FileText);
    expect(connectorIcon('gsheets')).toBe(FileSpreadsheet);
    expect(connectorIcon('gslides')).toBe(Presentation);
  });

  it('gives the digest connectors their own icons', () => {
    expect(connectorIcon('github_notifications')).toBe(Bell);
    expect(connectorIcon('hackernews')).toBe(Newspaper);
    expect(connectorIcon('news_rss')).toBe(Rss);
    expect(connectorIcon('oura')).toBe(Moon);
    expect(connectorIcon('spotify')).toBe(Music);
    expect(connectorIcon('strava')).toBe(Bike);
    expect(connectorIcon('weather')).toBe(CloudSun);
  });

  it('gives every catalog entry an icon of its own', () => {
    const fallbacks = SOURCE_CATALOG
      .filter((meta) => connectorIcon(meta.connector_id) === Link2)
      .map((meta) => meta.connector_id);
    expect(fallbacks).toEqual([]);
  });

  it('falls back to a link icon for an unknown connector', () => {
    expect(connectorIcon('unknown_connector')).toBe(Link2);
  });
});
