import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ModelInfo } from '@/types';

const models: ModelInfo[] = [
  { id: 'qwen3.5:9b', object: 'model', created: 0, owned_by: 'alp', location: 'local' },
];
const model = vi.hoisted(() => ({ selected: 'qwen3.5:9b', loading: false }));

vi.mock('@/lib/store', async (original) => {
  const actual = await original<typeof import('@/lib/store')>();
  // Static markup reads a zustand store's first state, so lay the test's state over it.
  const useAppStore = Object.assign(
    (selector: (state: unknown) => unknown) =>
      selector({ ...actual.useAppStore.getState(), models, selectedModel: model.selected, modelLoading: model.loading }),
    { getState: actual.useAppStore.getState },
  );
  return { ...actual, useAppStore };
});

import { translations } from '@/locales/translations';
import { ChatArea, STARTERS } from './ChatArea';
import { withStarter } from './InputArea';
import { ModelButton } from './ModelButton';

afterEach(() => {
  model.selected = 'qwen3.5:9b';
  model.loading = false;
});

describe('withStarter', () => {
  it('goes before what is already typed', () => {
    expect(withStarter('', 'Explain:\n\n', '')).toBe('Explain:\n\n');
    expect(withStarter('let x = 1', 'Explain:\n\n', '')).toBe('Explain:\n\nlet x = 1');
  });

  it('replaces only the starter chosen before it', () => {
    expect(withStarter('Explain:\n\nlet x = 1', 'Compare: ', 'Explain:\n\n')).toBe('Compare: let x = 1');
    expect(withStarter('Explain:\n\nlet x = 1', 'Explain:\n\n', 'Explain:\n\n')).toBe('Explain:\n\nlet x = 1');
  });

  it('keeps a starter the person has rewritten', () => {
    expect(withStarter('Please explain this', 'Compare: ', 'Explain:\n\n')).toBe('Compare: Please explain this');
  });
});

describe('an empty chat', () => {
  const html = () => renderToStaticMarkup(<MemoryRouter><ChatArea /></MemoryRouter>);

  it('offers every starter, below the composer', () => {
    const page = html();
    const list = page.match(/<ul aria-label="Suggestions".*?<\/ul>/)?.[0] ?? '';

    expect([...list.matchAll(/<\/svg>([^<]+)<\/button>/g)].map(([, label]) => label)).toEqual(STARTERS.map((s) => s.label));
    expect(page.indexOf('<textarea')).toBeLessThan(page.indexOf('aria-label="Suggestions"'));
  });

  it('has each starter in every language', () => {
    for (const { label, prompt } of STARTERS) {
      expect(translations, label).toHaveProperty([label]);
      expect(translations, prompt).toHaveProperty([prompt]);
    }
  });

  it('shows the model once, in the composer', () => {
    expect(html().match(/Choose a model\. Current:/g)).toHaveLength(1);
  });
});

describe('ModelButton', () => {
  it('names the model and where it runs', () => {
    const html = renderToStaticMarkup(<ModelButton />);

    expect(html).toContain('aria-label="Choose a model. Current: qwen3.5:9b, Local"');
    expect(html).toContain('<bdi>qwen3.5:9b</bdi>');
  });

  it('says when the model is loading', () => {
    model.loading = true;
    expect(renderToStaticMarkup(<ModelButton />)).toContain('Loading model…');
  });

  it('asks for a model when none is chosen', () => {
    model.selected = '';
    const html = renderToStaticMarkup(<ModelButton />);

    expect(html).toContain('>Choose a model</span>');
    expect(html).toContain('Current: none');
  });
});
