import type { ModelInfo } from '../types';
import { localeTag, type Locale, type Translate } from './locale';
import { cloudModelLabel } from './inference-sources';
import { isEmbedOnlyModel } from './model-capabilities';

/**
 * Which models the app offers.
 *
 * The available models are what the ALP server can run now: the ones it lists
 * itself in `/v1/models` (local engines, OpenAI-compatible servers and the
 * model it started with) and every model of each cloud provider that has a
 * key. The active models are the ones turned on in Settings → Models; chat,
 * agents, the model picker and setup offer only those.
 *
 * `activeModels` is null until the person turns a model on or off. Until
 * then the server's own models are active, so a fresh install chats with its
 * local models and its startup model, and no cloud catalog floods the picker.
 */

/** A cloud provider's catalog, as `GET /v1/cloud/models` reports it. */
export interface CloudCatalog {
  id: string;
  name: string;
  key_configured: boolean;
  source: 'live' | 'builtin';
  models: string[];
}

/**
 * The server's models first, then each keyed cloud provider's catalog. A
 * model both list keeps the server's entry: the server runs it either way.
 */
export function mergeAvailableModels(server: readonly ModelInfo[], catalogs: readonly CloudCatalog[]): ModelInfo[] {
  const seen = new Set(server.map((model) => model.id));
  const merged = [...server];
  for (const catalog of catalogs) {
    if (!catalog.key_configured) continue;
    for (const id of catalog.models) {
      if (seen.has(id)) continue;
      seen.add(id);
      merged.push({ id, object: 'model', created: 0, owned_by: catalog.id, location: 'cloud', provider: catalog.id });
    }
  }
  return merged;
}

/** The ids that are on, from the explicit list or, with none chosen, the server's own models. */
export function activeModelIds(models: readonly ModelInfo[], activeModels: readonly string[] | null): Set<string> {
  if (activeModels === null) return new Set(models.filter((model) => !model.provider).map((model) => model.id));
  return new Set(activeModels);
}

/** The available chat models that are on, in the server's order. */
export function activeModelList(models: readonly ModelInfo[], activeModels: readonly string[] | null): ModelInfo[] {
  const on = activeModelIds(models, activeModels);
  return models.filter((model) => on.has(model.id) && !isEmbedOnlyModel(model.id));
}

/**
 * The explicit list after turning `ids` on or off. Choosing for the first
 * time keeps the server's models on, as they were shown.
 */
export function withModelsActive(
  models: readonly ModelInfo[],
  activeModels: readonly string[] | null,
  ids: readonly string[],
  on: boolean,
): string[] {
  const next = activeModelIds(models, activeModels);
  for (const id of ids) {
    if (on) next.add(id);
    else next.delete(id);
  }
  return [...next];
}

/**
 * The explicit list after a provider's key is saved: its first model turns
 * on so the key does something right away. Null when nothing changes: the
 * provider has no key or models yet, or one of its models is already on.
 */
export function withProviderStarted(
  models: readonly ModelInfo[],
  activeModels: readonly string[] | null,
  catalog: CloudCatalog | undefined,
): string[] | null {
  if (!catalog?.key_configured || catalog.models.length === 0) return null;
  const on = activeModelIds(models, activeModels);
  if (catalog.models.some((id) => on.has(id))) return null;
  return withModelsActive(models, activeModels, [catalog.models[0]], true);
}

/** Notes for ALP's own picks; other models show only their id. */
export const CLOUD_MODEL_NOTES: Record<string, (t: Translate) => string> = {
  'claude-sonnet-5-6': (t) => t('{1} — balanced', { 1: 'Claude Sonnet 5.6' }),
  'claude-opus-5-6': (t) => t('{1} — most capable', { 1: 'Claude Opus 5.6' }),
  'claude-haiku-5-5': (t) => t('{1} — fastest', { 1: 'Claude Haiku 5.5' }),
  'gpt-6.2-sol': (t) => t('{1} — balanced', { 1: 'GPT-6.2 Sol' }),
  'gpt-6.2-astra': (t) => t('{1} — most capable', { 1: 'GPT-6.2 Astra' }),
  'gpt-6-luna': (t) => t('{1} — fastest', { 1: 'GPT-6 Luna' }),
  'gemini-3.8-flash': (t) => t('{1} — fast', { 1: 'Gemini 3.8 Flash' }),
  'gemini-3.5-flash-lite': (t) => t('{1} — lightweight', { 1: 'Gemini 3.5 Flash Lite' }),
  'openrouter/auto': (t) => t('Auto — best model for the task'),
};

/** The second line under a cloud model: its note, or the aggregator that serves it. */
export function cloudModelNote(t: Translate, providerName: string, id: string): string {
  const note = CLOUD_MODEL_NOTES[id];
  if (note) return note(t);
  return cloudModelLabel(id) !== id ? t('{1} via {2}', { 1: cloudModelLabel(id), 2: providerName }) : '';
}

/** How many of a provider's models show before a search narrows the list. */
export const MODEL_PREVIEW_COUNT = 8;

/**
 * The models to show for one source: with a search every match, otherwise
 * the active ones and then the first few others. ALP's picks come first
 * because the lists keep them first.
 */
export function visibleModels(
  models: readonly string[],
  query: string,
  locale: Locale,
  active: ReadonlySet<string> = new Set(),
  expanded = false,
): string[] {
  const needle = query.trim().toLocaleLowerCase(localeTag(locale));
  if (needle) return models.filter((id) => id.toLocaleLowerCase(localeTag(locale)).includes(needle));
  if (expanded) return [...models];
  const on = models.filter((id) => active.has(id));
  const rest = models.filter((id) => !active.has(id)).slice(0, Math.max(0, MODEL_PREVIEW_COUNT - on.length));
  const shown = new Set([...on, ...rest]);
  // Keep the source's own order.
  return models.filter((id) => shown.has(id));
}
