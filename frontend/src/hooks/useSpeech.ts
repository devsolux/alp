import { useState, useCallback, useRef, useEffect } from 'react';
import { transcribeAudio, fetchSpeechHealth } from '../lib/api';

export type SpeechState = 'idle' | 'recording' | 'transcribing';

/**
 * Ends a capture without transcribing it: stops the recorder and every
 * microphone track, so the OS microphone indicator goes off.
 */
export function releaseCapture(
  recorder: MediaRecorder | null,
  stream: MediaStream | null,
): void {
  if (recorder) {
    recorder.ondataavailable = null;
    recorder.onstop = null;
    if (recorder.state !== 'inactive') recorder.stop();
  }
  stream?.getTracks().forEach((track) => track.stop());
}

/**
 * The file name of a recording. The server and the cloud speech engines read the format
 * from its extension: WebKit, also in the Mac app, records MP4, Firefox records Ogg.
 */
export function recordingFilename(mimeType: string): string {
  if (mimeType.startsWith('audio/mp4')) return 'recording.m4a';
  if (mimeType.startsWith('audio/ogg')) return 'recording.ogg';
  return 'recording.webm';
}

/**
 * What to tell the user when transcription fails. `error` from the hook holds an
 * English message that the caller translates, so the API client's status-only
 * "Transcription failed: 503" becomes the translatable "Transcription failed". An
 * explanation from the server is shown as sent.
 */
export function transcriptionErrorMessage(err: unknown): string {
  const message = err instanceof Error ? err.message.trim() : '';
  return !message || /^Transcription failed(: \d+)?$/.test(message) ? 'Transcription failed' : message;
}

export function useSpeech() {
  const [state, setState] = useState<SpeechState>('idle');
  const [error, setError] = useState<string | null>(null);
  const [available, setAvailable] = useState(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const mountedRef = useRef(true);
  // True while the permission prompt is open. The state is still idle then, and
  // a second request would leave the first microphone stream without an owner.
  const startingRef = useRef(false);

  // Leaving the chat while recording must not leave the microphone open.
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      releaseCapture(mediaRecorderRef.current, streamRef.current);
      mediaRecorderRef.current = null;
      streamRef.current = null;
    };
  }, []);

  // Check if speech backend is available on mount
  useEffect(() => {
    fetchSpeechHealth()
      .then((health) => setAvailable(health.available))
      .catch(() => setAvailable(false));
  }, []);

  const startRecording = useCallback(async (): Promise<void> => {
    if (startingRef.current) return;
    setError(null);

    if (!navigator.mediaDevices?.getUserMedia) {
      setError('Microphone not supported in this browser');
      return;
    }

    let stream: MediaStream | null = null;
    startingRef.current = true;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (!mountedRef.current) {
        // Unmounted while the permission prompt was open.
        releaseCapture(null, stream);
        return;
      }
      streamRef.current = stream;

      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };

      recorder.start();
      mediaRecorderRef.current = recorder;
      setState('recording');
    } catch (err) {
      // Access may have been granted before the recorder failed to start.
      releaseCapture(null, stream);
      streamRef.current = null;
      setError('Microphone access denied');
      setState('idle');
    } finally {
      startingRef.current = false;
    }
  }, []);

  const stopRecording = useCallback(async (): Promise<string> => {
    return new Promise((resolve, reject) => {
      const recorder = mediaRecorderRef.current;
      if (!recorder || recorder.state !== 'recording') {
        reject(new Error('Not recording'));
        return;
      }

      recorder.onstop = async () => {
        setState('transcribing');

        // Stop all audio tracks
        streamRef.current?.getTracks().forEach((track) => track.stop());
        streamRef.current = null;

        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        chunksRef.current = [];

        try {
          const result = await transcribeAudio(blob, recordingFilename(blob.type));
          setState('idle');
          resolve(result.text);
        } catch (err) {
          setState('idle');
          setError(transcriptionErrorMessage(err));
          reject(err);
        }
      };

      recorder.stop();
    });
  }, []);

  return {
    state,
    error,
    available,
    startRecording,
    stopRecording,
    isRecording: state === 'recording',
    isTranscribing: state === 'transcribing',
  };
}
