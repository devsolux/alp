import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { CloudKeyCheck, EndpointCheck, OllamaPresence } from '@/lib/api';
import { localServer } from '@/lib/inference-sources';
import { translator } from '@/lib/locale';
import {
  CloudProviderSetup,
  CustomEndpointSetup,
  InferenceRecoveryButton,
  InferenceSourceChooser,
  OllamaConsent,
  cloudKeyCheckMessage,
  cloudSubmitAction,
  endpointCheckMessage,
  endpointCheckPasses,
  inferenceSetupReducer,
  modelAfterListing,
  ollamaAvailable,
  ollamaChoiceLabel,
  ollamaDownloadNote,
  persistAndStartInferenceSource,
  serverUrlMessage,
  verifyThenConfirm,
  type InferenceSourceSubmission,
} from './InferenceSourceSetup';

const en = translator('en');

/** What the shell reports about Ollama, with nothing downloaded unless `models` says so. */
function ollama(installed: boolean, running: boolean, models: string[] = []): OllamaPresence {
  return { installed, running, models, recommended_model: 'qwen3.5:4b' };
}

/** The attributes of the button whose text ends with `label`. */
function buttonAttributes(html: string, label: string): string | undefined {
  const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return html.match(new RegExp(`<button([^>]*)>(?:(?!<button).)*?${escaped}</button>`))?.[1];
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('first-run inference source navigation', () => {
  it('requires a second, explicit confirmation before local setup', () => {
    expect(inferenceSetupReducer('choose', 'choose_ollama')).toBe('ollama');
    expect(inferenceSetupReducer('ollama', 'back')).toBe('choose');
  });

  it('lets custom endpoint setup cancel safely back to the chooser', () => {
    expect(inferenceSetupReducer('choose', 'choose_custom')).toBe('custom');
    expect(inferenceSetupReducer('custom', 'back')).toBe('choose');
  });

  it('gives cloud providers their own step', () => {
    expect(inferenceSetupReducer('choose', 'choose_cloud')).toBe('cloud');
    expect(inferenceSetupReducer('cloud', 'back')).toBe('choose');
  });

  it('renders all three sources without claiming any has started', () => {
    const html = renderToStaticMarkup(<InferenceSourceChooser onChoose={vi.fn()} />);

    expect(html).toContain('aria-label="Inference sources"');
    expect(html.match(/<li[ >]/g)).toHaveLength(3);
    expect(html).toContain('Local Ollama');
    expect(html).toContain('OpenAI-compatible server');
    expect(html).toContain('Cloud provider');
    expect(html).toContain('Your messages go to the provider you choose');
    // Before the shell has looked, the Ollama card still says where to get Ollama.
    expect(html).toContain('Needs Ollama, a free app from ollama.com.');
    expect(html).toContain('href="https://ollama.com/download"');
    expect(html).toContain('Nothing is installed, started, or downloaded until you confirm');
    expect(html).not.toContain('Starting Local Setup');
  });

  it('points to the Ollama download when Ollama is missing', () => {
    const missing = renderToStaticMarkup(
      <InferenceSourceChooser onChoose={vi.fn()} ollama={ollama(false, false)} />,
    );
    const installed = renderToStaticMarkup(
      <InferenceSourceChooser onChoose={vi.fn()} ollama={ollama(true, false)} />,
    );

    expect(missing).toContain('Ollama isn’t installed yet. It’s a free download.');
    expect(missing).toContain('href="https://ollama.com/download"');
    expect(missing).toContain('Download Ollama');
    expect(installed).toContain('Ollama is installed on this computer.');
    expect(installed).not.toContain('https://ollama.com/download');
  });

  it('discloses the model download and offers a no-op back path', () => {
    const html = renderToStaticMarkup(
      <OllamaConsent onBack={vi.fn()} onConfirm={vi.fn()} />,
    );

    expect(html).toContain('may download one model');
    expect(html).toContain('several gigabytes');
    expect(html).toContain('Going back leaves Ollama stopped');
    expect(html).toContain('Use Ollama and Continue');
    expect(html).toContain('Back');
  });

  // The back button's default label follows the interface language, not a raw English 'Back'.
  it('labels the back button in the interface language', async () => {
    vi.resetModules();
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => key === 'alp-settings' ? JSON.stringify({ language: 'tr' }) : null,
    });
    const [{ LanguageProvider }, { OllamaConsent: TurkishConsent }] = await Promise.all([
      import('@/lib/i18n'),
      import('./InferenceSourceSetup'),
    ]);
    const html = renderToStaticMarkup(
      <LanguageProvider><TurkishConsent onBack={vi.fn()} onConfirm={vi.fn()} /></LanguageProvider>,
    );

    expect(html).toMatch(/<button type="button"[^>]*><svg[^>]*>.*?<\/svg>Geri<\/button>/);
    expect(html).not.toContain('>Back<');
  });

  it('waits for the Ollama check before it offers to continue', () => {
    const html = renderToStaticMarkup(<OllamaConsent onBack={vi.fn()} onConfirm={vi.fn()} />);

    expect(html).toContain('Looking for Ollama on this computer…');
    expect(buttonAttributes(html, 'Use Ollama and Continue')).toMatch(/ disabled=""/);
  });

  it('explains how to get Ollama and blocks setup until it is installed', () => {
    const html = renderToStaticMarkup(
      <OllamaConsent onBack={vi.fn()} onConfirm={vi.fn()} onRecheck={vi.fn()} presence={ollama(false, false)} />,
    );

    expect(html).toContain('Ollama isn’t installed');
    expect(html).toContain('href="https://ollama.com/download"');
    expect(html).toContain('Check Again');
    expect(buttonAttributes(html, 'Use Ollama and Continue')).toMatch(/ disabled=""/);
  });

  it.each([
    ['installed', ollama(true, false)],
    ['running', ollama(false, true)],
    ['unknown', null],
  ] as const)('lets setup continue when Ollama is %s', (_, presence) => {
    const html = renderToStaticMarkup(
      <OllamaConsent onBack={vi.fn()} onConfirm={vi.fn()} presence={presence} />,
    );

    expect(buttonAttributes(html, 'Use Ollama and Continue')).not.toMatch(/ disabled=""/);
    expect(html).not.toContain('Ollama isn’t installed');
  });

  it('treats a shell that cannot look for Ollama as available', () => {
    expect(ollamaAvailable(null)).toBe(true);
    expect(ollamaAvailable(undefined)).toBe(false);
    expect(ollamaAvailable(ollama(false, false))).toBe(false);
    expect(ollamaAvailable(ollama(true, false))).toBe(true);
  });

  it('lets people pick the Ollama model, downloaded ones first after the recommendation', () => {
    const html = renderToStaticMarkup(
      <OllamaConsent
        onBack={vi.fn()}
        onConfirm={vi.fn()}
        presence={ollama(true, true, ['llama3.3:70b'])}
        model="llama3.3:70b"
        onModelChange={vi.fn()}
      />,
    );

    const picker = html.slice(html.indexOf('id="ollama-model"'), html.indexOf('</select>', html.indexOf('id="ollama-model"')));
    const options = [...picker.matchAll(/<option value="([^"]*)"/g)].map((match) => match[1]);
    expect(options.slice(0, 3)).toEqual(['qwen3.5:4b', 'llama3.3:70b', 'qwen3.5:0.8b']);
    expect(options).toContain('qwen4:35b-a3b');
    expect(options[options.length - 1]).toBe('\u0000other');
    expect(html).toContain('>qwen3.5:4b — recommended for this computer, ~3.4 GB download<');
    expect(html).toContain('<option value="llama3.3:70b" selected="">llama3.3:70b — already downloaded</option>');
    expect(html).toContain('llama3.3:70b is already downloaded, so nothing else downloads.');
    expect(buttonAttributes(html, 'Use Ollama and Continue')).not.toMatch(/ disabled=""/);
  });

  it('waits for a model name before it starts Ollama', () => {
    const html = renderToStaticMarkup(
      <OllamaConsent onBack={vi.fn()} onConfirm={vi.fn()} presence={ollama(true, false)} model="" onModelChange={vi.fn()} />,
    );

    expect(html).toContain('aria-label="Model ID"');
    expect(html).toContain('Choose a downloaded model or a recommended Qwen model, or type any model name from ollama.com.');
    expect(buttonAttributes(html, 'Use Ollama and Continue')).toMatch(/ disabled=""/);
  });

  it('shows no model picker until Ollama is found', () => {
    const missing = renderToStaticMarkup(
      <OllamaConsent onBack={vi.fn()} onConfirm={vi.fn()} presence={ollama(false, false)} model="qwen3.5:4b" onModelChange={vi.fn()} />,
    );
    const looking = renderToStaticMarkup(
      <OllamaConsent onBack={vi.fn()} onConfirm={vi.fn()} model="qwen3.5:4b" onModelChange={vi.fn()} />,
    );

    expect(missing).not.toContain('id="ollama-model"');
    expect(looking).not.toContain('id="ollama-model"');
  });

  it('describes each Ollama model by what choosing it downloads', () => {
    const qwen = { id: 'qwen3.5:9b', installed: false, recommended: false, sizeGb: 6.6 };
    const typed = { id: 'mistral-small3.2', installed: false, recommended: false };

    expect(ollamaChoiceLabel(en, 'en', { ...qwen, recommended: true, installed: true }))
      .toBe('qwen3.5:9b — recommended, already downloaded');
    expect(ollamaChoiceLabel(en, 'en', { ...qwen, recommended: true })).toBe('qwen3.5:9b — recommended for this computer, ~6.6 GB download');
    expect(ollamaChoiceLabel(en, 'en', { id: 'qwen5:9b', installed: false, recommended: true })).toBe('qwen5:9b — recommended for this computer');
    expect(ollamaChoiceLabel(en, 'en', qwen)).toBe('qwen3.5:9b — ~6.6 GB download');
    expect(ollamaChoiceLabel(en, 'en', typed)).toBe('mistral-small3.2');

    expect(ollamaDownloadNote(en, 'en', ' qwen3.5:9b ', [qwen])).toBe('ALP will download qwen3.5:9b (~6.6 GB) after it starts Ollama.');
    expect(ollamaDownloadNote(en, 'en', 'mistral-small3.2', [qwen])).toBe('ALP will download mistral-small3.2 after it starts Ollama.');
  });

  it('requires endpoint coordinates and keeps an explicit cancel control', () => {
    const html = renderToStaticMarkup(
      <CustomEndpointSetup onCancel={vi.fn()} onConfirm={vi.fn()} />,
    );

    expect(html).toContain('Server URL');
    expect(html).toContain('Model ID');
    expect(html).toMatch(/aria-label="Server URL"[^>]*required/);
    expect(html).not.toMatch(/aria-label="Model ID"[^>]*required/);
    expect(html).toContain('placeholder="Leave blank to list the server’s models"');
    expect(html).toContain('ALP checks that the server answers before it saves anything. Ollama stays off and downloads nothing.');
    expect(html).toContain('Cancel');
    // With no model named yet, the button asks the server for its list.
    expect(html).toContain('Find Models');
    expect(html).not.toContain('Check and Connect');
  });

  it('describes the chosen server type and links to where to get it', () => {
    const html = renderToStaticMarkup(
      <CustomEndpointSetup onCancel={vi.fn()} onConfirm={vi.fn()} />,
    );

    expect(html.match(/name="custom-server-type"/g)).toHaveLength(5);
    expect(html).toMatch(/<input type="radio"[^>]*checked=""[^>]*value="lmstudio"/);
    expect(html).toContain('open the Developer tab and start the server');
    expect(html).toContain('href="https://lmstudio.ai/download"');
    expect(html).toContain('Get LM Studio');
    expect(html).toContain('value="http://localhost:1234/v1"');
  });

  it('puts cloud providers in their own form with a key link per provider', () => {
    const html = renderToStaticMarkup(<CloudProviderSetup onCancel={vi.fn()} onConfirm={vi.fn()} />);

    expect(html).toContain('Connect a Cloud Provider');
    expect(html.match(/name="cloud-provider"/g)).toHaveLength(7);
    expect(html).toMatch(/<input type="radio"[^>]*checked=""[^>]*value="anthropic"/);
    for (const name of ['Anthropic', 'OpenAI', 'Google Gemini', 'OpenRouter', 'DeepSeek', 'MiniMax', 'Atlas Cloud']) {
      expect(html).toContain(`>${name}<`);
    }
    // The model list waits for the key check, which loads the provider's own list.
    expect(html).not.toContain('id="cloud-model"');
    expect(html).toContain('After ALP checks the key, choose from Anthropic’s current models.');
    expect(html).toMatch(/Anthropic API key<input type="password"[^>]*required=""/);
    expect(html).toContain('href="https://platform.claude.com/settings/keys"');
    expect(html).toContain('Get an API Key');
    expect(html).toContain('Verify Key');
    expect(html).not.toContain('OpenAI-compatible');
  });

  it('keeps a saved cloud key without asking for it again', () => {
    const html = renderToStaticMarkup(
      <CloudProviderSetup onCancel={vi.fn()} onConfirm={vi.fn()} savedKeys={{ ANTHROPIC_API_KEY: true }} />,
    );

    expect(html).toContain('A key is already saved. Leave this blank to keep using it.');
    expect(html).toContain('placeholder="Saved in your keychain"');
    expect(html).not.toMatch(/Anthropic API key<input type="password"[^>]*required=""/);
  });

  it('renders a source-change recovery action with a guarded busy state', () => {
    const ready = renderToStaticMarkup(
      <InferenceRecoveryButton recovering={false} onChange={vi.fn()} />,
    );
    const stopping = renderToStaticMarkup(
      <InferenceRecoveryButton recovering onChange={vi.fn()} />,
    );

    expect(ready).toContain('Change Inference Source');
    expect(ready).not.toMatch(/ disabled(?:=""|>)/);
    expect(stopping).toContain('Stopping Setup…');
    expect(stopping).toMatch(/ disabled(?:=""|>)/);
  });
});

