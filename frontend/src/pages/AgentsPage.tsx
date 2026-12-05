import { useEffect, useState, useCallback, useId, useRef } from 'react';
import type { KeyboardEvent, ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { toast } from 'sonner';
import { Menu } from '@base-ui/react/menu';
import { useAppStore } from '@/lib/store';
import {
  fetchManagedAgents,
  fetchAgentTasks,
  fetchAgentChannels,
  bindAgentChannel,
  unbindAgentChannel,
  fetchTemplates,
  createManagedAgent,
  pauseManagedAgent,
  resumeManagedAgent,
  deleteManagedAgent,
  runManagedAgent,
  recoverManagedAgent,
  askAgent,
  fetchLearningLog,
  triggerLearning,
  fetchAgentTraces,
  fetchAgentTrace,
  fetchManagedAgent,
  fetchAvailableTools,
  fetchModels,
  updateManagedAgent,
  fetchRecommendedModel,
  sendblueVerify,
  sendblueRegisterWebhook,
  sendblueTest,
  sendblueHealth,
} from '@/lib/api';
import type { AgentTask, ChannelBinding, AgentTemplate, ManagedAgent, LearningLogEntry, AgentTrace, AgentTraceDetail, ToolInfo } from '@/lib/api';
import { useAgentEvents } from '@/lib/useAgentEvents';
import type { AgentEvent } from '@/lib/useAgentEvents';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import {
  Plus,
  Bot,
  Pause,
  Play,
  Trash2,
  ChevronLeft,
  ListTodo,
  Brain,
  Zap,
  MoreHorizontal,
  AlertTriangle,
  DollarSign,
  Activity,
  MessageSquare,
  Settings,
  FileText,
  X,
  ChevronRight,
  Send,
  RefreshCw,
  Wifi,
  Database,
  Copy,
  Pencil,
  Loader2,
} from 'lucide-react';
import { SOURCE_CATALOG } from '@/types/connectors';
import type { ConnectRequest, SetupStep } from '@/types/connectors';
import { listConnectors, connectSource } from '@/lib/connectors-api';
import type { ToolCallInfo } from '@/types';
import { ToolCallCard } from '@/components/Chat/ToolCallCard';
import { getAgentSchedule, normalizeAgentSchedule } from '@/lib/agent-schedule';

// Class names are joined with template strings in this file, not cn():
// tailwind-merge reads text-footnote and text-callout as colours and would
// drop the text colour that sits next to them.

/** A form field: native select, textarea or input outside the Input primitive. */
const FIELD =
  'w-full rounded-lg border border-line-strong bg-field px-2.5 py-1.5 text-sm text-fg placeholder:text-fg-3 disabled:cursor-not-allowed disabled:opacity-60';
/** The compact field used in Advanced Settings. */
const FIELD_SM =
  'w-full rounded-md border border-line-strong bg-field px-2 py-1 text-xs text-fg placeholder:text-fg-3';
const FIELD_LABEL = 'mb-1 block text-sm font-medium text-fg-2';
const FIELD_LABEL_SM = 'mb-1 block text-xs text-fg-2';
/** A full-bleed button inside an overflow-hidden card draws its focus ring inside. */
const INSET_FOCUS = 'focus-visible:outline-offset-[-2px]';
const LINK = 'text-tint underline underline-offset-2 hover:text-tint-hover';

// ---------------------------------------------------------------------------
// Status helpers
// ---------------------------------------------------------------------------

/** Badge and dot classes per agent or task status. Cyan marks a live run only. */
const STATUS_TONE: Record<string, { badge: string; dot: string }> = {
  idle: { badge: 'bg-positive/10 text-positive', dot: 'bg-positive' },
  running: { badge: 'bg-tint-soft text-tint', dot: 'bg-tint' },
  active: { badge: 'bg-tint-soft text-tint', dot: 'bg-tint' },
  completed: { badge: 'bg-positive/10 text-positive', dot: 'bg-positive' },
  paused: { badge: 'bg-fill-2 text-fg-2', dot: 'bg-fg-3' },
  pending: { badge: 'bg-fill-2 text-fg-2', dot: 'bg-fg-3' },
  archived: { badge: 'bg-fill-2 text-fg-2', dot: 'bg-fg-3' },
  error: { badge: 'bg-danger/10 text-danger', dot: 'bg-danger' },
  failed: { badge: 'bg-danger/10 text-danger', dot: 'bg-danger' },
  needs_attention: { badge: 'bg-caution/10 text-caution', dot: 'bg-caution' },
  budget_exceeded: { badge: 'bg-caution/10 text-caution', dot: 'bg-caution' },
  stalled: { badge: 'bg-caution/10 text-caution', dot: 'bg-caution' },
};
const NEUTRAL_TONE = { badge: 'bg-fill-2 text-fg-2', dot: 'bg-fg-3' };

function statusTone(status: string) {
  return STATUS_TONE[status] ?? NEUTRAL_TONE;
}

/** "needs_attention" → "Needs attention". */
function statusLabel(status: string): string {
  const words = status.replace(/_/g, ' ').trim();
  return words ? words[0].toUpperCase() + words.slice(1) : 'Unknown';
}

function StatusBadge({ status }: { status: string }) {
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${statusTone(status).badge}`}>
      {statusLabel(status)}
    </span>
  );
}

/** A coloured dot. Always pair it with a visible status label. */
function StatusDot({ status }: { status: string }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-block size-2 shrink-0 rounded-full ${statusTone(status).dot}`}
    />
  );
}

/**
 * A live region that stays mounted, so screen readers announce the message
 * when it appears. Errors use role="alert", everything else role="status".
 */
function LiveMessage({
  tone,
  className,
  children,
}: {
  tone: 'status' | 'error';
  className: string;
  children?: ReactNode;
}) {
  return (
    <div role={tone === 'error' ? 'alert' : 'status'}>
      {children ? <p className={className}>{children}</p> : null}
    </div>
  );
}

function formatCost(cost?: number): string {
  if (cost === undefined || cost === null) return '—';
  return `$${cost.toFixed(4)}`;
}

