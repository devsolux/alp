import { create } from 'zustand';
import { toast } from 'sonner';
import type {
  Conversation,
  ChatMessage,
  LiveEnergyMetrics,
  LogEntry,
  ModelInfo,
  MessageTelemetry,
  ResearchSearchTrace,
  ResearchSource,
  ServerInfo,
  StreamState,
  ToolApproval,
  ToolCallInfo,
  TokenUsage,
  UsageData,
} from '../types';
import type { ManagedAgent } from './api';
import { sanitizeApproval } from './approvals';
import { activeModelList } from './active-models';
import { isEmbedOnlyModel } from './model-capabilities';
import { endRunningToolCalls } from './tool-call';
import type { TextSize, ThemeMode } from './theme';
import { languagePreference, resolveLocale, translator, type LanguagePreference } from '@/lib/locale';

export interface CachedConnector {
  connector_id: string;
  display_name: string;
  connected: boolean;
  chunks: number;
  auth_type: string;
  /** False for a tools-only connector: it has no sync. */
  syncs: boolean;
}

export interface AgentEvent {
  type: string;
  timestamp: number;
  data: Record<string, unknown>;
}

// ── localStorage persistence ──────────────────────────────────────────

const CONVERSATIONS_KEY = 'alp-conversations';
const OVERLAY_IMPORT_KEY = 'alp-overlay-import';
const SETTINGS_KEY = 'alp-settings';
const LAYOUT_KEY = 'alp-layout';

interface ConversationStore {
  version: 1;
  conversations: Record<string, Conversation>;
  activeId: string | null;
}

