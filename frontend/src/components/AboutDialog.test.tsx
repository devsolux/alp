import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LANGUAGES, type Locale } from '@/lib/locale';
import type { AboutInfo } from '@/lib/api';
import { AboutContent, releaseDay } from './AboutDialog';

const INFO: AboutInfo = { name: 'ALP', version: '1.9.0', date: null, notes: '### Added\n\n- First\n  - Nested **detail**' };

const render = (info: Partial<AboutInfo> = {}) => renderToStaticMarkup(<AboutContent info={{ ...INFO, ...info }} />);
/** The opening tag of the scrollable panel. */
const panel = (html: string) => html.match(/<div [^>]*role="region"[^>]*>/)?.[0];

afterEach(() => {
  vi.unstubAllEnvs();
});

describe('AboutContent', () => {
  it('shows the icon, the name and the version once', () => {
    const html = render({ date: '2026-02-03' });

    expect(html).toMatch(/<img [^>]*pwa-192x192\.png/);
    expect(html).toContain('>ALP</p>');
    expect(html.match(/1\.9\.0/g)).toHaveLength(1);
    expect(html).toContain('Version 1.9.0 · February 3, 2026');
  });

  it('shows the notes with their structure', () => {
    const html = render();

    expect(html).toContain('<h4>Added</h4>');
    expect(html).toMatch(/<li>First\s*<ul>\s*<li>Nested <strong>detail<\/strong><\/li>/);
    expect(html).not.toContain('No release notes');
  });

  it('says when the changelog has nothing about this version', () => {
    const html = render({ notes: null });

    expect(html).toContain('No release notes available for this version.');
    expect(html).toContain('Version 1.9.0');
  });

  it('gives short, missing and very long notes the same panel, named by its heading', () => {
    const long = Array.from({ length: 1000 }, (_, i) => `- Entry ${i + 1}`).join('\n');
    const panels = [render(), render({ notes: null }), render({ notes: long })].map(panel);

    expect(panels[0]).toContain('h-[450px]');
    expect(panels[0]).toContain('box-border');
    expect(panels[0]).toContain('tabindex="0"');
    expect(new Set(panels).size).toBe(1);
    const id = panels[0]?.match(/aria-labelledby="([^"]+)"/)?.[1];
    expect(render()).toContain(`<h3 id="${id}" `);
    expect(render({ notes: long })).toContain('Entry 1000');
  });

  it('shows links and images as text and drops HTML', () => {
    const html = render({
      notes: [
        '[Guide](https://private.example/guide), [docs] and ![Screenshot](https://private.example/shot.png)',
        '<script>alert(1)</script><img src="https://private.example/x.png">',
        '[docs]: https://private.example/docs',
      ].join('\n\n'),
    });
    const notes = html.slice(html.indexOf('role="region"'));

    expect(notes).toContain('<span>Guide</span>, <span>docs</span> and <span>Screenshot</span>');
    expect(notes).not.toMatch(/<(a|img|script)\b/);
    expect(notes).not.toContain('private.example');
  });
});

describe('releaseDay', () => {
  it.each(['Pacific/Kiritimati', 'Pacific/Pago_Pago', 'UTC'])('is the same day in %s', (zone) => {
    vi.stubEnv('TZ', zone);
    expect(releaseDay('2026-02-03', 'en')).toBe('February 3, 2026');
    expect(releaseDay('2026-02-03', 'de')).toBe('3. Februar 2026');
  });

  it('has a form in every language', () => {
    for (const locale of Object.keys(LANGUAGES) as Locale[]) {
      expect(releaseDay('2026-02-03', locale), locale).toMatch(/2026|٢٠٢٦/);
    }
  });
});
