import { beforeEach, describe, expect, it, vi } from 'vitest';

// A minimal hook runtime: hooks keep their slot by call order, effects run once
// and hand over their cleanup. The suite has no DOM to mount components in.
const runtime = vi.hoisted(() => ({
  slots: [] as unknown[],
  next: 0,
  cleanups: [] as (() => void)[],
}));
vi.mock('react', async (original) => {
  const slot = <T>(create: () => T): T => {
    const index = runtime.next++;
    if (!(index in runtime.slots)) runtime.slots[index] = create();
    return runtime.slots[index] as T;
  };
  return {
    ...(await original<typeof import('react')>()),
    useState: <T>(initial: T) => {
      const cell = slot(() => ({ value: initial }));
      const set = (next: T | ((current: T) => T)) => {
        cell.value = typeof next === 'function' ? (next as (current: T) => T)(cell.value) : next;
      };
      return [cell.value, set];
    },
    useRef: <T>(initial: T) => slot(() => ({ current: initial })),
    useCallback: <T>(callback: T) => slot(() => ({ callback })).callback,
    useEffect: (effect: () => void | (() => void)) => {
      const cell = slot(() => ({ ran: false }));
      if (cell.ran) return;
      cell.ran = true;
      const cleanup = effect();
      if (cleanup) runtime.cleanups.push(cleanup);
    },
  };
});

const saveServerSettings = vi.hoisted(() => vi.fn());
vi.mock('@/lib/api', () => ({
  fetchSpeechHealth: async () => ({ available: true }),
  transcribeAudio: async () => ({ text: 'hello' }),
  fetchServerSettings: async () => ({ 'speech.voice_speed': 1 }),
  saveServerSettings,
}));

import { useServerSettings } from './useServerSettings';
import { useSpeech } from './useSpeech';

function render<T>(hook: () => T): T {
  runtime.next = 0;
  return hook();
}
const unmount = () => runtime.cleanups.forEach((cleanup) => cleanup());
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

beforeEach(() => {
  runtime.slots = [];
  runtime.next = 0;
  runtime.cleanups = [];
  saveServerSettings.mockReset().mockImplementation(async (patch) => ({ values: patch, restart_required: [] }));
});

describe('useSpeech', () => {
  it('asks for the microphone once while the permission prompt is open', async () => {
    const stop = vi.fn();
    const grants: ((stream: unknown) => void)[] = [];
    const getUserMedia = vi.fn(() => new Promise((resolve) => grants.push(resolve)));
    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia } });
    vi.stubGlobal('MediaRecorder', class {
      state = 'inactive';
      mimeType = 'audio/webm';
      onstop: (() => void) | null = null;
      start() { this.state = 'recording'; }
      stop() { this.state = 'inactive'; this.onstop?.(); }
    });
    try {
      void render(useSpeech).startRecording();
      void render(useSpeech).startRecording();
      expect(getUserMedia).toHaveBeenCalledOnce();

      grants[0]({ getTracks: () => [{ stop }] });
      await settle();
      expect(render(useSpeech).state).toBe('recording');
      await render(useSpeech).stopRecording();
      expect(stop).toHaveBeenCalledOnce();

      // The next recording is not blocked by the first.
      void render(useSpeech).startRecording();
      expect(getUserMedia).toHaveBeenCalledTimes(2);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe('useServerSettings', () => {
  it('saves a slider change when Settings closes before the debounce ends', async () => {
    const settings = () => render(() => useServerSettings(''));
    settings();
    await settle();
    void settings().save({ 'speech.voice_speed': 1.5 }, { debounce: true });
    expect(saveServerSettings).not.toHaveBeenCalled();

    unmount();
    await settle();
    expect(saveServerSettings.mock.calls).toEqual([[{ 'speech.voice_speed': 1.5 }]]);
  });

  it('sends nothing more on closing once a change is saved', async () => {
    const settings = () => render(() => useServerSettings(''));
    settings();
    await settle();
    await settings().save({ 'speech.voice_speed': 1.5 });
    unmount();
    await settle();
    expect(saveServerSettings).toHaveBeenCalledOnce();
  });
});
