"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  type NodeProps,
} from "@xyflow/react";
import {
  ENTITY_TYPE_STYLES,
  mapLineageStringsToFlow,
  mapLineageToFlow,
  type LineageNodeData,
} from "@/lib/lineageMapper";
import { Badge } from "@/components/ui/StateViews";
import type { ContextLineageResponse } from "@/services/types";

function ContextEntityNode({ data }: NodeProps) {
  const nd = data as LineageNodeData;
  const style = ENTITY_TYPE_STYLES[nd.entityType] ?? ENTITY_TYPE_STYLES.dataset;

  return (
    <div
      style={{ borderColor: style.border, backgroundColor: style.bg }}
      className={`w-56 rounded-xl border-2 bg-[var(--bg-surface)] px-3 py-2 shadow-sm ${
        nd.isRoot ? "ring-2 ring-sky-400/70" : ""
      }`}
    >
      <Handle type="target" position={Position.Left} className="!h-2 !w-2" />
      <div className="flex items-center justify-between gap-2">
        <span className="rounded bg-[var(--bg-app)] px-1.5 py-0.5 font-mono text-[10px] font-semibold text-[var(--text-secondary)]">
          {style.badge}
        </span>
        {nd.isStale ? (
          <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-medium text-amber-600 dark:text-amber-300">
            stale
          </span>
        ) : null}
      </div>
      <div className="mt-1 truncate text-xs font-semibold text-[var(--text-primary)]">
        {nd.label}
      </div>
      <div className="truncate font-mono text-[10px] text-[var(--text-muted)]">
        {nd.qualifiedName}
      </div>
      <Handle type="source" position={Position.Right} className="!h-2 !w-2" />
    </div>
  );
}

const NODE_TYPES = { contextEntity: ContextEntityNode };

export function LineageGraph({
  lineage,
  lineageStrings,
  direction,
  depth,
  onDirectionChange,
  onDepthChange,
  compact = false,
}: {
  lineage?: ContextLineageResponse | null;
  lineageStrings?: string[];
  direction?: "upstream" | "downstream";
  depth?: number;
  onDirectionChange?: (dir: "upstream" | "downstream") => void;
  onDepthChange?: (depth: number) => void;
  compact?: boolean;
}) {
  const [expandedLarge, setExpandedLarge] = useState(false);
  const [selectedNode, setSelectedNode] = useState<LineageNodeData | null>(null);

  const mapped = useMemo(() => {
    if (lineage) {
      return mapLineageToFlow(lineage, { maxNodes: expandedLarge ? 150 : 35 });
    }
    if (lineageStrings && lineageStrings.length > 0) {
      return mapLineageStringsToFlow(lineageStrings);
    }
    return { nodes: [], edges: [], totalNodes: 0, truncated: false };
  }, [expandedLarge, lineage, lineageStrings]);

  return (
    <div className="space-y-3">
      {(onDirectionChange || onDepthChange || mapped.truncated) ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            {onDirectionChange ? (
              <div className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-0.5">
                {(["upstream", "downstream"] as const).map((dir) => (
                  <button
                    key={dir}
                    type="button"
                    onClick={() => onDirectionChange(dir)}
                    className={`rounded-md px-2.5 py-1 capitalize transition ${
                      direction === dir
                        ? "bg-[var(--accent)] text-white"
                        : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                    }`}
                  >
                    {dir}
                  </button>
                ))}
              </div>
            ) : null}

            {onDepthChange ? (
              <label className="inline-flex items-center gap-1.5 text-[var(--text-muted)]">
                <span>Depth:</span>
                <select
                  value={depth ?? 4}
                  onChange={(e) => onDepthChange(Number(e.target.value))}
                  aria-label="Lineage traversal depth"
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] px-2 py-1 text-xs text-[var(--text-primary)]"
                >
                  {[1, 2, 3, 4, 5, 6].map((d) => (
                    <option key={d} value={d}>
                      {d} hops
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
          </div>

          <div className="flex items-center gap-2">
            <Badge tone="neutral">{mapped.nodes.length} / {mapped.totalNodes} nodes</Badge>
            {mapped.truncated || expandedLarge ? (
              <button
                type="button"
                onClick={() => setExpandedLarge((v) => !v)}
                className="rounded-lg border border-[var(--border-subtle)] px-2.5 py-1 text-xs font-medium hover:border-[var(--accent)]"
              >
                {expandedLarge ? "Collapse to 35" : "Show all nodes"}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      <div className={`grid gap-3 ${selectedNode ? "lg:grid-cols-[1fr_280px]" : ""}`}>
        <div
          className={`overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] ${
            compact ? "h-64" : "h-[520px]"
          }`}
        >
          {mapped.nodes.length === 0 ? (
            <div className="flex h-full items-center justify-center text-xs text-[var(--text-muted)]">
              No lineage relationships recorded for this selection.
            </div>
          ) : (
            <ReactFlow
              key={`${lineage?.root.id ?? "compact"}-${direction ?? "dir"}-${depth ?? 0}-${mapped.nodes.length}`}
              nodes={mapped.nodes}
              edges={mapped.edges}
              nodeTypes={NODE_TYPES}
              fitView
              fitViewOptions={{ padding: 0.25 }}
              onNodeClick={(_evt, node) => setSelectedNode(node.data as LineageNodeData)}
              proOptions={{ hideAttribution: true }}
            >
              <Background gap={18} size={1} />
              <Controls showInteractive={false} />
              {!compact ? <MiniMap pannable zoomable /> : null}
            </ReactFlow>
          )}
        </div>

        {selectedNode ? (
          <aside className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs">
            <div className="flex items-center justify-between gap-2">
              <Badge tone="info">{selectedNode.entityType}</Badge>
              <button
                type="button"
                onClick={() => setSelectedNode(null)}
                className="text-[var(--text-muted)] hover:text-[var(--text-primary)]"
              >
                Close
              </button>
            </div>
            <h3 className="mt-2 text-sm font-semibold text-[var(--text-primary)]">
              {selectedNode.label}
            </h3>
            <p className="mt-0.5 break-all font-mono text-[11px] text-[var(--text-muted)]">
              {selectedNode.qualifiedName}
            </p>
            {selectedNode.description ? (
              <p className="mt-3 text-[var(--text-secondary)]">{selectedNode.description}</p>
            ) : null}
            <div className="mt-3 flex flex-wrap gap-1.5">
              <Badge tone={selectedNode.isStale ? "warning" : "success"}>
                {selectedNode.isStale ? "Stale" : selectedNode.status}
              </Badge>
            </div>
            {!selectedNode.entityId.startsWith("str-") ? (
              <div className="mt-4 flex flex-col gap-2">
                <Link
                  href={`/lineage/${selectedNode.entityId}`}
                  className="rounded-lg bg-sky-600 px-3 py-1.5 text-center font-medium text-white hover:bg-sky-500"
                >
                  Focus Lineage Here
                </Link>
                <Link
                  href={`/explore?entity=${selectedNode.entityId}`}
                  className="rounded-lg border border-[var(--border-subtle)] px-3 py-1.5 text-center font-medium hover:border-[var(--accent)]"
                >
                  Open in Explorer
                </Link>
              </div>
            ) : null}
          </aside>
        ) : null}
      </div>
    </div>
  );
}
