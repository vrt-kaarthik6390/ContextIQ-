"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, RefreshCw } from "lucide-react";
import { useAuth } from "@/components/providers/AuthProvider";
import { Badge, EmptyState, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import {
  detectConflicts,
  listConflicts,
  listGlossaryTerms,
  listMetrics,
  listPolicies,
  resolveConflict,
  transitionMetricStatus,
} from "@/services/governance";
import type {
  ConflictResponse,
  GlossaryTermResponse,
  MetricResponse,
  PolicyResponse,
} from "@/services/types";

export default function GovernancePage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const canDetect = user?.role === "admin" || user?.role === "analyst";

  const [tab, setTab] = useState<"conflicts" | "metrics" | "glossary" | "policies">("conflicts");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const [conflicts, setConflicts] = useState<ConflictResponse[]>([]);
  const [metrics, setMetrics] = useState<MetricResponse[]>([]);
  const [glossary, setGlossary] = useState<GlossaryTermResponse[]>([]);
  const [policies, setPolicies] = useState<PolicyResponse[]>([]);

  const loadAll = async () => {
    setLoading(true);
    setError(null);
    try {
      const [c, m, g, p] = await Promise.all([
        listConflicts(),
        listMetrics(),
        listGlossaryTerms(),
        listPolicies(),
      ]);
      setConflicts(c);
      setMetrics(m);
      setGlossary(g);
      setPolicies(p);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load governance data");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!user) return;
    let active = true;
    void Promise.all([
      listConflicts(),
      listMetrics(),
      listGlossaryTerms(),
      listPolicies(),
    ])
      .then(([c, m, g, pList]) => {
        if (!active) return;
        setConflicts(c);
        setMetrics(m);
        setGlossary(g);
        setPolicies(pList);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load governance data");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [user]);

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-4">
        <div>
          <h1 className="text-xl font-semibold">Business Semantics & Governance</h1>
          <p className="text-xs text-[var(--text-muted)]">
            Authoritative metrics, glossary terms, sensitivity policies, and conflict resolution.
          </p>
        </div>
        {canDetect ? (
          <button
            type="button"
            onClick={() =>
              void detectConflicts()
                .then((list) => {
                  setMsg(`Conflict scan finished: ${list.length} conflict(s) found.`);
                  return loadAll();
                })
                .catch((e) => setError(e instanceof Error ? e.message : "Detection failed"))
            }
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-2 text-xs font-semibold text-white hover:bg-sky-500"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            Run Conflict Detection
          </button>
        ) : null}
      </header>

      {error ? <ErrorBanner message={error} onRetry={() => void loadAll()} /> : null}
      {msg ? (
        <div className="flex items-center gap-2 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-700 dark:text-emerald-200">
          <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{msg}</span>
        </div>
      ) : null}

      <div className="flex flex-wrap gap-2 border-b border-[var(--border-subtle)] pb-2">
        {[
          { key: "conflicts", label: `Conflicts (${conflicts.length})` },
          { key: "metrics", label: `Metrics (${metrics.length})` },
          { key: "glossary", label: `Glossary (${glossary.length})` },
          { key: "policies", label: `Policies (${policies.length})` },
        ].map((t) => (
          <button
            key={t.key}
            type="button"
            onClick={() => setTab(t.key as typeof tab)}
            className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
              tab === t.key
                ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                : "text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {loading ? (
        <LoadingState label="Loading governance artifacts..." />
      ) : tab === "conflicts" ? (
        conflicts.length === 0 ? (
          <EmptyState
            title="No conflicts recorded"
            description="Run conflict detection to scan metrics, glossary terms, owners, and freshness."
          />
        ) : (
          <div className="space-y-4">
            {conflicts.map((c) => {
              const objs = (c.involved_objects ?? []) as Array<Record<string, unknown>>;
              return (
                <div
                  key={c.id}
                  className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <AlertTriangle className="h-4 w-4 text-amber-500" aria-hidden="true" />
                      <span className="font-semibold">{c.conflict_key}</span>
                      <Badge tone="orange">{c.conflict_type}</Badge>
                      <Badge tone={c.status === "open" ? "danger" : "success"}>{c.status}</Badge>
                    </div>
                    {isAdmin && c.status === "open" ? (
                      <button
                        type="button"
                        onClick={() =>
                          void resolveConflict(
                            c.id,
                            objs[0]?.id ? String(objs[0].id) : null,
                            "Accepted via UI",
                            user?.username || "admin"
                          )
                            .then(() => {
                              setMsg(`Resolved '${c.conflict_key}'.`);
                              return loadAll();
                            })
                            .catch((e) => setError(e instanceof Error ? e.message : "Resolve failed"))
                        }
                        className="rounded-lg bg-emerald-600 px-3 py-1 font-medium text-white hover:bg-emerald-500"
                      >
                        Accept Primary & Resolve
                      </button>
                    ) : null}
                  </div>

                  {c.suggested_resolution ? (
                    <p className="text-[var(--text-secondary)]">{c.suggested_resolution}</p>
                  ) : null}

                  {objs.length > 0 ? (
                    <div className="grid gap-3 md:grid-cols-2">
                      {objs.map((obj, idx) => (
                        <div
                          key={idx}
                          className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] p-3"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-semibold">
                              {String(obj.name || obj.display_name || `Option ${idx + 1}`)}
                            </span>
                            {obj.status ? <Badge tone="neutral">{String(obj.status)}</Badge> : null}
                          </div>
                          <p className="mt-1 text-[var(--text-muted)]">
                            {String(
                              obj.formula_text || obj.formula || obj.definition || obj.description || ""
                            )}
                          </p>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        )
      ) : tab === "metrics" ? (
        <div className="grid gap-4 md:grid-cols-2">
          {metrics.map((m) => (
            <div
              key={m.id}
              className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">{m.display_name}</h3>
                <Badge
                  tone={
                    m.status === "approved"
                      ? "success"
                      : m.status === "deprecated"
                        ? "danger"
                        : "warning"
                  }
                >
                  {m.status}
                </Badge>
              </div>
              <p className="text-[var(--text-secondary)]">{m.formula_text}</p>
              {m.sql_expression ? (
                <pre className="overflow-x-auto rounded-lg bg-[var(--bg-app)] p-2 font-mono text-[11px]">
                  {m.sql_expression}
                </pre>
              ) : null}
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--text-muted)]">
                <span>
                  Domain: {m.domain || "—"} • Grain: {m.grain || "—"}
                </span>
                {isAdmin && m.status !== "approved" ? (
                  <button
                    type="button"
                    onClick={() =>
                      void transitionMetricStatus(m.id, "approved", user?.username || "admin")
                        .then(() => {
                          setMsg(`Approved metric '${m.display_name}'.`);
                          return loadAll();
                        })
                        .catch((e) => setError(e instanceof Error ? e.message : "Approval failed"))
                    }
                    className="rounded-lg bg-emerald-600 px-2.5 py-1 font-medium text-white hover:bg-emerald-500"
                  >
                    Approve
                  </button>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : tab === "glossary" ? (
        <div className="grid gap-4 md:grid-cols-2">
          {glossary.map((g) => (
            <div
              key={g.id}
              className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">{g.name}</h3>
                <Badge tone={g.status === "approved" ? "success" : "warning"}>{g.status}</Badge>
              </div>
              <p className="text-[var(--text-secondary)]">{g.description}</p>
              {(g.synonyms ?? []).length > 0 ? (
                <div className="flex flex-wrap gap-1">
                  {(g.synonyms ?? []).map((s) => (
                    <Badge key={s} tone="neutral">
                      {s}
                    </Badge>
                  ))}
                </div>
              ) : null}
            </div>
          ))}
        </div>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {policies.map((p) => (
            <div
              key={p.id}
              className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-semibold">{p.name}</h3>
                <Badge tone="warning">{p.sensitivity_class}</Badge>
              </div>
              <p className="text-[var(--text-secondary)]">{p.rule_text}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
