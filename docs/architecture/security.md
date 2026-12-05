# ContextIQ Security Architecture

## 1. Threat Model & Mitigations Summary

| Threat Vector | Control Implemented | Enforcement Point |
| --- | --- | --- |
| Unauthenticated API access | Bearer JWT auth across all `/api/v1/*` endpoints (except `/health` and dev-only `/auth/login`) | `get_current_user`, `require_roles` (`backend/app/security/auth.py`) |
| Token forgery (`alg=none`, wrong aud/iss, expired) | Strict asymmetric JWKS/RSA verification (`RS256/RS384/RS512/ES256/ES384`) or HS256 dev secret verification | `OIDCAuthProvider`, `CompositeAuthProvider` |
| Horizontal/vertical privilege escalation & spoofed `user_context` | Role matrix + server overwrites `user_context` from verified token claims | `backend/app/api/chat.py`, `backend/app/security/permissions.py` |
| Unauthorized schema/table discovery or RAG leakage | User-scoped `user_source_access` allow/deny rules applied to schema scan, RAG retrieval, CECG, & SQL | `resolve_user_source_access`, `validate_sql` |
| Prompt-injection permission bypass (`ignore permissions...`) | Regex bypass detection + refusal before schema/LLM exposure | `detect_permission_bypass_attempt`, `run_generate_sql` |
| SQL injection / destructive DML / cross-join DoS | Single-statement SQLGlot AST allowlist (`SELECT`/`WITH...SELECT`), read-only DB role, `LIMIT`, EXPLAIN preflight | `backend/app/database/execution/validator.py` |
| PII exfiltration via SQL results, logs, or third-party LLM prompts | Viewer PII block in SQL AST; analyst/admin server-side masking (`PII_ALLOW_ADMIN_UNMASKED=false` default); log & LLM prompt regex scrubbing | `backend/app/security/pii.py`, `core/logging.py`, `llm/middleware.py` |
| Audit trail tampering | PostgreSQL trigger blocking `UPDATE` and `DELETE` on `audit_log` | `trg_audit_log_append_only` (migration `b8c9d0e1f2a3`) |
| Burst abuse & oversized payloads | Per-user sliding-window RPM limiter (`429` + `Retry-After`), size limit (`413`), security headers, sanitized `500` handler | `backend/app/core/middleware.py`, `backend/app/main.py` |

## 2. RBAC Matrix

| Capability | `admin` | `analyst` | `viewer` |
| --- | :---: | :---: | :---: |
| Read data sources / tables (permitted schemas) | Yes | Yes | Filtered (`analytics.*`, `core.categories`, `core.products`) |
| Create / Delete data sources & metadata providers | Yes | No (`403`) | No (`403`) |
| Trigger `/context/sync` & catalog `/governance/import` | Yes | No (`403`) | No (`403`) |
| Author draft metrics / glossary / documents | Yes | Yes | No (`403`) |
| Approve / Deprecate metrics & glossary; Resolve conflicts | Yes | No (`403`) | No (`403`) |
| Inspect MCP servers/tools | Yes | Yes | No (`403`) |
| Register/Delete/Test/Invoke MCP tools | Yes | No (`403`) | No (`403`) |
| Chat / Hybrid RAG / Provenance (own turns for viewer) | Yes | Yes | Yes |
| Select PII columns in SQL | Masked (break-glass only if env flag + header) | Masked (unless explicit `allow_pii` rule) | Blocked in SQLGlot AST |
| Query `/api/v1/audit` & manage `/api/v1/security/access-rules` | Yes | No (`403`) | No (`403`) |

## 3. PII Handling

- **Column classification** (`backend/app/security/pii.py`): combines governance `pii_columns` tags with column/pattern detection (`email`, `phone`, `ssn`, `ip`, personal name/address fields).
- **Viewer**: blocked at AST validation (`SELECT email` and `SELECT *` on tables containing PII are rejected).
- **Analyst**: masked server-side (`a***@example.com`, `***-***-**09`, etc.) before results leave execution.
- **Admin**: masked by default (`PII_ALLOW_ADMIN_UNMASKED=false`); unmasked break-glass requires **both** `PII_ALLOW_ADMIN_UNMASKED=true`, `app_users.allow_pii_break_glass=true`, **and** header `X-Break-Glass-PII: true`, recording a `pii_access` audit row.
- **Zero-leak logging & LLM scrubbing**: `_redact_pii_processor` scrubs structlog fields and `InstrumentedLLMClient` scrubs `LLMMessage.content` via `redact_pii_text` prior to external/local LLM calls.

## 4. Authentication & Optional Keycloak OIDC Profile

- **Development login (`APP_ENV=development` only)**: `POST /api/v1/auth/login` verifies Argon2id hashes for `admin`, `analyst`, `viewer` seeded from `.env` (`DEV_*_PASSWORD`) and returns short-lived `HS256` JWTs (`AUTH_JWT_ACCESS_EXPIRE_MINUTES=30`). Returns `403` whenever `APP_ENV != "development"`.
- **Optional OIDC Keycloak profile**:
  ```bash
  docker compose --profile auth up -d keycloak
  ```
  Keycloak imports `infrastructure/keycloak/contextiq-realm.json` (realm `contextiq`, roles `admin`/`analyst`/`viewer`, client `contextiq-api`, `mem_limit: 768m`). Configure `.env`:
  ```env
  AUTH_OIDC_ENABLED=true
  AUTH_OIDC_ISSUER=http://localhost:8080/realms/contextiq
  AUTH_OIDC_AUDIENCE=contextiq-api
  AUTH_OIDC_JWKS_URL=http://keycloak:8080/realms/contextiq/protocol/openid-connect/certs
  AUTH_OIDC_ROLE_CLAIM=realm_access.roles
  ```

## 5. Catalog User-Token Pass-Through Limitations

OpenMetadata and DataHub Python adapters in `backend/app/metadata/providers/` authenticate with their configured service bearer token (`OPENMETADATA_JWT_TOKEN` / `DATAHUB_TOKEN`) because neither adapter in this version supports arbitrary per-user OIDC token pass-through to downstream catalog endpoints. ContextIQ compensates with **mandatory server-side ContextIQ RBAC post-filtering** (`resolve_table_access_for_candidates`) before any retrieved catalog assets, neighbors, or lineage paths are returned to the caller or injected into agent context (`token_forwarded: false` is recorded in provenance).
