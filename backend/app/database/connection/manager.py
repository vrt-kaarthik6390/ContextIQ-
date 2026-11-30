"""Lifecycle manager for cached DatabaseAdapter instances and connection pools."""

from __future__ import annotations

import asyncio
import json
from uuid import UUID

from app.database.base.adapter import DatabaseAdapter
from app.database.base.models import ConnectionConfig
from app.database.connection.models import DataSource
from app.database.connection.registry import AdapterRegistry
from app.database.connection.secrets import SecretsCipher


class ConnectionManager:
    """Creates, caches, and gracefully closes adapters per data source."""

    def __init__(self, registry: AdapterRegistry, cipher: SecretsCipher) -> None:
        self.registry = registry
        self.cipher = cipher
        self._cache: dict[UUID, tuple[str, DatabaseAdapter]] = {}
        self._lock = asyncio.Lock()

    def _fingerprint(self, ds: DataSource) -> str:
        """Build a credential-free fingerprint to detect config changes."""
        payload = {
            "dialect": ds.dialect,
            "host": ds.host,
            "port": ds.port,
            "database": ds.database,
            "username": ds.username,
            "encrypted_password": ds.encrypted_password,
            "options": ds.options,
        }
        return json.dumps(payload, sort_keys=True, default=str)

    def build_config(self, ds: DataSource) -> ConnectionConfig:
        """Decrypt credentials and build a runtime ConnectionConfig."""
        password = self.cipher.decrypt(ds.encrypted_password)
        return ConnectionConfig(
            dialect=ds.dialect,
            host=ds.host,
            port=ds.port,
            database=ds.database,
            username=ds.username,
            password=password,
            options=dict(ds.options or {}),
        )

    async def get_adapter(self, ds: DataSource) -> DatabaseAdapter:
        """Return a connected, cached adapter for the given DataSource."""
        fp = self._fingerprint(ds)
        async with self._lock:
            cached = self._cache.get(ds.id)
            if cached is not None:
                cached_fp, cached_adapter = cached
                if cached_fp == fp:
                    return cached_adapter
                await cached_adapter.close()
                del self._cache[ds.id]

            adapter_cls = self.registry.get(ds.dialect)
            config = self.build_config(ds)
            adapter = adapter_cls(config)
            await adapter.connect()
            self._cache[ds.id] = (fp, adapter)
            return adapter

    async def evict(self, data_source_id: UUID) -> None:
        """Close and remove any cached adapter for a data source."""
        async with self._lock:
            cached = self._cache.pop(data_source_id, None)
            if cached is not None:
                _, adapter = cached
                await adapter.close()

    async def close_all(self) -> None:
        """Close all cached database adapters during shutdown."""
        async with self._lock:
            adapters = [adapter for _, adapter in self._cache.values()]
            self._cache.clear()
        for adapter in adapters:
            await adapter.close()
