"""Deterministic, idempotent demo dataset seeder for PostgreSQL and MySQL.

Generates an e-commerce & product-analytics dataset across three schemas/databases:
- raw: raw_events (40,000), raw_orders (10,000)
- core: categories (12), products (200), customers (2,000), orders (10,000),
        order_items (~20,000), payments (10,000)
- analytics: dim_customers, fct_orders, fact_user_activity (built via SQL),
             plus views monthly_active_users, daily_revenue, customer_ltv.

Also provisions the read-only `contextiq_ro` user with SELECT-only privileges.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import asyncmy
import asyncpg

SEED = 42
BASE_TIME = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)

CATEGORY_NAMES = [
    ("Electronics", "electronics", "Consumer electronics and accessories"),
    ("Home & Kitchen", "home-kitchen", "Appliances, cookware, and home essentials"),
    ("Apparel", "apparel", "Everyday clothing and footwear"),
    ("Books & Media", "books-media", "Print books, ebooks, and audio media"),
    ("Sports & Outdoors", "sports-outdoors", "Fitness gear and outdoor equipment"),
    ("Office Supplies", "office-supplies", "Desks, stationery, and productivity tools"),
    ("Beauty & Care", "beauty-care", "Skincare and personal care items"),
    ("Toys & Games", "toys-games", "Board games, puzzles, and family toys"),
    ("Health & Wellness", "health-wellness", "Supplements and wellness accessories"),
    ("Automotive", "automotive", "Car care and vehicle accessories"),
    ("Pet Supplies", "pet-supplies", "Food, toys, and care for pets"),
    ("Garden & Patio", "garden-patio", "Outdoor furniture and gardening tools"),
]

FIRST_NAMES = [
    "Aarav", "Maya", "Liam", "Sophia", "Noah", "Priya", "Ethan", "Zara",
    "Lucas", "Ananya", "Oliver", "Elena", "Mateo", "Nadia", "Julian", "Chloe",
]
LAST_NAMES = [
    "Sharma", "Patel", "Carter", "Bennett", "Kim", "Rodriguez", "Nguyen", "Singh",
    "Walker", "Diaz", "Foster", "Brooks", "Mehta", "Chen", "Kowalski", "Rivera",
]
COUNTRIES = ["US", "IN", "GB", "DE", "CA", "AU", "SG", "FR"]
SEGMENTS = ["enterprise", "mid_market", "smb", "consumer"]
ORDER_STATUSES = ["pending", "paid", "shipped", "delivered", "cancelled", "refunded"]
PAYMENT_METHODS = ["card", "upi", "bank_transfer", "wallet"]
EVENT_TYPES = ["page_view", "product_view", "add_to_cart", "checkout_started", "purchase"]
PAGES = ["/home", "/catalog", "/product", "/cart", "/checkout", "/account"]
REFERRERS = ["google", "direct", "newsletter", "social", "partner", None]


@dataclass(frozen=True)
class DemoDataset:
    """In-memory deterministic dataset shared between PostgreSQL and MySQL."""

    categories: list[tuple[Any, ...]]
    products: list[tuple[Any, ...]]
    customers: list[tuple[Any, ...]]
    orders: list[tuple[Any, ...]]
    order_items: list[tuple[Any, ...]]
    payments: list[tuple[Any, ...]]
    raw_orders: list[tuple[Any, ...]]
    raw_events: list[tuple[Any, ...]]


def generate_dataset() -> DemoDataset:
    """Build deterministic demo records with a fixed PRNG seed."""
    rng = random.Random(SEED)

    categories: list[tuple[Any, ...]] = []
    for idx, (name, slug, desc) in enumerate(CATEGORY_NAMES, start=1):
        categories.append((idx, name, slug, desc, BASE_TIME - timedelta(days=400)))

    products: list[tuple[Any, ...]] = []
    for pid in range(1, 201):
        cat_id = ((pid - 1) % len(categories)) + 1
        sku = f"SKU-{pid:05d}"
        name = f"{categories[cat_id - 1][1]} Item {pid:03d}"
        price = Decimal(f"{rng.randint(8, 450)}.{rng.choice(['00', '49', '95', '99'])}")
        is_active = rng.random() > 0.06
        created_at = BASE_TIME - timedelta(days=rng.randint(30, 365))
        products.append((pid, cat_id, sku, name, price, is_active, created_at))

    customers: list[tuple[Any, ...]] = []
    for cid in range(1, 2001):
        first = rng.choice(FIRST_NAMES)
        last = rng.choice(LAST_NAMES)
        email = f"{first.lower()}.{last.lower()}.{cid}@example.com"
        full_name = f"{first} {last}"
        phone = f"+1-555-{rng.randint(100, 999):03d}-{rng.randint(1000, 9999):04d}"
        ip_address = (
            f"{rng.randint(10, 223)}.{rng.randint(0, 255)}"
            f".{rng.randint(0, 255)}.{rng.randint(1, 254)}"
        )
        country = rng.choice(COUNTRIES)
        segment = rng.choices(SEGMENTS, weights=[10, 20, 30, 40], k=1)[0]
        created_at = BASE_TIME - timedelta(days=rng.randint(10, 365))
        customers.append(
            (cid, email, full_name, phone, ip_address, country, segment, created_at)
        )

    product_prices = {p[0]: p[4] for p in products}
    customer_emails = {c[0]: c[1] for c in customers}

    orders: list[tuple[Any, ...]] = []
    order_items: list[tuple[Any, ...]] = []
    payments: list[tuple[Any, ...]] = []
    raw_orders: list[tuple[Any, ...]] = []

    item_id = 1
    for oid in range(1, 10001):
        cid = rng.randint(1, 2000)
        status = rng.choices(ORDER_STATUSES, weights=[6, 12, 18, 52, 7, 5], k=1)[0]
        ordered_at = BASE_TIME + timedelta(
            days=rng.randint(0, 300),
            seconds=rng.randint(0, 86399),
        )
        currency = "USD"
        n_items = rng.choices([1, 2, 3], weights=[40, 40, 20], k=1)[0]
        chosen_products = rng.sample(range(1, 201), k=n_items)

        order_total = Decimal("0.00")
        for pid in chosen_products:
            qty = rng.randint(1, 3)
            u_price = product_prices[pid]
            order_total += u_price * qty
            order_items.append((item_id, oid, pid, qty, u_price))
            item_id += 1

        orders.append((oid, cid, status, order_total, currency, ordered_at))

        if status in ("paid", "shipped", "delivered"):
            pay_status = "captured"
        elif status == "refunded":
            pay_status = "refunded"
        elif status == "cancelled":
            pay_status = "failed"
        else:
            pay_status = "authorized"

        pay_method = rng.choice(PAYMENT_METHODS)
        paid_at = ordered_at + timedelta(minutes=rng.randint(1, 45))
        payments.append((oid, oid, pay_method, pay_status, order_total, paid_at))

        messy_status = status.upper() if oid % 5 == 0 else status
        messy_amount = f"${order_total}" if oid % 7 == 0 else str(order_total)
        raw_payload = json.dumps({"source": "checkout_v2", "items": n_items, "order_id": oid})
        raw_orders.append(
            (
                f"ORD-{oid:06d}",
                customer_emails[cid],
                messy_status,
                currency.lower() if oid % 4 == 0 else currency,
                messy_amount,
                raw_payload,
                ordered_at.isoformat(),
            )
        )

    raw_events: list[tuple[Any, ...]] = []
    for eid in range(1, 40001):
        if eid % 20 == 0:
            cust_ext = "anonymous"
        else:
            cid = rng.randint(1, 2000)
            cust_ext = f"cust_{cid}"
        ev_type = rng.choices(EVENT_TYPES, weights=[40, 25, 15, 10, 10], k=1)[0]
        page_url = rng.choice(PAGES)
        referrer = rng.choice(REFERRERS)
        ev_ts = BASE_TIME + timedelta(
            days=rng.randint(0, 300),
            seconds=rng.randint(0, 86399),
        )
        ingested_at = ev_ts + timedelta(seconds=rng.randint(1, 300))
        payload = json.dumps({"session": f"sess_{(eid % 5000) + 1}", "ab_variant": eid % 2})
        raw_events.append(
            (
                f"evt_{eid:07d}",
                cust_ext,
                ev_type,
                page_url,
                referrer,
                payload,
                ev_ts,
                ingested_at,
            )
        )

    return DemoDataset(
        categories=categories,
        products=products,
        customers=customers,
        orders=orders,
        order_items=order_items,
        payments=payments,
        raw_orders=raw_orders,
        raw_events=raw_events,
    )


def _quote_ident(name: str) -> str:
    """Safely double-quote an identifier for PostgreSQL DDL."""
    return '"' + name.replace('"', '""') + '"'


async def seed_postgres(dataset: DemoDataset) -> None:
    """Drop, recreate, load, and comment the demo dataset in PostgreSQL."""
    host = os.getenv("DEMO_PG_HOST", "localhost")
    port = int(os.getenv("DEMO_PG_PORT", "5434"))
    database = os.getenv("DEMO_PG_DB", "demo_ecommerce")
    user = os.getenv("DEMO_PG_USER", "demo_admin")
    password = os.environ["DEMO_PG_PASSWORD"]
    ro_user = os.getenv("DEMO_RO_USER", "contextiq_ro")
    ro_password = os.environ["DEMO_RO_PASSWORD"]

    conn = await asyncpg.connect(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
    )
    try:
        await conn.execute("DROP SCHEMA IF EXISTS analytics, core, raw CASCADE;")
        await conn.execute("CREATE SCHEMA raw;")
        await conn.execute("CREATE SCHEMA core;")
        await conn.execute("CREATE SCHEMA analytics;")

        await conn.execute(
            """
            CREATE TABLE raw.raw_events (
                event_id TEXT PRIMARY KEY,
                customer_external_id TEXT,
                event_type TEXT,
                page_url TEXT,
                referrer TEXT,
                payload_json JSONB,
                event_ts TIMESTAMPTZ,
                ingested_at TIMESTAMPTZ
            );

            CREATE TABLE raw.raw_orders (
                raw_order_id TEXT,
                customer_email TEXT,
                order_status_raw TEXT,
                currency TEXT,
                gross_amount_text TEXT,
                order_payload TEXT,
                created_at_raw TEXT
            );

            CREATE TABLE core.categories (
                category_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                slug TEXT NOT NULL UNIQUE,
                description TEXT,
                created_at TIMESTAMPTZ NOT NULL
            );

            CREATE TABLE core.products (
                product_id INTEGER PRIMARY KEY,
                category_id INTEGER NOT NULL REFERENCES core.categories(category_id),
                sku TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                unit_price NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0),
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                created_at TIMESTAMPTZ NOT NULL
            );

            CREATE TABLE core.customers (
                customer_id INTEGER PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL,
                phone TEXT,
                ip_address TEXT,
                country_code CHAR(2) NOT NULL,
                segment TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            );

            CREATE TABLE core.orders (
                order_id INTEGER PRIMARY KEY,
                customer_id INTEGER NOT NULL REFERENCES core.customers(customer_id),
                status TEXT NOT NULL CHECK (
                    status IN ('pending', 'paid', 'shipped', 'delivered', 'cancelled', 'refunded')
                ),
                total_amount NUMERIC(12, 2) NOT NULL CHECK (total_amount >= 0),
                currency CHAR(3) NOT NULL,
                ordered_at TIMESTAMPTZ NOT NULL
            );

            CREATE TABLE core.order_items (
                order_item_id INTEGER PRIMARY KEY,
                order_id INTEGER NOT NULL REFERENCES core.orders(order_id),
                product_id INTEGER NOT NULL REFERENCES core.products(product_id),
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                unit_price NUMERIC(10, 2) NOT NULL CHECK (unit_price >= 0)
            );

            CREATE TABLE core.payments (
                payment_id INTEGER PRIMARY KEY,
                order_id INTEGER NOT NULL REFERENCES core.orders(order_id),
                payment_method TEXT NOT NULL,
                payment_status TEXT NOT NULL CHECK (
                    payment_status IN ('authorized', 'captured', 'failed', 'refunded')
                ),
                amount NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),
                paid_at TIMESTAMPTZ NOT NULL
            );
            """
        )

        await conn.copy_records_to_table(
            "categories", schema_name="core", records=dataset.categories
        )
        await conn.copy_records_to_table(
            "products", schema_name="core", records=dataset.products
        )
        await conn.copy_records_to_table(
            "customers", schema_name="core", records=dataset.customers
        )
        await conn.copy_records_to_table(
            "orders", schema_name="core", records=dataset.orders
        )
        await conn.copy_records_to_table(
            "order_items", schema_name="core", records=dataset.order_items
        )
        await conn.copy_records_to_table(
            "payments", schema_name="core", records=dataset.payments
        )
        await conn.copy_records_to_table(
            "raw_orders", schema_name="raw", records=dataset.raw_orders
        )
        await conn.copy_records_to_table(
            "raw_events", schema_name="raw", records=dataset.raw_events
        )

        await conn.execute(
            """
            CREATE TABLE analytics.dim_customers (
                customer_id INTEGER PRIMARY KEY,
                email TEXT NOT NULL,
                country_code CHAR(2) NOT NULL,
                segment TEXT NOT NULL,
                first_order_at TIMESTAMPTZ,
                lifetime_orders INTEGER NOT NULL,
                lifetime_spend NUMERIC(12, 2) NOT NULL
            );

            INSERT INTO analytics.dim_customers
            SELECT
                c.customer_id,
                c.email,
                c.country_code,
                c.segment,
                MIN(o.ordered_at) AS first_order_at,
                COUNT(o.order_id)::INTEGER AS lifetime_orders,
                COALESCE(
                    SUM(
                        CASE
                            WHEN o.status IN ('paid', 'shipped', 'delivered') THEN o.total_amount
                            ELSE 0
                        END
                    ),
                    0
                )::NUMERIC(12, 2) AS lifetime_spend
            FROM core.customers c
            LEFT JOIN core.orders o ON o.customer_id = c.customer_id
            GROUP BY c.customer_id, c.email, c.country_code, c.segment;

            CREATE TABLE analytics.fct_orders (
                order_id INTEGER PRIMARY KEY,
                customer_id INTEGER NOT NULL,
                order_date DATE NOT NULL,
                status TEXT NOT NULL,
                item_count INTEGER NOT NULL,
                net_revenue NUMERIC(12, 2) NOT NULL
            );

            INSERT INTO analytics.fct_orders
            SELECT
                o.order_id,
                o.customer_id,
                o.ordered_at::DATE AS order_date,
                o.status,
                COALESCE(SUM(oi.quantity), 0)::INTEGER AS item_count,
                CASE
                    WHEN o.status IN ('paid', 'shipped', 'delivered') THEN o.total_amount
                    ELSE 0
                END::NUMERIC(12, 2) AS net_revenue
            FROM core.orders o
            LEFT JOIN core.order_items oi ON oi.order_id = o.order_id
            GROUP BY o.order_id, o.customer_id, o.ordered_at, o.status, o.total_amount;

            CREATE TABLE analytics.fact_user_activity (
                activity_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                customer_id INTEGER NOT NULL,
                activity_date DATE NOT NULL,
                event_type TEXT NOT NULL,
                event_count INTEGER NOT NULL
            );

            INSERT INTO analytics.fact_user_activity (
                customer_id, activity_date, event_type, event_count
            )
            SELECT
                SUBSTRING(e.customer_external_id FROM 6)::INTEGER AS customer_id,
                e.event_ts::DATE AS activity_date,
                e.event_type,
                COUNT(*)::INTEGER AS event_count
            FROM raw.raw_events e
            WHERE e.customer_external_id LIKE 'cust_%'
            GROUP BY 1, 2, 3;

            CREATE VIEW analytics.monthly_active_users AS
            SELECT
                date_trunc('month', activity_date)::DATE AS activity_month,
                COUNT(DISTINCT customer_id) AS active_users
            FROM analytics.fact_user_activity
            GROUP BY 1;

            CREATE VIEW analytics.daily_revenue AS
            SELECT
                order_date,
                COUNT(*) AS order_count,
                COALESCE(SUM(net_revenue), 0) AS total_revenue
            FROM analytics.fct_orders
            GROUP BY order_date;

            CREATE VIEW analytics.customer_ltv AS
            SELECT
                customer_id,
                email,
                country_code,
                segment,
                lifetime_orders,
                lifetime_spend
            FROM analytics.dim_customers;
            """
        )

        await conn.execute(
            """
            COMMENT ON SCHEMA raw IS 'Unvalidated ingestion landing zone';
            COMMENT ON SCHEMA core IS 'Normalized transactional commerce domain';
            COMMENT ON SCHEMA analytics IS 'Curated warehouse facts, dimensions, and reporting views';

            COMMENT ON TABLE raw.raw_events IS
                'Clickstream and funnel events landed from web/app collectors';
            COMMENT ON COLUMN raw.raw_events.customer_external_id IS
                'External customer identifier; may contain anonymous values';

            COMMENT ON TABLE core.categories IS 'Product merchandising category hierarchy';
            COMMENT ON TABLE core.products IS 'Catalog SKUs with current list prices';
            COMMENT ON COLUMN core.products.unit_price IS 'Catalog unit price in USD';
            COMMENT ON TABLE core.customers IS
                'Master customer directory (contains PII attributes)';
            COMMENT ON COLUMN core.customers.email IS 'Customer primary email address (PII)';
            COMMENT ON COLUMN core.customers.full_name IS 'Customer legal or display full name (PII)';
            COMMENT ON COLUMN core.customers.phone IS 'Customer contact phone number (PII)';
            COMMENT ON COLUMN core.customers.ip_address IS 'Last known signup IPv4 address (PII)';
            COMMENT ON TABLE core.orders IS 'Customer purchase orders';
            COMMENT ON COLUMN core.orders.total_amount IS 'Gross order value in order currency';
            COMMENT ON TABLE core.order_items IS 'Line-item breakdown for each order';
            COMMENT ON TABLE core.payments IS 'Payment authorization and settlement records';

            COMMENT ON TABLE analytics.dim_customers IS
                'Customer dimension enriched with lifetime metrics';
            COMMENT ON TABLE analytics.fct_orders IS
                'Order fact table with net recognized revenue';
            COMMENT ON VIEW analytics.monthly_active_users IS
                'Monthly distinct active customers from product events';
            COMMENT ON VIEW analytics.daily_revenue IS 'Daily order volume and net revenue';
            COMMENT ON VIEW analytics.customer_ltv IS 'Customer lifetime order count and spend';
            """
        )

        ro_ident = _quote_ident(ro_user)
        ro_escaped = ro_password.replace("'", "''")
        ro_name_sql = ro_user.replace("'", "''")
        await conn.execute(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{ro_name_sql}') THEN
                    CREATE ROLE {ro_ident} LOGIN PASSWORD '{ro_escaped}';
                ELSE
                    ALTER ROLE {ro_ident} WITH LOGIN PASSWORD '{ro_escaped}';
                END IF;
            END
            $$;
            """
        )
        await conn.execute(
            f"""
            REVOKE CREATE ON SCHEMA public FROM PUBLIC;
            GRANT CONNECT ON DATABASE {_quote_ident(database)} TO {ro_ident};
            GRANT USAGE ON SCHEMA raw, core, analytics TO {ro_ident};
            GRANT SELECT ON ALL TABLES IN SCHEMA raw, core, analytics TO {ro_ident};
            """
        )
    finally:
        await conn.close()


