import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { APP_ICON_SRC, AppIcon } from '@/components/AppIcon';

describe('AppIcon', () => {
  it('points at the PWA icon under the base URL', () => {
    expect(APP_ICON_SRC).toBe(`${import.meta.env.BASE_URL}pwa-192x192.png`);
  });

  it('renders a decorative image at the requested size', () => {
    const html = renderToStaticMarkup(<AppIcon size={64} className="mx-auto" />);
    expect(html).toContain(`src="${APP_ICON_SRC}"`);
    expect(html).toContain('alt=""');
    expect(html).toContain('width="64"');
    expect(html).toContain('height="64"');
    expect(html).toContain('draggable="false"');
    expect(html).toMatch(/class="[^"]*rounded-\[22%\][^"]*mx-auto/);
  });
});
