import { describe, expect, it } from 'vitest';

import { findRunningToolCall, parseToolCallEnd, parseToolCallStart, serializeToolCallArguments } from './tool-call';

describe('serializeToolCallArguments', () => {
  it('preserves JSON strings', () => {
    expect(serializeToolCallArguments('{"query":"python"}')).toBe(
      '{"query":"python"}',
    );
  });

  it('serializes parsed argument objects', () => {
    expect(serializeToolCallArguments({ query: 'python' })).toBe(
      '{"query":"python"}',
    );
  });

  it('uses an empty string for missing arguments', () => {
    expect(serializeToolCallArguments(null)).toBe('');
    expect(serializeToolCallArguments(undefined)).toBe('');
  });
});

describe('tool call events', () => {
  it('reads the call id, the preview and the result', () => {
    expect(parseToolCallStart({ tool: 'web_search', call_id: 'c1', arguments: { q: 'x' }, effect: 'read' })).toEqual({
      tool: 'web_search', callId: 'c1', arguments: '{"q":"x"}',
    });
    expect(parseToolCallEnd({ tool: 'web_search', call_id: 'c1', success: true, latency: 12, result: 'ok' })).toEqual({
      tool: 'web_search', callId: 'c1', success: true, latency: 12, result: 'ok',
    });
  });

  it('reads an event without a call id, as the managed-agent stream sends it', () => {
    expect(parseToolCallStart({ tool: 't', arguments: '{}' })).toEqual({ tool: 't', callId: undefined, arguments: '{}' });
    expect(parseToolCallEnd({ tool: 't', success: false })).toEqual({
      tool: 't', callId: undefined, success: false, latency: undefined, result: undefined,
    });
  });

  it('ignores an event without a tool', () => {
    expect(parseToolCallStart({ call_id: 'c1' })).toBeNull();
    expect(parseToolCallEnd(null)).toBeNull();
  });
});

describe('findRunningToolCall', () => {
  const running = (tool: string, callId?: string) => ({ tool, callId, status: 'running' });

  // Regression: ends were matched by tool name, so with two parallel calls
  // of one tool the first end always closed the first call, whichever
  // call it belonged to.
  it('matches parallel calls of one tool by call_id', () => {
    const calls = [running('web_search', 'a'), running('web_search', 'b')];
    expect(findRunningToolCall(calls, { tool: 'web_search', callId: 'b' })).toBe(1);
    expect(findRunningToolCall(calls, { tool: 'web_search', callId: 'a' })).toBe(0);
  });

  it('skips a call that already finished', () => {
    const calls = [{ tool: 'web_search', callId: 'a', status: 'success' }, running('web_search', 'b')];
    expect(findRunningToolCall(calls, { tool: 'web_search', callId: 'a' })).toBe(-1);
  });

  it('falls back to the oldest running call of the tool without call ids', () => {
    const calls = [running('read'), running('web_search'), running('web_search')];
    expect(findRunningToolCall(calls, { tool: 'web_search' })).toBe(1);
    expect(findRunningToolCall(calls, { tool: 'missing' })).toBe(-1);
  });

  it('matches an end with a call_id to a start that had none', () => {
    expect(findRunningToolCall([running('t')], { tool: 't', callId: 'c9' })).toBe(0);
  });

  it('never gives one call’s result to another call that has its own id', () => {
    expect(findRunningToolCall([running('t', 'c1')], { tool: 't', callId: 'c2' })).toBe(-1);
  });
});
