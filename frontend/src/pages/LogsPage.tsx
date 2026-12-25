import { useLocale, useTranslation } from '@/lib/i18n';
import { localeTag, type Locale } from '@/lib/locale';
import { useRef, useEffect, useState } from 'react';
import { Copy, Trash2 } from 'lucide-react';
import { useAppStore } from '../lib/store';
import { Button } from '@/components/ui/button';

const LEVEL_CLASSES: Record<string, string> = {
  info: 'text-fg',
  warn: 'text-caution',
  error: 'text-danger',
};

function formatTime(ts: number, locale: Locale): string {
  const d = new Date(ts);
  return d.toLocaleTimeString(localeTag(locale), { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

function prefersReducedMotion(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

export function LogsPage() {
  const t = useTranslation();
  const locale = useLocale();
  const logEntries = useAppStore((s) => s.logEntries);
  const clearLogs = useAppStore((s) => s.clearLogs);
  const bottomRef = useRef<HTMLDivElement>(null);
  const [copyStatus, setCopyStatus] = useState('');

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth' });
  }, [logEntries.length]);

  const handleCopy = async () => {
    const text = logEntries
      .map((e) => `${formatTime(e.timestamp, locale)} [${e.level}] [${e.category}] ${e.message}`)
      .join('\n');
    try {
      await navigator.clipboard.writeText(text);
      setCopyStatus('Copied the log to the clipboard.');
    } catch {
      setCopyStatus("Couldn't copy the log. Select the entries and copy them instead.");
    }
    setTimeout(() => setCopyStatus(''), 3000);
  };

  return (
    <div className="flex flex-1 flex-col overflow-hidden px-6 py-10">
      <div className="mx-auto flex w-full max-w-4xl flex-1 flex-col overflow-hidden">
        <header className="mb-6 shrink-0">
          <div className="flex items-center justify-between gap-3">
            <h1 className="text-lg font-semibold text-fg">{t('Logs')}</h1>
            <div className="flex items-center gap-2">
              <span className="text-xs text-fg-2 tabular-nums">
                {t.plural(logEntries.length, '{1} entry', '{1} entries')}
              </span>
              <Button variant="outline" size="sm" onClick={handleCopy} disabled={logEntries.length === 0}>
                <Copy aria-hidden="true" />
                {t('Copy All')}
              </Button>
              <Button variant="outline" size="sm" onClick={clearLogs} disabled={logEntries.length === 0}>
                <Trash2 aria-hidden="true" />
                {t('Clear Logs')}
              </Button>
            </div>
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            {t('Recent activity — chat events, model switches, tool calls, and system messages from this session.')}
          </p>
          <p role="status" className="mt-1 text-xs text-fg-2">{t(copyStatus)}</p>
        </header>

        {/* Log entries. Focusable so the keyboard can scroll it. */}
        <div
          role="log"
          aria-label={t('Log entries')}
          tabIndex={0}
          className="flex-1 overflow-y-auto rounded-xl border border-line bg-elevated p-4 font-mono text-xs leading-relaxed select-text"
        >
          {logEntries.length === 0 ? (
            <div className="py-12 text-center text-fg-2">
              {t('No log entries yet. Logs appear as you chat, switch models, and interact with the app.')}
            </div>
          ) : (
            logEntries.map((entry, i) => {
              const levelClass = LEVEL_CLASSES[entry.level] || 'text-fg';
              return (
                <div key={i} className="py-0.5">
                  <span className="text-fg-2 tabular-nums">{formatTime(entry.timestamp, locale)}</span>
                  {' '}
                  {/* The level is written out, not shown by colour alone. */}
                  {entry.level !== 'info' && (
                    <>
                      <span className={`font-semibold ${levelClass}`}>{entry.level.toUpperCase()}</span>
                      {' '}
                    </>
                  )}
                  <span className={levelClass}>[{entry.category}]</span>
                  {' '}
                  <span className={levelClass}>{entry.message}</span>
                </div>
              );
            })
          )}
          <div ref={bottomRef} />
        </div>
      </div>
    </div>
  );
}
