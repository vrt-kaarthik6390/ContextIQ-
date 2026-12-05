"""Shared pytest collection hooks for Phase 11 test marker organization."""

from __future__ import annotations

import pytest


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Assign `unit` marker automatically to fast offline tests without external markers."""
    external_markers = {
        "integration",
        "security",
        "e2e",
        "live_llm",
        "requires_openmetadata",
        "db",
        "slow",
    }
    for item in items:
        existing = {m.name for m in item.iter_markers()}
        if not (existing & external_markers):
            item.add_marker(pytest.mark.unit)
