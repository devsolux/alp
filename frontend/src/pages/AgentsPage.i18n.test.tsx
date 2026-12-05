import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import {
  AgentCard,
  ToolsPicker,
  formatCost,
  formatSeconds,
  formatSyncedCount,
  formatUsd,
  hourIntervalMessage,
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

// Regression: costs were built as `$${cost.toFixed(4)}` in every language.
describe('formatCost and formatUsd', () => {
  it('formats dollars with the reader’s separators and symbol position', () => {
    expect(formatCost(0.1234, 'en')).toBe('$0.1234');
    expect(formatCost(0.1234, 'de')).toMatch(/^0,1234\s\$$/);
    expect(formatCost(1234.5, 'fr')).toMatch(/^1\s234,50\s\$US$/);
  });

  it('keeps at least cents and at most four decimals', () => {
    expect(formatCost(5, 'en')).toBe('$5.00');
    expect(formatCost(0.000049, 'en')).toBe('$0.00');
  });

  it('shows a dash when there is no cost', () => {
    expect(formatCost(undefined, 'en')).toBe('—');
    expect(formatCost(null, 'de')).toBe('—');
  });

  it('formats a whole-dollar budget without decimals', () => {
    expect(formatUsd(10, 'en', 0)).toBe('$10');
    expect(formatUsd(1500, 'de', 0)).toMatch(/^1\.500\s\$$/);
  });
});

// Regression: durations were `${seconds.toFixed(1)}s` in every language.
describe('formatSeconds', () => {
  it('uses the locale’s decimal separator and unit', () => {
    expect(formatSeconds(1.5, 'en')).toBe('1.5s');
    // ICU spells the unit per language ("1,5 Sek."); only the number format is pinned here.
    expect(formatSeconds(1.5, 'de')).toMatch(/^1,5\s\S/);
    expect(formatSeconds(2, 'en')).toBe('2.0s');
  });
});

// Regression: counts were `${n.toLocaleString()} ${unit}` with an English plural unit.
describe('formatSyncedCount', () => {
  it('picks the singular or plural form for the source’s unit', () => {
    expect(formatSyncedCount(1, 'emails', en)).toBe('1 email');
    expect(formatSyncedCount(1234, 'emails', en)).toBe('1,234 emails');
    expect(formatSyncedCount(1, 'meeting notes', en)).toBe('1 meeting note');
    expect(formatSyncedCount(3, 'contacts', en)).toBe('3 contacts');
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

// Regression: the field sat between two separately translated words, "Every" and "hours".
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

describe('AgentCard budget', () => {
  it('shows the spend and the budget as formatted dollars', () => {
    const agent: ManagedAgent = {
      id: 'a1',
      name: 'Scout',
      agent_type: 'monitor',
      config: { max_cost: 10 },
      status: 'idle',
      summary_memory: '',
      created_at: 0,
      updated_at: 0,
      total_cost: 9.5,
    };
    const html = renderToStaticMarkup(
      <AgentCard
        agent={agent}
        onClick={noop}
        onPause={noop}
        onResume={noop}
        onRun={noop}
        onRecover={noop}
        onDelete={noop}
        onChat={noop}
        onEdit={noop}
      />,
    );

    expect(html).toContain('$9.50 / $10');
  });
});
