import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import {
  fetchOperatorSessionStatus,
  isTauri,
  OperatorSignInError,
  signInOperator,
  signOutOperator,
  syncOperatorSession,
  type OperatorSessionStatus,
} from '@/lib/api';
import { localeTag, type Locale, type Translate } from '@/lib/locale';
import { useOperatorSession } from '@/lib/operator-session';
import { Button } from '@/components/ui/button';
import { FIELD_CLASS, SettingRow, StatusText } from './controls';
import { errorText } from '@/lib/error-text';

export type OperatorLoad =
  | { kind: 'loading' }
  | { kind: 'error'; message: string }
  | { kind: 'ready'; status: OperatorSessionStatus };

/** What to say when signing in fails. Never repeats the token. */
export function signInErrorMessage(error: unknown, t: Translate, desktopAuto = false): string {
  if (desktopAuto) return t('The desktop app couldn’t sign in automatically. Restart ALP, then try again.');
  if (!(error instanceof OperatorSignInError)) return t('Check that the ALP server is running, then try again.');
  switch (error.reason) {
    case 'invalid':
      return t('That token didn’t work. Copy it again, without spaces. After several wrong tries, wait a minute before you try again.');
    case 'unavailable':
      return t('This server doesn’t offer operator sessions.');
    case 'network':
      return t('Check that the ALP server is running, then try again.');
    default:
      return errorText(error, t, t('Couldn’t sign in. Try again.'));
  }
}

function formatExpiry(expiresAt: number, locale: Locale): string {
  return new Date(expiresAt * 1000).toLocaleString(localeTag(locale), { dateStyle: 'medium', timeStyle: 'short' });
}

/**
 * Settings → Operator: whether this server offers operator sessions, whether
 * it runs in local mode with control tools, and signing in and out. The
 * desktop app signs in by itself; in a browser the operator pastes the token
 * that `alp serve` wrote.
 */
export function OperatorSettings({ apiUrl }: { apiUrl: string }) {
  const t = useTranslation();
  const desktop = isTauri();
  const signedIn = useOperatorSession((s) => s.session?.token ?? null);
  const [load, setLoad] = useState<OperatorLoad>({ kind: 'loading' });
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState<'sign-in' | 'sign-out' | null>(null);
  const [error, setError] = useState('');
  const request = useRef(0);

  const refresh = useCallback(async () => {
    const id = ++request.current;
    try {
      const status = await fetchOperatorSessionStatus();
      if (id === request.current) setLoad({ kind: 'ready', status });
    } catch (e) {
      if (id === request.current) setLoad({ kind: 'error', message: e instanceof Error ? e.message : String(e) });
    }
  }, []);

  // Again when the server changes, and when this tab signs in or out elsewhere.
  useEffect(() => {
    void refresh();
    return () => { ++request.current; };
  }, [refresh, apiUrl, signedIn]);

  const signIn = async () => {
    setBusy('sign-in');
    setError('');
    const auto = desktop && !token.trim();
    try {
      if (auto) {
        const status = await syncOperatorSession();
        if (!status?.active) throw new Error('auto sign-in failed');
      } else {
        await signInOperator(token);
        setToken('');
      }
    } catch (e) {
      setError(signInErrorMessage(e, t, auto));
    } finally {
      setBusy(null);
      void refresh();
    }
  };

  const signOut = async () => {
    setBusy('sign-out');
    setError('');
    try {
      await signOutOperator();
    } catch {
      // Signed out here anyway; the server's copy expires on its own.
    } finally {
      setBusy(null);
      void refresh();
    }
  };

  return (
    <OperatorSessionRows
      load={load}
      desktop={desktop}
      token={token}
      onTokenChange={setToken}
      busy={busy}
      error={error}
      onSignIn={signIn}
      onSignOut={signOut}
    />
  );
}

