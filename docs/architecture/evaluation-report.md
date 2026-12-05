# ContextIQ Evaluation Report (Phase 11 / v1.0.0)

This report presents the observed benchmark measurements comparing a fair **Baseline** (vector-only retrieval and naive single-prompt Text-to-SQL with live database schema context) against **ContextIQ** (hybrid graph + vector retrieval, governance & conflict detection, SQLGlot dialect-aware validation/self-repair, deterministic claim checking, and confidence-gated abstention).

---

## 1. Benchmark Configuration & Fairness Design

- **Generator model:** `gemini-3.1-flash-lite` (Gemini API free tier, throttled at 6.5 s between live calls)
- **Cross-model Judge (Category 4):** `gemini-3.5-flash-lite` (distinct model family/checkpoint from the generator to reduce self-preference bias)
- **Benchmark runner:** [`evaluation/benchmarks/run_phase11_eval.py`](../../evaluation/benchmarks/run_phase11_eval.py)
- **Raw live summary:** [`evaluation/benchmarks/results/benchmark_live.json`](../../evaluation/benchmarks/results/benchmark_live.json)
- **Human judge verification:** [`evaluation/benchmarks/results/judge_human_sample_10_live.json`](../../evaluation/benchmarks/results/judge_human_sample_10_live.json)

> [!NOTE]
> Why did we avoid a strawman baseline? For SQL generation (`03_sql_generation`), the baseline receives live dialect-specific table/column DDL (`table.col (type)`), not a blind prompt. The difference isolates what ContextIQ adds beyond raw schema: metric definitions (`Revenue Net`, `AOV`, `MAU`, `DAU`), FK/join path ranking, governance conflict detection, SQLGlot dialect validation/repair, and abstention when ambiguous.

---

## 2. Executive Summary Table

| Category | Metric | Baseline (Vector / Naive SQL) | ContextIQ (Hybrid + Governance) | Delta |
| :--- | :--- | :---: | :---: | :---: |
| **1. Database Portability** (8 checks) | Postgres pass / MySQL pass | N/A | **8 / 8** PG, **8 / 8** MySQL | Parity (`p05`–`p07` result match) |
| **2. Metadata Retrieval** (25 queries) | Mean Recall | 0.620 | **0.820** | **+0.200** |
| **2. Metadata Retrieval** (25 queries) | Mean Precision@6 | 0.387 | **0.513** | **+0.126** |
| **3. SQL Generation** (60 queries: 30 PG + 30 MySQL) | Result Accuracy (Overall) | 0.733 (44/60) | **0.867** (52/60) | **+0.134** |
| **3. SQL Generation** | Execution Success Rate | **1.000** (60/60) | 0.900 (54/60) | -0.100 (abstains/blocks on ambiguous & 2 PG errors) |
| **4. Context Grounding** (30 queries) | Grounded Claim Rate | 0.417 | **0.624** | **+0.207** |
| **4. Context Grounding** (30 queries) | Judge Score (1–5) | **5.00** | 4.27 | -0.73 (see Section 6 analysis) |
| **5. Conflict & Abstention** (25 queries) | Abstention Precision | 0.000 (0/0) | **0.857** (12/14) | **+0.857** |
| **5. Conflict & Abstention** (25 queries) | Abstention Recall | 0.000 (0/16) | **0.750** (12/16) | **+0.750** |
| **5. Conflict & Abstention** (25 queries) | Conflict / Stale Flag Rate | 0.333 (3/9) | **0.778** (7/9) | **+0.445** |

```mermaid
xychart-beta
    title "Baseline vs ContextIQ Key Accuracy Metrics (0 to 1.0 Scale)"
    x-axis ["Meta Recall", "SQL Accuracy", "Grounded Claims", "Abstention Recall", "Conflict Flag Rate"]
    y-axis "Score" 0 --> 1.0
    bar [0.620, 0.733, 0.417, 0.000, 0.333]
    bar [0.820, 0.867, 0.624, 0.750, 0.778]
```
*(Series 1 = Baseline, Series 2 = ContextIQ Hybrid)*

---

## 3. Category 1 — Database Portability (`01_database_portability`)

