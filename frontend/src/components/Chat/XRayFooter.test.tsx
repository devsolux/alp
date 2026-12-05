import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Locale } from '@/lib/locale';

const active = vi.hoisted(() => ({ locale: 'en' as Locale }));

vi.mock('@/lib/i18n', async () => {
  const { translator } = await import('@/lib/locale');
  return {
    useLocale: () => active.locale,
    useTranslation: () => translator(active.locale),
  };
});

import { formatDuration, XRayFooter } from './XRayFooter';
import { ToolCallCard } from './ToolCallCard';

afterEach(() => {
  active.locale = 'en';
});

describe('formatDuration', () => {
  it.each([
    [845.4, 'en', '845ms'],
    [2345, 'en', '2.3s'],
    [2000, 'en', '2.0s'],
    // Rounds into the next unit instead of showing "1000ms".
    [999.6, 'en', '1.0s'],
    [845, 'de', '845 ms'],
    [2345, 'de', '2,3 Sek.'],
  ] as const)('formats %d ms in %s as %s', (ms, locale, expected) => {
    expect(formatDuration(ms, locale)).toBe(expected);
  });
});

describe('XRayFooter summary', () => {
  it('counts tokens with the plural form of the language', () => {
    const one = renderToStaticMarkup(<XRayFooter usage={{ prompt_tokens: 1, completion_tokens: 0, total_tokens: 1 }} />);
    const many = renderToStaticMarkup(<XRayFooter usage={{ prompt_tokens: 12, completion_tokens: 30, total_tokens: 42 }} />);

    expect(one).toContain('1 token<');
    expect(many).toContain('42 tokens<');
  });

  it('names Deep Research and formats numbers for the reader’s language', () => {
    active.locale = 'de';
    const html = renderToStaticMarkup(
      <XRayFooter
        isResearch
        usage={{ prompt_tokens: 1000, completion_tokens: 234, total_tokens: 1234 }}
        telemetry={{ engine: 'ollama', model_id: 'qwen3.5:4b', total_ms: 2345 }}
      />,
    );

    expect(html).toContain('Tiefenrecherche');
    expect(html).toContain('2,3 Sek.');
    expect(html).toContain('1.234');
    // Research answers hide the chat model, which did not write them.
    expect(html).not.toContain('qwen3.5:4b');
  });
});

describe('ToolCallCard latency', () => {
  it('formats the tool’s latency for the reader’s language', () => {
    active.locale = 'de';
    const html = renderToStaticMarkup(
      <ToolCallCard toolCall={{ id: 't1', tool: 'web_search', arguments: '{}', status: 'success', latency: 1520 }} />,
    );

    expect(html).toContain('1,5 Sek.');
  });
});
