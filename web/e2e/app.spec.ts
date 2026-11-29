import { expect, type Page, test } from "@playwright/test";

const card = (page: Page, kind = "stakeholder_update") => page.getByTestId(`proposal-${kind}`).first();

async function run(page: Page) {
  await page.goto("/");
  await page.getByTestId("run-now").click();
  await expect(page.getByTestId("summary-card")).toContainText("Drafts are ready for review", { timeout: 30_000 });
}

async function approvals(page: Page) {
  await run(page);
  await page.goto("/approvals");
  await expect(card(page)).toBeVisible();
}

const json = (body: unknown, status = 200) => ({ status, contentType: "application/json", body: JSON.stringify(body) });

// ---- the demo, end to end, against the real API ----

test("run, edit, approve with a crash, reject, outbox, trace", async ({ page }) => {
  await run(page);
  await expect(page.getByText("days late")).toHaveCount(3); // the code marked the overdue rows
  await page.goto("/approvals");
  await card(page).getByTestId("edit").click();
  const box = card(page).getByTestId("edit-box");
  await expect(box).toBeFocused();
  await box.fill((await box.inputValue()) + "\nP.S. Preview on Thursday.");
  await card(page).getByTestId("simulate-crash").check();
  await card(page).getByTestId("approve").click();
  await expect(card(page)).toHaveAttribute("data-status", "sent", { timeout: 30_000 });
  const followups = page.getByTestId("proposal-followup_email");
  await followups.nth(0).getByTestId("approve").click();
  await expect(followups.nth(0)).toHaveAttribute("data-status", "sent", { timeout: 30_000 });
  await followups.nth(1).getByTestId("reject").click();
  await followups.nth(1).getByTestId("reject-reason").fill("Two lines, please.");
  await page.keyboard.press("Enter"); // Enter submits
  await expect(followups.nth(1)).toHaveAttribute("data-status", "rejected");
  await expect(page.getByTestId("summary-card")).toHaveAttribute("data-status", "complete");

  await page.goto("/outbox");
  await expect(page.getByTestId("outbox-item")).toHaveCount(2);
  await expect(page.getByTestId("dup-count")).toHaveText("0");
  await expect(page.getByText("Recovered from crash")).toHaveCount(1);
  await page.getByTestId("retry-send").first().click();
  await expect(page.getByTestId("skipped-safely")).toBeVisible();

  await page.goto("/runs");
  await expect(page.getByTestId("trace")).toContainText("Demo visitor approved the client update to Dana Whitfield");
  await expect(page.getByTestId("trace")).toContainText("marked sent without resending");
  await expect(page.getByText("replay:demo")).toHaveCount(0);
});

test("a stale tab can't approve text it never showed", async ({ page, context }) => {
  await approvals(page);
  const other = await context.newPage();
  await other.goto("/approvals");
  await card(other).getByTestId("edit").click();
  await card(other).getByTestId("edit-box").fill("Rewritten in the other tab.");
  await other.getByRole("button", { name: "Save draft" }).click();
  await expect(card(other)).toContainText("Edited · v2");

  await card(page).getByTestId("approve").click();
  await expect(page.getByText("This draft changed since you opened it")).toBeVisible();
  await expect(card(page)).toContainText("Edited · v2"); // reloaded, and still waiting
  await expect(card(page)).toHaveAttribute("data-status", "pending");
});

test("a draft decided in another tab loses its buttons", async ({ page, context }) => {
  await approvals(page);
  const other = await context.newPage();
  await other.goto("/approvals");
  await card(other).getByTestId("reject").click();
  await other.getByTestId("confirm-reject").click();
  await expect(card(other)).toHaveAttribute("data-status", "rejected");
  await card(page).getByTestId("approve").click();
  await expect(card(page)).toHaveAttribute("data-status", "rejected");
  await expect(card(page).getByTestId("approve")).toHaveCount(0);
});

test("a trace that was reset says so and offers the latest run", async ({ page }) => {
  await page.goto("/runs?id=run_gone");
  await expect(page.getByTestId("trace-problem")).toContainText("no longer exists");
  await run(page);
  await page.goto("/runs?id=run_gone");
  await page.getByRole("button", { name: "Show the latest run" }).click();
  await expect(page.getByTestId("trace")).toBeVisible();
});

