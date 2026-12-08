import { useId } from 'react';
import { Loader2, Plus, Undo2 } from 'lucide-react';
import { useTranslation } from '@/lib/i18n';
import type { AgentConnectorGrant, AgentConnectorGrantChange } from '@/lib/api';
import { effectiveGrant, type ToolGrantState } from '@/lib/agent-plan';
import type { ConnectorTool } from '@/types/connectors';
import { Button } from '@/components/ui/button';
import { Switch } from '@/components/settings/controls';
import { choiceTools, PendingBadge, ToolChooser, toolChoice, type ChoosableTool } from './GrantControls';

/** A stored connector grant in the shape the controls compare against. */
export function connectorGrantState(grant: AgentConnectorGrant | undefined): ToolGrantState | null {
  return grant ? { active: grant.active, tools: grant.tool_selection, search: grant.search } : null;
}

/** A connector's tools for the chooser; tools that change data say so. */
export function connectorChoosableTools(tools: readonly ConnectorTool[], writes: string): ChoosableTool[] {
  return tools.map((tool) => ({
    name: tool.name,
    description: tool.writes ? `${writes} ${tool.description}`.trim() : tool.description,
  }));
}

/**
 * Grant, revoke or change one connector for this agent: on or off, whether
 * its synced data is searchable, and which of its tools the agent gets.
 */
export function ConnectorGrantControls({
  name,
  connected,
  syncs,
  saved,
  change,
  tools,
  canChange,
  onChange,
  onUndo,
  onGrant,
}: {
  name: string;
  connected: boolean;
  /** The connector syncs data that `connectors_search` can search. */
  syncs: boolean;
  saved: ToolGrantState | null;
  change: AgentConnectorGrantChange | undefined;
  /** Null while the tools aren't known; 'loading' while they load. */
  tools: ConnectorTool[] | null | 'loading';
  canChange: boolean;
  onChange: (change: Omit<AgentConnectorGrantChange, 'id'>) => void;
  onUndo: () => void;
  onGrant: () => void;
}) {
  const t = useTranslation();
  const base = `agent-connector-${useId().replace(/:/g, '')}`;
  const grant = effectiveGrant(saved, change);
  const pendingKind = grant.revoking ? 'remove' : grant.adding ? 'add' : grant.pending ? 'change' : null;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        {pendingKind ? (
          <PendingBadge kind={pendingKind} />
        ) : grant.granted ? (
          <span className="inline-flex items-center rounded-full bg-positive/10 px-2 py-0.5 text-xs font-medium text-positive">
            {t('Granted to this agent')}
          </span>
        ) : (
          <span className="inline-flex items-center rounded-full bg-fill-2 px-2 py-0.5 text-xs font-medium text-fg-2">
            {t('Not granted')}
          </span>
        )}
        <span className="flex-1" />
        {grant.granted && (
          <>
            <label htmlFor={`${base}-active`} className="text-xs text-fg-2">{t('On for this agent')}</label>
            <Switch
              id={`${base}-active`}
              checked={grant.active}
              disabled={!canChange}
              onCheckedChange={(active) => onChange({ active })}
            />
          </>
        )}
        {pendingKind ? (
          <Button variant="outline" size="sm" onClick={onUndo} disabled={!canChange} aria-label={t('Undo the change to {1}', { 1: name })}>
            <Undo2 aria-hidden="true" />
            {t('Undo')}
          </Button>
        ) : grant.granted ? (
          <Button variant="outline" size="sm" onClick={() => onChange({ remove: true })} disabled={!canChange} aria-label={t('Revoke {1}', { 1: name })}>
            {t('Revoke')}
          </Button>
        ) : (
          <Button
            size="sm"
            onClick={onGrant}
            disabled={!canChange || !connected}
            focusableWhenDisabled
            aria-describedby={connected ? undefined : `${base}-connect-first`}
            aria-label={t('Grant {1}', { 1: name })}
          >
            <Plus aria-hidden="true" />
            {t('Grant')}
          </Button>
        )}
      </div>

      {!connected && !grant.granted && !grant.revoking && (
        <p id={`${base}-connect-first`} className="text-xs text-fg-2">{t('Connect it first, then grant it.')}</p>
      )}
      {!connected && grant.granted && (
        <p className="text-xs text-caution">{t('Granted, but not connected: the agent gets nothing from it until you connect it.')}</p>
      )}
      {grant.revoking && (
        <p className="text-xs text-fg-2">{t('The agent loses this connector when you apply the change.')}</p>
      )}

      {grant.granted && (
        <div className="space-y-3 border-t border-line-subtle pt-3">
          {syncs && (
            <div className="flex items-start gap-2">
              <input
                id={`${base}-search`}
                type="checkbox"
                checked={grant.search !== false}
                disabled={!canChange}
                aria-describedby={`${base}-search-hint`}
                onChange={(event) => onChange({ search: event.target.checked })}
                className="mt-0.5 size-4 accent-tint"
              />
              <div className="min-w-0">
                <label htmlFor={`${base}-search`} className="text-sm text-fg">{t('Search its synced data')}</label>
                <p id={`${base}-search-hint`} className="text-xs text-fg-2">
                  {t('The agent’s connector search includes what {1} synced.', { 1: name })}
                </p>
              </div>
            </div>
          )}
          {tools === 'loading' ? (
            <p role="status" className="flex items-center gap-2 text-xs text-fg-2">
              <Loader2 size={12} aria-hidden="true" className="animate-spin" />
              {t('Loading tools…')}
            </p>
          ) : (
            <ToolChooser
              label={t('Tools of {1} for this agent', { 1: name })}
              choice={toolChoice(grant.tools)}
              tools={tools === null ? null : connectorChoosableTools(tools, t('Changes data.'))}
              disabled={!canChange}
              onChange={(choice) => onChange({ tools: choiceTools(choice) })}
              unknownTools={
                <p className="rounded-lg bg-fill-1 px-3 py-2 text-xs text-fg-2">
                  {t('Couldn’t list this connector’s tools. Connect it, then try again.')}
                </p>
              }
            />
          )}
        </div>
      )}
    </div>
  );
}
