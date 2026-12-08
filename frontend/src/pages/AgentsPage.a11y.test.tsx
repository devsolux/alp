import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import {
  AgentCard,
  ConnectorIcon,
  ConnectorToolsSwitch,
  DETAIL_TABS,
  DetailTabList,
  ToolsPicker,
  detailTabForKey,
  nextTabIndex,
} from './AgentsPage';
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
    expect(html.match(/role="tab"/g)).toHaveLength(9);
    expect(html.match(/aria-selected="true"/g)).toHaveLength(1);
    expect(html).toMatch(/id="agent-detail-tab-logs"[^>]*aria-selected="true"[^>]*tabindex="0"/);
    expect(html.match(/tabindex="-1"/g)).toHaveLength(8);
    expect(html.match(/aria-controls="agent-detail-panel"/g)).toHaveLength(9);
  });

  it('puts MCP Server directly before Connectors', () => {
    const html = renderToStaticMarkup(<DetailTabList active="mcp" onChange={noop} />);
    const labels = [...html.matchAll(/<button[^>]*role="tab"[^>]*>(?:<svg.*?<\/svg>)?([^<]*)<\/button>/g)].map(([, label]) => label);

    expect(labels).toEqual([
      'Interact', 'Overview', 'MCP Server', 'Connectors', 'Messaging Channels', 'Tasks', 'Memory', 'Learning', 'Logs',
    ]);
    expect(html).toMatch(/id="agent-detail-tab-mcp"[^>]*aria-selected="true"[^>]*tabindex="0"/);
    expect(DETAIL_TABS.map((tab) => tab.id).indexOf('mcp')).toBe(DETAIL_TABS.map((tab) => tab.id).indexOf('connectors') - 1);
  });
});

describe('detailTabForKey', () => {
  it('reaches the MCP Server tab with the arrow keys', () => {
    expect(detailTabForKey('ArrowRight', 'overview', 'ltr')).toBe('mcp');
    expect(detailTabForKey('ArrowRight', 'mcp', 'ltr')).toBe('connectors');
    expect(detailTabForKey('ArrowLeft', 'connectors', 'ltr')).toBe('mcp');
    expect(detailTabForKey('ArrowLeft', 'mcp', 'ltr')).toBe('overview');
  });

  it('follows the reading direction in right-to-left languages', () => {
    expect(detailTabForKey('ArrowLeft', 'overview', 'rtl')).toBe('mcp');
    expect(detailTabForKey('ArrowRight', 'mcp', 'rtl')).toBe('overview');
  });

  it('jumps to the ends and ignores other keys', () => {
    expect(detailTabForKey('Home', 'mcp', 'ltr')).toBe('interact');
    expect(detailTabForKey('End', 'mcp', 'ltr')).toBe('logs');
    expect(detailTabForKey('ArrowRight', 'logs', 'ltr')).toBe('interact');
    expect(detailTabForKey('Enter', 'mcp', 'ltr')).toBeNull();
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

describe('ConnectorIcon', () => {
  it('draws the connector icon, hidden from assistive tech, not an emoji', () => {
    // Regression: the agent's connector tab kept its own emoji map, which
    // missed Apple Calendar, Apple Contacts and IMAP and drifted from the
    // icons on the Connectors page.
    for (const id of ['apple_calendar', 'imap', 'slack', 'gsheets', 'unknown_connector']) {
      const html = renderToStaticMarkup(<ConnectorIcon id={id} />);
      expect(html).toMatch(/^<span aria-hidden="true"[^>]*><svg /);
      expect(html).not.toMatch(/\p{Extended_Pictographic}|#<\/span>/u);
    }
  });
});

describe('ConnectorToolsSwitch', () => {
  function switchOf(html: string): string {
    return html.match(/<button[^>]*role="switch"[^>]*>/)![0];
  }

  it('labels the switch and describes what it does', () => {
    const html = renderToStaticMarkup(<ConnectorToolsSwitch checked saving={false} onChange={noop} />);
    const control = switchOf(html);
    const id = control.match(/\sid="([^"]+)"/)![1];
    const hint = control.match(/aria-describedby="([^"]+)"/)![1];

    expect(control).toContain('aria-checked="true"');
    expect(control).not.toMatch(/\sdisabled=""/);
    expect(html).toContain(`<label for="${id}"`);
    expect(html).toMatch(new RegExp(`<label[^>]*>Let this agent use connector tools</label>`));
    expect(html).toContain(
      `id="${hint}" class="mt-0.5 text-xs text-fg-2">The agent can search what your connectors indexed and use the tools of every connected connector.`,
    );
  });

  it('says what the agent loses when the switch is off', () => {
    const html = renderToStaticMarkup(<ConnectorToolsSwitch checked={false} saving={false} onChange={noop} />);
    expect(switchOf(html)).toContain('aria-checked="false"');
    expect(html).toContain(
      'The agent can’t search your connectors or use their tools. The connectors stay connected for other agents.',
    );
  });

  it('holds the switch while the setting saves', () => {
    const html = renderToStaticMarkup(<ConnectorToolsSwitch checked saving onChange={noop} />);
    expect(switchOf(html)).toMatch(/\sdisabled=""/);
  });
});
