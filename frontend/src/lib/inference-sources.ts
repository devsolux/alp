import type { Translate } from '@/lib/locale';

/**
 * What the first-run setup offers: where to get each local server, and which
 * cloud providers and models ALP can use.
 *
 * Keep this in step with the desktop shell and the Python engines:
 * - local server ids are `CUSTOM_ENGINES` in `frontend/src-tauri/src/lib.rs`;
 * - cloud provider ids and key names are `CLOUD_PROVIDERS` there;
 * - cloud model ids come from the per-provider lists in
 *   `src/alp/engine/cloud.py`, so the chat's model picker lists the one you choose;
 * - the Qwen models for Ollama are `QWEN_MODELS` there.
 *
 * These lists are only the fallback. Setup asks each source for its own models
 * (Ollama's downloads, the server's `/v1/models`, the provider's list once the
 * key checks out) and always lets people type any other model id.
 */

export const OLLAMA_DOWNLOAD_URL = 'https://ollama.com/download';

/** ALP's own API server port in the desktop app (`ALP_PORT`). */
export const ALP_SERVER_PORT = '8000';

/**
 * The Qwen models the desktop app downloads for Ollama, smallest first, with
 * the approximate download size and the memory each needs. Mirrors
 * `QWEN_MODELS` in `frontend/src-tauri/src/lib.rs`.
 */
export interface OllamaCatalogModel {
  id: string;
  name: string;
  sizeGb: number;
  minRamGb: number;
}

export const QWEN_OLLAMA_MODELS: readonly OllamaCatalogModel[] = [
  { id: 'qwen3.5:0.8b', name: 'Qwen 3.5 0.8B', sizeGb: 1.3, minRamGb: 4 },
  { id: 'qwen3.5:2b', name: 'Qwen 3.5 2B', sizeGb: 2.7, minRamGb: 6 },
  { id: 'qwen3.5:4b', name: 'Qwen 3.5 4B', sizeGb: 3.4, minRamGb: 8 },
  { id: 'qwen3.5:9b', name: 'Qwen 3.5 9B', sizeGb: 6.6, minRamGb: 12 },
  { id: 'qwen3.8:27b', name: 'Qwen 3.8 27B', sizeGb: 18, minRamGb: 24 },
  { id: 'qwen3.6:35b', name: 'Qwen 3.6 35B', sizeGb: 23, minRamGb: 32 },
  { id: 'qwen4:35b-a3b', name: 'Qwen 4 35B', sizeGb: 36, minRamGb: 48 },
  { id: 'qwen3.5:122b', name: 'Qwen 3.5 122B', sizeGb: 81, minRamGb: 96 },
];

/** The model the desktop app starts with when it can't tell this computer's memory. */
export const DEFAULT_OLLAMA_MODEL = 'qwen3.5:4b';

/** One model setup can offer for Ollama. */
export interface OllamaModelChoice {
  id: string;
  /** Already downloaded, so choosing it downloads nothing. */
  installed: boolean;
  /** The model the desktop app picks for this computer's memory. */
  recommended: boolean;
  /** Approximate download size, for catalogue models. */
  sizeGb?: number;
}

/** What setup knows about Ollama's models: what `detect_ollama` reports. */
export interface OllamaModels {
  models?: readonly string[];
  recommended_model?: string;
}

const sameOllamaModel = (a: string, b: string) =>
  a === b || a === `${b}:latest` || b === `${a}:latest`;

/**
 * The models setup offers for Ollama: the recommended one first, then the
 * ones already downloaded, then the rest of the Qwen catalogue.
 */
export function ollamaModelChoices(found: OllamaModels | null | undefined): OllamaModelChoice[] {
  const recommended = found?.recommended_model || DEFAULT_OLLAMA_MODEL;
  const installed = found?.models ?? [];
  const isInstalled = (id: string) => installed.some((name) => sameOllamaModel(name, id));
  const size = (id: string) => QWEN_OLLAMA_MODELS.find((model) => model.id === id)?.sizeGb;
  const ids = [recommended, ...installed, ...QWEN_OLLAMA_MODELS.map((model) => model.id)];
  const choices: OllamaModelChoice[] = [];
  for (const id of ids) {
    if (choices.some((choice) => sameOllamaModel(choice.id, id))) continue;
    choices.push({ id, installed: isInstalled(id), recommended: id === recommended, sizeGb: size(id) });
  }
  return choices;
}

/**
 * The model setup preselects for Ollama: the recommended one if it is already
 * downloaded, else a downloaded chat model, so nothing new downloads without
 * the person choosing it; with nothing downloaded, the recommended one.
 */
export function defaultOllamaModel(found: OllamaModels | null | undefined): string {
  const choices = ollamaModelChoices(found);
  return (choices.find((choice) => choice.recommended && choice.installed)
    ?? choices.find((choice) => choice.installed)
    ?? choices[0]).id;
}

