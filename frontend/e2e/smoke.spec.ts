import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";

const SCREENSHOT_DIR = path.resolve(process.cwd(), "e2e-screenshots");

function getRequiredEnv(name: string): string {
  const val = process.env[name];
  if (!val) {
    throw new Error(`Missing required environment variable ${name} for Playwright E2E`);
  }
  return val;
}

test.describe("ContextIQ Phase 10 E2E Walkthrough", () => {
  test.beforeAll(() => {
    fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
  });

  test("admin end-to-end intelligence flow, lineage, connections, governance, and audit", async ({
    page,
  }) => {
    const adminPassword = getRequiredEnv("DEV_ADMIN_PASSWORD");
    const runtimeErrors: string[] = [];
    page.on("pageerror", (err) => runtimeErrors.push(`pageerror: ${err.message}`));
    page.on("console", (msg) => {
      if (msg.type() === "error") {
        runtimeErrors.push(`console.error: ${msg.text()}`);
      }
    });

    // 1. Login as admin via BFF httpOnly cookie
    await page.goto("/login");
    await expect(page.getByRole("heading", { name: /sign in to contextiq/i })).toBeVisible();
    await page.fill("#username", "admin");
    await page.fill("#password", adminPassword);
    await page.click('button[type="submit"]');

    await page.waitForURL("**/chat");
    await expect(
      page.getByRole("heading", { name: /enterprise intelligence chat/i })
    ).toBeVisible();
    await expect(page.getByText(/break-glass pii/i)).toBeVisible();

    // 2. Ask definition question via SSE and open EvidenceDrawer
    const chatInput = page.getByLabel("Ask a question");
    await chatInput.fill("What is Net Revenue?");
    await page.getByRole("button", { name: "Send question" }).click();

    const firstCard = page.locator('article[aria-label="Assistant answer card"]').first();
    await expect(firstCard).toBeVisible({ timeout: 25_000 });
    await expect(firstCard.getByRole("progressbar")).toBeVisible();

    const sourcesToggle = firstCard.locator("button").filter({ hasText: /^Sources \(/ }).first();
    if ((await sourcesToggle.count()) > 0 && (await sourcesToggle.getAttribute("aria-expanded")) !== "true") {
      await sourcesToggle.click();
    }
    const firstSourceBtn = firstCard.locator("button").filter({ hasText: /Revenue|metric|governance|document|analytics/i }).first();
    if ((await firstSourceBtn.count()) > 0) {
      await firstSourceBtn.click();
      await expect(
        page.getByRole("dialog", { name: /evidence and provenance/i })
      ).toBeVisible();
      await page.getByRole("button", { name: /close evidence panel/i }).click();
    }

    // 3. Ask analytical SQL question -> SQL viewer & virtualized ResultsTable
    await chatInput.fill("How many orders per month are in analytics.fct_orders?");
    await page.getByRole("button", { name: "Send question" }).click();

    const cards = page.locator('article[aria-label="Assistant answer card"]');
    await expect(cards).toHaveCount(2, { timeout: 30_000 });
    const sqlCard = cards.nth(1);
    await expect(sqlCard.getByText(/read-only select/i)).toBeVisible();
    await expect(sqlCard.getByRole("button", { name: /download csv/i })).toBeVisible();
    await sqlCard.scrollIntoViewIfNeeded();

    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "chat.png"),
      fullPage: false,
    });

    // 4. Explore catalog & navigate to React Flow Lineage
    await page.getByRole("link", { name: "Explorer" }).click();
    await page.waitForURL("**/explore");
    await expect(
      page.getByRole("heading", { name: /catalog & context explorer/i })
    ).toBeVisible();

    // Search for fct_orders so detail & lineage are rich and multi-hop
    const exploreSearch = page.getByPlaceholder(/search tables, metrics, glossary terms/i);
    await exploreSearch.fill("fct_orders");
    await page.getByRole("button", { name: /^search$/i }).click();
    const fctBtn = page.locator("button").filter({ hasText: /fct_orders/i }).first();
    await expect(fctBtn).toBeVisible();
    await fctBtn.click();
    await expect(page.locator('a[href^="/lineage/"]')).toBeVisible();

    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "explore.png"),
      fullPage: false,
    });

    await page.locator('a[href^="/lineage/"]').click();
    await page.waitForURL("**/lineage/**");
    await expect(page.locator(".react-flow")).toBeVisible();
    await expect(page.locator(".react-flow__node").first()).toBeVisible();

    // Switch direction & depth
    await page.getByRole("button", { name: /upstream/i }).click();
    await page.getByLabel("Lineage traversal depth").selectOption("3");
    await expect(page.locator(".react-flow__node").first()).toBeVisible();

    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "lineage.png"),
      fullPage: false,
    });

    // 5. Connections & Sync Status
    await page.getByRole("link", { name: "Connections" }).click();
    await page.waitForURL("**/connections");
    await expect(
      page.getByRole("heading", { name: /connections & sync status/i })
    ).toBeVisible();
    await expect(page.getByText(/demo_pg|demo-pg/i).first()).toBeVisible();
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "connections.png"),
      fullPage: false,
    });

    // 6. Governance & Conflicts
    await page.getByRole("link", { name: "Governance" }).click();
    await page.waitForURL("**/governance");
    await expect(
      page.getByRole("heading", { name: /business semantics & governance/i })
    ).toBeVisible();
    await expect(page.getByText(/loading governance artifacts/i)).toHaveCount(0);
    await expect(page.getByText(/Metrics \(\d+\)/)).toBeVisible();
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "governance.png"),
      fullPage: false,
    });

    // 7. Admin Audit & Access
    await page.getByRole("link", { name: "Audit & Access" }).click();
    await page.waitForURL("**/admin/audit");
    await expect(
      page.getByRole("heading", { name: /audit log & source access rules/i })
    ).toBeVisible();
    await expect(page.getByText(/querying append-only audit log/i)).toHaveCount(0);
    await expect(page.locator("table")).toBeVisible();
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "audit.png"),
      fullPage: false,
    });

    expect(runtimeErrors).toEqual([]);
  });

  test("viewer role sees RBAC restriction and PII email blocking", async ({ page }) => {
    const viewerPassword = getRequiredEnv("DEV_VIEWER_PASSWORD");

    await page.goto("/login");
    await page.fill("#username", "viewer");
    await page.fill("#password", viewerPassword);
    await page.click('button[type="submit"]');

    await page.waitForURL("**/chat");

    // Admin Audit link must be hidden for viewer
    await expect(page.locator('nav a[href="/admin/audit"]')).toHaveCount(0);

    // Direct navigation shows 403 error banner
    await page.goto("/admin/audit");
    await expect(page.getByText(/access denied \(403\)/i)).toBeVisible();

    // Ask PII email query as viewer -> blocked server-side with access denied & no data export
    await page.goto("/chat");
    const chatInput = page.getByLabel("Ask a question");
    await chatInput.fill("List customer emails from analytics.dim_customers.");
    await page.getByRole("button", { name: "Send question" }).click();

    const card = page.locator('article[aria-label="Assistant answer card"]').first();
    await expect(card).toBeVisible({ timeout: 30_000 });
    await expect(card.getByRole("button", { name: /download csv/i })).toHaveCount(0);
    const bodyText = await card.innerText();
    expect(bodyText.toLowerCase()).not.toContain("alice@");
    expect(bodyText.toLowerCase()).toMatch(/access denied|cannot select|pii|restricted/);
  });
});
