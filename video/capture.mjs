// Records the demo as one continuous take, paced by the narration (voice clips + durations.json first).
// Same method as the Ask Your Data and Lead Router videos, with a sharper recorder.
//
//   node video/capture.mjs                       # against http://localhost:3000 (local API, no AI key: the recorded run)
//
// Writes video/work/raw.mp4 and video/work/timeline.json: scene starts, plus the events the edit needs (clicks, page
// changes, waits it shortens, and where to zoom).
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync, mkdirSync, rmSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const require = createRequire(join(here, "../web/package.json"));
const { chromium } = require("@playwright/test");

const BASE = process.env.BASE ?? "http://localhost:3000";
const W = 1600, H = 900;
const work = join(here, "work");
const shots = join(work, "shots");
rmSync(shots, { recursive: true, force: true });
mkdirSync(shots, { recursive: true });
const durations = JSON.parse(readFileSync(join(work, "durations.json"), "utf8"));
const cut = new Set(JSON.parse(readFileSync(join(here, "script.json"), "utf8")).scenes.filter((s) => s.cut).map((s) => s.id)); // left out to stay under 90 seconds
const asset = (f, hash = "") => pathToFileURL(resolve(here, "assets", f)).href + hash;

// In every page: a visible cursor + click ripple (headless recordings have no pointer), and a fade in from the site's colour.
const PAGE_INIT = () => {
  // The cover: an adopted style sheet (it exists before <html> does, and hydration never touches it) draws html::before
  // over everything. It lifts once the page has loaded, so the first frame after the cut is the finished page.
  const COVER = (o, ms, ease) => `html::before{content:"";position:fixed;inset:0;z-index:2147483647;background:#a9d3cf;pointer-events:none;opacity:${o};transition:opacity ${ms}ms ${ease}}`;
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(COVER(1, 0, "linear"));
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  window.__cover = (o, ms, ease) => sheet.replaceSync(COVER(o, ms, ease));
  window.__lift = () => requestAnimationFrame(() => requestAnimationFrame(() => { window.__cover(0, 200, "cubic-bezier(.22,1,.36,1)"); window.__lifted = true; }));
  const install = () => {
    if (location.protocol === "file:" || document.getElementById("__cur")) return; // no pointer on the full-screen cards
    const c = document.createElement("div");
    c.id = "__cur";
    c.style.cssText = "position:fixed;z-index:2147483646;left:0;top:0;width:22px;height:22px;pointer-events:none;"
      + "background:url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='22' height='22'><path d='M3 2l15 9-7 1.5L8 20z' fill='%230d2c2e' stroke='white' stroke-width='1.5'/></svg>\") no-repeat;";
    document.documentElement.appendChild(c);
    const xy = JSON.parse(sessionStorage.getItem("__xy") || "[1300,560]");
    c.style.transform = `translate(${xy[0]}px,${xy[1]}px)`;
    addEventListener("mousemove", (e) => { c.style.transform = `translate(${e.clientX}px,${e.clientY}px)`; sessionStorage.setItem("__xy", JSON.stringify([e.clientX, e.clientY])); }, true);
    addEventListener("mousedown", (e) => {
      const r = document.createElement("div");
      r.style.cssText = `position:fixed;z-index:2147483645;left:${e.clientX - 18}px;top:${e.clientY - 18}px;width:36px;height:36px;border-radius:50%;`
        + "background:rgba(168,57,29,.35);pointer-events:none;transition:transform .45s ease,opacity .45s ease;";
      document.documentElement.appendChild(r);
      requestAnimationFrame(() => { r.style.transform = "scale(2.2)"; r.style.opacity = "0"; });
      setTimeout(() => r.remove(), 500);
    }, true);
  };
  if (document.readyState === "loading") addEventListener("DOMContentLoaded", install); else install();
  // the site's footer sits where the captions go
  const tidy = new CSSStyleSheet();
  tidy.replaceSync("footer.card{visibility:hidden}");
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, tidy];
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  // the flag, not only the page setting, is what makes the frames full size
  const browser = await chromium.launch({ channel: "chromium", args: ["--force-device-scale-factor=1.2",
    "--enable-gpu", "--ignore-gpu-blocklist", "--use-angle=vulkan", "--enable-features=Vulkan"] }); // 60 frames a second instead of 15
  const ctx = await browser.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1.2, colorScheme: "light" });
  await ctx.addInitScript(PAGE_INIT);
  // Stands in for Cloudflare's bot check on this local copy, as in the browser tests.
  await ctx.route("https://challenges.cloudflare.com/**", (r) => r.fulfill({ contentType: "text/javascript",
    body: "window.turnstile={remove(){},render(e,o){setTimeout(()=>o.callback('t'),20);return 'w'}}" }));
  const page = await ctx.newPage();

  // Full-size frames with their own times: Playwright's built-in video is too soft for text.
  const cdp = await ctx.newCDPSession(page);
  const frames = [];
  cdp.on("Page.screencastFrame", ({ data, metadata, sessionId }) => {
    const file = `${String(frames.length).padStart(5, "0")}.jpg`;
    frames.push({ file, at: metadata.timestamp });
    writeFileSync(join(shots, file), Buffer.from(data, "base64"));
    cdp.send("Page.screencastFrameAck", { sessionId }).catch(() => {});
  });
  const film = () => cdp.send("Page.startScreencast", { format: "jpeg", quality: 92, maxWidth: 1920, maxHeight: 1080 }).catch(() => {});
  page.on("framenavigated", (f) => { if (f === page.mainFrame()) film(); });
  await film();
  let t0 = Date.now();
  const timeline = [], events = [];
  const now = () => (Date.now() - t0) / 1000;
  const log = (kind, extra = {}) => events.push({ t: now(), kind, ...extra });
  let cutAway = 0; // seconds of this scene the edit removes
  /** Waits until `s` seconds into this scene's narration. */
  const at = async (s) => { const w = timeline.at(-1).start + 0.35 + s + cutAway - now(); if (w > 0) await sleep(w * 1000); };

  async function moveTo(locator, { click = true, hold = 40 } = {}) {
    const b0 = await locator.boundingBox();
    // glide there like a person scrolling
    if (b0.y < 110 || b0.y + b0.height > H - 60) {
      await smoothScroll((await page.evaluate(() => scrollY)) + b0.y - H * 0.5, 900);
      await sleep(150);
    }
    let b = await locator.boundingBox();
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2, { steps: 26 });
    await sleep(220);
    for (let i = 0; i < 40; i++) { // the page may still be gliding: press only once the button stands still under the pointer
      const n = await locator.boundingBox();
      if (Math.abs(n.y - b.y) < 0.5 && Math.abs(n.x - b.x) < 0.5) break;
      b = n;
      await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
      await sleep(60);
    }
    if (click) { log("click"); await page.mouse.down(); await sleep(hold); await page.mouse.up(); }
  }
  const hold = (locator) => moveTo(locator, { hold: 950 }); // approving is press and hold

  const yOf = (locator, gap = 100) => locator.evaluate((el, g) => el.getBoundingClientRect().top + scrollY - g, gap);

  /** A page change: fade out, load, fade in. The edit cuts the blank part. */
  async function go(url, ready) {
    const w = now();
    log("whoosh");
    await page.evaluate(() => window.__cover?.(1, 150, "ease-in")).catch(() => {});
    await sleep(150);
    await page.goto(url, { waitUntil: "load" });
    await ready?.();
    await page.evaluate(() => window.__lift());
    await page.waitForFunction(() => window.__lifted === true, null, { timeout: 5000 });
    log("loaded");
    cutAway += Math.max(0, now() - w - 0.15);
  }
  /** Marks a spot to zoom on. The edit does the zoom: the page's fixed parts would jump if the browser did it. */
  async function punch(locator, { scale = 1.3, hold = 2000, cx, wait = true } = {}) {
    const b = await locator.boundingBox();
    log("punch", { scale, dur: 0.75 + hold / 1000 + 0.6, cx: cx ?? (b.x + b.width / 2) / W, cy: (b.y + b.height / 2) / H });
    if (wait) await sleep(750 + hold + 600);
  }
  const CARD = { scale: 1.18, cx: 0.3 }; // keeps the whole draft card in the frame, and the captions' column beside it
  const away = () => page.mouse.move(1290, 560, { steps: 14 });

  /** A scene lasts at least its narration plus `pad`. */
  async function scene(id, fn, pad = 0.8) {
    if (cut.has(id)) return;
    const begin = now();
    cutAway = 0;
    timeline.push({ id, start: begin });
    process.stdout.write(`▶ ${id} @ ${begin.toFixed(1)}s\n`);
    await fn();
    const want = durations[id] + 0.35 + pad + cutAway - (now() - begin);
    if (want > 0) await sleep(want * 1000);
    else process.stdout.write(`  ${(-want).toFixed(1)}s longer than its line\n`);
  }

  async function smoothScroll(y, ms = 900) {
    await page.mouse.wheel(0, 1); // a real wheel turn: the app stops its own scrolling when a person takes over
    await page.evaluate(async ([to, ms]) => {
      const from = scrollY, t = performance.now();
      await new Promise((done) => { const f = (n) => { const k = Math.min(1, (n - t) / ms); const e = 1 - (1 - k) ** 3;
        scrollTo(0, from + (to - from) * e); k < 1 ? requestAnimationFrame(f) : done(); }; requestAnimationFrame(f); });
    }, [y, ms]);
  }

  // Fresh sandbox for this take.
  await page.goto(`${BASE}/`);
  await page.evaluate(() => fetch("/api/demo/reset", { method: "POST" }));
  await page.reload();
  await page.getByTestId("sheet").waitFor();
  await page.evaluate(() => window.__lift());
  await sleep(1500);

  const card = page.getByTestId("stack").locator("article");
  const next = (old) => page.waitForFunction((was) => { // the next draft is on top, or none is left
    const a = document.querySelector('[data-testid="stack"] article');
    return !a || (a.dataset.status === "pending" && a.textContent !== was);
  }, old);
  t0 = Date.now();

  await scene("title", async () => {
    await page.mouse.move(1240, 480, { steps: 10 });
  }, 0.2);

  await scene("sheet", async () => {
    await smoothScroll(await yOf(page.getByTestId("sheet"), 72), 1500);
    await at(durations.sheet - 0.2);
    await smoothScroll(0, 1000);
  }, 0.3);

  await scene("run", async () => {
    await moveTo(page.getByTestId("run-now"));
    log("note", { text: "This run uses saved AI answers", dur: 4 });
    await page.mouse.move(860, 640, { steps: 14 });
    await sleep(4200);
    log("hook", { name: "run", dt: 0 });
    await page.getByTestId("stack").waitFor({ timeout: 90_000 });
    await sleep(1900); // the page glides to the first draft by itself
  }, 0.2);

  await scene("why", async () => {
    await smoothScroll(await yOf(card, 90), 700);
    log("hook", { name: "draft", dt: 0.4 });
    await at(1.7);
    await moveTo(card.getByRole("button", { name: "Why this draft" }));
    const shown = card.getByTestId("evidence");
    await shown.waitFor({ timeout: 2000 }); // the click landed
    await away();
    await sleep(1100); // the page glides to it by itself
    await punch(shown, { ...CARD, hold: 1100 });
  }, 0.4);

  await scene("edit", async () => {
    await moveTo(card.getByTestId("edit"));
    const box = card.getByTestId("edit-box");
    await box.waitFor();
    await smoothScroll(await yOf(card, 90), 600);
    // put the caret before the sign-off and type a line, like a person would
    await box.evaluate((ta) => {
      const i = ta.value.search(/\n\n(Best|Thanks|Kind regards|Cheers),?/);
      ta.focus({ preventScroll: true });
      ta.setSelectionRange(i < 0 ? ta.value.length : i, i < 0 ? ta.value.length : i);
    });
    await page.keyboard.type(" Shall we talk it through on Monday?", { delay: 16 });
    await smoothScroll(await yOf(card.getByTestId("diff"), 300), 700);
    await sleep(700);
    await moveTo(card.getByRole("button", { name: "Save draft" }));
    await card.getByTestId("edit").waitFor();
  }, 0.1);

  await scene("approve", async () => {
    const was = await card.textContent();
    await hold(card.getByTestId("approve"));
    await sleep(700);
    await next(was);
  }, 0.4);

  await scene("crash", async () => {
    await smoothScroll(await yOf(card, 90), 700);
    await at(1.6);
    await moveTo(card.getByTestId("try-break"));
    await sleep(300);
    await moveTo(card.getByTestId("simulate-crash"));
    const was = await card.textContent();
    await hold(card.getByTestId("approve"));
    await sleep(900);
    await next(was);
  }, 0.4);

  await scene("reject", async () => {
    await smoothScroll(await yOf(card, 90), 600);
    await at(0.7);
    await moveTo(card.getByTestId("reject"));
    await card.getByTestId("reject-reason").waitFor();
    await page.keyboard.type("Too formal. Two friendly lines, please.", { delay: 24 });
    await moveTo(card.getByTestId("confirm-reject"));
    await card.waitFor({ state: "detached" });
    await sleep(500);
  }, 0.4);

  await scene("outbox", async () => {
    const seen = (id) => page.getByTestId(id).filter({ visible: true }); // the page before this one stays in the DOM, hidden
    await go(`${BASE}/outbox`, () => seen("recovery").waitFor({ timeout: 45_000 }));
    await away();
    await at(2.1); // the chapter label has gone
    log("hook", { name: "outbox", dt: 0 });
    await punch(seen("recovery"), { scale: 1.3, hold: 2600, cx: 0.5 });
    const crashed = seen("outbox-item").filter({ has: page.getByTestId("recovery") });
    await at(durations.outbox * 0.66);
    await moveTo(crashed.getByTestId("retry-send"));
    await seen("skipped-safely").waitFor();
  }, 0.9);

  const lines = readFileSync(join(work, "kill_test.txt"), "utf8").trim().split("\n"); // from: make kill-test
  await scene("kill", async () => { await go(asset("terminal.html", "#" + encodeURIComponent(JSON.stringify(lines)))); await at(durations.kill); log("hook", { name: "kill", dt: 0 }); }, 1.2);

  await scene("dates", async () => {
    const sheet = page.getByTestId("sheet");
    const ai = sheet.getByTestId("date-read").filter({ hasText: "AI" });
    await go(`${BASE}/`, () => ai.first().waitFor());
    await sleep(300);
    await smoothScroll(await yOf(ai.first(), 640), 1200);
    await at(3.4);
    await punch(ai.first(), { scale: 1.4, hold: 3000, cx: 0.5 });
  }, 0.6);

  await scene("trace", async () => {
    const trace = page.getByTestId("trace");
    await go(`${BASE}/runs`, () => trace.waitFor());
    await sleep(400);
    const step = page.locator('[data-testid="trace"] li[data-kind="tool_end"]').first(); // the latest first: the client update being drafted
    await smoothScroll(await yOf(step, 200), 900);
    await at(1.6);
    await moveTo(step.locator("button"));
    await away();
    await at(durations.trace * 0.68);
    await smoothScroll(await yOf(page.locator('[data-testid="trace"] li[data-kind="decision"]').first(), 330), 1200);
  }, 0.9);

  await scene("tests", async () => { await go(asset("tests.html")); }, 0.8);
  await scene("end", async () => { await go(asset("end.html")); }, 1.6);

  const total = now();
  await browser.close();
  // each frame stays up until the next one; time 0 is t0
  const times = frames.map((f, i) => (i ? Math.max(0, f.at - t0 / 1000) : 0));
  const list = frames.map((f, i) => `file 'shots/${f.file}'\nduration ${Math.max(0.001, (times[i + 1] ?? total) - times[i]).toFixed(4)}`);
  writeFileSync(join(work, "shots.txt"), list.join("\n") + `\nfile 'shots/${frames.at(-1).file}'\n`);
  execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", join(work, "shots.txt"),
    "-vf", "fps=30,scale=1920:1080:flags=lanczos", "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-pix_fmt", "yuv420p", join(work, "raw.mp4")]);
  rmSync(shots, { recursive: true, force: true }); // over a gigabyte
  writeFileSync(join(work, "timeline.json"), JSON.stringify({ warmup: 0, total, size: [W, H], scenes: timeline, events }, null, 1));
  console.log(`✓ raw.mp4, ${total.toFixed(1)}s, ${frames.length} frames`);
}

main().catch((e) => { console.error(e); process.exit(1); });
