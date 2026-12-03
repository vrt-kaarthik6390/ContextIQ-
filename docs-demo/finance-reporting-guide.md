# Finance Reporting Guide: Gross vs Net Revenue

Owner: Finance Team

## Why Two Revenue Definitions Exist

Two approved definitions currently share the name **Revenue** across departments:

1. **Revenue (Net)** — Owned by `Finance Team`, computed from `analytics.fct_orders` after
   subtracting discounts and refunds. Used for GAAP board reporting and **Average Order Value**.
2. **Revenue (Gross)** — Owned by `Sales Ops`, computed from `core.orders` gross order totals prior
   to refunds or promotional adjustments. Used for top-line bookings tracking.

## Guidance for Analysts

Because both metrics are marked `approved` without supersession, ContextIQ flags an **OPEN**
conflict on unqualified queries asking for "Revenue". Always clarify whether **Net Revenue** or
**Gross Revenue** is intended before finalizing executive numbers.