test("reset asks first when there is something to lose", async ({ page }) => {
  await run(page);
  await page.getByRole("button", { name: "Reset demo" }).click();
  await page.getByRole("button", { name: "Keep it" }).click();
  await expect(page.getByTestId("summary-card")).toBeVisible();
  await page.getByRole("button", { name: "Reset demo" }).click();
  await page.getByTestId("confirm-reset").click();
  await expect(page.getByText("Demo reset")).toBeVisible();
  await expect(page.getByTestId("summary-card")).toHaveCount(0);
});

// ---- when things fail ----

for (const [path, api] of [["/", "state"], ["/approvals", "approvals"], ["/outbox", "outbox"], ["/runs", "runs"]]) {
  test(`${path} shows a failed load and recovers`, async ({ page }) => {
    let down = true;
    await page.route(`**/api/demo/${api}`, (r) => (down ? r.fulfill({ status: 500, body: "Internal Server Error" }) : r.continue()));
    await page.goto(path);
    await expect(page.getByTestId("load-error")).toContainText("The server had a problem");
    await expect(page.getByTestId("load-error")).not.toContainText("Internal Server Error");
    down = false;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page.getByTestId("load-error")).toHaveCount(0);
  });

  test(`${path} recovers by itself`, async ({ page }) => {
    let down = true;
    await page.route(`**/api/demo/${api}`, (r) => (down ? r.abort() : r.continue()));
    await page.goto(path);
    await expect(page.getByTestId("load-error")).toContainText("can't be reached");
    down = false;
    await expect(page.getByTestId("load-error")).toHaveCount(0);
  });
}

test("an approval the server saved but couldn't act on isn't shown as an error", async ({ page }) => {
  await approvals(page);
  await page.route("**/api/proposals/*/decision", async (r) => {
    const res = await r.fetch();
    await r.fulfill(json({ ...(await res.json()), status: "approved", outbox: null }));
  });
  await card(page).getByTestId("approve").click();
  await expect(page.getByText("Sending is delayed and will start by itself")).toBeVisible();
});

test("a server error on approve is readable and leaves the draft as it was", async ({ page }) => {
  await approvals(page);
  await page.route("**/api/proposals/*/decision", (r) => r.fulfill({ status: 502, body: "<html>bad gateway</html>" }));
  await card(page).getByTestId("approve").click();
  await expect(page.getByText("The server had a problem")).toBeVisible();
  await expect(card(page).getByTestId("approve")).toBeEnabled();
});

test("text over the limit is counted and can't be submitted", async ({ page }) => {
  await approvals(page);
  await card(page).getByTestId("edit").click();
  await card(page).getByTestId("edit-box").fill("x".repeat(4001));
  await expect(card(page)).toContainText("4,001 / 4,000 characters · too long to save");
  await expect(card(page).getByTestId("approve")).toBeDisabled();
  await card(page).getByTestId("edit-box").fill("x".repeat(4000));
  await expect(card(page).getByTestId("approve")).toBeEnabled();
});

test("a list of validation errors never shows as [object Object]", async ({ page }) => {
  await approvals(page);
  await page.route("**/api/proposals/*/decision", (r) => r.fulfill(json({ detail: [{ msg: "Too long" }, { msg: "Bad version" }] }, 422)));
  await card(page).getByTestId("approve").click();
  await expect(page.getByText("Too long. Bad version")).toBeVisible();
});

const summary = {
  run_id: "r1", status: "failed", trigger: "web", model: "m", as_of: "2026-11-29", drafted: 3, approved: 0, rejected: 0, pending: 3, sent: 0,
  duplicates: 0, retries_skipped: 0, input_tokens: 0, output_tokens: 0, llm_calls: 0, cost_usd: 0, paid_cost_usd: 0,
  started_at: "2026-11-29T09:00:00Z", error: "All models failed.", finished_at: null as string | null,
};

for (const [status, says, not] of [
  ["failed", "This run didn't finish", "ready"], ["running", "Still drafting", "ready"], ["awaiting_approval", "Drafts are ready for review", "didn't"],
] as const) {
  test(`the summary of a ${status} run says so`, async ({ page }) => {
    await page.route("**/api/demo/runs", (r) => r.fulfill(json([{ ...summary, status }])));
    await page.route("**/api/runs/r1/trace", (r) => r.fulfill(json({ summary: { ...summary, status }, events: [], audit: [] })));
    await page.goto("/runs");
    await expect(page.getByTestId("summary-card")).toContainText(says);
    await expect(page.getByTestId("summary-card")).not.toContainText(not);
  });
}

