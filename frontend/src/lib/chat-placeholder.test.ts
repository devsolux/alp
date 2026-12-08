import { describe, expect, it } from 'vitest';
import { chatPlaceholder, type ChatPlaceholderState } from '@/lib/chat-placeholder';
import { translator } from '@/lib/locale';

const ready: ChatPlaceholderState = {
  modelLoading: false,
  hasModel: true,
  deepResearch: false,
  canCreateTeams: false,
  modelShortcut: '⌘K',
};
const en = translator('en');

describe('chat placeholder', () => {
  it('suggests creating a team only when chat can do it', () => {
    expect(chatPlaceholder(ready, en)).toBe('Message ALP');
    expect(chatPlaceholder({ ...ready, canCreateTeams: true }, en)).toBe(
      'Message ALP, or try “Create a team to plan our next campaign”',
    );
  });

  it('puts loading, the missing model and deep research before the example', () => {
    const teams = { ...ready, canCreateTeams: true };
    expect(chatPlaceholder({ ...teams, modelLoading: true }, en)).toBe('Loading model…');
    expect(chatPlaceholder({ ...teams, hasModel: false }, en)).toBe('Choose a model to start (⌘K)');
    expect(chatPlaceholder({ ...teams, deepResearch: true }, en)).toBe(
      'Ask a question to research across your data',
    );
  });

  it('translates the team example', () => {
    const de = chatPlaceholder({ ...ready, canCreateTeams: true }, translator('de'));
    expect(de).toBe('Nachricht an ALP, oder probier: „Erstelle ein Team, das unsere nächste Kampagne plant“');
  });
});
