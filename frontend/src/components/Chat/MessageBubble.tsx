import { useLocale, useTranslation } from '@/lib/i18n';
import { useState, useMemo, type MouseEvent } from 'react';
import ReactMarkdown from 'react-markdown';
import rehypeHighlight from 'rehype-highlight';
import rehypeKatex from 'rehype-katex';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import 'katex/dist/katex.min.css';
import { Copy, Check } from 'lucide-react';
import { toast } from 'sonner';
import { AudioPlayer } from './AudioPlayer';
import { ToolCallCard } from './ToolCallCard';
import { ApprovalCard } from './ApprovalCard';
import { ResearchTimeline } from './ResearchTimeline';
import { rehypeCitations } from '../../lib/rehype-citations';
import { XRayFooter } from './XRayFooter';
import { SpeakMessageButton } from './SpeakMessageButton';
import type { ChatMessage } from '../../types';
import { stripThinkTags } from '../../lib/message-text';
import { isTauri, openExternalUrl } from '@/lib/api';
import { resolveLocale, translator } from '@/lib/locale';
import { useAppStore } from '@/lib/store';
import { errorText } from '@/lib/error-text';

interface Props {
  message: ChatMessage;
  isLive?: boolean;
}

function getTextContent(node: any): string {
  if (typeof node === 'string' || typeof node === 'number') {
    return String(node);
  }
  if (Array.isArray(node)) {
    return node.map(getTextContent).join('');
  }
  if (node?.props?.children) {
    return getTextContent(node.props.children);
  }
  return '';
}

// Each block picks its own direction from its first strong character, so an
// Arabic paragraph next to English text renders end-to-left with its
// punctuation in place. Code blocks explicitly stay start-to-right.
const AUTO_DIR_TAGS = ['p', 'li', 'ul', 'ol', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'th', 'td'] as const;

const autoDirComponents = Object.fromEntries(
  AUTO_DIR_TAGS.map((Tag) => [
    Tag,
    ({ node: _node, ...props }: any) => <Tag dir="auto" {...props} />,
  ]),
);

/**
 * Links in model output (and citation pills) open outside the app. In the
 * desktop app a plain click would replace the whole window with the remote
 * page -- no address bar, no way back -- so a prompt-injected answer could put
 * a look-alike page in ALP's trusted window. Hand the link to the system
 * browser instead. In-page fragments (footnotes) keep their default behaviour.
 */
export function MarkdownLink({ node: _node, href, children, ...props }: any) {
  if (typeof href !== 'string' || href === '' || href.startsWith('#')) {
    return <a {...props} href={href}>{children}</a>;
  }

  const handleClick = (event: MouseEvent<HTMLAnchorElement>) => {
    if (!isTauri()) return; // target=_blank + rel=noopener handle the browser
    event.preventDefault();
    openExternalUrl(href).catch((err: unknown) => {
      // Look the language up when opening fails, as the store's own toasts do.
      // That keeps this component free of hooks, so it also works as a plain function.
      const t = translator(resolveLocale(useAppStore.getState().settings.language));
      toast.error(errorText(err, t, t('Could not open the link.')));
    });
  };

  return (
    <a {...props} href={href} target="_blank" rel="noopener noreferrer" onClick={handleClick}>
      {children}
    </a>
  );
}

// A base no page is served from: only a relative `src` keeps its origin.
const RELATIVE_BASE = 'http://relative.invalid';

/**
 * Images in model output. Loading a remote image is a request nobody clicked,
 * and a prompt-injected answer can put chat text in its URL. Only images ALP
 * serves itself load; any other shows as its text, with the address on hover.
 */
export function MarkdownImage({ src, alt }: { src?: unknown; alt?: string }) {
  if (typeof src !== 'string' || src === '') return null;
  let own = false;
  try {
    own = new URL(src, RELATIVE_BASE).origin === RELATIVE_BASE;
  } catch {
    // Not a URL: show the text.
  }
  if (own) return <img src={src} alt={alt ?? ''} />;
  return <span className="text-fg-2" title={src}>[{alt || src}]</span>;
}

/** How every view renders the links and images of model output. */
export const untrustedMarkdownComponents = { a: MarkdownLink, img: MarkdownImage };

/** Copy text and confirm in place. Fails visibly instead of silently. */
function useCopy(): [boolean, (text: string) => void] {
  const t = useTranslation();
  const [copied, setCopied] = useState(false);
  const copy = (text: string) => {
    navigator.clipboard.writeText(text).then(
      () => {
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      },
      () => toast.error(t('Couldn’t copy to the clipboard. Select the text and copy it instead.')),
    );
  };
  return [copied, copy];
}

