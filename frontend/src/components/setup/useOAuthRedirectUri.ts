import { useEffect, useState } from 'react';
import { getConnector } from '@/lib/connectors-api';

/**
 * This server's OAuth redirect URI for a connector: the callback that
 * `/oauth/start` sends to the provider, which the user's OAuth app must allow
 * exactly. The server has one callback per provider, so every Google card gets
 * the same URI. `null` while it loads, when `enabled` is false, or when the
 * connector has no OAuth provider or the server cannot be reached.
 */
export function useOAuthRedirectUri(connectorId: string, enabled: boolean): string | null {
  const [redirectUri, setRedirectUri] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    getConnector(connectorId)
      .then((info) => {
        if (!cancelled) setRedirectUri(info.oauth_setup?.redirect_uri ?? null);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [connectorId, enabled]);

  return enabled ? redirectUri : null;
}
