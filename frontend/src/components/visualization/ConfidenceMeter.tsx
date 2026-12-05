"use client";

import { useState } from "react";
import { Info } from "lucide-react";
import type { ConfidenceBreakdownPayload } from "@/services/types";

export function ConfidenceMeter({
  confidence,
  status,
  breakdown,
}: {
  confidence: number | null | undefined;
  status: string;
  breakdown?: ConfidenceBreakdownPayload | Record<string, unknown> | null;
}) {
  const [open, setOpen] = useState(false);
  const score = typeof confidence === "number" ? Math.max(0, Math.min(1, confidence)) : 0;
  const pct = Math.round(score * 100);

  const barColor =
    status === "verified"
      ? "bg-emerald-500"
      : status === "partial"
        ? "bg-amber-500"
        : status === "conflicting"
          ? "bg-orange-500"
          : status === "error"
            ? "bg-rose-500"
            : "bg-slate-400";

  const parsed = breakdown as ConfidenceBreakdownPayload | null | undefined;
  const comp = parsed?.components;
  const weights = parsed?.weights;

  return (
    <div className="relative inline-flex items-center gap-2.5">
      <div className="flex items-center gap-2">
        <div
          role="progressbar"
          aria-label={`Confidence score ${pct} percent (${status})`}
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
          className="h-2 w-24 overflow-hidden rounded-full bg-[var(--bg-elevated)]"
        >
          <div className={`h-full transition-all ${barColor}`} style={{ width: `${pct}%` }} />
        </div>
        <span className="font-mono text-xs font-semibold text-[var(--text-primary)]">
          {confidence === null || confidence === undefined ? "—" : `${pct}%`}
        </span>
      </div>

      {parsed && comp ? (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          onMouseEnter={() => setOpen(true)}
          onMouseLeave={() => setOpen(false)}
          aria-expanded={open}
          aria-label="Toggle confidence breakdown tooltip"
          className="rounded-full p-0.5 text-[var(--text-muted)] hover:bg-[var(--bg-elevated)] hover:text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
        >
          <Info className="h-3.5 w-3.5" aria-hidden="true" />
        </button>
      ) : null}

      {open && parsed && comp ? (
        <div
          role="tooltip"
          className="absolute right-0 top-7 z-30 w-72 rounded-xl border border-[var(--border-strong)] bg-[var(--bg-surface)] p-3.5 text-xs shadow-lg"
        >
          <div className="mb-2 flex items-center justify-between border-b border-[var(--border-subtle)] pb-1.5">
            <span className="font-semibold text-[var(--text-primary)]">
              Confidence Breakdown
            </span>
            <span className="font-mono font-semibold">{score.toFixed(3)}</span>
          </div>
          <dl className="space-y-1.5">
            {[
              { label: "Authority", val: comp.authority_score, w: weights?.authority ?? 0.3 },
              { label: "Freshness", val: comp.freshness_score, w: weights?.freshness ?? 0.2 },
              { label: "Agreement", val: comp.agreement_score, w: weights?.agreement ?? 0.2 },
              { label: "Coverage", val: comp.coverage_score, w: weights?.coverage ?? 0.15 },
              { label: "Validation", val: comp.validation_score, w: weights?.validation ?? 0.15 },
            ].map((row) => (
              <div key={row.label} className="flex items-center justify-between gap-2">
                <dt className="text-[var(--text-muted)]">
                  {row.label} ({Math.round(row.w * 100)}%)
                </dt>
                <dd className="font-mono text-[var(--text-primary)]">
                  {Math.round(row.val * 100)}%
                </dd>
              </div>
            ))}
          </dl>
          {parsed.explanation ? (
            <p className="mt-2 border-t border-[var(--border-subtle)] pt-1.5 text-[11px] text-[var(--text-muted)]">
              {parsed.explanation}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
