import { describe, expect, it } from 'vitest';
import {
  agentPlanText,
  configPatch,
  effectiveGrant,
  effectiveSkillGrant,
  emptyGrantDraft,
  grantDraftRequest,
  grantDraftSize,
  isRevisionConflict,
  planValue,
  skillSlots,
  suggestedSlotServer,
  withGrantChange,
  withoutGrantChange,
} from './agent-plan';
import { ApiError, type AgentPlan } from './api';
import { translator } from './locale';

const en = translator('en');

const plan = (extra: Partial<AgentPlan> = {}): AgentPlan => ({
  action: 'update',
  agent_id: 'a1',
  expected_revision: 3,
  name: 'Scout',
  agent_type: 'monitor',
  diff: {},
  grants: [],
  warnings: [],
  affected: {},
  suggestions: {},
  digest: 'sha256:x',
  empty: false,
  ...extra,
});

describe('configPatch', () => {
  it('sends only the fields that change, trimmed', () => {
    expect(configPatch({ model: 'a', instruction: 'Old', temperature: 0.2 }, { model: 'a', instruction: '  New ' }))
      .toEqual({ instruction: 'New' });
  });

  it('clears an emptied field and ignores one that was never set', () => {
    expect(configPatch({ instruction: 'Old' }, { instruction: '' })).toEqual({ instruction: null });
    expect(configPatch({}, { instruction: '   ' })).toEqual({});
  });

  it('compares lists and flags by value', () => {
    expect(configPatch({ tools: ['a', 'b'] }, { tools: ['a', 'b'] })).toEqual({});
    expect(configPatch({}, { connector_tools: false })).toEqual({ connector_tools: false });
  });
});

describe('isRevisionConflict', () => {
  it('is true only for HTTP 409 revision_conflict', () => {
    expect(isRevisionConflict(new ApiError('x', { status: 409, code: 'revision_conflict' }))).toBe(true);
    expect(isRevisionConflict(new ApiError('x', { status: 409, code: 'connector_not_connected' }))).toBe(false);
    expect(isRevisionConflict(new Error('revision_conflict'))).toBe(false);
  });
});

describe('grant drafts', () => {
  it('merges changes per ID and lets a removal replace them', () => {
    let draft = withGrantChange(emptyGrantDraft(), 'mcp', { id: 'files', active: true, tools: null });
    draft = withGrantChange(draft, 'mcp', { id: 'files', tools: ['read'] });
    expect(draft.mcp.files).toEqual({ id: 'files', active: true, tools: ['read'] });

    draft = withGrantChange(draft, 'mcp', { id: 'files', remove: true });
    expect(draft.mcp.files).toEqual({ id: 'files', remove: true });

    draft = withGrantChange(draft, 'mcp', { id: 'files', active: false });
    expect(draft.mcp.files).toEqual({ id: 'files', active: false });
  });

  it('counts, undoes and builds the request with only the changed kinds', () => {
    let draft = withGrantChange(emptyGrantDraft(), 'connectors', { id: 'gmail', search: false });
    draft = withGrantChange(draft, 'skills', { id: 'local:notes', slots: { files: 'config:files' } });
    expect(grantDraftSize(draft)).toBe(2);
    expect(grantDraftRequest(draft)).toEqual({
      skills: [{ id: 'local:notes', slots: { files: 'config:files' } }],
      connectors: [{ id: 'gmail', search: false }],
    });
    draft = withoutGrantChange(draft, 'connectors', 'gmail');
    expect(grantDraftRequest(draft)).toEqual({ skills: [{ id: 'local:notes', slots: { files: 'config:files' } }] });
    expect(withoutGrantChange(draft, 'mcp', 'nope')).toBe(draft);
  });
});

describe('effectiveGrant', () => {
  const saved = { active: true, tools: ['read'], search: true };

  it('shows the saved grant without a change', () => {
    expect(effectiveGrant(saved, undefined)).toMatchObject({ granted: true, pending: false, tools: ['read'] });
    expect(effectiveGrant(null, undefined)).toMatchObject({ granted: false, pending: false });
  });

  it('starts a new grant with every tool, on, searching', () => {
    expect(effectiveGrant(null, { id: 'gmail' })).toMatchObject({
      granted: true, adding: true, active: true, tools: null, search: true,
    });
  });

  it('applies a pending change or revoke', () => {
    expect(effectiveGrant(saved, { id: 'x', tools: null, search: false })).toMatchObject({ tools: null, search: false, pending: true, adding: false });
    expect(effectiveGrant(saved, { id: 'x', remove: true })).toMatchObject({ granted: false, revoking: true });
  });
});

