import { describe, expect, it } from 'vitest';
import { describeModelHost, hostOfModel } from './model-location';
import type { ModelInfo, ModelLocation } from '../types';

const model = (id: string, owned_by: string, location: ModelLocation): ModelInfo => ({
  id,
  object: 'model',
  created: 0,
  owned_by,
  location,
});

describe('describeModelHost', () => {
  it('labels a model the server reports as local', () => {
    expect(describeModelHost('local')).toEqual({ location: 'local', label: 'Local' });
  });

  it('labels a model the server reports as cloud', () => {
    expect(describeModelHost('cloud')).toEqual({ location: 'cloud', label: 'Cloud' });
  });

  it('never claims Local without the server saying so', () => {
    expect(describeModelHost(undefined)).toEqual({ location: 'cloud', label: 'Cloud' });
  });
});

describe('hostOfModel', () => {
  it('looks a model up by id', () => {
    const models = [model('qwen3.5:4b', 'alp', 'local'), model('gpt-6.2-sol', 'litellm', 'cloud')];
    expect(hostOfModel(models, 'qwen3.5:4b')?.location).toBe('local');
    expect(hostOfModel(models, 'gpt-6.2-sol')?.location).toBe('cloud');
    expect(hostOfModel(models, 'missing')).toBeNull();
  });

  it('follows the server for NVIDIA NIM, whatever the owner', () => {
    // NIM defaults to NVIDIA's hosted API but can be self-hosted; only the
    // server knows which, from the configured base URL.
    const models = [
      model('meta/llama-3.1-70b-instruct', 'nim', 'cloud'),
      model('nvidia/nemotron-mini', 'nim', 'local'),
    ];
    expect(hostOfModel(models, 'meta/llama-3.1-70b-instruct')).toEqual({ location: 'cloud', label: 'Cloud' });
    expect(hostOfModel(models, 'nvidia/nemotron-mini')).toEqual({ location: 'local', label: 'Local' });
  });

  it('does not infer the location from the owner', () => {
    // An "alp" engine can still be a hosted one; the location field decides.
    const models = [model('hosted-model', 'alp', 'cloud')];
    expect(hostOfModel(models, 'hosted-model')?.label).toBe('Cloud');
  });
});