/**
 * A live model list with the built-in picks it still has first, in the
 * built-in order, then the rest in the source's own order. A built-in id the
 * source no longer lists is left out. Mirrors `order_models` in
 * `src/alp/engine/cloud_models.py`.
 */
export function orderModels(live: readonly string[], builtin: readonly string[]): string[] {
  const available = new Set(live);
  const first = builtin.filter((model) => available.has(model));
  const chosen = new Set(first);
  return [...first, ...live.filter((model) => !chosen.has(model))];
}

/**
 * A cloud provider's models: the provider's own list when it gave one,
 * otherwise the built-in list.
 */
export function cloudModelChoices(
  provider: CloudProviderOption,
  live: readonly string[] | null | undefined,
): { models: string[]; source: 'live' | 'builtin' } {
  return live && live.length
    ? { models: orderModels(live, provider.models), source: 'live' }
    : { models: [...provider.models], source: 'builtin' };
}

export type LocalServerId = 'lmstudio' | 'vllm' | 'sglang' | 'llamacpp' | 'mlx';

export interface LocalServer {
  id: LocalServerId;
  name: string;
  summary: (t: Translate) => string;
  /** The address the server listens on when started as `startCommand` shows. */
  defaultUrl: string;
  /** A terminal command that starts the server, or null for an app. */
  startCommand: string | null;
  /** Where to download or install it. */
  getUrl: string;
}

export const LOCAL_SERVERS: readonly LocalServer[] = [
  {
    id: 'lmstudio',
    name: 'LM Studio',
    summary: (t) => t('A free desktop app for downloading and running models. In LM Studio, open the Developer tab and start the server.'),
    defaultUrl: 'http://localhost:1234/v1',
    startCommand: null,
    getUrl: 'https://lmstudio.ai/download',
  },
  {
    id: 'vllm',
    name: 'vLLM',
    summary: (t) => t('A fast open-source server for NVIDIA and AMD GPUs. Port 8000 is ALP’s own, so start it on another port.'),
    defaultUrl: 'http://localhost:8001/v1',
    startCommand: 'vllm serve <model> --port 8001',
    getUrl: 'https://docs.vllm.ai',
  },
  {
    id: 'sglang',
    name: 'SGLang',
    summary: (t) => t('A fast open-source server for GPU machines.'),
    defaultUrl: 'http://localhost:30000/v1',
    startCommand: 'python -m sglang.launch_server --model-path <model>',
    getUrl: 'https://docs.sglang.io',
  },
  {
    id: 'llamacpp',
    name: 'llama.cpp',
    summary: (t) => t('A lightweight open-source server for GGUF models. Runs on CPUs and most GPUs.'),
    defaultUrl: 'http://localhost:8080/v1',
    startCommand: 'llama-server -m <model>.gguf --port 8080',
    getUrl: 'https://github.com/ggml-org/llama.cpp',
  },
  {
    id: 'mlx',
    name: 'MLX',
    summary: (t) => t('Apple’s open-source framework for running models on Apple silicon Macs.'),
    defaultUrl: 'http://localhost:8080/v1',
    startCommand: 'mlx_lm.server --model <model>',
    getUrl: 'https://github.com/ml-explore/mlx-lm',
  },
];

export function localServer(id: string): LocalServer {
  return LOCAL_SERVERS.find((server) => server.id === id) ?? LOCAL_SERVERS[0];
}

/**
 * The keychain slot and environment variable for a server's optional key:
 * `LMSTUDIO_API_KEY`. The desktop shell derives the same name.
 */
export function serverKeyName(id: LocalServerId): string {
  return `${id.toUpperCase()}_API_KEY`;
}

/**
 * The URL to show after the server type changes to `to`: that server's
 * default, unless the person already typed an address of their own.
 */
export function urlAfterServerChange(to: string, currentUrl: string): string {
  const current = currentUrl.trim();
  const untouched = current === '' || LOCAL_SERVERS.some((server) => server.defaultUrl === current);
  return untouched ? localServer(to).defaultUrl : currentUrl;
}

export type ServerUrlProblem = 'invalid' | 'alp_port';

/**
 * Why a server URL cannot work, or null. The desktop shell checks again; this
 * only gives a quicker, translated answer.
 */
export function serverUrlProblem(raw: string): ServerUrlProblem | null {
  let url: URL;
  try {
    url = new URL(raw.trim());
  } catch {
    return 'invalid';
  }
  if (!['http:', 'https:'].includes(url.protocol) || !url.hostname) return 'invalid';
  if (url.username || url.password || url.search || url.hash) return 'invalid';
  const loopback = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if (loopback && url.port === ALP_SERVER_PORT) return 'alp_port';
  return null;
}

