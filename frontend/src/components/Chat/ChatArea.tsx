import { useTranslation } from '@/lib/i18n';
import { useRef, useEffect, useState, useCallback } from 'react';
import { useNavigate } from 'react-router';
import { MessageBubble } from './MessageBubble';
import { InputArea } from './InputArea';
import { StreamingDots } from './StreamingDots';
import { useAppStore } from '../../lib/store';
import { useGreeting } from '../../hooks/useGreeting';
import { shouldAutoplayFinishedReply, useTtsStore } from '../../lib/tts';
import { stripThinkTags } from '../../lib/message-text';
import { PanelRightOpen, PanelRightClose, Database, MessageSquare, X, ArrowDown, Cpu } from 'lucide-react';
import { listConnectors } from '../../lib/connectors-api';
import { shortcutLabel } from '../../lib/platform';
import { hostOfModel } from '../../lib/model-location';
import { cn } from '../../lib/utils';
import { AppIcon } from '../AppIcon';
import { Kbd } from '../ui/kbd';

// The stored key keeps its original name, so a dismissed banner stays dismissed.
const CONNECTORS_BANNER_KEY = 'alp-sources-banner-dismissed';

function readBannerDismissed(): boolean {
  try {
    return localStorage.getItem(CONNECTORS_BANNER_KEY) === '1';
  } catch {
    return false;
  }
}

/** The empty chat's heading. Its own component, so the clock runs only while it shows. */
function GreetingHeading() {
  const t = useTranslation();
  const greeting = useGreeting();
  return <h2 className="mb-1.5 text-2xl font-semibold tracking-tight text-fg">{t(greeting)}</h2>;
}

