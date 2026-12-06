import { EventEmitter } from 'node:events';
import { describe, expect, it, vi } from 'vitest';
import {
  API_UNAVAILABLE_DETAIL,
  answerUnavailable,
  apiProxy,
  createApiProxyState,
  proxyErrorCode,
} from './vite-api-proxy';

const refused = () => Object.assign(new Error('connect ECONNREFUSED 127.0.0.1:8000'), { code: 'ECONNREFUSED' });

function fakeResponse() {
  return {
    headersSent: false,
    writableEnded: false,
    writeHead: vi.fn(),
    end: vi.fn(function (this: { writableEnded: boolean }) { this.writableEnded = true; }),
  };
}

describe('dev API proxy', () => {
  it('reads the code of a refused localhost connection', () => {
    const aggregate = Object.assign(new AggregateError([{ code: 'ECONNREFUSED' }], ''), {});
    expect(proxyErrorCode(aggregate)).toBe('ECONNREFUSED');
    expect(proxyErrorCode(refused())).toBe('ECONNREFUSED');
    expect(proxyErrorCode(new Error('other'))).toBeUndefined();
  });

  it('logs one line per outage and one when the server is back', () => {
    const log = { warn: vi.fn(), info: vi.fn() };
    const state = createApiProxyState('http://127.0.0.1:8000', log);

    state.failed(refused(), '/health');
    state.failed(refused(), '/v1/models');
    expect(log.warn).toHaveBeenCalledTimes(1);
    expect(log.warn.mock.calls[0][0]).toContain('http://127.0.0.1:8000');
    expect(log.warn.mock.calls[0][0]).not.toContain('\n');

    state.answered();
    state.answered();
    expect(log.info).toHaveBeenCalledTimes(1);

    state.failed(refused(), '/health');
    expect(log.warn).toHaveBeenCalledTimes(2);
  });

  it('reports other proxy errors with their request, without a stack trace', () => {
    const log = { warn: vi.fn(), info: vi.fn() };
    const state = createApiProxyState('http://127.0.0.1:8000', log);

    state.failed(new Error('Parse Error'), '/v1/chat/completions');
    state.failed(new Error('Parse Error'), '/v1/chat/completions');

    expect(log.warn).toHaveBeenCalledTimes(2);
    expect(log.warn.mock.calls[0][0]).toBe('[alp] Proxy error for /v1/chat/completions: Parse Error');
    expect(state.down).toBe(false);
  });

  it('answers 503 with a detail the web UI can show', () => {
    const res = fakeResponse();
    answerUnavailable(res as never);
    expect(res.writeHead).toHaveBeenCalledWith(503, expect.objectContaining({ 'Content-Type': 'application/json' }));
    expect(JSON.parse(res.end.mock.calls[0][0])).toEqual({ detail: API_UNAVAILABLE_DETAIL });
  });

  it('ends a response that had started streaming, and closes a WebSocket', () => {
    const streaming = { ...fakeResponse(), headersSent: true };
    answerUnavailable(streaming as never);
    expect(streaming.writeHead).not.toHaveBeenCalled();
    expect(streaming.end).toHaveBeenCalledWith();

    const socket = { destroy: vi.fn() };
    answerUnavailable(socket as never);
    expect(socket.destroy).toHaveBeenCalled();
  });

  it('keeps proxy errors away from listeners added after configure', () => {
    const log = { warn: vi.fn(), info: vi.fn() };
    const state = createApiProxyState('http://127.0.0.1:8000', log);
    const options = apiProxy('http://127.0.0.1:8000', state, { ws: true });
    expect(options).toMatchObject({ target: 'http://127.0.0.1:8000', changeOrigin: true, ws: true });

    const proxy = new EventEmitter();
    options.configure?.(proxy as never, options);
    const viteLogger = vi.fn();
    proxy.on('error', viteLogger);
    const proxyRes = vi.fn();
    proxy.on('proxyRes', proxyRes);

    const res = fakeResponse();
    expect(proxy.emit('error', refused(), { url: '/health' }, res)).toBe(true);
    expect(viteLogger).not.toHaveBeenCalled();
    expect(res.writeHead).toHaveBeenCalledWith(503, expect.anything());
    expect(state.down).toBe(true);

    proxy.emit('proxyRes', {}, {}, {});
    expect(proxyRes).toHaveBeenCalled();
    expect(state.down).toBe(false);
  });
});
