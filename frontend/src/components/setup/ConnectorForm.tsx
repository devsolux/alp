import { useId, useState } from 'react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  connectorFieldLabel,
  connectRequestFromInputs,
  requiredFieldsFilled,
  type ConnectorField,
} from '@/components/setup/connector-ui';
import { useTranslation } from '@/lib/i18n';
import type { ConnectRequest } from '@/types/connectors';

/** Native select and textarea, matched to the Input primitive: the 3:1 field
 *  border, and a focus ring in place of the outline. */
export const FIELD_CLASS =
  'block w-full min-w-0 rounded-lg border border-line-strong bg-field px-2.5 py-1.5 text-sm text-fg outline-none transition-colors placeholder:text-fg-3 focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/40 disabled:cursor-not-allowed disabled:opacity-60';
export const LABEL_CLASS = 'mb-1 block text-footnote font-medium text-fg-2';

/** One labelled connector input: a select when the catalogue lists options, else a text field. */
export function ConnectorFieldControl({
  field,
  value,
  onChange,
}: {
  field: ConnectorField;
  value: string;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const t = useTranslation();
  const { label, placeholder } = connectorFieldLabel(field, t);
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
            <option key={option.value} value={option.value}>{t(option.label)}</option>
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
          {...(field.name === 'port' ? { min: 1, max: 65535, step: 1, inputMode: 'numeric' as const } : {})}
          autoComplete="off"
          spellCheck={false}
        />
      )}
    </div>
  );
}

/** The credential form for a connector catalogue entry, shared by the Connectors and Agents pages. */
export function InlineConnectForm({
  fields,
  loading,
  disabled = false,
  onSubmit,
}: {
  fields: readonly ConnectorField[];
  loading: boolean;
  disabled?: boolean;
  onSubmit: (req: ConnectRequest) => void;
}) {
  const t = useTranslation();
  const [inputs, setInputs] = useState<Record<string, string>>(() =>
    Object.fromEntries(fields.map((field) => [field.name, field.defaultValue || ''])),
  );
  const submitDisabled = loading || disabled || !requiredFieldsFilled(fields, inputs);

  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!submitDisabled) onSubmit(connectRequestFromInputs(fields, inputs));
      }}
    >
      {fields.map((f) => (
        <ConnectorFieldControl
          key={f.name}
          field={f}
          value={inputs[f.name] || ''}
          onChange={(value) => setInputs((current) => ({ ...current, [f.name]: value }))}
        />
      ))}
      <Button type="submit" size="lg" className="mt-1 w-full" disabled={submitDisabled}>
        {loading ? t('Connecting…') : t('Connect')}
      </Button>
    </form>
  );
}

/** The Connect button of a connector that takes no credential (see
 *  `connectsWithoutCredentials`). It sends an empty request. */
export function LocalConnectButton({
  name,
  loading,
  disabled = false,
  onConnect,
}: {
  name: string;
  loading: boolean;
  disabled?: boolean;
  onConnect: (req: ConnectRequest) => void;
}) {
  const t = useTranslation();
  return (
    <Button size="lg" className="mt-1 w-full" onClick={() => onConnect({})} disabled={loading || disabled}>
      {loading ? t('Connecting…') : t('Connect {1}', { 1: name })}
    </Button>
  );
}