export function ChatArea() {
  const t = useTranslation();
  const activeId = useAppStore((s) => s.activeId);
  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore((s) => s.streamState);
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const sidebarOpen = useAppStore((s) => s.sidebarOpen);
  const conversationTitle = useAppStore((s) => s.conversations.find((c) => c.id === s.activeId)?.title);
  const selectedModel = useAppStore((s) => s.selectedModel);
  const models = useAppStore((s) => s.models);
  const setCommandPaletteOpen = useAppStore((s) => s.setCommandPaletteOpen);
  const navigate = useNavigate();
  const listRef = useRef<HTMLDivElement>(null);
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
  const [bannerDismissed, setBannerDismissed] = useState(readBannerDismissed);
  const dismissBanner = () => {
    setBannerDismissed(true);
    try {
      localStorage.setItem(CONNECTORS_BANNER_KEY, '1');
    } catch {
      // Storage unavailable: the banner stays hidden for this session.
    }
  };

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

  const PanelIcon = systemPanelOpen ? PanelRightClose : PanelRightOpen;
  const host = selectedModel ? hostOfModel(models, selectedModel) : null;

  return (
    <div className="relative flex h-full flex-col">
      <div className="sr-only" role="status" aria-live="polite">
        {t(announcement)}
      </div>

      {/* Toolbar */}
      <header
        className={cn(
          'flex h-12 shrink-0 items-center gap-2 border-b border-line-subtle px-3',
          !sidebarOpen && 'ps-14',
        )}
      >
        {/* The approvals bell floats at the window's top right; keep the title clear of it. */}
        <h1 className={cn('min-w-0 flex-1 truncate text-sm font-semibold text-fg', !systemPanelOpen && 'pe-10')}>
          {isEmpty ? t('New Chat') : conversationTitle ? <bdi>{conversationTitle}</bdi> : t('Chat')}
        </h1>
        <button
          type="button"
          onClick={toggleSystemPanel}
          aria-label={systemPanelOpen ? t('Hide system panel') : t('Show system panel')}
          aria-pressed={systemPanelOpen}
          title={t(systemPanelOpen ? 'Hide system panel ({1})' : 'Show system panel ({1})', { 1: shortcutLabel('I') })}
          className="inline-flex size-8 items-center justify-center rounded-md text-fg-2 transition-colors hover:bg-fill-1 hover:text-fg"
        >
          <PanelIcon size={17} aria-hidden="true" className="rtl:-scale-x-100" />
        </button>
      </header>

      {/* Connectors banner */}
      {hasConnectedConnectors === false && !bannerDismissed && !isEmpty && (
        <div className="mx-auto mt-3 flex w-full max-w-[var(--chat-max-width)] shrink-0 px-4">
          <div className="flex w-full items-center gap-3 rounded-lg border border-line bg-fill-1 px-3 py-2.5 text-sm">
            <Database size={16} className="shrink-0 text-tint" aria-hidden="true" />
            <span className="min-w-0 flex-1 text-fg-2">
              {t('Connect Gmail, iMessage, Slack and more to get answers grounded in your own data.')}
            </span>
            <button
              type="button"
              onClick={() => navigate('/connectors')}
              className="shrink-0 rounded-md bg-tint px-3 py-1 text-callout font-medium text-on-tint hover:bg-tint-hover"
            >
              {t('Connect')}
            </button>
            <button
              type="button"
              onClick={dismissBanner}
              aria-label={t('Dismiss')}
              className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-fg-3 hover:bg-fill-2 hover:text-fg"
            >
              <X size={14} aria-hidden="true" />
            </button>
          </div>
        </div>
      )}

      <div
        ref={listRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto"
      >
        {isEmpty ? (
          <div className="flex h-full flex-col items-center justify-center px-6 pb-8 text-center">
            <AppIcon size={56} className="mb-5 shadow-raised" />
            <GreetingHeading />
            <p className="mb-6 max-w-md text-sm text-fg-2">
              {t('Ask anything. ALP answers with your own models and, when you connect them, your own data.')}
            </p>

            <button
              type="button"
              onClick={() => setCommandPaletteOpen(true)}
              className="mb-6 inline-flex items-center gap-2 rounded-full border border-line bg-elevated py-1.5 pe-2 ps-3 text-callout text-fg-2 shadow-sm transition-colors hover:bg-fill-1"
            >
              <Cpu size={14} className="text-tint" aria-hidden="true" />
              {selectedModel ? (
                <>
                  <span className="font-medium text-fg">{selectedModel}</span>
                  {host && <span className="text-fg-3">· {t(host.label)}</span>}
                </>
              ) : (
                <span className="font-medium text-fg">{t('Choose a model to start')}</span>
              )}
              <Kbd aria-hidden="true">{shortcutLabel('K')}</Kbd>
            </button>

            <div className="flex flex-wrap justify-center gap-2">
              {hasConnectedConnectors !== true && (
                <button
                  type="button"
                  onClick={() => navigate('/connectors')}
                  className="inline-flex items-center gap-2 rounded-lg border border-line px-3.5 py-2 text-sm text-fg-2 transition-colors hover:bg-fill-1 hover:text-fg"
                >
                  <Database size={15} className="text-fg-3" aria-hidden="true" />
                  {t('Set Up Connectors')}
                </button>
              )}
              <button
                type="button"
                onClick={() => { navigate('/connectors'); setTimeout(() => window.dispatchEvent(new CustomEvent('switch-tab', { detail: 'messaging' })), 100); }}
                className="inline-flex items-center gap-2 rounded-lg border border-line px-3.5 py-2 text-sm text-fg-2 transition-colors hover:bg-fill-1 hover:text-fg"
              >
                <MessageSquare size={15} className="text-fg-3" aria-hidden="true" />
                {t('Set Up Messaging Channels')}
              </button>
            </div>
          </div>
        ) : (
          <div className="mx-auto max-w-[var(--chat-max-width)] px-4 py-6">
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
      </div>

      {showJump && !isEmpty && (
        <div className="pointer-events-none absolute inset-x-0 bottom-36 z-10 flex justify-center">
          <button
            type="button"
            onClick={jumpToLatest}
            className="pointer-events-auto inline-flex items-center gap-1.5 rounded-full border border-line bg-elevated px-3 py-1.5 text-callout font-medium text-fg shadow-raised transition-colors hover:bg-fill-1"
          >
            <ArrowDown size={14} aria-hidden="true" />
            {t('Jump to Latest')}
          </button>
        </div>
      )}

      <InputArea />
    </div>
  );
}
