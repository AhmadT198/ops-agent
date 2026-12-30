import { expect, type Page, test } from "@playwright/test";
import { localDay, nearbyDates } from "../lib/dates";
import { daysText, nextDay, parse, toCron } from "../lib/schedule";

const card = (page: Page, kind = "stakeholder_update") => page.getByTestId(`proposal-${kind}`).first();

/** Approving is press-and-hold: the button fills in 0.7 s. */
const HOLD = { delay: 900 };

/** With reduced motion the steps show as they arrive. `paced` watches them one at a time, as most visitors do (about 11 s). */
async function run(page: Page, paced = false) {
  if (!paced) await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await page.getByTestId("run-now").click();
  await expect(page.getByTestId("summary-card")).toContainText("Drafts are ready for review", { timeout: 30_000 });
  if (!paced) {
    await settled(page);
    await page.emulateMedia({ reducedMotion: null });
  }
}

/** The page holds its place for a second after it arrives. Playwright's own scrolling isn't a visitor's, so until then
 * the page pulls back from it, and on a slow machine a click never lands. Counted like glide.ts does: at most 0.05 s a frame. */
const settled = (page: Page) => page.evaluate(() => new Promise<void>((done) => {
  let y = scrollY, then = performance.now(), still = 0;
  const look = (now: number) => {
    still = Math.abs(scrollY - y) < 0.5 ? still + Math.min(0.05, (now - then) / 1000) : 0;
    y = scrollY;
    then = now;
    if (still > 1.2) done();
    else requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
}));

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
  await run(page, true);
  await expect(page.getByTestId("sheet").getByText("days late")).toHaveCount(3); // the code marked the overdue rows
  await page.goto("/approvals");
  await card(page).getByTestId("edit").click();
  const box = card(page).getByTestId("edit-box");
  await expect(box).toBeFocused();
  await box.fill((await box.inputValue()) + "\nP.S. Preview on Thursday.");
  await expect(card(page).getByTestId("simulate-crash")).toHaveCount(0); // tucked away until asked for
  await card(page).getByTestId("try-break").click();
  await card(page).getByTestId("simulate-crash").check();
  await card(page).getByTestId("approve").click(HOLD);
  await expect(card(page)).toHaveAttribute("data-status", "sent", { timeout: 30_000 });
  const followups = page.getByTestId("proposal-followup_email");
  await followups.nth(0).getByTestId("approve").click(HOLD);
  await expect(followups.nth(0)).toHaveAttribute("data-status", "sent", { timeout: 30_000 });
  await followups.nth(1).getByTestId("reject").click();
  await followups.nth(1).getByTestId("reject-reason").fill("Two lines, please.");
  await page.keyboard.press("Enter"); // Enter submits
  await expect(followups.nth(1)).toHaveAttribute("data-status", "rejected");
  await expect(page.getByTestId("summary-card")).toHaveAttribute("data-status", "complete");

  await page.goto("/outbox");
  await expect(page.getByTestId("outbox-item")).toHaveCount(2);
  await expect(page.getByTestId("dup-count")).toHaveText("0");
  await expect(page.getByTestId("recovery")).toHaveText(
    ["The app crashed after sending. It restarted, saw the email had already gone, and didn't send it again."]);
  await page.getByRole("button", { name: "Try sending it again" }).first().click();
  await expect(page.getByTestId("skipped-safely")).toHaveText("It had already gone, so nothing was sent again.");
  await expect(page.getByTestId("dup-count")).toHaveText("0");

  await page.goto("/runs");
  await expect(page.getByTestId("trace")).toContainText("Demo visitor approved the client update to Demo Customer");
  await expect(page.getByTestId("trace")).toContainText("marked sent without resending");
  // a tool's row opens to what the agent gave it and what came back
  const drafted = page.getByTestId("trace").locator('li[data-kind="tool_end"]').filter({ hasText: "Drafted follow-up for Demo Writer" });
  await drafted.getByRole("button").click();
  await expect(drafted.locator("pre").filter({ hasText: /^input/ })).toContainText("Hi Demo Writer");
  await expect(drafted.locator("pre").filter({ hasText: /^output/ })).toContainText("pending human approval");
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

  await card(page).getByTestId("approve").click(HOLD);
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
  await card(page).getByTestId("approve").click(HOLD);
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

// ---- the guided demo on the home page ----

test("the whole demo can be done on the home page, one draft at a time", async ({ page }) => {
  await run(page);
  const stack = page.getByTestId("stack");
  const draft = stack.locator("article");
  await expect(draft).toHaveCount(1);
  const first = await draft.getByRole("heading").textContent();
  await stack.getByTestId("try-break").click();
  await stack.getByTestId("simulate-crash").check();
  await stack.getByTestId("approve").click(HOLD);
  await expect(draft.getByRole("heading")).not.toHaveText(first!); // the next one comes up by itself
  await expect(page.getByTestId("summary-card")).toContainText("2 of 3 drafts still to decide");
  await expect(page.getByTestId("sent").getByTestId("outbox-item")).toHaveCount(1);
  await stack.getByTestId("approve").click(HOLD);
  await expect(page.getByTestId("summary-card")).toContainText("1 of 3 drafts still to decide");
  await expect(draft).toHaveAttribute("data-status", "pending");
  await stack.getByTestId("reject").click();
  await stack.getByTestId("confirm-reject").click();
  await expect(stack).toHaveCount(0);
  await expect(page.getByTestId("summary-card")).toHaveAttribute("data-status", "complete");
  const sent = page.getByTestId("sent");
  await expect(sent).toContainText("1 rejected draft was not sent.");
  await expect(sent.locator('[data-state="sent"]')).toHaveCount(2, { timeout: 30_000 });
  await expect(sent.getByTestId("recovery")).toHaveCount(1);
  await expect(sent.getByTestId("retry-send")).toHaveCount(0); // that experiment is on the Outbox page
  await sent.getByRole("button", { name: "Read email" }).first().click();
  await expect(sent.getByText("Demo Customer").last()).toBeVisible();

  // and it leads on, to the end
  const next = page.getByTestId("next-step").filter({ visible: true });
  await next.getByRole("link", { name: "Go to the Outbox" }).click();
  await expect(page).toHaveURL(/\/outbox$/);
  await page.getByTestId("retry-send").filter({ visible: true }).first().click();
  await expect(page.getByTestId("skipped-safely")).toBeVisible();
  await expect(next).toBeInViewport({ ratio: 1 });
  await next.getByRole("link", { name: "See every step" }).click();
  await expect(page).toHaveURL(/\/runs\?id=/);
  await expect(page.getByTestId("trace")).toBeVisible();
  await expect(next).toContainText("That's the whole demo");
  await next.getByRole("link", { name: "Back to the start" }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByTestId("run-now")).toBeEnabled();

  await page.getByTestId("run-now").click(); // a second run starts the guide afresh
  await expect(page.getByTestId("summary-card").filter({ visible: true })).toContainText("Drafts are ready for review", { timeout: 30_000 });
  await expect(draft).toHaveAttribute("data-status", "pending");
  await expect(sent).toHaveCount(0);
});

test("approving takes a full press: a tap or sliding off sends nothing, and the keyboard needs one press", async ({ page }) => {
  await run(page);
  const stack = page.getByTestId("stack");
  const approve = stack.getByTestId("approve");
  const decisions: unknown[] = [];
  page.on("request", (r) => { if (r.url().endsWith("/decision")) decisions.push(r.postDataJSON()); });
  await approve.click();
  await expect(stack.getByText("Hold the button until it fills.")).toBeVisible();
  await approve.hover();
  await page.mouse.down();
  await expect(approve).toHaveAttribute("data-holding", "true");
  await page.mouse.move(5, 5, { steps: 5 });
  await expect(approve).toHaveAttribute("data-holding", "false");
  await page.waitForTimeout(1000);
  await page.mouse.up();
  expect(decisions).toEqual([]);
  await approve.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByTestId("summary-card")).toContainText("2 of 3 drafts still to decide");
  expect(decisions).toHaveLength(1);
  await expect(stack.locator("article")).toHaveAttribute("data-status", "pending"); // the next draft
  await expect(stack.locator("article")).toBeFocused(); // and the keyboard came along
});

