import { renderToStaticMarkup } from 'react-dom/server';
import type { ReactElement } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Locale } from '@/lib/locale';

const api = vi.hoisted(() => ({ fetchTraces: vi.fn() }));
vi.mock('@/lib/api', () => api);
vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { LanguageProvider } from '@/lib/i18n';
import { useAppStore } from '@/lib/store';
import { formatDurationMs, loadTraces, StepDetail, TraceCard, TraceDebugger, TRACES_LOAD_ERROR } from './TraceDebugger';

/** Intl separates numbers from units with no-break spaces; compare them as plain spaces. */
const plain = (text: string) => text.replace(/\s/g, ' ');

function renderInLanguage(language: Locale, node: ReactElement): string {
  vi.mocked(useAppStore).mockImplementation(
    ((select: (state: unknown) => unknown) => select({ settings: { language } })) as typeof useAppStore,
  );
  return plain(renderToStaticMarkup(<LanguageProvider>{node}</LanguageProvider>));
}

beforeEach(() => {
  api.fetchTraces.mockReset();
});

describe('Trace Debugger loading', () => {
  it('loads the 50 most recent traces through the API client', async () => {
    const traces = [{ id: 't1', query: 'hello', steps: [], created_at: null }];
    api.fetchTraces.mockResolvedValue(traces);

    await expect(loadTraces()).resolves.toEqual({ traces, error: null });
    expect(api.fetchTraces).toHaveBeenCalledWith(50);
  });

  it('turns a failure into a message that says what to do', async () => {
    api.fetchTraces.mockRejectedValue(new Error('Failed: 401'));

    await expect(loadTraces()).resolves.toEqual({ traces: [], error: TRACES_LOAD_ERROR });
    expect(TRACES_LOAD_ERROR).toMatch(/Check that the ALP server is running/);
  });
});

describe('Trace Debugger without traces', () => {
  // Recording is off by default, so sending a message alone never fills the list.
  it.each(['en', 'de', 'tr', 'es', 'fr', 'ar'] as const)('names the setting that records them in %s', (language) => {
    const html = renderInLanguage(language, <TraceDebugger />);

    expect(html).toMatch(/<code dir="ltr"[^>]*>\[traces\] enabled = true<\/code>/);
    expect(html).toContain('config.toml');
    expect(html.includes('No traces yet')).toBe(language === 'en');
  });
});

describe('Trace Debugger formatting', () => {
  it('writes durations with the language’s digits and unit', () => {
    expect(plain(formatDurationMs(1234.4, 'en'))).toBe('1,234 ms');
    expect(plain(formatDurationMs(1234.4, 'de'))).toBe('1.234 ms');
    expect(plain(formatDurationMs(1234.4, 'fr'))).toBe('1 234 ms');
  });

  // Step counts use the language's plural rules and durations its number format.
  it('counts steps with the language’s plural rules', () => {
    const trace = (steps: number) => ({
      id: 't1',
      query: 'hello',
      steps: Array.from({ length: steps }, () => ({ step_type: 'generate', duration_ms: 600 })),
      created_at: null,
    });
    const card = (language: Locale, steps: number) =>
      renderInLanguage(language, <TraceCard trace={trace(steps)} isActive={false} onClick={vi.fn()} />);

    expect(card('en', 1)).toContain('<span>1 step</span>');
    expect(card('en', 2)).toContain('<span>2 steps</span>');
    expect(card('en', 2)).toContain('<span>1,200 ms</span>');
    expect(card('fr', 0)).toContain('<span>0 étape</span>');
    expect(card('fr', 2)).toContain('<span>2 étapes</span>');
    expect(card('es', 2)).toContain('<span>2 pasos</span>');
  });

  it('names each step for screen readers in one phrase', () => {
    const html = renderInLanguage('en', <StepDetail step={{ step_type: 'route', duration_ms: 12 }} index={1} />);

    expect(html).toContain('<span class="sr-only">Step 2</span><span aria-hidden="true">2</span>');
    expect(html).toContain('12 ms');
  });
});
