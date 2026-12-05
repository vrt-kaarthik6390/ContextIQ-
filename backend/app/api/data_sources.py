"""Data source registration, connectivity testing, and schema discovery API."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.base.adapter import AdapterConnectionError, SchemaNotFoundError
from app.database.base.models import ConnectionTestResult, TableInfo, TableSchema
from app.database.connection.manager import ConnectionManager
from app.database.connection.models import DataSource
from app.database.connection.secrets import SecretsError
from app.database.discovery.scanner import ScanResult, SchemaScanner
from app.db.session import get_db_session
from app.observability.audit import record_audit_event
from app.security.auth import AuthenticatedUser, require_roles
from app.security.permissions import resolve_user_source_access

logger = structlog.get_logger("contextiq.data_sources")
router = APIRouter(prefix="/data-sources", tags=["data-sources"])
DbSession = Annotated[AsyncSession, Depends(get_db_session)]


class DataSourceCreate(BaseModel):
    """Payload to register an external database connection."""

    name: str = Field(min_length=1, max_length=120)
    dialect: str = Field(min_length=1, max_length=32)
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, repr=False)
    options: dict[str, Any] = Field(default_factory=dict)


class DataSourceResponse(BaseModel):
    """Public data-source representation (never exposes credentials)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    dialect: str
    host: str
    port: int
    database: str
    username: str
    options: dict[str, Any]
    is_active: bool
    created_at: datetime
    updated_at: datetime


class ScanRequest(BaseModel):
    """Optional filter parameters for a schema scan."""

    schemas: list[str] | None = None


def _get_manager(request: Request) -> ConnectionManager:
    return request.app.state.connection_manager


def _get_scan_cache(request: Request) -> dict[UUID, ScanResult]:
    return request.app.state.scan_cache


async def _get_data_source_or_404(
    data_source_id: UUID,
    session: AsyncSession,
) -> DataSource:
    ds = await session.get(DataSource, data_source_id)
    if ds is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Data source not found",
        )
    return ds


@router.post(
    "",
    response_model=DataSourceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new data source",
)
async def create_data_source(
    payload: DataSourceCreate,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> DataSourceResponse:
    """Validate dialect, encrypt password at rest, and persist a new data source."""
    manager = _get_manager(request)
    dialect = payload.dialect.strip().lower()
    if not manager.registry.is_supported(dialect):
        supported = ", ".join(manager.registry.supported_dialects())
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Unsupported dialect '{payload.dialect}'. Supported: {supported}",
        )

    existing = await session.scalar(select(DataSource).where(DataSource.name == payload.name))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Data source '{payload.name}' already exists",
        )

    try:
        encrypted_password = manager.cipher.encrypt(payload.password)
    except SecretsError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    ds = DataSource(
        name=payload.name,
        dialect=dialect,
        host=payload.host,
        port=payload.port,
        database=payload.database,
        username=payload.username,
        encrypted_password=encrypted_password,
        options=payload.options,
        is_active=True,
    )
    session.add(ds)
    await session.commit()
    await session.refresh(ds)
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="data_source_created",
        resource=f"data_source:{ds.name}",
        outcome="allowed",
        details={"dialect": ds.dialect},
    )
    logger.info("data_source_created", data_source_id=str(ds.id), name=ds.name, dialect=ds.dialect)
    return DataSourceResponse.model_validate(ds)


