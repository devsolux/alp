import type { ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: Object.assign(
    (selector: (state: typeof store.state) => unknown) => selector(store.state),
    { getState: () => store.state },
  ),
}));

import { LanguageProvider } from '@/lib/i18n';
import type { SkillInfo, SkillInstallPreview } from '@/lib/api';
import { skillPackage, skillRequirements } from '@/components/agents/skill-fixtures';
import {
  EMPTY_SKILL_FORM,
  InstallPreviewBody,
  SkillDetailBody,
  SkillEditorFields,
  SkillInstructions,
  SkillValidationView,
  installResultNotes,
  skillFormDraft,
  skillFormFromInfo,
} from './SkillDialogs';

const noop = () => {};

afterEach(() => {
  store.state.settings.language = 'en';
});

const render = (element: ReactElement) => renderToStaticMarkup(<LanguageProvider>{element}</LanguageProvider>);
const textOf = (html: string) => html.replace(/<[^>]+>/g, '');
const nameInput = (html: string) => html.match(/<input(?=[^>]* id="[^"]+-name")[^>]*>/)?.[0] ?? '';

const preview = (extra: Partial<SkillInstallPreview> = {}): SkillInstallPreview => ({
  source: 'hermes',
  name: 'arxiv',
  package_id: 'imported:hermes/arxiv',
  category: 'research',
  description: 'Search papers',
  commit: 'abc',
  source_digest: 'sha256:0123456789abcdef',
  action: 'install',
  installed_digest: '',
  requirements: skillRequirements(),
  required_capabilities: ['network:fetch', 'code:execute'],
  dangerous_capabilities: ['code:execute'],
  has_scripts: true,
  files: [{ path: 'SKILL.md', size: 2048 }],
  total_bytes: 2048,
  problems: [],
  ...extra,
});

const info = (extra: Partial<SkillInfo> = {}): SkillInfo => ({
  package: skillPackage({ allowed_tools: ['read_file'], required_capabilities: ['file:read'] }),
  instructions: '# Notes\n\nWrite them down.',
  files: [{ path: 'SKILL.md', size: 10 }],
  agents: [{ id: 'a1', name: 'Scout' }],
  ...extra,
});

describe('SkillInstructions', () => {
  it('renders Markdown without raw HTML and without loading images', () => {
    const html = render(
      <SkillInstructions markdown={'# Title\n\n<script>alert(1)</script><b>bold</b>\n\n![tracking pixel](https://example.com/p.png)\n\n[docs](https://example.com)'} />,
    );
    expect(html).toContain('<h1>Title</h1>');
    expect(html).not.toContain('<script');
    expect(html).not.toContain('<b>');
    expect(html).not.toContain('<img');
    expect(textOf(html)).toContain('[tracking pixel]');
    expect(html).toMatch(/<a href="https:\/\/example.com" target="_blank" rel="noopener noreferrer">docs<\/a>/);
  });

  it('says when there are no instructions', () => {
    expect(textOf(render(<SkillInstructions markdown="  " />))).toBe('This skill has no instructions.');
  });
});

describe('SkillDetailBody', () => {
  it('shows the package, the agents that use it as named buttons, and its instructions', () => {
    const html = render(<SkillDetailBody info={info()} onOpenAgent={noop} />);
    expect(textOf(html)).toContain('Written here');
    expect(textOf(html)).toContain('local:notes');
    expect(html).toMatch(/<button type="button" aria-label="Open Scout’s skills"/);
    expect(textOf(html)).toContain('Read files');
    expect(html).toContain('<h1>Notes</h1>');
  });

  it('lists the problems that keep a package from running', () => {
    const html = render(<SkillDetailBody info={info({ package: skillPackage({ problems: ['Missing SKILL.md'], eligible: false }), agents: [] })} onOpenAgent={noop} />);
    expect(html).toContain('role="alert"');
    expect(textOf(html)).toContain('Missing SKILL.md');
    expect(textOf(html)).toContain('No agent uses this skill yet.');
  });
});

describe('InstallPreviewBody', () => {
  it('shows the checksum, files, scripts note and a labelled confirmation for dangerous capabilities', () => {
    const html = render(<InstallPreviewBody preview={preview()} confirmDangerous={false} onConfirmDangerousChange={noop} />);
    expect(textOf(html)).toContain('ALP installs arxiv as imported:hermes/arxiv.');
    expect(html).toContain('title="sha256:0123456789abcdef"');
    expect(textOf(html)).toContain('sha256:0123456789ab');
    expect(textOf(html)).toContain('1 file · 2 KB');
    expect(textOf(html)).toContain('ALP doesn’t install scripts from here');
    expect(html).toMatch(/<input id="([^"]+)" type="checkbox"[^>]*\/><label for="\1"[^>]*>I trust this skill with: Run code<\/label>/);
    expect(textOf(html)).toContain('Needs your confirmation');
  });

  it('asks for no confirmation when the skill is already installed', () => {
    const html = render(<InstallPreviewBody preview={preview({ action: 'unchanged' })} confirmDangerous={false} onConfirmDangerousChange={noop} />);
    expect(textOf(html)).toContain('This version of arxiv is already installed.');
    expect(html).not.toContain('type="checkbox"');
  });

  it('says an update replaces the installed version', () => {
    const html = render(<InstallPreviewBody preview={preview({ action: 'update', dangerous_capabilities: [] })} confirmDangerous={false} onConfirmDangerousChange={noop} />);
    expect(textOf(html)).toContain('A different version of arxiv is installed. Installing replaces it.');
  });
});

