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

/** Stands in for Cloudflare's script, so the tests need neither it nor a person. Each render of the
 * widget takes the next answer: a token, an error code, or silence. The last answer repeats. */
async function cloudflare(page: Page, ...answers: string[]) {
  await page.context().route("https://challenges.cloudflare.com/**", (r) =>
    r.fulfill({ contentType: "text/javascript", body: `
      window.renders = 0; window.removed = 0;
      window.turnstile = {
        remove() { window.removed++; },
        render(el, o) {
          const a = ${JSON.stringify(answers)}, x = a[Math.min(window.renders++, a.length - 1)];
          if (x === "pass") setTimeout(() => o.callback("token-" + window.renders), 20);
          else if (x === "late") { setTimeout(() => o["error-callback"]("300030"), 20); setTimeout(() => o.callback("token"), 1500); }
          else if (x === "tick") { setTimeout(() => o["before-interactive-callback"](), 20);
            setTimeout(() => { o["after-interactive-callback"](); o.callback("token"); }, 2500); }
          else if (x !== "silent") setTimeout(() => o["error-callback"](x), 20);
          return "w" + window.renders;
        },
      };` }));
}

test.beforeEach(({ page }) => cloudflare(page, "pass"));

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
  await expect(page.getByTestId("recovery")).toHaveText(
    ["Sent once. The worker crashed after sending; the retry found the email and didn't resend."]);
  await expect(page.getByText("Delivered once")).toHaveCount(2);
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
  await expect(failed).toContainText("Tried 5 times");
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

for (const width of [360, 768, 1024]) {
  test(`the tracker fits at ${width} px, with every column's content visible`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await run(page);
    await expect(page.getByText("days late")).toHaveCount(3);
    const sheet = page.getByTestId("sheet");
    const spill = await sheet.evaluate((t) => {
      const box = t.parentElement!;
      const right = box.getBoundingClientRect().right;
      return { scroll: box.scrollWidth - box.clientWidth, out: [...t.querySelectorAll("td")].filter((c) => c.getBoundingClientRect().right > right + 1).length };
    });
    expect(spill).toEqual({ scroll: 0, out: 0 });
    const row = sheet.getByRole("row").filter({ hasText: "T-102" });
    for (const text of ["Product photo retouching", "Marco (freelance)", "days late", "waiting", "Marco said Monday", "Follow-up → Marco"]) {
      await expect(row.getByText(text, { exact: false }).first()).toBeVisible();
    }
  });
}

test("every page has its own link preview", async ({ request }) => {
  const seen = new Set<string>();
  for (const path of ["/", "/approvals", "/outbox", "/runs", "/video", "/admin"]) {
    const html = await (await request.get(path)).text();
    const meta = (p: string) => html.match(new RegExp(`<meta (?:property|name)="${p}" content="([^"]*)"`))?.[1];
    const [title, desc, image, tw] = ["og:title", "og:description", "og:image", "twitter:title"].map(meta);
    expect(title && desc && image && tw, path).toBeTruthy();
    expect(image, path).toContain("opengraph-image");
    expect(tw, path).toContain("Ops Agent");
    const png = await request.get(new URL(image!).pathname);
    expect(png.headers()["content-type"], path).toBe("image/png");
    seen.add(`${title}|${desc}`);
  }
  expect(seen.size).toBe(6);
});

test.describe("in a timezone where it is already tomorrow", () => {
  test.use({ timezoneId: "Pacific/Kiritimati" }); // UTC+14
  test("the day shown and the run's day are the visitor's", async ({ page }) => {
    await run(page);
    const [day, asOf] = await page.evaluate(async () => {
      const r = await fetch("/api/demo/state", { headers: { "x-timezone": "Pacific/Kiritimati" } }).then((x) => x.json());
      const d = new Date();
      const local = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      return [local, r.latest_run.as_of];
    });
    expect(asOf).toBe(day);
    const shown = new Date(`${day}T12:00:00`).toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" });
    await expect(page.getByText(shown)).toBeVisible();
  });
});