async def _mysql_batch_insert(
    cur: Any,
    sql: str,
    records: list[tuple[Any, ...]],
    chunk_size: int = 2000,
) -> None:
    """Insert records in bounded chunks to keep MySQL memory usage low."""
    for start in range(0, len(records), chunk_size):
        chunk = records[start : start + chunk_size]
        await cur.executemany(sql, chunk)


async def seed_mysql(dataset: DemoDataset) -> None:
    """Drop, recreate, load, and comment the demo dataset in MySQL 8.4."""
    host = os.getenv("DEMO_MYSQL_HOST", "localhost")
    port = int(os.getenv("DEMO_MYSQL_PORT", "3307"))
    root_password = os.environ["DEMO_MYSQL_ROOT_PASSWORD"]
    ro_user = os.getenv("DEMO_RO_USER", "contextiq_ro")
    ro_password = os.environ["DEMO_RO_PASSWORD"]

    conn = await asyncmy.connect(
        host=host,
        port=port,
        user="root",
        password=root_password,
        autocommit=False,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("DROP DATABASE IF EXISTS analytics;")
            await cur.execute("DROP DATABASE IF EXISTS core;")
            await cur.execute("DROP DATABASE IF EXISTS raw;")
            await cur.execute("CREATE DATABASE raw;")
            await cur.execute("CREATE DATABASE core;")
            await cur.execute("CREATE DATABASE analytics;")

            await cur.execute(
                """
                CREATE TABLE raw.raw_events (
                    event_id VARCHAR(64) PRIMARY KEY,
                    customer_external_id VARCHAR(64)
                        COMMENT 'External customer identifier; may contain anonymous values',
                    event_type VARCHAR(64),
                    page_url VARCHAR(255),
                    referrer VARCHAR(64),
                    payload_json JSON,
                    event_ts DATETIME(6),
                    ingested_at DATETIME(6)
                ) COMMENT='Clickstream and funnel events landed from web/app collectors';
                """
            )
            await cur.execute(
                """
                CREATE TABLE raw.raw_orders (
                    raw_order_id VARCHAR(64),
                    customer_email VARCHAR(255),
                    order_status_raw VARCHAR(64),
                    currency VARCHAR(16),
                    gross_amount_text VARCHAR(64),
                    order_payload TEXT,
                    created_at_raw VARCHAR(64)
                );
                """
            )
            await cur.execute(
                """
                CREATE TABLE core.categories (
                    category_id INT PRIMARY KEY,
                    name VARCHAR(128) NOT NULL,
                    slug VARCHAR(128) NOT NULL UNIQUE,
                    description TEXT,
                    created_at DATETIME(6) NOT NULL
                ) COMMENT='Product merchandising category hierarchy';
                """
            )
            await cur.execute(
                """
                CREATE TABLE core.products (
                    product_id INT PRIMARY KEY,
                    category_id INT NOT NULL,
                    sku VARCHAR(64) NOT NULL UNIQUE,
                    name VARCHAR(255) NOT NULL,
                    unit_price DECIMAL(10, 2) NOT NULL COMMENT 'Catalog unit price in USD',
                    is_active TINYINT(1) NOT NULL DEFAULT 1,
                    created_at DATETIME(6) NOT NULL,
                    CONSTRAINT fk_products_category
                        FOREIGN KEY (category_id) REFERENCES core.categories(category_id),
                    CONSTRAINT chk_products_price CHECK (unit_price >= 0)
                ) COMMENT='Catalog SKUs with current list prices';
                """
            )
            await cur.execute(
                """
                CREATE TABLE core.customers (
                    customer_id INT PRIMARY KEY,
                    email VARCHAR(255) NOT NULL UNIQUE
                        COMMENT 'Customer primary email address (PII)',
                    full_name VARCHAR(255) NOT NULL
                        COMMENT 'Customer legal or display full name (PII)',
                    phone VARCHAR(64) COMMENT 'Customer contact phone number (PII)',
                    ip_address VARCHAR(64) COMMENT 'Last known signup IPv4 address (PII)',
                    country_code CHAR(2) NOT NULL,
                    segment VARCHAR(64) NOT NULL,
                    created_at DATETIME(6) NOT NULL
                ) COMMENT='Master customer directory (contains PII attributes)';
                """
            )
            await cur.execute(
                """
                CREATE TABLE core.orders (
                    order_id INT PRIMARY KEY,
                    customer_id INT NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    total_amount DECIMAL(12, 2) NOT NULL COMMENT 'Gross order value in order currency',
                    currency CHAR(3) NOT NULL,
                    ordered_at DATETIME(6) NOT NULL,
                    CONSTRAINT fk_orders_customer
                        FOREIGN KEY (customer_id) REFERENCES core.customers(customer_id),
                    CONSTRAINT chk_orders_status CHECK (
                        status IN ('pending', 'paid', 'shipped', 'delivered', 'cancelled', 'refunded')
                    ),
                    CONSTRAINT chk_orders_total CHECK (total_amount >= 0)
                ) COMMENT='Customer purchase orders';
                """
            )
            await cur.execute(
                """
                CREATE TABLE core.order_items (
                    order_item_id INT PRIMARY KEY,
                    order_id INT NOT NULL,
                    product_id INT NOT NULL,
                    quantity INT NOT NULL,
                    unit_price DECIMAL(10, 2) NOT NULL,
                    CONSTRAINT fk_order_items_order
                        FOREIGN KEY (order_id) REFERENCES core.orders(order_id),
                    CONSTRAINT fk_order_items_product
                        FOREIGN KEY (product_id) REFERENCES core.products(product_id),
                    CONSTRAINT chk_order_items_qty CHECK (quantity > 0),
                    CONSTRAINT chk_order_items_price CHECK (unit_price >= 0)
                ) COMMENT='Line-item breakdown for each order';
                """
            )
            await cur.execute(
                """
                CREATE TABLE core.payments (
                    payment_id INT PRIMARY KEY,
                    order_id INT NOT NULL,
                    payment_method VARCHAR(64) NOT NULL,
                    payment_status VARCHAR(32) NOT NULL,
                    amount DECIMAL(12, 2) NOT NULL,
                    paid_at DATETIME(6) NOT NULL,
                    CONSTRAINT fk_payments_order
                        FOREIGN KEY (order_id) REFERENCES core.orders(order_id),
                    CONSTRAINT chk_payments_status CHECK (
                        payment_status IN ('authorized', 'captured', 'failed', 'refunded')
                    ),
                    CONSTRAINT chk_payments_amount CHECK (amount >= 0)
                ) COMMENT='Payment authorization and settlement records';
                """
            )

            categories_rows = [
                (c[0], c[1], c[2], c[3], c[4].replace(tzinfo=None)) for c in dataset.categories
            ]
            products_rows = [
                (p[0], p[1], p[2], p[3], str(p[4]), int(p[5]), p[6].replace(tzinfo=None))
                for p in dataset.products
            ]
            customers_rows = [
                (c[0], c[1], c[2], c[3], c[4], c[5], c[6], c[7].replace(tzinfo=None))
                for c in dataset.customers
            ]
            orders_rows = [
                (o[0], o[1], o[2], str(o[3]), o[4], o[5].replace(tzinfo=None))
                for o in dataset.orders
            ]
            order_items_rows = [
                (oi[0], oi[1], oi[2], oi[3], str(oi[4])) for oi in dataset.order_items
            ]
            payments_rows = [
                (pm[0], pm[1], pm[2], pm[3], str(pm[4]), pm[5].replace(tzinfo=None))
                for pm in dataset.payments
            ]
            raw_events_rows = [
                (
                    e[0],
                    e[1],
                    e[2],
                    e[3],
                    e[4],
                    e[5],
                    e[6].replace(tzinfo=None),
                    e[7].replace(tzinfo=None),
                )
                for e in dataset.raw_events
            ]

            await _mysql_batch_insert(
                cur,
                "INSERT INTO core.categories "
                "(category_id, name, slug, description, created_at) VALUES (%s, %s, %s, %s, %s)",
                categories_rows,
            )
            await _mysql_batch_insert(
                cur,
                "INSERT INTO core.products "
                "(product_id, category_id, sku, name, unit_price, is_active, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                products_rows,
            )
            await _mysql_batch_insert(
                cur,
                "INSERT INTO core.customers "
                "(customer_id, email, full_name, phone, ip_address, country_code, segment, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                customers_rows,
            )
            await _mysql_batch_insert(
                cur,
                "INSERT INTO core.orders "
                "(order_id, customer_id, status, total_amount, currency, ordered_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                orders_rows,
            )
            await _mysql_batch_insert(
                cur,
                "INSERT INTO core.order_items "
                "(order_item_id, order_id, product_id, quantity, unit_price) "
                "VALUES (%s, %s, %s, %s, %s)",
                order_items_rows,
            )
            await _mysql_batch_insert(
                cur,
                "INSERT INTO core.payments "
                "(payment_id, order_id, payment_method, payment_status, amount, paid_at) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                payments_rows,
            )
            await _mysql_batch_insert(
                cur,
                "INSERT INTO raw.raw_orders "
                "(raw_order_id, customer_email, order_status_raw, currency, gross_amount_text, "
                "order_payload, created_at_raw) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                dataset.raw_orders,
            )
            await _mysql_batch_insert(
                cur,
                "INSERT INTO raw.raw_events "
                "(event_id, customer_external_id, event_type, page_url, referrer, payload_json, "
                "event_ts, ingested_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                raw_events_rows,
            )
            await conn.commit()

            await cur.execute(
                """
                CREATE TABLE analytics.dim_customers (
                    customer_id INT PRIMARY KEY,
                    email VARCHAR(255) NOT NULL,
                    country_code CHAR(2) NOT NULL,
                    segment VARCHAR(64) NOT NULL,
                    first_order_at DATETIME(6),
                    lifetime_orders INT NOT NULL,
                    lifetime_spend DECIMAL(12, 2) NOT NULL
                ) COMMENT='Customer dimension enriched with lifetime metrics';
                """
            )
            await cur.execute(
                """
                INSERT INTO analytics.dim_customers
                SELECT
                    c.customer_id,
                    c.email,
                    c.country_code,
                    c.segment,
                    MIN(o.ordered_at) AS first_order_at,
                    COUNT(o.order_id) AS lifetime_orders,
                    COALESCE(
                        SUM(
                            CASE
                                WHEN o.status IN ('paid', 'shipped', 'delivered') THEN o.total_amount
                                ELSE 0
                            END
                        ),
                        0
                    ) AS lifetime_spend
                FROM core.customers c
                LEFT JOIN core.orders o ON o.customer_id = c.customer_id
                GROUP BY c.customer_id, c.email, c.country_code, c.segment;
                """
            )
            await cur.execute(
                """
                CREATE TABLE analytics.fct_orders (
                    order_id INT PRIMARY KEY,
                    customer_id INT NOT NULL,
                    order_date DATE NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    item_count INT NOT NULL,
                    net_revenue DECIMAL(12, 2) NOT NULL
                ) COMMENT='Order fact table with net recognized revenue';
                """
            )
            await cur.execute(
                """
                INSERT INTO analytics.fct_orders
                SELECT
                    o.order_id,
                    o.customer_id,
                    DATE(o.ordered_at) AS order_date,
                    o.status,
                    COALESCE(SUM(oi.quantity), 0) AS item_count,
                    CASE
                        WHEN o.status IN ('paid', 'shipped', 'delivered') THEN o.total_amount
                        ELSE 0
                    END AS net_revenue
                FROM core.orders o
                LEFT JOIN core.order_items oi ON oi.order_id = o.order_id
                GROUP BY o.order_id, o.customer_id, DATE(o.ordered_at), o.status, o.total_amount;
                """
            )
            await cur.execute(
                """
                CREATE TABLE analytics.fact_user_activity (
                    activity_id BIGINT AUTO_INCREMENT PRIMARY KEY,
                    customer_id INT NOT NULL,
                    activity_date DATE NOT NULL,
                    event_type VARCHAR(64) NOT NULL,
                    event_count INT NOT NULL
                );
                """
            )
            await cur.execute(
                """
                INSERT INTO analytics.fact_user_activity (
                    customer_id, activity_date, event_type, event_count
                )
                SELECT
                    CAST(SUBSTRING(e.customer_external_id, 6) AS UNSIGNED) AS customer_id,
                    DATE(e.event_ts) AS activity_date,
                    e.event_type,
                    COUNT(*) AS event_count
                FROM raw.raw_events e
                WHERE e.customer_external_id LIKE 'cust_%'
                GROUP BY 1, 2, 3;
                """
            )
            await cur.execute(
                """
                CREATE VIEW analytics.monthly_active_users AS
                SELECT
                    CAST(DATE_FORMAT(activity_date, '%Y-%m-01') AS DATE) AS activity_month,
                    COUNT(DISTINCT customer_id) AS active_users
                FROM analytics.fact_user_activity
                GROUP BY 1;
                """
            )
            await cur.execute(
                """
                CREATE VIEW analytics.daily_revenue AS
                SELECT
                    order_date,
                    COUNT(*) AS order_count,
                    COALESCE(SUM(net_revenue), 0) AS total_revenue
                FROM analytics.fct_orders
                GROUP BY order_date;
                """
            )
            await cur.execute(
                """
                CREATE VIEW analytics.customer_ltv AS
                SELECT
                    customer_id,
                    email,
                    country_code,
                    segment,
                    lifetime_orders,
                    lifetime_spend
                FROM analytics.dim_customers;
                """
            )
            await conn.commit()

            ro_esc_user = ro_user.replace("'", "''")
            ro_esc_pass = ro_password.replace("'", "''")
            await cur.execute(
                f"CREATE USER IF NOT EXISTS '{ro_esc_user}'@'%' IDENTIFIED BY '{ro_esc_pass}';"
            )
            await cur.execute(
                f"ALTER USER '{ro_esc_user}'@'%' IDENTIFIED BY '{ro_esc_pass}';"
            )
            await cur.execute(
                f"GRANT SELECT, SHOW VIEW ON raw.* TO '{ro_esc_user}'@'%';"
            )
            await cur.execute(
                f"GRANT SELECT, SHOW VIEW ON core.* TO '{ro_esc_user}'@'%';"
            )
            await cur.execute(
                f"GRANT SELECT, SHOW VIEW ON analytics.* TO '{ro_esc_user}'@'%';"
            )
            await cur.execute("FLUSH PRIVILEGES;")
            await conn.commit()
    finally:
        conn.close()


async def main() -> None:
    """Seed both PostgreSQL and MySQL demo databases and print summary counts."""
    t0 = time.perf_counter()
    dataset = generate_dataset()
    print(
        "Generated deterministic dataset: "
        f"categories={len(dataset.categories)}, products={len(dataset.products)}, "
        f"customers={len(dataset.customers)}, orders={len(dataset.orders)}, "
        f"order_items={len(dataset.order_items)}, payments={len(dataset.payments)}, "
        f"raw_orders={len(dataset.raw_orders)}, raw_events={len(dataset.raw_events)}"
    )

    t_pg = time.perf_counter()
    await seed_postgres(dataset)
    print(f"Seeded demo PostgreSQL in {time.perf_counter() - t_pg:.2f}s")

    t_my = time.perf_counter()
    await seed_mysql(dataset)
    print(f"Seeded demo MySQL in {time.perf_counter() - t_my:.2f}s")

    print(f"Total demo seeding completed in {time.perf_counter() - t0:.2f}s")


if __name__ == "__main__":
    asyncio.run(main())
