"""MCP (Model Context Protocol) layer for ALP.

ALP speaks one MCP revision, :data:`~alp.mcp.protocol.PROTOCOL_VERSION`, in
both directions:

* outbound, :class:`MCPClient` and the transports connect ALP's agents to
  external MCP servers (owned by :class:`~alp.mcp.runtime.McpRuntime`);
* inbound, :class:`MCPServer` serves selected native ALP tools to other MCP
  clients over stdio (:mod:`alp.mcp.stdio_server`) or Streamable HTTP
  (:mod:`alp.mcp.http_server`), started with ``alp mcp serve``.
"""

from alp.mcp.client import MCPClient
from alp.mcp.protocol import PROTOCOL_VERSION, MCPError, MCPRequest, MCPResponse
from alp.mcp.server import MCPServer
from alp.mcp.transport import (
    InProcessTransport,
    MCPTransport,
    StdioTransport,
    StreamableHTTPTransport,
)

__all__ = [
    "MCPClient",
    "MCPError",
    "MCPRequest",
    "MCPResponse",
    "MCPServer",
    "MCPTransport",
    "PROTOCOL_VERSION",
    "InProcessTransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
