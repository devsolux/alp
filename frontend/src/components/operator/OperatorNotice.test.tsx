import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import type { Locale } from '@/lib/locale';
import { OperatorChangesNotice, OperatorRefusalNotice, OperatorRefusalText } from './OperatorNotice';

afterEach(() => {
  store.state.settings.language = 'en';
});

function render(node: ReactNode, locale: Locale = 'en'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(
    <MemoryRouter>
      <LanguageProvider>{node}</LanguageProvider>
    </MemoryRouter>,
  );
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');

describe('OperatorRefusalText', () => {
  it('asks the operator to sign in and links to Settings', () => {
    const html = render(<OperatorRefusalText refusal="signed-out" />);
    expect(textOf(html)).toBe('Sign in as the operator to do this. Sign In in Settings');
    expect(html).toContain('href="/settings#settings-operator"');
  });

  it('says why a server without operator sessions can’t make the change, without a link', () => {
    const html = render(<OperatorRefusalText refusal="unavailable" />);
    expect(textOf(html)).toBe('This server doesn’t offer operator sessions, so this can’t be changed from here.');
    expect(html).not.toContain('href=');
  });

  it('is in the app language', () => {
    const html = render(<OperatorRefusalText refusal="signed-out" />, 'de');
    expect(textOf(html)).not.toContain('Sign in as the operator');
  });
});

describe('OperatorRefusalNotice', () => {
  it('is an alert with the message and, when signing in helps, the link', () => {
    const html = render(<OperatorRefusalNotice refusal="signed-out" message="Sign in as the operator to do this." />);
    expect(html).toContain('role="alert"');
    expect(html).toContain('href="/settings#settings-operator"');
  });

  it('has no link on a server without operator sessions', () => {
    const html = render(<OperatorRefusalNotice refusal="unavailable" message="Not here." />);
    expect(textOf(html)).toBe('Not here.');
    expect(html).not.toContain('href=');
  });
});

describe('OperatorChangesNotice', () => {
  const texts = {
    signInTitle: 'Sign in title',
    signInText: 'Sign in text',
    unavailableTitle: 'Unavailable title',
    unavailableText: 'Unavailable text',
  };

  it.each(['signed-in', 'checking'] as const)('shows nothing while %s', (operator) => {
    expect(render(<OperatorChangesNotice operator={operator} {...texts} />)).toBe('');
  });

  it('explains the session and links to Settings when signed out', () => {
    const html = render(<OperatorChangesNotice operator="signed-out" {...texts} />);
    expect(textOf(html)).toContain('Sign in title');
    expect(html).toContain('href="/settings#settings-operator"');
    // Being signed out is normal, so it doesn't look like a warning.
    expect(html).not.toContain('caution');
  });

  it('explains, without a link, a server without operator sessions', () => {
    const html = render(<OperatorChangesNotice operator="unavailable" {...texts} />);
    expect(textOf(html)).toContain('Unavailable title');
    expect(html).not.toContain('href=');
  });
});