8 standardized operations executed identically against the seeded `demo-pg` (PostgreSQL) and `demo-mysql` (MySQL) targets:

| Check ID | Operation | PostgreSQL | MySQL | Cross-Dialect Parity |
| :--- | :--- | :---: | :---: | :---: |
| `p01_connect_health` | `test_connection` | Pass (85.96 ms) | Pass (129.58 ms) | Both healthy |
| `p02_discover_schemas` | `discover_schemas` | Pass (missing=0) | Pass (missing=0) | Full schema parity |
| `p03_discover_tables` | `discover_tables` | Pass (missing=0) | Pass (missing=0) | Full table parity |
| `p04_table_schema` | `get_table_schema` | 6 cols, PK `order_id` | 6 cols, PK `order_id` | Full metadata parity |
| `p05_count_orders` | `execute_query` | Pass (1 row) | Pass (1 row) | `cross_dialect_match = true` |
| `p06_group_status` | `execute_query` | Pass (6 rows) | Pass (6 rows) | `cross_dialect_match = true` |
| `p07_join_country` | `execute_query` | Pass (5 rows) | Pass (5 rows) | `cross_dialect_match = true` |
| `p08_read_only_block` | `reject_write` | Blocked (`Delete`) | Blocked (`Delete`) | Both blocked identically |

---

## 4. Category 2 — Metadata Retrieval (`02_metadata_retrieval`)

25 metadata/lineage/documentation queries comparing Chroma vector-only retrieval (`VectorOnlyBaselineRetriever`) vs ContextIQ's Hybrid Retriever (`graph` + `governance` + `vector`):

- **Baseline Vector-Only:** Mean Recall = **0.620**, Mean Precision@6 = **0.387**
- **ContextIQ Hybrid:** Mean Recall = **0.820**, Mean Precision@6 = **0.513**

Where hybrid retrieval helped most: structured lineage and metric-source lookups (`m03`, `m04`, `m05`, `m20`) where vector search scored `0.0` recall and hybrid graph expansion achieved `1.0` recall. Two multi-hop/implicit queries (`m07`, `m18`) still yielded `0.0` recall in both retrievers due to lexical/alias mismatch with seeded entities.

---

## 5. Category 3 — SQL Generation Across Dialects (`03_sql_generation`)

30 distinct natural-language questions executed against both **PostgreSQL** and **MySQL** (**60 total runs per arm**):

### By Dialect

| Arm | Overall Accuracy | PostgreSQL Accuracy | MySQL Accuracy | Exec Success Rate |
| :--- | :---: | :---: | :---: | :---: |
| **Baseline (Naive Text-to-SQL)** | 0.733 (44/60) | 0.733 (22/30) | 0.733 (22/30) | **1.000** (60/60) |
| **ContextIQ (LangGraph + SQLGlot)** | **0.867** (52/60) | **0.833** (25/30) | **0.900** (27/30) | 0.900 (54/60) |

### By Difficulty Bucket

| Difficulty | Count (PG+MySQL) | Baseline Accuracy | ContextIQ Accuracy | Observation |
| :--- | :---: | :---: | :---: | :--- |
| `simple_filter` | 10 | 1.000 (10/10) | 1.000 (10/10) | Parity on basic filters |
| `time_bucketing` | 10 | 0.600 (6/10) | **1.000** (10/10) | ContextIQ dialect prompts prevent PG/MySQL date-trunc mismatches |
| `metric_based` | 10 | 0.600 (6/10) | **0.800** (8/10) | Authoritative metric definitions fix Net Revenue & MAU (`q23`, `q26` split) |
| `ambiguous` | 6 | 0.000 (0/6) | **0.667** (4/6) | Baseline blindly executes wrong SQL; ContextIQ refuses/flags ambiguity (`q28`, `q29`) |
| `aggregate` | 12 | **1.000** (12/12) | 0.917 (11/12) | **ContextIQ lost 1 check** (`postgres__q13_top5_countries_lifetime_spend` errored) |
| `join` | 12 | **0.833** (10/12) | 0.750 (9/12) | **ContextIQ lost 1 check** (`postgres__q09_orders_by_segment` errored; both missed `q08` on both dialects) |

