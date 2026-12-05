"use client";

import { useMemo, useRef, useState } from "react";
import {
  createColumnHelper,
  createSortedRowModel,
  rowSortingFeature,
  sortFns,
  tableFeatures,
  useTable,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { AlertTriangle, ArrowUpDown, Download, EyeOff } from "lucide-react";
import { Badge } from "@/components/ui/StateViews";
import type { QueryResultPayload } from "@/services/types";

type RowRecord = Record<string, unknown>;

const tableFeatureSet = tableFeatures({
  rowSortingFeature,
  sortedRowModel: createSortedRowModel(),
  sortFns,
});

const colHelper = createColumnHelper<typeof tableFeatureSet, RowRecord>();

function isMaskedPiiValue(val: unknown): boolean {
  if (typeof val !== "string") return false;
  return (
    val.includes("***@") ||
    val.startsWith("***-***-") ||
    val.startsWith("masked:") ||
    val === "[IP_MASKED]" ||
    val.includes("***")
  );
}

function sanitizeCsvCell(val: unknown): string {
  if (val === null || val === undefined) return "";
  let str = typeof val === "object" ? JSON.stringify(val) : String(val);
  if (/^[=+\-@]/.test(str)) {
    str = `'${str}`;
  }
  if (/[",\n\r]/.test(str)) {
    return `"${str.replace(/"/g, '""')}"`;
  }
  return str;
}

export function buildCsvContent(columns: string[], rows: RowRecord[]): string {
  const header = columns.map(sanitizeCsvCell).join(",");
  const lines = rows.map((row) =>
    columns.map((col) => sanitizeCsvCell(row[col])).join(",")
  );
  return [header, ...lines].join("\n");
}

function inferColumnType(rows: RowRecord[], col: string): string {
  for (const r of rows.slice(0, 20)) {
    const val = r[col];
    if (val === null || val === undefined) continue;
    if (typeof val === "number") return "number";
    if (typeof val === "boolean") return "boolean";
    if (typeof val === "string" && /^\d{4}-\d{2}-\d{2}/.test(val)) return "date";
    return "text";
  }
  return "any";
}

export function ResultsTable({ result }: { result: QueryResultPayload }) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [sorting, setSorting] = useState<Array<{ id: string; desc: boolean }>>([]);

  const maskedColumns = useMemo(() => {
    const set = new Set<string>();
    for (const col of result.columns) {
      if (result.rows.some((r) => isMaskedPiiValue(r[col]))) {
        set.add(col);
      }
    }
    return set;
  }, [result.columns, result.rows]);

  const columns = useMemo(
    () =>
      result.columns.map((colName) => {
        const colType = inferColumnType(result.rows, colName);
        const hasMasked = maskedColumns.has(colName);
        return colHelper.accessor((row) => row[colName], {
          id: colName,
          header: () => (
            <span className="inline-flex items-center gap-1.5">
              <span>{colName}</span>
              <span className="rounded bg-[var(--bg-app)] px-1 py-0.5 font-mono text-[10px] font-normal text-[var(--text-muted)]">
                {colType}
              </span>
              {hasMasked ? (
                <span
                  title="Server-masked PII column"
                  className="inline-flex items-center gap-0.5 rounded bg-amber-500/15 px-1 py-0.5 text-[10px] text-amber-700 dark:text-amber-300"
                >
                  <EyeOff className="h-2.5 w-2.5" aria-hidden="true" />
                  PII masked
                </span>
              ) : null}
            </span>
          ),
          cell: (info) => {
            const val = info.getValue();
            if (val === null || val === undefined) {
              return <span className="italic text-[var(--text-muted)]">null</span>;
            }
            const text = typeof val === "object" ? JSON.stringify(val) : String(val);
            if (isMaskedPiiValue(text)) {
              return (
                <span className="inline-flex items-center gap-1 font-mono text-xs text-amber-700 dark:text-amber-300">
                  <EyeOff className="h-3 w-3 shrink-0" aria-hidden="true" />
                  {text}
                </span>
              );
            }
            return <span className="font-mono text-xs">{text}</span>;
          },
        });
      }),
    [maskedColumns, result.columns, result.rows]
  );

  const table = useTable({
    features: tableFeatureSet,
    columns,
    data: result.rows,
    state: { sorting },
    onSortingChange: setSorting,
  });

  const rows = table.getRowModel().rows;

  // eslint-disable-next-line react-hooks/incompatible-library
  const rowVirtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 36,
    overscan: 8,
  });

  const handleDownloadCsv = () => {
    const csv = buildCsvContent(result.columns, result.rows);
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `contextiq_results_${result.execution_id || "export"}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  if (result.columns.length === 0) {
    return (
      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs text-[var(--text-muted)]">
        Query returned 0 columns.
      </div>
    );
  }

  return (
    <div className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="neutral">{result.row_count} row(s)</Badge>
          {typeof result.elapsed_ms === "number" ? (
            <Badge tone="neutral">{result.elapsed_ms.toFixed(1)} ms</Badge>
          ) : null}
          {maskedColumns.size > 0 ? (
            <Badge tone="warning">
              <EyeOff className="h-3 w-3" aria-hidden="true" />
              Masked PII values active
            </Badge>
          ) : null}
        </div>
        <button
          type="button"
          onClick={handleDownloadCsv}
          className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:border-[var(--accent)]"
        >
          <Download className="h-3.5 w-3.5" aria-hidden="true" />
          Download CSV
        </button>
      </div>

      {result.truncated ? (
        <div
          role="status"
          className="flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200"
        >
          <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span>
            Results were truncated at the safety row limit. Add narrower filters for full detail.
          </span>
        </div>
      ) : null}

      <div
        ref={scrollRef}
        className="max-h-72 overflow-auto rounded-lg border border-[var(--border-subtle)]"
      >
        <table className="w-full border-collapse text-left text-xs">
          <thead className="sticky top-0 z-10 bg-[var(--bg-elevated)] text-[var(--text-secondary)]">
            {table.getHeaderGroups().map((hg) => (
              <tr key={hg.id}>
                {hg.headers.map((header) => (
                  <th
                    key={header.id}
                    scope="col"
                    className="whitespace-nowrap border-b border-[var(--border-subtle)] px-3 py-2 font-semibold"
                  >
                    <button
                      type="button"
                      onClick={header.column.getToggleSortingHandler()}
                      className="inline-flex items-center gap-1 hover:text-[var(--text-primary)]"
                    >
                      <table.FlexRender header={header} />
                      <ArrowUpDown className="h-3 w-3 text-[var(--text-muted)]" aria-hidden="true" />
                    </button>
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody
            style={{
              height: `${rowVirtualizer.getTotalSize()}px`,
              position: "relative",
            }}
          >
            {rows.length === 0 ? (
              <tr>
                <td
                  colSpan={result.columns.length}
                  className="px-3 py-6 text-center text-[var(--text-muted)]"
                >
                  Query executed cleanly and returned 0 rows.
                </td>
              </tr>
            ) : (
              rowVirtualizer.getVirtualItems().map((virtualRow) => {
                const row = rows[virtualRow.index];
                return (
                  <tr
                    key={row.id}
                    data-index={virtualRow.index}
                    className="border-b border-[var(--border-subtle)] hover:bg-[var(--bg-elevated)]/60"
                  >
                    {row.getAllCells().map((cell) => (
                      <td
                        key={cell.id}
                        className="max-w-xs truncate whitespace-nowrap px-3 py-2"
                      >
                        <table.FlexRender cell={cell} />
                      </td>
                    ))}
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
