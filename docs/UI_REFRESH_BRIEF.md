# UI/UX Refresh Brief — PaperBridge Local

## Product
Local-only academic PDF translator (EN→JA), formula-protection first.
React 18 + Vite, plain CSS in `frontend/src/styles.css` (551 lines), NO CSS
framework, NO external fonts/CDN (CSP is `default-src 'self'`, app must work
offline on Windows). System font stack only.

## Current state (audited by Muse, 2026-12-04)
- 4 workflow screens: Screen1 Home/Preflight (upload + model selection),
  Screen2 Protection Editor (PDF canvas + regions), Screen3 Progress/Review,
  Screen4 Glossary/Diagnostics. App.tsx renders a header + 4 nav tab buttons.
- styles.css: slate/blue palette (#2563eb primary everywhere), 13px base
  sizes, cards with border+shadow everywhere, one blue gradient progress fill.
- 309 inline `style={{...}}` occurrences across components; dominant inline
  font sizes are 11px (18), 12px (64), 13px (27) — too small, inconsistent.
  Inline colors repeat slate hexes; purple #7c3aed appears 8x in one area.
- Tests (vitest) query by role/text/label, NOT by class names. Class names
  and visible text/structure semantics must stay stable; do not rename
  classes that components use, do not change visible Japanese copy except
  where a UX label is clearly improved and tests still pass.

## Design skills to apply (in ~/.gemini/config/skills/)
- `ui-design`: one palette / one font pairing / 4-8px spacing scale; hierarchy
  by size AND weight; body >=16px where it's prose, line-height 1.5-1.7;
  contrast >=4.5:1 incl. muted/placeholder/disabled; spacing before borders/
  cards/shadows; native semantic elements, visible :focus-visible, keyboard;
  anti-slop: no purple/blue gradient hero, no generic 3-card emoji row, no
  centred-everything, no decorative animation on data; check 1440/768/390.
- `ui-ux-pro-max`: decide ONE design direction for this product type
  (scholarly, trustworthy, calm desktop research tool) — pattern, palette,
  typography pairing (within system fonts), anti-patterns, pre-delivery
  checklist. Do not improvise a second palette mid-way.

## Scope of this refresh (v1)
1. Rewrite `frontend/src/styles.css` as a token-based design system:
   CSS variables for color/spacing/radius/type scale, all existing class
   names preserved, larger readable type scale, clear primary/secondary/
   danger hierarchy, sticky header, workflow-stepper look for nav tabs,
   focus-visible states, prefers-reduced-motion, responsive breakpoints.
2. `frontend/src/App.tsx`: header/nav markup only — semantic <nav>,
   aria-current on active tab, step numbers in tabs. No logic changes.
3. Inline-style cleanup in components: replace repeated tiny font sizes
   (11/12px for readable text) with the new scale via classes or updated
   values; keep layout-critical inline styles. Do this per-file, carefully.
4. A short `docs/UI_DESIGN.md` documenting tokens, palette, type scale,
   and the anti-slop audit result.

## Out of scope
- Backend, API client logic, PDF canvas rendering logic, test files
  (do not edit tests to make them pass), README, new dependencies,
  dark mode (note it as future work in UI_DESIGN.md if tokens allow it).

## Done means
- `npm run build` passes, `npm test` passes (all existing tests).
- Every claim in the summary has a file path + line reference.
- Verifier (separate model) reviews the diff before commit.
