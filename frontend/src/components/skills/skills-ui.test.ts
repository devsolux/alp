import { describe, expect, it } from 'vitest';
import { ApiError } from '@/lib/api';
import { translator } from '@/lib/locale';
import {
  assignedAgents,
  capabilityLabel,
  formatBytes,
  isSkillName,
  parseRequirements,
  parseToolList,
  requirementsEmpty,
  requirementsText,
  shortDigest,
  skillErrorMessage,
} from './skills-ui';

const en = translator('en');

describe('skill names', () => {
  it('accepts lower-case letters, digits and single hyphens, as the server does', () => {
    expect(isSkillName('meeting-notes')).toBe(true);
    expect(isSkillName('a')).toBe(true);
    expect(isSkillName('a'.repeat(64))).toBe(true);
    expect(isSkillName('a'.repeat(65))).toBe(false);
    for (const bad of ['', 'Notes', 'two--hyphens', '-start', 'end-', 'with space', 'ümlaut']) {
      expect(isSkillName(bad)).toBe(false);
    }
  });
});

describe('form parsing', () => {
  it('reads a tool list separated by commas or lines, each once', () => {
    expect(parseToolList('read_file, write_file\nread_file,, ')).toEqual(['read_file', 'write_file']);
    expect(parseToolList('')).toEqual([]);
  });

  it('turns empty requirements into {} so an edit clears them', () => {
    expect(parseRequirements('  ')).toEqual({ value: {} });
  });

  it('fills the missing lists of the requirements', () => {
    expect(parseRequirements('{"requires": {"mcp": [{"slot": "files", "tools": []}]}}')).toEqual({
      value: {
        requires: { mcp: [{ slot: 'files', tools: [] }], connectors: [], tools: [] },
        optional: { mcp: [], connectors: [], tools: [] },
      },
    });
  });

  it('refuses requirements that aren’t the expected JSON object', () => {
    expect(parseRequirements('{not json')).toHaveProperty('error');
    expect(parseRequirements('[]')).toHaveProperty('error');
    expect(parseRequirements('{"needs": {}}')).toHaveProperty('error');
  });

  it('shows no JSON for empty requirements', () => {
    const none = { requires: { mcp: [], connectors: [], tools: [] }, optional: { mcp: [], connectors: [], tools: [] } };
    expect(requirementsEmpty(none)).toBe(true);
    expect(requirementsText(none)).toBe('');
    const some = { ...none, optional: { ...none.optional, connectors: ['gmail'] } };
    expect(requirementsEmpty(some)).toBe(false);
    expect(JSON.parse(requirementsText(some))).toEqual(some);
  });
});

describe('errors', () => {
  it('lists the agents a 409 assigned refusal names', () => {
    const error = new ApiError('Assigned', {
      status: 409,
      code: 'assigned',
      details: { agents: [{ id: 'a1', name: 'Scout' }, { id: 'a2' }, { name: 'no id' }, 'junk'] },
    });
    expect(assignedAgents(error)).toEqual([{ id: 'a1', name: 'Scout' }, { id: 'a2', name: 'a2' }]);
    expect(assignedAgents(new ApiError('x', { status: 409, code: 'already_exists' }))).toEqual([]);
  });

  it('words the codes the Skills page meets', () => {
    expect(skillErrorMessage(new ApiError('x', { status: 401, code: 'operator_required' }), en)).toContain('Sign in as the operator in Settings');
    expect(skillErrorMessage(new ApiError('x', { status: 409, code: 'digest_mismatch' }), en)).toContain('Reload it');
    expect(skillErrorMessage(new ApiError('x', { status: 409, code: 'changed' }), en)).toContain('Check it again');
    expect(skillErrorMessage(new ApiError('Server says no', { status: 400 }), en)).toBe('Server says no');
    expect(skillErrorMessage(new Error(''), en)).toBe('Something went wrong. Try again.');
  });
});

describe('display', () => {
  it('names capabilities in words and keeps unknown ones as they are', () => {
    expect(capabilityLabel('code:execute', en)).toBe('Run code');
    expect(capabilityLabel('custom:thing', en)).toBe('custom:thing');
    expect(capabilityLabel('toString', en)).toBe('toString');
  });

  it('shortens digests and sizes', () => {
    expect(shortDigest('sha256:0123456789abcdef0123')).toBe('sha256:0123456789ab');
    expect(shortDigest('0123456789abcdef')).toBe('0123456789ab');
    expect(formatBytes(512, 'en')).toBe('512 B');
    expect(formatBytes(1536, 'en')).toBe('1.5 KB');
    expect(formatBytes(3 * 1024 * 1024, 'en')).toBe('3 MB');
  });
});
