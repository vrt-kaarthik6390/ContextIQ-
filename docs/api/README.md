# ContextIQ API Reference & Examples

- **Static OpenAPI Schema:** [`frontend/openapi.json`](../../frontend/openapi.json) (`make gen-api` regenerates schema & TypeScript types)
- **Interactive Docs (dev mode only):** `http://localhost:8000/docs` (disabled automatically when `APP_ENV=production`)
- **Health & Observability:** `GET /health`, `GET /health/db`, `GET /metrics` (Prometheus text exposition)

## Quick `curl` Examples

### 1. Authenticate & Obtain Bearer Token
```bash
TOKEN=$(curl -sS -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"'"$DEV_ADMIN_PASSWORD"'"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])")
```

### 2. Ask an Evidence-Grounded Question
```bash
curl -sS -X POST http://localhost:8000/api/v1/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"question":"What is Average Order Value?","dialect":"postgres"}' | jq .
```

### 3. Stream LangGraph Node Progress via SSE
```bash
curl -N -X POST http://localhost:8000/api/v1/chat/stream \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"question":"How many active products exist in core.products?","dialect":"mysql"}'
```

### 4. Search CECG Entities & Traverse 4-Hop Lineage
```bash
ENTITY_ID=$(curl -sS "http://localhost:8000/api/v1/context/entities?q=analytics.fct_orders" \
  -H "Authorization: Bearer $TOKEN" | jq -r '.items[0].id')

curl -sS "http://localhost:8000/api/v1/context/entities/${ENTITY_ID}/lineage?direction=upstream&depth=4" \
  -H "Authorization: Bearer $TOKEN" | jq .
```

### 5. Inspect Persisted Response Provenance & Audit Trail
```bash
curl -sS "http://localhost:8000/api/v1/audit?limit=20" \
  -H "Authorization: Bearer $TOKEN" | jq .
```
