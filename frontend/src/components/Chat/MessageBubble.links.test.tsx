import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('./SpeakMessageButton', () => ({ SpeakMessageButton: () => null }));
vi.mock('./XRayFooter', () => ({ XRayFooter: () => null }));

import { MessageBubble } from './MessageBubble';
import type { ChatMessage } from '@/types';

function render(message: Partial<ChatMessage>) {
  return renderToStaticMarkup(
    <MessageBubble message={{ id: 'm1', timestamp: 0, role: 'assistant', ...message } as ChatMessage} />,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe('links in assistant markdown', () => {
  it('opens web links in a new browsing context without an opener', () => {
    const html = render({ content: 'See [the docs](https://example.com/docs).' });

    expect(html).toContain(
      '<a href="https://example.com/docs" target="_blank" rel="noopener noreferrer">the docs</a>',
    );
  });

  it('gives research citation pills the same treatment', () => {
    const html = render({
      content: 'Sourced claim [1].',
      researchSources: [{ ref: 1, url: 'https://mail.example.com/msg/1', title: 'Mail' }] as ChatMessage['researchSources'],
    });

    const pill = html.match(/<a [^>]*class="research-citation"[^>]*>/)?.[0] ?? '';
    expect(pill).toContain('href="https://mail.example.com/msg/1"');
    expect(pill).toContain('target="_blank"');
    expect(pill).toContain('rel="noopener noreferrer"');
  });

  it('drops script URLs and leaves in-page footnote links alone', () => {
    const html = render({ content: '[x](javascript:alert(1)) text[^1]\n\n[^1]: note' });

    expect(html).not.toContain('javascript:');
    const footnote = html.match(/<a [^>]*href="#user-content-fn-1"[^>]*>/)?.[0] ?? '';
    expect(footnote).not.toBe('');
    expect(footnote).not.toContain('target=');
  });

  // ExternalLink opens the page, or refuses it. The shell plugin must not get a second say.
  it('leaves the shell plugin no link or citation pill to open in the desktop app', () => {
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const html = render({
      content: 'See [the docs](https://bank.example@evil.example/) [1].',
      researchSources: [{ ref: 1, url: 'https://mail.example.com/msg/1', title: 'Mail' }] as ChatMessage['researchSources'],
    });

    expect(html.match(/<a /g)).toHaveLength(2);
    expect(html).not.toContain('target="_blank"');
  });
});

describe('images in assistant markdown', () => {
  it.each([
    'https://other.example/p.png?q=chat-text',
    '//other.example/p.png',
    'http://127.0.0.1:9/p.png',
  ])('shows the text of %s instead of requesting it', (src) => {
    const html = render({ content: `Done. ![chart](${src})` });

    expect(html).not.toContain('<img');
    expect(html).toContain('[chart]');
    expect(html).toContain(`title="${src}"`);
  });

  it('keeps an image ALP serves itself', () => {
    expect(render({ content: '![chart](/v1/files/chart.png)' })).toContain(
      '<img src="/v1/files/chart.png" alt="chart"/>',
    );
  });
});
