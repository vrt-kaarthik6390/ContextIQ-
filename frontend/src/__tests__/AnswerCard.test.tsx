import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AnswerCard } from "@/components/chat/AnswerCard";
import type { ChatResponse } from "@/services/types";

vi.mock("shiki", () => ({
  codeToHtml: vi.fn().mockResolvedValue("<pre><code>SELECT COUNT(*) FROM fct_orders;</code></pre>"),
}));

vi.mock("@/services/chat", () => ({
  getResponseProvenance: vi.fn().mockResolvedValue({
    response_id: "resp-123",
    session_id: "sess-1",
    question: "What is Net Revenue?",
    status: "verified",
    confidence: 0.91,
    dialect: "postgres",
    generated_sql: "SELECT SUM(net_amount) FROM analytics.fct_orders LIMIT 100;",
    evidence_items: [],
    claims: [],
    tools_called: ["retrieve_context"],
    sql_attempts: [],
    warnings: [],
  }),
}));

describe("AnswerCard", () => {
  const sampleResponse: ChatResponse = {
    response_id: "resp-123",
    session_id: "sess-1",
    message_id: "msg-1",
    intent: "metric_definition",
    decision: "answer",
    answer: "Net Revenue sums settled order totals excluding refunds [source:metric-1].",
    status: "verified",
    confidence: 0.91,
    confidence_breakdown: {
      score: 0.91,
      status: "verified",
      components: {
        authority_score: 1.0,
        freshness_score: 0.9,
        agreement_score: 1.0,
        coverage_score: 0.8,
        validation_score: 0.85,
      },
      weights: { authority: 0.3 },
      explanation: "Approved business metric.",
    },
    claims: [
      {
        statement: "Net Revenue excludes refunds.",
        evidence_ids: ["metric-1"],
        grounded: true,
      },
    ],
    metric: {
      name: "Net Revenue",
      definition: "Gross sales minus discounts and refunds.",
      approval_status: "approved",
    },
    sources: [
      {
        source_id: "metric-1",
        source_type: "business_metric",
        title: "Net Revenue (Approved Metric)",
        provider: "contextiq_governance",
        authority_level: "authoritative",
        snippet: "SUM(gross_amount - refund_amount)",
        retrieval_path: "native",
      },
    ],
    owner: "Finance Analytics",
    lineage: ["downstream: analytics.fct_orders -> metric:net_revenue"],
    sql: "SELECT SUM(net_amount) AS net_revenue FROM analytics.fct_orders LIMIT 100;",
    query_result: {
      dialect: "postgres",
      columns: ["net_revenue"],
      rows: [{ net_revenue: 98500.25 }],
      row_count: 1,
      truncated: false,
    },
    warnings: ["Synthetic demo metrics active."],
    trace: [],
  };

  it("renders answer card metadata, opens EvidenceDrawer on source click, and toggles SQL & results", async () => {
    render(<AnswerCard response={sampleResponse} />);

    expect(screen.getByText("verified")).toBeInTheDocument();
    expect(screen.getByText(/Finance Analytics/)).toBeInTheDocument();
    expect(screen.getByText(/Net Revenue sums settled order totals/i)).toBeInTheDocument();
    expect(screen.getByText(/Synthetic demo metrics active/i)).toBeInTheDocument();

    // SQL & Results section defaults open when sql/query_result exists
    expect(screen.getByText(/Read-Only SELECT/i)).toBeInTheDocument();
    expect(await screen.findByText("98500.25")).toBeInTheDocument();

    // Collapses SQL & Results on click
    fireEvent.click(screen.getByRole("button", { name: /sql & query results/i }));
    expect(screen.queryByText(/Read-Only SELECT/i)).not.toBeInTheDocument();

    // Open EvidenceDrawer via cited source chip
    const sourceChip = screen.getByRole("button", { name: /Net Revenue \(Approved Metric\)/i });
    fireEvent.click(sourceChip);
    expect(await screen.findByRole("dialog", { name: /evidence and provenance/i })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /close evidence panel/i }));
  });
});
