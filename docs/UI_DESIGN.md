# UI Design System — PaperBridge Local

Established in the 2026-12 UI/UX refresh (branch `feat/ui-ux-refresh-20261204`).
Direction: **Scholarly Archival Desk** — a calm, archival desk for long
academic reading sessions. Warm paper background, Oxford Navy ink, one
editorial accent for formula protection. Flat surfaces, hierarchy from
spacing and type, not decoration.

All values live as CSS variables in `frontend/src/styles.css` (`:root`).
Components must use the tokens (directly or via the utility classes);
do not hard-code hex values or pixel font sizes in TSX.

## Color tokens

| Token | Value | Role |
| --- | --- | --- |
| `--color-bg-canvas` | `#F7F6F2` | Page background (warm paper) |
| `--color-surface` | `#FFFFFF` | Cards, header, inputs, modals |
| `--color-surface-subtle` | `#EFEDE6` | Sub-panels, table headers, chips |
| `--color-surface-hover` | `#E5E2D9` | Hover for secondary surfaces |
| `--color-surface-disabled` | `#EAE7DF` | Disabled background (never use opacity) |
| `--color-border-subtle` | `#DDD9CE` | Card borders, dividers |
| `--color-border-strong` | `#78756C` | Input borders (4.61:1 on white) |
| `--color-text-primary` | `#1A1D21` | Headings, body (16.91:1 on white) |
| `--color-text-secondary` | `#3F4650` | Subtitles, secondary labels (9.53:1) |
| `--color-text-muted` | `#555D68` | Meta, placeholders, disabled text (≥5.39:1) |
| `--color-primary` | `#1E3A5F` | Primary actions, active step, progress |
| `--color-primary-hover` | `#142945` | Primary hover |
| `--color-primary-soft` | `#EBF1F8` | Selected item / info background |
| `--color-primary-border` | `#9CB6D4` | Info / active-step borders |
| `--color-link` | `#1B4980` | Links (always underlined) |
| `--color-focus-ring` | `#1E3A5F` | `:focus-visible` outline |
| `--color-success-*` | `#155734` / `#EAF6EE` / `#8CC7A3` | Done / verified |
| `--color-warning-*` | `#7C4206` / `#FDF4E3` / `#E2B96F` | Unsaved / pending / mock |
| `--color-danger-*` | `#981B1B` / `#FCECEC` / `#E3A2A2` | Errors / delete |
| `--color-danger-solid` | `#A61B1B` | Destructive confirm actions |
| `--color-launch-*` | `#11535E` / `#E6F4F6` / `#8CC4CE` | Launch-verified badge |
| `--color-field-hint` | `#115E59` | Field hints |
| `--color-formula-*` | `#732343` / `#F8ECF1` / `#CFA0B3` | Formula protection (Editorial Claret) |

All text/background pairs above meet WCAG 2.1 AA (≥4.5:1 for text,
≥3:1 for input borders). Disabled states keep ≥5.39:1 by using
`--color-surface-disabled` + `--color-text-muted` instead of opacity.

## Typography

System fonts only — the app is local/offline and CSP is
`default-src 'self'`, so no web fonts.

- `--font-sans`: `"Yu Gothic UI", "Meiryo", "Hiragino Kaku Gothic ProN",
  "Segoe UI", -apple-system, BlinkMacSystemFont, sans-serif`
- `--font-mono`: `"Cascadia Mono", "Consolas", "SFMono-Regular",
  "BIZ UDGothic", ui-monospace, monospace` (hashes, job IDs, paths)

| Token | Size / weight | Use |
| --- | --- | --- |
| `--text-hero` | 32px / 800 | Progress % KPI (tabular-nums) |
| `--text-h1` | 20px / 700 | App title |
| `--text-h2` | 18px / 700 | Card titles |
| `--text-h3` | 16px / 700 | Sub-section headings |
| `--text-body` | 16px / 400, lh 1.6 | Prose, source/translation text |
| `--text-ui` | 14px / 500–600, lh 1.5 | Labels, buttons, inputs, table cells |
| `--text-meta` | 13px / 500–600 | Captions, hints, metadata |
| `--text-badge` | 12px / 700 | Badges, compact buttons — **minimum size; 11px is banned** |

Utility classes: `.text-prose`, `.text-ui`, `.text-meta`, `.text-mono`.

## Spacing, radius, elevation

- Spacing scale (4px grid): `--space-1..8` = 4/8/12/16/20/24/32px.
- Radius: `--radius-sm` 4px, `--radius-md` 6px, `--radius-lg` 10px,
  `--radius-pill` 999px.
- Shadows are restricted to three tokens: `--shadow-header`,
  `--shadow-paper` (PDF page), `--shadow-modal`. Cards have **no shadow**.
- No gradients anywhere. No decorative animation on data.
  `prefers-reduced-motion` disables transitions/animations.

## Components / patterns

- Header is sticky; the 4 nav tabs are a workflow stepper
  (`.nav-step-num` number chips, `aria-current="step"` on the active tab).
- Buttons: `.btn` + `.btn-primary` / `.btn-secondary` / `.btn-danger-sm`,
  sizes `.btn-sm` / `.btn-compact`, min height 38px (44px touch at ≤480px).
- Panels: `.card`, `.subpanel`, `.subpanel-subtle`; selectable rows use
  `.selectable-item` (+ `.is-selected`); upload uses `.dropzone`
  (+ `.is-dragging`); formula regions use `.formula-box`,
  `.formula-part-protected`, `.formula-part-translate`.
- Breakpoints: 1024px (viewer+sidebar stacks), 768px (single column,
  tighter padding), 480px (nav becomes 2×2 grid).

## Anti-slop audit (2026-12-04)

- `11px` font sizes in `frontend/src`: **0** (was 18+ inline occurrences).
- `#7c3aed`, `#2563eb`, `linear-gradient` in `frontend/src`: **0**.
- External font/CDN references: **0** (offline/CSP preserved).
- All pre-existing class names preserved; visible copy, `data-testid`,
  and emoji status labels (🔄, [∑], [🔒手動], ⚠Fallback) unchanged —
  existing vitest suite passes unedited (44/44).

## Future work

- Dark mode: tokens are semantic (`--color-surface`, `--color-text-*`),
  so a `@media (prefers-color-scheme: dark)` block redefining only the
  color tokens in `:root` is the intended path. Not shipped in v1.
- Inline styles: many components still carry layout inline styles, but
  their values now reference the tokens above. Migrating the remaining
  static ones to classes can continue incrementally.
- Screen2 SVG overlay colors are written as literal hex/rgba values
  (matching the tokens) because SVG presentation attributes do not
  reliably resolve CSS `var()`. Keep them in sync with
  `--color-formula-*` / `--color-primary` when tokens change.
- Selected rows (`.selectable-item.is-selected`) use a primary border
  plus an inset 3px left bar so selection meets WCAG 1.4.11 (≥3:1)
  without relying on the soft background alone.
