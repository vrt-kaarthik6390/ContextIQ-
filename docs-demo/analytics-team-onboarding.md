# Analytics Team Onboarding Guide

Owner: Analytics Team

## Core Analytical Datasets

Welcome to the Analytics Team! Our primary warehouse layer lives in the `analytics` schema:

- `analytics.fact_user_activity`: Session-level product activity sourced from `raw.raw_events`.
- `analytics.monthly_active_users`: Canonical view computing monthly distinct active users.
- `analytics.fct_orders`: Order-level revenue and unit economics table built from `core.orders`.
- `analytics.dim_customers`: Customer dimension joined cleanly with order history.

## Multi-Dialect Environment

Production metrics run against PostgreSQL (`demo-postgres`), while transactional operations also
mirror tables in MySQL 8.4 (`demo-mysql`). Always verify dialect compatibility via SQLGlot before
executing read-only analytical queries.