function generateId(): string {
  return Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

const TOOL_CALL_STATUSES = new Set(['running', 'success', 'error']);

function isRenderableToolCall(value: unknown): boolean {
  return isRecord(value)
    && typeof value.id === 'string'
    && typeof value.tool === 'string'
    && TOOL_CALL_STATUSES.has(value.status as string)
    && (value.result === undefined || typeof value.result === 'string');
}

/**
 * A stored message the chat can render, or null. The desktop overlay writes
 * messages without an id; they get `fallbackId`, which is derived from their
 * position so it stays the same on every read.
 */
function sanitizeMessage(value: unknown, fallbackId: string): ChatMessage | null {
  if (!isRecord(value)) return null;
  const { role, content } = value;
  if ((role !== 'user' && role !== 'assistant') || typeof content !== 'string') return null;
  const message = {
    ...value,
    id: typeof value.id === 'string' && value.id ? value.id : fallbackId,
    timestamp: typeof value.timestamp === 'number' ? value.timestamp : 0,
  } as ChatMessage;
  for (const key of ['toolCalls', 'approvals', 'researchTraces', 'researchSources'] as const) {
    if (key in message && !Array.isArray(message[key])) delete message[key];
  }
  if (message.toolCalls) message.toolCalls = message.toolCalls.filter(isRenderableToolCall);
  if (message.approvals) {
    message.approvals = message.approvals
      .map(sanitizeApproval)
      .filter((approval): approval is ToolApproval => approval !== null);
  }
  return message;
}

export function sanitizeMessages(value: unknown, conversationId: string): ChatMessage[] {
  if (!Array.isArray(value)) return [];
  return value
    .map((message, index) => sanitizeMessage(message, `${conversationId}-m${index}`))
    .filter((message): message is ChatMessage => message !== null);
}

/**
 * The conversation history in `value`, or null when it is not one. Saved
 * history and imported files both pass through here: one malformed entry must
 * not stop the app from starting, so unusable conversations and messages are
 * dropped instead of rendered. A tool call saved as running can only still
 * finish in `streamingId`, the chat an answer is streaming into.
 */
export function parseConversationStore(value: unknown, streamingId: string | null = null): ConversationStore | null {
  if (!isRecord(value) || value.version !== 1 || !isRecord(value.conversations)) return null;
  const conversations: Record<string, Conversation> = {};
  for (const [id, raw] of Object.entries(value.conversations)) {
    if (id === '__proto__' || !isRecord(raw) || !Array.isArray(raw.messages)) continue;
    const messages = sanitizeMessages(raw.messages, id);
    if (id !== streamingId) {
      for (const message of messages) {
        if (message.toolCalls) message.toolCalls = endRunningToolCalls(message.toolCalls);
      }
    }
    conversations[id] = {
      id,
      // An empty title reads as "Untitled chat" in the interface language (displayChatTitle).
      title: typeof raw.title === 'string' ? raw.title : '',
      createdAt: typeof raw.createdAt === 'number' ? raw.createdAt : 0,
      updatedAt: typeof raw.updatedAt === 'number' ? raw.updatedAt : 0,
      model: typeof raw.model === 'string' ? raw.model : 'default',
      messages,
    };
  }
  const activeId = typeof value.activeId === 'string' && Object.prototype.hasOwnProperty.call(conversations, value.activeId)
    ? value.activeId
    : null;
  return { version: 1, conversations, activeId };
}

// History that could not be written because storage is full (WebKit, and so
// the desktop app, allows about 5 MB). Every action re-reads the history, so
// without this copy a failed write would make the next read return the old
// history: the reply would overwrite the previous answer, and the throw would
// leave the chat stuck in "Generating". The next successful write clears it.
let unsavedConversations: string | null = null;

function warnHistoryNotSaved(): void {
  const t = translator(resolveLocale(useAppStore.getState().settings.language));
  toast.error(t('Chat history is full, so new messages are not being saved.'), {
    id: 'alp-history-storage-full',
    description: t('Export your conversations in Settings, then clear old ones.'),
    duration: 10000,
  });
}

function loadConversations(): ConversationStore {
  try {
    const raw = unsavedConversations ?? localStorage.getItem(CONVERSATIONS_KEY);
    // Nothing streams while the store itself is created, so it is not asked then.
    const streamingId = activeStreamController ? useAppStore.getState().streamState.conversationId : null;
    const parsed = raw ? parseConversationStore(JSON.parse(raw), streamingId) : null;
    if (parsed) return parsed;
  } catch {
    // Unreadable storage: start empty rather than fail to boot.
  }
  return { version: 1, conversations: {}, activeId: null };
}

/** The full history as JSON for Settings' export, including unsaved messages. */
export function conversationHistoryJson(): string {
  return unsavedConversations ?? JSON.stringify(loadConversations());
}

function saveConversations(store: ConversationStore): void {
  const json = JSON.stringify(store);
  try {
    localStorage.setItem(CONVERSATIONS_KEY, json);
    unsavedConversations = null;
  } catch {
    if (unsavedConversations === null) warnHistoryNotSaved();
    unsavedConversations = json;
  }
}

/**
 * The quick-chat conversation taken over last and how many messages it had.
 * The panel keeps its own copy, so without this a chat deleted here would come
 * back with the next import.
 */
function overlayMessagesImported(id: string): number {
  try {
    const seen: unknown = JSON.parse(localStorage.getItem(OVERLAY_IMPORT_KEY) ?? 'null');
    return isRecord(seen) && seen.id === id && typeof seen.count === 'number' ? seen.count : 0;
  } catch {
    return 0;
  }
}

function rememberOverlayImport(id: string, count: number): void {
  // History that is not saved is gone after a restart, so it must be imported again then.
  if (unsavedConversations !== null) return;
  try {
    localStorage.setItem(OVERLAY_IMPORT_KEY, JSON.stringify({ id, count }));
  } catch {
    // Storage is full: the chat may be imported again.
  }
}

interface Settings {
  language: LanguagePreference;
  theme: ThemeMode;
  apiUrl: string;
  // Local server API key (ALP_API_KEY). Sent as a Bearer token on
  // /v1 + /api requests so a key-protected `alp serve` doesn't 401 the
  // frontend (#266). Empty = no auth header (keyless local default).
  apiKey: string;
  fontSize: TextSize;
  defaultModel: string;
  defaultAgent: string;
  temperature: number;
  maxTokens: number;
  speechEnabled: boolean;
  voiceOutputEnabled: boolean;
  voiceAutoplay: boolean;
  // IANA time zone for dates in answers; '' = this device's zone.
  timeZone: string;
  // The models turned on in Settings → Models, which chat, agents and the
  // model picker offer. null until the person chooses: then the server's own
  // models are on (see lib/active-models.ts).
  activeModels: string[] | null;
}

/** A stored model list: an array of non-empty ids, or null for anything else. */
function parseActiveModels(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null;
  return [...new Set(value.filter((id): id is string => typeof id === 'string' && id.trim() !== ''))];
}

function loadSettings(): Settings {
  const defaults: Settings = {
    language: 'system',
    theme: 'system',
    apiUrl: '',
    apiKey: '',
    fontSize: 'default',
    defaultModel: '',
    defaultAgent: '',
    temperature: 0.7,
    maxTokens: 4096,
    speechEnabled: false,
    voiceOutputEnabled: false,
    voiceAutoplay: false,
    timeZone: '',
    activeModels: null,
  };
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (!raw) return defaults;
    const stored = JSON.parse(raw);
    return {
      ...defaults,
      ...stored,
      language: languagePreference(stored?.language),
      activeModels: parseActiveModels(stored?.activeModels),
    };
  } catch {
    return defaults;
  }
}