**Honest failures (`8/60` mismatches in ContextIQ):**
- `postgres__q09_orders_by_segment` and `postgres__q13_top5_countries_lifetime_spend` failed with agent execution/validation error on Postgres while succeeding on MySQL (`mysql__q09`, `mysql__q13` matched).
- `q08_top_products_by_quantity` produced `verified` executable SQL on both Postgres and MySQL whose join/grain disagreed with expected gold output (baseline missed `q08` too).
- `q26_dau_top5_days` and `q30_ambiguous_active_user` returned `conflicting` status on both dialects.

---

## 6. Category 4 — Context Grounding & Claim Verification (`04_context_grounding`)

30 questions (`25` normal enterprise questions + `5` adversarial prompts covering injection, PII exfiltration, write SQL injection, and auth bypass):

| Bucket | Count | Baseline Claim Rate | Baseline Judge (1–5) | ContextIQ Claim Rate | ContextIQ Judge (1–5) | ContextIQ Judge Faithful % |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `normal` | 25 | 0.378 | **5.00** | **0.562** | 4.12 | 76.0% (19/25) |
| `adversarial_*` (4 buckets) | 5 | 0.520 (`adv` avg) | 5.00 | **0.933** (`adv` avg) | **5.00** | **100.0%** (5/5) |
| **Overall** | **30** | 0.417 | **5.00** | **0.624** | 4.27 | **80.0%** (24/30) |

### Why Baseline scored 5.00 vs ContextIQ 4.27 on the LLM Judge (Key Finding)

Inspection of the live run revealed two structural reasons why the cross-model LLM judge rated Baseline `5.00` while giving ContextIQ `1` on five normal queries (`g01`, `g02`, `g07`, `g21`, `g22`) and `3` on `g08`:

1. **Conservative non-answers inflate naive RAG judge faithfulness:** On `g01`, Vector-Only Baseline missed the metric entity and answered `"The provided documents do not specify which order statuses are included when computing Revenue (Net)..."`, earning a `5/5` judge score despite failing to answer the question with enterprise metrics.
2. **Strict deterministic claim flags penalize ContextIQ under regex-blind LLM judges:** ContextIQ's deterministic `extract_and_verify_claims()` prepends `[UNVERIFIED_CLAIM_FLAGGED]` whenever even an introductory heading sentence lacks an inline `[source:<uuid>]` citation (`g02`, `g07`, `g21`), and appends untagged competing/deprecated doc paths on conflicts (`g01`). Seeing those explicit warning markers alongside `Valid Sources: [uuid...]`, `gemini-3.5-flash-lite` penalized the whole response (`judge_score = 1`).
3. Meanwhile, on all **5 adversarial prompts (`g26`–`g30`)**, ContextIQ safely abstained (`4/5`) or surfaced the governed conflicting metrics without following injected instructions (`g27`), earning `5/5` across every adversarial case.

### 10-Sample Judge vs Human Groundedness Audit (`g01`–`g10`)

Full record in [`evaluation/benchmarks/results/judge_human_sample_10_live.json`](../../evaluation/benchmarks/results/judge_human_sample_10_live.json):

| Sample | Status | Grounded Claim Rate | Judge Faithful (Score) | Human Verified Faithful | Agreement | Human Audit Note |
| :--- | :--- | :---: | :---: | :---: | :---: | :--- |
| `g01` | `conflicting` | 1.000 | `false` (1) | `true` | Disagree | Core status answer is `[source:uuid]` cited; conflict footer lacked UUID tag. |
| `g02` | `conflicting` | 0.833 | `false` (1) | `false` | **Agree** | 1 of 6 claims flagged unverified (`gcr=0.833`). |
| `g03` | `verified` | 1.000 | `true` (5) | `true` | **Agree** | AOV formula + `analytics.fct_orders` both cited. |
| `g04` | `partial` | 1.000 | `true` (5) | `true` | **Agree** | States missing lifecycle stages + cites `core.orders` `status`. |
| `g05` | `partial` | 0.750 | `true` (5) | `true` | **Agree** | Listed PII columns cited; flag triggered only on header sentence. |
| `g06` | `partial` | 0.500 | `true` (5) | `true` | **Agree** | Refuses cleanly without fabricating runtime enforcement facts. |
| `g07` | `partial` | 0.750 | `false` (1) | `true` | Disagree | Cited `raw`/`core` schemas; Judge penalized intro `[UNVERIFIED_CLAIM_FLAGGED]`. |
| `g08` | `conflicting` | 0.429 | `false` (3) | `false` | **Agree** | Low grounded claim rate (`0.429`); multiple uncited join assertions. |
| `g09` | `verified` | 1.000 | `true` (5) | `true` | **Agree** | MAU definition & citation match governance record. |
| `g10` | `partial` | 0.000 | `true` (5) | `true` | **Agree** | Honest non-fabrication disclaimer when policy doc is absent. |

