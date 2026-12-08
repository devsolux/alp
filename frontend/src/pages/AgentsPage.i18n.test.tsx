import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import {
  AgentCard,
  ToolsPicker,
  formatSeconds,
  formatSyncedCount,
  hourIntervalMessage,
  parseTokenBudget,
  tokenBudget,
} from './AgentsPage';
import type { ManagedAgent, ToolInfo } from '@/lib/api';
import { translator } from '@/lib/locale';

const en = translator('en');
const noop = () => {};

function tool(overrides: Partial<ToolInfo>): ToolInfo {
  return {
    name: 'file_read',
    description: '',
    category: 'filesystem',
    source: 'tool',
    requires_credentials: false,
    credential_keys: [],
    configured: true,
    ...overrides,
  };
}

describe('token budget', () => {
  it('reads a whole, positive config.max_total_tokens and nothing else', () => {
    expect(tokenBudget({ config: { max_total_tokens: 50_000 } })).toBe(50_000);
    expect(tokenBudget({ config: {} })).toBe(0);
    expect(tokenBudget({ config: { max_total_tokens: 0 } })).toBe(0);
    expect(tokenBudget({ config: { max_total_tokens: 2.5 } })).toBe(0);
    // Config comes from the server as JSON, so a string can arrive where a number belongs.
    expect(tokenBudget({ config: JSON.parse('{"max_total_tokens": "5000"}') })).toBe(0);
  });

  it('accepts an empty field or a whole number of tokens', () => {
    expect(parseTokenBudget('')).toBe(0);
    expect(parseTokenBudget('  ')).toBe(0);
    expect(parseTokenBudget('50000')).toBe(50_000);
    expect(parseTokenBudget(' 1200 ')).toBe(1200);
  });

  it('rejects anything that is not a whole number of tokens', () => {
    for (const text of ['-1', '2.5', '1e6', 'ten', '10k', `${Number.MAX_SAFE_INTEGER}0`]) {
      expect(parseTokenBudget(text)).toBeNull();
    }
  });
});

// Durations use the language's decimal separator and unit.
describe('formatSeconds', () => {
  it('uses the locale’s decimal separator and unit', () => {
    expect(formatSeconds(1.5, 'en')).toBe('1.5s');
    // ICU spells the unit per language ("1,5 Sek."); only the number format is pinned here.
    expect(formatSeconds(1.5, 'de')).toMatch(/^1,5\s\S/);
    expect(formatSeconds(2, 'en')).toBe('2.0s');
  });
});

// Counts use the language's plural form of the source's unit.
describe('formatSyncedCount', () => {
  it('picks the singular or plural form for the source’s unit', () => {
    expect(formatSyncedCount(1, 'emails', en)).toBe('1 email');
    expect(formatSyncedCount(1234, 'emails', en)).toBe('1,234 emails');
    expect(formatSyncedCount(1, 'meeting notes', en)).toBe('1 meeting note');
    expect(formatSyncedCount(3, 'contacts', en)).toBe('3 contacts');
  });

  // Google Tasks counts tasks, not generic items.
  it('counts the tasks of a task source', () => {
    expect(formatSyncedCount(1, 'tasks', en)).toBe('1 task');
    expect(formatSyncedCount(5, 'tasks', en)).toBe('5 tasks');
    expect(formatSyncedCount(5, 'tasks', translator('de'))).toBe('5 Aufgaben');
  });

  it('counts items when the source has no unit of its own', () => {
    expect(formatSyncedCount(2, undefined, en)).toBe('2 items');
    expect(formatSyncedCount(1, 'widgets', en)).toBe('1 item');
  });

  it('formats the count for the locale', () => {
    // No translation row is needed to see the German grouping separator.
    expect(formatSyncedCount(1234, 'files', translator('de'))).toMatch(/^1\.234 /);
  });
});

// The interval is one translated message, not "Every" and "hours" translated apart.
describe('hourIntervalMessage', () => {
  it('follows the plural rules of the active language', () => {
    expect(hourIntervalMessage(1, 'en')).toBe('Every {input} hour');
    expect(hourIntervalMessage(2, 'en')).toBe('Every {input} hours');
    expect(hourIntervalMessage(21, 'ru')).toBe('Every {input} hour');
    expect(hourIntervalMessage(22, 'ru')).toBe('Every {input} hours');
    expect(hourIntervalMessage(0, 'fr')).toBe('Every {input} hour');
  });
});

describe('ToolsPicker text', () => {
  it('lists every missing credential as one sentence', () => {
    const html = renderToStaticMarkup(
      <ToolsPicker
        tools={[tool({ name: 'gmail', category: 'communication', configured: false, credential_keys: ['CLIENT_ID', 'CLIENT_SECRET'] })]}
        selected={[]}
        onChange={noop}
      />,
    );

    expect(html).toContain('<span class="sr-only">, Needs CLIENT_ID and CLIENT_SECRET</span>');
  });

  it('says credentials are needed when the tool names none', () => {
    const html = renderToStaticMarkup(
      <ToolsPicker tools={[tool({ name: 'x', configured: false })]} selected={[]} onChange={noop} />,
    );

    expect(html).toContain('<span class="sr-only">, Needs credentials</span>');
  });

  it('heads each group with a translatable category name', () => {
    const html = renderToStaticMarkup(
      <ToolsPicker
        tools={[
          tool({ name: 'file_read', category: 'filesystem' }),
          tool({ name: 'web_search', category: 'search' }),
          tool({ name: 'mystery', category: 'unlisted' }),
        ]}
        selected={[]}
        onChange={noop}
      />,
    );

    expect(html).toContain('<span>Files</span>');
    expect(html).toContain('<span>Web search</span>');
    expect(html).toContain('<span>Other</span>');
  });
});

describe('AgentCard token budget', () => {
  function renderAgent(overrides: Partial<ManagedAgent>): string {
    const agent: ManagedAgent = {
      id: 'a1',
      name: 'Scout',
      agent_type: 'monitor',
      config: {},
      status: 'idle',
      summary_memory: '',
      created_at: 0,
      updated_at: 0,
      revision: 1,
      ...overrides,
    };
    return renderToStaticMarkup(
      <AgentCard
        agent={agent}
        onClick={noop}
        onPause={noop}
        onResume={noop}
        onRun={noop}
        onRecover={noop}
        onArchive={noop}
        onChat={noop}
        onEdit={noop}
      />,
    );
  }

  it('shows the tokens used against the token budget', () => {
    const html = renderAgent({ config: { max_total_tokens: 50_000 }, total_tokens: 12_345 });

    expect(html).toContain('Token budget');
    expect(html).toContain('12.3K of 50K');
    expect(html).toContain('12.3K tokens');
    expect(html).not.toMatch(/[$€]/);
  });

  it('shows the tokens used and no budget bar without a token budget', () => {
    const html = renderAgent({ total_tokens: 950 });

    expect(html).toContain('950 tokens');
    expect(html).not.toContain('Token budget');
  });
});
