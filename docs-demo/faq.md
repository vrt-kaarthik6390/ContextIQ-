# Enterprise Intelligence FAQ

## What is the authoritative source for Active Users?

Use the **Approved** 30-day **Active User** glossary definition owned by the Analytics Team and
computed from `analytics.fact_user_activity`. Older 28-day drafts and 2022 archive docs should not
be cited as authoritative.

## Why is Conversion Rate marked provisional?

**Conversion Rate** is currently in `draft` status while funnel attribution rules between
`analytics.fact_user_activity` and `analytics.fct_orders` are finalized.

## What happened to Daily Active Users v1?

**Daily Active Users v1** computed directly over `raw.raw_events` was **deprecated** and
superseded by **Daily Active Users v2** backed by `analytics.fact_user_activity`.