describe('editor', () => {
  it('labels every field and ties its hint to it', () => {
    const html = render(<SkillEditorFields form={EMPTY_SKILL_FORM} creating disabled={false} invalidField="name" onChange={noop} />);
    for (const label of ['Name', 'Description', 'Instructions', 'Allowed tools', 'Requirements (JSON)']) {
      const id = html.match(new RegExp(`<label for="([^"]+)"[^>]*>${label.replace(/[()]/g, '\\$&')}</label>`))?.[1];
      expect(id, label).toBeTruthy();
      const field = html.match(new RegExp(`<(?:input|textarea)[^>]*id="${id}"[^>]*>`))?.[0] ?? '';
      const hint = field.match(/aria-describedby="([^"]+)"/)?.[1];
      expect(html, label).toContain(`id="${hint}"`);
    }
    expect(nameInput(html)).toContain('aria-invalid="true"');
    expect(html).toContain('<legend');
    expect(textOf(html)).toContain('Run code');
  });

  it('keeps the name of an existing skill fixed', () => {
    const html = render(<SkillEditorFields form={skillFormFromInfo(info())} creating={false} disabled={false} invalidField={null} onChange={noop} />);
    expect(nameInput(html)).toContain('disabled=""');
    expect(textOf(html)).toContain('The name can’t change after the skill is created.');
  });

  it('builds the draft, or names the field to fix', () => {
    expect(skillFormDraft({ ...EMPTY_SKILL_FORM, name: 'Bad Name', description: 'x' }, true)).toMatchObject({ field: 'name' });
    expect(skillFormDraft({ ...EMPTY_SKILL_FORM, name: 'notes', description: ' ' }, true)).toMatchObject({ field: 'description' });
    expect(skillFormDraft({ ...EMPTY_SKILL_FORM, name: 'notes', description: 'x', requirements: '{' }, true)).toMatchObject({ field: 'requirements' });
    expect(skillFormDraft({
      ...EMPTY_SKILL_FORM,
      name: ' notes ',
      description: ' Keep notes ',
      body: '# Notes',
      allowedTools: 'read_file, read_file',
      capabilities: ['file:read'],
    }, true)).toEqual({
      draft: {
        name: 'notes',
        description: 'Keep notes',
        body: '# Notes',
        requirements: {},
        allowed_tools: ['read_file'],
        required_capabilities: ['file:read'],
      },
    });
  });

  it('reads an existing skill into the form', () => {
    expect(skillFormFromInfo(info())).toEqual({
      name: 'notes',
      description: 'Keep tidy notes',
      body: '# Notes\n\nWrite them down.',
      allowedTools: 'read_file',
      capabilities: ['file:read'],
      requirements: '',
    });
  });

  it('announces what the server’s check found', () => {
    const html = render(<SkillValidationView validation={{
      valid: false, package_id: 'local:notes', name: 'notes', problems: ['Body too long'], warnings: ['No tools'],
      requirements: skillRequirements(), dangerous_capabilities: [], digest: '',
    }} />);
    expect(html).toContain('role="status"');
    expect(textOf(html)).toContain('Fix these problems before you save:');
    expect(textOf(html)).toContain('Body too long');
  });
});

describe('installResultNotes', () => {
  it('lists warnings and the tools ALP couldn’t map', () => {
    expect(installResultNotes({
      action: 'installed', package_id: 'p', package: null, scripts_imported: false,
      translated_tools: ['Read'], untranslated_tools: ['Bash', 'Task'], warnings: ['Scripts left out'],
    })).toEqual(['Scripts left out', 'Bash, Task']);
  });
});
