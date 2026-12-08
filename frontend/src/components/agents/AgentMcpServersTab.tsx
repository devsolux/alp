import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Globe, Loader2, Pencil, Plug, Plus, RefreshCw, Terminal, Undo2 } from 'lucide-react';
import { toast } from 'sonner';
import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import {
  changeAgentGrants,
  createAgentMcpServer,
  fetchAgentMcpServers,
  fetchMcpServer,
  previewAgentGrants,
  refreshMcpServer,
  replaceMcpServer,
  type AgentMcpView,
  type AgentToolGrantChange,
  type McpAttachment,
  type McpAvailableServer,
  type McpConfigGrant,
  type McpServer,
  type McpServerInput,
  type McpTool,
  type McpTransport,
} from '@/lib/api';
import {
  effectiveGrant,
  emptyGrantDraft,
  grantDraftRequest,
  grantDraftSize,
  withGrantChange,
  withoutGrantChange,
  type GrantDraft,
  type GrantNames,
} from '@/lib/agent-plan';
import type { Translate } from '@/lib/locale';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/settings/controls';
import { McpServerDialog } from '@/components/mcp/McpServerForm';
import { HealthPill, Notice, PolicyNotice, RawError, StatusPill } from '@/components/mcp/McpParts';
import { apiErrorMessage, effectiveStateCopy, listNames, serverTarget, showsReason, transportLabel } from '@/components/mcp/mcp-ui';
import { choiceTools, GrantReviewBar, PendingBadge, ToolChooser, toolChoice, type ChoosableTool } from './GrantControls';
import { usePlanReview } from './PlanReview';

export type AgentMcpLoad = 'loading' | 'error' | 'ready';

/** A server's tools for the chooser: unknown (null), loading, or the list. */
export type ServerTools = McpTool[] | null | 'loading';

/** The grant ID of a `[tools.mcp]` server: its name in lower case. */
export const configGrantId = (name: string) => name.trim().toLowerCase();

function TransportIcon({ transport }: { transport: McpTransport }) {
  const Icon = transport === 'stdio' ? Terminal : Globe;
  return (
    <span aria-hidden="true" className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-1 text-fg-2">
      <Icon size={16} />
    </span>
  );
}

/** The chooser's list for a managed server the agent is granted. */
export function attachmentTools(attachment: McpAttachment, t: Translate): ChoosableTool[] | null {
  if (attachment.tools === null) return null;
  return attachment.tools.map((tool) => ({
    name: tool.name,
    description: tool.description,
    unavailable: !tool.permitted_by_server || !tool.available,
    note: !tool.available
      ? t('The server no longer offers this tool.')
      : !tool.permitted_by_server
        ? t('The server’s tool filters exclude this tool.')
        : undefined,
  }));
}

const plainTools = (tools: McpTool[] | null): ChoosableTool[] | null =>
  tools === null ? null : tools.map((tool) => ({ name: tool.name, description: tool.description }));

const configGrantState = (grant: McpConfigGrant | null) =>
  grant ? { active: grant.active, tools: grant.tools_mode === 'all' ? null : grant.selected_tools ?? [] } : null;

