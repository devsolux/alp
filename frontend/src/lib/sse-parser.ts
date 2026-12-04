// ---------------------------------------------------------------------------
// text/event-stream parsing shared by every streaming client.
// ---------------------------------------------------------------------------
//
// Follows the WHATWG "event stream interpretation" rules: an event is the
// group of fields up to a blank line, `data:` lines join with "\n", lines end
// in LF, CRLF or CR, and `:` starts a comment. Network reads split the stream
// anywhere -- between `event:` and its `data:` line, inside a CRLF pair or
// inside a multi-byte UTF-8 character -- so all state lives across reads.

export interface SseMessage {
  /** The `event:` field, or undefined for an unnamed (default) event. */
  event?: string;
  data: string;
}

const LINE_BREAK = /\r\n|\r|\n/;

/** Incremental parser: feed decoded text in any pieces, get finished events. */
export class SseParser {
  private buffer = '';
  private eventType = '';
  private dataLines: string[] = [];

  /** Adds text and returns the events it completed. */
  push(text: string): SseMessage[] {
    const out: SseMessage[] = [];
    let pending = this.buffer + text;
    // A trailing CR may be the first half of a CRLF split across reads; keep
    // it until the next piece shows whether a LF follows.
    let heldCR = '';
    if (pending.endsWith('\r')) {
      heldCR = '\r';
      pending = pending.slice(0, -1);
    }
    const lines = pending.split(LINE_BREAK);
    this.buffer = (lines.pop() ?? '') + heldCR;
    for (const line of lines) this.processLine(line, out);
    return out;
  }

  /** Ends the stream: processes a final unterminated line and pending event. */
  finish(): SseMessage[] {
    const out: SseMessage[] = [];
    const rest = this.buffer;
    this.buffer = '';
    if (rest) {
      for (const line of rest.split(LINE_BREAK)) this.processLine(line, out);
    }
    this.dispatch(out);
    return out;
  }

  private processLine(line: string, out: SseMessage[]): void {
    if (line === '') {
      this.dispatch(out);
      return;
    }
    if (line.startsWith(':')) return;
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') this.eventType = value;
    else if (field === 'data') this.dataLines.push(value);
    // `id` and `retry` only matter to EventSource reconnection, which these
    // fetch-based streams do not do.
  }

  private dispatch(out: SseMessage[]): void {
    if (this.dataLines.length > 0) {
      out.push({ event: this.eventType || undefined, data: this.dataLines.join('\n') });
    }
    this.dataLines = [];
    this.eventType = '';
  }
}

/**
 * Reads a response body as server-sent events. Stopping early (a `break` in
 * the consumer, or an error) cancels the body so the connection closes.
 */
export async function* readSseStream(
  body: ReadableStream<Uint8Array>,
): AsyncGenerator<SseMessage> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const parser = new SseParser();
  let complete = false;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      yield* parser.push(decoder.decode(value, { stream: true }));
    }
    yield* parser.push(decoder.decode());
    yield* parser.finish();
    complete = true;
  } finally {
    if (!complete) reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
