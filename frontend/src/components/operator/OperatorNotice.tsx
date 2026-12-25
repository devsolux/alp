import type { ReactNode } from 'react';
import { Link } from 'react-router';
import { Lock } from 'lucide-react';
import { useTranslation } from '@/lib/i18n';
import { OPERATOR_SETTINGS_PATH, type OperatorAccess } from '@/lib/operator-access';
import { Notice } from '@/components/mcp/McpParts';

const LINK = 'text-tint underline underline-offset-2 hover:text-tint-hover';

const SECTION_ID = OPERATOR_SETTINGS_PATH.split('#')[1];

/**
 * The link to Settings → Operator. `onNavigate` runs first, to close a dialog.
 * Settings scrolls to the section when it opens; on Settings itself the link
 * scrolls there.
 */
export function SignInLink({ onNavigate }: { onNavigate?: () => void }) {
  const t = useTranslation();
  const follow = () => {
    onNavigate?.();
    requestAnimationFrame(() => document.getElementById(SECTION_ID)?.scrollIntoView({ block: 'start' }));
  };
  return (
    <Link to={OPERATOR_SETTINGS_PATH} className={LINK} onClick={follow}>
      {t('Sign In in Settings')}
    </Link>
  );
}

/**
 * The sentence for a change the server refused for want of the operator, for
 * use inside an existing error line: sign in (with the link), or, on a server
 * without operator sessions, why it can't be done here.
 */
export function OperatorRefusalText({
  refusal,
  onNavigate,
}: {
  refusal: 'signed-out' | 'unavailable';
  onNavigate?: () => void;
}) {
  const t = useTranslation();
  if (refusal === 'unavailable') {
    return <>{t('This server doesn’t offer operator sessions, so this can’t be changed from here.')}</>;
  }
  return (
    <>
      {t('Sign in as the operator to do this.')} <SignInLink onNavigate={onNavigate} />
    </>
  );
}

/**
 * A change the server refused for want of the operator: the translated
 * `message`, and where to sign in when signing in would help.
 */
export function OperatorRefusalNotice({
  refusal,
  message,
  onNavigate,
}: {
  refusal: 'signed-out' | 'unavailable';
  message: string;
  onNavigate?: () => void;
}) {
  return (
    <div role="alert" className="space-y-1 rounded-lg border border-caution/25 bg-caution/10 px-3 py-2 text-sm text-fg">
      <p className="flex items-start gap-2">
        <Lock size={14} aria-hidden="true" className="mt-0.5 shrink-0 text-caution" />
        <span>{message}</span>
      </p>
      {refusal === 'signed-out' && (
        <p className="ps-[22px]">
          <SignInLink onNavigate={onNavigate} />
        </p>
      )}
    </div>
  );
}

/**
 * Why this page's changes need the operator, and how to make them. Nothing
 * while the operator is signed in or the check is still running. Pass the
 * texts translated.
 */
export function OperatorChangesNotice({
  operator,
  signInTitle,
  signInText,
  unavailableTitle,
  unavailableText,
}: {
  operator: OperatorAccess;
  signInTitle: string;
  signInText: ReactNode;
  unavailableTitle: string;
  unavailableText: ReactNode;
}) {
  if (operator === 'signed-in' || operator === 'checking') return null;
  if (operator === 'unavailable') {
    return (
      <Notice tone="neutral" icon={Lock} title={unavailableTitle}>
        <p className="mt-0.5">{unavailableText}</p>
      </Notice>
    );
  }
  return (
    // Being signed out is the normal state, not a problem.
    <Notice tone="neutral" icon={Lock} title={signInTitle}>
      <p className="mt-0.5">{signInText}</p>
      <p className="mt-1">
        <SignInLink />
      </p>
    </Notice>
  );
}
