import { describe, expect, it, vi } from 'vitest';

import { releaseCapture } from '@/hooks/useSpeech';

function fakeStream() {
  const tracks = [{ stop: vi.fn() }, { stop: vi.fn() }];
  return { stream: { getTracks: () => tracks } as unknown as MediaStream, tracks };
}

function fakeRecorder(state: RecordingState) {
  return {
    state,
    stop: vi.fn(),
    onstop: vi.fn(),
    ondataavailable: vi.fn(),
  } as unknown as MediaRecorder & { stop: ReturnType<typeof vi.fn> };
}

describe('releaseCapture', () => {
  it('turns the microphone off when the chat unmounts mid-recording', () => {
    const { stream, tracks } = fakeStream();
    const recorder = fakeRecorder('recording');

    releaseCapture(recorder, stream);

    expect(recorder.stop).toHaveBeenCalledOnce();
    // Detached first, so stopping does not start a transcription nobody sees.
    expect(recorder.onstop).toBeNull();
    expect(recorder.ondataavailable).toBeNull();
    for (const track of tracks) expect(track.stop).toHaveBeenCalledOnce();
  });

  it('releases a granted stream whose recorder never started', () => {
    const { stream, tracks } = fakeStream();

    releaseCapture(null, stream);

    for (const track of tracks) expect(track.stop).toHaveBeenCalledOnce();
  });

  it('does not stop a recorder that already stopped', () => {
    const recorder = fakeRecorder('inactive');

    releaseCapture(recorder, null);

    expect(recorder.stop).not.toHaveBeenCalled();
  });
});
