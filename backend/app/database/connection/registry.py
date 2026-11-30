"""Adapter registry mapping SQL dialect names to DatabaseAdapter classes."""

from __future__ import annotations

from app.database.adapters.mysql import MySQLAdapter
from app.database.adapters.postgres import PostgresAdapter
from app.database.base.adapter import DatabaseAdapter


class UnsupportedDialectError(ValueError):
    """Raised when requesting a dialect without a registered adapter."""


class AdapterRegistry:
    """Registry mapping dialect names to DatabaseAdapter implementations."""

    def __init__(self) -> None:
        self._adapters: dict[str, type[DatabaseAdapter]] = {}

    def register(self, dialect: str, adapter_cls: type[DatabaseAdapter]) -> None:
        """Register an adapter class under a canonical lowercase dialect name."""
        key = dialect.strip().lower()
        if not key:
            raise ValueError("Dialect name must not be empty")
        self._adapters[key] = adapter_cls

    def get(self, dialect: str) -> type[DatabaseAdapter]:
        """Return the adapter class for a dialect or raise UnsupportedDialectError."""
        key = dialect.strip().lower()
        if key not in self._adapters:
            supported = ", ".join(sorted(self._adapters)) or "none"
            raise UnsupportedDialectError(
                f"Unsupported dialect '{dialect}'. Registered dialects: {supported}"
            )
        return self._adapters[key]

    def is_supported(self, dialect: str) -> bool:
        """Return True if an adapter is registered for the given dialect."""
        return dialect.strip().lower() in self._adapters

    def supported_dialects(self) -> list[str]:
        """Return sorted list of registered dialect names."""
        return sorted(self._adapters)


def create_default_registry() -> AdapterRegistry:
    """Create the default ContextIQ adapter registry with built-in adapters."""
    registry = AdapterRegistry()
    registry.register("postgres", PostgresAdapter)
    registry.register("mysql", MySQLAdapter)
    return registry
