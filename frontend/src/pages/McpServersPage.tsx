import { useCallback, useEffect, useRef, useState } from 'react';
import { Globe, Loader2, PackageSearch, Pencil, Plug, Plus, Power, RefreshCw, Terminal, Trash2, Zap } from 'lucide-react';
import { toast } from 'sonner';
import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import {
  ApiError,
  checkMcpUpdates,
  createMcpServer,
  deleteMcpServer,
  fetchMcpServers,
  patchMcpServer,
  refreshMcpServer,
  replaceMcpServer,
  testMcpServer,
  updateMcpServerPackage,
  type McpPackageUpdate,
  type McpPolicy,
  type McpServer,
  type McpServerInput,
  type McpTestReport,
  type McpUpdateCheck,
} from '@/lib/api';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { McpServerDialog } from '@/components/mcp/McpServerForm';
import {
  ActivePill,
  HealthPill,
  Notice,
  PackageUpdateRow,
  PolicyNotice,
  RawError,
  StatusPill,
  TestReportView,
  UpdateSummary,
} from '@/components/mcp/McpParts';
import { apiErrorMessage, listNames, serverTarget, testErrorMessage, transportLabel } from '@/components/mcp/mcp-ui';
import {
  majorUpdateCopy,
  packageUpdateFor,
  requestPackageUpdate,
  runPackageUpdate,
  runUpdateCheck,
  withoutPackage,
  type McpUpdateFlow,
  type UpdateTarget,
} from '@/components/mcp/mcp-updates';
import type { Locale, Translate } from '@/lib/locale';
import { useOperatorAccess, type OperatorAccess } from '@/lib/operator-access';
import { OperatorChangesNotice } from '@/components/operator/OperatorNotice';

export type McpLoadState = 'loading' | 'error' | 'ready';
export type McpBusy = 'test' | 'refresh' | 'toggle' | 'update';

/** A connection test's result, or why the test request itself failed. */
export type McpTestOutcome = { report: McpTestReport } | { error: string };

/** "2 agents lose its tools: Scout and Writer. You can’t undo this." Only
 *  agents that get the server's tools lose them; one that turned the server
 *  off doesn't. */
export function removeServerDescription(server: McpServer, locale: Locale, t: Translate): string {
  const agents = (server.agents ?? []).filter((agent) => agent.active);
  const affected = agents.length
    ? t.plural(agents.length, '{1} agent loses its tools: {2}.', '{1} agents lose its tools: {2}.')
      .replace('{2}', listNames(agents.map((agent) => agent.name), locale))
    : t('No agent uses this server.');
  return `${affected} ${t('You can’t undo this.')}`;
}

function TransportIcon({ server }: { server: McpServer }) {
  const Icon = server.transport === 'stdio' ? Terminal : Globe;
  return (
    <span aria-hidden="true" className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-1 text-fg-2">
      <Icon size={16} />
    </span>
  );
}

