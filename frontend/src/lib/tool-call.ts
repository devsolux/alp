import type { ToolCallInfo } from '../types';

/** Convert tool-call arguments from API or persisted data into display-safe text. */
export function serializeToolCallArguments(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value == null) return '';

  try {
    return JSON.stringify(value) ?? String(value);
  } catch {
    return String(value);
  }
}

/** A `tool_call_start` stream event. `arguments` is the server's redacted preview. */
export interface ToolCallStart {
  tool: string;
  callId?: string;
  arguments: string;
}

/** A `tool_call_end` stream event. `latency` is in milliseconds. */
export interface ToolCallEnd {
  tool: string;
  callId?: string;
  success: boolean;
  latency?: number;
  result?: string;
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null;

const callIdOf = (data: Record<string, unknown>): string | undefined =>
  typeof data.call_id === 'string' && data.call_id ? data.call_id : undefined;

/** The `tool_call_start` payload, or null when it is not one. */
export function parseToolCallStart(value: unknown): ToolCallStart | null {
  const data = asRecord(value);
  if (!data || typeof data.tool !== 'string' || !data.tool) return null;
  return { tool: data.tool, callId: callIdOf(data), arguments: serializeToolCallArguments(data.arguments) };
}

/** The `tool_call_end` payload, or null when it is not one. */
export function parseToolCallEnd(value: unknown): ToolCallEnd | null {
  const data = asRecord(value);
  if (!data || typeof data.tool !== 'string' || !data.tool) return null;
  return {
    tool: data.tool,
    callId: callIdOf(data),
    success: data.success === true,
    latency: typeof data.latency === 'number' && Number.isFinite(data.latency) ? data.latency : undefined,
    result: typeof data.result === 'string' ? data.result : data.result == null ? undefined : serializeToolCallArguments(data.result),
  };
}

/**
 * The index of the running call that `end` finishes, or -1. A stream that
 * sends `call_id` is matched on it, so parallel calls of one tool each get
 * their own result. Streams without it (the managed-agent stream) run tools
 * one at a time, so the oldest running call of that tool is the one.
 */
export function findRunningToolCall(
  calls: ReadonlyArray<{ tool: string; callId?: string; status: string }>,
  end: { tool: string; callId?: string },
): number {
  if (end.callId) {
    const exact = calls.findIndex((call) => call.status === 'running' && call.callId === end.callId);
    if (exact !== -1) return exact;
    return calls.findIndex((call) => call.status === 'running' && !call.callId && call.tool === end.tool);
  }
  return calls.findIndex((call) => call.status === 'running' && call.tool === end.tool);
}

/** The calls of a run that is over. One that never reported its end has failed, not "running" forever. */
export function endRunningToolCalls(calls: readonly ToolCallInfo[]): ToolCallInfo[] {
  return calls.map((call) => (call.status === 'running' ? { ...call, status: 'error' } : call));
}
