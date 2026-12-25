import { useCallback, useEffect, useId, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { AlertTriangle, FileUp, Loader2 } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import {
  fetchTeamTemplates,
  importTeam,
  MAX_TEAM_TEMPLATE_BYTES,
  previewTeamImport,
  type ManagedAgent,
  type Team,
  type TeamImportPreview,
  type TeamImportSource,
  type TeamTemplate,
} from '@/lib/api';
import {
  importMapping,
  importMemberKeys,
  mappedAgent,
  serviceTab,
  TEAM_NAME_MAX,
  teamErrorMessage,
  templateTextProblem,
} from '@/lib/teams';
import { operatorRefusal } from '@/lib/operator-access';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { SELECT_CLASS } from '@/components/settings/controls';
import { Notice } from '@/components/mcp/McpParts';
import { OperatorRefusalNotice } from '@/components/operator/OperatorNotice';
import { LINK, TeamPlanView } from './TeamParts';
import { TEXTAREA_CLASS } from './TeamForm';

type Source = 'builtin' | 'text';

/** What the preview step shows: the server's preview, and the person's choices for each member key. */
export function ImportPreviewView({
  preview,
  agents,
  choices,
  suggestedNames,
  checking,
  onChoose,
  onOpenAgent,
}: {
  preview: TeamImportPreview;
  agents: readonly ManagedAgent[];
  choices: Readonly<Record<string, string>>;
  /** Member key → the template's suggested agent name, when known. */
  suggestedNames: Readonly<Record<string, string>>;
  checking: boolean;
  onChoose: (key: string, agentId: string) => void;
  onOpenAgent: (agentId: string, tab: 'skills' | 'mcp' | 'connectors') => void;
}) {
  const t = useTranslation();
  const base = useId().replace(/:/g, '');
  const keys = importMemberKeys(preview, Object.keys(suggestedNames));
  const missing = new Map(preview.missing_agents.map((item) => [item.key, item]));
  const nameOf = (agentId: string) => agents.find((agent) => agent.id === agentId)?.name ?? agentId;
  return (
    <div className="space-y-4">
      <section aria-labelledby={`${base}-mapping`} className="space-y-2">
        <h3 id={`${base}-mapping`} className="text-sm font-semibold text-fg">{t('Agents for each member')}</h3>
        <p className="text-footnote text-fg-3">{t('Each member of the template becomes one of your agents. Change the choice if ALP matched the wrong one.')}</p>
        {preview.missing_agents.length > 0 && (
          <p role="alert" className="flex items-start gap-2 text-sm text-danger">
            <AlertTriangle size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
            {t.plural(preview.missing_agents.length, 'Choose an agent for {1} member, or create it on the Agents page, before you import.', 'Choose agents for {1} members, or create them on the Agents page, before you import.')}
          </p>
        )}
        <ul className="space-y-2">
          {keys.map((key) => {
            const id = `${base}-map-${key}`;
            const gap = missing.get(key);
            const value = mappedAgent(preview, choices, key);
            return (
              <li key={key} className="rounded-lg border border-line bg-fill-1 p-3">
                <label htmlFor={id} className="text-xs font-medium text-fg">
                  <span dir="ltr" className="font-mono">{key}</span>
                  {suggestedNames[key] && (
                    <span className="ms-1 font-normal text-fg-3">{t('(suggested: {1})', { 1: suggestedNames[key] })}</span>
                  )}
                </label>
                <select
                  id={id}
                  value={value}
                  disabled={checking}
                  onChange={(event) => onChoose(key, event.target.value)}
                  aria-invalid={gap && !value ? true : undefined}
                  aria-describedby={gap ? `${id}-missing` : undefined}
                  className={cn(SELECT_CLASS, 'mt-1 w-full')}
                >
                  <option value="">{t('Choose an agent')}</option>
                  {agents.map((agent) => <option key={agent.id} value={agent.id}>{agent.name}</option>)}
                </select>
                {gap && (
                  <p id={`${id}-missing`} className="mt-1 text-footnote text-danger">
                    {t('There’s no agent named “{1}” here. Choose one, or create it on the Agents page.', { 1: gap.name })}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      </section>

      {(preview.missing_skills.length > 0 || preview.missing_services.length > 0) && (
        <section aria-labelledby={`${base}-grants`} className="space-y-2">
          <h3 id={`${base}-grants`} className="text-sm font-semibold text-fg">{t('To grant after you import')}</h3>
          <p className="text-footnote text-fg-3">
            {t('Importing grants nothing. Give these agents the skills and services the template expects, or their tasks can’t use them.')}
          </p>
          <ul className="space-y-1.5 text-sm">
            {preview.missing_skills.map((item) => (
              <li key={`skill-${item.key}-${item.skill}`} className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                <bdi className="font-medium text-fg">{nameOf(item.agent_id)}</bdi>
                <span className="text-fg-2">
                  {t('skill')} <code dir="ltr" className="font-mono text-footnote">{item.skill}</code>
                  {!item.installed && <span className="ms-1 text-caution">{t('(not installed)')}</span>}
                </span>
                <button type="button" className={cn(LINK, 'text-callout')} onClick={() => onOpenAgent(item.agent_id, 'skills')}>
                  {t('Open {1}’s skills', { 1: nameOf(item.agent_id) })}
                </button>
              </li>
            ))}
            {preview.missing_services.map((item) => {
              const tab = serviceTab(item.service);
              return (
                <li key={`service-${item.key}-${item.service}`} className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                  <bdi className="font-medium text-fg">{nameOf(item.agent_id)}</bdi>
                  <code dir="ltr" className="font-mono text-footnote text-fg-2">{item.service}</code>
                  <button type="button" className={cn(LINK, 'text-callout')} onClick={() => onOpenAgent(item.agent_id, tab)}>
                    {tab === 'connectors'
                      ? t('Open {1}’s connectors', { 1: nameOf(item.agent_id) })
                      : t('Open {1}’s MCP servers', { 1: nameOf(item.agent_id) })}
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {preview.error && (
        <Notice tone="danger" title={t('ALP can’t create this team yet')}>
          <p dir="auto" className="mt-0.5">{preview.error.message}</p>
        </Notice>
      )}

      {preview.plan && <TeamPlanView plan={preview.plan} />}
    </div>
  );
}

/**
 * Imports a team from a built-in template or a TOML file: pick the source,
 * check how its members map to your agents and what they lack, then import.
 */
export function TeamImportDialog({
  open,
  agents,
  onClose,
  onImported,
}: {
  open: boolean;
  agents: readonly ManagedAgent[];
  onClose: () => void;
  onImported: (team: Team) => void;
}) {
  const t = useTranslation();
  const locale = useLocale();
  const navigate = useNavigate();
  const base = useId().replace(/:/g, '');
  const fileInput = useRef<HTMLInputElement>(null);
  const [source, setSource] = useState<Source>('builtin');
  const [templates, setTemplates] = useState<TeamTemplate[] | null>(null);
  const [templatesError, setTemplatesError] = useState('');
  const [templateId, setTemplateId] = useState('');
  const [text, setText] = useState('');
  const [fileName, setFileName] = useState('');
  const [name, setName] = useState('');
  const [problem, setProblem] = useState('');
  // An import the server refused for want of the operator, with the problem it set.
  const [refusal, setRefusal] = useState<{ message: string; kind: 'signed-out' | 'unavailable' } | null>(null);
  const [preview, setPreview] = useState<TeamImportPreview | null>(null);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [checking, setChecking] = useState(false);
  const [importing, setImporting] = useState(false);
  const request = useRef(0);

  useEffect(() => {
    if (!open) return;
    setSource('builtin');
    setText('');
    setFileName('');
    setName('');
    setProblem('');
    setPreview(null);
    setChoices({});
    let cancelled = false;
    fetchTeamTemplates()
      .then((list) => {
        if (cancelled) return;
        setTemplates(list);
        setTemplatesError('');
        setTemplateId((current) => current || list[0]?.id || '');
      })
      .catch((error) => {
        if (cancelled) return;
        setTemplates([]);
        setTemplatesError(teamErrorMessage(error, t, locale));
      });
    return () => {
      cancelled = true;
    };
  }, [open, t, locale]);

  const sourceRequest = useCallback((mapping: Record<string, string>): TeamImportSource => {
    const out: TeamImportSource = source === 'builtin' ? { template: templateId } : { text };
    const chosen = importMapping(mapping);
    if (Object.keys(chosen).length) out.mapping = chosen;
    if (name.trim()) out.name = name.trim();
    return out;
  }, [name, source, templateId, text]);

  const check = async (mapping: Record<string, string>) => {
    if (source === 'builtin' && !templateId) {
      setProblem(t('Choose a template.'));
      return;
    }
    if (source === 'text') {
      const textProblem = templateTextProblem(text);
      if (textProblem) {
        setProblem(t(textProblem.source));
        return;
      }
    }
    const id = ++request.current;
    setProblem('');
    setChecking(true);
    try {
      const next = await previewTeamImport(sourceRequest(mapping));
      if (id === request.current) setPreview(next);
    } catch (error) {
      if (id === request.current) setProblem(teamErrorMessage(error, t, locale));
    } finally {
      if (id === request.current) setChecking(false);
    }
  };

  const choose = (key: string, agentId: string) => {
    const next = { ...choices, [key]: agentId };
    setChoices(next);
    void check(next);
  };

  const readFile = async (file: File | undefined) => {
    if (!file) return;
    if (file.size > MAX_TEAM_TEMPLATE_BYTES) {
      setProblem(t('A template is at most 256 KiB.'));
      return;
    }
    try {
      setText(await file.text());
      setFileName(file.name);
      setProblem('');
    } catch {
      setProblem(t('ALP couldn’t read this file.'));
    }
  };

  const doImport = async () => {
    if (!preview?.ready) return;
    setImporting(true);
    try {
      const result = await importTeam(sourceRequest(choices));
      if (result.team) onImported(result.team);
      else setPreview(result.preview);
    } catch (error) {
      const message = teamErrorMessage(error, t, locale);
      const kind = operatorRefusal(error);
      setProblem(message);
      setRefusal(kind ? { message, kind } : null);
    } finally {
      setImporting(false);
    }
  };

  const template = templates?.find((item) => item.id === templateId);
  const suggestedNames: Record<string, string> = source === 'builtin' && template
    ? Object.fromEntries(template.members.map((member) => [member.key, member.name]))
    : {};

  return (
    <Dialog open={open} disablePointerDismissal onOpenChange={(next) => !next && !importing && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <div className="pe-8">
          <DialogTitle>{t('Import a Team')}</DialogTitle>
          <DialogDescription className="mt-1">
            {preview
              ? t('Check how the template’s members map to your agents, then import.')
              : t('Start from a template that comes with ALP, or from a team file someone shared.')}
          </DialogDescription>
        </div>

        {!preview ? (
          <form
            noValidate
            className="space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              void check(choices);
            }}
          >
            <fieldset>
              <legend className="text-xs font-medium text-fg">{t('Start from')}</legend>
              <div className="mt-1 flex flex-wrap gap-4 text-sm">
                <label className="flex items-center gap-2">
                  <input type="radio" name={`${base}-source`} checked={source === 'builtin'} onChange={() => setSource('builtin')} className="accent-tint" />
                  {t('A template that comes with ALP')}
                </label>
                <label className="flex items-center gap-2">
                  <input type="radio" name={`${base}-source`} checked={source === 'text'} onChange={() => setSource('text')} className="accent-tint" />
                  {t('A file or pasted text')}
                </label>
              </div>
            </fieldset>

            {source === 'builtin' ? (
              <fieldset>
                <legend className="text-xs font-medium text-fg">{t('Template')}</legend>
                {templates === null && (
                  <p role="status" className="mt-1 flex items-center gap-2 text-sm text-fg-2">
                    <Loader2 size={14} aria-hidden="true" className="animate-spin" />
                    {t('Loading the templates…')}
                  </p>
                )}
                {templatesError && <p role="alert" className="mt-1 text-sm text-danger">{templatesError}</p>}
                {templates !== null && templates.length === 0 && !templatesError && (
                  <p className="mt-1 text-sm text-fg-3">{t('This server has no built-in templates.')}</p>
                )}
                <ul className="mt-1 space-y-2">
                  {(templates ?? []).map((item) => (
                    <li key={item.id}>
                      <label className={cn(
                        'flex cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm',
                        templateId === item.id ? 'border-tint bg-tint-soft' : 'border-line bg-fill-1 hover:bg-fill-2',
                      )}>
                        <input
                          type="radio"
                          name={`${base}-template`}
                          value={item.id}
                          checked={templateId === item.id}
                          onChange={() => setTemplateId(item.id)}
                          aria-describedby={`${base}-template-${item.id}`}
                          className="mt-0.5 accent-tint"
                        />
                        <span className="min-w-0">
                          <span className="block font-medium text-fg"><bdi>{t(item.name)}</bdi></span>
                          <span id={`${base}-template-${item.id}`} className="block text-callout text-fg-2">
                            <span dir="auto">{t(item.description)}</span>{' '}
                            {t.plural(item.members.length, '{1} member', '{1} members')}
                          </span>
                        </span>
                      </label>
                    </li>
                  ))}
                </ul>
              </fieldset>
            ) : (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Button variant="outline" onClick={() => fileInput.current?.click()}>
                    <FileUp aria-hidden="true" />
                    {t('Choose File…')}
                  </Button>
                  {fileName && <bdi className="truncate text-callout text-fg-2">{fileName}</bdi>}
                  <input
                    ref={fileInput}
                    type="file"
                    accept=".toml,text/plain,application/toml"
                    className="sr-only"
                    tabIndex={-1}
                    aria-hidden="true"
                    onChange={(event) => {
                      void readFile(event.target.files?.[0]);
                      event.target.value = '';
                    }}
                  />
                </div>
                <label htmlFor={`${base}-text`} className="text-xs font-medium text-fg">{t('Template text')}</label>
                <textarea
                  id={`${base}-text`}
                  value={text}
                  rows={8}
                  dir="ltr"
                  spellCheck={false}
                  onChange={(event) => {
                    setText(event.target.value);
                    setFileName('');
                  }}
                  aria-describedby={`${base}-text-hint`}
                  className={cn(TEXTAREA_CLASS, 'font-mono text-footnote')}
                />
                <p id={`${base}-text-hint`} className="text-footnote text-fg-3">
                  {t('A team file (format = "alp-team") of at most 256 KiB. It holds names, never passwords or keys.')}
                </p>
              </div>
            )}

            <div>
              <label htmlFor={`${base}-name`} className="text-xs font-medium text-fg">{t('Team name')}</label>
              <Input
                id={`${base}-name`}
                value={name}
                maxLength={TEAM_NAME_MAX}
                dir="auto"
                placeholder={template && source === 'builtin' ? template.name : undefined}
                onChange={(event) => setName(event.target.value)}
                aria-describedby={`${base}-name-hint`}
                className="mt-1"
              />
              <p id={`${base}-name-hint`} className="mt-1 text-footnote text-fg-3">
                {t('Optional. Leave it empty to use the template’s name.')}
              </p>
            </div>

            {problem && <p role="alert" className="text-sm text-danger">{problem}</p>}

            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button variant="outline" size="lg" className="px-4" onClick={onClose}>{t('Cancel')}</Button>
              <Button type="submit" size="lg" className="px-4" disabled={checking} focusableWhenDisabled>
                {checking && <Loader2 aria-hidden="true" className="animate-spin" />}
                {t('Check Template')}
              </Button>
            </div>
          </form>
        ) : (
          <div className="space-y-4">
            <p className="text-sm text-fg">
              {t('Team: {1}', { 1: preview.name })}
            </p>
            <div aria-busy={checking}>
              <ImportPreviewView
                preview={preview}
                agents={agents}
                choices={choices}
                suggestedNames={suggestedNames}
                checking={checking || importing}
                onChoose={choose}
                onOpenAgent={(agentId, tab) => {
                  onClose();
                  navigate('/agents', { state: { agentId, tab } });
                }}
              />
            </div>
            {checking && (
              <p role="status" className="flex items-center gap-2 text-sm text-fg-2">
                <Loader2 size={14} aria-hidden="true" className="animate-spin" />
                {t('Checking the template…')}
              </p>
            )}
            {preview.error?.code === 'name_taken' && (
              <div>
                <label htmlFor={`${base}-rename`} className="text-xs font-medium text-fg">{t('Team name')}</label>
                <div className="mt-1 flex gap-2">
                  <Input
                    id={`${base}-rename`}
                    value={name}
                    maxLength={TEAM_NAME_MAX}
                    dir="auto"
                    onChange={(event) => setName(event.target.value)}
                  />
                  <Button variant="outline" onClick={() => void check(choices)} disabled={checking || !name.trim()}>
                    {t('Check Again')}
                  </Button>
                </div>
              </div>
            )}
            {problem && (refusal?.message === problem ? (
              <OperatorRefusalNotice refusal={refusal.kind} message={problem} onNavigate={onClose} />
            ) : (
              <p role="alert" className="text-sm text-danger">{problem}</p>
            ))}
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button variant="outline" size="lg" className="px-4" onClick={() => setPreview(null)} disabled={importing}>
                {t('Back')}
              </Button>
              <Button
                size="lg"
                className="px-4"
                onClick={() => void doImport()}
                disabled={!preview.ready || checking || importing}
                focusableWhenDisabled
              >
                {importing && <Loader2 aria-hidden="true" className="animate-spin" />}
                {t('Import Team')}
              </Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
