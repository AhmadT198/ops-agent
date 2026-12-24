// Records the demo as one continuous take, paced by the narration.
//
//   node video/capture.mjs                       # against http://localhost:3000
//   BASE=https://ops-agent.vercel.app node video/capture.mjs
//   SLACK_URL=https://app.slack.com/client/T…/C… PROFILE=video/profile node video/capture.mjs
//
// Writes video/work/raw.webm and video/work/timeline.json (scene start offsets).
import { createRequire } from "node:module";
import { readFileSync, writeFileSync, mkdirSync, renameSync, existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const require = createRequire(join(here, "../web/package.json"));
const { chromium } = require("@playwright/test");

const BASE = process.env.BASE ?? "http://localhost:3000";
const SLACK_URL = process.env.SLACK_URL; // optional: a channel in the Slack sandbox
const GMAIL_URL = process.env.GMAIL_URL; // optional: the recipient inbox / sent message
const CI_URL = process.env.CI_URL; // optional: GitHub Actions run page
const PROFILE = process.env.PROFILE; // persistent Chrome profile with Slack/Gmail signed in
const COOKIES = process.env.COOKIES; // optional JSON file: cookies to preset (e.g. a passed bot check)
// Words to blur on third-party pages (Slack, Gmail): names, addresses. Comma-separated.
const BLUR = (process.env.BLUR_TERMS ?? "").split(",").map((t) => t.trim()).filter(Boolean);
const W = 1600, H = 900;
const work = join(here, "work");
mkdirSync(join(work, "video"), { recursive: true });
const durations = JSON.parse(readFileSync(join(work, "durations.json"), "utf8"));
const asset = (f, hash = "") => pathToFileURL(resolve(here, "assets", f)).href + hash;

// A visible cursor + click ripple (headless recordings have no pointer).
const CURSOR = () => {
  const install = () => {
    if (document.getElementById("__cur")) return;
    const c = document.createElement("div");
    c.id = "__cur";
    c.style.cssText = "position:fixed;z-index:2147483647;left:0;top:0;width:22px;height:22px;pointer-events:none;transition:transform .05s;"
      + "background:url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='22' height='22'><path d='M3 2l15 9-7 1.5L8 20z' fill='%231d1d1f' stroke='white' stroke-width='1.5'/></svg>\") no-repeat;";
    document.documentElement.appendChild(c);
    const xy = JSON.parse(sessionStorage.getItem("__xy") || "[800,450]");
    c.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
    addEventListener("mousemove", (e) => { c.style.transform = `translate(${e.clientX}px,${e.clientY}px)`; sessionStorage.setItem("__xy", JSON.stringify([e.clientX, e.clientY])); }, true);
    addEventListener("mousedown", (e) => {
      const r = document.createElement("div");
      r.style.cssText = `position:fixed;z-index:2147483646;left:${e.clientX - 18}px;top:${e.clientY - 18}px;width:36px;height:36px;border-radius:50%;`
        + "background:rgba(0,113,227,.25);pointer-events:none;transition:transform .45s ease,opacity .45s ease;";
      document.documentElement.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = "scale(2.2)"; r.style.opacity = "0"; });
      setTimeout(() => r.remove(), 500);
    }, true);
  };
  if (document.readyState === "loading") addEventListener("DOMContentLoaded", install); else install();
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const opts = { viewport: { width: W, height: H }, recordVideo: { dir: join(work, "video"), size: { width: W, height: H } } };
  const ctx = PROFILE
    ? await chromium.launchPersistentContext(resolve(PROFILE), {
        headless: true, channel: "chrome", ...opts,
        // keep the OS keyring so the profile's sign-ins can be read
        ignoreDefaultArgs: ["--password-store=basic", "--use-mock-keychain", "--enable-automation"],
      })
    : await (await chromium.launch()).newContext(opts);
  if (COOKIES) await ctx.addCookies(JSON.parse(readFileSync(COOKIES, "utf8")));
  // Blur personal details on Slack and Gmail from the first paint: every element whose own text
  // or label contains a BLUR term, plus avatars and Gmail's label sidebar.
  if (BLUR.length) await ctx.addInitScript(({ terms, rules }) => {
    const host = location.hostname;
    const extra = host.endsWith("slack.com") ? rules.slack : host === "mail.google.com" ? rules.gmail : null;
    if (!extra) return;
    const hit = (t) => !!t && terms.some((w) => t.toLowerCase().includes(w.toLowerCase()));
    const apply = () => {
      if (!document.body) return;
      // blur only the matching words: wrap each match in its own blurred span
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const found = [];
      for (let n = walker.nextNode(); n; n = walker.nextNode()) {
        if (n.parentElement && !n.parentElement.dataset.blurred && hit(n.nodeValue)) found.push(n);
      }
      for (const n of found) {
        const text = n.nodeValue;
        const low = text.toLowerCase();
        let best = null;
        for (const w of terms) {
          const i = low.indexOf(w.toLowerCase());
          if (i >= 0 && (best === null || i < best[0] || (i === best[0] && w.length > best[1]))) best = [i, w.length];
        }
        if (!best) continue;
        const r = document.createRange();
        r.setStart(n, best[0]);
        r.setEnd(n, best[0] + best[1]);
        const span = document.createElement("span");
        span.dataset.blurred = "1";
        span.style.filter = "blur(6px)";
        try { r.surroundContents(span); } catch { n.parentElement.style.filter = "blur(7px)"; }
      }
      for (const el of document.querySelectorAll("[title],[aria-label],[alt]")) {
        if (hit(el.getAttribute("title")) || hit(el.getAttribute("aria-label")) || hit(el.getAttribute("alt"))) el.style.filter = "blur(7px)";
      }
      for (const sel of extra) for (const el of document.querySelectorAll(sel)) el.style.filter = "blur(9px)";
    };
    // at most one rescan per frame (requestAnimationFrame runs before the next paint)
    let queued = false;
    const schedule = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; apply(); }); } };
    new MutationObserver(schedule).observe(document, { childList: true, subtree: true, characterData: true });
    document.addEventListener("DOMContentLoaded", apply);
  }, {
    terms: BLUR,
    rules: {
      slack: ['img[src*="avatars"]', '[data-qa="message_sender_avatar"]', '[data-qa="user-button"]'],
      gmail: ['a[aria-label^="Google Account"]', 'img[src*="googleusercontent"]', '[role="navigation"]'],
    },
  });
  await ctx.addInitScript(CURSOR);
  // Always a new tab: a persistent profile's first tab exists before the init scripts are added
  // and never runs them (no cursor, no blur).
  const stale = ctx.pages();
  const page = await ctx.newPage();
  for (const p of stale) await p.close();
  const t0 = Date.now();
  const timeline = [];
  let pos = { x: 800, y: 450 };

  async function moveTo(locator, { click = true } = {}) {
    await locator.scrollIntoViewIfNeeded();
    const b = await locator.boundingBox();
    const x = b.x + b.width / 2, y = b.y + b.height / 2;
    await page.mouse.move(x, y, { steps: 22 });
    pos = { x, y };
    await sleep(180);
    if (click) { await page.mouse.down(); await page.mouse.up(); }
  }

  async function scene(id, fn, pad = 0.9) {
    if (!(id in durations)) return;
    const start = (Date.now() - t0) / 1000;
    timeline.push({ id, start });
    process.stdout.write(`▶ ${id} @ ${start.toFixed(1)}s\n`);
    await fn();
    const elapsed = (Date.now() - t0) / 1000 - start;
    const want = durations[id] + pad;
    if (elapsed < want) await sleep((want - elapsed) * 1000);
  }

  async function smoothScroll(y, ms = 900) {
    await page.evaluate(async ([to, ms]) => {
      const from = scrollY, t = performance.now();
      await new Promise((done) => { const f = (n) => { const k = Math.min(1, (n - t) / ms); const e = 1 - (1 - k) ** 3;
        scrollTo(0, from + (to - from) * e); k < 1 ? requestAnimationFrame(f) : done(); }; requestAnimationFrame(f); });
    }, [y, ms]);
  }

  // Fresh sandbox for this take.
  await page.goto(`${BASE}/`);
  await page.evaluate(() => fetch("/api/demo/reset", { method: "POST" }));

  await scene("title", async () => { await page.goto(asset("title.html")); });

  await scene("sheet", async () => {
    await page.goto(`${BASE}/`);
    await page.getByTestId("sheet").waitFor();
    await sleep(900);
    await smoothScroll(330, 1400);
    await sleep(1600);
    await page.mouse.move(700, 520, { steps: 25 });
    await smoothScroll(0, 1000);
  });

  await scene("run", async () => {
    await moveTo(page.getByTestId("run-now"));
    await page.getByTestId("summary-card").waitFor({ timeout: 90_000 });
  }, 0.3);

  await scene("ready", async () => {
    // the tracker now shows how each messy date was read, and what was drafted for it
    await sleep(500);
    const sheet = page.getByTestId("sheet");
    const y = await sheet.evaluate((el) => el.getBoundingClientRect().top + scrollY - 160);
    await smoothScroll(y, 1300);
    await sleep(1800);
    await smoothScroll(0, 900);
  });

  await scene("why", async () => {
    await moveTo(page.getByRole("link", { name: /Review drafts/ }));
    await page.waitForURL("**/approvals");
    const customer = page.getByTestId("proposal-stakeholder_update");
    await customer.waitFor();
    await sleep(400);
    await moveTo(customer.getByRole("button", { name: "Show evidence" }));
    await sleep(1200);
    await moveTo(customer.getByTestId("edit"));
    const box = customer.getByTestId("edit-box");
    await box.waitFor();
    await moveTo(box, { click: false });
    // put the caret before the sign-off and type a line, like a person would
    await box.evaluate((ta) => {
      const i = ta.value.search(/\n\n(Best|Thanks|Kind regards|Cheers),?/);
      ta.focus();
      ta.setSelectionRange(i < 0 ? ta.value.length : i, i < 0 ? ta.value.length : i);
    });
    await page.keyboard.type("\n\nWe'd love to walk your board through a preview on Thursday morning.", { delay: 28 });
    await customer.getByTestId("diff").scrollIntoViewIfNeeded();
  }, 0.6);

  await scene("decide", async () => {
    const customer = page.getByTestId("proposal-stakeholder_update");
    await moveTo(customer.getByTestId("approve"));
    await page.locator('[data-testid="proposal-stakeholder_update"][data-status="sent"], [data-testid="proposal-stakeholder_update"][data-status="approved"]').waitFor();
    const photographer = page.getByTestId("proposal-followup_email").filter({ hasText: "Demo Photographer" });
    await moveTo(photographer.getByTestId("try-break"));
    await moveTo(photographer.getByTestId("simulate-crash"));
    await moveTo(photographer.getByTestId("approve"));
    await sleep(700);
    const writer = page.getByTestId("proposal-followup_email").filter({ hasText: "Demo Writer" });
    await moveTo(writer.getByTestId("reject"));
    await writer.getByTestId("reject-reason").waitFor();
    await page.keyboard.type("Too formal for a teammate. Two friendly lines max.", { delay: 22 });
    await moveTo(writer.getByTestId("confirm-reject"));
    await sleep(600);
  }, 0.4);

  await scene("outbox", async () => {
    await moveTo(page.getByRole("link", { name: "Outbox" }));
    await page.waitForURL("**/outbox");
    const photographer = page.getByTestId("outbox-item").filter({ hasText: "Demo Photographer" });
    await page.getByTestId("recovery").waitFor({ timeout: 45_000 });
    await sleep(2500);
    await moveTo(photographer.getByTestId("retry-send"));
    await page.getByTestId("skipped-safely").waitFor();
  });

  if (existsSync(join(work, "kill_test.txt"))) {
    const lines = readFileSync(join(work, "kill_test.txt"), "utf8").trim().split("\n");
    await scene("kill", async () => { await page.goto(asset("terminal.html", "#" + encodeURIComponent(JSON.stringify(lines)))); });
  }

  if (SLACK_URL) await scene("slack", async () => {
    await page.goto(SLACK_URL, { waitUntil: "domcontentloaded" });
    await sleep(5000);
  });
  if (GMAIL_URL) await scene("gmail", async () => {
    await page.goto(GMAIL_URL, { waitUntil: "domcontentloaded" });
    await sleep(5000);
  });

  await scene("trace", async () => {
    await page.goto(`${BASE}/runs`);
    const trace = page.getByTestId("trace");
    await trace.waitFor();
    await sleep(500);
    const y = await trace.evaluate((el) => el.getBoundingClientRect().top + scrollY - 140);
    await smoothScroll(y, 1200);
    const tool = page.locator('[data-testid="trace"] li[data-kind="tool_end"]').nth(2);
    await moveTo(tool.locator("button"));
    await sleep(1400);
    const decision = page.locator('[data-testid="trace"] li[data-kind="decision"]').first();
    const y2 = await decision.evaluate((el) => el.getBoundingClientRect().top + scrollY - 300);
    await smoothScroll(y2, 1500);
  });

  await scene("summary", async () => {
    await smoothScroll(0, 900);
    await page.reload();
    await page.getByTestId("summary-card").waitFor();
  });

  const results = join(here, "../backend/evals/results.json");
  if (CI_URL) await scene("ci", async () => { await page.goto(CI_URL); await sleep(2000); });
  else if (existsSync(results)) {
    const rs = JSON.parse(readFileSync(results, "utf8")).results.map((r) => ({ id: r.id, pass: r.pass }));
    await scene("ci", async () => { await page.goto(asset("ci.html", "#" + encodeURIComponent(JSON.stringify(rs)))); });
  }

  await scene("end", async () => {
    await page.goto(asset("end.html", BASE.startsWith("http://localhost") ? "" : `?demo=${encodeURIComponent(BASE.replace(/^https?:\/\//, ""))}`));
  }, 1.6);

  const video = page.video();
  await ctx.close();
  const path = await video.path();
  renameSync(path, join(work, "raw.webm"));
  writeFileSync(join(work, "timeline.json"), JSON.stringify({ total: (Date.now() - t0) / 1000, scenes: timeline }, null, 1));
  console.log(`✓ raw.webm, ${((Date.now() - t0) / 1000).toFixed(1)}s`);
}

main().catch((e) => { console.error(e); process.exit(1); });
