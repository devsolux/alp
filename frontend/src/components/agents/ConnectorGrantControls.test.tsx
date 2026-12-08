import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import { ConnectorGrantControls, connectorChoosableTools, connectorGrantState } from './ConnectorGrantControls';

const noop = () => {};
const tools = [
  { name: 'gmail_search', description: 'Search mail', writes: false },
  { name: 'gmail_send', description: 'Send mail', writes: true },
];
const saved = { active: true, tools: null, search: true };

afterEach(() => {
  store.state.settings.language = 'en';
});

function render(props: Partial<ComponentProps<typeof ConnectorGrantControls>> = {}): string {
  return renderToStaticMarkup(
    <LanguageProvider>
      <ConnectorGrantControls
        name="Gmail"
        connected
        syncs
        saved={null}
        change={undefined}
        tools={tools}
        canChange
        onChange={noop}
        onUndo={noop}
        onGrant={noop}
        {...props}
      />
    </LanguageProvider>,
  );
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');
const buttonNamed = (html: string, name: string) =>
  html.match(new RegExp(`<button(?=[^>]*aria-label="${name}")[^>]*>`))?.[0] ?? '';

describe('ConnectorGrantControls', () => {
  it('offers Grant for a connected connector the agent isn’t granted', () => {
    const html = render();
    expect(textOf(html)).toContain('Not granted');
    const grant = buttonNamed(html, 'Grant Gmail');
    expect(grant).not.toBe('');
    expect(grant).toContain('aria-disabled="false"');
    expect(html).not.toContain('role="switch"');
  });

  it('keeps Grant focusable but disabled until the connector is connected, and says why', () => {
    const html = render({ connected: false });
    const grant = buttonNamed(html, 'Grant Gmail');
    expect(grant).toContain('aria-disabled="true"');
    const hintId = grant.match(/aria-describedby="([^"]+)"/)?.[1];
    expect(html).toContain(`<p id="${hintId}" class="text-xs text-fg-2">Connect it first, then grant it.</p>`);
  });

  it('shows a granted connector’s switch, search flag and tool choice', () => {
    const html = render({ saved });
    expect(textOf(html)).toContain('Granted to this agent');
    expect(html).toMatch(/<label for="([^"]+)"[^>]*>On for this agent<\/label><button id="\1"[^>]*role="switch" aria-checked="true"/);
    expect(buttonNamed(html, 'Revoke Gmail')).not.toBe('');
    const searchId = html.match(/<label for="([^"]+)"[^>]*>Search its synced data<\/label>/)?.[1];
    expect(html.match(new RegExp(`<input id="${searchId}"[^>]*>`))?.[0]).toMatch(/type="checkbox".*checked=""/);
    expect(html).toContain('role="radiogroup"');
    expect(textOf(html)).toContain('Tools of Gmail for this agent');
    expect(textOf(html)).toContain('The agent gets 2 tools.');
  });

  it('leaves out the search flag for a connector that doesn’t sync', () => {
    expect(textOf(render({ saved, syncs: false }))).not.toContain('Search its synced data');
  });

  it('lists the tools with the ones that change data marked', () => {
    const html = render({ saved: { ...saved, tools: ['gmail_search'] } });
    expect(html).toContain('aria-label="Tools of Gmail for this agent"');
    expect(textOf(html)).toContain('Changes data. Send mail');
  });

  it('shows a pending revoke with Undo, and warns about a granted connector that is disconnected', () => {
    const revoking = render({ saved, change: { id: 'gmail', remove: true } });
    expect(textOf(revoking)).toContain('Will be revoked');
    expect(buttonNamed(revoking, 'Undo the change to Gmail')).not.toBe('');
    expect(textOf(revoking)).toContain('The agent loses this connector when you apply the change.');

    expect(textOf(render({ saved, connected: false }))).toContain('Granted, but not connected');
  });

  it('announces tools that are loading', () => {
    expect(render({ saved, tools: 'loading' })).toContain('role="status"');
  });
});

describe('connector grant helpers', () => {
  it('reads a stored grant and words the tools', () => {
    expect(connectorGrantState(undefined)).toBeNull();
    expect(connectorGrantState({
      connector_id: 'gmail', active: false, tool_selection: ['a'], search: false, created_at: 1, updated_at: 1,
    })).toEqual({ active: false, tools: ['a'], search: false });
    expect(connectorChoosableTools(tools, 'Changes data.')).toEqual([
      { name: 'gmail_search', description: 'Search mail' },
      { name: 'gmail_send', description: 'Changes data. Send mail' },
    ]);
  });
});
