import { useRef, useState, useEffect, useCallback } from 'react';
import { Play, Pause, Volume2, Loader2, AlertCircle } from 'lucide-react';
import { loadAudioSource } from '../../lib/authenticated-audio';

interface AudioPlayerProps {
  src: string;
}

function formatTime(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m}:${s.toString().padStart(2, '0')}`;
}

export function AudioPlayer({ src }: AudioPlayerProps) {
  const audioRef = useRef<HTMLAudioElement>(null);
  const [playing, setPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [audioUrl, setAudioUrl] = useState<string | null>(() => {
    if (src.startsWith('blob:') || src.startsWith('data:')) {
      return src;
    }
    return null;
  });
  const [loading, setLoading] = useState<boolean>(
    !src.startsWith('blob:') && !src.startsWith('data:'),
  );
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    audioRef.current?.pause();
    setPlaying(false);
    setCurrentTime(0);
    setDuration(0);
    setAudioUrl(null);
    setLoading(true);
    setError(null);
    return loadAudioSource(
      src,
      (url) => {
        setAudioUrl(url);
        setLoading(false);
      },
      (message) => {
        setLoading(false);
        setError(message);
      },
    );
  }, [src]);

  const toggle = useCallback(() => {
    const el = audioRef.current;
    if (!el || !audioUrl) return;
    if (playing) {
      el.pause();
    } else {
      el.play().catch((err) => {
        console.error('Audio playback failed:', err);
        setPlaying(false);
      });
    }
    setPlaying(!playing);
  }, [playing, audioUrl]);

  useEffect(() => {
    const el = audioRef.current;
    if (!el) return;

    const onTime = () => setCurrentTime(el.currentTime);
    const onMeta = () => setDuration(el.duration);
    const onEnded = () => {
      setPlaying(false);
      setCurrentTime(0);
    };
    const onError = () => {
      setPlaying(false);
      setError('Playback failed');
    };

    el.addEventListener('timeupdate', onTime);
    el.addEventListener('loadedmetadata', onMeta);
    el.addEventListener('ended', onEnded);
    el.addEventListener('error', onError);
    return () => {
      el.pause();
      el.removeEventListener('timeupdate', onTime);
      el.removeEventListener('loadedmetadata', onMeta);
      el.removeEventListener('ended', onEnded);
      el.removeEventListener('error', onError);
    };
  }, [audioUrl]);

  const seek = (seconds: number) => {
    const el = audioRef.current;
    if (!el || !duration) return;
    el.currentTime = seconds;
    setCurrentTime(seconds);
  };

  const playLabel = loading ? 'Loading audio…' : error ? 'Audio unavailable' : playing ? 'Pause' : 'Play';

  return (
    <div className="mb-3 flex items-center gap-3 rounded-xl border border-line bg-fill-1 px-4 py-3">
      {audioUrl && <audio ref={audioRef} src={audioUrl} preload="metadata" />}

      <button
        type="button"
        onClick={toggle}
        disabled={loading || !!error}
        aria-label={playLabel}
        className="flex size-9 shrink-0 items-center justify-center rounded-full bg-tint text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:opacity-50"
      >
        {loading ? (
          <Loader2 size={16} className="animate-spin" aria-hidden="true" />
        ) : error ? (
          <AlertCircle size={16} aria-hidden="true" />
        ) : playing ? (
          <Pause size={16} aria-hidden="true" />
        ) : (
          <Play size={16} className="ml-0.5" aria-hidden="true" />
        )}
      </button>

      <div className="flex min-w-0 flex-1 flex-col gap-1.5">
        <div className="flex items-center gap-2">
          <Volume2 size={14} className="text-fg-3" aria-hidden="true" />
          <span className="text-xs font-medium text-fg-2">Morning Digest</span>
          {error && (
            <span role="alert" className="truncate text-xs text-danger" title={error}>
              Can’t play this audio.
            </span>
          )}
        </div>

        <input
          type="range"
          min={0}
          max={duration > 0 ? duration : 0}
          step={0.1}
          value={currentTime}
          disabled={!duration}
          onChange={(e) => seek(Number(e.target.value))}
          aria-label="Playback position"
          aria-valuetext={`${formatTime(currentTime)} of ${duration > 0 ? formatTime(duration) : 'unknown length'}`}
          className="h-1.5 w-full cursor-pointer accent-tint disabled:cursor-default"
        />

        <div className="flex justify-between text-xs tabular-nums text-fg-3" aria-hidden="true">
          <span>{formatTime(currentTime)}</span>
          <span>{duration > 0 ? formatTime(duration) : '--:--'}</span>
        </div>
      </div>
    </div>
  );
}
