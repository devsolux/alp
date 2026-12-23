import { useId, useRef, useState, type FormEvent, type RefObject } from 'react';
import { ArrowDown, ArrowUp, Loader2, Plus, X } from 'lucide-react';
import { useLocale, useTranslation } from '@/lib/i18n';
import {
  ApiError,
  fetchMcpServer,
  testMcpServerDraft,
  type McpAgentRef,
  type McpPolicy,
  type McpServer,
  type McpServerInput,
  type McpTestReport,
} from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Notice, TestReportView } from './McpParts';
import { OperatorRefusalNotice } from '@/components/operator/OperatorNotice';
import { operatorRefusal } from '@/lib/operator-access';
import {
  MCP_LIMITS,
  apiErrorMessage,
  draftFromServer,
  draftToInput,
  emptyDraft,
  errorsFromApi,
  fieldDomId,
  fieldOrder,
  hasMaskedQuery,
  keepsSavedValue,
  listNames,
  needsToken,
  newRowKey,
  validateDraft,
  type FieldErrors,
  type McpDraft,
} from './mcp-ui';

const LABEL = 'mb-1 block text-sm font-medium text-fg';
const HINT = 'mt-1 text-xs text-fg-2';
const ERROR = 'mt-1 text-xs font-medium text-danger';
const GROUP_LABEL = 'text-sm font-medium text-fg';
const RADIO_ROW = 'flex items-start gap-2 rounded-lg border border-line px-3 py-2 has-checked:border-tint has-checked:bg-tint-soft has-disabled:opacity-60';

function focusLater(id: string) {
  if (typeof window === 'undefined') return;
  window.requestAnimationFrame(() => document.getElementById(id)?.focus());
}

/**
 * The fields of the add and edit form. Every input has a label; an input
 * with an error gets aria-invalid and points at its message with
 * aria-describedby. Secrets are write-only: saved ones show as saved.
 */