/** Panels the menu covers in part. A small one has to be gone by then; a tall one dissolves right at the menu's edge. */
const cutByMenu = (page: Page) => page.evaluate(() => {
  const menu = document.querySelector("header nav")!.getBoundingClientRect().bottom;
  return [...document.querySelectorAll("main .card, main .stack")].filter((el) => {
    const { top, bottom, height } = el.getBoundingClientRect();
    if (!height || bottom <= 0 || top >= menu) return false;
    const css = getComputedStyle(el), shown = Number(css.getPropertyValue("--show") || 1);
    if (shown < 0.02) return false;
    const seen = (bottom - menu) / height;
    return css.maskImage === "none" || (height < 260 ? seen < 0.8 : bottom - menu < 72);
  }).map((el) => el.textContent!.slice(0, 40));
});
/** Where the draft sits: `middle` is how far its centre is from the centre of the space below the menu. */
const place = (page: Page) => page.evaluate(() => {
  const menu = document.querySelector("header nav")!.getBoundingClientRect().bottom;
  const box = document.querySelector('[data-testid="stack"]')!.getBoundingClientRect();
  const space = innerHeight - menu;
  const card = document.querySelector('[data-testid="stack"] article')!.getBoundingClientRect();
  const above = document.querySelector('[data-testid="summary-card"]')!.getBoundingClientRect();
  const both = box.bottom - above.top < space - 28; // then the two are centred together
  const top = both ? above.top : box.top;
  return { fits: box.height < space - 12, middle: Math.abs((top + box.bottom) / 2 - menu - space / 2), top: card.top - menu, };
});
async function wellPlaced(page: Page) {
  await expect(async () => {
    const a = await place(page);
    await page.waitForTimeout(150);
    const b = await place(page);
    expect(Math.abs(a.top - b.top)).toBeLessThan(1); // standing still
    expect(await cutByMenu(page)).toEqual([]);
    if (b.fits) expect(b.middle).toBeLessThan(12);
    else {
      expect(b.top).toBeGreaterThanOrEqual(0); // not under the menu
      expect(b.top).toBeLessThan(45);
    }
    return b;
  }).toPass({ timeout: 12_000 });
  return place(page);
}
/** Press something where it is. Playwright's own click scrolls to it first, which would hide a page that doesn't. */
async function pressInPlace(page: Page, what: ReturnType<Page["locator"]>, hold = 0) {
  const b = (await what.boundingBox())!;
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
  await page.mouse.down();
  await page.waitForTimeout(hold);
  await page.mouse.up();
}
/** Like a person: turn the wheel until it is 90 px above the bottom of the screen. */
async function wheelTo(page: Page, what: ReturnType<Page["locator"]>) {
  await page.mouse.move(20, 300);
  await page.mouse.wheel(0, await what.evaluate((el) => el.getBoundingClientRect().bottom - innerHeight + 90));
  await page.waitForTimeout(200);
}

for (const [name, width, height] of [["a large screen", 1920, 1080], ["a laptop", 1440, 800], ["a phone", 390, 844]] as const) {
  test(`on ${name} every draft comes to the middle of the screen, or right under the menu if it is taller`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await run(page, true);
    const stack = page.getByTestId("stack");
    const first = await wellPlaced(page);
    if (height === 1080) expect(first.fits).toBe(true);
    for (const left of [2, 1]) {
      await wheelTo(page, stack.getByTestId("approve"));
      await pressInPlace(page, stack.getByTestId("approve"), 900);
      await expect(page.getByTestId("summary-card")).toContainText(`${left} of 3 drafts still to decide`);
      await expect(stack.locator("article")).toHaveAttribute("data-status", "pending");
      await wellPlaced(page);
    }
    await wheelTo(page, stack.getByTestId("approve"));
    const above = () => page.getByTestId("summary-card").evaluate((el) => (el as HTMLElement).offsetHeight);
    const was = await above();
    await pressInPlace(page, stack.getByTestId("approve"), 900);
    await expect(stack.locator("article")).not.toHaveAttribute("data-status", "pending");
    expect(await above()).toBeLessThanOrEqual(was); // it must not grow and push the draft away
    await expect(stack).toHaveCount(0);
    await expect(page.getByTestId("summary-card")).toBeInViewport({ ratio: 1 }); // then what came of it
    await expect(page.getByTestId("next-step").getByRole("link")).toBeInViewport({ ratio: 1 }); // and where to go now
  });
}

for (const [name, width, height] of [["a laptop", 1440, 800], ["a phone", 390, 664]] as const) {
  test(`on ${name} the menu never covers half a panel, wherever the page is scrolled to`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await run(page);
    await page.getByTestId("stack").getByTestId("approve").click(HOLD); // so that every panel is there
    await expect(page.getByTestId("sent").getByTestId("outbox-item")).toHaveCount(1);
    await page.waitForTimeout(3000);
    for (const path of ["/", "/outbox", "/runs"]) {
      if (path !== "/") await page.goto(path);
      await expect(page.locator("main .card").nth(1)).toBeVisible();
      await page.waitForTimeout(400);
      const end = await page.evaluate(() => Math.min(2600, document.documentElement.scrollHeight - innerHeight));
      for (let y = 0; y <= end; y += 67) {
        await page.evaluate((y) => scrollTo(0, y), y);
        await expect.poll(() => cutByMenu(page), { message: `${path} at ${y}`, intervals: [50, 100, 200], timeout: 2000 }).toEqual([]);
      }
      await page.evaluate(() => scrollTo(0, 0));
      await expect(page.locator("main .card[data-under]")).toHaveCount(0); // and all of them are back at the top
    }
  });
}

test("each kind of trace step has its own colour and icon, and a person's decision stands out", async ({ page }) => {
  await run(page);
  await page.getByTestId("stack").getByTestId("approve").click(HOLD);
  await expect(page.getByTestId("sent").locator('[data-state="sent"]')).toHaveCount(1, { timeout: 30_000 });
  await page.goto("/runs");
  await expect(page.getByTestId("trace").locator('li[data-kind="decision"]')).toHaveCount(1);
  const looks = await page.getByTestId("trace").locator("li").evaluateAll((rows) => rows.map((r) => {
    const mark = r.querySelector('[data-testid="mark"]')!;
    return [(r as HTMLElement).dataset.kind!, getComputedStyle(mark).backgroundColor, mark.innerHTML];
  }));
  const kinds = [...new Set(looks.map((l) => l[0]))];
  expect(kinds.length).toBeGreaterThanOrEqual(6);
  for (const part of [1, 2]) expect(new Set(kinds.map((k) => looks.find((l) => l[0] === k)![part])).size).toBe(kinds.length);
});

test("with every draft rejected, the next step skips the empty Outbox", async ({ page }) => {
  await run(page);
  const stack = page.getByTestId("stack");
  for (let i = 0; i < 3; i++) {
    await expect(stack.locator("article")).toHaveAttribute("data-status", "pending");
    await stack.getByTestId("reject").click();
    await stack.getByTestId("confirm-reject").click();
    await expect(stack.locator('article[data-status="rejected"]')).toBeVisible();
    await expect(stack.locator('article[data-status="rejected"]')).toHaveCount(0);
  }
  await expect(page.getByTestId("next-step").getByRole("link")).toHaveText(/See every step/);
  await page.goto("/approvals"); // the same when the drafts are decided there
  await expect(page.getByTestId("next-step").getByRole("link")).toHaveText(/See every step/);
});

test("someone who scrolls away after deciding isn't pulled to the next draft, and a visit alone moves nothing", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 800 });
  await run(page);
  await page.reload();
  await expect(page.getByTestId("stack")).toBeVisible();
  await page.waitForTimeout(1500);
  expect(await page.evaluate(() => scrollY)).toBe(0);
  const stack = page.getByTestId("stack");
  await wheelTo(page, stack.getByTestId("approve"));
  await pressInPlace(page, stack.getByTestId("approve"), 900);
  await page.waitForTimeout(500);
  await page.mouse.wheel(0, 3000);
  await page.waitForTimeout(300);
  await expect(page.getByTestId("summary-card")).toContainText("2 of 3 drafts still to decide");
  await expect(stack.locator("article")).toHaveAttribute("data-status", "pending");
  await page.waitForTimeout(1500);
  expect((await place(page)).top).toBeLessThan(-200);
});

test("something folding away above while the page grows below doesn't stop it on its way to the draft", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await expect(page.getByTestId("run-now")).toBeEnabled();
  // the browser shifts the page to make up for it, while its height stays the same: that isn't a person dragging the scrollbar
  await page.evaluate(() => {
    const [above, below] = [0, 1].map(() => Object.assign(document.createElement("div"), { style: "flex:none;height:0" }));
    above.style.height = "150px";
    document.body.prepend(above);
    document.body.append(below);
    let n = 0;
    const fold = () => {
      if (document.querySelector('[data-testid="stack"]')) n++;
      above.style.height = `${150 - Math.min(n, 50) * 3}px`;
      below.style.height = `${Math.min(n, 50) * 3}px`;
      if (n < 50) requestAnimationFrame(fold);
    };
    fold();
  });
  await page.getByTestId("run-now").click();
  await expect(page.getByTestId("stack")).toBeVisible({ timeout: 60_000 });
  await expect(page.getByTestId("stack").getByTestId("approve")).toBeInViewport({ ratio: 1, timeout: 6000 });
});

