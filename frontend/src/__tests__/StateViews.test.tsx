import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Badge, EmptyState, ErrorBanner, LoadingState } from "@/components/ui/StateViews";
import { SqlViewer } from "@/components/visualization/SqlViewer";

vi.mock("shiki", () => ({
  codeToHtml: vi.fn().mockResolvedValue("<pre><code>SELECT COUNT(*) FROM core.orders LIMIT 10</code></pre>"),
}));

describe("StateViews and SqlViewer", () => {
  it("renders Badge, LoadingState, EmptyState, and triggers ErrorBanner retry", () => {
    const onRetry = vi.fn();
    render(
      <div>
        <Badge tone="warning">stale</Badge>
        <LoadingState label="Syncing context graph..." />
        <EmptyState title="No entities" description="Run a schema scan." />
        <ErrorBanner message="Request timed out" onRetry={onRetry} />
      </div>
    );

    expect(screen.getByText("stale")).toBeInTheDocument();
    expect(screen.getByText("Syncing context graph...")).toBeInTheDocument();
    expect(screen.getByText("No entities")).toBeInTheDocument();
    expect(screen.getByText("Request timed out")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("renders SqlViewer fallback SQL and handles Copy action", async () => {
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
    const { container } = render(
      <SqlViewer
        sql="SELECT COUNT(*) FROM core.orders LIMIT 10"
        dialect="mysql"
        validation={{ ok: true, warnings: ["Auto-applied LIMIT 10."] }}
      />
    );
    expect(screen.getByText("MYSQL")).toBeInTheDocument();
    expect(screen.getByText(/AST Validated/i)).toBeInTheDocument();
    expect(screen.getByText(/Auto-applied LIMIT 10/i)).toBeInTheDocument();
    await waitFor(() => {
      expect(container.textContent).toContain("SELECT COUNT(*) FROM core.orders LIMIT 10");
    });
    fireEvent.click(screen.getByRole("button", { name: /copy/i }));
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(
      "SELECT COUNT(*) FROM core.orders LIMIT 10"
    );
  });
});
