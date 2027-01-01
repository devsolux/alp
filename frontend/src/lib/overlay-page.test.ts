import { describe, expect, it, vi } from 'vitest';

// The desktop quick-chat panel is one self-contained page. Its script runs here
// against the few DOM features it uses.
import html from '../../src-tauri/src/overlay.html?raw';
import shell from '@/locales/shell.json';

const OPEN = '<script nonce="__CSP_NONCE__">';
const script = html.slice(html.indexOf(OPEN) + OPEN.length, html.lastIndexOf('</script>'));

type Listener = (event: Record<string, unknown>) => void;

class FakeNode {
  childNodes: FakeNode[] = [];
  className = '';
  label = '';
  title = '';
  placeholder = '';
  attributes: Record<string, string> = {};
  private text = '';
  private current = '';
  private listeners: Record<string, Listener[]> = {};

  constructor(readonly tagName: string) {}

  get options(): FakeNode[] {
    return this.childNodes.flatMap((node) => (node.tagName === 'option' ? [node] : node.options));
  }
  get value(): string {
    return this.tagName === 'model-select' ? this.current || this.options[0]?.value || '' : this.current;
  }
  set value(next: string) {
    this.current = next;
  }
  get firstChild(): FakeNode | undefined {
    return this.childNodes[0];
  }
  get textContent(): string {
    return this.text + this.childNodes.map((node) => node.textContent).join('');
  }
  set textContent(next: string) {
    this.text = next;
    this.childNodes = [];
  }
  appendChild(node: FakeNode): FakeNode {
    this.childNodes.push(...(node.tagName === '#fragment' ? node.childNodes : [node]));
    return node;
  }
  removeChild(node: FakeNode): void {
    this.childNodes = this.childNodes.filter((child) => child !== node);
  }
  addEventListener(type: string, listener: Listener): void {
    (this.listeners[type] ??= []).push(listener);
  }
  fire(type: string, init: Record<string, unknown> = {}): void {
    for (const listener of this.listeners[type] ?? []) listener({ preventDefault() {}, target: this, ...init });
  }
  querySelector(selector: string): FakeNode | null {
    const value = /^option\[value="(.*)"\]$/.exec(selector)?.[1];
    if (value !== undefined) return this.options.find((option) => option.value === value) ?? null;
    return this.childNodes.find((node) => node.className === selector.slice(1)) ?? null;
  }
  closest(): null {
    return null;
  }
  setAttribute(name: string, value: string): void {
    this.attributes[name] = value;
  }
  focus(): void {}
}

interface Body {
  model: string;
  messages: { role: string; content: string }[];
}

const encode = (content: string) =>
  new TextEncoder().encode(`data: ${JSON.stringify({ choices: [{ delta: { content } }] })}\n\n`);
const answer = (...parts: string[]) => ({
  ok: true,
  body: new ReadableStream({
    start(controller) {
      parts.forEach((part) => controller.enqueue(encode(part)));
      controller.close();
    },
  }),
});

function openPanel({ saved = '', models = ['llama3.3'], chat }: {
  saved?: string;
  models?: string[];
  chat: (body: Body, signal: AbortSignal) => unknown;
}) {
  const server = { up: true };
  const requests: Body[] = [];
  const posts: string[] = [];
  const nodes: Record<string, FakeNode> = {};
  const listeners: Record<string, Listener[]> = {};
  const document = {
    documentElement: { lang: 'en', dir: 'ltr' },
    createElement: (tag: string) => new FakeNode(tag),
    createDocumentFragment: () => new FakeNode('#fragment'),
    createTextNode: (text: string) => Object.assign(new FakeNode('#text'), { textContent: text }),
    addEventListener() {},
    getElementById(id: string) {
      if (!nodes[id]) {
        nodes[id] = new FakeNode(id);
        if (id === 'saved-data') nodes[id].textContent = saved;
        Object.assign(nodes[id], { content: { cloneNode: () => new FakeNode('svg') } });
      }
      return nodes[id];
    },
  };
  const json = (value: unknown) => ({ ok: true, json: async () => value });
  const globals = {
    document,
    window: {
      addEventListener: (type: string, listener: Listener) => (listeners[type] ??= []).push(listener),
      webkit: { messageHandlers: { overlay: { postMessage: (message: string) => posts.push(message) } } },
    },
    fetch: async (url: string, init?: { body: string; signal: AbortSignal }) => {
      if (!server.up) throw new TypeError('Load failed');
      if (url === '/v1/models') return json({ data: models.map((id) => ({ id })) });
      if (url === '/v1/cloud/models') return json({ providers: [] });
      const body = JSON.parse(init!.body) as Body;
      requests.push(body);
      return chat(body, init!.signal);
    },
    CSS: { escape: (text: string) => text },
    requestAnimationFrame: (callback: () => void) => setTimeout(callback, 0),
  };
  let setLanguage!: (language: object) => void;
  const start = () => {
    setLanguage = new Function(...Object.keys(globals), `${script}\nreturn setLanguage;`)(...Object.values(globals));
  };
  return {
    server,
    requests,
    nodes,
    root: document.documentElement,
    start,
    speak: (id: keyof typeof shell) => {
      const { lang, dir, overlay: texts } = shell[id];
      setLanguage({ lang, dir, texts });
    },
    focus: () => listeners.focus.forEach((listener) => listener({})),
    ask: (text: string) => {
      nodes.input.value = text;
      nodes['send-btn'].fire('click');
    },
    saved: () => JSON.parse(posts.filter((post) => post.startsWith('save:')).pop()!.slice(5)) as {
      id: string;
      messages: { role: string; content: string }[];
    },
  };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 15));
const contents = (messages: { content: string }[]) => messages.map((message) => message.content);

