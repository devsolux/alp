import { apiFetch, currentOperatorToken, isTauri, openExternalUrl, operatorError, readApiError } from './api';
import type { ConnectorInfo, ConnectorTool, SyncStatus, ConnectRequest, ConnectResponse, TriggerSyncResponse } from '../types/connectors';

// ---------------------------------------------------------------------------
// Connectors API
// ---------------------------------------------------------------------------
//
// Every call here must go through apiFetch() (not a bare fetch()) so the
// Bearer auth header is attached when ALP_API_KEY is set -- direct
// fetch() calls silently 401 against an authenticated server (#266).

export async function listConnectors(): Promise<ConnectorInfo[]> {
  const res = await apiFetch('/v1/connectors');
  if (!res.ok) throw new Error(`Failed to list connectors: ${res.status}`);
  const data = await res.json();
  return data.connectors || [];
}

export async function getConnector(id: string): Promise<ConnectorInfo> {
  const res = await apiFetch(`/v1/connectors/${encodeURIComponent(id)}`);
  if (!res.ok) throw new Error(`Failed to load the connector: ${res.status}`);
  return res.json();
}

/** The live tools agents get from a connector while it is connected. Asking
 *  can make the server contact the service once, so call it only when the
 *  tools are shown. */
export async function getConnectorTools(id: string): Promise<ConnectorTool[]> {
  const info = await getConnector(id);
  return info.tools ?? [];
}

/** Connect a connector. Choosing a folder (Obsidian, WhatsApp) or reading a
 *  private local source (iMessage, the Apple apps, iCloud Drive) needs the
 *  operator session: without it this fails with `operator_required` (see
 *  `operatorError`). */
export async function connectSource(id: string, req: ConnectRequest): Promise<ConnectResponse> {
  const sent = currentOperatorToken();
  const res = await apiFetch(`/v1/connectors/${encodeURIComponent(id)}/connect`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) {
    // Surface the backend's actionable detail (e.g. malformed Client ID /
    // Secret) instead of a bare status code so the UI can render it.
    throw operatorError(await readApiError(res, 'Couldn’t connect the connector'), sent);
  }
  return res.json();
}

const OAUTH_POPUP_FEATURES = 'width=600,height=700';

/** Ask the server for the provider's consent URL. A JSON POST rather than a
 *  navigation, so it carries the API key; the URL holds a single-use `state`
 *  that the server's callback checks. */
async function fetchOAuthConsentUrl(id: string, path: string): Promise<string> {
  // The server shows its sign-in result page in the language ALP is in.
  const res = await apiFetch(path, {
    method: 'POST',
    headers: { 'Accept-Language': document.documentElement.lang },
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `Couldn’t start the sign-in: ${res.status}`);
  }
  const { auth_url: authUrl } = (await res.json()) as { auth_url?: unknown };
  if (typeof authUrl !== 'string' || !authUrl) {
    throw new Error('The ALP server gave no sign-in address. Try again.');
  }
  return authUrl;
}

/** Run the server-side OAuth consent flow and resolve once the connector
 *  reports connected (or reject on timeout). Reused for any OAuth connector
 *  whose /connect returned `oauth_required` (issue #512).
 *
 *  The desktop app sends the user to the system browser. The browser opens
 *  an empty popup before the first await, so pop-up blockers still see the
 *  user's click, and points it at the consent URL once the server returns it. */
export async function startServerOAuth(id: string, oauthStartPath?: string): Promise<void> {
  const path = oauthStartPath || `/v1/connectors/${encodeURIComponent(id)}/oauth/start`;
  const desktop = isTauri();
  const popup = desktop ? null : window.open('about:blank', '_blank', OAUTH_POPUP_FEATURES);
  // The provider's pages must not reach back into ALP through `opener`.
  if (popup) popup.opener = null;

  let authUrl: string;
  try {
    authUrl = await fetchOAuthConsentUrl(id, path);
  } catch (e) {
    popup?.close();
    throw e;
  }

  if (desktop) {
    await openExternalUrl(authUrl);
  } else if (popup) {
    popup.location.href = authUrl;
  } else if (!window.open(authUrl, '_blank', `noopener,${OAUTH_POPUP_FEATURES}`)) {
    throw new Error('Allow pop-ups for ALP, then try connecting again.');
  }

  return new Promise((resolve, reject) => {
    const interval = setInterval(async () => {
      try {
        const info = await getConnector(id);
        if (info.connected) {
          clearInterval(interval);
          clearTimeout(timer);
          resolve();
        }
      } catch {
        // ignore transient polling errors
      }
    }, 2000);
    const timer = setTimeout(() => {
      clearInterval(interval);
      reject(new Error('Authorization timed out — please try again.'));
    }, 180000);
  });
}

export class ConnectorApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = 'ConnectorApiError';
  }
}

export async function disconnectSource(
  id: string,
  signal?: AbortSignal,
): Promise<void> {
  const res = await apiFetch(`/v1/connectors/${encodeURIComponent(id)}/disconnect`, {
    method: 'POST',
    signal,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new ConnectorApiError(
      err.detail || `Couldn’t disconnect the connector: ${res.status}`,
      res.status,
    );
  }
}

export interface DisconnectUntilCompleteOptions {
  signal?: AbortSignal;
  retryDelayMs?: number;
  onPending?: (message: string) => void;
}

function waitForDisconnectRetry(delayMs: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('Disconnect cancelled', 'AbortError'));
      return;
    }

    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', handleAbort);
      resolve();
    }, delayMs);
    const handleAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Disconnect cancelled', 'AbortError'));
    };
    signal?.addEventListener('abort', handleAbort, { once: true });
  });
}

/**
 * Finish a disconnect even when the backend first returns 409 while an active
 * sync is stopping. The server deliberately keeps credentials and indexed
 * data intact until that worker exits; retrying is what completes cleanup.
 */
export async function disconnectSourceUntilComplete(
  id: string,
  {
    signal,
    retryDelayMs = 1500,
    onPending,
  }: DisconnectUntilCompleteOptions = {},
): Promise<void> {
  while (true) {
    try {
      await disconnectSource(id, signal);
      return;
    } catch (err) {
      if (!(err instanceof ConnectorApiError) || err.status !== 409) {
        throw err;
      }
      onPending?.(err.message);
      await waitForDisconnectRetry(retryDelayMs, signal);
    }
  }
}

export async function getSyncStatus(id: string): Promise<SyncStatus> {
  const res = await apiFetch(`/v1/connectors/${encodeURIComponent(id)}/sync`);
  if (!res.ok) throw new Error(`Failed to load the sync status: ${res.status}`);
  return res.json();
}

/** Starts a background sync. The response says only whether it started;
 *  `getSyncStatus` reports what it indexed. */
export async function triggerSync(id: string): Promise<TriggerSyncResponse> {
  const res = await apiFetch(`/v1/connectors/${encodeURIComponent(id)}/sync`, {
    method: 'POST',
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || `Sync failed: ${res.status}`);
  }
  return res.json();
}
