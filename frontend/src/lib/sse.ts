import type { ResearchEvent, SSEEvent } from '../types';
import { getBase, authHeaders } from './api';
import { timeZoneHeaders } from './timezone';
import { readSseStream } from '@/lib/sse-parser';

/** An answer stream that ended without the server's end marker: the server or the connection went away. */
export const CONNECTION_LOST = 'The connection to the ALP server was lost.';

export interface ChatRequest {
  model: string;
  messages: Array<{ role: string; content: string }>;
  stream: true;
  temperature?: number;
  max_tokens?: number;
}

export async function* streamChat(
  request: ChatRequest,
  signal?: AbortSignal,
): AsyncGenerator<SSEEvent> {
  const base = getBase();
  const response = await fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json', ...timeZoneHeaders() }),
    body: JSON.stringify(request),
    signal,
  });

  if (!response.ok) {
    throw new Error(`Chat request failed: ${response.status}`);
  }

  if (!response.body) {
    throw new Error('Chat response has no body');
  }

  for await (const message of readSseStream(response.body)) {
    if (message.data === '[DONE]') return;
    yield message;
  }
  throw new Error(CONNECTION_LOST);
}

export async function* streamResearch(
  query: string,
  model?: string,
  signal?: AbortSignal,
): AsyncGenerator<ResearchEvent> {
  // /api/research is mounted at the server root — strip any trailing /v1
  // from the base so configurations like "http://host:8000/v1" still resolve.
  const base = getBase().replace(/\/v1\/?$/, '');
  const response = await fetch(`${base}/api/research`, {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ query, ...(model ? { model } : {}) }),
    signal,
  });

  if (!response.ok) {
    throw new Error(`Research request failed: ${response.status}`);
  }

  if (!response.body) {
    throw new Error('Research response has no body');
  }

  for await (const { data } of readSseStream(response.body)) {
    if (data === '[DONE]') return;
    let parsed: ResearchEvent;
    try {
      parsed = JSON.parse(data) as ResearchEvent;
    } catch {
      continue; // skip malformed chunks
    }
    yield parsed;
    if (parsed.type === 'done') return;
  }
  throw new Error(CONNECTION_LOST);
}
