/** Builders for MCP API objects, shared by the MCP UI tests. */
import type {
  AgentMcpView,
  McpAttachment,
  McpPackageUpdate,
  McpPolicy,
  McpServer,
  McpServerStatus,
  McpUpdateCheck,
} from '@/lib/api';

export function mcpPolicy(overrides: Partial<McpPolicy> = {}): McpPolicy {
  return {
    mode: 'local',
    management_enabled: true,
    stdio_allowed: true,
    allowed_hosts: [],
    reason: 'server listens on loopback only',
    auth_methods: ['none', 'bearer'],
    ...overrides,
  };
}

export function mcpStatus(overrides: Partial<McpServerStatus> = {}): McpServerStatus {
  return {
    state: 'unchecked',
    checked_at: null,
    error_code: null,
    error: null,
    tool_count: null,
    tools: null,
    skipped_tools: [],
    protocol_version: null,
    server_info: {},
    capabilities: {},
    ...overrides,
  };
}

export function stdioServer(overrides: Partial<McpServer> = {}): McpServer {
  return {
    id: 'files',
    name: 'Files',
    source: 'managed',
    read_only: false,
    transport: 'stdio',
    active: true,
    revision: 3,
    include_tools: [],
    exclude_tools: [],
    status: mcpStatus(),
    policy_error: null,
    command: 'npx',
    args: ['-y', '@modelcontextprotocol/server-filesystem', '/Users/me/notes'],
    cwd: null,
    env: [],
    agents: [],
    ...overrides,
  };
}

export function httpServer(overrides: Partial<McpServer> = {}): McpServer {
  return {
    id: 'web',
    name: 'Web Search',
    source: 'managed',
    read_only: false,
    transport: 'streamable_http',
    active: true,
    revision: 1,
    include_tools: [],
    exclude_tools: [],
    status: mcpStatus(),
    policy_error: null,
    url: 'https://mcp.example.com/mcp',
    auth: 'none',
    has_token: false,
    agents: [],
    ...overrides,
  };
}

export function configServer(overrides: Partial<McpServer> = {}): McpServer {
  return {
    id: 'config-1',
    name: 'Calendar',
    source: 'config',
    read_only: true,
    transport: 'stdio',
    active: true,
    revision: null,
    include_tools: [],
    exclude_tools: [],
    status: mcpStatus({ state: 'connected', tool_count: 4 }),
    policy_error: null,
    command: 'calendar-mcp',
    args: null,
    arg_count: 2,
    cwd: null,
    env: [{ name: 'CAL_TOKEN', has_value: true }],
    agents: null,
    ...overrides,
  };
}

export function attachment(overrides: Partial<McpAttachment> = {}): McpAttachment {
  return {
    server_id: 'files',
    server_name: 'Files',
    transport: 'stdio',
    server_active: true,
    server_status: mcpStatus({ state: 'connected', tool_count: 2 }),
    active: true,
    tools_mode: 'all',
    selected_tools: null,
    tools: [
      { name: 'read_file', title: 'Read file', description: 'Read a file', permitted_by_server: true, granted: true, available: true },
      { name: 'write_file', title: 'Write file', description: 'Write a file', permitted_by_server: true, granted: true, available: true },
    ],
    effective_state: 'active',
    effective_reason: null,
    shared_with: [],
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:00:00Z',
    ...overrides,
  };
}

export function agentView(overrides: Partial<AgentMcpView> = {}): AgentMcpView {
  return {
    agent_id: 'a1',
    revision: 3,
    archived: false,
    supports_tools: true,
    mcp_opt_out: false,
    policy: mcpPolicy(),
    attachments: [],
    available_servers: [],
    config_servers: [],
    ...overrides,
  };
}

/** The `files` stdio server's package, one patch release behind. */
export function packageUpdate(overrides: Partial<McpPackageUpdate> = {}): McpPackageUpdate {
  return {
    source: 'managed',
    id: 'files',
    name: 'Files',
    ecosystem: 'npm',
    package: '@modelcontextprotocol/server-filesystem',
    current: '2.4.1',
    latest: '2.4.3',
    status: 'update_available',
    revision: 3,
    ...overrides,
  };
}

export function updateCheck(overrides: Partial<McpUpdateCheck> = {}): McpUpdateCheck {
  return {
    checked_at: '2026-12-07T10:15:00Z',
    auto_update: false,
    min_age_days: 7,
    servers: [packageUpdate()],
    ...overrides,
  };
}
