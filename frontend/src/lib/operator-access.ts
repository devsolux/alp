import { useEffect, useState } from 'react';
import { ApiError, fetchOperatorSessionStatus } from '@/lib/api';
import { useOperatorSession } from '@/lib/operator-session';

// ---------------------------------------------------------------------------
// Operator access
// ---------------------------------------------------------------------------
//
// Changing skills, managed agents and teams, and approving guarded actions,
// needs the operator session (see `alp.server.operator`). Reads, previews and
// runs need only the API key. These helpers tell a page whether this tab may
// make those changes, and turn a refused change into the notice to show.

/** Where the operator signs in: Settings → Operator. */
export const OPERATOR_SETTINGS_PATH = '/settings#settings-operator';

/** Whether this tab may make operator changes: the operator session decides. */
export type OperatorAccess = 'checking' | 'signed-in' | 'signed-out' | 'unavailable';

/**
 * This tab's operator access, checked again whenever it signs in or out. A
 * change the server refused drops the session it sent (`operatorError`), so
 * the access turns `signed-out` after that too.
 */
export function useOperatorAccess(): OperatorAccess {
  const signedInToken = useOperatorSession((state) => state.session?.token ?? null);
  const [access, setAccess] = useState<OperatorAccess>('checking');
  useEffect(() => {
    let cancelled = false;
    fetchOperatorSessionStatus()
      .then((status) => {
        if (!cancelled) setAccess(!status.available ? 'unavailable' : status.active ? 'signed-in' : 'signed-out');
      })
      .catch(() => {
        if (!cancelled) setAccess('signed-out');
      });
    return () => {
      cancelled = true;
    };
  }, [signedInToken]);
  return access;
}

/**
 * Why the server refused a change for want of the operator: `signed-out`
 * (sign in, then try again) or `unavailable` (this server offers no operator
 * sessions). Null for every other error.
 */
export function operatorRefusal(error: unknown): 'signed-out' | 'unavailable' | null {
  if (!(error instanceof ApiError)) return null;
  if (error.code === 'operator_required') return 'signed-out';
  if (error.code === 'operator_unavailable') return 'unavailable';
  return null;
}
