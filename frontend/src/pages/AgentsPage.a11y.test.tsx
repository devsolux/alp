import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { AgentCard, DetailTabList, ToolsPicker, nextTabIndex } from './AgentsPage';
import type { ManagedAgent, ToolInfo } from '@/lib/api';

const noop = () => {};

function makeAgent(overrides: Partial<ManagedAgent> = {}): ManagedAgent {
  return {
    id: 'a1',
    name: 'Scout',
    agent_type: 'monitor',
    config: {},
    status: 'idle',
    summary_memory: '',
    created_at: 0,
    updated_at: 0,
    ...overrides,
  };
}

function renderCard(agent: ManagedAgent): string {
  return renderToStaticMarkup(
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
}

/** True when a <button> opens before the previous one closed. */
function hasNestedButtons(html: string): boolean {
  let depth = 0;
  for (const [tag] of html.matchAll(/<\/?button\b/g)) {
    depth += tag === '<button' ? 1 : -1;
    if (depth > 1) return true;
  }
  return false;
}

describe('nextTabIndex', () => {
  it('wraps the arrow keys around the ends', () => {
    expect(nextTabIndex('ArrowRight', 7, 8)).toBe(0);
    expect(nextTabIndex('ArrowLeft', 0, 8)).toBe(7);
    expect(nextTabIndex('ArrowRight', 2, 8)).toBe(3);
  });

  it('jumps to the ends with Home and End', () => {
    expect(nextTabIndex('Home', 5, 8)).toBe(0);
    expect(nextTabIndex('End', 1, 8)).toBe(7);
  });

  it('ignores other keys and empty lists', () => {
    expect(nextTabIndex('Enter', 1, 8)).toBeNull();
    expect(nextTabIndex('ArrowDown', 1, 8)).toBeNull();
    expect(nextTabIndex('ArrowRight', 0, 0)).toBeNull();
  });
});

describe('DetailTabList', () => {
  it('is a tablist with one selected tab in the Tab order', () => {
    const html = renderToStaticMarkup(<DetailTabList active="logs" onChange={noop} />);

    expect(html).toContain('role="tablist"');
    expect(html).toContain('aria-label="Agent sections"');
    expect(html.match(/role="tab"/g)).toHaveLength(8);
    expect(html.match(/aria-selected="true"/g)).toHaveLength(1);
    expect(html).toMatch(/id="agent-detail-tab-logs"[^>]*aria-selected="true"[^>]*tabindex="0"/);
    expect(html.match(/tabindex="-1"/g)).toHaveLength(7);
    expect(html.match(/aria-controls="agent-detail-panel"/g)).toHaveLength(8);
  });
});

describe('AgentCard', () => {
  it('names every icon-only action after the agent', () => {
    const html = renderCard(makeAgent());

    expect(html).toContain('aria-label="Chat with Scout"');
    expect(html).toContain('aria-label="Edit Scout"');
    expect(html).toContain('aria-label="Pause Scout"');
    expect(html).toContain('aria-label="More actions for Scout"');
    expect(html).toContain('aria-haspopup="menu"');
  });

  it('opens the agent from a real button, not a clickable div', () => {
    const html = renderCard(makeAgent());

    expect(html).toMatch(/<button type="button"[^>]*>Scout<\/button>/);
    expect(hasNestedButtons(html)).toBe(false);
  });

  it('shows the status as text, not only as a coloured dot', () => {
    expect(renderCard(makeAgent({ status: 'needs_attention' }))).toContain('Needs attention');
    expect(renderCard(makeAgent({ status: 'idle' }))).toContain('Idle');
  });

  it('offers Resume for a paused agent and Recover for a failed one', () => {
    const paused = renderCard(makeAgent({ status: 'paused' }));
    expect(paused).toContain('aria-label="Resume Scout"');
    expect(paused).not.toContain('aria-label="Pause Scout"');

    expect(renderCard(makeAgent({ status: 'error' }))).toContain('Recover');
  });

  // Tints come from theme utilities: `'var(--color-success)' + '20'` is
  // invalid CSS, so badge and button tints built that way never render.
  it('uses theme utilities instead of concatenated CSS variables', () => {
    const html = renderCard(
      makeAgent({ config: { max_total_tokens: 10_000 }, total_tokens: 9_500, status: 'error' }),
    );

    expect(html).not.toContain('var(--color');
    expect(html).toContain('bg-danger');
    expect(html).toContain('width:95%');
  });
});

describe('ToolsPicker', () => {
  const tools: ToolInfo[] = [
    {
      name: 'file_read',
      description: 'Read a file from disk',
      category: 'filesystem',
      source: 'tool',
      requires_credentials: false,
      credential_keys: [],
      configured: true,
    },
    {
      name: 'slack',
      description: 'Post to Slack',
      category: 'communication',
      source: 'tool',
      requires_credentials: true,
      credential_keys: ['SLACK_TOKEN'],
      configured: false,
    },
    {
      name: 'imessage',
      description: 'A channel, not a callable tool',
      category: 'communication',
      source: 'channel',
      requires_credentials: false,
      credential_keys: [],
      configured: true,
    },
  ];

  const html = renderToStaticMarkup(
    <ToolsPicker tools={tools} selected={['file_read']} onChange={noop} />,
  );

  it('exposes each tool as a toggle button with its pressed state', () => {
    expect(html).toMatch(/<button type="button" aria-pressed="true"[^>]*>(?:(?!<\/button>).)*file_read/);
    expect(html).toMatch(/<button type="button" aria-pressed="false" aria-disabled="true"[^>]*>(?:(?!<\/button>).)*slack/);
  });

  it('tells keyboard and screen reader users why a tool is unavailable', () => {
    expect(html).toContain('<span class="sr-only">, Needs SLACK_TOKEN</span>');
  });

  it('groups the chips under the Tools label and hides channels', () => {
    expect(html).toMatch(/role="group" aria-labelledby="[^"]+"/);
    expect(html).toContain('1</span> of 2 selected');
    expect(html).not.toContain('imessage');
  });
});
