/** One scroll movement that chases the latest target, instead of a new one for every change.
 *
 *  "steps": keep the agent's newest step on screen while it works.
 *  "card": put a draft in the middle of the screen, or right under the menu if it is too tall for that.
 *  "top": put the start of something right under the menu.
 *  "reveal": something opened: move only as far as it takes to see it.
 *  "finish": like "reveal", but if it is too tall, show its end, where the buttons are.
 *  "back": it was closed again: put its button back where it was on the screen when it was pressed.
 *  The target is measured on every frame, so the page can grow or fold while it moves. A person's own
 *  scrolling always wins: they are left alone until they scroll back to the newest step, or press something. */

const ROOM = 120; // kept free below the newest step
const EDGE = 24; // kept free below something that opened
const PACE = { steps: 0.6, card: 0.65, top: 0.65, reveal: 0.45, finish: 0.45, back: 0.45 }; // seconds; larger is gentler

type Mode = keyof typeof PACE;
type Find = () => Element | null | undefined;

const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

class Glide {
  private mode: Mode | null = null;
  private el: Find = () => null;
  private ends: Find[] = []; // "reveal" can go on to the end of one of these: the first that fits on the screen. For "card", what is above it
  private away = false; // the visitor scrolled somewhere else
  private y = 0;
  private v = 0;
  private then = 0;
  private frame = 0;
  private still = 0;
  private tall = 0;
  private place = 0; // how far down the page the target is
  private dragged = 0;
  private spot = new WeakMap<Element, number>(); // a button -> where on the screen it was when it opened something
  private at = 0;
  private byHand = -Infinity;
  private up = false;
  private finger = 0;

  /** Follow the last of the steps. */
  follow(el: Find) {
    this.away = false;
    this.go("steps", el);
  }

  /** Move on to what comes next, unless the visitor has scrolled somewhere else since the run or since `expect`.
   *  `above` is what belongs with a card: the two are centred together if both fit. */
  land(el: Find, mode: "card" | "top" = "card", above?: Find) {
    if (this.away) this.stop();
    else this.go(mode, el, above && [above]);
  }

  /** The visitor pressed something that leads on: the next `land` may move the page. */
  expect() {
    this.away = false;
  }

  /** The visitor opened something: bring it into view, on to the end of the first of `ends` that fits with it. */
  reveal(el: Find, ...ends: Find[]) {
    if (this.mode === "steps") return; // the agent is at work, and its newest step has the page
    this.away = false;
    this.go("reveal", el, ends);
  }

  /** The visitor finished with something: show all of it down to `end`, or at least the end. */
  finish(el: Find, end: Find) {
    if (this.mode === "steps") return;
    this.away = false;
    this.go("finish", el, [end]);
  }

  stop() {
    this.mode = null;
    this.v = 0;
    cancelAnimationFrame(this.frame);
  }

  /** `button` opens something: remember where it is, and bring what it opens into view. */
  open(button: Element, el: Find, ...ends: Find[]) {
    this.spot.set(button, button.getBoundingClientRect().top);
    this.reveal(el, ...ends);
  }

  /** The same `button` closed it: back to where the visitor was. */
  close(button: Element) {
    const at = this.spot.get(button);
    this.spot.delete(button);
    if (at === undefined || this.mode === "steps") return;
    this.at = at;
    this.away = false;
    this.go("back", () => button);
  }

  private go(mode: Mode, el: Find, ends: Find[] = []) {
    if (!this.mode) this.v = 0; // otherwise keep the speed: it is the same movement
    this.mode = mode;
    this.el = el;
    this.ends = ends;
    this.y = scrollY;
    this.still = 0;
    this.dragged = 0;
    this.then = performance.now();
    cancelAnimationFrame(this.frame);
    this.frame = requestAnimationFrame(this.tick);
  }

