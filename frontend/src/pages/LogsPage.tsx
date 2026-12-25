import { useLocale, useTranslation } from '@/lib/i18n';
import { localeTag, type Locale } from '@/lib/locale';
import { useRef, useEffect, useState } from 'react';
import { Copy, Trash2 } from 'lucide-react';
import { useAppStore } from '../lib/store';
import { Button } from '@/components/ui/button';
import { Toolbar } from '@/components/Page';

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
    <div className="flex flex-1 flex-col overflow-hidden">
      <Toolbar title={t('Logs')}>
        <span className="text-xs text-fg-2 tabular-nums max-sm:sr-only">
          {t.plural(logEntries.length, '{1} entry', '{1} entries')}
        </span>
        <Button variant="outline" size="sm" onClick={handleCopy} disabled={logEntries.length === 0}>
          <Copy aria-hidden="true" />
          <span className="max-sm:sr-only">{t('Copy All')}</span>
        </Button>
        <Button variant="outline" size="sm" onClick={clearLogs} disabled={logEntries.length === 0}>
          <Trash2 aria-hidden="true" />
          <span className="max-sm:sr-only">{t('Clear Logs')}</span>
        </Button>
      </Toolbar>
      <div className="mx-auto flex w-full max-w-5xl flex-1 flex-col overflow-hidden px-6 pt-1 pb-6">
        <div className="mb-4 shrink-0">
          <p className="max-w-2xl text-sm text-fg-2">
            {t('Recent activity in this session: chat events, model switches, tool calls and system messages.')}
          </p>
          <p role="status" className="mt-1 text-xs text-fg-2 empty:hidden">{t(copyStatus)}</p>
        </div>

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