test("the summary counts what is still undecided", async ({ page }) => {
  const s = { ...summary, status: "awaiting_approval", approved: 1, pending: 2 };
  await page.route("**/api/demo/runs", (r) => r.fulfill(json([s])));
  await page.route("**/api/runs/r1/trace", (r) => r.fulfill(json({ summary: s, events: [], audit: [] })));
  await page.goto("/runs");
  await expect(page.getByTestId("summary-card")).toContainText("2 of 3 drafts still to decide");
});

test("the outbox tells queued, failed and sent apart, and each can be retried", async ({ page }) => {
  const item = (state: string, last_error: string | null = null) => ({
    idempotency_key: state.padEnd(20, "0"), proposal_id: state, channel: "sandbox", message_id: "<m>", to_email: "a@x.example", to_name: "A",
    subject: `Mail ${state}`, body: "b", state, attempts: 5, skipped_retries: 0, last_error, sent_at: null,
    created_at: new Date().toISOString(), kind: "followup_email", run_id: "r1", deliveries: 0, reconciled: false,
  });
  await page.route("**/api/demo/outbox", (r) =>
    r.fulfill(json({ items: [item("queued"), item("failed", "Mailbox unavailable"), item("sent")], duplicates: 0 })));
  await page.goto("/outbox");
  const [queued, failed] = [page.locator('[data-state="queued"]'), page.locator('[data-state="failed"]')];
  await expect(queued).toContainText("Queued…");
  await expect(failed).toContainText("Not sent");
  await expect(failed).toContainText("Gave up: Mailbox unavailable");
  for (const row of [queued, failed]) await expect(row.getByTestId("retry-send")).toBeEnabled();
});

test("a refused run keeps the last one on screen", async ({ page }) => {
  await run(page);
  await page.route("**/api/demo/runs", (r) =>
    r.request().method() === "POST" ? r.fulfill(json({ detail: "That's 5 runs this hour from your network." }, 429)) : r.continue());
  await page.getByTestId("run-now").click();
  await expect(page.getByText("That's 5 runs this hour")).toBeVisible();
  await expect(page.getByTestId("summary-card")).toContainText("Drafts are ready for review");
});

test("a connection lost mid-run says so instead of hanging", async ({ page }) => {
  await page.goto("/");
  await page.route("**/api/demo/runs", (r) =>
    r.request().method() === "POST"
      ? r.fulfill({ status: 200, contentType: "text/event-stream", body: 'data: {"type":"run","run_id":"r","status":"running"}\n\n' })
      : r.continue());
  await page.getByTestId("run-now").click();
  await expect(page.getByText("The connection was lost before the run finished")).toBeVisible();
  await expect(page.getByTestId("run-now")).toBeEnabled();
});

// ---- small screens and keyboards ----

test("nothing overflows at 360 px, whatever the text", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await approvals(page);
  await card(page).getByTestId("edit").click();
  await card(page).getByTestId("edit-box").fill(`See https://example.com/${"long-path-".repeat(30)}`);
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(card(page)).toContainText("Edited · v2");
  for (const path of ["/approvals", "/", "/outbox", "/runs"]) {
    if (path !== "/approvals") await page.goto(path);
    await page.waitForTimeout(400);
    const [doc, view] = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
    expect(doc, path).toBeLessThanOrEqual(view);
  }
  const nav = await page.locator("nav ul").evaluate((el) => el.scrollWidth - el.clientWidth);
  expect(nav).toBeLessThanOrEqual(0); // every link visible without scrolling
});

test("keyboard focus comes back after editing or rejecting", async ({ page }) => {
  await approvals(page);
  await card(page).getByTestId("edit").click();
  await card(page).getByRole("button", { name: "Cancel" }).click();
  await expect(card(page).getByTestId("edit")).toBeFocused();
  await card(page).getByTestId("reject").click();
  await expect(card(page).getByLabel("Reason for rejecting (optional)")).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(card(page).getByTestId("reject")).toBeFocused();
  const why = card(page).getByRole("button", { name: "Show evidence" });
  await expect(why).toHaveAttribute("aria-expanded", "false");
});
