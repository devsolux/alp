import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@/test/mount';
import { useAppStore } from '@/lib/store';
import { InputArea } from './InputArea';

const speech = vi.hoisted(() => ({ state: 'idle', stopRecording: vi.fn() }));
vi.mock('sonner', () => ({ toast: { error: vi.fn() } }));
vi.mock('../../hooks/useSpeech', () => ({
  useSpeech: () => ({ ...speech, error: null, available: true, startRecording: vi.fn() }),
}));

const saved = new Map<string, string>();

beforeEach(() => {
  saved.clear();
  vi.stubGlobal('localStorage', {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => { saved.set(key, value); },
  });
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 503 })));
  useAppStore.setState({ draft: '', draftStarter: '', selectedModel: 'm' });
});

afterEach(() => {
  speech.state = 'idle';
  vi.unstubAllGlobals();
});

type Composer = ReturnType<typeof mount>;
const open = (starter?: string): Composer => mount(<InputArea starter={starter ? { text: starter } : null} />);
const text = (composer: Composer) => composer.get('textarea').props.value;
const type = (composer: Composer, value: string) => composer.get('textarea').props.onChange({ target: { value } });

describe('text that was not sent', () => {
  it('is still there when the composer comes back', () => {
    // The setup screen replaces the chat when the desktop app's server ends.
    const before = open();
    type(before, 'A long question');
    before.unmount();

    expect(text(open())).toBe('A long question');
  });

  it('is gone once it was sent', async () => {
    const before = open();
    type(before, 'A long question');
    await before.get('textarea').props.onKeyDown({
      key: 'Enter', shiftKey: false, preventDefault: vi.fn(), nativeEvent: { isComposing: false, keyCode: 13 },
    });
    before.unmount();

    expect(text(open())).toBe('');
  });

  it('is not written to disk', () => {
    type(open(), 'A long question');
    expect([...saved.values()].join()).not.toContain('A long question');
  });

  it('swaps the starter it began with when another one is chosen later', () => {
    const before = open('Explain: ');
    type(before, 'Explain: this code');
    before.unmount();

    expect(text(open('Compare: '))).toBe('Compare: this code');
  });

  it('keeps what was typed while a recording became text', async () => {
    speech.state = 'recording';
    const composer = open();
    let finish = (_text: string) => {};
    speech.stopRecording.mockReturnValue(new Promise<string>((resolve) => { finish = resolve; }));
    type(composer, 'First');
    const done = composer.get('MicButton').props.onClick();
    type(composer, 'First and second');
    finish('spoken');
    await done;

    expect(text(composer)).toBe('First and second spoken');
  });
});
