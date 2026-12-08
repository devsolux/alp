import { useId, useState, type ReactNode } from 'react';
import { AlertTriangle, Check, CheckCircle2, Cloud, Copy, Cpu, Info } from 'lucide-react';
import { useTranslation } from '@/lib/i18n';
import type { TeamPlan, TeamRunScope, TeamScopeAgent } from '@/lib/api';
import { delegationStatusLabel, runStatusLabel, statusTone } from '@/lib/team-run';
import { providerText, scopeDataText, teamStatusLabel } from '@/lib/teams';
import { Button } from '@/components/ui/button';
import { Notice, StatusPill } from '@/components/mcp/McpParts';

export const LINK = 'text-tint underline underline-offset-2 hover:text-tint-hover';

export function TeamStatusPill({ status }: { status: string }) {
  const t = useTranslation();
  const tone = status === 'active' ? 'positive' : status === 'paused' ? 'caution' : 'neutral';
  return <StatusPill tone={tone}>{t(teamStatusLabel(status))}</StatusPill>;
}

export function RunStatusPill({ status }: { status: string }) {
  const t = useTranslation();
  return <StatusPill tone={statusTone(status)}>{t(runStatusLabel(status))}</StatusPill>;
}

export function DelegationStatusPill({ status }: { status: string }) {
  const t = useTranslation();
  return <StatusPill tone={statusTone(status)}>{t(delegationStatusLabel(status))}</StatusPill>;
}

/** Copies `text`; false when the browser refused. */
export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

/**
 * An ID to copy, such as a trace ID: selectable text that always reads left
 * to right, and a Copy button. `label` names it for assistive technology.
 */
export function CopyableId({ value, label }: { value: string; label: string }) {
  const t = useTranslation();
  const [copied, setCopied] = useState(false);
  if (!value) return null;
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1">
      <code dir="ltr" className="min-w-0 truncate rounded bg-code px-1.5 py-0.5 font-mono text-footnote text-fg-2 select-all">
        {value}
      </code>
      <Button
        variant="ghost"
        size="icon-xs"
        aria-label={t('Copy {1}', { 1: label })}
        title={t('Copy {1}', { 1: label })}
        onClick={() => {
          void copyText(value).then((ok) => {
            setCopied(ok);
            if (ok) setTimeout(() => setCopied(false), 1500);
          });
        }}
      >
        {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
      </Button>
      <span role="status" className="sr-only">{copied ? t('Copied') : ''}</span>
    </span>
  );
}

/** Tool names as a wrapped list; they are identifiers, so they read left to right. */
export function ToolNames({ tools, empty }: { tools: readonly string[]; empty: string }) {
  if (tools.length === 0) return <span className="text-fg-3">{empty}</span>;
  return (
    <ul className="flex flex-wrap gap-1">
      {tools.map((tool) => (
        <li key={tool} dir="ltr" className="rounded bg-fill-2 px-1.5 py-0.5 font-mono text-footnote text-fg-2">
          {tool}
        </li>
      ))}
    </ul>
  );
}

function Row({ term, children }: { term: string; children: ReactNode }) {
  return (
    <>
      <dt className="text-fg-3">{term}</dt>
      <dd className="min-w-0 text-fg-2 [overflow-wrap:anywhere]">{children}</dd>
    </>
  );
}

/** One agent of a run's scope: its model and where it runs, its tools, the data it receives. */
export function ScopeAgentCard({ agent, headingLevel }: { agent: TeamScopeAgent; headingLevel: 3 | 4 }) {
  const t = useTranslation();
  const expansion = agent.expansion ?? [];
  const Heading = headingLevel === 3 ? 'h3' : 'h4';
  return (
    <li className="rounded-lg border border-line bg-fill-1 p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Heading className="min-w-0 font-medium text-fg"><bdi>{agent.name}</bdi></Heading>
        <span className="rounded bg-fill-2 px-1.5 py-0.5 text-footnote text-fg-2">
          {agent.role === 'lead' ? t('Lead') : t('Member')}
        </span>
        <span className="ms-auto">
          {agent.available ? (
            <StatusPill tone="positive">{t('Can take tasks')}</StatusPill>
          ) : (
            <StatusPill tone="caution">{t('Can’t take tasks now')}</StatusPill>
          )}
        </span>
      </div>
      {!agent.available && agent.reason && (
        <p dir="auto" className="mt-1.5 text-callout text-caution">{agent.reason}</p>
      )}
      <dl className="mt-2 grid grid-cols-[minmax(0,max-content)_minmax(0,1fr)] gap-x-3 gap-y-1.5 text-callout">
        <Row term={t('Model')}>
          <span className="inline-flex flex-wrap items-center gap-1.5">
            {agent.model ? <code dir="ltr" className="font-mono text-footnote">{agent.model}</code> : <span className="text-fg-3">{t('Default model')}</span>}
            <span className={agent.remote ? 'inline-flex items-center gap-1 text-caution' : 'inline-flex items-center gap-1'}>
              {agent.remote ? <Cloud size={12} aria-hidden="true" /> : <Cpu size={12} aria-hidden="true" />}
              <bdi>{providerText(agent, t)}</bdi>
            </span>
          </span>
        </Row>
        <Row term={t('Tools')}>
          <ToolNames tools={agent.tools} empty={agent.role === 'lead' ? t('Only hands out tasks') : t('No tools')} />
        </Row>
        <Row term={t('Receives')}>{scopeDataText(agent.data, t)}</Row>
        {expansion.length > 0 && (
          <Row term={t('Beyond the lead')}>
            <ToolNames tools={expansion} empty="" />
          </Row>
        )}
      </dl>
    </li>
  );
}

