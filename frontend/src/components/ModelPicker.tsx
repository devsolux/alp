import { useTranslation } from '@/lib/i18n';
import { useState } from 'react';
import { cn } from '@/lib/utils';

/** One entry in a model list. `label` is what people read; `id` is what is saved. */
export interface ModelOption {
  id: string;
  label: string;
}

/** The select value for "type another model". No model id contains a NUL. */
const OTHER = '\u0000other';

/**
 * A model list with a way out: people pick from what the source offers, or
 * choose "Other model…" and type any id. With no options it is just the field.
 */
export function ModelPicker({
  id,
  label,
  options,
  value,
  onChange,
  disabled = false,
  placeholder,
  describedBy,
  selectClassName,
  inputClassName,
}: {
  id: string;
  /** The translated name of the control, for assistive technology. */
  label: string;
  options: readonly ModelOption[];
  value: string;
  onChange: (model: string) => void;
  disabled?: boolean;
  placeholder?: string;
  describedBy?: string;
  selectClassName?: string;
  inputClassName?: string;
}) {
  const t = useTranslation();
  const listed = options.some((option) => option.id === value);
  const [typing, setTyping] = useState(false);
  // A blank or unlisted value is typed: the select shows "Other model…", not
  // a first option that isn't the saved value.
  const typed = options.length === 0 || typing || !listed;

  const field = (
    <input
      id={options.length ? `${id}-custom` : id}
      aria-label={options.length ? t('Model ID') : label}
      aria-describedby={describedBy}
      type="text"
      dir="ltr"
      value={value}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value)}
      placeholder={placeholder}
      autoCapitalize="off"
      autoComplete="off"
      spellCheck={false}
      className={inputClassName}
    />
  );

  if (options.length === 0) return field;
  return (
    <>
      <select
        id={id}
        aria-label={label}
        aria-describedby={describedBy}
        value={typed ? OTHER : value}
        disabled={disabled}
        onChange={(event) => {
          if (event.target.value === OTHER) {
            setTyping(true);
            onChange('');
          } else {
            setTyping(false);
            onChange(event.target.value);
          }
        }}
        className={cn('cursor-pointer', selectClassName)}
      >
        {options.map((option) => (
          <option key={option.id} value={option.id}>{option.label}</option>
        ))}
        <option value={OTHER}>{t('Other model…')}</option>
      </select>
      {typed && field}
    </>
  );
}