describe('first-run connection checks', () => {
  const endpointChecks: EndpointCheck[] = [
    { status: 'unreachable' },
    { status: 'unauthorized' },
    { status: 'incompatible', http_status: 404 },
    { status: 'model_missing', models: ['other-model'] },
  ];
  const keyChecks: CloudKeyCheck[] = [
    { status: 'invalid' },
    { status: 'unreachable' },
    { status: 'unverified', http_status: 500 },
  ];

  it('saves a server only after it answers with the model', async () => {
    const confirm = vi.fn();
    const ready: EndpointCheck = { status: 'ready', models: ['local-model'] };

    await expect(verifyThenConfirm(async () => ready, endpointCheckPasses, confirm)).resolves.toBe(ready);
    expect(confirm).toHaveBeenCalledOnce();
  });

  it.each(endpointChecks)('saves nothing when the server check reports $status', async (check) => {
    const confirm = vi.fn();

    await expect(verifyThenConfirm(async () => check, endpointCheckPasses, confirm)).resolves.toBe(check);
    expect(confirm).not.toHaveBeenCalled();
  });

  it.each(keyChecks)('checks the key again rather than saving when it reports $status', (check) => {
    expect(cloudSubmitAction(check, 'gpt-6-luna')).toBe('check');
  });

  it('saves a cloud choice only after a valid key and a chosen model', () => {
    const valid: CloudKeyCheck = { status: 'valid', models: ['gpt-6-luna'] };

    expect(cloudSubmitAction(null, 'gpt-6-luna')).toBe('check');
    expect(cloudSubmitAction(valid, '  ')).toBe('choose');
    expect(cloudSubmitAction(valid, 'gpt-6-luna')).toBe('confirm');
  });

  it('keeps the chosen cloud model when the provider still lists it', () => {
    expect(modelAfterListing('gpt-6-luna', ['gpt-6.2-sol', 'gpt-6-luna'])).toBe('gpt-6-luna');
    expect(modelAfterListing('gpt-retired', ['gpt-6.2-sol', 'gpt-6-luna'])).toBe('gpt-6.2-sol');
    expect(modelAfterListing('gpt-6-luna', [])).toBe('gpt-6-luna');
  });

  it('saves nothing when the check itself fails', async () => {
    const confirm = vi.fn();

    await expect(
      verifyThenConfirm(async () => { throw new Error('shell unavailable'); }, endpointCheckPasses, confirm),
    ).rejects.toThrow('shell unavailable');
    expect(confirm).not.toHaveBeenCalled();
  });

  it('explains each server check result', () => {
    const server = { url: 'http://localhost:1234/v1', name: 'LM Studio', model: 'qwen' };

    expect(endpointCheckMessage(en, { status: 'ready', models: [] }, server)).toBeNull();
    // Asked only for the list, a server without models needs one loaded first.
    expect(endpointCheckMessage(en, { status: 'ready', models: ['qwen'] }, { ...server, model: '' })).toBeNull();
    expect(endpointCheckMessage(en, { status: 'ready', models: [] }, { ...server, model: '' })).toEqual({
      tone: 'caution',
      text: 'The server is running, but it lists no models. Load a model in LM Studio, then try again.',
    });
    expect(endpointCheckMessage(en, { status: 'unreachable' }, server)).toEqual({
      tone: 'error',
      text: 'Couldn’t reach http://localhost:1234/v1. Make sure LM Studio is running and the URL is right.',
    });
    expect(endpointCheckMessage(en, { status: 'incompatible', http_status: 404 }, server)?.text).toContain('(HTTP 404)');
    expect(endpointCheckMessage(en, { status: 'model_missing', models: ['a'] }, server)).toEqual({
      tone: 'caution',
      text: 'The server is running, but it doesn’t list qwen. Choose one of its models:',
    });
    expect(endpointCheckMessage(en, { status: 'model_missing', models: [] }, server)?.text)
      .toBe('The server is running, but it lists no models. Load a model in LM Studio, then try again.');
  });

  it('explains each key check result', () => {
    expect(cloudKeyCheckMessage(en, { status: 'valid', models: [] }, 'OpenAI')).toBeNull();
    expect(cloudKeyCheckMessage(en, { status: 'invalid' }, 'OpenAI')?.tone).toBe('error');
    expect(cloudKeyCheckMessage(en, { status: 'unverified', http_status: 429 }, 'Atlas Cloud')).toEqual({
      tone: 'caution',
      text: 'Atlas Cloud answered with HTTP 429, so ALP couldn’t confirm the key. You can continue, and ALP will use the key when you chat.',
    });
  });

  it('explains why a server URL cannot work', () => {
    expect(serverUrlMessage(en, 'alp_port', localServer('vllm')))
      .toBe('Port 8000 is ALP’s own server. Start vLLM on another port, such as 8001.');
    expect(serverUrlMessage(en, 'invalid', localServer('sglang'))).toContain('such as http://localhost:30000/v1.');
  });
});