/**
 * What a run may reach: each agent, the cloud providers text goes to, and
 * what stops the team from running.
 */
export function RunScopeView({ scope, headingLevel = 3 }: { scope: Partial<TeamRunScope>; headingLevel?: 2 | 3 }) {
  const t = useTranslation();
  const headingId = useId();
  const agents = scope.agents ?? [];
  const providers = scope.remote_providers ?? [];
  const problems = scope.problems ?? [];
  const expansion = scope.expansion ?? [];
  if (agents.length === 0 && problems.length === 0) return null;
  const Heading = headingLevel === 2 ? 'h2' : 'h3';
  return (
    <section aria-labelledby={headingId} className="space-y-2">
      <Heading id={headingId} className={headingLevel === 2 ? 'text-sm font-semibold text-fg' : 'text-xs font-semibold text-fg-2'}>
        {t('Who takes part in a run')}
      </Heading>
      {problems.length > 0 && (
        <Notice tone="danger" title={t('The team can’t run now')}>
          <ul className="mt-0.5 list-disc space-y-0.5 ps-4">
            {problems.map((problem, index) => <li key={index} dir="auto">{problem}</li>)}
          </ul>
        </Notice>
      )}
      {providers.length > 0 && (
        <Notice tone="caution" title={scope.allow_remote_models ? t('Some text leaves this computer') : t('Remote models are off for this team')}>
          <p className="mt-0.5">
            {scope.allow_remote_models
              ? t('Delegated tasks, and the lead’s context for members that receive it, go to {1}.', { 1: providers.join(', ') })
              : t('Members whose model runs at {1} can’t take tasks until the team allows remote models.', { 1: providers.join(', ') })}
          </p>
        </Notice>
      )}
      {expansion.length > 0 && (
        <p className="flex items-start gap-2 rounded-lg border border-line bg-fill-1 px-3 py-2 text-callout text-fg-2">
          <Info size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
          <span>{t('Members can use tools the lead doesn’t hold itself. By handing out tasks, the lead reaches them too.')}</span>
        </p>
      )}
      {agents.length > 0 && (
        <ul className="grid gap-2">
          {agents.map((agent) => (
            <ScopeAgentCard key={agent.agent_id} agent={agent} headingLevel={headingLevel === 2 ? 3 : 4} />
          ))}
        </ul>
      )}
    </section>
  );
}

/** A team plan: what changes, the server's warnings and the run scope. Server text is English. */
export function TeamPlanView({ plan }: { plan: TeamPlan }) {
  const t = useTranslation();
  const changesId = useId();
  return (
    <div className="space-y-3">
      {plan.empty || plan.changes.length === 0 ? (
        <p className="flex items-center gap-2 text-sm text-fg-2">
          <CheckCircle2 size={14} aria-hidden="true" className="text-positive" />
          {t('Nothing changes.')}
        </p>
      ) : (
        <div>
          <h3 id={changesId} className="mb-1 text-xs font-semibold text-fg-2">{t('What will change')}</h3>
          <ul aria-labelledby={changesId} className="list-disc space-y-1 ps-5 text-sm text-fg">
            {plan.changes.map((line, index) => (
              <li key={index} dir="auto" className="[overflow-wrap:anywhere]">{line}</li>
            ))}
          </ul>
        </div>
      )}
      {plan.warnings.length > 0 && (
        <ul aria-label={t('Warnings')} className="space-y-1 rounded-lg border border-caution/25 bg-caution/10 px-3 py-2 text-sm text-caution">
          {plan.warnings.map((warning, index) => (
            <li key={index} className="flex items-start gap-2">
              <AlertTriangle size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
              <span dir="auto" className="[overflow-wrap:anywhere]">{warning}</span>
            </li>
          ))}
        </ul>
      )}
      <RunScopeView scope={plan.scope} />
    </div>
  );
}
