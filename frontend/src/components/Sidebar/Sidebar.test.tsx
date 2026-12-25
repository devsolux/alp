import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => {
  const state = {
    settings: { language: 'en' as string },
    sidebarOpen: true,
    toggleSidebar: () => {},
    setSidebarOpen: () => {},
    workspaceNavOpen: true,
    toggleWorkspaceNav: () => {},
    conversations: [] as { id: string; title: string; updatedAt: number; messages: unknown[] }[],
    activeId: null as string | null,
    streamState: { isStreaming: false, conversationId: null },
    selectConversation: () => {},
    deleteConversation: () => {},
    restoreConversation: () => {},
  };
  return { state };
});

vi.mock('@/lib/store', () => ({
  useAppStore: Object.assign(
    (selector: (state: typeof store.state) => unknown) => selector(store.state),
    { getState: () => store.state },
  ),
}));

import { LanguageProvider } from '@/lib/i18n';
import type { Locale } from '@/lib/locale';
import { DetailTabList } from '@/pages/AgentsPage';
import { Sidebar } from './Sidebar';

afterEach(() => {
  store.state.settings.language = 'en';
  store.state.workspaceNavOpen = true;
  store.state.conversations = [];
  store.state.activeId = null;
});

function renderSidebar(locale: Locale = 'en', path = '/mcp-servers'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(
    <LanguageProvider>
      <MemoryRouter initialEntries={[path]}>
        <Sidebar />
      </MemoryRouter>
    </LanguageProvider>,
  );
}

/** [href, label] of each link among the workspace sections, in order. */
function sections(html: string): [string, string][] {
  const nav = html.match(/<nav aria-label="[^"]*"[^>]*>(.*?)<\/nav>/)?.[1] ?? '';
  return [...nav.matchAll(/<a[^>]*href="([^"]+)"[^>]*>.*?<span class="flex-1 truncate">([^<]*)<\/span>/g)].map(
    ([, href, label]) => [href, label],
  );
}

/** How many rows of the sidebar are marked as current. */
const currentRows = (html: string) => html.match(/aria-current="page"/g)?.length ?? 0;

describe('sidebar', () => {
  it('lists the sections, with MCP Servers, Connectors and Skills together', () => {
    expect(sections(renderSidebar())).toEqual([
      ['/agents', 'Agents'],
      ['/teams', 'Teams'],
      ['/mcp-servers', 'MCP Servers'],
      ['/connectors', 'Connectors'],
      ['/skills', 'Skills'],
      ['/dashboard', 'Dashboard'],
      ['/logs', 'Logs'],
    ]);
  });

  it('keeps only the current section while the group is folded', () => {
    store.state.workspaceNavOpen = false;
    const html = renderSidebar();
    expect(sections(html)).toEqual([['/mcp-servers', 'MCP Servers']]);
    expect(html).toMatch(/<button[^>]*aria-expanded="false"[^>]*>Workspace/);
    expect(sections(renderSidebar('en', '/'))).toEqual([]);
  });

  it('translates the sections', () => {
    expect(sections(renderSidebar('de'))[2]).toEqual(['/mcp-servers', 'MCP-Server']);
    expect(sections(renderSidebar('tr'))[2]).toEqual(['/mcp-servers', 'MCP Sunucuları']);
    expect(sections(renderSidebar('ar'))[4]).toEqual(['/skills', 'المهارات']);
  });
});

describe('the current row', () => {
  const openChat = () => {
    store.state.conversations = [{ id: 'c1', title: 'Trip to Lisbon', updatedAt: Date.now(), messages: [{}] }];
    store.state.activeId = 'c1';
  };

  it('is the section on its page, not the chat that stays open behind it', () => {
    openChat();
    const html = renderSidebar();
    expect(currentRows(html)).toBe(1);
    expect(html).toMatch(/<a aria-current="page"[^>]*href="\/mcp-servers"/);
  });

  it('is the open chat on the chat page', () => {
    openChat();
    const html = renderSidebar('en', '/');
    expect(currentRows(html)).toBe(1);
    expect(html).toMatch(/<button[^>]*aria-current="page"[^>]*><bdi[^>]*>Trip to Lisbon/);
  });

  it('is New Chat before the first message', () => {
    const html = renderSidebar('en', '/');
    expect(currentRows(html)).toBe(1);
    expect(html).toMatch(/<button[^>]*aria-current="page"[^>]*>.*?New Chat/);
  });
});

describe('agent detail tabs', () => {
  it('translates the MCP Servers tab', () => {
    store.state.settings.language = 'fr';
    const html = renderToStaticMarkup(
      <LanguageProvider>
        <DetailTabList active="mcp" onChange={() => {}} />
      </LanguageProvider>,
    );
    expect(html).toMatch(/id="agent-detail-tab-mcp"[^>]*>(?:<svg.*?<\/svg>)?Serveurs MCP<\/button>/);
  });
});
