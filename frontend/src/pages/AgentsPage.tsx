import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import { ForwardArrow } from '@/components/ForwardArrow';
import { InlineConnectForm, LocalConnectButton } from '@/components/setup/ConnectorForm';
import { connectsWithoutCredentials } from '@/components/setup/connector-ui';
import { useOAuthRedirectUri } from '@/components/setup/useOAuthRedirectUri';
import { localeDirection, localeTag, logicalArrowKey, relativeTime, type Locale, type Translate } from '@/lib/locale';
import { useEffect, useState, useCallback, useId, useRef } from 'react';
import type { KeyboardEvent, ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { toast } from 'sonner';
import { Menu } from '@base-ui/react/menu';
import { useAppStore } from '@/lib/store';
import { formatTokenCount, formatTokens } from '@/lib/format';
import {
  fetchManagedAgents,
  fetchAgentTasks,
  fetchAgentChannels,
  bindAgentChannel,
  unbindAgentChannel,
  fetchTemplates,
  createManagedAgent,
  previewCreateManagedAgent,
  pauseManagedAgent,
  resumeManagedAgent,
  archiveManagedAgent,
  previewArchiveManagedAgent,
  previewManagedAgentUpdate,
  fetchAgentAccess,
  changeAgentGrants,
  previewAgentGrants,
  fetchUngrantedAgents,
  runManagedAgent,
  recoverManagedAgent,
  sendAgentMessage,
  ApiError,
  fetchLearningLog,
  triggerLearning,
  fetchAgentTraces,
  fetchAgentTrace,
  fetchManagedAgent,
  fetchAvailableTools,
  updateManagedAgent,
  fetchRecommendedModel,
  sendblueVerify,
  sendblueRegisterWebhook,
  sendblueWebhookUrl,
  sendblueTest,
  sendblueHealth,
} from '@/lib/api';
import type {
  AgentTask,
  ChannelBinding,
  AgentTemplate,
  ManagedAgent,
  LearningLogEntry,
  AgentTrace,
  AgentTraceDetail,
  ToolInfo,
  AgentAccess,
  AgentConfigPatch,
  CreateAgentInput,
  UngrantedAgent,
} from '@/lib/api';
import { useActiveModels } from '@/hooks/useActiveModels';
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
  ChevronLeft,
  ListTodo,
  Brain,
  Zap,
  MoreHorizontal,
  AlertTriangle,
  Hash,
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
  Plug,
  Square,
  BookOpen,
  Archive,
} from 'lucide-react';
import { connectorIcon } from '@/lib/connector-icons';
import { SOURCE_CATALOG } from '@/types/connectors';
import type { ConnectRequest, ConnectorTool, SetupStep } from '@/types/connectors';
import { listConnectors, connectSource, getConnectorTools, startServerOAuth } from '@/lib/connectors-api';
import { Switch } from '@/components/settings/controls';
import type { ToolApproval, ToolCallInfo } from '@/types';
import { untrustedMarkdownComponents } from '@/components/Chat/MessageBubble';
import { ToolCallCard } from '@/components/Chat/ToolCallCard';
import { ApprovalCard } from '@/components/Chat/ApprovalCard';
import type { ApprovalDecision } from '@/lib/approvals';
import { findRunningToolCall, parseToolCallEnd, parseToolCallStart, type ToolCallEnd, type ToolCallStart } from '@/lib/tool-call';
import { getAgentSchedule, normalizeAgentSchedule } from '@/lib/agent-schedule';
import { AgentMcpServersTab } from '@/components/agents/AgentMcpServersTab';
import { AgentSkillsTab } from '@/components/agents/AgentSkillsTab';
import { ConnectorGrantControls, connectorGrantState } from '@/components/agents/ConnectorGrantControls';
import { GrantReviewBar } from '@/components/agents/GrantControls';
import { usePlanReview, type PlannedChange } from '@/components/agents/PlanReview';
import { OperatorChangesNotice, OperatorRefusalText } from '@/components/operator/OperatorNotice';
import { operatorRefusal, useOperatorAccess, type OperatorAccess } from '@/lib/operator-access';
import {
  configPatch,
  emptyGrantDraft,
  grantDraftRequest,
  grantDraftSize,
  withGrantChange,
  withoutGrantChange,
  type GrantDraft,
} from '@/lib/agent-plan';
import { useLocation, useNavigate } from 'react-router';
import { errorText } from '@/lib/error-text';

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
  const t = useTranslation();
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${statusTone(status).badge}`}>
      {t(statusLabel(status))}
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

/** The agent's lifetime token budget (`config.max_total_tokens`), or 0 when it has none. */
export function tokenBudget(agent: Pick<ManagedAgent, 'config'>): number {
  const value = agent.config?.max_total_tokens;
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : 0;
}

/**
 * The token budget typed in the launch form, as whole tokens. Empty or 0 means no budget
 * (`0`); anything that is not a whole number of tokens is `null`.
 */
export function parseTokenBudget(text: string): number | null {
  const trimmed = text.trim();
  if (!trimmed) return 0;
  if (!/^\d+$/.test(trimmed)) return null;
  const value = Number(trimmed);
  return Number.isSafeInteger(value) ? value : null;
}

/** A duration such as "1.5s" or "1,5 sn.", to one decimal place. */
export function formatSeconds(seconds: number, locale: Locale): string {
  return new Intl.NumberFormat(localeTag(locale), {
    style: 'unit',
    unit: 'second',
    unitDisplay: 'narrow',
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }).format(seconds);
}

/** How many items a connector has synced, in the connector's own unit. */
export function formatSyncedCount(count: number, unit: string | undefined, t: Translate): string {
  switch (unit) {
    case 'documents': return t.plural(count, '{1} document', '{1} documents');
    case 'emails': return t.plural(count, '{1} email', '{1} emails');
    case 'messages': return t.plural(count, '{1} message', '{1} messages');
    case 'pages': return t.plural(count, '{1} page', '{1} pages');
    case 'meeting notes': return t.plural(count, '{1} meeting note', '{1} meeting notes');
    case 'notes': return t.plural(count, '{1} note', '{1} notes');
    case 'files': return t.plural(count, '{1} file', '{1} files');
    case 'events': return t.plural(count, '{1} event', '{1} events');
    case 'contacts': return t.plural(count, '{1} contact', '{1} contacts');
    case 'tasks': return t.plural(count, '{1} task', '{1} tasks');
    case 'reminders': return t.plural(count, '{1} reminder', '{1} reminders');
    case 'tracks': return t.plural(count, '{1} track', '{1} tracks');
    case 'records': return t.plural(count, '{1} record', '{1} records');
    default: return t.plural(count, '{1} item', '{1} items');
  }
}

function formatRelativeTime(ts: number | null | undefined, locale: Locale, t: Translate): string {
  return ts ? relativeTime(ts * 1000, locale) : t('Never');
}

function formatScheduleHour(hour: number, locale: Locale): string {
  return new Date(Date.UTC(2020, 0, 1, hour)).toLocaleTimeString(localeTag(locale), {
    hour: 'numeric', minute: '2-digit', timeZone: 'UTC',
  });
}

function formatWeekday(day: number, locale: Locale, width: 'short' | 'long'): string {
  // January 4, 2021 was a Monday. Sunday has cron value 0 or 7.
  const date = new Date(Date.UTC(2021, 0, 4 + (day || 7) - 1));
  return date.toLocaleDateString(localeTag(locale), { weekday: width, timeZone: 'UTC' });
}

function formatAgentSchedule(agent: ManagedAgent, locale: Locale, t: Translate): string {
  const { type, value } = getAgentSchedule(agent);
  if (!type || type === 'manual') return t('Manual');
  if (type === 'cron' && value) {
    const [minute, hour, day, month, weekday, ...rest] = value.trim().split(/\s+/);
    const singleHour = /^(?:[01]?\d|2[0-3])$/.test(hour ?? '');
    if (minute === '0' && singleHour && day === '*' && month === '*' && rest.length === 0) {
      const hourLabel = formatScheduleHour(Number(hour), locale);
      if (weekday === '*') return t('Daily at {1}', { 1: hourLabel });
      if (/^[0-7](?:,[0-7])*$/.test(weekday ?? '')) {
        const weekdays = weekday.split(',').map((item) => formatWeekday(Number(item), locale, 'short'));
        const days = weekdays.join(locale === 'ar' ? '، ' : ', ');
        return t('Weekly on {1} at {2}', { 1: days, 2: hourLabel });
      }
    }
    return t('Cron: {1}', { 1: value });
  }
  if (type === 'interval' && value) {
    const total = Number.parseInt(value, 10);
    if (total > 0) {
      const hours = Math.floor(total / 3600);
      const minutes = Math.floor((total % 3600) / 60);
      const seconds = total % 60;
      const parts: string[] = [];
      if (hours > 0) parts.push(t('{1} h', { 1: hours }));
      if (minutes > 0) parts.push(t('{1} min', { 1: minutes }));
      if (seconds > 0) parts.push(t('{1} s', { 1: seconds }));
      return t('Every {1}', { 1: parts.join(' ') });
    }
    return t('Every {1}', { 1: value });
  }
  return type === 'cron' ? t('Cron') : type;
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

export interface WizardState {
  step: 1 | 2;
  templateId: string;
  templateData: AgentTemplate | null;
  name: string;
  instruction: string;
  model: string;
  scheduleType: string;
  scheduleValue: string;
  selectedTools: string[];
  tokenBudget: string;
  routerPolicy: string;
  memoryExtraction: string;
  observationCompression: string;
  retrievalStrategy: string;
  taskDecomposition: string;
  maxTurns: number;
  temperature: number;
}


/** English sources for t(): a starting instruction for each built-in template. */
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

/** Why creating and changing agents needs the operator, and how to do it. Nothing while signed in. */
export function AgentsOperatorNotice({ operator }: { operator: OperatorAccess }) {
  const t = useTranslation();
  return (
    <div className="mb-4 empty:hidden">
      <OperatorChangesNotice
        operator={operator}
        signInTitle={t('Sign in as the operator to change agents')}
        signInText={t('Creating agents, changing their settings and what they can reach, and archiving them needs the operator session. You can still view, run and chat with agents.')}
        unavailableTitle={t('Agents can’t be changed from here')}
        unavailableText={t('This server doesn’t offer operator sessions. You can view, run and chat with agents; create and change them with the alp agents commands on the server.')}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Actions that report their own failures
// ---------------------------------------------------------------------------

const CHECK_SERVER = 'Check that the ALP server is running, then try again.';

/**
 * Shows a failed action as an error toast. The title says what failed; the
 * description gives the server's reason, when it sent one, then what to do.
 * Pass the title and the fix already translated; the default fix is translated here.
 */
export function reportFailure(title: string, err: unknown, t: Translate, fix: string = t(CHECK_SERVER)): void {
  // A change the server refused for want of the operator: say how to make it.
  // The page's operator notice carries the link to sign in.
  const refusal = operatorRefusal(err);
  if (refusal) {
    toast.error(title, {
      description: refusal === 'unavailable'
        ? t('This server doesn’t offer operator sessions, so this can’t be changed from here.')
        : t('This needs the operator session. Sign in as the operator in Settings, then try again.'),
    });
    return;
  }
  const raw = err instanceof Error ? err.message.trim() : '';
  // The API helpers' bare status ("Failed: 500") tells the reader nothing.
  const informative = raw !== '' && !/^Failed: \d+$/.test(raw);
  const reason = errorText(raw, t);
  const sentence = /[.!?…]$/.test(reason) ? reason : `${reason}.`;
  toast.error(title, { description: informative ? `${sentence} ${fix}` : fix });
}

/**
 * A change to the agent's settings, reviewed before it applies: the preview
 * asks the server for its plan (`dry_run`) against the revision the person
 * saw, and Apply sends only the changed fields with the plan's revision.
 */
export function agentSettingsChange(
  agent: Pick<ManagedAgent, 'id' | 'revision'>,
  config: AgentConfigPatch,
  text: Pick<PlannedChange, 'title' | 'applyLabel' | 'description'>,
): PlannedChange {
  const edit = { config };
  return {
    ...text,
    revision: agent.revision,
    preview: (revision) => previewManagedAgentUpdate(agent.id, edit, revision),
    apply: (plan) => updateManagedAgent(agent.id, edit, plan.expected_revision),
  };
}

/**
 * The agent the create wizard describes, as the create request sends it.
 * Null when the name is empty or the token budget isn't a whole number.
 */
export function wizardCreateInput(wizard: WizardState): CreateAgentInput | null {
  const name = wizard.name.trim();
  const maxTotalTokens = parseTokenBudget(wizard.tokenBudget);
  if (!name || maxTotalTokens === null) return null;
  const { type: scheduleType, value: scheduleValue } = normalizeAgentSchedule(wizard.scheduleType, wizard.scheduleValue);
  const config: Record<string, unknown> = {
    schedule_type: scheduleType,
    schedule_value: scheduleValue || undefined,
    tools: wizard.selectedTools,
    learning_enabled: !!wizard.routerPolicy,
    memory_extraction: wizard.memoryExtraction,
    observation_compression: wizard.observationCompression,
    retrieval_strategy: wizard.retrievalStrategy,
    task_decomposition: wizard.taskDecomposition,
    max_turns: wizard.maxTurns,
    temperature: wizard.temperature,
  };
  if (maxTotalTokens > 0) config.max_total_tokens = maxTotalTokens;
  if (wizard.instruction.trim()) config.instruction = wizard.instruction.trim();
  if (wizard.model) config.model = wizard.model;
  if (wizard.routerPolicy) config.router_policy = wizard.routerPolicy;
  return { name, template_id: wizard.templateId || undefined, config };
}

/**
 * Creating an agent, reviewed first: the plan lists its settings, the
 * server's warnings and how its skills could be bound. Nothing is created
 * until the person applies it; the server checks the request again then.
 */
export function createAgentChange(input: CreateAgentInput, t: Translate): PlannedChange {
  return {
    title: t('Create “{1}”?', { 1: input.name }),
    description: t('ALP checked the new agent. Nothing is created until you create it.'),
    applyLabel: t('Create Agent'),
    revision: null,
    preview: () => previewCreateManagedAgent(input),
    apply: () => createManagedAgent(input),
  };
}

/** Archiving the agent, reviewed first: the plan lists what stops. */
export function archiveAgentChange(agent: Pick<ManagedAgent, 'id' | 'name' | 'revision'>, t: Translate): PlannedChange {
  return {
    title: t('Archive “{1}”?', { 1: agent.name }),
    description: t('The agent stops running, and its skills, MCP servers and connectors stop giving it access. Its history stays on this computer.'),
    applyLabel: t('Archive Agent'),
    destructive: true,
    revision: agent.revision,
    preview: (revision) => previewArchiveManagedAgent(agent.id, revision),
    apply: (plan) => archiveManagedAgent(agent.id, plan.expected_revision),
  };
}

/**
 * Connects a connector. Resolves to false, after a toast, when it failed.
 *
 * For an OAuth connector, the pasted client ID and secret only register the
 * app: the server answers `oauth_required`, and the token comes from the
 * provider's consent page. This opens that page, calls `onSignIn` while it
 * waits, and resolves once the connector reports connected, as the
 * Connectors page does.
 */
export async function connectAgentConnector(
  id: string,
  name: string,
  req: ConnectRequest,
  t: Translate,
  onSignIn?: () => void,
): Promise<boolean> {
  try {
    const resp = await connectSource(id, req);
    if (resp.status === 'oauth_required') {
      onSignIn?.();
      try {
        await startServerOAuth(id, resp.oauth_start);
      } catch (err) {
        throw err instanceof Error && err.message ? new Error(errorText(err, t)) : err;
      }
    }
    return true;
  } catch (err) {
    reportFailure(
      t('Couldn’t connect {1}', { 1: name }),
      err,
      t,
      t('Check the details you entered and that the ALP server is running, then choose Connect again.'),
    );
    return false;
  }
}

/** Whether the agent gets the tools of connected connectors: on unless its
 *  config sets `connector_tools` to false. */
export function connectorToolsEnabled(agent: Pick<ManagedAgent, 'config'>): boolean {
  return agent.config?.connector_tools !== false;
}

/** Connects a messaging channel such as Slack. Resolves to false, after a toast, when it failed. */
export async function connectMessagingChannel(
  agentId: string,
  channel: { type: string; name: string },
  config: Record<string, string>,
  t: Translate,
): Promise<boolean> {
  try {
    await bindAgentChannel(agentId, channel.type, config);
    return true;
  } catch (err) {
    reportFailure(
      t('Couldn’t connect {1}', { 1: channel.name }),
      err,
      t,
      t('Check the tokens you entered and that the ALP server is running, then choose Connect {1} again.', {
        1: channel.name,
      }),
    );
    return false;
  }
}

/** Removes a messaging channel. Resolves to false, after a toast, when it failed. */
export async function removeMessagingChannel(
  agentId: string,
  bindingId: string,
  name: string,
  t: Translate,
): Promise<boolean> {
  try {
    await unbindAgentChannel(agentId, bindingId);
    return true;
  } catch (err) {
    reportFailure(
      t('Couldn’t remove {1}', { 1: name }),
      err,
      t,
      t('{1} is still connected. Check that the ALP server is running, then try again.', { 1: name }),
    );
    return false;
  }
}

/** Starts a learning pass. Resolves to false, after a toast, when it failed. */
export async function runAgentLearning(agentId: string, t: Translate): Promise<boolean> {
  try {
    await triggerLearning(agentId);
    return true;
  } catch (err) {
    reportFailure(
      t('Couldn’t run learning'),
      err,
      t,
      t('Check that the ALP server is running, then choose Run Learning again.'),
    );
    return false;
  }
}

/**
 * Re-creates the SendBlue bridge from the saved connection. The server never
 * sends the secret key, and without one it connects the binding with this key
 * ID and number again. Resolves to false, after a toast, when it failed.
 */
export async function reconnectSendBlue(agentId: string, binding: ChannelBinding, t: Translate): Promise<boolean> {
  try {
    await bindAgentChannel(agentId, 'sendblue', binding.config || {});
    return true;
  } catch (err) {
    reportFailure(t('Couldn’t reconnect iMessage / SMS'), err, t);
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

/** English sources for the category headings; CSS sets them in capitals. */
const TOOL_CATEGORY_LABELS: Record<string, string> = {
  filesystem: 'Files',
  system: 'Shell & execution',
  code: 'Code & REPL',
  vcs: 'Git',
  storage: 'Storage',
  memory: 'Memory',
  knowledge: 'Knowledge',
  knowledge_graph: 'Knowledge graph',
  search: 'Web search',
  network: 'Network',
  browser: 'Browser',
  database: 'Database',
  data: 'Data',
  math: 'Math',
  reasoning: 'Reasoning',
  inference: 'Inference',
  media: 'Media',
  audio: 'Audio',
  skill: 'Skills',
  channel: 'Channel tools',
  communication: 'Communication',
  other: 'Other',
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
  const t = useTranslation();
  const [hovered, setHovered] = useState<ToolInfo | null>(null);
  const locale = useLocale();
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
      buckets[cat].sort((a, b) => a.name.localeCompare(b.name, locale));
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
    tool.credential_keys.length > 0
      ? t('Needs {1}', { 1: new Intl.ListFormat(localeTag(locale), { type: 'conjunction' }).format(tool.credential_keys) })
      : t('Needs credentials');

  const hint = hovered
    ? hovered.configured
      ? hovered.description || hovered.name
      : credentialHint(hovered)
    : t('Hover over or focus a tool to see what it does.');

  return (
    <div>
      <div className="mb-1 flex items-baseline justify-between">
        <span id={labelId} className="block text-callout font-medium text-fg-2">{t('Tools')}</span>
        <div className="flex items-center gap-2 font-mono text-footnote text-fg-3">
          <span>
            <LocalizedText
              message="{selected} of {total} selected"
              slots={{
                selected: <span className="font-medium text-fg">{selected.length.toLocaleString(localeTag(locale))}</span>,
                total: tollableTools.length.toLocaleString(localeTag(locale)),
              }}
            />
          </span>
          <span aria-hidden="true">·</span>
          <button
            type="button"
            onClick={() => onChange(allSelected ? [] : configurable)}
            disabled={tools.length === 0}
            className="rounded font-mono text-footnote text-fg-2 underline underline-offset-2 transition-colors hover:text-fg disabled:cursor-default disabled:no-underline disabled:opacity-60"
          >
            {allSelected ? t('Deselect All') : t('Select All')}
          </button>
        </div>
      </div>
      <p id={descriptionId} className="mb-2 text-footnote text-fg-3">
        {t('What the agent is allowed to call. An empty selection makes a chat-only agent.')}
      </p>
      {loadState === 'error' ? (
        <div className="flex items-center gap-3 rounded-lg border border-danger/40 bg-danger/10 px-3 py-2">
          <p role="alert" className="min-w-0 flex-1 text-xs text-danger">
            {t('Couldn’t load the available tools. Check that the ALP server is running, then choose Try Again.')}
          </p>
          {onRetry && (
            <Button variant="outline" size="xs" onClick={onRetry}>{t('Try Again')}</Button>
          )}
        </div>
      ) : tools.length === 0 ? (
        <div
          role="status"
          className="rounded-lg border border-line bg-fill-1 px-3 py-2 text-xs text-fg-3"
        >
          {loadState === 'loading'
            ? t('Loading available tools…')
            : t('No tools are available. The agent will be chat-only.')}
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
                  <span>{t(TOOL_CATEGORY_LABELS[category] || category)}</span>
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
                        className={`inline-flex items-center gap-[5px] rounded border py-[3px] pe-[7px] ps-[5px] font-mono text-footnote leading-[1.2] transition-[background-color,color,border-color,transform] duration-100 motion-reduce:transform-none ${tone}`}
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

const WEEKDAYS = [1, 2, 3, 4, 5, 6, 7] as const;

/**
 * The sentence around the hours field of an hourly schedule. The field sits
 * inside it, so the plural form follows the number typed there.
 */
export function hourIntervalMessage(hours: number, locale: Locale): string {
  return new Intl.PluralRules(localeTag(locale)).select(hours) === 'one' ? 'Every {input} hour' : 'Every {input} hours';
}

function LaunchWizard({
  templates,
  onClose,
  onLaunched,
}: {
  templates: AgentTemplate[];
  onClose: () => void;
  onLaunched: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const UNIVERSAL_DEFAULTS = {
    memoryExtraction: 'structured_json',
    observationCompression: 'summarize',
    retrievalStrategy: 'hybrid_with_self_eval',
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
    tokenBudget: '',
    routerPolicy: '',
    ...UNIVERSAL_DEFAULTS,
  });
  // The review stays on top of the wizard, so cancelling it keeps what was typed.
  const review = usePlanReview({
    onApplied: (plan) => {
      toast.success(t('Agent “{1}” created', { 1: plan.name }));
      onLaunched();
    },
  });
  const launching = review.state.step !== 'closed';
  const [recommendedModel, setRecommendedModel] = useState('');
  const [availableTools, setAvailableTools] = useState<ToolInfo[]>([]);
  const [toolsState, setToolsState] = useState<ToolsLoadState>('loading');
  const models = useActiveModels();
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
    tokenBudget: `${fid}-token-budget`,
    tokenBudgetHint: `${fid}-token-budget-hint`,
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
    fetchRecommendedModel().then((r) => setRecommendedModel(r.model)).catch(() => {});
    loadTools();
  }, [loadTools]);

  // The server's recommendation when it is turned on in Settings, else the
  // first active model, so the form never names a model the list doesn't offer.
  const preferredModel = models.some((m) => m.id === recommendedModel) ? recommendedModel : models[0]?.id ?? '';
  useEffect(() => {
    setWizard((w) => (w.model && models.some((m) => m.id === w.model) ? w : { ...w, model: preferredModel }));
  }, [models, preferredModel]);

  function selectTemplate(tpl: AgentTemplate | null) {
    if (tpl) {
      setWizard((w) => ({
        ...w,
        step: 2,
        templateId: tpl.id,
        templateData: tpl,
        name: '',
        instruction: (tpl as any).instruction || (TEMPLATE_INSTRUCTIONS[tpl.id] ? t(TEMPLATE_INSTRUCTIONS[tpl.id]) : ''),
        model: preferredModel || w.model,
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
        model: preferredModel || w.model,
        scheduleType: 'manual',
        scheduleValue: '',
        selectedTools: [],
        ...UNIVERSAL_DEFAULTS,
      }));
    }
  }

  function handleLaunch() {
    if (!wizard.name.trim()) { toast.error(t('Enter a name for the agent.')); return; }
    const input = wizardCreateInput(wizard);
    if (!input) { toast.error(t('Enter the token budget as a whole number of tokens.')); return; }
    review.start(createAgentChange(input, t));
  }

  const formatScheduleLabel = (type: string, value: string) => {
    if (type === 'manual') return t('Manual (run on demand)');
    if (type === 'cron') return t('Cron: {1}', { 1: value });
    if (type === 'interval') {
      const secs = parseInt(value, 10);
      if (secs >= 3600) return t('Every {1}h', { 1: secs / 3600 });
      if (secs >= 60) return t('Every {1}m', { 1: secs / 60 });
      return t('Every {1}s', { 1: secs });
    }
    return type;
  };

  const hourOptions = Array.from({ length: 24 }, (_, i) => (
    <option key={i} value={String(i)}>{formatScheduleHour(i, locale)}</option>
  ));
  const scheduleHour = (() => {
    const m = wizard.scheduleValue.match(/^0\s+(\d+)\s/);
    return m ? m[1] : '9';
  })();
  const templateCard =
    'flex flex-col items-start rounded-lg border border-line bg-fill-1 p-4 text-start transition-colors hover:border-line-strong hover:bg-fill-2';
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
            <div className="pe-8">
              <DialogTitle>{t('New Agent')}</DialogTitle>
              <DialogDescription className="mt-1">
                {t('Start from a template, or build a custom agent from scratch.')}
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
                      <span className="text-sm font-semibold text-fg">{t(tpl.name)}</span>
                    </span>
                    <span className="mt-1 block text-xs text-fg-2">{t(tpl.description)}</span>
                    {tplTools && (
                      <span className="mt-2 flex flex-wrap gap-1">
                        {tplTools.slice(0, 4).map((t) => (
                          <span key={t} className="rounded bg-agent-soft px-1.5 py-0.5 text-xs text-agent">
                            {t}
                          </span>
                        ))}
                        {tplTools.length > 4 && (
                          <span className="rounded px-1.5 py-0.5 text-xs text-fg-3">
                            <span aria-hidden="true">+{(tplTools.length - 4).toLocaleString(localeTag(locale))}</span>
                            <span className="sr-only">{t('{1} more tools', { 1: tplTools.length - 4 })}</span>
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
                  <span className="text-sm font-semibold text-fg">{t('Custom Agent')}</span>
                </span>
                <span className="mt-1 block text-xs text-fg-2">
                  {t('Start from scratch. Pick your own tools, schedule, and behavior.')}
                </span>
              </button>
            </div>
          </>
        ) : (
          // ── Step 2: Configuration ──
          <>
            <div className="flex items-center gap-2 pe-8">
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label={t('Back to Templates')}
                onClick={() => setWizard((w) => ({ ...w, step: 1 }))}
              >
                <ChevronLeft aria-hidden="true" className="rtl:-scale-x-100" />
              </Button>
              <DialogTitle>
                {wizard.templateData ? t('New {1}', { 1: t(wizard.templateData.name) }) : t('New Custom Agent')}
              </DialogTitle>
            </div>

            <div className="space-y-4">
              {/* Name */}
              <div>
                <label htmlFor={ids.name} className={FIELD_LABEL}>{t('Agent Name')}</label>
                <Input
                  id={ids.name}
                  autoFocus
                  required
                  value={wizard.name}
                  onChange={(e) => setWizard((w) => ({ ...w, name: e.target.value }))}
                  placeholder={t('e.g. AI Research Tracker')}
                  className="h-9"
                />
              </div>

              {/* Instruction */}
              <div>
                <label htmlFor={ids.instruction} className={FIELD_LABEL}>{t('What should this agent do?')}</label>
                <textarea dir="auto"
                  id={ids.instruction}
                  aria-describedby={showInstructionHint ? ids.instructionHint : undefined}
                  value={wizard.instruction}
                  onChange={(e) => setWizard((w) => ({ ...w, instruction: e.target.value }))}
                  placeholder={t('e.g. Monitor the latest research papers on reasoning and chain-of-thought in LLMs')}
                  rows={3}
                  className={`${FIELD} resize-none`}
                />
                {showInstructionHint && (
                  <p id={ids.instructionHint} className="mt-1 text-footnote text-caution">
                    {t('Replace the [bracketed text] with your own values.')}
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
                  <label htmlFor={ids.model} className={FIELD_LABEL}>{t('Intelligence')}</label>
                  <select
                    id={ids.model}
                    value={wizard.model}
                    onChange={(e) => setWizard((w) => ({ ...w, model: e.target.value }))}
                    className={FIELD}
                  >
                    {models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.id === recommendedModel ? t('{1} (recommended)', { 1: m.id }) : m.id}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor={ids.schedule} className={FIELD_LABEL}>{t('Schedule')}</label>
                  <select
                    id={ids.schedule}
                    value={wizard.scheduleType}
                    onChange={(e) => setWizard((w) => ({ ...w, scheduleType: e.target.value, scheduleValue: e.target.value === 'manual' ? '' : w.scheduleValue }))}
                    className={FIELD}
                  >
                    <option value="manual">{t('Manual (run on demand)')}</option>
                    <option value="daily">{t('Daily')}</option>
                    <option value="weekly">{t('Weekly')}</option>
                    <option value="hourly">{t('Every N hours')}</option>
                    <option value="cron">{t('Custom (cron expression)')}</option>
                  </select>
                  {wizard.scheduleType === 'daily' && (
                    <select
                      aria-label={t('Time of day')}
                      value={scheduleHour}
                      onChange={(e) => setWizard((w) => ({ ...w, scheduleValue: `0 ${e.target.value} * * *` }))}
                      className={`${FIELD_SM} mt-1.5`}
                    >
                      {hourOptions}
                    </select>
                  )}
                  {wizard.scheduleType === 'weekly' && (
                    <div className="mt-1.5 space-y-1.5">
                      <div role="group" aria-label={t('Days')} className="flex gap-1">
                        {WEEKDAYS.map((day) => {
                          const dayNum = String(day);
                          const cronParts = wizard.scheduleValue.match(/\*\s+\*\s+(.+)$/);
                          const selectedDays = cronParts ? cronParts[1].split(',') : [];
                          const isSelected = selectedDays.includes(dayNum);
                          return (
                            <button
                              key={day}
                              type="button"
                              aria-pressed={isSelected}
                              aria-label={formatWeekday(day, locale, 'long')}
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
                              {formatWeekday(day, locale, 'short')}
                            </button>
                          );
                        })}
                      </div>
                      <select
                        aria-label={t('Time of day')}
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
                  {wizard.scheduleType === 'hourly' && (() => {
                    const secs = parseInt(wizard.scheduleValue || '0', 10);
                    const hours = secs > 0 ? Math.round(secs / 3600) : 1;
                    return (
                      <div className="mt-1.5 flex items-center gap-2 text-xs text-fg-2">
                        <LocalizedText
                          message={hourIntervalMessage(hours, locale)}
                          slots={{
                            input: (
                              <input
                                type="number" min="1" max="24"
                                aria-label={t('Hours between runs')}
                                value={hours}
                                onChange={(e) => {
                                  const hrs = Math.min(24, Math.max(1, parseInt(e.target.value, 10) || 1));
                                  setWizard((w) => ({ ...w, scheduleValue: String(hrs * 3600) }));
                                }}
                                className="w-14 rounded-md border border-line-strong bg-field px-2 py-1 text-center text-xs text-fg"
                              />
                            ),
                          }}
                        />
                      </div>
                    );
                  })()}
                  {wizard.scheduleType === 'cron' && (
                    <input
                      aria-label={t('Cron expression')}
                      value={wizard.scheduleValue}
                      onChange={(e) => setWizard((w) => ({ ...w, scheduleValue: e.target.value }))}
                      dir="ltr"
                      placeholder="0 9 * * *"
                      className={`${FIELD_SM} mt-1.5 font-mono`}
                    />
                  )}
                </div>
              </div>

              {/* Selected tools */}
              {wizard.selectedTools.length > 0 && (
                <div>
                  <p className={FIELD_LABEL}>{t('Selected Tools')}</p>
                  <ul className="flex flex-wrap gap-1.5">
                    {wizard.selectedTools.map((t) => (
                      <li key={t} className="rounded bg-agent-soft px-2 py-1 text-xs text-agent">{t}</li>
                    ))}
                  </ul>
                </div>
              )}

              {/* Advanced Settings */}
              <details className="rounded-lg border border-line">
                <summary className="cursor-pointer rounded-lg px-3 py-2 text-sm font-medium text-fg-2 hover:text-fg">{t('Advanced Settings')}{' '}<span className="text-xs font-normal text-fg-3">{t('(optional)')}</span>
                </summary>
                <div className="border-t border-line px-3 pt-3 pb-3">
                  <div className="grid grid-cols-2 gap-3 text-sm">
                    <div>
                      <label htmlFor={ids.memory} className={FIELD_LABEL_SM}>{t('Memory Extraction')}</label>
                      <select id={ids.memory} aria-describedby={ids.memoryHint} value={wizard.memoryExtraction} onChange={(e) => setWizard((w) => ({ ...w, memoryExtraction: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="structured_json">{t('Structured JSON')}</option>
                        <option value="causality_graph">{t('Causality Graph')}</option>
                        <option value="scratchpad">{t('Scratchpad')}</option>
                        <option value="none">{t('None')}</option>
                      </select>
                      <FieldHint id={ids.memoryHint}>{t('How the agent remembers context between runs.')}</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.compression} className={FIELD_LABEL_SM}>{t('Observation Compression')}</label>
                      <select id={ids.compression} aria-describedby={ids.compressionHint} value={wizard.observationCompression} onChange={(e) => setWizard((w) => ({ ...w, observationCompression: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="summarize">{t('Summarize')}</option>
                        <option value="truncate">{t('Truncate')}</option>
                        <option value="none">{t('None')}</option>
                      </select>
                      <FieldHint id={ids.compressionHint}>{t('How the agent shortens long tool output.')}</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.retrieval} className={FIELD_LABEL_SM}>{t('Retrieval Strategy')}</label>
                      <select id={ids.retrieval} aria-describedby={ids.retrievalHint} value={wizard.retrievalStrategy} onChange={(e) => setWizard((w) => ({ ...w, retrievalStrategy: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="hybrid_with_self_eval">{t('Hybrid (BM25 + Semantic)')}</option>
                        <option value="keyword">{t('Keyword search')}</option>
                        <option value="semantic">{t('Semantic search')}</option>
                        <option value="none">{t('None')}</option>
                      </select>
                      <FieldHint id={ids.retrievalHint}>{t('How the agent searches your knowledge base.')}</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.decomposition} className={FIELD_LABEL_SM}>{t('Task Decomposition')}</label>
                      <select id={ids.decomposition} aria-describedby={ids.decompositionHint} value={wizard.taskDecomposition} onChange={(e) => setWizard((w) => ({ ...w, taskDecomposition: e.target.value }))}
                        className={FIELD_SM}>
                        <option value="hierarchical">{t('Hierarchical')}</option>
                        <option value="phased">{t('Phased')}</option>
                        <option value="monolithic">{t('Monolithic')}</option>
                      </select>
                      <FieldHint id={ids.decompositionHint}>{t('How the agent breaks complex tasks into steps.')}</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.maxTurns} className={FIELD_LABEL_SM}>{t('Max Turns')}</label>
                      <input id={ids.maxTurns} type="number" value={wizard.maxTurns} onChange={(e) => setWizard((w) => ({ ...w, maxTurns: parseInt(e.target.value, 10) || 25 }))}
                        className={FIELD_SM} />
                    </div>
                    <div>
                      <label htmlFor={ids.temperature} className={FIELD_LABEL_SM}>{t('Temperature')}</label>
                      <input id={ids.temperature} type="number" step="0.1" min="0" max="2" value={wizard.temperature}
                        onChange={(e) => setWizard((w) => ({ ...w, temperature: parseFloat(e.target.value) || 0.3 }))}
                        className={FIELD_SM} />
                    </div>
                    <div>
                      <label htmlFor={ids.tokenBudget} className={FIELD_LABEL_SM}>{t('Token budget')}</label>
                      <input id={ids.tokenBudget} type="number" inputMode="numeric" step="1000" min="0" value={wizard.tokenBudget}
                        onChange={(e) => setWizard((w) => ({ ...w, tokenBudget: e.target.value }))}
                        placeholder={t('Unlimited')}
                        aria-describedby={ids.tokenBudgetHint}
                        aria-invalid={parseTokenBudget(wizard.tokenBudget) === null || undefined}
                        className={FIELD_SM} />
                      <FieldHint id={ids.tokenBudgetHint}>{t('The agent stops once it has used this many tokens in total.')}</FieldHint>
                    </div>
                    <div>
                      <label htmlFor={ids.scheduleType} className={FIELD_LABEL_SM}>{t('Schedule Type')}</label>
                      <select id={ids.scheduleType} value={wizard.scheduleType} onChange={(e) => setWizard((w) => ({ ...w, scheduleType: e.target.value, scheduleValue: e.target.value === 'manual' ? '' : w.scheduleValue }))}
                        className={FIELD_SM}>
                        <option value="manual">{t('Manual')}</option>
                        <option value="daily">{t('Daily')}</option>
                        <option value="weekly">{t('Weekly')}</option>
                        <option value="hourly">{t('Every N hours')}</option>
                        <option value="cron">{t('Custom (cron)')}</option>
                      </select>
                    </div>
                  </div>
                </div>
              </details>

              {/* Launch */}
              <div className="flex gap-3 pt-2">
                <Button variant="outline" size="lg" className="px-4" onClick={onClose}>{t('Cancel')}</Button>
                <Button
                  size="lg"
                  className="flex-1 font-semibold"
                  onClick={handleLaunch}
                  disabled={launching || !wizard.name.trim()}
                >
                  {t('Review Agent…')}
                </Button>
              </div>
            </div>
          </>
        )}
      </DialogContent>
      {review.dialog}
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Overflow menu
// ---------------------------------------------------------------------------

function OverflowMenu({
  agentId,
  agentName,
  onArchive,
}: {
  agentId: string;
  agentName: string;
  onArchive: (id: string) => void;
}) {
  const t = useTranslation();
  return (
    <Menu.Root>
      <Menu.Trigger
        render={
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={t('More actions for {1}', { 1: agentName })}
            title={t('More Actions')}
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
              onClick={() => onArchive(agentId)}
              className="flex cursor-default items-center gap-2 rounded-md px-2.5 py-1.5 text-xs text-danger outline-none select-none data-highlighted:bg-danger/10"
            >
              <Archive size={12} aria-hidden="true" />
              {t('Archive Agent…')}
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
  onArchive,
  onChat,
  onEdit,
}: {
  agent: ManagedAgent;
  onClick: () => void;
  onPause: (id: string) => void;
  onResume: (id: string) => void;
  onRun: (id: string) => void;
  onRecover: (id: string) => void;
  onArchive: (id: string) => void;
  onChat: (id: string) => void;
  onEdit: (id: string) => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const canPause = agent.status === 'running' || agent.status === 'idle';
  const canResume = agent.status === 'paused';
  const canRecover = agent.status === 'error' || agent.status === 'stalled' || agent.status === 'needs_attention';
  const budget = tokenBudget(agent);
  const used = agent.total_tokens ?? 0;
  const spent = budget > 0 ? used / budget : 0;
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
            className="min-w-0 truncate text-start text-sm font-medium text-fg outline-none after:absolute after:inset-0 after:rounded-lg after:content-[''] focus-visible:after:ring-2 focus-visible:after:ring-ring"
          >
            {agent.name}
          </button>
        </div>
        <span className="flex shrink-0 items-center gap-1.5 text-footnote text-fg-2">
          <StatusDot status={agent.status} />
          {t(statusLabel(agent.status))}
        </span>
      </div>

      {/* Row 2: Schedule + last run */}
      <div className="mb-2 flex items-center gap-3 text-xs text-fg-3">
        <span>{formatAgentSchedule(agent, locale, t)}</span>
        <span aria-hidden="true">·</span>
        <span>{t('Last run:')} {formatRelativeTime(agent.last_run_at, locale, t)}</span>
      </div>

      {/* Row 3: Stats */}
      <div className="mb-3 flex items-center gap-4 text-xs text-fg-2">
        <span className="flex items-center gap-1">
          <Activity size={11} aria-hidden="true" />
          {t.plural(agent.total_runs ?? 0, '{1} run', '{1} runs')}
        </span>
        <span className="flex items-center gap-1">
          <Hash size={11} aria-hidden="true" />
          {formatTokens(used, locale, t)}
        </span>
      </div>

      {/* Token budget usage bar */}
      {budget > 0 && (
        <div className="mb-3">
          <div className="mb-1 flex justify-between text-xs text-fg-3">
            <span>{t('Token budget')}</span>
            <span className="tabular-nums">
              {t('{1} of {2}', { 1: formatTokenCount(used, locale), 2: formatTokenCount(budget, locale) })}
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
          aria-label={t('Chat with {1}', { 1: agent.name })}
          title={t('Chat')}
        >
          <MessageSquare aria-hidden="true" className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          className={iconButton}
          onClick={() => onEdit(agent.id)}
          aria-label={t('Edit {1}', { 1: agent.name })}
          title={t('Edit')}
        >
          <Pencil aria-hidden="true" className="size-3.5" />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => onRun(agent.id)}
          className="bg-tint-soft text-tint hover:bg-tint-soft hover:text-tint-hover"
        >
          <Zap aria-hidden="true" className="size-3" />
          {t('Run Now')}
        </Button>
        {canPause && (
          <Button
            variant="ghost"
            size="icon-sm"
            className={iconButton}
            onClick={() => onPause(agent.id)}
            aria-label={t('Pause {1}', { 1: agent.name })}
            title={t('Pause')}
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
            aria-label={t('Resume {1}', { 1: agent.name })}
            title={t('Resume')}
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
            <AlertTriangle aria-hidden="true" className="size-3" />
            {t('Recover')}
          </Button>
        )}
        <div className="ms-auto">
          <OverflowMenu agentId={agent.id} agentName={agent.name} onArchive={onArchive} />
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Detail view — Configuration grid with editable model
// ---------------------------------------------------------------------------

function AgentInstructionSection({ agent, onAgentUpdated }: { agent: ManagedAgent; onAgentUpdated: () => Promise<void> | void }) {
  const t = useTranslation();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState('');
  const headingId = useId();
  const currentInstruction = (agent.config?.instruction as string) || '';
  // Cancelling or failing the review keeps the editor open, so the text isn't lost.
  const review = usePlanReview({
    onApplied: async () => {
      setEditing(false);
      toast.success(t('Saved the instruction.'));
      await onAgentUpdated();
    },
    onConflict: onAgentUpdated,
  });
  const saving = review.state.step !== 'closed';

  function save() {
    const config = configPatch(agent.config ?? {}, { instruction: draft });
    if (Object.keys(config).length === 0) {
      setEditing(false);
      return;
    }
    review.start(agentSettingsChange(agent, config, {
      title: t('Save the instruction?'),
      description: t('ALP checked the change. Nothing changes until you save it.'),
      applyLabel: t('Save Instruction'),
    }));
  }

  return (
    <section aria-labelledby={headingId} className="rounded-lg border border-line bg-fill-1 p-3">
      <div className="mb-2 flex items-center gap-2">
        <h2 id={headingId} className="text-sm font-semibold text-fg">{t('Instruction')}</h2>
        {!editing && (
          <Button
            variant="outline"
            size="xs"
            aria-label={t('Edit Instruction')}
            onClick={() => { setDraft(currentInstruction); setEditing(true); }}
          >
            {t('Edit')}
          </Button>
        )}
      </div>
      {editing ? (
        <div className="space-y-2">
          <textarea dir="auto"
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
              {t('Save Instruction…')}
            </Button>
            <Button variant="outline" size="sm" onClick={() => setEditing(false)}>{t('Cancel')}</Button>
          </div>
        </div>
      ) : (
        <p className={currentInstruction ? 'text-sm text-fg' : 'text-sm text-fg-3'}>
          {currentInstruction || t('No instruction yet. Choose Edit to tell the agent what to do.')}
        </p>
      )}
      {review.dialog}
    </section>
  );
}

function AgentConfigGrid({ agent, onAgentUpdated }: { agent: ManagedAgent; onAgentUpdated: () => Promise<void> | void }) {
  const t = useTranslation();
  const locale = useLocale();
  const [editingModel, setEditingModel] = useState(false);
  const review = usePlanReview({
    onApplied: async (plan) => {
      const model = (plan.diff.config as Record<string, { after?: unknown }> | undefined)?.model?.after;
      toast.success(typeof model === 'string' && model ? t('Model changed to {1}', { 1: model }) : t('The agent now uses the default model.'));
      await onAgentUpdated();
    },
    onConflict: onAgentUpdated,
  });
  const changingModel = review.state.step === 'applying';
  // Empty when the agent uses the server's default model.
  const currentModel = (agent.config?.model as string) || '';
  const available = useAppStore((s) => s.models);
  const activeModels = useActiveModels();
  const modelsLoading = useAppStore((s) => s.modelsLoading);

  /** Whether the server can run `modelId` now; Ollama tags may differ (`qwen3.5` vs `qwen3.5:latest`). */
  function isModelAvailable(modelId: string): boolean {
    return available.some(
      (m) => m.id === modelId || m.id.startsWith(modelId + ':') || modelId.startsWith(m.id.split(':')[0])
    );
  }

  const modelAvailable: 'available' | 'unavailable' | 'unknown' = modelsLoading && available.length === 0
    ? 'unknown'
    : !currentModel
      ? (activeModels.length > 0 ? 'available' : 'unknown')
      : isModelAvailable(currentModel) ? 'available' : 'unavailable';

  // The models turned on in Settings, and the agent's own model so the list shows it.
  const modelOptions = [
    ...(currentModel && !activeModels.some((m) => m.id === currentModel) ? [currentModel] : []),
    ...activeModels.map((m) => m.id),
  ];

  function changeModel(newModel: string) {
    setEditingModel(false);
    const config = configPatch(agent.config ?? {}, { model: newModel });
    if (Object.keys(config).length === 0) return;
    review.start(agentSettingsChange(agent, config, {
      title: t('Switch to {1}?', { 1: newModel }),
      description: t('ALP checked the change. The agent keeps its current model until you switch.'),
      applyLabel: t('Switch Model'),
    }));
  }

  const modelStatus = modelAvailable === 'available'
    ? { dot: 'bg-positive', label: t('Model installed') }
    : modelAvailable === 'unavailable'
      ? { dot: 'bg-danger', label: t('Model not available') }
      : { dot: 'bg-fg-3', label: t('Couldn’t check the model status') };

  const rows: [string, React.ReactNode][] = [
    ['Intelligence', editingModel ? (
      changingModel ? (
        <span role="status" className="text-sm text-fg-3">{t('Switching model…')}</span>
      ) : (
        <select
          autoFocus
          aria-label={t('Model')}
          defaultValue={currentModel}
          onChange={(e) => changeModel(e.target.value)}
          onBlur={() => setEditingModel(false)}
          className="rounded-md border border-line-strong bg-field px-1.5 py-0.5 text-sm text-fg"
        >
          {modelOptions.map((m) => (
            <option key={m} value={m}>
              {isModelAvailable(m) ? m : t('{1} (not installed)', { 1: m })}
            </option>
          ))}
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
        <span className="text-fg">{currentModel || t('Default')}</span>
        {modelAvailable === 'unavailable' && (
          <span className="text-xs text-danger">{t('Not available')}</span>
        )}
        <Button
          variant="outline"
          size="xs"
          aria-label={t('Change Model')}
          onClick={() => setEditingModel(true)}
          className={modelAvailable === 'unavailable' ? 'border-danger/50 text-danger' : undefined}
        >
          {t('Change')}
        </Button>
      </span>
    )],
    ['Agent Type', <span key="at">{agent.agent_type}</span>],
    ['Schedule', <span key="sc">{formatAgentSchedule(agent, locale, t)}</span>],
    ['Last Run', <span key="lr">{formatRelativeTime(agent.last_run_at, locale, t)}</span>],
    ['Token budget', <span key="bg">{tokenBudget(agent) ? formatTokens(tokenBudget(agent), locale, t) : t('Unlimited')}</span>],
    ['Learning', <span key="le">{agent.learning_enabled ? t('Enabled') : t('Disabled')}</span>],
  ];

  return (
    <>
      <dl className="grid grid-cols-2 gap-x-6 gap-y-1.5">
        {rows.map(([label, value]) => (
          <div key={label as string} className="flex items-center gap-2 text-sm">
            <dt className="min-w-[110px] font-medium text-fg-2">{t(String(label))}</dt>
            <dd className="text-fg">{value}</dd>
          </div>
        ))}
      </dl>
      {review.dialog}
    </>
  );
}

// ---------------------------------------------------------------------------
// Detail view — Interact tab
// ---------------------------------------------------------------------------

/** One entry in the live activity feed, from the run's stream or agent events. */
export type LiveItem =
  | { kind: 'note'; id: string; label: string }
  | { kind: 'tool'; id: string; tool: ToolCallInfo }
  | { kind: 'approval'; id: string; approval: ToolApproval };

/** `items` with a running call for `call`. */
export function liveItemsWithToolStart(items: readonly LiveItem[], call: ToolCallStart, id: string): LiveItem[] {
  return [
    ...items,
    { kind: 'tool', id, tool: { id, tool: call.tool, callId: call.callId, arguments: call.arguments, status: 'running' } },
  ];
}

/**
 * `items` with the call `end` finishes marked done: matched on `call_id` when
 * the stream has one, else the oldest running call of that tool (the
 * managed-agent stream runs tools one at a time and sends no `call_id`).
 */
export function liveItemsWithToolEnd(items: readonly LiveItem[], end: ToolCallEnd): LiveItem[] {
  const tools = items.flatMap((item, index) => (item.kind === 'tool' ? [{ index, ...item.tool }] : []));
  const match = findRunningToolCall(tools, end);
  if (match === -1) return [...items];
  const index = tools[match].index;
  const item = items[index] as Extract<LiveItem, { kind: 'tool' }>;
  const next = [...items];
  next[index] = {
    ...item,
    tool: {
      ...item.tool,
      status: end.success ? 'success' : 'error',
      result: end.result ?? item.tool.result,
      latency: end.latency ?? item.tool.latency,
    },
  };
  return next;
}

/** `items` with the approval request added, or updated when it is already there. */
export function liveItemsWithApproval(items: readonly LiveItem[], approval: ToolApproval): LiveItem[] {
  const index = items.findIndex((item) => item.kind === 'approval' && item.approval.id === approval.id);
  if (index === -1) return [...items, { kind: 'approval', id: `approval-${approval.id}`, approval }];
  const next = [...items];
  next[index] = { kind: 'approval', id: `approval-${approval.id}`, approval };
  return next;
}

/** `items` with the decided request in its final state. */
export function liveItemsWithDecision(items: readonly LiveItem[], decision: ApprovalDecision): LiveItem[] {
  return items.map((item) =>
    item.kind === 'approval' && item.approval.id === decision.approvalId
      ? { ...item, approval: { ...item.approval, status: decision.status } }
      : item,
  );
}

/** The run this tab streams: its activity, the answer so far, and whether it ended. */
interface StreamedRun {
  items: LiveItem[];
  answer: string;
  done: boolean;
}

/** What to say when a run can't start. */
export function runStartError(error: unknown, t: Translate): string {
  if (error instanceof ApiError && error.status === 409) {
    return t('The agent is already running. Wait for it to finish, then ask again.');
  }
  return t('Couldn’t start the run. Check that the ALP server is running, then ask again.');
}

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

/** The activity of a run: notes, tool calls and approval requests, in order. */
function LiveItems({ items, live }: { items: readonly LiveItem[]; live: boolean }) {
  return (
    <>
      {items.map((it) =>
        it.kind === 'tool' ? (
          <ToolCallCard key={it.id} toolCall={it.tool} />
        ) : it.kind === 'approval' ? (
          <ApprovalCard key={it.id} approval={it.approval} live={live} />
        ) : (
          <div key={it.id} className="flex items-center gap-2 text-sm text-fg-2">
            <span aria-hidden="true" className="inline-block size-2 rounded-full bg-tint" />
            {it.label}
          </div>
        ),
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Interact tab — trace viewer (top) + follow-up chat (bottom).
//
// The chat input sends the question to the agent and streams the run it
// starts: tool calls, approval cards for guarded calls (the operator decides
// in place; the run waits), and the answer. Stop closes the stream, which
// cancels the run and any request still waiting for approval. Runs started
// elsewhere (the scheduler, Run) show live over the events WebSocket and,
// when idle, the last run's trace steps plus the agent's resulting findings —
// so users can interrogate the agent about its work ("tell me more about X").
// ---------------------------------------------------------------------------
function InteractTab({ agentId, agentStatus, onRunStateChange }: { agentId: string; agentStatus: string; onRunStateChange?: () => void }) {
  const t = useTranslation();
  const locale = useLocale();
  const [agent, setAgent] = useState<ManagedAgent | null>(null);
  const [activity, setActivity] = useState('');
  const [running, setRunning] = useState(agentStatus === 'running');
  const [liveItems, setLiveItems] = useState<LiveItem[]>([]);
  const [lastTrace, setLastTrace] = useState<AgentTraceDetail | null>(null);
  const [input, setInput] = useState('');
  // The run started by a question here, streamed so a guarded tool call can
  // ask for approval in place. Runs started elsewhere arrive as agent events.
  const [stream, setStream] = useState<StreamedRun | null>(null);
  const streamRef = useRef<AbortController | null>(null);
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
          // A run started elsewhere (the scheduler, Run) replaces the last streamed one.
          if (!streamRef.current) setStream(null);
          setLiveItems([{ kind: 'note', id: `start-${ev.timestamp}`, label: t('Run started') }]);
          break;
        }
        case 'tool_call_start': {
          // The streamed run reports its own tool calls.
          if (streamRef.current) break;
          const call = parseToolCallStart({ ...data, tool: data.tool || 'tool' });
          if (!call) break;
          const id = `tc-${ev.timestamp}-${Math.random().toString(36).slice(2, 6)}`;
          setLiveItems((prev) => liveItemsWithToolStart(prev, call, id));
          break;
        }
        case 'tool_call_end': {
          if (streamRef.current) break;
          const end = parseToolCallEnd({ ...data, success: data.success !== false });
          if (!end) break;
          // Agent events give the latency in seconds.
          setLiveItems((prev) => liveItemsWithToolEnd(prev, {
            ...end,
            latency: end.latency != null ? end.latency * 1000 : undefined,
          }));
          break;
        }
        case 'agent_tick_end':
        case 'agent_tick_error': {
          if (ev.type === 'agent_tick_error') {
            setErrorMsg(String(data.error || t('The run failed. Open the Logs tab for details.')));
          }
          finishRun();
          break;
        }
      }
    },
    [finishRun, t],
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

  const streaming = !!stream && !stream.done;

  // Keep pinned to the newest live item.
  useEffect(() => {
    if (!running && !streaming) return;
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    bottomRef.current?.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth' });
  }, [liveItems, running, stream, streaming]);

  async function handleAsk() {
    const q = input.trim();
    if (!q || running || streaming) return;
    setInput('');
    setQuestion(q);
    setErrorMsg('');
    startRef.current = Date.now();
    setElapsedMs(0);
    const controller = new AbortController();
    streamRef.current = controller;
    setStream({ items: [{ kind: 'note', id: 'queued', label: t('Starting run…') }], answer: '', done: false });
    const update = (change: (run: StreamedRun) => StreamedRun) => {
      // A newer question owns the view; this run's late events are dropped.
      if (streamRef.current === controller) setStream((run) => (run ? change(run) : run));
    };
    // Render the answer at most every 80 ms, not per token.
    let answer = '';
    let lastFlush = 0;
    let toolCount = 0;
    try {
      // The run streams in this request: a guarded tool call shows its
      // approval card here and waits for the operator. Stop closes the
      // stream, which cancels the run and any request still waiting.
      await sendAgentMessage(agentId, q, 'immediate', {
        signal: controller.signal,
        onOpen: () => {
          setRunning(true);
          onRunStateChange?.(); // flip the parent status badge to "running" now
          update((run) => ({
            ...run,
            items: run.items.map((item) => (item.id === 'queued' ? { kind: 'note', id: 'started', label: t('Run started') } : item)),
          }));
        },
        onToolCallStart: (call) => update((run) => ({
          ...run,
          items: liveItemsWithToolStart(run.items, call, `tc-${++toolCount}`),
        })),
        onToolCallEnd: (end) => update((run) => ({ ...run, items: liveItemsWithToolEnd(run.items, end) })),
        onApprovalRequired: (approval) => update((run) => ({ ...run, items: liveItemsWithApproval(run.items, approval) })),
        onApprovalDecision: (decision) => update((run) => ({ ...run, items: liveItemsWithDecision(run.items, decision) })),
        onContentDelta: (_delta, full) => {
          answer = full;
          const now = Date.now();
          if (now - lastFlush >= 80) {
            lastFlush = now;
            update((run) => ({ ...run, answer }));
          }
        },
        onDone: (full) => update((run) => ({ ...run, answer: full, done: true })),
      });
      update((run) => ({ ...run, done: true }));
      finishRun();
    } catch (err) {
      if (controller.signal.aborted) {
        update((run) => ({
          ...run,
          answer,
          done: true,
          items: [...run.items, { kind: 'note', id: 'stopped', label: t('Run stopped.') }],
        }));
        finishRun();
      } else if (streamRef.current === controller) {
        setErrorMsg(runStartError(err, t));
        setStream(null);
      }
    } finally {
      if (streamRef.current === controller) streamRef.current = null;
    }
  }

  const stopRun = () => streamRef.current?.abort();

  const isBusy = running || streaming;
  const findings = agent?.summary_memory?.trim() || '';
  const traceSteps = lastTrace?.steps ?? [];

  return (
    <div className="flex min-h-[360px] flex-col">
      {/* ── Trace area header ──────────────────────────────── */}
      <div className="mb-2 flex items-center justify-between">
        <h2 id={traceHeadingId} className="flex items-center gap-2 text-sm font-medium text-fg">
          <Activity size={14} aria-hidden="true" className="text-fg-2" />
          {t('Activity Trace')}
        </h2>
        <div className="flex items-center gap-2 text-xs text-fg-3">
          {isBusy ? (
            <>
              <span aria-hidden="true" className="inline-block size-2 rounded-full bg-tint" />{t('Running')}{elapsedMs > 0 ? ` · ${formatSeconds(elapsedMs / 1000, locale)}` : ''}
            </>
          ) : (
            <>
              {agent?.last_run_at
                ? t('Last run {1}', { 1: new Date(agent.last_run_at * 1000).toLocaleString(localeTag(locale)) })
                : t('Idle')}
              {lastTrace && ` · ${traceOutcomeLabel(lastTrace.outcome, t)}`}
            </>
          )}
        </div>
      </div>
      {/* Announces run start and end; the ticking timer above stays silent. */}
      <p role="status" className="sr-only">
        {isBusy ? t('The agent is running.') : question ? t('The run finished.') : ''}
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
            <span className="text-fg-2">{t('Question:')}</span> {question}
          </div>
        )}

        <LiveMessage
          tone="error"
          className="rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-danger"
        >
          {errorMsg}
        </LiveMessage>

        {stream ? (
          /* STREAMED view — the run a question here started */
          <>
            <LiveItems items={stream.items} live={streaming} />
            {stream.answer && (
              <div className="rounded-lg border border-line bg-canvas px-3 py-2 text-sm text-fg">
                <div className="mb-1 text-xs text-fg-3">{t('Result')}</div>
                <div className="prose max-w-none">
                  <ReactMarkdown remarkPlugins={[remarkGfm]} components={untrustedMarkdownComponents}>{stream.answer}</ReactMarkdown>
                </div>
              </div>
            )}
            {streaming && (
              <div className="flex items-center gap-2 text-sm text-fg-2">
                <Loader2 size={13} aria-hidden="true" className="animate-spin text-tint" />
                {activity || t('Agent is working…')}
              </div>
            )}
          </>
        ) : isBusy ? (
          /* LIVE view — current tick */
          <>
            <LiveItems items={liveItems} live />
            <div className="flex items-center gap-2 text-sm text-fg-2">
              <Loader2 size={13} aria-hidden="true" className="animate-spin text-tint" />
              {activity || t('Agent is working…')}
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
                <div className="mb-1 text-xs text-fg-3">{t('Result')}</div>
                <div className="prose max-w-none">
                  <ReactMarkdown remarkPlugins={[remarkGfm]} components={untrustedMarkdownComponents}>{findings}</ReactMarkdown>
                </div>
              </div>
            ) : (
              traceSteps.length === 0 && (
                <div className="py-8 text-center text-sm text-fg-3">{t('No runs yet. Ask a question below to run the agent.')}</div>
              )
            )}
          </>
        )}
        <div ref={bottomRef} />
      </div>

      {/* ── Follow-up chat input ───────────────────────────── */}
      <div className="mt-3 border-t border-line pt-3">
        <label htmlFor={inputId} className="sr-only">{t('Question for the agent')}</label>
        <textarea dir="auto"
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
          placeholder={isBusy ? t('The agent is running…') : t('Ask a follow-up about this agent\'s work…')}
          disabled={isBusy}
          className={`${FIELD} min-h-16 resize-none`}
        />
        <div className="mt-2 flex items-center justify-between gap-3">
          <span id={inputHelpId} className="text-xs text-fg-3">
            {t('Sends your question as a one-off run. Results appear in the trace above.')}
          </span>
          {streaming ? (
            <Button variant="outline" onClick={stopRun} className="gap-1.5">
              <Square aria-hidden="true" className="size-3" fill="currentColor" />
              {t('Stop')}
            </Button>
          ) : (
            <Button onClick={handleAsk} disabled={isBusy || !input.trim()} className="gap-1.5">
              {isBusy ? (
                <Loader2 aria-hidden="true" className="size-3.5 animate-spin" />
              ) : (
                <Send aria-hidden="true" className="size-3.5" />
              )}
              {isBusy ? t('Running…') : t('Ask')}
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Connectors tab
// ---------------------------------------------------------------------------

/** A connector's icon in a rounded tile, as on the Connectors page. */
export function ConnectorIcon({ id }: { id: string }) {
  const Icon = connectorIcon(id);
  return (
    <span
      aria-hidden="true"
      className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-2 text-fg-2"
    >
      <Icon size={16} />
    </span>
  );
}

/** What an entry of the agent's activity log stands for. */
function learningEventLabel(eventType: string, t: Translate): string {
  switch (eventType) {
    case 'query_start':
      return t('Query');
    case 'query_complete':
      return t('Complete');
    case 'tool_call':
      return t('Tool Call');
    case 'tool_result':
      return t('Tool Result');
    case 'query_error':
      return t('Error');
    default:
      return eventType;
  }
}

function traceOutcomeLabel(outcome: string | null | undefined, t: Translate): string {
  if (outcome === 'success') return t('Succeeded');
  if (outcome === 'failure') return t('Failed');
  return outcome || t('Unknown');
}

/** What a connected connector gives this agent: what it synced, or that it
 *  is tools-only, and how many tools it adds (`undefined` while counting,
 *  `null` when the count couldn't be loaded). */
export function connectedConnectorSummary(
  connector: { chunks: number; syncs: boolean },
  unit: string | undefined,
  toolCount: number | null | undefined,
  t: Translate,
): { text: string; tone: 'positive' | 'caution' } {
  const parts = [
    connector.syncs
      ? connector.chunks > 0
        ? formatSyncedCount(connector.chunks, unit, t)
        : t('Connected — no data synced yet')
      : t('Agents can use its tools'),
  ];
  if (typeof toolCount === 'number') parts.push(t.plural(toolCount, '{1} tool', '{1} tools'));
  return {
    text: parts.join(' · '),
    tone: !connector.syncs || connector.chunks > 0 ? 'positive' : 'caution',
  };
}

interface AgentConnector {
  connector_id: string;
  display_name: string;
  connected: boolean;
  chunks: number;
  auth_type: string;
  syncs: boolean;
}

/** The connector-tools switch and the connectors every agent shares. */
export function ConnectorToolsSwitch({
  checked,
  saving,
  onChange,
}: {
  checked: boolean;
  saving: boolean;
  onChange: (on: boolean) => void;
}) {
  const t = useTranslation();
  const base = `agent-connector-tools-${useId().replace(/:/g, '')}`;
  return (
    <div className="flex items-start gap-3 rounded-lg border border-line bg-fill-1 p-3">
      <div className="min-w-0 flex-1">
        <label htmlFor={base} className="text-sm font-medium text-fg">{t('Let this agent use connectors')}</label>
        <p id={`${base}-hint`} className="mt-0.5 text-xs text-fg-2">
          {checked
            ? t('The agent uses the connectors granted to it below, and nothing else.')
            : t('The agent can’t use any connector, even the ones granted to it. The grants stay as they are.')}
        </p>
      </div>
      <Switch id={base} checked={checked} disabled={saving} describedBy={`${base}-hint`} onCheckedChange={onChange} />
    </div>
  );
}

function AgentConnectorsTab({ agent, onAgentUpdated }: { agent: ManagedAgent; onAgentUpdated: () => Promise<void> | void }) {
  const t = useTranslation();
  const [connectors, setConnectors] = useState<AgentConnector[]>([]);
  // Tools per connected connector: the list, or null when it couldn't be loaded.
  const [toolLists, setToolLists] = useState<Record<string, ConnectorTool[] | null>>({});
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  // The connector whose provider consent page is open, while ALP waits for it.
  const [signingInId, setSigningInId] = useState<string | null>(null);
  // The agent's grants, and the unsaved changes to them.
  const [access, setAccess] = useState<AgentAccess | null>(null);
  const [accessError, setAccessError] = useState('');
  const [draft, setDraft] = useState<GrantDraft>(emptyGrantDraft);
  const toolsOn = connectorToolsEnabled(agent);

  const loadAccess = useCallback(async () => {
    try {
      setAccess(await fetchAgentAccess(agent.id));
      setAccessError('');
    } catch (err) {
      setAccessError(errorText(err, t, ''));
    }
  }, [agent.id]);

  useEffect(() => {
    setAccess(null);
    setDraft(emptyGrantDraft());
    void loadAccess();
  }, [loadAccess]);

  const reloadAll = useCallback(async () => {
    await Promise.all([loadAccess(), onAgentUpdated()]);
  }, [loadAccess, onAgentUpdated]);

  const grantReview = usePlanReview({
    onApplied: async () => {
      setDraft(emptyGrantDraft());
      toast.success(t('Saved the agent’s connector access.'));
      await reloadAll();
    },
    onConflict: reloadAll,
  });
  const settingReview = usePlanReview({ onApplied: reloadAll, onConflict: reloadAll });
  const reviewing = [grantReview.state.step, settingReview.state.step].some((step) => step === 'loading' || step === 'applying');

  const loadConnectors = useCallback(() => {
    listConnectors()
      .then((list) =>
        setConnectors(
          list.map((c) => ({
            connector_id: c.connector_id,
            display_name: c.display_name,
            connected: c.connected,
            chunks: c.chunks ?? 0,
            auth_type: c.auth_type,
            syncs: c.syncs,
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

  // Count each connected connector's tools once, and again when the set of
  // connected connectors changes, not on every poll: listing them can reach
  // the service.
  const connectedKey = connectors
    .filter((c) => c.connected)
    .map((c) => c.connector_id)
    .sort()
    .join(',');
  useEffect(() => {
    if (!connectedKey) return;
    let cancelled = false;
    for (const id of connectedKey.split(',')) {
      getConnectorTools(id)
        .then((tools) => {
          if (!cancelled) setToolLists((prev) => ({ ...prev, [id]: tools }));
        })
        .catch(() => {
          if (!cancelled) setToolLists((prev) => ({ ...prev, [id]: null }));
        });
    }
    return () => {
      cancelled = true;
    };
  }, [connectedKey]);

  const changeToolsSetting = (on: boolean) => {
    settingReview.start(agentSettingsChange(agent, { connector_tools: on }, {
      title: on ? t('Let this agent use connectors?') : t('Stop this agent using connectors?'),
      description: t('ALP checked the change. Nothing changes until you apply it.'),
      applyLabel: on ? t('Turn On') : t('Turn Off'),
    }));
  };

  const connectorName = (id: string) =>
    connectors.find((c) => c.connector_id === id)?.display_name
    ?? SOURCE_CATALOG.find((source) => source.connector_id === id)?.display_name
    ?? id;

  const startGrantReview = () => {
    if (!access) return;
    const request = grantDraftRequest(draft);
    grantReview.start({
      title: t('Review connector access'),
      description: t('ALP checked these changes. Nothing changes until you apply them.'),
      applyLabel: t('Apply Changes'),
      revision: access.agent.revision,
      names: (kind, id) => (kind === 'connectors' ? connectorName(id) : undefined),
      preview: (revision) => previewAgentGrants(agent.id, request, revision),
      apply: (plan) => changeAgentGrants(agent.id, request, plan.expected_revision),
    });
  };

  const savedGrant = (id: string) => access?.grants.connectors.find((grant) => grant.connector_id === id);
  const grantControls = (c: AgentConnector) => (
    <ConnectorGrantControls
      name={c.display_name}
      connected={c.connected}
      syncs={c.syncs}
      saved={connectorGrantState(savedGrant(c.connector_id))}
      change={draft.connectors[c.connector_id]}
      tools={c.connected ? (toolLists[c.connector_id] === undefined ? 'loading' : toolLists[c.connector_id]) : null}
      canChange={!!access && !reviewing && agent.status !== 'archived'}
      onChange={(change) => setDraft((state) => withGrantChange(state, 'connectors', { id: c.connector_id, ...change }))}
      onUndo={() => setDraft((state) => withoutGrantChange(state, 'connectors', c.connector_id))}
      // A new grant gets every tool and searches the connector's data, as the server would.
      onGrant={() => setDraft((state) => withGrantChange(state, 'connectors', {
        id: c.connector_id,
        active: true,
        tools: null,
        ...(c.syncs ? { search: true } : {}),
      }))}
    />
  );

  const handleConnect = async (id: string, req: ConnectRequest) => {
    setLoading(true);
    try {
      const name = connectors.find((c) => c.connector_id === id)?.display_name
        ?? SOURCE_CATALOG.find((s) => s.connector_id === id)?.display_name
        ?? id;
      if (!(await connectAgentConnector(id, name, req, t, () => setSigningInId(id)))) return;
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
      setSigningInId(null);
      setLoading(false);
    }
  };

  const connected = connectors.filter((c) => c.connected);
  const notConnected = connectors.filter((c) => !c.connected);

  // Merge with SOURCE_CATALOG for icons/descriptions
  const getMeta = (id: string) =>
    SOURCE_CATALOG.find((s) => s.connector_id === id);

  return (
    <div className="space-y-3 p-4">
      <ConnectorToolsSwitch checked={toolsOn} saving={reviewing} onChange={changeToolsSetting} />
      <p className="text-xs text-fg-2">
        {t('Connectors are shared: connecting one here connects it for every agent. This agent uses only the connectors you grant it.')}
      </p>
      {accessError && (
        <div role="alert" className="flex flex-wrap items-center gap-2 rounded-lg border border-danger/25 bg-danger/8 px-3 py-2 text-sm text-fg">
          <span className="min-w-0 flex-1">{t('Couldn’t load which connectors this agent may use.')} <span dir="auto" className="text-fg-2">{accessError}</span></span>
          <Button variant="outline" size="sm" onClick={() => void loadAccess()}>{t('Try Again')}</Button>
        </div>
      )}

      {/* Connected connectors */}
      {connected.length > 0 && (
        <ul aria-label={t('Connected')} className="space-y-2">
          {connected.map((c) => {
            const meta = getMeta(c.connector_id);
            const isReconnecting = expandedId === c.connector_id;
            const tools = toolLists[c.connector_id];
            const summary = connectedConnectorSummary(c, meta?.unitLabel, tools === undefined ? undefined : tools === null ? null : tools.length, t);
            return (
            <li
              key={c.connector_id}
              className="overflow-hidden rounded-md border border-positive/25 bg-fill-1"
            >
              <div className="flex items-center gap-2 px-3.5 py-3">
                <ConnectorIcon id={c.connector_id} />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-semibold text-fg">
                    {c.display_name}
                  </div>
                  <div className={summary.tone === 'positive' ? 'text-xs text-positive' : 'text-xs text-caution'}>
                    {summary.text}
                  </div>
                </div>
                {/* A connector without credentials has nothing to enter again. */}
                {!connectsWithoutCredentials(c.connector_id, c.auth_type, meta) && (
                  <Button
                    variant="outline"
                    size="xs"
                    aria-expanded={isReconnecting}
                    aria-label={isReconnecting ? t('Cancel Reconnecting {1}', { 1: c.display_name }) : t('Reconnect {1}', { 1: c.display_name })}
                    onClick={() => setExpandedId(isReconnecting ? null : c.connector_id)}
                  >
                    {isReconnecting ? t('Cancel') : t('Reconnect')}
                  </Button>
                )}
              </div>
              <div className="border-t border-line px-3.5 py-3">{grantControls(c)}</div>
              {isReconnecting && meta?.steps && (
                <div className="border-t border-line p-3">
                  <p className="mb-2 text-xs text-caution">{t('Enter your credentials again to reconnect this connector.')}</p>
                  <SetupSteps connectorId={c.connector_id} steps={meta.steps} />
                  {meta.inputFields && (
                    <InlineConnectForm
                      fields={meta.inputFields}
                      loading={loading}
                      onSubmit={(req) => handleConnect(c.connector_id, req)}
                    />
                  )}
                  <SignInStatus active={signingInId === c.connector_id} />
                </div>
              )}
            </li>
            );
          })}
        </ul>
      )}

      {/* Not connected grid */}
      {notConnected.length > 0 && (
        <ul aria-label={t('Not connected')} className="grid grid-cols-2 gap-1.5">
          {notConnected.map((c) => {
            const meta = getMeta(c.connector_id);
            const isExpanded = expandedId === c.connector_id;
            const connectsOnClick = connectsWithoutCredentials(c.connector_id, c.auth_type, meta);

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
                  className={`flex w-full items-center gap-2 px-3.5 py-3 text-start transition-colors hover:bg-fill-2 ${INSET_FOCUS}`}
                >
                  <ConnectorIcon id={c.connector_id} />
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-semibold text-fg-2">
                      {c.display_name}
                    </span>
                    <span className="block text-xs text-fg-2">{t('Not connected')}</span>
                  </span>
                  <span className="flex items-center gap-1 text-footnote font-medium text-tint">
                    {isExpanded ? (
                      <><X size={11} aria-hidden="true" /> {t('Close')}</>
                    ) : (
                      <><Plus size={11} aria-hidden="true" /> {t('Add')}</>
                    )}
                  </span>
                </button>

                {/* Inline setup panel */}
                {isExpanded && (meta?.steps || connectsOnClick) && (
                  <div className="border-t border-line p-3">
                    {meta?.steps && <SetupSteps connectorId={c.connector_id} steps={meta.steps} />}
                    {meta?.inputFields && (
                      <InlineConnectForm
                        fields={meta.inputFields}
                        loading={loading}
                        onSubmit={(req) =>
                          handleConnect(c.connector_id, req)
                        }
                      />
                    )}
                    {connectsOnClick && (
                      <LocalConnectButton
                        name={c.display_name}
                        loading={loading}
                        onConnect={(req) => handleConnect(c.connector_id, req)}
                      />
                    )}
                    <SignInStatus active={signingInId === c.connector_id} />
                  </div>
                )}
                {/* Spotify, Strava and RSS set up through the Connectors
                    page's own panels (OAuth app, feed list). */}
                {isExpanded && !meta?.steps && !connectsOnClick && (
                  <div className="border-t border-line p-3">
                    <p className="text-footnote text-fg-2">
                      {t('Set up {1} on the Connectors page.', { 1: c.display_name })}
                    </p>
                  </div>
                )}
                {/* A grant left from before the connector was disconnected. */}
                {(savedGrant(c.connector_id) || draft.connectors[c.connector_id]) && (
                  <div className="border-t border-line px-3.5 py-3">{grantControls(c)}</div>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <GrantReviewBar
        count={grantDraftSize(draft)}
        disabled={reviewing || agent.status === 'archived'}
        onReview={startGrantReview}
        onDiscard={() => setDraft(emptyGrantDraft())}
      />
      {grantReview.dialog}
      {settingReview.dialog}
    </div>
  );
}

/** Says that the provider's sign-in page is open while ALP waits for it. The
 *  live region stays in the page, empty, so screen readers announce the text
 *  when it appears. */
export function SignInStatus({ active }: { active: boolean }) {
  const t = useTranslation();
  return (
    <p role="status" className="mt-2 text-center text-footnote text-fg-2 empty:mt-0">
      {active ? t('Opening the sign-in page…') : null}
    </p>
  );
}

/** Numbered setup steps for a connector, with an optional link per step. */
function SetupSteps({ connectorId, steps }: { connectorId: string; steps: SetupStep[] }) {
  const t = useTranslation();
  const redirectUri = useOAuthRedirectUri(connectorId, steps.some((step) => step.redirectUri));
  return (
    <ol className="mb-2 space-y-2">
      {steps.map((step, i) => (
        <li key={i} className="rounded-md border border-line bg-canvas p-2.5">
          <div className="mb-0.5 text-footnote font-semibold text-fg-2">{t('Step {1}', { 1: i + 1 })}</div>
          <div className={step.url || (step.redirectUri && redirectUri) ? 'mb-1 text-xs text-fg' : 'text-xs text-fg'}>{t(step.label)}</div>
          {step.redirectUri && redirectUri && (
            <code dir="ltr" className="mb-1 block break-all rounded bg-fill-1 px-1 py-px font-mono text-xs text-fg">
              {redirectUri}
            </code>
          )}
          {step.url && (
            <a
              href={step.url}
              target="_blank"
              rel="noopener noreferrer"
              className={`text-footnote ${LINK}`}
            >
              {t((step.urlLabel || 'Open').replace(/\s*→$/, ''))}{' '}
              <ForwardArrow />
              <span className="sr-only"> {t('(opens in a new window)')}</span>
            </a>
          )}
        </li>
      ))}
    </ol>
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
  const t = useTranslation();
  const [webhookUrl, setWebhookUrl] = useState('');
  const [webhookStatus, setWebhookStatus] = useState<'idle' | 'registering' | 'done' | 'error'>('idle');
  const [webhookError, setWebhookError] = useState('');
  const urlId = useId();

  const registerWebhook = async () => {
    if (!webhookUrl.trim()) return;
    setWebhookStatus('registering');
    setWebhookError('');
    try {
      const url = sendblueWebhookUrl(webhookUrl);
      await sendblueRegisterWebhook(apiKey, apiSecret, url);
      setWebhookStatus('done');
    } catch (err) {
      setWebhookError(errorText(err, t, ''));
      setWebhookStatus('error');
    }
  };

  return (
    <div className="border-t border-line bg-canvas p-3.5">
      <div role="status" className="mb-3 rounded-md border border-positive/25 bg-positive/10 p-3 text-center">
        <div className="mb-1 text-footnote font-semibold text-positive">
          <span aria-hidden="true">{'✓'} </span>
          {t('Your agent can now be reached by iMessage or SMS')}
        </div>
        <div className="text-lg font-bold text-positive">{selectedNumber}</div>
      </div>

      {/* Webhook / ngrok step */}
      <div className="mt-3">
        <StepHeading marker={4}>{t('Set up a webhook to receive texts')}</StepHeading>
        <ol className="mb-2.5 list-decimal space-y-1 rounded-md border-s-[3px] border-line-strong bg-fill-1 py-2 pe-2.5 ps-7 text-footnote leading-relaxed text-fg-2">
          <li>
            <LocalizedText
              message="Open a terminal and run {command}"
              slots={{ command: <code dir="ltr" className={INLINE_CODE}>ngrok http 8000</code> }}
            />
          </li>
          <li>
            <LocalizedText
              message="Copy the {scheme} forwarding URL"
              slots={{ scheme: <code dir="ltr" className={INLINE_CODE}>https://</code> }}
            />
          </li>
          <li>{t('Paste it below and choose Register Webhook')}</li>
        </ol>
        <label htmlFor={urlId} className="sr-only">{t('ngrok forwarding URL')}</label>
        <div className="flex gap-1.5">
          <Input
            id={urlId}
            value={webhookUrl}
            onChange={(e) => { setWebhookUrl(e.target.value); setWebhookStatus('idle'); }}
            dir="ltr"
            placeholder="https://abc123.ngrok-free.app"
            className="flex-1"
          />
          <Button
            size="sm"
            onClick={registerWebhook}
            disabled={!webhookUrl.trim() || webhookStatus === 'registering'}
          >
            {webhookStatus === 'registering' ? t('Registering…')
              : webhookStatus === 'done' ? t('Registered')
              : webhookStatus === 'error' ? t('Try Again')
              : t('Register Webhook')}
          </Button>
        </div>
        <LiveMessage tone="status" className="mt-1.5 text-footnote text-positive">
          {webhookStatus === 'done' && t('Webhook registered. Incoming texts now go to your agent.')}
        </LiveMessage>
        <LiveMessage tone="error" className="mt-1.5 text-footnote text-danger">
          {webhookStatus === 'error' && (
            <>
              {t('Couldn’t register the webhook. Check that ngrok is running and the URL is correct, then try again.')}
              {webhookError && <span className="block">{webhookError}</span>}
            </>
          )}
        </LiveMessage>
        <p className="mt-2 text-footnote text-fg-3">{t('Don’t have ngrok?')}{' '}
          <a href="https://ngrok.com/download" target="_blank" rel="noopener noreferrer" className={LINK}>{t('Download it for free')}<span className="sr-only"> {t('(opens in a new window)')}</span>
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
  /** The step number, or the check mark of a finished step. */
  marker: number | string;
  done?: boolean;
  children: ReactNode;
}) {
  const t = useTranslation();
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
        {!done && <span className="sr-only">{t('Step {1}:', { 1: marker })}{' '}</span>}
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
  const t = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const [step, setStep] = useState<'idle' | 'creds' | 'verifying' | 'verified' | 'connecting' | 'done' | 'test'>('idle');
  const [apiKey, setApiKey] = useState('');
  const [apiSecret, setApiSecret] = useState('');
  const [numbers, setNumbers] = useState<string[]>([]);
  const [selectedNumber, setSelectedNumber] = useState('');
  // A sentence, or the operator sign-in line when the server refused the change.
  const [error, setError] = useState<ReactNode>('');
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
    const reconnected = await reconnectSendBlue(agentId, binding, t);
    setReconnecting(false);
    if (reconnected) setHealthy(true);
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
        setError(t('SendBlue didn’t accept these credentials. Check the API key ID and secret, then verify again.'));
        setStep('creds');
      }
    } catch (e) {
      setError(errorText(e, t));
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
        const webhookUrl = sendblueWebhookUrl(window.location.origin);
        await sendblueRegisterWebhook(apiKey, apiSecret, webhookUrl);
      } catch {
        // Non-fatal — user may need to set up ngrok manually
      }
      setStep('done');
      onDone();
    } catch (e) {
      const refusal = operatorRefusal(e);
      setError(refusal ? <OperatorRefusalText refusal={refusal} /> : errorText(e, t));
      setStep('verified');
    }
  };

  const handleTest = async () => {
    if (!testNumber.trim()) return;
    setError('');
    try {
      // Without a secret key the server uses the saved one.
      await sendblueTest(
        (binding?.config?.api_key_id as string) || apiKey,
        apiSecret,
        activeNumber || selectedNumber,
        testNumber.trim(),
      );
      setTestSent(true);
    } catch (e) {
      setError(errorText(e, t));
    }
  };

  const removeDialog = binding ? (
    <ConfirmDialog
      open={confirmRemove}
      onOpenChange={setConfirmRemove}
      title={t('Remove iMessage / SMS?')}
      description={activeNumber
        ? t('Your agent stops answering texts sent to {1}. To reconnect later, you’ll need your SendBlue API key and secret again.', { 1: activeNumber })
        : t('Your agent stops answering texts, and ALP deletes the saved SendBlue API key and secret. Your SendBlue account and phone number stay as they are. To reconnect, run the setup again.')}
      confirmLabel={t('Remove Channel')}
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
            {healthy ? t('Active on {1}', { 1: activeNumber }) : t('Disconnected — {1}', { 1: activeNumber })}
          </div>,
          <div className="flex items-center gap-2">
            {!healthy && (
              <Button size="xs" onClick={handleReconnect} disabled={reconnecting}>
                {reconnecting ? t('Reconnecting…') : t('Reconnect')}
              </Button>
            )}
            <span
              className={`rounded-full px-2 py-0.5 text-footnote font-semibold ${
                healthy ? 'bg-positive/15 text-positive' : 'bg-caution/15 text-caution'
              }`}
            >
              {healthy ? t('Active') : t('Disconnected')}
            </span>
            <Button variant="outline" size="xs" aria-expanded={false} onClick={() => setExpanded(true)}>{t('Details')}</Button>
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
          <div className="text-footnote text-positive">{t('Active on {1}', { 1: activeNumber })}</div>,
          <div className="flex gap-2">
            <Button variant="outline" size="xs" aria-expanded={true} onClick={() => setExpanded(false)}>{t('Hide Details')}</Button>
            <Button
              variant="outline"
              size="xs"
              onClick={() => setConfirmRemove(true)}
              className="text-danger hover:bg-danger/10 hover:text-danger"
            >
              {t('Remove…')}
            </Button>
          </div>,
        )}
        <div className="border-t border-line bg-canvas p-3.5">
          <p className="mb-2.5 text-xs leading-relaxed text-fg">
            <ForwardArrow />{' '}
            <LocalizedText
              message="Text {number} from any phone to talk to your agent. Replies arrive as iMessage (blue bubbles) when possible, and as SMS otherwise."
              slots={{ number: <strong dir="ltr">{activeNumber}</strong> }}
            />
          </p>

          <label htmlFor={ids.test} className="mb-2 block text-footnote font-semibold text-fg-2">
            {t('Send a test message')}
          </label>
          <div className="flex gap-1.5">
            <Input
              id={ids.test}
              type="tel"
              value={testNumber}
              onChange={(e) => { setTestNumber(e.target.value); setTestSent(false); }}
              placeholder={t('Your phone number (+1…)')}
              className="flex-1"
            />
            <Button size="sm" onClick={handleTest} disabled={!testNumber.trim() || testSent}>
              {testSent ? t('Test Sent') : t('Send Test')}
            </Button>
          </div>
          <LiveMessage tone="status" className="mt-1.5 text-footnote text-positive">
            {testSent && t('Test message sent. Check your phone.')}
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
        <div className="text-footnote text-fg-2">{t('Your agent gets its own phone number. Text it by iMessage or SMS.')}</div>,
        <Button
          size="xs"
          aria-expanded={step !== 'idle'}
          onClick={() => setStep(step === 'idle' ? 'creds' : 'idle')}
          className="after:absolute after:inset-0 after:content-['']"
        >
          {step === 'idle' ? t('Set Up') : t('Cancel')}
        </Button>,
      )}

      {/* Step 1: Sign up + enter credentials */}
      {(step === 'creds' || step === 'verifying') && (
        <div className="border-t border-line bg-canvas p-3.5">
          <StepHeading marker={1}>{t('Create a SendBlue account')}</StepHeading>
          <Button
            variant="outline"
            size="sm"
            className="mb-3.5"
            onClick={() => window.open('https://dashboard.sendblue.com/company-signup', '_blank')}
          >
            {t('Open SendBlue Sign-Up')}<ForwardArrow />
          </Button>

          <StepHeading marker={2}>{t('Paste your API credentials')}</StepHeading>
          <p className="mb-2 text-footnote text-fg-2">
            <LocalizedText
              message="Copy the API Key and API Secret from this page: {link}."
              slots={{
                link: (
                  <a href="https://dashboard.sendblue.co/api-credentials" target="_blank" rel="noopener noreferrer" className={LINK}>
                    {t('SendBlue API Credentials page')}
                    <span className="sr-only"> {t('(opens in a new window)')}</span>
                  </a>
                ),
              }}
            />
          </p>

          <div className="mb-2">
            <label htmlFor={ids.apiKey} className="mb-1 block text-footnote font-medium text-fg-2">{t('API Key ID')}<span aria-hidden="true">*</span>
            </label>
            <Input id={ids.apiKey} required autoComplete="off" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder={t('Your API key ID')} />
          </div>
          <div className="mb-3">
            <label htmlFor={ids.apiSecret} className="mb-1 block text-footnote font-medium text-fg-2">{t('API Secret Key')}<span aria-hidden="true">*</span>
            </label>
            <Input id={ids.apiSecret} required autoComplete="off" value={apiSecret} onChange={(e) => setApiSecret(e.target.value)} placeholder={t('Your API secret key')} type="password" />
          </div>

          <LiveMessage tone="error" className="mb-2 text-footnote text-danger">{error}</LiveMessage>

          <Button
            size="sm"
            onClick={handleVerify}
            disabled={!apiKey.trim() || !apiSecret.trim() || step === 'verifying'}
          >
            {step === 'verifying' ? t('Verifying…') : t('Verify & Find Number')}
          </Button>
        </div>
      )}

      {/* Step 2: Number found — confirm + connect */}
      {(step === 'verified' || step === 'connecting') && (
        <div className="border-t border-line bg-canvas p-3.5">
          <StepHeading marker={'✓'} done>{t('Credentials verified')}</StepHeading>
          <StepHeading marker={3}>{t('Your agent’s phone number')}</StepHeading>

          {numbers.length > 1 ? (
            <div className="mb-3">
              <label htmlFor={ids.number} className="mb-1 block text-footnote font-medium text-fg-2">
                {t('Select a number for your agent')}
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
                <div className="text-footnote text-fg-2">{t('This will be your agent’s phone number')}</div>
              </div>
            </div>
          ) : (
            <div className="mb-3">
              <p className="mb-2 rounded-md border-s-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-normal text-fg-2">
                {/* "Send from" stays in English: it is the label in SendBlue’s English-only dashboard. */}
                <LocalizedText
                  message="Copy the phone number shown under “{label}” in your SendBlue dashboard and paste it below. On the free tier this is a shared number."
                  slots={{ label: <strong>Send from</strong> }}
                />
              </p>
              <label htmlFor={ids.number} className="mb-1 block text-footnote font-medium text-fg-2">{t('SendBlue phone number')}<span aria-hidden="true">*</span>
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
            {step === 'connecting' ? t('Activating…') : t('Activate Phone Number')}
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
  const t = useTranslation();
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
    const connected = await connectMessagingChannel(agentId, ch, config, t);
    setLoading(false);
    // A failed setup keeps the form filled in, so the tokens can be corrected.
    if (!connected) return;
    setSetupType(null);
    setFormValues({});
    loadBindings();
  };

  const handleRemove = async (bindingId: string, name: string) => {
    if (await removeMessagingChannel(agentId, bindingId, name, t)) loadBindings();
  };

  const copyText = (text: string) => {
    if (!navigator.clipboard) {
      toast.error(t('Couldn’t copy the manifest'), { description: t('Select the text and copy it yourself.') });
      return;
    }
    navigator.clipboard.writeText(text).then(
      () => toast.success(t('Manifest copied')),
      () => toast.error(t('Couldn’t copy the manifest'), { description: t('Select the text and copy it yourself.') }),
    );
  };

  return (
    <div className="p-4">
      <p className="mb-3.5 text-xs text-fg-2">
        {t('Connect a messaging channel so you can talk to your agent from your phone or other devices.')}
      </p>

      {/* SendBlue wizard — primary option */}
      <SendBlueWizard
        agentId={agentId}
        binding={bindings.find((b) => b.channel_type === 'sendblue')}
        onDone={loadBindings}
        onRemove={(id) => { void handleRemove(id, 'iMessage / SMS'); }}
      />

      <h3 className="mt-3.5 mb-2 text-footnote font-semibold tracking-wider text-fg-2 uppercase">
        {t('Other Messaging Channels')}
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
                  {t(binding ? ch.activeLabel(cfg) : ch.description)}
                </div>
              </div>
              {binding ? (
                <div className="flex items-center gap-2">
                  <span className="rounded-full bg-positive/15 px-2 py-0.5 text-footnote font-semibold text-positive">{t('Active')}</span>
                  <Button
                    variant="outline"
                    size="xs"
                    aria-label={t('Remove {1}', { 1: ch.name })}
                    onClick={() => {
                      setPendingRemove({ id: binding.id, name: ch.name });
                      setRemoveOpen(true);
                    }}
                  >
                    {t('Remove…')}
                  </Button>
                </div>
              ) : (
                <Button
                  size="xs"
                  aria-expanded={isSetup}
                  aria-label={isSetup ? t('Cancel {1} Setup', { 1: ch.name }) : t('Set Up {1}', { 1: ch.name })}
                  onClick={() => {
                    setSetupType(isSetup ? null : ch.type);
                    setFormValues({});
                  }}
                >
                  {isSetup ? t('Cancel') : t('Set Up')}
                </Button>
              )}
            </div>

            {/* Active state: how to use */}
            {binding && (
              <div className="border-t border-line bg-canvas px-3.5 py-2.5">
                <div className="flex items-start gap-1.5 text-footnote text-fg-2">
                  <ForwardArrow className="shrink-0" />
                  <span>{t(ch.howToUse(cfg))}</span>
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
                <div className="mb-3 rounded-md border-s-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-normal text-fg-2">
                  {ch.setupSteps.map((step, i) => {
                    if (step.startsWith('COPYABLE:')) {
                      const text = step.slice(9);
                      return (
                        <div key={i} className="mt-1 mb-1.5">
                          <div className="relative max-h-20 overflow-y-auto rounded border border-line bg-canvas px-2.5 py-2 font-mono text-footnote leading-snug break-all text-fg">
                            <Button
                              variant="secondary"
                              size="xs"
                              aria-label={t('Copy App Manifest')}
                              onClick={() => copyText(text)}
                              className="sticky top-0 float-end ms-2 gap-1 font-sans"
                            >
                              <Copy aria-hidden="true" />
                              {t('Copy')}
                            </Button>
                            {text}
                          </div>
                        </div>
                      );
                    }
                    return (
                      <div key={i} className={i < ch.setupSteps.length - 1 ? 'mb-1' : undefined}>
                        {t(step)}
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
                        {t(field.label)}
                        {field.required && <span aria-hidden="true"> *</span>}
                      </label>
                      <Input
                        id={fieldId}
                        type={field.type || 'text'}
                        dir="ltr"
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
                  {loading ? t('Connecting…') : t('Connect {1}', { 1: ch.name })}
                </Button>
              </form>
            )}
          </div>
        );
      })}

      {/* pendingRemove is set before the dialog opens; the fallbacks only cover the first, closed render. */}
      <ConfirmDialog
        open={removeOpen}
        onOpenChange={setRemoveOpen}
        title={pendingRemove ? t('Remove {1}?', { 1: pendingRemove.name }) : t('Remove Channel')}
        description={pendingRemove
          ? t('Your agent stops receiving messages from {1}. To reconnect later, you’ll need to enter its tokens again.', { 1: pendingRemove.name })
          : undefined}
        confirmLabel={t('Remove Channel')}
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
  const t = useTranslation();
  const locale = useLocale();
  const [logs, setLogs] = useState<LearningLogEntry[]>([]);
  const [triggering, setTriggering] = useState(false);

  useEffect(() => {
    fetchLearningLog(agentId).then(setLogs).catch(() => {});
  }, [agentId]);

  async function handleTrigger() {
    setTriggering(true);
    const started = await runAgentLearning(agentId, t);
    setTriggering(false);
    // Refresh after a short delay
    if (started) setTimeout(() => fetchLearningLog(agentId).then(setLogs).catch(() => {}), 1000);
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-medium text-fg">{t('Learning')}</h2>
          <span
            className={`rounded-full px-2 py-0.5 text-xs ${
              learningEnabled ? 'bg-positive/10 text-positive' : 'bg-fill-1 text-fg-3'
            }`}
          >
            {learningEnabled ? t('Enabled') : t('Disabled')}
          </span>
        </div>
        <Button size="sm" onClick={handleTrigger} disabled={triggering} className="gap-1.5">
          <RefreshCw aria-hidden="true" className={triggering ? 'size-3 animate-spin' : 'size-3'} />
          {triggering ? t('Running…') : t('Run Learning')}
        </Button>
      </div>
      {logs.length === 0 ? (
        <div className="py-8 text-center text-sm text-fg-3">
          {t('No learning events yet. Run the agent, or choose Run Learning to start a pass now.')}
        </div>
      ) : (
        <ul className="space-y-2">
          {logs.map((entry) => (
            <li key={entry.id} className="rounded-lg border border-line bg-fill-1 p-3 text-sm">
              <div className="mb-1 flex items-center justify-between">
                <span className="rounded bg-fill-2 px-2 py-0.5 text-xs text-fg-2">
                  {learningEventLabel(entry.event_type, t)}
                </span>
                <span className="text-xs text-fg-3">
                  {formatRelativeTime(entry.created_at, locale, t)}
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
  const t = useTranslation();
  const locale = useLocale();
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

  const errorTypeTone = (errorType: string) =>
    errorType === 'fatal'
      ? 'bg-danger/10 text-danger'
      : errorType === 'escalate'
        ? 'bg-caution/10 text-caution'
        : 'bg-fill-2 text-fg-2';

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-medium text-fg">{t('Activity Log')}</h2>
        <span className="text-xs text-fg-3">
          {t.plural(timeline.length, '{1} entry · updates automatically', '{1} entries · updates automatically')}</span>
      </div>
      {timeline.length === 0 ? (
        <div className="py-8 text-center text-sm text-fg-3">
          {t('No activity yet. Ask the agent a question or run it to see its activity here.')}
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
                        {learningEventLabel(e.event_type, t)}
                      </span>
                    </div>
                    <span className="text-xs text-fg-3">
                      {formatRelativeTime(e.created_at, locale, t)}
                    </span>
                  </div>
                  <div className="mt-1 text-xs text-fg-2">
                    {e.description}
                  </div>
                </li>
              );
            }

            // Trace entry
            const trace = entry.data;
            const errorDetail = trace.metadata?.error_detail as
              | { error_type: string; error_message: string; suggested_action: string }
              | undefined;
            const isError = trace.outcome !== 'success';
            const isExpanded = expandedTrace === trace.id;
            const expandable = isError && !!errorDetail;
            const detailId = `trace-${trace.id}-detail`;

            // Spans only: this sits inside a <button> when the row expands.
            const summary = (
              <>
                <span className="flex items-center justify-between">
                  <span className="flex items-center gap-2">
                    <span
                      aria-hidden="true"
                      className={`inline-block size-2 rounded-full ${trace.outcome === 'success' ? 'bg-positive' : 'bg-danger'}`}
                    />
                    <span className="text-fg">{traceOutcomeLabel(trace.outcome, t)}</span>
                    <span className="rounded bg-canvas px-1.5 py-0.5 text-footnote font-medium text-fg-2">{t('Trace')}</span>
                    {errorDetail && (
                      <span className={`rounded px-1.5 py-0.5 text-footnote font-medium ${errorTypeTone(errorDetail.error_type)}`}>
                        {errorDetail.error_type}
                      </span>
                    )}
                  </span>
                  <span className="flex items-center gap-1 text-xs text-fg-3">
                    {formatRelativeTime(trace.started_at, locale, t)}
                    {expandable && (
                      <ChevronRight
                        size={13}
                        aria-hidden="true"
                        className={`transition-transform ${isExpanded ? 'rotate-90' : 'rtl:-scale-x-100'}`}
                      />
                    )}
                  </span>
                </span>
                <span className="mt-1 flex items-center gap-3 text-xs text-fg-3">
                  <span>{formatSeconds(trace.duration, locale)}</span>
                  <span>{t.plural(trace.steps, '{1} step', '{1} steps')}</span>
                </span>
              </>
            );

            return (
              <li
                key={`trace-${trace.id}`}
                className="rounded-lg border border-line bg-fill-1 text-sm"
              >
                {expandable ? (
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    aria-controls={detailId}
                    onClick={() => setExpandedTrace(isExpanded ? null : trace.id)}
                    className={`block w-full rounded-lg p-3 text-start transition-colors hover:bg-fill-2 ${INSET_FOCUS}`}
                  >
                    {summary}
                  </button>
                ) : (
                  <div className="p-3">{summary}</div>
                )}
                {isExpanded && errorDetail && (
                  <div id={detailId} className="mx-3 mb-3 space-y-1.5 border-t border-line pt-2 text-xs">
                    <div>
                      <span className="font-medium text-fg-2">{t('Error:')} </span>
                      <span className="text-fg">{errorDetail.error_message}</span>
                    </div>
                    <div>
                      <span className="font-medium text-fg-2">{t('Action:')} </span>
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

export type DetailTab = 'overview' | 'interact' | 'skills' | 'mcp' | 'connectors' | 'messaging' | 'tasks' | 'memory' | 'learning' | 'logs';

export const DETAIL_TABS = [
  { id: 'interact', label: 'Interact', icon: MessageSquare },
  { id: 'overview', label: 'Overview', icon: Activity },
  { id: 'skills', label: 'Skills', icon: BookOpen },
  { id: 'mcp', label: 'MCP Servers', icon: Plug },
  { id: 'connectors', label: 'Connectors', icon: Database },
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
 * The tab a key press selects from `active`, in the reading direction of the
 * interface (Left and Right swap in Arabic), or null for other keys.
 */
export function detailTabForKey(key: string, active: DetailTab, direction: 'ltr' | 'rtl'): DetailTab | null {
  const current = DETAIL_TABS.findIndex((tab) => tab.id === active);
  const next = nextTabIndex(logicalArrowKey(key, direction), current, DETAIL_TABS.length);
  return next === null ? null : DETAIL_TABS[next].id;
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
  const t = useTranslation();
  const direction = localeDirection(useLocale());
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const tab = detailTabForKey(e.key, active, direction);
    if (tab === null) return;
    e.preventDefault();
    onChange(tab);
    document.getElementById(detailTabId(tab))?.focus();
  };

  return (
    <div
      role="tablist"
      aria-label={t('Agent sections')}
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
            {t(label)}
          </button>
        );
      })}
    </div>
  );
}

const DETAIL_TAB_IDS: ReadonlySet<string> = new Set(DETAIL_TABS.map((tab) => tab.id));

/**
 * The agent and tab another page asked to open, from the navigation state
 * (`navigate('/agents', { state: { agentId, tab } })`), or null.
 */
export function agentLinkTarget(state: unknown): { agentId: string; tab: DetailTab } | null {
  if (!state || typeof state !== 'object') return null;
  const { agentId, tab } = state as Record<string, unknown>;
  if (typeof agentId !== 'string' || !agentId) return null;
  return { agentId, tab: typeof tab === 'string' && DETAIL_TAB_IDS.has(tab) ? (tab as DetailTab) : 'overview' };
}

const UNGRANTED_DISMISSED_KEY = 'alp.agents.ungranted-dismissed';

/** The key a dismissal is stored under: the agents it covered, so a new one shows the notice again. */
export function ungrantedNoticeKey(agents: readonly Pick<UngrantedAgent, 'id'>[]): string {
  return agents.map((agent) => agent.id).sort().join(',');
}

function readDismissedUngranted(): string {
  try {
    return localStorage.getItem(UNGRANTED_DISMISSED_KEY) ?? '';
  } catch {
    return '';
  }
}

/**
 * Says which agents have no skill, MCP server or connector at all: access
 * is explicit, so they run with their built-in tools only until granted some.
 */
export function UngrantedAgentsNotice({
  agents,
  onOpen,
  onDismiss,
}: {
  agents: readonly UngrantedAgent[];
  onOpen: (agentId: string) => void;
  onDismiss: () => void;
}) {
  const t = useTranslation();
  const headingId = useId();
  if (agents.length === 0) return null;
  return (
    <section
      aria-labelledby={headingId}
      className="mb-4 flex items-start gap-3 rounded-lg border border-caution/25 bg-caution/10 px-4 py-3 text-sm"
    >
      <AlertTriangle size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-caution" />
      <div className="min-w-0 flex-1 text-fg-2">
        <h2 id={headingId} className="font-medium text-fg">
          {t.plural(agents.length, '{1} agent has no skills, MCP servers or connectors', '{1} agents have no skills, MCP servers or connectors')}
        </h2>
        <p className="mt-0.5">
          {t('Agents use only what you grant them. Open an agent to grant it the MCP servers, connectors and skills it needs.')}
        </p>
        <ul className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1">
          {agents.map((agent) => (
            <li key={agent.id}>
              <button
                type="button"
                onClick={() => onOpen(agent.id)}
                aria-label={t('Grant access to {1}', { 1: agent.name })}
                className={LINK}
              >
                <bdi>{agent.name}</bdi>
              </button>
            </li>
          ))}
        </ul>
      </div>
      <Button variant="ghost" size="icon-sm" onClick={onDismiss} aria-label={t('Dismiss')} title={t('Dismiss')}>
        <X aria-hidden="true" />
      </Button>
    </section>
  );
}

export function AgentsPage() {
  const t = useTranslation();
  const locale = useLocale();
  const operator = useOperatorAccess();
  const managedAgents = useAppStore((s) => s.managedAgents);
  const setManagedAgents = useAppStore((s) => s.setManagedAgents);
  const selectedAgentId = useAppStore((s) => s.selectedAgentId);
  const setSelectedAgentId = useAppStore((s) => s.setSelectedAgentId);
  const [loading, setLoading] = useState(true);
  const [agentManagerAvailable, setAgentManagerAvailable] = useState<boolean | null>(null);
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [channels, setChannels] = useState<ChannelBinding[]>([]);
  const [templates, setTemplates] = useState<AgentTemplate[]>([]);
  const [showWizard, setShowWizard] = useState(false);
  const [detailTab, setDetailTab] = useState<DetailTab>('interact');
  const [ungranted, setUngranted] = useState<UngrantedAgent[]>([]);
  const [dismissedUngranted, setDismissedUngranted] = useState(readDismissedUngranted);
  const location = useLocation();
  const navigate = useNavigate();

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

  const loadUngranted = useCallback(() => {
    fetchUngrantedAgents().then(setUngranted).catch(() => setUngranted([]));
  }, []);

  useEffect(() => {
    refresh();
    loadUngranted();
    fetchTemplates().then(setTemplates).catch(() => {});
  }, [refresh, loadUngranted]);

  // Another page (Skills) can open an agent at a tab. Clear the state after,
  // so Back and a reload don't open it again.
  useEffect(() => {
    const target = agentLinkTarget(location.state);
    if (!target) return;
    setSelectedAgentId(target.agentId);
    setDetailTab(target.tab);
    navigate(location.pathname, { replace: true, state: null });
  }, [location.state, location.pathname, navigate, setSelectedAgentId]);

  const dismissUngranted = () => {
    const key = ungrantedNoticeKey(ungranted);
    setDismissedUngranted(key);
    try {
      localStorage.setItem(UNGRANTED_DISMISSED_KEY, key);
    } catch {
      // Without storage the notice stays dismissed until the page reloads.
    }
  };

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

  // Archiving shows the server's plan first; the agent leaves the list once archived.
  const archiveTarget = useRef<ManagedAgent | null>(null);
  const archiveReview = usePlanReview({
    onApplied: async () => {
      const agent = archiveTarget.current;
      if (agent) {
        toast.success(t('Archived “{1}”', { 1: agent.name }));
        if (useAppStore.getState().selectedAgentId === agent.id) setSelectedAgentId(null);
      }
      await refresh();
      loadUngranted();
    },
    onConflict: refresh,
  });

  const requestArchive = (agent: ManagedAgent) => {
    archiveTarget.current = agent;
    archiveReview.start(archiveAgentChange(agent, t));
  };

  const handleRun = async (id: string) => {
    try {
      await runManagedAgent(id);
    } catch (err: any) {
      toast.error(t('Couldn’t start the agent'), {
        description: errorText(err, t, t('Check that the ALP server is running, then try again.')),
      });
      await refresh();
      return;
    }
    await refresh();
    setTimeout(async () => {
      try {
        const agent = await fetchManagedAgent(id);
        if (agent.status === 'error') {
          toast.error(t('Agent “{1}” failed', { 1: agent.name }), {
            description: agent.summary_memory?.replace(/^ERROR: /, '') || t('Open the agent’s Logs tab for details.'),
          });
          useAppStore.getState().addLogEntry({
            timestamp: Date.now(), level: 'error', category: 'model',
            message: t('Agent "{1}" failed: {2}', { 1: agent.name, 2: agent.summary_memory || t('Unknown error') }),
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
        toast.success(t('Agent recovered from checkpoint'));
      } else {
        toast.success(t('Agent reset to idle'), { description: t('No checkpoint was available to restore.') });
      }
      setDetailTab('overview');
    } catch (err: any) {
      toast.error(t('Couldn’t recover the agent'), {
        description: errorText(err, t, t('Check that the ALP server is running, then try again.')),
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
            toast.error(t('Agent “{1}” failed', { 1: agent.name }), {
              description: agent.summary_memory?.replace(/^ERROR: /, '') || t('Open the agent’s Logs tab for details.'),
            });
          }
          prevStatuses.current[agent.id] = agent.status;
        }
        // Keep the agent list — and the derived selectedAgent status badge —
        // live, so a detail header does not stay on "running" after a tick
        // finishes on the backend.
        setManagedAgents(agents);
      } catch {}
    }, 5000);
    return () => clearInterval(interval);
  }, [setManagedAgents, t]);

  if (loading) {
    return (
      <div role="status" className="flex flex-1 items-center justify-center text-fg-3">{t('Loading agents…')}</div>
    );
  }

  const newAgentDisabled = agentManagerAvailable === false;
  // Nothing could be created on a server without operator sessions.
  const createDisabled = newAgentDisabled || operator === 'unavailable';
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
          aria-label={t('Back to Agents')}
          className="mb-4 -ms-2 gap-1"
        >
          <ChevronLeft aria-hidden="true" className="size-4 rtl:-scale-x-100" />
          {t('Agents')}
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
                <MessageSquare size={13} aria-hidden="true" />
                {t('Ready. Ask a question below.')}
              </span>
            ) : (
              <Button onClick={() => handleRun(selectedAgent.id)} className="gap-1.5">
                <Zap aria-hidden="true" className="size-3.5" />
                {t('Run Now')}
              </Button>
            )}
            {(selectedAgent.status === 'running' || selectedAgent.status === 'idle') && (
              <Button variant="outline" onClick={() => handlePause(selectedAgent.id)} className="gap-1.5">
                <Pause aria-hidden="true" className="size-3.5" />
                {t('Pause')}
              </Button>
            )}
            {selectedAgent.status === 'paused' && (
              <Button variant="outline" onClick={() => handleResume(selectedAgent.id)} className="gap-1.5">
                <Play aria-hidden="true" className="size-3.5 text-positive" />
                {t('Resume')}
              </Button>
            )}
            {(selectedAgent.status === 'error' || selectedAgent.status === 'stalled' || selectedAgent.status === 'needs_attention') && (
              <Button variant="destructive" onClick={() => handleRecover(selectedAgent.id)} className="gap-1.5">
                <AlertTriangle aria-hidden="true" className="size-3.5" />
                {t('Recover')}
              </Button>
            )}
            <Button
              variant="ghost"
              size="icon"
              onClick={() => requestArchive(selectedAgent)}
              aria-label={t('Archive Agent…')}
              title={t('Archive Agent…')}
              className="text-danger hover:bg-danger/10 hover:text-danger"
            >
              <Archive aria-hidden="true" />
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
              <h2 className="mb-2 text-sm font-semibold text-fg">{t('Configuration')}</h2>
              <AgentConfigGrid agent={selectedAgent} onAgentUpdated={refresh} />
              <div className="mt-2 border-t border-line pt-2">
                <span className="font-mono text-xs text-fg-3">{t('ID:')}{selectedAgent.id}
                </span>
              </div>
            </section>

            {/* Hint for deep research agents */}
            {selectedAgent.agent_type === 'deep_research' && (
              <div className="flex items-start gap-3 rounded-lg border border-line bg-fill-1 p-3 text-sm">
                <Database size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-fg-2" />
                <div className="text-fg-2">
                  <strong className="text-fg">{t('Tip:')}</strong>{' '}
                  <LocalizedText
                    message="Connect your personal data in the {connectors} tab, then set up {channels} to talk to this agent from your phone."
                    slots={{
                      connectors: <button type="button" onClick={() => setDetailTab('connectors')} className={LINK}>{t('Connectors')}</button>,
                      channels: <button type="button" onClick={() => setDetailTab('messaging')} className={LINK}>{t('Messaging Channels')}</button>,
                    }}
                  />
                </div>
              </div>
            )}

            {/* Usage stats — single compact row */}
            {(() => {
              const inTok = selectedAgent.input_tokens ?? 0;
              const outTok = selectedAgent.output_tokens ?? 0;
              const modelName = (selectedAgent.config?.model as string) || '';
              const paramMatch = modelName.match(/:(\d+(?:\.\d+)?)b/i);
              const paramsB = paramMatch ? parseFloat(paramMatch[1]) : 9;
              const flops = 2 * paramsB * 1e9 * (inTok + outTok);
              const energyWh = (inTok + outTok) / 1000 * 0.4;
              const energyKj = energyWh * 3.6;
              const oneDecimal = { minimumFractionDigits: 1, maximumFractionDigits: 1 };
              const fmtFlops = flops >= 1e15
                ? t('{1} PFLOPs', { 1: (flops / 1e15).toLocaleString(localeTag(locale), oneDecimal) })
                : t('{1} TFLOPs', { 1: (flops / 1e12).toLocaleString(localeTag(locale), oneDecimal) });
              const hasUsage = inTok + outTok > 0;
              const sectionTitle = 'mb-2 text-footnote font-semibold tracking-wide text-fg-3 uppercase';
              const figure = 'text-xl font-bold leading-none';
              const caption = 'mt-1 text-xs text-fg-3';
              return (
                <div className="rounded-xl border border-line bg-fill-1 p-4">
                  <div className="flex flex-wrap items-stretch gap-0">
                    {/* Agent Statistics */}
                    <div className="pe-5">
                      <h3 className={sectionTitle}>{t('Agent Statistics')}</h3>
                      <div className="flex gap-5">
                        <div>
                          <p className={`${figure} text-fg`}>{(selectedAgent.total_runs ?? 0).toLocaleString(localeTag(locale))}</p>
                          <p className={caption}>{t('Total Queries')}</p>
                        </div>
                        <div>
                          <p className={`${figure} text-fg tabular-nums`} title={t('{1} tokens', { 1: inTok })}>{formatTokenCount(inTok, locale)}</p>
                          <p className={caption}>{t('Input Tokens')}</p>
                        </div>
                        <div>
                          <p className={`${figure} text-fg tabular-nums`} title={t('{1} tokens', { 1: outTok })}>{formatTokenCount(outTok, locale)}</p>
                          <p className={caption}>{t('Output Tokens')}</p>
                        </div>
                      </div>
                    </div>
                    {hasUsage && (<>
                      <div aria-hidden="true" className="w-px bg-line" />
                      {/* Local Utilization */}
                      <div className="px-5">
                        <h3 className={sectionTitle}>{t('Local Utilization')}</h3>
                        <div className="flex gap-5">
                          <div>
                            <p className={`${figure} text-positive`}>{fmtFlops}</p>
                            <p className={caption}>{t('Compute')}</p>
                          </div>
                          <div>
                            <p className={`${figure} text-positive`}>
                              {t('{1} kJ', {
                                1: energyKj.toLocaleString(localeTag(locale), { minimumFractionDigits: 2, maximumFractionDigits: 2 }),
                              })}
                            </p>
                            <p className={caption}>{t('Energy')}</p>
                          </div>
                        </div>
                      </div>
                    </>)}
                  </div>
                </div>);
            })()}

            {/* Channels summary */}
            {channels.length > 0 && (
              <section className="rounded-lg border border-line bg-fill-1 p-4">
                <h2 className="mb-2 text-sm font-medium text-fg-2">{t('Messaging Channels')}</h2>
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
        {detailTab === 'interact' && <InteractTab key={selectedAgent.id} agentId={selectedAgent.id} agentStatus={selectedAgent.status} onRunStateChange={refresh} />}

        {/* Tab: Skills */}
        {detailTab === 'skills' && <AgentSkillsTab agentId={selectedAgent.id} />}

        {/* Tab: MCP servers */}
        {detailTab === 'mcp' && <AgentMcpServersTab agentId={selectedAgent.id} />}

        {/* Tab: Connectors */}
        {detailTab === 'connectors' && (
          <AgentConnectorsTab agent={selectedAgent} onAgentUpdated={refresh} />
        )}

        {/* Tab: Messaging */}
        {detailTab === 'messaging' && (
          <MessagingTab agentId={selectedAgent.id} />
        )}

        {/* Tab: Tasks */}
        {detailTab === 'tasks' && (
          tasks.length === 0 ? (
            <div className="py-8 text-center text-sm text-fg-3">{t('No tasks yet. Tasks appear here when the agent runs.')}</div>
          ) : (
            <ul className="space-y-2">
              {tasks.map((task) => (
                <li key={task.id} className="rounded-lg border border-line bg-fill-1 p-3">
                  <div className="flex items-start justify-between gap-3">
                    <span className="text-sm text-fg">
                      {task.description}
                    </span>
                    <span className={`shrink-0 rounded px-2 py-0.5 text-xs ${statusTone(task.status).badge}`}>
                      {t(statusLabel(task.status))}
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
              <Brain size={14} aria-hidden="true" />
              {t('Summary Memory')}
            </h2>
            <p className={`whitespace-pre-wrap text-sm ${selectedAgent.summary_memory ? 'text-fg' : 'text-fg-3'}`}>
              {selectedAgent.summary_memory || t('No memory yet. The agent saves a summary here after each run.')}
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
            <h1 className="text-lg font-semibold text-fg">{t('Agents')}</h1>
            {/* With no agents yet, the empty state below carries the one primary action. */}
            {managedAgents.length > 0 && (
              <Button
                onClick={() => agentManagerAvailable && setShowWizard(true)}
                disabled={createDisabled}
                className="gap-2"
              >
                <Plus aria-hidden="true" />
                {t('New Agent')}
              </Button>
            )}
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            {t('Long-running autonomous agents that can monitor sources, run tasks on a schedule, and message you through connected channels.')}
          </p>
        </header>

        {newAgentDisabled && (
          <div
            role="status"
            className="mb-4 flex items-center gap-3 rounded-lg border border-caution/25 bg-caution/10 px-4 py-3 text-sm text-caution"
          >
            <AlertTriangle size={16} aria-hidden="true" className="shrink-0" />
            <span>
              <LocalizedText
                message="The agent manager is turned off. Set {config} in your config, then restart the ALP server."
                slots={{ config: <code dir="ltr" className="font-mono text-xs">agent_manager.enabled = true</code> }}
              />
            </span>
          </div>
        )}

        {agentManagerAvailable && <AgentsOperatorNotice operator={operator} />}

        {ungrantedNoticeKey(ungranted) !== dismissedUngranted && (
          <UngrantedAgentsNotice
            agents={ungranted}
            onOpen={(id) => {
              setSelectedAgentId(id);
              setDetailTab('mcp');
            }}
            onDismiss={dismissUngranted}
          />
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
                  onArchive={() => requestArchive(a)}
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
            <h2 className="mb-2 font-medium text-fg-2">{t('No agents yet')}</h2>
            <p className="mb-6 text-sm">
              {t('Create an agent to run tasks on a schedule, watch your sources and message you with what it finds.')}
            </p>
            <Button
              size="lg"
              onClick={() => agentManagerAvailable && setShowWizard(true)}
              disabled={createDisabled}
              className="gap-2 px-4"
            >
              <Plus aria-hidden="true" />
              {t('Create Your First Agent')}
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
      {archiveReview.dialog}
    </>
  );
}
