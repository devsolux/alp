import { afterEach, describe, expect, it, vi } from 'vitest';

import { CONNECTION_LOST, streamChat, streamResearch } from '@/lib/sse';
import { parseApprovalDecision, parseApprovalRequired } from '@/lib/approvals';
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
  it('carries approval requests and decisions to the chat as named events', async () => {
    const required = {
      approval_id: 'ap1',
      tool: 'gmail_send',
      target: 'connector:gmail/send',
      effect: { effect: 'send', source: 'connector', service: 'gmail' },
      reason: 'Sends an email for you',
      description: 'Run gmail_send',
      preview: { to: 'bob@example.com', body: '[redacted]' },
      expires_at: '2026-12-08T10:05:00.123456+00:00',
      timeout_seconds: 300,
      run_id: 'run-1',
      root_run_id: 'run-1',
    };
    const encoded = JSON.stringify(required);
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamingResponse([
      'event: tool_call_start\ndata: {"tool":"gmail_send","call_id":"c1","arguments":"{}","effect":"send"}\n\n',
      `event: approval_required\ndata: ${encoded.slice(0, 50)}`,
      `${encoded.slice(50)}\n\n`,
      'event: approval_decision\ndata: {"approval_id":"ap1","tool":"gmail_send","status":"executed"}\n\n',
      'data: [DONE]\n\n',
    ])));

    const events: SSEEvent[] = [];
    for await (const event of streamChat({ model: 'm', messages: [], stream: true })) events.push(event);

    expect(events.map((e) => e.event)).toEqual(['tool_call_start', 'approval_required', 'approval_decision']);
    const received = Date.parse('2026-12-08T10:00:00Z');
    expect(parseApprovalRequired(JSON.parse(events[1].data), received)).toMatchObject({
      id: 'ap1',
      tool: 'gmail_send',
      effect: 'send',
      preview: { to: 'bob@example.com', body: '[redacted]' },
      deadline: Date.parse('2026-12-08T10:05:00.123Z'),
      status: 'pending',
    });
    expect(parseApprovalDecision(JSON.parse(events[2].data))).toEqual({ approvalId: 'ap1', tool: 'gmail_send', status: 'executed' });
  });
});

describe('a stream that ends before the server said it was done', () => {
  it.each<[string, string, () => AsyncGenerator<unknown>]>([
    ['chat', 'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n', () => streamChat({ model: 'm', messages: [], stream: true })],
    ['research', 'data: {"type":"synthesis","text":"Hi"}\n\n', () => streamResearch('q')],
  ])('hands over what arrived, then reports the lost connection (%s)', async (_label, part, stream) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamingResponse([part])));
    const received: unknown[] = [];

    await expect((async () => {
      for await (const event of stream()) received.push(event);
    })()).rejects.toThrow(CONNECTION_LOST);
    expect(received).toHaveLength(1);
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
