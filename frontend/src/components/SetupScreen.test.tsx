import { describe, expect, it } from 'vitest';
import { translator } from '@/lib/locale';
import { setupDetailMessage, setupFailure, setupSteps } from './SetupScreen';

const en = translator('en');
const de = translator('de');

describe('setup progress steps', () => {
  it('names the steps for each source', () => {
    expect(setupSteps('ollama').map((step) => step.label)).toEqual(['Inference Engine', 'AI Model', 'API Server']);
    expect(setupSteps('unconfigured').map((step) => step.label)).toEqual(['Inference Engine', 'AI Model', 'API Server']);
    expect(setupSteps('custom').map((step) => step.label)).toEqual(['Inference Engine', 'Endpoint', 'API Server']);
    expect(setupSteps('cloud').map((step) => step.label)).toEqual(['Cloud Provider', 'AI Model', 'API Server']);
  });

  it('has a translation for every step label and default detail', () => {
    for (const source of ['ollama', 'custom', 'cloud'] as const) {
      for (const step of setupSteps(source)) {
        expect(de(step.label), step.label).not.toBe(step.label);
        expect(de(step.detail), step.detail).not.toBe(step.detail);
      }
    }
  });
});

describe('setup progress messages', () => {
  it.each([
    ['starting_ollama', null, 'Starting Ollama…'],
    ['checking_model', 'qwen3.5:4b', 'Checking for qwen3.5:4b…'],
    ['downloading_model', 'qwen3.5:4b', 'Downloading qwen3.5:4b. This can take a few minutes.'],
    ['connecting_endpoint', 'http://localhost:1234/v1', 'Connecting to http://localhost:1234/v1…'],
    ['connecting_cloud', 'anthropic', 'Connecting to Anthropic…'],
    ['cloud_ready', 'google', 'Using Google Gemini.'],
    ['installing_dependencies', null, 'Installing dependencies. The first start can take a few minutes.'],
  ])('describes %s', (code, value, expected) => {
    expect(setupDetailMessage(en, { detail_code: code, detail_value: value })).toBe(expected);
  });

  // The shell's progress text is shown in the interface language, not in English.
  it('translates the shell’s progress', () => {
    expect(setupDetailMessage(de, { detail_code: 'starting_ollama', detail_value: null })).toBe('Ollama wird gestartet …');
    expect(setupDetailMessage(de, { detail_code: 'downloading_model', detail_value: 'qwen3.5:4b' }))
      .toBe('qwen3.5:4b wird heruntergeladen. Das kann einige Minuten dauern.');
  });

  it('leaves codes it does not know to the step’s own text', () => {
    expect(setupDetailMessage(en, { detail_code: 'something_new', detail_value: null })).toBeNull();
  });
});

describe('setup failures', () => {
  it('reports nothing while setup runs', () => {
    expect(setupFailure(en, { error: null, error_code: null, error_value: null })).toBeNull();
  });

  // A missing Ollama ends the step with a translated error, a download link and a retry.
  it('offers the Ollama download and a retry when Ollama is missing', () => {
    const failure = setupFailure(de, {
      error: 'Could not start Ollama. Install it from https://ollama.com/download',
      error_code: 'ollama_unavailable',
      error_value: null,
    });
    expect(failure).toEqual({
      message: 'ALP konnte Ollama nicht starten. Installiere Ollama oder öffne es, falls es schon installiert ist, und versuche es dann erneut.',
      downloadOllama: true,
      retry: true,
    });
  });

  it('offers a retry for a server that did not answer', () => {
    expect(setupFailure(en, { error: 'unreachable', error_code: 'endpoint_unreachable', error_value: 'http://localhost:1234/v1' }))
      .toEqual({
        message: 'Couldn’t reach your server at http://localhost:1234/v1. Make sure it’s running, then try again.',
        downloadOllama: false,
        retry: true,
      });
  });

  it('sends a missing cloud key back to the source chooser instead of retrying', () => {
    const failure = setupFailure(en, { error: 'no key', error_code: 'cloud_key_missing', error_value: 'openai' });
    expect(failure?.message).toBe('No API key is saved for OpenAI. Choose Change Inference Source to enter one.');
    expect(failure?.retry).toBe(false);
  });

  it('lets people stop a server ALP can’t verify, and try again', () => {
    const failure = setupFailure(de, { error: 'unverified', error_code: 'server_unverified', error_value: '8000' });
    expect(failure?.message).toContain('verwendet Port 8000');
    expect(failure).toMatchObject({ downloadOllama: false, retry: true });
  });

  it('offers to start a server again that stopped by itself', () => {
    expect(setupFailure(en, { error: 'exit status: 1', error_code: 'server_stopped', error_value: null })).toEqual({
      message: 'The ALP server stopped unexpectedly. Try again to start it.',
      downloadOllama: false,
      retry: true,
    });
  });

  it('shows an uncoded error as the shell wrote it', () => {
    expect(setupFailure(en, { error: 'Port 8000 is busy.', error_code: null, error_value: null }))
      .toEqual({ message: 'Port 8000 is busy.', downloadOllama: false, retry: false });
  });
});
