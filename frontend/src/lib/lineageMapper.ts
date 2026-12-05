import type { Edge, Node } from "@xyflow/react";
import type { ContextLineageResponse, EntitySummary } from "@/services/types";

export interface LineageNodeData extends Record<string, unknown> {
  entityId: string;
  label: string;
  qualifiedName: string;
  entityType: string;
  status: string;
  isStale: boolean;
  isRoot: boolean;
  description: string | null;
}

export interface MappedLineageGraph {
  nodes: Node<LineageNodeData>[];
  edges: Edge[];
  totalNodes: number;
  truncated: boolean;
}

export const ENTITY_TYPE_STYLES: Record<
  string,
  { border: string; badge: string; bg: string }
> = {
  database: {
    border: "#6366f1",
    badge: "DB",
    bg: "rgba(99, 102, 241, 0.12)",
  },
  schema: {
    border: "#8b5cf6",
    badge: "SCHEMA",
    bg: "rgba(139, 92, 246, 0.12)",
  },
  dataset: {
    border: "#0284c7",
    badge: "DATASET",
    bg: "rgba(2, 132, 199, 0.12)",
  },
  column: {
    border: "#0ea5e9",
    badge: "COL",
    bg: "rgba(14, 165, 233, 0.12)",
  },
  business_metric: {
    border: "#10b981",
    badge: "METRIC",
    bg: "rgba(16, 185, 129, 0.12)",
  },
  glossary_term: {
    border: "#14b8a6",
    badge: "TERM",
    bg: "rgba(20, 184, 166, 0.12)",
  },
  dashboard: {
    border: "#f59e0b",
    badge: "DASH",
    bg: "rgba(245, 158, 11, 0.12)",
  },
  transformation: {
    border: "#ec4899",
    badge: "XFORM",
    bg: "rgba(236, 72, 153, 0.12)",
  },
  policy: {
    border: "#ef4444",
    badge: "POLICY",
    bg: "rgba(239, 68, 68, 0.12)",
  },
  document: {
    border: "#64748b",
    badge: "DOC",
    bg: "rgba(100, 116, 139, 0.12)",
  },
};

export function mapLineageToFlow(
  lineage: ContextLineageResponse,
  options: { maxNodes?: number } = {}
): MappedLineageGraph {
  const maxNodes = options.maxNodes ?? 35;
  const entityMap = new Map<string, EntitySummary>();
  entityMap.set(lineage.root.id, lineage.root);
  for (const n of lineage.nodes) {
    entityMap.set(n.id, n);
  }

  // Track depth per entity for deterministic left-to-right column placement
  const depthById = new Map<string, number>();
  depthById.set(lineage.root.id, 0);

  const edgeById = new Map<string, Edge>();
  const sign = lineage.direction === "upstream" ? -1 : 1;

  for (const path of lineage.paths) {
    for (const step of path.steps) {
      const targetId = step.target_id;
      const sourceId = step.source_id;
      if (!depthById.has(targetId) && lineage.direction === "upstream") {
        depthById.set(targetId, sign * step.depth);
      }
      if (!depthById.has(sourceId) && lineage.direction === "downstream") {
        depthById.set(sourceId, sign * step.depth);
      }
      if (!edgeById.has(step.relationship_id)) {
        edgeById.set(step.relationship_id, {
          id: step.relationship_id,
          source: step.source_id,
          target: step.target_id,
          label: step.relationship_type,
          animated: Boolean(step.inferred),
          style: {
            strokeDasharray: step.inferred ? "5 4" : undefined,
            strokeWidth: 1.8,
          },
        });
      }
    }
    if (!depthById.has(path.target_entity.id)) {
      depthById.set(path.target_entity.id, sign * path.depth);
    }
  }

  const allEntries = Array.from(entityMap.values()).sort((a, b) => {
    if (a.id === lineage.root.id) return -1;
    if (b.id === lineage.root.id) return 1;
    const da = Math.abs(depthById.get(a.id) ?? 99);
    const db = Math.abs(depthById.get(b.id) ?? 99);
    return da - db || a.qualified_name.localeCompare(b.qualified_name);
  });

  const totalNodes = allEntries.length;
  const visibleEntries = allEntries.slice(0, Math.max(1, maxNodes));
  const visibleIds = new Set(visibleEntries.map((e) => e.id));

  const byCol = new Map<number, EntitySummary[]>();
  for (const ent of visibleEntries) {
    const col = depthById.get(ent.id) ?? sign;
    const list = byCol.get(col) ?? [];
    list.push(ent);
    byCol.set(col, list);
  }

  const nodes: Node<LineageNodeData>[] = [];
  for (const [col, group] of byCol.entries()) {
    group.forEach((ent, rowIdx) => {
      nodes.push({
        id: ent.id,
        type: "contextEntity",
        position: { x: col * 290, y: rowIdx * 112 },
        data: {
          entityId: ent.id,
          label: ent.name || ent.qualified_name,
          qualifiedName: ent.qualified_name,
          entityType: ent.type,
          status: ent.status,
          isStale: Boolean(ent.is_stale),
          isRoot: ent.id === lineage.root.id,
          description: ent.description ?? null,
        },
      });
    });
  }

  const edges = Array.from(edgeById.values()).filter(
    (e) => visibleIds.has(e.source) && visibleIds.has(e.target)
  );

  return {
    nodes,
    edges,
    totalNodes,
    truncated: totalNodes > visibleEntries.length,
  };
}

