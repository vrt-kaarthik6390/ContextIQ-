import { describe, expect, it } from "vitest";
import { mapLineageStringsToFlow, mapLineageToFlow } from "@/lib/lineageMapper";
import type { ContextLineageResponse, EntitySummary } from "@/services/types";

function makeEntity(
  id: string,
  name: string,
  type: EntitySummary["type"] = "dataset"
): EntitySummary {
  return {
    id,
    type,
    name,
    qualified_name: `demo_pg.analytics.${name}`,
    description: `${name} description`,
    status: "active",
    attributes: {},
    canonical_key: `${type}:demo_pg.analytics.${name}`,
    last_synced_at: "2026-12-05T10:00:00Z",
    stale_after_seconds: 86400,
    last_seen_at: "2026-12-05T10:00:00Z",
    is_stale: false,
    created_at: "2026-12-05T09:00:00Z",
    updated_at: "2026-12-05T10:00:00Z",
  };
}

describe("lineageMapper", () => {
  it("maps upstream and downstream paths to React Flow nodes and edges", () => {
    const root = makeEntity("e-root", "fct_orders", "dataset");
    const up1 = makeEntity("e-raw", "raw_orders", "dataset");
    const down1 = makeEntity("e-metric", "net_revenue", "business_metric");

    const response: ContextLineageResponse = {
      root,
      direction: "downstream",
      max_depth: 3,
      elapsed_ms: 4.2,
      nodes: [up1, down1],
      paths: [
        {
          target_entity: down1,
          depth: 1,
          steps: [
            {
              depth: 1,
              relationship_id: "rel-1",
              relationship_type: "COMPUTED_FROM",
              source_id: down1.id,
              source_qualified_name: down1.qualified_name,
              target_id: root.id,
              target_qualified_name: root.qualified_name,
              inferred: false,
              confidence: 1.0,
            },
          ],
        },
      ],
    };

    const mapped = mapLineageToFlow(response);
    expect(mapped.truncated).toBe(false);
    expect(mapped.totalNodes).toBe(3);
    expect(mapped.nodes).toHaveLength(3);
    expect(mapped.edges).toHaveLength(1);
    expect(mapped.edges[0].label).toBe("COMPUTED_FROM");
    const rootNode = mapped.nodes.find((n) => n.id === "e-root");
    expect(rootNode?.data.isRoot).toBe(true);
  });

  it("caps rendered nodes when maxNodes is exceeded and sets truncated=true", () => {
    const root = makeEntity("e-0", "root_table");
    const many = Array.from({ length: 40 }, (_, i) =>
      makeEntity(`e-${i + 1}`, `node_${i + 1}`)
    );

    const mapped = mapLineageToFlow(
      {
        root,
        direction: "downstream",
        max_depth: 4,
        elapsed_ms: 1.5,
        nodes: many,
        paths: [],
      },
      { maxNodes: 35 }
    );

    expect(mapped.totalNodes).toBe(41);
    expect(mapped.nodes).toHaveLength(35);
    expect(mapped.truncated).toBe(true);
  });

  it("parses compact upstream/downstream arrow lineage strings from chat responses", () => {
    const mapped = mapLineageStringsToFlow([
      "downstream: analytics.fct_orders -> metric:net_revenue -> executive_dashboard",
    ]);
    expect(mapped.nodes).toHaveLength(3);
    expect(mapped.edges).toHaveLength(2);
    expect(mapped.edges[0].label).toBe("DERIVED_FROM");
  });
});