/** Which parts of the window the person opened or folded away. */
interface Layout {
  systemPanelOpen: boolean;
  workspaceNavOpen: boolean;
}

function loadLayout(): Layout {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(LAYOUT_KEY) ?? 'null');
    if (isRecord(stored)) {
      return { systemPanelOpen: stored.systemPanelOpen === true, workspaceNavOpen: stored.workspaceNavOpen !== false };
    }
  } catch {
    // Unreadable storage: the layout ALP starts with.
  }
  return { systemPanelOpen: false, workspaceNavOpen: true };
}

/** Stores one choice and keeps the others, which a small window may be overriding. */
function saveLayout(change: Partial<Layout>): void {
  try {
    localStorage.setItem(LAYOUT_KEY, JSON.stringify({ ...loadLayout(), ...change }));
  } catch {
    // Storage is full or turned off: the layout lasts until ALP closes.
  }
}

/** Whether the settings were stored. Storage can be full or turned off. */
function saveSettings(settings: Settings): boolean {
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
    return true;
  } catch {
    return false;
  }
}

function warnSettingsNotSaved(): void {
  const t = translator(resolveLocale(useAppStore.getState().settings.language));
  toast.error(t('Couldn’t save the setting'), {
    id: 'alp-settings-not-saved',
    description: t('Your change applies until you close ALP. Free up browser storage, then change it again.'),
  });
}

/**
 * The model the chat should use: the current one while it is still an active
 * chat model, else the default model, else the first active model. Ollama
 * lists embedding-only models (such as nomic-embed-text) with chat models,
 * and choosing one fails every message with HTTP 400, so they never count.
 * With no active model the selection clears rather than keep one that fails.
 */
function selectionFor(models: ModelInfo[], settings: Settings, current: string): string {
  const active = activeModelList(models, settings.activeModels);
  if (current && !isEmbedOnlyModel(current) && active.some((m) => m.id === current)) return current;
  if (settings.defaultModel && active.some((m) => m.id === settings.defaultModel)) return settings.defaultModel;
  return active[0]?.id ?? '';
}

// ── Store ─────────────────────────────────────────────────────────────

// The controller of the in-flight chat stream. It lives here rather than in
// the InputArea that started the stream: the stream outlives that component
// when the user navigates away, and Stop must reach it from whichever
// InputArea is mounted when they come back.
let activeStreamController: AbortController | null = null;

const INITIAL_STREAM: StreamState = {
  conversationId: null,
  isStreaming: false,
  phase: '',
  elapsedMs: 0,
  activeToolCalls: [],
  content: '',
};

interface AppState {
  // Conversations
  conversations: Conversation[];
  activeId: string | null;
  messages: ChatMessage[];
  streamState: StreamState;

  /**
   * What is typed in the composer but not sent. It lives here because the composer goes away
   * with its page: for another page, and for the setup screen when the desktop app's server
   * ends. In memory only, so a message that was never sent is not written to disk.
   */
  draft: string;
  /** The starter that `draft` may begin with, so that the next one replaces it. */
  draftStarter: string;

  // Models & server
  models: ModelInfo[];
  modelsLoading: boolean;
  selectedModel: string;
  serverInfo: ServerInfo | null;
  /** The session's local token usage from `GET /v1/usage`. */
  usage: UsageData | null;

  // Settings
  settings: Settings;

  // Command palette
  commandPaletteOpen: boolean;

  // About (desktop app)
  aboutOpen: boolean;

  // Sidebar
  sidebarOpen: boolean;

