import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => {
  const state = {
    settings: { language: 'en' as string },
    sidebarOpen: true,
    toggleSidebar: () => {},
    setSidebarOpen: () => {},
    selectedModel: '',
    models: [],
    serverInfo: null,
    setCommandPaletteOpen: () => {},
    modelLoading: false,
    deepResearch: false,
    conversations: [],
    activeId: null,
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
import { PRIMARY_NAV, Sidebar } from './Sidebar';

afterEach(() => {
  store.state.settings.language = 'en';
});

function renderSidebar(locale: Locale = 'en'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(
    <LanguageProvider>
      <MemoryRouter initialEntries={['/mcp-servers']}>
        <Sidebar />
      </MemoryRouter>
    </LanguageProvider>,
  );
}

/** [href, label] of each link in the main navigation, in order. */
function mainNav(html: string): [string, string][] {
  const nav = html.match(/<nav aria-label="[^"]*"[^>]*>(.*?)<\/nav>/)?.[1] ?? '';
  return [...nav.matchAll(/<a[^>]*href="([^"]+)"[^>]*>.*?<span class="flex-1 truncate">([^<]*)<\/span>/g)].map(
    ([, href, label]) => [href, label],
  );
}

describe('sidebar', () => {
  it('lists MCP Server, Connectors and Skills together', () => {
    const links = mainNav(renderSidebar());

    expect(links).toEqual([
      ['/', 'Chat'],
      ['/agents', 'Agents'],
      ['/teams', 'Teams'],
      ['/mcp-servers', 'MCP Server'],
      ['/connectors', 'Connectors'],
      ['/skills', 'Skills'],
      ['/dashboard', 'Dashboard'],
      ['/logs', 'Logs'],
    ]);
    const paths = PRIMARY_NAV.map((item) => item.path);
    expect(paths.indexOf('/mcp-servers')).toBe(paths.indexOf('/connectors') - 1);
  });

  it('marks the MCP Server page as current', () => {
    expect(renderSidebar()).toMatch(/<a aria-current="page"[^>]*href="\/mcp-servers"/);
  });

  it('translates the Skills item', () => {
    expect(mainNav(renderSidebar('de'))[5]).toEqual(['/skills', 'Fähigkeiten']);
    expect(mainNav(renderSidebar('ar'))[5]).toEqual(['/skills', 'المهارات']);
  });

  it('translates the MCP Server item', () => {
    expect(mainNav(renderSidebar('de'))[3]).toEqual(['/mcp-servers', 'MCP-Server']);
    expect(mainNav(renderSidebar('tr'))[3]).toEqual(['/mcp-servers', 'MCP Sunucusu']);
    expect(mainNav(renderSidebar('ar'))[3]).toEqual(['/mcp-servers', 'خادم MCP']);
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
