"""Shared JWT auth-header helper for Phase 9 authenticated API tests."""

from __future__ import annotations

from typing import Any

from app.security.auth import get_issue_dev_token_fn
from app.security.models import UserRole


def auth_headers(
    app: Any,
    *,
    username: str = "admin",
    role: UserRole = "admin",
) -> dict[str, str]:
    """Mint an HS256 JWT signed by `app.state.settings.AUTH_JWT_SECRET` (real auth flow)."""
    issue_fn = get_issue_dev_token_fn(app.state.settings)
    token, _ = issue_fn(user_id=f"test-{username}", username=username, role=role)
    return {"Authorization": f"Bearer {token}"}
