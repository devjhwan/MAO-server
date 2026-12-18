---
name: mao-ui-change
description: Extra checks for MAO jobs that change a screen, style or component (for example devjhwan-studio). Use together with mao-job before proposing or registering such a job.
---

# Screen change checks

## 1. Every state, in a table
- Find the code that decides what is shown (for example `pipeline()` in `src/lib/work/board.ts` for step marks).
- Make a table of every state it can produce and what the screen shows for each, before and after the change. Show it to the user.
- Look for states that mean something different but share one look today (for example waiting vs. in progress).

## 2. See the screen
- Before proposing: open the real staging site with Playwright at 360px wide (phone) and 1280px wide (desktop). The proxy adds the Access credentials; never handle the token. Look only at the screens the change affects; open panels and change filters where it matters.
- Check wrapping, overflow, alignment and spacing at both widths yourself.
- After the job's QA run: read the screenshots in its QA report for the affected screens before reporting to the user.
- A job that changes a screen is never registered as `light`, so QA always runs.

## 3. Rules every request repeats
- Colours, sizes, radii and durations come from CSS variables in `src/styles/global.css`; add a variable instead of a raw value.
- Reuse the shared components (buttons, icons, Pill, row parts) instead of new markup.
- Motion stops under `prefers-reduced-motion: reduce`.
- Icons are `aria-hidden`; meaning is also given as text for screen readers.
- State is shown by colour and shape together, never colour alone.
- The phone layout below 768px is checked as carefully as desktop.
