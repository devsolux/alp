/** Builders for skill and agent-access API objects, shared by the skills UI tests. */
import type { AgentAccess, AgentSkillAssignment, ManagedAgent, SkillPackage, SkillRequirements } from '@/lib/api';

export function skillRequirements(overrides: Partial<SkillRequirements> = {}): SkillRequirements {
  return {
    requires: { mcp: [], connectors: [], tools: [] },
    optional: { mcp: [], connectors: [], tools: [] },
    ...overrides,
  };
}

export function skillPackage(overrides: Partial<SkillPackage> = {}): SkillPackage {
  return {
    id: 'local:notes',
    kind: 'local',
    name: 'notes',
    source: 'local',
    path: '/Users/me/.alp/skills/notes',
    description: 'Keep tidy notes',
    version: '1.0.0',
    author: '',
    tags: [],
    allowed_tools: [],
    required_capabilities: [],
    has_steps: false,
    model_invocable: true,
    requirements: skillRequirements(),
    problems: [],
    eligible: true,
    provenance: {},
    digest: 'sha256:notes',
    has_scripts: false,
    editable: true,
    removable: true,
    ...overrides,
  };
}

export function managedAgent(overrides: Partial<ManagedAgent> = {}): ManagedAgent {
  return {
    id: 'a1',
    name: 'Scout',
    agent_type: 'monitor',
    config: {},
    status: 'idle',
    summary_memory: '',
    created_at: 1,
    updated_at: 1,
    revision: 3,
    ...overrides,
  };
}

export function skillAssignment(overrides: Partial<AgentSkillAssignment> = {}): AgentSkillAssignment {
  return {
    agent_id: 'a1',
    agent_name: 'Scout',
    skill_id: 'local:notes',
    active: true,
    slots: {},
    created_at: 1,
    updated_at: 1,
    ...overrides,
  };
}

export function agentAccess(overrides: Partial<AgentAccess> = {}): AgentAccess {
  return {
    agent: managedAgent(),
    grants: { mcp: [], config_mcp: [], connectors: [], skills: [] },
    revisions: [],
    skills: [],
    ...overrides,
  };
}