test("in a low window, where the steps start below the screen, the page still follows them and goes on to the draft", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 600 });
  await page.goto("/");
  await expect(page.getByTestId("run-now")).toBeEnabled();
  await pressInPlace(page, page.getByTestId("run-now"));
  await expect(page.getByTestId("stack")).toBeVisible({ timeout: 60_000 });
  await wellPlaced(page);
});

for (const [name, width, height] of [["a laptop", 1440, 900], ["a phone", 390, 844]] as const) {
  test(`on ${name}, saving an edit with the reason open leaves the approve button on screen`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await run(page);
    const card = page.getByTestId("stack").locator("article");
    await card.getByRole("button", { name: "Why this draft" }).click();
    await card.getByTestId("edit").click();
    await card.getByTestId("edit-box").fill("Hi Demo Customer,\n\n" + "One more line about the plan for Monday.\n\n".repeat(8) + "Thanks,\nDemo Lead");
    await wheelTo(page, card.getByRole("button", { name: "Save draft" }));
    await pressInPlace(page, card.getByRole("button", { name: "Save draft" }));
    await expect(card.getByTestId("edit")).toBeVisible();
    await page.waitForTimeout(2500);
    await expect(card.getByTestId("approve")).toBeInViewport({ ratio: 1, timeout: 1000 });
  });
}

test("dragging the scrollbar stops the page's own movement too", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 800 });
  await run(page);
  const stack = page.getByTestId("stack");
  await wheelTo(page, stack.getByTestId("approve"));
  await pressInPlace(page, stack.getByTestId("approve"), 900);
  await page.waitForTimeout(400); // on its way back to the top of the draft
  // a drag moves the page a little on every frame, and the page gets no wheel, touch or key event
  const pulled = await page.evaluate(() => new Promise<number>((done) => {
    let y = scrollY, tall = 0, n = 0, sum = 0;
    const until = performance.now() + 5000;
    const look = () => {
      const now = document.documentElement.scrollHeight;
      if (n++ < 50) scrollTo(0, (y += 12));
      else {
        if (now === tall) sum += Math.abs(scrollY - y); // when the next draft comes, the browser moves the page itself: not counted
        y = scrollY;
      }
      tall = now;
      if (performance.now() < until) requestAnimationFrame(look);
      else done(sum);
    };
    look();
  }));
  expect(pulled).toBeLessThan(20);
});

for (const [name, width, height] of [["a laptop", 1440, 800], ["a phone", 390, 664]] as const) {
  test(`on ${name} what opens comes into view, smoothly`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await run(page);
    const stack = page.getByTestId("stack");
    const why = stack.getByRole("button", { name: "Why this draft" });
    await expect(why).toHaveAttribute("aria-expanded", "false");
    await expect(stack.getByTestId("evidence")).toHaveCount(0);
    await page.waitForTimeout(1500);
    await wheelTo(page, why);
    await page.evaluate(() => {
      const ys: number[] = ((window as unknown as { ys: number[] }).ys = []);
      const look = () => { ys.push(scrollY); requestAnimationFrame(look); };
      look();
    });
    await pressInPlace(page, why);
    await expect(why).toBeInViewport({ ratio: 1 });
    await expect(stack.getByTestId("evidence")).toBeInViewport({ ratio: 0.99 });
    await page.waitForTimeout(1200);
    const steps = await page.evaluate(() => (window as unknown as { ys: number[] }).ys.map((y, i, a) => Math.abs(y - (a[i - 1] ?? y))));
    expect(Math.max(...steps)).toBeLessThan(90);
    expect(steps.filter((d) => d > 0).length).toBeGreaterThan(10);
    await expect(stack.getByTestId("approve")).toBeInViewport({ ratio: 1 }); // read why, then decide, without scrolling
    await expect(why).toBeInViewport({ ratio: 1 });
    await pressInPlace(page, why); // closing it goes back to the draft
    await expect(stack.getByTestId("evidence")).toHaveCount(0);
    await wellPlaced(page);

    await wheelTo(page, stack.getByTestId("edit"));
    await pressInPlace(page, stack.getByTestId("edit"));
    await expect(stack.getByTestId("edit-box")).toBeFocused();
    await page.waitForTimeout(1500);
    const top = await stack.getByTestId("edit-box").evaluate((el) => el.getBoundingClientRect().top);
    expect(top).toBeGreaterThan(68);
    expect(top).toBeLessThan(height / 2);
  });
}

test("emails, trace rows, threads, steps and runs come into view when opened", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 664 });
  await run(page);
  const stack = page.getByTestId("stack");
  await stack.getByTestId("approve").click(HOLD);
  await expect(page.getByTestId("sent").getByTestId("outbox-item")).toHaveCount(1);
  await page.waitForTimeout(3500);
  const opens = async (button: ReturnType<Page["locator"]>, seen: ReturnType<Page["locator"]>, ratio = 0.99) => {
    await wheelTo(page, button);
    await pressInPlace(page, button);
    await expect(seen).toBeInViewport({ ratio });
    await page.waitForTimeout(1200);
    await expect(seen).toBeInViewport({ ratio }); // and it stays
  };
  await opens(page.getByRole("button", { name: /^Show \d+ email threads/ }), page.locator(".panel").first(), 0.5);
  await opens(page.getByRole("button", { name: /^Show the \d+ steps/ }), page.getByTestId("progress").locator("li").first());
  await page.goto("/outbox");
  const mail = page.getByTestId("outbox-item").first();
  await expect(mail).toBeVisible();
  await opens(mail.getByRole("button", { name: "Read email" }), mail.locator("p.panel"), 0.3); // taller than a phone, so its start
  expect(await mail.evaluate((el) => el.getBoundingClientRect().top)).toBeGreaterThan(60);
  await page.goto("/runs");
  const row = page.getByTestId("trace").locator('li[data-kind="tool_end"]').nth(3);
  await expect(row).toBeVisible();
  await opens(row.getByRole("button"), row.locator("pre").first(), 0.6);
  await page.evaluate(() => scrollTo(0, 0));
  await pressInPlace(page, page.locator("aside li button").first());
  await expect(page.getByTestId("summary-card")).toBeInViewport({ ratio: 0.9 });
});

test("closing what you opened puts the page back where it was", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 664 });
  await run(page);
  await page.getByTestId("stack").getByTestId("approve").click(HOLD);
  const sent = page.getByTestId("sent").getByTestId("outbox-item");
  await expect(sent).toHaveCount(1);
  await expect(sent).toHaveAttribute("data-state", "sent", { timeout: 30_000 }); // from then on it keeps its size
  await page.waitForTimeout(3500);
  const thereAndBack = async (open: ReturnType<Page["locator"]>, close = open) => {
    await wheelTo(page, open);
    const top = (l: typeof open) => l.evaluate((el) => el.getBoundingClientRect().top);
    const was = await top(open);
    await pressInPlace(page, open);
    await page.waitForTimeout(1800);
    expect(Math.abs((await top(close)) - was)).toBeGreaterThan(40); // opening moved the page
    await pressInPlace(page, close);
    await expect(async () => expect(Math.abs((await top(open)) - was)).toBeLessThan(4)).toPass({ timeout: 6000 });
    await page.waitForTimeout(1200);
    expect(Math.abs((await top(open)) - was)).toBeLessThan(4); // and it stays there
  };
  await thereAndBack(sent.getByRole("button", { name: /Read email|Hide/ }));
  await page.goto("/runs");
  const row = page.getByTestId("trace").locator('li[data-kind="tool_end"]').first().getByRole("button");
  await expect(row).toBeVisible();
  await thereAndBack(row);
});

test("the trace starts with the latest step, and a recorded run says why its times are equal", async ({ page }) => {
  await run(page);
  await page.getByTestId("stack").getByTestId("reject").click();
  await page.getByTestId("stack").getByTestId("confirm-reject").click();
  await expect(page.getByTestId("summary-card")).toContainText("2 of 3 drafts still to decide");
  await page.goto("/runs");
  const rows = page.getByTestId("trace").locator("li");
  await expect(rows.first()).toHaveAttribute("data-kind", "decision");
  await expect(rows.last()).toContainText("Reading tracker");
  await expect(page.getByTestId("recorded-note")).toContainText("answers were saved earlier");
});

