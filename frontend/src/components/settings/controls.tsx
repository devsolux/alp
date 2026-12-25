import { useLocale, useTranslation } from '@/lib/i18n';
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import {
  deleteToolCredential,
  fetchToolCredentialStatus,
  getCloudKeyStatus,
  isTauri,
  saveCloudKey,
  saveToolCredentials,
} from '@/lib/api';
import { operatorRefusal } from '@/lib/operator-access';
import { cn } from '@/lib/utils';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { OperatorRefusalText } from '@/components/operator/OperatorNotice';
import { localeTag } from '@/lib/locale';

/** Sent when a key is saved or removed, so every view of its status refreshes. */
export const CLOUD_KEY_STATUS_CHANGED = 'alp-cloud-key-status-changed';

/** Text fields and selects. Focus uses the global :focus-visible outline. */
export const FIELD_CLASS = 'h-8 rounded-lg border border-line-strong bg-field px-2.5 text-sm text-fg placeholder:text-fg-3';
export const SELECT_CLASS = `${FIELD_CLASS} cursor-pointer`;

/**
 * A settings group in the System Settings style: a heading above a rounded
 * inset list of rows.
 */
export function Section({
  id,
  title,
  description,
  children,
}: {
  id: string;
  title: string;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section id={id} aria-labelledby={`${id}-heading`} className="flex scroll-mt-6 flex-col gap-2">
      <div className="px-1">
        <h2 id={`${id}-heading`} className="text-sm font-semibold text-fg">
          {title}
        </h2>
        {description && <p className="mt-0.5 text-xs text-fg-2">{description}</p>}
      </div>
      <div className="rounded-xl border border-line bg-elevated px-4">{children}</div>
    </section>
  );
}

/**
 * One setting: a label and description on the left, the control on the
 * right. With `controlId`, the label is a real <label> for that control and
 * the description gets the id `${controlId}-description` for
 * aria-describedby. Pass `group` when the control is a radio group, which a
 * <label> cannot name; it uses aria-labelledby on `${controlId}-label`.
 * `labelDir` sets the label's direction, for model ids that read left to right.
 */
export function SettingRow({
  label,
  description,
  controlId,
  group = false,
  labelDir,
  children,
}: {
  label: string;
  description?: ReactNode;
  controlId?: string;
  group?: boolean;
  labelDir?: 'ltr';
  children: ReactNode;
}) {
  return (
    // In a narrow window the control goes below its label instead of squeezing it.
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-line-subtle py-3 last:border-b-0">
      <div className="min-w-0 grow basis-48">
        {controlId && !group ? (
          <label htmlFor={controlId} id={`${controlId}-label`} dir={labelDir} className="block break-words text-start text-sm text-fg">
            {label}
          </label>
        ) : (
          <div id={controlId ? `${controlId}-label` : undefined} dir={labelDir} className="break-words text-start text-sm text-fg">
            {label}
          </div>
        )}
        {description && (
          <p
            id={controlId ? `${controlId}-description` : undefined}
            className="mt-0.5 text-xs break-words text-fg-2"
          >
            {description}
          </p>
        )}
      </div>
      <div className="max-w-full shrink-0">{children}</div>
    </div>
  );
}

/** A range input with its current value, in the interface language's number format, beside it. */
export function Slider({
  id,
  min,
  max,
  step,
  value,
  onChange,
  format,
}: {
  id: string;
  min: number;
  max: number;
  step: number;
  value: number;
  onChange: (value: string) => void;
  /** Formats the value shown beside the slider; defaults to a plain number. */
  format?: (value: number) => string;
}) {
  const locale = useLocale();
  return (
    <div className="flex items-center gap-3">
      <input
        id={id}
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        aria-describedby={`${id}-description`}
        // Screen readers read the formatted value ("25%"), not the raw 0.25.
        aria-valuetext={format ? format(value) : undefined}
        onChange={(e) => onChange(e.target.value)}
        className="w-32 cursor-pointer accent-tint"
      />
      <output htmlFor={id} className="w-12 text-end text-xs text-fg-2 tabular-nums">
        {format ? format(value) : new Intl.NumberFormat(localeTag(locale)).format(value)}
      </output>
    </div>
  );
}

/** An on/off switch. Label it with a <label htmlFor> on `id`. */
export function Switch({
  id,
  checked,
  onCheckedChange,
  disabled = false,
  describedBy,
}: {
  id: string;
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  describedBy?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-describedby={describedBy}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        'inline-flex h-6 w-11 shrink-0 cursor-pointer items-center rounded-full border p-0.5 transition-colors motion-reduce:transition-none',
        'disabled:cursor-default disabled:opacity-40',
        checked ? 'border-tint bg-tint' : 'border-line-strong bg-fill-2',
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'inline-block size-5 rounded-full shadow-sm transition-transform motion-reduce:transition-none',
          checked ? 'translate-x-4.5 bg-on-tint rtl:-translate-x-4.5' : 'translate-x-0 bg-elevated ring-1 ring-line-strong dark:bg-fg-2',
        )}
      />
    </button>
  );
}

/** A status dot beside its text label. The dot is decorative. */
export function StatusText({ tone, children }: { tone: 'positive' | 'danger' | 'neutral'; children: ReactNode }) {
  return (
    <div className="flex items-center gap-2">
      <span
        aria-hidden="true"
        className={cn(
          'size-2 shrink-0 rounded-full',
          tone === 'positive' ? 'bg-positive' : tone === 'danger' ? 'bg-danger' : 'bg-fg-3',
        )}
      />
      <span className="text-xs text-fg-2">{children}</span>
    </div>
  );
}

