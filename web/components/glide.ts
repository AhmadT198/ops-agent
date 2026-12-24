/** One scroll movement that chases the latest target, instead of a new one for every change.
 *
 *  "steps": keep the agent's newest step on screen while it works.
 *  "drafts": carry on to where the drafts begin.
 *  The target is measured on every frame, so the page can grow or fold while it moves. A person's own
 *  scrolling always wins: they are left alone until they scroll back to the newest step. */

const ROOM = 120; // kept free below the newest step
const PACE = { steps: 0.6, drafts: 0.65 }; // seconds; larger is gentler

type Mode = keyof typeof PACE;

const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

export class Glide {
  private mode: Mode | null = null;
  private el: () => Element | null | undefined = () => null;
  private away = false; // the visitor scrolled off the newest step
  private y = 0;
  private v = 0;
  private then = 0;
  private frame = 0;
  private still = 0;
  private byHand = -Infinity;
  private up = false;
  private finger = 0;

  /** Follow the last of the steps. */
  follow(el: () => Element | null | undefined) {
    this.away = false;
    this.go("steps", el);
  }

  /** Move on to the drafts, unless the visitor is reading something else. */
  land(el: () => Element | null | undefined) {
    if (this.away) this.stop();
    else this.go("drafts", el);
  }

  stop() {
    this.mode = null;
    this.v = 0;
    cancelAnimationFrame(this.frame);
  }

  private go(mode: Mode, el: () => Element | null | undefined) {
    if (!this.mode) this.v = 0; // otherwise keep the speed: it is the same movement
    this.mode = mode;
    this.el = el;
    this.y = scrollY;
    this.still = 0;
    this.then = performance.now();
    cancelAnimationFrame(this.frame);
    this.frame = requestAnimationFrame(this.tick);
  }

  private target(): number {
    const el = this.el();
    if (!el || (this.mode === "steps" && this.away)) return this.y;
    const box = el.getBoundingClientRect();
    const to = this.mode === "steps"
      ? Math.max(this.y, scrollY + box.bottom + ROOM - innerHeight) // only ever down
      : scrollY + box.top - parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop || "0") - 16;
    return Math.min(Math.max(0, to), document.documentElement.scrollHeight - innerHeight);
  }

  private tick = (now: number) => {
    if (!this.mode) return;
    const dt = Math.min(0.05, Math.max(0.001, (now - this.then) / 1000));
    this.then = now;
    if (Math.abs(scrollY - this.y) > 1.5) this.y = scrollY; // moved by the visitor, or by the browser as the page changed height
    const to = this.target();
    if (reduced()) {
      this.y = to;
      this.v = 0;
    } else if (this.mode === "steps" && this.away) {
      this.v = 0;
    } else {
      // a critically damped spring: starts gently, ends gently, never overshoots
      const w = 2 / PACE[this.mode];
      const x = w * dt;
      const decay = 1 / (1 + x + 0.48 * x * x + 0.235 * x * x * x);
      const off = this.y - to;
      const push = (this.v + w * off) * dt;
      this.v = (this.v - w * push) * decay;
      this.y = to + (off + push) * decay;
    }
    if (Math.abs(this.y - scrollY) > 0.1) scrollTo({ top: this.y, behavior: "instant" });
    this.still = Math.abs(this.y - to) < 0.5 && Math.abs(this.v) < 2 ? this.still + dt : 0;
    if (this.mode === "drafts" && this.still > 1) return this.stop(); // arrived, and nothing has moved since
    this.frame = requestAnimationFrame(this.tick);
  };

  private hand = (e: Event) => {
    if (!this.mode) return;
    if (e instanceof WheelEvent) this.up = e.deltaY < 0;
    else if (e instanceof KeyboardEvent) {
      if (!["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(e.key)) return;
      this.up = ["ArrowUp", "PageUp", "Home"].includes(e.key) || (e.key === " " && e.shiftKey);
    } else if (e.type === "touchmove") {
      const y = (e as TouchEvent).touches[0].clientY;
      this.up = y > this.finger; // the page moves up as the finger moves down
      this.finger = y;
    } else {
      this.up = false;
      this.finger = (e as PointerEvent).clientY;
    }
    this.byHand = performance.now();
    if (this.mode === "drafts") this.stop();
    else if (this.up) this.away = true; // at once: a step arriving now must not pull the page back
  };

  private scrolled = () => {
    // a flick keeps scrolling for a moment after the finger is gone
    if (this.mode !== "steps" || performance.now() - this.byHand > 1000) return;
    const box = this.el()?.getBoundingClientRect();
    if (box) this.away = this.up || box.top < 0 || box.bottom > innerHeight;
  };

  /** Start noticing the visitor's own scrolling. Returns the way to stop. */
  listen() {
    const by = ["wheel", "touchmove", "keydown", "pointerdown"];
    by.forEach((e) => addEventListener(e, this.hand, { passive: true }));
    addEventListener("scroll", this.scrolled, { passive: true });
    return () => {
      this.stop();
      by.forEach((e) => removeEventListener(e, this.hand));
      removeEventListener("scroll", this.scrolled);
    };
  }
}