test("a model step shows how much history it had, the latest prompt in full, and what it decided", async ({ page }) => {
  await run(page);
  await page.goto("/runs");
  const rows = page.getByTestId("trace").locator('li[data-kind="llm"]');
  await expect(rows.first()).toBeVisible();
  await rows.last().getByRole("button").click(); // the first reply
  await expect(rows.last().getByTestId("model-read")).toContainText("Homepage hero copy");
  await expect(rows.last().getByTestId("model-decided")).toContainText("Call ");
  await rows.first().getByRole("button").click(); // the last reply
  const read = rows.first().getByTestId("model-read");
  await expect(read).toContainText(/\d+ messages from the chat history loaded/);
  await expect(read).toContainText("status: pending human approval");
  await rows.nth(-2 + (await rows.count())).getByRole("button").click(); // the second reply: the overdue tasks, in full
  const second = rows.nth(-2 + (await rows.count())).getByTestId("model-read");
  await expect(second).toContainText("notes: Waiting on final tagline from brand doc");
  await expect(second).not.toContainText("{"); // no raw code
  const box = second.getByRole("group", { name: "Latest prompt" });
  await expect(box).toHaveAttribute("data-more"); // says there is more below
  await page.waitForTimeout(1500);
  await box.hover();
  const pageWas = await page.evaluate(() => scrollY);
  await page.mouse.wheel(0, 200);
  await expect.poll(() => box.evaluate((el) => el.scrollTop)).toBeGreaterThan(100);
  expect(Math.abs((await page.evaluate(() => scrollY)) - pageWas)).toBeLessThan(4); // the box scrolled, not the page
  await box.press("End");
  await expect(box).not.toHaveAttribute("data-more");
});

test("a run saved before prompts were kept still shows the latest prompt", async ({ page }) => {
  await run(page);
  await page.route("**/api/runs/*/trace", async (r) => {
    const res = await r.fetch();
    const body = await res.json();
    for (const e of body.events) if (e.kind === "llm") e.input = { messages: 12 };
    await r.fulfill({ response: res, json: body });
  });
  await page.goto("/runs");
  const row = page.getByTestId("trace").locator('li[data-kind="llm"]').first();
  await row.getByRole("button").click();
  await expect(row.getByTestId("model-read")).toContainText("11 messages from the chat history loaded");
  await expect(row.getByTestId("model-read")).toContainText("status: pending human approval");
});

test("on the Approvals page the next waiting draft comes up after a decision", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 800 });
  await approvals(page);
  const all = page.locator("article");
  await wheelTo(page, all.first().getByTestId("approve"));
  await pressInPlace(page, all.first().getByTestId("approve"), 900);
  await expect(async () => {
    const top = await all.nth(1).evaluate((el) => el.getBoundingClientRect().top);
    expect(top).toBeGreaterThan(68);
    expect(top).toBeLessThan(200);
  }).toPass({ timeout: 8000 });
});

test("steps that arrive all at once are shown one at a time, and the page glides", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 700 });
  await page.goto("/");
  await expect(page.getByTestId("run-now")).toBeEnabled();
  await page.evaluate(() => {
    const seen: number[][] = ((window as unknown as { seen: number[][] }).seen = []);
    const look = () => {
      seen.push([performance.now(), document.querySelectorAll('[data-testid="progress"] li').length, scrollY]);
      requestAnimationFrame(look);
    };
    look();
  });
  await page.getByTestId("run-now").click();
  await expect(page.getByTestId("stack")).toBeVisible({ timeout: 30_000 });
  await page.waitForTimeout(3000);
  const seen = await page.evaluate(() => (window as unknown as { seen: number[][] }).seen);
  const added = seen.filter((x, i) => i && x[1] > seen[i - 1][1]);
  expect(added.length).toBeGreaterThan(8);
  for (let i = 1; i < seen.length; i++) expect(seen[i][1] - seen[i - 1][1]).toBeLessThanOrEqual(1); // never two in one go
  for (let i = 1; i < added.length; i++) expect(added[i][0] - added[i - 1][0]).toBeGreaterThan(200);
  const moves = seen.slice(1).map((x, i) => Math.abs(x[2] - seen[i][2])).filter((d) => d > 0);
  expect(moves.length).toBeGreaterThan(20); // many small moves,
  expect(Math.max(...moves)).toBeLessThan(250); // not one leap
});

/** A live run that fails after some steps, and the recorded run that takes over. */
async function takeover(page: Page, live: string[], recorded: string[]) {
  const trace = (label: string, seq: number) => ({ type: "trace", seq, kind: "tool_end", name: "x", label });
  const body = [...live.map((l, i) => trace(l, i + 1)), { type: "notice", message: "This is a recorded run." }, ...recorded.map((l, i) => trace(l, i + 101))]
    .map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  await page.route("**/api/demo/runs", (r) => r.request().method() === "POST" ? r.fulfill({ status: 200, contentType: "text/event-stream", body }) : r.continue());
  await page.goto("/");
  await expect(page.getByTestId("run-now")).toBeEnabled();
  await page.evaluate(() => {
    const seen: string[] = ((window as unknown as { lists: string[] }).lists = []);
    const look = () => {
      const now = [...document.querySelectorAll('[data-testid="progress"] li')].map((x) => x.textContent).join("|");
      if (seen.at(-1) !== now) seen.push(now);
      requestAnimationFrame(look);
    };
    look();
  });
  await page.getByTestId("run-now").click();
  await expect(page.getByText("The connection was lost before the run finished")).toBeVisible({ timeout: 15_000 }); // all of it was shown
  return page.evaluate(() => (window as unknown as { lists: string[] }).lists);
}

test("when the recorded run takes over, the list carries on instead of starting again", async ({ page }) => {
  const lists = await takeover(page, ["A", "B", "C"], ["A", "B", "C", "D", "E"]);
  expect(lists).toEqual(["", "A", "A|B", "A|B|C", "A|B|C|D", "A|B|C|D|E"]);
  await expect(page.getByText("This is a recorded run.")).toBeVisible();
});

test("steps only the failed live run took don't stay in the recorded run's list", async ({ page }) => {
  await takeover(page, ["A", "B", "live only", "live too"], ["A", "B", "C"]);
  await expect(page.getByTestId("progress").locator("li")).toHaveText(["A", "B", "C"]);
});

test("scrolling while the page moves on to the drafts stops it", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 700 });
  await run(page, true);
  await page.mouse.move(700, 300);
  for (let i = 0; i < 8; i++) await page.mouse.wheel(0, -120);
  await page.waitForTimeout(1500); // whatever the fold still does to the page
  const at = await page.evaluate(() => scrollY);
  await page.waitForTimeout(1000);
  expect(await page.evaluate(() => scrollY)).toBe(at);
  expect(await page.getByTestId("summary-card").evaluate((el) => el.getBoundingClientRect().top)).toBeGreaterThan(160);
});

/** A run whose steps arrive one at a time, as a live one's do. */
async function slowRun(page: Page, steps: number, gap = 350) {
  await page.addInitScript(([steps, gap]) => {
    const real = window.fetch;
    window.fetch = (url, init) => {
      if (init?.method !== "POST" || !String(url).endsWith("/api/demo/runs")) return real(url, init);
      let n = 0;
      return Promise.resolve(new Response(new ReadableStream({
        async pull(c) {
          await new Promise((r) => setTimeout(r, gap));
          if (n++ < steps) c.enqueue(new TextEncoder().encode(`data: ${JSON.stringify({ type: "trace", seq: n, kind: "tool_end", name: "x", label: `Step ${n}` })}\n\n`));
          // and then it keeps working
        },
      }), { status: 200 }));
    };
  }, [steps, gap]);
  await page.goto("/");
  await page.getByTestId("run-now").click();
}
const lastStep = (page: Page) => page.getByTestId("progress").locator("li").last();

for (const [name, width, height] of [["a computer", 1440, 700], ["a phone", 390, 664]] as const) {
  test(`on ${name} the page follows the agent's newest step`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await slowRun(page, 14);
    for (const n of [3, 8, 14]) {
      await expect(page.getByText(`Step ${n}`, { exact: true })).toBeInViewport({ ratio: 1, timeout: 8000 });
    }
    await expect(lastStep(page)).toHaveText("Step 14");
    await expect(lastStep(page)).toBeInViewport({ ratio: 1 });
  });
}

