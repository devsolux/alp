import { LocalizedText, useLocale, useTranslation } from '@/lib/i18n';
import { localeDirection, localeTag, logicalArrowKey, relativeTime, translator, type Locale, type Translate } from '@/lib/locale';
import { useEffect, useState, useCallback, useId, useRef } from 'react';
import type { KeyboardEvent as ReactKeyboardEvent, ReactNode } from 'react';
import { motion } from 'motion/react';
import { toast } from 'sonner';
import { useAppStore } from '../lib/store';
import {
  fetchManagedAgents,
  fetchAgentChannels,
  bindAgentChannel,
  unbindAgentChannel,
  createManagedAgent,
  sendblueRegisterWebhook,
  sendblueWebhookUrl,
  sendblueHealth,
  getMemoryStats,
  searchMemory,
  storeMemory,
  indexMemoryPath,
  ingestText,
  ingestFiles,
  isTauri,
} from '../lib/api';
import type { ChannelBinding, ManagedAgent, MemoryStats, MemorySearchResult } from '../lib/api';
import {
  Loader2, Brain, Search, FolderOpen, FileText, Hash, Smartphone,
  Check, ChevronDown, ChevronRight, Copy, Plus, X,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { connectorIcon } from '@/lib/connector-icons';
import { AgentsLoadError } from '@/components/agents/AgentsLoadError';
import { ExternalLink } from '@/components/ExternalLink';
import { ForwardArrow } from '@/components/ForwardArrow';
import { Page } from '@/components/Page';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { cn } from '@/lib/utils';
import { operatorRefusal } from '@/lib/operator-access';
import { OperatorRefusalText } from '@/components/operator/OperatorNotice';
import {
  UPLOAD_CARD,
  connectorSections,
  connectsWithoutCredentials,
  parseConnectorsPageTab,
  shouldAutoCreateAgent,
  syncProgress,
  tabIndexForKey,
  unifyGmail,
} from '@/components/setup/connector-ui';
import type { ConnectorCardData, ConnectorsPageTab } from '@/components/setup/connector-ui';
import { FIELD_CLASS, InlineConnectForm, LABEL_CLASS, LocalConnectButton } from '@/components/setup/ConnectorForm';
import { useOAuthRedirectUri } from '@/components/setup/useOAuthRedirectUri';
import { OAUTH_SERVER_FLOW_HINTS, SOURCE_CATALOG, connectorGroup } from '../types/connectors';
import type { ConnectRequest, ConnectorGroup, ConnectorInfo, ConnectorMeta, ConnectorTool, SyncStatus, OAuthSetupInfo } from '../types/connectors';
import {
  listConnectors,
  connectSource,
  disconnectSourceUntilComplete,
  getConnector,
  getConnectorTools,
  getSyncStatus,
  triggerSync,
  startServerOAuth,
} from '../lib/connectors-api';
import { errorText } from '@/lib/error-text';

// ---------------------------------------------------------------------------
// Shared styles and small pieces
// ---------------------------------------------------------------------------

const HINT_CLASS = 'text-callout text-fg-2';
const LINK_CLASS = 'text-tint underline underline-offset-2 hover:text-tint-hover';
const SUBPANEL_CLASS = 'rounded-lg border border-line bg-canvas p-2.5';
const CARD_CLASS = 'rounded-xl border border-line bg-elevated p-5';
const CODE_CLASS = 'rounded bg-canvas px-1 py-px font-mono text-fg';
/** A full-width header button inside a `.panel`: the panel clips overflow,
 *  so the focus outline is drawn inside the button instead of around it. */
const PANEL_HEADER_BUTTON_CLASS =
  'flex w-full items-center gap-3 px-3.5 py-3 text-start transition-colors hover:bg-fill-1 focus-visible:-outline-offset-2';

function IconTile({ icon: Icon }: { icon: LucideIcon }) {
  return (
    <span
      aria-hidden="true"
      className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-1 text-fg-2"
    >
      <Icon size={16} />
    </span>
  );
}

/** A link to a page needed for setup, such as a developer console or a sign-up page. */
function SetupLink({ href, children, className }: { href: string; children: React.ReactNode; className?: string }) {
  return <ExternalLink href={href} className={cn(LINK_CLASS, className)}>{children}</ExternalLink>;
}

/** Roving-focus tabs (WAI-ARIA tabs pattern): arrow keys, Home and End move
 *  between tabs and select them. */
function useTabs<T extends string>(ids: readonly T[], active: T, onChange: (id: T) => void, idPrefix: string) {
  const refs = useRef<Array<HTMLButtonElement | null>>([]);
  const direction = localeDirection(useLocale());
  const tabId = (id: T) => `${idPrefix}-tab-${id}`;
  const panelId = (id: T) => `${idPrefix}-panel-${id}`;
  const tabProps = (id: T, index: number) => ({
    ref: (element: HTMLButtonElement | null) => {
      refs.current[index] = element;
    },
    id: tabId(id),
    type: 'button' as const,
    role: 'tab' as const,
    'aria-selected': id === active,
    // Only the selected tab's panel is rendered, so only it is referenced.
    'aria-controls': id === active ? panelId(id) : undefined,
    tabIndex: id === active ? 0 : -1,
    onClick: () => onChange(id),
    onKeyDown: (event: ReactKeyboardEvent<HTMLButtonElement>) => {
      const next = tabIndexForKey(logicalArrowKey(event.key, direction), index, ids.length);
      if (next === null) return;
      event.preventDefault();
      onChange(ids[next]);
      refs.current[next]?.focus();
    },
  });
  const panelProps = (id: T, { focusable = true }: { focusable?: boolean } = {}) => ({
    id: panelId(id),
    role: 'tabpanel' as const,
    'aria-labelledby': tabId(id),
    tabIndex: focusable ? 0 : undefined,
  });
  return { tabProps, panelProps };
}

/** Copies text and confirms it in place and to screen readers. `what` is
 *  the translated name of the text. */
function CopyButton({ text, what, className }: { text: string; what: string; className?: string }) {
  const t = useTranslation();
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const copy = () => {
    Promise.resolve()
      .then(() => navigator.clipboard.writeText(text))
      .then(() => {
        setCopied(true);
        if (timer.current) clearTimeout(timer.current);
        timer.current = setTimeout(() => setCopied(false), 2000);
      })
      .catch(() => {
        toast.error(t('Couldn’t copy to the clipboard. Select the text and copy it instead.'));
      });
  };

  return (
    <>
      <Button
        type="button"
        variant="secondary"
        size="xs"
        onClick={copy}
        aria-label={copied ? t('Copied') : t('Copy {1}', { 1: what })}
        className={className}
      >
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        {copied ? t('Copied') : t('Copy')}
      </Button>
      <span role="status" className="sr-only">
        {copied ? t('{1} copied to the clipboard', { 1: what }) : ''}
      </span>
    </>
  );
}

// ---------------------------------------------------------------------------
// Generic fallback connect panel — for any backend connector that has no
// hardcoded SOURCE_CATALOG entry (no `steps`). Without this, expanding such
// a connector's "+ Add" card rendered nothing at all: no button, no input,
// no explanation, just an empty box (e.g. Spotify, Strava, Oura, GitHub
// Notifications, Weather, News, Hacker News and Apple Health). The Google
// connectors and the other Apple apps have catalog steps instead.
// Branches on auth_type using the same primitives the hardcoded catalog
// entries already use (InlineConnectForm, oauth start+poll).
// ---------------------------------------------------------------------------

export function GenericConnectPanel({
  connectorId,
  displayName,
  authType,
  loading,
  disabled = false,
  onConnect,
  onOAuthStart,
}: {
  connectorId: string;
  displayName: string;
  authType: string;
  loading: boolean;
  disabled?: boolean;
  onConnect: (req: ConnectRequest) => void;
  onOAuthStart: () => void;
}) {
  const t = useTranslation();
  const [oauthSetup, setOauthSetup] = useState<OAuthSetupInfo | null>(null);
  const [feedUrls, setFeedUrls] = useState('');
  const feedsId = useId();
  const feedsHintId = useId();

  useEffect(() => {
    if (authType !== 'oauth') return;
    let cancelled = false;
    getConnector(connectorId)
      .then((info) => {
        if (!cancelled) setOauthSetup(info.oauth_setup ?? null);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [connectorId, authType]);

  if (authType === 'local') {
    if (connectorId === 'news_rss') {
      const feeds = feedUrls
        .split('\n')
        .map((url) => url.trim())
        .filter(Boolean)
        .map((url) => ({ url }));
      const saveDisabled = loading || disabled || feeds.length === 0;
      return (
        <form
          className="flex flex-col gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!saveDisabled) onConnect({ config: { feeds } });
          }}
        >
          <div>
            <label htmlFor={feedsId} className={LABEL_CLASS}>{t('Feed URLs')}</label>
            <p id={feedsHintId} className={cn(HINT_CLASS, 'mb-1.5')}>{t('Add one RSS or Atom feed URL per line.')}</p>
            <textarea
              id={feedsId}
              aria-describedby={feedsHintId}
              value={feedUrls}
              onChange={(event) => setFeedUrls(event.target.value)}
              dir="ltr"
              placeholder={'https://example.com/feed.xml\nhttps://example.org/rss'}
              rows={4}
              spellCheck={false}
              className={cn(FIELD_CLASS, 'resize-y')}
            />
          </div>
          <Button type="submit" size="lg" className="w-full" disabled={saveDisabled}>
            {loading ? t('Connecting…') : t('Save Feeds')}
          </Button>
        </form>
      );
    }
    // Nothing is connected until this click: the server stores the opt-in.
    return (
      <div className="flex flex-col gap-1.5">
        <p className={HINT_CLASS}>
          {connectorGroup(connectorId) === 'apple'
            ? t('{1} reads data directly from this device. Grant access if prompted, then connect.', { 1: displayName })
            : t('{1} needs no account. Click Connect to turn it on.', { 1: displayName })}
        </p>
        <LocalConnectButton name={displayName} loading={loading} disabled={disabled} onConnect={onConnect} />
      </div>
    );
  }

  if (authType === 'token') {
    return (
      <div>
        <p className={cn(HINT_CLASS, 'mb-2.5')}>
          {t('Enter your {1} API token.', { 1: displayName })}
        </p>
        {/* Field placeholders are English sources: ConnectorFieldControl
            translates them. Only the token label needs the provider name. */}
        <InlineConnectForm
          fields={connectorId === 'weather'
            ? [
                { name: 'token', placeholder: 'OpenWeather API key', type: 'password' },
                { name: 'location', placeholder: 'City, country (for example: Boston,US)', type: 'text' },
              ]
            : [{ name: 'token', placeholder: t('{1} API token', { 1: displayName }), type: 'password' }]}
          loading={loading}
          disabled={disabled}
          onSubmit={onConnect}
        />
      </div>
    );
  }

  // auth_type === 'oauth' (default for anything else without a catalog entry)
  if (oauthSetup?.has_credentials) {
    return (
      <div className="flex flex-col gap-2.5">
        <p className={HINT_CLASS}>
          {oauthSetup.provider
            ? t('OAuth app credentials are already configured. Continue to sign in with {1}.', { 1: oauthSetup.provider })
            : t('OAuth app credentials are already configured. Continue directly to the provider sign-in.')}
        </p>
        <Button size="lg" className="w-full" onClick={onOAuthStart} disabled={loading || disabled}>
          {loading ? t('Connecting…') : t('Continue with {1}', { 1: oauthSetup.provider || displayName })}
        </Button>
      </div>
    );
  }

  return (
    <div>
      {oauthSetup && !oauthSetup.has_credentials && <OAuthSetupNotice setup={oauthSetup} />}
      <p className={cn(HINT_CLASS, 'mb-2.5')}>{t('Paste the Client ID and Client Secret from the app you created above.')}</p>
      <InlineConnectForm
        fields={[
          { name: 'email', placeholder: 'Client ID', type: 'text' },
          { name: 'password', placeholder: 'Client Secret', type: 'password' },
        ]}
        loading={loading}
        disabled={disabled}
        onSubmit={onConnect}
      />
    </div>
  );
}

/** What to set up in the provider's developer dashboard before connecting.
 *  The UI runs the server's OAuth flow, so where the provider's own hint
 *  names the CLI's redirect URI, it shows the server's instead. */
export function OAuthSetupNotice({ setup }: { setup: OAuthSetupInfo }) {
  const t = useTranslation();
  const serverFlowHint = OAUTH_SERVER_FLOW_HINTS[setup.provider];
  return (
    <div className={cn(SUBPANEL_CLASS, 'mb-2.5')}>
      <p className="mb-0.5 text-footnote font-semibold text-fg-2">{t('Setup required')}</p>
      {serverFlowHint ? (
        <>
          <p className="mb-1 text-callout text-fg">{t(serverFlowHint)}</p>
          <RedirectUriField uri={setup.redirect_uri} className="mb-1.5" />
        </>
      ) : (
        <p className="mb-1.5 text-callout text-fg">{setup.setup_hint}</p>
      )}
      <SetupLink href={setup.setup_url} className="text-footnote">
        {t('Open developer dashboard')} <ForwardArrow />
      </SetupLink>
    </div>
  );
}

/** This server's OAuth redirect URI, which the provider must allow exactly,
 *  with a button that copies it. Always left to right, and it wraps anywhere
 *  so a long address fits a narrow window. */
function RedirectUriField({ uri, className }: { uri: string; className?: string }) {
  const t = useTranslation();
  return (
    <div className={cn('flex items-center gap-2', className)}>
      <code dir="ltr" className={cn(CODE_CLASS, 'min-w-0 break-all')}>{uri}</code>
      <CopyButton text={uri} what={t('Redirect URI')} />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Upload / Paste form
// ---------------------------------------------------------------------------

const ACCEPTED_EXTENSIONS = '.txt,.md,.pdf,.docx,.csv';

const UPLOAD_TABS = [
  { id: 'paste', label: 'Paste Text' },
  { id: 'upload', label: 'Upload Files' },
] as const;
type UploadTab = (typeof UPLOAD_TABS)[number]['id'];
const UPLOAD_TAB_IDS: readonly UploadTab[] = UPLOAD_TABS.map((option) => option.id);

/** What an upload changes on the form. */
export interface UploadFormControls {
  setResult: (text: string) => void;
  setError: (text: string) => void;
  /** Empties the fields the upload sent. */
  clear: () => void;
}

/** Adds pasted text to the knowledge base. Resolves to whether it was added.
 *  Messages are in `locale`. */
export async function submitPastedText(
  title: string,
  content: string,
  form: UploadFormControls,
  locale: Locale,
): Promise<boolean> {
  const t = translator(locale);
  try {
    const data = await ingestText(title.trim(), content);
    form.setResult(t.plural(
      data.chunks_added,
      'Added {1} chunk to the knowledge base.',
      'Added {1} chunks to the knowledge base.',
    ));
    form.clear();
    return true;
  } catch (err) {
    form.setError(errorText(err, t, t('Couldn’t add the text. Check that the ALP server is running, then try again.')));
    return false;
  }
}

/** Uploads files to the knowledge base. Resolves to whether they were added.
 *  Messages are in `locale`. */
export async function submitFiles(
  files: File[],
  title: string,
  form: UploadFormControls,
  locale: Locale,
): Promise<boolean> {
  const t = translator(locale);
  try {
    const data = await ingestFiles(files, title.trim() || undefined);
    // Two counts, so the sentence is chosen by both. Like `t.plural`, a count
    // in the language's `one` category takes the singular form; any other
    // count takes the plural form.
    const plural = new Intl.PluralRules(localeTag(locale));
    const chunkOne = plural.select(data.chunks_added) === 'one';
    const fileOne = plural.select(files.length) === 'one';
    const counts = { 1: data.chunks_added, 2: files.length };
    form.setResult(chunkOne
      ? t(fileOne ? 'Added {1} chunk from {2} file.' : 'Added {1} chunk from {2} files.', counts)
      : t(fileOne ? 'Added {1} chunks from {2} file.' : 'Added {1} chunks from {2} files.', counts));
    form.clear();
    return true;
  } catch (err) {
    form.setError(errorText(
      err,
      t,
      t('Couldn’t upload the files. Check that they are .txt, .md, .pdf, .docx or .csv, then try again.'),
    ));
    return false;
  }
}

export function UploadForm({ onDone }: { onDone?: () => void }) {
  const t = useTranslation();
  const locale = useLocale();
  const [tab, setTab] = useState<UploadTab>('paste');
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  // A file input keeps its selection until it remounts, so a new key clears it.
  const [filePickerKey, setFilePickerKey] = useState(0);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState('');
  const [error, setError] = useState('');
  const baseId = useId();
  const tabs = useTabs(UPLOAD_TAB_IDS, tab, setTab, `${baseId}-upload`);

  const handlePaste = async () => {
    if (!content.trim()) return;
    setBusy(true);
    setError('');
    setResult('');
    try {
      const added = await submitPastedText(title, content, {
        setResult,
        setError,
        clear: () => {
          setTitle('');
          setContent('');
        },
      }, locale);
      if (added) onDone?.();
    } finally {
      setBusy(false);
    }
  };

  const handleUpload = async () => {
    if (files.length === 0) return;
    setBusy(true);
    setError('');
    setResult('');
    try {
      const added = await submitFiles(files, title, {
        setResult,
        setError,
        clear: () => {
          setFiles([]);
          setTitle('');
          setFilePickerKey((key) => key + 1);
        },
      }, locale);
      if (added) onDone?.();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <div
        role="tablist"
        aria-label={t('Add content')}
        className="mb-2.5 flex gap-1 rounded-lg bg-fill-1 p-0.5"
      >
        {UPLOAD_TABS.map((option, index) => {
          const active = tab === option.id;
          return (
            <button
              key={option.id}
              {...tabs.tabProps(option.id, index)}
              className={cn(
                'flex-1 rounded-md py-1.5 text-center text-callout font-semibold transition-colors',
                active ? 'bg-elevated text-fg shadow-sm' : 'text-fg-2 hover:text-fg',
              )}
            >
              {t(option.label)}
            </button>
          );
        })}
      </div>

      <div {...tabs.panelProps(tab, { focusable: false })} className="flex flex-col gap-2">
        <div>
          <label htmlFor={`${baseId}-title`} className={LABEL_CLASS}>{t('Title (optional)')}</label>
          <Input
            id={`${baseId}-title`}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </div>

        {tab === 'paste' && (
          <>
            <div>
              <label htmlFor={`${baseId}-text`} className={LABEL_CLASS}>{t('Text')}</label>
              <textarea
                id={`${baseId}-text`}
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder={t('Paste your text here…')}
                rows={6}
                className={cn(FIELD_CLASS, 'min-h-[100px] resize-y')}
              />
            </div>
            <Button size="lg" className="w-full" onClick={handlePaste} disabled={busy || !content.trim()}>
              {busy ? t('Adding…') : t('Add to Knowledge Base')}
            </Button>
          </>
        )}

        {tab === 'upload' && (
          <>
            <div>
              <label htmlFor={`${baseId}-files`} className={LABEL_CLASS}>{t('Files')}</label>
              <Input
                key={filePickerKey}
                id={`${baseId}-files`}
                type="file"
                multiple
                accept={ACCEPTED_EXTENSIONS}
                aria-describedby={`${baseId}-files-hint`}
                onChange={(e) => {
                  const selected = Array.from(e.target.files || []);
                  setFiles(selected);
                }}
                className="h-auto py-1"
              />
              <p id={`${baseId}-files-hint`} className="mt-1 text-footnote text-fg-3">
                {t('.txt, .md, .pdf, .docx or .csv')}
              </p>
            </div>
            {files.length > 0 && (
              <p className="text-footnote text-fg-2">
                {files.map((f) => f.name).join(', ')}
              </p>
            )}
            <Button size="lg" className="w-full" onClick={handleUpload} disabled={busy || files.length === 0}>
              {busy ? t('Uploading…') : t('Upload & Index')}
            </Button>
          </>
        )}

        <div role="status">
          {result && <p className="text-callout text-positive">{result}</p>}
        </div>
        {error && (
          <p role="alert" className="text-callout text-danger">
            {error}
          </p>
        )}
      </div>
    </div>
  );
}

const ConnectorIcon = ({ id }: { id: string }) => <IconTile icon={connectorIcon(id)} />;

// The Gmail card unifies the OAuth (`gmail`) and IMAP (`gmail_imap`) backend
// connectors — both should resolve to the gmail_imap catalog entry so the
// connected card shows the same name, unit label, and troubleshooting tips
// regardless of which underlying flow the user picked.
function metaFor(connectorId: string) {
  const id = connectorId === 'gmail' ? 'gmail_imap' : connectorId;
  return SOURCE_CATALOG.find((s) => s.connector_id === id);
}

// Advanced OAuth disclosure for the unified Gmail card. Hidden by default;
// expands to a Client ID + Client Secret form that POSTs to the OAuth
// `gmail` backend connector. Lives here rather than in SOURCE_CATALOG
// because the Gmail card is the only one with a dual-flow shape.
function GmailOAuthAdvanced({
  loading,
  disabled = false,
  onConnect,
}: {
  loading: boolean;
  disabled?: boolean;
  onConnect: (req: ConnectRequest) => void;
}) {
  const t = useTranslation();
  const [open, setOpen] = useState(false);
  const regionId = useId();
  // Asks the server only once the disclosure is open.
  const redirectUri = useOAuthRedirectUri('gmail', open);
  return (
    <div className="mt-3">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        disabled={disabled}
        aria-expanded={open}
        aria-controls={open ? regionId : undefined}
        className="inline-flex items-center gap-1 rounded text-footnote text-fg-2 underline underline-offset-2 hover:text-fg disabled:cursor-default disabled:opacity-50"
      >
        <ChevronRight
          aria-hidden="true"
          size={12}
          className={cn('transition-transform', open ? 'rotate-90' : 'rtl:-scale-x-100')}
        />
        {t('Advanced: Connect with Google OAuth')}
      </button>
      {open && (
        <div id={regionId} className={cn(SUBPANEL_CLASS, 'mt-2')}>
          <GmailOAuthSetup redirectUri={redirectUri} loading={loading} disabled={disabled} onConnect={onConnect} />
        </div>
      )}
    </div>
  );
}

/** What the Gmail OAuth disclosure asks for: a "Web application" client
 *  that allows this server's Google redirect URI (shown once it is known; the
 *  same on every Google card) and is marked for AI agents, as Gmail's MCP
 *  server requires. */
export function GmailOAuthSetup({
  redirectUri,
  loading,
  disabled = false,
  onConnect,
}: {
  redirectUri: string | null;
  loading: boolean;
  disabled?: boolean;
  onConnect: (req: ConnectRequest) => void;
}) {
  const t = useTranslation();
  return (
    <>
      <p className="mb-2 text-footnote text-fg-2">
        <LocalizedText
          message={'For developers with an existing Google Cloud project. Enable the Gmail API and the Gmail MCP API, and create a "Web application" OAuth client at {credentials}: add the redirect URI shown here and select "Use this client for an AI-powered agent". Then paste the Client ID and Client Secret below.'}
          slots={{
            credentials: <SetupLink href="https://console.cloud.google.com/apis/credentials">{t('Google Cloud Credentials')}</SetupLink>,
          }}
        />
      </p>
      {redirectUri && <RedirectUriField uri={redirectUri} className="mb-2" />}
      <InlineConnectForm
        fields={[
          { name: 'email', placeholder: 'Client ID', type: 'text' },
          { name: 'password', placeholder: 'Client Secret', type: 'password' },
        ]}
        loading={loading}
        disabled={disabled}
        onSubmit={onConnect}
      />
    </>
  );
}

/** Numbered setup steps from a catalog entry. */
function SetupSteps({ connectorId, steps }: { connectorId: string; steps: NonNullable<ConnectorMeta['steps']> }) {
  const redirectUri = useOAuthRedirectUri(connectorId, steps.some((step) => step.redirectUri));
  return <SetupStepList steps={steps} redirectUri={redirectUri} />;
}

/** Numbered setup steps. A step marked `redirectUri` shows this server's
 *  OAuth callback, which the provider must allow, once it is known. */
export function SetupStepList({
  steps,
  redirectUri,
}: {
  steps: NonNullable<ConnectorMeta['steps']>;
  redirectUri: string | null;
}) {
  const t = useTranslation();
  return (
    <ol className="mb-2 flex flex-col gap-2">
      {steps.map((step, i) => {
        const showUri = Boolean(step.redirectUri && redirectUri);
        return (
          <li key={i} className={SUBPANEL_CLASS}>
            <p className="mb-0.5 text-footnote font-semibold text-fg-3">{t('Step {1}', { 1: i + 1 })}</p>
            <p className={cn('text-callout text-fg', (step.url || showUri) && 'mb-1')}>{t(step.label)}</p>
            {showUri && redirectUri && (
              <RedirectUriField uri={redirectUri} className={step.url ? 'mb-1' : undefined} />
            )}
            {step.url && (
              <SetupLink href={step.url} className="text-footnote">
                {/* Some catalog labels already end in an arrow. */}
                {t((step.urlLabel || 'Open').replace(/\s*→\s*$/, ''))} <ForwardArrow />
              </SetupLink>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/** Where a connection attempt is. Empty when none is in progress. */
type ConnectStage =
  | ''
  | 'connecting'
  | 'signing-in'
  | 'connected'
  | 'connected-tools'
  | 'authenticating'
  | 'waiting'
  | 'syncing';

/** What the person reads for each connection stage. */
export function connectStageText(stage: ConnectStage, t: Translate): string {
  switch (stage) {
    case 'connecting': return t('Connecting…');
    case 'signing-in': return t('Opening the sign-in page…');
    case 'connected': return t('Connected. Starting the first sync…');
    case 'connected-tools': return t('Connected. Agents can use its tools now.');
    case 'authenticating': return t('Authenticating…');
    case 'waiting': return t('Waiting for the connection…');
    case 'syncing': return t('Syncing data…');
    case '': return '';
  }
}

/** Connection progress. The live region stays mounted so the first stage is
 *  announced too. The bar is a staged estimate, so it is hidden from
 *  assistive technology; the stage text carries the meaning. */
function ConnectProgress({ stage, showBar }: { stage: ConnectStage; showBar: boolean }) {
  const t = useTranslation();
  return (
    <div role="status" className={stage ? 'mt-2' : undefined}>
      {stage && (
        <>
          <p className="flex items-center gap-1.5 text-callout text-fg-2">
            <Loader2 aria-hidden="true" size={12} className="animate-spin text-tint" />
            {connectStageText(stage, t)}
          </p>
          {showBar && (
            <div aria-hidden="true" className="mt-1.5 h-[3px] overflow-hidden rounded-full bg-fill-2">
              <div
                className="h-full rounded-full bg-tint transition-[width] duration-500"
                style={{
                  width: stage === 'syncing' || stage === 'connected-tools' ? '75%' : stage === 'connected' ? '50%' : '25%',
                }}
              />
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Connectors section
// ---------------------------------------------------------------------------

/** Render how far back the corpus extends, given the oldest indexed
 *  item's timestamp. Returns null when there isn't enough data yet. */
function formatBacklogRange(t: Translate, iso: string | null | undefined): string | null {
  if (!iso) return null;
  const timestamp = Date.parse(iso);
  if (Number.isNaN(timestamp)) return null;
  const days = (Date.now() - timestamp) / 86400_000;
  if (days < 7) return t('past few days');
  if (days < 30) return t('past month');
  if (days < 90) return t('past 3 months');
  if (days < 365) return t('past year');
  const years = Math.round(days / 365);
  return years === 1 ? t('past year') : t('past {1} years', { 1: years });
}

export function SyncStatusDisplay({
  chunks,
  sync,
  unitLabel,
  connectorId,
  sourceName,
  disabled = false,
  onSyncTriggered,
}: {
  chunks: number;
  sync: SyncStatus | undefined;
  unitLabel: string;
  connectorId: string;
  /** Names the connector in the sync button's accessible name ("Sync Now
   *  for Gmail"), so several cards on one page stay distinguishable. */
  sourceName?: string;
  disabled?: boolean;
  onSyncTriggered: () => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const [syncing, setSyncing] = useState(false);
  const [syncError, setSyncError] = useState('');

  const handleSync = async () => {
    if (disabled || sync?.state === 'stopping') return;
    setSyncing(true);
    setSyncError('');
    try {
      await triggerSync(connectorId);
      onSyncTriggered();
    } catch (err: any) {
      setSyncError(errorText(err, t, t('Couldn’t start the sync. Check that the ALP server is running, then try again.')));
    } finally {
      setSyncing(false);
    }
  };

  // Sync buttons show a short label; their accessible names add the connector.
  const syncNowName = sourceName
    ? t(syncing ? 'Syncing {1}…' : 'Sync Now for {1}', { 1: sourceName })
    : undefined;

  // Disconnect cleanup only begins after the active sync worker exits. Keep
  // every competing lifecycle action unavailable while the backend reports
  // this transitional state; the disconnect handler retries automatically.
  if (sync?.state === 'stopping') {
    return (
      <div role="status" className="mt-0.5">
        <p className="mb-1 text-callout text-caution">{t('Disconnect pending — waiting for the active sync to stop.')}</p>
        <p className="text-footnote text-fg-3">{t('Indexed data will be cleaned up before this connector disconnects.')}</p>
      </div>
    );
  }

  // Error state. It arrives from background polling, so it is announced
  // politely rather than interrupting whatever the person is doing.
  if (sync?.error) {
    return (
      <div className="mt-0.5">
        <p role="status" className="mb-1.5 text-callout text-danger">
          {/* Otherwise the sync may have read all but one part, such as a feed that is down. */}
          {t(sync.state === 'error' ? 'Sync failed: {1}' : 'Last sync: {1}', { 1: sync.error })}
        </p>
        <Button
          size="xs"
          onClick={handleSync}
          disabled={syncing || disabled}
          aria-label={sourceName
            ? t(syncing ? 'Retrying Sync for {1}…' : 'Retry Sync for {1}', { 1: sourceName })
            : undefined}
        >
          {syncing ? t('Retrying…') : t('Retry Sync')}
        </Button>
      </div>
    );
  }

  // Treat the SyncEngine's checkpointed items_synced as the source of
  // truth for "total indexed" — `chunks` from listConnectors counts
  // embedding chunks (often != source items) and the checkpoint is what
  // both the syncing and idle branches need to display consistently.
  const totalIndexed = sync?.items_synced ?? chunks;
  const itemsTotal = sync?.items_total ?? 0;
  const backlogRange = formatBacklogRange(t, sync?.oldest_item_date);
  // "Complete inbox" — the user has indexed everything reachable. Only
  // surface this label when idle (during a sync we always show how far
  // back we've gotten so far).
  const isComplete =
    totalIndexed > 0 && itemsTotal > 0 && totalIndexed >= itemsTotal;

  // Actively syncing — status line, a determinate bar when the total is
  // known, and a reassurance line.
  if (sync?.state === 'syncing' || syncing) {
    const rangeLabel = backlogRange ?? t('building corpus');
    const progress = syncProgress(totalIndexed, itemsTotal);
    return (
      <div className="mt-0.5">
        <p className="mb-1 text-footnote text-fg-2">
          <LocalizedText
            message="Indexed {1} {2}"
            slots={{
              1: (
                <span key={totalIndexed} className="sync-bump font-medium text-fg tabular-nums">
                  {totalIndexed.toLocaleString(localeTag(locale))}
                </span>
              ),
              2: <span className="font-medium text-fg">{t(unitLabel)}</span>,
            }}
          />{' '}
          <span className="text-fg-3">({rangeLabel})</span>{' '}
          <span className="text-fg-3">{t('· Still indexing…')}</span>
        </p>
        {progress && (
          <div
            role="progressbar"
            aria-label={sourceName ? t('{1} sync progress', { 1: sourceName }) : t('Sync progress')}
            aria-valuemin={0}
            aria-valuemax={progress.max}
            aria-valuenow={progress.value}
            aria-valuetext={t('{1} of {2} {3}', { 1: progress.value, 2: progress.max, 3: t(unitLabel) })}
            className="mb-1 h-1 max-w-xs overflow-hidden rounded-full bg-fill-2"
          >
            <div
              className="h-full rounded-full bg-tint transition-[width] duration-500"
              style={{ width: `${progress.percent}%` }}
            />
          </div>
        )}
        <p className="text-footnote text-fg-3">
          {t('Deep Research is available. Results improve as more data is indexed.')}
        </p>
      </div>
    );
  }

  // Idle — already has indexed items: show the corpus size + range or
  // "complete inbox" label, plus how long ago we last refreshed it.
  if (totalIndexed > 0) {
    const lastSync = Date.parse(sync?.last_sync ?? '');
    const lastSyncLabel = Number.isFinite(lastSync) ? relativeTime(lastSync, locale) : null;
    const rangeLabel = isComplete
      ? t('complete inbox')
      : backlogRange;
    return (
      <div className="mt-0.5">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <p className="text-callout text-positive">{t('Indexed {1} {2}', { 1: totalIndexed, 2: t(unitLabel) })}
            {rangeLabel && (
              <span className="text-fg-3">{' '}({rangeLabel})</span>
            )}
            {lastSyncLabel && (
              <span className="text-fg-3">{' · '}{t('Last synced {1}', { 1: lastSyncLabel })}</span>
            )}
          </p>
          <Button variant="outline" size="xs" onClick={handleSync} disabled={syncing || disabled} aria-label={syncNowName}>
            {syncing ? t('Syncing…') : t('Sync Now')}
          </Button>
        </div>
        {syncError && (
          <p role="alert" className="mt-1 text-footnote text-danger">
            {syncError}
          </p>
        )}
      </div>
    );
  }

  // Connected but nothing ever ingested. Mirror the original copy.
  const hasSynced = sync?.last_sync != null;
  return (
    <div className="mt-0.5">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <p className="text-callout text-fg-3">
          {hasSynced
            ? t('Synced — no {1} found', { 1: t(unitLabel) })
            : t('Connected — not synced yet')}
        </p>
        <Button variant="outline" size="xs" onClick={handleSync} disabled={syncing || disabled} aria-label={syncNowName}>
          {syncing ? t('Syncing…') : t('Sync Now')}
        </Button>
      </div>
      {hasSynced && connectorId === 'slack' && (
        <p className="mt-1 text-footnote text-fg-3">
          {t('Tip: invite the bot to channels with /invite @ALP, then sync again.')}
        </p>
      )}
      {syncError && (
        <p role="alert" className="mt-1 text-footnote text-danger">
          {syncError}
        </p>
      )}
    </div>
  );
}

/** How each Gmail connector signs in. Both index into the one `gmail` source. */
const GMAIL_SIGN_IN: Record<string, { partner: string; method: string }> = {
  gmail: { partner: 'gmail_imap', method: 'Google OAuth' },
  gmail_imap: { partner: 'gmail', method: 'an app password' },
};

/** What the disconnect confirmation promises. The server clears the saved
 *  credentials and purges the indexed content, except content that another
 *  connected connector also owns (connectors_router.py). Gmail OAuth and
 *  Gmail IMAP share their source, so while the other one is connected the
 *  mail stays. `connectedIds` lists every connected backend connector,
 *  including the Gmail one the page folds into a single card. A tools-only
 *  connector (`syncs` false) indexed nothing; agents only lose its tools.
 *  A `local` connector (an Apple app, iMessage, Hacker News) keeps no
 *  credential: disconnecting removes the opt-in and ALP's indexed copy. */
export function disconnectDescription(
  connectorId: string,
  name: string,
  unit: string,
  connectedIds: readonly string[],
  t: Translate = translator('en'),
  { syncs = true, local = false }: { syncs?: boolean; local?: boolean } = {},
): string {
  if (!syncs) {
    return t(
      'ALP deletes the saved {1} connection, and agents can no longer use its tools. Nothing changes in {2} itself.',
      { 1: name, 2: name },
    );
  }
  if (local) {
    return t(
      'ALP turns off the agent tools of {1} and deletes the copy of the {2} it indexed. The data in {3} itself stays as it is. You can connect again later, but indexing starts over.',
      { 1: name, 2: t(unit), 3: name },
    );
  }
  const gmail = GMAIL_SIGN_IN[connectorId];
  if (gmail && connectedIds.includes(gmail.partner)) {
    const kept = GMAIL_SIGN_IN[gmail.partner].method;
    return t(
      'ALP removes the saved {1} connection that uses {2}. {3} stays connected with {4}, so the {5} ALP indexed stay. To delete them, disconnect {6} again. Nothing changes in {7} itself.',
      { 1: name, 2: t(gmail.method), 3: name, 4: t(kept), 5: t(unit), 6: name, 7: name },
    );
  }
  return t(
    'ALP deletes the {1} it indexed from {2}, and its saved connection details. Nothing changes in {3} itself. You can connect again later, but indexing starts over.',
    { 1: t(unit), 2: name, 3: name },
  );
}

/** A connector from the server list, as the Connectors tab keeps it. */
function connectorCardData(c: ConnectorInfo): ConnectorCardData {
  return {
    connector_id: c.connector_id,
    display_name: c.display_name,
    connected: c.connected,
    chunks: c.chunks ?? 0,
    auth_type: c.auth_type,
    syncs: c.syncs,
  };
}

/** Where a connector's tool list is. */
export type ConnectorToolsLoad =
  | { state: 'idle' }
  | { state: 'loading' }
  | { state: 'error' }
  | { state: 'ready'; tools: ConnectorTool[] };

/** The label of the Agent tools disclosure: the count once it is known. */
export function agentToolsLabel(load: ConnectorToolsLoad, t: Translate): string {
  return load.state === 'ready' ? t('Agent tools · {1}', { 1: load.tools.length }) : t('Agent tools');
}

/** The tools agents get from a connected connector, behind a disclosure.
 *  `describedBy` names the connector, so each card's button is distinct. */
export function ConnectorToolsPanel({
  open,
  load,
  describedBy,
  onToggle,
  onRetry,
}: {
  open: boolean;
  load: ConnectorToolsLoad;
  describedBy?: string;
  onToggle: () => void;
  onRetry: () => void;
}) {
  const t = useTranslation();
  const regionId = useId();
  return (
    <div className="mt-1.5">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={open ? regionId : undefined}
        aria-describedby={describedBy}
        onClick={onToggle}
        className="inline-flex min-h-6 items-center gap-1 rounded text-footnote font-medium text-fg-2 hover:text-fg"
      >
        <ChevronRight
          aria-hidden="true"
          size={12}
          className={cn('transition-transform motion-reduce:transition-none', open ? 'rotate-90' : 'rtl:-scale-x-100')}
        />
        {agentToolsLabel(load, t)}
      </button>
      {open && (
        <div id={regionId} className="mt-1">
          {(load.state === 'loading' || load.state === 'idle') && (
            <p role="status" className="flex items-center gap-1.5 text-footnote text-fg-2">
              <Loader2 aria-hidden="true" size={12} className="animate-spin text-tint" />
              {t('Loading tools…')}
            </p>
          )}
          {load.state === 'error' && (
            <div role="alert" className="flex flex-wrap items-center gap-2">
              <p className="text-footnote text-danger">
                {t('Couldn’t load the tools. Check that the ALP server is running, then try again.')}
              </p>
              <Button variant="outline" size="xs" onClick={onRetry}>{t('Try Again')}</Button>
            </div>
          )}
          {load.state === 'ready' && load.tools.length === 0 && (
            <p className="text-footnote text-fg-2">{t('This connector gives agents no tools right now.')}</p>
          )}
          {load.state === 'ready' && load.tools.length > 0 && (
            <ul className={cn(SUBPANEL_CLASS, 'flex flex-col gap-2')}>
              {load.tools.map((tool) => (
                <li key={tool.name} className="min-w-0">
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                    <code dir="ltr" className="break-all font-mono text-footnote text-fg">{tool.name}</code>
                    <span
                      className={cn(
                        'rounded px-1.5 py-px text-footnote font-medium',
                        tool.writes ? 'bg-caution/10 text-caution' : 'bg-fill-2 text-fg-2',
                      )}
                    >
                      {tool.writes ? t('Changes data') : t('Reads')}
                    </span>
                  </div>
                  {tool.description && (
                    <p dir="auto" className="mt-0.5 line-clamp-2 text-footnote text-fg-2">{tool.description}</p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** The Agent tools disclosure of a connected card. It asks the server for
 *  the tools the first time it opens, since listing them can reach the
 *  service. */
function ConnectorToolsDisclosure({ connectorId, describedBy }: { connectorId: string; describedBy?: string }) {
  const [open, setOpen] = useState(false);
  const [load, setLoad] = useState<ConnectorToolsLoad>({ state: 'idle' });
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const fetchTools = () => {
    setLoad({ state: 'loading' });
    getConnectorTools(connectorId)
      .then((tools) => {
        if (live.current) setLoad({ state: 'ready', tools });
      })
      .catch(() => {
        if (live.current) setLoad({ state: 'error' });
      });
  };

  return (
    <ConnectorToolsPanel
      open={open}
      load={load}
      describedBy={describedBy}
      onToggle={() => {
        const next = !open;
        setOpen(next);
        if (next && (load.state === 'idle' || load.state === 'error')) fetchTools();
      }}
      onRetry={fetchTools}
    />
  );
}

/** What a section says when this ALP server offers none of its connectors. */
function emptySectionText(group: ConnectorGroup, t: Translate): string {
  switch (group) {
    case 'google': return t('This ALP server offers no Google connectors.');
    case 'apple': return t('This ALP server offers no Apple connectors.');
    case 'external': return t('This ALP server offers no other connectors.');
  }
}

/**
 * Why a connector couldn’t be connected. Choosing a folder needs the operator:
 * a request refused for want of it gets the sign-in line with its link.
 */
export function connectErrorContent(id: string, err: unknown, t: Translate): ReactNode {
  const refusal = operatorRefusal(err);
  if (refusal) return <OperatorRefusalText refusal={refusal} />;
  const message = err instanceof Error ? err.message : '';
  if (id === 'gmail_imap' && (message.includes('auth') || message.includes('credentials') || message.includes('LOGIN'))) {
    return t('Gmail didn’t accept the sign-in. Use a 16-character app password, not your regular Gmail password.');
  }
  return errorText(err, t, t('Couldn’t connect. Check the details you entered, then try again.'));
}

function ConnectorsSection() {
  const t = useTranslation();
  const locale = useLocale();
  const cachedConnectors = useAppStore((s) => s.cachedConnectors);
  const setCachedConnectors = useAppStore((s) => s.setCachedConnectors);
  const connectors = cachedConnectors ?? [];
  const isFirstLoad = cachedConnectors === null;
  const [syncStatuses, setSyncStatuses] = useState<Record<string, SyncStatus>>({});
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [disconnectingId, setDisconnectingId] = useState<string | null>(null);
  const [disconnectError, setDisconnectError] = useState<{ id: string; message: string } | null>(null);
  const disconnectAbortRef = useRef<AbortController | null>(null);
  // The connector a disconnect confirmation is open for. Kept after the
  // dialog closes so its text does not change during the closing animation.
  const [disconnectTarget, setDisconnectTarget] = useState<{ id: string; name: string; description: string } | null>(null);
  const [confirmDisconnectOpen, setConfirmDisconnectOpen] = useState(false);
  const baseId = useId();

  const loadConnectors = useCallback(async () => {
    try {
      const list = await listConnectors();
      setCachedConnectors(list.map(connectorCardData));
    } catch {
      // The periodic refresh will try again.
    }
  }, [setCachedConnectors]);

  // Poll the sync status of connected connectors that sync. A tools-only
  // connector has no sync endpoints to ask.
  const loadSyncStatuses = useCallback(async () => {
    const syncing = connectors.filter((c) => c.connected && c.syncs);
    const statuses: Record<string, SyncStatus> = {};
    await Promise.all(
      syncing.map(async (c) => {
        try {
          statuses[c.connector_id] = await getSyncStatus(c.connector_id);
        } catch { /* */ }
      }),
    );
    setSyncStatuses((prev) => ({ ...prev, ...statuses }));
  }, [connectors]);

  useEffect(() => {
    void loadConnectors();
    const interval = setInterval(() => void loadConnectors(), 10000);
    return () => clearInterval(interval);
  }, [loadConnectors]);

  useEffect(() => {
    if (connectors.some((c) => c.connected && c.syncs)) {
      loadSyncStatuses();
      const interval = setInterval(loadSyncStatuses, 5000);
      return () => clearInterval(interval);
    }
  }, [connectors, loadSyncStatuses]);

  const [connectingId, setConnectingId] = useState<string | null>(null);
  const [connectStage, setConnectStage] = useState<ConnectStage>('');
  // A sentence, or the operator sign-in line when the server refused the folder.
  const [connectError, setConnectError] = useState<ReactNode>('');

  useEffect(() => () => disconnectAbortRef.current?.abort(), []);

  const handleDisconnect = async (id: string) => {
    if (disconnectAbortRef.current || loading) return;
    const controller = new AbortController();
    disconnectAbortRef.current = controller;
    setDisconnectingId(id);
    setDisconnectError(null);
    try {
      await disconnectSourceUntilComplete(id, {
        signal: controller.signal,
        onPending: () => {
          setSyncStatuses((prev) => {
            const current = prev[id];
            return {
              ...prev,
              [id]: {
                state: 'stopping',
                items_synced: current?.items_synced ?? 0,
                items_total: current?.items_total ?? 0,
                new_items_synced: current?.new_items_synced ?? null,
                oldest_item_date: current?.oldest_item_date ?? null,
                last_sync: current?.last_sync ?? null,
                error: null,
              },
            };
          });
        },
      });
      setSyncStatuses((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
      await loadConnectors();
    } catch (err) {
      if (!(err instanceof DOMException && err.name === 'AbortError')) {
        setDisconnectError({
          id,
          message: errorText(err, t, t('Check that the ALP server is running, then try again.')),
        });
      }
    } finally {
      if (disconnectAbortRef.current === controller) {
        disconnectAbortRef.current = null;
        setDisconnectingId(null);
      }
    }
  };

  const handleConnect = async (id: string, req: ConnectRequest | null) => {
    if (loading || disconnectAbortRef.current) return;
    // A tools-only connector has nothing to sync once it is connected.
    const syncs = connectors.find((c) => c.connector_id === id)?.syncs !== false;
    setLoading(true);
    setConnectingId(id);
    setConnectStage('connecting');
    setConnectError('');
    try {
      const resp = req === null ? null : await connectSource(id, req);

      // OAuth connectors (the Google cards, Outlook): pasting a Client ID /
      // Secret only registers the app credentials. The backend returns
      // `oauth_required` with the path to the in-process consent flow, which
      // is the only path that actually mints an access token. Open it now and
      // wait for the callback to flip the connector to connected. Without
      // this the connector would stay "pending" forever (#512).
      if (req === null || resp?.status === 'oauth_required') {
        setConnectStage('signing-in');
        await startServerOAuth(id, resp?.oauth_start);
      }

      setConnectStage(syncs ? 'connected' : 'connected-tools');

      // Wait for the connector to show as connected
      for (let i = 0; i < 20; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        const updated = await listConnectors();
        const target = updated.find((c) => c.connector_id === id);
        if (target?.connected) {
          setCachedConnectors(updated.map(connectorCardData));
          break;
        }
        setConnectStage(i < 5 ? 'authenticating' : 'waiting');
      }

      if (syncs) {
        setConnectStage('syncing');
        try {
          await triggerSync(id);
        } catch { /* sync may already be running */ }
      } else {
        setConnectStage('connected-tools');
      }

      // Close the form after a brief moment
      await new Promise((r) => setTimeout(r, 1500));
      setExpandedId(null);
      loadConnectors();
      loadSyncStatuses();
    } catch (err) {
      setConnectError(connectErrorContent(id, err, t));
      setConnectStage('');
    } finally {
      setLoading(false);
      setConnectingId(null);
      setConnectStage('');
    }
  };

  const sections = connectorSections(unifyGmail(connectors), UPLOAD_CARD, locale);
  const connectedIds = connectors.filter((x) => x.connected).map((x) => x.connector_id);
  const connectorActionsBusy = loading || disconnectingId !== null;

  if (isFirstLoad) {
    return (
      <div className="flex flex-col gap-5">
        <section aria-busy="true">
          <p role="status" className="panel-label mb-2">{t('Loading connectors…')}</p>
          <div aria-hidden="true" className="flex flex-col gap-2">
            {[0, 1, 2, 3].map((i) => (
              <div
                key={i}
                className="panel data-skeleton h-[60px]"
                style={{ opacity: 0.6 - i * 0.08 }}
              />
            ))}
          </div>
        </section>
      </div>
    );
  }

  const connectedCard = (c: ConnectorCardData) => {
    const meta = metaFor(c.connector_id);
    const name = t(meta?.display_name ?? c.display_name);
    const unit = meta?.unitLabel || 'items';
    const sync = c.syncs ? syncStatuses[c.connector_id] : undefined;
    const hasError = !!sync?.error;
    const isStopping = sync?.state === 'stopping';
    const nameId = `${baseId}-name-${c.connector_id}`;
    return (
      <li
        key={c.connector_id}
        className={cn('flex items-start gap-3.5 px-4 py-3.5', hasError && 'bg-danger/5')}
      >
        <ConnectorIcon id={c.connector_id} />
        <div className="min-w-0 flex-1">
          <h3 id={nameId} className="text-sm font-semibold text-fg">{name}</h3>
          {c.syncs ? (
            <SyncStatusDisplay
              chunks={c.chunks}
              sync={sync}
              unitLabel={unit}
              connectorId={c.connector_id}
              sourceName={name}
              disabled={connectorActionsBusy}
              onSyncTriggered={loadConnectors}
            />
          ) : (
            <p className="mt-0.5 text-callout text-positive">{t('Agents can use its tools')}</p>
          )}
          <ConnectorToolsDisclosure connectorId={c.connector_id} describedBy={nameId} />
          {disconnectError?.id === c.connector_id && (
            <p role="alert" className="mt-1 text-footnote text-danger">{t('Couldn’t disconnect {1}.', { 1: name })} {disconnectError.message}
            </p>
          )}
        </div>
        <Button
          variant="outline"
          size="sm"
          disabled={connectorActionsBusy}
          aria-label={disconnectingId === c.connector_id
            ? isStopping ? t('Cleaning Up {1}…', { 1: name }) : t('Disconnecting {1}…', { 1: name })
            : isStopping ? t('Finish Disconnecting {1}', { 1: name }) : t('Disconnect {1}', { 1: name })}
          onClick={() => {
            // A pending disconnect was already confirmed; finishing it
            // only retries the cleanup.
            if (isStopping) {
              void handleDisconnect(c.connector_id);
              return;
            }
            setDisconnectTarget({
              id: c.connector_id,
              name,
              description: disconnectDescription(c.connector_id, name, unit, connectedIds, t, {
                syncs: c.syncs,
                local: c.auth_type === 'local',
              }),
            });
            setConfirmDisconnectOpen(true);
          }}
        >
          {disconnectingId === c.connector_id
            ? isStopping ? t('Cleaning Up…') : t('Disconnecting…')
            : isStopping ? t('Finish Disconnect') : t('Disconnect')}
        </Button>
      </li>
    );
  };

  const availableCard = (c: ConnectorCardData) => {
    const meta = metaFor(c.connector_id);
    const name = t(meta?.display_name ?? c.display_name);
    const isExpanded = expandedId === c.connector_id;
    const setupPanelId = `${baseId}-setup-${c.connector_id}`;
    const isConnectingThis = connectingId === c.connector_id;
    const showConnectError = !!connectError && connectingId === null && expandedId === c.connector_id;

    return (
      <li
        key={c.connector_id}
        className={cn(isExpanded && 'col-span-full')}
      >
        <button
          type="button"
          aria-expanded={isExpanded}
          aria-controls={isExpanded ? setupPanelId : undefined}
          onClick={() => setExpandedId(isExpanded ? null : c.connector_id)}
          className={PANEL_HEADER_BUTTON_CLASS}
        >
          <ConnectorIcon id={c.connector_id} />
          <span className="min-w-0 flex-1">
            <span className="block text-sm font-semibold text-fg">{name}</span>
            <span className="mt-0.5 block text-footnote text-fg-3">
              {t(meta?.description ?? 'Not connected')}
            </span>
          </span>
          <span aria-hidden="true" className="flex shrink-0 items-center gap-1 text-callout font-medium text-fg-2">
            {isExpanded ? <X size={14} /> : <Plus size={14} />}
            {isExpanded ? t('Close') : t('Add')}
          </span>
        </button>

        {isExpanded && c.connector_id === UPLOAD_CARD.connector_id && (
          <div id={setupPanelId} className="border-t border-line p-3">
            <p className={cn(HINT_CLASS, 'mb-2.5')}>
              {t('Paste text or upload files (.txt, .md, .pdf, .docx, .csv) to add them to your knowledge base.')}
            </p>
            <UploadForm onDone={loadConnectors} />
          </div>
        )}

        {isExpanded && c.connector_id !== UPLOAD_CARD.connector_id && meta?.steps && (
          <div id={setupPanelId} className="border-t border-line p-3">
            <SetupSteps connectorId={c.connector_id} steps={meta.steps} />
            {meta?.inputFields && (
              <InlineConnectForm
                fields={meta.inputFields}
                loading={loading && connectingId === c.connector_id}
                disabled={connectorActionsBusy}
                onSubmit={(req) => handleConnect(c.connector_id, req)}
              />
            )}
            {connectsWithoutCredentials(c.connector_id, c.auth_type, meta) && (
              <LocalConnectButton
                name={name}
                loading={loading && connectingId === c.connector_id}
                disabled={connectorActionsBusy}
                onConnect={(req) => handleConnect(c.connector_id, req)}
              />
            )}
            {c.connector_id === 'gmail_imap' && (
              <GmailOAuthAdvanced
                loading={loading && connectingId === 'gmail'}
                disabled={connectorActionsBusy}
                onConnect={(req) => handleConnect('gmail', req)}
              />
            )}
            {meta?.troubleshooting && (
              <details className="mt-2">
                <summary className="w-fit cursor-pointer rounded text-footnote text-fg-2 hover:text-fg">{t('Having trouble?')}</summary>
                <ul className="mt-1 list-disc space-y-1 ps-4">
                  {meta.troubleshooting.map((tip: string, i: number) => (
                    <li key={i} className="text-footnote text-fg-2">
                      {t(tip)}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            <ConnectProgress stage={isConnectingThis ? connectStage : ''} showBar />
            {showConnectError && (
              <p role="alert" className="mt-1.5 text-footnote text-danger">
                {connectError}
              </p>
            )}
          </div>
        )}

        {isExpanded && c.connector_id !== UPLOAD_CARD.connector_id && !meta?.steps && (
          <div id={setupPanelId} className="border-t border-line p-3">
            <GenericConnectPanel
              connectorId={c.connector_id}
              displayName={name}
              authType={c.auth_type || 'oauth'}
              loading={loading && connectingId === c.connector_id}
              disabled={connectorActionsBusy}
              onConnect={(req) => handleConnect(c.connector_id, req)}
              onOAuthStart={() => handleConnect(c.connector_id, null)}
            />
            <ConnectProgress stage={isConnectingThis ? connectStage : ''} showBar={false} />
            {showConnectError && (
              <p role="alert" className="mt-1.5 text-footnote text-danger">
                {connectError}
              </p>
            )}
          </div>
        )}
      </li>
    );
  };

  return (
    <div className="flex flex-col gap-8">
      {sections.map((section) => {
        const headingId = `${baseId}-${section.group}`;
        const countId = `${headingId}-count`;
        const empty = section.connected.length === 0 && section.available.length === 0;
        return (
          <section
            key={section.group}
            aria-labelledby={headingId}
            aria-describedby={section.total > 0 ? countId : undefined}
          >
            <div className="mb-2.5 flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
              <h2 id={headingId} className="text-base font-semibold text-fg">{t(section.label)}</h2>
              {section.total > 0 && (
                <p id={countId} className="text-footnote text-fg-3">
                  {t('{1} of {2} connected', { 1: section.connected.length, 2: section.total })}
                </p>
              )}
            </div>
            {empty ? (
              <p className="rounded-lg border border-dashed border-line px-4 py-6 text-center text-callout text-fg-2">
                {emptySectionText(section.group, t)}
              </p>
            ) : (
              <>
                {section.connected.length > 0 && (
                  <ul className={cn('inset-list', section.available.length > 0 && 'mb-3')}>
                    {section.connected.map(connectedCard)}
                  </ul>
                )}
                {section.available.length > 0 && (
                  <ul className="inset-list grid-cols-[repeat(auto-fill,minmax(min(100%,max(17rem,calc(50%-1px))),1fr))]">
                    {section.available.map(availableCard)}
                  </ul>
                )}
              </>
            )}
          </section>
        );
      })}

      <ConfirmDialog
        open={confirmDisconnectOpen}
        onOpenChange={setConfirmDisconnectOpen}
        title={disconnectTarget ? t('Disconnect {1}?', { 1: disconnectTarget.name }) : t('Disconnect')}
        description={disconnectTarget?.description}
        confirmLabel={t('Disconnect')}
        destructive
        onConfirm={() => {
          // Close the dialog at once; the card shows the disconnect's
          // progress, which can take a while if a sync has to stop first.
          if (disconnectTarget) void handleDisconnect(disconnectTarget.id);
        }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Messaging channels section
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
  icon: LucideIcon;
  description: string;
  setupSteps: string[];
  fields: ChannelField[];
  activeLabel: (cfg: Record<string, unknown>) => string;
  howToUse: (cfg: Record<string, unknown>) => string;
  /** Body of the disconnect confirmation: what is deleted, what is kept. */
  disconnectDescription: string;
}

const MESSAGING_CHANNELS: MessagingChannelConfig[] = [
  {
    type: 'slack',
    name: 'Slack',
    icon: Hash,
    description: 'DM your agent in any Slack workspace',
    setupSteps: [
      '1. Go to api.slack.com/apps → click "Create New App" → choose "From an app manifest"',
      '2. Select your workspace. When asked for the manifest format, choose JSON. Then paste the manifest below (choose Copy to copy it):',
      'COPYABLE:{"display_information":{"name":"ALP"},"features":{"app_home":{"home_tab_enabled":true,"messages_tab_enabled":true,"messages_tab_read_only_enabled":false},"bot_user":{"display_name":"ALP","always_online":true}},"oauth_config":{"scopes":{"bot":["chat:write","im:write","im:read","im:history","mpim:read","mpim:history","users:read","channels:read","channels:history","channels:join","groups:read","groups:history","app_mentions:read"]}},"settings":{"event_subscriptions":{"bot_events":["message.im"]},"socket_mode_enabled":true}}',
      '3. Click "Next" → review the summary → click "Create". Then go to "Install App" in the left sidebar → click "Install to Workspace" → click "Allow"',
      '4. In the left sidebar, click "OAuth & Permissions". Copy the "Bot User OAuth Token" (starts with xoxb-...)',
      '5. In the left sidebar, click "Basic Information" → scroll to "App-Level Tokens" → click "Generate Token and Scopes" → name it "socket" → click "Add Scope" → select "connections:write" → click "Generate" → copy the token (starts with xapp-...)',
      '6. (Optional) Still in "Basic Information", scroll to "Display Information" → upload the ALP icon as the app icon',
      '7. Paste both tokens below and choose Connect',
    ],
    fields: [
      { key: 'bot_token', label: 'Bot Token', placeholder: 'xoxb-...', type: 'password', required: true },
      { key: 'app_token', label: 'App Token', placeholder: 'xapp-...', type: 'password', required: true },
    ],
    activeLabel: () => 'Connected to Slack',
    howToUse: () => 'Open Slack and DM @ALP to talk to your agent.',
    disconnectDescription:
      'Your agent stops answering Slack messages, and ALP deletes the saved bot and app tokens. Your Slack workspace and the ALP Slack app stay as they are. To reconnect, set up Slack again with both tokens.',
  },
];

const SENDBLUE_NAME = 'iMessage + SMS';
const SENDBLUE_DISCONNECT_DESCRIPTION =
  'Your agent stops answering texts, and ALP deletes the saved SendBlue API key and secret. Your SendBlue account and phone number stay as they are. To reconnect, run the setup again.';

// SendBlue wizard — simplified for standalone page
export function SendBlueSection({
  agentId,
  binding,
  onDone,
  onRemove,
}: {
  agentId: string;
  binding?: ChannelBinding;
  onDone: () => void;
  onRemove: (id: string) => void;
}) {
  const t = useTranslation();
  const [step, setStep] = useState(0);
  const [apiKey, setApiKey] = useState('');
  const [apiSecret, setApiSecret] = useState('');
  const [phone, setPhone] = useState('');
  const [webhookUrl, setWebhookUrl] = useState('');
  const [webhookStatus, setWebhookStatus] = useState<'idle' | 'registering' | 'done' | 'error'>('idle');
  // What went wrong, or the operator sign-in line when the server refused the change.
  const [webhookError, setWebhookError] = useState<ReactNode>('');
  const [loading, setLoading] = useState(false);
  // A sentence, or the operator sign-in line when the server refused the change.
  const [error, setError] = useState<ReactNode>('');
  const [health, setHealth] = useState<any>(null);
  const baseId = useId();

  useEffect(() => {
    if (binding) {
      sendblueHealth().then(setHealth).catch(() => {});
    }
  }, [agentId, binding]);

  const registerWebhook = async (): Promise<boolean> => {
    setWebhookStatus('registering');
    setWebhookError('');
    try {
      const url = sendblueWebhookUrl(webhookUrl);
      await sendblueRegisterWebhook(apiKey.trim(), apiSecret.trim(), url);
      setWebhookStatus('done');
      return true;
    } catch (err) {
      const refusal = operatorRefusal(err);
      const reason = errorText(err, t, '');
      setWebhookError(refusal ? <OperatorRefusalText refusal={refusal} /> : (
        <>
          {t('Couldn’t register the webhook. Check the forwarding URL and your SendBlue API key and secret, then try again.')}
          {reason && <span className="block">{reason}</span>}
        </>
      ));
      setWebhookStatus('error');
      return false;
    }
  };

  if (binding) {
    const cfg = (binding.config || {}) as Record<string, unknown>;
    const phoneNumber = typeof cfg.phone_number === 'string' ? cfg.phone_number : '';
    return (
      <div className="panel mb-2.5 border-positive/25">
        <div className="flex items-center gap-3 px-3.5 py-3">
          <IconTile icon={Smartphone} />
          <div className="min-w-0 flex-1">
            <h2 className="text-sm font-semibold text-fg">{SENDBLUE_NAME}</h2>
            <p className="text-footnote text-positive">
              {phoneNumber
                ? t('Active — text {1} to chat', { 1: phoneNumber })
                : t('Active — text your number to chat')}
            </p>
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => onRemove(binding.id)}
            aria-label={t('Disconnect {1}', { 1: SENDBLUE_NAME })}
          >
            {t('Disconnect')}
          </Button>
        </div>
        {health && (
          <p className="border-t border-line px-3.5 py-2 text-footnote text-fg-2">
            {t('Webhook: {1}', { 1: health.webhook_registered ? t('registered') : t('not registered') })}
            {health.phone_number && ` • ${health.phone_number}`}
          </p>
        )}
      </div>
    );
  }

  // Not active — setup wizard
  const steps = [
    {
      title: t('Get SendBlue API keys'),
      content: (
        <div>
          <p className="mb-2 text-callout text-fg">
            {t('SendBlue lets your agent send and receive iMessages and SMS. You need an account and API credentials.')}
          </p>
          <ol className="mb-2 flex flex-col gap-1.5 text-callout">
            <li>
              <SetupLink href="https://sendblue.co">
                {t('1. Sign up at sendblue.co')} <ForwardArrow />
              </SetupLink>
            </li>
            <li>
              <SetupLink href="https://dashboard.sendblue.co/api-credentials">
                {t('2. Go to your API Credentials page')} <ForwardArrow />
              </SetupLink>
            </li>
          </ol>
          <p className="mb-2 text-footnote text-fg-2">
            {t('Copy the API key and API secret from the credentials page and paste them below.')}
          </p>
          <div className="flex flex-col gap-2">
            <div>
              <label htmlFor={`${baseId}-key`} className={LABEL_CLASS}>{t('API key')}</label>
              <Input
                id={`${baseId}-key`}
                dir="ltr"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                autoComplete="off"
                spellCheck={false}
              />
            </div>
            <div>
              <label htmlFor={`${baseId}-secret`} className={LABEL_CLASS}>{t('API secret')}</label>
              <Input
                id={`${baseId}-secret`}
                type="password"
                value={apiSecret}
                onChange={(e) => setApiSecret(e.target.value)}
                autoComplete="off"
              />
            </div>
          </div>
        </div>
      ),
      canAdvance: apiKey.trim() && apiSecret.trim(),
    },
    {
      title: t('Enter your phone number'),
      content: (
        <div>
          <p className="mb-2 text-callout text-fg">
            {t('Which phone number should SendBlue use? This is the number people will text to reach your agent.')}
          </p>
          <label htmlFor={`${baseId}-phone`} className={LABEL_CLASS}>{t('SendBlue phone number')}</label>
          <Input
            id={`${baseId}-phone`}
            type="tel"
            value={phone}
            onChange={(e) => setPhone(e.target.value)}
            placeholder="+1XXXXXXXXXX"
            autoComplete="off"
          />
        </div>
      ),
      canAdvance: phone.trim().length >= 10,
    },
    {
      title: t('Set up webhook (ngrok tunnel)'),
      content: (
        <div>
          <p className="mb-2 text-callout text-fg">
            {t('SendBlue needs a public URL to send incoming messages to your local server. Use ngrok to create a tunnel.')}
          </p>
          <ol className="mb-2.5 flex flex-col gap-1 rounded-lg border-s-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-relaxed text-fg-2">
            <li><strong>1.</strong> {t('Open a terminal and run:')} <code className={CODE_CLASS}>ngrok http 8000</code></li>
            <li>
              <strong>2.</strong>{' '}
              <LocalizedText
                message="Copy the {1} forwarding URL (e.g. {2})"
                slots={{ 1: <code className={CODE_CLASS}>https://</code>, 2: 'https://abc123.ngrok.io' }}
              />
            </li>
            <li><strong>3.</strong> {t('Paste it below and choose Register Webhook')}</li>
          </ol>
          <label htmlFor={`${baseId}-webhook`} className={LABEL_CLASS}>{t('Public forwarding URL')}</label>
          <div className="flex gap-1.5">
            <Input
              id={`${baseId}-webhook`}
              type="url"
              dir="ltr"
              value={webhookUrl}
              onChange={(e) => { setWebhookUrl(e.target.value); setWebhookStatus('idle'); }}
              placeholder="https://abc123.ngrok-free.app"
              autoComplete="off"
              spellCheck={false}
              className="flex-1"
            />
            <Button
              variant={webhookStatus === 'done' ? 'outline' : 'default'}
              onClick={registerWebhook}
              disabled={!webhookUrl.trim() || webhookStatus === 'registering'}
            >
              {webhookStatus === 'done' && <Check aria-hidden="true" />}
              {webhookStatus === 'registering' ? t('Registering…')
                : webhookStatus === 'done' ? t('Registered')
                : webhookStatus === 'error' ? t('Try Again')
                : t('Register Webhook')}
            </Button>
          </div>
          <div role="status">
            {webhookStatus === 'done' && (
              <p className="mt-1.5 text-footnote text-positive">{t('Webhook registered. Incoming texts now go to your agent.')}</p>
            )}
          </div>
          {webhookStatus === 'error' && (
            <p role="alert" className="mt-1.5 text-footnote text-danger">{webhookError}</p>
          )}
          <p className="mt-2 text-footnote text-fg-3">
            <LocalizedText
              message="Don’t have ngrok? {1}. You can also skip this step and register the webhook later."
              slots={{ 1: <SetupLink href="https://ngrok.com/download">{t('Download it free')}</SetupLink> }}
            />
          </p>
        </div>
      ),
      canAdvance: true, // webhook is optional — user can skip
    },
  ];

  const handleFinish = async () => {
    setLoading(true);
    setError('');
    try {
      // A URL that was entered but not registered yet. When that fails the step
      // stays open with the reason; without a URL the webhook is skipped.
      if (webhookUrl.trim() && webhookStatus !== 'done' && !(await registerWebhook())) return;
      await bindAgentChannel(agentId, 'sendblue', {
        api_key: apiKey.trim(),
        api_secret: apiSecret.trim(),
        phone_number: phone.trim(),
      });
      onDone();
      setStep(0);
      setApiKey('');
      setApiSecret('');
      setPhone('');
      setWebhookUrl('');
      setWebhookStatus('idle');
    } catch (err: any) {
      const refusal = operatorRefusal(err);
      setError(
        refusal
          ? <OperatorRefusalText refusal={refusal} />
          : err.message
            ? t('Couldn’t connect SendBlue: {1}', { 1: errorText(err, t) })
            : t('Couldn’t connect SendBlue. Check your API key, secret and phone number, then try again.'),
      );
    } finally {
      setLoading(false);
    }
  };

  const expanded = step >= 0;
  const regionId = `${baseId}-setup`;

  return (
    <div className="panel mb-2.5 border-dashed">
      <button
        type="button"
        aria-expanded={expanded}
        aria-controls={expanded ? regionId : undefined}
        onClick={() => setStep(step === 0 && !apiKey ? -1 : 0)}
        className={PANEL_HEADER_BUTTON_CLASS}
      >
        <IconTile icon={Smartphone} />
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold text-fg">{SENDBLUE_NAME} (SendBlue)</span>
          <span className="block text-footnote text-fg-2">{t('Let people text your agent from any phone')}</span>
        </span>
        <ChevronDown
          aria-hidden="true"
          size={16}
          className={cn('shrink-0 text-fg-3 transition-transform', expanded && 'rotate-180')}
        />
      </button>

      {expanded && (
        <div id={regionId} className="border-t border-line p-3.5">
          <p className="mb-1 text-footnote font-medium text-fg-3">
            {t('Step {1} of {2}', { 1: step + 1, 2: steps.length })}
          </p>
          <div aria-hidden="true" className="mb-3 flex gap-1">
            {steps.map((_, i) => (
              <div
                key={i}
                className={cn('h-[3px] flex-1 rounded-full', i <= step ? 'bg-tint' : 'bg-line')}
              />
            ))}
          </div>

          <h3 className="mb-2 text-callout font-semibold text-fg">
            {steps[step]?.title}
          </h3>
          {steps[step]?.content}

          {error && (
            <p role="alert" className="mt-1.5 text-footnote text-danger">{error}</p>
          )}

          <div className="mt-3 flex gap-2">
            {step > 0 && (
              <Button variant="outline" onClick={() => setStep(step - 1)}>{t('Back')}</Button>
            )}
            {step < steps.length - 1 ? (
              <Button onClick={() => setStep(step + 1)} disabled={!steps[step]?.canAdvance}>{t('Next')}</Button>
            ) : (
              <Button onClick={handleFinish} disabled={loading || webhookStatus === 'registering' || !steps[step]?.canAdvance}>
                {loading ? t('Connecting…') : t('Connect')}
              </Button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function MessagingSection({ agentId }: { agentId: string }) {
  const t = useTranslation();
  const [bindings, setBindings] = useState<ChannelBinding[]>([]);
  const [setupType, setSetupType] = useState<string | null>(null);
  const [formValues, setFormValues] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  // Sentences, or the operator sign-in line when the server refused the change.
  const [setupError, setSetupError] = useState<ReactNode>('');
  const [removeError, setRemoveError] = useState<ReactNode>('');
  // The channel a disconnect confirmation is open for. Kept after the dialog
  // closes so its title does not change during the closing animation.
  const [removeTarget, setRemoveTarget] = useState<{ bindingId: string; name: string; description: string } | null>(null);
  const [confirmRemoveOpen, setConfirmRemoveOpen] = useState(false);
  const baseId = useId();

  const loadBindings = useCallback(() => {
    fetchAgentChannels(agentId).then(setBindings).catch(() => setBindings([]));
  }, [agentId]);

  useEffect(() => { loadBindings(); }, [loadBindings]);

  const setField = (key: string, value: string) =>
    setFormValues((prev) => ({ ...prev, [key]: value }));

  const handleSetup = async (ch: MessagingChannelConfig) => {
    const missing = ch.fields.filter((f) => f.required && !formValues[f.key]?.trim());
    if (missing.length > 0) return;
    setLoading(true);
    setSetupError('');
    try {
      const config: Record<string, string> = {};
      for (const f of ch.fields) {
        const v = formValues[f.key]?.trim();
        if (v) config[f.key] = v;
      }
      await bindAgentChannel(agentId, ch.type, config);
      setSetupType(null);
      setFormValues({});
      loadBindings();
    } catch (err) {
      const refusal = operatorRefusal(err);
      setSetupError(refusal
        ? <OperatorRefusalText refusal={refusal} />
        : t('Couldn’t connect {1}. Check both tokens, then try again.', { 1: ch.name }));
    } finally { setLoading(false); }
  };

  const handleRemove = async (bindingId: string, name: string) => {
    setRemoveError('');
    try {
      await unbindAgentChannel(agentId, bindingId);
      loadBindings();
    } catch (err) {
      const refusal = operatorRefusal(err);
      setRemoveError(refusal
        ? <>{t('Couldn’t disconnect {1}.', { 1: name })} <OperatorRefusalText refusal={refusal} /></>
        : `${t('Couldn’t disconnect {1}.', { 1: name })} ${t('Check that the ALP server is running, then try again.')}`);
    }
  };

  const requestRemove = (bindingId: string, name: string, description: string) => {
    setRemoveTarget({ bindingId, name, description });
    setConfirmRemoveOpen(true);
  };

  return (
    <div>
      {removeError && (
        <p role="alert" className="mb-2.5 text-callout text-danger">{removeError}</p>
      )}

      {/* SendBlue */}
      <SendBlueSection
        agentId={agentId}
        binding={bindings.find((b) => b.channel_type === 'sendblue')}
        onDone={loadBindings}
        onRemove={(id) => requestRemove(id, SENDBLUE_NAME, SENDBLUE_DISCONNECT_DESCRIPTION)}
      />

      {/* Other messaging channels */}
      {MESSAGING_CHANNELS.map((ch) => {
        const binding = bindings.find((b) => b.channel_type === ch.type);
        const cfg = (binding?.config || {}) as Record<string, unknown>;
        const isSetup = setupType === ch.type;
        const canConnect = ch.fields.every((f) => !f.required || formValues[f.key]?.trim());
        const setupId = `${baseId}-${ch.type}-setup`;

        return (
          <div
            key={ch.type}
            className={cn('panel mb-2.5', binding ? 'border-positive/25' : 'border-dashed')}
          >
            <div className="flex items-center gap-3 px-3.5 py-3">
              <IconTile icon={ch.icon} />
              <div className="min-w-0 flex-1">
                <h2 className="text-sm font-semibold text-fg">{ch.name}</h2>
                <p className={cn('text-footnote', binding ? 'text-positive' : 'text-fg-2')}>
                  {t(binding ? ch.activeLabel(cfg) : ch.description)}
                </p>
              </div>
              {binding ? (
                <div className="flex items-center gap-2">
                  <span className="rounded-full bg-positive/15 px-2 py-0.5 text-footnote font-semibold text-positive">{t('Active')}</span>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => requestRemove(binding.id, ch.name, ch.disconnectDescription)}
                    aria-label={t('Disconnect {1}', { 1: ch.name })}
                  >
                    {t('Disconnect')}
                  </Button>
                </div>
              ) : (
                <Button
                  size="sm"
                  variant={isSetup ? 'outline' : 'default'}
                  aria-expanded={isSetup}
                  aria-controls={isSetup ? setupId : undefined}
                  aria-label={isSetup ? t('Cancel {1} Setup', { 1: ch.name }) : t('Set Up {1}', { 1: ch.name })}
                  onClick={() => { setSetupType(isSetup ? null : ch.type); setFormValues({}); setSetupError(''); }}
                >
                  {isSetup ? t('Cancel') : t('Set Up')}
                </Button>
              )}
            </div>

            {binding && (
              <p className="flex items-start gap-1.5 border-t border-line bg-canvas px-3.5 py-2.5 text-footnote text-fg-2">
                <ForwardArrow className="shrink-0" />
                <span>{t(ch.howToUse(cfg))}</span>
              </p>
            )}

            {isSetup && (
              <form
                id={setupId}
                className="border-t border-line bg-canvas p-3.5"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (!loading && canConnect) void handleSetup(ch);
                }}
              >
                <ol className="mb-3 flex flex-col gap-1 rounded-lg border-s-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-normal text-fg-2">
                  {ch.setupSteps.map((s, i) => {
                    if (s.startsWith('COPYABLE:')) {
                      const text = s.slice(9);
                      return (
                        <li key={i} className="my-1">
                          <div
                            role="region"
                            aria-label={t('Slack app manifest')}
                            tabIndex={0}
                            className="max-h-20 overflow-y-auto rounded-md border border-line bg-canvas px-2.5 py-2 font-mono text-footnote leading-snug break-all text-fg"
                          >
                            <CopyButton text={text} what={t('Slack app manifest')} className="sticky top-0 float-end ms-2" />
                            {text}
                          </div>
                        </li>
                      );
                    }
                    return <li key={i}>{t(s)}</li>;
                  })}
                </ol>
                <div className="flex flex-col gap-2">
                  {ch.fields.map((field) => {
                    const fieldId = `${setupId}-${field.key}`;
                    return (
                      <div key={field.key}>
                        <label htmlFor={fieldId} className={LABEL_CLASS}>
                          {t(field.label)}
                          {field.required && <span aria-hidden="true"> *</span>}
                        </label>
                        <Input
                          id={fieldId}
                          type={field.type || 'text'}
                          dir="ltr"
                          value={formValues[field.key] || ''}
                          onChange={(e) => setField(field.key, e.target.value)}
                          placeholder={field.placeholder}
                          required={field.required}
                          autoComplete="off"
                          spellCheck={false}
                        />
                      </div>
                    );
                  })}
                </div>
                {setupError && (
                  <p role="alert" className="mt-2 text-footnote text-danger">{setupError}</p>
                )}
                <Button type="submit" size="lg" className="mt-3 px-5" disabled={loading || !canConnect}>
                  {loading ? t('Connecting…') : t('Connect')}
                </Button>
              </form>
            )}
          </div>
        );
      })}

      <ConfirmDialog
        open={confirmRemoveOpen}
        onOpenChange={setConfirmRemoveOpen}
        title={removeTarget ? t('Disconnect {1}?', { 1: removeTarget.name }) : t('Disconnect')}
        description={removeTarget ? t(removeTarget.description) : undefined}
        confirmLabel={t('Disconnect')}
        destructive
        onConfirm={async () => {
          if (removeTarget) await handleRemove(removeTarget.bindingId, removeTarget.name);
        }}
      />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Memory section
// ---------------------------------------------------------------------------

function MemorySection() {
  const t = useTranslation();
  const locale = useLocale();
  const [stats, setStats] = useState<MemoryStats | null>(null);
  const [statsError, setStatsError] = useState('');

  // Search
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<MemorySearchResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchDone, setSearchDone] = useState(false);
  const [searchError, setSearchError] = useState('');

  // Index
  const [indexPath, setIndexPath] = useState('');
  const [indexing, setIndexing] = useState(false);
  const [indexResult, setIndexResult] = useState('');
  const [indexError, setIndexError] = useState('');

  // Store
  const [storeContent, setStoreContent] = useState('');
  const [storing, setStoring] = useState(false);
  const [storeResult, setStoreResult] = useState('');
  const [storeError, setStoreError] = useState('');

  const statsInterval = useRef<ReturnType<typeof setInterval> | null>(null);
  const baseId = useId();

  const loadStats = useCallback(() => {
    getMemoryStats()
      .then((s) => { setStats(s); setStatsError(''); })
      .catch((error: unknown) => {
        setStats(null);
        setStatsError(
          errorText(error, t, t('Couldn’t reach the memory backend. Check that the ALP server is running.')),
        );
      });
  }, [t]);

  useEffect(() => {
    loadStats();
    statsInterval.current = setInterval(loadStats, 10000);
    return () => { if (statsInterval.current) clearInterval(statsInterval.current); };
  }, [loadStats]);

  const handleSearch = async () => {
    if (!searchQuery.trim()) return;
    setSearching(true);
    setSearchDone(false);
    setSearchError('');
    try {
      const results = await searchMemory(searchQuery.trim());
      setSearchResults(results || []);
      setSearchDone(true);
    } catch (err) {
      setSearchResults([]);
      setSearchError(errorText(err, t));
    } finally {
      setSearching(false);
    }
  };

  const handleBrowse = async () => {
    if (isTauri()) {
      try {
        const { open } = await import('@tauri-apps/plugin-dialog');
        const selected = await open({ directory: true, multiple: false, title: t('Select folder to index') });
        if (selected) setIndexPath(selected as string);
        return;
      } catch {
        // fall through to browser picker
      }
    }
    const input = document.createElement('input');
    input.type = 'file';
    input.setAttribute('webkitdirectory', '');
    input.onchange = () => {
      const files = input.files;
      if (files && files.length > 0) {
        const rel = (files[0] as any).webkitRelativePath || '';
        const folder = rel.split('/')[0];
        if (folder) setIndexPath(folder);
      }
    };
    input.click();
  };

  const handleIndex = async () => {
    if (!indexPath.trim()) return;
    setIndexing(true);
    setIndexResult('');
    setIndexError('');
    try {
      const res = await indexMemoryPath(indexPath.trim());
      setIndexResult(t.plural(res.chunks_indexed, 'Indexed {1} chunk.', 'Indexed {1} chunks.'));
      setIndexPath('');
      loadStats();
    } catch (err: any) {
      setIndexError(errorText(err, t, t('Couldn’t index the folder. Check the path, then try again.')));
    } finally {
      setIndexing(false);
    }
  };

  const handleStore = async () => {
    if (!storeContent.trim()) return;
    setStoring(true);
    setStoreResult('');
    setStoreError('');
    try {
      await storeMemory(storeContent.trim());
      setStoreResult(t('Saved to memory.'));
      setStoreContent('');
      loadStats();
    } catch (err: any) {
      setStoreError(errorText(err, t, t('Couldn’t store the text. Check that the memory backend is running, then try again.')));
    } finally {
      setStoring(false);
    }
  };

  const searchHeadingId = `${baseId}-search`;
  const resultCount = searchResults.length;
  const percent = new Intl.NumberFormat(localeTag(locale), { style: 'percent', maximumFractionDigits: 0 });

  return (
    <div className="space-y-4">
      {/* Stats overview */}
      <section aria-labelledby={`${baseId}-stats`} className={CARD_CLASS}>
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <span aria-hidden="true" className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-fill-1 text-fg-2">
              <Brain size={18} />
            </span>
            <div className="min-w-0">
              <h2 id={`${baseId}-stats`} className="text-sm font-semibold text-fg">{t('Memory Backend')}</h2>
              {statsError ? (
                <div className="mt-0.5">
                  <p role="alert" className="text-xs break-words text-danger">{statsError}</p>
                  <Button variant="link" size="xs" onClick={loadStats} className="mt-1 h-auto px-0">{t('Try Again')}</Button>
                </div>
              ) : stats ? (
                <div className="mt-0.5 flex items-center gap-2">
                  <span
                    aria-hidden="true"
                    className={cn('size-1.5 rounded-full', stats.entries > 0 ? 'bg-positive' : 'bg-fg-3')}
                  />
                  <span className="text-xs text-fg-2">
                    {stats.backend} &middot; {t.plural(stats.entries, '{1} chunk', '{1} chunks')}
                  </span>
                </div>
              ) : (
                <p role="status" className="mt-0.5 text-xs text-fg-3">{t('Connecting…')}</p>
              )}
            </div>
          </div>
          {stats && stats.entries > 0 && (
            <div className="shrink-0 text-end">
              <div className="text-lg font-bold text-fg tabular-nums">
                {stats.entries.toLocaleString(localeTag(locale))}
              </div>
              <div className="text-footnote text-fg-3">{t('indexed')}</div>
            </div>
          )}
        </div>
      </section>

      {/* Search */}
      <section aria-labelledby={searchHeadingId} className={CARD_CLASS}>
        <div className="mb-3 flex items-center gap-2">
          <Search aria-hidden="true" size={14} className="text-fg-3" />
          <h2 id={searchHeadingId} className="text-sm font-semibold text-fg">{t('Search Memory')}</h2>
        </div>
        <form
          role="search"
          aria-labelledby={searchHeadingId}
          className="flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void handleSearch();
          }}
        >
          <Input
            type="search"
            aria-labelledby={searchHeadingId}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder={t('What are you looking for?')}
            className="h-9 flex-1"
          />
          <Button type="submit" size="lg" className="px-4" disabled={searching || !searchQuery.trim()}>
            {searching
              ? <Loader2 aria-hidden="true" className="animate-spin" />
              : <Search aria-hidden="true" />}
            {searching ? t('Searching…') : t('Search')}
          </Button>
        </form>

        <p role="status" className="sr-only">
          {searchDone && !searching
            ? resultCount === 0
              ? t('No memories match that search.')
              : t.plural(resultCount, '{1} memory matches that search.', '{1} memories match that search.')
            : ''}
        </p>
        {searchError && (
          <p role="alert" className="mt-2 text-xs font-medium text-danger">{searchError}</p>
        )}

        {/* Results */}
        {searchDone && resultCount === 0 && (
          <div className="flex flex-col items-center gap-1.5 py-6 text-center">
            <Search aria-hidden="true" size={20} className="text-fg-3" />
            <p className="text-callout text-fg-2">{t('No memories match that search.')}</p>
            <p className="text-footnote text-fg-3">{t('Try other words, or add content with Index Folder or Store Text below.')}</p>
          </div>
        )}
        {resultCount > 0 && (
          <ul className="mt-3 space-y-2">
            {searchResults.map((r, i) => (
              <li key={i} className="rounded-lg border border-line bg-canvas p-3">
                <p className="text-xs leading-relaxed text-fg">
                  {r.content.length > 250 ? r.content.slice(0, 250) + '…' : r.content}
                </p>
                <div className="mt-2 flex items-center gap-3">
                  <span
                    className={cn(
                      'inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-footnote font-medium',
                      r.score > 0.5
                        ? 'bg-positive/10 text-positive'
                        : r.score > 0.2
                          ? 'bg-caution/10 text-caution'
                          : 'bg-fill-2 text-fg-3',
                    )}
                  >
                    {t('{1} match', { 1: percent.format(r.score) })}
                  </span>
                  {r.metadata?.source != null && (
                    <span className="text-footnote text-fg-3">
                      {String(r.metadata?.source)}
                    </span>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Add to Memory — two-column grid */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        {/* Index folder */}
        <section aria-labelledby={`${baseId}-index`} className={CARD_CLASS}>
          <div className="mb-3 flex items-center gap-2">
            <FolderOpen aria-hidden="true" size={14} className="text-fg-3" />
            <h2 id={`${baseId}-index`} className="text-sm font-semibold text-fg">{t('Index Folder')}</h2>
          </div>
          <p id={`${baseId}-index-hint`} className="mb-3 text-xs text-fg-2">
            {t('Scan a folder and index all supported files into memory.')}
          </p>
          <label htmlFor={`${baseId}-index-path`} className="sr-only">{t('Folder path')}</label>
          <div className="mb-2 flex gap-2">
            <Input
              id={`${baseId}-index-path`}
              aria-describedby={`${baseId}-index-hint`}
              dir="ltr"
              value={indexPath}
              onChange={(e) => setIndexPath(e.target.value)}
              placeholder="~/Documents/notes"
              spellCheck={false}
              className="h-9 flex-1"
            />
            {isTauri() && (
              <Button variant="outline" size="lg" onClick={handleBrowse}>
                <FolderOpen aria-hidden="true" />
                {t('Browse…')}
              </Button>
            )}
          </div>
          <Button size="lg" className="w-full" onClick={handleIndex} disabled={indexing || !indexPath.trim()}>
            {indexing && <Loader2 aria-hidden="true" className="animate-spin" />}
            {indexing ? t('Indexing…') : t('Index Folder')}
          </Button>
          <div role="status">
            {indexResult && (
              <p className="mt-2 text-xs font-medium text-positive">{indexResult}</p>
            )}
          </div>
          {indexError && (
            <p role="alert" className="mt-2 text-xs font-medium text-danger">{indexError}</p>
          )}
        </section>

        {/* Paste content */}
        <section aria-labelledby={`${baseId}-store`} className={CARD_CLASS}>
          <div className="mb-3 flex items-center gap-2">
            <FileText aria-hidden="true" size={14} className="text-fg-3" />
            <h2 id={`${baseId}-store`} className="text-sm font-semibold text-fg">{t('Store Text')}</h2>
          </div>
          <p id={`${baseId}-store-hint`} className="mb-3 text-xs text-fg-2">
            {t('Paste any text to add directly to your memory store.')}
          </p>
          <label htmlFor={`${baseId}-store-text`} className="sr-only">{t('Text to store')}</label>
          <textarea
            id={`${baseId}-store-text`}
            aria-describedby={`${baseId}-store-hint`}
            value={storeContent}
            onChange={(e) => setStoreContent(e.target.value)}
            placeholder={t('Paste or type content here…')}
            rows={4}
            className={cn(FIELD_CLASS, 'mb-2 min-h-20 resize-y')}
          />
          <Button size="lg" className="w-full" onClick={handleStore} disabled={storing || !storeContent.trim()}>
            {storing && <Loader2 aria-hidden="true" className="animate-spin" />}
            {storing ? t('Storing…') : t('Store Text')}
          </Button>
          <div role="status">
            {storeResult && (
              <p className="mt-2 text-xs font-medium text-positive">{storeResult}</p>
            )}
          </div>
          {storeError && (
            <p role="alert" className="mt-2 text-xs font-medium text-danger">{storeError}</p>
          )}
        </section>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main page
// ---------------------------------------------------------------------------

const PAGE_TABS: ReadonlyArray<{ id: ConnectorsPageTab; label: string }> = [
  { id: 'connectors', label: 'Connectors' },
  { id: 'messaging', label: 'Messaging Channels' },
  { id: 'memory', label: 'Memory' },
];
const PAGE_TAB_IDS: readonly ConnectorsPageTab[] = PAGE_TABS.map((tab) => tab.id);

export function ConnectorsPage() {
  const t = useTranslation();
  const [agents, setAgents] = useState<ManagedAgent[]>([]);
  const [agentsLoad, setAgentsLoad] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [activeTab, setActiveTab] = useState<ConnectorsPageTab>('connectors');
  const [creatingAgent, setCreatingAgent] = useState(false);
  const [agentError, setAgentError] = useState(false);
  // Creating the assistant needs the operator session; why it was refused, if so.
  const [agentRefusal, setAgentRefusal] = useState<'signed-out' | 'unavailable' | null>(null);
  const tabs = useTabs(PAGE_TAB_IDS, activeTab, setActiveTab, 'connectors');

  const loadAgents = useCallback(() => {
    setAgentsLoad('loading');
    fetchManagedAgents().then(
      (list) => {
        setAgents(list);
        setAgentsLoad('ready');
      },
      () => setAgentsLoad('failed'),
    );
  }, []);

  useEffect(() => { loadAgents(); }, [loadAgents]);

  // ChatArea opens this page on a given tab: it navigates here, then
  // dispatches `switch-tab` with the tab id as the detail.
  useEffect(() => {
    const onSwitchTab = (event: Event) => {
      const tab = parseConnectorsPageTab((event as CustomEvent<unknown>).detail);
      if (tab) setActiveTab(tab);
    };
    window.addEventListener('switch-tab', onSwitchTab);
    return () => window.removeEventListener('switch-tab', onSwitchTab);
  }, []);

  // Pick the first agent for messaging channel bindings.
  // If none exists and user opens Messaging tab, auto-create a default one.
  const firstAgent = agents[0];

  const ensureAgent = useCallback(async (): Promise<string | null> => {
    if (firstAgent) return firstAgent.id;
    setCreatingAgent(true);
    setAgentError(false);
    setAgentRefusal(null);
    try {
      const agent = await createManagedAgent({
        name: t('My Assistant'),
        template_id: "personal_deep_research",
      });
      setAgents((prev) => [...prev, agent]);
      return agent.id;
    } catch (err) {
      setAgentError(true);
      setAgentRefusal(operatorRefusal(err));
      return null;
    } finally {
      setCreatingAgent(false);
    }
  }, [firstAgent, t]);

  // Auto-create agent when switching to messaging tab, once the agent list
  // has loaded (so an existing agent is never duplicated) and not again
  // after a failure (the person retries).
  useEffect(() => {
    if (agentsLoad === 'ready' && shouldAutoCreateAgent({
      tab: activeTab,
      hasAgent: !!firstAgent,
      creating: creatingAgent,
      failed: agentError,
    })) {
      ensureAgent();
    }
  }, [activeTab, agentsLoad, firstAgent, creatingAgent, agentError, ensureAgent]);

  return (
    <Page
      title={t('Connectors')}
      description={t('Connect your accounts and apps so the assistant can search your data and agents can use their tools. Set up messaging channels to chat from your phone.')}
    >
      <div
        role="tablist"
        aria-label={t('Connectors, channels and memory')}
        className="mb-6 flex gap-1 border-b border-line"
      >
        {PAGE_TABS.map((tab, index) => {
          const isActive = activeTab === tab.id;
          return (
            <button
              key={tab.id}
              {...tabs.tabProps(tab.id, index)}
              className={cn(
                'relative rounded-t-md px-4 py-2.5 text-sm font-medium transition-colors hover:text-fg focus-visible:-outline-offset-2',
                isActive ? 'text-fg' : 'text-fg-2',
              )}
            >
              {t(tab.label)}
              {isActive && (
                <motion.span
                  aria-hidden="true"
                  layoutId="connectors-tab-indicator"
                  className="absolute end-0 -bottom-px start-0 h-0.5 bg-tint"
                  transition={{ type: 'spring', stiffness: 380, damping: 30 }}
                />
              )}
            </button>
          );
        })}
      </div>

      <div {...tabs.panelProps(activeTab)} className="rounded-lg focus-visible:outline-offset-4">
        {activeTab === 'connectors' && <ConnectorsSection />}
        {activeTab === 'messaging' && (
          firstAgent ? (
            <MessagingSection agentId={firstAgent.id} />
          ) : agentsLoad === 'failed' ? (
            <AgentsLoadError onRetry={loadAgents} />
          ) : agentError && !creatingAgent ? (
            <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border border-line bg-elevated p-4">
              <p className="text-sm font-medium text-fg">{t('Couldn’t set up an assistant for messaging channels.')}</p>
              {agentRefusal ? (
                <p className="text-callout text-fg-2">
                  <OperatorRefusalText refusal={agentRefusal} />
                </p>
              ) : (
                <p className="text-callout text-fg-2">
                  {t('Channels deliver messages to an assistant. Check that the ALP server is running, then try again.')}
                </p>
              )}
              {agentRefusal !== 'unavailable' && (
                <Button variant="outline" size="sm" onClick={() => void ensureAgent()}>{t('Try Again')}</Button>
              )}
            </div>
          ) : (
            <div role="status" className="flex items-center gap-3 p-4 text-sm text-fg-2">
              <Loader2 aria-hidden="true" size={16} className="animate-spin text-tint" />
              {creatingAgent ? t('Setting up your assistant…') : t('Loading channels…')}
            </div>
          )
        )}
        {activeTab === 'memory' && <MemorySection />}
      </div>
    </Page>
  );
}
