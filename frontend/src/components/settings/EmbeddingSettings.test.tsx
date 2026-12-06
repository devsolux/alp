import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { EmbeddingStatus } from '@/lib/api';

vi.mock('@/lib/store', () => ({ useAppStore: vi.fn() }));

import { EmbeddingRows, type EmbeddingLoad } from './EmbeddingSettings';

const status = (extra: Partial<EmbeddingStatus> = {}): EmbeddingStatus => ({
  model: 'nomic-embed-text',
  model_version: 'ollama:nomic-embed-text',
  host: 'http://localhost:11434',
  ollama_running: true,
  installed: true,
  models: [
    { name: 'nomic-embed-text', installed: true, recommended: true, dimensions: 768, multilingual: false, size: 274_000_000 },
    { name: 'bge-m3', installed: false, recommended: true, dimensions: 1024, multilingual: true, size: null },
  ],
  coverage: { total: 10, current: 6, stale: 3, missing: 1 },
  reindex: { state: 'idle', model_version: '', done: 0, total: 0, error: '', started_at: null, finished_at: null },
  ...extra,
});

function render(load: EmbeddingLoad, options: { busy?: 'saving' | 'downloading' | null; actionError?: string } = {}) {
  return renderToStaticMarkup(
    <EmbeddingRows
      load={load}
      busy={options.busy ?? null}
      actionError={options.actionError ?? ''}
      onSelect={vi.fn()}
      onDownload={vi.fn()}
      onReindex={vi.fn()}
      onCancel={vi.fn()}
      onRetry={vi.fn()}
    />,
  );
}

describe('Settings embedding model', () => {
  it('lists the models, marking the ones Ollama hasn’t downloaded', () => {
    const html = render({ kind: 'ready', status: status() });

    expect(html).toContain('<option value="nomic-embed-text" selected="">nomic-embed-text</option>');
    expect(html).toContain('<option value="bge-m3">bge-m3 (not downloaded)</option>');
    expect(html).toContain('768 dimensions. Best with English text.');
    expect(html).toContain('>Ready<');
  });

  it('offers to re-embed the passages another model embedded', () => {
    const html = render({ kind: 'ready', status: status() });

    expect(html).toContain('6 of 10 passages use this model.');
    expect(html).toMatch(/<button[^>]*>(?:(?!<\/button>).)*Re-embed<\/button>/);
    expect(html).not.toMatch(/<button[^>]*disabled=""[^>]*>(?:(?!<\/button>).)*Re-embed/);
  });

  it('has nothing to re-embed once every passage uses the model', () => {
    const html = render({ kind: 'ready', status: status({ coverage: { total: 4, current: 4, stale: 0, missing: 0 } }) });

    expect(html).toContain('All 4 passages use this model.');
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>(?:(?!<\/button>).)*Re-embed/);
  });

  it('offers a download for a model Ollama doesn’t have', () => {
    const html = render({ kind: 'ready', status: status({ installed: false }) });

    expect(html).toContain('>Not downloaded<');
    expect(html).toContain('Download');
    expect(html).toContain('Until then ALP finds knowledge by keyword.');
  });

  it('says when Ollama isn’t running and offers no download', () => {
    const html = render({ kind: 'ready', status: status({ ollama_running: false, installed: false }) });

    expect(html).toContain('Ollama isn’t running');
    expect(html).toContain('Start Ollama at http://localhost:11434');
    expect(html).not.toContain('>Download<');
    expect(html).not.toContain('(not downloaded)');
  });

  it('shows progress and a Stop button while re-embedding', () => {
    const html = render({
      kind: 'ready',
      status: status({ reindex: { state: 'running', model_version: 'ollama:nomic-embed-text', done: 3, total: 4, error: '', started_at: 1, finished_at: null } }),
    });

    expect(html).toMatch(/<progress[^>]*value="3"[^>]*max="4"/);
    expect(html).toContain('3 of 4');
    expect(html).toContain('>Stop</button>');
    expect(html).toMatch(/<select[^>]*disabled=""/);
  });

  it('announces a failed run and action errors', () => {
    const failed = render({
      kind: 'ready',
      status: status({ reindex: { state: 'failed', model_version: '', done: 1, total: 4, error: 'Ollama stopped', started_at: 1, finished_at: 2 } }),
    });
    const action = render({ kind: 'ready', status: status() }, { actionError: 'Couldn’t download bge-m3.' });

    expect(failed).toMatch(/role="alert"[^>]*>Re-embedding stopped: Ollama stopped</);
    expect(action).toMatch(/role="alert"[^>]*>Couldn’t download bge-m3\.</);
  });

  it('shows the failure with Retry, and a checking note while it loads', () => {
    expect(render({ kind: 'error', message: 'Embedding status request failed (HTTP 500)' })).toMatch(/HTTP 500.*Retry/);
    expect(render({ kind: 'loading' })).toContain('Checking the embedding model…');
  });
});
