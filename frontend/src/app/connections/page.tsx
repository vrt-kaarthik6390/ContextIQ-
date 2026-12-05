"use client";

import { useEffect, useState, type FormEvent } from "react";
import { CheckCircle2, Database, Plus, RefreshCw, Search, Server, Trash2, Wrench } from "lucide-react";
import { useAuth } from "@/components/providers/AuthProvider";
import { Badge, EmptyState, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import {
  createDataSource,
  createMcpServer,
  createMetadataProvider,
  deleteDataSource,
  deleteMcpServer,
  deleteMetadataProvider,
  getFreshnessReport,
  listDataSources,
  listMcpServers,
  listMcpServerTools,
  listMetadataProviders,
  listSyncRuns,
  scanDataSource,
  testDataSource,
  testMcpServer,
  testMetadataProvider,
  triggerContextSync,
} from "@/services/connections";
import type {
  DataSourceResponse,
  FreshnessReportResponse,
  McpServerResponse,
  McpToolInfo,
  MetadataProviderResponse,
  SyncRunResponse,
} from "@/services/types";

const ADAPTER_CAPABILITIES: Record<string, string[]> = {
  postgres: ["SELECT", "EXPLAIN", "schema", "fk_discovery", "views"],
  mysql: ["SELECT", "EXPLAIN", "schema", "fk_discovery", "views"],
  openmetadata: ["glossary", "lineage", "ownership", "tags", "mcp_or_native"],
  datahub: ["glossary", "lineage", "ownership", "tags", "mcp_or_native"],
  local_registry: ["glossary", "ownership", "tags", "offline"],
};

export default function ConnectionsPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const canScan = user?.role === "admin" || user?.role === "analyst";

  const [tab, setTab] = useState<"databases" | "metadata" | "mcp">("databases");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionMsg, setActionMsg] = useState<string | null>(null);

  const [sources, setSources] = useState<DataSourceResponse[]>([]);
  const [providers, setProviders] = useState<MetadataProviderResponse[]>([]);
  const [mcpServers, setMcpServers] = useState<McpServerResponse[]>([]);
  const [mcpTools, setMcpTools] = useState<Record<string, McpToolInfo[]>>({});
  const [syncRuns, setSyncRuns] = useState<SyncRunResponse[]>([]);
  const [freshness, setFreshness] = useState<FreshnessReportResponse | null>(null);

  // Create DataSource form state
  const [showDsForm, setShowDsForm] = useState(false);
  const [dsName, setDsName] = useState("");
  const [dsDialect, setDsDialect] = useState("postgres");
  const [dsHost, setDsHost] = useState("demo-pg");
  const [dsPort, setDsPort] = useState("5432");
  const [dsDb, setDsDb] = useState("");
  const [dsUser, setDsUser] = useState("");
  const [dsPass, setDsPass] = useState("");

  // Create MetadataProvider form state
  const [showMpForm, setShowMpForm] = useState(false);
  const [mpName, setMpName] = useState("");
  const [mpType, setMpType] = useState("openmetadata");
  const [mpUrl, setMpUrl] = useState("");
  const [mpToken, setMpToken] = useState("");

  // Create MCP form state
  const [showMcpForm, setShowMcpForm] = useState(false);
  const [mcpName, setMcpName] = useState("");
  const [mcpTransport, setMcpTransport] = useState<"stdio" | "sse" | "streamable_http">("streamable_http");
  const [mcpUrl, setMcpUrl] = useState("");
  const [mcpToken, setMcpToken] = useState("");

  const loadAll = async () => {
    setLoading(true);
    setError(null);
    try {
      const [ds, mp, runs, fresh] = await Promise.all([
        listDataSources(),
        listMetadataProviders(),
        listSyncRuns(),
        getFreshnessReport(),
      ]);
      setSources(ds);
      setProviders(mp);
      setSyncRuns(runs);
      setFreshness(fresh);
      if (canScan) {
        setMcpServers(await listMcpServers());
      } else {
        setMcpServers([]);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load connections");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!user) return;
    let active = true;
    void (async () => {
      try {
        const [ds, mp, runs, fresh] = await Promise.all([
          listDataSources(),
          listMetadataProviders(),
          listSyncRuns(),
          getFreshnessReport(),
        ]);
        const mcp = canScan ? await listMcpServers() : [];
        if (!active) return;
        setSources(ds);
        setProviders(mp);
        setSyncRuns(runs);
        setFreshness(fresh);
        setMcpServers(mcp);
      } catch (err) {
        if (active) {
          setError(err instanceof Error ? err.message : "Failed to load connections");
        }
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [user, canScan]);

  const handleSyncAll = async () => {
    setActionMsg(null);
    setError(null);
    try {
      const runs = await triggerContextSync();
      setActionMsg(`Synced CECG (${runs.length} run(s)).`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Context sync failed");
    }
  };

  const handleCreateDs = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await createDataSource({
        name: dsName,
        dialect: dsDialect,
        host: dsHost,
        port: Number(dsPort),
        database: dsDb,
        username: dsUser,
        password: dsPass,
      });
      setShowDsForm(false);
      setDsPass("");
      setActionMsg(`Registered data source '${dsName}' (password encrypted at rest).`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to register data source");
    }
  };

  const handleCreateMp = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await createMetadataProvider({
        name: mpName,
        provider_type: mpType,
        base_url: mpUrl || null,
        token: mpToken || null,
        is_active: true,
      });
      setShowMpForm(false);
      setMpToken("");
      setActionMsg(`Registered metadata provider '${mpName}'.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create provider");
    }
  };

  const handleCreateMcp = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await createMcpServer({
        name: mcpName,
        transport: mcpTransport,
        url: mcpUrl || null,
        auth_type: mcpToken ? "bearer" : "none",
        auth_token: mcpToken || null,
        timeout_seconds: 30,
        enabled: true,
      });
      setShowMcpForm(false);
      setMcpToken("");
      setActionMsg(`Registered MCP server '${mcpName}'.`);
      await loadAll();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create MCP server");
    }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <header className="flex flex-wrap items-center justify-between gap-4 border-b border-[var(--border-subtle)] pb-4">
        <div>
          <h1 className="text-xl font-semibold">Connections & Sync Status</h1>
          <p className="text-xs text-[var(--text-muted)]">
            Databases, metadata catalogs, and MCP servers. Secrets are never displayed after saving.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {isAdmin ? (
            <button
              type="button"
              onClick={() => void handleSyncAll()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-2 text-xs font-semibold text-white hover:bg-sky-500"
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              Sync CECG
            </button>
          ) : null}
        </div>
      </header>

      {error ? <ErrorBanner message={error} onRetry={() => void loadAll()} /> : null}
      {actionMsg ? (
        <div
          role="status"
          className="flex items-center gap-2 rounded-xl border border-emerald-500/35 bg-emerald-500/10 px-4 py-2.5 text-xs text-emerald-700 dark:text-emerald-200"
        >
          <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>{actionMsg}</span>
        </div>
      ) : null}

      {/* Freshness & Sync Summary */}
      {freshness ? (
        <section className="grid gap-3 sm:grid-cols-4">
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
            <div className="text-xs text-[var(--text-muted)]">Total CECG Entities</div>
            <div className="mt-1 text-xl font-semibold">{freshness.total_entities}</div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
            <div className="text-xs text-[var(--text-muted)]">Active Entities</div>
            <div className="mt-1 text-xl font-semibold text-emerald-500">
              {freshness.active_entities}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
            <div className="text-xs text-[var(--text-muted)]">Stale Entities</div>
            <div className="mt-1 text-xl font-semibold text-amber-500">
              {freshness.stale_entities}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
            <div className="text-xs text-[var(--text-muted)]">Recent Sync Runs</div>
            <div className="mt-1 text-xl font-semibold">{syncRuns.length}</div>
          </div>
        </section>
      ) : null}

      {/* Tabs */}
      <div className="flex flex-wrap gap-2 border-b border-[var(--border-subtle)] pb-2">
        {[
          { key: "databases", label: `Data Sources (${sources.length})`, icon: Database },
          { key: "metadata", label: `Metadata Providers (${providers.length})`, icon: Server },
          ...(canScan ? [{ key: "mcp", label: `MCP Servers (${mcpServers.length})`, icon: Wrench }] : []),
        ].map((t) => {
          const Icon = t.icon;
          const active = tab === t.key;
          return (
            <button
              key={t.key}
              type="button"
              onClick={() => setTab(t.key as typeof tab)}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                active
                  ? "bg-[var(--accent-soft)] text-[var(--accent)]"
                  : "text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]"
              }`}
            >
              <Icon className="h-3.5 w-3.5" aria-hidden="true" />
              {t.label}
            </button>
          );
        })}
      </div>

      {loading ? (
        <LoadingState label="Loading configured connections..." />
      ) : tab === "databases" ? (
        <section className="space-y-4">
          {isAdmin ? (
            <div>
              <button
                type="button"
                onClick={() => setShowDsForm((v) => !v)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs font-medium hover:border-[var(--accent)]"
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                Register Data Source
              </button>
              {showDsForm ? (
                <form
                  onSubmit={handleCreateDs}
                  className="mt-3 grid gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 sm:grid-cols-3"
                >
                  <input
                    required
                    placeholder="Name (e.g. demo-pg)"
                    value={dsName}
                    onChange={(e) => setDsName(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <select
                    value={dsDialect}
                    onChange={(e) => setDsDialect(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  >
                    <option value="postgres">postgres</option>
                    <option value="mysql">mysql</option>
                  </select>
                  <input
                    required
                    placeholder="Host"
                    value={dsHost}
                    onChange={(e) => setDsHost(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <input
                    required
                    type="number"
                    placeholder="Port"
                    value={dsPort}
                    onChange={(e) => setDsPort(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <input
                    required
                    placeholder="Database"
                    value={dsDb}
                    onChange={(e) => setDsDb(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <input
                    required
                    placeholder="Read-only username"
                    value={dsUser}
                    onChange={(e) => setDsUser(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <input
                    required
                    type="password"
                    placeholder="Password (encrypted at rest)"
                    value={dsPass}
                    onChange={(e) => setDsPass(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <button
                    type="submit"
                    className="rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-500"
                  >
                    Save Connection
                  </button>
                </form>
              ) : null}
            </div>
          ) : null}

          {sources.length === 0 ? (
            <EmptyState
              title="No data sources registered"
              description="Register PostgreSQL or MySQL read-only connections as an admin."
            />
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              {sources.map((ds) => {
                const caps = ADAPTER_CAPABILITIES[ds.dialect] ?? ["SELECT"];
                const liveTested = ds.dialect === "postgres" || ds.dialect === "mysql";
                return (
                  <div
                    key={ds.id}
                    className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <h3 className="text-sm font-semibold">{ds.name}</h3>
                        <p className="font-mono text-xs text-[var(--text-muted)]">
                          {ds.dialect}://{ds.host}:{ds.port}/{ds.database}
                        </p>
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        <Badge tone={liveTested ? "success" : "warning"}>
                          {liveTested ? "Live-tested" : "Fixture-tested"}
                        </Badge>
                        <Badge tone={ds.is_active ? "info" : "neutral"}>
                          {ds.is_active ? "Active" : "Inactive"}
                        </Badge>
                      </div>
                    </div>

                    <div className="flex flex-wrap gap-1.5">
                      {caps.map((c) => (
                        <Badge key={c} tone="neutral">
                          {c}
                        </Badge>
                      ))}
                    </div>

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      {canScan ? (
                        <>
                          <button
                            type="button"
                            onClick={() =>
                              void testDataSource(ds.id)
                                .then((r) =>
                                  setActionMsg(`${ds.name}: ${r.ok ? "OK" : r.detail ?? "Failed"} (${r.latency_ms}ms)`)
                                )
                                .catch((e) => setError(e instanceof Error ? e.message : "Test failed"))
                            }
                            className="rounded-lg border border-[var(--border-subtle)] px-2.5 py-1 text-xs hover:border-[var(--accent)]"
                          >
                            Test
                          </button>
                          <button
                            type="button"
                            onClick={() =>
                              void scanDataSource(ds.id)
                                .then((r) =>
                                  setActionMsg(
                                    `${ds.name} scanned: ${r.tables.length} tables, ${r.relationships.length} FKs`
                                  )
                                )
                                .catch((e) => setError(e instanceof Error ? e.message : "Scan failed"))
                            }
                            className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] px-2.5 py-1 text-xs hover:border-[var(--accent)]"
                          >
                            <Search className="h-3 w-3" aria-hidden="true" />
                            Scan Schema
                          </button>
                        </>
                      ) : null}
                      {isAdmin ? (
                        <button
                          type="button"
                          onClick={() =>
                            void deleteDataSource(ds.id)
                              .then(() => {
                                setActionMsg(`Deleted '${ds.name}'.`);
                                return loadAll();
                              })
                              .catch((e) => setError(e instanceof Error ? e.message : "Delete failed"))
                          }
                          aria-label={`Delete data source ${ds.name}`}
                          className="ml-auto inline-flex items-center gap-1 rounded-lg border border-rose-500/30 px-2.5 py-1 text-xs text-rose-500 hover:bg-rose-500/10"
                        >
                          <Trash2 className="h-3 w-3" aria-hidden="true" />
                          Delete
                        </button>
                      ) : null}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      ) : tab === "metadata" ? (
        <section className="space-y-4">
          {isAdmin ? (
            <div>
              <button
                type="button"
                onClick={() => setShowMpForm((v) => !v)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs font-medium hover:border-[var(--accent)]"
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                Register Metadata Provider
              </button>
              {showMpForm ? (
                <form
                  onSubmit={handleCreateMp}
                  className="mt-3 grid gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 sm:grid-cols-2"
                >
                  <input
                    required
                    placeholder="Provider name"
                    value={mpName}
                    onChange={(e) => setMpName(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <select
                    value={mpType}
                    onChange={(e) => setMpType(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  >
                    <option value="openmetadata">openmetadata</option>
                    <option value="datahub">datahub</option>
                    <option value="local_registry">local_registry</option>
                  </select>
                  <input
                    placeholder="Base URL (optional for local_registry)"
                    value={mpUrl}
                    onChange={(e) => setMpUrl(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <input
                    type="password"
                    placeholder="Bearer token (encrypted, never shown again)"
                    value={mpToken}
                    onChange={(e) => setMpToken(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <button
                    type="submit"
                    className="rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-500"
                  >
                    Save Provider
                  </button>
                </form>
              ) : null}
            </div>
          ) : null}

          {providers.length === 0 ? (
            <EmptyState
              title="No external metadata providers registered"
              description="ContextIQ runs seamlessly using LocalRegistryAdapter when no external catalog is configured."
            />
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              {providers.map((mp) => {
                const liveTested = mp.provider_type === "openmetadata" || mp.provider_type === "local_registry";
                const caps = ADAPTER_CAPABILITIES[mp.provider_type] ?? ["glossary"];
                return (
                  <div
                    key={mp.id}
                    className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <h3 className="text-sm font-semibold">{mp.name}</h3>
                        <p className="font-mono text-xs text-[var(--text-muted)]">
                          {mp.provider_type} • {mp.base_url || "in-process"}
                        </p>
                      </div>
                      <Badge tone={liveTested ? "success" : "warning"}>
                        {liveTested ? "Live-tested" : "Fixture-tested"}
                      </Badge>
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {caps.map((c) => (
                        <Badge key={c} tone="neutral">
                          {c}
                        </Badge>
                      ))}
                    </div>
                    {isAdmin ? (
                      <div className="flex items-center gap-2 pt-1">
                        <button
                          type="button"
                          onClick={() =>
                            void testMetadataProvider(mp.id)
                              .then((r) => setActionMsg(`${mp.name}: ${r.ok ? "OK" : r.detail ?? "Failed"} (${r.latency_ms}ms)`))
                              .catch((e) => setError(e instanceof Error ? e.message : "Test failed"))
                          }
                          className="rounded-lg border border-[var(--border-subtle)] px-2.5 py-1 text-xs hover:border-[var(--accent)]"
                        >
                          Test
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            void deleteMetadataProvider(mp.id)
                              .then(() => {
                                setActionMsg(`Deleted '${mp.name}'.`);
                                return loadAll();
                              })
                              .catch((e) => setError(e instanceof Error ? e.message : "Delete failed"))
                          }
                          className="ml-auto inline-flex items-center gap-1 rounded-lg border border-rose-500/30 px-2.5 py-1 text-xs text-rose-500 hover:bg-rose-500/10"
                        >
                          <Trash2 className="h-3 w-3" aria-hidden="true" />
                          Delete
                        </button>
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          )}
        </section>
      ) : (
        <section className="space-y-4">
          {isAdmin ? (
            <div>
              <button
                type="button"
                onClick={() => setShowMcpForm((v) => !v)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs font-medium hover:border-[var(--accent)]"
              >
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                Register MCP Server
              </button>
              {showMcpForm ? (
                <form
                  onSubmit={handleCreateMcp}
                  className="mt-3 grid gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 sm:grid-cols-2"
                >
                  <input
                    required
                    placeholder="Server name"
                    value={mcpName}
                    onChange={(e) => setMcpName(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <select
                    value={mcpTransport}
                    onChange={(e) => setMcpTransport(e.target.value as typeof mcpTransport)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  >
                    <option value="streamable_http">streamable_http</option>
                    <option value="sse">sse</option>
                    <option value="stdio">stdio</option>
                  </select>
                  <input
                    placeholder="MCP Endpoint URL"
                    value={mcpUrl}
                    onChange={(e) => setMcpUrl(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <input
                    type="password"
                    placeholder="Auth Token (encrypted, never shown)"
                    value={mcpToken}
                    onChange={(e) => setMcpToken(e.target.value)}
                    className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-app)] px-3 py-1.5 text-xs"
                  />
                  <button
                    type="submit"
                    className="rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-500"
                  >
                    Save MCP Server
                  </button>
                </form>
              ) : null}
            </div>
          ) : null}

          {mcpServers.length === 0 ? (
            <EmptyState
              title="No MCP servers registered"
              description="Register streamable HTTP, SSE, or stdio MCP servers to expose allowlisted tools."
            />
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              {mcpServers.map((srv) => (
                <div
                  key={srv.id}
                  className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <h3 className="text-sm font-semibold">{srv.name}</h3>
                      <p className="font-mono text-xs text-[var(--text-muted)]">
                        {srv.transport} • {srv.url || srv.command || "configured"}
                      </p>
                    </div>
                    <Badge tone={srv.enabled ? "success" : "neutral"}>
                      {srv.enabled ? "Enabled" : "Disabled"}
                    </Badge>
                  </div>

                  <div className="flex flex-wrap gap-2">
                    <button
                      type="button"
                      onClick={() =>
                        void listMcpServerTools(srv.id)
                          .then((tools) => setMcpTools((prev) => ({ ...prev, [srv.id]: tools })))
                          .catch((e) => setError(e instanceof Error ? e.message : "Tool fetch failed"))
                      }
                      className="rounded-lg border border-[var(--border-subtle)] px-2.5 py-1 text-xs hover:border-[var(--accent)]"
                    >
                      Discover Tools
                    </button>
                    {isAdmin ? (
                      <>
                        <button
                          type="button"
                          onClick={() =>
                            void testMcpServer(srv.id)
                              .then((r) =>
                                setActionMsg(`${srv.name}: ${r.ok ? "OK" : r.detail ?? "Failed"} (${r.tool_count} tools)`)
                              )
                              .catch((e) => setError(e instanceof Error ? e.message : "Test failed"))
                          }
                          className="rounded-lg border border-[var(--border-subtle)] px-2.5 py-1 text-xs hover:border-[var(--accent)]"
                        >
                          Test
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            void deleteMcpServer(srv.id)
                              .then(() => {
                                setActionMsg(`Deleted '${srv.name}'.`);
                                return loadAll();
                              })
                              .catch((e) => setError(e instanceof Error ? e.message : "Delete failed"))
                          }
                          className="ml-auto inline-flex items-center gap-1 rounded-lg border border-rose-500/30 px-2.5 py-1 text-xs text-rose-500 hover:bg-rose-500/10"
                        >
                          <Trash2 className="h-3 w-3" aria-hidden="true" />
                          Delete
                        </button>
                      </>
                    ) : null}
                  </div>

                  {mcpTools[srv.id] ? (
                    <div className="flex flex-wrap gap-1.5 border-t border-[var(--border-subtle)] pt-2">
                      {mcpTools[srv.id].map((t) => (
                        <Badge key={t.name} tone={t.allowed ? "success" : "danger"}>
                          {t.name}
                        </Badge>
                      ))}
                    </div>
                  ) : null}
                </div>
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}
