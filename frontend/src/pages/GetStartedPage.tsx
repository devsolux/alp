import { useTranslation } from '@/lib/i18n';
import { useState, useMemo, useEffect, useId } from 'react';
import { useNavigate } from 'react-router';
import {
  Download,
  Terminal,
  Globe,
  Monitor,
  Apple,
  ChevronDown,
  ChevronRight,
  Copy,
  Check,
  Cpu,
  CheckCircle2,
  Keyboard,
  MessageSquare,
  ArrowRight,
} from 'lucide-react';
import { isTauri, checkHealth } from '../lib/api';
import { AppIcon } from '@/components/AppIcon';
import { KeyboardShortcutList } from '@/components/KeyboardShortcutList';

const GITHUB_BASE =
  'https://github.com/devsolux/alp/releases/latest/download';

interface Platform {
  id: string;
  /** The English source of the platform's name, translated where it is shown. */
  label: string;
  file: string;
  icon: typeof Apple;
}

const PLATFORMS: Platform[] = [
  {
    id: 'mac-arm',
    label: 'macOS (Apple Silicon)',
    file: 'ALP_universal.dmg',
    icon: Apple,
  },
  {
    id: 'mac-intel',
    label: 'macOS (Intel)',
    file: 'ALP_universal.dmg',
    icon: Apple,
  },
  {
    id: 'windows',
    label: 'Windows (64-bit)',
    file: 'ALP_x64-setup.exe',
    icon: Monitor,
  },
  {
    id: 'linux-deb',
    label: 'Linux (DEB)',
    file: 'ALP_amd64.deb',
    icon: Terminal,
  },
  {
    id: 'linux-rpm',
    label: 'Linux (RPM)',
    file: 'ALP_x86_64.rpm',
    icon: Terminal,
  },
];

type DeployContext = 'hosted' | 'desktop' | 'selfhosted';

function detectContext(): DeployContext {
  if (isTauri()) return 'desktop';
  const host = window.location.hostname;
  if (host === 'localhost' || host === '127.0.0.1' || host === '0.0.0.0') {
    return 'selfhosted';
  }
  return 'hosted';
}

function detectPlatform(): string {
  const ua = navigator.userAgent.toLowerCase();
  const platform = navigator.platform?.toLowerCase() || '';

  if (platform.includes('mac') || ua.includes('macintosh')) {
    try {
      const canvas = document.createElement('canvas');
      const gl = canvas.getContext('webgl');
      if (gl) {
        const ext = gl.getExtension('WEBGL_debug_renderer_info');
        if (ext) {
          const renderer = gl.getParameter(ext.UNMASKED_RENDERER_WEBGL);
          if (renderer && /apple m/i.test(renderer)) return 'mac-arm';
        }
      }
    } catch {}
    return 'mac-arm';
  }
  if (platform.includes('win') || ua.includes('windows')) return 'windows';
  if (ua.includes('ubuntu') || ua.includes('debian')) return 'linux-deb';
  if (ua.includes('linux')) return 'linux-deb';
  return 'mac-arm';
}

/** The primary call to action on this page. */
const PRIMARY_ACTION_CLASS =
  'inline-flex cursor-pointer items-center gap-2.5 rounded-xl bg-tint px-6 py-3 text-sm font-medium text-on-tint transition-colors hover:bg-tint-hover motion-reduce:transition-none';

function CodeBlock({ code, label }: { code: string; label: string }) {
  const t = useTranslation();
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    navigator.clipboard.writeText(code).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }).catch(() => {
      // Clipboard access was refused; the text stays selectable.
    });
  };

  return (
    <div className="group relative overflow-x-auto rounded-lg bg-fill-2 px-4 py-3 pe-12 font-mono text-sm text-fg">
      <pre className="break-all whitespace-pre-wrap select-text">{code}</pre>
      {/* Hidden until hover, but always shown on focus and on touch screens. */}
      <button
        type="button"
        onClick={handleCopy}
        aria-label={label}
        title={label}
        className="absolute top-2 end-2 cursor-pointer rounded-md bg-fill-1 p-1.5 text-fg-2 opacity-0 transition-opacity group-focus-within:opacity-100 group-hover:opacity-100 hover:text-fg focus-visible:opacity-100 pointer-coarse:opacity-100 motion-reduce:transition-none"
      >
        {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
      </button>
      <span role="status" className="sr-only">{copied ? t('Copied') : ''}</span>
    </div>
  );
}