function ServerCard({
  server,
  canManage,
  busy,
  outcome,
  update,
  checking,
  onEdit,
  onRemove,
  onToggle,
  onTest,
  onRefresh,
  onDismissReport,
  onUpdate,
}: {
  server: McpServer;
  canManage: boolean;
  busy: McpBusy | undefined;
  outcome: McpTestOutcome | undefined;
  /** The server's package in the last update check, if it runs one. */
  update: McpPackageUpdate | undefined;
  checking: boolean;
  onEdit: () => void;
  onRemove: () => void;
  onToggle: () => void;
  onTest: () => void;
  onRefresh: () => void;
  onDismissReport: () => void;
  onUpdate: (entry: McpPackageUpdate) => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const fromConfig = server.source === 'config';
  const headingId = `mcp-server-${server.id}-name`;
  // The agents that get the server's tools: those granted it, with the grant on.
  const agents = (server.agents ?? []).filter((agent) => agent.active);
  const status = server.status;
  return (
    <li aria-labelledby={headingId} className="rounded-xl border border-line bg-elevated p-4">
      <div className="flex items-start gap-3">
        <TransportIcon server={server} />
        <div className="min-w-0 flex-1">
          <h2 id={headingId} className="text-sm font-semibold text-fg">
            <bdi>{server.name}</bdi>
          </h2>
          <p className="mt-0.5 text-xs text-fg-2">
            {transportLabel(server.transport, t)}
            {serverTarget(server, t) && (
              <>
                {' · '}
                <span dir="ltr" className="break-all font-mono">{serverTarget(server, t)}</span>
              </>
            )}
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {fromConfig && <StatusPill tone="neutral" icon={false}>{t('From config.toml')}</StatusPill>}
            <ActivePill active={server.active} />
            <HealthPill status={status} />
          </div>
        </div>
      </div>

      {server.policy_error && (
        <div className="mt-3">
          <Notice tone="danger" title={t('Blocked by this ALP server’s policy')}>
            <p>{testErrorMessage(server.policy_error.code, t)}</p>
            <RawError text={server.policy_error.message} />
          </Notice>
        </div>
      )}

      {status.state === 'error' && (
        <div className="mt-3 flex flex-wrap items-start gap-3 rounded-lg border border-danger/25 bg-danger/5 px-3.5 py-3 text-sm">
          <div className="min-w-0 flex-1">
            <p className="text-fg">{testErrorMessage(status.error_code, t)}</p>
            <RawError text={status.error} />
          </div>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={!!busy}
            onClick={onRefresh}
            aria-label={t('Retry connecting to {1}', { 1: server.name })}
          >
            {busy === 'refresh' ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RefreshCw aria-hidden="true" />}
            {t('Retry')}
          </Button>
        </div>
      )}

      <p className="mt-3 text-xs text-fg-2">
        {agents.length
          ? (
              <LocalizedText
                message={'Used by {agents}'}
                slots={{ agents: <bdi className="text-fg">{listNames(agents.map((agent) => agent.name), locale)}</bdi> }}
              />
            )
          : t('No agent is granted this server yet. Grant it on an agent’s MCP Servers tab.')}
      </p>

      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={!!busy}
          onClick={onTest}
          aria-label={t('Test Connection to {1}', { 1: server.name })}
        >
          {busy === 'test' ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Zap aria-hidden="true" />}
          {busy === 'test' ? t('Testing…') : t('Test Connection')}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={!!busy || !server.active}
          onClick={onRefresh}
          aria-label={t('Refresh Tools for {1}', { 1: server.name })}
          title={server.active ? undefined : t('The server is inactive. Activate it first.')}
        >
          {busy === 'refresh' ? <Loader2 aria-hidden="true" className="animate-spin" /> : <RefreshCw aria-hidden="true" />}
          {t('Refresh Tools')}
        </Button>
        {!fromConfig && (
          <>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!canManage || !!busy}
              onClick={onEdit}
              aria-label={t('Edit {1}', { 1: server.name })}
            >
              <Pencil aria-hidden="true" />
              {t('Edit')}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!canManage || !!busy}
              onClick={onToggle}
              aria-label={server.active ? t('Deactivate {1}', { 1: server.name }) : t('Activate {1}', { 1: server.name })}
            >
              {busy === 'toggle' ? <Loader2 aria-hidden="true" className="animate-spin" /> : <Power aria-hidden="true" />}
              {server.active ? t('Deactivate') : t('Activate')}
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              disabled={!canManage || !!busy}
              onClick={onRemove}
              aria-label={t('Remove {1}', { 1: server.name })}
            >
              <Trash2 aria-hidden="true" />
              {t('Remove')}
            </Button>
          </>
        )}
      </div>

      {update && (
        <PackageUpdateRow
          entry={update}
          serverName={server.name}
          updating={busy === 'update'}
          disabled={!canManage || !!busy || checking}
          onUpdate={() => onUpdate(update)}
        />
      )}

      {outcome && (
        <div className="mt-3">
          {'report' in outcome ? (
            <TestReportView report={outcome.report} headingId={`mcp-report-${server.id}`} onDismiss={onDismissReport} />
          ) : (
            <Notice tone="danger" title={t('Couldn’t test the connection')}>
              <p>{outcome.error}</p>
            </Notice>
          )}
        </div>
      )}
    </li>
  );
}