/** One server row: granted, pending a grant, or available to grant. */
function ServerGrantCard({
  name,
  transport,
  saved,
  change,
  canChange,
  tools,
  status,
  details,
  onChange,
  onUndo,
  onGrant,
  extraActions,
}: {
  name: string;
  transport: McpTransport;
  saved: { active: boolean; tools: string[] | null } | null;
  change: AgentToolGrantChange | undefined;
  canChange: boolean;
  tools: ChoosableTool[] | null | 'loading';
  /** The state pill and its explanation. */
  status?: ReactNode;
  /** A second line under the name, such as the command or URL. */
  details?: ReactNode;
  onChange: (change: Omit<AgentToolGrantChange, 'id'>) => void;
  onUndo: () => void;
  onGrant: () => void;
  extraActions?: ReactNode;
}) {
  const t = useTranslation();
  const base = `agent-mcp-${useId().replace(/:/g, '')}`;
  const grant = effectiveGrant(saved, change);
  const pendingKind = grant.revoking ? 'remove' : grant.adding ? 'add' : grant.pending ? 'change' : null;

  return (
    <li aria-labelledby={`${base}-name`} className="rounded-xl border border-line bg-elevated p-4">
      <div className="flex flex-wrap items-start gap-3">
        <TransportIcon transport={transport} />
        <div className="min-w-0 flex-1">
          <h3 id={`${base}-name`} className="text-sm font-semibold text-fg"><bdi>{name}</bdi></h3>
          <p className="mt-0.5 text-xs text-fg-2">
            {transportLabel(transport, t)}
            {details}
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {pendingKind && <PendingBadge kind={pendingKind} />}
            {!grant.granted && !pendingKind && (
              <span className="inline-flex items-center rounded-full bg-fill-2 px-2 py-0.5 text-xs font-medium text-fg-2">
                {t('Not granted')}
              </span>
            )}
            {saved && !grant.revoking && status}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {grant.granted && (
            <>
              <label htmlFor={`${base}-active`} className="text-xs text-fg-2">{t('On for this agent')}</label>
              <Switch
                id={`${base}-active`}
                checked={grant.active}
                disabled={!canChange}
                onCheckedChange={(active) => onChange({ active })}
              />
            </>
          )}
          {pendingKind ? (
            <Button variant="outline" size="sm" onClick={onUndo} disabled={!canChange} aria-label={t('Undo the change to {1}', { 1: name })}>
              <Undo2 aria-hidden="true" />
              {t('Undo')}
            </Button>
          ) : grant.granted ? (
            <Button variant="outline" size="sm" onClick={() => onChange({ remove: true })} disabled={!canChange} aria-label={t('Revoke {1}', { 1: name })}>
              {t('Revoke')}
            </Button>
          ) : (
            <Button size="sm" onClick={onGrant} disabled={!canChange} aria-label={t('Grant {1}', { 1: name })}>
              <Plus aria-hidden="true" />
              {t('Grant')}
            </Button>
          )}
        </div>
      </div>

      {grant.granted && (
        <div className="mt-4 border-t border-line-subtle pt-3">
          {tools === 'loading' ? (
            <p role="status" className="flex items-center gap-2 text-xs text-fg-2">
              <Loader2 size={12} aria-hidden="true" className="animate-spin" />
              {t('Loading tools…')}
            </p>
          ) : (
            <ToolChooser
              label={t('Tools of {1} for this agent', { 1: name })}
              choice={toolChoice(grant.tools)}
              tools={tools}
              disabled={!canChange}
              onChange={(choice) => onChange({ tools: choiceTools(choice) })}
              unknownTools={
                <p className="rounded-lg bg-fill-1 px-3 py-2 text-xs text-fg-2">
                  {t('The server’s tools aren’t known yet. Refresh to list them.')}
                </p>
              }
            />
          )}
        </div>
      )}
      {grant.revoking && (
        <p className="mt-3 text-xs text-fg-2">{t('The agent loses this server’s tools when you apply the change.')}</p>
      )}
      {extraActions && <div className="mt-3 flex flex-wrap gap-2 border-t border-line-subtle pt-3">{extraActions}</div>}
    </li>
  );
}

