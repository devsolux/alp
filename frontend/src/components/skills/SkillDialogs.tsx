import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { AlertTriangle, Loader2 } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import {
  ApiError,
  createLocalSkill,
  fetchSkill,
  installSkill,
  previewSkillInstall,
  updateLocalSkill,
  validateSkillDraft,
  type SkillAgentRef,
  type SkillDraft,
  type SkillInfo,
  type SkillInstallPreview,
  type SkillInstallResult,
  type SkillInstallTarget,
  type SkillMutation,
  type SkillRequirements,
  type SkillValidation,
} from '@/lib/api';
import { MarkdownLink } from '@/components/Chat/MessageBubble';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import {
  DANGEROUS_CAPABILITIES,
  SKILL_CAPABILITIES,
  capabilityLabel,
  formatBytes,
  isSkillName,
  parseRequirements,
  parseToolList,
  requirementsEmpty,
  requirementsText,
  shortDigest,
  skillErrorMessage,
  skillDescription,
  skillKindLabel,
} from './skills-ui';

const FIELD =
  'w-full rounded-lg border border-line-strong bg-field px-2.5 py-1.5 text-sm text-fg placeholder:text-fg-3 disabled:cursor-not-allowed disabled:opacity-60';
const LABEL = 'mb-1 block text-sm font-medium text-fg';
const HINT = 'mt-1 text-xs text-fg-2';

// ---------------------------------------------------------------------------
// Shared parts
// ---------------------------------------------------------------------------

/**
 * A skill's Markdown instructions. They come from the package, which may
 * come from the internet: no raw HTML, links open outside the app, and
 * images show as their text, so reading a skill never loads anything.
 */
export function SkillInstructions({ markdown }: { markdown: string }) {
  const t = useTranslation();
  if (!markdown.trim()) return <p className="text-sm text-fg-2">{t('This skill has no instructions.')}</p>;
  return (
    <div dir="auto" className="prose max-w-none text-sm">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        components={{
          a: MarkdownLink,
          img: ({ alt }) => <span className="text-fg-2">{alt ? `[${alt}]` : ''}</span>,
        }}
      >
        {markdown}
      </ReactMarkdown>
    </div>
  );
}

/** The capabilities a skill asks for; dangerous ones say so in words. */
export function CapabilityList({ capabilities }: { capabilities: readonly string[] }) {
  const t = useTranslation();
  if (capabilities.length === 0) return <p className="text-sm text-fg-2">{t('No special capabilities.')}</p>;
  return (
    <ul className="space-y-1 text-sm">
      {capabilities.map((capability) => {
        const dangerous = DANGEROUS_CAPABILITIES.has(capability);
        return (
          <li key={capability} className="flex flex-wrap items-center gap-2">
            {dangerous && <AlertTriangle size={14} aria-hidden="true" className="text-caution" />}
            <span className="text-fg">{capabilityLabel(capability, t)}</span>
            <code dir="ltr" className="font-mono text-xs text-fg-2">{capability}</code>
            {dangerous && <span className="text-xs font-medium text-caution">{t('Needs your confirmation')}</span>}
          </li>
        );
      })}
    </ul>
  );
}

/** What a skill needs from the agent that uses it. */
export function RequirementsSummary({ requirements }: { requirements: SkillRequirements | null | undefined }) {
  const t = useTranslation();
  if (!requirements || requirementsEmpty(requirements)) {
    return <p className="text-sm text-fg-2">{t('It needs nothing beyond the agent’s own tools.')}</p>;
  }
  const rows: { label: string; required: boolean; items: string[] }[] = [];
  for (const [set, required] of [[requirements.requires, true], [requirements.optional, false]] as const) {
    if (!set) continue;
    if (set.mcp?.length) rows.push({ label: t('MCP slots'), required, items: set.mcp.map((slot) => slot.slot) });
    if (set.connectors?.length) rows.push({ label: t('Connectors'), required, items: set.connectors });
    if (set.tools?.length) rows.push({ label: t('Tools'), required, items: set.tools });
  }
  return (
    <dl className="space-y-1 text-sm">
      {rows.map((row, index) => (
        <div key={index} className="flex flex-wrap gap-x-2">
          <dt className="text-fg-2">
            {row.label} ({row.required ? t('required') : t('optional')})
          </dt>
          <dd dir="ltr" className="font-mono text-xs text-fg">{row.items.join(', ')}</dd>
        </div>
      ))}
    </dl>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="space-y-1.5">
      <h3 id={id} className="text-xs font-semibold text-fg-2">{title}</h3>
      {children}
    </section>
  );
}

