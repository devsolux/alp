import { useEffect, useState, useCallback, useId, useRef } from 'react';
import type { KeyboardEvent as ReactKeyboardEvent } from 'react';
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
  Loader2, Brain, Search, FolderOpen, FileText,
  Mail, Hash, MessageCircle, CalendarDays, Contact, StickyNote, BookText,
  Package, Upload, Link2, PhoneCall, Smartphone, Check, ChevronDown, ChevronRight,
  Copy, Plus, X,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { cn } from '@/lib/utils';
import {
  connectorFieldLabel,
  openSetupLink,
  parseDataSourcesTab,
  shouldAutoCreateAgent,
  syncProgress,
  tabIndexForKey,
} from '@/components/setup/connector-ui';
import type { DataSourcesTab } from '@/components/setup/connector-ui';
import { SOURCE_CATALOG } from '../types/connectors';
import type { ConnectRequest, ConnectorMeta, SyncStatus, OAuthSetupInfo } from '../types/connectors';
import { listConnectors, connectSource, disconnectSourceUntilComplete, getConnector, getSyncStatus, triggerSync, startServerOAuth } from '../lib/connectors-api';

// ---------------------------------------------------------------------------
// Shared styles and small pieces
// ---------------------------------------------------------------------------

/** Native select and textarea, matched to the Input primitive: the 3:1 field
 *  border, and a focus ring in place of the outline. */
const FIELD_CLASS =
  'block w-full min-w-0 rounded-lg border border-line-strong bg-field px-2.5 py-1.5 text-sm text-fg outline-none transition-colors placeholder:text-fg-3 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 disabled:cursor-not-allowed disabled:opacity-60';
const LABEL_CLASS = 'mb-1 block text-footnote font-medium text-fg-2';
const HINT_CLASS = 'text-callout text-fg-2';
const LINK_CLASS = 'text-tint underline underline-offset-2 hover:text-tint-hover';
const SUBPANEL_CLASS = 'rounded-lg border border-line bg-canvas p-2.5';
const CARD_CLASS = 'rounded-xl border border-line bg-elevated p-5';
const CODE_CLASS = 'rounded bg-canvas px-1 py-px font-mono text-fg';
/** A full-width header button inside a `.panel`: the panel clips overflow,
 *  so the focus outline is drawn inside the button instead of around it. */
const PANEL_HEADER_BUTTON_CLASS =
  'flex w-full items-center gap-3 px-3.5 py-3 text-left transition-colors hover:bg-fill-1 focus-visible:-outline-offset-2';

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

/** An external setup link. Opens in the system browser in the desktop app. */
function SetupLink({ href, children, className }: { href: string; children: React.ReactNode; className?: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={openSetupLink}
      className={cn(LINK_CLASS, className)}
    >
      {children}
    </a>
  );
}

/** Roving-focus tabs (WAI-ARIA tabs pattern): arrow keys, Home and End move
 *  between tabs and select them. */
function useTabs<T extends string>(ids: readonly T[], active: T, onChange: (id: T) => void, idPrefix: string) {
  const refs = useRef<Array<HTMLButtonElement | null>>([]);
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
      const next = tabIndexForKey(event.key, index, ids.length);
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

/** Copies text and confirms it in place and to screen readers. */
function CopyButton({ text, what, className }: { text: string; what: string; className?: string }) {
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
        toast.error('Couldn’t copy to the clipboard. Select the text and copy it instead.');
      });
  };

  return (
    <>
      <Button type="button" variant="secondary" size="xs" onClick={copy} className={className}>
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        {copied ? 'Copied' : 'Copy'}
        <span className="sr-only"> {what}</span>
      </Button>
      <span role="status" className="sr-only">
        {copied ? `${what} copied to the clipboard` : ''}
      </span>
    </>
  );
}

// ---------------------------------------------------------------------------
// Inline connect form (reused from AgentsPage pattern)
// ---------------------------------------------------------------------------

type ConnectorField = NonNullable<ConnectorMeta['inputFields']>[number];

function ConnectorFieldControl({
  field,
  value,
  onChange,
}: {
  field: ConnectorField;
  value: string;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const { label, placeholder } = connectorFieldLabel(field);
  return (
    <div>
      <label htmlFor={id} className={LABEL_CLASS}>
        {label}
      </label>
      {field.type === 'select' ? (
        <select
          id={id}
          value={value || field.defaultValue || ''}
          onChange={(e) => onChange(e.target.value)}
          className={FIELD_CLASS}
        >
          {(field.options || []).map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
        </select>
      ) : (
        <Input
          id={id}
          value={value || ''}
          onChange={(e) => onChange(e.target.value)}
          placeholder={placeholder}
          type={field.type || 'text'}
          required={field.required !== false}
          autoComplete="off"
          spellCheck={false}
        />
      )}
    </div>
  );
}

function InlineConnectForm({
  fields,
  loading,
  disabled = false,
  onSubmit,
}: {
  fields: NonNullable<ConnectorMeta['inputFields']>;
  loading: boolean;
  disabled?: boolean;
  onSubmit: (req: ConnectRequest) => void;
}) {
  const [inputs, setInputs] = useState<Record<string, string>>(() =>
    Object.fromEntries(fields.map((field) => [field.name, field.defaultValue || ''])),
  );

  const update = (name: string, value: string) =>
    setInputs((p) => ({ ...p, [name]: value }));

  const allFilled = fields
    .filter((field) => field.required !== false)
    .every((field) => inputs[field.name]?.trim());
  const submitDisabled = loading || disabled || !allFilled;

  const submit = () => {
    const req: ConnectRequest = {};
    for (const f of fields) {
      if (f.name === 'email') req.email = inputs.email;
      else if (f.name === 'password') req.password = inputs.password;
      else if (f.name === 'token') req.token = inputs.token;
      else if (f.name === 'path') req.path = inputs.path;
      else if (f.name === 'host' && inputs.host?.trim()) req.host = inputs.host.trim();
      else if (f.name === 'port' && inputs.port?.trim()) req.port = Number(inputs.port);
      else if (f.name === 'security' && (inputs.security === 'tls' || inputs.security === 'starttls')) {
        req.security = inputs.security;
      }
      else req.config = { ...(req.config || {}), [f.name]: inputs[f.name] };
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
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!submitDisabled) submit();
      }}
    >
      {fields.map((f) => (
        <ConnectorFieldControl
          key={f.name}
          field={f}
          value={inputs[f.name] || ''}
          onChange={(value) => update(f.name, value)}
        />
      ))}
      <Button type="submit" size="lg" className="mt-1 w-full" disabled={submitDisabled}>
        {loading ? 'Connecting…' : 'Connect'}
      </Button>
    </form>
  );
}

// ---------------------------------------------------------------------------
// Generic fallback connect panel — for any backend connector that has no
// hardcoded SOURCE_CATALOG entry (no `steps`). Without this, expanding such
// a connector's "+ Add" card rendered nothing at all: no button, no input,
// no explanation, just an empty box (e.g. Spotify, Strava, Oura, GitHub
// Notifications, Google Tasks, Weather, and the Apple/News local sources).
// Branches on auth_type using the same primitives the hardcoded catalog
// entries already use (InlineConnectForm, oauth start+poll).
// ---------------------------------------------------------------------------

