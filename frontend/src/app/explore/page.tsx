"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { GitBranch, Search } from "lucide-react";
import { useAuth } from "@/components/providers/AuthProvider";
import { Badge, EmptyState, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import {
  getEntityDetail,
  getEntityNeighbors,
  searchEntities,
} from "@/services/explore";
import type {
  EntityDetailResponse,
  EntitySummary,
  NeighborResponse,
} from "@/services/types";

export default function ExplorePage() {
  const { user } = useAuth();
  const [query, setQuery] = useState("");
  const [entityType, setEntityType] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [items, setItems] = useState<EntitySummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [selectedDetail, setSelectedDetail] = useState<EntityDetailResponse | null>(null);
  const [neighbors, setNeighbors] = useState<NeighborResponse[]>([]);
  const [loadingDetail, setLoadingDetail] = useState(false);

  const runSearch = async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await searchEntities({
        q: query.trim() || undefined,
        type: entityType || undefined,
        status: statusFilter || undefined,
        limit: 50,
      });
      setItems(res.items);
      setTotal(res.total);
      if (res.items.length > 0 && !selectedDetail) {
        void selectEntity(res.items[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to search catalog");
    } finally {
      setLoading(false);
    }
  };

  const selectEntity = async (entityId: string) => {
    setLoadingDetail(true);
    try {
      const [detail, neigh] = await Promise.all([
        getEntityDetail(entityId),
        getEntityNeighbors(entityId),
      ]);
      setSelectedDetail(detail);
      setNeighbors(neigh);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to inspect entity");
    } finally {
      setLoadingDetail(false);
    }
  };

  useEffect(() => {
    if (!user) return;
    let active = true;
    void (async () => {
      try {
        const res = await searchEntities({ limit: 50 });
        if (!active) return;
        setItems(res.items);
        if (res.items.length > 0) {
          const [detail, neigh] = await Promise.all([
            getEntityDetail(res.items[0].id),
            getEntityNeighbors(res.items[0].id),
          ]);
          if (!active) return;
          setSelectedDetail(detail);
          setNeighbors(neigh);
        }
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Failed to search catalog");
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [user]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void runSearch();
  };

  const ownerNeighbors = neighbors.filter((n) => n.relationship.type === "OWNED_BY");
  const columnNeighbors = neighbors.filter((n) => n.entity.type === "column");
  const otherNeighbors = neighbors.filter(
    (n) => n.relationship.type !== "OWNED_BY" && n.entity.type !== "column"
  );

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-6">
      <header className="border-b border-[var(--border-subtle)] pb-4">
        <h1 className="text-xl font-semibold">Catalog & Context Explorer</h1>
        <p className="text-xs text-[var(--text-muted)]">
          Role-filtered search across Canonical Enterprise Context Graph entities, provenance, and freshness.
        </p>
      </header>

      <form onSubmit={handleSubmit} className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-[220px] flex-1">
          <Search
            className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-[var(--text-muted)]"
            aria-hidden="true"
          />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search tables, metrics, glossary terms, policies..."
            aria-label="Search entities"
            className="w-full rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] py-2 pl-9 pr-3 text-xs focus:border-[var(--accent)] focus:outline-none"
          />
        </div>
        <select
          value={entityType}
          onChange={(e) => setEntityType(e.target.value)}
          aria-label="Filter by entity type"
          className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-2 text-xs"
        >
          <option value="">All types</option>
          <option value="dataset">dataset</option>
          <option value="business_metric">business_metric</option>
          <option value="glossary_term">glossary_term</option>
          <option value="column">column</option>
          <option value="policy">policy</option>
          <option value="owner">owner</option>
        </select>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          aria-label="Filter by status"
          className="rounded-lg border border-[var(--border-strong)] bg-[var(--bg-surface)] px-3 py-2 text-xs"
        >
          <option value="">All statuses</option>
          <option value="active">active</option>
          <option value="stale">stale</option>
          <option value="deprecated">deprecated</option>
        </select>
        <button
          type="submit"
          className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500"
        >
          Search
        </button>
      </form>

      {error ? <ErrorBanner message={error} onRetry={() => void runSearch()} /> : null}

      {loading ? (
        <LoadingState label="Searching CECG entities..." />
      ) : items.length === 0 ? (
        <EmptyState
          title="No accessible entities matched"
          description="Try clearing filters or triggering a context graph sync as admin."
        />
      ) : (
        <div className="grid gap-5 lg:grid-cols-[1fr_440px]">
          <div className="space-y-2">
            <div className="text-xs text-[var(--text-muted)]">
              Showing {items.length} of {total} accessible entities
            </div>
            <div className="divide-y divide-[var(--border-subtle)] overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
              {items.map((ent) => {
                const selected = selectedDetail?.id === ent.id;
                return (
                  <button
                    key={ent.id}
                    type="button"
                    onClick={() => void selectEntity(ent.id)}
                    className={`flex w-full items-start justify-between gap-3 px-4 py-3 text-left transition ${
                      selected
                        ? "bg-[var(--accent-soft)]"
                        : "hover:bg-[var(--bg-elevated)]"
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="truncate text-sm font-semibold text-[var(--text-primary)]">
                        {ent.qualified_name}
                      </div>
                      {ent.description ? (
                        <p className="mt-0.5 line-clamp-1 text-xs text-[var(--text-muted)]">
                          {ent.description}
                        </p>
                      ) : null}
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Badge tone="info">{ent.type}</Badge>
                      <Badge tone={ent.is_stale ? "warning" : "success"}>
                        {ent.is_stale ? "stale" : ent.status}
                      </Badge>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          <aside className="space-y-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs">
            {loadingDetail ? (
              <LoadingState label="Loading entity detail..." />
            ) : selectedDetail ? (
              <>
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex flex-wrap gap-1.5">
                      <Badge tone="info">{selectedDetail.type}</Badge>
                      <Badge tone={selectedDetail.is_stale ? "warning" : "success"}>
                        {selectedDetail.is_stale ? "Stale" : `Fresh (${selectedDetail.status})`}
                      </Badge>
                      {ownerNeighbors.map((o) => (
                        <Badge key={o.entity.id} tone="success">
                          Owner: {o.entity.name}
                        </Badge>
                      ))}
                    </div>
                    <h2 className="mt-2 break-all text-base font-semibold">
                      {selectedDetail.qualified_name}
                    </h2>
                  </div>
                  <Link
                    href={`/lineage/${selectedDetail.id}`}
                    className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-sky-600 px-3 py-1.5 font-medium text-white hover:bg-sky-500"
                  >
                    <GitBranch className="h-3.5 w-3.5" aria-hidden="true" />
                    Lineage
                  </Link>
                </div>

                {selectedDetail.description ? (
                  <p className="leading-relaxed text-[var(--text-secondary)]">
                    {selectedDetail.description}
                  </p>
                ) : null}

                {/* Tags / Attributes */}
                {Array.isArray((selectedDetail.attributes as Record<string, unknown>)?.tags) ? (
                  <div className="flex flex-wrap gap-1.5">
                    {((selectedDetail.attributes as Record<string, unknown>).tags as string[]).map(
                      (tag) => (
                        <Badge
                          key={tag}
                          tone={tag.toLowerCase().includes("pii") ? "warning" : "neutral"}
                        >
                          {tag}
                        </Badge>
                      )
                    )}
                  </div>
                ) : null}

                {/* Columns */}
                {columnNeighbors.length > 0 ? (
                  <div>
                    <h3 className="mb-1.5 font-semibold text-[var(--text-secondary)]">
                      Columns ({columnNeighbors.length})
                    </h3>
                    <div className="max-h-40 space-y-1 overflow-y-auto rounded-lg border border-[var(--border-subtle)] p-2">
                      {columnNeighbors.map((c) => {
                        const isPii = /email|phone|ssn|address|name/.test(c.entity.name.toLowerCase());
                        return (
                          <div
                            key={c.entity.id}
                            className="flex items-center justify-between gap-2 rounded px-2 py-1 hover:bg-[var(--bg-elevated)]"
                          >
                            <span className="font-mono">{c.entity.name}</span>
                            {isPii ? <Badge tone="warning">PII</Badge> : null}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                ) : null}

                {/* Provenance */}
                <div>
                  <h3 className="mb-1.5 font-semibold text-[var(--text-secondary)]">
                    Provenance ({selectedDetail.provenance?.length ?? 0})
                  </h3>
                  <div className="space-y-1.5">
                    {(selectedDetail.provenance ?? []).map((p) => (
                      <div
                        key={p.id}
                        className="flex items-center justify-between rounded-lg border border-[var(--border-subtle)] px-2.5 py-1.5"
                      >
                        <span className="font-medium">
                          {p.provider} ({p.retrieval_path})
                        </span>
                        <span className="font-mono text-[11px] text-[var(--text-muted)]">
                          {new Date(p.retrieved_at).toLocaleString()}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>

                {/* Related Entities */}
                {otherNeighbors.length > 0 ? (
                  <div>
                    <h3 className="mb-1.5 font-semibold text-[var(--text-secondary)]">
                      Related Entities ({otherNeighbors.length})
                    </h3>
                    <div className="flex flex-wrap gap-1.5">
                      {otherNeighbors.slice(0, 12).map((n) => (
                        <button
                          key={`${n.relationship.id}-${n.entity.id}`}
                          type="button"
                          onClick={() => void selectEntity(n.entity.id)}
                          className="rounded-lg border border-[var(--border-subtle)] px-2 py-1 text-[11px] hover:border-[var(--accent)]"
                        >
                          {n.relationship.type}: {n.entity.name}
                        </button>
                      ))}
                    </div>
                  </div>
                ) : null}
              </>
            ) : (
              <div className="text-[var(--text-muted)]">Select an entity to inspect details.</div>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}