describe('first-run inference source persistence', () => {
  it('persists the exact choice before requesting backend startup', async () => {
    const calls: string[] = [];
    const persist = vi.fn(async (source: InferenceSourceSubmission) => {
      calls.push(`persist:${source.kind}`);
    });
    const start = vi.fn(async () => {
      calls.push('start');
    });

    await persistAndStartInferenceSource(
      { kind: 'custom', host: 'http://localhost:1234', model: 'local-model', engine: 'lmstudio' },
      persist,
      start,
    );

    expect(calls).toEqual(['persist:custom', 'start']);
    expect(persist).toHaveBeenCalledWith({
      kind: 'custom',
      host: 'http://localhost:1234',
      model: 'local-model',
      engine: 'lmstudio',
    });
  });

  it('stages a cloud choice with its provider and key', async () => {
    const persist = vi.fn(async () => {});
    const start = vi.fn(async () => {});
    const source: InferenceSourceSubmission = {
      kind: 'cloud',
      provider: 'anthropic',
      model: 'claude-sonnet-5-5',
      apiKey: 'sk-ant-test',
    };

    await persistAndStartInferenceSource(source, persist, start);

    expect(persist).toHaveBeenCalledWith(source);
    expect(start).toHaveBeenCalledOnce();
  });

  it('does not start anything when persistence fails', async () => {
    const persist = vi.fn(async () => {
      throw new Error('secure storage unavailable');
    });
    const start = vi.fn(async () => {});

    await expect(
      persistAndStartInferenceSource({ kind: 'ollama' }, persist, start),
    ).rejects.toThrow('secure storage unavailable');
    expect(start).not.toHaveBeenCalled();
  });

  it('rolls a staged choice back when startup rejects', async () => {
    const calls: string[] = [];
    const persist = vi.fn(async () => {
      calls.push('persist');
    });
    const start = vi.fn(async () => {
      calls.push('start');
      throw new Error('endpoint unavailable');
    });
    const rollback = vi.fn(async () => {
      calls.push('rollback');
    });

    await expect(
      persistAndStartInferenceSource(
        { kind: 'custom', host: 'http://localhost:1234', model: 'missing' },
        persist,
        start,
        rollback,
      ),
    ).rejects.toThrow('endpoint unavailable');
    expect(calls).toEqual(['persist', 'start', 'rollback']);
  });
});
