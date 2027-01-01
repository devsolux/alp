import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@/test/mount';

const toastError = vi.hoisted(() => vi.fn());
vi.mock('sonner', () => ({ toast: { error: toastError } }));
vi.mock('../../hooks/useSpeech', () => ({
  useSpeech: () => ({ state: 'idle', error: null, available: false, startRecording: vi.fn(), stopRecording: vi.fn() }),
}));

let stream: ReadableStreamDefaultController<Uint8Array>;
let saved: Map<string, string>;
let chatRequests: { messages: { content: string }[] }[];

beforeEach(() => {
  saved = new Map();
  chatRequests = [];
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => { saved.set(key, value); },
  });
  // The chat's server: a test writes the answer into `stream`, and Stop ends it as a browser does.
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (!/\/v1\/chat\/completions$|\/api\/research$/.test(url)) return new Response('{}', { status: 503 });
    chatRequests.push(JSON.parse(String(init?.body)));
    return new Response(new ReadableStream<Uint8Array>({
      start(controller) {
        stream = controller;
        init?.signal?.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')));
      },
    }));
  }));
  vi.resetModules();
});

afterEach(() => {
  vi.unstubAllGlobals();
  toastError.mockReset();
});

const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const send = async (...lines: string[]) => {
  stream.enqueue(new TextEncoder().encode(lines.map((line) => `${line}\n`).join('') + '\n'));
  await settle();
};
const text = (content: string) => `data: ${JSON.stringify({ choices: [{ delta: { content } }] })}`;
const enter = (native: { isComposing?: boolean; keyCode?: number } = {}) => ({
  key: 'Enter',
  shiftKey: false,
  preventDefault: vi.fn(),
  nativeEvent: { isComposing: false, keyCode: 13, ...native },
});

/** Opens the composer with a model chosen and types a question. */
async function compose({ deepResearch = false } = {}) {
  const { useAppStore } = await import('@/lib/store');
  const { InputArea } = await import('./InputArea');
  useAppStore.setState({ selectedModel: 'm', deepResearch });
  const composer = mount(<InputArea />);
  composer.get('textarea').props.onChange({ target: { value: 'What is new?' } });
  const press = async (native?: { isComposing?: boolean; keyCode?: number }) => {
    const event = enter(native);
    composer.get('textarea').props.onKeyDown(event);
    await settle();
    return event;
  };
  return { composer, press, app: () => useAppStore.getState(), answer: () => useAppStore.getState().messages.slice(-1)[0] };
}

const savedAnswer = () => {
  const { conversations, activeId } = JSON.parse(saved.get('alp-conversations')!);
  return conversations[activeId].messages.at(-1);
};

describe('an answer that ends early', () => {
  it('ends the tool call that was running when the person pressed Stop', async () => {
    const { composer, press, answer } = await compose();
    await press();
    await send('event: tool_call_start', 'data: {"tool":"calculator","call_id":"c1","arguments":"{}"}');
    await send('event: tool_call_end', 'data: {"tool":"calculator","call_id":"c1","success":true}');
    await send('event: tool_call_start', 'data: {"tool":"web_search","call_id":"c2","arguments":"{}"}');
    expect(answer().toolCalls?.map((call) => call.status)).toEqual(['success', 'running']);

    composer.press('Stop generating');
    await settle();

    expect(answer().toolCalls?.map((call) => call.status)).toEqual(['success', 'error']);
    expect(savedAnswer().toolCalls.map((call: { status: string }) => call.status)).toEqual(['success', 'error']);
    expect(toastError).not.toHaveBeenCalled();
  });

  it.each([
    ['breaks', () => stream.error(new TypeError('Load failed'))],
    ['closes before the end of the answer', () => stream.close()],
  ])('says so in the answer and in a message when the connection %s', async (_how, drop) => {
    const { press, answer } = await compose();
    await press();
    await send(text('The first half'));

    drop();
    await settle();

    const note = '**Answer cut off:** The connection to the ALP server was lost.';
    expect(answer().content).toBe(`The first half\n\n${note}`);
    expect(savedAnswer().content).toBe(`The first half\n\n${note}`);
    expect(toastError).toHaveBeenCalledWith('The connection to the ALP server was lost.', { duration: 8000 });
  });

  it('says so for a research answer too', async () => {
    const { press, answer } = await compose({ deepResearch: true });
    await press();
    await send('data: {"type":"synthesis","text":"So far"}');

    stream.close();
    await settle();

    expect(answer().content).toBe('So far\n\n**Answer cut off:** The connection to the ALP server was lost.');
  });

  it('adds nothing to a finished or a stopped answer', async () => {
    const { composer, press, answer } = await compose();
    await press();
    await send(text('All of it'));
    await send('data: {"choices":[{"delta":{},"finish_reason":"length"}]}', '', 'data: [DONE]');
    expect(answer().content).toBe('All of it');

    composer.get('textarea').props.onChange({ target: { value: 'And then?' } });
    await press();
    await send(text('Half of it'));
    composer.press('Stop generating');
    await settle();
    expect(answer().content).toBe('Half of it');
    expect(toastError).not.toHaveBeenCalled();
  });
});

describe('Enter in the composer', () => {
  // Safari ends the composition before the Enter that confirmed it: only keyCode 229 tells.
  it.each([{ isComposing: true }, { isComposing: false, keyCode: 229 }])(
    'leaves the key to an input method that is composing (%j)',
    async (native) => {
      const { press } = await compose();

      const event = await press(native);
      expect(event.preventDefault).not.toHaveBeenCalled();
      expect(chatRequests).toEqual([]);

      await press();
      expect(chatRequests).toHaveLength(1);
    },
  );
});
