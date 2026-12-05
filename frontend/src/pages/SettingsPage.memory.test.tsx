import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/store', () => ({ useAppStore: vi.fn() }));

import { MemoryConfigRows, MemoryStatusRow } from './SettingsPage';

describe('Settings memory status', () => {
  it('shows the failure detail and a Retry action, then the recovered count', () => {
    const onRetry = vi.fn();
    const failed = renderToStaticMarkup(
      <MemoryStatusRow
        status={{ kind: 'error', message: 'Missing Authorization header (HTTP 401)' }}
        onRetry={onRetry}
      />,
    );
    const recovered = renderToStaticMarkup(
      <MemoryStatusRow
        status={{ kind: 'ready', stats: { backend: 'sqlite', entries: 3 } }}
        onRetry={onRetry}
      />,
    );

    expect(failed).toContain('Missing Authorization header (HTTP 401)');
    expect(failed).toContain('Retry');
    expect(failed).toContain('Unavailable');
    expect(failed).not.toContain('Unable to reach memory service');
    expect(recovered).toContain('sqlite backend — 3 entries');
    expect(recovered).not.toContain('Retry');
    expect(recovered).not.toContain('Missing Authorization header');
  });

  it('does not present an unconfigured backend as connected', () => {
    const html = renderToStaticMarkup(
      <MemoryStatusRow
        status={{ kind: 'ready', stats: { backend: 'none', entries: 0, status: 'not_configured' } }}
        onRetry={vi.fn()}
      />,
    );

    expect(html).toContain('Memory is not configured');
    expect(html).toContain('Not configured');
    expect(html).not.toContain('0 entries');
  });
});

describe('Settings memory context', () => {
  const config = {
    backend_type: 'sqlite',
    available: true,
    detail: null,
    context_from_memory: false,
    context_top_k: 7,
    context_min_score: 0.25,
    context_max_tokens: 1024,
  };

  // Regression: these were sliders and a switch that only wrote to
  // localStorage, which nothing read. They now show what the server uses.
  it('shows the server values without controls that change nothing', () => {
    const html = renderToStaticMarkup(
      <MemoryConfigRows status={{ kind: 'ready', config }} onRetry={vi.fn()} />,
    );

    expect(html).toMatch(/>Memory context<.*>Off</);
    expect(html).toMatch(/>Results added<.*>7</);
    expect(html).toMatch(/>Minimum relevance<.*>0\.25</);
    expect(html).toMatch(/>Max context tokens<.*>1024</);
    expect(html).not.toMatch(/<(input|select)\b|role="switch"/);
  });

  it('shows the failure detail and a Retry action', () => {
    const html = renderToStaticMarkup(
      <MemoryConfigRows
        status={{ kind: 'error', message: 'Memory settings request failed (HTTP 500)' }}
        onRetry={vi.fn()}
      />,
    );

    expect(html).toContain('Memory settings request failed (HTTP 500)');
    expect(html).toContain('Unavailable');
    expect(html).toContain('Retry');
  });

  it('says it is checking while the request runs', () => {
    const html = renderToStaticMarkup(
      <MemoryConfigRows status={{ kind: 'loading' }} onRetry={vi.fn()} />,
    );
    expect(html.match(/Checking…/g)).toHaveLength(4);
  });
});
