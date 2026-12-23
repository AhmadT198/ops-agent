# Design

How the web app looks, and why. The values live in `web/app/globals.css`; this file explains them.

## The idea

The agent reads dates that people typed in every possible way. Those dates are the background: huge, and drifting
while they are messy. Once the agent has read them, they line up in one format. Everything you read or press sits on
glass panes in front.

## Rules

- **The dates are always nearby.** `web/lib/dates.ts` builds them around the visitor's own day, never more than nine
  days away. The day is read in the browser, because the pages are built once and served for weeks.
- **Colour means the same thing everywhere.** Coral is late, teal is upcoming, cream is done.
- **Text never sits straight on the dates.** Panes are 86% solid. Every text colour keeps at least 5:1 on them, over any
  background colour, in light and dark.
- **One layer of glass.** Inside a pane, use `.panel` (a tint). The menu is nearly solid, because the page scrolls under it.
- **Movement can be stopped.** "Pause background" shows only while the dates move. With reduced motion they never move,
  and with reduced transparency the panes are solid. `/admin` has no dates: it is a working page on real data.
- **Approving a draft in the demo takes a hold (0.7 s)**, so a stray click can't do it. Sliding off cancels, a short tap
  explains itself, and one key press works from the keyboard. The text approved is the text on screen when the press began.
  Two places use a normal click: "Save & approve", which follows an edit, and the ops lead's page at `/admin`.

## Pieces

| | |
|---|---|
| Palette | "Lagoon". Light: page `#a9d3cf`, text `#0d2c2e`, accent `#a8391d`, approve `#8fd0a8`. Dark has its own values, not inverted ones |
| Type | Onest, self-hosted (`web/app/fonts/`, SIL Open Font License) |
| Corners | tags 7 px, buttons and fields 13 px, inner panels 16 px, panes 26 px |
| Icons | Lucide (`web/components/Icon.tsx`, notice in `web/THIRD_PARTY_NOTICES.md`) |
| Home page | `TodayView.tsx` (run), then `Guide.tsx` (decide one draft at a time, then "Sent once") |