/** The agent's MCP Servers tab without its data loading: every state is a prop. */
export function AgentMcpServersView({
  load,
  error,
  view,
  draft = emptyGrantDraft(),
  tools = {},
  busy = {},
  reviewing = false,
  announcement = '',
  onRetry,
  onCreate,
  onChange,
  onUndo,
  onGrant,
  onRefresh,
  onEditConnection,
  onReview,
  onDiscard,
}: {
  load: AgentMcpLoad;
  error?: string;
  view: AgentMcpView | null;
  draft?: GrantDraft;
  /** Tools of servers the agent isn't granted yet, by server ID. */
  tools?: Record<string, ServerTools>;
  busy?: Record<string, 'refresh'>;
  reviewing?: boolean;
  announcement?: string;
  onRetry: () => void;
  onCreate: () => void;
  onChange: (kind: 'mcp' | 'config_mcp', change: AgentToolGrantChange) => void;
  onUndo: (kind: 'mcp' | 'config_mcp', id: string) => void;
  onGrant: (kind: 'mcp' | 'config_mcp', id: string) => void;
  onRefresh: (attachment: McpAttachment) => void;
  onEditConnection: (attachment: McpAttachment) => void;
  onReview: () => void;
  onDiscard: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const headingId = `agent-mcp-${useId().replace(/:/g, '')}`;

  if (load === 'loading' || (load === 'ready' && !view)) {
    return (
      <div role="status" className="flex items-center gap-3 p-4 text-sm text-fg-2">
        <Loader2 aria-hidden="true" size={16} className="animate-spin text-tint" />
        {t('Loading MCP servers…')}
      </div>
    );
  }
  if (load === 'error' || !view) {
    return (
      <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border border-line bg-elevated p-4">
        <p className="text-sm font-medium text-fg">{t('Couldn’t load this agent’s MCP servers.')}</p>
        {error && <p className="text-callout text-fg-2">{error}</p>}
        <Button variant="outline" size="sm" onClick={onRetry}>{t('Try Again')}</Button>
      </div>
    );
  }

  const management = view.policy.management_enabled;
  const canChange = !view.archived && !reviewing;
  const canManage = management && canChange;
  const pendingAdds = view.available_servers.filter((server) => draft.mcp[server.server_id] && !draft.mcp[server.server_id].remove);
  const available = view.available_servers.filter((server) => !pendingAdds.includes(server));

  const grantedCard = (attachment: McpAttachment) => {
    const state = effectiveStateCopy(attachment, t);
    const busyRefresh = busy[attachment.server_id] === 'refresh';
    return (
      <ServerGrantCard
        key={attachment.server_id}
        name={attachment.server_name}
        transport={attachment.transport}
        saved={{ active: attachment.active, tools: attachment.tools_mode === 'all' ? null : attachment.selected_tools ?? [] }}
        change={draft.mcp[attachment.server_id]}
        canChange={canChange}
        tools={attachmentTools(attachment, t)}
        status={
          <>
            <StatusPill tone={state.tone}>{state.label}</StatusPill>
            <span className="w-full text-xs text-fg-2">{state.description}</span>
            {showsReason(attachment.effective_state) && <RawError text={attachment.effective_reason} />}
            {attachment.shared_with.length > 0 && (
              <span className="w-full text-xs text-fg-2">
                <LocalizedText
                  message={'Also used by {agents}'}
                  slots={{ agents: <bdi className="text-fg">{listNames(attachment.shared_with.map((agent) => agent.name), locale)}</bdi> }}
                />
              </span>
            )}
          </>
        }
        onChange={(change) => onChange('mcp', { id: attachment.server_id, ...change })}
        onUndo={() => onUndo('mcp', attachment.server_id)}
        onGrant={() => onGrant('mcp', attachment.server_id)}
        extraActions={
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={!canManage || !attachment.server_active || busyRefresh}
              onClick={() => onRefresh(attachment)}
              aria-label={t('Refresh Tools for {1}', { 1: attachment.server_name })}
            >
              {busyRefresh ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RefreshCw aria-hidden="true" />}
              {t('Refresh Tools')}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={!canManage}
              onClick={() => onEditConnection(attachment)}
              aria-label={t('Edit Server Connection for {1}', { 1: attachment.server_name })}
            >
              <Pencil aria-hidden="true" />
              {t('Edit Server Connection')}
            </Button>
          </>
        }
      />
    );
  };

  const availableCard = (server: McpAvailableServer) => (
    <ServerGrantCard
      key={server.server_id}
      name={server.server_name}
      transport={server.transport}
      saved={null}
      change={draft.mcp[server.server_id]}
      canChange={canChange}
      tools={(() => {
        const known = tools[server.server_id];
        return known === 'loading' ? 'loading' : plainTools(known ?? null);
      })()}
      status={null}
      details={!server.server_active ? <> · {t('Inactive')}</> : undefined}
      onChange={(change) => onChange('mcp', { id: server.server_id, ...change })}
      onUndo={() => onUndo('mcp', server.server_id)}
      onGrant={() => onGrant('mcp', server.server_id)}
    />
  );

  return (
    <div className="space-y-4">
      <p className="text-sm text-fg-2">
        {t('This agent uses only the MCP servers you grant it. A grant gives the agent the tools you choose; the server’s connection is shared by every agent granted it.')}
      </p>
      <p role="status" className="sr-only">{announcement}</p>

      {view.archived && (
        <Notice tone="neutral" title={t('This agent is archived')}>
          <p>{t('You can’t change the MCP servers of an archived agent.')}</p>
        </Notice>
      )}
      {!view.supports_tools && (
        <Notice tone="caution" title={t('This agent doesn’t use tools')}>
          <p>{t('MCP servers have no effect on this agent type.')}</p>
        </Notice>
      )}
      {view.supports_tools && view.mcp_opt_out && (
        <Notice tone="caution" title={t('MCP tools are off for this agent')}>
          <p>{t('Its config sets mcp_tools = false, so MCP servers have no effect.')}</p>
        </Notice>
      )}
      <PolicyNotice policy={view.policy} />

      <section aria-labelledby={`${headingId}-granted`} className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <h2 id={`${headingId}-granted`} className="text-sm font-semibold text-fg">{t('Granted servers')}</h2>
          {canManage && (
            <Button type="button" onClick={onCreate}>
              <Plus aria-hidden="true" />
              {t('New Server')}
            </Button>
          )}
        </div>
        {view.attachments.length === 0 && pendingAdds.length === 0 ? (
          <div className="rounded-xl border border-dashed border-line px-4 py-6 text-center">
            <Plug size={24} aria-hidden="true" className="mx-auto mb-2 text-fg-3" />
            <p className="text-sm font-medium text-fg-2">{t('No MCP server is granted to this agent')}</p>
            <p className="mt-1 text-xs text-fg-3">{t('Grant a server below to give the agent its tools.')}</p>
          </div>
        ) : (
          <ul className="space-y-3">
            {view.attachments.map(grantedCard)}
            {pendingAdds.map(availableCard)}
          </ul>
        )}
      </section>

      {available.length > 0 && (
        <section aria-labelledby={`${headingId}-available`} className="space-y-3">
          <h2 id={`${headingId}-available`} className="text-sm font-semibold text-fg">{t('Other servers')}</h2>
          <ul className="space-y-2">{available.map(availableCard)}</ul>
        </section>
      )}

      {view.config_servers.length > 0 && (
        <section aria-labelledby={`${headingId}-config`} className="space-y-3">
          <h2 id={`${headingId}-config`} className="text-sm font-semibold text-fg">{t('From config.toml')}</h2>
          <p className="text-xs text-fg-2">
            {t('These servers are set up in config.toml. The agent uses one only when you grant it here.')}
          </p>
          <ul className="space-y-2">
            {view.config_servers.map((server) => {
              const id = configGrantId(server.name);
              const target = serverTarget(server, t);
              return (
                <ServerGrantCard
                  key={server.id}
                  name={server.name}
                  transport={server.transport}
                  saved={configGrantState(server.grant)}
                  change={draft.config_mcp[id]}
                  canChange={canChange}
                  tools={plainTools(server.status.tools)}
                  status={<HealthPill status={server.status} />}
                  details={target ? <> · <span dir="ltr" className="break-all font-mono">{target}</span></> : undefined}
                  onChange={(change) => onChange('config_mcp', { id, ...change })}
                  onUndo={() => onUndo('config_mcp', id)}
                  onGrant={() => onGrant('config_mcp', id)}
                />
              );
            })}
          </ul>
        </section>
      )}

      <GrantReviewBar count={grantDraftSize(draft)} disabled={reviewing || view.archived} onReview={onReview} onDiscard={onDiscard} />
    </div>
  );
}

/** Names for the plan: server names instead of IDs. */
export function mcpGrantNames(view: AgentMcpView | null): GrantNames {
  return (kind, id) => {
    if (!view) return undefined;
    if (kind === 'mcp') {
      return view.attachments.find((item) => item.server_id === id)?.server_name
        ?? view.available_servers.find((item) => item.server_id === id)?.server_name;
    }
    if (kind === 'config_mcp') return view.config_servers.find((server) => configGrantId(server.name) === id)?.name;
    return undefined;
  };
}

/**
 * The agent detail tab for MCP servers. Granting, revoking and choosing
 * tools collect as unsaved changes; Review Changes shows the server's plan
 * and Apply saves them in one transaction with the agent's revision.
 */
export function AgentMcpServersTab({ agentId }: { agentId: string }) {
  const t = useTranslation();
  const [load, setLoad] = useState<AgentMcpLoad>('loading');
  const [error, setError] = useState('');
  const [view, setView] = useState<AgentMcpView | null>(null);
  const [draft, setDraft] = useState<GrantDraft>(emptyGrantDraft);
  const [tools, setTools] = useState<Record<string, ServerTools>>({});
  const [busy, setBusy] = useState<Record<string, 'refresh'>>({});
  const [announcement, setAnnouncement] = useState('');
  const [dialog, setDialog] = useState<{ open: boolean; server: McpServer | null; attachment: McpAttachment | null }>({
    open: false,
    server: null,
    attachment: null,
  });
  const current = useRef(agentId);

  const reload = useCallback(async (initial = false) => {
    const requested = agentId;
    if (initial) setLoad('loading');
    try {
      const next = await fetchAgentMcpServers(requested);
      if (current.current !== requested) return;
      setView(next);
      setLoad('ready');
    } catch (err) {
      if (current.current !== requested) return;
      if (initial) {
        setError(apiErrorMessage(err, t));
        setLoad('error');
      } else {
        toast.error(t('Couldn’t load this agent’s MCP servers.'), { description: apiErrorMessage(err, t) });
      }
    }
  }, [agentId, t]);

  useEffect(() => {
    current.current = agentId;
    setView(null);
    setDraft(emptyGrantDraft());
    setTools({});
    void reload(true);
    return () => {
      current.current = '';
    };
  }, [agentId, reload]);

  const review = usePlanReview({
    onApplied: async () => {
      setDraft(emptyGrantDraft());
      setAnnouncement(t('Saved the agent’s MCP server access.'));
      toast.success(t('Saved the agent’s MCP server access.'));
      await reload();
    },
    onConflict: () => reload(),
  });

  const loadTools = async (serverId: string) => {
    if (tools[serverId] !== undefined) return;
    setTools((state) => ({ ...state, [serverId]: 'loading' }));
    try {
      const server = await fetchMcpServer(serverId);
      setTools((state) => ({ ...state, [serverId]: server.status.tools }));
    } catch {
      setTools((state) => ({ ...state, [serverId]: null }));
    }
  };

  const handleGrant = (kind: 'mcp' | 'config_mcp', id: string) => {
    // A new grant starts with every permitted tool, as the server would.
    setDraft((state) => withGrantChange(state, kind, { id, active: true, tools: null }));
    if (kind === 'mcp') void loadTools(id);
  };

  const handleRefresh = async (attachment: McpAttachment) => {
    setBusy((state) => ({ ...state, [attachment.server_id]: 'refresh' }));
    try {
      const updated = await refreshMcpServer(attachment.server_id);
      setAnnouncement(
        updated.status.tool_count !== null
          ? t.plural(updated.status.tool_count, '{1} tool found.', '{1} tools found.')
          : t('Refreshed {1}.', { 1: attachment.server_name }),
      );
    } catch (err) {
      toast.error(t('Couldn’t refresh {1}', { 1: attachment.server_name }), { description: apiErrorMessage(err, t) });
    } finally {
      setBusy((state) => {
        const next = { ...state };
        delete next[attachment.server_id];
        return next;
      });
      await reload();
    }
  };

  const handleEditConnection = async (attachment: McpAttachment) => {
    try {
      const server = await fetchMcpServer(attachment.server_id);
      setDialog({ open: true, server, attachment });
    } catch (err) {
      toast.error(t('Couldn’t open {1}', { 1: attachment.server_name }), { description: apiErrorMessage(err, t) });
    }
  };

  const handleSubmit = async (input: McpServerInput, server: McpServer | null) => {
    if (server) {
      await replaceMcpServer(server.id, input, server.revision);
      setAnnouncement(t('Saved {1}', { 1: input.name }));
    } else {
      await createAgentMcpServer(agentId, { server: input, active: true });
      setAnnouncement(t('Added {1} and granted it to this agent.', { 1: input.name }));
    }
    await reload();
  };

  const startReview = () => {
    if (!view) return;
    const request = grantDraftRequest(draft);
    review.start({
      title: t('Review MCP server access'),
      description: t('ALP checked these changes. Nothing changes until you apply them.'),
      applyLabel: t('Apply Changes'),
      revision: view.revision,
      names: mcpGrantNames(view),
      preview: (revision) => previewAgentGrants(agentId, request, revision),
      apply: (plan) => changeAgentGrants(agentId, request, plan.expected_revision),
    });
  };

  return (
    <>
      <AgentMcpServersView
        load={load}
        error={error}
        view={view}
        draft={draft}
        tools={tools}
        busy={busy}
        reviewing={review.state.step === 'loading' || review.state.step === 'applying'}
        announcement={announcement}
        onRetry={() => void reload(true)}
        onCreate={() => setDialog({ open: true, server: null, attachment: null })}
        onChange={(kind, change) => setDraft((state) => withGrantChange(state, kind, change))}
        onUndo={(kind, id) => setDraft((state) => withoutGrantChange(state, kind, id))}
        onGrant={handleGrant}
        onRefresh={(attachment) => void handleRefresh(attachment)}
        onEditConnection={(attachment) => void handleEditConnection(attachment)}
        onReview={startReview}
        onDiscard={() => setDraft(emptyGrantDraft())}
      />
      {review.dialog}
      <McpServerDialog
        open={dialog.open}
        onOpenChange={(open) => setDialog((state) => ({ ...state, open }))}
        policy={view?.policy ?? null}
        server={dialog.server}
        sharedWith={dialog.attachment ? dialog.attachment.shared_with : null}
        sharedScope="others"
        title={dialog.server ? t('Edit Server Connection') : t('Add MCP Server')}
        description={
          dialog.server
            ? t('This is the same server for every agent granted it.')
            : t('ALP grants the new server to this agent with every tool it permits. Other agents get it only when you grant it to them.')
        }
        submitLabel={dialog.server ? t('Save') : t('Add Server')}
        onSubmit={handleSubmit}
        onStale={() => void reload()}
      />
    </>
  );
}
