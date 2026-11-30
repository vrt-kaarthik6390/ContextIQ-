"""Vendor type normalization helpers for supported SQL dialects."""

from __future__ import annotations

from app.database.base.models import NormalizedType


def normalize_vendor_type(dialect: str, raw_type: str) -> NormalizedType:
    """Map a vendor-specific SQL data type string to ContextIQ's canonical type set."""
    cleaned = raw_type.strip().lower()
    base = cleaned.split("(", 1)[0].strip()

    if dialect == "mysql" and cleaned.startswith("tinyint(1)"):
        return "boolean"

    if base in {"bool", "boolean", "bit"}:
        return "boolean"

    if base in {
        "smallint",
        "integer",
        "int",
        "int2",
        "int4",
        "int8",
        "bigint",
        "tinyint",
        "mediumint",
        "serial",
        "bigserial",
        "smallserial",
    }:
        return "integer"

    if base in {
        "numeric",
        "decimal",
        "real",
        "float",
        "float4",
        "float8",
        "double",
        "double precision",
        "money",
    }:
        return "decimal"

    if base == "date":
        return "date"

    if base in {
        "timestamp",
        "timestamptz",
        "timestamp without time zone",
        "timestamp with time zone",
        "datetime",
    }:
        return "timestamp"

    if base in {"json", "jsonb"}:
        return "json"

    if base in {"bytea", "binary", "varbinary", "blob", "tinyblob", "mediumblob", "longblob"}:
        return "binary"

    if base in {
        "text",
        "varchar",
        "character varying",
        "char",
        "character",
        "bpchar",
        "tinytext",
        "mediumtext",
        "longtext",
        "citext",
        "uuid",
        "enum",
        "set",
    }:
        return "string"

    return "other"
