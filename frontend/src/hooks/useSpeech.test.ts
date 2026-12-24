import { describe, expect, it, vi } from 'vitest';

import { recordingFilename, releaseCapture, transcriptionErrorMessage } from '@/hooks/useSpeech';
import { translations } from '@/locales/translations';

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

describe('recordingFilename', () => {
  it.each([
    // What the Mac app and Safari, Firefox, and Chromium record.
    ['audio/mp4; codecs=mp4a.40.2', 'recording.m4a'],
    ['audio/ogg; codecs=opus', 'recording.ogg'],
    ['audio/webm;codecs=opus', 'recording.webm'],
    ['', 'recording.webm'],
  ])('names a recording of type %j %s', (mimeType, filename) => {
    expect(recordingFilename(mimeType)).toBe(filename);
  });
});

describe('transcriptionErrorMessage', () => {
  it('turns the API client’s status-only failure into a translatable message', () => {
    const message = transcriptionErrorMessage(new Error('Transcription failed: 503'));

    expect(message).toBe('Transcription failed');
    expect(translations).toHaveProperty([message]);
  });

  it.each([new Error(''), new Error('Transcription failed'), 'not an error', undefined])(
    'falls back to the translatable message for %j',
    (err) => {
      expect(transcriptionErrorMessage(err)).toBe('Transcription failed');
    },
  );

  it('keeps an explanation from the server as sent', () => {
    expect(transcriptionErrorMessage(new Error('No speech backend is configured'))).toBe(
      'No speech backend is configured',
    );
  });
});
