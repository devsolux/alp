import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: Object.assign(
    (selector: (state: typeof store.state) => unknown) => selector(store.state),
    { getState: () => store.state },
  ),
}));

const api = vi.hoisted(() => ({
  fetchSkills: vi.fn(),
  fetchSkill: vi.fn(),
  fetchSkillSources: vi.fn(),
  fetchOperatorSessionStatus: vi.fn(),
  refreshSkillCatalog: vi.fn(),
  searchSkillCatalog: vi.fn(),
}));
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  ...api,
}));

/** Server rendering never runs effects; the page test collects them to run by hand. */
const hooks = vi.hoisted(() => ({ effects: [] as Array<() => unknown> }));
vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useEffect: (effect: () => unknown) => {
      hooks.effects.push(effect);
    },
  };
});

import { LanguageProvider } from '@/lib/i18n';
import type { Locale } from '@/lib/locale';
import type { SkillCatalogSearch, SkillList } from '@/lib/api';
import { skillPackage } from '@/components/agents/skill-fixtures';
import { EMPTY_CATALOG, SkillsPage, SkillsPageView } from './SkillsPage';

const noop = () => {};

beforeEach(() => {
  hooks.effects = [];
  for (const mock of Object.values(api)) mock.mockReset();
});

afterEach(() => {
  store.state.settings.language = 'en';
});

const notes = skillPackage();
const builtin = skillPackage({
  id: 'builtin:summarize',
  kind: 'builtin',
  name: 'summarize',
  description: 'Summarize long text',
  editable: false,
  removable: false,
});

const list = (extra: Partial<SkillList> = {}): SkillList => ({
  skills: [notes, builtin],
  active: [],
  skipped: [],
  active_setting: 'all',
  enabled: true,
  ...extra,
});

const search = (extra: Partial<SkillCatalogSearch> = {}): SkillCatalogSearch => ({
  query: 'arxiv',
  entries: [
    { source: 'hermes', name: 'arxiv', category: 'research', description: 'Search papers', commit: 'abc', package_id: 'imported:hermes/arxiv', installable: true, installed: false },
    { source: 'hermes', name: 'pdf', category: '', description: '', commit: 'abc', package_id: 'imported:hermes/pdf', installable: true, installed: true },
  ],
  sources: [],
  needs_refresh: false,
  truncated: false,
  ...extra,
});

const sources = [{ id: 'hermes', kind: 'git', url: 'https://example.com/skills.git', filter: {} }];

type ViewProps = ComponentProps<typeof SkillsPageView>;