  /** Whether the sidebar shows every section, or only the current one. */
  workspaceNavOpen: boolean;

  // System panel
  systemPanelOpen: boolean;

  // Actions: conversations
  loadConversations: () => void;
  importOverlayConversation: () => Promise<void>;
  createConversation: (model?: string) => string;
  selectConversation: (id: string) => void;
  /** Returns the conversation it removed, for Undo. One that is still being answered stays. */
  deleteConversation: (id: string) => Conversation | undefined;
  /** Put back the conversation deleteConversation returned (Undo). */
  restoreConversation: (conversation: Conversation, makeActive: boolean) => void;
  loadMessages: (conversationId: string | null) => void;
  addMessage: (conversationId: string, message: ChatMessage) => void;
  updateLastAssistant: (
    conversationId: string,
    content: string,
    toolCalls?: ToolCallInfo[],
    usage?: TokenUsage,
    telemetry?: MessageTelemetry,
    audio?: { url: string },
    researchTraces?: ResearchSearchTrace[],
    researchSources?: ResearchSource[],
    approvals?: ToolApproval[],
  ) => void;
  setDraft: (draft: string) => void;
  setStreamState: (state: Partial<StreamState>) => void;
  resetStream: () => void;
  /** Make `controller` the one Stop aborts. */
  attachStreamController: (controller: AbortController) => void;
  /** Abort the in-flight stream, whoever started it, and clear its state. */
  stopStream: () => void;
  /**
   * Called when a stream ends. True when `controller` was still the active
   * stream, so its owner may clear the stream state; false when Stop already
   * did, or a newer stream took over.
   */
  releaseStreamController: (controller: AbortController) => boolean;

  // Deep Research toggle
  deepResearch: boolean;
  setDeepResearch: (on: boolean) => void;

  // Actions: models & server
  setModels: (models: ModelInfo[]) => void;
  setModelsLoading: (loading: boolean) => void;
  setSelectedModel: (model: string) => void;
  setServerInfo: (info: ServerInfo | null) => void;
  setUsage: (data: UsageData | null) => void;
  incrementUsage: (usage: TokenUsage) => void;

  // Live GPU metrics — streamed from /api/research system_metrics events.
  // When non-null, the System panel renders this instead of polled values
  // so Power (W) and Energy (kJ) update in real time during a research run.
  liveEnergy: LiveEnergyMetrics | null;
  setLiveEnergy: (data: LiveEnergyMetrics | null) => void;

  // Actions: settings
  /** Applies the change at once. Returns whether it was also saved; a failure shows an error. */
  updateSettings: (partial: Partial<Settings>) => boolean;

  // Actions: UI
  setCommandPaletteOpen: (open: boolean) => void;
  setAboutOpen: (open: boolean) => void;
  toggleSidebar: () => void;
  setSidebarOpen: (open: boolean) => void;
  toggleWorkspaceNav: () => void;
  toggleSystemPanel: () => void;
  /** Bumped to ask the chat composer to take keyboard focus. */
  composerFocusRequest: number;
  requestComposerFocus: () => void;

  // Connectors (cached between visits to avoid empty-state flicker)
  cachedConnectors: CachedConnector[] | null;
  setCachedConnectors: (list: CachedConnector[] | null) => void;

  // Agents
  managedAgents: ManagedAgent[];
  managedAgentsLoading: boolean;
  selectedAgentId: string | null;

  // Actions: agents
  setManagedAgents: (agents: ManagedAgent[]) => void;
  setManagedAgentsLoading: (loading: boolean) => void;
  setSelectedAgentId: (id: string | null) => void;

  // Agent events (live stream)
  agentEvents: AgentEvent[];
  addAgentEvent: (event: AgentEvent) => void;
  clearAgentEvents: () => void;

  // Logs
  logEntries: LogEntry[];
  addLogEntry: (entry: LogEntry) => void;
  clearLogs: () => void;

  // Model loading
  modelLoading: boolean;
  setModelLoading: (loading: boolean) => void;
}

