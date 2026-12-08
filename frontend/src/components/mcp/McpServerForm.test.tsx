import type { ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { ApiError, type McpPolicy, type McpServer } from '@/lib/api';
import { LanguageProvider } from '@/lib/i18n';
import { translator, type Locale } from '@/lib/locale';
import { McpServerFields, SharedServerNotice } from './McpServerForm';
import { draftFromServer, emptyDraft, errorsFromApi, newRowKey, validateDraft, type FieldErrors, type McpDraft } from './mcp-ui';
import { httpServer, mcpPolicy, stdioServer } from './test-fixtures';

const en = translator('en');
const noop = () => {};

afterEach(() => {
  store.state.settings.language = 'en';
});

function render(node: ReactNode, locale: Locale = 'en'): string {
  store.state.settings.language = locale;
  return renderToStaticMarkup(<LanguageProvider>{node}</LanguageProvider>);
}

function fields(
  draft: McpDraft,
  { errors = {}, policy = mcpPolicy(), original = null }: { errors?: FieldErrors; policy?: McpPolicy; original?: McpServer | null } = {},
): string {
  return render(
    <McpServerFields idPrefix="f" draft={draft} onChange={noop} errors={errors} policy={policy} original={original} />,
  );
}

/** The opening tag of the element with this id. */
function tagWithId(html: string, id: string): string {
  return html.match(new RegExp(`<[a-z]+[^>]*\\sid="${id}"[^>]*>`))?.[0] ?? '';
}

describe('MCP server form', () => {
  it('labels every input', () => {
    const html = fields({ ...emptyDraft(mcpPolicy()), args: [{ key: newRowKey(), value: '-y' }], env: [{ key: newRowKey(), name: 'A', value: '', savedName: null }] });

    expect(html).toContain('<label for="f-name"');
    expect(html).toContain('<label for="f-command"');
    expect(html).toContain('<label for="f-cwd"');
    expect(tagWithId(html, 'f-args-0')).toContain('aria-label="Argument 1"');
    expect(tagWithId(html, 'f-env-0-name')).toContain('aria-label="Variable 1 name"');
    expect(tagWithId(html, 'f-env-0-value')).toContain('aria-label="Variable 1 value"');
    expect(html).toContain('aria-label="Move argument 1 up"');
    expect(html).toContain('aria-label="Remove argument 1"');
    expect(html).toContain('<label for="f-include-tools"');
    expect(html).toContain('<label for="f-exclude-tools"');
  });

  it('marks fields the add form rejects and points them at their message', () => {
    const draft = { ...emptyDraft(mcpPolicy()), args: [{ key: newRowKey(), value: '' }] };
    const errors = validateDraft(draft, { policy: mcpPolicy(), original: null }, en);
    const html = fields(draft, { errors });

    for (const id of ['f-name', 'f-command', 'f-args-0']) {
      const tag = tagWithId(html, id);
      expect(tag, id).toContain('aria-invalid="true"');
      expect(tag, id).toMatch(new RegExp(`aria-describedby="[^"]*${id}-error`));
    }
    expect(html).toContain('<p id="f-name-error" class="mt-1 text-xs font-medium text-danger">Enter a name.</p>');
    expect(html).toContain('id="f-args-0-error"');
    expect(tagWithId(html, 'f-cwd')).not.toContain('aria-invalid="');
  });

  it('shows a server-side field error on its input', () => {
    const draft = { ...emptyDraft(mcpPolicy()), transport: 'streamable_http' as const, name: 'Web', url: 'ftp://x' };
    const { fields: errors } = errorsFromApi(
      new ApiError('must start with http:// or https://', { status: 422, code: 'invalid', field: 'url', fields: { url: 'must start with http:// or https://' } }),
      draft,
      en,
    );
    const html = fields(draft, { errors });

    expect(tagWithId(html, 'f-url')).toContain('aria-invalid="true"');
    expect(html).toContain('id="f-url-error" class="mt-1 text-xs font-medium text-danger">Must start with http:// or https://.</p>');
  });

  it('offers no command where this ALP server can’t start one', () => {
    const policy = mcpPolicy({ mode: 'restricted', stdio_allowed: false });
    const html = fields(emptyDraft(policy), { policy });

    const radio = (value: string) => html.match(new RegExp(`<input type="radio"[^>]*value="${value}"[^>]*>`))?.[0] ?? '';
    expect(radio('stdio')).toContain('disabled=""');
    expect(radio('streamable_http')).toContain('checked=""');
    expect(radio('streamable_http')).not.toContain('disabled');
    expect(html).toContain('This ALP server is reachable from the network, so it can’t start commands.');
    expect(html).not.toContain('f-command');
  });

  it('keeps a saved token unless the person replaces it', () => {
    const server = httpServer({ auth: 'bearer', has_token: true });
    const kept = fields(draftFromServer(server), { original: server });
    expect(kept).toContain('A token is saved.');
    expect(kept).toContain('Keep the saved token');
    expect(kept).not.toContain('id="f-token"');

    const replacing = fields({ ...draftFromServer(server), replaceToken: true }, { original: server });
    expect(tagWithId(replacing, 'f-token')).toContain('type="password"');
    expect(replacing).toContain('New token');

    const cleared = fields({ ...draftFromServer(server), auth: 'none' }, { original: server });
    expect(cleared).toContain('Saving removes the saved token.');
  });

  it('shows saved environment values as saved, never their value', () => {
    const server = stdioServer({ env: [{ name: 'API_KEY', has_value: true }] });
    const html = fields(draftFromServer(server), { original: server });

    expect(tagWithId(html, 'f-env-0-value')).toContain('type="password"');
    expect(tagWithId(html, 'f-env-0-value')).toContain('placeholder="Saved. Type to replace."');
    expect(html).toContain('<p id="f-env-0-value-saved" class="mt-0.5 text-xs text-fg-2">Value saved</p>');
  });

  it('says which tool filter wins', () => {
    expect(fields(emptyDraft(mcpPolicy()))).toContain('If a tool is in both lists, it’s excluded.');
  });

  it('warns which other agents share the server', () => {
    const agents = [{ id: 'a2', name: 'Scout', active: true, implicit: true }, { id: 'a3', name: 'Writer', active: false, implicit: true }];
    const html = render(<SharedServerNotice agents={agents} scope="others" />);
    expect(html.replace(/<[^>]+>/g, '')).toContain('Changes also affect 2 other agents: Scout and Writer.');
    expect(render(<SharedServerNotice agents={[]} scope="others" />)).toContain('No other agent uses this server.');
  });

  it('is translated', () => {
    const html = render(
      <McpServerFields idPrefix="f" draft={emptyDraft(mcpPolicy())} onChange={noop} errors={{}} policy={mcpPolicy()} original={null} />,
      'de',
    );
    expect(html).toContain('Arbeitsverzeichnis (optional)');
    expect(html).toContain('Umgebungsvariablen');
    expect(html).not.toContain('Environment variables');
  });
});
