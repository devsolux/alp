import {
  checkCloudKey,
  checkInferenceEndpoint,
} from '@/lib/api';
import {
  cloudModelChoices,
  serverUrlProblem,
  type CloudProviderOption,
  type LocalServer,
} from '@/lib/inference-sources';
import type { Translate } from '@/lib/locale';
import { cloudKeyCheckMessage, endpointCheckMessage, serverUrlMessage } from '@/components/InferenceSourceSetup';

/** A model list the Models section asks a source for. */
export type ModelListState =
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'ready'; models: string[]; live: boolean }
  | { kind: 'error'; message: string };

const failureText = (err: unknown) => (err instanceof Error ? err.message : String(err));

/**
 * A cloud provider's models, asked with the key saved for it. A rejected key
 * is an error; a provider that lists nothing, or can't be asked, leaves ALP's
 * own suggestions so a model can still be chosen.
 */
export async function loadCloudModelList(
  t: Translate,
  provider: CloudProviderOption,
  check: typeof checkCloudKey = checkCloudKey,
): Promise<ModelListState> {
  let live: string[] | null = null;
  try {
    const result = await check(provider.id);
    if (result.status === 'invalid') {
      return { kind: 'error', message: cloudKeyCheckMessage(t, result, provider.name)?.text ?? '' };
    }
    if (result.status === 'valid') live = result.models;
  } catch {
    // The shell couldn't ask; the built-in list still works.
  }
  const choices = cloudModelChoices(provider, live);
  return { kind: 'ready', models: choices.models, live: choices.source === 'live' };
}

/** The models an OpenAI-compatible server lists at `host`, or why it can't say. */
export async function loadServerModelList(
  t: Translate,
  server: LocalServer,
  host: string,
  apiKey: string,
  check: typeof checkInferenceEndpoint = checkInferenceEndpoint,
): Promise<ModelListState> {
  const problem = serverUrlProblem(host);
  if (problem) return { kind: 'error', message: serverUrlMessage(t, problem, server) };
  try {
    const result = await check(host.trim(), null, apiKey.trim() || undefined);
    if ((result.status === 'ready' || result.status === 'model_missing') && result.models.length) {
      return { kind: 'ready', models: result.models, live: true };
    }
    const message = endpointCheckMessage(t, result, { url: host.trim(), name: server.name, model: '' });
    return { kind: 'error', message: message?.text ?? '' };
  } catch (err) {
    return { kind: 'error', message: failureText(err) };
  }
}
