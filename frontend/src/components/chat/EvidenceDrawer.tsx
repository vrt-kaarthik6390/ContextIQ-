"use client";

import { useEffect } from "react";
import { X } from "lucide-react";
import { Badge, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import type { ResponseProvenanceDetail, SourceCitation } from "@/services/types";

export function EvidenceDrawer({
  open,
  onClose,
  citation,
  provenance,
  loadingProvenance,
  provenanceError,
}: {
  open: boolean;
  onClose: () => void;
  citation: SourceCitation | null;
  provenance: ResponseProvenanceDetail | null;
  loadingProvenance: boolean;
  provenanceError: string | null;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, open]);

  if (!open) return null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Evidence and provenance details"
      className="fixed inset-0 z-50 flex justify-end"
    >
      <div className="fixed inset-0 bg-black/50" onClick={onClose} />
      <div className="relative z-10 flex h-full w-full max-w-lg flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-xl">
        <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-5 py-4">
          <h2 className="text-sm font-semibold text-[var(--text-primary)]">
            {citation ? "Evidence Source Detail" : "Audit & Response Provenance"}
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close evidence panel"
            className="rounded-lg p-1 text-[var(--text-muted)] hover:bg-[var(--bg-elevated)]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex-1 space-y-5 overflow-y-auto p-5 text-xs">
          {citation ? (
            <div className="space-y-3">
              <div className="flex flex-wrap gap-1.5">
                <Badge tone="info">{citation.source_type}</Badge>
                <Badge
                  tone={
                    citation.authority_level === "authoritative"
                      ? "success"
                      : citation.authority_level === "provisional"
                        ? "warning"
                        : "danger"
                  }
                >
                  {citation.authority_level}
                </Badge>
                <Badge tone="neutral">{citation.provider}</Badge>
                {citation.retrieval_path ? (
                  <Badge tone="neutral">via {citation.retrieval_path}</Badge>
                ) : null}
                {citation.freshness ? (
                  <Badge tone={citation.freshness === "stale" ? "warning" : "success"}>
                    {citation.freshness}
                  </Badge>
                ) : null}
              </div>

              <div>
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                  {citation.title}
                </h3>
                {citation.section_path ? (
                  <p className="mt-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                    {citation.section_path}
                  </p>
                ) : null}
              </div>

              {citation.snippet ? (
                <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3.5 leading-relaxed text-[var(--text-secondary)]">
                  {citation.snippet}
                </div>
              ) : null}

              <dl className="space-y-1.5 rounded-xl border border-[var(--border-subtle)] p-3">
                <div className="flex justify-between gap-2">
                  <dt className="text-[var(--text-muted)]">Source ID</dt>
                  <dd className="truncate font-mono">{citation.source_id}</dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-[var(--text-muted)]">Retrieved At</dt>
                  <dd className="font-mono">{citation.retrieved_at ?? "—"}</dd>
                </div>
              </dl>
            </div>
          ) : null}

          {loadingProvenance ? (
            <LoadingState label="Loading persisted provenance bundle..." />
          ) : provenanceError ? (
            <ErrorBanner message={provenanceError} />
          ) : provenance ? (
            <div className="space-y-4">
              <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                <div className="font-semibold text-[var(--text-primary)]">
                  Provenance Bundle
                </div>
                <dl className="mt-2 space-y-1">
                  <div className="flex justify-between">
                    <dt className="text-[var(--text-muted)]">Response ID</dt>
                    <dd className="font-mono">{provenance.id}</dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-[var(--text-muted)]">Actor / Role</dt>
                    <dd>
                      {provenance.actor_username} ({provenance.actor_role})
                    </dd>
                  </div>
                  <div className="flex justify-between">
                    <dt className="text-[var(--text-muted)]">Tools Called</dt>
                    <dd className="font-mono">{(provenance.tools_called ?? []).join(", ") || "none"}</dd>
                  </div>
                </dl>
              </div>

              {(provenance.sql_attempts?.length ?? 0) > 0 ? (
                <div>
                  <h4 className="mb-1.5 font-semibold text-[var(--text-secondary)]">
                    SQL Execution Attempts ({(provenance.sql_attempts?.length ?? 0)})
                  </h4>
                  <pre className="overflow-x-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-app)] p-3 font-mono text-[11px]">
                    {JSON.stringify(provenance.sql_attempts, null, 2)}
                  </pre>
                </div>
              ) : null}

              <div>
                <h4 className="mb-1.5 font-semibold text-[var(--text-secondary)]">
                  Persisted Evidence Items ({(provenance.evidence_items?.length ?? 0)})
                </h4>
                <pre className="overflow-x-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-app)] p-3 font-mono text-[11px]">
                  {JSON.stringify(provenance.evidence_items, null, 2)}
                </pre>
              </div>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
