# Metadata Adapter Framework

ContextIQ isolates catalog vendor APIs behind a unified `MetadataAdapter` interface (`backend/app/metadata/base/adapter.py`) so business context (descriptions, owners, glossary terms, tags, lineage, quality) normalizes into common Pydantic v2 models regardless of whether the enterprise runs OpenMetadata, DataHub, or no external catalog at all (`LocalRegistryAdapter`).

## Interface & Provenance Contract

Every `MetadataAdapter` declares `provider_name` and `ProviderCapabilities`, and implements:

- `test_connection() -> MetadataConnectionTestResult`
- `search_assets(query, asset_type=None, limit=25, offset=0) -> list[MetadataAsset]`
- `get_asset(asset_id) -> MetadataAsset`
- `get_schema(asset_id) -> list[SchemaField]`
- `get_owners(asset_id) -> list[Owner]`
- `get_glossary_terms(query=None) -> list[GlossaryTerm]`
- `get_lineage(asset_id, depth=2) -> LineageGraph`
- `get_quality_status(asset_id) -> QualityStatus`

Every normalized `MetadataAsset`, `GlossaryTerm`, `LineageEdge`, and `QualityStatus` preserves provenance: `provider`, `provider_asset_id` (where applicable), `retrieved_at` (UTC timestamp), and `raw` (original provider JSON payload). Methods unsupported by a provider raise `UnsupportedOperation`, which `/api/v1/metadata/*` maps to HTTP `501 Not Implemented`.

## Normalized Qualified-Name Convention

To allow matching assets across Phase 1 database discovery and any external metadata catalog in later phases, `normalize_qualified_name()` maps all provider identifiers to lowercase `<schema>.<table>`:

- **OpenMetadata FQN:** `demo_pg.demo_ecommerce.core.customers` → `core.customers`
- **DataHub Dataset URN:** `urn:li:dataset:(urn:li:dataPlatform:postgres,demo_ecommerce.core.customers,PROD)` → `core.customers`
- **LocalRegistry / DB Discovery:** `core.customers` → `core.customers`

Full provider-native identifiers remain preserved on `provider_asset_id` and inside `raw`.

## Capability & Honest Test Status Matrix

| Capability | `OpenMetadataAdapter` (`openmetadata`) | `DataHubAdapter` (`datahub`) | `LocalRegistryAdapter` (`local_registry`) |
| --- | :---: | :---: | :---: |
| `search` | Yes | Yes | Yes |
| `assets` | Yes | Yes | Yes |
| `schema` | Yes | Yes | Yes |
| `owners` | Yes | Yes | Yes |
| `glossary` | Yes | Yes | Yes |
| `lineage` | Yes | Yes | No (`501` / `UnsupportedOperation`) |
| `column_lineage` | Yes | No | No |
| `quality` | Yes | No (`UnsupportedOperation`) | No (`UnsupportedOperation`) |
| `mcp_available` | No | No | No |
| **Test Status** | **Live-tested** against OpenMetadata `2.1.1` | **Implemented, fixture-tested, NOT live-tested** (`httpx.MockTransport`) | **Live-tested** against PostgreSQL + Phase 1 DB adapters |

## Local OpenMetadata Stack & Ingestion Choice

[docker-compose.openmetadata.yml](../../docker-compose.openmetadata.yml) runs OpenMetadata `2.1.1` (`om-postgres`, `om-elasticsearch` with `ES_JAVA_OPTS=-Xms512m -Xmx512m`, `om-migrate`, and `openmetadata-server` on port `8585`) on the shared `contextiq-net` Docker network.

The official Apache Airflow `ingestion` container (~1.5–2 GB RAM) is omitted to keep total WSL2 memory usage comfortably within budget. Instead, metadata and view lineage ingestion run via the standalone `openmetadata-ingestion==2.1.1.0` CLI installed in `infrastructure/openmetadata/.venv`, orchestrated idempotently by [setup_openmetadata_demo.py](../../infrastructure/scripts/setup_openmetadata_demo.py) (`make om-seed`).
