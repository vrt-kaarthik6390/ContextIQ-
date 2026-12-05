"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ArrowRight, Compass, Database, MessageSquareText, Scale } from "lucide-react";
import { useAuth } from "@/components/providers/AuthProvider";
import { Badge, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import { getSystemHealth } from "@/services/health";
import type { DatabaseHealthResponse, HealthResponse } from "@/services/types";

export default function HomeStatusPage() {
  const { user } = useAuth();
  const [loading, setLoading] = useState(true);
  const [backend, setBackend] = useState<HealthResponse | null>(null);
  const [database, setDatabase] = useState<DatabaseHealthResponse | null>(null);
  const [requestId, setRequestId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const loadHealth = async () => {
    setLoading(true);
    const snap = await getSystemHealth();
    setBackend(snap.backend);
    setDatabase(snap.database);
    setRequestId(snap.requestId);
    setError(snap.error);
    setLoading(false);
  };

  useEffect(() => {
    let active = true;
    void getSystemHealth().then((snap) => {
      if (!active) return;
      setBackend(snap.backend);
      setDatabase(snap.database);
      setRequestId(snap.requestId);
      setError(snap.error);
      setLoading(false);
    });
    return () => {
      active = false;
    };
  }, []);

  return (
    <div className="mx-auto max-w-5xl space-y-6 p-6 md:p-10">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">ContextIQ Platform</h1>
          <p className="mt-1 text-sm text-[var(--text-muted)]">
            Evidence-grounded enterprise intelligence across databases, catalogs, and MCP.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {user ? (
            <Link
              href="/chat"
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-sm font-medium text-white hover:bg-sky-500"
            >
              Open Chat <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Link>
          ) : (
            <Link
              href="/login"
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-sm font-medium text-white hover:bg-sky-500"
            >
              Sign In <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Link>
          )}
        </div>
      </header>

      {error ? <ErrorBanner message={error} onRetry={() => void loadHealth()} /> : null}
      {loading ? (
        <LoadingState label="Checking backend and PostgreSQL health..." />
      ) : (
        <section className="grid gap-4 sm:grid-cols-2">
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium text-[var(--text-secondary)]">Backend API</h2>
              <Badge tone={backend?.status === "ok" ? "success" : "danger"}>
                {backend?.status === "ok" ? "Healthy" : "Unavailable"}
              </Badge>
            </div>
            <dl className="mt-4 space-y-2 text-sm">
              <div className="flex justify-between">
                <dt className="text-[var(--text-muted)]">Service</dt>
                <dd className="font-mono text-xs">{backend?.service ?? "—"}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-[var(--text-muted)]">Environment</dt>
                <dd>{backend?.environment ?? "—"}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-[var(--text-muted)]">Version</dt>
                <dd className="font-mono text-xs">{backend?.version ?? "—"}</dd>
              </div>
            </dl>
          </div>

          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium text-[var(--text-secondary)]">PostgreSQL CECG</h2>
              <Badge tone={database?.status === "ok" ? "success" : "danger"}>
                {database?.database === "connected" ? "Connected" : "Unreachable"}
              </Badge>
            </div>
            <dl className="mt-4 space-y-2 text-sm">
              <div className="flex justify-between">
                <dt className="text-[var(--text-muted)]">Latency</dt>
                <dd className="font-mono text-xs">
                  {database ? `${database.latency_ms.toFixed(2)} ms` : "—"}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-[var(--text-muted)]">Request ID</dt>
                <dd className="max-w-[180px] truncate font-mono text-xs">{requestId ?? "—"}</dd>
              </div>
            </dl>
          </div>
        </section>
      )}

      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {[
          {
            href: "/chat",
            title: "Intelligence Chat",
            desc: "SSE streaming Q&A with confidence meters, SQL viewer, and citations.",
            icon: MessageSquareText,
          },
          {
            href: "/explore",
            title: "Catalog Explorer",
            desc: "Search CECG datasets, metrics, columns, freshness, and React Flow lineage.",
            icon: Compass,
          },
          {
            href: "/connections",
            title: "Connections",
            desc: "Manage databases, metadata catalogs, MCP servers, and sync runs.",
            icon: Database,
          },
          {
            href: "/governance",
            title: "Governance",
            desc: "Metrics, glossary definitions, approval workflow, and conflict resolution.",
            icon: Scale,
          },
        ].map((card) => {
          const Icon = card.icon;
          return (
            <Link
              key={card.href}
              href={card.href}
              className="group rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 transition hover:border-[var(--accent)]"
            >
              <Icon className="h-5 w-5 text-[var(--accent)]" aria-hidden="true" />
              <h3 className="mt-3 text-sm font-semibold group-hover:text-[var(--accent)]">
                {card.title}
              </h3>
              <p className="mt-1 text-xs text-[var(--text-muted)]">{card.desc}</p>
            </Link>
          );
        })}
      </section>
    </div>
  );
}
