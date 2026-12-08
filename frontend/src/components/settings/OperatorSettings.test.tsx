import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { OperatorSessionRows, signInErrorMessage, type OperatorLoad } from './OperatorSettings';
import { OperatorSignInError, type OperatorSessionStatus } from '@/lib/api';
import { translator } from '@/lib/locale';

const en = translator('en');

const status = (extra: Partial<OperatorSessionStatus> = {}): OperatorSessionStatus => ({
  available: true,
  local: true,
  controlTools: false,
  active: false,
  operatorId: null,
  createdAt: null,
  expiresAt: null,
  ...extra,
});

function render(
  load: OperatorLoad,
  { desktop = false, token = '', busy = null, error = '' }: {
    desktop?: boolean; token?: string; busy?: 'sign-in' | 'sign-out' | null; error?: string;
  } = {},
) {
  return renderToStaticMarkup(
    <OperatorSessionRows
      load={load}
      desktop={desktop}
      token={token}
      onTokenChange={vi.fn()}
      busy={busy}
      error={error}
      onSignIn={vi.fn()}
      onSignOut={vi.fn()}
    />,
  );
}

const buttonNamed = (html: string, name: string) =>
  (html.match(/<button[^>]*>.*?<\/button>/g) ?? []).find((b) => b.includes(`>${name}</button>`) || b.endsWith(`${name}</button>`));

describe('Settings → Operator', () => {
  it('says it is checking while the status loads', () => {
    const html = render({ kind: 'loading' });
    expect(html).toContain('Checking whether this server offers operator sessions…');
    expect(html).toContain('Checking…');
    expect(html).not.toContain('settings-operator-token');
  });

  it('shows why the status could not be read', () => {
    const html = render({ kind: 'error', message: 'Server unreachable' });
    expect(html).toContain('Couldn’t check the operator session: Server unreachable');
    expect(html).toContain('Unavailable');
  });

  it('offers nothing to sign in to when the server has no operator sessions', () => {
    const html = render({ kind: 'ready', status: status({ available: false }) });
    expect(html).toContain('Not offered');
    expect(html).toContain('This server doesn’t offer operator sessions, so chat can’t ask you to approve actions.');
    expect(html).not.toContain('Local mode');
    expect(html).not.toContain('<input');
  });

  it('asks for the token in a browser and says where to find it', () => {
    const html = render({ kind: 'ready', status: status() });
    expect(html).toContain('Signed out');
    expect(html).toContain('Sign in to approve the actions that chat and agents ask to take.');
    expect(html).toContain('<code class="font-mono">alp serve</code> writes it to <code class="font-mono">~/.alp/operator-token</code> on the computer the server runs on. Paste it here.');

    const input = html.match(/<input[^>]*>/)?.[0] ?? '';
    expect(input).toContain('id="settings-operator-token"');
    expect(input).toContain('type="password"');
    expect(input).toContain('autoComplete="off"');
    expect(input).toContain('aria-describedby="settings-operator-token-description"');
    expect(html).toContain('<label for="settings-operator-token"');
    expect(html).toContain('id="settings-operator-token-description"');
  });

  it('waits for a token before it lets a browser sign in', () => {
    const empty = buttonNamed(render({ kind: 'ready', status: status() }), 'Sign In') ?? '';
    expect(empty).toContain('type="submit"');
    expect(empty).toMatch(/\sdisabled=""/);
    const filled = buttonNamed(render({ kind: 'ready', status: status() }, { token: 'alp_op_x' }), 'Sign In') ?? '';
    expect(filled).not.toMatch(/\sdisabled=""/);
  });

  it('never puts the typed token into the page as text', () => {
    const html = render({ kind: 'ready', status: status() }, { token: 'alp_op_secret' });
    expect(html.match(/alp_op_secret/g)).toHaveLength(1);
    expect(html).toMatch(/<input[^>]*type="password"[^>]*value="alp_op_secret"/);
  });

  it('signs in on its own in the desktop app, with an empty field', () => {
    const html = render({ kind: 'ready', status: status() }, { desktop: true });
    expect(html).toContain('The desktop app signs in automatically when it starts.');
    expect(html).toContain('Leave it empty to sign in with the desktop app. For another server, paste the token <code class="font-mono">alp serve</code> wrote to <code class="font-mono">~/.alp/operator-token</code> there.');
    expect(buttonNamed(html, 'Sign In')).not.toMatch(/\sdisabled=""/);
  });

  it('shows local mode and the control tools setting', () => {
    const html = render({ kind: 'ready', status: status({ local: true, controlTools: true }) });
    expect(html).toContain('Local mode');
    expect(html).toContain('The server accepts connections from this computer only.');
    expect(html).toContain('Control tools');
    expect(html).toContain('<code class="font-mono">[server] control_tools = true</code>');

    const remote = render({ kind: 'ready', status: status({ local: false }) });
    expect(remote).toContain('The server accepts connections from other computers, so control tools stay off.');
  });

  it('shows until when the operator is signed in, and offers Sign Out', () => {
    const expiresAt = Date.parse('2026-12-08T18:30:00Z') / 1000;
    const html = render({ kind: 'ready', status: status({ active: true, operatorId: 'op-1', expiresAt }) });
    const expected = new Date(expiresAt * 1000).toLocaleString('en', { dateStyle: 'medium', timeStyle: 'short' });
    expect(html).toContain('Signed in');
    expect(html).toContain(`Signed in until ${expected}.`);
    expect(buttonNamed(html, 'Sign Out')).toBeDefined();
    expect(html).not.toContain('<input');
  });

  it('says signed in without a known expiry', () => {
    expect(render({ kind: 'ready', status: status({ active: true }) })).toContain('You’re signed in as the operator.');
  });

  it('announces a failed sign-in and marks the field invalid', () => {
    const quiet = render({ kind: 'ready', status: status() });
    expect(quiet).toContain('<span role="alert" class=""></span>');

    const html = render({ kind: 'ready', status: status() }, { error: 'That token didn’t work.' });
    expect(html).toMatch(/<span role="alert"[^>]*>That token didn’t work\.<\/span>/);
    expect(html).toMatch(/<input[^>]*aria-invalid="true"/);
  });

  it('disables both buttons while a request is out', () => {
    const signingIn = render({ kind: 'ready', status: status() }, { token: 'x', busy: 'sign-in' });
    expect(buttonNamed(signingIn, 'Sign In')).toMatch(/\sdisabled=""/);
    const signingOut = render({ kind: 'ready', status: status({ active: true }) }, { busy: 'sign-out' });
    expect(buttonNamed(signingOut, 'Sign Out')).toMatch(/\sdisabled=""/);
  });
});

