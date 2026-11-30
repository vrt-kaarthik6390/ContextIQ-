"""Tool-level allowlist, denylist, and read-only enforcement for MCP servers."""

from __future__ import annotations

from app.mcp.exceptions import McpPermissionDenied

_WRITE_TOOL_PREFIXES = (
    "create_",
    "patch_",
    "update_",
    "delete_",
    "remove_",
    "add_",
    "set_",
    "save_",
    "drop_",
    "insert_",
    "write_",
    "upsert_",
)


def is_read_only_tool_name(tool_name: str) -> bool:
    """Return False if a tool name indicates a mutating/write operation."""
    lowered = tool_name.strip().lower()
    return not lowered.startswith(_WRITE_TOOL_PREFIXES)


def check_tool_permission(
    server_name: str,
    tool_name: str,
    allowed_tools: list[str],
    denied_tools: list[str] | None = None,
) -> None:
    """Enforce deny-by-default allowlist, denylist, and read-only policy for MCP tools."""
    denied_set = {t.strip() for t in (denied_tools or []) if t.strip()}
    if tool_name in denied_set:
        raise McpPermissionDenied(
            f"Tool '{tool_name}' is explicitly denied on MCP server '{server_name}'"
        )

    if not is_read_only_tool_name(tool_name):
        raise McpPermissionDenied(f"Tool '{tool_name}' is blocked by Phase 3 read-only MCP policy")

    allowed_set = {t.strip() for t in allowed_tools if t.strip()}
    if tool_name not in allowed_set:
        raise McpPermissionDenied(
            f"Tool '{tool_name}' is not in the allowlist for MCP server '{server_name}'"
        )
