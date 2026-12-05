import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { ErrorFallback } from './ErrorBoundary';

describe('ErrorFallback', () => {
  it('offers Try Again and Reload ALP and shows the error in a selectable block', () => {
    const html = renderToStaticMarkup(
      <ErrorFallback error={new Error('Cannot read properties of undefined')} onRetry={vi.fn()} onReload={vi.fn()} />,
    );

    expect(html).toContain('Try Again');
    expect(html).toContain('Reload ALP');
    expect(html).toMatch(/<pre [^>]*class="[^"]*font-mono[^"]*select-text[^"]*"[^>]*>Cannot read properties of undefined<\/pre>/);
    expect(html).toContain('role="alert"');
    expect(html).not.toMatch(/rgba?\(|#[0-9a-fA-F]{3,8}\b/);
  });

  it('still explains itself when the error has no message', () => {
    const html = renderToStaticMarkup(<ErrorFallback error={null} onRetry={vi.fn()} />);

    expect(html).toContain('No error message was provided.');
  });
});
