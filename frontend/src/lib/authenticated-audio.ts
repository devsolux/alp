import { apiFetch } from './api';
import type { TranslationValues } from './locale';

/**
 * Load one audio source and return ownership-aware, idempotent cleanup.
 *
 * `onError` receives an English message for the caller to translate, with the values
 * for its placeholders. Errors from the API client are passed on as they are.
 */
export function loadAudioSource(
  src: string,
  onReady: (url: string) => void,
  onError: (message: string, values?: TranslationValues) => void,
): () => void {
  // These URLs belong to the caller. Do not fetch or revoke them here.
  if (src.startsWith('blob:') || src.startsWith('data:')) {
    onReady(src);
    return () => {};
  }
  const controller = new AbortController();
  let active = true;
  let ownedUrl: string | null = null;
  apiFetch(src, { signal: controller.signal })
    .then(async (response) => {
      if (!response.ok) {
        if (active) onError('Failed to load audio ({1})', { 1: String(response.status) });
        return;
      }
      const blob = await response.blob();
      if (!active) return;
      ownedUrl = URL.createObjectURL(blob);
      onReady(ownedUrl);
    })
    .catch((error) => {
      if (active && !controller.signal.aborted) {
        onError(error instanceof Error && error.message ? error.message : 'Failed to load audio');
      }
    });
  return () => {
    if (!active) return;
    active = false;
    controller.abort();
    if (ownedUrl) URL.revokeObjectURL(ownedUrl);
  };
}