test("someone who scrolls away from the steps is left alone, until they scroll back", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 700 });
  await slowRun(page, 24);
  await expect(page.getByText("Step 6", { exact: true })).toBeInViewport({ timeout: 8000 });
  await page.mouse.move(700, 300);
  for (let i = 0; i < 12; i++) await page.mouse.wheel(0, -120); // notch by notch, as a wheel does, during the page's own glide
  await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
  await expect(page.getByText("Step 15", { exact: true })).toBeAttached({ timeout: 8000 }); // several more steps came
  expect(await page.evaluate(() => scrollY)).toBe(0);
  const back = await lastStep(page).evaluate((el) => el.getBoundingClientRect().bottom - innerHeight + 60);
  await page.mouse.wheel(0, back);
  await expect(lastStep(page)).toHaveText("Step 24", { timeout: 12_000 });
  await expect(lastStep(page)).toBeInViewport({ ratio: 1 });
});

test("the dates behind the page are never more than nine days away", async () => {
  for (const day of ["2026-12-23", "2026-12-31", "2027-01-01", "2028-02-29", "2027-03-28", "2027-10-31"]) {
    const [y, m, d] = day.split("-").map(Number);
    const dates = nearbyDates(day);
    expect(new Set(dates.map((x) => x.tidy)).size).toBe(dates.length);
    for (const x of dates) {
      const gaps = [y - 1, y, y + 1].map((year) => Math.round((Date.parse(`${x.tidy} ${year} 12:00 UTC`) - Date.UTC(y, m - 1, d, 12)) / 86_400_000));
      const gap = gaps.reduce((a, b) => (Math.abs(b) < Math.abs(a) ? b : a));
      expect(Math.abs(gap), `${x.tidy} seen on ${day}`).toBeLessThanOrEqual(9);
      if (x.kind === "late") expect(gap).toBeLessThan(0);
      if (x.kind === "soon") expect(gap).toBeGreaterThan(0);
    }
  }
  expect(localDay(new Date(2027, 0, 1, 0, 5))).toBe("2027-01-01");
});

test("the background counts from the visitor's day, moves on at midnight, and tidies up after a run", async ({ page }) => {
  await page.clock.install({ time: new Date(2027, 11, 31, 23, 58) });
  await page.goto("/");
  const typed = page.locator(".dates-typed");
  await expect(typed).toContainText("2027-12"); // late ones are still in the old year
  await expect(page.locator(".dates-tidy")).toContainText("9 Jan");
  await expect(page.locator(".dates-tidy")).not.toContainText("10 Jan");
  await expect(page.getByTestId("dates")).toHaveAttribute("data-tidy", "false");
  await page.clock.runFor(4 * 60_000);
  await expect(page.locator(".dates-tidy")).toContainText("10 Jan");
});

test("the dates are tidied once the agent has read them, and the ops lead's page has none", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("dates")).toHaveAttribute("data-tidy", "false");
  await run(page);
  await expect(page.getByTestId("dates")).toHaveAttribute("data-tidy", "true");
  await page.goto("/admin");
  await expect(page.getByTestId("dates")).toHaveCount(0);
});

test("the drifting dates can be stopped, and the button goes once they stand still", async ({ page }) => {
  await page.goto("/");
  const left = () => page.locator(".dates-typed p").first().evaluate((el) => el.getBoundingClientRect().left);
  const moved = async () => { const a = await left(); await page.waitForTimeout(600); return Math.abs((await left()) - a); };
  const pause = page.getByTestId("pause-dates");
  await expect(pause).toHaveText("Pause background");
  expect(await moved()).toBeGreaterThan(1);
  await pause.click();
  await expect(pause).toHaveText("Play background");
  await expect.poll(moved).toBe(0); // the frame in flight may still land
  await pause.click();
  expect(await moved()).toBeGreaterThan(1);
  await run(page);
  await expect(pause).toHaveCount(0);
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.reload();
  await expect(page.getByTestId("run-now")).toBeVisible();
  await expect(pause).toBeHidden();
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
  await card(page).getByTestId("approve").click(HOLD);
  await expect(page.getByText("Sending is delayed and will start by itself")).toBeVisible();
});

test("a server error on approve is readable and leaves the draft as it was", async ({ page }) => {
  await approvals(page);
  await page.route("**/api/proposals/*/decision", (r) => r.fulfill({ status: 502, body: "<html>bad gateway</html>" }));
  await card(page).getByTestId("approve").click(HOLD);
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
  await card(page).getByTestId("approve").click(HOLD);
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

for (const [when, paced] of [["just after the page arrives at the drafts", false], ["while the agent works", true]] as const) {
  test(`what Tab moves to stays on screen ${when}`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 800 });
    if (!paced) await page.emulateMedia({ reducedMotion: "reduce" });
    await page.goto("/");
    await page.getByTestId("run-now").click();
    if (paced) await expect.poll(() => page.evaluate(() => scrollY), { timeout: 20_000 }).toBeGreaterThan(400);
    else await expect(page.getByTestId("summary-card")).toContainText("Drafts are ready for review", { timeout: 30_000 });
    await page.keyboard.press("Tab"); // on from Run now, which is above the screen by now
    const focused = page.locator(":focus");
    await expect(focused).toHaveText("Reset demo");
    await expect(focused).toBeInViewport({ ratio: 1 });
    await page.waitForTimeout(2000);
    await expect(focused).toBeInViewport({ ratio: 1, timeout: 500 });
  });
}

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
  const why = card(page).getByRole("button", { name: "Why this draft" });
  await expect(why).toHaveAttribute("aria-expanded", "false");
});

for (const width of [360, 768, 1024, 1440]) {
  test(`the tracker fits at ${width} px, with every column's content visible`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await run(page);
    await expect(page.getByTestId("sheet").getByText("days late")).toHaveCount(3);
    const sheet = page.getByTestId("sheet");
    const spill = await sheet.evaluate((t) => {
      const box = t.parentElement!;
      const right = box.getBoundingClientRect().right;
      return { scroll: box.scrollWidth - box.clientWidth, out: [...t.querySelectorAll("td")].filter((c) => c.getBoundingClientRect().right > right + 1).length };
    });
    expect(spill).toEqual({ scroll: 0, out: 0 });
    if (width < 1024) await page.getByTestId("all-tasks").click();
    const row = sheet.getByRole("row").filter({ hasText: "T-102" });
    for (const text of ["Product photo retouching", "Demo Photographer (freelance)", "days late", "waiting", "Photographer said Monday", "Follow-up → Demo Photographer"]) {
      await expect(row.getByText(text, { exact: false }).first()).toBeVisible();
    }
  });
}

test("a phone shows the late tasks first, with only what matters, and the rest on request", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const rows = page.getByTestId("sheet").getByRole("row").filter({ has: page.getByRole("cell"), visible: true });
  await expect(rows).toHaveCount(3); // before a run: a first look
  await run(page);
  await expect(page.getByTestId("sheet").getByText("days late")).toHaveCount(3);
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toContainText("days late");
  await expect(rows.first().getByText("In progress")).toBeHidden();
  await page.getByTestId("all-tasks").click();
  await expect(rows).toHaveCount(8);
  await expect(rows.first().getByText("In progress")).toBeVisible();
  await page.getByRole("button", { name: "Show fewer tasks" }).click();
  await expect(rows).toHaveCount(3);
});

test("the tracker says how each date was read, and which one a person must check", async ({ page }) => {
  await run(page);
  const moved = page.getByTestId("sheet").getByRole("row").filter({ hasText: "moved to" });
  await expect(moved.getByTestId("date-read")).toContainText("read by AI");
  await expect(page.getByTestId("sheet").getByText("read by AI")).toHaveCount(1);
  await expect(page.getByTestId("date-check")).toHaveCount(0);
  await page.route("**/api/runs/*/trace", async (r) => {
    const res = await r.fetch();
    const body = await res.json();
    for (const e of body.events) for (const d of e.output?.dates ?? []) if (d.by === "ai") Object.assign(d, { due: null, by: null, check: true });
    return r.fulfill({ response: res, json: body });
  });
  await page.reload();
  await expect(moved.getByTestId("date-check")).toHaveText("Can't read this date. Please check it.");
  await page.setViewportSize({ width: 390, height: 844 }); // and a phone's short list doesn't hide it
  await expect(moved.getByTestId("date-check")).toBeVisible();
});

