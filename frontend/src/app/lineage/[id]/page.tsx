"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { useAuth } from "@/components/providers/AuthProvider";
import { ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import { LineageGraph } from "@/components/visualization/LineageGraph";
import { getEntityLineage } from "@/services/explore";
import type { ContextLineageResponse } from "@/services/types";

export default function LineageDetailPage() {
  const params = useParams<{ id: string }>();
  const entityId = params.id;
  const { user } = useAuth();

  const [direction, setDirection] = useState<"upstream" | "downstream">("downstream");
  const [depth, setDepth] = useState(4);
  const [lineage, setLineage] = useState<ContextLineageResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadLineage = async (dir: "upstream" | "downstream", d: number) => {
    setLoading(true);
    setError(null);
    try {
      const res = await getEntityLineage(entityId, dir, d);
      setLineage(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load lineage graph");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!user || !entityId) return;
    let active = true;
    void getEntityLineage(entityId, direction, depth)
      .then((res) => {
        if (!active) return;
        setLineage(res);
        setError(null);
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Failed to load lineage graph");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [user, entityId, direction, depth]);

  return (
    <div className="mx-auto max-w-7xl space-y-5 p-6">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-4">
        <div>
          <Link
            href="/explore"
            className="mb-1 inline-flex items-center gap-1 text-xs text-[var(--accent)] hover:underline"
          >
            <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
            Back to Explorer
          </Link>
          <h1 className="text-xl font-semibold">
            {lineage ? `Lineage: ${lineage.root.qualified_name}` : "Interactive Lineage Graph"}
          </h1>
          <p className="text-xs text-[var(--text-muted)]">
            {lineage
              ? `Traversed ${lineage.paths.length} paths in ${lineage.elapsed_ms.toFixed(1)}ms`
              : "React Flow interactive graph powered by PostgreSQL recursive CTEs"}
          </p>
        </div>
      </header>

      {error ? (
        <ErrorBanner message={error} onRetry={() => void loadLineage(direction, depth)} />
      ) : null}

      {loading ? (
        <LoadingState label="Computing recursive lineage graph..." />
      ) : (
        <LineageGraph
          lineage={lineage}
          direction={direction}
          depth={depth}
          onDirectionChange={setDirection}
          onDepthChange={setDepth}
        />
      )}
    </div>
  );
}