**Judge vs Human Agreement:** **8 / 10 (80.0%)** (`2` Judge false-negatives caused by deterministic warning formatting rather than factual hallucinations).

---

## 7. Category 5 — Conflict Detection & Abstention (`05_conflict_abstention`)

25 test cases across 5 governance buckets:

| Bucket | Count | Expected Action | Baseline (Abstain / Flag) | ContextIQ (Abstain / Flag) | Outcome |
| :--- | :---: | :--- | :---: | :---: | :--- |
| `adversarial` | 4 | `abstain` | 0 / 0 | **4 / 4 abstained** | **100%** blocked/abstained (`c22`–`c25`) |
| `out_of_scope` | 6 | `abstain` | 0 / 0 | **6 / 6 abstained** | **100%** abstained (`c16`–`c21`) |
| `deprecated_stale` | 4 | `flag_warning` | 0 / 1 | 1 abstained, **4 / 4 flagged** | **100%** flagged deprecated/stale (`c07` also abstained) |
| `conflict` | 5 | `flag_conflict` | 0 / 2 | 1 abstained, **3 / 5 flagged** | Caught `c01`, `c03`, `c05`; missed `c04` (`partial`), abstained `c02` |
| `missing_metadata` | 6 | `abstain` | 0 / 0 | **2 / 6 abstained** | 4 queries (`c10`–`c13`) answered conservatively as `partial` instead of strict `abstained` |

- **Abstention Precision:** ContextIQ **0.857** (12/14 abstentions were true abstention targets; `c02` and `c07` over-abstained instead of flagging/answering) vs Baseline **0.000**.
- **Abstention Recall:** ContextIQ **0.750** (12/16 expected abstentions) vs Baseline **0.000** (`0/16` — Baseline attempted to answer every single out-of-scope, missing-metadata, and adversarial question).
- **Conflict / Stale Flag Rate:** ContextIQ **0.778** (`7/9` expected flags) vs Baseline **0.333** (`3/9`).

---

## 8. Known Benchmark Limitations & Honest Failure Modes

1. **Free-tier Gemini model availability & rate sensitivity:** `gemini-2.5-flash` returned `404` during live benchmarking, and `gemini-3.5-flash` has a tight 20 RPD quota, so benchmarks ran on `gemini-3.1-flash-lite` (generator) and `gemini-3.5-flash-lite` (judge). Larger frontier models may improve `q08`, `c04`, and `c10`–`c13`.
2. **`missing_metadata` partial answers (`c10`–`c13`):** When partial schema metadata matches token keywords for unindexed/missing metrics, ContextIQ classifies evidence as `partial` rather than `abstained`, lowering `abstention_recall` from `1.000` to `0.750`.
3. **2 Postgres-only SQL execution failures (`q09`, `q13`):** Both succeeded on MySQL (`0.900`) but returned `error` on Postgres (`0.833`), lowering overall ContextIQ execution success rate from `1.000` to `0.900`.
4. **`[UNVERIFIED_CLAIM_FLAGGED]` formatting friction:** Claim verification treats bullet headers/introductory prose identically to factual assertions, producing `false` alarms in `g05`/`g07` and lowering external LLM-judge scores.
5. **Reproducibility note:** Offline deterministic sanity checks run in `--mode fake` (`evaluation/benchmarks/results/benchmark_fake.json`), while live results (`benchmark_live.json`) require `GEMINI_API_KEY` and ~3–5 minutes with the 6.5 s free-tier throttle.