function LoadingRow({ label }: { label: string }) {
  return (
    <p role="status" className="flex items-center gap-2 text-sm text-fg-2">
      <Loader2 size={14} aria-hidden="true" className="animate-spin text-tint" />
      {label}
    </p>
  );
}

// ---------------------------------------------------------------------------
// Details
// ---------------------------------------------------------------------------

/** A package's details, instructions and the agents that use it. */
export function SkillDetailBody({ info, onOpenAgent }: { info: SkillInfo; onOpenAgent: (agent: SkillAgentRef) => void }) {
  const t = useTranslation();
  const pkg = info.package;
  return (
    <div className="space-y-4">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-fg-2">{t('Kind')}</dt>
        <dd className="text-fg">{skillKindLabel(pkg.kind, t)}</dd>
        <dt className="text-fg-2">{t('ID')}</dt>
        <dd dir="ltr" className="break-all text-start font-mono text-xs text-fg">{pkg.id}</dd>
        {pkg.version && (<><dt className="text-fg-2">{t('Version')}</dt><dd className="text-fg">{pkg.version}</dd></>)}
        {pkg.author && (<><dt className="text-fg-2">{t('Author')}</dt><dd dir="auto" className="text-fg">{pkg.author}</dd></>)}
        {pkg.source && (<><dt className="text-fg-2">{t('Source')}</dt><dd dir="ltr" className="break-all text-start font-mono text-xs text-fg">{pkg.source}</dd></>)}
      </dl>

      {pkg.problems.length > 0 && (
        <div role="alert" className="rounded-lg border border-danger/25 bg-danger/8 px-3 py-2 text-sm">
          <p className="font-medium text-fg">{t('This skill can’t run until these problems are fixed:')}</p>
          <ul className="mt-1 list-disc space-y-0.5 ps-5 text-fg-2">
            {pkg.problems.map((problem, index) => <li key={index} dir="auto">{problem}</li>)}
          </ul>
        </div>
      )}

      <Section title={t('Used by')}>
        {info.agents.length === 0 ? (
          <p className="text-sm text-fg-2">{t('No agent uses this skill yet. Assign it on an agent’s Skills tab.')}</p>
        ) : (
          <ul className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
            {info.agents.map((agent) => (
              <li key={agent.id}>
                <button
                  type="button"
                  onClick={() => onOpenAgent(agent)}
                  aria-label={t('Open {1}’s skills', { 1: agent.name })}
                  className="text-tint underline underline-offset-2 hover:text-tint-hover"
                >
                  <bdi>{agent.name}</bdi>
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title={t('Capabilities')}>
        <CapabilityList capabilities={pkg.required_capabilities} />
      </Section>

      <Section title={t('What it needs')}>
        <RequirementsSummary requirements={pkg.requirements} />
        {pkg.allowed_tools.length > 0 && (
          <p className="text-xs text-fg-2">
            {t('Allowed tools:')} <span dir="ltr" className="font-mono">{pkg.allowed_tools.join(', ')}</span>
          </p>
        )}
      </Section>

      <Section title={t('Instructions')}>
        <div className="max-h-[40vh] overflow-y-auto rounded-lg border border-line bg-fill-1 px-3 py-2">
          <SkillInstructions markdown={info.instructions} />
        </div>
      </Section>

      {info.files.length > 0 && (
        <Section title={t('Files')}>
          <ul className="space-y-0.5 text-xs">
            {info.files.map((file) => (
              <li key={file.path} dir="ltr" className="text-start font-mono text-fg-2">{file.path}</li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  );
}

export function SkillDetailDialog({
  skillId,
  onClose,
  onOpenAgent,
}: {
  skillId: string | null;
  onClose: () => void;
  onOpenAgent: (agent: SkillAgentRef) => void;
}) {
  const t = useTranslation();
  const [info, setInfo] = useState<SkillInfo | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!skillId) return;
    let cancelled = false;
    setInfo(null);
    setError('');
    fetchSkill(skillId).then(
      (next) => !cancelled && setInfo(next),
      (err) => !cancelled && setError(skillErrorMessage(err, t)),
    );
    return () => {
      cancelled = true;
    };
  }, [skillId, t]);

  return (
    <Dialog open={skillId !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <div className="pe-8">
          <DialogTitle><bdi>{info?.package.name ?? skillId}</bdi></DialogTitle>
          {info?.package.description && <DialogDescription dir="auto" className="mt-1">{skillDescription(info.package, t)}</DialogDescription>}
        </div>
        {error ? (
          <p role="alert" className="text-sm text-danger">{error}</p>
        ) : info ? (
          <SkillDetailBody info={info} onOpenAgent={onOpenAgent} />
        ) : (
          <LoadingRow label={t('Loading the skill…')} />
        )}
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Install
// ---------------------------------------------------------------------------

/** What installing would do, and the confirmations it needs. */
export function InstallPreviewBody({
  preview,
  confirmDangerous,
  onConfirmDangerousChange,
}: {
  preview: SkillInstallPreview;
  confirmDangerous: boolean;
  onConfirmDangerousChange: (on: boolean) => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const confirmId = useId();
  return (
    <div className="space-y-4">
      <p className="text-sm text-fg">
        {preview.action === 'install'
          ? t('ALP installs {1} as {2}.', { 1: preview.name, 2: preview.package_id })
          : preview.action === 'update'
            ? t('A different version of {1} is installed. Installing replaces it.', { 1: preview.name })
            : t('This version of {1} is already installed.', { 1: preview.name })}
      </p>

      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-fg-2">{t('Source')}</dt>
        <dd dir="ltr" className="text-start font-mono text-xs text-fg">{preview.source}</dd>
        {preview.category && (<><dt className="text-fg-2">{t('Category')}</dt><dd className="text-fg">{preview.category}</dd></>)}
        <dt className="text-fg-2">{t('Checksum')}</dt>
        <dd dir="ltr" title={preview.source_digest} className="break-all text-start font-mono text-xs text-fg">{shortDigest(preview.source_digest)}</dd>
        <dt className="text-fg-2">{t('Files')}</dt>
        <dd className="text-fg">
          {t.plural(preview.files.length, '{1} file', '{1} files')} · {formatBytes(preview.total_bytes, locale)}
        </dd>
      </dl>

      {preview.has_scripts && (
        <p className="rounded-lg border border-line bg-fill-1 px-3 py-2 text-sm text-fg-2">
          {t('This skill comes with scripts. ALP doesn’t install scripts from here: the skill gets its instructions and files only.')}
        </p>
      )}

      {preview.problems.length > 0 && (
        <div role="alert" className="rounded-lg border border-danger/25 bg-danger/8 px-3 py-2 text-sm">
          <p className="font-medium text-fg">{t('ALP found problems with this skill:')}</p>
          <ul className="mt-1 list-disc space-y-0.5 ps-5 text-fg-2">
            {preview.problems.map((problem, index) => <li key={index} dir="auto">{problem}</li>)}
          </ul>
        </div>
      )}

      <Section title={t('Capabilities')}>
        <CapabilityList capabilities={preview.required_capabilities} />
      </Section>
      <Section title={t('What it needs')}>
        <RequirementsSummary requirements={preview.requirements} />
      </Section>

      {preview.dangerous_capabilities.length > 0 && preview.action !== 'unchanged' && (
        <div className="flex items-start gap-2 rounded-lg border border-caution/25 bg-caution/10 px-3 py-2">
          <input
            id={confirmId}
            type="checkbox"
            checked={confirmDangerous}
            onChange={(event) => onConfirmDangerousChange(event.target.checked)}
            className="mt-0.5 size-4 accent-tint"
          />
          <label htmlFor={confirmId} className="text-sm text-fg">
            {t('I trust this skill with: {1}', {
              1: preview.dangerous_capabilities.map((capability) => capabilityLabel(capability, t)).join(', '),
            })}
          </label>
        </div>
      )}
    </div>
  );
}

/** What an install did, beyond the package: warnings and tools ALP couldn't map. */
export function installResultNotes(result: SkillInstallResult): string[] {
  return [...result.warnings, ...(result.untranslated_tools.length ? [result.untranslated_tools.join(', ')] : [])];
}

type InstallState =
  | { step: 'loading' }
  | { step: 'review'; preview: SkillInstallPreview }
  | { step: 'installing'; preview: SkillInstallPreview }
  | { step: 'error'; message: string; preview: SkillInstallPreview | null; changed: boolean };

export function SkillInstallDialog({
  target,
  canChange,
  signInHint,
  onClose,
  onInstalled,
}: {
  target: SkillInstallTarget | null;
  /** The operator is signed in. */
  canChange: boolean;
  /** Why installing is off and how to sign in, when `canChange` is false. */
  signInHint: ReactNode;
  onClose: () => void;
  onInstalled: (result: SkillInstallResult) => void;
}) {
  const t = useTranslation();
  const [state, setState] = useState<InstallState>({ step: 'loading' });
  const [confirmDangerous, setConfirmDangerous] = useState(false);
  const request = useRef(0);

  const check = useCallback(async (next: SkillInstallTarget) => {
    const id = ++request.current;
    setState({ step: 'loading' });
    setConfirmDangerous(false);
    try {
      const preview = await previewSkillInstall(next);
      if (id === request.current) setState({ step: 'review', preview });
    } catch (err) {
      if (id === request.current) setState({ step: 'error', message: skillErrorMessage(err, t), preview: null, changed: false });
    }
  }, [t]);

  useEffect(() => {
    if (target) void check(target);
    return () => {
      ++request.current;
    };
  }, [target, check]);

  const preview = state.step === 'loading' ? null : state.preview;
  const installing = state.step === 'installing';
  const needsConfirm = !!preview && preview.dangerous_capabilities.length > 0;
  const canInstall =
    !!target && !!preview && canChange && !installing && preview.action !== 'unchanged' &&
    (!needsConfirm || confirmDangerous) && !(state.step === 'error' && state.changed);

  const install = async () => {
    if (!target || !preview || !canInstall) return;
    const id = ++request.current;
    setState({ step: 'installing', preview });
    try {
      const result = await installSkill({
        source: preview.source,
        name: preview.name,
        category: preview.category || null,
        expected_digest: preview.source_digest,
        ...(needsConfirm ? { confirm_dangerous: true } : {}),
        ...(preview.action === 'update' ? { replace: true } : {}),
      });
      if (id !== request.current) return;
      onInstalled(result);
    } catch (err) {
      if (id !== request.current) return;
      const changed = err instanceof ApiError && err.code === 'changed';
      setState({ step: 'error', message: skillErrorMessage(err, t), preview, changed });
    }
  };

  return (
    <Dialog open={target !== null} onOpenChange={(open) => !open && !installing && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <div className="pe-8">
          <DialogTitle>{t('Install {1}?', { 1: target?.name ?? '' })}</DialogTitle>
          <DialogDescription className="mt-1">
            {t('ALP checked the skill in the saved catalog. It installs exactly what you see here.')}
          </DialogDescription>
        </div>
        {state.step === 'loading' && <LoadingRow label={t('Checking the skill…')} />}
        {preview && (
          <InstallPreviewBody preview={preview} confirmDangerous={confirmDangerous} onConfirmDangerousChange={setConfirmDangerous} />
        )}
        {state.step === 'error' && <p role="alert" className="text-sm text-danger">{state.message}</p>}
        {!canChange && <div className="text-sm text-fg-2">{signInHint}</div>}
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="outline" size="lg" className="px-4" onClick={onClose} disabled={installing}>
            {preview?.action === 'unchanged' ? t('Close') : t('Cancel')}
          </Button>
          {state.step === 'error' && state.changed && target ? (
            <Button size="lg" className="px-4" onClick={() => void check(target)}>{t('Check Again')}</Button>
          ) : (
            preview?.action !== 'unchanged' && (
              <Button size="lg" className="px-4" onClick={() => void install()} disabled={!canInstall} focusableWhenDisabled>
                {installing && <Loader2 aria-hidden="true" className="animate-spin" />}
                {preview?.action === 'update' ? t('Replace Installed Skill') : t('Install Skill')}
              </Button>
            )
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ---------------------------------------------------------------------------
// Write and edit local skills
// ---------------------------------------------------------------------------

/** The editor's fields as text. */
export interface SkillForm {
  name: string;
  description: string;
  body: string;
  allowedTools: string;
  capabilities: string[];
  requirements: string;
}

export const EMPTY_SKILL_FORM: SkillForm = {
  name: '',
  description: '',
  body: '',
  allowedTools: '',
  capabilities: [],
  requirements: '',
};

export function skillFormFromInfo(info: SkillInfo): SkillForm {
  return {
    name: info.package.name,
    description: info.package.description,
    body: info.instructions,
    allowedTools: info.package.allowed_tools.join(', '),
    capabilities: [...info.package.required_capabilities],
    requirements: requirementsText(info.package.requirements),
  };
}

/**
 * The form as a draft for the server, or the English source of the first
 * thing to fix (translate it with t()).
 */
export function skillFormDraft(form: SkillForm, creating: boolean): { draft: SkillDraft } | { error: string; field: keyof SkillForm } {
  const name = form.name.trim();
  if (creating && !isSkillName(name)) {
    return { error: 'Use lower-case letters, digits and single hyphens, such as meeting-notes.', field: 'name' };
  }
  if (!form.description.trim()) return { error: 'Describe what the skill is for.', field: 'description' };
  const requirements = parseRequirements(form.requirements);
  if ('error' in requirements) return { error: requirements.error, field: 'requirements' };
  return {
    draft: {
      name,
      description: form.description.trim(),
      body: form.body,
      requirements: requirements.value as SkillRequirements,
      allowed_tools: parseToolList(form.allowedTools),
      required_capabilities: [...form.capabilities],
    },
  };
}

/** The editor's fields. Every field has a label; hints and errors are tied to their field. */
export function SkillEditorFields({
  form,
  creating,
  disabled,
  invalidField,
  onChange,
}: {
  form: SkillForm;
  creating: boolean;
  disabled: boolean;
  invalidField: keyof SkillForm | null;
  onChange: (form: SkillForm) => void;
}) {
  const t = useTranslation();
  const base = `skill-editor-${useId().replace(/:/g, '')}`;
  const set = <K extends keyof SkillForm>(key: K, value: SkillForm[K]) => onChange({ ...form, [key]: value });
  const toggleCapability = (capability: string, on: boolean) =>
    set('capabilities', on ? [...form.capabilities, capability] : form.capabilities.filter((item) => item !== capability));

  return (
    <div className="space-y-4">
      <div>
        <label htmlFor={`${base}-name`} className={LABEL}>{t('Name')}</label>
        <Input
          id={`${base}-name`}
          dir="ltr"
          value={form.name}
          disabled={disabled || !creating}
          aria-invalid={invalidField === 'name' || undefined}
          aria-describedby={`${base}-name-hint`}
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => set('name', event.target.value)}
          className="font-mono"
        />
        <p id={`${base}-name-hint`} className={HINT}>
          {creating
            ? t('Lower-case letters, digits and hyphens. The skill’s ID becomes local:{1}.', { 1: form.name.trim() || 'name' })
            : t('The name can’t change after the skill is created.')}
        </p>
      </div>
      <div>
        <label htmlFor={`${base}-description`} className={LABEL}>{t('Description')}</label>
        <Input
          id={`${base}-description`}
          dir="auto"
          value={form.description}
          disabled={disabled}
          aria-invalid={invalidField === 'description' || undefined}
          aria-describedby={`${base}-description-hint`}
          onChange={(event) => set('description', event.target.value)}
        />
        <p id={`${base}-description-hint`} className={HINT}>{t('One sentence on when to use the skill. Agents read it to decide.')}</p>
      </div>
      <div>
        <label htmlFor={`${base}-body`} className={LABEL}>{t('Instructions')}</label>
        <textarea
          id={`${base}-body`}
          dir="auto"
          rows={10}
          value={form.body}
          disabled={disabled}
          aria-describedby={`${base}-body-hint`}
          onChange={(event) => set('body', event.target.value)}
          className={`${FIELD} font-mono`}
        />
        <p id={`${base}-body-hint`} className={HINT}>{t('Markdown. What the agent should do, step by step.')}</p>
      </div>
      <div>
        <label htmlFor={`${base}-tools`} className={LABEL}>{t('Allowed tools')}</label>
        <Input
          id={`${base}-tools`}
          dir="ltr"
          value={form.allowedTools}
          disabled={disabled}
          aria-describedby={`${base}-tools-hint`}
          spellCheck={false}
          onChange={(event) => set('allowedTools', event.target.value)}
          className="font-mono"
        />
        <p id={`${base}-tools-hint`} className={HINT}>{t('Tool names, separated by commas. Leave empty to let the skill use the agent’s tools.')}</p>
      </div>
      <fieldset>
        <legend className={LABEL}>{t('Capabilities')}</legend>
        <ul className="grid gap-1 sm:grid-cols-2">
          {SKILL_CAPABILITIES.map((capability) => {
            const id = `${base}-cap-${capability.replace(':', '-')}`;
            const dangerous = DANGEROUS_CAPABILITIES.has(capability);
            return (
              <li key={capability} className="flex items-center gap-2">
                <input
                  id={id}
                  type="checkbox"
                  checked={form.capabilities.includes(capability)}
                  disabled={disabled}
                  onChange={(event) => toggleCapability(capability, event.target.checked)}
                  className="size-4 accent-tint"
                />
                <label htmlFor={id} className="text-sm text-fg">
                  {capabilityLabel(capability, t)}
                  {dangerous && <span className="ms-1.5 text-xs text-caution">{t('Needs your confirmation')}</span>}
                </label>
              </li>
            );
          })}
        </ul>
      </fieldset>
      <div>
        <label htmlFor={`${base}-requirements`} className={LABEL}>{t('Requirements (JSON)')}</label>
        <textarea
          id={`${base}-requirements`}
          dir="ltr"
          rows={5}
          value={form.requirements}
          disabled={disabled}
          aria-invalid={invalidField === 'requirements' || undefined}
          aria-describedby={`${base}-requirements-hint`}
          spellCheck={false}
          placeholder={'{"requires": {"mcp": [{"slot": "files", "tools": ["read_file"]}]}}'}
          onChange={(event) => set('requirements', event.target.value)}
          className={`${FIELD} font-mono text-xs`}
        />
        <p id={`${base}-requirements-hint`} className={HINT}>
          {t('Optional. The MCP slots, connectors and tools the skill needs. Leave empty for none.')}
        </p>
      </div>
    </div>
  );
}

/** What the server's check found. */
export function SkillValidationView({ validation }: { validation: SkillValidation }) {
  const t = useTranslation();
  return (
    <div role="status" className="space-y-1 rounded-lg border border-line bg-fill-1 px-3 py-2 text-sm">
      <p className={validation.valid ? 'font-medium text-positive' : 'font-medium text-danger'}>
        {validation.valid ? t('The skill is valid.') : t('Fix these problems before you save:')}
      </p>
      {validation.problems.length > 0 && (
        <ul className="list-disc space-y-0.5 ps-5 text-fg-2">
          {validation.problems.map((problem, index) => <li key={index} dir="auto">{problem}</li>)}
        </ul>
      )}
      {validation.warnings.length > 0 && (
        <ul aria-label={t('Warnings')} className="space-y-0.5 text-caution">
          {validation.warnings.map((warning, index) => <li key={index} dir="auto">{warning}</li>)}
        </ul>
      )}
    </div>
  );
}

type EditorLoad = { step: 'loading' } | { step: 'ready'; digest: string } | { step: 'error'; message: string };

export function SkillEditorDialog({
  open,
  skillId,
  canChange,
  signInHint,
  onClose,
  onSaved,
}: {
  open: boolean;
  /** The local skill to edit; null writes a new one. */
  skillId: string | null;
  canChange: boolean;
  signInHint: ReactNode;
  onClose: () => void;
  onSaved: (result: SkillMutation) => void;
}) {
  const t = useTranslation();
  const creating = skillId === null;
  const [form, setForm] = useState<SkillForm>(EMPTY_SKILL_FORM);
  const [load, setLoad] = useState<EditorLoad>({ step: 'ready', digest: '' });
  const [validation, setValidation] = useState<SkillValidation | null>(null);
  const [error, setError] = useState<{ message: string; field: keyof SkillForm | null; stale: boolean } | null>(null);
  const [busy, setBusy] = useState<'check' | 'save' | null>(null);
  const [confirmDangerous, setConfirmDangerous] = useState(false);
  const confirmId = useId();

  const loadSkill = useCallback(async (id: string) => {
    setLoad({ step: 'loading' });
    setError(null);
    setValidation(null);
    try {
      const info = await fetchSkill(id);
      setForm(skillFormFromInfo(info));
      setLoad({ step: 'ready', digest: info.package.digest });
    } catch (err) {
      setLoad({ step: 'error', message: skillErrorMessage(err, t) });
    }
  }, [t]);

  useEffect(() => {
    if (!open) return;
    setError(null);
    setValidation(null);
    setConfirmDangerous(false);
    if (skillId) void loadSkill(skillId);
    else {
      setForm(EMPTY_SKILL_FORM);
      setLoad({ step: 'ready', digest: '' });
    }
  }, [open, skillId, loadSkill]);

  const dangerous = form.capabilities.filter((capability) => DANGEROUS_CAPABILITIES.has(capability));
  const ready = load.step === 'ready';
  const disabled = !ready || busy !== null;

  const prepared = () => {
    const result = skillFormDraft(form, creating);
    if ('error' in result) {
      setError({ message: t(result.error), field: result.field, stale: false });
      return null;
    }
    setError(null);
    return result.draft;
  };

  const check = async () => {
    const draft = prepared();
    if (!draft) return;
    setBusy('check');
    try {
      setValidation(await validateSkillDraft(draft));
    } catch (err) {
      setError({ message: skillErrorMessage(err, t), field: null, stale: false });
    } finally {
      setBusy(null);
    }
  };

  const save = async () => {
    const draft = prepared();
    if (!draft || load.step !== 'ready') return;
    setBusy('save');
    try {
      const confirm = dangerous.length ? { confirm_dangerous: true } : {};
      const result = creating
        ? await createLocalSkill({ ...draft, ...confirm })
        : await updateLocalSkill(skillId, {
            expected_digest: load.digest,
            description: draft.description,
            body: draft.body,
            requirements: draft.requirements,
            allowed_tools: draft.allowed_tools,
            required_capabilities: draft.required_capabilities,
            ...confirm,
          });
      onSaved(result);
    } catch (err) {
      const stale = err instanceof ApiError && err.code === 'digest_mismatch';
      setError({ message: skillErrorMessage(err, t), field: null, stale });
    } finally {
      setBusy(null);
    }
  };

  const canSave = canChange && ready && busy === null && (dangerous.length === 0 || confirmDangerous) && !error?.stale;

  return (
    <Dialog open={open} disablePointerDismissal onOpenChange={(next) => !next && busy !== 'save' && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <div className="pe-8">
          <DialogTitle>{creating ? t('New Skill') : t('Edit {1}', { 1: form.name || skillId || '' })}</DialogTitle>
          <DialogDescription className="mt-1">
            {creating
              ? t('A skill you write here is saved on this computer. Assign it to agents on their Skills tab.')
              : t('Agents that use this skill get the new version on their next run.')}
          </DialogDescription>
        </div>
        {load.step === 'loading' && <LoadingRow label={t('Loading the skill…')} />}
        {load.step === 'error' && <p role="alert" className="text-sm text-danger">{load.message}</p>}
        {load.step !== 'error' && (
          <SkillEditorFields form={form} creating={creating} disabled={disabled} invalidField={error?.field ?? null} onChange={(next) => { setForm(next); setValidation(null); }} />
        )}
        {validation && <SkillValidationView validation={validation} />}
        {dangerous.length > 0 && (
          <div className="flex items-start gap-2 rounded-lg border border-caution/25 bg-caution/10 px-3 py-2">
            <input
              id={confirmId}
              type="checkbox"
              checked={confirmDangerous}
              disabled={disabled}
              onChange={(event) => setConfirmDangerous(event.target.checked)}
              className="mt-0.5 size-4 accent-tint"
            />
            <label htmlFor={confirmId} className="text-sm text-fg">
              {t('I trust this skill with: {1}', { 1: dangerous.map((capability) => capabilityLabel(capability, t)).join(', ') })}
            </label>
          </div>
        )}
        {error && (
          <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-danger">
            <span className="min-w-0 flex-1">{error.message}</span>
            {error.stale && skillId && (
              <Button variant="outline" size="sm" onClick={() => void loadSkill(skillId)}>{t('Reload Skill')}</Button>
            )}
          </div>
        )}
        {!canChange && <div className="text-sm text-fg-2">{signInHint}</div>}
        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="outline" size="lg" className="px-4" onClick={onClose} disabled={busy === 'save'}>{t('Cancel')}</Button>
          <Button variant="outline" size="lg" className="px-4" onClick={() => void check()} disabled={disabled} focusableWhenDisabled>
            {busy === 'check' && <Loader2 aria-hidden="true" className="animate-spin" />}
            {t('Check')}
          </Button>
          <Button size="lg" className="px-4" onClick={() => void save()} disabled={!canSave} focusableWhenDisabled>
            {busy === 'save' && <Loader2 aria-hidden="true" className="animate-spin" />}
            {creating ? t('Create Skill') : t('Save Skill')}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