function renderView(props: Partial<ViewProps> = {}, locale: Locale = 'en'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(
    <MemoryRouter>
      <LanguageProvider>
        <SkillsPageView
          load="ready"
          list={list()}
          agentsBySkill={{}}
          operator="signed-in"
          filter=""
          removeFailure={null}
          catalog={{ ...EMPTY_CATALOG, sources }}
          onRetry={noop}
          onFilterChange={noop}
          onCreate={noop}
          onView={noop}
          onEdit={noop}
          onRemove={noop}
          onOpenAgent={noop}
          catalogHandlers={{ onQueryChange: noop, onSourceChange: noop, onSearch: noop, onRefresh: noop, onInstall: noop }}
          {...props}
        />
      </LanguageProvider>
    </MemoryRouter>,
  );
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');
const buttonNamed = (html: string, name: string) =>
  html.match(new RegExp(`<button(?=[^>]*aria-label="${name}")[^>]*>`))?.[0] ?? '';
const buttonWithText = (html: string, text: string) =>
  [...html.matchAll(/<button([^>]*)>(.*?)<\/button>/g)].find(([, , label]) => textOf(label) === text)?.[1] ?? '';

describe('operator session', () => {
  it('says why changes are off and links to the sign-in in Settings', () => {
    const html = renderView({ operator: 'signed-out' });
    expect(textOf(html)).toContain('Sign in as the operator to change skills');
    expect(html).toMatch(/<a [^>]*href="\/settings#settings-operator"[^>]*>Sign In in Settings<\/a>/);
    expect(buttonWithText(html, 'New Skill')).toContain('aria-disabled="true"');
    expect(buttonWithText(html, 'Refresh Catalogs')).toContain('aria-disabled="true"');
    expect(buttonNamed(html, 'Edit notes')).toContain('aria-disabled="true"');
    expect(buttonNamed(html, 'Remove notes…')).toContain('aria-disabled="true"');
    // Reading stays open.
    const view = buttonNamed(html, 'View notes');
    expect(view).not.toBe('');
    expect(view).not.toMatch(/ (aria-)?disabled="(true|)"/);
  });

  it('says when the server has no operator sessions', () => {
    const html = renderView({ operator: 'unavailable' });
    expect(textOf(html)).toContain('Skills can’t be changed from here');
    expect(html).not.toContain('href="/settings#settings-operator"');
  });

  it('shows no notice and enables changes once signed in', () => {
    const html = renderView();
    expect(textOf(html)).not.toContain('Sign in as the operator');
    expect(buttonWithText(html, 'New Skill')).toContain('aria-disabled="false"');
    expect(buttonNamed(html, 'Edit notes')).toContain('aria-disabled="false"');
  });
});

describe('installed skills', () => {
  it('offers Edit and Remove only for skills written here', () => {
    const html = renderView();
    expect(buttonNamed(html, 'View summarize')).not.toBe('');
    expect(buttonNamed(html, 'Edit summarize')).toBe('');
    expect(buttonNamed(html, 'Remove summarize…')).toBe('');
    expect(textOf(html)).toContain('Built-in');
  });

  it('shows who uses each skill as links to the agent', () => {
    const html = renderView({ agentsBySkill: { [notes.id]: [{ id: 'a1', name: 'Scout' }], [builtin.id]: [] } });
    expect(textOf(html)).toContain('Used by');
    expect(buttonNamed(html, 'Open Scout’s skills')).not.toBe('');
    expect(textOf(html)).toContain('No agent uses it.');
  });

  it('says while it checks who uses a skill', () => {
    expect(textOf(renderView())).toContain('Checking which agents use it…');
  });

  it('lists the problems that keep a skill from running', () => {
    const html = renderView({ list: list({ skills: [skillPackage({ eligible: false, problems: ['SKILL.md has no description'] })] }) });
    expect(textOf(html)).toContain('Can’t run');
    expect(html).toContain('aria-label="Problems with this skill"');
  });

  it('names the agents that still use a skill it couldn’t remove', () => {
    const html = renderView({
      removeFailure: {
        skillId: notes.id,
        message: 'Agents still use this skill. Unassign it from them first.',
        agents: [{ id: 'a1', name: 'Scout' }],
      },
    });
    const alert = html.slice(html.indexOf('role="alert"'));
    expect(textOf(alert)).toContain('Couldn’t remove notes');
    expect(textOf(alert)).toContain('Unassign it from:');
    expect(buttonNamed(alert, 'Open Scout’s skills')).not.toBe('');
  });

  it('filters by name, ID or description, and says when nothing matches', () => {
    expect(textOf(renderView({ filter: 'summar' }))).not.toContain('local:notes');
    expect(textOf(renderView({ filter: 'zzz' }))).toContain('No installed skill matches “zzz”.');
    expect(renderView()).toMatch(/<label for="([^"]+)" class="sr-only">Filter installed skills<\/label><input[^>]*id="\1"/);
  });

  it('says when nothing is installed, when loading failed, and when skills are off', () => {
    expect(textOf(renderView({ list: list({ skills: [] }) }))).toContain('No skills are installed');
    const failed = renderView({ load: 'error', list: null, error: 'Server stopped' });
    expect(failed).toContain('role="alert"');
    expect(textOf(failed)).toContain('Try Again');
    expect(textOf(renderView({ list: list({ enabled: false }) }))).toContain('Skills are turned off');
  });
});