export function OperatorSessionRows({
  load,
  desktop,
  token,
  onTokenChange,
  busy,
  error,
  onSignIn,
  onSignOut,
}: {
  load: OperatorLoad;
  desktop: boolean;
  token: string;
  onTokenChange: (token: string) => void;
  busy: 'sign-in' | 'sign-out' | null;
  error: string;
  onSignIn: () => void;
  onSignOut: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const status = load.kind === 'ready' ? load.status : null;
  const offered = !!status?.available;
  const active = !!status?.active;

  let description: string;
  let state: { tone: 'positive' | 'danger' | 'neutral'; label: string };
  if (load.kind === 'loading') {
    description = t('Checking whether this server offers operator sessions…');
    state = { tone: 'neutral', label: t('Checking…') };
  } else if (load.kind === 'error') {
    description = t('Couldn’t check the operator session: {1}', { 1: errorText(load.message, t) });
    state = { tone: 'danger', label: t('Unavailable') };
  } else if (!offered) {
    description = t('This server doesn’t offer operator sessions, so chat can’t ask you to approve actions.');
    state = { tone: 'neutral', label: t('Not offered') };
  } else if (active) {
    description = status?.expiresAt
      ? t('Signed in until {1}.', { 1: formatExpiry(status.expiresAt, locale) })
      : t('You’re signed in as the operator.');
    state = { tone: 'positive', label: t('Signed in') };
  } else {
    description = desktop
      ? t('The desktop app signs in automatically when it starts.')
      : t('Sign in to approve the actions that chat and agents ask to take.');
    state = { tone: 'neutral', label: t('Signed out') };
  }

  return (
    <>
      <SettingRow label={t('Operator session')} description={description}>
        <div className="flex items-center gap-3">
          <StatusText tone={state.tone}>{state.label}</StatusText>
          {active && (
            <Button variant="outline" size="sm" onClick={onSignOut} disabled={busy !== null}>
              {busy === 'sign-out' && <Loader2 aria-hidden="true" className="animate-spin" />}
              {t('Sign Out')}
            </Button>
          )}
        </div>
      </SettingRow>

      {status && offered && (
        <>
          <SettingRow
            label={t('Local mode')}
            description={status.local
              ? t('The server accepts connections from this computer only.')
              : t('The server accepts connections from other computers, so control tools stay off.')}
          >
            <StatusText tone={status.local ? 'positive' : 'neutral'}>{status.local ? t('On') : t('Off')}</StatusText>
          </SettingRow>
          <SettingRow
            label={t('Control tools')}
            description={
              <LocalizedText
                message='Let chat manage agents, skills and connections, each after your approval. Turn them on with {1} in config.toml.'
                slots={{ 1: <code className="font-mono">[server] control_tools = true</code> }}
              />
            }
          >
            <StatusText tone={status.controlTools ? 'positive' : 'neutral'}>
              {status.controlTools ? t('On') : t('Off')}
            </StatusText>
          </SettingRow>
        </>
      )}

      {status && offered && !active && (
        <SettingRow
          label={t('Operator token')}
          controlId="settings-operator-token"
          description={desktop ? (
            <LocalizedText
              message='Leave it empty to sign in with the desktop app. For another server, paste the token {1} wrote to {2} there.'
              slots={{ 1: <code className="font-mono">alp serve</code>, 2: <code className="font-mono">~/.alp/operator-token</code> }}
            />
          ) : (
            <LocalizedText
              message='{1} writes it to {2} on the computer the server runs on. Paste it here.'
              slots={{ 1: <code className="font-mono">alp serve</code>, 2: <code className="font-mono">~/.alp/operator-token</code> }}
            />
          )}
        >
          <form
            className="flex flex-col items-end gap-1"
            onSubmit={(e) => { e.preventDefault(); onSignIn(); }}
          >
            <div className="flex items-center gap-2">
              <input
                id="settings-operator-token"
                type="password"
                value={token}
                aria-describedby="settings-operator-token-description"
                aria-invalid={error ? true : undefined}
                onChange={(e) => onTokenChange(e.target.value)}
                placeholder={t('Operator token')}
                autoComplete="off"
                spellCheck={false}
                className={`w-48 ${FIELD_CLASS}`}
              />
              <Button type="submit" size="sm" disabled={busy !== null || (!desktop && !token.trim())}>
                {busy === 'sign-in' && <Loader2 aria-hidden="true" className="animate-spin" />}
                {t('Sign In')}
              </Button>
            </div>
            {/* Always mounted so a failed sign-in is announced. */}
            <span role="alert" className={error ? 'max-w-xs text-end text-xs text-danger' : ''}>{error}</span>
          </form>
        </SettingRow>
      )}
    </>
  );
}
