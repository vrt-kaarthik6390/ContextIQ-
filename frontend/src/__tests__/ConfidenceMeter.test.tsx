import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ConfidenceMeter } from "@/components/visualization/ConfidenceMeter";

describe("ConfidenceMeter", () => {
  it("renders accessible progressbar with percentage and toggles component breakdown tooltip", () => {
    render(
      <ConfidenceMeter
        confidence={0.86}
        status="verified"
        breakdown={{
          score: 0.86,
          status: "verified",
          components: {
            authority_score: 0.95,
            freshness_score: 0.9,
            agreement_score: 1.0,
            coverage_score: 0.7,
            validation_score: 0.8,
          },
          weights: {
            authority: 0.3,
            freshness: 0.2,
            agreement: 0.2,
            coverage: 0.15,
            validation: 0.15,
          },
          explanation: "Deterministic confidence from approved glossary metric and valid SQL.",
        }}
      />
    );

    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "86");
    expect(screen.getByText("86%")).toBeInTheDocument();

    const toggle = screen.getByRole("button", {
      name: /toggle confidence breakdown tooltip/i,
    });
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

    fireEvent.click(toggle);
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip).toBeInTheDocument();
    expect(tooltip).toHaveTextContent("Authority");
    expect(tooltip).toHaveTextContent("95%");
    expect(tooltip).toHaveTextContent("Deterministic confidence from approved glossary metric");
  });

  it("renders dash when confidence is null", () => {
    render(<ConfidenceMeter confidence={null} status="abstained" />);
    expect(screen.getByText("\u2014")).toBeInTheDocument();
  });
});