export function McpServerFields({
  idPrefix,
  draft,
  onChange,
  errors,
  policy,
  original,
  nameRef,
  onAnnounce,
}: {
  idPrefix: string;
  draft: McpDraft;
  onChange: (draft: McpDraft) => void;
  errors: FieldErrors;
  policy: McpPolicy | null;
  /** The saved server when editing, null when adding. */
  original: McpServer | null;
  nameRef?: RefObject<HTMLInputElement | null>;
  onAnnounce?: (message: string) => void;
}) {
  const t = useTranslation();
  const id = (key: string) => fieldDomId(idPrefix, key);
  const stdioAllowed = !policy || policy.stdio_allowed;
  const set = (patch: Partial<McpDraft>) => onChange({ ...draft, ...patch });

  /** id, aria-invalid and aria-describedby for one field. */
  const a11y = (key: string, hint?: string) => {
    const error = errors[key];
    const describedBy = [error ? `${id(key)}-error` : null, hint ?? null].filter(Boolean).join(' ');
    return {
      id: id(key),
      'aria-invalid': error ? true : undefined,
      'aria-describedby': describedBy || undefined,
    };
  };
  const fieldError = (key: string) =>
    errors[key] ? (
      <p id={`${id(key)}-error`} className={ERROR}>
        {errors[key]}
      </p>
    ) : null;

  const moveArg = (index: number, offset: -1 | 1) => {
    const target = index + offset;
    if (target < 0 || target >= draft.args.length) return;
    const args = [...draft.args];
    [args[index], args[target]] = [args[target], args[index]];
    set({ args });
    onAnnounce?.(t('Moved to position {1} of {2}.', { 1: target + 1, 2: args.length }));
    const edge = offset < 0 ? target === 0 : target === args.length - 1;
    focusLater(`${id(`args[${target}]`)}-${edge ? (offset < 0 ? 'down' : 'up') : offset < 0 ? 'up' : 'down'}`);
  };

  const removeArg = (index: number) => {
    const args = draft.args.filter((_, i) => i !== index);
    set({ args });
    focusLater(args.length ? id(`args[${Math.min(index, args.length - 1)}]`) : `${id('args')}-add`);
  };

  const removeEnv = (index: number) => {
    const env = draft.env.filter((_, i) => i !== index);
    set({ env });
    focusLater(env.length ? id(`env[${Math.min(index, env.length - 1)}].name`) : `${id('env')}-add`);
  };

  return (
    <div className="space-y-5">
      <div>
        <label htmlFor={id('name')} className={LABEL}>{t('Name')}</label>
        <Input
          ref={nameRef}
          {...a11y('name')}
          value={draft.name}
          maxLength={MCP_LIMITS.name}
          autoComplete="off"
          dir="auto"
          onChange={(event) => set({ name: event.target.value })}
        />
        {fieldError('name')}
      </div>

      <div
        role="radiogroup"
        tabIndex={-1}
        aria-labelledby={`${id('transport')}-label`}
        {...a11y('transport', stdioAllowed ? undefined : `${id('transport')}-hint`)}
        className="space-y-2 outline-none"
      >
        <p id={`${id('transport')}-label`} className={GROUP_LABEL}>{t('Connection')}</p>
        <div className="grid gap-2 sm:grid-cols-2">
          <label className={RADIO_ROW}>
            <input
              type="radio"
              name={`${idPrefix}-transport`}
              value="stdio"
              checked={draft.transport === 'stdio'}
              disabled={!stdioAllowed && draft.transport !== 'stdio'}
              onChange={() => set({ transport: 'stdio' })}
              className="mt-1 accent-tint"
            />
            <span>
              <span className="block text-sm text-fg">{t('Command (stdio)')}</span>
              <span className="block text-xs text-fg-2">{t('Starts a program on the ALP server’s computer.')}</span>
            </span>
          </label>
          <label className={RADIO_ROW}>
            <input
              type="radio"
              name={`${idPrefix}-transport`}
              value="streamable_http"
              checked={draft.transport === 'streamable_http'}
              onChange={() => set({ transport: 'streamable_http' })}
              className="mt-1 accent-tint"
            />
            <span>
              <span className="block text-sm text-fg">{t('Streamable HTTP')}</span>
              <span className="block text-xs text-fg-2">{t('Connects to a server by its URL.')}</span>
            </span>
          </label>
        </div>
        {!stdioAllowed && (
          <p id={`${id('transport')}-hint`} className={HINT}>
            {t('This ALP server is reachable from the network, so it can’t start commands.')}
          </p>
        )}
        {fieldError('transport')}
      </div>

      {draft.transport === 'stdio' ? (
        <>
          <div>
            <label htmlFor={id('command')} className={LABEL}>{t('Command')}</label>
            <Input
              {...a11y('command', `${id('command')}-hint`)}
              value={draft.command}
              maxLength={MCP_LIMITS.command}
              autoComplete="off"
              spellCheck={false}
              dir="ltr"
              placeholder="npx"
              className="font-mono"
              onChange={(event) => set({ command: event.target.value })}
            />
            <p id={`${id('command')}-hint`} className={HINT}>
              {t('The program to start, such as npx, uvx or a full path.')}
            </p>
            {fieldError('command')}
          </div>

          <div
            role="group"
            tabIndex={-1}
            aria-labelledby={`${id('args')}-label`}
            {...a11y('args', `${id('args')}-hint`)}
            className="outline-none"
          >
            <p id={`${id('args')}-label`} className={GROUP_LABEL}>{t('Arguments')}</p>
            <p id={`${id('args')}-hint`} className={HINT}>
              {t('One value per row, in order. Don’t add quotes.')}
            </p>
            {draft.args.length > 0 && (
              <ol className="mt-2 space-y-1.5">
                {draft.args.map((row, index) => {
                  const key = `args[${index}]`;
                  return (
                    <li key={row.key}>
                      <div className="flex items-center gap-1">
                        <span aria-hidden="true" className="w-5 shrink-0 text-end text-xs text-fg-3 tabular-nums">
                          {index + 1}
                        </span>
                        <Input
                          {...a11y(key)}
                          aria-label={t('Argument {1}', { 1: index + 1 })}
                          value={row.value}
                          maxLength={MCP_LIMITS.arg}
                          autoComplete="off"
                          spellCheck={false}
                          dir="ltr"
                          className="font-mono"
                          onChange={(event) =>
                            set({ args: draft.args.map((item, i) => (i === index ? { ...item, value: event.target.value } : item)) })
                          }
                        />
                        <Button
                          type="button"
                          id={`${id(key)}-up`}
                          variant="ghost"
                          size="icon-sm"
                          disabled={index === 0}
                          aria-label={t('Move argument {1} up', { 1: index + 1 })}
                          onClick={() => moveArg(index, -1)}
                        >
                          <ArrowUp aria-hidden="true" />
                        </Button>
                        <Button
                          type="button"
                          id={`${id(key)}-down`}
                          variant="ghost"
                          size="icon-sm"
                          disabled={index === draft.args.length - 1}
                          aria-label={t('Move argument {1} down', { 1: index + 1 })}
                          onClick={() => moveArg(index, 1)}
                        >
                          <ArrowDown aria-hidden="true" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-sm"
                          aria-label={t('Remove argument {1}', { 1: index + 1 })}
                          onClick={() => removeArg(index)}
                        >
                          <X aria-hidden="true" />
                        </Button>
                      </div>
                      <div className="ps-6">{fieldError(key)}</div>
                    </li>
                  );
                })}
              </ol>
            )}
            {fieldError('args')}
            <Button
              type="button"
              id={`${id('args')}-add`}
              variant="outline"
              size="sm"
              className="mt-2"
              disabled={draft.args.length >= MCP_LIMITS.args}
              onClick={() => {
                set({ args: [...draft.args, { key: newRowKey(), value: '' }] });
                focusLater(id(`args[${draft.args.length}]`));
              }}
            >
              <Plus aria-hidden="true" />
              {t('Add Argument')}
            </Button>
          </div>

          <div>
            <label htmlFor={id('cwd')} className={LABEL}>{t('Working directory (optional)')}</label>
            <Input
              {...a11y('cwd', `${id('cwd')}-hint`)}
              value={draft.cwd}
              autoComplete="off"
              spellCheck={false}
              dir="ltr"
              className="font-mono"
              onChange={(event) => set({ cwd: event.target.value })}
            />
            <p id={`${id('cwd')}-hint`} className={HINT}>{t('A full path. Leave empty to use ALP’s own.')}</p>
            {fieldError('cwd')}
          </div>

          <div
            role="group"
            tabIndex={-1}
            aria-labelledby={`${id('env')}-label`}
            {...a11y('env', `${id('env')}-hint`)}
            className="outline-none"
          >
            <p id={`${id('env')}-label`} className={GROUP_LABEL}>{t('Environment variables')}</p>
            <p id={`${id('env')}-hint`} className={HINT}>
              {t('Values are stored on the ALP server and never shown again. To keep a saved value, leave it empty.')}
            </p>
            {draft.env.length > 0 && (
              <ul className="mt-2 space-y-1.5">
                {draft.env.map((row, index) => {
                  const nameKey = `env[${index}].name`;
                  const valueKey = `env[${index}].value`;
                  const kept = keepsSavedValue(row);
                  return (
                    <li key={row.key}>
                      <div className="flex items-center gap-1">
                        <Input
                          {...a11y(nameKey)}
                          aria-label={t('Variable {1} name', { 1: index + 1 })}
                          value={row.name}
                          autoComplete="off"
                          spellCheck={false}
                          dir="ltr"
                          placeholder="API_KEY"
                          className="w-2/5 font-mono"
                          onChange={(event) =>
                            set({ env: draft.env.map((item, i) => (i === index ? { ...item, name: event.target.value } : item)) })
                          }
                        />
                        <Input
                          {...a11y(valueKey, kept ? `${id(valueKey)}-saved` : undefined)}
                          type="password"
                          aria-label={t('Variable {1} value', { 1: index + 1 })}
                          value={row.value}
                          autoComplete="new-password"
                          spellCheck={false}
                          dir="ltr"
                          placeholder={row.savedName !== null ? t('Saved. Type to replace.') : t('Value')}
                          className="flex-1 font-mono"
                          onChange={(event) =>
                            set({ env: draft.env.map((item, i) => (i === index ? { ...item, value: event.target.value } : item)) })
                          }
                        />
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-sm"
                          aria-label={t('Remove variable {1}', { 1: row.name.trim() || index + 1 })}
                          onClick={() => removeEnv(index)}
                        >
                          <X aria-hidden="true" />
                        </Button>
                      </div>
                      {kept && (
                        <p id={`${id(valueKey)}-saved`} className="mt-0.5 text-xs text-fg-2">
                          {t('Value saved')}
                        </p>
                      )}
                      {fieldError(nameKey)}
                      {fieldError(valueKey)}
                    </li>
                  );
                })}
              </ul>
            )}
            {fieldError('env')}
            <Button
              type="button"
              id={`${id('env')}-add`}
              variant="outline"
              size="sm"
              className="mt-2"
              disabled={draft.env.length >= MCP_LIMITS.env}
              onClick={() => {
                set({ env: [...draft.env, { key: newRowKey(), name: '', value: '', savedName: null }] });
                focusLater(id(`env[${draft.env.length}].name`));
              }}
            >
              <Plus aria-hidden="true" />
              {t('Add Variable')}
            </Button>
          </div>
        </>
      ) : (
        <>
          <div>
            <label htmlFor={id('url')} className={LABEL}>{t('URL')}</label>
            <Input
              {...a11y('url', `${id('url')}-hint`)}
              type="url"
              inputMode="url"
              value={draft.url}
              maxLength={MCP_LIMITS.url}
              autoComplete="off"
              spellCheck={false}
              dir="ltr"
              placeholder="https://example.com/mcp"
              className="font-mono"
              onChange={(event) => set({ url: event.target.value })}
            />
            <p id={`${id('url')}-hint`} className={HINT}>
              {original?.url && hasMaskedQuery(original.url)
                ? t('Query values are hidden (***). Leave a value as *** to keep it, or type a new one.')
                : t('The full address of the server’s MCP endpoint.')}
            </p>
            {fieldError('url')}
          </div>

          <div
            role="radiogroup"
            tabIndex={-1}
            aria-labelledby={`${id('auth')}-label`}
            {...a11y('auth')}
            className="space-y-2 outline-none"
          >
            <p id={`${id('auth')}-label`} className={GROUP_LABEL}>{t('Authentication')}</p>
            <div className="flex flex-wrap gap-2">
              <label className={RADIO_ROW}>
                <input
                  type="radio"
                  name={`${idPrefix}-auth`}
                  value="none"
                  checked={draft.auth === 'none'}
                  onChange={() => set({ auth: 'none' })}
                  className="mt-1 accent-tint"
                />
                <span className="text-sm text-fg">{t('None')}</span>
              </label>
              <label className={RADIO_ROW}>
                <input
                  type="radio"
                  name={`${idPrefix}-auth`}
                  value="bearer"
                  checked={draft.auth === 'bearer'}
                  onChange={() => set({ auth: 'bearer' })}
                  className="mt-1 accent-tint"
                />
                <span className="text-sm text-fg">{t('Bearer token')}</span>
              </label>
            </div>
            {draft.auth === 'none' && draft.tokenSaved && (
              <p className={HINT}>{t('Saving removes the saved token.')}</p>
            )}
            {fieldError('auth')}
          </div>

          {draft.auth === 'bearer' && (
            <div className="space-y-2">
              {draft.tokenSaved && (
                <div role="radiogroup" aria-labelledby={`${id('token')}-saved`} className="space-y-1">
                  <p id={`${id('token')}-saved`} className="text-sm text-fg">{t('A token is saved.')}</p>
                  <div className="flex flex-wrap gap-x-4 gap-y-1">
                    <label className="flex items-center gap-2 text-sm text-fg">
                      <input
                        type="radio"
                        name={`${idPrefix}-token-action`}
                        checked={!draft.replaceToken}
                        onChange={() => set({ replaceToken: false, token: '' })}
                        className="accent-tint"
                      />
                      {t('Keep the saved token')}
                    </label>
                    <label className="flex items-center gap-2 text-sm text-fg">
                      <input
                        type="radio"
                        name={`${idPrefix}-token-action`}
                        checked={draft.replaceToken}
                        onChange={() => {
                          set({ replaceToken: true });
                          focusLater(id('token'));
                        }}
                        className="accent-tint"
                      />
                      {t('Replace it')}
                    </label>
                  </div>
                </div>
              )}
              {needsToken(draft) && (
                <div>
                  <label htmlFor={id('token')} className={LABEL}>
                    {draft.tokenSaved ? t('New token') : t('Token')}
                  </label>
                  <Input
                    {...a11y('token', `${id('token')}-hint`)}
                    type="password"
                    value={draft.token}
                    maxLength={MCP_LIMITS.token}
                    autoComplete="new-password"
                    spellCheck={false}
                    dir="ltr"
                    className="font-mono"
                    onChange={(event) => set({ token: event.target.value })}
                  />
                  <p id={`${id('token')}-hint`} className={HINT}>
                    {t('Sent as “Authorization: Bearer …”. ALP stores it on the server and never shows it again.')}
                  </p>
                  {fieldError('token')}
                </div>
              )}
              {!needsToken(draft) && fieldError('token')}
            </div>
          )}
        </>
      )}

      <div className="space-y-3 rounded-lg border border-line p-3">
        <div>
          <p className="text-sm font-medium text-fg">{t('Tool filters (optional)')}</p>
          <p id={`${id('filters')}-hint`} className={HINT}>
            {t('Separate tool names with commas. If a tool is in both lists, it’s excluded.')}
          </p>
        </div>
        <div>
          <label htmlFor={id('include_tools')} className={LABEL}>{t('Only these tools')}</label>
          <Input
            {...a11y('include_tools', `${id('include_tools')}-hint ${id('filters')}-hint`)}
            value={draft.includeTools}
            autoComplete="off"
            spellCheck={false}
            dir="ltr"
            className="font-mono"
            onChange={(event) => set({ includeTools: event.target.value })}
          />
          <p id={`${id('include_tools')}-hint`} className={HINT}>{t('Leave empty to offer every tool.')}</p>
          {fieldError('include_tools')}
        </div>
        <div>
          <label htmlFor={id('exclude_tools')} className={LABEL}>{t('Never these tools')}</label>
          <Input
            {...a11y('exclude_tools', `${id('filters')}-hint`)}
            value={draft.excludeTools}
            autoComplete="off"
            spellCheck={false}
            dir="ltr"
            className="font-mono"
            onChange={(event) => set({ excludeTools: event.target.value })}
          />
          {fieldError('exclude_tools')}
        </div>
      </div>

      <div className="flex items-start gap-2">
        <input
          id={id('active')}
          type="checkbox"
          checked={draft.active}
          aria-describedby={`${id('active')}-hint`}
          onChange={(event) => set({ active: event.target.checked })}
          className="mt-1 size-4 accent-tint"
        />
        <div>
          <label htmlFor={id('active')} className="text-sm font-medium text-fg">{t('Active')}</label>
          <p id={`${id('active')}-hint`} className="text-xs text-fg-2">
            {t('Inactive servers don’t connect, and no agent can use their tools.')}
          </p>
        </div>
      </div>
    </div>
  );
}

