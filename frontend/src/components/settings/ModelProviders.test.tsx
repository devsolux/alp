import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ModelInfo } from '@/types';
import { cloudProviderOption, localServer } from '@/lib/inference-sources';
import { MODEL_PREVIEW_COUNT, type CloudCatalog } from '@/lib/active-models';

const store = vi.hoisted(() => ({
  state: {
    models: [] as ModelInfo[],
    settings: { activeModels: null as string[] | null },
    updateSettings: () => {},
  },
}));

vi.mock('@/lib/store', () => {
  const useAppStore = (selector: (state: typeof store.state) => unknown) => selector(store.state);
  useAppStore.getState = () => store.state;
  return { useAppStore };
});

import { ActiveModelsRow, CloudProviderGroup, ServerGroup } from './ModelProviders';

const model = (id: string, extra: Partial<ModelInfo> = {}): ModelInfo => ({
  id,
  object: 'model',
  created: 0,
  owned_by: 'alp',
  location: 'local',
  ...extra,
});

const lmstudio = localServer('lmstudio');
const atlas = cloudProviderOption('atlascloud')!;
const atlasCatalog: CloudCatalog = {
  id: 'atlascloud',
  name: 'Atlas Cloud',
  key_configured: true,
  source: 'builtin',
  models: [...atlas.models],
};

function useDesktop(desktop: boolean) {
  vi.stubGlobal('window', desktop ? { __TAURI_INTERNALS__: {} } : {});
}

beforeEach(() => {
  store.state.models = [];
  store.state.settings.activeModels = null;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('active models row', () => {
  it('offers Use Defaults only once the person has chosen models', () => {
    store.state.models = [model('qwen3.5:9b', { engine: 'ollama' }), model('gpt-6.2-sol', { location: 'cloud', provider: 'openai' })];

    const automatic = renderToStaticMarkup(<ActiveModelsRow />);
    expect(automatic).toContain('Until you choose');
    expect(automatic).toMatch(/<button[^>]*disabled=""[^>]*>Use Defaults<\/button>/);

    store.state.settings.activeModels = ['qwen3.5:9b', 'gpt-6.2-sol'];
    const chosen = renderToStaticMarkup(<ActiveModelsRow />);
    expect(chosen).toContain('2 models are on.');
    expect(chosen).not.toMatch(/<button[^>]*disabled=""[^>]*>Use Defaults<\/button>/);
  });
});

describe('server group', () => {
  it('opens with its address, key and a switch for each model it serves', () => {
    useDesktop(true);
    store.state.models = [
      model('qwen3.5-9b', { engine: 'lmstudio' }),
      model('gemma-4-12b', { engine: 'lmstudio' }),
    ];
    store.state.settings.activeModels = ['qwen3.5-9b'];

    const html = renderToStaticMarkup(
      <ServerGroup server={lmstudio} host={null} models={['qwen3.5-9b', 'gemma-4-12b']} desktop onHostSaved={() => {}} />,
    );

    expect(html).toContain('aria-expanded="true"');
    expect(html).toContain('1 of 2 on');
    expect(html).toMatch(/<input id="settings-server-lmstudio-address"[^>]*value="http:\/\/localhost:1234\/v1"/);
    expect(html).toMatch(/<input id="settings-server-lmstudio-key"[^>]*type="password"/);
    const switches = [...html.matchAll(/role="switch" aria-checked="(true|false)"/g)].map(([, on]) => on);
    expect(switches).toEqual(['true', 'false']);
    expect(html).toContain('<label for="settings-server-lmstudio-model-0"');
  });

  it('stays closed without models and points the browser at the config file', () => {
    useDesktop(false);

    const html = renderToStaticMarkup(
      <ServerGroup server={lmstudio} host="http://192.168.1.20:1234/v1" models={[]} desktop={false} onHostSaved={() => {}} />,
    );

    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain('http://192.168.1.20:1234/v1 · No models found');
    expect(html).not.toContain('settings-server-lmstudio-panel');
  });
});

describe('cloud provider group', () => {
  it('keeps the key next to the models it unlocks', () => {
    useDesktop(true);
    store.state.models = atlas.models.map((id) => model(id, { location: 'cloud', provider: 'atlascloud' }));
    store.state.settings.activeModels = [atlas.models[0]];

    const html = renderToStaticMarkup(
      <CloudProviderGroup provider={atlas} catalog={atlasCatalog} desktop onKeyChange={() => {}} />,
    );

    expect(html).toContain('aria-expanded="true"');
    const keyInput = html.match(/<input id="settings-cloud-atlascloud-key"[^>]*>/)?.[0];
    expect(keyInput).toBeDefined();
    expect(keyInput).not.toContain('disabled');
    // Aggregator prefixes are dropped from the label and named in the note.
    expect(html).toContain('>deepseek-ai/deepseek-v4-pro</label>');
    expect(html).toContain('deepseek-ai/deepseek-v4-pro via Atlas Cloud');
    expect(html).toContain(`1 of ${atlas.models.length} on`);
  });

  it('says when a provider has no key and lists none of its models', () => {
    useDesktop(false);

    const html = renderToStaticMarkup(
      <CloudProviderGroup
        provider={atlas}
        catalog={{ ...atlasCatalog, key_configured: false }}
        desktop={false}
        onKeyChange={() => {}}
      />,
    );

    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain('No API key');
    expect(html).not.toContain('role="switch"');
  });

  it('shows the models that are on first and offers the rest', () => {
    useDesktop(true);
    const ids = Array.from({ length: MODEL_PREVIEW_COUNT + 4 }, (_, i) => `model-${i}`);
    store.state.models = ids.map((id) => model(id, { location: 'cloud', provider: 'openai' }));
    store.state.settings.activeModels = [ids[ids.length - 1]];
    const openai = cloudProviderOption('openai')!;

    const html = renderToStaticMarkup(
      <CloudProviderGroup
        provider={openai}
        catalog={{ id: 'openai', name: 'OpenAI', key_configured: true, source: 'live', models: ids }}
        desktop
        onKeyChange={() => {}}
      />,
    );

    expect(html).toContain('aria-label="Search OpenAI models"');
    expect(html.match(/role="switch"/g)).toHaveLength(MODEL_PREVIEW_COUNT);
    expect(html).toContain(`>${ids[ids.length - 1]}</label>`);
    expect(html).toContain('Show 4 More Models');
  });
});