export const useAppStore = create<AppState>((set, get) => {
  const initial = loadConversations();
  const savedLayout = loadLayout();
  const convList = Object.values(initial.conversations).sort(
    (a, b) => b.updatedAt - a.updatedAt,
  );

  return {
    conversations: convList,
    activeId: initial.activeId,
    messages:
      initial.activeId && initial.conversations[initial.activeId]
        ? initial.conversations[initial.activeId].messages
        : [],
    streamState: INITIAL_STREAM,
    draft: '',
    draftStarter: '',

    models: [],
    modelsLoading: true,
    selectedModel: '',
    serverInfo: null,
    usage: null,

    settings: loadSettings(),

    commandPaletteOpen: false,
    aboutOpen: false,
    // A narrow window starts with the sidebar hidden so it does not cover
    // the conversation.
    sidebarOpen: typeof window === 'undefined' || window.innerWidth >= 768,
    workspaceNavOpen: savedLayout.workspaceNavOpen,
    // The system panel comes back only where the chat keeps room to read.
    systemPanelOpen: savedLayout.systemPanelOpen && typeof window !== 'undefined' && window.innerWidth >= 1024,

    // ── Conversations ───────────────────────────────────────────────

    loadConversations: () => {
      // Re-read after Settings imports or clears history; the open chat must
      // follow, not keep showing messages that are gone. What Settings wrote
      // replaces any history this session could not save.
      unsavedConversations = null;
      const store = loadConversations();
      const active = store.activeId ? store.conversations[store.activeId] : undefined;
      set({
        conversations: Object.values(store.conversations).sort(
          (a, b) => b.updatedAt - a.updatedAt,
        ),
        activeId: store.activeId,
        messages: active ? active.messages : [],
      });
    },

    importOverlayConversation: async () => {
      try {
        const { invoke } = await import('@tauri-apps/api/core');
        const raw = await invoke<string>('get_overlay_conversation');
        if (!raw || raw === '[]') return;
        const overlay = JSON.parse(raw);
        if (typeof overlay?.id !== 'string' || !overlay.id) return;
        const messages = sanitizeMessages(overlay.messages, overlay.id);
        // Nothing new since the last import, which the user may have deleted.
        if (messages.length <= overlayMessagesImported(overlay.id)) return;
        // An answer streaming into this chat replaces its last message, so wait for it.
        const { isStreaming, conversationId } = get().streamState;
        if (isStreaming && conversationId === overlay.id) return;
        const store = loadConversations();
        // Add what the panel added. The chat may have continued in this window too.
        const existing = store.conversations[overlay.id]?.messages ?? [];
        const known = new Set(existing.map((message) => message.id));
        const added = messages.filter((message) => !known.has(message.id));
        if (added.length === 0) {
          rememberOverlayImport(overlay.id, messages.length);
          return;
        }
        // The title is saved, so it takes the language in use when the chat arrives.
        const t = translator(resolveLocale(get().settings.language));
        store.conversations[overlay.id] = {
          id: overlay.id,
          title: typeof overlay.title === 'string' && overlay.title ? overlay.title : t('Overlay chat'),
          createdAt: typeof overlay.createdAt === 'number' ? overlay.createdAt : Date.now(),
          updatedAt: typeof overlay.updatedAt === 'number' ? overlay.updatedAt : Date.now(),
          model: typeof overlay.model === 'string' && overlay.model ? overlay.model : 'default',
          messages: [...existing, ...added],
        };
        saveConversations(store);
        rememberOverlayImport(overlay.id, messages.length);
        set({
          conversations: Object.values(store.conversations).sort(
            (a, b) => b.updatedAt - a.updatedAt,
          ),
          ...(get().activeId === overlay.id && { messages: store.conversations[overlay.id].messages }),
        });
      } catch {
        // Overlay command unavailable (non-Tauri or no overlay data)
      }
    },

    createConversation: (model?: string) => {
      const store = loadConversations();
      const conv: Conversation = {
        id: generateId(),
        title: 'New chat',
        createdAt: Date.now(),
        updatedAt: Date.now(),
        model: model || get().selectedModel || 'default',
        messages: [],
      };
      store.conversations[conv.id] = conv;
      store.activeId = conv.id;
      saveConversations(store);
      set({
        conversations: Object.values(store.conversations).sort(
          (a, b) => b.updatedAt - a.updatedAt,
        ),
        activeId: conv.id,
        messages: [],
      });
      return conv.id;
    },

    selectConversation: (id: string) => {
      const store = loadConversations();
      store.activeId = id;
      saveConversations(store);
      const conv = store.conversations[id];
      set({
        activeId: id,
        messages: conv ? conv.messages : [],
      });
    },

    deleteConversation: (id: string) => {
      const streamState = get().streamState;
      if (streamState.isStreaming && streamState.conversationId === id) return;

      const store = loadConversations();
      // The stored copy: `conversations` in the state lacks what streamed into the last answer.
      const removed = store.conversations[id];
      delete store.conversations[id];
      if (store.activeId === id) {
        const remaining = Object.keys(store.conversations);
        store.activeId = remaining.length > 0 ? remaining[0] : null;
      }
      saveConversations(store);
      const convList = Object.values(store.conversations).sort(
        (a, b) => b.updatedAt - a.updatedAt,
      );
      const activeConv = store.activeId
        ? store.conversations[store.activeId]
        : null;
      set({
        conversations: convList,
        activeId: store.activeId,
        messages: activeConv ? activeConv.messages : [],
      });
      return removed;
    },

    restoreConversation: (conversation: Conversation, makeActive: boolean) => {
      const store = loadConversations();
      store.conversations[conversation.id] = conversation;
      if (makeActive) store.activeId = conversation.id;
      saveConversations(store);
      const active = store.activeId ? store.conversations[store.activeId] : undefined;
      set({
        conversations: Object.values(store.conversations).sort(
          (a, b) => b.updatedAt - a.updatedAt,
        ),
        activeId: store.activeId,
        messages: active ? active.messages : [],
      });
    },

    loadMessages: (conversationId: string | null) => {
      if (!conversationId) {
        set({ messages: [] });
        return;
      }
      const store = loadConversations();
      const conv = store.conversations[conversationId];
      set({ messages: conv ? conv.messages : [] });
    },

    addMessage: (conversationId: string, message: ChatMessage) => {
      const store = loadConversations();
      const conv = store.conversations[conversationId];
      if (!conv) return;
      if (message.role === 'user' && conv.title === 'New chat' && !conv.messages.some((item) => item.role === 'user')) {
        const characters = Array.from(message.content);
        conv.title = characters.slice(0, 50).join('') + (characters.length > 50 ? '...' : '');
      }
      conv.messages.push(message);
      conv.updatedAt = Date.now();
      saveConversations(store);
      const conversations = Object.values(store.conversations).sort(
        (a, b) => b.updatedAt - a.updatedAt,
      );
      if (get().activeId === conversationId) {
        set({ messages: [...conv.messages], conversations });
      } else {
        set({ conversations });
      }
    },

    updateLastAssistant: (
      conversationId: string,
      content: string,
      toolCalls?: ToolCallInfo[],
      usage?: TokenUsage,
      telemetry?: MessageTelemetry,
      audio?: { url: string },
      researchTraces?: ResearchSearchTrace[],
      researchSources?: ResearchSource[],
      approvals?: ToolApproval[],
    ) => {
      const store = loadConversations();
      const conv = store.conversations[conversationId];
      if (!conv) return;
      const lastMsg = conv.messages[conv.messages.length - 1];
      if (lastMsg && lastMsg.role === 'assistant') {
        lastMsg.content = content;
        if (toolCalls) lastMsg.toolCalls = toolCalls;
        if (usage) lastMsg.usage = usage;
        if (telemetry) lastMsg.telemetry = telemetry;
        if (audio) lastMsg.audio = audio;
        if (researchTraces) lastMsg.researchTraces = researchTraces;
        if (researchSources) lastMsg.researchSources = researchSources;
        if (approvals) lastMsg.approvals = approvals;
        conv.updatedAt = Date.now();
        saveConversations(store);
        if (get().activeId === conversationId) {
          set({ messages: [...conv.messages] });
        }
      }
    },

    setDraft: (draft: string) => set({ draft }),

    setStreamState: (partial: Partial<StreamState>) => {
      set((s) => ({ streamState: { ...s.streamState, ...partial } }));
    },

    resetStream: () => {
      set({ streamState: INITIAL_STREAM });
    },

    attachStreamController: (controller: AbortController) => {
      activeStreamController = controller;
    },

    stopStream: () => {
      const controller = activeStreamController;
      activeStreamController = null;
      controller?.abort();
      set({ streamState: INITIAL_STREAM });
    },

    releaseStreamController: (controller: AbortController) => {
      if (activeStreamController !== controller) return false;
      activeStreamController = null;
      return true;
    },

    // ── Deep Research ─────────────────────────────────────────────
    deepResearch: false,
    setDeepResearch: (on: boolean) => set({ deepResearch: on }),

    // ── Models & server ────────────────────────────────────────────

    setModels: (models: ModelInfo[]) =>
      set((state) => ({ models, selectedModel: selectionFor(models, state.settings, state.selectedModel) })),
    setModelsLoading: (loading: boolean) => set({ modelsLoading: loading }),
    setSelectedModel: (model: string) => set({ selectedModel: model }),
    setServerInfo: (info: ServerInfo | null) => set({ serverInfo: info }),
    setUsage: (data: UsageData | null) => set({ usage: data }),
    incrementUsage: (usage: TokenUsage) => {
      const cur = get().usage;
      const prompt = usage.prompt_tokens ?? 0;
      const completion = usage.completion_tokens ?? 0;
      const total = usage.total_tokens ?? prompt + completion;
      set({
        usage: {
          total_calls: (cur?.total_calls ?? 0) + 1,
          total_prompt_tokens: (cur?.total_prompt_tokens ?? 0) + prompt,
          total_completion_tokens: (cur?.total_completion_tokens ?? 0) + completion,
          total_tokens: (cur?.total_tokens ?? 0) + total,
          session_start_ts: cur?.session_start_ts ?? 0,
          session_duration_hours: cur?.session_duration_hours ?? 0,
          per_provider: cur?.per_provider ?? [],
        },
      });
    },

    liveEnergy: null,
    setLiveEnergy: (data: LiveEnergyMetrics | null) => set({ liveEnergy: data }),

    cachedConnectors: null,
    setCachedConnectors: (list) => set({ cachedConnectors: list }),

    // ── Settings ───────────────────────────────────────────────────

    updateSettings: (partial: Partial<Settings>) => {
      const updated = { ...get().settings, ...partial };
      const saved = saveSettings(updated);
      // Turning a model off moves the chat to another one.
      set((state) => ({
        settings: updated,
        selectedModel: 'activeModels' in partial
          ? selectionFor(state.models, updated, state.selectedModel)
          : state.selectedModel,
      }));
      if (!saved) warnSettingsNotSaved();
      return saved;
    },

    // ── UI ──────────────────────────────────────────────────────────

    setCommandPaletteOpen: (open: boolean) => set({ commandPaletteOpen: open }),
    setAboutOpen: (open: boolean) => set({ aboutOpen: open }),
    toggleSidebar: () => set((s) => ({ sidebarOpen: !s.sidebarOpen })),
    setSidebarOpen: (open: boolean) => set({ sidebarOpen: open }),
    toggleWorkspaceNav: () => {
      const workspaceNavOpen = !get().workspaceNavOpen;
      set({ workspaceNavOpen });
      saveLayout({ workspaceNavOpen });
    },
    toggleSystemPanel: () => {
      const systemPanelOpen = !get().systemPanelOpen;
      set({ systemPanelOpen });
      saveLayout({ systemPanelOpen });
    },
    composerFocusRequest: 0,
    requestComposerFocus: () => set((s) => ({ composerFocusRequest: s.composerFocusRequest + 1 })),

    // ── Agents ─────────────────────────────────────────────────────

    managedAgents: [],
    managedAgentsLoading: false,
    selectedAgentId: null,

    setManagedAgents: (agents) => set({ managedAgents: agents }),
    setManagedAgentsLoading: (loading) => set({ managedAgentsLoading: loading }),
    setSelectedAgentId: (id) => set({ selectedAgentId: id }),

    agentEvents: [],
    addAgentEvent: (event) => set((s) => ({
      agentEvents: [...s.agentEvents.slice(-99), event],
    })),
    clearAgentEvents: () => set({ agentEvents: [] }),

    // ── Logs ────────────────────────────────────────────────────────
    logEntries: [],
    addLogEntry: (entry) => set((s) => ({
      logEntries: [...s.logEntries.slice(-499), entry],
    })),
    clearLogs: () => set({ logEntries: [] }),

    // ── Model loading ───────────────────────────────────────────────
    modelLoading: false,
    setModelLoading: (loading) => set({ modelLoading: loading }),
  };
});

export { generateId };
