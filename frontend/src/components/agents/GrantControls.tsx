import { useId, type ReactNode } from 'react';
import { useTranslation } from '@/lib/i18n';
import type { McpToolGrant } from '@/lib/api';
import { Button } from '@/components/ui/button';

// ---------------------------------------------------------------------------
// Controls shared by the agent's Skills, MCP Servers and Connectors tabs
// ---------------------------------------------------------------------------

/** A tool a grant can select. */
export interface ChoosableTool {
  name: string;
  description?: string;
  /** Why it can't be selected, translated; the tool stays listed. */
  note?: string;
  unavailable?: boolean;
}

/** A stored selection (null: every permitted tool) as the chooser's mode and names. */
export function toolChoice(tools: string[] | null): McpToolGrant {
  return tools === null ? { mode: 'all', names: [] } : { mode: 'selected', names: [...tools] };
}

/** The chooser's choice as a stored selection. */
export function choiceTools(choice: McpToolGrant): string[] | null {
  return choice.mode === 'all' ? null : [...choice.names].sort();
}

/**
 * Every permitted tool, or a list the person ticks. Switching to the list
 * starts from every tool shown, so nothing is lost until they untick it.
 */
export function ToolChooser({
  label,
  choice,
  tools,
  disabled,
  onChange,
  unknownTools,
}: {
  /** Translated, names the service: “Tools of Files for this agent”. */
  label: string;
  choice: McpToolGrant;
  /** Null while the service's tools aren't known. */
  tools: ChoosableTool[] | null;
  disabled: boolean;
  onChange: (choice: McpToolGrant) => void;
  /** Shown instead of the list while the tools aren't known, such as a Refresh button. */
  unknownTools?: ReactNode;
}) {
  const t = useTranslation();
  const base = `tool-chooser-${useId().replace(/:/g, '')}`;
  const usable = (tools ?? []).filter((tool) => !tool.unavailable);
  const setMode = (mode: McpToolGrant['mode']) => {
    if (mode === choice.mode) return;
    onChange(mode === 'all' ? { mode: 'all', names: [] } : { mode: 'selected', names: usable.map((tool) => tool.name) });
  };
  const toggle = (name: string, on: boolean) => {
    const names = choice.names.filter((item) => item !== name);
    onChange({ mode: 'selected', names: on ? [...names, name] : names });
  };

  return (
    <div className="space-y-2">
      <div role="radiogroup" aria-labelledby={`${base}-label`} className="space-y-1.5">
        <p id={`${base}-label`} className="text-sm font-medium text-fg">{label}</p>
        <div className="flex flex-wrap gap-x-5 gap-y-1">
          <label className="flex items-center gap-2 text-sm text-fg">
            <input
              type="radio"
              name={`${base}-mode`}
              checked={choice.mode === 'all'}
              disabled={disabled}
              onChange={() => setMode('all')}
              className="accent-tint"
            />
            {t('All permitted tools')}
          </label>
          <label className="flex items-center gap-2 text-sm text-fg">
            <input
              type="radio"
              name={`${base}-mode`}
              checked={choice.mode === 'selected'}
              disabled={disabled}
              onChange={() => setMode('selected')}
              className="accent-tint"
            />
            {t('Selected tools')}
          </label>
        </div>
        {choice.mode === 'all' && (
          <p className="text-xs text-fg-2">
            {tools === null
              ? t('Includes tools added later.')
              : `${t.plural(usable.length, 'The agent gets {1} tool.', 'The agent gets {1} tools.')} ${t('Includes tools added later.')}`}
          </p>
        )}
      </div>

      {tools === null
        ? choice.mode === 'selected' && unknownTools
        : choice.mode === 'selected' && (
          tools.length === 0 ? (
            <p className="text-xs text-fg-2">{t('No tools are available.')}</p>
          ) : (
            <ul role="group" aria-label={label} className="max-h-64 space-y-1 overflow-y-auto pe-1">
              {tools.map((tool, index) => {
                const inputId = `${base}-tool-${index}`;
                const checked = choice.names.includes(tool.name);
                const note = tool.note ?? tool.description;
                return (
                  <li key={tool.name} className="flex items-start gap-2 rounded-md px-1 py-1 hover:bg-fill-1">
                    <input
                      id={inputId}
                      type="checkbox"
                      checked={checked}
                      disabled={disabled || (!!tool.unavailable && !checked)}
                      aria-describedby={note ? `${inputId}-note` : undefined}
                      onChange={(event) => toggle(tool.name, event.target.checked)}
                      className="mt-0.5 size-4 accent-tint"
                    />
                    <div className="min-w-0 flex-1">
                      <label htmlFor={inputId} dir="ltr" className="font-mono text-xs text-fg">{tool.name}</label>
                      {note && (
                        <p id={`${inputId}-note`} dir="auto" className="line-clamp-2 text-xs text-fg-2">{note}</p>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )
        )}

      {choice.mode === 'selected' && choice.names.length === 0 && (
        <div className="rounded-lg border border-dashed border-caution/50 bg-caution/10 px-3 py-2 text-xs text-caution">
          <p className="font-medium">{t('No tools selected')}</p>
          <p>{t('The agent can’t use any of its tools until you select some.')}</p>
        </div>
      )}
    </div>
  );
}

/** Marks a row with an unsaved change, in words. */
export function PendingBadge({ kind }: { kind: 'add' | 'change' | 'remove' }) {
  const t = useTranslation();
  const label = kind === 'add' ? t('Will be granted') : kind === 'remove' ? t('Will be revoked') : t('Unsaved changes');
  return (
    <span className="inline-flex items-center rounded-full bg-tint-soft px-2 py-0.5 text-xs font-medium text-tint">
      {label}
    </span>
  );
}

/**
 * The pending changes of a tab and the way to apply them: Review Changes
 * asks the server for the plan first. Sticky at the bottom of the tab.
 */
export function GrantReviewBar({
  count,
  disabled,
  onReview,
  onDiscard,
}: {
  count: number;
  disabled: boolean;
  onReview: () => void;
  onDiscard: () => void;
}) {
  const t = useTranslation();
  if (count === 0) return null;
  return (
    <div
      role="region"
      aria-label={t('Unsaved changes')}
      className="sticky bottom-0 z-10 flex flex-wrap items-center gap-2 rounded-xl border border-line bg-elevated px-4 py-3 shadow-raised"
    >
      <p className="min-w-0 flex-1 text-sm text-fg">
        {t.plural(count, '{1} unsaved change', '{1} unsaved changes')}
      </p>
      <Button variant="outline" size="sm" onClick={onDiscard} disabled={disabled}>{t('Discard')}</Button>
      <Button size="sm" onClick={onReview} disabled={disabled} focusableWhenDisabled>{t('Review Changes')}</Button>
    </div>
  );
}