  private target(): number {
    const el = this.el();
    if (!el || (this.mode === "steps" && this.away)) return this.y;
    const box = el.getBoundingClientRect();
    const menu = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop || "0");
    let to = this.y;
    if (this.mode === "steps") to = Math.max(this.y, scrollY + box.bottom + ROOM - innerHeight); // only ever down
    else if (this.mode === "back") to = scrollY + box.top - this.at;
    else if (this.mode === "top") to = scrollY + box.top - menu - 16;
    else if (this.mode === "card") {
      const above = this.ends[0]?.()?.getBoundingClientRect().top ?? box.top;
      const top = innerHeight - menu - (box.bottom - above) >= 16 ? above : box.top;
      const spare = innerHeight - menu - (box.bottom - top);
      // too tall: the drafts peeking out above it may go behind the menu, so its buttons have more chance to show
      const peek = parseFloat(getComputedStyle(el).paddingTop);
      to = scrollY + top - menu + (spare > 0 ? -spare / 2 : Math.min(peek, -spare));
    }
    else {
      const room = innerHeight - EDGE - menu;
      const bottom = this.ends.map((end) => end()?.getBoundingClientRect().bottom ?? Infinity).find((b) => b - box.top <= room) ?? box.bottom;
      if (this.mode === "finish" && bottom === box.bottom) to = scrollY + (this.ends[0]()?.getBoundingClientRect().bottom ?? bottom) - innerHeight + EDGE;
      else if (bottom - box.top > room) {
        // too tall to see all of it: show its start, unless that is near the top already
        if (box.top < menu || box.top > menu + room / 4) to = scrollY + box.top - menu;
      } else if (box.top < menu) to = scrollY + box.top - menu;
      else if (bottom > innerHeight - EDGE) to = scrollY + bottom - innerHeight + EDGE;
    }
    return Math.min(Math.max(0, to), document.documentElement.scrollHeight - innerHeight);
  }

  private tick = (now: number) => {
    if (!this.mode) return;
    const dt = Math.min(0.05, Math.max(0.001, (now - this.then) / 1000));
    this.then = now;
    const tall = document.documentElement.scrollHeight;
    const moved = Math.abs(scrollY - this.y) > 1.5;
    // Moved, frame after frame, while the page kept its height and the target its place on it: someone is dragging the
    // scrollbar, which sends no event of its own. When something above folds, the browser moves the page too, but then the target's place changes.
    const place = scrollY + (this.el()?.getBoundingClientRect().top ?? 0);
    this.dragged = moved && tall === this.tall && Math.abs(place - this.place) < 1 ? this.dragged + 1 : 0;
    this.tall = tall;
    this.place = place;
    if (this.dragged >= 3 && this.mode !== "steps") {
      this.away = true;
      return this.stop();
    }
    if (moved) this.y = scrollY; // by the visitor, or by the browser as the page changed height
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
    if (this.mode !== "steps" && this.still > 1) return this.stop(); // arrived, and nothing has moved since
    this.frame = requestAnimationFrame(this.tick);
  };

  private hand = (e: Event) => {
    if (e instanceof WheelEvent) this.up = e.deltaY < 0;
    else if (e instanceof KeyboardEvent) {
      const tab = e.key === "Tab" && !e.ctrlKey && !e.altKey && !e.metaKey; // the browser brings what gets the focus into view
      if (!tab && !["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(e.key)) return;
      // Tab scrolls only if what comes next is off the screen, so by itself it is not yet a turn upwards
      this.up = ["ArrowUp", "PageUp", "Home"].includes(e.key) || (e.key === " " && e.shiftKey);
    } else if (e.type === "touchmove") {
      const y = (e as TouchEvent).touches[0].clientY;
      this.up = y > this.finger; // the page moves up as the finger moves down
      this.finger = y;
    } else {
      this.up = false;
      this.finger = (e as PointerEvent).clientY;
    }
    // a press scrolls nothing by itself: what follows Run now is this movement, not the visitor's
    if (e.type !== "pointerdown") this.byHand = performance.now();
    if (this.mode !== "steps") {
      this.away = true;
      this.stop();
    } else if (this.up) this.away = true; // at once: a step arriving now must not pull the page back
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

/** The page has one scroll position, so it has one Glide. */
export const glide = new Glide();
