"""Structured exception hierarchy for MCP client management and tool execution."""

from __future__ import annotations


class McpError(Exception):
    """Base error for MCP operations."""


class McpConnectionError(McpError):
    """Raised when connecting to, authenticating with, or communicating with an MCP server fails."""


class McpToolError(McpError):
    """Raised when an MCP tool call fails, returns an error, or produces malformed output."""


class McpPermissionDenied(McpError):
    """Raised when a tool invocation violates the server allowlist or read-only policy."""
