import { describe, expect, it } from 'vitest';

import { readSseStream, SseParser, type SseMessage } from '@/lib/sse-parser';

function feed(pieces: string[]): SseMessage[] {
  const parser = new SseParser();
  const out: SseMessage[] = [];
  for (const piece of pieces) out.push(...parser.push(piece));
  out.push(...parser.finish());
  return out;
}

function bodyOf(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(chunk);
      controller.close();
    },
  });
}

async function collect(stream: AsyncIterable<SseMessage>): Promise<SseMessage[]> {
  const out: SseMessage[] = [];
  for await (const message of stream) out.push(message);
  return out;
}

describe('SseParser', () => {
  it('keeps the event name when its data line arrives in a later read', () => {
    const payload = JSON.stringify({ tool: 'web_search', result: 'x'.repeat(64) });

    expect(feed(['event: tool_call_end\n', `data: ${payload}\n\n`])).toEqual([
      { event: 'tool_call_end', data: payload },
    ]);
    expect(feed(['event: tool_call_end\ndata: {"tool":', '"web_search"}\n', '\n'])).toEqual([
      { event: 'tool_call_end', data: '{"tool":"web_search"}' },
    ]);
  });

  it('does not carry an event name over to the next unnamed event', () => {
    expect(feed(['event: tool_call_start\ndata: {}\n\n', 'data: {"choices":[]}\n\n'])).toEqual([
      { event: 'tool_call_start', data: '{}' },
      { event: undefined, data: '{"choices":[]}' },
    ]);
  });

  it('accepts CRLF and CR line endings, even when a CRLF is split across reads', () => {
    expect(feed(['event: done\r', '\ndata: [DONE]\r\n\r\n'])).toEqual([
      { event: 'done', data: '[DONE]' },
    ]);
    expect(feed(['data: a\r\r'])).toEqual([{ event: undefined, data: 'a' }]);
  });

  it('joins multi-line data and ignores comments and unknown fields', () => {
    expect(feed([': keep-alive\n', 'id: 7\ndata: line one\ndata:line two\n\n'])).toEqual([
      { event: undefined, data: 'line one\nline two' },
    ]);
  });

  it('dispatches a final event the server did not terminate with a blank line', () => {
    expect(feed(['data: {"a":1}\n', 'data: tail'])).toEqual([
      { event: undefined, data: '{"a":1}\ntail' },
    ]);
  });
});

describe('readSseStream', () => {
  it('decodes multi-byte UTF-8 characters split across reads', async () => {
    const bytes = new TextEncoder().encode('data: {"text":"héllo 👋"}\n\n');
    const split = bytes.indexOf(0xf0) + 2; // inside the 4-byte emoji
    const messages = await collect(
      readSseStream(bodyOf([bytes.slice(0, 10), bytes.slice(10, split), bytes.slice(split)])),
    );

    expect(messages).toEqual([{ event: undefined, data: '{"text":"héllo 👋"}' }]);
  });

  it('cancels the response body when the consumer stops early', async () => {
    let cancelled = false;
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        controller.enqueue(encoder.encode('data: chunk\n\n'));
      },
      cancel() {
        cancelled = true;
      },
    });

    for await (const message of readSseStream(body)) {
      expect(message.data).toBe('chunk');
      break;
    }

    expect(cancelled).toBe(true);
  });
});