test("no menu item is cut off on any phone", async ({ page }) => {
  for (const path of ["/", "/approvals", "/outbox", "/runs"]) {
    await page.goto(path);
    for (const width of [320, 360, 375, 390, 393, 402, 412, 430, 440, 459, 460, 480]) {
      await page.setViewportSize({ width, height: 800 });
      const over = await page.locator("nav ul").evaluate((u) => u.scrollWidth - u.clientWidth);
      expect(over, `${path} at ${width}`).toBeLessThanOrEqual(0);
    }
  }
});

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
    return r.fulfill(json({ detail: "'Europe/Berlin' isn't a timezone. Nothing was saved." }, 400));
  });
  await page.goto("/admin");
  const tz = page.getByRole("combobox", { name: "Timezone" });
  await expect(tz).toHaveValue("Africa/Cairo");
  await tz.selectOption("Europe/Berlin");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("isn't a timezone")).toBeVisible();
  expect(sent.timezone).toBe("Europe/Berlin");
  await expect(tz).toHaveValue("Europe/Berlin"); // the choice isn't lost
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
  await expect(page.getByTestId("cloudflare-box")).toHaveClass("hidden"); // Cloudflare leaves its "Success!" box behind
});

for (const width of [320, 360, 390]) {
  test(`Cloudflare's box fits at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 780 });
    await page.context().unroute("https://challenges.cloudflare.com/**");
    // the real sizes: 300 x 65, and 150 x 140 for "compact"
    await page.context().route("https://challenges.cloudflare.com/**", (r) => r.fulfill({ contentType: "text/javascript", body: `
      window.turnstile = { remove() {}, render(el, o) {
        el.innerHTML = '<div id="cf-box" style="width:' + (o.size === "compact" ? 150 : 300) + 'px;height:65px"></div>';
        setTimeout(() => o["before-interactive-callback"](), 20); return "w"; } };` }));
    await page.goto("/");
    const [box, pane] = await page.locator("#cf-box").evaluate((el) => [el, el.closest(".card")!].map((x) => x.getBoundingClientRect().toJSON()));
    expect(box.left).toBeGreaterThanOrEqual(pane.left);
    expect(box.right).toBeLessThanOrEqual(pane.right);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
  });
}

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
  await card(page).getByTestId("approve").click(HOLD);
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

test("the tracker says it is sample data, and what late means", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Sample data, messy on purpose. Late = the due date has passed and it isn't done.")).toBeVisible();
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

test("the admin page follows an approved email until it is sent, without a reload or losing what's being typed", async ({ page }) => {
  const mail = (state: string) => ({
    idempotency_key: "k".padEnd(20, "0"), proposal_id: "p1", channel: "gmail", message_id: "<m>", to_email: "a@x.example", to_name: "Demo Customer",
    subject: "Where things stand", body: "b", state, attempts: state === "queued" ? 0 : 1, skipped_retries: 0, last_error: null,
    sent_at: state === "sent" ? new Date().toISOString() : null, created_at: new Date().toISOString(), kind: "stakeholder_update",
    run_id: "r1", deliveries: 0, reconciled: false,
  });
  const draft = { id: "p1", run_id: "r1", kind: "stakeholder_update", task_ids: ["T-1"], to_name: "Demo Customer", to_email: "a@x.example",
    subject: "Where things stand", body_original: "Hi", body_current: "Hi", reason: "Asked.", status: "pending", version: 1, edits: [], decision: null, outbox: null };
  // what the server says each time it is asked; null is a request that fails
  const later: (string | null)[] = ["queued", null, "sending", "sent"];
  let approved = false;
  let looks = 0;
  await page.route("**/api/admin/proposals/p1/decision", (r) => { approved = true; return r.fulfill(json({ ok: true })); });
  await page.route("**/api/admin/workspace", (r) => {
    const state = approved ? later[Math.min(looks++, later.length - 1)] : "none";
    if (state === null) return r.fulfill(json({ detail: "busy" }, 503));
    return r.fulfill(json({ you: "lead@x.example", gmail_connected: true, sheet_id: "s", schedule_cron: null, slack_channel: null,
      settings: { agency_name: "Northwind" }, people: [], pending: approved ? [] : [draft],
      unsent: state === "queued" || state === "sending" ? [mail(state)] : [], sent: state === "sent" ? [mail(state)] : [] }));
  });
  await page.goto("/admin");
  const name = page.getByLabel("Agency name");
  await name.fill("Half-typed");
  const approve = page.getByTestId("admin-approve");
  await approve.click(); // a stray click sends nothing: these are real emails
  await expect(page.getByText("Hold the button until it fills.")).toBeVisible();
  await page.waitForTimeout(900);
  expect(approved).toBe(false);
  await approve.click(HOLD);
  const unsent = page.getByTestId("unsent");
  await expect(unsent).toContainText("Queued…");
  await expect(unsent).not.toContainText("attempt");
  await expect(unsent).toContainText("Sending… · attempt 1");
  await expect(page.getByTestId("sent")).toContainText("✓ Sent");
  await expect(unsent).toHaveCount(0);
  await expect(name).toHaveValue("Half-typed");
  const settled = looks;
  await page.waitForTimeout(2500);
  expect(looks).toBe(settled); // nothing is on its way, so it stops asking
});

test("the admin page works with an API that doesn't list sent mail yet, and doesn't keep asking about a failed one", async ({ page }) => {
  let looks = 0;
  await page.route("**/api/admin/workspace", (r) => {
    looks++;
    return r.fulfill(json({ you: "lead@x.example", gmail_connected: true, sheet_id: "s", schedule_cron: null, slack_channel: null, settings: {},
      people: [], pending: [], unsent: [{ idempotency_key: "k", to_name: "A", subject: "Mail", state: "failed", attempts: 5, last_error: "Refused",
        created_at: new Date().toISOString(), kind: "followup_email" }] }));
  });
  await page.goto("/admin");
  await expect(page.getByTestId("unsent")).toContainText("Not sent · attempt 5");
  await expect(page.getByTestId("sent")).toHaveCount(0);
  await page.waitForTimeout(2500);
  expect(looks).toBe(1);
});

test("only the demo pages say that no real email is sent", async ({ page }) => {
  await page.route("**/api/admin/workspace", (r) => r.fulfill(json({ detail: "Sign in as the ops lead first." }, 401)));
  for (const path of ["/", "/approvals", "/outbox", "/runs", "/video"]) {
    await page.goto(path);
    await expect(page.getByText("no real email is sent")).toBeVisible();
    await expect(page.getByText("Demo · sample data")).toBeVisible();
  }
  await page.goto("/admin");
  await expect(page.getByText("sends real email")).toBeVisible(); // also before signing in
  await expect(page.getByText("no real email is sent")).toHaveCount(0);
  await expect(page.getByText("Demo · sample data")).toHaveCount(0);
  // and when arriving by a link rather than a fresh load
  await page.getByRole("link", { name: "Outbox" }).click();
  await expect(page.getByText("no real email is sent")).toBeVisible();
});

test.describe("choosing the timezone", () => {
  test.use({ timezoneId: "Asia/Kolkata", locale: "en-GB" });
  const open = async (page: Page, timezone?: string) => {
    const posts: Record<string, unknown>[] = [];
    let settings: Record<string, string> = timezone ? { timezone } : {};
    await page.route("**/api/admin/workspace", (r) => {
      if (r.request().method() === "POST") {
        posts.push(r.request().postDataJSON());
        settings = { timezone: posts[posts.length - 1].timezone as string };
      }
      return r.fulfill(json({ you: "lead@x.example", gmail_connected: true, sheet_id: "s", schedule_cron: null, slack_channel: null,
        settings, people: [], pending: [], unsent: [], sent: [] }));
    });
    await page.goto("/admin");
    return { posts, tz: page.getByRole("combobox", { name: "Timezone" }), help: page.getByTestId("tz-help"),
      save: page.getByRole("button", { name: "Save", exact: true }) };
  };
  const device = /^Asia\/(Kolkata|Calcutta)$/; // the same zone; browsers differ in which name they use

  test("with none saved, it offers the device's and says it still has to be saved", async ({ page }) => {
    const { posts, tz, help, save } = await open(page);
    await expect(tz).toHaveValue(device);
    await expect(tz.locator("option:checked")).toHaveText("Kolkata (UTC+5:30)");
    await expect(help).toContainText("Taken from this device. Save to apply it.");
    expect(posts).toEqual([]); // looking at the page saves nothing
    await save.click();
    await expect(help).not.toContainText("Save to apply it");
    expect(posts[0].timezone).toMatch(device);
  });

  test("a saved one stays until someone changes it, and the device's is one click away", async ({ page }) => {
    const { posts, tz, help, save } = await open(page, "Africa/Cairo");
    await expect(tz).toHaveValue("Africa/Cairo");
    await expect(help).not.toContainText("Save to apply it");
    await page.getByRole("button", { name: "Use this device's timezone (Kolkata)" }).click();
    await expect(tz).toHaveValue(device);
    await expect(help).toContainText("Save to apply it");
    await save.click();
    await expect(help).not.toContainText("Save to apply it");
    expect(posts).toHaveLength(1);
  });

  test("a saved zone the browser doesn't know isn't silently replaced", async ({ page }) => {
    const { posts, tz, save } = await open(page, "Mars/Olympus");
    await expect(tz).toHaveValue("Mars/Olympus");
    await save.click();
    await expect.poll(() => posts.length).toBe(1);
    expect(posts[0].timezone).toBe("Mars/Olympus");
  });

  test("zones are grouped by region, named by city, listed once, and show the time there", async ({ page }) => {
    await page.clock.setFixedTime(new Date("2026-11-30T12:00:00Z"));
    const { tz, help } = await open(page, "Africa/Cairo");
    await expect(tz).toBeVisible();
    expect(await tz.locator("optgroup").evaluateAll((gs) => gs.map((g) => (g as HTMLOptGroupElement).label)))
      .toEqual(["Suggested", "Africa", "Americas", "Antarctica", "Arctic", "Asia", "Atlantic Ocean", "Australia", "Europe", "Indian Ocean", "Pacific Ocean"]);
    const all = await tz.locator("option").evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value));
    expect(new Set(all).size).toBe(all.length);
    expect(all.length).toBeGreaterThan(400);
    for (const [zone, text] of [["America/New_York", "New York (UTC-5)"], ["America/Argentina/Ushuaia", "Ushuaia, Argentina (UTC-3)"],
      ["Asia/Saigon", "Ho Chi Minh City (UTC+7)"], ["Europe/London", "London (UTC+0)"], ["UTC", "UTC"]]) {
      if (zone !== "Asia/Saigon" || all.includes(zone)) // some browsers call it Asia/Ho_Chi_Minh
        await expect(tz.locator(`option[value="${zone}"]`)).toHaveText(text);
    }
    await expect(help).toContainText(/Monday.* 14:00 there now/);
    await tz.selectOption("America/New_York");
    await expect(help).toContainText(/Monday.* 0?7:00 there now/);
  });

  for (const name of ["Asia/Kolkata", "Asia/Calcutta"]) {
    test(`the device's zone saved as ${name} is listed once and not offered again`, async ({ page }) => {
      const { tz } = await open(page, name);
      await expect(tz).toHaveValue(name);
      expect(await tz.locator("option").filter({ hasText: "Kolkata" }).count()).toBe(1);
      await expect(page.getByRole("button", { name: /this device's timezone/ })).toHaveCount(0);
    });
  }

  test("it fits a phone", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    const { tz } = await open(page, "America/Argentina/Ushuaia");
    await expect(tz).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360);
  });
});

