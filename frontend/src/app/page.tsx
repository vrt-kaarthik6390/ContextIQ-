"use client";

import { useEffect, useState } from "react";

interface BackendHealth {
  status: "ok";
  service: string;
  version: string;
  environment: string;
}

interface DatabaseHealth {
  status: "ok" | "error";
  database: "connected" | "unreachable";
  latency_ms: number;
  detail?: string | null;
}

interface HealthSnapshot {
  backendOk: boolean;
  backend: BackendHealth | null;
  backendError: string | null;
  database: DatabaseHealth | null;
  databaseError: string | null;
  checkedAt: string | null;
  requestId: string | null;
}

const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"
).replace(/\/+$/, "");

async function fetchHealthSnapshot(): Promise<HealthSnapshot> {
  let backendOk = false;
  let backend: BackendHealth | null = null;
  let backendError: string | null = null;
  let database: DatabaseHealth | null = null;
  let databaseError: string | null = null;
  let requestId: string | null = null;

  try {
    const healthRes = await fetch(`${API_BASE_URL}/health`, {
      cache: "no-store",
    });
    requestId = healthRes.headers.get("x-request-id");
    if (!healthRes.ok) {
      backendError = `Backend responded with HTTP ${healthRes.status}`;
    } else {
      backend = (await healthRes.json()) as BackendHealth;
      backendOk = backend.status === "ok";
    }
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : "Network request failed";
    backendError = `Unable to reach backend at ${API_BASE_URL} (${message})`;
  }

  if (backendOk) {
    try {
      const dbRes = await fetch(`${API_BASE_URL}/health/db`, {
        cache: "no-store",
      });
      requestId = dbRes.headers.get("x-request-id") ?? requestId;
      const dbPayload = (await dbRes.json()) as DatabaseHealth;
      database = dbPayload;
      if (!dbRes.ok || dbPayload.status !== "ok") {
        databaseError =
          dbPayload.detail ?? `Database check failed (HTTP ${dbRes.status})`;
      }
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : "Request failed";
      databaseError = `Database health check failed (${message})`;
    }
  } else {
    databaseError = "Skipped because backend is unreachable";
  }

  return {
    backendOk,
    backend,
    backendError,
    database,
    databaseError,
    checkedAt: new Date().toLocaleTimeString(),
    requestId,
  };
}

export default function HomePage() {
  const [snapshot, setSnapshot] = useState<HealthSnapshot>({
    backendOk: false,
    backend: null,
    backendError: null,
    database: null,
    databaseError: null,
    checkedAt: null,
    requestId: null,
  });
  const [loading, setLoading] = useState<boolean>(true);

  useEffect(() => {
    let active = true;
    void fetchHealthSnapshot().then((next) => {
      if (active) {
        setSnapshot(next);
        setLoading(false);
      }
    });
    return () => {
      active = false;
    };
  }, []);

  async function handleRefresh(): Promise<void> {
    setLoading(true);
    const next = await fetchHealthSnapshot();
    setSnapshot(next);
    setLoading(false);
  }

  const hasSystemError = Boolean(snapshot.backendError || snapshot.databaseError);

  return (
    <main className="flex-1 flex items-center justify-center px-6 py-12">
      <div className="w-full max-w-2xl space-y-6">
        <header className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="text-xs font-semibold uppercase tracking-widest text-sky-400">
              Phase 0 · Foundation Status
            </p>
            <h1 className="text-3xl font-bold tracking-tight text-white">
              ContextIQ
            </h1>
            <p className="text-sm text-slate-400">
              Universal Context-Aware Enterprise Intelligence Platform
            </p>
          </div>
          <button
            type="button"
            onClick={() => void handleRefresh()}
            disabled={loading}
            className="inline-flex items-center justify-center rounded-lg border border-slate-700 bg-slate-900 px-4 py-2 text-sm font-medium text-slate-100 transition hover:border-sky-500 hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {loading ? "Checking..." : "Refresh Status"}
          </button>
        </header>

        {!loading && hasSystemError && (
          <div
            role="alert"
            className="rounded-xl border border-rose-500/40 bg-rose-950/40 px-4 py-3 text-sm text-rose-200"
          >
            <p className="font-semibold text-rose-100">System Health Error</p>
            <p className="mt-1">
              {snapshot.backendError ?? snapshot.databaseError}
            </p>
          </div>
        )}

        <section className="grid gap-4 sm:grid-cols-2">
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium text-slate-300">
                Backend API
              </h2>
              <span
                className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                  loading
                    ? "bg-slate-800 text-slate-300"
                    : snapshot.backendOk
                      ? "bg-emerald-500/15 text-emerald-300"
                      : "bg-rose-500/15 text-rose-300"
                }`}
              >
                {loading
                  ? "Checking"
                  : snapshot.backendOk
                    ? "Healthy"
                    : "Down"}
              </span>
            </div>
            <dl className="mt-4 space-y-2 text-sm">
              <div className="flex justify-between">
                <dt className="text-slate-400">Endpoint</dt>
                <dd className="font-mono text-xs text-slate-200">
                  {API_BASE_URL}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-slate-400">Environment</dt>
                <dd className="text-slate-200">
                  {snapshot.backend?.environment ?? "—"}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-slate-400">Version</dt>
                <dd className="font-mono text-xs text-slate-200">
                  {snapshot.backend?.version ?? "—"}
                </dd>
              </div>
            </dl>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium text-slate-300">
                PostgreSQL Database
              </h2>
              <span
                className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ${
                  loading
                    ? "bg-slate-800 text-slate-300"
                    : snapshot.database?.status === "ok"
                      ? "bg-emerald-500/15 text-emerald-300"
                      : "bg-rose-500/15 text-rose-300"
                }`}
              >
                {loading
                  ? "Checking"
                  : snapshot.database?.database === "connected"
                    ? "Connected"
                    : snapshot.database?.database === "unreachable"
                      ? "Unreachable"
                      : "Unavailable"}
              </span>
            </div>
            <dl className="mt-4 space-y-2 text-sm">
              <div className="flex justify-between">
                <dt className="text-slate-400">Latency</dt>
                <dd className="font-mono text-xs text-slate-200">
                  {snapshot.database
                    ? `${snapshot.database.latency_ms.toFixed(2)} ms`
                    : "—"}
                </dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-slate-400">Last Check</dt>
                <dd className="text-slate-200">{snapshot.checkedAt ?? "—"}</dd>
              </div>
              <div className="flex justify-between">
                <dt className="text-slate-400">Request ID</dt>
                <dd className="max-w-[160px] truncate font-mono text-xs text-slate-200">
                  {snapshot.requestId ?? "—"}
                </dd>
              </div>
            </dl>
          </div>
        </section>
      </div>
    </main>
  );
}
