import type { ServerResponse } from 'node:http';
import type { Socket } from 'node:net';
import type { ProxyOptions } from 'vite';

/**
 * The dev server's proxy to the ALP API server.
 *
 * When the API isn't listening (it is still starting, or it was stopped),
 * Vite's own proxy logs a full stack trace for every request and answers
 * with an empty 502. A page that polls `/health` and opens a WebSocket fills
 * the terminal within seconds. This proxy logs one line per outage instead,
 * answers 503 with a JSON `detail` that the web UI shows, and logs again when
 * the API answers.
 */

/** Error codes that mean nothing is accepting connections at the target. */
const UNREACHABLE_CODES = new Set([
  'ECONNREFUSED',
  'ECONNRESET',
  'EHOSTUNREACH',
  'ENETUNREACH',
  'ENOTFOUND',
  'ETIMEDOUT',
  'EAI_AGAIN',
]);

export const API_UNAVAILABLE_DETAIL =
  'The ALP API server is not running yet. Start it with ./dev.sh server, then try again.';

export interface ProxyLog {
  warn(message: string): void;
  info(message: string): void;
}

type ProxyError = Error & { code?: string; errors?: Array<{ code?: string }> };

/**
 * The connection error code. Node reports a refused `localhost` connection
 * as an AggregateError with one error per address it tried.
 */
export function proxyErrorCode(err: ProxyError): string | undefined {
  return err.code ?? err.errors?.find((inner) => inner.code)?.code;
}

/** Whether the API was reachable at the last request, shared by every proxied path. */
export function createApiProxyState(target: string, log: ProxyLog = console) {
  let down = false;
  return {
    /** A request failed. Logs once per outage for a down server, every time otherwise. */
    failed(err: ProxyError, url: string | undefined) {
      const code = proxyErrorCode(err);
      if (!code || !UNREACHABLE_CODES.has(code)) {
        log.warn(`[alp] Proxy error for ${url ?? 'a request'}: ${err.message}`);
        return;
      }
      if (down) return;
      down = true;
      log.warn(
        `[alp] The ALP API server at ${target} is not answering (${code}). ` +
          'Start it with ./dev.sh server. The web UI reconnects when it is up.',
      );
    },
    /** A request reached the API. */
    answered() {
      if (!down) return;
      down = false;
      log.info(`[alp] The ALP API server at ${target} is answering again.`);
    },
    get down() {
      return down;
    },
  };
}

export type ApiProxyState = ReturnType<typeof createApiProxyState>;

const isResponse = (value: unknown): value is ServerResponse =>
  typeof value === 'object' && value !== null && 'writeHead' in value;

/** Answers a request the proxy couldn't forward, or closes its socket. */
export function answerUnavailable(target: ServerResponse | Socket | undefined) {
  if (!target) return;
  if (!isResponse(target)) {
    target.destroy();
    return;
  }
  if (target.writableEnded) return;
  if (target.headersSent) {
    // A stream that was already answering: end it so the client sees the break.
    target.end();
    return;
  }
  target.writeHead(503, {
    'Content-Type': 'application/json',
    'Cache-Control': 'no-store',
    'Retry-After': '2',
  });
  target.end(JSON.stringify({ detail: API_UNAVAILABLE_DETAIL }));
}

/** Proxy options for one API path. */
export function apiProxy(target: string, state: ApiProxyState, { ws = false } = {}): ProxyOptions {
  return {
    target,
    changeOrigin: true,
    ws,
    configure(proxy) {
      proxy.on('proxyRes', () => state.answered());
      proxy.on('open', () => state.answered());
      // Vite adds its own `error` listener after `configure`, and every
      // listener runs, so a listener here can't stop its stack traces.
      // Handling the event in `emit` keeps errors away from Vite's logger;
      // every other event is emitted as usual.
      const emit = proxy.emit.bind(proxy);
      proxy.emit = ((event: string | symbol, ...args: unknown[]) => {
        if (event !== 'error') return emit(event, ...args);
        const [err, req, res] = args as [ProxyError, { url?: string } | undefined, ServerResponse | Socket | undefined];
        state.failed(err, req?.url);
        answerUnavailable(res);
        return true;
      }) as typeof proxy.emit;
    },
  };
}
