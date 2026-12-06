import { useLocale, useTranslation } from '@/lib/i18n';
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ChevronRight, Cloud, Cpu, RefreshCw, Server, type LucideIcon } from 'lucide-react';
import {
  fetchCloudModels,
  fetchModels,
  getServerHosts,
  isTauri,
  relaunchDesktopApp,
  setServerHost,
  type ServerHost,
} from '@/lib/api';
import {
  MODEL_PREVIEW_COUNT,
  activeModelIds,
  cloudModelNote,
  mergeAvailableModels,
  visibleModels,
  withProviderStarted,
  withModelsActive,
  type CloudCatalog,
} from '@/lib/active-models';
import {
  CLOUD_PROVIDER_OPTIONS,
  LOCAL_SERVERS,
  cloudModelLabel,
  serverKeyName,
  type CloudProviderOption,
  type LocalServer,
} from '@/lib/inference-sources';
import { describeModelHost } from '@/lib/model-location';
import { useAppStore } from '@/lib/store';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { loadServerModelList, type ModelListState } from './model-lists';
import {
  ApiKeyInput,
  FIELD_CLASS,
  Section,
  SettingRow,
  StatusText,
  Switch,
} from './controls';

/** Engines with a group of their own; any other engine's models go under Other. */
const GROUPED_ENGINES = new Set<string>(['ollama', ...LOCAL_SERVERS.map((server) => server.id)]);

/** The active models and a way back to the server's own. Shown at the top of Settings → Models. */
export function ActiveModelsRow() {
  const t = useTranslation();
  const available = useAppStore((s) => s.models);
  const activeModels = useAppStore((s) => s.settings.activeModels);
  const updateSettings = useAppStore((s) => s.updateSettings);
  const on = activeModelIds(available, activeModels);
  const count = available.filter((model) => on.has(model.id)).length;
  return (
    <SettingRow
      label={t('Active models')}
      description={activeModels === null
        ? t('Until you choose, the models the ALP server lists itself are on. Chat, agents and the model picker offer only models that are on.')
        : t.plural(count, '{1} model is on. Chat, agents and the model picker offer only models that are on.', '{1} models are on. Chat, agents and the model picker offer only models that are on.')}
    >
      <Button
        variant="outline"
        size="sm"
        disabled={activeModels === null}
        onClick={() => updateSettings({ activeModels: null })}
      >
        {t('Use Defaults')}
      </Button>
    </SettingRow>
  );
}

/**
 * One provider in a settings list: a header that shows and hides its
 * settings and models, with a summary such as "2 of 9 on". It follows
 * `defaultOpen` (open while one of its models is on) until the person opens
 * or closes it.
 */
