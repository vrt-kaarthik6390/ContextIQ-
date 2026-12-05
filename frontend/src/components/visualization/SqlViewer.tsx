"use client";

import { useEffect, useState } from "react";
import { Check, Copy, Lock, ShieldCheck } from "lucide-react";
import { Badge } from "@/components/ui/StateViews";
import type { SqlValidationSummary } from "@/services/types";

export function SqlViewer({
  sql,
  dialect = "postgres",
  validation,
}: {
  sql: string;
  dialect?: string;
  validation?: SqlValidationSummary | null;
}) {
  const [highlightedHtml, setHighlightedHtml] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let cancelled = false;
    async function highlight() {
      try {
        const { codeToHtml } = await import("shiki");
        const html = await codeToHtml(sql, {
          lang: "sql",
          themes: {
            light: "github-light",
            dark: "github-dark",
          },
        });
        if (!cancelled) {
          setHighlightedHtml(html);
        }
      } catch {
        if (!cancelled) {
          setHighlightedHtml(null);
        }
      }
    }
    void highlight();
    return () => {
      cancelled = true;
    };
  }, [sql]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(sql);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-app)]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-3.5 py-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="info">{dialect.toUpperCase()}</Badge>
          <Badge tone="success">
            <Lock className="h-3 w-3" aria-hidden="true" />
            Read-Only SELECT
          </Badge>
          {validation?.ok ? (
            <Badge tone="success">
              <ShieldCheck className="h-3 w-3" aria-hidden="true" />
              AST Validated
            </Badge>
          ) : null}
          {validation?.limit_applied ? (
            <Badge tone="neutral">LIMIT {validation.limit_applied}</Badge>
          ) : null}
        </div>
        <button
          type="button"
          onClick={() => void handleCopy()}
          aria-label="Copy SQL query"
          className="inline-flex items-center gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1 text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-app)]"
        >
          {copied ? (
            <>
              <Check className="h-3.5 w-3.5 text-emerald-500" aria-hidden="true" />
              Copied
            </>
          ) : (
            <>
              <Copy className="h-3.5 w-3.5" aria-hidden="true" />
              Copy
            </>
          )}
        </button>
      </div>

      <div className="p-3.5 font-mono text-xs">
        {highlightedHtml ? (
          <div dangerouslySetInnerHTML={{ __html: highlightedHtml }} />
        ) : (
          <pre className="overflow-x-auto whitespace-pre-wrap text-[var(--text-primary)]">
            <code>{sql}</code>
          </pre>
        )}
      </div>

      {validation && (validation.tables_touched?.length || validation.warnings?.length) ? (
        <div className="space-y-1.5 border-t border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-2.5 text-xs text-[var(--text-muted)]">
          {validation.tables_touched?.length ? (
            <div>
              <span className="font-medium text-[var(--text-secondary)]">Tables touched: </span>
              <span className="font-mono">{validation.tables_touched.join(", ")}</span>
            </div>
          ) : null}
          {validation.columns_touched?.length ? (
            <div>
              <span className="font-medium text-[var(--text-secondary)]">Columns touched: </span>
              <span className="font-mono">{validation.columns_touched.join(", ")}</span>
            </div>
          ) : null}
          {validation.warnings?.map((w, idx) => (
            <div key={idx} className="text-amber-600 dark:text-amber-300">
              Warning: {w}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
