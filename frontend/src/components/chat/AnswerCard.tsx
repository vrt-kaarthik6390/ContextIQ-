"use client";

import Link from "next/link";
import { useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  FileSearch,
  GitBranch,
  ShieldCheck,
  UserCheck,
} from "lucide-react";
import { Badge, type BadgeTone } from "@/components/ui/StateViews";
import { ConfidenceMeter } from "@/components/visualization/ConfidenceMeter";
import { LineageGraph } from "@/components/visualization/LineageGraph";
import { ResultsTable } from "@/components/visualization/ResultsTable";
import { SqlViewer } from "@/components/visualization/SqlViewer";
import { getResponseProvenance } from "@/services/chat";
import type {
  ChatResponse,
  QueryResultPayload,
  ResponseProvenanceDetail,
  SourceCitation,
  SqlValidationSummary,
} from "@/services/types";
import { EvidenceDrawer } from "./EvidenceDrawer";

function statusTone(status: string): BadgeTone {
  switch (status) {
    case "verified":
      return "success";
    case "partial":
      return "warning";
    case "conflicting":
      return "orange";
    case "error":
      return "danger";
    default:
      return "neutral";
  }
}

export function AnswerCard({ response }: { response: ChatResponse }) {
  const [sourcesOpen, setSourcesOpen] = useState((response.sources?.length ?? 0) > 0 && (response.sources?.length ?? 0) <= 4);
  const [sqlOpen, setSqlOpen] = useState(Boolean(response.sql));
  const [lineageOpen, setLineageOpen] = useState(false);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [selectedCitation, setSelectedCitation] = useState<SourceCitation | null>(null);
  const [provenance, setProvenance] = useState<ResponseProvenanceDetail | null>(null);
  const [loadingProv, setLoadingProv] = useState(false);
  const [provError, setProvError] = useState<string | null>(null);

  const queryResult = (response.query_result ?? null) as QueryResultPayload | null;
  const openSourceDrawer = (src: SourceCitation) => {
    setSelectedCitation(src);
    setProvenance(null);
    setProvError(null);
    setDrawerOpen(true);
  };

  const openProvenanceDrawer = async () => {
    setSelectedCitation(null);
    setDrawerOpen(true);
    if (!response.response_id) return;
    setLoadingProv(true);
    setProvError(null);
    try {
      const detail = await getResponseProvenance(response.response_id);
      setProvenance(detail);
    } catch (err) {
      setProvError(err instanceof Error ? err.message : "Failed to load provenance");
    } finally {
      setLoadingProv(false);
    }
  };

  const validationInfo: SqlValidationSummary | null = queryResult
    ? { ok: true, dialect: queryResult.dialect, warnings: queryResult.warnings }
    : null;

  return (
    <article
      aria-label="Assistant answer card"
      className="space-y-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-sm"
    >
      {/* Top Status & Confidence Row */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={statusTone(response.status)} className="capitalize">
            {response.status}
          </Badge>
          {response.intent ? <Badge tone="neutral">{response.intent}</Badge> : null}
          {response.owner ? (
            <Badge tone="info">
              <UserCheck className="h-3 w-3" aria-hidden="true" />
              Owner: {response.owner}
            </Badge>
          ) : null}
        </div>

        <ConfidenceMeter
          confidence={response.confidence}
          status={response.status}
          breakdown={response.confidence_breakdown}
        />
      </div>

      {/* Answer Body */}
      <div className="whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-primary)]">
        {response.answer}
      </div>

      {/* Primary Metric Callout */}
      {response.metric ? (
        <div className="rounded-xl border border-emerald-500/25 bg-emerald-500/10 p-3 text-xs">
          <div className="flex items-center justify-between gap-2">
            <span className="font-semibold text-emerald-700 dark:text-emerald-300">
              Metric: {response.metric.name}
            </span>
            {response.metric.approval_status ? (
              <Badge tone="success">{response.metric.approval_status}</Badge>
            ) : null}
          </div>
          <p className="mt-1 text-[var(--text-secondary)]">{response.metric.definition}</p>
        </div>
      ) : null}

      {/* Claim-to-Evidence Attribution */}
      {response.claims && response.claims.length > 0 ? (
        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span className="font-medium text-[var(--text-muted)]">Claims grounded:</span>
          {response.claims.map((c, idx) => (
            <Badge key={idx} tone={c.grounded ? "success" : "warning"}>
              {c.grounded ? `Claim #${idx + 1} (${(c.evidence_ids?.length ?? 0)} src)` : `Claim #${idx + 1} unverified`}
            </Badge>
          ))}
        </div>
      ) : null}

      {/* Warnings */}
      {response.warnings && response.warnings.length > 0 ? (
        <div className="space-y-1.5 rounded-xl border border-amber-500/35 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-200">
          {response.warnings.map((w, idx) => (
            <div key={idx} className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{w}</span>
            </div>
          ))}
        </div>
      ) : null}

      {/* Expandable Sources */}
      {response.sources && response.sources.length > 0 ? (
        <section className="rounded-xl border border-[var(--border-subtle)]">
          <button
            type="button"
            onClick={() => setSourcesOpen((v) => !v)}
            aria-expanded={sourcesOpen}
            className="flex w-full items-center justify-between px-3.5 py-2.5 text-left text-xs font-semibold text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]"
          >
            <span className="flex items-center gap-1.5">
              <FileSearch className="h-3.5 w-3.5" aria-hidden="true" />
              Sources ({response.sources.length})
            </span>
            {sourcesOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          </button>
          {sourcesOpen ? (
            <div className="grid gap-2 border-t border-[var(--border-subtle)] p-3 sm:grid-cols-2">
              {response.sources.map((src) => (
                <button
                  key={`${src.source_type}-${src.source_id}`}
                  type="button"
                  onClick={() => openSourceDrawer(src)}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] p-2.5 text-left text-xs transition hover:border-[var(--accent)]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-semibold text-[var(--text-primary)]">
                      {src.title}
                    </span>
                    <Badge
                      tone={
                        src.authority_level === "authoritative"
                          ? "success"
                          : src.authority_level === "provisional"
                            ? "warning"
                            : "danger"
                      }
                    >
                      {src.authority_level}
                    </Badge>
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1.5 text-[11px] text-[var(--text-muted)]">
                    <span>{src.provider}</span>
                    {src.retrieval_path ? <span>• {src.retrieval_path}</span> : null}
                    {src.freshness ? <span>• {src.freshness}</span> : null}
                  </div>
                </button>
              ))}
            </div>
          ) : null}
        </section>
      ) : null}

      {/* Expandable SQL & Results */}
      {response.sql ? (
        <section className="rounded-xl border border-[var(--border-subtle)]">
          <button
            type="button"
            onClick={() => setSqlOpen((v) => !v)}
            aria-expanded={sqlOpen}
            className="flex w-full items-center justify-between px-3.5 py-2.5 text-left text-xs font-semibold text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]"
          >
            <span>SQL & Query Results</span>
            {sqlOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          </button>
          {sqlOpen ? (
            <div className="space-y-3 border-t border-[var(--border-subtle)] p-3">
              <SqlViewer
                sql={response.sql}
                dialect={queryResult?.dialect || "postgres"}
                validation={validationInfo}
              />
              {queryResult ? <ResultsTable result={queryResult} /> : null}
            </div>
          ) : null}
        </section>
      ) : null}

      {/* Expandable Lineage */}
      {response.lineage && response.lineage.length > 0 ? (
        <section className="rounded-xl border border-[var(--border-subtle)]">
          <button
            type="button"
            onClick={() => setLineageOpen((v) => !v)}
            aria-expanded={lineageOpen}
            className="flex w-full items-center justify-between px-3.5 py-2.5 text-left text-xs font-semibold text-[var(--text-secondary)] hover:bg-[var(--bg-elevated)]"
          >
            <span className="flex items-center gap-1.5">
              <GitBranch className="h-3.5 w-3.5" aria-hidden="true" />
              Lineage ({response.lineage.length} path{response.lineage.length === 1 ? "" : "s"})
            </span>
            {lineageOpen ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          </button>
          {lineageOpen ? (
            <div className="space-y-2 border-t border-[var(--border-subtle)] p-3">
              <LineageGraph lineageStrings={response.lineage} compact />
              <div className="text-right">
                <Link
                  href="/explore"
                  className="text-xs font-medium text-[var(--accent)] hover:underline"
                >
                  Inspect full graph in Explorer →
                </Link>
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      {/* Audit & Provenance Footer */}
      {response.response_id ? (
        <div className="flex items-center justify-between pt-1 text-[11px] text-[var(--text-muted)]">
          <span className="font-mono">Response ID: {response.response_id}</span>
          <button
            type="button"
            onClick={() => void openProvenanceDrawer()}
            className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] px-2.5 py-1 font-medium text-[var(--text-secondary)] hover:border-[var(--accent)] hover:text-[var(--accent)]"
          >
            <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
            Audit & Provenance
          </button>
        </div>
      ) : null}

      <EvidenceDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        citation={selectedCitation}
        provenance={provenance}
        loadingProvenance={loadingProv}
        provenanceError={provError}
      />
    </article>
  );
}