/** The MCP Server page without its data loading: every state is a prop. */
export function McpServersView({
  load,
  error,
  servers,
  policy,
  operator,
  busy = {},
  outcomes = {},
  updateCheck = null,
  checking = false,
  announcement = '',
  onRetry,
  onAdd,
  onCheckUpdates,
  onEdit,
  onRemove,
  onToggle,
  onTest,
  onRefresh,
  onDismissReport,
  onUpdate,
}: {
  load: McpLoadState;
  error?: string;
  servers: McpServer[];
  policy: McpPolicy | null;
  /** Whether this tab may change the catalog: adding, editing, turning a
   *  server on or off, updating and removing need the operator session. */
  operator: OperatorAccess;
  busy?: Record<string, McpBusy>;
  outcomes?: Record<string, McpTestOutcome>;
  /** The last update check; null until someone checks. */
  updateCheck?: McpUpdateCheck | null;
  checking?: boolean;
  announcement?: string;
  onRetry: () => void;
  onAdd: () => void;
  onCheckUpdates: () => void;
  onEdit: (server: McpServer) => void;
  onRemove: (server: McpServer) => void;
  onToggle: (server: McpServer) => void;
  onTest: (server: McpServer) => void;
  onRefresh: (server: McpServer) => void;
  onDismissReport: (server: McpServer) => void;
  onUpdate: (target: UpdateTarget) => void;
}) {
  const t = useTranslation();
  const canManage = !!policy?.management_enabled;
  // Tests, refreshes and update checks need only the API key; changes also
  // need an operator session, which a server without them can't give.
  const canChange = canManage && operator !== 'unavailable';
  const updating = Object.values(busy).includes('update');
  const addButton = (
    <Button onClick={onAdd} disabled={!canChange} className="gap-2">
      <Plus aria-hidden="true" />
      {t('Add Server')}
    </Button>
  );
  // Secondary, beside Add Server. It reaches the npm and PyPI registries, so
  // it runs only when pressed. While it runs it keeps focus: aria-disabled.
  const checkButton = (
    <Button
      type="button"
      variant="outline"
      onClick={onCheckUpdates}
      disabled={!canManage || checking || updating}
      focusableWhenDisabled
      title={t('Looks up the newest versions on npm and PyPI.')}
      className="gap-2 data-disabled:pointer-events-none data-disabled:opacity-50"
    >
      {checking ? <Loader2 aria-hidden="true" className="animate-spin" /> : <PackageSearch aria-hidden="true" />}
      {checking ? t('Checking…') : t('Check for Updates')}
    </Button>
  );

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-5xl">
        <header className="mb-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h1 className="text-lg font-semibold text-fg">{t('MCP Servers')}</h1>
            {load === 'ready' && servers.length > 0 && (
              <div className="flex flex-wrap items-center gap-2">
                {checkButton}
                {addButton}
              </div>
            )}
          </div>
          <p className="mt-2 max-w-2xl text-sm text-fg-2">
            {t('Connect external MCP servers to give your agents more tools. An agent gets a server’s tools only when you grant the server on that agent’s MCP Servers tab.')}
          </p>
        </header>

        <p role="status" className="sr-only">{announcement}</p>

        {load === 'loading' && (
          <div role="status" className="flex items-center gap-3 py-8 text-sm text-fg-2">
            <Loader2 aria-hidden="true" size={16} className="animate-spin text-tint" />
            {t('Loading MCP servers…')}
          </div>
        )}

        {load === 'error' && (
          <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border border-line bg-elevated p-4">
            <p className="text-sm font-medium text-fg">{t('Couldn’t load the MCP servers.')}</p>
            {error && <p className="text-callout text-fg-2">{error}</p>}
            <Button variant="outline" size="sm" onClick={onRetry}>{t('Try Again')}</Button>
          </div>
        )}

        {load === 'ready' && (
          <div className="space-y-4">
            {canManage && (
              <OperatorChangesNotice
                operator={operator}
                signInTitle={t('Sign in as the operator to change MCP servers')}
                signInText={t('Adding, editing, turning on or off, updating and removing servers needs the operator session, because each change reaches every agent that uses the server. You can still view and test servers, refresh their tools and check for updates.')}
                unavailableTitle={t('MCP servers can’t be changed from here')}
                unavailableText={t('This server doesn’t offer operator sessions. You can view and test servers, refresh their tools and check for updates; servers listed under [tools.mcp] in config.toml are changed there.')}
              />
            )}
            <PolicyNotice policy={policy} />
            {updateCheck && servers.length > 0 && <UpdateSummary check={updateCheck} />}
            {servers.length === 0 ? (
              <div className="py-16 text-center">
                <Plug size={40} aria-hidden="true" className="mx-auto mb-4 text-fg-3" />
                <h2 className="mb-2 font-medium text-fg-2">{t('No MCP servers yet')}</h2>
                <p className="mx-auto mb-6 max-w-md text-sm text-fg-3">
                  {t('Add a server by its command or URL. New servers are active; an agent gets their tools once you grant them on its MCP Servers tab.')}
                </p>
                {addButton}
              </div>
            ) : (
              <ul aria-label={t('MCP Servers')} className="space-y-3">
                {servers.map((server) => (
                  <ServerCard
                    key={server.id}
                    server={server}
                    canManage={canChange}
                    busy={busy[server.id]}
                    outcome={outcomes[server.id]}
                    update={packageUpdateFor(updateCheck, server)}
                    checking={checking}
                    onEdit={() => onEdit(server)}
                    onRemove={() => onRemove(server)}
                    onToggle={() => onToggle(server)}
                    onTest={() => onTest(server)}
                    onRefresh={() => onRefresh(server)}
                    onDismissReport={() => onDismissReport(server)}
                    onUpdate={(entry) => onUpdate({ server, entry })}
                  />
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

const POLL_MS = 3000;

export function McpServersPage() {
  const t = useTranslation();
  const locale = useLocale();
  const operator = useOperatorAccess();
  const [load, setLoad] = useState<McpLoadState>('loading');
  const [error, setError] = useState('');
  const [servers, setServers] = useState<McpServer[]>([]);
  const [policy, setPolicy] = useState<McpPolicy | null>(null);
  const [busy, setBusy] = useState<Record<string, McpBusy>>({});
  const [outcomes, setOutcomes] = useState<Record<string, McpTestOutcome>>({});
  const [announcement, setAnnouncement] = useState('');
  const [editor, setEditor] = useState<{ open: boolean; server: McpServer | null }>({ open: false, server: null });
  const [removeTarget, setRemoveTarget] = useState<McpServer | null>(null);
  const [removeOpen, setRemoveOpen] = useState(false);
  // Package updates: nothing is checked until someone presses Check for Updates.
  const [updateCheck, setUpdateCheck] = useState<McpUpdateCheck | null>(null);
  const [checking, setChecking] = useState(false);
  const [majorTarget, setMajorTarget] = useState<UpdateTarget | null>(null);
  const [majorOpen, setMajorOpen] = useState(false);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const reload = useCallback(async (initial = false) => {
    if (initial) setLoad('loading');
    try {
      const data = await fetchMcpServers();
      if (!mounted.current) return;
      setServers(data.servers);
      setPolicy(data.policy);
      setLoad('ready');
    } catch (err) {
      if (!mounted.current) return;
      if (initial) {
        setError(apiErrorMessage(err, t));
        setLoad('error');
      } else {
        toast.error(t('Couldn’t load the MCP servers.'), { description: apiErrorMessage(err, t) });
      }
    }
  }, [t]);

  useEffect(() => {
    void reload(true);
  }, [reload]);

  // While a server connects in the background, keep its health current.
  const connecting = servers.some((server) => server.status.state === 'connecting');
  useEffect(() => {
    if (!connecting) return;
    const timer = setInterval(() => void reload(), POLL_MS);
    return () => clearInterval(timer);
  }, [connecting, reload]);

  const markBusy = (id: string, kind: McpBusy | null) =>
    setBusy((current) => {
      const next = { ...current };
      if (kind) next[id] = kind;
      else delete next[id];
      return next;
    });

  const replaceServer = (server: McpServer) =>
    setServers((current) => current.map((item) => (item.id === server.id ? server : item)));

  const failed = (title: string, err: unknown) => {
    toast.error(title, { description: apiErrorMessage(err, t) });
    if (err instanceof ApiError && ['revision_conflict', 'server_not_found', 'read_only'].includes(err.code)) {
      void reload();
    }
  };

  const updateFlow: McpUpdateFlow = {
    t,
    locale,
    checkUpdates: checkMcpUpdates,
    updatePackage: updateMcpServerPackage,
    setChecking,
    setCheck: setUpdateCheck,
    setUpdating: (id, updating) => markBusy(id, updating ? 'update' : null),
    replaceServer,
    announce: setAnnouncement,
    succeeded: (title) => toast.success(title),
    failed,
    confirmMajor: (target) => {
      setMajorTarget(target);
      setMajorOpen(true);
    },
  };

  const handleTest = async (server: McpServer) => {
    markBusy(server.id, 'test');
    setAnnouncement(t('Testing {1}…', { 1: server.name }));
    try {
      const report = await testMcpServer(server.id);
      setOutcomes((current) => ({ ...current, [server.id]: { report } }));
      setAnnouncement(
        report.ok
          ? `${t('Connected to {1}.', { 1: server.name })} ${t.plural(report.tools.length, '{1} tool found.', '{1} tools found.')}`
          : t('Couldn’t connect to {1}.', { 1: server.name }),
      );
      await reload();
    } catch (err) {
      const message = apiErrorMessage(err, t);
      setOutcomes((current) => ({ ...current, [server.id]: { error: message } }));
      setAnnouncement(t('Couldn’t test {1}.', { 1: server.name }));
    } finally {
      markBusy(server.id, null);
    }
  };

  const handleRefresh = async (server: McpServer) => {
    markBusy(server.id, 'refresh');
    setAnnouncement(t('Refreshing {1}…', { 1: server.name }));
    try {
      const updated = await refreshMcpServer(server.id);
      replaceServer(updated);
      setAnnouncement(
        updated.status.state === 'error'
          ? t('Couldn’t connect to {1}.', { 1: server.name })
          : updated.status.tool_count !== null
            ? t.plural(updated.status.tool_count, '{1} tool found.', '{1} tools found.')
            : t('Refreshed {1}.', { 1: server.name }),
      );
    } catch (err) {
      failed(t('Couldn’t refresh {1}', { 1: server.name }), err);
      setAnnouncement('');
    } finally {
      markBusy(server.id, null);
    }
  };

  const handleToggle = async (server: McpServer) => {
    markBusy(server.id, 'toggle');
    try {
      const updated = await patchMcpServer(server.id, {
        active: !server.active,
        ...(server.revision !== null ? { expected_revision: server.revision } : {}),
      });
      replaceServer(updated);
      setAnnouncement(updated.active ? t('{1} is active.', { 1: server.name }) : t('{1} is inactive.', { 1: server.name }));
    } catch (err) {
      failed(server.active ? t('Couldn’t deactivate {1}', { 1: server.name }) : t('Couldn’t activate {1}', { 1: server.name }), err);
    } finally {
      markBusy(server.id, null);
    }
  };

  const handleRemove = async (server: McpServer) => {
    try {
      const result = await deleteMcpServer(server.id);
      setOutcomes((current) => {
        const next = { ...current };
        delete next[server.id];
        return next;
      });
      setUpdateCheck((current) => withoutPackage(current, server));
      toast.success(t('Removed {1}', { 1: server.name }), {
        description: result.detached_agents.length
          ? t('Removed from {1}.', { 1: listNames(result.detached_agents.map((agent) => agent.name), locale) })
          : undefined,
      });
    } catch (err) {
      failed(t('Couldn’t remove {1}', { 1: server.name }), err);
    }
    await reload();
  };

  const handleSubmit = async (input: McpServerInput, server: McpServer | null) => {
    if (server) {
      const saved = await replaceMcpServer(server.id, input, server.revision);
      // The edit may have changed the package: its check result is stale.
      setUpdateCheck((current) => withoutPackage(current, server));
      toast.success(t('Saved {1}', { 1: saved.name }));
    } else {
      const created = await createMcpServer(input);
      toast.success(t('Added {1}', { 1: created.name }));
    }
    await reload();
  };

  return (
    <>
      <McpServersView
        load={load}
        error={error}
        servers={servers}
        policy={policy}
        operator={operator}
        busy={busy}
        outcomes={outcomes}
        updateCheck={updateCheck}
        checking={checking}
        announcement={announcement}
        onRetry={() => void reload(true)}
        onAdd={() => setEditor({ open: true, server: null })}
        onCheckUpdates={() => void runUpdateCheck(updateFlow)}
        onUpdate={(target) => void requestPackageUpdate(target, updateFlow)}
        onEdit={(server) => setEditor({ open: true, server })}
        onRemove={(server) => {
          setRemoveTarget(server);
          setRemoveOpen(true);
        }}
        onToggle={(server) => void handleToggle(server)}
        onTest={(server) => void handleTest(server)}
        onRefresh={(server) => void handleRefresh(server)}
        onDismissReport={(server) =>
          setOutcomes((current) => {
            const next = { ...current };
            delete next[server.id];
            return next;
          })
        }
      />
      <McpServerDialog
        open={editor.open}
        onOpenChange={(open) => setEditor((current) => ({ ...current, open }))}
        policy={policy}
        server={editor.server}
        sharedWith={editor.server ? editor.server.agents ?? [] : null}
        sharedScope="all"
        title={editor.server ? t('Edit {1}', { 1: editor.server.name }) : t('Add MCP Server')}
        description={
          editor.server
            ? t('Changes apply to every agent that uses this server.')
            : t('Connect a server by its command or URL. Test the connection before you save.')
        }
        submitLabel={editor.server ? t('Save') : t('Add Server')}
        onSubmit={handleSubmit}
        onStale={() => void reload()}
      />
      <ConfirmDialog
        open={removeOpen}
        onOpenChange={setRemoveOpen}
        title={removeTarget ? t('Remove {1}?', { 1: removeTarget.name }) : t('Remove Server')}
        description={removeTarget ? removeServerDescription(removeTarget, locale, t) : undefined}
        confirmLabel={t('Remove Server')}
        destructive
        onConfirm={async () => {
          if (removeTarget) await handleRemove(removeTarget);
        }}
      />
      {majorTarget?.entry.latest && (
        <ConfirmDialog
          open={majorOpen}
          onOpenChange={setMajorOpen}
          {...majorUpdateCopy(majorTarget.server, majorTarget.entry.latest, t)}
          onConfirm={async () => {
            await runPackageUpdate(majorTarget, updateFlow);
          }}
        />
      )}
    </>
  );
}
