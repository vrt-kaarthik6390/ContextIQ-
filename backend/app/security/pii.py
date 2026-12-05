"""Role-based PII detection, masking, SQL blocking, and log/prompt redaction."""

from __future__ import annotations

import hashlib
import re
from typing import Any, Literal

from app.governance.pii import classify_column_pii

PiiPolicyMode = Literal["block", "mask", "unmasked"]

# Regex patterns for log and LLM prompt scrubbing (defense-in-depth)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b")
_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
)
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def redact_pii_text(text: str) -> str:
    """Redact email addresses, phone numbers, IPs, and SSNs from logs and LLM prompts."""
    if not text:
        return text
    out = _EMAIL_RE.sub("[EMAIL_REDACTED]", text)
    out = _SSN_RE.sub("[PII_REDACTED]", out)
    out = _PHONE_RE.sub("[PHONE_REDACTED]", out)
    out = _IPV4_RE.sub("[IP_REDACTED]", out)
    return out


def identify_pii_columns(
    schema_allowlist: dict[str, list[str]],
    catalog_pii_columns: set[str] | None = None,
) -> dict[str, str]:
    """Return `{schema.table.column: pii_type}` combining catalog tags and Phase 5 patterns."""
    tagged = {c.strip().lower() for c in (catalog_pii_columns or set()) if c.strip()}
    result: dict[str, str] = {}
    for fqn, cols in schema_allowlist.items():
        norm_fqn = fqn.strip().lower()
        for col in cols:
            norm_col = col.strip().lower()
            col_fqn = f"{norm_fqn}.{norm_col}"
            detected = classify_column_pii(norm_col, col_fqn)
            if detected is not None:
                result[col_fqn] = detected.pii_type
            elif col_fqn in tagged:
                result[col_fqn] = "catalog_tagged"
    return result


def resolve_pii_policy_for_role(
    *,
    role: str,
    explicit_allow_pii: bool = False,
    break_glass_requested: bool = False,
    admin_break_glass_enabled: bool = False,
) -> tuple[PiiPolicyMode, bool]:
    """Determine `(mode, break_glass_used)` per Phase 9 PII governance policy.

    - `viewer`: always `block` (cannot select PII columns).
    - `analyst`: `mask` by default, or `unmasked` only if explicitly granted `allow_pii`.
    - `admin`: `mask` by default, or `unmasked` only if break-glass flag is enabled & requested.
    """
    norm_role = role.strip().lower()
    if norm_role == "viewer":
        return "block", False
    if norm_role == "analyst":
        if explicit_allow_pii:
            return "unmasked", False
        return "mask", False
    if norm_role == "admin":
        if admin_break_glass_enabled and break_glass_requested:
            return "unmasked", True
        return "mask", False
    return "block", False


def mask_pii_value(value: Any, *, pii_type: str = "pii") -> Any:
    """Deterministically mask a single PII cell value without exposing raw secrets."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return "***"
    if pii_type == "email" or ("@" in s and "." in s.split("@", 1)[-1]):
        local, domain = s.split("@", 1)
        prefix = local[0] if local else "*"
        return f"{prefix}***@{domain}"
    if pii_type == "phone":
        digits = [ch for ch in s if ch.isdigit()]
        suffix = "".join(digits[-2:]) if len(digits) >= 2 else "**"
        return f"***-***-**{suffix}"
    if pii_type == "ip":
        parts = s.split(".")
        if len(parts) == 4:
            return f"{parts[0]}.{parts[1]}.*.*"
        return "[IP_MASKED]"
    if pii_type == "name":
        words = s.split()
        return " ".join(f"{w[0]}***" if w else "***" for w in words)
    digest = hashlib.sha256(s.encode("utf-8")).hexdigest()[:10]
    return f"masked:{digest}"


def _match_column_pii_type(
    col_name: str,
    tables_touched: list[str],
    pii_map: dict[str, str],
) -> str | None:
    low = col_name.strip().lower()
    if low in pii_map:
        return pii_map[low]
    for tbl in tables_touched:
        cand = f"{tbl.lower()}.{low}"
        if cand in pii_map:
            return pii_map[cand]
    detected = classify_column_pii(low)
    return detected.pii_type if detected is not None else None


def mask_query_rows(
    columns: list[str],
    rows: list[dict[str, Any]],
    *,
    tables_touched: list[str],
    pii_map: dict[str, str],
    mode: PiiPolicyMode,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Apply server-side PII masking to query rows before returning to client.

    Returns `(masked_rows, masked_column_names)`.
    """
    if mode == "unmasked":
        return rows, []

    col_pii_types: dict[str, str] = {}
    for col in columns:
        ptype = _match_column_pii_type(col, tables_touched, pii_map)
        if ptype is not None:
            col_pii_types[col] = ptype

    if not col_pii_types:
        return rows, []

    masked_rows: list[dict[str, Any]] = []
    for row in rows:
        new_row = dict(row)
        for col, ptype in col_pii_types.items():
            if col in new_row:
                new_row[col] = mask_pii_value(new_row[col], pii_type=ptype)
        masked_rows.append(new_row)
    return masked_rows, sorted(col_pii_types.keys())
