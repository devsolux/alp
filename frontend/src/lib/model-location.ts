import type { ModelInfo, ModelLocation } from '../types';

export interface ModelHost {
  location: ModelLocation;
  /** What the UI shows next to the model. Never claims more than the server reports. */
  label: string;
}

/**
 * Where a model runs, from the `location` the server reports in /v1/models.
 *
 * The server decides from the engine that serves the model: ALP's local
 * engines are local, LiteLLM is cloud, and NVIDIA NIM is local only when its
 * base URL is a loopback or private-network address (NVIDIA's hosted API, the
 * default, is cloud). The UI doesn't guess: a model is Local only when the
 * server says `local`, and anything else is shown as Cloud.
 */
export function describeModelHost(location: ModelLocation | undefined): ModelHost {
  return location === 'local'
    ? { location: 'local', label: 'Local' }
    : { location: 'cloud', label: 'Cloud' };
}

export function hostOfModel(models: ModelInfo[], id: string): ModelHost | null {
  const model = models.find((m) => m.id === id);
  return model ? describeModelHost(model.location) : null;
}
