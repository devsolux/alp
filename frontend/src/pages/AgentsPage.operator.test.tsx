import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import type { OperatorAccess } from '@/lib/operator-access';
import { AgentsOperatorNotice } from './AgentsPage';

afterEach(() => {
  store.state.settings.language = 'en';
});

function render(operator: OperatorAccess, language = 'en'): string {
  store.state.settings.language = language;
  return renderToStaticMarkup(
    <LanguageProvider>
      <MemoryRouter>
        <AgentsOperatorNotice operator={operator} />
      </MemoryRouter>
    </LanguageProvider>,
  );
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');

describe('AgentsOperatorNotice', () => {
  it('asks a signed-out tab to sign in before it changes agents, and says what still works', () => {
    const html = render('signed-out');
    expect(textOf(html)).toContain('Sign in as the operator to change agents');
    expect(textOf(html)).toContain('You can still view, run and chat with agents.');
    expect(html).toMatch(/<a [^>]*href="\/settings#settings-operator"[^>]*>Sign In in Settings<\/a>/);
  });

  it('points to the alp agents commands on a server without operator sessions', () => {
    const html = render('unavailable');
    expect(textOf(html)).toContain('Agents can’t be changed from here');
    expect(textOf(html)).toContain('alp agents commands');
    expect(html).not.toContain('settings-operator');
  });

  it('shows nothing once the operator is signed in or while checking', () => {
    expect(textOf(render('signed-in'))).toBe('');
    expect(textOf(render('checking'))).toBe('');
  });

  it('is translated', () => {
    const html = render('signed-out', 'de');
    expect(textOf(html)).toContain('Melde dich als Operator an, um Agenten zu ändern');
    expect(textOf(html)).toContain('In den Einstellungen anmelden');
  });
});