describe('quick-chat panel', () => {
  it('lists the models once a server that started after the page answers', async () => {
    vi.useFakeTimers();
    try {
      const panel = openPanel({ chat: () => answer('Hi') });
      panel.server.up = false;
      panel.start();
      await vi.advanceTimersByTimeAsync(5000);
      expect(panel.nodes['model-select'].options.filter((option) => option.value)).toEqual([]);

      panel.server.up = true;
      await vi.advanceTimersByTimeAsync(2000);
      expect(panel.nodes['model-select'].options.map((option) => option.value)).toEqual(['llama3.3']);

      panel.ask('hello');
      await vi.advanceTimersByTimeAsync(50);
      expect(panel.requests[0].model).toBe('llama3.3');
    } finally {
      vi.useRealTimers();
    }
  });

  it('loads the list before the first question instead of guessing a model', async () => {
    const panel = openPanel({ chat: () => answer('Hi') });
    panel.server.up = false;
    panel.start();
    await settle();
    panel.server.up = true;
    panel.ask('hello');
    await settle();
    expect(panel.requests.map((request) => request.model)).toEqual(['llama3.3']);
  });

  it('restores the model of the saved chat and keeps a chosen one when shown again', async () => {
    const saved = JSON.stringify({ id: 'ov1', model: 'second', messages: [{ role: 'user', content: 'q' }] });
    const panel = openPanel({ saved, models: ['first', 'second', 'third'], chat: () => answer('Hi') });
    panel.start();
    await settle();
    expect(panel.nodes['model-select'].value).toBe('second');

    panel.nodes['model-select'].value = 'third';
    panel.nodes['model-select'].fire('change');
    panel.focus();
    await settle();
    expect(panel.nodes['model-select'].value).toBe('third');
  });

  it('keeps an answer out of the chat started while it streamed', async () => {
    let stream!: ReadableStreamDefaultController;
    let signal!: AbortSignal;
    const panel = openPanel({
      chat: (_body, requestSignal) => {
        signal = requestSignal;
        return { ok: true, body: new ReadableStream({ start(controller) { stream = controller; } }) };
      },
    });
    panel.start();
    await settle();
    panel.ask('draft a letter about my salary');
    await settle();
    stream.enqueue(encode('Dear boss'));
    await settle();

    panel.nodes['new-btn'].fire('click');
    expect(signal.aborted).toBe(true);
    stream.close();
    await settle();
    expect(panel.saved().messages).toEqual([]);

    panel.ask('hi');
    await settle();
    expect(contents(panel.requests[1].messages)).toEqual(['hi']);
  });

  it('shows a failure without saving it or sending it as context', async () => {
    let fail = true;
    const panel = openPanel({ chat: () => (fail ? { ok: false, status: 500 } : answer('Hi')) });
    panel.start();
    await settle();
    panel.ask('one');
    await settle();
    expect(panel.nodes.messages.textContent).toContain('Couldn’t get a response.');
    expect(contents(panel.saved().messages)).toEqual(['one']);

    fail = false;
    panel.ask('two');
    await settle();
    expect(contents(panel.requests[1].messages)).toEqual(['one', 'two']);
  });

  it('keeps the part of an answer that arrived before the connection broke', async () => {
    let stream!: ReadableStreamDefaultController;
    const panel = openPanel({
      chat: () => ({ ok: true, body: new ReadableStream({ start(controller) { stream = controller; } }) }),
    });
    panel.start();
    await settle();
    panel.ask('one');
    await settle();
    stream.enqueue(encode('The first half'));
    await settle();
    stream.error(new TypeError('connection lost'));
    await settle();

    expect(contents(panel.saved().messages)).toEqual(['one', 'The first half']);
    expect(panel.nodes.messages.textContent).toContain('The first halfCouldn’t get a response.');
  });

  it.each([{ isComposing: true }, { isComposing: false, keyCode: 229 }])(
    'leaves Enter to an input method that is composing (%j)',
    async (composing) => {
      const panel = openPanel({ chat: () => answer('Hi') });
      panel.start();
      await settle();
      panel.nodes.input.value = '東京';

      panel.nodes.input.fire('keydown', { key: 'Enter', ...composing });
      await settle();
      expect(panel.requests).toEqual([]);

      panel.nodes.input.fire('keydown', { key: 'Enter', isComposing: false, keyCode: 13 });
      await settle();
      expect(contents(panel.requests[0].messages)).toEqual(['東京']);
    },
  );

  it('follows the interface language, also while it answers and when it fails', async () => {
    let stream!: ReadableStreamDefaultController;
    const panel = openPanel({
      chat: () => ({ ok: true, body: new ReadableStream({ start(controller) { stream = controller; } }) }),
    });
    panel.start();
    await settle();
    const send = panel.nodes['send-btn'];

    panel.speak('de');
    expect(panel.root).toEqual({ lang: 'de', dir: 'ltr' });
    expect(panel.nodes.input.placeholder).toBe(shell.de.overlay.placeholder);
    expect(panel.nodes['new-btn'].title).toBe(shell.de.overlay.newChat);
    expect(panel.nodes['model-select'].childNodes[0].label).toBe(shell.de.overlay.local);
    expect(send.attributes['aria-label']).toBe(shell.de.overlay.send);

    panel.nodes.input.value = 'kept while the language changes';
    panel.speak('ar');
    expect(panel.root).toEqual({ lang: 'ar', dir: 'rtl' });
    expect(panel.nodes.input.value).toBe('kept while the language changes');

    panel.ask('one');
    await settle();
    expect(send.title).toBe(shell.ar.overlay.stop);
    stream.error(new TypeError('connection lost'));
    await settle();
    expect(send.title).toBe(shell.ar.overlay.send);
    expect(panel.nodes.messages.textContent).toContain(shell.ar.overlay.failed);
  });
});
