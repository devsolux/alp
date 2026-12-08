import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { Globe, Loader2, Pencil, Plug, Plus, RefreshCw, RotateCcw, Terminal } from 'lucide-react';
import { toast } from 'sonner';
import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import {
  createAgentMcpServer,
  fetchAgentMcpServers,
  fetchMcpServer,
  refreshMcpServer,
  replaceMcpServer,
  resetAgentMcpServer,
  updateAgentMcpServer,
  type AgentMcpView,
  type McpAttachment,
  type McpServer,
  type McpServerInput,
  type McpToolGrant,
} from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/settings/controls';
import { McpServerDialog } from '@/components/mcp/McpServerForm';
import { HealthPill, Notice, PolicyNotice, RawError, StatusPill } from '@/components/mcp/McpParts';
import {
  apiErrorMessage,
  effectiveStateCopy,
  grantsNoTools,
  listNames,
  sameToolChoice,
  serverTarget,
  showsReason,
  toolChoiceOf,
  transportLabel,
  withTool,
  withToolMode,
} from '@/components/mcp/mcp-ui';

export type AgentMcpLoad = 'loading' | 'error' | 'ready';
export type AttachmentBusy = 'toggle' | 'tools' | 'refresh' | 'reset';

function TransportIcon({ transport }: { transport: McpAttachment['transport'] }) {
  const Icon = transport === 'stdio' ? Terminal : Globe;
  return (
    <span aria-hidden="true" className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-1 text-fg-2">
      <Icon size={16} />
    </span>
  );
}

