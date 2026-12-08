import { renderToStaticMarkup } from 'react-dom/server';
import { prerender } from 'react-dom/static';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// Stand-ins for the lazy pages: these tests cover how App loads a page, not
// what the page shows (each page has its own tests).
vi.mock('./pages/DashboardPage', () => ({ DashboardPage: () => <h1>DashboardPage</h1> }));
vi.mock('./pages/SettingsPage', () => ({ SettingsPage: () => <h1>SettingsPage</h1> }));
vi.mock('./pages/GetStartedPage', () => ({ GetStartedPage: () => <h1>GetStartedPage</h1> }));
vi.mock('./pages/McpServersPage', () => ({ McpServersPage: () => <h1>McpServersPage</h1> }));
vi.mock('./pages/ConnectorsPage', () => ({ ConnectorsPage: () => <h1>ConnectorsPage</h1> }));
vi.mock('./pages/SkillsPage', () => ({ SkillsPage: () => <h1>SkillsPage</h1> }));
vi.mock('./pages/AgentsPage', () => ({ AgentsPage: () => <h1>AgentsPage</h1> }));
vi.mock('./pages/TeamsPage', () => ({ TeamsPage: () => <h1>TeamsPage</h1> }));
vi.mock('./pages/LogsPage', () => ({ LogsPage: () => <h1>LogsPage</h1> }));

// A fresh module graph per test resets React.lazy, so each test starts with
// no page loaded, as a fresh app start does.
beforeEach(() => {
  vi.resetModules();
});

async function appAt(path: string) {
  const [{ default: App }, { LanguageProvider }] = await Promise.all([
    import('./App'),
    import('@/lib/i18n'),
  ]);
  return (
    <LanguageProvider>
      <MemoryRouter initialEntries={[path]}>
        <App />
      </MemoryRouter>
    </LanguageProvider>
  );
}

/** The page area: the `<main>` element the shell renders the route into. */
function mainOf(html: string): string {
  return html.match(/<main id="main"[^>]*>(.*)<\/main>/s)?.[1] ?? '';
}

/** Render after the route's lazy page has loaded, as the browser shows it once the chunk arrives. */
async function renderLoaded(path: string): Promise<string> {
  const { prelude } = await prerender(await appAt(path));
  return new Response(prelude).text();
}

const LAZY_ROUTES = [
  ['/dashboard', 'DashboardPage'],
  ['/settings', 'SettingsPage'],
  ['/get-started', 'GetStartedPage'],
  ['/mcp-servers', 'McpServersPage'],
  ['/connectors', 'ConnectorsPage'],
  ['/skills', 'SkillsPage'],
  ['/agents', 'AgentsPage'],
  ['/teams', 'TeamsPage'],
  ['/logs', 'LogsPage'],
] as const;

describe('App routes', () => {
  it('renders Chat, the start page, with the first screen', async () => {
    const html = renderToStaticMarkup(await appAt('/'));

    expect(html).toContain('<nav');
    expect(mainOf(html)).not.toBe('');
    expect(mainOf(html)).not.toContain('Loading…');
  });

  it('shows a status spinner in the page area while a page loads, and keeps the shell', async () => {
    const html = renderToStaticMarkup(await appAt('/settings'));
    const main = mainOf(html);

    expect(html).toContain('<nav');
    expect(main).toMatch(/^<div role="status"[^>]*><svg[^>]*aria-hidden="true"[^>]*>.*<\/svg>Loading…<\/div>$/s);
    expect(main).toContain('animate-spin');
    expect(main).toContain('motion-reduce:animate-none');
    expect(main).not.toContain('SettingsPage');
  });

  it.each(LAZY_ROUTES)('loads the page at %s', async (path, page) => {
    const main = mainOf(await renderLoaded(path));

    expect(main).toContain(`<h1>${page}</h1>`);
    expect(main).not.toContain('Loading…');
  });
});
