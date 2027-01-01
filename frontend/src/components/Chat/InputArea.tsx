import { useTranslation } from '@/lib/i18n';
import { useState, useRef, useCallback, useEffect } from 'react';
import { ArrowUp, Square, Telescope } from 'lucide-react';
import { toast } from 'sonner';
import { useAppStore, generateId } from '../../lib/store';
import { CONNECTION_LOST, streamChat, streamResearch } from '../../lib/sse';
import { currentOperatorToken, fetchUsage } from '../../lib/api';
import { useOperatorSession } from '../../lib/operator-session';
import { chatPlaceholder } from '../../lib/chat-placeholder';
import { listConnectors, getSyncStatus } from '../../lib/connectors-api';
import { endRunningToolCalls, findRunningToolCall, parseToolCallEnd, parseToolCallStart } from '../../lib/tool-call';
import { applyApprovalDecision, parseApprovalDecision, parseApprovalRequired, upsertApproval } from '../../lib/approvals';
import {
  audioFromCompletionChunk,
  engineFromCompletionChunk,
  resolveChatEngine,
} from '../../lib/chat-telemetry';
import { MicButton } from './MicButton';
import { ModelButton } from './ModelButton';
import { useSpeech } from '../../hooks/useSpeech';
import { isComposing, isMacPlatform, shortcutLabel } from '../../lib/platform';
import { cn } from '../../lib/utils';
import type {
  ChatMessage,
  MessageTelemetry,
  ResearchSearchTrace,
  ResearchSource,
  TokenUsage,
  ToolApproval,
  ToolCallInfo,
} from '../../types';
import { errorText } from '@/lib/error-text';

