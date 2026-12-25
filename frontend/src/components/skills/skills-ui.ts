import { ApiError, type SkillAgentRef, type SkillKind, type SkillRequirements } from '@/lib/api';
import { localeTag, type Locale, type Translate } from '@/lib/locale';
import { errorText } from '@/lib/error-text';

// ---------------------------------------------------------------------------
// Skills page: wording and form parsing, kept pure for tests
// ---------------------------------------------------------------------------

/** The capabilities a skill can ask for (`alp.security.capabilities.Capability`). */
export const SKILL_CAPABILITIES = [
  'file:read',
  'file:write',
  'network:fetch',
  'code:execute',
  'memory:read',
  'memory:write',
  'channel:send',
  'tool:invoke',
  'schedule:create',
  'system:admin',
] as const;

/** Capabilities a skill gets only after the operator confirms them. */
export const DANGEROUS_CAPABILITIES: ReadonlySet<string> = new Set(['code:execute', 'file:write', 'system:admin']);

/** English sources for t(): what each capability lets a skill do. */
export const CAPABILITY_LABELS: Readonly<Record<(typeof SKILL_CAPABILITIES)[number], string>> = {
  'file:read': 'Read files',
  'file:write': 'Write files',
  'network:fetch': 'Fetch from the network',
  'code:execute': 'Run code',
  'memory:read': 'Read memory',
  'memory:write': 'Write memory',
  'channel:send': 'Send messages through channels',
  'tool:invoke': 'Call tools',
  'schedule:create': 'Create schedules',
  'system:admin': 'Administer the system',
};

export function capabilityLabel(capability: string, t: Translate): string {
  return Object.prototype.hasOwnProperty.call(CAPABILITY_LABELS, capability)
    ? t(CAPABILITY_LABELS[capability as keyof typeof CAPABILITY_LABELS])
    : capability;
}

export function skillKindLabel(kind: SkillKind, t: Translate): string {
  switch (kind) {
    case 'builtin':
      return t('Built-in');
    case 'workspace':
      return t('Workspace');
    case 'local':
      return t('Written here');
    default:
      return t('Installed from a catalog');
  }
}

/** A skill's description. ALP's own skills have a translation, others keep their author's words. */
export function skillDescription(pkg: { kind: SkillKind; description: string }, t: Translate): string {
  return pkg.kind === 'builtin' ? t(pkg.description) : pkg.description;
}

/** A local skill name: lower-case letters, digits and single hyphens, at most 64 characters. */
export const SKILL_NAME_PATTERN = /^[a-z0-9](?:[a-z0-9]|-(?!-)){0,62}[a-z0-9]$|^[a-z0-9]$/;

export function isSkillName(name: string): boolean {
  return SKILL_NAME_PATTERN.test(name);
}

/** Tool names from a comma- or line-separated list, each once, in order. */
export function parseToolList(text: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of text.split(/[\n,]/)) {
    const name = raw.trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    out.push(name);
  }
  return out;
}

const emptySet = () => ({ mcp: [], connectors: [], tools: [] });

/** True when the requirements ask for nothing. */
export function requirementsEmpty(requirements: SkillRequirements | null | undefined): boolean {
  if (!requirements) return true;
  return [requirements.requires, requirements.optional].every(
    (set) => !set || (!set.mcp?.length && !set.connectors?.length && !set.tools?.length),
  );
}

/** Requirements as the JSON the editor shows; empty when there are none. */
export function requirementsText(requirements: SkillRequirements | null | undefined): string {
  if (requirementsEmpty(requirements)) return '';
  return JSON.stringify(requirements, null, 2);
}

/**
 * The editor's requirements JSON as the request value: `{}` for none (it
 * clears them), the parsed object, or an error to show next to the field.
 */
export function parseRequirements(text: string): { value: SkillRequirements | Record<string, never> } | { error: string } {
  const trimmed = text.trim();
  if (!trimmed) return { value: {} };
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return { error: 'Enter the requirements as JSON, or leave the field empty.' };
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return { error: 'The requirements must be a JSON object with “requires” and “optional”.' };
  }
  const object = parsed as Record<string, unknown>;
  const unknownKeys = Object.keys(object).filter((key) => key !== 'requires' && key !== 'optional');
  if (unknownKeys.length) {
    return { error: 'The requirements must be a JSON object with “requires” and “optional”.' };
  }
  return {
    value: {
      requires: { ...emptySet(), ...(object.requires as object | undefined) },
      optional: { ...emptySet(), ...(object.optional as object | undefined) },
    } as SkillRequirements,
  };
}

/** The agents named in a 409 `assigned` refusal. */
export function assignedAgents(error: unknown): SkillAgentRef[] {
  if (!(error instanceof ApiError) || error.code !== 'assigned') return [];
  const agents = error.details.agents;
  if (!Array.isArray(agents)) return [];
  return agents.flatMap((item) => {
    if (!item || typeof item !== 'object') return [];
    const { id, name } = item as Record<string, unknown>;
    return typeof id === 'string' && id ? [{ id, name: typeof name === 'string' && name ? name : id }] : [];
  });
}

/** What to say when a skills request failed. */
export function skillErrorMessage(error: unknown, t: Translate): string {
  if (!(error instanceof ApiError)) {
    return errorText(error, t);
  }
  switch (error.code) {
    case 'unreachable':
      return t('Couldn’t reach the ALP server. Check that it’s running, then try again.');
    case 'operator_required':
      return t('This needs the operator session. Sign in as the operator in Settings, then try again.');
    case 'operator_unavailable':
      return t('This server doesn’t offer operator sessions, so skills can’t be changed from here.');
    case 'digest_mismatch':
      return t('This skill changed since you opened it. Reload it, then make your edit again.');
    case 'changed':
      return t('The catalog changed since you checked this skill. Check it again before you install it.');
    case 'already_exists':
      return t('A skill with this name already exists. Choose another name.');
    case 'assigned':
      return t('Agents still use this skill. Unassign it from them first.');
    case 'confirmation_required':
      return t('This skill asks for capabilities that need your confirmation. Confirm them, then try again.');
    case 'needs_refresh':
      return t('No catalog is saved for this source yet. Refresh the catalogs first.');
    case 'not_editable':
      return t('Only skills written here can be edited.');
    case 'not_removable':
      return t('Built-in and workspace skills can’t be removed here.');
    default:
      return errorText(error, t);
  }
}

/** A short form of a digest for display: the algorithm and the first characters. */
export function shortDigest(digest: string): string {
  const [algorithm, value] = digest.includes(':') ? digest.split(':', 2) : ['', digest];
  const head = value.slice(0, 12);
  return algorithm ? `${algorithm}:${head}` : head;
}

/** A byte count for display. */
export function formatBytes(bytes: number, locale: Locale): string {
  const units = ['B', 'KB', 'MB'];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = unit === 0 ? 0 : 1;
  return `${value.toLocaleString(localeTag(locale), { maximumFractionDigits: digits })} ${units[unit]}`;
}