describe('catalog', () => {
  it('says Refresh Catalogs is the only download and ties that to the button', () => {
    const html = renderView();
    const noteId = buttonWithText(html, 'Refresh Catalogs').match(/aria-describedby="([^"]+)"/)?.[1];
    expect(noteId).toBeTruthy();
    expect(html).toMatch(new RegExp(`<p id="${noteId}"[^>]*>Search reads the catalogs saved on this computer\\. Only Refresh Catalogs downloads them`));
  });

  it('searches in a labelled search form', () => {
    const html = renderView();
    expect(html).toMatch(/<form role="search" aria-label="Search the skill catalogs"/);
    expect(html).toMatch(/<label for="([^"]+)"[^>]*>Search<\/label><input[^>]*id="\1"[^>]*type="search"/);
  });

  it('lists results with named install buttons and announces the count', () => {
    const html = renderView({ catalog: { ...EMPTY_CATALOG, sources, result: search() } });
    expect(html).toContain('aria-label="Catalog results"');
    expect(buttonNamed(html, 'Install arxiv…')).not.toBe('');
    expect(buttonNamed(html, 'Check pdf for an update…')).not.toBe('');
    expect(html).toContain('<p class="sr-only">2 skills found.</p>');
  });

  it('asks for a refresh when a source has no saved catalog yet', () => {
    const html = renderView({
      catalog: {
        ...EMPTY_CATALOG,
        sources,
        result: search({ entries: [], needs_refresh: true, sources: [{ source: 'hermes', kind: 'git', skills: 0, commit: '', needs_refresh: true, error: null }] }),
      },
    });
    expect(textOf(html)).toContain('No catalog is saved yet for hermes. Choose Refresh Catalogs to download it.');
  });

  it('says which catalogs didn’t refresh', () => {
    const html = renderView({
      catalog: {
        ...EMPTY_CATALOG,
        sources,
        outcomes: [{ source: 'hermes', status: 'stale', cache_usable: true, skills: 3, commit: 'abc', message: 'timed out', error: null }],
      },
    });
    expect(textOf(html)).toContain('hermes couldn’t refresh; ALP keeps searching the catalog it saved before.');
    expect(textOf(html)).toContain('timed out');
  });

  it('says when no catalog source is set up, and keeps Refresh off', () => {
    const html = renderView({ catalog: EMPTY_CATALOG });
    expect(textOf(html)).toContain('No catalog source is set up.');
    expect(buttonWithText(html, 'Refresh Catalogs')).toContain('aria-disabled="true"');
  });
});

describe('SkillsPage', () => {
  it('loads skills, sources and the operator session, and never downloads a catalog on its own', async () => {
    api.fetchSkills.mockResolvedValue(list());
    api.fetchSkill.mockResolvedValue({ package: notes, instructions: '', files: [], agents: [] });
    api.fetchSkillSources.mockResolvedValue({ sources });
    api.fetchOperatorSessionStatus.mockResolvedValue({ available: true, active: false });

    const html = renderToStaticMarkup(
      <MemoryRouter>
        <LanguageProvider>
          <SkillsPage />
        </LanguageProvider>
      </MemoryRouter>,
    );
    expect(textOf(html)).toContain('Loading skills…');

    for (const effect of hooks.effects) effect();
    await vi.waitFor(() => expect(api.fetchSkill).toHaveBeenCalledTimes(2));

    expect(api.fetchSkills).toHaveBeenCalledTimes(1);
    expect(api.fetchSkillSources).toHaveBeenCalledTimes(1);
    expect(api.fetchOperatorSessionStatus).toHaveBeenCalledTimes(1);
    expect(api.fetchSkill.mock.calls.map(([id]) => id)).toEqual([notes.id, builtin.id]);
    expect(api.refreshSkillCatalog).not.toHaveBeenCalled();
    expect(api.searchSkillCatalog).not.toHaveBeenCalled();
  });
});
