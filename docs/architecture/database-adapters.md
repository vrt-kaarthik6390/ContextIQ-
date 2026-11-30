# Database Adapter Framework & Demo Dataset

ContextIQ decouples metadata discovery and read-only query execution from specific database engines through a unified `DatabaseAdapter` abstraction (`backend/app/database/`).

## Interface Overview

Every vendor adapter subclasses `DatabaseAdapter` (`app/database/base/adapter.py`) and implements:

- `dialect` (property): SQLGlot-compatible dialect name (`"postgres"`, `"mysql"`).
- `capabilities` (property): `DatabaseCapabilities` declaring supported features.
- `connect()` / `close()` + async context manager (`async with adapter:`).
- `test_connection() -> ConnectionTestResult`: verifies connectivity, returns latency and server version.
- `discover_databases() -> list[DatabaseInfo]`
- `discover_schemas() -> list[SchemaInfo]`
- `discover_tables(schema=None) -> list[TableInfo]`
- `get_table_schema(schema, table) -> TableSchema`: columns with canonical normalized types, PKs, declared FKs, and comments.
- `get_relationships(schema=None) -> list[ForeignKey]`
- `get_view_definitions(schema=None) -> list[ViewDefinition]`
- `execute_query(sql, params=None, max_rows=1000, timeout_seconds=15.0) -> QueryResult`: executes inside a read-only transaction with statement timeout and bounded row fetch (`truncated=True` when exceeded).

## Adapter Capabilities Matrix

| Capability | `PostgresAdapter` (`postgres`) | `MySQLAdapter` (`mysql`) |
| --- | :---: | :---: |
| `schema_discovery` | Yes | Yes |
| `foreign_keys` | Yes | Yes |
| `view_definitions` | Yes | Yes |
| `comments` | Yes | Yes |
| `query_execution` | Yes | Yes |
| `column_statistics` | Yes | Yes |
| `native_lineage` | No | No |
| `transactional_queries` | Yes | Yes |
| `supports_schemas` | Yes | No (databases act as schemas) |

## Adding a New Adapter

1. Create `backend/app/database/adapters/<vendor>.py` subclassing `DatabaseAdapter`.
2. Declare an accurate `DatabaseCapabilities` instance on the class—never assume unsupported capabilities globally.
3. Map vendor types to the canonical `NormalizedType` set (`string`, `integer`, `decimal`, `boolean`, `date`, `timestamp`, `json`, `binary`, `other`) in `app/database/base/types.py`.
4. Enforce read-only execution, timeout, and `max_rows` truncation in `execute_query`.
5. Register the adapter in `create_default_registry()` (`app/database/connection/registry.py`).
6. Add the new dialect to the parametrized integration test suite (`backend/tests/test_adapters_integration.py`).

## Demo Dataset ERD (`raw`, `core`, `analytics`)

```mermaid
erDiagram
    core_categories ||--o{ core_products : "category_id"
    core_customers ||--o{ core_orders : "customer_id"
    core_orders ||--|{ core_order_items : "order_id"
    core_products ||--o{ core_order_items : "product_id"
    core_orders ||--o{ core_payments : "order_id"

    core_customers ||..o{ analytics_dim_customers : "inferred customer_id"
    core_customers ||..o{ analytics_fact_user_activity : "inferred customer_id"
    core_orders ||..|| analytics_fct_orders : "inferred order_id"
    core_customers ||..o{ analytics_fct_orders : "inferred customer_id"

    raw_raw_events {
        string event_id PK
        string customer_external_id
        string event_type
        json payload_json
        timestamp event_ts
    }
    raw_raw_orders {
        string raw_order_id
        string customer_email
        string order_status_raw
        string gross_amount_text
    }
    core_categories {
        int category_id PK
        string name
        string slug
    }
    core_products {
        int product_id PK
        int category_id FK
        string sku
        decimal unit_price
    }
    core_customers {
        int customer_id PK
        string email
        string full_name
        string phone
        string ip_address
        string country_code
        string segment
    }
    core_orders {
        int order_id PK
        int customer_id FK
        string status
        decimal total_amount
        timestamp ordered_at
    }
    core_order_items {
        int order_item_id PK
        int order_id FK
        int product_id FK
        int quantity
        decimal unit_price
    }
    core_payments {
        int payment_id PK
        int order_id FK
        string payment_method
        string payment_status
        decimal amount
    }
    analytics_dim_customers {
        int customer_id PK
        string email
        int lifetime_orders
        decimal lifetime_spend
    }
    analytics_fct_orders {
        int order_id PK
        int customer_id
        date order_date
        decimal net_revenue
    }
    analytics_fact_user_activity {
        int activity_id PK
        int customer_id
        date activity_date
        string event_type
        int event_count
    }
```
