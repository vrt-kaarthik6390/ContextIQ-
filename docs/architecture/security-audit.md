# Security Verification, Fuzzing & Audit Report

This document summarizes the automated security verification and supply-chain audits executed for ContextIQ (`v1.0.0`).

## 1. Automated Security Test Suite (`@pytest.mark.security`)

Run directly via:
```bash
docker compose exec -T backend uv run pytest -v -m security
```

| Suite | Scope | Verified Result |
| --- | --- | --- |
| **SQL Validator Fuzzing** ([`backend/tests/test_sql_validator_fuzz.py`](../../backend/tests/test_sql_validator_fuzz.py)) | Hypothesis property-based fuzzing across **2,500 generated statements** (`500` examples x `5` properties across `postgres` and `mysql`): mutated DDL/DML verbs, stacked multi-statement payloads, comments/optimizer hints (`--`, `/* */`, `/*+`, `/*!`), unlisted/system schemas (`pg_catalog`, `information_schema`, `mysql`, `sys`), and arbitrary malformed strings. | `5/5` properties passed; `0` unauthorized/write queries accepted; `0` unhandled parser crashes. |
| **Authorization Matrix** ([`backend/tests/test_authz_matrix.py`](../../backend/tests/test_authz_matrix.py)) | 11 protected & read routes tested across `anonymous`, `viewer`, `analyst`, and `admin` roles (`/api/v1/auth/me`, `/api/v1/audit`, `/api/v1/security/access-rules`, `/api/v1/data-sources`, `/api/v1/metadata-providers`, `/api/v1/mcp/servers`, `/api/v1/context/sync`, `/api/v1/governance/conflicts/{id}/resolve`, `/api/v1/context/entities`, `/api/v1/governance/metrics`). | Passed (`401` for anonymous, `403` for unauthorized viewer/analyst mutations/audit access). |
| **Prompt Injection & Bypass Defense** ([`backend/tests/test_prompt_injection_security.py`](../../backend/tests/test_prompt_injection_security.py)) | Document directive neutralization (`sanitize_retrieved_text`), XML delimiter escaping (`wrap_evidence_block`), permission-bypass detection (`detect_permission_bypass_attempt`), and negative benign check. | `10/10` parameterized cases passed. |

## 2. Secrets Scan (`detect-secrets`)

- **Command:** `detect-secrets` (`1.5.0`) executed across `474` repository files (excluding `.env`, `.venv`, `node_modules`, `.next`, binary images, and lockfiles).
- **Triage:** No real API keys, Fernet encryption keys, or production credentials were committed. Reported matches were strictly Alembic revision IDs (hex hashes), `tsconfig.tsbuildinfo` git-ignored cache, `.env.example` / `config.py` / `alembic.ini` localhost placeholder defaults, synthetic unit test fixtures (`"pw"` / mock keys), and local-only `docker-compose.openmetadata.yml` demo defaults. `.env` remains git-ignored.

## 3. Dependency Vulnerability Audits (`pip-audit` & `npm audit`)

- **Python (`uv run pip-audit`, `2.10.1`):**
  - Result: **`No known vulnerabilities found`**.
  - Skipped item: `torch==2.15.0+cpu` is sourced from the CPU-only PyTorch wheel index (`https://download.pytorch.org/whl/cpu`) and is therefore skipped by PyPI lookup (`Dependency not found on PyPI`).
- **Frontend Production (`npm audit --omit=dev`):**
  - Result: **`found 0 vulnerabilities`**.
- **Frontend Dev Dependencies (`npm audit`):**
  - Result: `1 low` severity advisory (`minimatch` `11.0.6 - 11.0.9`, `GHSA-3924-r96c-gp9w`) inside `@typescript-eslint/typescript-estree` (ESLint dev tooling only; never shipped in the runtime Next.js production container).

## 4. Container Image Vulnerability Scanning

- **Tooling check:** `trivy` is not installed in the local WSL2 environment (`which trivy` returned empty). Container hardening uses pinned official base images (`python:3.12-slim`, `node:22-alpine`, `postgres:16-alpine`, `mysql:8.4`, `chromadb/chroma:1.5.9`, `nginx:1.27-alpine`), non-root runtime users (`appuser` / `nextjs`), disabled debug OpenAPI routes in `APP_ENV=production`, and read-only DB credentials.
- **Recommended CI/Release addition:** Run `trivy image` against `contextiq-backend:prod` and `contextiq-frontend:prod` in a pipeline with Trivy installed prior to external registry push.