function GenericConnectPanel({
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
            <label htmlFor={feedsId} className={LABEL_CLASS}>Feed URLs</label>
            <p id={feedsHintId} className={cn(HINT_CLASS, 'mb-1.5')}>
              Add one RSS or Atom feed URL per line.
            </p>
            <textarea
              id={feedsId}
              aria-describedby={feedsHintId}
              value={feedUrls}
              onChange={(event) => setFeedUrls(event.target.value)}
              placeholder={'https://example.com/feed.xml\nhttps://example.org/rss'}
              rows={4}
              spellCheck={false}
              className={cn(FIELD_CLASS, 'resize-y')}
            />
          </div>
          <Button type="submit" size="lg" className="w-full" disabled={saveDisabled}>
            {loading ? 'Connecting…' : 'Save Feeds'}
          </Button>
        </form>
      );
    }
    return (
      <div className="flex flex-col gap-2.5">
        <p className={HINT_CLASS}>
          {displayName} reads data directly from this device. Grant access if
          prompted, then connect.
        </p>
        <Button size="lg" className="w-full" onClick={() => onConnect({})} disabled={loading || disabled}>
          {loading ? 'Connecting…' : `Connect ${displayName}`}
        </Button>
      </div>
    );
  }

  if (authType === 'token') {
    return (
      <div>
        <p className={cn(HINT_CLASS, 'mb-2.5')}>
          Enter your {displayName} API token.
        </p>
        <InlineConnectForm
          fields={connectorId === 'weather'
            ? [
                { name: 'token', placeholder: 'OpenWeather API key', type: 'password' },
                { name: 'location', placeholder: 'City, country (for example: Boston,US)', type: 'text' },
              ]
            : [{ name: 'token', placeholder: `${displayName} API token`, type: 'password' }]}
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
          OAuth app credentials are already configured. Continue directly to
          {oauthSetup.provider ? ` ${oauthSetup.provider}` : ' the provider'} sign-in.
        </p>
        <Button size="lg" className="w-full" onClick={onOAuthStart} disabled={loading || disabled}>
          {loading ? 'Connecting…' : `Continue with ${oauthSetup.provider || displayName}`}
        </Button>
      </div>
    );
  }

  return (
    <div>
      {oauthSetup && !oauthSetup.has_credentials && (
        <div className={cn(SUBPANEL_CLASS, 'mb-2.5')}>
          <p className="mb-0.5 text-footnote font-semibold text-fg-2">Setup required</p>
          <p className="mb-1.5 text-callout text-fg">{oauthSetup.setup_hint}</p>
          <SetupLink href={oauthSetup.setup_url} className="text-footnote">
            Open developer dashboard <span aria-hidden="true">→</span>
          </SetupLink>
        </div>
      )}
      <p className={cn(HINT_CLASS, 'mb-2.5')}>
        Paste the Client ID and Client Secret from the app you created above.
      </p>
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

// ---------------------------------------------------------------------------
// Upload / Paste form
// ---------------------------------------------------------------------------

const ACCEPTED_EXTENSIONS = '.txt,.md,.pdf,.docx,.csv';

const UPLOAD_TABS = [
  { id: 'paste', label: 'Paste Text' },
  { id: 'upload', label: 'Upload Files' },
] as const;
type UploadTab = (typeof UPLOAD_TABS)[number]['id'];
const UPLOAD_TAB_IDS: readonly UploadTab[] = UPLOAD_TABS.map((t) => t.id);

/** What an upload changes on the form. */
export interface UploadFormControls {
  setResult: (text: string) => void;
  setError: (text: string) => void;
  /** Empties the fields the upload sent. */
  clear: () => void;
}

function countOf(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

function uploadErrorMessage(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

/** Adds pasted text to the knowledge base. Resolves to whether it was added. */
export async function submitPastedText(
  title: string,
  content: string,
  form: UploadFormControls,
): Promise<boolean> {
  try {
    const data = await ingestText(title.trim(), content);
    form.setResult(`Added ${countOf(data.chunks_added, 'chunk')} to the knowledge base.`);
    form.clear();
    return true;
  } catch (err) {
    form.setError(uploadErrorMessage(err, 'Couldn’t add the text. Check that the ALP server is running, then try again.'));
    return false;
  }
}

/** Uploads files to the knowledge base. Resolves to whether they were added. */
export async function submitFiles(
  files: File[],
  title: string,
  form: UploadFormControls,
): Promise<boolean> {
  try {
    const data = await ingestFiles(files, title.trim() || undefined);
    form.setResult(`Added ${countOf(data.chunks_added, 'chunk')} from ${countOf(files.length, 'file')}.`);
    form.clear();
    return true;
  } catch (err) {
    form.setError(uploadErrorMessage(
      err,
      'Couldn’t upload the files. Check that they are .txt, .md, .pdf, .docx or .csv, then try again.',
    ));
    return false;
  }
}

function UploadForm({ onDone }: { onDone?: () => void }) {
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
      });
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
      });
      if (added) onDone?.();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <div
        role="tablist"
        aria-label="Add content"
        className="mb-2.5 flex gap-1 rounded-lg bg-fill-1 p-0.5"
      >
        {UPLOAD_TABS.map((t, index) => {
          const active = tab === t.id;
          return (
            <button
              key={t.id}
              {...tabs.tabProps(t.id, index)}
              className={cn(
                'flex-1 rounded-md py-1.5 text-center text-callout font-semibold transition-colors',
                active ? 'bg-elevated text-fg shadow-sm' : 'text-fg-2 hover:text-fg',
              )}
            >
              {t.label}
            </button>
          );
        })}
      </div>

      <div {...tabs.panelProps(tab, { focusable: false })} className="flex flex-col gap-2">
        <div>
          <label htmlFor={`${baseId}-title`} className={LABEL_CLASS}>Title (optional)</label>
          <Input
            id={`${baseId}-title`}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </div>

        {tab === 'paste' && (
          <>
            <div>
              <label htmlFor={`${baseId}-text`} className={LABEL_CLASS}>Text</label>
              <textarea
                id={`${baseId}-text`}
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder="Paste your text here…"
                rows={6}
                className={cn(FIELD_CLASS, 'min-h-[100px] resize-y')}
              />
            </div>
            <Button size="lg" className="w-full" onClick={handlePaste} disabled={busy || !content.trim()}>
              {busy ? 'Adding…' : 'Add to Knowledge Base'}
            </Button>
          </>
        )}

        {tab === 'upload' && (
          <>
            <div>
              <label htmlFor={`${baseId}-files`} className={LABEL_CLASS}>Files</label>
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
                .txt, .md, .pdf, .docx or .csv
              </p>
            </div>
            {files.length > 0 && (
              <p className="text-footnote text-fg-2">
                {files.map((f) => f.name).join(', ')}
              </p>
            )}
            <Button size="lg" className="w-full" onClick={handleUpload} disabled={busy || files.length === 0}>
              {busy ? 'Uploading…' : 'Upload & Index'}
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

// ---------------------------------------------------------------------------
// Icon map
// ---------------------------------------------------------------------------

const iconMap: Record<string, LucideIcon> = {
  gmail: Mail,
  gmail_imap: Mail,
  gmail_api: Mail,
  outlook: Mail,
  slack: Hash,
  imessage: MessageCircle,
  whatsapp: PhoneCall,
  gdrive: FolderOpen,
  dropbox: Package,
  notion: BookText,
  obsidian: FileText,
  apple_notes: StickyNote,
  granola: FileText,
  gcalendar: CalendarDays,
  gcontacts: Contact,
  apple_contacts: Contact,
  upload: Upload,
};

const SourceIcon = ({ id }: { id: string }) => <IconTile icon={iconMap[id] ?? Link2} />;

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
  const [open, setOpen] = useState(false);
  const regionId = useId();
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
          className={cn('transition-transform', open && 'rotate-90')}
        />
        Advanced: Connect with Google OAuth
      </button>
      {open && (
        <div id={regionId} className={cn(SUBPANEL_CLASS, 'mt-2')}>
          <p className="mb-2 text-footnote text-fg-2">
            For developers with an existing Google Cloud project. Enable the
            Gmail API and create a Desktop OAuth client at{' '}
            <SetupLink href="https://console.cloud.google.com/apis/credentials">
              Google Cloud Credentials
            </SetupLink>
            , then paste the Client ID and Client Secret below.
          </p>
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
      )}
    </div>
  );
}

