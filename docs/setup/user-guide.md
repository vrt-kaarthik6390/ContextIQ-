# ContextIQ User Guide & Frontend Walkthrough

ContextIQ provides a Next.js App Router web interface over a typed OpenAPI client and Next.js Backend-for-Frontend (`httpOnly` session cookie) authentication layer.

## 1. Signing In & Role Capabilities

Navigate to `http://localhost:3000/login` (or `http://localhost:3000`, which verifies system health and links to `/login` or `/chat`).

Authentication uses `/api/auth/login` to exchange credentials with FastAPI `/api/v1/auth/login` and store the JWT in a strict `httpOnly`, `SameSite=Lax` cookie (`contextiq_token`). The token is **never** written to `localStorage` or `sessionStorage`.

| Role | Capabilities | Restricted / Protected Behavior |
| --- | --- | --- |
| `admin` | Full access across Chat, Explorer, Lineage, Connections (register/delete/sync/MCP), Governance (approve/resolve), and Audit & Access Rules (`GET /api/v1/audit`). Can toggle **Break-glass PII** header in the sidebar. | Break-glass PII access is explicitly recorded in the append-only audit log. |
| `analyst` | Intelligence Chat, Explorer, Lineage, test/scan/sync Connections, create/inspect Governance metrics & run conflict detection. | Cannot access `/admin/audit` or manage global RBAC access rules. |
| `viewer` | Intelligence Chat, Catalog Explorer, Lineage, and read-only Connections/Governance views. | Blocked from restricted schemas (for example `core.customers` when denied) and protected from raw PII columns; `/admin/audit` is hidden and returns `403`. |

---

## 2. Intelligence Chat (`/chat`)

The workspace pairs persistent session history on the left with a LangGraph Server-Sent Events (SSE) stream on the right (`POST /api/bff/api/v1/chat/stream`):

1. **Live Workflow Progress:** Displays each executed LangGraph node (`classify_intent`, `retrieve_context`, `evaluate_evidence`, `generate_sql`, `validate_sql`, `execute_query`, `synthesize_answer`).
2. **Structured AnswerCard:** Renders status (`verified`, `partial`, `conflicting`, `abstained`, `error`), intent, authoritative owner, grounded claim tags, governance warnings/assumptions, collapsible sources, SQL + results, and inline lineage.
3. **Deterministic Confidence Meter:** Hover or click the info icon beside the score bar to inspect the weighted component breakdown (**Authority**, **Freshness**, **Agreement**, **Coverage**, **Validation**).
4. **Evidence & Audit Drawer:** Click any source chip to inspect provider authority and retrieved snippet, or click **Audit & Provenance** to load persisted execution provenance (`GET /api/v1/responses/{response_id}/provenance`).
5. **SQL Viewer & Virtualized ResultsTable:**
   - Syntax-highlighted via Shiki (`github-light` / `github-dark`) with dialect badge (`POSTGRES` / `MYSQL`) and **Read-Only SELECT** / **AST Validated** indicators.
   - Results use `@tanstack/react-table` + `@tanstack/react-virtual` for sorting and smooth scrolling, display truncation banners cleanly, mark masked PII values with a `PII masked` indicator badge, and neutralize CSV formula injection (`=`, `+`, `-`, `@`) on **Download CSV**.

![Intelligence Chat Workspace](screenshots/chat.png)

---

## 3. Catalog & Context Explorer (`/explore`)

Search Canonical Enterprise Context Graph (`cg_entities`) entities with debounced full-text filtering, entity type selector (`dataset`, `column`, `business_metric`, `glossary_term`, `owner`, `policy`, `document`), and freshness filter (`active`, `stale`). Selecting an entity displays its columns, provenance providers, related edges, and a one-click **Lineage** button.

![Catalog & Context Explorer](screenshots/explore.png)

---

## 4. Interactive Lineage Graph (`/lineage/[id]`)

Powered by `@xyflow/react` over PostgreSQL recursive CTE traversal (`GET /api/v1/context/entities/{id}/lineage`):

- Switch **Upstream** vs. **Downstream** traversal and adjust hop depth (`1`–`6` hops).
- Color-coded entity cards distinguish datasets, metrics, columns, glossary terms, transformations, and policies; dashed animated edges highlight inferred relationships.
- Clicking any node opens its detail drawer (`qualified_name`, status, freshness, and description). Large graphs (>35 nodes) summarize by default with an **Expand all nodes** toggle.

![Interactive React Flow Lineage](screenshots/lineage.png)

---

## 5. Connections & Sync Status (`/connections`)

Inspect live CECG health metrics (`Total`, `Active`, `Stale`, `Recent Sync Runs`) alongside tabbed views for **Data Sources**, **Metadata Providers**, and **MCP Servers**:

- Test database connectivity, inspect adapter capability badges (`SELECT`, `EXPLAIN`, `schema`, `fk_discovery`, `views`), scan live schemas, and run full CECG synchronization (`POST /api/v1/context/sync`).
- Admins can register or delete database connections, external metadata providers, and MCP servers without ever exposing stored passwords or bearer tokens after creation.

![Connections & Sync Status](screenshots/connections.png)

---

## 6. Business Semantics & Governance (`/governance`)

Review open **Conflicts** alongside approved/draft **Metrics**, **Glossary Terms**, and **Policies**:

- Trigger **Run Conflict Detection** to scan cross-provider definitions, stale metric sources, deprecated references, and missing owners.
- Admins can resolve competing definitions via **Accept Primary & Resolve** and approve metrics or edit sensitivity policies in-place.

![Business Semantics & Governance](screenshots/governance.png)

---

## 7. Audit Log & Access Rules (`/admin/audit`)

Visible exclusively to `admin` users (`403` enforced on both BFF and FastAPI routes for non-admins):

- Filter the append-only PostgreSQL trigger-protected audit trail by `actor`, `action` (such as `login`, `chat`, `sql_executed`, `sql_blocked`, `pii_access`, `audit_view`), and `outcome` (`allowed`, `denied`, `success`).
- Manage dynamic user and role table/schema `allow` / `deny` access rules in real time.

![Audit Log & Source Access Rules](screenshots/audit.png)

---

## 8. Running Frontend Verification

```bash
# Regenerate typed API client from FastAPI OpenAPI schema
make gen-api

# Run TypeScript check + Vitest unit/component tests
make test-frontend

# Run ESLint + Ruff checks
make lint

# Run Playwright E2E smoke suite (uses deterministic E2E_FAKE_LLM=true)
make test-e2e
```