test.describe("the schedule", () => {
  test("every set of days and time survives being stored and read back", () => {
    for (let bits = 1; bits < 128; bits++) {
      const days = [0, 1, 2, 3, 4, 5, 6].filter((d) => bits & (1 << d));
      for (const [hour, minute] of [[0, 0], [8, 5], [23, 59]]) expect(parse(toCron({ days, hour, minute }))).toEqual({ days, hour, minute });
    }
  });

  for (const [cron, days] of [["0 8 * * 1-5", [1, 2, 3, 4, 5]], ["0 8 * * MON-FRI", [1, 2, 3, 4, 5]], ["0 8 * * 7", [0]], ["0 8 * * 5-7", [0, 5, 6]],
    ["0 8 * * 1,3,3", [1, 3]], [" 0  08 * * sun,2 ", [0, 2]], ["0 8 * * *", [0, 1, 2, 3, 4, 5, 6]]] as [string, number[]][]) {
    test(`"${cron}" is understood`, () => expect(parse(cron)).toEqual({ days, hour: 8, minute: 0 }));
  }

  for (const cron of ["*/15 * * * *", "0 8,17 * * *", "0 8 1 * *", "0 8 * 6 *", "0 8 * * 1/2", "0 8 * * 5-1", "0 8 * * 1-3-5", "0 8 * * 8", "60 8 * * *",
    "0 24 * * *", "0 8 * *", "0 0 8 * * *", "0 8 * * 1L", "0 8 * * ", "@daily", "CRON_TZ=Asia/Tokyo 0 8 * * *"]) {
    test(`"${cron}" isn't guessed at`, () => expect(parse(cron)).toBeNull());
  }

  test("days read the way people say them", () => {
    expect([[3], [1, 2], [1, 2, 3]].map((days) => toCron({ days, hour: 8, minute: 0 }))).toEqual(["0 8 * * 3", "0 8 * * 1,2", "0 8 * * 1-3"]);
    expect([[1, 2, 3, 4, 5], [0, 1, 2, 3, 4], [0, 1, 2, 3, 4, 5, 6], [1, 3, 5], [0, 6], [3], [0, 5, 6], [1, 2]].map(daysText)).toEqual(["Monday to Friday",
      "Sunday to Thursday", "Every day", "Monday, Wednesday and Friday", "Saturday and Sunday", "Wednesday", "Friday to Sunday", "Monday and Tuesday"]);
  });

  test("the next run is worked out where the schedule is, not where the browser is", () => {
    const at = (iso: string, zone: string, days: number[], hour = 8) => nextDay({ days, hour, minute: 0 }, zone, new Date(iso));
    const all = [0, 1, 2, 3, 4, 5, 6];
    expect(at("2026-11-30T05:59:00Z", "Africa/Cairo", all)).toBe("today"); // Monday 07:59 in Cairo
    expect(at("2026-11-30T06:00:00Z", "Africa/Cairo", all)).toBe("tomorrow"); // 08:00 sharp: that run has started
    expect(at("2026-11-30T20:00:00Z", "Asia/Tokyo", all)).toBe("today"); // already Tuesday 05:00 there
    expect(at("2026-11-30T04:00:00Z", "America/New_York", all, 23)).toBe("tomorrow"); // still Sunday 23:00 there
    expect(at("2026-11-30T06:00:00Z", "Africa/Cairo", [1])).toBe("next Monday");
    expect(at("2026-11-30T06:00:00Z", "Africa/Cairo", [4])).toBe("on Thursday");
    expect(at("2026-11-29T22:30:00Z", "Africa/Cairo", [1], 0)).toBe("next Monday"); // 00:30: midnight has passed
    expect(at("2026-11-30T06:00:00Z", "Mars/Olympus", all)).toBeNull();
  });
});

