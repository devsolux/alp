import { describe, expect, it, vi } from 'vitest';

vi.mock('../../lib/store', () => ({ useAppStore: () => undefined }));

import { groupConversations } from './ConversationList';
import type { Conversation } from '../../types';

const NOW = new Date(2026, 11, 5, 15, 0, 0).getTime();
const DAY = 24 * 60 * 60 * 1000;

const conv = (id: string, updatedAt: number): Conversation => ({
  id,
  title: id,
  createdAt: updatedAt,
  updatedAt,
  model: 'm',
  messages: [],
});

describe('groupConversations', () => {
  it('sorts chats into date sections, skipping empty ones', () => {
    const groups = groupConversations(
      [
        conv('this-morning', NOW - 6 * 60 * 60 * 1000),
        conv('last-night', NOW - 16 * 60 * 60 * 1000),
        conv('last-week', NOW - 4 * DAY),
        conv('last-year', NOW - 400 * DAY),
      ],
      NOW,
    );
    expect(groups.map((g) => [g.label, g.items.map((c) => c.id)])).toEqual([
      ['Today', ['this-morning']],
      ['Yesterday', ['last-night']],
      ['Previous 7 Days', ['last-week']],
      ['Older', ['last-year']],
    ]);
  });

  it('keeps the incoming order inside a section', () => {
    const groups = groupConversations([conv('b', NOW - 1000), conv('a', NOW - 2000)], NOW);
    expect(groups[0].items.map((c) => c.id)).toEqual(['b', 'a']);
  });
});