export type CloudProviderId = 'anthropic' | 'openai' | 'google' | 'openrouter' | 'deepseek' | 'minimax' | 'atlascloud';

export interface CloudProviderOption {
  id: CloudProviderId;
  name: string;
  summary: (t: Translate) => string;
  /** The keychain slot and environment variable for its key. */
  keyName: string;
  /** The provider's page for creating an API key. */
  keyUrl: string;
  keyPlaceholder: string;
  /**
   * Built-in model ids, used until the provider lists its own: the ones the
   * cloud engine knows, first is the default.
   */
  models: readonly string[];
}

export const CLOUD_PROVIDER_OPTIONS: readonly CloudProviderOption[] = [
  {
    id: 'anthropic',
    name: 'Anthropic',
    summary: (t) => t('Claude models'),
    keyName: 'ANTHROPIC_API_KEY',
    keyUrl: 'https://platform.claude.com/settings/keys',
    keyPlaceholder: 'sk-ant-…',
    models: ['claude-sonnet-5-5', 'claude-opus-5-5', 'claude-haiku-5-5', 'claude-fable-5-2'],
  },
  {
    id: 'openai',
    name: 'OpenAI',
    summary: (t) => t('GPT models'),
    keyName: 'OPENAI_API_KEY',
    keyUrl: 'https://platform.openai.com/api-keys',
    keyPlaceholder: 'sk-…',
    models: ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra', 'gpt-6-luna'],
  },
  {
    id: 'google',
    name: 'Google Gemini',
    summary: (t) => t('Gemini models'),
    keyName: 'GEMINI_API_KEY',
    keyUrl: 'https://aistudio.google.com/app/apikey',
    keyPlaceholder: 'AI…',
    models: ['gemini-4-hydrogen', 'gemini-4-carbon', 'gemini-4-neon', 'gemini-3.8-flash', 'gemini-3.5-flash-lite'],
  },
  {
    id: 'openrouter',
    name: 'OpenRouter',
    summary: (t) => t('Multi-provider routing'),
    keyName: 'OPENROUTER_API_KEY',
    keyUrl: 'https://openrouter.ai/settings/keys',
    keyPlaceholder: 'sk-or-…',
    models: [
      'openrouter/auto',
      'openrouter/anthropic/claude-sonnet-5.5',
      'openrouter/openai/gpt-6.2-sol',
      'openrouter/google/gemini-4-carbon',
      'openrouter/deepseek/deepseek-v4-pro',
      'openrouter/qwen/qwen4-max',
      'openrouter/moonshotai/kimi-k3',
      'openrouter/z-ai/glm-5.4',
      'openrouter/mistralai/mistral-large-4-0',
      'openrouter/meta-llama/llama-4-maverick',
    ],
  },
  {
    id: 'deepseek',
    name: 'DeepSeek',
    summary: (t) => t('DeepSeek models'),
    keyName: 'DEEPSEEK_API_KEY',
    keyUrl: 'https://platform.deepseek.com/api_keys',
    keyPlaceholder: 'sk-…',
    models: ['deepseek-flash', 'deepseek-v4-pro'],
  },
  {
    id: 'minimax',
    name: 'MiniMax',
    summary: (t) => t('MiniMax models'),
    keyName: 'MINIMAX_API_KEY',
    keyUrl: 'https://platform.minimax.io/user-center/basic-information/interface-key',
    keyPlaceholder: 'eyJ…',
    models: ['MiniMax-M4', 'MiniMax-M3.1-Flash', 'MiniMax-M3'],
  },
  {
    id: 'atlascloud',
    name: 'Atlas Cloud',
    summary: (t) => t('Models routed through Atlas Cloud'),
    keyName: 'ATLASCLOUD_API_KEY',
    keyUrl: 'https://atlascloud.ai/docs/en/api-keys',
    keyPlaceholder: 'apikey-…',
    models: [
      'atlascloud/deepseek-ai/deepseek-v4-pro',
      'atlascloud/qwen/qwen3.6-plus',
      'atlascloud/openai/gpt-5.4-mini',
      'atlascloud/deepseek-ai/deepseek-v3.2',
      'atlascloud/qwen/qwen3.5-35b-a3b',
      'atlascloud/zai-org/GLM-4.6',
      'atlascloud/moonshotai/kimi-k2.5',
      'atlascloud/minimaxai/minimax-m2.5',
    ],
  },
];

export function cloudProviderOption(id: string | undefined): CloudProviderOption | undefined {
  return CLOUD_PROVIDER_OPTIONS.find((provider) => provider.id === id);
}

/** A model id as people read it: aggregators drop their routing prefix. */
export function cloudModelLabel(model: string): string {
  return model.replace(/^(openrouter|atlascloud)\//, '');
}