/** What the agent may use from one managed server, and the controls to change it. */
export function AttachmentCard({
  attachment,
  choice,
  dirty,
  busy,
  canChange,
  onToggle,
  onToolChoice,
  onSaveTools,
  onResetTools,
  onRefresh,
  onEditConnection,
  onResetDefault,
}: {
  attachment: McpAttachment;
  /** The tool choice shown: the saved one or the unsaved edit. */
  choice: McpToolGrant;
  dirty: boolean;
  busy: AttachmentBusy | undefined;
  /** The agent's settings and the connection can change (not archived, management on). */
  canChange: boolean;
  onToggle: (active: boolean) => void;
  onToolChoice: (choice: McpToolGrant) => void;
  onSaveTools: () => void;
  /** Drops the unsaved tool choice. */
  onResetTools: () => void;
  onRefresh: () => void;
  onEditConnection: () => void;
  /** Deletes the agent's own settings, back to the default. */
  onResetDefault: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const base = `agent-mcp-${useId().replace(/:/g, '')}`;
  const state = effectiveStateCopy(attachment, t);
  const tools = attachment.tools;
  const permitted = (tools ?? []).filter((tool) => tool.permitted_by_server && tool.available);
  const name = attachment.server_name;
  const disabled = !canChange || !!busy;

  return (
    <li aria-labelledby={`${base}-name`} className="rounded-xl border border-line bg-elevated p-4">
      <div className="flex items-start gap-3">
        <TransportIcon transport={attachment.transport} />
        <div className="min-w-0 flex-1">
          <h3 id={`${base}-name`} className="text-sm font-semibold text-fg">
            <bdi>{name}</bdi>
          </h3>
          <p className="mt-0.5 text-xs text-fg-2">
            {transportLabel(attachment.transport, t)}
            {' · '}
            {attachment.implicit ? t('Default settings') : t('Changed for this agent')}
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            <StatusPill tone={state.tone}>{state.label}</StatusPill>
          </div>
          <p id={`${base}-state`} className="mt-1.5 text-xs text-fg-2">{state.description}</p>
          {showsReason(attachment.effective_state) && <RawError text={attachment.effective_reason} />}
          {attachment.shared_with.length > 0 && (
            <p className="mt-1 text-xs text-fg-2">
              <LocalizedText
                message={'Also used by {agents}'}
                slots={{ agents: <bdi className="text-fg">{listNames(attachment.shared_with.map((agent) => agent.name), locale)}</bdi> }}
              />
            </p>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <label htmlFor={`${base}-active`} className="text-xs text-fg-2">{t('On for this agent')}</label>
          <Switch
            id={`${base}-active`}
            checked={attachment.active}
            disabled={disabled}
            describedBy={`${base}-state`}
            onCheckedChange={onToggle}
          />
        </div>
      </div>

      <div className="mt-4 space-y-2 border-t border-line-subtle pt-3">
        <div role="radiogroup" aria-labelledby={`${base}-tools-label`} className="space-y-1.5">
          <p id={`${base}-tools-label`} className="text-sm font-medium text-fg">{t('Tools for this agent')}</p>
          <div className="flex flex-wrap gap-x-5 gap-y-1">
            <label className="flex items-center gap-2 text-sm text-fg">
              <input
                type="radio"
                name={`${base}-tools`}
                checked={choice.mode === 'all'}
                disabled={disabled}
                onChange={() => onToolChoice(withToolMode(choice, 'all', attachment))}
                className="accent-tint"
              />
              {t('All permitted tools')}
            </label>
            <label className="flex items-center gap-2 text-sm text-fg">
              <input
                type="radio"
                name={`${base}-tools`}
                checked={choice.mode === 'selected'}
                disabled={disabled}
                onChange={() => onToolChoice(withToolMode(choice, 'selected', attachment))}
                className="accent-tint"
              />
              {t('Selected tools')}
            </label>
          </div>
          {choice.mode === 'all' && (
            <p className="text-xs text-fg-2">
              {tools === null
                ? t('Includes tools the server adds later.')
                : `${t.plural(permitted.length, 'The agent gets {1} tool.', 'The agent gets {1} tools.')} ${t('Includes tools the server adds later.')}`}
            </p>
          )}
        </div>

        {tools === null ? (
          <div className="flex flex-wrap items-center gap-3 rounded-lg bg-fill-1 px-3 py-2 text-xs text-fg-2">
            <span className="min-w-0 flex-1">{t('The server’s tools aren’t known yet. Refresh to list them.')}</span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={disabled || !attachment.server_active}
              onClick={onRefresh}
              aria-label={t('Refresh Tools for {1}', { 1: name })}
            >
              {busy === 'refresh' ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RefreshCw aria-hidden="true" />}
              {t('Refresh Tools')}
            </Button>
          </div>
        ) : (
          choice.mode === 'selected' && (
            tools.length === 0 ? (
              <p className="text-xs text-fg-2">{t('The server offers no tools.')}</p>
            ) : (
              <ul role="group" aria-label={t('Tools of {1}', { 1: name })} className="max-h-64 space-y-1 overflow-y-auto pe-1">
                {tools.map((tool, index) => {
                  const inputId = `${base}-tool-${index}`;
                  const unusable = !tool.permitted_by_server || !tool.available;
                  return (
                    <li key={tool.name} className="flex items-start gap-2 rounded-md px-1 py-1 hover:bg-fill-1">
                      <input
                        id={inputId}
                        type="checkbox"
                        checked={choice.names.includes(tool.name)}
                        disabled={disabled || (unusable && !choice.names.includes(tool.name))}
                        aria-describedby={tool.description || unusable ? `${inputId}-note` : undefined}
                        onChange={(event) => onToolChoice(withTool(choice, tool.name, event.target.checked))}
                        className="mt-0.5 size-4 accent-tint"
                      />
                      <div className="min-w-0 flex-1">
                        <label htmlFor={inputId} dir="ltr" className="font-mono text-xs text-fg">{tool.name}</label>
                        {(tool.description || unusable) && (
                          <p id={`${inputId}-note`} className="text-xs text-fg-2">
                            {!tool.available
                              ? t('The server no longer offers this tool.')
                              : !tool.permitted_by_server
                                ? t('The server’s tool filters exclude this tool.')
                                : <span dir="auto" className="line-clamp-2">{tool.description}</span>}
                          </p>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )
          )
        )}

        {grantsNoTools(choice) && (
          <div className="rounded-lg border border-dashed border-caution/50 bg-caution/10 px-3 py-2 text-xs text-caution">
            <p className="font-medium">{t('No tools selected')}</p>
            <p>{t('This agent can’t use any tool from this server until you select some.')}</p>
          </div>
        )}

        {dirty && (
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" size="sm" disabled={disabled} onClick={onSaveTools}>
              {busy === 'tools' && <Loader2 aria-hidden="true" className="animate-spin" />}
              {t('Save Tools')}
            </Button>
            <Button type="button" variant="outline" size="sm" disabled={!!busy} onClick={onResetTools}>
              {t('Cancel')}
            </Button>
            <span className="text-xs text-fg-2">{t('Unsaved changes')}</span>
          </div>
        )}
      </div>

      <div className="mt-3 flex flex-wrap gap-2 border-t border-line-subtle pt-3">
        {tools !== null && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={disabled || !attachment.server_active}
            onClick={onRefresh}
            aria-label={t('Refresh Tools for {1}', { 1: name })}
          >
            {busy === 'refresh' ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RefreshCw aria-hidden="true" />}
            {t('Refresh Tools')}
          </Button>
        )}
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={disabled}
          onClick={onEditConnection}
          aria-label={t('Edit Server Connection for {1}', { 1: name })}
        >
          <Pencil aria-hidden="true" />
          {t('Edit Server Connection')}
        </Button>
        {!attachment.implicit && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={disabled}
            onClick={onResetDefault}
            aria-label={t('Reset to Default for {1}', { 1: name })}
          >
            {busy === 'reset' ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RotateCcw aria-hidden="true" />}
            {t('Reset to Default')}
          </Button>
        )}
      </div>
    </li>
  );
}

/** The agent's MCP Server tab without its data loading: every state is a prop. */
export function AgentMcpServersView({
  load,
  error,
  view,
  busy = {},
  toolDrafts = {},
  announcement = '',
  onRetry,
  onCreate,
  onToggle,
  onToolChoice,
  onSaveTools,
  onResetTools,
  onRefresh,
  onEditConnection,
  onResetDefault,
}: {
  load: AgentMcpLoad;
  error?: string;
  view: AgentMcpView | null;
  busy?: Record<string, AttachmentBusy>;
  toolDrafts?: Record<string, McpToolGrant>;
  announcement?: string;
  onRetry: () => void;
  onCreate: () => void;
  onToggle: (attachment: McpAttachment, active: boolean) => void;
  onToolChoice: (attachment: McpAttachment, choice: McpToolGrant) => void;
  onSaveTools: (attachment: McpAttachment) => void;
  onResetTools: (attachment: McpAttachment) => void;
  onRefresh: (attachment: McpAttachment) => void;
  onEditConnection: (attachment: McpAttachment) => void;
  onResetDefault: (attachment: McpAttachment) => void;
}) {
  const t = useTranslation();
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
  const canChange = management && !view.archived;

  return (
    <div className="space-y-4">
      <p className="text-sm text-fg-2">
        {t('Every active MCP server gives its tools to every agent that uses tools. Here you can turn a server off for this agent or choose which of its tools it gets. The server’s connection is shared by all agents.')}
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

      <section aria-labelledby={`${headingId}-heading`} className="space-y-3">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <h2 id={`${headingId}-heading`} className="text-sm font-semibold text-fg">{t('Managed servers')}</h2>
          {canChange && (
            <Button type="button" onClick={onCreate}>
              <Plus aria-hidden="true" />
              {t('New Server')}
            </Button>
          )}
        </div>

        {view.attachments.length === 0 ? (
          <div className="rounded-xl border border-dashed border-line px-4 py-8 text-center">
            <Plug size={28} aria-hidden="true" className="mx-auto mb-2 text-fg-3" />
            <p className="text-sm font-medium text-fg-2">{t('No MCP servers yet')}</p>
            {canChange && (
              <p className="mt-1 text-xs text-fg-3">
                {t('Add a server to give your agents its tools. Every agent that uses tools gets it.')}
              </p>
            )}
          </div>
        ) : (
          <ul className="space-y-3">
            {view.attachments.map((attachment) => {
              const saved = toolChoiceOf(attachment);
              const draft = toolDrafts[attachment.server_id];
              return (
                <AttachmentCard
                  key={attachment.server_id}
                  attachment={attachment}
                  choice={draft ?? saved}
                  dirty={!!draft && !sameToolChoice(draft, saved)}
                  busy={busy[attachment.server_id]}
                  canChange={canChange}
                  onToggle={(active) => onToggle(attachment, active)}
                  onToolChoice={(choice) => onToolChoice(attachment, choice)}
                  onSaveTools={() => onSaveTools(attachment)}
                  onResetTools={() => onResetTools(attachment)}
                  onRefresh={() => onRefresh(attachment)}
                  onEditConnection={() => onEditConnection(attachment)}
                  onResetDefault={() => onResetDefault(attachment)}
                />
              );
            })}
          </ul>
        )}
      </section>

      {view.config_servers.length > 0 && (
        <section aria-labelledby={`${headingId}-config`} className="space-y-2">
          <h2 id={`${headingId}-config`} className="text-sm font-semibold text-fg">{t('From config.toml')}</h2>
          <p className="text-xs text-fg-2">
            {!view.supports_tools
              ? t('No effect: this agent type doesn’t use tools.')
              : view.mcp_opt_out
                ? t('Not used: this agent’s config sets mcp_tools = false.')
                : t('This agent gets these servers automatically. Change them in config.toml.')}
          </p>
          <ul className="space-y-2">
            {view.config_servers.map((server) => (
              <li key={server.id} className="flex flex-wrap items-center gap-3 rounded-lg border border-line bg-fill-1 px-3.5 py-2.5">
                <TransportIcon transport={server.transport} />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-medium text-fg"><bdi>{server.name}</bdi></p>
                  <p className="text-xs text-fg-2">
                    {transportLabel(server.transport, t)}
                    {serverTarget(server, t) && (
                      <>
                        {' · '}
                        <span dir="ltr" className="break-all font-mono">{serverTarget(server, t)}</span>
                      </>
                    )}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <HealthPill status={server.status} />
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

/** Turns a server on or off for one agent. For an implicit entry this saves
 *  the agent's own settings, which Reset to Default deletes again. */
export function setServerForAgent(agentId: string, serverId: string, active: boolean) {
  return updateAgentMcpServer(agentId, serverId, { active });
}

/** Deletes the agent's own settings for a server. Resolves to false, without
 *  a request, for an implicit entry: it has none, and the server answers 404. */
export async function resetServerForAgent(
  agentId: string,
  attachment: Pick<McpAttachment, 'server_id' | 'implicit'>,
): Promise<boolean> {
  if (attachment.implicit) return false;
  await resetAgentMcpServer(agentId, attachment.server_id);
  return true;
}

/**
 * The agent detail tab for MCP servers: every managed server with what this
 * agent gets from it. Turning one off or choosing its tools saves the agent's
 * own settings; Reset to Default deletes them. Every change refetches the
 * agent's view.
 */
export function AgentMcpServersTab({ agentId }: { agentId: string }) {
  const t = useTranslation();
  const [load, setLoad] = useState<AgentMcpLoad>('loading');
  const [error, setError] = useState('');
  const [view, setView] = useState<AgentMcpView | null>(null);
  const [busy, setBusy] = useState<Record<string, AttachmentBusy>>({});
  const [toolDrafts, setToolDrafts] = useState<Record<string, McpToolGrant>>({});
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
    setToolDrafts({});
    void reload(true);
    return () => {
      current.current = '';
    };
  }, [agentId, reload]);

  const markBusy = (serverId: string, kind: AttachmentBusy | null) =>
    setBusy((state) => {
      const next = { ...state };
      if (kind) next[serverId] = kind;
      else delete next[serverId];
      return next;
    });

  const dropDraft = (serverId: string) =>
    setToolDrafts((drafts) => {
      const next = { ...drafts };
      delete next[serverId];
      return next;
    });

  /** Runs one change, reports a failure, then refetches. */
  const mutate = async (serverId: string, kind: AttachmentBusy, failure: string, action: () => Promise<unknown>) => {
    markBusy(serverId, kind);
    try {
      await action();
      return true;
    } catch (err) {
      toast.error(failure, { description: apiErrorMessage(err, t) });
      return false;
    } finally {
      markBusy(serverId, null);
      await reload();
    }
  };

  const handleToggle = (attachment: McpAttachment, active: boolean) =>
    void mutate(
      attachment.server_id,
      'toggle',
      active
        ? t('Couldn’t turn on {1} for this agent', { 1: attachment.server_name })
        : t('Couldn’t turn off {1} for this agent', { 1: attachment.server_name }),
      async () => {
        await setServerForAgent(agentId, attachment.server_id, active);
        setAnnouncement(
          active
            ? t('{1} is on for this agent.', { 1: attachment.server_name })
            : t('{1} is off for this agent.', { 1: attachment.server_name }),
        );
      },
    );

  const handleSaveTools = (attachment: McpAttachment) => {
    const choice = toolDrafts[attachment.server_id];
    if (!choice) return;
    void mutate(attachment.server_id, 'tools', t('Couldn’t save the tools for {1}', { 1: attachment.server_name }), async () => {
      await updateAgentMcpServer(agentId, attachment.server_id, { tools: choice });
      dropDraft(attachment.server_id);
      setAnnouncement(t('Saved the tools for {1}.', { 1: attachment.server_name }));
    });
  };

  const handleRefresh = (attachment: McpAttachment) =>
    void mutate(attachment.server_id, 'refresh', t('Couldn’t refresh {1}', { 1: attachment.server_name }), async () => {
      const updated = await refreshMcpServer(attachment.server_id);
      setAnnouncement(
        updated.status.tool_count !== null
          ? t.plural(updated.status.tool_count, '{1} tool found.', '{1} tools found.')
          : t('Refreshed {1}.', { 1: attachment.server_name }),
      );
    });

  const handleResetDefault = (attachment: McpAttachment) => {
    if (attachment.implicit) return;
    const previous = { active: attachment.active, tools: toolChoiceOf(attachment) };
    const name = attachment.server_name;
    void mutate(attachment.server_id, 'reset', t('Couldn’t reset {1} for this agent', { 1: name }), async () => {
      if (!(await resetServerForAgent(agentId, attachment))) return;
      dropDraft(attachment.server_id);
      setAnnouncement(t('{1} uses the default settings again.', { 1: name }));
      // Resetting is undoable: save the same settings again.
      toast(t('{1} uses the default settings again.', { 1: name }), {
        action: {
          label: t('Undo'),
          onClick: () =>
            void mutate(attachment.server_id, 'toggle', t('Couldn’t restore the settings for {1}', { 1: name }), () =>
              updateAgentMcpServer(agentId, attachment.server_id, previous),
            ),
        },
      });
    });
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
      setAnnouncement(t('Added {1}. Every agent that uses tools gets it.', { 1: input.name }));
    }
    await reload();
  };

  return (
    <>
      <AgentMcpServersView
        load={load}
        error={error}
        view={view}
        busy={busy}
        toolDrafts={toolDrafts}
        announcement={announcement}
        onRetry={() => void reload(true)}
        onCreate={() => setDialog({ open: true, server: null, attachment: null })}
        onToggle={handleToggle}
        onToolChoice={(attachment, choice) => setToolDrafts((drafts) => ({ ...drafts, [attachment.server_id]: choice }))}
        onSaveTools={handleSaveTools}
        onResetTools={(attachment) => dropDraft(attachment.server_id)}
        onRefresh={handleRefresh}
        onEditConnection={(attachment) => void handleEditConnection(attachment)}
        onResetDefault={handleResetDefault}
      />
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
            ? t('This is the same server for every agent that uses it.')
            : t('Every agent that uses tools gets the new server. It also appears on the MCP Server page.')
        }
        submitLabel={dialog.server ? t('Save') : t('Add Server')}
        onSubmit={handleSubmit}
        onStale={() => void reload()}
      />
    </>
  );
}
