import { afterEach, describe, expect, it, vi } from 'vitest';

import { streamChat, streamResearch } from '@/lib/sse';
import type { SSEEvent } from '@/types';

function streamingResponse(chunks: string[]): Response {
  const encoder = new TextEncoder();
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(body, { headers: { 'Content-Type': 'text/event-stream' } });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('streamChat', () => {
  it('keeps tool events named when the event and data lines arrive in separate reads', async () => {
    const result = JSON.stringify({ tool: 'web_search', success: true, result: 'r'.repeat(100) });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamingResponse([
      'event: tool_call_start\n',
      'data: {"tool":"web_search","arguments":"{}"}\n\n',
      'event: tool_call_end\ndata: ',
      `${result.slice(0, 40)}`,
      `${result.slice(40)}\n\n`,
      'data: {"choices":[{"delta":{"content":"Hi"}}]}\r\n\r\n',
      'data: [DONE]\r\n\r\n',
      'data: {"ignored":true}\n\n',
    ])));

    const events: SSEEvent[] = [];
    for await (const event of streamChat({ model: 'm', messages: [], stream: true })) {
      events.push(event);
    }

    expect(events).toEqual([
      { event: 'tool_call_start', data: '{"tool":"web_search","arguments":"{}"}' },
      { event: 'tool_call_end', data: result },
      { event: undefined, data: '{"choices":[{"delta":{"content":"Hi"}}]}' },
    ]);
  });
});

describe('streamResearch', () => {
  it('parses events split across reads and stops at done', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamingResponse([
      'data: {"type":"synthesis","te',
      'xt":"a"}\n\ndata: not json\n\n',
      'data: {"type":"done"}\n\n',
      'data: {"type":"synthesis","text":"after done"}\n\n',
    ])));

    const events = [];
    for await (const event of streamResearch('q')) events.push(event);

    expect(events).toEqual([{ type: 'synthesis', text: 'a' }, { type: 'done' }]);
  });
});