describe('skill assignments', () => {
  it('binds and unbinds slots on top of the saved ones', () => {
    const saved = { active: true, slots: { files: 'files-1', web: 'web-1' } };
    expect(effectiveSkillGrant(saved, { id: 's', slots: { files: 'config:files', web: null } })).toMatchObject({
      slots: { files: 'config:files' },
      pending: true,
      assigned: true,
    });
    expect(effectiveSkillGrant(null, { id: 's' })).toMatchObject({ assigned: true, adding: true, active: true, slots: {} });
    expect(effectiveSkillGrant(saved, { id: 's', remove: true })).toMatchObject({ assigned: false, revoking: true });
  });

  it('lists required slots first, each once', () => {
    expect(skillSlots({
      requires: { mcp: [{ slot: 'files' }] },
      optional: { mcp: [{ slot: 'web' }, { slot: 'files' }] },
    })).toEqual([{ slot: 'files', required: true }, { slot: 'web', required: false }]);
    expect(skillSlots(null)).toEqual([]);
  });

  it('suggests the one server named like the slot, as the server does', () => {
    const servers = [
      { id: 'abc', name: 'Files', granted: true },
      { id: 'config:web', name: 'web', granted: false },
      { id: 'def', name: 'Web', granted: true },
    ];
    expect(suggestedSlotServer('files', servers)).toBe('abc');
    expect(suggestedSlotServer('web', servers)).toBeNull();
    expect(suggestedSlotServer('git', servers)).toBeNull();
  });
});

describe('agentPlanText', () => {
  it('words a settings change with before and after', () => {
    const text = agentPlanText(plan({
      diff: { name: { before: 'Old', after: 'Scout' }, config: { model: { before: null, after: 'qwen3.5:9b' }, connector_tools: { before: true, after: false } } },
    }), en);
    expect(text.changes).toEqual([
      'Name: “Old” → “Scout”',
      'Model: not set → “qwen3.5:9b”',
      'Connector tools: On → Off',
    ]);
    expect(text.empty).toBe(false);
  });

  it('words grants with names, tools, search and slots', () => {
    const names = (kind: string, id: string) => (kind === 'mcp' && id === 'abc' ? 'Files' : undefined);
    const text = agentPlanText(plan({
      grants: [
        { kind: 'mcp', id: 'abc', op: 'add', before: null, after: { active: true, tools: null } },
        { kind: 'connectors', id: 'gmail', op: 'update', before: {}, after: { tools: ['a', 'b'], search: false } },
        { kind: 'skills', id: 'local:notes', op: 'update', before: {}, after: { slots: { files: 'abc', web: null } } },
        { kind: 'config_mcp', id: 'calendar', op: 'remove', before: {}, after: {} },
      ],
      warnings: ['Gmail is not connected'],
    }), en, names);
    expect(text.changes).toEqual([
      'Grant MCP server Files (on, every tool it permits)',
      'Change connector gmail (2 tools, doesn’t search its data)',
      'Change skill local:notes (slot files uses abc, slot web unbound)',
      'Revoke MCP server calendar from config.toml',
    ]);
    expect(text.warnings).toEqual(['Gmail is not connected']);
  });

  it('turns slot suggestions into hints', () => {
    const text = agentPlanText(plan({
      suggestions: { 'local:notes': { files: { suggested: 'abc' }, web: { needs_selection: true, candidates: [] } } },
    }), en, (kind, id) => (id === 'abc' ? 'Files' : undefined));
    expect(text.hints).toEqual([
      'Skill local:notes: slot files could use Files',
      'Skill local:notes: choose a server for slot web',
    ]);
  });

  it('words create and archive, and says when nothing changes', () => {
    expect(agentPlanText(plan({ action: 'archive' }), en).changes).toEqual(['Archive the agent “Scout”']);
    expect(agentPlanText(plan({
      action: 'create',
      diff: { config: { before: null, after: { model: 'm', max_turns: 5 } } },
    }), en).changes).toEqual(['Create the agent “Scout”', 'Model: “m”', 'Maximum steps per run: 5']);
    expect(agentPlanText(plan({ empty: true }), en).empty).toBe(true);
  });

  it('translates the plan', () => {
    const de = translator('de');
    const text = agentPlanText(plan({ grants: [{ kind: 'connectors', id: 'gmail', op: 'remove', before: {}, after: {} }] }), de);
    expect(text.changes).toEqual(['Konnektor gmail entziehen']);
  });
});

describe('planValue', () => {
  it('shortens long text and words empty values', () => {
    expect(planValue('x'.repeat(200), en)).toBe(`“${'x'.repeat(120)}…”`);
    expect(planValue([], en)).toBe('none');
    expect(planValue(['a', 'b'], en)).toBe('a, b');
    expect(planValue(undefined, en)).toBe('not set');
  });
});
