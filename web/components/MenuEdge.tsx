"use client";

import { usePathname } from "next/navigation";
import { useEffect } from "react";

const SMALL = 260; // px: a panel up to this tall goes as a whole, because half of one is just clutter
const GONE = 300; // ms: a little longer than the fade in globals.css

/** Panels scroll under the floating menu. This makes them dissolve at its edge, so nothing ever sits half behind it.
 *  It only marks them (`data-under`, `--cut`); globals.css does the fading. */
export function MenuEdge() {
  const path = usePathname();
  useEffect(() => {
    const main = document.getElementById("main");
    const menu = document.querySelector("header nav");
    if (!main || !menu) return;
    const back = new Map<HTMLElement, ReturnType<typeof setTimeout>>(); // clear of the menu, fading in again
    let frame = 0;
    const look = () => {
      frame = 0;
      const edge = menu.getBoundingClientRect().bottom;
      const panels = [...main.querySelectorAll<HTMLElement>(".card, .stack, .draft")].filter((el) => !el.parentElement!.closest(".card, .stack, .draft"));
      const boxes = panels.map((el) => el.getBoundingClientRect()); // read everything, then write
      panels.forEach((el, i) => {
        const { top, bottom, height } = boxes[i];
        const cut = edge - top;
        if (cut <= 0 || !height) {
          if (!el.dataset.under || back.has(el)) return;
          el.dataset.under = "clear";
          el.style.setProperty("--cut", "-100px");
          back.set(el, setTimeout(() => {
            back.delete(el);
            delete el.dataset.under;
            el.style.removeProperty("--cut");
          }, GONE));
          return;
        }
        clearTimeout(back.get(el));
        back.delete(el);
        const seen = bottom - edge;
        el.dataset.under = (height < SMALL ? seen < height * 0.8 : seen < 72) ? "gone" : "cut";
        el.style.setProperty("--cut", `${Math.round(cut)}px`);
      });
    };
    const soon = () => { frame ||= requestAnimationFrame(look); };
    soon();
    addEventListener("scroll", soon, { passive: true });
    addEventListener("resize", soon);
    const grown = new ResizeObserver(soon);
    grown.observe(main);
    return () => {
      removeEventListener("scroll", soon);
      removeEventListener("resize", soon);
      grown.disconnect();
      cancelAnimationFrame(frame);
      back.forEach((t, el) => { clearTimeout(t); delete el.dataset.under; });
    };
  }, [path]);
  return null;
}
