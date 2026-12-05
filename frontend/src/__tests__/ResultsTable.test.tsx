import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ResultsTable, buildCsvContent } from "@/components/visualization/ResultsTable";

describe("ResultsTable", () => {
  it("renders rows, PII masked indicator, truncation banner, and CSV download", () => {
    render(
      <ResultsTable
        result={{
          dialect: "postgres",
          columns: ["customer_id", "email", "revenue"],
          rows: [
            { customer_id: 1, email: "a***@example.com", revenue: 420.5 },
            { customer_id: 2, email: "b***@example.com", revenue: 120.0 },
          ],
          row_count: 2,
          truncated: true,
          elapsed_ms: 14,
          warnings: ["Result limited to 2 rows."],
        }}
      />
    );

    expect(screen.getByText(/results were truncated at the safety row limit/i)).toBeInTheDocument();
    expect(screen.getByText("PII masked")).toBeInTheDocument();
    expect(screen.getByText("a***@example.com")).toBeInTheDocument();
    expect(screen.getByText("b***@example.com")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /download csv/i })).toBeInTheDocument();
  });

  it("sanitizes formula cells and exports only masked values in CSV", () => {
    const csv = buildCsvContent(
      ["email", "note"],
      [{ email: "a***@example.com", note: "=SUM(A1)" }]
    );
    expect(csv).toContain("a***@example.com");
    expect(csv).toContain("'=SUM(A1)");
  });
});