/**
 * A secret saved where ALP keeps it: a cloud or server key in the desktop
 * app's keychain, or a tool's credential (`toolName`) on the local server.
 * The field never shows a saved value; it says one is saved and offers to
 * remove it. `onChange` runs after a save or a removal.
 */
export function ApiKeyInput({
  id,
  label,
  keyName,
  placeholder,
  toolName,
  describedBy,
  onChange,
}: {
  id: string;
  /** The provider, used in accessible names and the confirmation: "OpenAI". */
  label: string;
  keyName: string;
  placeholder: string;
  toolName?: string;
  describedBy?: string;
  onChange?: (saved: boolean) => void;
}) {
  const t = useTranslation();
  const [value, setValue] = useState('');
  const [saved, setSaved] = useState(false);
  const [hasKey, setHasKey] = useState(false);
  // A sentence, or the operator sign-in line: a tool's server-side key needs
  // the operator session (the desktop keychain does not).
  const [error, setError] = useState<ReactNode>('');
  const [confirmRemove, setConfirmRemove] = useState(false);
  const desktopKeyStorage = isTauri();
  const serverToolStorage = !desktopKeyStorage && !!toolName;
  const canManage = desktopKeyStorage || serverToolStorage;

  const refresh = useCallback(async () => {
    if (!canManage) {
      setHasKey(false);
      return;
    }
    try {
      const status = desktopKeyStorage
        ? await getCloudKeyStatus()
        : await fetchToolCredentialStatus(toolName!);
      setHasKey(!!status[keyName]);
    } catch {
      setHasKey(false);
    }
  }, [canManage, desktopKeyStorage, keyName, toolName]);

  useEffect(() => {
    void refresh();
    window.addEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
    return () => window.removeEventListener(CLOUD_KEY_STATUS_CHANGED, refresh);
  }, [refresh]);

  const announceSaved = () => {
    setSaved(true);
    window.dispatchEvent(new Event(CLOUD_KEY_STATUS_CHANGED));
    setTimeout(() => setSaved(false), 2000);
  };

  const save = async (v: string) => {
    const next = v.trim();
    if (!next) return;
    setError('');
    try {
      if (desktopKeyStorage) {
        await saveCloudKey(keyName, next);
      } else if (toolName) {
        await saveToolCredentials(toolName, { [keyName]: next });
      } else {
        return;
      }
      setValue('');
      setHasKey(true);
      announceSaved();
      onChange?.(true);
    } catch (e: any) {
      const refusal = operatorRefusal(e);
      setError(refusal
        ? <OperatorRefusalText refusal={refusal} />
        : e?.message || t('Couldn’t save the {1} key. Check the key and try again.', { 1: label }));
    }
  };

  const remove = async () => {
    setError('');
    try {
      if (desktopKeyStorage) {
        await saveCloudKey(keyName, '');
      } else if (toolName) {
        await deleteToolCredential(toolName, keyName);
      } else {
        return;
      }
      setValue('');
      setHasKey(false);
      announceSaved();
      onChange?.(false);
    } catch (e: any) {
      const refusal = operatorRefusal(e);
      setError(refusal
        ? <OperatorRefusalText refusal={refusal} />
        : e?.message || t('Couldn’t remove the {1} key. Try again.', { 1: label }));
    }
  };

  return (
    <div className="flex flex-col items-end">
      <div className="flex items-center gap-2">
        {/* No `disabled:` variants here: the input is matched as a whole in tests. */}
        <input
          id={id}
          type="password"
          value={value}
          aria-describedby={describedBy}
          onChange={e => setValue(e.target.value)}
          onBlur={() => { if (value.trim()) void save(value); }}
          onKeyDown={e => { if (e.key === 'Enter' && value.trim()) void save(value); }}
          placeholder={hasKey ? (desktopKeyStorage ? t('Saved in secure storage') : t('Saved by local server')) : placeholder}
          disabled={!canManage}
          autoComplete="off"
          spellCheck={false}
          className={`w-48 ${FIELD_CLASS}${canManage ? '' : ' cursor-not-allowed opacity-60'}`}
        />
        {hasKey && (
          <Button
            variant="outline"
            size="sm"
            aria-label={t('Remove {1} API key', { 1: label })}
            className="border-danger/60 text-danger hover:bg-danger/10"
            onClick={() => setConfirmRemove(true)}
          >
            {t('Remove')}
          </Button>
        )}
      </div>
      {/* Always mounted so the change is announced; empty, it takes no space. */}
      <span role="status" className={saved ? 'mt-1 text-xs text-positive' : ''}>{saved ? t('Saved') : ''}</span>
      {error && <span role="alert" className="mt-1 max-w-xs text-end text-xs text-danger">{error}</span>}
      <ConfirmDialog
        open={confirmRemove}
        onOpenChange={setConfirmRemove}
        title={t('Remove {1} API Key?', { 1: label })}
        description={t('ALP can\'t use {1} until you add a key again. Many providers show a key only once, so keep a copy before you remove it.', { 1: label })}
        confirmLabel={t('Remove Key')}
        destructive
        onConfirm={remove}
      />
    </div>
  );
}
