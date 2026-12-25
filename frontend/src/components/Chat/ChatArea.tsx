import { useTranslation } from '@/lib/i18n';
import { useRef, useEffect, useState, useCallback } from 'react';
import { Link } from 'react-router';
import { MessageBubble } from './MessageBubble';
import { InputArea, type ComposerStarter } from './InputArea';
import { StreamingDots } from './StreamingDots';
import { useAppStore } from '../../lib/store';
import { useGreeting } from '../../hooks/useGreeting';
import { shouldAutoplayFinishedReply, useTtsStore } from '../../lib/tts';
import { stripThinkTags } from '../../lib/message-text';
import { ArrowDown, Code, FileText, Mail, PanelRightClose, PanelRightOpen, Scale, type LucideIcon } from 'lucide-react';
import { listConnectors } from '../../lib/connectors-api';
import { shortcutLabel } from '../../lib/platform';
import { cn } from '../../lib/utils';
import { Toolbar } from '../Page';

/**
 * What a new chat suggests. Each one puts the start of a request in the composer for the
 * person to finish, so nothing is sent by the click. `gap` separates it from their own text.
 */
export const STARTERS: { icon: LucideIcon; label: string; prompt: string; gap: string }[] = [
  { icon: FileText, label: 'Summarize a Text', prompt: 'Summarize this text in five bullet points:', gap: '\n\n' },
  { icon: Mail, label: 'Draft an Email', prompt: 'Write a short, friendly email about', gap: ' ' },
  { icon: Code, label: 'Explain Code', prompt: 'Explain what this code does and point out problems:', gap: '\n\n' },
  { icon: Scale, label: 'Compare Options', prompt: 'Compare these options and recommend one:', gap: '\n\n' },
];

/** The empty chat's heading. Its own component, so the clock runs only while it shows. */
function GreetingHeading() {
  const t = useTranslation();
  const greeting = useGreeting();
  return <h2 className="text-3xl font-semibold tracking-tight text-fg">{t(greeting)}</h2>;
}