/** Parse chat response `lineage` arrow strings (e.g. `downstream: a -> b -> c`) into Flow nodes. */
export function mapLineageStringsToFlow(lines: string[]): MappedLineageGraph {
  const nodeIds = new Map<string, string>();
  const rawEdges: Array<{ source: string; target: string }> = [];
  const depthMap = new Map<string, number>();

  const ensureNode = (name: string, col: number): string => {
    const key = name.trim();
    if (!nodeIds.has(key)) {
      nodeIds.set(key, `str-${nodeIds.size}`);
      depthMap.set(key, col);
    }
    return nodeIds.get(key)!;
  };

  for (const rawLine of lines) {
    const isUp = rawLine.startsWith("upstream:");
    const body = rawLine.replace(/^(upstream|downstream):\s*/i, "");
    const parts = body
      .split(isUp ? " <- " : " -> ")
      .map((p) => p.trim())
      .filter(Boolean);
    if (parts.length === 0) continue;

    for (let i = 0; i < parts.length; i += 1) {
      const col = isUp ? -i : i;
      ensureNode(parts[i], col);
      if (i > 0) {
        if (isUp) {
          rawEdges.push({ source: parts[i], target: parts[i - 1] });
        } else {
          rawEdges.push({ source: parts[i - 1], target: parts[i] });
        }
      }
    }
  }

  const byCol = new Map<number, string[]>();
  for (const [name, col] of depthMap.entries()) {
    const arr = byCol.get(col) ?? [];
    arr.push(name);
    byCol.set(col, arr);
  }

  const nodes: Node<LineageNodeData>[] = [];
  for (const [col, names] of byCol.entries()) {
    names.forEach((name, idx) => {
      nodes.push({
        id: nodeIds.get(name)!,
        type: "contextEntity",
        position: { x: col * 270, y: idx * 96 },
        data: {
          entityId: nodeIds.get(name)!,
          label: name.split(".").pop() || name,
          qualifiedName: name,
          entityType: "dataset",
          status: "active",
          isStale: false,
          isRoot: col === 0,
          description: null,
        },
      });
    });
  }

  const seenEdges = new Set<string>();
  const edges: Edge[] = [];
  for (const re of rawEdges) {
    const src = nodeIds.get(re.source);
    const tgt = nodeIds.get(re.target);
    if (!src || !tgt) continue;
    const eid = `${src}->${tgt}`;
    if (!seenEdges.has(eid)) {
      seenEdges.add(eid);
      edges.push({ id: eid, source: src, target: tgt, label: "DERIVED_FROM" });
    }
  }

  return { nodes, edges, totalNodes: nodes.length, truncated: false };
}
