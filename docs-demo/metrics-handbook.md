# Enterprise Metrics Handbook

Owner: Data Governance & Analytics Team  
Last Reviewed: 2026-11

## Monthly Active Users

**Monthly Active Users** (MAU) measures the number of distinct authenticated customers who
complete at least one qualifying session in a calendar month.

- **Status:** Approved
- **Canonical Source:** `analytics.fact_user_activity` (`analytics.monthly_active_users` view)
- **Active User Definition:** An **Active User** is a distinct customer with >= 1 qualifying
  session in the trailing 30 days.
- **Formula:** `COUNT(DISTINCT customer_id)` over active sessions in the calendar month.

## Revenue

Recognized **Revenue (Net)** is the official Finance definition for financial reporting.

- **Canonical Source:** `analytics.fct_orders`
- **Formula:** `SUM(order_total - discount_amount - refund_amount)`

## Average Order Value

**Average Order Value** (AOV) is the mean net revenue per completed order.

- **Canonical Source:** `analytics.fct_orders`
- **Formula:** `SUM(net_amount) / COUNT(DISTINCT order_id)`
