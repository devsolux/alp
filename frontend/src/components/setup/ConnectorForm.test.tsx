import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { Locale } from '@/lib/locale';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { InlineConnectForm } from '@/components/setup/ConnectorForm';
import { LanguageProvider } from '@/lib/i18n';
import { translator } from '@/lib/locale';
import { useAppStore } from '@/lib/store';
import { SOURCE_CATALOG } from '@/types/connectors';

const IMAP_FIELDS = SOURCE_CATALOG.find((entry) => entry.connector_id === 'imap')!.inputFields!;

function renderImapForm(language: Locale): string {
  vi.mocked(useAppStore).mockImplementation(
    ((select: (state: unknown) => unknown) => select({ settings: { language } })) as typeof useAppStore,
  );
  return renderToStaticMarkup(
    <LanguageProvider>
      <InlineConnectForm fields={IMAP_FIELDS} loading={false} onSubmit={vi.fn()} />
    </LanguageProvider>,
  );
}

const inputFor = (html: string, label: string) => {
  const id = html.match(new RegExp(`<label for="([^"]+)"[^>]*>${label}</label>`))?.[1];
  return id ? html.match(new RegExp(`<(?:input|select)[^>]*id="${id}"[^>]*>`))?.[0] ?? '' : '';
};

describe('shared connector form', () => {
  // Regression: the Agents page had its own copy of this form that required
  // the optional IMAP host and port and showed security as a text box.
  it('marks only the email and app password as required for IMAP', () => {
    const html = renderImapForm('en');
    expect(inputFor(html, 'Email address')).toContain('required=""');
    expect(inputFor(html, 'App password')).toContain('required=""');
    expect(inputFor(html, 'IMAP host')).not.toContain('required');
    const port = inputFor(html, 'Port');
    expect(port).not.toContain('required');
    expect(port).toContain('min="1"');
    expect(port).toContain('max="65535"');
  });

  it('offers the connection security choices as a select with TLS chosen', () => {
    const html = renderImapForm('en');
    expect(inputFor(html, 'Connection security')).toMatch(/^<select/);
    expect(html).toContain('<option value="tls" selected="">TLS (usually port 993)</option>');
    expect(html).toContain('<option value="starttls">STARTTLS (usually port 143)</option>');
  });

  it('labels the fields in the interface language', () => {
    const t = translator('de');
    const html = renderImapForm('de');
    expect(inputFor(html, t('Connection security'))).toMatch(/^<select/);
    expect(html).toContain(`>${t('Connect')}</button>`);
  });
});
