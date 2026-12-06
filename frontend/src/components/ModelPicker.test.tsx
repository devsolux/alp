import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { ModelPicker } from './ModelPicker';

const OPTIONS = [
  { id: 'qwen3.5:9b', label: 'qwen3.5:9b — recommended' },
  { id: 'llama3.3:70b', label: 'llama3.3:70b' },
];

function render(value: string, options = OPTIONS) {
  return renderToStaticMarkup(
    <ModelPicker id="model" label="Model" options={options} value={value} onChange={vi.fn()} />,
  );
}

describe('ModelPicker', () => {
  it('is a plain field when the source lists no models', () => {
    const html = render('my-model', []);

    expect(html).not.toContain('<select');
    expect(html).toMatch(/<input id="model" aria-label="Model"[^>]*value="my-model"/);
  });

  it('selects a listed model and hides the field', () => {
    const html = render('llama3.3:70b');

    expect(html).toContain('<option value="llama3.3:70b" selected="">llama3.3:70b</option>');
    expect(html).toContain('>Other model…</option>');
    expect(html).not.toContain('<input');
  });

  it.each([
    ['an unlisted model', 'mistral-small3.2'],
    ['no model yet', ''],
  ])('shows the typed field for %s', (_, value) => {
    const html = render(value);

    expect(html).toMatch(/<option value="\u0000other" selected="">Other model…<\/option>/);
    expect(html).toMatch(new RegExp(`<input id="model-custom" aria-label="Model ID"[^>]*value="${value}"`));
  });
});