test("a failed schedule or timezone shows the server's sentence", async ({ page }) => {
  const ws = { you: "lead@x.example", gmail_connected: true, sheet_id: "s", schedule_cron: "0 8 * * *", slack_channel: null,
    settings: { timezone: "Africa/Cairo" }, people: [], pending: [], unsent: [] };
  let sent: Record<string, unknown> = {};
  await page.route("**/api/admin/workspace", (r) => {
    if (r.request().method() === "GET") return r.fulfill(json(ws));
    sent = r.request().postDataJSON();
    return r.fulfill(json({ detail: "'Mars' isn't a timezone. Use a name such as Europe/Berlin. Nothing was saved." }, 400));
  });
  await page.goto("/admin");
  const tz = page.getByRole("combobox", { name: "Timezone" });
  await expect(tz).toHaveValue("Africa/Cairo");
  await tz.fill("Mars");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("isn't a timezone")).toBeVisible();
  expect(sent.timezone).toBe("Mars");
});

// ---- Cloudflare's bot check ----

test.describe("bot check", () => {
// without a site key in the build there is no check to test; CI builds with one and sets this
test.skip(!process.env.E2E_TURNSTILE, "built without a Turnstile site key");

const runNow = (page: Page) => page.getByTestId("run-now");
const step = (page: Page, name: string) => page.locator(`[data-testid="human-check"][data-step="${name}"]`);
const trouble = (page: Page) => page.getByTestId("human-problem");

for (const [code, says] of [["300030", "didn't finish"], ["300010", "didn't finish"], ["200500", "didn't finish"],
  ["600010", "couldn't confirm this browser"], ["110200", "a problem on our side"]]) {
  test(`bot check error ${code} is explained, and trying again works`, async ({ page }) => {
    await cloudflare(page, code, "pass");
    await page.goto("/");
    await expect(trouble(page)).toContainText(says);
    await expect(runNow(page)).toBeDisabled();
    await page.getByRole("button", { name: "Try the check again" }).click();
    await expect(runNow(page)).toBeEnabled();
    await expect(trouble(page)).toHaveCount(0);
    expect(await page.evaluate(() => (window as unknown as { removed: number }).removed)).toBe(1); // the old widget is gone
  });
}

test("a bot check that recovers by itself clears the message", async ({ page }) => {
  await cloudflare(page, "late");
  await page.goto("/");
  await expect(trouble(page)).toBeVisible();
  await expect(runNow(page)).toBeEnabled();
  await expect(trouble(page)).toHaveCount(0);
});

test("a bot check that can't be downloaded can be tried again", async ({ page }) => {
  await page.context().unroute("https://challenges.cloudflare.com/**");
  let blocked = true;
  await cloudflare(page, "pass");
  await page.route("https://challenges.cloudflare.com/**", (r) => (blocked ? r.abort() : r.fallback()));
  await page.goto("/");
  await expect(trouble(page)).toContainText("couldn't be downloaded");
  blocked = false;
  await page.getByRole("button", { name: "Try the check again" }).click();
  await expect(runNow(page)).toBeEnabled();
});

test("while the check runs, the button and a line below it show it's working", async ({ page }) => {
  await cloudflare(page, "silent");
  await page.goto("/");
  await expect(runNow(page)).toHaveText("Getting ready…");
  await expect(runNow(page)).toBeDisabled();
  await expect(step(page, "checking")).toContainText("Making sure you're human");
});

test("a check that passes quickly shows no message", async ({ page }) => {
  await cloudflare(page, "pass");
  await page.goto("/");
  await expect(runNow(page)).toHaveText("Run now");
  await page.waitForTimeout(2000);
  await expect(page.getByTestId("human-check")).toHaveCount(0);
});

test("when Cloudflare needs a tick, the page says so, then confirms it and clears up", async ({ page }) => {
  await cloudflare(page, "tick");
  await page.goto("/");
  await expect(step(page, "tick")).toContainText("tick the box below");
  await expect(runNow(page)).toHaveText("Run now"); // the wait is the visitor's, so nothing spins
  await expect(runNow(page)).toBeDisabled();
  await expect(step(page, "verified")).toBeVisible();
  await expect(runNow(page)).toBeEnabled();
  await expect(page.getByTestId("human-check")).toHaveCount(0);
});

test("a slow check offers another try", async ({ page }) => {
  await cloudflare(page, "silent", "pass");
  await page.goto("/");
  await step(page, "slow").getByRole("button", { name: "Try again" }).click();
  await expect(runNow(page)).toBeEnabled();
});

test("a refused run gets a fresh check, because a token works only once", async ({ page }) => {
  await cloudflare(page, "pass");
  const tokens: string[] = [];
  await page.route("**/api/demo/runs", (r) => {
    if (r.request().method() !== "POST") return r.continue();
    tokens.push(r.request().postDataJSON().turnstile_token);
    return r.fulfill(json({ detail: "Human check failed, please try again." }, 400));
  });
  await page.goto("/");
  for (let i = 0; i < 2; i++) {
    await expect(runNow(page)).toBeEnabled();
    await runNow(page).click();
    await expect(page.getByText("Human check failed").first()).toBeVisible();
  }
  expect(tokens).toEqual(["token-1", "token-2"]);
});

test("a visitor whose check fails can play the recorded run and use everything after it", async ({ page }) => {
  await cloudflare(page, "600010");
  await page.goto("/");
  await page.getByTestId("run-recorded").click();
  await expect(page.getByText("This is a recorded run.")).toBeVisible();
  await expect(page.getByTestId("summary-card")).toContainText("Drafts are ready for review", { timeout: 30_000 });
  await expect(runNow(page)).toBeDisabled(); // playing it doesn't count as passing the check
  await expect(trouble(page)).toBeVisible();
  await page.goto("/approvals");
  await card(page).getByTestId("approve").click();
  await expect(card(page)).toHaveAttribute("data-status", "sent", { timeout: 30_000 });
});

test("a check that hangs offers the recorded run too, and asks the server for exactly that", async ({ page }) => {
  await cloudflare(page, "silent");
  let sent: unknown;
  await page.route("**/api/demo/runs", (r) => {
    if (r.request().method() !== "POST") return r.continue();
    sent = r.request().postDataJSON();
    return r.fulfill(json({ detail: "The demo is restarting." }, 503));
  });
  await page.goto("/");
  await step(page, "slow").getByRole("button", { name: "Play the recorded run" }).click();
  await expect(page.getByText("The demo is restarting.")).toBeVisible();
  expect(sent).toEqual({ turnstile_token: null, recorded: true });
  expect(await page.evaluate(() => (window as unknown as { renders: number }).renders)).toBe(1); // the check was left alone
});
});

test("the tracker says where its tasks come from", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Built-in sample data. In real use, this is your Google Sheet.")).toBeVisible();
});

test("nothing can run before the visitor's sandbox exists, however slow the first answer is", async ({ page }) => {
  let posts = 0;
  let release = () => {};
  const held = new Promise<void>((r) => (release = r));
  await page.route("**/api/demo/runs", (r) => { if (r.request().method() === "POST") posts++; return r.continue(); });
  await page.route("**/api/demo/state", async (r) => { await held; await r.continue(); });
  await page.goto("/");
  await page.waitForTimeout(1500); // the bot check has long passed
  await expect(page.getByTestId("run-now")).toHaveText("Getting ready…");
  await expect(page.getByTestId("run-now")).toBeDisabled();
  await expect(page.getByRole("button", { name: "Reset demo" })).toBeDisabled();
  expect(posts).toBe(0);
  release();
  await page.getByTestId("run-now").click();
  await expect(page.getByTestId("summary-card")).toContainText("Drafts are ready for review", { timeout: 30_000 });
  await page.goto("/approvals");
  await expect(card(page)).toBeVisible(); // in the same sandbox
});
