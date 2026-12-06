import { renderToStaticMarkup } from 'react-dom/server';
import type { ReactElement } from 'react';
import { describe, expect, it, vi } from 'vitest';
import type { Locale } from '@/lib/locale';

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));

import { LanguageProvider } from '@/lib/i18n';
import { useAppStore } from '../lib/store';
import type { ServerSettings } from '@/lib/api';
import { MemoryContextRows } from '@/components/settings/MemoryContextRows';
import { MemoryStatusRow } from './SettingsPage';

function renderInLanguage(language: Locale, node: ReactElement): string {
  vi.mocked(useAppStore).mockImplementation(
    ((select: (state: unknown) => unknown) => select({ settings: { language } })) as typeof useAppStore,
  );
  return renderToStaticMarkup(<LanguageProvider>{node}</LanguageProvider>);
}

describe('Settings memory status', () => {
  it('shows the failure detail and a Retry action, then the recovered count', () => {
    const onRetry = vi.fn();
    const failed = renderToStaticMarkup(
      <MemoryStatusRow
        status={{ kind: 'error', message: 'Missing Authorization header (HTTP 401)' }}
        onRetry={onRetry}
      />,
    );
    const recovered = renderToStaticMarkup(
      <MemoryStatusRow
        status={{ kind: 'ready', stats: { backend: 'sqlite', entries: 3 } }}
        onRetry={onRetry}
      />,
    );

    expect(failed).toContain('Missing Authorization header (HTTP 401)');
    expect(failed).toContain('Retry');
    expect(failed).toContain('Unavailable');
    expect(failed).not.toContain('Unable to reach memory service');
    expect(recovered).toContain('sqlite backend — 3 entries');
    expect(recovered).not.toContain('Retry');
    expect(recovered).not.toContain('Missing Authorization header');
  });

  it('does not present an unconfigured backend as connected', () => {
    const html = renderToStaticMarkup(
      <MemoryStatusRow
        status={{ kind: 'ready', stats: { backend: 'none', entries: 0, status: 'not_configured' } }}
        onRetry={vi.fn()}
      />,
    );

    expect(html).toContain('Memory is not configured');
    expect(html).toContain('Not configured');
    expect(html).not.toContain('0 entries');
  });

  // The count uses the language's plural rules ("1 entry", not "1 entries").
  it('counts entries with the language’s plural rules', () => {
    const row = (language: Locale, entries: number) => renderInLanguage(
      language,
      <MemoryStatusRow status={{ kind: 'ready', stats: { backend: 'sqlite', entries } }} onRetry={vi.fn()} />,
    );

    const one = row('en', 1);
    expect(one).toContain('sqlite backend — 1 entry');
    expect(one).toContain('>1 entry</span>');
    expect(row('en', 1200)).toContain('>1,200 entries</span>');
    expect(row('fr', 0)).toContain('>0 entrée</span>');
    expect(row('fr', 2)).toContain('>Entrées : 2</span>');
  });
});

describe('Settings memory context', () => {
  const values = {
    'agent.context_from_memory': true,
    'tools.storage.context_top_k': 7,
    'tools.storage.context_min_score': 0.25,
    'tools.storage.context_max_tokens': 1024,
  } as ServerSettings;
  const ready = (overrides: Partial<ServerSettings> = {}) =>
    ({ kind: 'ready' as const, values: { ...values, ...overrides } });

  it('offers a control for each memory setting', () => {
    const html = renderToStaticMarkup(
      <MemoryContextRows load={ready()} save={vi.fn()} onRetry={vi.fn()} />,
    );

    expect(html).toMatch(/role="switch"[^>]*aria-checked="true"|aria-checked="true"[^>]*role="switch"/);
    expect(html).toMatch(/id="settings-memory-top-k"[^>]*value="7"|value="7"[^>]*id="settings-memory-top-k"/);
    expect(html).toContain('>25%</output>');
    expect(html).toContain('aria-valuetext="25%"');
    expect(html).toContain('>1,024</output>');
  });

  it('hides the tuning rows while memory context is off', () => {
    const html = renderToStaticMarkup(
      <MemoryContextRows load={ready({ 'agent.context_from_memory': false })} save={vi.fn()} onRetry={vi.fn()} />,
    );

    expect(html).toContain('Memory context');
    expect(html).not.toContain('settings-memory-top-k');
    expect(html).not.toContain('Minimum relevance');
  });

  it('writes the values in the interface language', () => {
    const html = renderInLanguage('de', <MemoryContextRows load={ready()} save={vi.fn()} onRetry={vi.fn()} />);

    expect(html).toContain('>Mindestrelevanz<');
    expect(html).toContain('>1.024</output>');
  });

  it('shows the failure detail and a Retry action', () => {
    const html = renderToStaticMarkup(
      <MemoryContextRows
        load={{ kind: 'error', message: 'Settings request failed (HTTP 500)' }}
        save={vi.fn()}
        onRetry={vi.fn()}
      />,
    );

    expect(html).toContain('Settings request failed (HTTP 500)');
    expect(html).toContain('Retry');
    expect(html).not.toContain('role="switch"');
  });

  it('says it is checking while the request runs', () => {
    const html = renderToStaticMarkup(
      <MemoryContextRows load={{ kind: 'loading' }} save={vi.fn()} onRetry={vi.fn()} />,
    );
    expect(html).toContain('Checking…');
  });
});