// While Deep Research is toggled on, poll connected sources for sync
// progress so we can surface "Searching over N items — sync in progress"
// next to the toggle. Polling is gated on `enabled` so toggling DR off
// stops the network chatter immediately.
function useResearchCorpusSync(enabled: boolean): {
  syncing: boolean;
  itemsSynced: number;
} {
  const [state, setState] = useState({ syncing: false, itemsSynced: 0 });

  useEffect(() => {
    if (!enabled) {
      setState({ syncing: false, itemsSynced: 0 });
      return;
    }
    let cancelled = false;

    const poll = async () => {
      try {
        const list = await listConnectors();
        const connected = list.filter((c) => c.connected);
        if (connected.length === 0) {
          if (!cancelled) setState({ syncing: false, itemsSynced: 0 });
          return;
        }
        const results = await Promise.all(
          connected.map(async (c) => {
            try {
              return await getSyncStatus(c.connector_id);
            } catch {
              return null;
            }
          }),
        );
        let syncing = false;
        let itemsSynced = 0;
        for (const r of results) {
          if (!r) continue;
          if (r.state === 'syncing') syncing = true;
          itemsSynced += r.items_synced ?? 0;
        }
        if (!cancelled) setState({ syncing, itemsSynced });
      } catch {
        // Network blip — leave previous state intact.
      }
    };

    poll();
    const interval = setInterval(poll, 5000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [enabled]);

  return state;
}

/** A stream event's JSON data, or null when it is not JSON. */
function parseJson(data: string): unknown {
  try {
    return JSON.parse(data);
  } catch {
    return null;
  }
}

/** The start of a request to put in the composer. A new object each time it is chosen. */
export interface ComposerStarter {
  text: string;
}

/**
 * The composer's text once a starter is chosen. The starter goes before what is
 * already typed, which it is about, and replaces only the `previous` starter.
 */
export function withStarter(text: string, starter: string, previous: string): string {
  return starter + (previous && text.startsWith(previous) ? text.slice(previous.length) : text);
}

export function InputArea({ starter = null }: { starter?: ComposerStarter | null }) {
  const t = useTranslation();
  const input = useAppStore((s) => s.draft);
  const setDraft = useAppStore((s) => s.setDraft);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const activeId = useAppStore((s) => s.activeId);
  const selectedModel = useAppStore((s) => s.selectedModel);
  // Chat can create teams only with the control tools, which come with this
  // server's operator session: only then does the placeholder suggest it.
  const canCreateTeams = useOperatorSession(
    (s) => s.session?.controlTools === true && s.session.token === currentOperatorToken(),
  );
  const streamState = useAppStore((s) => s.streamState);
  const messages = useAppStore((s) => s.messages);
  const speechEnabled = useAppStore((s) => s.settings.speechEnabled);
  const maxTokens = useAppStore((s) => s.settings.maxTokens);
  const temperature = useAppStore((s) => s.settings.temperature);
  const createConversation = useAppStore((s) => s.createConversation);
  const addMessage = useAppStore((s) => s.addMessage);
  const updateLastAssistant = useAppStore((s) => s.updateLastAssistant);
  const setStreamState = useAppStore((s) => s.setStreamState);
  const resetStream = useAppStore((s) => s.resetStream);
  const attachStreamController = useAppStore((s) => s.attachStreamController);
  const stopStream = useAppStore((s) => s.stopStream);
  const releaseStreamController = useAppStore((s) => s.releaseStreamController);
  const modelLoading = useAppStore((s) => s.modelLoading);
  const deepResearch = useAppStore((s) => s.deepResearch);
  const setDeepResearch = useAppStore((s) => s.setDeepResearch);
  const corpusSync = useResearchCorpusSync(deepResearch);
  const isCurrentChatStreaming = streamState.isStreaming && streamState.conversationId === activeId;

  const {
    state: speechState,
    error: speechError,
    available: speechAvailable,
    startRecording,
    stopRecording,
  } = useSpeech();

  // Abort in-flight stream when the user switches models mid-generation.
  // This prevents errors from trying to continue a stream with a stale model.
  const prevModelRef = useRef(selectedModel);
  useEffect(() => {
    if (prevModelRef.current !== selectedModel && streamState.isStreaming) {
      stopStream();
    }
    prevModelRef.current = selectedModel;
  }, [selectedModel, streamState.isStreaming, stopStream]);

  const micDisabled = !speechEnabled || !speechAvailable || streamState.isStreaming;
  const micReason: 'not-enabled' | 'no-backend' | 'streaming' | undefined =
    !speechEnabled ? 'not-enabled'
    : !speechAvailable ? 'no-backend'
    : streamState.isStreaming ? 'streaming'
    : undefined;

  useEffect(() => {
    if (speechError) {
      toast.error(t(speechError), { duration: 8000 });
    }
  }, [speechError, t]);

  const handleMicClick = useCallback(async () => {
    if (speechState === 'recording') {
      try {
        const text = await stopRecording();
        if (text) {
          // The text as it is now: typing stays possible while the recording is transcribed.
          const { draft } = useAppStore.getState();
          setDraft(draft ? draft + ' ' + text : text);
        }
      } catch {
        // Error is captured in useSpeech
      }
    } else {
      await startRecording();
    }
  }, [speechState, startRecording, stopRecording, setDraft]);

  // Focus the composer when a chat opens or a new chat starts.
  const composerFocusRequest = useAppStore((s) => s.composerFocusRequest);
  useEffect(() => {
    textareaRef.current?.focus();
  }, [activeId, composerFocusRequest]);

  // Text that was kept while another page or the setup screen was open: go on at its end.
  useEffect(() => {
    const el = textareaRef.current;
    el?.setSelectionRange(el.value.length, el.value.length);
  }, []);

  useEffect(() => {
    if (!starter) return;
    const { draft, draftStarter } = useAppStore.getState();
    useAppStore.setState({
      draft: withStarter(draft, starter.text, draftStarter),
      draftStarter: starter.text,
    });
    textareaRef.current?.focus();
  }, [starter]);

  // The stream may have been started by an InputArea that has since unmounted
  // (the user navigated away and back), so stop it through the store.
  const stopStreaming = useCallback(() => {
    stopStream();
  }, [stopStream]);

  const sendMessage = useCallback(async () => {
    const content = input.trim();
    if (!content || streamState.isStreaming) return;
    if (!selectedModel) {
      toast.error(t('Choose a model first ({1})', { 1: shortcutLabel('K') }));
      return;
    }

    setDraft('');

    let convId = activeId;
    if (!convId) {
      convId = createConversation(selectedModel);
    }

    const userMsg: ChatMessage = {
      id: generateId(),
      role: 'user',
      content,
      timestamp: Date.now(),
    };
    addMessage(convId, userMsg);

    // Build API messages before adding assistant placeholder
    const currentMessages = useAppStore.getState().messages;
    const apiMessages = currentMessages.map((m) => ({
      role: m.role,
      content: m.content,
    }));

    const assistantMsg: ChatMessage = {
      id: generateId(),
      role: 'assistant',
      content: '',
      timestamp: Date.now(),
      isResearch: deepResearch || undefined,
    };
    addMessage(convId, assistantMsg);

    // Start streaming
    const startTime = Date.now();
    const timer = setInterval(() => {
      setStreamState({ elapsedMs: Date.now() - startTime });
    }, 100);

    const controller = new AbortController();
    attachStreamController(controller);

    let accumulatedContent = '';
    let usage: TokenUsage | undefined;
    let complexity: { score: number; tier: string; suggested_max_tokens: number } | undefined;
    let audioMeta: { url: string } | undefined;
    let routedEngine: string | undefined;
    const toolCalls: ToolCallInfo[] = [];
    let approvals: ToolApproval[] = [];
    const researchTraces: ResearchSearchTrace[] = [];
    const researchSourcesByRef = new Map<number, ResearchSource>();
    const flushSources = () =>
      Array.from(researchSourcesByRef.values()).sort((a, b) => a.ref - b.ref);
    let lastFlush = 0;
    let ttftMs: number | undefined;

    setStreamState({
      conversationId: convId,
      isStreaming: true,
      phase: deepResearch ? t('Researching…') : t('Generating…'),
      elapsedMs: 0,
      activeToolCalls: [],
      content: '',
    });
    useAppStore.getState().addLogEntry({
      timestamp: Date.now(),
      level: 'info',
      category: 'chat',
      message: deepResearch
        ? t('Research: "{1}{2}"', { 1: content.slice(0, 80), 2: content.length > 80 ? '...' : '' })
        : t('Request: "{1}{2}" → {3}', { 1: content.slice(0, 80), 2: content.length > 80 ? '...' : '', 3: selectedModel }),
    });

    try {
      if (deepResearch) {
        for await (const ev of streamResearch(
          content,
          selectedModel,
          controller.signal,
        )) {
          if (ev.type === 'search_call') {
            const trace: ResearchSearchTrace = {
              id: generateId(),
              query: ev.arguments?.query ?? '',
              person: ev.arguments?.person,
              timeRange: ev.arguments?.time_range,
              status: 'pending',
            };
            researchTraces.push(trace);
            setStreamState({ phase: t('Searching: {1}', { 1: trace.query }) });
            updateLastAssistant(
              convId,
              accumulatedContent,
              undefined,
              undefined,
              undefined,
              undefined,
              [...researchTraces],
              flushSources(),
            );
            useAppStore.getState().addLogEntry({
              timestamp: Date.now(),
              level: 'info',
              category: 'tool',
              message: trace.person
                ? t('Search: "{1}" (person: {2})', { 1: trace.query, 2: trace.person })
                : t('Search: "{1}"{2}', { 1: trace.query, 2: '' }),
            });
          } else if (ev.type === 'search_result') {
            const pending = [...researchTraces].reverse().find((t) => t.status === 'pending');
            if (pending) {
              pending.status = 'complete';
              pending.numHits = ev.num_hits;
              pending.topTitles = ev.top_titles;
            }
            if (ev.sources) {
              for (const src of ev.sources) {
                if (src && typeof src.ref === 'number' && !researchSourcesByRef.has(src.ref)) {
                  researchSourcesByRef.set(src.ref, src);
                }
              }
            }
            updateLastAssistant(
              convId,
              accumulatedContent,
              undefined,
              undefined,
              undefined,
              undefined,
              [...researchTraces],
              flushSources(),
            );
          } else if (ev.type === 'synthesis') {
            if (!ttftMs) ttftMs = Date.now() - startTime;
            accumulatedContent += ev.text;
            setStreamState({ content: accumulatedContent, phase: '' });
            const now = Date.now();
            if (now - lastFlush >= 80) {
              updateLastAssistant(
                convId,
                accumulatedContent,
                undefined,
                undefined,
                undefined,
                undefined,
                [...researchTraces],
                flushSources(),
              );
              lastFlush = now;
            }
          } else if (ev.type === 'system_metrics') {
            // Live GPU sample — feed straight to the System panel so Power
            // (W) and Energy (kJ) tick up in real time as the agent runs.
            useAppStore.getState().setLiveEnergy({
              power_w: ev.power_w,
              energy_j: ev.energy_j,
              duration_s: ev.duration_s,
            });
          } else if (ev.type === 'error') {
            // Backend setup/worker failure (Ollama down, planner model
            // missing, KnowledgeStore locked, etc.). Without surfacing the
            // message, the user sees only the generic "No response was
            // generated" fallback and has no way to self-diagnose.
            // Saved into the answer, so written in the language in use now.
            const msg = ev.message || t('Research failed (no detail provided)');
            accumulatedContent = accumulatedContent
              ? `${accumulatedContent}\n\n${t('**Research stopped:** {1}', { 1: msg })}`
              : t('**Research failed:** {1}', { 1: msg });
            setStreamState({ content: accumulatedContent, phase: '' });
            useAppStore.getState().addLogEntry({
              timestamp: Date.now(),
              level: 'error',
              category: 'chat',
              message: t('Deep Research error: {1}', { 1: msg }),
            });
            toast.error(msg, { duration: 8000 });
          } else if (ev.type === 'done') {
            if (ev.usage) {
              usage = {
                prompt_tokens: ev.usage.prompt_tokens ?? 0,
                completion_tokens: ev.usage.completion_tokens ?? 0,
                total_tokens:
                  ev.usage.total_tokens ??
                  (ev.usage.prompt_tokens ?? 0) +
                    (ev.usage.completion_tokens ?? 0),
              };
              // Optimistically roll this research turn into the session
              // counters so the Session panel updates the moment the
              // stream finishes, regardless of how /v1/usage aggregates
              // research telemetry server-side.
              useAppStore.getState().incrementUsage(usage);
            }
            // Hold the final live numbers visible for a beat so the panel
            // doesn't flash to 0 between the SSE close and the next
            // /v1/telemetry/energy poll picking up the persisted record.
            window.setTimeout(() => {
              useAppStore.getState().setLiveEnergy(null);
            }, 1500);
            break;
          }
        }
      } else {
      for await (const sseEvent of streamChat(
        { model: selectedModel, messages: apiMessages, stream: true, temperature, max_tokens: maxTokens },
        controller.signal,
      )) {
        const eventName = sseEvent.event;

        if (eventName === 'agent_turn_start') {
          setStreamState({ phase: t('Agent thinking…') });
        } else if (eventName === 'inference_start') {
          setStreamState({ phase: t('Generating…') });
          useAppStore.getState().addLogEntry({
            timestamp: Date.now(), level: 'info', category: 'chat',
            message: t('Generating with {1}...', { 1: selectedModel }),
          });
        } else if (eventName === 'tool_call_start') {
          const call = parseToolCallStart(parseJson(sseEvent.data));
          if (call) {
            toolCalls.push({
              id: generateId(),
              tool: call.tool,
              callId: call.callId,
              arguments: call.arguments,
              status: 'running',
            });
            setStreamState({
              phase: t('Calling {1}…', { 1: call.tool }),
              activeToolCalls: [...toolCalls],
            });
            updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
            useAppStore.getState().addLogEntry({
              timestamp: Date.now(), level: 'info', category: 'tool',
              message: t('Calling {1}({2})', { 1: call.tool, 2: call.arguments }),
            });
          }
        } else if (eventName === 'tool_call_end') {
          const end = parseToolCallEnd(parseJson(sseEvent.data));
          if (end) {
            // Matched on call_id, so parallel calls of one tool keep their own results.
            const index = findRunningToolCall(toolCalls, end);
            if (index !== -1) {
              toolCalls[index] = {
                ...toolCalls[index],
                status: end.success ? 'success' : 'error',
                latency: end.latency,
                result: end.result,
              };
            }
            setStreamState({
              phase: t('Generating…'),
              activeToolCalls: [...toolCalls],
            });
            updateLastAssistant(convId, accumulatedContent, [...toolCalls]);
          }
        } else if (eventName === 'approval_required') {
          const approval = parseApprovalRequired(parseJson(sseEvent.data));
          if (approval) {
            approvals = upsertApproval(approvals, approval);
            setStreamState({ phase: t('Waiting for your approval…') });
            updateLastAssistant(
              convId, accumulatedContent, [...toolCalls],
              undefined, undefined, undefined, undefined, undefined, approvals,
            );
            useAppStore.getState().addLogEntry({
              timestamp: Date.now(), level: 'info', category: 'tool',
              message: t('{1} is waiting for your approval', { 1: approval.tool }),
            });
          }
        } else if (eventName === 'approval_decision') {
          const decision = parseApprovalDecision(parseJson(sseEvent.data));
          if (decision) {
            approvals = applyApprovalDecision(approvals, decision);
            setStreamState({
              phase: decision.status === 'claimed' && decision.tool
                ? t('Calling {1}…', { 1: decision.tool })
                : t('Generating…'),
            });
            updateLastAssistant(
              convId, accumulatedContent, [...toolCalls],
              undefined, undefined, undefined, undefined, undefined, approvals,
            );
          }
        } else if (!eventName) {
          // The answer's OpenAI-style chunks. Other run events (delegation)
          // have no place in the answer yet.
          try {
            const data = JSON.parse(sseEvent.data);
            const delta = data.choices?.[0]?.delta;
            if (data.usage) usage = data.usage;
            if (data.complexity) complexity = data.complexity;
            audioMeta = audioFromCompletionChunk(data) ?? audioMeta;
            routedEngine = engineFromCompletionChunk(data) ?? routedEngine;
            if (delta?.content) {
              if (!ttftMs) ttftMs = Date.now() - startTime;
              accumulatedContent += delta.content;
              setStreamState({ content: accumulatedContent, phase: '' });

              const now = Date.now();
              if (now - lastFlush >= 80) {
                updateLastAssistant(
                  convId,
                  accumulatedContent,
                  toolCalls.length > 0 ? [...toolCalls] : undefined,
                );
                lastFlush = now;
              }
            }
            if (data.choices?.[0]?.finish_reason === 'stop') break;
          } catch {}
        }
      }
      }
    } catch (err: any) {
      if (err.name === 'AbortError') {
        // User cancelled or model switch — keep whatever was accumulated
        if (!accumulatedContent) accumulatedContent = t('(Generation stopped)');
      } else {
        const errMsg = errorText(err, t);
        if (accumulatedContent) {
          // The answer had begun, so only the connection can have failed. Keep the part that
          // arrived, and say that it is not all of it: here, and in the saved answer.
          const lost = t(CONNECTION_LOST);
          accumulatedContent += `\n\n${t('**Answer cut off:** {1}', { 1: lost })}`;
          toast.error(lost, { duration: 8000 });
        } else {
          accumulatedContent = t('Error: {1}', { 1: errMsg });
        }
        useAppStore.getState().addLogEntry({
          timestamp: Date.now(), level: 'error', category: 'chat',
          message: t('Stream error: {1}', { 1: errMsg }),
        });
      }
      // If we tore out mid-research, make sure the live System panel
      // numbers don't get stuck on the last sample.
      useAppStore.getState().setLiveEnergy(null);
    } finally {
      if (!accumulatedContent) {
        accumulatedContent = t('No response was generated. Please try again.');
      }
      const totalMs = Date.now() - startTime;
      const appState = useAppStore.getState();
      const selectedOwner = appState.models.find((m) => m.id === selectedModel)?.owned_by;
      const engineLabel = resolveChatEngine({
        routedEngine,
        serverEngine: appState.serverInfo?.engine,
        selectedOwner,
      });
      const telemetry: MessageTelemetry = {
        engine: engineLabel,
        model_id: selectedModel,
        total_ms: totalMs,
        ttft_ms: ttftMs,
        tokens_per_sec: usage?.completion_tokens
          ? usage.completion_tokens / (totalMs / 1000)
          : undefined,
        complexity_score: complexity?.score,
        complexity_tier: complexity?.tier,
        suggested_max_tokens: complexity?.suggested_max_tokens,
      };
      // audioMeta comes from the completion itself, above: the server sets it
      // only when this run produced audio.

      updateLastAssistant(
        convId,
        accumulatedContent,
        toolCalls.length > 0 ? endRunningToolCalls(toolCalls) : undefined,
        usage,
        telemetry,
        audioMeta,
        researchTraces.length > 0 ? researchTraces : undefined,
        researchSourcesByRef.size > 0 ? flushSources() : undefined,
        approvals.length > 0 ? approvals : undefined,
      );
      clearInterval(timer);
      // Stop already cleared the state; a newer stream's state is not ours.
      if (releaseStreamController(controller)) resetStream();
      useAppStore.getState().addLogEntry({
        timestamp: Date.now(), level: 'info', category: 'chat',
        message: t('Response: {1} chars', { 1: accumulatedContent.length }),
      });

      // Research path updates session counters optimistically from the
      // `done` event's usage payload — re-fetching here would overwrite
      // it with a potentially stale snapshot if the server's research
      // telemetry hasn't been merged into /v1/usage yet.
      if (!deepResearch) {
        fetchUsage()
          .then((data) => useAppStore.getState().setUsage(data))
          .catch(() => {});
      }
    }
  }, [
    input,
    activeId,
    selectedModel,
    streamState.isStreaming,
    createConversation,
    addMessage,
    updateLastAssistant,
    setDraft,
    setStreamState,
    resetStream,
    attachStreamController,
    releaseStreamController,
    deepResearch,
    temperature,
    maxTokens,
    t,
  ]);

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (isComposing(e.nativeEvent)) return;
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    } else if (e.key === 'Escape' && isCurrentChatStreaming) {
      e.preventDefault();
      stopStreaming();
    }
  };

  const canSend = !!input.trim() && !streamState.isStreaming && !modelLoading && !!selectedModel;
  const enterKey = t(isMacPlatform() ? 'Return' : 'Enter');
  const placeholder = chatPlaceholder(
    {
      modelLoading,
      hasModel: !!selectedModel,
      deepResearch,
      canCreateTeams,
      modelShortcut: shortcutLabel('K'),
    },
    t,
  );

  // Fit the box to its text, or to the placeholder while it is empty: a long
  // placeholder wraps on a narrow window and would otherwise be cut off.
  useEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 200) + 'px';
  }, [input, placeholder]);

  return (
    <div className="mx-auto w-full max-w-[var(--chat-max-width)] px-4 pb-3">
      {/* The one raised surface in the chat. Its corners are concentric with the round buttons in it. */}
      <div
        className={cn(
          'rounded-3xl border bg-field shadow-raised transition-[border-color,box-shadow]',
          'focus-within:border-tint focus-within:ring-3 focus-within:ring-ring/20',
          deepResearch ? 'border-tint/60' : 'border-line',
        )}
      >
        <textarea
          ref={textareaRef}
          value={input}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleKeyDown}
          aria-label={t('Message ALP')}
          placeholder={placeholder}
          dir="auto"
          rows={1}
          className="block max-h-[200px] w-full resize-none bg-transparent px-5 pt-4 pb-1 text-[0.9375rem] leading-relaxed text-fg outline-none placeholder:text-fg-3 disabled:cursor-not-allowed"
          // Typing stays possible while an answer streams; only sending waits.
          disabled={modelLoading}
        />
        <div className="flex items-center gap-1 px-2.5 pb-2.5">
          <ModelButton />
          <button
            type="button"
            onClick={() => setDeepResearch(!deepResearch)}
            disabled={streamState.isStreaming}
            aria-pressed={deepResearch}
            title={t('Search your connected data in several steps and cite the sources')}
            className={cn(
              'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-callout transition-colors disabled:cursor-not-allowed disabled:opacity-50',
              deepResearch
                ? 'border-tint/40 bg-tint-soft font-medium text-tint'
                : 'border-transparent text-fg-2 hover:bg-fill-1 hover:text-fg',
            )}
          >
            <Telescope size={15} aria-hidden="true" />
            {/* On a phone the icon leaves the model's name room; the name stays for screen readers. */}
            <span className="max-sm:sr-only">{t('Deep Research')}</span>
          </button>
          <div className="flex-1" />
          {!isCurrentChatStreaming && (
            <MicButton
              state={speechState}
              onClick={handleMicClick}
              disabled={micDisabled}
              reason={micReason}
            />
          )}
          {isCurrentChatStreaming ? (
            <button
              type="button"
              onClick={stopStreaming}
              aria-label={t('Stop generating')}
              title={t('Stop generating (Esc or {1})', { 1: shortcutLabel('.') })}
              className="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-fg text-canvas transition-opacity hover:opacity-85"
            >
              <Square size={12} fill="currentColor" aria-hidden="true" />
            </button>
          ) : (
            <button
              type="button"
              onClick={sendMessage}
              disabled={!canSend}
              aria-label={t('Send message')}
              title={selectedModel ? t('Send ({1})', { 1: enterKey }) : t('Choose a model first ({1})', { 1: shortcutLabel('K') })}
              className="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-tint text-on-tint transition-colors hover:bg-tint-hover disabled:cursor-not-allowed disabled:bg-fill-2 disabled:text-fg-3"
            >
              <ArrowUp size={17} strokeWidth={2.25} aria-hidden="true" />
            </button>
          )}
        </div>
      </div>
      <p className="mt-1.5 text-center text-footnote text-fg-3">
        {deepResearch && corpusSync.syncing && corpusSync.itemsSynced > 0 ? (
          <span key={corpusSync.itemsSynced} className="sync-bump tabular-nums">
            {t('Searching {1} items so far. Results improve as syncing continues.', { 1: corpusSync.itemsSynced })}
          </span>
        ) : (
          t('{1} to send · Shift-{1} for a new line · ALP can make mistakes, so check important facts.', { 1: enterKey })
        )}
      </p>
    </div>
  );
}