export function ProviderGroup({
  id,
  title,
  summary,
  icon: Icon,
  defaultOpen = false,
  children,
}: {
  id: string;
  title: string;
  summary: ReactNode;
  icon: LucideIcon;
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  const [chosen, setChosen] = useState<boolean | null>(null);
  const open = chosen ?? defaultOpen;
  return (
    <div className="border-b border-line-subtle last:border-b-0">
      <h3>
        <button
          id={`${id}-toggle`}
          type="button"
          aria-expanded={open}
          aria-controls={open ? `${id}-panel` : undefined}
          onClick={() => setChosen(!open)}
          className="flex w-full cursor-pointer items-center gap-3 py-3 text-start"
        >
          <span aria-hidden="true" className="flex size-7 shrink-0 items-center justify-center rounded-lg bg-fill-2 text-fg-2">
            <Icon size={15} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block text-sm text-fg">{title}</span>
            <span className="block truncate text-xs text-fg-2">{summary}</span>
          </span>
          <ChevronRight
            size={16}
            aria-hidden="true"
            className={cn('shrink-0 text-fg-3 transition-transform motion-reduce:transition-none', open ? 'rotate-90' : 'rtl:-scale-x-100')}
          />
        </button>
      </h3>
      {open && (
        <div id={`${id}-panel`} role="region" aria-labelledby={`${id}-toggle`} className="ms-10 border-t border-line-subtle">
          {children}
        </div>
      )}
    </div>
  );
}

/** How many of a source's models are on: "2 of 9 on", or `empty` for a source without models. */
function useModelSummary(models: readonly string[], empty: string): { text: string; anyOn: boolean } {
  const t = useTranslation();
  const available = useAppStore((s) => s.models);
  const activeModels = useAppStore((s) => s.settings.activeModels);
  const on = activeModelIds(available, activeModels);
  const count = models.filter((id) => on.has(id)).length;
  return {
    text: models.length === 0 ? empty : t('{1} of {2} on', { 1: count, 2: models.length }),
    anyOn: count > 0,
  };
}

/**
 * A source's models, each with an on/off switch. Long lists show the models
 * that are on and the first few others, with a search and a way to show all.
 */
function ModelSwitchList({
  idPrefix,
  sourceName,
  models,
  label = (id) => id,
  note,
}: {
  idPrefix: string;
  sourceName: string;
  models: readonly string[];
  label?: (id: string) => string;
  note?: (id: string) => string;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const available = useAppStore((s) => s.models);
  const activeModels = useAppStore((s) => s.settings.activeModels);
  const updateSettings = useAppStore((s) => s.updateSettings);
  const [query, setQuery] = useState('');
  const [expanded, setExpanded] = useState(false);
  const on = activeModelIds(available, activeModels);
  const shown = visibleModels(models, query, locale, on, expanded);
  const hidden = query.trim() ? 0 : models.length - shown.length;
  const searchable = models.length > MODEL_PREVIEW_COUNT;

  return (
    <>
      {searchable && (
        <div className="border-b border-line-subtle py-2">
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label={t('Search {1} models', { 1: sourceName })}
            placeholder={t('Search models')}
            className={`w-full ${FIELD_CLASS}`}
          />
        </div>
      )}
      {shown.length === 0 && (
        <p className="border-b border-line-subtle py-3 text-xs text-fg-2 last:border-b-0">{t('No models match your search.')}</p>
      )}
      {shown.map((id) => {
        const controlId = `${idPrefix}-${models.indexOf(id)}`;
        const description = note?.(id) || undefined;
        return (
          <SettingRow key={id} label={label(id)} labelDir="ltr" description={description} controlId={controlId}>
            <Switch
              id={controlId}
              checked={on.has(id)}
              describedBy={description ? `${controlId}-description` : undefined}
              onCheckedChange={(next) => updateSettings({ activeModels: withModelsActive(available, activeModels, [id], next) })}
            />
          </SettingRow>
        );
      })}
      {hidden > 0 && (
        <div className="border-b border-line-subtle py-2 last:border-b-0">
          <Button variant="ghost" size="sm" onClick={() => setExpanded(true)}>
            {t.plural(hidden, 'Show {1} More Model', 'Show {1} More Models')}
          </Button>
        </div>
      )}
    </>
  );
}

/** What saving a server address did. */
type AddressStatus = { kind: 'saved' } | { kind: 'error'; message: string } | null;

/** A restart button for changes that apply when ALP starts. */
function RestartButton() {
  const t = useTranslation();
  return (
    <Button variant="secondary" size="sm" onClick={() => void relaunchDesktopApp()}>
      {t('Restart Now')}
    </Button>
  );
}

/**
 * One OpenAI-compatible server type: its address and key in the desktop app,
 * a check that lists what it serves, and the models the ALP server found on it.
 */
export function ServerGroup({
  server,
  host,
  models,
  desktop,
  onHostSaved,
}: {
  server: LocalServer;
  host: string | null;
  models: string[];
  desktop: boolean;
  onHostSaved: (engine: string, host: string | null) => void;
}) {
  const t = useTranslation();
  const gid = `settings-server-${server.id}`;
  const address = host ?? server.defaultUrl;
  const [draft, setDraft] = useState(address);
  const [status, setStatus] = useState<AddressStatus>(null);
  const [check, setCheck] = useState<ModelListState>({ kind: 'idle' });
  const request = useRef(0);
  const summary = useModelSummary(models, `${address} · ${t('No models found')}`);

  useEffect(() => { setDraft(host ?? server.defaultUrl); }, [host, server.defaultUrl]);

  const save = async () => {
    setStatus(null);
    try {
      const saved = await setServerHost(server.id, draft.trim() === server.defaultUrl ? '' : draft);
      onHostSaved(server.id, saved);
      setStatus({ kind: 'saved' });
    } catch (e: any) {
      setStatus({ kind: 'error', message: e?.message || t('Couldn’t save the server address. Check it and try again.') });
    }
  };

  const checkServer = async () => {
    const current = ++request.current;
    setCheck({ kind: 'loading' });
    const state = await loadServerModelList(t, server, draft, '');
    if (current === request.current) setCheck(state);
  };

  return (
    <ProviderGroup id={gid} title={server.name} summary={summary.text} icon={Server} defaultOpen={summary.anyOn}>
      {desktop ? (
        <>
          <SettingRow label={t('Server URL')} description={server.summary(t)} controlId={`${gid}-address`}>
            <input
              id={`${gid}-address`}
              aria-describedby={`${gid}-address-description`}
              type="text"
              inputMode="url"
              dir="ltr"
              autoCapitalize="off"
              spellCheck={false}
              value={draft}
              onChange={(e) => { setDraft(e.target.value); setStatus(null); setCheck({ kind: 'idle' }); }}
              placeholder={server.defaultUrl}
              className={`w-48 ${FIELD_CLASS}`}
            />
          </SettingRow>
          <SettingRow label={t('Server API key (optional)')} description={t('Only if your server requires one')} controlId={`${gid}-key`}>
            <ApiKeyInput
              id={`${gid}-key`}
              label={server.name}
              keyName={serverKeyName(server.id)}
              placeholder={t('Leave blank if none')}
              describedBy={`${gid}-key-description`}
            />
          </SettingRow>
          <div className="flex flex-wrap items-center justify-end gap-2 border-b border-line-subtle py-3">
            <p
              role="status"
              className={cn(
                'me-auto min-w-0 text-xs break-words',
                status?.kind === 'error' || check.kind === 'error' ? 'text-danger' : 'text-fg-2',
              )}
            >
              {status?.kind === 'saved'
                ? t('Saved. Restart ALP to use this server.')
                : status?.kind === 'error'
                  ? status.message
                  : check.kind === 'loading'
                    ? t('Loading models…')
                    : check.kind === 'error'
                      ? check.message
                      : check.kind === 'ready'
                        ? t.plural(check.models.length, 'The server offers {1} model.', 'The server offers {1} models.')
                        : ''}
            </p>
            {status?.kind === 'saved' && <RestartButton />}
            <Button variant="outline" size="sm" onClick={() => void checkServer()} disabled={check.kind === 'loading'}>
              <RefreshCw aria-hidden="true" className={cn(check.kind === 'loading' && 'animate-spin motion-reduce:animate-none')} />
              {t('Load Models')}
            </Button>
            <Button size="sm" onClick={() => void save()} disabled={draft.trim() === address}>
              {t('Save Address')}
            </Button>
          </div>
        </>
      ) : (
        <p className="border-b border-line-subtle py-3 text-xs text-fg-2">
          {t('Set its address in the server’s config file:')}{' '}
          <code dir="ltr" className="rounded bg-fill-2 px-1 py-0.5 font-mono text-xs text-fg">
            ~/.alp/config.toml [engine.{server.id}] host
          </code>
        </p>
      )}
      {models.length > 0 && <ModelSwitchList idPrefix={`${gid}-model`} sourceName={server.name} models={models} />}
    </ProviderGroup>
  );
}

/** One cloud provider: its key, then the models it offers with that key. */
export function CloudProviderGroup({
  provider,
  catalog,
  desktop,
  onKeyChange,
}: {
  provider: CloudProviderOption;
  catalog: CloudCatalog | undefined;
  desktop: boolean;
  onKeyChange: (provider: CloudProviderOption, saved: boolean) => void;
}) {
  const t = useTranslation();
  const gid = `settings-cloud-${provider.id}`;
  const keyed = !!catalog?.key_configured;
  const models = keyed ? catalog!.models : [];
  const summary = useModelSummary(models, keyed ? t('Connected') : t('No API key'));

  return (
    <ProviderGroup id={gid} title={provider.name} summary={summary.text} icon={Cloud} defaultOpen={summary.anyOn}>
      <SettingRow label={t('API key')} description={provider.summary(t)} controlId={`${gid}-key`}>
        {desktop ? (
          <ApiKeyInput
            id={`${gid}-key`}
            label={provider.name}
            keyName={provider.keyName}
            placeholder={provider.keyPlaceholder}
            describedBy={`${gid}-key-description`}
            onChange={(saved) => onKeyChange(provider, saved)}
          />
        ) : (
          <StatusText tone={keyed ? 'positive' : 'neutral'}>
            <span id={`${gid}-key`}>{keyed ? t('Connected') : t('No API key')}</span>
          </StatusText>
        )}
      </SettingRow>
      {keyed && (
        <>
          <p className="border-b border-line-subtle py-2 text-xs text-fg-2">
            {catalog!.source === 'live'
              ? t('The models {1} offers with this key.', { 1: provider.name })
              : t('{1} didn’t list its models, so these are ALP’s suggestions.', { 1: provider.name })}
          </p>
          <ModelSwitchList
            idPrefix={`${gid}-model`}
            sourceName={provider.name}
            models={models}
            label={cloudModelLabel}
            note={(id) => cloudModelNote(t, provider.name, id)}
          />
        </>
      )}
    </ProviderGroup>
  );
}

/**
 * The Local Models and Cloud Providers sections of Settings: every source
 * ALP can use at once, each with its own address or key and its models.
 */
export function ModelProviderSections() {
  const t = useTranslation();
  const desktop = isTauri();
  const available = useAppStore((s) => s.models);
  const updateSettings = useAppStore((s) => s.updateSettings);
  const [catalogs, setCatalogs] = useState<CloudCatalog[]>([]);
  const [hosts, setHosts] = useState<ServerHost[]>([]);

  // One request for each list: the catalogs shown here and the models every picker offers.
  const reload = useCallback(async (refresh = false) => {
    const [server, nextCatalogs] = await Promise.all([
      fetchModels().catch(() => null),
      fetchCloudModels(refresh).catch((): CloudCatalog[] => []),
    ]);
    setCatalogs(nextCatalogs);
    const { setModels, models: current } = useAppStore.getState();
    if (!server) return { catalogs: nextCatalogs, models: current };
    const models = mergeAvailableModels(server, nextCatalogs);
    setModels(models);
    return { catalogs: nextCatalogs, models };
  }, []);

  useEffect(() => {
    void reload();
    if (desktop) getServerHosts().then(setHosts).catch(() => {});
  }, [desktop, reload]);

  // A provider's first model turns on with its key, so the key does something right away.
  const onKeyChange = useCallback(async (provider: CloudProviderOption, saved: boolean) => {
    const { catalogs: next, models } = await reload(true);
    if (!saved) return;
    const started = withProviderStarted(
      models,
      useAppStore.getState().settings.activeModels,
      next.find((entry) => entry.id === provider.id),
    );
    if (started) updateSettings({ activeModels: started });
  }, [reload, updateSettings]);

  const onHostSaved = useCallback((engine: string, host: string | null) => {
    setHosts((current) => [...current.filter((entry) => entry.engine !== engine), { engine, host }]);
  }, []);

  const serverModels = available.filter((model) => !model.provider);
  const engineModels = (engine: string) => serverModels.filter((model) => model.engine === engine).map((model) => model.id);
  const ollamaModels = engineModels('ollama');
  const ollamaSummary = useModelSummary(ollamaModels, t('No models found'));
  const catalogIds = useMemo(
    () => new Set(catalogs.filter((catalog) => catalog.key_configured).flatMap((catalog) => catalog.models)),
    [catalogs],
  );
  // Models of engines without a group of their own (such as NIM or LiteLLM),
  // and a cloud model the server started with when no provider lists it.
  const otherModels = serverModels.filter((model) => !GROUPED_ENGINES.has(model.engine ?? '') && !catalogIds.has(model.id));
  const otherSummary = useModelSummary(otherModels.map((model) => model.id), '');

  return (
    <>
      <Section
        id="settings-local-models"
        title={t('Local Models')}
        description={t('Ollama and OpenAI-compatible servers on this computer or your network. ALP uses every server it finds when it starts.')}
      >
        <ProviderGroup id="settings-ollama" title="Ollama" summary={ollamaSummary.text} icon={Cpu} defaultOpen={ollamaSummary.anyOn}>
          {ollamaModels.length > 0 && <ModelSwitchList idPrefix="settings-ollama-model" sourceName="Ollama" models={ollamaModels} />}
          <p className="border-b border-line-subtle py-3 text-xs text-fg-2 last:border-b-0">
            {t('To add a model, run this command in your terminal:')}{' '}
            <code dir="ltr" className="rounded bg-fill-2 px-1 py-0.5 font-mono text-xs text-fg">ollama pull &lt;model-name&gt;</code>
          </p>
        </ProviderGroup>
        {LOCAL_SERVERS.map((server) => (
          <ServerGroup
            key={server.id}
            server={server}
            host={hosts.find((entry) => entry.engine === server.id)?.host ?? null}
            models={engineModels(server.id)}
            desktop={desktop}
            onHostSaved={onHostSaved}
          />
        ))}
        {otherModels.length > 0 && (
          <ProviderGroup id="settings-other-models" title={t('Other')} summary={otherSummary.text} icon={Server} defaultOpen={otherSummary.anyOn}>
            <ModelSwitchList
              idPrefix="settings-other-model"
              sourceName={t('Other')}
              models={otherModels.map((model) => model.id)}
              note={(id) => {
                const model = otherModels.find((entry) => entry.id === id);
                return model ? `${model.engine ?? ''} · ${t(describeModelHost(model.location).label)}`.replace(/^ · /, '') : '';
              }}
            />
          </ProviderGroup>
        )}
      </Section>

      <Section
        id="settings-cloud-providers"
        title={t('Cloud Providers')}
        description={`${t('Cloud models send your messages to that provider.')} ${desktop
          ? t('ALP stores these keys in your system keychain.')
          : t('In the browser, cloud keys come from the ALP server’s environment. The desktop app stores them in the system keychain.')}`}
      >
        {CLOUD_PROVIDER_OPTIONS.map((provider) => (
          <CloudProviderGroup
            key={provider.id}
            provider={provider}
            catalog={catalogs.find((catalog) => catalog.id === provider.id)}
            desktop={desktop}
            onKeyChange={(p, saved) => void onKeyChange(p, saved)}
          />
        ))}
      </Section>
    </>
  );
}