function CodeBlockPre({ children, ...props }: any) {
  const t = useTranslation();
  const [copied, copy] = useCopy();
  const codeElement = Array.isArray(children) ? children[0] : children;
  const className = codeElement?.props?.className || '';
  const match = /language-([\w-]+)/.exec(className);
  const lang = match ? match[1] : '';
  const code = getTextContent(codeElement?.props?.children).replace(/\n$/, '');

  return (
    <div
      className="code-block-wrapper relative my-3 overflow-hidden rounded-lg border border-line-subtle"
      dir="ltr"
    >
      <div className="flex items-center justify-between bg-fill-1 py-1 pe-1.5 ps-3.5 text-xs text-fg-3">
        <span className="font-mono">{lang || t('code')}</span>
        <button
          type="button"
          onClick={() => copy(code)}
          aria-label={copied ? t('Copied') : t('Copy {1}', { 1: lang || t('code') })}
          className="flex items-center gap-1 rounded-md px-2 py-1 text-fg-3 transition-colors hover:bg-fill-2 hover:text-fg"
        >
          {copied ? <Check size={12} aria-hidden="true" /> : <Copy size={12} aria-hidden="true" />}
          <span aria-hidden="true">{copied ? t('Copied') : t('Copy')}</span>
        </button>
      </div>
      <pre {...props} style={{ margin: 0, borderRadius: 0 }}>
        {children}
      </pre>
    </div>
  );
}

function CopyMessageButton({ content }: { content: string }) {
  const t = useTranslation();
  const [copied, copy] = useCopy();

  return (
    <button
      type="button"
      onClick={() => copy(content)}
      aria-label={copied ? t('Copied') : t('Copy answer')}
      title={copied ? t('Copied') : t('Copy answer')}
      className="inline-flex size-7 items-center justify-center rounded-md text-fg-3 transition-colors hover:bg-fill-1 hover:text-fg"
    >
      {copied ? <Check size={15} className="text-positive" aria-hidden="true" /> : <Copy size={15} aria-hidden="true" />}
    </button>
  );
}

export function MessageBubble({ message, isLive = false }: Props) {
  const t = useTranslation();
  const locale = useLocale();
  const isUser = message.role === 'user';

  const cleanContent = useMemo(() => stripThinkTags(message.content), [message.content]);

  // Build a ref→source lookup once per render. Memoized so the rehype plugin
  // identity stays stable until the source list actually changes.
  const sourcesMap = useMemo(() => {
    const m = new Map<number, NonNullable<ChatMessage['researchSources']>[number]>();
    for (const s of message.researchSources ?? []) {
      if (typeof s.ref === 'number') m.set(s.ref, s);
    }
    return m;
  }, [message.researchSources]);

  const rehypePlugins = useMemo(() => {
    const base: any[] = [[rehypeHighlight, { detect: true }], rehypeKatex];
    if (sourcesMap.size > 0) base.push([rehypeCitations, { sources: sourcesMap, locale }]);
    return base;
  }, [sourcesMap, locale]);

  if (isUser) {
    return (
      <div className="mb-6 flex justify-end">
        <h3 className="sr-only">{t('You said:')}</h3>
        <div
          dir="auto"
          className="max-w-[85%] rounded-2xl rounded-ee-md bg-bubble px-4 py-2.5 text-[0.9375rem] leading-relaxed whitespace-pre-wrap text-bubble-fg [overflow-wrap:anywhere]"
        >
          {message.content}
        </div>
      </div>
    );
  }

  return (
    <div className="mb-8">
      <h3 className="sr-only">{t('ALP said:')}</h3>
      {/* Deep Research timeline (steps + status) */}
      {(message.isResearch || (message.researchTraces && message.researchTraces.length > 0)) && (
        <ResearchTimeline
          traces={message.researchTraces ?? []}
          isLive={isLive}
          hasContent={cleanContent.length > 0}
        />
      )}

      {/* Tool calls, then the guarded ones that asked for approval */}
      {((message.toolCalls?.length ?? 0) > 0 || (message.approvals?.length ?? 0) > 0) && (
        <div className="mb-3 flex flex-col gap-2">
          {message.toolCalls?.map((tc) => (
            <ToolCallCard key={tc.id} toolCall={tc} />
          ))}
          {message.approvals?.map((approval) => (
            <ApprovalCard key={approval.id} approval={approval} live={isLive} />
          ))}
        </div>
      )}

      {/* Audio player (e.g. morning digest) */}
      {message.audio?.url && <AudioPlayer src={message.audio.url} />}

      {/* Assistant message */}
      {cleanContent && (
        <div className="prose max-w-none">
          <ReactMarkdown
            remarkPlugins={[remarkGfm, remarkMath]}
            rehypePlugins={rehypePlugins}
            components={{
              ...autoDirComponents,
              ...untrustedMarkdownComponents,
              pre: CodeBlockPre,
            }}
          >
            {cleanContent}
          </ReactMarkdown>
        </div>
      )}

      {/* Footer: actions, then how the answer was made. Hidden while it streams. */}
      {!isLive && (
        <XRayFooter
          usage={message.usage}
          telemetry={message.telemetry}
          isResearch={message.isResearch}
          actions={
            cleanContent ? (
              <>
                <CopyMessageButton content={cleanContent} />
                <SpeakMessageButton messageId={message.id} content={cleanContent} />
              </>
            ) : undefined
          }
        />
      )}
    </div>
  );
}