function Section({
  icon: Icon,
  title,
  children,
  defaultOpen = false,
}: {
  icon: typeof Terminal;
  title: string;
  children: React.ReactNode;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const panelId = useId();
  const Chevron = open ? ChevronDown : ChevronRight;

  return (
    <div className="overflow-hidden rounded-xl border border-line">
      <h2>
        <button
          type="button"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
          aria-controls={open ? panelId : undefined}
          className={`flex w-full cursor-pointer items-center gap-3 px-5 py-4 text-start transition-colors hover:bg-fill-1 motion-reduce:transition-none ${open ? 'bg-fill-1' : 'bg-elevated'}`}
        >
          <span
            aria-hidden="true"
            className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-fill-2 text-fg-2"
          >
            <Icon size={16} />
          </span>
          <span className="flex-1 text-sm font-medium text-fg">{title}</span>
          <Chevron size={16} aria-hidden="true" className={`text-fg-3 ${open ? '' : 'rtl:-scale-x-100'}`} />
        </button>
      </h2>
      {open && (
        <div id={panelId} className="flex flex-col gap-3 bg-elevated px-5 pt-3 pb-5">
          {children}
        </div>
      )}
    </div>
  );
}

function Hero({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="mb-14 text-center">
      <AppIcon size={64} className="mx-auto mb-5" />
      <h1 className="mb-2 text-3xl font-bold text-fg">{title}</h1>
      {children}
    </div>
  );
}

function VersionBadge() {
  const t = useTranslation();
  return (
    <span className="inline-block rounded-full bg-fill-2 px-2.5 py-1 font-mono text-xs text-fg-2">
      {t('Version {1}', { 1: __APP_VERSION__ })}
    </span>
  );
}

// ---------------------------------------------------------------------------
// Hosted view: visitor on a deployed website
// ---------------------------------------------------------------------------
function HostedView() {
  const t = useTranslation();
  const navigate = useNavigate();
  const [healthy, setHealthy] = useState<boolean | null>(null);

  useEffect(() => {
    checkHealth().then(setHealthy);
  }, []);

  return (
    <Hero title="ALP">
      <p className="mx-auto mb-6 max-w-md text-sm leading-relaxed text-fg-2">
        {t('Private AI that runs on your hardware. Chat, tools, agents, and energy profiling — no cloud required.')}
      </p>

      <div role="status">
        {healthy === true && (
          <div className="flex items-center justify-center gap-2 text-sm text-positive">
            <CheckCircle2 size={16} aria-hidden="true" />
            <span>{t('The server is running.')}</span>
          </div>
        )}
        {healthy === false && (
          <div className="mt-4 inline-flex items-center gap-2 rounded-lg bg-danger/10 px-4 py-2 text-sm text-danger">
            {t('The ALP server isn’t responding. If it’s still starting, wait a moment and reload this page.')}
          </div>
        )}
        {healthy === null && <div className="text-sm text-fg-2">{t('Checking the server…')}</div>}
      </div>

      {healthy === true && (
        <button type="button" onClick={() => navigate('/')} className={`mt-4 ${PRIMARY_ACTION_CLASS}`}>
          <MessageSquare size={18} aria-hidden="true" />
          {t('Start Chatting')}
          <ArrowRight size={16} aria-hidden="true" className="rtl:-scale-x-100" />
        </button>
      )}
    </Hero>
  );
}

// ---------------------------------------------------------------------------
// Desktop view: running in the Tauri app
// ---------------------------------------------------------------------------
function DesktopView() {
  const t = useTranslation();
  const navigate = useNavigate();

  return (
    <>
      <Hero title={t('ALP Desktop')}>
        <p className="mx-auto mb-4 max-w-md text-sm leading-relaxed text-fg-2">
          {t('Your local AI is ready. Everything runs on your device — no data leaves your machine.')}
        </p>
        <VersionBadge />
      </Hero>

      <div className="mb-8 rounded-xl border border-line bg-elevated p-6 text-center">
        <div className="mb-2 flex items-center justify-center gap-2 text-positive">
          <CheckCircle2 size={18} aria-hidden="true" />
          <span className="text-sm font-medium">{t('All systems running')}</span>
        </div>
        <p className="mb-5 text-xs text-fg-2">{t('Ollama inference engine, API server, and AI model are active.')}</p>
        <button type="button" onClick={() => navigate('/')} className={PRIMARY_ACTION_CLASS}>
          <MessageSquare size={18} aria-hidden="true" />
          {t('Start Chatting')}
          <ArrowRight size={16} aria-hidden="true" className="rtl:-scale-x-100" />
        </button>
      </div>

      <div className="mb-8 flex flex-col gap-3">
        <Section icon={Keyboard} title={t('Keyboard Shortcuts')} defaultOpen>
          <KeyboardShortcutList desktop />
        </Section>
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------
// Self-hosted view: running on localhost (manual setup)
// ---------------------------------------------------------------------------
function SelfHostedView() {
  const t = useTranslation();
  const detectedId = useMemo(() => detectPlatform(), []);
  const primary = PLATFORMS.find((p) => p.id === detectedId) || PLATFORMS[0];
  const others = PLATFORMS.filter((p) => p.id !== primary.id);

  return (
    <>
      <Hero title="ALP">
        <p className="mx-auto mb-4 max-w-md text-sm leading-relaxed text-fg-2">
          {t('Private AI that runs on your hardware. Chat, tools, agents, and energy profiling — no cloud required.')}
        </p>
        <VersionBadge />
      </Hero>

      {/* Desktop Download */}
      <section aria-labelledby="get-started-desktop" className="mb-10">
        <div className="rounded-xl border border-line bg-elevated p-8 text-center">
          <div className="mb-1 flex items-center justify-center gap-2">
            <Monitor size={18} aria-hidden="true" className="text-fg-2" />
            <h2 id="get-started-desktop" className="text-base font-semibold text-fg">{t('Desktop App')}</h2>
          </div>
          <p className="mb-6 text-xs text-fg-2">{t('One-click install. Bundles Ollama and the server — no setup required.')}</p>

          <a href={`${GITHUB_BASE}/${primary.file}`} className={PRIMARY_ACTION_CLASS}>
            <Download size={18} aria-hidden="true" />
            {t('Download for {1}', { 1: t(primary.label) })}
          </a>

          <div className="mt-4 flex flex-wrap items-center justify-center gap-x-4 gap-y-1">
            <span className="text-xs text-fg-2">{t('Or')}</span>
            {others.map((p) => (
              <a
                key={p.id}
                href={`${GITHUB_BASE}/${p.file}`}
                className="text-xs text-fg-2 underline underline-offset-2 transition-colors hover:text-tint motion-reduce:transition-none"
              >
                {t(p.label)}
              </a>
            ))}
          </div>
        </div>
      </section>

      {/* CLI + Browser sections */}
      <div className="mb-10 flex flex-col gap-3">
        <Section icon={Terminal} title={t('Command Line (macOS / Linux)')} defaultOpen>
          <p className="text-xs text-fg-2">{t('Clone and install (Python 3.13+ required):')}</p>
          <CodeBlock code={"git clone https://github.com/devsolux/alp.git\ncd alp\nuv sync"} label={t('Copy install commands')} />
          <p className="mt-1 text-xs text-fg-2">{t('Then get started:')}</p>
          <CodeBlock code={"alp init\nalp doctor\nalp chat"} label={t('Copy first-run commands')} />
        </Section>

        <Section icon={Globe} title={t('Browser App (Self-Hosted)')}>
          <p className="text-xs text-fg-2">{t('Launch the API server to get the full UI in your browser:')}</p>
          <CodeBlock code={"git clone https://github.com/devsolux/alp.git\ncd alp\nuv sync --extra desktop\nalp serve --port 8000"} label={t('Copy server commands')} />
          <p className="text-xs text-fg-2">
            {t('The chat, dashboard, energy profiling, and cost comparison all run locally on your machine.')}
          </p>
        </Section>

        <Section icon={Globe} title={t('Docker (Cloud / VPS Deploy)')}>
          <p className="text-xs text-fg-2">{t('Deploy with Docker Compose for a zero-setup hosted instance:')}</p>
          <CodeBlock code={"git clone https://github.com/devsolux/alp.git\ncd alp\ndocker compose -f deploy/docker/docker-compose.yml up -d"} label={t('Copy Docker commands')} />
          <p className="text-xs text-fg-2">
            {t('This starts both the API server and Ollama. The web UI is bundled and served automatically at port 8000.')}
          </p>
        </Section>
      </div>

      {/* System Requirements */}
      <section aria-labelledby="get-started-requirements" className="rounded-xl border border-line bg-fill-1 px-6 py-5">
        <div className="mb-3 flex items-center gap-2">
          <Cpu size={14} aria-hidden="true" className="text-fg-2" />
          <h2 id="get-started-requirements" className="text-sm font-semibold text-fg">{t('System Requirements')}</h2>
        </div>
        <dl className="grid grid-cols-1 gap-3 text-xs text-fg-2 sm:grid-cols-3">
          <div>
            <dt className="mb-0.5 font-medium text-fg">{t('Desktop App')}</dt>
            <dd>{t('No prerequisites — everything is bundled')}</dd>
          </div>
          <div>
            <dt className="mb-0.5 font-medium text-fg">{t('CLI / Self-Hosted')}</dt>
            <dd>{t('Python 3.13+ and an inference engine (Ollama recommended)')}</dd>
          </div>
          <div>
            <dt className="mb-0.5 font-medium text-fg">{t('Memory')}</dt>
            <dd>{t('8 GB+ RAM recommended')}</dd>
          </div>
        </dl>
      </section>
    </>
  );
}

// ---------------------------------------------------------------------------
// Main page — delegates to the context-appropriate view
// ---------------------------------------------------------------------------

export function GetStartedPage() {
  const context = useMemo(detectContext, []);

  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto max-w-2xl px-6 py-16">
        {context === 'hosted' && <HostedView />}
        {context === 'desktop' && <DesktopView />}
        {context === 'selfhosted' && <SelfHostedView />}
      </div>
    </div>
  );
}