/** Which agents a change to a shared server affects. */
export function SharedServerNotice({ agents, scope }: { agents: McpAgentRef[]; scope: 'others' | 'all' }) {
  const t = useTranslation();
  const locale = useLocale();
  if (agents.length === 0) {
    return (
      <Notice tone="neutral">
        <p>{scope === 'others' ? t('No other agent uses this server.') : t('No agent uses this server.')}</p>
      </Notice>
    );
  }
  const message = scope === 'others'
    ? t.plural(agents.length, 'Changes also affect {1} other agent: {2}.', 'Changes also affect {1} other agents: {2}.')
    : t.plural(agents.length, 'Changes affect {1} agent: {2}.', 'Changes affect {1} agents: {2}.');
  const [before, after = ''] = message.split('{2}');
  return (
    <Notice tone="caution">
      <p>
        {before}
        <bdi className="font-medium text-fg">{listNames(agents.map((agent) => agent.name), locale)}</bdi>
        {after}
      </p>
    </Notice>
  );
}

function McpServerEditor({
  policy,
  server,
  sharedWith,
  sharedScope,
  title,
  description,
  submitLabel,
  nameRef,
  onSubmit,
  onStale,
  onClose,
}: {
  policy: McpPolicy | null;
  server: McpServer | null;
  sharedWith: McpAgentRef[] | null;
  sharedScope: 'others' | 'all';
  title: string;
  description: string;
  submitLabel: string;
  nameRef: RefObject<HTMLInputElement | null>;
  onSubmit: (input: McpServerInput, server: McpServer | null) => Promise<void>;
  onStale?: () => void;
  onClose: () => void;
}) {
  const t = useTranslation();
  const prefix = `mcp-form-${useId().replace(/:/g, '')}`;
  const [base, setBase] = useState<McpServer | null>(server);
  const [draft, setDraft] = useState<McpDraft>(() => (server ? draftFromServer(server) : emptyDraft(policy)));
  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  // The server refused the save for want of the operator: say where to sign in.
  const [refusal, setRefusal] = useState<{ kind: 'signed-out' | 'unavailable'; message: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [report, setReport] = useState<McpTestReport | null>(null);
  const [testError, setTestError] = useState<string | null>(null);
  const [live, setLive] = useState('');

  const showErrors = (found: FieldErrors, form: string | null) => {
    setErrors(found);
    setFormError(form);
    const first = fieldOrder(draft).find((key) => found[key]);
    if (first) focusLater(fieldDomId(prefix, first));
    else if (form) focusLater(`${prefix}-form-error`);
  };

  const check = (): boolean => {
    const found = validateDraft(draft, { policy, original: base }, t);
    if (Object.keys(found).length) {
      showErrors(found, null);
      setLive(t('Check the highlighted fields.'));
      return false;
    }
    return true;
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (saving || !check()) return;
    setSaving(true);
    setErrors({});
    setFormError(null);
    setRefusal(null);
    try {
      await onSubmit(draftToInput(draft), base);
      onClose();
    } catch (err) {
      const kind = operatorRefusal(err);
      if (kind) {
        setRefusal({ kind, message: apiErrorMessage(err, t) });
        setLive(t('The server didn’t save the changes.'));
        focusLater(`${prefix}-form-error`);
        return;
      }
      if (err instanceof ApiError && err.code === 'revision_conflict' && base) {
        onStale?.();
        try {
          const fresh = await fetchMcpServer(base.id);
          setBase(fresh);
          setDraft(draftFromServer(fresh));
          setReport(null);
          setNotice(t('Someone changed this server while you were editing. The latest version is loaded. Review it, then save again.'));
          focusLater(`${prefix}-notice`);
          return;
        } catch (reloadError) {
          showErrors({}, apiErrorMessage(reloadError, t));
          return;
        }
      }
      const mapped = errorsFromApi(err, draft, t);
      showErrors(mapped.fields, mapped.form);
      setLive(t('The server didn’t save the changes.'));
    } finally {
      setSaving(false);
    }
  };

  const test = async () => {
    if (testing || !check()) return;
    setTesting(true);
    setReport(null);
    setTestError(null);
    setErrors({});
    setFormError(null);
    setLive(t('Testing the connection…'));
    try {
      const result = await testMcpServerDraft(draftToInput(draft), base?.id);
      setReport(result);
      setLive(
        result.ok
          ? t.plural(result.tools.length, 'Connection works. {1} tool found.', 'Connection works. {1} tools found.')
          : t('Connection failed'),
      );
    } catch (err) {
      const mapped = errorsFromApi(err, draft, t);
      setErrors(mapped.fields);
      setTestError(mapped.form);
      setLive(t('Couldn’t test the connection'));
      const first = fieldOrder(draft).find((key) => mapped.fields[key]);
      if (first) focusLater(fieldDomId(prefix, first));
    } finally {
      setTesting(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate className="flex min-h-0 flex-1 flex-col">
      <div className="px-5 pt-5 pb-3 pe-12">
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription className="mt-1">{description}</DialogDescription>
      </div>
      <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-3">
        {sharedWith && <SharedServerNotice agents={sharedWith} scope={sharedScope} />}
        {notice && (
          <div id={`${prefix}-notice`} tabIndex={-1} className="outline-none">
            <Notice tone="caution">
              <p>{notice}</p>
            </Notice>
          </div>
        )}
        {formError && (
          <div id={`${prefix}-form-error`} tabIndex={-1} role="alert" className="outline-none">
            <Notice tone="danger">
              <p>{formError}</p>
            </Notice>
          </div>
        )}
        {refusal && (
          <div id={`${prefix}-form-error`} tabIndex={-1} className="outline-none">
            <OperatorRefusalNotice refusal={refusal.kind} message={refusal.message} onNavigate={onClose} />
          </div>
        )}
        <McpServerFields
          idPrefix={prefix}
          draft={draft}
          onChange={setDraft}
          errors={errors}
          policy={policy}
          original={base}
          nameRef={nameRef}
          onAnnounce={setLive}
        />
        {report && <TestReportView report={report} headingId={`${prefix}-report`} onDismiss={() => setReport(null)} />}
        {testError && (
          <Notice tone="danger" title={t('Couldn’t test the connection')}>
            <p>{testError}</p>
          </Notice>
        )}
      </div>
      <p role="status" className="sr-only">{live}</p>
      <div className="flex flex-col-reverse gap-2 rounded-b-xl border-t border-line bg-fill-1/60 px-5 py-4 sm:flex-row sm:items-center">
        <Button type="button" variant="outline" onClick={test} disabled={testing || saving} className="sm:me-auto">
          {testing && <Loader2 aria-hidden="true" className="animate-spin" />}
          {testing ? t('Testing…') : t('Test Connection')}
        </Button>
        <Button type="button" variant="outline" onClick={onClose} disabled={saving}>
          {t('Cancel')}
        </Button>
        <Button type="submit" disabled={saving || testing}>
          {saving && <Loader2 aria-hidden="true" className="animate-spin" />}
          {saving ? t('Saving…') : submitLabel}
        </Button>
      </div>
    </form>
  );
}

/**
 * Adds or edits a server. `onSubmit` saves the input; throw its ApiError and
 * the dialog shows the server's reasons on the matching fields. A
 * `revision_conflict` reloads the server into the form and calls `onStale`.
 */
export function McpServerDialog({
  open,
  onOpenChange,
  policy,
  server,
  sharedWith = null,
  sharedScope = 'all',
  title,
  description,
  submitLabel,
  onSubmit,
  onStale,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  policy: McpPolicy | null;
  /** The server to edit, or null to add one. */
  server: McpServer | null;
  /** The agents a change affects; null shows nothing. */
  sharedWith?: McpAgentRef[] | null;
  sharedScope?: 'others' | 'all';
  title: string;
  description: string;
  submitLabel: string;
  onSubmit: (input: McpServerInput, server: McpServer | null) => Promise<void>;
  onStale?: () => void;
}) {
  const nameRef = useRef<HTMLInputElement | null>(null);
  return (
    <Dialog open={open} disablePointerDismissal onOpenChange={onOpenChange}>
      <DialogContent
        initialFocus={nameRef}
        className="flex max-h-[calc(100dvh-2rem)] flex-col gap-0 overflow-hidden p-0 sm:max-w-xl"
      >
        <McpServerEditor
          key={server?.id ?? 'new'}
          policy={policy}
          server={server}
          sharedWith={sharedWith}
          sharedScope={sharedScope}
          title={title}
          description={description}
          submitLabel={submitLabel}
          nameRef={nameRef}
          onSubmit={onSubmit}
          onStale={onStale}
          onClose={() => onOpenChange(false)}
        />
      </DialogContent>
    </Dialog>
  );
}
