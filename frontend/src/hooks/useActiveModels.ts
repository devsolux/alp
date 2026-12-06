import { useMemo } from 'react';
import { loadAvailableModels } from '@/lib/api';
import { activeModelList } from '@/lib/active-models';
import { useAppStore } from '@/lib/store';
import type { ModelInfo } from '@/types';

/** The chat models turned on in Settings → Models, in the server's order. */
export function useActiveModels(): ModelInfo[] {
  const models = useAppStore((s) => s.models);
  const activeModels = useAppStore((s) => s.settings.activeModels);
  return useMemo(() => activeModelList(models, activeModels), [models, activeModels]);
}

/**
 * Asks the server again which models it can run, for example after a cloud
 * key was saved or a model downloaded, and updates every model list.
 */
export async function refreshAvailableModels(refresh = false): Promise<ModelInfo[]> {
  const models = await loadAvailableModels(refresh);
  useAppStore.getState().setModels(models);
  return models;
}