test.describe("setting the schedule", () => {
  test.use({ timezoneId: "Africa/Cairo", locale: "en-US" });
  const open = async (page: Page, cron: string | null, sheet: string | null = "s", refuse = false) => {
    const posts: Record<string, unknown>[] = [];
    let now = cron;
    await page.route("**/api/admin/workspace", (r) => {
      if (r.request().method() === "POST") {
        posts.push(r.request().postDataJSON());
        if (refuse) return r.fulfill(json({ detail: "The schedule wasn't saved." }, 400));
        now = (posts[posts.length - 1].schedule_cron as string) || null;
      }
      return r.fulfill(json({ you: "lead@x.example", gmail_connected: true, sheet_id: sheet, schedule_cron: now, slack_channel: null,
        settings: { timezone: "Africa/Cairo" }, people: [], pending: [], unsent: [], sent: [] }));
    });
    await page.clock.setFixedTime(new Date("2026-11-30T12:00:00Z")); // Monday 14:00 in Cairo
    await page.goto("/admin");
    const box = page.getByTestId("schedule");
    await expect(box).toBeVisible();
    return { posts, box, toggle: box.getByRole("switch"), time: box.getByLabel("Time"), summary: page.getByTestId("schedule-summary"),
      day: (n: string) => box.getByRole("button", { name: n, exact: true }),
      save: async () => { const n = posts.length; await page.getByRole("button", { name: "Save", exact: true }).click(); await expect.poll(() => posts.length).toBe(n + 1); return posts[n].schedule_cron; } };
  };

  test("switching it on starts with something sensible, and says what will happen", async ({ page }) => {
    const { posts, toggle, time, summary, save } = await open(page, null);
    await expect(toggle).toHaveAttribute("aria-checked", "false");
    await expect(time).toHaveCount(0);
    await toggle.click();
    await expect(time).toHaveValue("08:00");
    await expect(summary).toHaveText(/Monday to Friday at 8:00\sAM, Cairo time\. First run: tomorrow at 8:00\sAM\. Save to apply it\./);
    expect(posts).toEqual([]);
    expect(await save()).toBe("0 8 * * 1-5");
    await expect(summary).toContainText("Next run: tomorrow");
    await expect(summary).not.toContainText("Save to apply it");
    await expect(page.getByText("Automatic run", { exact: true }).first().locator("..")).toContainText(/Monday to Friday at 8:00\sAM/);
  });

  test("time and days can be changed", async ({ page }) => {
    const { time, day, summary, save } = await open(page, "0 8 * * 1-5");
    await time.fill("16:30");
    await expect(summary).toContainText("First run: today at 4:30");
    await day("Friday").click();
    await day("Tuesday").click();
    await expect(day("Friday")).toHaveAttribute("aria-pressed", "false");
    await expect(summary).toContainText("Monday, Wednesday and Thursday at 4:30");
    expect(await save()).toBe("30 16 * * 1,3,4");
    await day("Sun–Thu").click();
    await expect(summary).toContainText("Sunday to Thursday");
    expect(await save()).toBe("30 16 * * 0-4");
    await day("Every day").click();
    expect(await save()).toBe("30 16 * * *");
  });

  test("emptying the time doesn't lose it, and the last day can't be switched off", async ({ page }) => {
    const { time, day, save } = await open(page, "15 9 * * 3");
    await time.fill("");
    await day("Wednesday").click({ force: true }); // it says it's disabled, so a normal click would wait
    await expect(day("Wednesday")).toHaveAttribute("aria-pressed", "true");
    await expect(day("Wednesday")).toHaveAttribute("title", "At least one day has to stay on");
    expect(await save()).toBe("15 9 * * 3");
  });

  test("a time can be typed on the keyboard", async ({ page }) => {
    const { time, summary, save } = await open(page, "0 8 * * *");
    await time.click({ position: { x: 22, y: 18 } });
    await page.keyboard.type("0517PM", { delay: 30 });
    await expect(time).toHaveValue("17:17");
    await expect(summary).toContainText("today at 5:17");
    expect(await save()).toBe("17 17 * * *");
  });

  test("off and on again keeps the schedule; saved off is off", async ({ page }) => {
    const { toggle, time, summary, save } = await open(page, "45 6 * * 2,4");
    await toggle.click();
    expect(await page.getByTestId("schedule-summary").count()).toBe(1); // also while the rest is closing
    await expect(summary).toHaveText("It won't run on its own any more. Save to apply it.");
    await toggle.click();
    await expect(time).toHaveValue("06:45");
    await time.fill("07:10");
    await toggle.click();
    await toggle.click();
    await expect(time).toHaveValue("07:10"); // an edit that wasn't saved yet, too
    await toggle.click();
    expect(await save()).toBe("");
    await expect(toggle).toHaveAttribute("aria-checked", "false");
    await expect(summary).toHaveCount(0);
  });

  for (const cron of ["*/15 * * * *", "0 8,17 * * 1-5", "0 8 1 * *"]) {
    test(`a schedule set by hand (${cron}) is shown and kept until it's replaced on purpose`, async ({ page }) => {
      const { box, time, save } = await open(page, cron);
      await expect(box).toContainText(cron);
      await expect(time).toHaveCount(0);
      expect(await save()).toBe(cron);
      await box.getByRole("button", { name: "Replace it with a simple one" }).click();
      await expect(time).toHaveValue("08:00");
      expect(await save()).toBe("0 8 * * 1-5");
    });
  }

  test("saving other settings doesn't rewrite a schedule written another way", async ({ page }) => {
    const { save, summary } = await open(page, "0 08 * * MON-FRI");
    await expect(summary).toContainText("Monday to Friday");
    expect(await save()).toBe("0 08 * * MON-FRI");
  });

  test("a refused schedule stays on screen and stays unsaved", async ({ page }) => {
    const { toggle, summary, save } = await open(page, null, "s", true);
    await toggle.click();
    await save();
    await expect(page.getByText("The schedule wasn't saved.")).toBeVisible();
    await expect(summary).toContainText("Save to apply it");
  });

  test("without a tracker it says the run would have nothing to read", async ({ page }) => {
    const { box, toggle } = await open(page, null, null);
    await expect(box).not.toContainText("Add your Google Sheet");
    await toggle.click();
    await expect(box).toContainText("Add your Google Sheet above");
    await page.getByLabel("Google Sheet URL").fill("https://docs.google.com/spreadsheets/d/abc");
    await expect(box).not.toContainText("Add your Google Sheet");
  });

  test("it works from the keyboard and fits a phone", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 800 });
    const { toggle, day, save } = await open(page, null);
    await toggle.focus();
    await page.keyboard.press("Space");
    await day("Friday").focus();
    await page.keyboard.press("Enter");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360);
    const tops = await page.getByRole("group", { name: "Days" }).getByRole("button").evaluateAll((bs) => bs.map((b) => Math.round(b.getBoundingClientRect().top)));
    expect(tops).toHaveLength(7);
    expect(new Set(tops).size).toBe(1); // the whole week in one row
    expect(await save()).toBe("0 8 * * 1-4");
  });
});

test("drafts of a run that didn't finish are shown as closed, with a way to run again", async ({ page }) => {
  await approvals(page);
  await page.route("**/api/demo/approvals", async (r) => {
    const items = await (await r.fetch()).json();
    return r.fulfill(json(items.map((p: Record<string, unknown>) => ({ ...p, status: "closed" }))));
  });
  await page.reload();
  await expect(card(page)).toContainText("Closed · the run didn't finish");
  await expect(card(page).getByTestId("approve")).toHaveCount(0);
  await expect(page.getByText("its drafts were closed. Run it again")).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to today's run" })).toBeVisible();
});

test("a note about a waiting client, which has no task, can be read and approved", async ({ page }) => {
  await approvals(page);
  await page.route("**/api/demo/approvals", async (r) => {
    const items = await (await r.fetch()).json();
    return r.fulfill(json(items.map((p: Record<string, unknown>, i: number) => i ? p : { ...p, kind: "task_note", task_ids: [], to_name: "", to_email: null,
      subject: "Note: Demo Customer is waiting for a reply", body_current: 'Demo Customer asked:\n\n- "Where are we?"' })));
  });
  await page.reload();
  const note = page.getByTestId("proposal-task_note");
  await expect(note).toContainText("Demo Customer is waiting for a reply");
  await note.getByRole("button", { name: "Why this draft" }).click();
  await expect(note.getByTestId("evidence")).toHaveCount(0); // a reason, but no task to show
  await expect(note.getByTestId("approve")).toBeEnabled();
});

test("a draft marks its dates and task names, and lists what is wrong", async ({ page }) => {
  await approvals(page);
  const message = card(page).getByTestId("message");
  await expect(message.locator(".mark-late")).toHaveCount(3); // the three missed dates
  expect(await message.locator(".mark:not(.mark-late)").count()).toBeGreaterThan(0); // dates still to come look different
  await expect(message.locator("strong").filter({ hasText: "Homepage hero copy (v2)" })).toHaveCount(1);
  await expect(message.locator("strong").filter({ hasText: "Online ordering integration" })).toHaveCount(1); // not one of the late tasks
  await card(page).getByRole("button", { name: "Why this draft" }).click();
  await expect(card(page).getByTestId("evidence").getByRole("listitem").filter({ hasText: "late" })).toHaveText([/Homepage hero copy.*5 days late/, /Product photo retouching.*3 days late/, /Menu page content.*2 days late/]);
  await expect(card(page).getByText("Demo Photographer (freelance)")).toBeVisible();
});

test("what a person must check stands apart from the reason, and any way of writing a date is marked", async ({ page }) => {
  await approvals(page);
  await page.route("**/api/demo/approvals", async (r) => {
    const items = await (await r.fetch()).json();
    return r.fulfill(json(items.map((p: Record<string, unknown>, i: number) => i ? p : { ...p,
      reason: "Check the date: AI read “aiming for 28” as Mon 28 Dec (T-104).\nCheck before sending: it says \"on track\", which the tracker doesn't.\nThe task is late.", body_current: "Due 19 dec, DEC 20 or 2026-12-21.", body_original: "Due 19 dec, DEC 20 or 2026-12-21." })));
  });
  await page.reload();
  await expect(card(page).getByTestId("must-check")).toHaveText([/^\s*Check the date: AI read “aiming for 28”/, /^\s*Check before sending: it says "on track", which the tracker doesn't\.$/]);
  await expect(card(page).getByTestId("must-check").first()).toBeVisible(); // without opening anything
  await expect(card(page).getByText("The task is late.", { exact: true })).toHaveCount(0);
  await card(page).getByRole("button", { name: "Why this draft" }).click();
  await expect(card(page).getByText("The task is late.", { exact: true })).toBeVisible();
  await expect(card(page).getByTestId("message").locator(".mark")).toHaveText(["19 dec", "DEC 20", "2026-12-21"]);
});