/** Numbered setup steps from a catalog entry. */
function SetupSteps({ steps }: { steps: NonNullable<ConnectorMeta['steps']> }) {
  return (
    <ol className="mb-2 flex flex-col gap-2">
      {steps.map((step, i) => (
        <li key={i} className={SUBPANEL_CLASS}>
          <p className="mb-0.5 text-footnote font-semibold text-fg-3">Step {i + 1}</p>
          <p className={cn('text-callout text-fg', step.url && 'mb-1')}>{step.label}</p>
          {step.url && (
            <SetupLink href={step.url} className="text-footnote">
              {/* Some catalog labels already end in an arrow. */}
              {(step.urlLabel || 'Open').replace(/\s*→\s*$/, '')} <span aria-hidden="true">→</span>
            </SetupLink>
          )}
        </li>
      ))}
    </ol>
  );
}

/** Connection progress. The live region stays mounted so the first stage is
 *  announced too. The bar is a staged estimate, so it is hidden from
 *  assistive technology; the stage text carries the meaning. */
function ConnectProgress({ stage, showBar }: { stage: string; showBar: boolean }) {
  return (
    <div role="status" className={stage ? 'mt-2' : undefined}>
      {stage && (
        <>
          <p className="flex items-center gap-1.5 text-callout text-fg-2">
            <Loader2 aria-hidden="true" size={12} className="animate-spin text-tint" />
            {stage}
          </p>
          {showBar && (
            <div aria-hidden="true" className="mt-1.5 h-[3px] overflow-hidden rounded-full bg-fill-2">
              <div
                className="h-full rounded-full bg-tint transition-[width] duration-500"
                style={{ width: stage.includes('Sync') ? '75%' : stage.includes('Connected') ? '50%' : '25%' }}
              />
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Data Sources section
// ---------------------------------------------------------------------------

// Sync status display component with progress bar
function formatTimeAgo(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return null;
  const diffSec = (Date.now() - t) / 1000;
  if (diffSec < 30) return 'just now';
  if (diffSec < 60) return 'less than a min ago';
  if (diffSec < 3600) {
    const m = Math.round(diffSec / 60);
    return `${m} min${m === 1 ? '' : 's'} ago`;
  }
  if (diffSec < 86400) {
    const h = Math.round(diffSec / 3600);
    return `${h} hr${h === 1 ? '' : 's'} ago`;
  }
  const d = Math.round(diffSec / 86400);
  return `${d} day${d === 1 ? '' : 's'} ago`;
}

/** Render how far back the corpus extends, given the oldest indexed
 *  item's timestamp. Returns null when there isn't enough data yet. */
function formatBacklogRange(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return null;
  const days = (Date.now() - t) / 86400_000;
  if (days < 7) return 'past few days';
  if (days < 30) return 'past month';
  if (days < 90) return 'past 3 months';
  if (days < 365) return 'past year';
  const years = Math.round(days / 365);
  return `past ${years} year${years === 1 ? '' : 's'}`;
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
  /** Completes the sync button's accessible name ("Sync Now Gmail"), so
   *  several cards on one page stay distinguishable. */
  sourceName?: string;
  disabled?: boolean;
  onSyncTriggered: () => void;
}) {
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
      setSyncError(err.message || 'Couldn’t start the sync. Check that the ALP server is running, then try again.');
    } finally {
      setSyncing(false);
    }
  };

  const nameSuffix = sourceName ? <span className="sr-only"> {sourceName}</span> : null;

  // Disconnect cleanup only begins after the active sync worker exits. Keep
  // every competing lifecycle action unavailable while the backend reports
  // this transitional state; the disconnect handler retries automatically.
  if (sync?.state === 'stopping') {
    return (
      <div role="status" className="mt-0.5">
        <p className="mb-1 text-callout text-caution">
          Disconnect pending — waiting for the active sync to stop.
        </p>
        <p className="text-footnote text-fg-3">
          Indexed data will be cleaned up before this source disconnects.
        </p>
      </div>
    );
  }

  // Error state. It arrives from background polling, so it is announced
  // politely rather than interrupting whatever the person is doing.
  if (sync?.error) {
    return (
      <div className="mt-0.5">
        <p role="status" className="mb-1.5 text-callout text-danger">
          Sync failed: {sync.error}
        </p>
        <Button size="xs" onClick={handleSync} disabled={syncing || disabled}>
          {syncing ? 'Retrying…' : 'Retry Sync'}
          {nameSuffix}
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
  const backlogRange = formatBacklogRange(sync?.oldest_item_date);
  // "Complete inbox" — the user has indexed everything reachable. Only
  // surface this label when idle (during a sync we always show how far
  // back we've gotten so far).
  const isComplete =
    totalIndexed > 0 && itemsTotal > 0 && totalIndexed >= itemsTotal;

  // Actively syncing — status line, a determinate bar when the total is
  // known, and a reassurance line.
  if (sync?.state === 'syncing' || syncing) {
    const rangeLabel = backlogRange ?? 'building corpus';
    const progress = syncProgress(totalIndexed, itemsTotal);
    return (
      <div className="mt-0.5">
        <p className="mb-1 text-footnote text-fg-2">
          Indexed{' '}
          <span key={totalIndexed} className="sync-bump font-medium text-fg tabular-nums">
            {totalIndexed.toLocaleString()} {unitLabel}
          </span>{' '}
          <span className="text-fg-3">({rangeLabel})</span>{' '}
          <span className="text-fg-3">· Still indexing…</span>
        </p>
        {progress && (
          <div
            role="progressbar"
            aria-label={sourceName ? `${sourceName} sync progress` : 'Sync progress'}
            aria-valuemin={0}
            aria-valuemax={progress.max}
            aria-valuenow={progress.value}
            aria-valuetext={`${progress.value.toLocaleString()} of ${progress.max.toLocaleString()} ${unitLabel}`}
            className="mb-1 h-1 max-w-xs overflow-hidden rounded-full bg-fill-2"
          >
            <div
              className="h-full rounded-full bg-tint transition-[width] duration-500"
              style={{ width: `${progress.percent}%` }}
            />
          </div>
        )}
        <p className="text-footnote text-fg-3">
          Deep Research available now · results improve as more {unitLabel} are indexed
        </p>
      </div>
    );
  }

  // Idle — already has indexed items: show the corpus size + range or
  // "complete inbox" label, plus how long ago we last refreshed it.
  if (totalIndexed > 0) {
    const lastSyncLabel = formatTimeAgo(sync?.last_sync);
    const rangeLabel = isComplete
      ? 'complete inbox'
      : backlogRange;
    return (
      <div className="mt-0.5">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <p className="text-callout text-positive">
            Indexed {totalIndexed.toLocaleString()} {unitLabel}
            {rangeLabel && (
              <span className="text-fg-3">{' '}({rangeLabel})</span>
            )}
            {lastSyncLabel && (
              <span className="text-fg-3">{' · '}Last synced {lastSyncLabel}</span>
            )}
          </p>
          <Button variant="outline" size="xs" onClick={handleSync} disabled={syncing || disabled}>
            {syncing ? 'Syncing…' : 'Sync Now'}
            {nameSuffix}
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
            ? `Synced — no ${unitLabel} found`
            : 'Connected — not synced yet'}
        </p>
        <Button variant="outline" size="xs" onClick={handleSync} disabled={syncing || disabled}>
          {syncing ? 'Syncing…' : 'Sync Now'}
          {nameSuffix}
        </Button>
      </div>
      {hasSynced && connectorId === 'slack' && (
        <p className="mt-1 text-footnote text-fg-3">
          Tip: invite the bot to channels with /invite @ALP, then sync again.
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
 *  including the Gmail one the page folds into a single card. */
export function disconnectDescription(
  connectorId: string,
  name: string,
  unit: string,
  connectedIds: readonly string[],
): string {
  const gmail = GMAIL_SIGN_IN[connectorId];
  if (gmail && connectedIds.includes(gmail.partner)) {
    const kept = GMAIL_SIGN_IN[gmail.partner].method;
    return `ALP removes the saved ${name} connection that uses ${gmail.method}. ${name} stays connected with ${kept}, so the ${unit} ALP indexed stay. To delete them, disconnect ${name} again. Nothing changes in ${name} itself.`;
  }
  return `ALP deletes the ${unit} it indexed from ${name}, and its saved connection details. Nothing changes in ${name} itself. You can connect again later, but indexing starts over.`;
}

function DataSourcesSection() {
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
  // The source a disconnect confirmation is open for. Kept after the dialog
  // closes so its text does not change during the closing animation.
  const [disconnectTarget, setDisconnectTarget] = useState<{ id: string; name: string; description: string } | null>(null);
  const [confirmDisconnectOpen, setConfirmDisconnectOpen] = useState(false);
  const headingId = useId();

  const loadConnectors = useCallback(async () => {
    try {
      const list = await listConnectors();
      setCachedConnectors(
        list.map((c) => ({
          connector_id: c.connector_id,
          display_name: c.display_name,
          connected: c.connected,
          chunks: (c as any).chunks || 0,
          auth_type: c.auth_type,
        })),
      );
    } catch {
      // The periodic refresh will try again.
    }
  }, [setCachedConnectors]);

  const setConnectors = setCachedConnectors;

  // Poll sync status for connected sources
  const loadSyncStatuses = useCallback(async () => {
    const connected = connectors.filter((c) => c.connected);
    const statuses: Record<string, SyncStatus> = {};
    await Promise.all(
      connected.map(async (c) => {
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
    if (connectors.some((c) => c.connected)) {
      loadSyncStatuses();
      const interval = setInterval(loadSyncStatuses, 5000);
      return () => clearInterval(interval);
    }
  }, [connectors, loadSyncStatuses]);

  const [connectingId, setConnectingId] = useState<string | null>(null);
  const [connectStage, setConnectStage] = useState<string>('');
  const [connectError, setConnectError] = useState<string>('');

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
          message: err instanceof Error && err.message
            ? err.message
            : 'Check that the ALP server is running, then try again.',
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
    setLoading(true);
    setConnectingId(id);
    setConnectStage('Connecting…');
    setConnectError('');
    try {
      const resp = req === null ? null : await connectSource(id, req);

      // OAuth connectors (Google Drive/Calendar/Contacts/Gmail/Tasks): pasting
      // a Client ID / Secret only registers the app credentials. The backend
      // returns `oauth_required` with the path to the in-process consent flow,
      // which is the only path that actually mints an access token. Open it now
      // and wait for the callback to flip the connector to connected. Without
      // this the connector would stay "pending" forever — the exact #512 bug.
      if (req === null || resp?.status === 'oauth_required') {
        setConnectStage('Opening the sign-in page…');
        await startServerOAuth(id, resp?.oauth_start);
      }

      setConnectStage('Connected. Starting the first sync…');

      // Wait for connector to show as connected
      for (let i = 0; i < 20; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        const updated = await listConnectors();
        const target = updated.find((c) => c.connector_id === id);
        if (target?.connected) {
          setConnectors(updated.map((c) => ({
            connector_id: c.connector_id,
            display_name: c.display_name,
            connected: c.connected,
            chunks: (c as any).chunks || 0,
            auth_type: c.auth_type,
          })));
          break;
        }
        setConnectStage(i < 5 ? 'Authenticating…' : 'Waiting for the connection…');
      }

      // Trigger sync
      setConnectStage('Syncing data…');
      try {
        await triggerSync(id);
      } catch { /* sync may already be running */ }

      // Close form after a brief moment
      await new Promise((r) => setTimeout(r, 1500));
      setExpandedId(null);
      loadConnectors();
      loadSyncStatuses();
    } catch (err: any) {
      let errorMsg = err.message || 'Couldn’t connect. Check the details you entered, then try again.';
      if (id === 'gmail_imap' && (errorMsg.includes('auth') || errorMsg.includes('credentials') || errorMsg.includes('LOGIN'))) {
        errorMsg = 'Gmail didn’t accept the sign-in. Use a 16-character app password, not your regular Gmail password.';
      }
      setConnectError(errorMsg);
      setConnectStage('');
    } finally {
      setLoading(false);
      setConnectingId(null);
      setConnectStage('');
    }
  };

  // Merge the OAuth Gmail (`gmail`) and IMAP Gmail (`gmail_imap`) backend
  // connectors into a single user-facing Gmail card. IMAP is the default
  // flow (no Google Cloud setup needed); OAuth lives behind an "Advanced"
  // disclosure when the card is expanded. If both happen to be connected,
  // keep whichever has more indexed chunks so the active source still
  // surfaces its sync state.
  const unifiedConnectors = (() => {
    const gmail = connectors.find((c) => c.connector_id === 'gmail');
    const gmailImap = connectors.find((c) => c.connector_id === 'gmail_imap');
    if (!gmail || !gmailImap) return connectors;
    if (gmail.connected && !gmailImap.connected) {
      return connectors.filter((c) => c.connector_id !== 'gmail_imap');
    }
    if (gmailImap.connected && !gmail.connected) {
      return connectors.filter((c) => c.connector_id !== 'gmail');
    }
    if (gmail.connected && gmailImap.connected) {
      const dropId = gmail.chunks >= gmailImap.chunks ? 'gmail_imap' : 'gmail';
      return connectors.filter((c) => c.connector_id !== dropId);
    }
    // Neither connected — show only the IMAP card as the default flow.
    return connectors.filter((c) => c.connector_id !== 'gmail');
  })();

  const connected = unifiedConnectors.filter((c) => c.connected);
  const notConnectedBase = unifiedConnectors.filter((c) => !c.connected);
  // Always show the upload card in the not-connected list (it has no backend connector)
  const uploadEntry = { connector_id: 'upload', display_name: 'Upload / Paste', connected: false, chunks: 0, auth_type: 'local' };
  const notConnected = notConnectedBase.some((c) => c.connector_id === 'upload')
    ? notConnectedBase
    : [...notConnectedBase, uploadEntry];
  const connectorActionsBusy = loading || disconnectingId !== null;

  if (isFirstLoad) {
    return (
      <div className="flex flex-col gap-5">
        <section aria-busy="true">
          <p role="status" className="panel-label mb-2">
            Loading sources…
          </p>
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

  return (
    <div className="flex flex-col gap-5">
      {/* Connected sources */}
      {connected.length > 0 && (
        <section aria-labelledby={`${headingId}-connected`}>
          <h2 id={`${headingId}-connected`} className="panel-label mb-2 flex items-center gap-2">
            <span aria-hidden="true" className="inline-block size-1.5 rounded-full bg-positive" />
            Connected · {connected.length}
          </h2>
          <ul className="flex flex-col gap-2">
          {connected.map((c) => {
            const meta = metaFor(c.connector_id);
            const name = meta?.display_name ?? c.display_name;
            const unit = meta?.unitLabel || 'items';
            const sync = syncStatuses[c.connector_id];
            const hasError = !!sync?.error;
            const isStopping = sync?.state === 'stopping';
            return (
              <li
                key={c.connector_id}
                className={cn('panel flex items-center gap-3.5 px-4 py-3.5', hasError && 'border-danger/30')}
              >
                <SourceIcon id={c.connector_id} />
                <div className="min-w-0 flex-1">
                  <h3 className="text-sm font-semibold text-fg">{name}</h3>
                  <SyncStatusDisplay
                    chunks={c.chunks}
                    sync={sync}
                    unitLabel={unit}
                    connectorId={c.connector_id}
                    sourceName={name}
                    disabled={connectorActionsBusy}
                    onSyncTriggered={loadConnectors}
                  />
                  {disconnectError?.id === c.connector_id && (
                    <p role="alert" className="mt-1 text-footnote text-danger">
                      Couldn’t disconnect {name}. {disconnectError.message}
                    </p>
                  )}
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={connectorActionsBusy}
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
                      description: disconnectDescription(
                        c.connector_id,
                        name,
                        unit,
                        connectors.filter((x) => x.connected).map((x) => x.connector_id),
                      ),
                    });
                    setConfirmDisconnectOpen(true);
                  }}
                >
                  {disconnectingId === c.connector_id
                    ? isStopping ? 'Cleaning Up…' : 'Disconnecting…'
                    : isStopping ? 'Finish Disconnect' : 'Disconnect'}
                  <span className="sr-only"> {name}</span>
                </Button>
              </li>
            );
          })}
          </ul>
        </section>
      )}

      {/* Not connected list */}
      {notConnected.length > 0 && (
        <section aria-labelledby={`${headingId}-available`}>
          <h2 id={`${headingId}-available`} className="panel-label mb-2 flex items-center gap-2">
            <span aria-hidden="true" className="inline-block size-1.5 rounded-full bg-fg-3" />
            Available · {notConnected.length}
          </h2>
          <ul className="grid grid-cols-2 gap-2">
          {notConnected.map((c) => {
            const meta = metaFor(c.connector_id);
            const name = meta?.display_name ?? c.display_name;
            const isExpanded = expandedId === c.connector_id;
            const setupPanelId = `${headingId}-setup-${c.connector_id}`;
            const isConnectingThis = connectingId === c.connector_id;
            const showConnectError = !!connectError && connectingId === null && expandedId === c.connector_id;

            return (
              <li
                key={c.connector_id}
                className={cn('panel', isExpanded ? 'col-span-full' : 'border-dashed')}
              >
                <button
                  type="button"
                  aria-expanded={isExpanded}
                  aria-controls={isExpanded ? setupPanelId : undefined}
                  onClick={() => setExpandedId(isExpanded ? null : c.connector_id)}
                  className={PANEL_HEADER_BUTTON_CLASS}
                >
                  <SourceIcon id={c.connector_id} />
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-semibold text-fg">{name}</span>
                    <span className="mt-0.5 block text-footnote text-fg-3">
                      {meta?.description ?? 'Not connected'}
                    </span>
                  </span>
                  <span aria-hidden="true" className="flex shrink-0 items-center gap-1 text-callout font-medium text-fg-2">
                    {isExpanded ? <X size={14} /> : <Plus size={14} />}
                    {isExpanded ? 'Close' : 'Add'}
                  </span>
                </button>

                {isExpanded && c.connector_id === 'upload' && (
                  <div id={setupPanelId} className="border-t border-line p-3">
                    <p className={cn(HINT_CLASS, 'mb-2.5')}>
                      Paste text or upload files (.txt, .md, .pdf, .docx, .csv) to add them to your knowledge base.
                    </p>
                    <UploadForm onDone={loadConnectors} />
                  </div>
                )}

                {isExpanded && c.connector_id !== 'upload' && meta?.steps && (
                  <div id={setupPanelId} className="border-t border-line p-3">
                    <SetupSteps steps={meta.steps} />
                    {meta?.inputFields && (
                      <InlineConnectForm
                        fields={meta.inputFields}
                        loading={loading && connectingId === c.connector_id}
                        disabled={connectorActionsBusy}
                        onSubmit={(req) => handleConnect(c.connector_id, req)}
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
                        <summary className="w-fit cursor-pointer rounded text-footnote text-fg-2 hover:text-fg">
                          Having trouble?
                        </summary>
                        <ul className="mt-1 list-disc space-y-1 pl-4">
                          {meta.troubleshooting.map((tip: string, i: number) => (
                            <li key={i} className="text-footnote text-fg-2">
                              {tip}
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

                {isExpanded && c.connector_id !== 'upload' && !meta?.steps && (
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
          })}
          </ul>
        </section>
      )}

      <ConfirmDialog
        open={confirmDisconnectOpen}
        onOpenChange={setConfirmDisconnectOpen}
        title={`Disconnect ${disconnectTarget?.name ?? 'Source'}?`}
        description={disconnectTarget?.description}
        confirmLabel="Disconnect"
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
function SendBlueSection({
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
  const [step, setStep] = useState(0);
  const [apiKey, setApiKey] = useState('');
  const [apiSecret, setApiSecret] = useState('');
  const [phone, setPhone] = useState('');
  const [webhookUrl, setWebhookUrl] = useState('');
  const [webhookStatus, setWebhookStatus] = useState<'idle' | 'registering' | 'done' | 'error'>('idle');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [health, setHealth] = useState<any>(null);
  const baseId = useId();

  useEffect(() => {
    if (binding) {
      sendblueHealth().then(setHealth).catch(() => {});
    }
  }, [agentId, binding]);

  const registerWebhook = async () => {
    if (!webhookUrl.trim()) return;
    setWebhookStatus('registering');
    try {
      const url = webhookUrl.trim().replace(/\/+$/, '') + '/v1/channels/sendblue/webhook';
      await sendblueRegisterWebhook(apiKey.trim(), apiSecret.trim(), url);
      setWebhookStatus('done');
    } catch {
      setWebhookStatus('error');
    }
  };

  if (binding) {
    const cfg = (binding.config || {}) as Record<string, unknown>;
    return (
      <div className="panel mb-2.5 border-positive/25">
        <div className="flex items-center gap-3 px-3.5 py-3">
          <IconTile icon={Smartphone} />
          <div className="min-w-0 flex-1">
            <h2 className="text-sm font-semibold text-fg">{SENDBLUE_NAME}</h2>
            <p className="text-footnote text-positive">
              Active — text {(cfg.phone_number as string) || 'your number'} to chat
            </p>
          </div>
          <Button variant="outline" size="sm" onClick={() => onRemove(binding.id)}>
            Disconnect<span className="sr-only"> {SENDBLUE_NAME}</span>
          </Button>
        </div>
        {health && (
          <p className="border-t border-line px-3.5 py-2 text-footnote text-fg-2">
            Webhook: {health.webhook_registered ? 'registered' : 'not registered'}
            {health.phone_number && ` • ${health.phone_number}`}
          </p>
        )}
      </div>
    );
  }

  // Not active — setup wizard
  const steps = [
    {
      title: 'Get SendBlue API keys',
      content: (
        <div>
          <p className="mb-2 text-callout text-fg">
            SendBlue lets your agent send and receive iMessages and SMS. You need an account and API credentials.
          </p>
          <ol className="mb-2 flex flex-col gap-1.5 text-callout">
            <li>
              <SetupLink href="https://sendblue.co">
                1. Sign up at sendblue.co <span aria-hidden="true">→</span>
              </SetupLink>
            </li>
            <li>
              <SetupLink href="https://dashboard.sendblue.co/api-credentials">
                2. Go to your API Credentials page <span aria-hidden="true">→</span>
              </SetupLink>
            </li>
          </ol>
          <p className="mb-2 text-footnote text-fg-2">
            Copy the API key and API secret from the credentials page and paste them below.
          </p>
          <div className="flex flex-col gap-2">
            <div>
              <label htmlFor={`${baseId}-key`} className={LABEL_CLASS}>API key</label>
              <Input
                id={`${baseId}-key`}
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                autoComplete="off"
                spellCheck={false}
              />
            </div>
            <div>
              <label htmlFor={`${baseId}-secret`} className={LABEL_CLASS}>API secret</label>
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
      title: 'Enter your phone number',
      content: (
        <div>
          <p className="mb-2 text-callout text-fg">
            Which phone number should SendBlue use? This is the number people will text to reach your agent.
          </p>
          <label htmlFor={`${baseId}-phone`} className={LABEL_CLASS}>SendBlue phone number</label>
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
      title: 'Set up webhook (ngrok tunnel)',
      content: (
        <div>
          <p className="mb-2 text-callout text-fg">
            SendBlue needs a public URL to send incoming messages to your local server. Use ngrok to create a tunnel.
          </p>
          <ol className="mb-2.5 flex flex-col gap-1 rounded-lg border-l-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-relaxed text-fg-2">
            <li><strong>1.</strong> Open a terminal and run: <code className={CODE_CLASS}>ngrok http 8000</code></li>
            <li><strong>2.</strong> Copy the <code className={CODE_CLASS}>https://</code> forwarding URL (e.g. https://abc123.ngrok.io)</li>
            <li><strong>3.</strong> Paste it below and choose Register Webhook</li>
          </ol>
          <label htmlFor={`${baseId}-webhook`} className={LABEL_CLASS}>Public forwarding URL</label>
          <div className="flex gap-1.5">
            <Input
              id={`${baseId}-webhook`}
              type="url"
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
              {webhookStatus === 'registering' ? 'Registering…'
                : webhookStatus === 'done' ? 'Registered'
                : webhookStatus === 'error' ? 'Try Again'
                : 'Register Webhook'}
            </Button>
          </div>
          <div role="status">
            {webhookStatus === 'done' && (
              <p className="mt-1.5 text-footnote text-positive">
                Webhook registered. Incoming texts now go to your agent.
              </p>
            )}
          </div>
          {webhookStatus === 'error' && (
            <p role="alert" className="mt-1.5 text-footnote text-danger">
              Couldn’t register the webhook. Check the forwarding URL and your SendBlue API key and secret, then try again.
            </p>
          )}
          <p className="mt-2 text-footnote text-fg-3">
            Don’t have ngrok? <SetupLink href="https://ngrok.com/download">Download it free</SetupLink>. You can also skip this step and register the webhook later.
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
      await bindAgentChannel(agentId, 'sendblue', {
        api_key: apiKey.trim(),
        api_secret: apiSecret.trim(),
        phone_number: phone.trim(),
      });
      // If webhook was registered in the wizard, that's already done.
      // If not, try a best-effort registration with the provided URL.
      if (webhookUrl.trim() && webhookStatus !== 'done') {
        try {
          const url = webhookUrl.trim().replace(/\/+$/, '') + '/v1/channels/sendblue/webhook';
          await sendblueRegisterWebhook(apiKey.trim(), apiSecret.trim(), url);
        } catch { /* */ }
      }
      onDone();
      setStep(0);
      setApiKey('');
      setApiSecret('');
      setPhone('');
      setWebhookUrl('');
      setWebhookStatus('idle');
    } catch (err: any) {
      setError(
        err.message
          ? `Couldn’t connect SendBlue: ${err.message}`
          : 'Couldn’t connect SendBlue. Check your API key, secret and phone number, then try again.',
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
          <span className="block text-footnote text-fg-2">
            Let people text your agent from any phone
          </span>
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
            Step {step + 1} of {steps.length}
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
              <Button variant="outline" onClick={() => setStep(step - 1)}>Back</Button>
            )}
            {step < steps.length - 1 ? (
              <Button onClick={() => setStep(step + 1)} disabled={!steps[step]?.canAdvance}>
                Next
              </Button>
            ) : (
              <Button onClick={handleFinish} disabled={loading || !steps[step]?.canAdvance}>
                {loading ? 'Connecting…' : 'Connect'}
              </Button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function MessagingSection({ agentId }: { agentId: string }) {
  const [bindings, setBindings] = useState<ChannelBinding[]>([]);
  const [setupType, setSetupType] = useState<string | null>(null);
  const [formValues, setFormValues] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [setupError, setSetupError] = useState('');
  const [removeError, setRemoveError] = useState('');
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
    } catch {
      setSetupError(`Couldn’t connect ${ch.name}. Check both tokens, then try again.`);
    } finally { setLoading(false); }
  };

  const handleRemove = async (bindingId: string, name: string) => {
    setRemoveError('');
    try {
      await unbindAgentChannel(agentId, bindingId);
      loadBindings();
    } catch {
      setRemoveError(`Couldn’t disconnect ${name}. Check that the ALP server is running, then try again.`);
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
                  {binding ? ch.activeLabel(cfg) : ch.description}
                </p>
              </div>
              {binding ? (
                <div className="flex items-center gap-2">
                  <span className="rounded-full bg-positive/15 px-2 py-0.5 text-footnote font-semibold text-positive">
                    Active
                  </span>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => requestRemove(binding.id, ch.name, ch.disconnectDescription)}
                  >
                    Disconnect<span className="sr-only"> {ch.name}</span>
                  </Button>
                </div>
              ) : (
                <Button
                  size="sm"
                  variant={isSetup ? 'outline' : 'default'}
                  aria-expanded={isSetup}
                  aria-controls={isSetup ? setupId : undefined}
                  onClick={() => { setSetupType(isSetup ? null : ch.type); setFormValues({}); setSetupError(''); }}
                >
                  {isSetup ? 'Cancel' : 'Set Up'}
                  <span className="sr-only">{isSetup ? ` ${ch.name} setup` : ` ${ch.name}`}</span>
                </Button>
              )}
            </div>

            {binding && (
              <p className="flex items-start gap-1.5 border-t border-line bg-canvas px-3.5 py-2.5 text-footnote text-fg-2">
                <span aria-hidden="true" className="shrink-0">{'→'}</span>
                <span>{ch.howToUse(cfg)}</span>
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
                <ol className="mb-3 flex flex-col gap-1 rounded-lg border-l-[3px] border-line-strong bg-fill-1 px-2.5 py-2 text-footnote leading-normal text-fg-2">
                  {ch.setupSteps.map((s, i) => {
                    if (s.startsWith('COPYABLE:')) {
                      const text = s.slice(9);
                      return (
                        <li key={i} className="my-1">
                          <div
                            role="region"
                            aria-label="Slack app manifest"
                            tabIndex={0}
                            className="max-h-20 overflow-y-auto rounded-md border border-line bg-canvas px-2.5 py-2 font-mono text-footnote leading-snug break-all text-fg"
                          >
                            <CopyButton text={text} what="Slack app manifest" className="sticky top-0 float-right ml-2" />
                            {text}
                          </div>
                        </li>
                      );
                    }
                    return <li key={i}>{s}</li>;
                  })}
                </ol>
                <div className="flex flex-col gap-2">
                  {ch.fields.map((field) => {
                    const fieldId = `${setupId}-${field.key}`;
                    return (
                      <div key={field.key}>
                        <label htmlFor={fieldId} className={LABEL_CLASS}>
                          {field.label}
                          {field.required && <span aria-hidden="true"> *</span>}
                        </label>
                        <Input
                          id={fieldId}
                          type={field.type || 'text'}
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
                  {loading ? 'Connecting…' : 'Connect'}
                </Button>
              </form>
            )}
          </div>
        );
      })}

      <ConfirmDialog
        open={confirmRemoveOpen}
        onOpenChange={setConfirmRemoveOpen}
        title={`Disconnect ${removeTarget?.name ?? 'Channel'}?`}
        description={removeTarget?.description}
        confirmLabel="Disconnect"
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
  const [stats, setStats] = useState<MemoryStats | null>(null);
  const [statsError, setStatsError] = useState('');

  // Search
  const [searchQuery, setSearchQuery] = useState('');
  const [searchResults, setSearchResults] = useState<MemorySearchResult[]>([]);
  const [searching, setSearching] = useState(false);
  const [searchDone, setSearchDone] = useState(false);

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
          error instanceof Error && error.message
            ? error.message
            : 'Couldn’t reach the memory backend. Check that the ALP server is running.',
        );
      });
  }, []);

  useEffect(() => {
    loadStats();
    statsInterval.current = setInterval(loadStats, 10000);
    return () => { if (statsInterval.current) clearInterval(statsInterval.current); };
  }, [loadStats]);

  const handleSearch = async () => {
    if (!searchQuery.trim()) return;
    setSearching(true);
    setSearchDone(false);
    try {
      const results = await searchMemory(searchQuery.trim());
      setSearchResults(results || []);
      setSearchDone(true);
    } catch {
      setSearchResults([]);
      setSearchDone(true);
    } finally {
      setSearching(false);
    }
  };

  const handleBrowse = async () => {
    if (isTauri()) {
      try {
        const { open } = await import('@tauri-apps/plugin-dialog');
        const selected = await open({ directory: true, multiple: false, title: 'Select folder to index' });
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
      setIndexResult(`Indexed ${res.chunks_indexed} chunk${res.chunks_indexed !== 1 ? 's' : ''}.`);
      setIndexPath('');
      loadStats();
    } catch (err: any) {
      setIndexError(err.message || 'Couldn’t index the folder. Check the path, then try again.');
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
      setStoreResult('Saved to memory.');
      setStoreContent('');
      loadStats();
    } catch (err: any) {
      setStoreError(err.message || 'Couldn’t store the text. Check that the memory backend is running, then try again.');
    } finally {
      setStoring(false);
    }
  };

  const searchHeadingId = `${baseId}-search`;
  const resultCount = searchResults.length;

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
              <h2 id={`${baseId}-stats`} className="text-sm font-semibold text-fg">Memory Backend</h2>
              {statsError ? (
                <div className="mt-0.5">
                  <p role="alert" className="text-xs break-words text-danger">{statsError}</p>
                  <Button variant="link" size="xs" onClick={loadStats} className="mt-1 h-auto px-0">
                    Try Again
                  </Button>
                </div>
              ) : stats ? (
                <div className="mt-0.5 flex items-center gap-2">
                  <span
                    aria-hidden="true"
                    className={cn('size-1.5 rounded-full', stats.entries > 0 ? 'bg-positive' : 'bg-fg-3')}
                  />
                  <span className="text-xs text-fg-2">
                    {stats.backend} &middot; {stats.entries.toLocaleString()} {stats.entries === 1 ? 'chunk' : 'chunks'}
                  </span>
                </div>
              ) : (
                <p role="status" className="mt-0.5 text-xs text-fg-3">Connecting…</p>
              )}
            </div>
          </div>
          {stats && stats.entries > 0 && (
            <div className="shrink-0 text-right">
              <div className="text-lg font-bold text-fg tabular-nums">
                {stats.entries.toLocaleString()}
              </div>
              <div className="text-footnote text-fg-3">indexed</div>
            </div>
          )}
        </div>
      </section>

      {/* Search */}
      <section aria-labelledby={searchHeadingId} className={CARD_CLASS}>
        <div className="mb-3 flex items-center gap-2">
          <Search aria-hidden="true" size={14} className="text-fg-3" />
          <h2 id={searchHeadingId} className="text-sm font-semibold text-fg">Search Memory</h2>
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
            placeholder="What are you looking for?"
            className="h-9 flex-1"
          />
          <Button type="submit" size="lg" className="px-4" disabled={searching || !searchQuery.trim()}>
            {searching
              ? <Loader2 aria-hidden="true" className="animate-spin" />
              : <Search aria-hidden="true" />}
            {searching ? 'Searching…' : 'Search'}
          </Button>
        </form>

        <p role="status" className="sr-only">
          {searchDone && !searching
            ? resultCount === 0
              ? 'No memories match that search.'
              : `${resultCount} ${resultCount === 1 ? 'memory matches' : 'memories match'} that search.`
            : ''}
        </p>

        {/* Results */}
        {searchDone && resultCount === 0 && (
          <div className="flex flex-col items-center gap-1.5 py-6 text-center">
            <Search aria-hidden="true" size={20} className="text-fg-3" />
            <p className="text-callout text-fg-2">No memories match that search.</p>
            <p className="text-footnote text-fg-3">
              Try other words, or add content with Index Folder or Store Text below.
            </p>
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
                    {(r.score * 100).toFixed(0)}% match
                  </span>
                  {r.metadata?.source != null && (
                    <span className="text-footnote text-fg-3">
                      {String(r.metadata.source)}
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
            <h2 id={`${baseId}-index`} className="text-sm font-semibold text-fg">Index Folder</h2>
          </div>
          <p id={`${baseId}-index-hint`} className="mb-3 text-xs text-fg-2">
            Scan a folder and index all supported files into memory.
          </p>
          <label htmlFor={`${baseId}-index-path`} className="sr-only">Folder path</label>
          <div className="mb-2 flex gap-2">
            <Input
              id={`${baseId}-index-path`}
              aria-describedby={`${baseId}-index-hint`}
              value={indexPath}
              onChange={(e) => setIndexPath(e.target.value)}
              placeholder="~/Documents/notes"
              spellCheck={false}
              className="h-9 flex-1"
            />
            {isTauri() && (
              <Button variant="outline" size="lg" onClick={handleBrowse}>
                <FolderOpen aria-hidden="true" />
                Browse…
              </Button>
            )}
          </div>
          <Button size="lg" className="w-full" onClick={handleIndex} disabled={indexing || !indexPath.trim()}>
            {indexing && <Loader2 aria-hidden="true" className="animate-spin" />}
            {indexing ? 'Indexing…' : 'Index Folder'}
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
            <h2 id={`${baseId}-store`} className="text-sm font-semibold text-fg">Store Text</h2>
          </div>
          <p id={`${baseId}-store-hint`} className="mb-3 text-xs text-fg-2">
            Paste any text to add directly to your memory store.
          </p>
          <label htmlFor={`${baseId}-store-text`} className="sr-only">Text to store</label>
          <textarea
            id={`${baseId}-store-text`}
            aria-describedby={`${baseId}-store-hint`}
            value={storeContent}
            onChange={(e) => setStoreContent(e.target.value)}
            placeholder="Paste or type content here…"
            rows={4}
            className={cn(FIELD_CLASS, 'mb-2 min-h-20 resize-y')}
          />
          <Button size="lg" className="w-full" onClick={handleStore} disabled={storing || !storeContent.trim()}>
            {storing && <Loader2 aria-hidden="true" className="animate-spin" />}
            {storing ? 'Storing…' : 'Store Text'}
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

const PAGE_TABS: ReadonlyArray<{ id: DataSourcesTab; label: string }> = [
  { id: 'sources', label: 'Data Sources' },
  { id: 'messaging', label: 'Messaging Channels' },
  { id: 'memory', label: 'Memory' },
];
const PAGE_TAB_IDS: readonly DataSourcesTab[] = PAGE_TABS.map((t) => t.id);

export function DataSourcesPage() {
  const [agents, setAgents] = useState<ManagedAgent[]>([]);
  const [agentsLoaded, setAgentsLoaded] = useState(false);
  const [activeTab, setActiveTab] = useState<DataSourcesTab>('sources');
  const [creatingAgent, setCreatingAgent] = useState(false);
  const [agentError, setAgentError] = useState(false);
  const tabs = useTabs(PAGE_TAB_IDS, activeTab, setActiveTab, 'data-sources');

  const loadAgents = useCallback(() => {
    fetchManagedAgents()
      .then(setAgents)
      .catch(() => {})
      .finally(() => setAgentsLoaded(true));
  }, []);

  useEffect(() => { loadAgents(); }, [loadAgents]);

  // ChatArea opens this page on a given tab: it navigates here, then
  // dispatches `switch-tab` with the tab id as the detail.
  useEffect(() => {
    const onSwitchTab = (event: Event) => {
      const tab = parseDataSourcesTab((event as CustomEvent<unknown>).detail);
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
    try {
      const agent = await createManagedAgent({
        name: "My Assistant",
        template_id: "personal_deep_research",
      });
      setAgents((prev) => [...prev, agent]);
      return agent.id;
    } catch {
      setAgentError(true);
      return null;
    } finally {
      setCreatingAgent(false);
    }
  }, [firstAgent]);

  // Auto-create agent when switching to messaging tab, once the agent list
  // has loaded (so an existing agent is never duplicated) and not again
  // after a failure (the person retries).
  useEffect(() => {
    if (agentsLoaded && shouldAutoCreateAgent({
      tab: activeTab,
      hasAgent: !!firstAgent,
      creating: creatingAgent,
      failed: agentError,
    })) {
      ensureAgent();
    }
  }, [activeTab, agentsLoaded, firstAgent, creatingAgent, agentError, ensureAgent]);

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="mx-auto max-w-5xl">
      <header className="mb-6">
        <h1 className="text-lg font-semibold text-fg">
          Data Sources, Channels &amp; Memory
        </h1>
        <p className="mt-2 max-w-2xl text-sm text-fg-2">
          Connect personal data so the assistant can search across everything, and set up messaging channels to chat from your phone.
        </p>
      </header>

      <div
        role="tablist"
        aria-label="Data sources, channels and memory"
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
              {tab.label}
              {isActive && (
                <motion.span
                  aria-hidden="true"
                  layoutId="data-sources-tab-indicator"
                  className="absolute right-0 -bottom-px left-0 h-0.5 bg-tint"
                  transition={{ type: 'spring', stiffness: 380, damping: 30 }}
                />
              )}
            </button>
          );
        })}
      </div>

      <div {...tabs.panelProps(activeTab)} className="rounded-lg focus-visible:outline-offset-4">
        {activeTab === 'sources' && <DataSourcesSection />}
        {activeTab === 'messaging' && (
          firstAgent ? (
            <MessagingSection agentId={firstAgent.id} />
          ) : agentError && !creatingAgent ? (
            <div role="alert" className="flex flex-col items-start gap-2 rounded-xl border border-line bg-elevated p-4">
              <p className="text-sm font-medium text-fg">Couldn’t set up an assistant for messaging channels.</p>
              <p className="text-callout text-fg-2">
                Channels deliver messages to an assistant. Check that the ALP server is running, then try again.
              </p>
              <Button variant="outline" size="sm" onClick={() => void ensureAgent()}>
                Try Again
              </Button>
            </div>
          ) : (
            <div role="status" className="flex items-center gap-3 p-4 text-sm text-fg-2">
              <Loader2 aria-hidden="true" size={16} className="animate-spin text-tint" />
              {creatingAgent ? 'Setting up your assistant…' : 'Loading channels…'}
            </div>
          )
        )}
        {activeTab === 'memory' && <MemorySection />}
      </div>
      </div>
    </div>
  );
}