describe('signInErrorMessage', () => {
  it.each([
    ['invalid', 'That token didn’t work. Copy it again, without spaces. After several wrong tries, wait a minute before you try again.'],
    ['unavailable', 'This server doesn’t offer operator sessions.'],
    ['network', 'Check that the ALP server is running, then try again.'],
  ] as const)('explains a %s token', (reason, message) => {
    expect(signInErrorMessage(new OperatorSignInError(reason, 'raw'), en)).toBe(message);
  });

  it('shows the server’s message for anything else', () => {
    expect(signInErrorMessage(new OperatorSignInError('error', 'Database is locked'), en)).toBe('Database is locked');
    expect(signInErrorMessage(new OperatorSignInError('error', ''), en)).toBe('Couldn’t sign in. Try again.');
  });

  it('points at a restart when the desktop app could not sign in', () => {
    expect(signInErrorMessage(new Error('x'), en, true)).toBe('The desktop app couldn’t sign in automatically. Restart ALP, then try again.');
  });

  it('translates', () => {
    expect(signInErrorMessage(new OperatorSignInError('unavailable', ''), translator('de'))).not.toBe('This server doesn’t offer operator sessions.');
  });
});

describe('Settings page', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it('has an Operator section after Connection', async () => {
    vi.stubGlobal('localStorage', { getItem: () => null, setItem: () => {} });
    vi.stubGlobal('window', {});
    vi.resetModules();
    vi.doUnmock('@/lib/store');
    const { SettingsPage } = await import('@/pages/SettingsPage');
    const html = renderToStaticMarkup(<SettingsPage />);
    expect(html).toContain('<section id="settings-operator" aria-labelledby="settings-operator-heading"');
    expect(html).toContain('>Operator</h2>');
    expect(html).toContain('The operator approves the actions that chat and agents ask to take. The API key alone can’t approve them.');
    expect(html.indexOf('id="settings-connection"')).toBeLessThan(html.indexOf('id="settings-operator"'));
  });
});
