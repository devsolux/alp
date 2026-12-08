// --- SSE Event Types ---

export interface SSEEvent {
  event?: string;
  data: string;
}

export interface AgentTurnStartEvent {
  agent: string;
  input: string;
}

export interface InferenceStartEvent {
  model: string;
  engine: string;
  turn: number;
}

export interface InferenceEndEvent {
  model: string;
  engine: string;
  turn: number;
}

// --- Chat Types ---

export interface ToolCallInfo {
  id: string;
  tool: string;
  /** The stream's `call_id`, which tells parallel calls of one tool apart. */
  callId?: string;
  arguments: string;
  status: 'running' | 'success' | 'error';
  result?: string;
  latency?: number;
}

/**
 * How an approval request stands. `pending` waits for the operator; the rest
 * are the server's `approval_decision` statuses, plus `ended` for one this
 * version does not know.
 */
export type ToolApprovalStatus =
  | 'pending'
  | 'claimed'
  | 'denied'
  | 'expired'
  | 'cancelled'
  | 'conflict'
  | 'busy'
  | 'unavailable'
  | 'executed'
  | 'failed'
  | 'unknown'
  | 'ended';

/**
 * The change a guarded call would make, prepared before it asks: chat's
 * agent controls send the summary, each change and the warnings. English,
 * from the server.
 */
export interface ApprovalPlan {
  summary: string;
  changes: string[];
  warnings: string[];
}

/** A guarded tool call that waits for the operator (`approval_required`). */
export interface ToolApproval {
  /** The approval id the decision endpoints take. */
  id: string;
  tool: string;
  target: string;
  /** `read`, `write`, `send`, `admin`, `privileged` or empty when unknown. */
  effect: string;
  /** The connector or MCP server the call goes to, when there is one. */
  service?: string;
  /** The provider's own claim about the effect; shown, never trusted. */
  advisory?: string;
  reason: string;
  description: string;
  /** The call's arguments, redacted by the server. */
  preview: Record<string, unknown>;
  /** The prepared change, for calls that change agents. */
  plan?: ApprovalPlan;
  /** When the request expires, in milliseconds on this device's clock. */
  deadline: number;
  runId: string;
  status: ToolApprovalStatus;
}

export interface TokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
}

export interface MessageTelemetry {
  engine?: string;
  model_id?: string;
  tokens_per_sec?: number;
  ttft_ms?: number;
  total_ms?: number;
  complexity_score?: number;
  complexity_tier?: string;
  suggested_max_tokens?: number;
}

export interface TimeRange {
  start?: string;
  end?: string;
}

export interface ResearchSource {
  ref: number;
  title?: string;
  sender?: string;
  date?: string;
  url?: string;
}

export interface ResearchSearchTrace {
  id: string;
  query: string;
  person?: string;
  timeRange?: TimeRange | string;
  status: 'pending' | 'complete';
  numHits?: number;
  topTitles?: string[];
}

export type ResearchEvent =
  | {
      type: 'search_call';
      arguments: {
        query: string;
        person?: string;
        time_range?: TimeRange | string;
      };
    }
  | {
      type: 'search_result';
      num_hits: number;
      top_titles?: string[];
      sources?: ResearchSource[];
    }
  | { type: 'synthesis'; text: string }
  | {
      type: 'system_metrics';
      power_w: number;
      energy_j: number;
      duration_s: number;
    }
  | { type: 'done'; usage?: TokenUsage }
  | { type: 'error'; message: string };

export interface LiveEnergyMetrics {
  power_w: number;
  energy_j: number;
  duration_s: number;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: number;
  toolCalls?: ToolCallInfo[];
  /** Guarded tool calls of this answer that asked for the operator's approval. */
  approvals?: ToolApproval[];
  researchTraces?: ResearchSearchTrace[];
  researchSources?: ResearchSource[];
  isResearch?: boolean;
  usage?: TokenUsage;
  telemetry?: MessageTelemetry;
  audio?: { url: string };
}

export interface Conversation {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  model: string;
  messages: ChatMessage[];
}

export interface ConversationStore {
  version: 1;
  conversations: Record<string, Conversation>;
  activeId: string | null;
}

// --- Stream State ---

export interface StreamState {
  conversationId: string | null;
  isStreaming: boolean;
  phase: string;
  elapsedMs: number;
  activeToolCalls: ToolCallInfo[];
  content: string;
}

// --- API Types ---

/** Where a model runs, as the server reports it: this machine or local network, or a hosted provider. */
export type ModelLocation = 'local' | 'cloud';

export interface ModelInfo {
  id: string;
  object: string;
  created: number;
  owned_by: string;
  location: ModelLocation;
  /** The server's key for the engine that serves the model, such as `ollama` or `lmstudio`. */
  engine?: string | null;
  /**
   * The cloud provider whose catalog listed the model, for models the server
   * doesn't list in `/v1/models` itself. Unset for the server's own models.
   */
  provider?: string;
}

/** Estimated energy and compute of one cloud reference model for the same tokens. */
export interface ProviderComparison {
  provider: string;
  label: string;
  energy_wh: number;
  energy_joules: number;
  flops: number;
}

/** `GET /v1/usage`: the session's local token usage. Token counts only, never prices. */
export interface UsageData {
  total_calls: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  session_start_ts: number;
  session_duration_hours: number;
  per_provider: ProviderComparison[];
}

export interface ServerInfo {
  model: string;
  agent: string | null;
  engine: string;
}

// --- Log Types ---

export interface LogEntry {
  timestamp: number;
  level: 'info' | 'warn' | 'error';
  category: 'server' | 'model' | 'chat' | 'tool';
  message: string;
}
