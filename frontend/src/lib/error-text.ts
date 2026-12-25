import { isMessage, type Translate } from '@/lib/locale';

/** `Couldn’t load the team (HTTP 503)` or `Sync failed: 503`. */
const WITH_STATUS = /^(.+?)(?: \(HTTP (\d{3})\)|: (\d{3}))$/s;
/** `Couldn’t add the text (HTTP 503). Check that …`: the catalog has `{status}` there. */
const STATUS_INSIDE = /\(HTTP (\d{3})\)/;
/** `Failed to load model: <what the server said>`. */
const WITH_DETAIL = /^(.+?): (.+)$/s;

function translated(message: string, t: Translate): string {
  if (isMessage(message)) return t(message);
  const inside = STATUS_INSIDE.exec(message);
  if (inside) {
    const source = message.replace(STATUS_INSIDE, '(HTTP {status})');
    if (isMessage(source)) return t(source, { status: inside[1] });
  }
  const status = WITH_STATUS.exec(message);
  if (status && isMessage(status[1])) {
    return t('{message} (HTTP {status})', { message: t(status[1]), status: status[2] ?? status[3] });
  }
  const detail = WITH_DETAIL.exec(message);
  if (detail && isMessage(detail[1])) {
    return t('{message}: {detail}', { message: t(detail[1]), detail: detail[2] });
  }
  return message;
}

/**
 * What to show for an error, or for the message kept from one. ALP's own messages are
 * English catalog keys, so they are translated here. Text from a server, a provider or
 * the operating system isn't in the catalog and stays as it came. `fallback` is for an
 * error that says nothing.
 */
export function errorText(
  error: unknown,
  t: Translate,
  fallback = t('Something went wrong. Try again.'),
): string {
  const message = error instanceof Error ? error.message : typeof error === 'string' ? error : '';
  return message ? translated(message, t) : fallback;
}
