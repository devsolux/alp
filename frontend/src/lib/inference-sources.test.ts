import { describe, expect, it } from 'vitest';
import {
  ALP_SERVER_PORT,
  CLOUD_PROVIDER_OPTIONS,
  DEFAULT_OLLAMA_MODEL,
  LOCAL_SERVERS,
  QWEN_OLLAMA_MODELS,
  cloudModelChoices,
  cloudModelLabel,
  cloudProviderOption,
  defaultOllamaModel,
  localServer,
  ollamaModelChoices,
  orderModels,
  serverUrlProblem,
  urlAfterServerChange,
} from '@/lib/inference-sources';

const read = (files: Record<string, string>) => Object.values(files)[0] ?? '';
const desktopShell = read(import.meta.glob<string>('../../src-tauri/src/lib.rs', { query: '?raw', import: 'default', eager: true }));
const cloudEngine = read(import.meta.glob<string>('../../../src/alp/engine/cloud.py', { query: '?raw', import: 'default', eager: true }));
const overlay = read(import.meta.glob<string>('../../src-tauri/src/overlay.html', { query: '?raw', import: 'default', eager: true }));

describe('server URL checks', () => {
  it.each([
    'http://localhost:1234/v1',
    'https://gpu-box.lan:8443/v1',
    // Another machine may use port 8000; only this computer's port 8000 is ALP's.
    'http://gpu-box:8000/v1',
  ])('accepts %s', (url) => {
    expect(serverUrlProblem(url)).toBeNull();
  });

  it.each([
    'localhost:1234',
    'ftp://localhost:1234',
    'http://user:secret@localhost:1234/v1',
    'http://localhost:1234/v1?key=1',
    'http://localhost:1234/v1#top',
    'not a url',
  ])('rejects %s', (url) => {
    expect(serverUrlProblem(url)).toBe('invalid');
  });

  // vLLM's default port is ALP's own, so the check must flag it instead of finding ALP.
  it.each(['http://localhost:8000/v1', 'http://127.0.0.1:8000', 'http://[::1]:8000/v1'])(
    'flags ALP’s own port at %s',
    (url) => {
      expect(serverUrlProblem(url)).toBe('alp_port');
    },
  );

  it('suggests no default address on ALP’s own port', () => {
    for (const server of LOCAL_SERVERS) {
      expect(serverUrlProblem(server.defaultUrl), server.id).toBeNull();
      expect(new URL(server.defaultUrl).port).not.toBe(ALP_SERVER_PORT);
      expect(server.getUrl).toMatch(/^https:\/\//);
    }
  });
});

describe('server type changes', () => {
  it('moves an untouched address to the new server’s default', () => {
    expect(urlAfterServerChange('vllm', '')).toBe('http://localhost:8001/v1');
    expect(urlAfterServerChange('vllm', localServer('lmstudio').defaultUrl)).toBe(localServer('vllm').defaultUrl);
  });

  it('keeps an address the person typed', () => {
    expect(urlAfterServerChange('sglang', 'http://gpu-box:9000/v1')).toBe('http://gpu-box:9000/v1');
  });

  it('falls back to the first server for an unknown id', () => {
    expect(localServer('unknown').id).toBe('lmstudio');
  });
});

describe('cloud provider catalog', () => {
  it('drops aggregator prefixes from model labels only', () => {
    expect(cloudModelLabel('openrouter/anthropic/claude-sonnet-5.5')).toBe('anthropic/claude-sonnet-5.5');
    expect(cloudModelLabel('atlascloud/zai-org/GLM-4.6')).toBe('zai-org/GLM-4.6');
    expect(cloudModelLabel('claude-sonnet-5-5')).toBe('claude-sonnet-5-5');
  });

  it('finds providers by id', () => {
    expect(cloudProviderOption('deepseek')?.keyName).toBe('DEEPSEEK_API_KEY');
    expect(cloudProviderOption('codex')).toBeUndefined();
    expect(cloudProviderOption(undefined)).toBeUndefined();
  });

  it('links every provider to an https page for creating a key', () => {
    for (const provider of CLOUD_PROVIDER_OPTIONS) {
      expect(provider.keyUrl, provider.id).toMatch(/^https:\/\//);
      expect(provider.models.length, provider.id).toBeGreaterThan(0);
    }
  });
});

describe('model lists', () => {
  it('puts the built-in picks a live list still has first and drops retired ones', () => {
    expect(orderModels(['x', 'b', 'a'], ['a', 'retired', 'b'])).toEqual(['a', 'b', 'x']);
    expect(orderModels([], ['a'])).toEqual([]);
  });

  it('uses a provider’s own list when it has one, else the built-in list', () => {
    const anthropic = cloudProviderOption('anthropic')!;
    expect(cloudModelChoices(anthropic, ['claude-new-6', 'claude-sonnet-5-6'])).toEqual({
      models: ['claude-sonnet-5-6', 'claude-new-6'],
      source: 'live',
    });
    for (const live of [null, undefined, []]) {
      expect(cloudModelChoices(anthropic, live)).toEqual({ models: [...anthropic.models], source: 'builtin' });
    }
  });

  it('offers Ollama’s recommended model first, then downloads, then the catalogue', () => {
    const choices = ollamaModelChoices({ models: ['llama3.3:70b', 'qwen3.5:9b'], recommended_model: 'qwen3.8:27b' });
    expect(choices.slice(0, 3)).toEqual([
      { id: 'qwen3.8:27b', installed: false, recommended: true, sizeGb: 18 },
      { id: 'llama3.3:70b', installed: true, recommended: false, sizeGb: undefined },
      { id: 'qwen3.5:9b', installed: true, recommended: false, sizeGb: 6.6 },
    ]);
    expect(new Set(choices.map((choice) => choice.id)).size).toBe(choices.length);
    for (const model of QWEN_OLLAMA_MODELS) expect(choices.some((choice) => choice.id === model.id)).toBe(true);
  });

  it('lists a downloaded model once, matching Ollama’s :latest tag to the plain name', () => {
    const choices = ollamaModelChoices({ models: ['qwen3.5:4b', 'gemma3:latest'], recommended_model: 'qwen3.5:4b' });
    expect(choices[0]).toEqual({ id: 'qwen3.5:4b', installed: true, recommended: true, sizeGb: 3.4 });
    expect(choices.filter((choice) => choice.id === 'qwen3.5:4b')).toHaveLength(1);
    expect(ollamaModelChoices({ models: ['gemma3:latest'], recommended_model: 'gemma3' })[0]).toMatchObject({
      id: 'gemma3',
      installed: true,
      recommended: true,
    });
  });

  it('preselects a downloaded model so nothing downloads unasked', () => {
    expect(defaultOllamaModel({ models: ['qwen3.8:27b', 'qwen3.5:4b'], recommended_model: 'qwen3.5:4b' })).toBe('qwen3.5:4b');
    expect(defaultOllamaModel({ models: ['llama3.3:70b'], recommended_model: 'qwen3.5:4b' })).toBe('llama3.3:70b');
    expect(defaultOllamaModel({ models: [], recommended_model: 'qwen3.6:35b' })).toBe('qwen3.6:35b');
    // Ollama not running, or the shell could not tell.
    expect(defaultOllamaModel(null)).toBe(DEFAULT_OLLAMA_MODEL);
  });
});

describe('agreement with the desktop shell and the cloud engine', () => {
  it('offers the local servers the desktop shell accepts', () => {
    const engines = desktopShell.match(/const CUSTOM_ENGINES: &\[&str\] = &\[([^\]]+)\]/)?.[1] ?? '';
    expect([...engines.matchAll(/"([^"]+)"/g)].map(([, id]) => id)).toEqual(LOCAL_SERVERS.map((server) => server.id));
  });

  it('offers the cloud providers and key names the desktop shell accepts', () => {
    const providers = [...desktopShell.matchAll(/id: "([^"]+)",\s*name: "[^"]+",\s*key_name: "([^"]+)"/g)]
      .map(([, id, keyName]) => `${id}=${keyName}`);
    expect(providers).toEqual(CLOUD_PROVIDER_OPTIONS.map((provider) => `${provider.id}=${provider.keyName}`));
  });

  it('offers only models the cloud engine lists, so the chat picker keeps them', () => {
    const listed = new Set([...cloudEngine.matchAll(/^\s+"([^"]+)",$/gm)].map(([, id]) => id));
    expect(listed.size).toBeGreaterThan(20);
    for (const provider of CLOUD_PROVIDER_OPTIONS) {
      for (const model of provider.models) {
        expect(listed.has(model), `${provider.id}: ${model}`).toBe(true);
      }
    }
  });

  // The overlay asks the server for live cloud models rather than embedding a fixed list.
  it('lets the overlay ask the server for live cloud models', () => {
    expect(overlay).toContain("getJson('/v1/cloud/models')");
    expect(overlay).not.toContain('__CLOUD_MODELS__');
    expect(desktopShell).not.toContain('__CLOUD_MODELS__');
  });

  it('offers the Qwen models the desktop shell downloads', () => {
    const table = desktopShell.match(/const QWEN_MODELS: &\[\(&str, f64, f64\)\] = &\[([\s\S]*?)\];/)?.[1] ?? '';
    const shell = [...table.matchAll(/\("([^"]+)", ([\d.]+), ([\d.]+)\)/g)]
      .map(([, id, size, ram]) => `${id}=${Number(size)}/${Number(ram)}`);
    expect(shell.length).toBeGreaterThan(5);
    expect(QWEN_OLLAMA_MODELS.map((model) => `${model.id}=${model.sizeGb}/${model.minRamGb}`)).toEqual(shell);
    const startup = desktopShell.match(/const STARTUP_MODEL: &str = "([^"]+)";/)?.[1];
    expect(startup).toBe(DEFAULT_OLLAMA_MODEL);
  });
});