export function ChatArea() {
  const t = useTranslation();
  const activeId = useAppStore((s) => s.activeId);
  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore((s) => s.streamState);
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const conversationTitle = useAppStore((s) => s.conversations.find((c) => c.id === s.activeId)?.title);
  const [starter, setStarter] = useState<ComposerStarter | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const shouldAutoScroll = useRef(true);
  const wasStreaming = useRef(false);
  const lastScrollTop = useRef(0);
  const isCurrentChatStreaming = streamState.isStreaming && streamState.conversationId === activeId;

  // Autoplay: speak a reply once it is finished, never while it streams -- a
  // partial sentence would be synthesized and then cut off by the next chunk.
  // autoSpokenId fences the message so re-renders cannot repeat it.
  const voiceOutputEnabled = useAppStore((s) => s.settings.voiceOutputEnabled);
  const voiceAutoplay = useAppStore((s) => s.settings.voiceAutoplay);
  // Probe the backend as soon as voice output is switched on. Without this the
  // first reply could never autoplay: `available` is only set by ensureHealth,
  // which otherwise runs only from the per-message read-aloud button -- and
  // that button does not exist until a reply is already on screen.
  useEffect(() => {
    if (!voiceOutputEnabled) return;
    useTtsStore.getState().ensureHealth();
  }, [voiceOutputEnabled]);

  // Speak on the falling edge of a stream -- the moment a reply finishes -- and
  // never merely because a finished reply happens to be on screen. Opening the
  // app or switching conversations would otherwise read stale history aloud,
  // and browsers block that anyway: playback with no preceding user gesture is
  // rejected outright, so the failure would be silent in both senses.
  const streamingConversationRef = useRef<string | null>(null);
  useEffect(() => {
    const last = messages[messages.length - 1];
    const tts = useTtsStore.getState();
    const justFinished = shouldAutoplayFinishedReply(
      streamingConversationRef.current,
      activeId,
      streamState.isStreaming,
      last,
      tts.autoSpokenId,
    );
    streamingConversationRef.current = isCurrentChatStreaming ? activeId : null;

    if (!justFinished) return;
    if (!voiceOutputEnabled || !voiceAutoplay) return;

    if (!last || last.role !== 'assistant' || activeId === null) return;

    // Model loading may still be in flight when a fast reply completes. Wait
    // for the probe, then confirm that this is still the active finished reply.
    const completedConversationId = activeId;
    const completedMessageId = last.id;
    void tts.ensureHealth().then(() => {
      const app = useAppStore.getState();
      const currentTts = useTtsStore.getState();
      const currentLast = app.messages[app.messages.length - 1];
      if (app.activeId !== completedConversationId || app.streamState.isStreaming) return;
      if (!app.settings.voiceOutputEnabled || !app.settings.voiceAutoplay) return;
      if (currentLast?.id !== completedMessageId || currentTts.available !== true) return;
      if (currentTts.autoSpokenId === completedMessageId) return;

      const text = stripThinkTags(currentLast.content);
      if (!text) return;
      currentTts.markAutoSpoken(completedMessageId);
      void currentTts.speak(completedMessageId, text);
    });
  }, [activeId, messages, streamState.isStreaming, isCurrentChatStreaming, voiceOutputEnabled, voiceAutoplay]);
  const currentStreamContent = isCurrentChatStreaming ? streamState.content : '';

  // Check if any connectors are connected
  const [hasConnectedConnectors, setHasConnectedConnectors] = useState<boolean | null>(null);

  // "Jump to latest" appears once the reader has scrolled away from the end.
  const [showJump, setShowJump] = useState(false);

  // One polite announcement when a reply starts and one when it ends, never
  // per token (WCAG 4.1.3).
  const [announcement, setAnnouncement] = useState('');
  const announcedStreaming = useRef(false);
  useEffect(() => {
    if (isCurrentChatStreaming && !announcedStreaming.current) {
      announcedStreaming.current = true;
      setAnnouncement('ALP is responding…');
    } else if (!isCurrentChatStreaming && announcedStreaming.current) {
      announcedStreaming.current = false;
      setAnnouncement('Response ready.');
    }
  }, [isCurrentChatStreaming]);

  useEffect(() => {
    listConnectors()
      .then((list) => setHasConnectedConnectors(list.some((c) => c.connected)))
      .catch(() => setHasConnectedConnectors(null));
  }, []);

  useEffect(() => {
    // Sending a message always pins the view to the bottom, even if the
    // user had scrolled up to read earlier messages.
    if (isCurrentChatStreaming && !wasStreaming.current) {
      shouldAutoScroll.current = true;
    }
    wasStreaming.current = isCurrentChatStreaming;
    if (shouldAutoScroll.current && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [messages, currentStreamContent, isCurrentChatStreaming]);

  const handleScroll = () => {
    if (!listRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = listRef.current;
    const distance = scrollHeight - scrollTop - clientHeight;
    const scrolledUp = scrollTop < lastScrollTop.current;
    lastScrollTop.current = scrollTop;
    setShowJump(distance > 240);
    if (scrolledUp && distance >= 1) {
      // Any upward scroll away from the bottom stops autoscroll immediately,
      // so streaming content never fights the user (no jitter). Sub-1px
      // upward movement (elastic bounce settling at the bottom) is ignored.
      shouldAutoScroll.current = false;
    } else if (!scrolledUp) {
      // Re-engage when scrolled back to the bottom. < 2 rather than < 1:
      // at fractional zoom levels the at-bottom residual can reach 1px,
      // which would otherwise leave autoscroll permanently disengaged.
      shouldAutoScroll.current = distance < 2;
    }
  };

  const jumpToLatest = useCallback(() => {
    const list = listRef.current;
    if (!list) return;
    shouldAutoScroll.current = true;
    setShowJump(false);
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    list.scrollTo({ top: list.scrollHeight, behavior: reduce ? 'auto' : 'smooth' });
  }, []);

  const isEmpty = messages.length === 0 && !isCurrentChatStreaming;

  // Code blocks, tables and a growing composer change the height after the
  // messages render. While the reader is at the end, keep the end in view.
  useEffect(() => {
    const list = listRef.current;
    const content = contentRef.current;
    if (isEmpty || !list || !content || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (shouldAutoScroll.current) list.scrollTop = list.scrollHeight;
    });
    observer.observe(content);
    return () => observer.disconnect();
  }, [isEmpty]);

  // Another chat opens at its end, wherever the last one was scrolled to.
  useEffect(() => {
    shouldAutoScroll.current = true;
    setShowJump(false);
    if (listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight;
  }, [activeId]);

  const PanelIcon = systemPanelOpen ? PanelRightClose : PanelRightOpen;

  return (
    <div className="relative flex h-full flex-col">
      <div className="sr-only" role="status" aria-live="polite">
        {t(announcement)}
      </div>

      {/* One scrolling surface: the messages pass beneath the toolbar and the
          composer. The scroll padding keeps a focused control clear of both. */}
      <div
        ref={listRef}
        onScroll={handleScroll}
        className="flex flex-1 scroll-pt-16 scroll-pb-44 flex-col overflow-y-auto"
      >
        <Toolbar
          title={isEmpty ? t('New Chat') : conversationTitle ? <bdi>{conversationTitle}</bdi> : t('Chat')}
          // The bell sits over the system panel while that is open.
          className={cn('z-12', systemPanelOpen && 'md:pe-3')}
        >
          <button
            type="button"
            onClick={toggleSystemPanel}
            aria-label={systemPanelOpen ? t('Hide system panel') : t('Show system panel')}
            aria-pressed={systemPanelOpen}
            title={t(systemPanelOpen ? 'Hide system panel ({1})' : 'Show system panel ({1})', { 1: shortcutLabel('I') })}
            className="inline-flex size-8 shrink-0 items-center justify-center rounded-lg text-fg-2 transition-colors hover:bg-fill-2 hover:text-fg"
          >
            <PanelIcon size={17} aria-hidden="true" className="rtl:-scale-x-100" />
          </button>
        </Toolbar>

        <div ref={contentRef} className={cn('flex flex-col', isEmpty ? 'my-auto' : 'shrink-0 grow')}>
          {isEmpty ? (
            <div className="px-6 pb-6 text-center">
              <GreetingHeading />
            </div>
          ) : (
            <div className="mx-auto w-full max-w-[var(--chat-max-width)] flex-1 px-6 pt-4 pb-6">
              {messages.map((msg, i) => {
                const isLastAssistant =
                  i === messages.length - 1 && msg.role === 'assistant';
                return (
                  <MessageBubble
                    key={msg.id}
                    message={msg}
                    isLive={isLastAssistant && isCurrentChatStreaming}
                  />
                );
              })}
              {(() => {
                if (!isCurrentChatStreaming || streamState.content !== '') return null;
                // For research messages the ResearchTimeline handles its own
                // pre-content loading state — suppress the generic dots.
                const last = messages[messages.length - 1];
                if (last?.role === 'assistant' && last.isResearch) return null;
                return (
                  <div className="mb-4 flex justify-start">
                    <StreamingDots phase={streamState.phase} />
                  </div>
                );
              })()}
            </div>
          )}

          {/* The composer keeps its place in the tree, so sending the first
              message moves it to the bottom without losing focus or text. */}
          <div
            className={cn(
              'relative w-full',
              !isEmpty && 'sticky bottom-0 z-11 bg-linear-to-t from-canvas from-70% to-transparent pt-6',
            )}
          >
            {showJump && !isEmpty && (
              <div className="pointer-events-none absolute inset-x-0 -top-5 flex justify-center">
                <button
                  type="button"
                  onClick={jumpToLatest}
                  className="pointer-events-auto inline-flex h-8 items-center gap-1.5 rounded-full border border-line bg-elevated px-3 text-callout font-medium text-fg shadow-raised transition-colors hover:bg-fill-1"
                >
                  <ArrowDown size={14} aria-hidden="true" />
                  {t('Jump to Latest')}
                </button>
              </div>
            )}
            <InputArea starter={starter} />
          </div>

          {isEmpty && (
            <div className="mx-auto flex w-full max-w-[var(--chat-max-width)] flex-col items-center gap-6 px-6 pt-3 pb-12">
              <ul aria-label={t('Suggestions')} className="flex flex-wrap justify-center gap-2">
                {STARTERS.map(({ icon: Icon, label, prompt, gap }) => (
                  <li key={label}>
                    <button
                      type="button"
                      onClick={() => setStarter({ text: t(prompt) + gap })}
                      className="inline-flex h-8 items-center gap-2 rounded-full border border-line px-3.5 text-callout text-fg-2 transition-colors hover:bg-fill-1 hover:text-fg"
                    >
                      <Icon size={14} className="text-fg-3" aria-hidden="true" />
                      {t(label)}
                    </button>
                  </li>
                ))}
              </ul>
              {hasConnectedConnectors === false && (
                <p className="max-w-md text-center text-callout text-fg-2">
                  {t('Connect Gmail, iMessage, Slack and more to get answers grounded in your own data.')}{' '}
                  <Link to="/connectors" className="font-medium text-tint underline underline-offset-2 hover:text-tint-hover">
                    {t('Set Up Connectors')}
                  </Link>
                </p>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