function formatRelativeTime(ts?: number | null): string {
  if (!ts) return 'Never';
  const diff = Date.now() - ts * 1000;
  const mins = Math.floor(diff / 60000);
  if (mins < 1) return 'Just now';
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function formatSchedule(type?: string, value?: string): string {
  if (!type || type === 'manual') return 'Manual';
  if (type === 'cron' && value) {
    // Try to display human-readable for common cron patterns
    const parts = value.trim().split(/\s+/);
    if (parts.length === 5) {
      const [min, hour, , , dow] = parts;
      const hourNum = parseInt(hour, 10);
      const formatHour = (h: number) => {
        if (h === 0) return '12:00 AM';
        if (h < 12) return `${h}:00 AM`;
        if (h === 12) return '12:00 PM';
        return `${h - 12}:00 PM`;
      };
      // Daily pattern: 0 H * * *
      if (min === '0' && !isNaN(hourNum) && parts[2] === '*' && parts[3] === '*' && dow === '*') {
        return `Daily at ${formatHour(hourNum)}`;
      }
      // Weekly pattern: 0 H * * days
      if (min === '0' && !isNaN(hourNum) && parts[2] === '*' && parts[3] === '*' && dow !== '*') {
        const DAY_NAMES: Record<string, string> = { '1': 'Mon', '2': 'Tue', '3': 'Wed', '4': 'Thu', '5': 'Fri', '6': 'Sat', '7': 'Sun' };
        const dayList = dow.split(',').map(d => DAY_NAMES[d] || d).join(', ');
        return `Weekly on ${dayList} at ${formatHour(hourNum)}`;
      }
    }
    return `Cron: ${value}`;
  }
  if (type === 'cron') return 'Cron';
  if (type === 'interval' && value) {
    const total = parseInt(value);
    if (!isNaN(total) && total > 0) {
      const h = Math.floor(total / 3600);
      const m = Math.floor((total % 3600) / 60);
      const s = total % 60;
      const parts: string[] = [];
      if (h > 0) parts.push(`${h}h`);
      if (m > 0) parts.push(`${m}m`);
      if (s > 0) parts.push(`${s}s`);
      return `Every ${parts.join(' ') || '0s'}`;
    }
    return `Every ${value}`;
  }
  return type || 'Manual';
}

function formatAgentSchedule(agent: ManagedAgent): string {
  const { type, value } = getAgentSchedule(agent);
  return formatSchedule(type, value);
}

// ---------------------------------------------------------------------------
// Launch Wizard
// ---------------------------------------------------------------------------

const CATEGORY_MAP: Record<string, string> = {
  communication: 'Communication',
  channel: 'Communication',
  search: 'Search & Browse',
  browser: 'Search & Browse',
  code: 'Code & Dev',
  system: 'Code & Dev',
  filesystem: 'Files & Data',
  memory: 'Memory & Knowledge',
  knowledge_graph: 'Memory & Knowledge',
  reasoning: 'Reasoning & AI',
  math: 'Reasoning & AI',
  inference: 'Reasoning & AI',
  agents: 'Reasoning & AI',
  media: 'Media',
};

const TOOL_NAME_FALLBACK: Record<string, string> = {
  file_read: 'Files & Data',
  file_write: 'Files & Data',
  pdf_extract: 'Files & Data',
  db_query: 'Files & Data',
  http_request: 'Files & Data',
  apply_patch: 'Code & Dev',
  git_status: 'Code & Dev',
  git_diff: 'Code & Dev',
  git_log: 'Code & Dev',
  git_commit: 'Code & Dev',
  channel_send: 'Communication',
  channel_list: 'Communication',
  channel_status: 'Communication',
};

const CATEGORY_ORDER = [
  'Communication', 'Search & Browse', 'Code & Dev', 'Files & Data',
  'Memory & Knowledge', 'Reasoning & AI', 'Media',
];

const POPULAR_TOOLS = new Set([
  'slack', 'email', 'telegram', 'whatsapp',
  'web_search', 'browser',
  'code_interpreter', 'shell_exec', 'git_status', 'git_diff',
  'file_read', 'file_write', 'pdf_extract',
  'retrieval', 'memory_store',
  'think', 'llm', 'calculator',
  'image_generate',
]);

const BROWSER_SUB_TOOLS = [
  'browser_navigate', 'browser_click', 'browser_type',
  'browser_screenshot', 'browser_extract', 'browser_axtree',
];

function parseIntervalParts(val: string): { hours: number; minutes: number; seconds: number } {
  const total = parseInt(val) || 0;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  return { hours, minutes, seconds };
}

function serializeInterval(hours: number, minutes: number, seconds: number): string {
  return String(hours * 3600 + minutes * 60 + seconds);
}

interface WizardState {
  step: 1 | 2;
  templateId: string;
  templateData: AgentTemplate | null;
  name: string;
  instruction: string;
  model: string;
  scheduleType: string;
  scheduleValue: string;
  selectedTools: string[];
  budget: string;
  routerPolicy: string;
  memoryExtraction: string;
  observationCompression: string;
  retrievalStrategy: string;
  taskDecomposition: string;
  maxTurns: number;
  temperature: number;
}


const TEMPLATE_INSTRUCTIONS: Record<string, string> = {
  'daily-briefing': 'Every morning, give me a fun quote of the day, summarize my top important emails, list any meetings today from my calendar, and tell me the weather for [my city].',
  'daily_briefing': 'Every morning, give me a fun quote of the day, summarize my top important emails, list any meetings today from my calendar, and tell me the weather for [my city].',
  'research-monitor': 'Search for the latest news and papers on [your topic]. Summarize the top 3 most relevant findings and explain why they matter.',
  'research_monitor': 'Search for the latest news and papers on [your topic]. Summarize the top 3 most relevant findings and explain why they matter.',
  'code-reviewer': 'Review the latest commits in [repo]. Check for bugs, security issues, and style violations. Summarize findings with file paths and line numbers.',
  'code_reviewer': 'Review the latest commits in [repo]. Check for bugs, security issues, and style violations. Summarize findings with file paths and line numbers.',
  'meeting-prep': 'Before my next meeting, pull context from my emails, messages, and past meetings with the attendees. Summarize key topics and suggest talking points.',
  'meeting_prep': 'Before my next meeting, pull context from my emails, messages, and past meetings with the attendees. Summarize key topics and suggest talking points.',
  'personal_deep_research': 'Search across all my personal data — messages, emails, meetings, documents, and notes — to answer [my question]. Cite your sources.',
  'inbox_triager': 'Check my recent emails and messages. Categorize them by priority (urgent, important, FYI, spam). Summarize the top items I should act on.',
};

/** Help text under a field. Reference it from the field with aria-describedby. */
function FieldHint({ id, children }: { id: string; children: ReactNode }) {
  return (
    <p id={id} className="mt-1 text-footnote text-fg-3">
      {children}
    </p>
  );
}

// ---------------------------------------------------------------------------
// Actions that report their own failures
// ---------------------------------------------------------------------------

const CHECK_SERVER = 'Check that the ALP server is running, then try again.';

/**
 * Shows a failed action as an error toast. The title says what failed; the
 * description gives the server's reason, when it sent one, then what to do.
 */
export function reportFailure(title: string, err: unknown, fix: string = CHECK_SERVER): void {
  const reason = err instanceof Error ? err.message.trim() : '';
  // The API helpers' bare status ("Failed: 500") tells the reader nothing.
  const informative = reason !== '' && !/^Failed: \d+$/.test(reason);
  const sentence = /[.!?…]$/.test(reason) ? reason : `${reason}.`;
  toast.error(title, { description: informative ? `${sentence} ${fix}` : fix });
}

/** Saves the agent's instruction. Resolves to false, after a toast, when it failed. */
export async function saveAgentInstruction(agent: ManagedAgent, instruction: string): Promise<boolean> {
  try {
    await updateManagedAgent(agent.id, { config: { ...(agent.config || {}), instruction: instruction.trim() } });
    return true;
  } catch (err) {
    reportFailure(
      'Couldn’t save the instruction',
      err,
      'Your text is still in the editor. Check that the ALP server is running, then choose Save Instruction again.',
    );
    return false;
  }
}

/** Switches the agent's model. Resolves to false, after a toast, when it failed. */
export async function changeAgentModel(agent: ManagedAgent, model: string): Promise<boolean> {
  try {
    await updateManagedAgent(agent.id, { config: { ...(agent.config || {}), model } });
    return true;
  } catch (err) {
    reportFailure(
      `Couldn’t switch to ${model}`,
      err,
      'The agent keeps its current model. Check that the ALP server is running, then choose the model again.',
    );
    return false;
  }
}

/** Connects a data source. Resolves to false, after a toast, when it failed. */
export async function connectAgentSource(id: string, name: string, req: ConnectRequest): Promise<boolean> {
  try {
    await connectSource(id, req);
    return true;
  } catch (err) {
    reportFailure(
      `Couldn’t connect ${name}`,
      err,
      'Check the details you entered and that the ALP server is running, then choose Connect again.',
    );
    return false;
  }
}

/** Connects a messaging channel such as Slack. Resolves to false, after a toast, when it failed. */
export async function connectMessagingChannel(
  agentId: string,
  channel: { type: string; name: string },
  config: Record<string, string>,
): Promise<boolean> {
  try {
    await bindAgentChannel(agentId, channel.type, config);
    return true;
  } catch (err) {
    reportFailure(
      `Couldn’t connect ${channel.name}`,
      err,
      `Check the tokens you entered and that the ALP server is running, then choose Connect ${channel.name} again.`,
    );
    return false;
  }
}

/** Removes a messaging channel. Resolves to false, after a toast, when it failed. */
export async function removeMessagingChannel(agentId: string, bindingId: string, name: string): Promise<boolean> {
  try {
    await unbindAgentChannel(agentId, bindingId);
    return true;
  } catch (err) {
    reportFailure(
      `Couldn’t remove ${name}`,
      err,
      `${name} is still connected. Check that the ALP server is running, then try again.`,
    );
    return false;
  }
}

/** Starts a learning pass. Resolves to false, after a toast, when it failed. */
export async function runAgentLearning(agentId: string): Promise<boolean> {
  try {
    await triggerLearning(agentId);
    return true;
  } catch (err) {
    reportFailure(
      'Couldn’t run learning',
      err,
      'Check that the ALP server is running, then choose Run Learning again.',
    );
    return false;
  }
}

/**
 * Re-creates the SendBlue bridge by binding the channel again with its saved
 * settings. Resolves to false, after a toast, when it failed.
 */
export async function reconnectSendBlue(agentId: string, binding: ChannelBinding): Promise<boolean> {
  try {
    await unbindAgentChannel(agentId, binding.id);
  } catch (err) {
    reportFailure('Couldn’t reconnect iMessage / SMS', err);
    return false;
  }
  try {
    await bindAgentChannel(agentId, 'sendblue', binding.config || {});
    return true;
  } catch (err) {
    reportFailure(
      'Couldn’t reconnect iMessage / SMS',
      err,
      'The old connection was removed. Choose Set Up and enter your SendBlue API key and secret again.',
    );
    return false;
  }
}

// ---------------------------------------------------------------------------
// ToolsPicker — dev-inventory style tool selector used by the launch wizard
// ---------------------------------------------------------------------------

const TOOL_CATEGORY_ORDER = [
  'filesystem',
  'system',
  'code',
  'vcs',
  'storage',
  'memory',
  'knowledge',
  'knowledge_graph',
  'search',
  'network',
  'browser',
  'database',
  'data',
  'math',
  'reasoning',
  'inference',
  'media',
  'audio',
  'skill',
  'channel',
  'communication',
  'other',
];

const TOOL_CATEGORY_LABELS: Record<string, string> = {
  filesystem: 'filesystem',
  system: 'shell & exec',
  code: 'code & repl',
  vcs: 'git',
  storage: 'memory · storage',
  memory: 'memory',
  knowledge: 'knowledge',
  knowledge_graph: 'knowledge graph',
  search: 'search',
  network: 'network',
  browser: 'browser',
  database: 'database',
  data: 'data',
  math: 'math',
  reasoning: 'reasoning',
  inference: 'inference',
  media: 'media',
  audio: 'audio',
  skill: 'skills',
  channel: 'channel primitives',
  communication: 'channels',
  other: 'other',
};

/** Where the tool list stands: still loading, failed, or loaded. */
export type ToolsLoadState = 'loading' | 'error' | 'ready';

export function ToolsPicker({
  tools,
  selected,
  onChange,
  loadState = 'ready',
  onRetry,
}: {
  tools: ToolInfo[];
  selected: string[];
  onChange: (next: string[]) => void;
  loadState?: ToolsLoadState;
  onRetry?: () => void;
}) {
  const [hovered, setHovered] = useState<ToolInfo | null>(null);
  const labelId = useId();
  const descriptionId = useId();

  // Channels (source === 'channel') live in ChannelRegistry and aren't
  // directly callable by the LLM — the agent talks to them through the
  // `channel_send` tool. Showing them in the tools picker is misleading,
  // so filter them out; channel bindings are configured separately.
  const tollableTools = tools.filter((t) => t.source !== 'channel');

  // Group by category, respecting the preferred order then alphabetical.
  const grouped = (() => {
    const buckets: Record<string, ToolInfo[]> = {};
    for (const t of tollableTools) {
      const cat = TOOL_CATEGORY_ORDER.includes(t.category) ? t.category : 'other';
      (buckets[cat] ||= []).push(t);
    }
    for (const cat of Object.keys(buckets)) {
      buckets[cat].sort((a, b) => a.name.localeCompare(b.name));
    }
    return TOOL_CATEGORY_ORDER
      .filter((cat) => buckets[cat]?.length)
      .map((cat) => ({ category: cat, items: buckets[cat] }));
  })();

  const configurable = tollableTools.filter((t) => t.configured).map((t) => t.name);
  const allSelected =
    configurable.length > 0 && configurable.every((n) => selected.includes(n));

  const toggle = (name: string) => {
    const next = selected.includes(name)
      ? selected.filter((t) => t !== name)
      : [...selected, name];
    onChange(next);
  };

  const credentialHint = (tool: ToolInfo) =>
    `Needs ${tool.credential_keys.join(', ') || 'credentials'}`;

  const hint = hovered
    ? hovered.configured
      ? hovered.description || hovered.name
      : credentialHint(hovered)
    : 'Hover over or focus a tool to see what it does.';

  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between">
        <span id={labelId} className="block text-callout font-medium text-fg-2">
          Tools
        </span>
        <div className="flex items-center gap-2 font-mono text-footnote text-fg-3">
          <span>
            <span className="font-medium text-fg">{selected.length}</span> of{' '}
            {tollableTools.length} selected
          </span>
          <span aria-hidden="true">·</span>
          <button
            type="button"
            onClick={() => onChange(allSelected ? [] : configurable)}
            disabled={tools.length === 0}
            className="rounded font-mono text-footnote text-fg-2 underline underline-offset-2 transition-colors hover:text-fg disabled:cursor-default disabled:no-underline disabled:opacity-60"
          >
            {allSelected ? 'Deselect All' : 'Select All'}
          </button>
        </div>
      </div>
      <p id={descriptionId} className="mb-2 text-footnote text-fg-3">
        What the agent is allowed to call. An empty selection makes a
        chat-only agent.
      </p>
      {loadState === 'error' ? (
        <div className="flex items-center gap-3 rounded-lg border border-danger/40 bg-danger/10 px-3 py-2">
          <p role="alert" className="min-w-0 flex-1 text-xs text-danger">
            Couldn’t load the available tools. Check that the ALP server is running, then choose Try Again.
          </p>
          {onRetry && (
            <Button variant="outline" size="xs" onClick={onRetry}>
              Try Again
            </Button>
          )}
        </div>
      ) : tools.length === 0 ? (
        <div
          role="status"
          className="rounded-lg border border-line bg-fill-1 px-3 py-2 text-xs text-fg-3"
        >
          {loadState === 'loading'
            ? 'Loading available tools…'
            : 'No tools are available. The agent will be chat-only.'}
        </div>
      ) : (
        <div
          className="overflow-hidden rounded-lg border border-line bg-fill-1"
          onMouseLeave={() => setHovered(null)}
        >
          <div
            role="group"
            aria-labelledby={labelId}
            aria-describedby={descriptionId}
            className="max-h-[200px] overflow-y-auto px-2.5 py-2"
          >
            {grouped.map(({ category, items }, idx) => (
              <div key={category} className={idx === 0 ? undefined : 'mt-2.5'}>
                <div className="mb-1.5 flex items-center gap-1.5 font-mono text-footnote uppercase tracking-[0.1em] text-fg-3">
                  <span aria-hidden="true">─</span>
                  <span>{TOOL_CATEGORY_LABELS[category] || category}</span>
                  <span aria-hidden="true" className="mb-[3px] flex-1 border-b border-dashed border-line" />
                </div>
                <div className="flex flex-wrap gap-1">
                  {items.map((tool) => {
                    const isSelected = selected.includes(tool.name);
                    const disabled = !tool.configured;
                    const tone = disabled
                      ? 'cursor-not-allowed border-dashed border-line bg-canvas text-fg-3'
                      : isSelected
                        ? 'border-tint bg-tint-soft text-tint active:scale-[0.97]'
                        : 'border-line bg-canvas text-fg-2 hover:border-line-strong hover:text-fg active:scale-[0.97]';
                    return (
                      // Unconfigured tools stay focusable (aria-disabled) so
                      // keyboard users can still read which credentials they need.
                      <button
                        key={tool.name}
                        type="button"
                        aria-pressed={isSelected}
                        aria-disabled={disabled || undefined}
                        onClick={() => {
                          if (!disabled) toggle(tool.name);
                        }}
                        onMouseEnter={() => setHovered(tool)}
                        onFocus={() => setHovered(tool)}
                        className={`inline-flex items-center gap-[5px] rounded border py-[3px] pr-[7px] pl-[5px] font-mono text-footnote leading-[1.2] transition-[background-color,color,border-color,transform] duration-100 motion-reduce:transform-none ${tone}`}
                      >
                        <span aria-hidden="true" className={isSelected ? undefined : 'opacity-70'}>
                          {disabled ? '⨯' : isSelected ? '▣' : '□'}
                        </span>
                        <span>{tool.name}</span>
                        {disabled && <span className="sr-only">, {credentialHint(tool)}</span>}
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
          {/* Description of the hovered or focused tool */}
          <div className="flex min-h-[26px] items-start gap-2 border-t border-line bg-canvas px-2.5 py-1.5 font-mono text-footnote text-fg-3">
            <span
              aria-hidden="true"
              className={
                hovered ? (hovered.configured ? 'text-fg-2' : 'text-caution') : undefined
              }
            >
              {hovered ? (hovered.configured ? '▸' : '!') : '·'}
            </span>
            {hovered && <span className="font-medium text-fg">{hovered.name}</span>}
            <span className="min-w-0 flex-1 whitespace-normal break-words leading-[1.4] text-fg-3">
              {hovered ? `— ${hint}` : hint}
            </span>
          </div>
        </div>
      )}
    </div>
  );
}

const WEEKDAYS = [
  { short: 'Mon', long: 'Monday' },
  { short: 'Tue', long: 'Tuesday' },
  { short: 'Wed', long: 'Wednesday' },
  { short: 'Thu', long: 'Thursday' },
  { short: 'Fri', long: 'Friday' },
  { short: 'Sat', long: 'Saturday' },
  { short: 'Sun', long: 'Sunday' },
] as const;

function LaunchWizard({
  templates,
  onClose,
  onLaunched,
}: {
  templates: AgentTemplate[];
  onClose: () => void;
  onLaunched: () => void;
}) {
  const UNIVERSAL_DEFAULTS = {
    memoryExtraction: 'structured_json',
    observationCompression: 'summarize',
    retrievalStrategy: 'sqlite',
    taskDecomposition: 'hierarchical',
    maxTurns: 25,
    temperature: 0.3,
  };

  const [wizard, setWizard] = useState<WizardState>({
    step: 1,
    templateId: '',
    templateData: null,
    name: '',
    instruction: '',
    model: '',
    scheduleType: 'manual',
    scheduleValue: '',
    selectedTools: [],
    budget: '',
    routerPolicy: '',
    ...UNIVERSAL_DEFAULTS,
  });
  const [launching, setLaunching] = useState(false);
  const [recommendedModel, setRecommendedModel] = useState('');
  const [availableTools, setAvailableTools] = useState<ToolInfo[]>([]);
  const [toolsState, setToolsState] = useState<ToolsLoadState>('loading');
  const models = useAppStore((s) => s.models);
  const fid = useId();
  const ids = {
    name: `${fid}-name`,
    instruction: `${fid}-instruction`,
    instructionHint: `${fid}-instruction-hint`,
    model: `${fid}-model`,
    schedule: `${fid}-schedule`,
    memory: `${fid}-memory`,
    memoryHint: `${fid}-memory-hint`,
    compression: `${fid}-compression`,
    compressionHint: `${fid}-compression-hint`,
    retrieval: `${fid}-retrieval`,
    retrievalHint: `${fid}-retrieval-hint`,
    decomposition: `${fid}-decomposition`,
    decompositionHint: `${fid}-decomposition-hint`,
    maxTurns: `${fid}-max-turns`,
    temperature: `${fid}-temperature`,
    budget: `${fid}-budget`,
    scheduleType: `${fid}-schedule-type`,
  };

  const loadTools = useCallback(() => {
    setToolsState('loading');
    fetchAvailableTools().then((tools) => {
      setAvailableTools(tools);
      setToolsState('ready');
    }).catch(() => setToolsState('error'));
  }, []);

  useEffect(() => {
    fetchRecommendedModel().then((r) => {
      setRecommendedModel(r.model);
      if (!wizard.model) {
        setWizard((w) => ({ ...w, model: r.model }));
      }
    }).catch(() => {});
    loadTools();
  }, [loadTools]);

  function selectTemplate(tpl: AgentTemplate | null) {
    if (tpl) {
      setWizard((w) => ({
        ...w,
        step: 2,
        templateId: tpl.id,
        templateData: tpl,
        name: '',
        instruction: (tpl as any).instruction || TEMPLATE_INSTRUCTIONS[tpl.id] || '',
        model: recommendedModel || w.model,
        scheduleType: (tpl as any).schedule_type || 'manual',
        scheduleValue: (tpl as any).schedule_value || '',
        selectedTools: (tpl as any).tools || [],
        memoryExtraction: (tpl as any).memory_extraction || UNIVERSAL_DEFAULTS.memoryExtraction,
        observationCompression: (tpl as any).observation_compression || UNIVERSAL_DEFAULTS.observationCompression,
        retrievalStrategy: (tpl as any).retrieval_strategy || UNIVERSAL_DEFAULTS.retrievalStrategy,
        taskDecomposition: (tpl as any).task_decomposition || UNIVERSAL_DEFAULTS.taskDecomposition,
        maxTurns: (tpl as any).max_turns || UNIVERSAL_DEFAULTS.maxTurns,
        temperature: (tpl as any).temperature ?? UNIVERSAL_DEFAULTS.temperature,
      }));
    } else {
      setWizard((w) => ({
        ...w,
        step: 2,
        templateId: '',
        templateData: null,
        name: '',
        instruction: '',
        model: recommendedModel || w.model,
        scheduleType: 'manual',
        scheduleValue: '',
        selectedTools: [],
        ...UNIVERSAL_DEFAULTS,
      }));
    }
  }

  async function handleLaunch() {
    if (!wizard.name.trim()) { toast.error('Enter a name for the agent.'); return; }
    setLaunching(true);
    try {
      const { type: apiScheduleType, value: apiScheduleValue } = normalizeAgentSchedule(
        wizard.scheduleType,
        wizard.scheduleValue,
      );

      const config: Record<string, unknown> = {
        schedule_type: apiScheduleType,
        schedule_value: apiScheduleValue || undefined,
        tools: wizard.selectedTools,
        learning_enabled: !!wizard.routerPolicy,
        memory_extraction: wizard.memoryExtraction,
        observation_compression: wizard.observationCompression,
        retrieval_strategy: wizard.retrievalStrategy,
        task_decomposition: wizard.taskDecomposition,
        max_turns: wizard.maxTurns,
        temperature: wizard.temperature,
      };
      if (wizard.budget) config.budget = parseFloat(wizard.budget);
      if (wizard.instruction.trim()) config.instruction = wizard.instruction.trim();
      if (wizard.model) config.model = wizard.model;
      if (wizard.routerPolicy) config.router_policy = wizard.routerPolicy;

      await createManagedAgent({
        name: wizard.name.trim(),
        template_id: wizard.templateId || undefined,
        config,
      });
      toast.success(`Agent “${wizard.name}” created`);
      onLaunched();
    } catch (err: any) {
      toast.error('Couldn’t create the agent', {
        description: err.message || 'Check that the ALP server is running, then try again.',
      });
    } finally {
      setLaunching(false);
    }
  }

  const formatScheduleLabel = (type: string, value: string) => {
    if (type === 'manual') return 'Manual (run on demand)';
    if (type === 'cron') return `Cron: ${value}`;
    if (type === 'interval') {
      const secs = parseInt(value, 10);
      if (secs >= 3600) return `Every ${secs / 3600}h`;
      if (secs >= 60) return `Every ${secs / 60}m`;
      return `Every ${secs}s`;
    }
    return type;
  };

  const hourLabel = (i: number) =>
    i === 0 ? '12 AM' : i < 12 ? `${i} AM` : i === 12 ? '12 PM' : `${i - 12} PM`;
  const hourOptions = Array.from({ length: 24 }, (_, i) => (
    <option key={i} value={String(i)}>{hourLabel(i)}</option>
  ));
  const scheduleHour = (() => {
    const m = wizard.scheduleValue.match(/^0\s+(\d+)\s/);
    return m ? m[1] : '9';
  })();
  const templateCard =
    'flex flex-col items-start rounded-lg border border-line bg-fill-1 p-4 text-left transition-colors hover:border-line-strong hover:bg-fill-2';
  const showInstructionHint = wizard.instruction.includes('[');

  return (
    <Dialog
      open
      disablePointerDismissal
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        {wizard.step === 1 ? (
          // ── Step 1: Template Selection ──
          <>
            <div className="pr-8">
              <DialogTitle>New Agent</DialogTitle>
              <DialogDescription className="mt-1">
                Start from a template, or build a custom agent from scratch.
              </DialogDescription>
            </div>
            <div className="grid grid-cols-2 gap-3">
              {templates.map((tpl) => {
                const tplTools = (tpl as any).tools as string[] | undefined;
                return (
                  <button
                    key={tpl.id}
                    type="button"
                    onClick={() => selectTemplate(tpl)}
                    className={templateCard}
                  >
                    <span className="mb-1 flex items-center gap-2">
                      <span aria-hidden="true" className="text-lg">{(tpl as any).icon || '🤖'}</span>
                      <span className="text-sm font-semibold text-fg">{tpl.name}</span>
                    </span>
                    <span className="mt-1 block text-xs text-fg-2">{tpl.description}</span>
                    {tplTools && (
                      <span className="mt-2 flex flex-wrap gap-1">
                        {tplTools.slice(0, 4).map((t) => (
                          <span key={t} className="rounded bg-agent-soft px-1.5 py-0.5 text-xs text-agent">
                            {t}
                          </span>
                        ))}
                        {tplTools.length > 4 && (
                          <span className="rounded px-1.5 py-0.5 text-xs text-fg-3">
                            +{tplTools.length - 4}
                            <span className="sr-only"> more tools</span>
                          </span>
                        )}
                      </span>
                    )}
                  </button>
                );
              })}
              <button type="button" onClick={() => selectTemplate(null)} className={templateCard}>
                <span className="mb-1 flex items-center gap-2">
                  <span aria-hidden="true" className="text-lg">⚙️</span>
                  <span className="text-sm font-semibold text-fg">Custom Agent</span>
                </span>
                <span className="mt-1 block text-xs text-fg-2">
                  Start from scratch. Pick your own tools, schedule, and behavior.
                </span>
              </button>
            </div>
          </>
        ) : (
          // ── Step 2: Configuration ──
          <>
            <div className="flex items-center gap-2 pr-8">
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label="Back to Templates"
                onClick={() => setWizard((w) => ({ ...w, step: 1 }))}
              >
                <ChevronLeft aria-hidden="true" />
              </Button>
              <DialogTitle>
                {wizard.templateData ? `New ${wizard.templateData.name}` : 'New Custom Agent'}
              </DialogTitle>
            </div>

            <div className="space-y-4">
              {/* Name */}
              <div>
                <label htmlFor={ids.name} className={FIELD_LABEL}>Agent Name</label>
                <Input
                  id={ids.name}
                  autoFocus
                  required
                  value={wizard.name}
                  onChange={(e) => setWizard((w) => ({ ...w, name: e.target.value }))}
                  placeholder="e.g. AI Research Tracker"
                  className="h-9"
                />
              </div>

              {/* Instruction */}
              <div>
                <label htmlFor={ids.instruction} className={FIELD_LABEL}>What should this agent do?</label>
                <textarea
                  id={ids.instruction}
                  aria-describedby={showInstructionHint ? ids.instructionHint : undefined}
                  value={wizard.instruction}
                  onChange={(e) => setWizard((w) => ({ ...w, instruction: e.target.value }))}
                  placeholder="e.g. Monitor the latest research papers on reasoning and chain-of-thought in LLMs"
                  rows={3}
                  className={`${FIELD} resize-none`}
                />
                {showInstructionHint && (
                  <p id={ids.instructionHint} className="mt-1 text-footnote text-caution">
                    Replace the [bracketed text] with your own values.
                  </p>
                )}
              </div>

              {/* Tools picker */}
              <ToolsPicker
                tools={availableTools}
                loadState={toolsState}
                onRetry={loadTools}
                selected={wizard.selectedTools}
                onChange={(next) =>
                  setWizard((w) => ({ ...w, selectedTools: next }))
                }
              />

              {/* Model + Schedule row */}
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label htmlFor={ids.model} className={FIELD_LABEL}>Intelligence</label>
                  <select
                    id={ids.model}
                    value={wizard.model}
                    onChange={(e) => setWizard((w) => ({ ...w, model: e.target.value }))}
                    className={FIELD}
                  >
                    {models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.id}{m.id === recommendedModel ? ' (recommended)' : ''}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor={ids.schedule} className={FIELD_LABEL}>Schedule</label>
                  <select
                    id={ids.schedule}
                    value={wizard.scheduleType}
                    onChange={(e) => setWizard((w) => ({ ...w, scheduleType: e.target.value, scheduleValue: e.target.value === 'manual' ? '' : w.scheduleValue }))}
                    className={FIELD}
                  >
                    <option value="manual">Manual (run on demand)</option>
                    <option value="daily">Daily</option>
                    <option value="weekly">Weekly</option>
                    <option value="hourly">Every N hours</option>
                    <option value="cron">Custom (cron expression)</option>
                  </select>
                  {wizard.scheduleType === 'daily' && (
                    <select
                      aria-label="Time of day"
                      value={scheduleHour}
                      onChange={(e) => setWizard((w) => ({ ...w, scheduleValue: `0 ${e.target.value} * * *` }))}
                      className={`${FIELD_SM} mt-1.5`}
                    >
                      {hourOptions}
                    </select>
                  )}
                  {wizard.scheduleType === 'weekly' && (
                    <div className="mt-1.5 space-y-1.5">
                      <div role="group" aria-label="Days" className="flex gap-1">
                        {WEEKDAYS.map(({ short, long }, idx) => {
                          const dayNum = String(idx + 1);
                          const cronParts = wizard.scheduleValue.match(/\*\s+\*\s+(.+)$/);
                          const selectedDays = cronParts ? cronParts[1].split(',') : [];
                          const isSelected = selectedDays.includes(dayNum);
                          return (
                            <button
                              key={short}
                              type="button"
                              aria-pressed={isSelected}
                              aria-label={long}
                              onClick={() => {
                                const newDays = isSelected ? selectedDays.filter(d => d !== dayNum) : [...selectedDays, dayNum].sort();
                                const hourMatch = wizard.scheduleValue.match(/^0\s+(\d+)\s/);
                                const hour = hourMatch ? hourMatch[1] : '9';
                                setWizard((w) => ({ ...w, scheduleValue: newDays.length > 0 ? `0 ${hour} * * ${newDays.join(',')}` : '' }));
                              }}
                              className={`rounded border px-1.5 py-1 text-xs font-medium transition-colors ${
                                isSelected
                                  ? 'border-tint bg-tint text-on-tint'
                                  : 'border-line bg-canvas text-fg-2 hover:bg-fill-1 hover:text-fg'
                              }`}
                            >
                              {short}
                            </button>
                          );
                        })}
                      </div>
                      <select
                        aria-label="Time of day"
                        value={scheduleHour}
                        onChange={(e) => {
                          const cronParts = wizard.scheduleValue.match(/\*\s+\*\s+(.+)$/);
                          const days = cronParts ? cronParts[1] : '1';
                          setWizard((w) => ({ ...w, scheduleValue: `0 ${e.target.value} * * ${days}` }));
                        }}
                        className={FIELD_SM}
                      >
                        {hourOptions}
                      </select>
                    </div>
                  )}
                  {wizard.scheduleType === 'hourly' && (
                    <div className="mt-1.5 flex items-center gap-2 text-xs text-fg-2">
                      <span>Every</span>
                      <input
                        type="number" min="1" max="24"
                        aria-label="Hours between runs"
                        value={(() => { const secs = parseInt(wizard.scheduleValue || '0', 10); return secs > 0 ? Math.round(secs / 3600) : 1; })()}
                        onChange={(e) => {
                          const hrs = Math.min(24, Math.max(1, parseInt(e.target.value, 10) || 1));
                          setWizard((w) => ({ ...w, scheduleValue: String(hrs * 3600) }));
                        }}
                        className="w-14 rounded-md border border-line-strong bg-field px-2 py-1 text-center text-xs text-fg"
                      />
                      <span>hours</span>
                    </div>
                  )}
                  {wizard.scheduleType === 'cron' && (
                    <input
                      aria-label="Cron expression"
                      value={wizard.scheduleValue}
                      onChange={(e) => setWizard((w) => ({ ...w, scheduleValue: e.target.value }))}
                      placeholder="0 9 * * *"
                      className={`${FIELD_SM} mt-1.5 font-mono`}
                    />
                  )}
                </div>
              </div>

              {/* Selected tools */}
              {wizard.selectedTools.length > 0 && (
                <div>
                  <p className={FIELD_LABEL}>Selected Tools</p>
                  <ul className="flex flex-wrap gap-1.5">
                    {wizard.selectedTools.map((t) => (
                      <li key={t} className="rounded bg-agent-soft px-2 py-1 text-xs text-agent">{t}</li>
                    ))}
                  </ul>
                </div>
              )}

              {/* Advanced Settings */}
              <details className="rounded-lg border border-line">
                <summary className="cursor-pointer rounded-lg px-3 py-2 text-sm font-medium text-fg-2 hover:text-fg">
                  Advanced Settings <span className="text-xs font-normal text-fg-3">(optional)</span>
                </summary>
                <div className="border-t border-line px-3 pt-3 pb-3">
                  <div className="grid grid-cols-2 gap-3 text-sm">
                    <div>
                      <label htmlFor={ids.memory} className={FIELD_LABEL_SM}>Memory Extraction</label>
                      <select id={ids.memory} aria-describedby={ids.memoryHint} value={wizard.memoryExtraction} onChange={(e) => setWizard((w) => ({ ...w, memoryExtraction: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="structured_json">Structured JSON</option>
                        <option value="causality_graph">Causality Graph</option>
                        <option value="scratchpad">Scratchpad</option>
                        <option value="none">None</option>
                      </select>
                      <FieldHint id={ids.memoryHint}>How the agent remembers context between runs.</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.compression} className={FIELD_LABEL_SM}>Observation Compression</label>
                      <select id={ids.compression} aria-describedby={ids.compressionHint} value={wizard.observationCompression} onChange={(e) => setWizard((w) => ({ ...w, observationCompression: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="summarize">Summarize</option>
                        <option value="truncate">Truncate</option>
                        <option value="none">None</option>
                      </select>
                      <FieldHint id={ids.compressionHint}>How the agent shortens long tool output.</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.retrieval} className={FIELD_LABEL_SM}>Retrieval Strategy</label>
                      <select id={ids.retrieval} aria-describedby={ids.retrievalHint} value={wizard.retrievalStrategy} onChange={(e) => setWizard((w) => ({ ...w, retrievalStrategy: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="sqlite">BM25 (SQLite FTS5)</option>
                        <option value="hybrid">Hybrid (BM25 + Semantic)</option>
                        <option value="colbert">ColBERTv2</option>
                        <option value="none">None</option>
                      </select>
                      <FieldHint id={ids.retrievalHint}>How the agent searches your knowledge base.</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.decomposition} className={FIELD_LABEL_SM}>Task Decomposition</label>
                      <select id={ids.decomposition} aria-describedby={ids.decompositionHint} value={wizard.taskDecomposition} onChange={(e) => setWizard((w) => ({ ...w, taskDecomposition: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="hierarchical">Hierarchical</option>
                        <option value="phased">Phased</option>
                        <option value="monolithic">Monolithic</option>
                      </select>
                      <FieldHint id={ids.decompositionHint}>How the agent breaks complex tasks into steps.</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.maxTurns} className={FIELD_LABEL_SM}>Max Turns</label>
                      <input id={ids.maxTurns} type="number" value={wizard.maxTurns} onChange={(e) => setWizard((w) => ({ ...w, maxTurns: parseInt(e.target.value, 10) || 25 }))}
                        className={FIELD_SM} />
                    </div>
                    <div>
                      <label htmlFor={ids.temperature} className={FIELD_LABEL_SM}>Temperature</label>
                      <input id={ids.temperature} type="number" step="0.1" min="0" max="2" value={wizard.temperature}
                        onChange={(e) => setWizard((w) => ({ ...w, temperature: parseFloat(e.target.value) || 0.3 }))}
                        className={FIELD_SM} />
                    </div>
                    <div>
                      <label htmlFor={ids.budget} className={FIELD_LABEL_SM}>Budget ($)</label>
                      <input id={ids.budget} type="number" step="0.01" value={wizard.budget} onChange={(e) => setWizard((w) => ({ ...w, budget: e.target.value }))}
                        placeholder="Unlimited"
                        className={FIELD_SM} />
                    </div>
                    <div>
                      <label htmlFor={ids.scheduleType} className={FIELD_LABEL_SM}>Schedule Type</label>
                      <select id={ids.scheduleType} value={wizard.scheduleType} onChange={(e) => setWizard((w) => ({ ...w, scheduleType: e.target.value, scheduleValue: e.target.value === 'manual' ? '' : w.scheduleValue }))}
                        className={FIELD_SM}>
                        <option value="manual">Manual</option>
                        <option value="daily">Daily</option>
                        <option value="weekly">Weekly</option>
                        <option value="hourly">Every N hours</option>
                        <option value="cron">Custom (cron)</option>
                      </select>
                    </div>
                  </div>
                </div>
              </details>

              {/* Launch */}
              <div className="flex gap-3 pt-2">
                <Button variant="outline" size="lg" className="px-4" onClick={onClose}>
                  Cancel
                </Button>
                <Button
                  size="lg"
                  className="flex-1 font-semibold"
                  onClick={handleLaunch}
                  disabled={launching || !wizard.name.trim()}
                >
                  {launching ? 'Launching…' : 'Launch Agent'}
                </Button>
              </div>
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Overflow menu
// ---------------------------------------------------------------------------

function OverflowMenu({
  agentId,
  agentName,
  onDelete,
}: {
  agentId: string;
  agentName: string;
  onDelete: (id: string) => void;
}) {
  return (
    <Menu.Root>
      <Menu.Trigger
        render={
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`More actions for ${agentName}`}
            title="More Actions"
            className="hover:bg-fill-2"
          />
        }
      >
        <MoreHorizontal aria-hidden="true" className="size-3.5" />
      </Menu.Trigger>
      <Menu.Portal>
        <Menu.Positioner align="end" sideOffset={4} className="z-50 outline-none">
          <Menu.Popup className="min-w-[150px] rounded-lg border border-line bg-elevated p-1 text-sm text-fg shadow-raised outline-none">
            <Menu.Item
              onClick={() => onDelete(agentId)}
              className="flex cursor-default items-center gap-2 rounded-md px-2.5 py-1.5 text-xs text-danger outline-none select-none data-highlighted:bg-danger/10"
            >
              <Trash2 size={12} aria-hidden="true" /> Delete Agent…
            </Menu.Item>
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}

// ---------------------------------------------------------------------------
// Agent List Card
// ---------------------------------------------------------------------------

export function AgentCard({
  agent,
  onClick,
  onPause,
  onResume,
  onRun,
  onRecover,
  onDelete,
  onChat,
  onEdit,
}: {
  agent: ManagedAgent;
  onClick: () => void;
  onPause: (id: string) => void;
  onResume: (id: string) => void;
  onRun: (id: string) => void;
  onRecover: (id: string) => void;
  onDelete: (id: string) => void;
  onChat: (id: string) => void;
  onEdit: (id: string) => void;
}) {
  const canPause = agent.status === 'running' || agent.status === 'idle';
  const canResume = agent.status === 'paused';
  const canRecover = agent.status === 'error' || agent.status === 'stalled' || agent.status === 'needs_attention';
  const maxCost = agent.config?.max_cost as number;
  const spent = (agent.total_cost ?? 0) / maxCost;
  const iconButton = 'text-fg-2 hover:bg-fill-2';

  return (
    // The name is a button whose ::after covers the card, so the whole card
    // opens the agent while the action buttons (z-10) stay separate controls.
    <div className="relative h-full rounded-lg border border-line bg-fill-1 p-4 transition-colors hover:border-line-strong">
      {/* Row 1: Name + status */}
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <Bot size={16} aria-hidden="true" className="shrink-0 text-agent" />
          <button
            type="button"
            onClick={onClick}
            className="min-w-0 truncate text-left text-sm font-medium text-fg outline-none after:absolute after:inset-0 after:rounded-lg after:content-[''] focus-visible:after:ring-2 focus-visible:after:ring-ring"
          >
            {agent.name}
          </button>
        </div>
        <span className="flex shrink-0 items-center gap-1.5 text-footnote text-fg-2">
          <StatusDot status={agent.status} />
          {statusLabel(agent.status)}
        </span>
      </div>

      {/* Row 2: Schedule + last run */}
      <div className="mb-2 flex items-center gap-3 text-xs text-fg-3">
        <span>{formatAgentSchedule(agent)}</span>
        <span aria-hidden="true">·</span>
        <span>Last run: {formatRelativeTime(agent.last_run_at)}</span>
      </div>

      {/* Row 3: Stats */}
      <div className="mb-3 flex items-center gap-4 text-xs text-fg-2">
        <span className="flex items-center gap-1">
          <Activity size={11} aria-hidden="true" />
          {agent.total_runs ?? 0} runs
        </span>
        <span className="flex items-center gap-1">
          <DollarSign size={11} aria-hidden="true" />
          {formatCost(agent.total_cost)}
        </span>
      </div>

      {/* Budget progress bar */}
      {maxCost > 0 && (
        <div className="mb-3">
          <div className="mb-1 flex justify-between text-xs text-fg-3">
            <span>Budget</span>
            <span>
              {formatCost(agent.total_cost)} / ${maxCost.toFixed(0)}
            </span>
          </div>
          <div aria-hidden="true" className="h-1.5 w-full rounded-full bg-canvas">
            <div
              className={`h-1.5 rounded-full transition-[width] ${
                spent > 0.9 ? 'bg-danger' : spent > 0.75 ? 'bg-caution' : 'bg-positive'
              }`}
              style={{ width: `${Math.min(100, spent * 100)}%` }}
            />
          </div>
        </div>
      )}

      {/* Row 4: Actions */}
      <div className="relative z-10 flex items-center gap-1">
        <Button
          variant="ghost"
          size="icon-sm"
          className={iconButton}
          onClick={() => onChat(agent.id)}
          aria-label={`Chat with ${agent.name}`}
          title="Chat"
        >
          <MessageSquare aria-hidden="true" className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          className={iconButton}
          onClick={() => onEdit(agent.id)}
          aria-label={`Edit ${agent.name}`}
          title="Edit"
        >
          <Pencil aria-hidden="true" className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => onRun(agent.id)}
          className="bg-tint-soft text-tint hover:bg-tint-soft hover:text-tint-hover"
        >
          <Zap aria-hidden="true" className="size-3" /> Run Now
        </Button>
        {canPause && (
          <Button
            variant="ghost"
            size="icon-sm"
            className={iconButton}
            onClick={() => onPause(agent.id)}
            aria-label={`Pause ${agent.name}`}
            title="Pause"
          >
            <Pause aria-hidden="true" className="size-3.5" />
          </Button>
        )}
        {canResume && (
          <Button
            variant="ghost"
            size="icon-sm"
            className="text-positive hover:bg-fill-2 hover:text-positive"
            onClick={() => onResume(agent.id)}
            aria-label={`Resume ${agent.name}`}
            title="Resume"
          >
            <Play aria-hidden="true" className="size-3.5" />
          </Button>
        )}
        {canRecover && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => onRecover(agent.id)}
            className="bg-danger/10 text-danger hover:bg-danger/15 hover:text-danger"
          >
            <AlertTriangle aria-hidden="true" className="size-3" /> Recover
          </Button>
        )}
        <div className="ml-auto">
          <OverflowMenu agentId={agent.id} agentName={agent.name} onDelete={onDelete} />
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Detail view — Configuration grid with editable model
// ---------------------------------------------------------------------------

function AgentInstructionSection({ agent, onAgentUpdated }: { agent: ManagedAgent; onAgentUpdated: () => void }) {
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [draft, setDraft] = useState('');
  const headingId = useId();
  const currentInstruction = (agent.config?.instruction as string) || '';

  async function save() {
    setSaving(true);
    const saved = await saveAgentInstruction(agent, draft);
    setSaving(false);
    // A failed save keeps the editor open, so the text isn't lost.
    if (!saved) return;
    onAgentUpdated();
    setEditing(false);
  }

  return (
    <section aria-labelledby={headingId} className="rounded-lg border border-line bg-fill-1 p-3">
      <div className="mb-2 flex items-center gap-2">
        <h2 id={headingId} className="text-sm font-semibold text-fg">Instruction</h2>
        {!editing && (
          <Button
            variant="outline"
            size="xs"
            aria-label="Edit Instruction"
            onClick={() => { setDraft(currentInstruction); setEditing(true); }}
          >
            Edit
          </Button>
        )}
      </div>
      {editing ? (
        <div className="space-y-2">
          <textarea
            autoFocus
            aria-labelledby={headingId}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Escape') {
                e.preventDefault();
                setEditing(false);
              }
            }}
            rows={3}
            className={`${FIELD} resize-none`}
          />
          <div className="flex gap-2">
            <Button size="sm" onClick={save} disabled={saving}>
              {saving ? 'Saving…' : 'Save Instruction'}
            </Button>
            <Button variant="outline" size="sm" onClick={() => setEditing(false)}>Cancel</Button>
          </div>
        </div>
      ) : (
        <p className={currentInstruction ? 'text-sm text-fg' : 'text-sm text-fg-3'}>
          {currentInstruction || 'No instruction yet. Choose Edit to tell the agent what to do.'}
        </p>
      )}
    </section>
  );
}

function AgentConfigGrid({ agent, onAgentUpdated }: { agent: ManagedAgent; onAgentUpdated: () => void }) {
  const [editingModel, setEditingModel] = useState(false);
  const [changingModel, setChangingModel] = useState(false);
  const [models, setModels] = useState<string[]>([]);
  const currentModel = (agent.config?.model as string) || '(default)';

  // Model availability status: 'available' | 'unavailable' | 'unknown'
  const [modelAvailable, setModelAvailable] = useState<'available' | 'unavailable' | 'unknown'>('unknown');
  const [ollamaModels, setOllamaModels] = useState<string[]>([]);

  useEffect(() => {
    let cancelled = false;
    async function checkModel() {
      try {
        // Ask the backend which models are installed rather than hitting
        // Ollama directly from the browser: the backend always knows where
        // Ollama lives (incl. remote) and there's no cross-origin/CORS issue,
        // which is what made the check spuriously report "Not available".
        const installed = (await fetchModels()).map((m) => m.id);
        if (cancelled) return;
        setOllamaModels(installed);
        if (currentModel === '(default)') {
          setModelAvailable(installed.length > 0 ? 'available' : 'unknown');
        } else {
          const isInstalled = installed.some(
            (n) => n === currentModel || n.startsWith(currentModel + ':') || currentModel.startsWith(n.split(':')[0])
          );
          setModelAvailable(isInstalled ? 'available' : 'unavailable');
        }
      } catch {
        if (!cancelled) setModelAvailable('unknown');
      }
    }
    checkModel();
    return () => { cancelled = true; };
  }, [currentModel]);

  async function startEditingModel() {
    try {
      const fetched = (await fetchModels()).map((m) => m.id);
      setModels(fetched);
      // Same backend list drives both the dropdown and the availability dots.
      setOllamaModels(fetched);
    } catch { /* ignore */ }
    setEditingModel(true);
  }

  function isModelInstalled(modelId: string): boolean {
    return ollamaModels.some(
      (n) => n === modelId || n.startsWith(modelId + ':') || modelId.startsWith(n.split(':')[0])
    );
  }

  async function changeModel(newModel: string) {
    setChangingModel(true);
    if (await changeAgentModel(agent, newModel)) {
      onAgentUpdated();
      toast.success(`Model changed to ${newModel}`);
    }
    setEditingModel(false);
    setChangingModel(false);
  }

  const modelStatus = modelAvailable === 'available'
    ? { dot: 'bg-positive', label: 'Model installed' }
    : modelAvailable === 'unavailable'
      ? { dot: 'bg-danger', label: 'Model not available' }
      : { dot: 'bg-fg-3', label: 'Couldn’t check the model status' };

  const rows: [string, React.ReactNode][] = [
    ['Intelligence', editingModel ? (
      changingModel ? (
        <span role="status" className="text-sm text-fg-3">Switching model…</span>
      ) : (
        <select
          autoFocus
          aria-label="Model"
          defaultValue={currentModel}
          onChange={(e) => changeModel(e.target.value)}
          onBlur={() => setEditingModel(false)}
          className="rounded-md border border-line-strong bg-field px-1.5 py-0.5 text-sm text-fg"
        >
          {models.map((m) => {
            const installed = isModelInstalled(m);
            return (
              <option key={m} value={m}>
                {m}{!installed ? ' (not installed)' : ''}
              </option>
            );
          })}
        </select>
      )
    ) : (
      <span className="flex items-center gap-2">
        <span
          role="img"
          aria-label={modelStatus.label}
          title={modelStatus.label}
          className={`inline-block size-2 shrink-0 rounded-full ${modelStatus.dot}`}
        />
        <span className="text-fg">{currentModel}</span>
        {modelAvailable === 'unavailable' && (
          <span className="text-xs text-danger">Not available</span>
        )}
        <Button
          variant="outline"
          size="xs"
          aria-label="Change Model"
          onClick={startEditingModel}
          className={modelAvailable === 'unavailable' ? 'border-danger/50 text-danger' : undefined}
        >
          Change
        </Button>
      </span>
    )],
    ['Agent Type', <span key="at">{agent.agent_type}</span>],
    ['Schedule', <span key="sc">{formatAgentSchedule(agent)}</span>],
    ['Last Run', <span key="lr">{formatRelativeTime(agent.last_run_at)}</span>],
    ['Budget', <span key="bg">{agent.budget ? formatCost(agent.budget) : 'Unlimited'}</span>],
    ['Learning', <span key="le">{agent.learning_enabled ? 'Enabled' : 'Disabled'}</span>],
  ];

  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-1.5">
      {rows.map(([label, value]) => (
        <div key={label as string} className="flex items-center gap-2 text-sm">
          <dt className="min-w-[110px] font-medium text-fg-2">{label}</dt>
          <dd className="text-fg">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

// ---------------------------------------------------------------------------
// Detail view — Interact tab
// ---------------------------------------------------------------------------

/** One entry in the live activity feed assembled from agent events. */
type LiveItem =
  | { kind: 'note'; id: string; label: string }
  | { kind: 'tool'; id: string; tool: ToolCallInfo };

/** Convert a persisted trace step into a ToolCallInfo for ToolCallCard. */
function stepToToolCall(
  step: AgentTraceDetail['steps'][number],
  idx: number,
): ToolCallInfo {
  const input = (step.input ?? {}) as { tool?: string; args?: unknown };
  const out = step.output as unknown;
  const result =
    typeof out === 'string'
      ? out
      : out && typeof out === 'object' && 'result' in out
        ? String((out as { result: unknown }).result ?? '')
        : out != null
          ? JSON.stringify(out)
          : '';
  const args = input.args;
  return {
    id: `step-${idx}`,
    tool: input.tool || step.step_type || 'step',
    arguments:
      typeof args === 'string' ? args : args != null ? JSON.stringify(args) : '',
    status: 'success',
    result,
    latency: step.duration ? step.duration * 1000 : undefined,
  };
}

// ---------------------------------------------------------------------------
// Interact tab — trace viewer (top) + follow-up chat (bottom).
//
// The chat input doesn't open a side-channel chat; it triggers a real ad-hoc
// agent run (execute_tick) with the user's question as input. The trace area
// shows that run live (tick + tool calls over the events WebSocket) and, when
// idle, the last run's trace steps plus the agent's resulting findings — so
// users can interrogate the agent about its work ("tell me more about X").
// ---------------------------------------------------------------------------
function InteractTab({ agentId, agentStatus, onRunStateChange }: { agentId: string; agentStatus: string; onRunStateChange?: () => void }) {
  const [agent, setAgent] = useState<ManagedAgent | null>(null);
  const [activity, setActivity] = useState('');
  const [running, setRunning] = useState(agentStatus === 'running');
  const [liveItems, setLiveItems] = useState<LiveItem[]>([]);
  const [lastTrace, setLastTrace] = useState<AgentTraceDetail | null>(null);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [errorMsg, setErrorMsg] = useState('');
  const [question, setQuestion] = useState(''); // question driving the current/last run
  const [elapsedMs, setElapsedMs] = useState(0);

  const startRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const runningRef = useRef(running);
  runningRef.current = running;
  const bottomRef = useRef<HTMLDivElement>(null);
  const traceHeadingId = useId();
  const inputId = useId();
  const inputHelpId = useId();

  const clearTimer = useCallback(() => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  // Load idle snapshot: agent record (status + findings) and the latest trace.
  const loadIdle = useCallback(async () => {
    try {
      const a = await fetchManagedAgent(agentId);
      setAgent(a);
      setActivity(a.current_activity || '');
      try {
        const traces = await fetchAgentTraces(agentId, 1);
        if (traces.length > 0) {
          const detail = await fetchAgentTrace(agentId, traces[0].id);
          setLastTrace(detail);
        }
      } catch {
        /* trace store may be empty */
      }
    } catch {
      /* ignore */
    }
  }, [agentId]);

  useEffect(() => {
    loadIdle();
  }, [loadIdle]);

  // Tick the elapsed timer while running.
  useEffect(() => {
    if (!running) {
      clearTimer();
      return;
    }
    if (!startRef.current) startRef.current = Date.now();
    timerRef.current = setInterval(
      () => setElapsedMs(Date.now() - startRef.current),
      100,
    );
    return clearTimer;
  }, [running, clearTimer]);

  const finishRun = useCallback(() => {
    setRunning(false);
    startRef.current = 0;
    clearTimer();
    // Give the backend a beat to persist summary_memory + trace, then refresh
    // both this tab and the parent (so the detail/list status badge flips back
    // from "running" to "idle" without waiting for the slow background poll).
    setTimeout(() => {
      loadIdle();
      onRunStateChange?.();
    }, 500);
  }, [clearTimer, loadIdle, onRunStateChange]);

  // Live trace: assemble events from the agent events WebSocket.
  const onEvent = useCallback(
    (ev: AgentEvent) => {
      const data = ev.data || {};
      switch (ev.type) {
        case 'agent_tick_start': {
          startRef.current = Date.now();
          setElapsedMs(0);
          setRunning(true);
          setErrorMsg('');
          setLiveItems([{ kind: 'note', id: `start-${ev.timestamp}`, label: 'Run started' }]);
          break;
        }
        case 'tool_call_start': {
          const id = `tc-${ev.timestamp}-${Math.random().toString(36).slice(2, 6)}`;
          const args = data.arguments;
          const tc: ToolCallInfo = {
            id,
            tool: String(data.tool || 'tool'),
            arguments:
              typeof args === 'string' ? args : args != null ? JSON.stringify(args) : '',
            status: 'running',
          };
          setLiveItems((prev) => [...prev, { kind: 'tool', id, tool: tc }]);
          break;
        }
        case 'tool_call_end': {
          setLiveItems((prev) => {
            const next = [...prev];
            for (let i = next.length - 1; i >= 0; i--) {
              const it = next[i];
              if (
                it.kind === 'tool' &&
                it.tool.tool === String(data.tool) &&
                it.tool.status === 'running'
              ) {
                next[i] = {
                  ...it,
                  tool: {
                    ...it.tool,
                    status: data.success === false ? 'error' : 'success',
                    result:
                      typeof data.result === 'string' ? data.result : it.tool.result,
                    latency:
                      typeof data.latency === 'number'
                        ? data.latency * 1000
                        : it.tool.latency,
                  },
                };
                break;
              }
            }
            return next;
          });
          break;
        }
        case 'agent_tick_end':
        case 'agent_tick_error': {
          if (ev.type === 'agent_tick_error') {
            setErrorMsg(String(data.error || 'The run failed. Open the Logs tab for details.'));
          }
          finishRun();
          break;
        }
      }
    },
    [finishRun],
  );

  useAgentEvents(agentId, onEvent, [
    'agent_tick_start',
    'tool_call_start',
    'tool_call_end',
    'agent_tick_end',
    'agent_tick_error',
  ]);

  // Fallback poll — WS is primary, but this catches missed tick_end events and
  // runs started elsewhere (e.g. the scheduler or the Overview "Run" button).
  useEffect(() => {
    const iv = setInterval(async () => {
      try {
        const a = await fetchManagedAgent(agentId);
        setActivity(a.current_activity || '');
        if (a.status === 'running' && !runningRef.current) {
          setRunning(true);
        } else if (a.status !== 'running' && runningRef.current) {
          finishRun();
        }
      } catch {
        /* ignore */
      }
    }, 3000);
    return () => clearInterval(iv);
  }, [agentId, finishRun]);

  // Keep pinned to the newest live item.
  useEffect(() => {
    if (!running) return;
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    bottomRef.current?.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth' });
  }, [liveItems, running]);

  async function handleAsk() {
    const q = input.trim();
    if (!q || running || sending) return;
    setInput('');
    setQuestion(q);
    setErrorMsg('');
    setSending(true);
    setLiveItems([{ kind: 'note', id: 'queued', label: 'Starting run…' }]);
    startRef.current = Date.now();
    setElapsedMs(0);
    try {
      // immediate, non-streamed → triggers a real agent run that consumes the
      // question as input. tick_start over the WS confirms; poll is the backstop.
      await askAgent(agentId, q);
      setRunning(true);
      onRunStateChange?.(); // flip the parent status badge to "running" now
    } catch {
      setErrorMsg('Couldn’t start the run. Check that the ALP server is running, then ask again.');
      setLiveItems([]);
    } finally {
      setSending(false);
    }
  }

  const isBusy = running || sending;
  const findings = agent?.summary_memory?.trim() || '';
  const traceSteps = lastTrace?.steps ?? [];

  return (
    <div className="flex min-h-[360px] flex-col">
      {/* ── Trace area header ──────────────────────────────── */}
      <div className="mb-2 flex items-center justify-between">
        <h2 id={traceHeadingId} className="flex items-center gap-2 text-sm font-medium text-fg">
          <Activity size={14} aria-hidden="true" className="text-fg-2" />
          Activity Trace
        </h2>
        <div className="flex items-center gap-2 text-xs text-fg-3">
          {isBusy ? (
            <>
              <span aria-hidden="true" className="inline-block size-2 rounded-full bg-tint" />
              Running{elapsedMs > 0 ? ` · ${(elapsedMs / 1000).toFixed(1)}s` : ''}
            </>
          ) : (
            <>
              {agent?.last_run_at
                ? `Last run ${new Date(agent.last_run_at * 1000).toLocaleString()}`
                : 'Idle'}
              {lastTrace && ` · ${lastTrace.outcome}`}
            </>
          )}
        </div>
      </div>
      {/* Announces run start and end; the ticking timer above stays silent. */}
      <p role="status" className="sr-only">
        {isBusy ? 'The agent is running.' : question ? 'The run finished.' : ''}
      </p>

      {/* ── Trace area body ────────────────────────────────── */}
      <div
        role="region"
        aria-labelledby={traceHeadingId}
        tabIndex={0}
        className="max-h-[calc(100vh-360px)] min-h-[200px] flex-1 space-y-3 overflow-y-auto rounded-lg border border-line bg-fill-1 p-3"
      >
        {question && (
          <div className="text-xs text-fg-3">
            <span className="text-fg-2">Question:</span> {question}
          </div>
        )}

        <LiveMessage
          tone="error"
          className="rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-danger"
        >
          {errorMsg}
        </LiveMessage>

        {isBusy ? (
          /* LIVE view — current tick */
          <>
            {liveItems.map((it) =>
              it.kind === 'tool' ? (
                <ToolCallCard key={it.id} toolCall={it.tool} />
              ) : (
                <div key={it.id} className="flex items-center gap-2 text-sm text-fg-2">
                  <span aria-hidden="true" className="inline-block size-2 rounded-full bg-tint" />
                  {it.label}
                </div>
              ),
            )}
            <div className="flex items-center gap-2 text-sm text-fg-2">
              <Loader2 size={13} aria-hidden="true" className="animate-spin text-tint" />
              {activity || 'Agent is working…'}
            </div>
          </>
        ) : (
          /* IDLE view — last run's trace + findings */
          <>
            {traceSteps.length > 0 && (
              <div className="space-y-2">
                {traceSteps.map((s, i) => (
                  <ToolCallCard key={i} toolCall={stepToToolCall(s, i)} />
                ))}
              </div>
            )}
            {findings ? (
              <div className="rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-fg">
                <div className="mb-1 text-xs text-fg-3">Result</div>
                <div className="prose max-w-none">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{findings}</ReactMarkdown>
                </div>
              </div>
            ) : (
              traceSteps.length === 0 && (
                <div className="py-8 text-center text-sm text-fg-3">
                  No runs yet. Ask a question below to run the agent.
                </div>
              )
            )}
          </>
        )}
        <div ref={bottomRef} />
      </div>

      {/* ── Follow-up chat input ───────────────────────────── */}
      <div className="mt-3 border-t border-line pt-3">
        <label htmlFor={inputId} className="sr-only">Question for the agent</label>
        <textarea
          id={inputId}
          aria-describedby={inputHelpId}
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleAsk();
            }
          }}
          placeholder={isBusy ? 'The agent is running…' : "Ask a follow-up about this agent's work…"}
          disabled={isBusy}
          className={`${FIELD} min-h-16 resize-none`}
        />
        <div className="mt-2 flex items-center justify-between gap-3">
          <span id={inputHelpId} className="text-xs text-fg-3">
            Sends your question as a one-off run. Results appear in the trace above.
          </span>
          <Button onClick={handleAsk} disabled={isBusy || !input.trim()} className="gap-1.5">
            {isBusy ? (
              <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
            ) : (
              <Send aria-hidden="true" className="size-3.5" />
            )}
            {isBusy ? 'Running…' : 'Ask'}
          </Button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Channels tab component (data sources)
// ---------------------------------------------------------------------------

function ChannelsTab({ agentId }: { agentId: string }) {
  const [connectors, setConnectors] = useState<
    Array<{ connector_id: string; display_name: string; connected: boolean; chunks: number }>
  >([]);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  // suppress unused var – agentId reserved for future per-agent source binding
  void agentId;

  const loadConnectors = useCallback(() => {
    listConnectors()
      .then((list) =>
        setConnectors(
          list.map((c) => ({
            connector_id: c.connector_id,
            display_name: c.display_name,
            connected: c.connected,
            chunks: (c as any).chunks || 0,
          })),
        ),
      )
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadConnectors();
    // Poll every 10s to catch background OAuth completions
    const interval = setInterval(loadConnectors, 10000);
    return () => clearInterval(interval);
  }, [loadConnectors]);

  const handleConnect = async (id: string, req: ConnectRequest) => {
    setLoading(true);
    try {
      const name = connectors.find((c) => c.connector_id === id)?.display_name
        ?? SOURCE_CATALOG.find((s) => s.connector_id === id)?.display_name
        ?? id;
      if (!(await connectAgentSource(id, name, req))) return;
      setExpandedId(null);
      // Poll for connection status (OAuth flow runs in background thread)
      for (let i = 0; i < 30; i++) {
        await new Promise((r) => setTimeout(r, 3000));
        loadConnectors();
        // Check if this connector is now connected
        const updated = await listConnectors();
        const target = updated.find((c) => c.connector_id === id);
        if (target?.connected) break;
      }
    } catch {
      // Polling stopped early; the 10-second refresh still picks up the result.
    } finally {
      setLoading(false);
    }
  };

  const connected = connectors.filter((c) => c.connected);
  const notConnected = connectors.filter((c) => !c.connected);

  // Merge with SOURCE_CATALOG for icons/descriptions
  const getMeta = (id: string) =>
    SOURCE_CATALOG.find((s) => s.connector_id === id);

  const iconMap: Record<string, string> = {
    gmail: '\u2709\uFE0F', gmail_imap: '\u2709\uFE0F', slack: '#',
    imessage: '\uD83D\uDCAC', gdrive: '\uD83D\uDCC1', notion: '\uD83D\uDCC4',
    obsidian: '\uD83D\uDCC1', granola: '\uD83C\uDF99\uFE0F', gcalendar: '\uD83D\uDCC5',
    gcontacts: '\uD83D\uDCC7', outlook: '\u2709\uFE0F', apple_notes: '\uD83C\uDF4E',
    dropbox: '\uD83D\uDCE6', whatsapp: '\uD83D\uDCF1',
  };

  return (
    <div className="p-4">
      <p className="mb-3 text-xs text-fg-2">
        Data sources your agent can search across.
      </p>

      {/* Connected sources grid */}
      {connected.length > 0 && (
        <ul className="mb-3 grid grid-cols-2 gap-1.5">
          {connected.map((c) => {
            const meta = SOURCE_CATALOG.find(s => s.connector_id === c.connector_id);
            const unit = meta?.unitLabel || 'items';
            const isReconnecting = expandedId === c.connector_id;
            return (
            <li
              key={c.connector_id}
              className={`overflow-hidden rounded-md border border-positive/25 bg-fill-1 ${isReconnecting ? 'col-span-full' : ''}`}
            >
              <div className="flex items-center gap-2 px-3.5 py-3">
                <span aria-hidden="true" className="text-xl">{iconMap[c.connector_id] || '🔗'}</span>
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-semibold text-fg">
                    {c.display_name}
                  </div>
                  <div className={c.chunks > 0 ? 'text-xs text-positive' : 'text-xs text-caution'}>
                    {c.chunks > 0
                      ? `${c.chunks.toLocaleString()} ${unit}`
                      : 'Connected — no data synced yet'}
                  </div>
                </div>
                <Button
                  variant="outline"
                  size="xs"
                  aria-expanded={isReconnecting}
                  aria-label={isReconnecting ? `Cancel Reconnecting ${c.display_name}` : `Reconnect ${c.display_name}`}
                  onClick={() => setExpandedId(isReconnecting ? null : c.connector_id)}
                >
                  {isReconnecting ? 'Cancel' : 'Reconnect'}
                </Button>
              </div>
              {isReconnecting && meta?.steps && (
                <div className="border-t border-line p-3">
                  <p className="mb-2 text-xs text-caution">
                    Enter your credentials again to reconnect this source.
                  </p>
                  <SetupSteps steps={meta.steps} />
                  {meta.inputFields && (
                    <InlineConnectForm
                      fields={meta.inputFields}
                      loading={loading}
                      onSubmit={(req) => handleConnect(c.connector_id, req)}
                    />
                  )}
                </div>
              )}
            </li>
            );
          })}
        </ul>
      )}

      {/* Not connected grid */}
      {notConnected.length > 0 && (
        <ul className="grid grid-cols-2 gap-1.5">
          {notConnected.map((c) => {
            const meta = getMeta(c.connector_id);
            const isExpanded = expandedId === c.connector_id;

            return (
              <li
                key={c.connector_id}
                className={`overflow-hidden rounded-md border border-dashed border-line bg-fill-1 ${isExpanded ? 'col-span-full' : ''}`}
              >
                <button
                  type="button"
                  aria-expanded={isExpanded}
                  onClick={() =>
                    setExpandedId(isExpanded ? null : c.connector_id)
                  }
                  className={`flex w-full items-center gap-2 px-3.5 py-3 text-left transition-colors hover:bg-fill-2 ${INSET_FOCUS}`}
                >
                  <span aria-hidden="true" className="text-xl">{iconMap[c.connector_id] || '🔗'}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-semibold text-fg-2">
                      {c.display_name}
                    </span>
                    <span className="block text-xs text-fg-2">
                      Not connected
                    </span>
                  </span>
                  <span className="flex items-center gap-1 text-footnote font-medium text-tint">
                    {isExpanded ? (
                      <><X size={11} aria-hidden="true" /> Close</>
                    ) : (
                      <><Plus size={11} aria-hidden="true" /> Add</>
                    )}
                  </span>
                </button>

                {/* Inline setup panel */}
                {isExpanded && meta?.steps && (
                  <div className="border-t border-line p-3">
                    <SetupSteps steps={meta.steps} />
                    {meta.inputFields && (
                      <InlineConnectForm
                        fields={meta.inputFields}
                        loading={loading}
                        onSubmit={(req) =>
                          handleConnect(c.connector_id, req)
                        }
                      />
                    )}
                    <p className="mt-2 text-center text-footnote text-fg-2">
                      <span aria-hidden="true">{'🔒'} </span>Read-only access {'·'} No data leaves your device
                    </p>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** Numbered setup steps for a data source, with an optional link per step. */
function SetupSteps({ steps }: { steps: SetupStep[] }) {
  return (
    <ol className="mb-2 space-y-2">
      {steps.map((step, i) => (
        <li key={i} className="rounded-md border border-line bg-canvas p-2.5">
          <div className="mb-0.5 text-footnote font-semibold text-fg-2">Step {i + 1}</div>
          <div className={step.url ? 'mb-1 text-xs text-fg' : 'text-xs text-fg'}>{step.label}</div>
          {step.url && (
            <a
              href={step.url}
              target="_blank"
              rel="noopener noreferrer"
              className={`text-footnote ${LINK}`}
            >
              {(step.urlLabel || 'Open').replace(/\s*→$/, '')}{' '}
              <span aria-hidden="true">{'→'}</span>
              <span className="sr-only"> (opens in a new window)</span>
            </a>
          )}
        </li>
      ))}
    </ol>
  );
}

/** Accessible names for connector input fields; the placeholder is only an example. */
const CONNECT_FIELD_LABELS: Record<string, string> = {
  email: 'Email',
  password: 'Password',
  token: 'Token',
  path: 'Path',
};

function InlineConnectForm({
  fields,
  loading,
  onSubmit,
}: {
  fields: Array<{ name: string; placeholder: string; type?: string }>;
  loading: boolean;
  onSubmit: (req: ConnectRequest) => void;
}) {
  const [inputs, setInputs] = useState<Record<string, string>>({});

  const update = (name: string, value: string) =>
    setInputs((p) => ({ ...p, [name]: value }));

  const allFilled = fields.every((f) => inputs[f.name]?.trim());

  const submit = () => {
    const req: ConnectRequest = {};
    for (const f of fields) {
      if (f.name === 'email') req.email = inputs.email;
      else if (f.name === 'password') req.password = inputs.password;
      else if (f.name === 'token') req.token = inputs.token;
      else if (f.name === 'path') req.path = inputs.path;
    }
    if (req.email && req.password) {
      req.token = `${req.email}:${req.password}`;
      req.code = req.token;
    }
    if (req.token && !req.code) req.code = req.token;
    onSubmit(req);
  };

  return (
    <form
      className="space-y-1.5"
      onSubmit={(e) => {
        e.preventDefault();
        if (!loading && allFilled) submit();
      }}
    >
      {fields.map((f) => (
        <Input
          key={f.name}
          aria-label={CONNECT_FIELD_LABELS[f.name] ?? f.placeholder}
          value={inputs[f.name] || ''}
          onChange={(e) => update(f.name, e.target.value)}
          placeholder={f.placeholder}
          type={f.type || 'text'}
        />
      ))}
      <Button type="submit" className="w-full" disabled={loading || !allFilled}>
        {loading ? 'Connecting…' : 'Connect'}
      </Button>
    </form>
  );
}

// ---------------------------------------------------------------------------
// Messaging tab component
// ---------------------------------------------------------------------------

interface ChannelField {
  key: string;
  label: string;
  placeholder: string;
  type?: 'text' | 'password';
  required?: boolean;
}

interface MessagingChannelConfig {
  type: string;
  name: string;
  icon: string;
  description: string;
  setupSteps: string[];
  fields: ChannelField[];
  activeLabel: (cfg: Record<string, unknown>) => string;
  howToUse: (cfg: Record<string, unknown>) => string;
}

const MESSAGING_CHANNELS: MessagingChannelConfig[] = [
  // SendBlue (iMessage + SMS) is handled by the dedicated SendBlueWizard above.
  // These are the other supported channels.
  {
    type: 'slack',
    name: 'Slack',
    icon: '#',
    description: 'DM your agent in any Slack workspace',
    setupSteps: [
      '1. Go to api.slack.com/apps → click "Create New App" → choose "From an app manifest"',
      '2. Select your workspace. When asked for the manifest format, choose JSON. Then paste the manifest below (click "Copy" to copy it):',
      'COPYABLE:{"display_information":{"name":"ALP"},"features":{"app_home":{"home_tab_enabled":true,"messages_tab_enabled":true,"messages_tab_read_only_enabled":false},"bot_user":{"display_name":"ALP","always_online":true}},"oauth_config":{"scopes":{"bot":["chat:write","im:write","im:read","im:history","mpim:read","mpim:history","users:read","channels:read","channels:history","channels:join","groups:read","groups:history","app_mentions:read"]}},"settings":{"event_subscriptions":{"bot_events":["message.im"]},"socket_mode_enabled":true}}',
      '3. Click "Next" → review the summary → click "Create". Then go to "Install App" in the left sidebar → click "Install to Workspace" → click "Allow"',
      '4. In the left sidebar, click "OAuth & Permissions". Copy the "Bot User OAuth Token" (starts with xoxb-…)',
      '5. In the left sidebar, click "Basic Information" → scroll to "App-Level Tokens" → click "Generate Token and Scopes" → name it "socket" → click "Add Scope" → select "connections:write" → click "Generate" → copy the token (starts with xapp-…)',
      '6. (Optional) Still in "Basic Information", scroll to "Display Information" → upload the ALP icon as the app icon',
      '7. Paste both tokens below and click Connect',
    ],
    fields: [
      { key: 'bot_token', label: 'Bot Token', placeholder: 'xoxb-…', type: 'password', required: true },
      { key: 'app_token', label: 'App Token', placeholder: 'xapp-…', type: 'password', required: true },
    ],
    activeLabel: () => 'Connected to Slack',
    howToUse: () => 'Open Slack and DM @ALP to talk to your agent.',
  },
];

// ---------------------------------------------------------------------------
// SendBlue webhook step — ngrok tunnel + registration
// ---------------------------------------------------------------------------

function SendBlueWebhookStep({
  apiKey, apiSecret, selectedNumber,
}: {
  apiKey: string; apiSecret: string; selectedNumber: string;
}) {
  const [webhookUrl, setWebhookUrl] = useState('');
  const [webhookStatus, setWebhookStatus] = useState<'idle' | 'registering' | 'done' | 'error'>('idle');
  const urlId = useId();

  const registerWebhook = async () => {
    if (!webhookUrl.trim()) return;
    setWebhookStatus('registering');
    try {
      const url = webhookUrl.trim().replace(/\/+$/, '') + '/v1/channels/sendblue/webhook';
      await sendblueRegisterWebhook(apiKey, apiSecret, url);
      setWebhookStatus('done');
    } catch {
      setWebhookStatus('error');
    }
  };

  return (
    <div className="border-t border-line bg-canvas p-3.5">
      <div role="status" className="mb-3 rounded-md border border-positive/25 bg-positive/10 p-3 text-center">
        <div className="mb-1 text-footnote font-semibold text-positive">
          <span aria-hidden="true">{'✓'} </span>Your agent can now be reached by iMessage or SMS
        </div>
        <div className="text-lg font-bold text-positive">{selectedNumber}</div>
      </div>

      {/* Webhook / ngrok step */}
      <div className="mt-3">
        <StepHeading marker={4}>Set up a webhook to receive texts</StepHeading>
        <ol className="mb-2.5 list-decimal space-y-1 rounded-md border-l-[3px] border-line-strong bg-fill-1 py-2 pr-2.5 pl-7 text-footnote leading-relaxed text-fg-2">
          <li>Open a terminal and run <code className={INLINE_CODE}>ngrok http 8000</code></li>
          <li>Copy the <code className={INLINE_CODE}>https://</code> forwarding URL</li>
          <li>Paste it below and choose Register Webhook</li>
        </ol>
        <label htmlFor={urlId} className="sr-only">ngrok forwarding URL</label>
        <div className="flex gap-1.5">
          <Input
            id={urlId}
            value={webhookUrl}
            onChange={(e) => { setWebhookUrl(e.target.value); setWebhookStatus('idle'); }}
            placeholder="https://abc123.ngrok-free.app"
            className="flex-1"
          />
          <Button
            size="sm"
            onClick={registerWebhook}
            disabled={!webhookUrl.trim() || webhookStatus === 'registering'}
          >
            {webhookStatus === 'registering' ? 'Registering…'
              : webhookStatus === 'done' ? 'Registered'
              : webhookStatus === 'error' ? 'Try Again'
              : 'Register Webhook'}
          </Button>
        </div>
        <LiveMessage tone="status" className="mt-1.5 text-footnote text-positive">
          {webhookStatus === 'done' && 'Webhook registered. Incoming texts now go to your agent.'}
        </LiveMessage>
        <LiveMessage tone="error" className="mt-1.5 text-footnote text-danger">
          {webhookStatus === 'error' &&
            'Couldn’t register the webhook. Check that ngrok is running and the URL is correct, then try again.'}
        </LiveMessage>
        <p className="mt-2 text-footnote text-fg-3">
          Don’t have ngrok?{' '}
          <a href="https://ngrok.com/download" target="_blank" rel="noopener noreferrer" className={LINK}>
            Download it for free
            <span className="sr-only"> (opens in a new window)</span>
          </a>
        </p>
      </div>
    </div>
  );
}

const INLINE_CODE = 'rounded bg-canvas px-1 py-px font-mono text-fg';

/** A numbered (or checked) step heading in the SendBlue setup flow. */
function StepHeading({
  marker,
  done = false,
  children,
}: {
  marker: ReactNode;
  done?: boolean;
  children: ReactNode;
}) {
  return (
    <div className="mb-2.5 flex items-center gap-2">
      <span
        aria-hidden="true"
        className={`flex size-5 shrink-0 items-center justify-center rounded-full text-footnote font-bold ${
          done ? 'bg-positive/15 text-positive' : 'bg-fill-2 text-fg'
        }`}
      >
        {marker}
      </span>
      <h4 className={done ? 'text-xs font-semibold text-positive' : 'text-xs font-semibold text-fg'}>
        {!done && <span className="sr-only">Step {marker}: </span>}
        {children}
      </h4>
    </div>
  );
}

// ---------------------------------------------------------------------------
// SendBlue setup wizard — guided multi-step flow
// ---------------------------------------------------------------------------

function SendBlueWizard({
  agentId,
  binding,
  onDone,
  onRemove,
}: {
  agentId: string;
  binding: ChannelBinding | undefined;
  onDone: () => void;
  onRemove: (id: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const [step, setStep] = useState<'idle' | 'creds' | 'verifying' | 'verified' | 'connecting' | 'done' | 'test'>('idle');
  const [apiKey, setApiKey] = useState('');
  const [apiSecret, setApiSecret] = useState('');
  const [numbers, setNumbers] = useState<string[]>([]);
  const [selectedNumber, setSelectedNumber] = useState('');
  const [error, setError] = useState('');
  const [testNumber, setTestNumber] = useState('');
  const [testSent, setTestSent] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const fid = useId();
  const ids = {
    apiKey: `${fid}-api-key`,
    apiSecret: `${fid}-api-secret`,
    number: `${fid}-number`,
    test: `${fid}-test`,
  };

  const [healthy, setHealthy] = useState(true);
  const [reconnecting, setReconnecting] = useState(false);

  const isActive = !!binding;
  const activeNumber = (binding?.config?.from_number as string) || '';

  // Check health on mount when active
  useEffect(() => {
    if (!isActive) return;
    sendblueHealth().then((h) => setHealthy(h.ready)).catch(() => setHealthy(false));
  }, [isActive]);

  const handleReconnect = async () => {
    if (!binding) return;
    setReconnecting(true);
    const reconnected = await reconnectSendBlue(agentId, binding);
    setReconnecting(false);
    if (reconnected) setHealthy(true);
    // Refresh either way: a failed reconnect may already have removed the old binding.
    onDone();
  };

  const cardClass = `mb-2.5 overflow-hidden rounded-lg bg-fill-1 ${
    isActive ? 'border border-positive/25' : 'border border-dashed border-line'
  }`;

  const handleVerify = async () => {
    setError('');
    setStep('verifying');
    try {
      const result = await sendblueVerify(apiKey, apiSecret);
      if (result.valid && result.numbers.length > 0) {
        setNumbers(result.numbers);
        setSelectedNumber(result.numbers[0]);
        setStep('verified');
      } else if (result.valid) {
        // Free tier / shared line — no dedicated number returned
        // Move to verified step so user can enter the number manually
        setNumbers([]);
        setSelectedNumber('');
        setStep('verified');
      } else {
        setError('SendBlue didn’t accept these credentials. Check the API key ID and secret, then verify again.');
        setStep('creds');
      }
    } catch (e) {
      setError((e as Error).message);
      setStep('creds');
    }
  };

  const handleConnect = async () => {
    setError('');
    setStep('connecting');
    try {
      // 1. Bind the channel
      await bindAgentChannel(agentId, 'sendblue', {
        api_key_id: apiKey,
        api_secret_key: apiSecret,
        from_number: selectedNumber,
      });
      // 2. Try to auto-register webhook (best effort)
      try {
        const webhookUrl = `${window.location.origin}/webhooks/sendblue`;
        await sendblueRegisterWebhook(apiKey, apiSecret, webhookUrl);
      } catch {
        // Non-fatal — user may need to set up ngrok manually
      }
      setStep('done');
      onDone();
    } catch (e) {
      setError((e as Error).message);
      setStep('verified');
    }
  };

  const handleTest = async () => {
    if (!testNumber.trim()) return;
    setError('');
    try {
      const cfg = binding?.config || {};
      await sendblueTest(
        (cfg.api_key_id as string) || apiKey,
        (cfg.api_secret_key as string) || apiSecret,
        activeNumber || selectedNumber,
        testNumber.trim(),
      );
      setTestSent(true);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const removeDialog = binding ? (
    <ConfirmDialog
      open={confirmRemove}
      onOpenChange={setConfirmRemove}
      title="Remove iMessage / SMS?"
      description={`Your agent stops answering texts sent to ${activeNumber || 'its number'}. To reconnect later, you’ll need your SendBlue API key and secret again.`}
      confirmLabel="Remove Channel"
      destructive
      onConfirm={() => onRemove(binding.id)}
    />
  ) : null;

  const header = (subtitle: ReactNode, actions: ReactNode) => (
    <div className="relative flex items-center gap-2.5 px-3.5 py-3">
      <span aria-hidden="true" className="text-lg">{'💬'}</span>
      <div className="min-w-0 flex-1">
        <h3 className="text-callout font-semibold text-fg">iMessage / SMS</h3>
        {subtitle}
      </div>
      {actions}
    </div>
  );

  // Active state
  if (isActive && !expanded) {
    return (
      <div className={cardClass}>
        {header(
          <div className={healthy ? 'text-footnote text-positive' : 'text-footnote text-caution'}>
            {healthy ? `Active on ${activeNumber}` : `Disconnected — ${activeNumber}`}
          </div>,
          <div className="flex items-center gap-2">
            {!healthy && (
              <Button size="xs" onClick={handleReconnect} disabled={reconnecting}>
                {reconnecting ? 'Reconnecting…' : 'Reconnect'}
              </Button>
            )}
            <span
              className={`rounded-full px-2 py-0.5 text-footnote font-semibold ${
                healthy ? 'bg-positive/15 text-positive' : 'bg-caution/15 text-caution'
              }`}
            >
              {healthy ? 'Active' : 'Disconnected'}
            </span>
            <Button variant="outline" size="xs" aria-expanded={false} onClick={() => setExpanded(true)}>
              Details
            </Button>
          </div>,
        )}
        {removeDialog}
      </div>
    );
  }

  // Active + expanded (show how to use + test)
  if (isActive && expanded) {
    return (
      <div className={cardClass}>
        {header(
          <div className="text-footnote text-positive">Active on {activeNumber}</div>,
          <div className="flex gap-2">
            <Button variant="outline" size="xs" aria-expanded={true} onClick={() => setExpanded(false)}>
              Hide Details
            </Button>
            <Button
              variant="outline"
              size="xs"
              onClick={() => setConfirmRemove(true)}
              className="text-danger hover:bg-danger/10 hover:text-danger"
            >
              Remove…
            </Button>
          </div>,
        )}
        <div className="border-t border-line bg-canvas p-3.5">
          <p className="mb-2.5 text-xs leading-relaxed text-fg">
            <span aria-hidden="true">{'→'} </span>Text <strong>{activeNumber}</strong> from any phone to talk to your agent.
            Replies arrive as iMessage (blue bubbles) when possible, and as SMS otherwise.
          </p>

          <label htmlFor={ids.test} className="mb-2 block text-footnote font-semibold text-fg-2">
            Send a test message
          </label>
          <div className="flex gap-1.5">
            <Input
              id={ids.test}
              type="tel"
              value={testNumber}
              onChange={(e) => { setTestNumber(e.target.value); setTestSent(false); }}
              placeholder="Your phone number (+1…)"
              className="flex-1"
            />
            <Button size="sm" onClick={handleTest} disabled={!testNumber.trim() || testSent}>
              {testSent ? 'Test Sent' : 'Send Test'}
            </Button>
          </div>
          <LiveMessage tone="status" className="mt-1.5 text-footnote text-positive">
            {testSent && 'Test message sent. Check your phone.'}
          </LiveMessage>
          <LiveMessage tone="error" className="mt-1.5 text-footnote text-danger">{error}</LiveMessage>
        </div>
        {removeDialog}
      </div>
    );
  }

  // Not active — setup wizard. The Set Up button's ::after covers the header,
  // so the whole header toggles the flow, as before.
  return (
    <div className={cardClass}>
      {header(
        <div className="text-footnote text-fg-2">
          Your agent gets its own phone number. Text it by iMessage or SMS.
        </div>,
        <Button
          size="xs"
          aria-expanded={step !== 'idle'}
          onClick={() => setStep(step === 'idle' ? 'creds' : 'idle')}
          className="after:absolute after:inset-0 after:content-['']"
        >
          {step === 'idle' ? 'Set Up' : 'Cancel'}
        </Button>,
      )}

      {/* Step 1: Sign up + enter credentials */}
      {(step === 'creds' || step === 'verifying') && (
        <div className="border-t border-line bg-canvas p-3.5">
          <StepHeading marker={1}>Create a SendBlue account</StepHeading>
          <Button
            variant="outline"
            size="sm"
            className="mb-3.5"
            onClick={() => window.open('https://dashboard.sendblue.com/company-signup', '_blank')}
          >
            Open SendBlue Sign-Up <span aria-hidden="true">{'→'}</span>
          </Button>

          <StepHeading marker={2}>Paste your API credentials</StepHeading>
          <p className="mb-2 text-footnote text-fg-2">
            Go to your{' '}
            <a href="https://dashboard.sendblue.co/api-credentials" target="_blank" rel="noopener noreferrer" className={LINK}>
              SendBlue API Credentials page
              <span className="sr-only"> (opens in a new window)</span>
            </a>{' '}
            and copy the API Key and API Secret.
          </p>

          <div className="mb-2">
            <label htmlFor={ids.apiKey} className="mb-1 block text-footnote font-medium text-fg-2">
              API Key ID <span aria-hidden="true">*</span>
            </label>
            <Input id={ids.apiKey} required autoComplete="off" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="Your API key ID" />
          </div>
          <div className="mb-3">
            <label htmlFor={ids.apiSecret} className="mb-1 block text-footnote font-medium text-fg-2">
              API Secret Key <span aria-hidden="true">*</span>
            </label>
            <Input id={ids.apiSecret} required autoComplete="off" value={apiSecret} onChange={(e) => setApiSecret(e.target.value)} placeholder="Your API secret key" type="password" />
          </div>

          <LiveMessage tone="error" className="mb-2 text-footnote text-danger">{error}</LiveMessage>

          <Button
            size="sm"
            onClick={handleVerify}
            disabled={!apiKey.trim() || !apiSecret.trim() || step === 'verifying'}
          >
            {step === 'verifying' ? 'Verifying…' : 'Verify & Find Number'}
          </Button>
        </div>
      )}

      {/* Step 2: Number found — confirm + connect */}
      {(step === 'verified' || step === 'connecting') && (
        <div className="border-t border-line bg-canvas p-3.5">
          <StepHeading marker={'✓'} done>Credentials verified</StepHeading>
          <StepHeading marker={3}>Your agent’s phone number</StepHeading>

          {numbers.length > 1 ? (
            <div className="mb-3">
              <label htmlFor={ids.number} className="mb-1 block text-footnote font-medium text-fg-2">
                Select a number for your agent
              </label>
              <select
                id={ids.number}
                value={selectedNumber}
                onChange={(e) => setSelectedNumber(e.target.value)}
                className={FIELD}
              >
                {numbers.map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </div>
          ) : numbers.length === 1 ? (
            <div className="mb-3 flex items-center gap-2 rounded-md border border-positive/25 bg-fill-1 px-3 py-2.5">
              <span aria-hidden="true" className="text-xl">{'📱'}</span>
              <div>
                <div className="text-sm font-bold text-positive">{selectedNumber}</div>
                <div className="text-footnote text-fg-2">This will be your agent’s phone number</div>
              </div>
            </div>
          ) : (
            <div className="mb-3">
              <p className="mb-2 rounded-md border-l-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-normal text-fg-2">
                Copy the phone number shown under <strong>“Send from”</strong> in your SendBlue dashboard
                and paste it below. On the free tier this is a shared number.
              </p>
              <label htmlFor={ids.number} className="mb-1 block text-footnote font-medium text-fg-2">
                SendBlue phone number <span aria-hidden="true">*</span>
              </label>
              <Input
                id={ids.number}
                type="tel"
                required
                value={selectedNumber}
                onChange={(e) => setSelectedNumber(e.target.value)}
                placeholder="+16452468235"
              />
            </div>
          )}

          <LiveMessage tone="error" className="mb-2 text-footnote text-danger">{error}</LiveMessage>

          <Button
            size="sm"
            onClick={handleConnect}
            disabled={step === 'connecting' || !selectedNumber.trim()}
          >
            {step === 'connecting' ? 'Activating…' : 'Activate Phone Number'}
          </Button>
        </div>
      )}

      {/* Step 3: Done — success + webhook setup */}
      {step === 'done' && (
        <SendBlueWebhookStep
          apiKey={apiKey}
          apiSecret={apiSecret}
          selectedNumber={selectedNumber}
        />
      )}
    </div>
  );
}

function MessagingTab({ agentId }: { agentId: string }) {
  const [bindings, setBindings] = useState<ChannelBinding[]>([]);
  const [setupType, setSetupType] = useState<string | null>(null);
  const [formValues, setFormValues] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [pendingRemove, setPendingRemove] = useState<{ id: string; name: string } | null>(null);
  const [removeOpen, setRemoveOpen] = useState(false);
  const fid = useId();

  const loadBindings = useCallback(() => {
    fetchAgentChannels(agentId).then(setBindings).catch(() => setBindings([]));
  }, [agentId]);

  useEffect(() => { loadBindings(); }, [loadBindings]);

  const setField = (key: string, value: string) => {
    setFormValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleSetup = async (ch: MessagingChannelConfig) => {
    // Check required fields
    const missing = ch.fields.filter(
      (f) => f.required && !formValues[f.key]?.trim(),
    );
    if (missing.length > 0) return;

    setLoading(true);
    const config: Record<string, string> = {};
    for (const f of ch.fields) {
      const v = formValues[f.key]?.trim();
      if (v) config[f.key] = v;
    }
    const connected = await connectMessagingChannel(agentId, ch, config);
    setLoading(false);
    // A failed setup keeps the form filled in, so the tokens can be corrected.
    if (!connected) return;
    setSetupType(null);
    setFormValues({});
    loadBindings();
  };

  const handleRemove = async (bindingId: string, name: string) => {
    if (await removeMessagingChannel(agentId, bindingId, name)) loadBindings();
  };

  const copyText = (text: string) => {
    if (!navigator.clipboard) {
      toast.error('Couldn’t copy the manifest', { description: 'Select the text and copy it yourself.' });
      return;
    }
    navigator.clipboard.writeText(text).then(
      () => toast.success('Manifest copied'),
      () => toast.error('Couldn’t copy the manifest', { description: 'Select the text and copy it yourself.' }),
    );
  };

  return (
    <div className="p-4">
      <p className="mb-3.5 text-xs text-fg-2">
        Connect a messaging channel so you can talk to your agent from your phone or other devices.
      </p>

      {/* SendBlue wizard — primary option */}
      <SendBlueWizard
        agentId={agentId}
        binding={bindings.find((b) => b.channel_type === 'sendblue')}
        onDone={loadBindings}
        onRemove={(id) => { void handleRemove(id, 'iMessage / SMS'); }}
      />

      <h3 className="mt-3.5 mb-2 text-footnote font-semibold tracking-wider text-fg-2 uppercase">
        Other Messaging Channels
      </h3>

      {MESSAGING_CHANNELS.map((ch) => {
        const binding = bindings.find((b) => b.channel_type === ch.type);
        const cfg = (binding?.config || {}) as Record<string, unknown>;
        const isSetup = setupType === ch.type;

        // Check if required fields are filled
        const canConnect = ch.fields.every(
          (f) => !f.required || formValues[f.key]?.trim(),
        );

        return (
          <div
            key={ch.type}
            className={`mb-2.5 overflow-hidden rounded-lg bg-fill-1 ${
              binding ? 'border border-positive/25' : 'border border-dashed border-line'
            }`}
          >
            {/* Header row */}
            <div className="flex items-center gap-2.5 px-3.5 py-3">
              <span aria-hidden="true" className="text-lg">{ch.icon}</span>
              <div className="min-w-0 flex-1">
                <h4 className="text-callout font-semibold text-fg">{ch.name}</h4>
                <div className={binding ? 'text-footnote text-positive' : 'text-footnote text-fg-2'}>
                  {binding ? ch.activeLabel(cfg) : ch.description}
                </div>
              </div>
              {binding ? (
                <div className="flex items-center gap-2">
                  <span className="rounded-full bg-positive/15 px-2 py-0.5 text-footnote font-semibold text-positive">
                    Active
                  </span>
                  <Button
                    variant="outline"
                    size="xs"
                    aria-label={`Remove ${ch.name}`}
                    onClick={() => {
                      setPendingRemove({ id: binding.id, name: ch.name });
                      setRemoveOpen(true);
                    }}
                  >
                    Remove…
                  </Button>
                </div>
              ) : (
                <Button
                  size="xs"
                  aria-expanded={isSetup}
                  aria-label={isSetup ? `Cancel ${ch.name} Setup` : `Set Up ${ch.name}`}
                  onClick={() => {
                    setSetupType(isSetup ? null : ch.type);
                    setFormValues({});
                  }}
                >
                  {isSetup ? 'Cancel' : 'Set Up'}
                </Button>
              )}
            </div>

            {/* Active state: how to use */}
            {binding && (
              <div className="border-t border-line bg-canvas px-3.5 py-2.5">
                <div className="flex items-start gap-1.5 text-footnote text-fg-2">
                  <span aria-hidden="true" className="shrink-0">{'→'}</span>
                  <span>{ch.howToUse(cfg)}</span>
                </div>
              </div>
            )}

            {/* Setup form */}
            {isSetup && (
              <form
                className="border-t border-line bg-canvas p-3.5"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!loading && canConnect) handleSetup(ch);
                }}
              >
                {/* Setup instructions */}
                <div className="mb-3 rounded-md border-l-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-normal text-fg-2">
                  {ch.setupSteps.map((step, i) => {
                    if (step.startsWith('COPYABLE:')) {
                      const text = step.slice(9);
                      return (
                        <div key={i} className="mt-1 mb-1.5">
                          <div className="relative max-h-20 overflow-y-auto rounded border border-line bg-canvas px-2.5 py-2 font-mono text-footnote leading-snug break-all text-fg">
                            <Button
                              variant="secondary"
                              size="xs"
                              aria-label="Copy App Manifest"
                              onClick={() => copyText(text)}
                              className="sticky top-0 float-right ml-2 gap-1 font-sans"
                            >
                              <Copy aria-hidden="true" /> Copy
                            </Button>
                            {text}
                          </div>
                        </div>
                      );
                    }
                    return (
                      <div key={i} className={i < ch.setupSteps.length - 1 ? 'mb-1' : undefined}>
                        {step}
                      </div>
                    );
                  })}
                </div>

                {/* Form fields */}
                {ch.fields.map((field) => {
                  const fieldId = `${fid}-${ch.type}-${field.key}`;
                  return (
                    <div key={field.key} className="mb-2">
                      <label htmlFor={fieldId} className="mb-1 block text-footnote font-medium text-fg-2">
                        {field.label}
                        {field.required && <span aria-hidden="true"> *</span>}
                      </label>
                      <Input
                        id={fieldId}
                        type={field.type || 'text'}
                        required={field.required}
                        autoComplete="off"
                        value={formValues[field.key] || ''}
                        onChange={(e) => setField(field.key, e.target.value)}
                        placeholder={field.placeholder}
                      />
                    </div>
                  );
                })}

                {/* Connect button */}
                <Button type="submit" size="sm" className="mt-1" disabled={loading || !canConnect}>
                  {loading ? 'Connecting…' : `Connect ${ch.name}`}
                </Button>
              </form>
            )}
          </div>
        );
      })}

      <ConfirmDialog
        open={removeOpen}
        onOpenChange={setRemoveOpen}
        title={`Remove ${pendingRemove?.name ?? 'Channel'}?`}
        description={`Your agent stops receiving messages from ${pendingRemove?.name ?? 'this channel'}. To reconnect later, you’ll need to enter its tokens again.`}
        confirmLabel="Remove Channel"
        destructive
        onConfirm={async () => {
          if (pendingRemove) await handleRemove(pendingRemove.id, pendingRemove.name);
        }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Learning tab component
// ---------------------------------------------------------------------------

function LearningTab({ agentId, learningEnabled }: { agentId: string; learningEnabled: boolean }) {
  const [logs, setLogs] = useState<LearningLogEntry[]>([]);
  const [triggering, setTriggering] = useState(false);

  useEffect(() => {
    fetchLearningLog(agentId).then(setLogs).catch(() => {});
  }, [agentId]);

  async function handleTrigger() {
    setTriggering(true);
    const started = await runAgentLearning(agentId);
    setTriggering(false);
    // Refresh after a short delay
    if (started) setTimeout(() => fetchLearningLog(agentId).then(setLogs).catch(() => {}), 1000);
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-medium text-fg">Learning</h2>
          <span
            className={`rounded-full px-2 py-0.5 text-xs ${
              learningEnabled ? 'bg-positive/10 text-positive' : 'bg-fill-1 text-fg-3'
            }`}
          >
            {learningEnabled ? 'Enabled' : 'Disabled'}
          </span>
        </div>
        <Button size="sm" onClick={handleTrigger} disabled={triggering} className="gap-1.5">
          <RefreshCw aria-hidden="true" className={triggering ? 'size-3 animate-spin' : 'size-3'} />
          {triggering ? 'Running…' : 'Run Learning'}
        </Button>
      </div>
      {logs.length === 0 ? (
        <div className="py-8 text-center text-sm text-fg-3">
          No learning events yet. Run the agent, or choose Run Learning to start a pass now.
        </div>
      ) : (
        <ul className="space-y-2">
          {logs.map((entry) => (
            <li key={entry.id} className="rounded-lg border border-line bg-fill-1 p-3 text-sm">
              <div className="mb-1 flex items-center justify-between">
                <span className="rounded bg-fill-2 px-2 py-0.5 text-xs text-fg-2">
                  {entry.event_type}
                </span>
                <span className="text-xs text-fg-3">
                  {formatRelativeTime(entry.created_at)}
                </span>
              </div>
              {entry.description && (
                <p className="text-fg-2">{entry.description}</p>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Logs tab component
// ---------------------------------------------------------------------------

function LogsTab({ agentId }: { agentId: string }) {
  const [traces, setTraces] = useState<AgentTrace[]>([]);
  const [learningEntries, setLearningEntries] = useState<LearningLogEntry[]>([]);
  const [expandedTrace, setExpandedTrace] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [t, l] = await Promise.all([
        fetchAgentTraces(agentId),
        fetchLearningLog(agentId),
      ]);
      setTraces(t);
      setLearningEntries(l);
    } catch {
      // ignore
    }
  }, [agentId]);

  useEffect(() => {
    loadData();
    // Fallback slow poll — WS is primary, this catches missed events
    const interval = setInterval(loadData, 30000);
    return () => clearInterval(interval);
  }, [loadData]);

  // Event-driven refresh — trace/learning entries are created by tick + tool events
  useAgentEvents(agentId, loadData, [
    'agent_tick_end',
    'agent_tick_error',
    'tool_call_end',
    'inference_end',
    'agent_learning_completed',
  ]);

  // Merge traces and learning entries into a unified timeline
  type TimelineEntry =
    | { kind: 'trace'; data: AgentTrace; ts: number }
    | { kind: 'learning'; data: LearningLogEntry; ts: number };

  const timeline: TimelineEntry[] = [
    ...traces.map((t): TimelineEntry => ({ kind: 'trace', data: t, ts: t.started_at })),
    ...learningEntries.map((e): TimelineEntry => ({ kind: 'learning', data: e, ts: e.created_at })),
  ].sort((a, b) => b.ts - a.ts);

  // Tool events are the agent at work (purple). Cyan is kept for live runs.
  const learningEventTone = (eventType: string) => {
    if (eventType === 'query_complete') return { dot: 'bg-positive', badge: 'bg-positive/10 text-positive' };
    if (eventType === 'tool_call' || eventType === 'tool_result') return { dot: 'bg-agent', badge: 'bg-agent-soft text-agent' };
    if (eventType === 'query_error') return { dot: 'bg-danger', badge: 'bg-danger/10 text-danger' };
    return { dot: 'bg-fg-3', badge: 'bg-fill-2 text-fg-2' };
  };

  const learningEventLabel = (eventType: string) => {
    if (eventType === 'query_start') return 'Query';
    if (eventType === 'query_complete') return 'Complete';
    if (eventType === 'tool_call') return 'Tool Call';
    if (eventType === 'tool_result') return 'Tool Result';
    if (eventType === 'query_error') return 'Error';
    return eventType;
  };

  const errorTypeTone = (errorType: string) =>
    errorType === 'fatal'
      ? 'bg-danger/10 text-danger'
      : errorType === 'escalate'
        ? 'bg-caution/10 text-caution'
        : 'bg-fill-2 text-fg-2';

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-medium text-fg">
          Activity Log
        </h2>
        <span className="text-xs text-fg-3">
          {timeline.length} entr{timeline.length !== 1 ? 'ies' : 'y'} · updates automatically
        </span>
      </div>
      {timeline.length === 0 ? (
        <div className="py-8 text-center text-sm text-fg-3">
          No activity yet. Ask the agent a question or run it to see its activity here.
        </div>
      ) : (
        <ul className="space-y-2">
          {timeline.map((entry) => {
            if (entry.kind === 'learning') {
              const e = entry.data;
              const tone = learningEventTone(e.event_type);
              return (
                <li
                  key={`learn-${e.id}`}
                  className="rounded-lg border border-line bg-fill-1 p-3 text-sm"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span aria-hidden="true" className={`inline-block size-2 rounded-full ${tone.dot}`} />
                      <span className={`rounded px-1.5 py-0.5 text-footnote font-medium ${tone.badge}`}>
                        {learningEventLabel(e.event_type)}
                      </span>
                    </div>
                    <span className="text-xs text-fg-3">
                      {formatRelativeTime(e.created_at)}
                    </span>
                  </div>
                  <div className="mt-1 text-xs text-fg-2">
                    {e.description}
                  </div>
                </li>
              );
            }

            // Trace entry
            const t = entry.data;
            const errorDetail = t.metadata?.error_detail as
              | { error_type: string; error_message: string; suggested_action: string }
              | undefined;
            const isError = t.outcome !== 'success';
            const isExpanded = expandedTrace === t.id;
            const expandable = isError && !!errorDetail;
            const detailId = `trace-${t.id}-detail`;

            // Spans only: this sits inside a <button> when the row expands.
            const summary = (
              <>
                <span className="flex items-center justify-between">
                  <span className="flex items-center gap-2">
                    <span
                      aria-hidden="true"
                      className={`inline-block size-2 rounded-full ${t.outcome === 'success' ? 'bg-positive' : 'bg-danger'}`}
                    />
                    <span className="text-fg">{t.outcome}</span>
                    <span className="rounded bg-canvas px-1.5 py-0.5 text-footnote font-medium text-fg-2">
                      Trace
                    </span>
                    {errorDetail && (
                      <span className={`rounded px-1.5 py-0.5 text-footnote font-medium ${errorTypeTone(errorDetail.error_type)}`}>
                        {errorDetail.error_type}
                      </span>
                    )}
                  </span>
                  <span className="flex items-center gap-1 text-xs text-fg-3">
                    {formatRelativeTime(t.started_at)}
                    {expandable && (
                      <ChevronRight
                        size={13}
                        aria-hidden="true"
                        className={`transition-transform ${isExpanded ? 'rotate-90' : ''}`}
                      />
                    )}
                  </span>
                </span>
                <span className="mt-1 flex items-center gap-3 text-xs text-fg-3">
                  <span>{t.duration.toFixed(1)}s</span>
                  <span>{t.steps} step{t.steps !== 1 ? 's' : ''}</span>
                </span>
              </>
            );

            return (
              <li
                key={`trace-${t.id}`}
                className="rounded-lg border border-line bg-fill-1 text-sm"
              >
                {expandable ? (
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    aria-controls={detailId}
                    onClick={() => setExpandedTrace(isExpanded ? null : t.id)}
                    className={`block w-full rounded-lg p-3 text-left transition-colors hover:bg-fill-2 ${INSET_FOCUS}`}
                  >
                    {summary}
                  </button>
                ) : (
                  <div className="p-3">{summary}</div>
                )}
                {isExpanded && errorDetail && (
                  <div id={detailId} className="mx-3 mb-3 space-y-1.5 border-t border-line pt-2 text-xs">
                    <div>
                      <span className="font-medium text-fg-2">Error: </span>
                      <span className="text-fg">{errorDetail.error_message}</span>
                    </div>
                    <div>
                      <span className="font-medium text-fg-2">Action: </span>
                      <span className="text-fg">{errorDetail.suggested_action}</span>
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main page component
// ---------------------------------------------------------------------------

type DetailTab = 'overview' | 'interact' | 'channels' | 'messaging' | 'tasks' | 'memory' | 'learning' | 'logs';

const DETAIL_TABS = [
  { id: 'interact', label: 'Interact', icon: MessageSquare },
  { id: 'overview', label: 'Overview', icon: Activity },
  { id: 'channels', label: 'Data Sources', icon: Database },
  { id: 'messaging', label: 'Messaging Channels', icon: Wifi },
  { id: 'tasks', label: 'Tasks', icon: ListTodo },
  { id: 'memory', label: 'Memory', icon: Brain },
  { id: 'learning', label: 'Learning', icon: Settings },
  { id: 'logs', label: 'Logs', icon: FileText },
] as const satisfies ReadonlyArray<{ id: DetailTab; label: string; icon: unknown }>;

const DETAIL_PANEL_ID = 'agent-detail-panel';

function detailTabId(tab: DetailTab): string {
  return `agent-detail-tab-${tab}`;
}

/**
 * The tab a key press moves to in a horizontal tab list, or null when the key
 * is not a tab-navigation key. Arrows wrap; Home and End jump to the ends.
 */
export function nextTabIndex(key: string, current: number, count: number): number | null {
  if (count <= 0) return null;
  switch (key) {
    case 'ArrowRight':
      return (current + 1) % count;
    case 'ArrowLeft':
      return (current - 1 + count) % count;
    case 'Home':
      return 0;
    case 'End':
      return count - 1;
    default:
      return null;
  }
}

/**
 * The agent detail tabs. Arrow keys, Home and End move between tabs and
 * select them (automatic activation); only the selected tab is in the Tab order.
 */
export function DetailTabList({
  active,
  onChange,
}: {
  active: DetailTab;
  onChange: (tab: DetailTab) => void;
}) {
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const current = DETAIL_TABS.findIndex((t) => t.id === active);
    const next = nextTabIndex(e.key, current, DETAIL_TABS.length);
    if (next === null) return;
    e.preventDefault();
    const tab = DETAIL_TABS[next].id;
    onChange(tab);
    document.getElementById(detailTabId(tab))?.focus();
  };

  return (
    <div
      role="tablist"
      aria-label="Agent sections"
      onKeyDown={onKeyDown}
      className="mb-6 flex gap-1 overflow-x-auto rounded-lg bg-fill-1 p-1"
    >
      {DETAIL_TABS.map(({ id, label, icon: Icon }) => {
        const selected = id === active;
        return (
          <button
            key={id}
            id={detailTabId(id)}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={DETAIL_PANEL_ID}
            tabIndex={selected ? 0 : -1}
            onClick={() => onChange(id)}
            className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-2 text-xs transition-colors ${INSET_FOCUS} ${
              selected
                ? 'bg-canvas font-medium text-fg shadow-sm'
                : 'text-fg-2 hover:bg-fill-2 hover:text-fg'
            }`}
          >
            <Icon size={13} aria-hidden="true" />
            {label}
          </button>
        );
      })}
    </div>
  );
}

export function AgentsPage() {
  const managedAgents = useAppStore((s) => s.managedAgents);
  const setManagedAgents = useAppStore((s) => s.setManagedAgents);
  const selectedAgentId = useAppStore((s) => s.selectedAgentId);
  const setSelectedAgentId = useAppStore((s) => s.setSelectedAgentId);
  const savings = useAppStore((s) => s.savings);
  const [loading, setLoading] = useState(true);
  const [agentManagerAvailable, setAgentManagerAvailable] = useState<boolean | null>(null);
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [channels, setChannels] = useState<ChannelBinding[]>([]);
  const [templates, setTemplates] = useState<AgentTemplate[]>([]);
  const [showWizard, setShowWizard] = useState(false);
  const [detailTab, setDetailTab] = useState<DetailTab>('interact');
  const [deleteTarget, setDeleteTarget] = useState<ManagedAgent | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const agents = await fetchManagedAgents();
      setManagedAgents(agents);
      setAgentManagerAvailable(true);
    } catch (err: any) {
      if (err.message?.includes('404')) {
        setAgentManagerAvailable(false);
      }
      setManagedAgents([]);
    } finally {
      setLoading(false);
    }
  }, [setManagedAgents]);

  useEffect(() => {
    refresh();
    fetchTemplates().then(setTemplates).catch(() => {});
  }, [refresh]);

  const selectedAgent = managedAgents.find((a) => a.id === selectedAgentId);

  useEffect(() => {
    if (selectedAgentId) {
      fetchAgentTasks(selectedAgentId).then(setTasks).catch(() => setTasks([]));
      fetchAgentChannels(selectedAgentId).then(setChannels).catch(() => setChannels([]));
    }
  }, [selectedAgentId]);

  const handlePause = async (id: string) => {
    await pauseManagedAgent(id).catch(() => {});
    await refresh();
  };

  const handleResume = async (id: string) => {
    await resumeManagedAgent(id).catch(() => {});
    await refresh();
  };

  const handleDelete = async (id: string) => {
    try {
      await deleteManagedAgent(id);
    } catch (err: any) {
      toast.error('Couldn’t delete the agent', {
        description: err?.message || 'Check that the ALP server is running, then try again.',
      });
      await refresh();
      return;
    }
    if (selectedAgentId === id) setSelectedAgentId(null);
    await refresh();
  };

  /** Asks before deleting: the agent can't be brought back from the UI. */
  const requestDelete = (agent: ManagedAgent) => {
    setDeleteTarget(agent);
    setDeleteOpen(true);
  };

  const handleRun = async (id: string) => {
    try {
      await runManagedAgent(id);
    } catch (err: any) {
      toast.error('Couldn’t start the agent', {
        description: err.message || 'Check that the ALP server is running, then try again.',
      });
      await refresh();
      return;
    }
    await refresh();
    setTimeout(async () => {
      try {
        const agent = await fetchManagedAgent(id);
        if (agent.status === 'error') {
          toast.error(`Agent “${agent.name}” failed`, {
            description: agent.summary_memory?.replace(/^ERROR: /, '') || 'Open the agent’s Logs tab for details.',
          });
          useAppStore.getState().addLogEntry({
            timestamp: Date.now(), level: 'error', category: 'model',
            message: `Agent "${agent.name}" failed: ${agent.summary_memory || 'Unknown error'}`,
          });
        }
      } catch {}
      await refresh();
    }, 3000);
  };

  const handleRecover = async (id: string) => {
    try {
      const result = await recoverManagedAgent(id);
      if (result.checkpoint) {
        toast.success('Agent recovered from checkpoint');
      } else {
        toast.success('Agent reset to idle', { description: 'No checkpoint was available to restore.' });
      }
      setDetailTab('overview');
    } catch (err: any) {
      toast.error('Couldn’t recover the agent', {
        description: err.message || 'Check that the ALP server is running, then try again.',
      });
    }
    await refresh();
  };

  const prevStatuses = useRef<Record<string, string>>({});
  useEffect(() => {
    const interval = setInterval(async () => {
      try {
        const agents = await fetchManagedAgents();
        for (const agent of agents) {
          const prev = prevStatuses.current[agent.id];
          if (prev && prev !== 'error' && agent.status === 'error') {
            toast.error(`Agent “${agent.name}” failed`, {
              description: agent.summary_memory?.replace(/^ERROR: /, '') || 'Open the agent’s Logs tab for details.',
            });
          }
          prevStatuses.current[agent.id] = agent.status;
        }
        // Keep the agent list — and the derived selectedAgent status badge —
        // live. This poll previously fetched statuses only to fire error
        // toasts and threw the result away, so a detail header could stay
        // stuck on "running" after a tick finished on the backend.
        setManagedAgents(agents);
      } catch {}
    }, 5000);
    return () => clearInterval(interval);
  }, [setManagedAgents]);

  if (loading) {
    return (
      <div role="status" className="flex flex-1 items-center justify-center text-fg-3">
        Loading agents…
      </div>
    );
  }

  const newAgentDisabled = agentManagerAvailable === false;
  let view: ReactNode;

  // ── Detail View ─────────────────────────────────────────────────────────

  if (selectedAgent) {
    const successRate =
      tasks.length > 0
        ? Math.round((tasks.filter((t) => t.status === 'completed').length / tasks.length) * 100)
        : null;

    view = (
      <div className="flex-1 overflow-y-auto px-6 py-10">
        <div className="max-w-5xl mx-auto">
        {/* Back button */}
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setSelectedAgentId(null)}
          aria-label="Back to Agents"
          className="mb-4 -ml-2 gap-1"
        >
          <ChevronLeft aria-hidden="true" className="size-4" /> Agents
        </Button>

        {/* Header */}
        <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
          <div className="flex items-center gap-3">
            <Bot size={24} aria-hidden="true" className="text-agent" />
            <div>
              <h1 className="text-xl font-semibold text-fg">
                {selectedAgent.name}
              </h1>
              <div className="mt-1 flex items-center gap-2">
                <StatusBadge status={selectedAgent.status} />
                <span className="text-xs text-fg-3">
                  {selectedAgent.agent_type}
                </span>
              </div>
            </div>
          </div>
          {/* Header actions */}
          <div className="flex items-center gap-2">
            {detailTab === 'interact' ? (
              <span className="flex items-center gap-1.5 rounded-lg border border-positive/25 bg-positive/10 px-3 py-1.5 text-xs text-positive">
                <MessageSquare size={13} aria-hidden="true" /> Ready. Ask a question below.
              </span>
            ) : (
              <Button onClick={() => handleRun(selectedAgent.id)} className="gap-1.5">
                <Zap aria-hidden="true" className="size-3.5" /> Run Now
              </Button>
            )}
            {(selectedAgent.status === 'running' || selectedAgent.status === 'idle') && (
              <Button variant="outline" onClick={() => handlePause(selectedAgent.id)} className="gap-1.5">
                <Pause aria-hidden="true" className="size-3.5" /> Pause
              </Button>
            )}
            {selectedAgent.status === 'paused' && (
              <Button variant="outline" onClick={() => handleResume(selectedAgent.id)} className="gap-1.5">
                <Play aria-hidden="true" className="size-3.5 text-positive" /> Resume
              </Button>
            )}
            {(selectedAgent.status === 'error' || selectedAgent.status === 'stalled' || selectedAgent.status === 'needs_attention') && (
              <Button variant="destructive" onClick={() => handleRecover(selectedAgent.id)} className="gap-1.5">
                <AlertTriangle aria-hidden="true" className="size-3.5" /> Recover
              </Button>
            )}
            <Button
              variant="ghost"
              size="icon"
              onClick={() => requestDelete(selectedAgent)}
              aria-label="Delete Agent"
              title="Delete Agent"
              className="text-danger hover:bg-danger/10 hover:text-danger"
            >
              <Trash2 aria-hidden="true" />
            </Button>
          </div>
        </div>

        <DetailTabList active={detailTab} onChange={setDetailTab} />

        <div role="tabpanel" id={DETAIL_PANEL_ID} aria-labelledby={detailTabId(detailTab)}>
        {/* Tab: Overview */}
        {detailTab === 'overview' && (
          <div className="space-y-3">
            {/* Instruction */}
            <AgentInstructionSection agent={selectedAgent} onAgentUpdated={refresh} />

            {/* Configuration */}
            <section className="rounded-lg border border-line bg-fill-1 p-3">
              <h2 className="mb-2 text-sm font-semibold text-fg">
                Configuration
              </h2>
              <AgentConfigGrid agent={selectedAgent} onAgentUpdated={refresh} />
              <div className="mt-2 border-t border-line pt-2">
                <span className="font-mono text-xs text-fg-3">
                  ID: {selectedAgent.id}
                </span>
              </div>
            </section>

            {/* Hint for deep research agents */}
            {selectedAgent.agent_type === 'deep_research' && (
              <div className="flex items-start gap-3 rounded-lg border border-line bg-fill-1 p-3 text-sm">
                <Database size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-fg-2" />
                <div className="text-fg-2">
                  <strong className="text-fg">Tip:</strong> Connect your personal data in the{' '}
                  <button type="button" onClick={() => setDetailTab('channels')} className={LINK}>
                    Data Sources
                  </button>{' '}
                  tab, then set up{' '}
                  <button type="button" onClick={() => setDetailTab('messaging')} className={LINK}>
                    Messaging Channels
                  </button>{' '}
                  to talk to this agent from your phone.
                </div>
              </div>
            )}

            {/* Usage stats + savings — single compact row */}
            {(() => {
              const inTok = selectedAgent.input_tokens ?? 0;
              const outTok = selectedAgent.output_tokens ?? 0;
              const modelName = (selectedAgent.config?.model as string) || '';
              const paramMatch = modelName.match(/:(\d+(?:\.\d+)?)b/i);
              const paramsB = paramMatch ? parseFloat(paramMatch[1]) : 9;
              const flops = 2 * paramsB * 1e9 * (inTok + outTok);
              const providers = [
                { label: 'GPT-5.6 Sol', inPer1M: 5.0, outPer1M: 30.0 },
                { label: 'Claude Fable 5', inPer1M: 10.0, outPer1M: 50.0 },
                { label: 'Gemini 3.1 Pro', inPer1M: 2.0, outPer1M: 12.0 },
              ];
              const energyWh = (inTok + outTok) / 1000 * 0.4;
              const energyKj = energyWh * 3.6;
              const fmtFlops = flops >= 1e15 ? `${(flops / 1e15).toFixed(1)} PFLOPs` : `${(flops / 1e12).toFixed(1)} TFLOPs`;
              const hasSavings = inTok + outTok > 0;
              const sectionTitle = 'mb-2 text-footnote font-semibold tracking-wide text-fg-3 uppercase';
              const figure = 'text-xl font-bold leading-none';
              const caption = 'mt-1 text-xs text-fg-3';
              return (
                <div className="rounded-xl border border-line bg-fill-1 p-4">
                  <div className="flex flex-wrap items-stretch gap-0">
                    {/* Agent Statistics */}
                    <div className="pr-5">
                      <h3 className={sectionTitle}>Agent Statistics</h3>
                      <div className="flex gap-5">
                        <div>
                          <p className={`${figure} text-fg`}>{selectedAgent.total_runs ?? 0}</p>
                          <p className={caption}>Total Queries</p>
                        </div>
                        <div>
                          <p className={`${figure} text-fg`}>{inTok.toLocaleString()}</p>
                          <p className={caption}>Input Tokens</p>
                        </div>
                        <div>
                          <p className={`${figure} text-fg`}>{outTok.toLocaleString()}</p>
                          <p className={caption}>Output Tokens</p>
                        </div>
                      </div>
                    </div>
                    {hasSavings && (<>
                      <div aria-hidden="true" className="w-px bg-line" />
                      {/* Local Utilization */}
                      <div className="px-5">
                        <h3 className={sectionTitle}>Local Utilization</h3>
                        <div className="flex gap-5">
                          <div>
                            <p className={`${figure} text-positive`}>{fmtFlops}</p>
                            <p className={caption}>Compute</p>
                          </div>
                          <div>
                            <p className={`${figure} text-positive`}>{energyKj.toFixed(2)} kJ</p>
                            <p className={caption}>Energy</p>
                          </div>
                        </div>
                      </div>
                      <div aria-hidden="true" className="w-px bg-line" />
                      {/* Dollars Saved */}
                      <div className="pl-5">
                        <h3 className={sectionTitle}>Dollars Saved vs.</h3>
                        <div className="flex gap-5">
                          {providers.map((p) => {
                            const cost = (inTok / 1e6) * p.inPer1M + (outTok / 1e6) * p.outPer1M;
                            return (
                              <div key={p.label}>
                                <p className={`${figure} text-positive`}>${cost.toFixed(4)}</p>
                                <p className={caption}>{p.label}</p>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    </>)}
                  </div>
                </div>);
            })()}

            {/* Channels summary */}
            {channels.length > 0 && (
              <section className="rounded-lg border border-line bg-fill-1 p-4">
                <h2 className="mb-2 text-sm font-medium text-fg-2">
                  Messaging Channels
                </h2>
                <ul>
                  {channels.map((b) => (
                    <li key={b.id} className="py-1 text-sm text-fg">
                      {b.channel_type}: {b.routing_mode}
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </div>
        )}

        {/* Tab: Interact */}
        {detailTab === 'interact' && <InteractTab agentId={selectedAgent.id} agentStatus={selectedAgent.status} onRunStateChange={refresh} />}

        {/* Tab: Channels */}
        {detailTab === 'channels' && (
          <ChannelsTab agentId={selectedAgent.id} />
        )}

        {/* Tab: Messaging */}
        {detailTab === 'messaging' && (
          <MessagingTab agentId={selectedAgent.id} />
        )}

        {/* Tab: Tasks */}
        {detailTab === 'tasks' && (
          tasks.length === 0 ? (
            <div className="py-8 text-center text-sm text-fg-3">
              No tasks yet. Tasks appear here when the agent runs.
            </div>
          ) : (
            <ul className="space-y-2">
              {tasks.map((t) => (
                <li key={t.id} className="rounded-lg border border-line bg-fill-1 p-3">
                  <div className="flex items-start justify-between gap-3">
                    <span className="text-sm text-fg">
                      {t.description}
                    </span>
                    <span className={`shrink-0 rounded px-2 py-0.5 text-xs ${statusTone(t.status).badge}`}>
                      {statusLabel(t.status)}
                    </span>
                  </div>
                </li>
              ))}
            </ul>
          )
        )}

        {/* Tab: Memory */}
        {detailTab === 'memory' && (
          <section className="rounded-lg border border-line bg-fill-1 p-4">
            <h2 className="mb-3 flex items-center gap-2 text-sm font-medium text-fg-2">
              <Brain size={14} aria-hidden="true" /> Summary Memory
            </h2>
            <p className={`whitespace-pre-wrap text-sm ${selectedAgent.summary_memory ? 'text-fg' : 'text-fg-3'}`}>
              {selectedAgent.summary_memory || 'No memory yet. The agent saves a summary here after each run.'}
            </p>
          </section>
        )}

        {/* Tab: Learning */}
        {detailTab === 'learning' && (
          <LearningTab agentId={selectedAgent.id} learningEnabled={!!selectedAgent.learning_enabled} />
        )}

        {/* Tab: Logs */}
        {detailTab === 'logs' && (
          <LogsTab agentId={selectedAgent.id} />
        )}
        </div>
        </div>
      </div>
    );
  } else {
    // ── List View ─────────────────────────────────────────────────────────
    view = (
      <div className="flex-1 overflow-y-auto px-6 py-10">
        <div className="max-w-5xl mx-auto">
        {/* Launch wizard modal */}
        {showWizard && (
          <LaunchWizard
            templates={templates}
            onClose={() => setShowWizard(false)}
            onLaunched={() => {
              setShowWizard(false);
              refresh();
            }}
          />
        )}

        <header className="mb-6">
          <div className="flex items-center justify-between">
            <h1 className="text-lg font-semibold text-fg">
              Agents
            </h1>
            {/* With no agents yet, the empty state below carries the one primary action. */}
            {managedAgents.length > 0 && (
              <Button
                onClick={() => agentManagerAvailable && setShowWizard(true)}
                disabled={newAgentDisabled}
                className="gap-2"
              >
                <Plus aria-hidden="true" /> New Agent
              </Button>
            )}
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            Long-running autonomous agents that can monitor sources, run tasks on a schedule, and message you through connected channels.
          </p>
        </header>

        {newAgentDisabled && (
          <div
            role="status"
            className="mb-4 flex items-center gap-3 rounded-lg border border-caution/25 bg-caution/10 px-4 py-3 text-sm text-caution"
          >
            <AlertTriangle size={16} aria-hidden="true" className="shrink-0" />
            <span>
              The agent manager is turned off. Set{' '}
              <code className="font-mono text-xs">agent_manager.enabled = true</code> in your config, then restart the
              ALP server.
            </span>
          </div>
        )}

        {/* Agent cards grid */}
        {managedAgents.length > 0 && (
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(300px,1fr))] gap-3">
            {managedAgents.map((a) => (
              <li key={a.id}>
                <AgentCard
                  agent={a}
                  onClick={() => {
                    setSelectedAgentId(a.id);
                    setDetailTab('overview');
                  }}
                  onPause={handlePause}
                  onResume={handleResume}
                  onRun={handleRun}
                  onRecover={handleRecover}
                  onDelete={() => requestDelete(a)}
                  onChat={(id) => {
                    setSelectedAgentId(id);
                    setDetailTab('interact');
                  }}
                  onEdit={(id) => {
                    setSelectedAgentId(id);
                    setDetailTab('overview');
                  }}
                />
              </li>
            ))}
          </ul>
        )}

        {managedAgents.length === 0 && (
          <div className="py-16 text-center text-fg-3">
            <Bot size={48} aria-hidden="true" className="mx-auto mb-4 text-fg-3" />
            <h2 className="mb-2 font-medium text-fg-2">
              No agents yet
            </h2>
            <p className="mb-6 text-sm">
              Create an agent to run tasks on a schedule, watch your sources and message you with what it finds.
            </p>
            <Button
              size="lg"
              onClick={() => agentManagerAvailable && setShowWizard(true)}
              disabled={newAgentDisabled}
              className="gap-2 px-4"
            >
              <Plus aria-hidden="true" /> Create Your First Agent
            </Button>
          </div>
        )}
        </div>
      </div>
    );
  }

  return (
    <>
      {view}
      {/* One dialog for both views, so it survives the switch back to the list. */}
      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={`Delete “${deleteTarget?.name ?? 'Agent'}”?`}
        description="The agent stops running and is removed from your agents. You can’t undo this."
        confirmLabel="Delete Agent"
        destructive
        onConfirm={async () => {
          if (deleteTarget) await handleDelete(deleteTarget.id);
        }}
      />
    </>
  );
}
