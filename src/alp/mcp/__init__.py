"""MCP (Model Context Protocol) layer for ALP."""

from alp.mcp.client import MCPClient
from alp.mcp.protocol import MCPError, MCPNotification, MCPRequest, MCPResponse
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
    "MCPNotification",
    "MCPRequest",
    "MCPResponse",
    "MCPServer",
    "MCPTransport",
    "InProcessTransport",
    "StdioTransport",
    "StreamableHTTPTransport",
]