@router.get("", response_model=list[DataSourceResponse], summary="List registered data sources")
async def list_data_sources(
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> list[DataSourceResponse]:
    _ = user
    """List all registered data sources without credentials."""
    rows = (await session.scalars(select(DataSource).order_by(DataSource.created_at))).all()
    return [DataSourceResponse.model_validate(row) for row in rows]


@router.get(
    "/{data_source_id}",
    response_model=DataSourceResponse,
    summary="Get data source details",
)
async def get_data_source(
    data_source_id: UUID,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> DataSourceResponse:
    _ = user
    """Return metadata for a single data source without credentials."""
    ds = await _get_data_source_or_404(data_source_id, session)
    return DataSourceResponse.model_validate(ds)


@router.delete(
    "/{data_source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a data source",
)
async def delete_data_source(
    data_source_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> Response:
    """Evict pooled connections, clear cached scan, and delete a data source."""
    ds = await _get_data_source_or_404(data_source_id, session)
    manager = _get_manager(request)
    await manager.evict(data_source_id)
    _get_scan_cache(request).pop(data_source_id, None)
    ds_name = ds.name
    await session.delete(ds)
    await session.commit()
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="data_source_deleted",
        resource=f"data_source:{ds_name}",
        outcome="allowed",
    )
    logger.info("data_source_deleted", data_source_id=str(data_source_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{data_source_id}/test",
    response_model=ConnectionTestResult,
    summary="Test live connectivity for a data source",
)
async def test_data_source(
    data_source_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
) -> ConnectionTestResult:
    _ = user
    """Verify connection to the external data source."""
    ds = await _get_data_source_or_404(data_source_id, session)
    manager = _get_manager(request)
    try:
        adapter = await manager.get_adapter(ds)
        return await adapter.test_connection()
    except AdapterConnectionError as exc:
        logger.warning(
            "data_source_test_failed",
            data_source_id=str(data_source_id),
            dialect=ds.dialect,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to connect to {ds.dialect} data source '{ds.name}'",
        ) from exc
    except Exception as exc:
        logger.warning(
            "data_source_test_unexpected_error",
            data_source_id=str(data_source_id),
            error=type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to connect to {ds.dialect} data source '{ds.name}'",
        ) from exc


@router.post(
    "/{data_source_id}/scan",
    response_model=ScanResult,
    summary="Scan schemas, tables, views, and relationships",
)
async def scan_data_source(
    data_source_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst"))],
    body: ScanRequest | None = None,
) -> ScanResult:
    _ = user
    """Execute a metadata discovery scan and store the result in memory."""
    ds = await _get_data_source_or_404(data_source_id, session)
    manager = _get_manager(request)
    scanner = SchemaScanner()
    try:
        adapter = await manager.get_adapter(ds)
        result = await scanner.scan(
            adapter=adapter,
            data_source_id=ds.id,
            schemas=body.schemas if body else None,
        )
    except AdapterConnectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to scan {ds.dialect} data source '{ds.name}'",
        ) from exc
    except Exception as exc:
        logger.warning(
            "data_source_scan_failed",
            data_source_id=str(data_source_id),
            error=type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to scan {ds.dialect} data source '{ds.name}'",
        ) from exc

    _get_scan_cache(request)[ds.id] = result
    logger.info(
        "data_source_scanned",
        data_source_id=str(ds.id),
        tables=len(result.tables),
        relationships=len(result.relationships),
        elapsed_ms=result.elapsed_ms,
    )
    return result


@router.get(
    "/{data_source_id}/tables",
    response_model=list[TableInfo],
    summary="List tables and views for a data source",
)
async def list_data_source_tables(
    data_source_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    schema: str | None = Query(default=None),
) -> list[TableInfo]:
    """Return discovered tables filtered through user access permissions."""
    ds = await _get_data_source_or_404(data_source_id, session)
    cached_scan = _get_scan_cache(request).get(ds.id)
    if cached_scan is not None:
        tables = [
            TableInfo(
                schema_name=t.schema_name,
                name=t.table_name,
                kind=t.kind,
                description=t.description,
                row_estimate=t.row_estimate,
            )
            for t in cached_scan.tables
            if schema is None or t.schema_name == schema
        ]
    else:
        manager = _get_manager(request)
        try:
            adapter = await manager.get_adapter(ds)
            tables = await adapter.discover_tables(schema=schema)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to list tables for {ds.dialect} data source '{ds.name}'",
            ) from exc

    if user.role == "admin":
        return tables

    disc = {f"{t.schema_name}.{t.name}".lower(): ["*"] for t in tables}
    access = await resolve_user_source_access(
        session,
        username=user.username,
        role=user.role,
        discovered_schema=disc,
        data_source_id=ds.id,
        settings=request.app.state.settings,
    )
    return [t for t in tables if f"{t.schema_name}.{t.name}".lower() in access.allowed_tables]


@router.get(
    "/{data_source_id}/tables/{schema}/{table}",
    response_model=TableSchema,
    summary="Get full column and relationship metadata for one table",
)
async def get_data_source_table_schema(
    data_source_id: UUID,
    schema: str,
    table: str,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> TableSchema:
    """Return detailed TableSchema from scan cache or live adapter inspection (RBAC checked)."""
    ds = await _get_data_source_or_404(data_source_id, session)
    if user.role != "admin":
        fqn = f"{schema}.{table}".lower()
        access = await resolve_user_source_access(
            session,
            username=user.username,
            role=user.role,
            discovered_schema={fqn: ["*"]},
            data_source_id=ds.id,
            settings=request.app.state.settings,
        )
        if fqn not in access.allowed_tables:
            await record_audit_event(
                request.app.state.db_session_factory,
                actor=user.username,
                role=user.role,
                action="permission_denied",
                resource=f"table:{fqn}",
                outcome="denied",
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.role}' cannot inspect table '{fqn}'.",
            )
    cached_scan = _get_scan_cache(request).get(ds.id)
    if cached_scan is not None:
        for item in cached_scan.tables:
            if item.schema_name == schema and item.table_name == table:
                return item

    manager = _get_manager(request)
    try:
        adapter = await manager.get_adapter(ds)
        return await adapter.get_table_schema(schema=schema, table=table)
    except SchemaNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to inspect {schema}.{table} on '{ds.name}'",
        ) from exc
