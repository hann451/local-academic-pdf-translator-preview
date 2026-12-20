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
  (Exceptions: `.btn-primary:focus-visible`, `.btn-danger:focus-visible`,
  and `.nav-tab-btn.active:focus-visible` pair `outline: 3px solid
  var(--color-focus-ring); outline-offset: 2px;` with `box-shadow: 0 0 0 2px
  var(--color-surface)` as a double-ring focus indicator; buttons and nav
  tabs also use a subtle `inset 0 -2px 0 0` bottom edge that collapses to
  `inset 0 1px 0 0` on `:active` for desk-press depth; `.form-input` /
  `select` `:focus-visible` add a soft `0 0 0 3px rgba(30,58,95,0.14)`
  ring shadow that fades in, with the outline remaining the primary
  indicator.)
- No gradients anywhere. No decorative animation on data.

## Motion

Motion tokens live in `:root` (`frontend/src/styles.css`) and keep the
Scholarly Archival Desk calm and crisp (`transform`/`opacity` only, no
spring/bounce overshoot, no card stagger, no backdrop blur, no menu
animation over `200ms`):

| Token | Value | Use |
| --- | --- | --- |
| `--motion-press-down` | `50ms` | `:active` sink (`translateY(1px)`, icon-only `scale(0.97)`) |
| `--motion-press-release` | `140ms` | Release return transition (`--ease-out`) |
| `--motion-fast` | `120ms` | Hover, link underline-offset, select/focus-in, drawer close |
| `--motion-fast-out` | `80ms` | Input/select focus-out |
| `--motion-base` | `180ms` | Screen entrance, backdrop fade, drawer open (`--ease-out`) |
| `--motion-modal` | `200ms` | Modal dialog & toast entrance (`--ease-out`) |
| `--motion-slow` | `240ms` | Real-value progress bar `scaleX` interpolation |
| `--ease-out` | `cubic-bezier(0.22, 1, 0.36, 1)` | Entrances, releases, disclosures |
| `--ease-in-out` | `cubic-bezier(0.45, 0, 0.55, 1)` | Dropzone drag pulse, indeterminate bar |

- **Buttons & selectables**: resting subtle inset bottom edge collapses on
  `:active` (`50ms` down / `140ms` release) with `translateY(1px)` and no
  whole-button scaling; `scale(0.97)` is reserved for icon-only controls
  (`.zoom-step-btn`, `.toast-close-btn`, `.nav-step-num`, checkboxes/radios).
  Disabled, soft-blocked, and `.btn-success-morph` states stay flat.
- **Menus, inputs & drawers**: `.form-input` / `select` transition border
  and focus ring (`120ms` in / `80ms` out); `.details-drawer` rotates its
  CSS chevron and fades/slides content (`180ms` open / `120ms` close).
- **Modals & screens**: `.modal-backdrop` (`180ms`) and `.modal-dialog`
  (`200ms`, `translateY(4px) scale(0.97)` → `1`) animate on entrance with no
  backdrop blur; `<main key={activeScreen} className="screen-enter">` fades
  in once per screen change (`180ms`, `translateY(6px)` → `0`, no stagger,
  no replay on polls).
- **Progress separation**: determinate job progress (`.progress-bar-fill`)
  uses real measured `displayPercent` via `transform: scaleX(...)` (`240ms`
  `--ease-out`); indeterminate waits (`.btn-spinner`, `.loading-spinner`,
  `.update-progress-fill`) never fabricate percentage progress.
- **Reduced motion**: `@media (prefers-reduced-motion: reduce)` removes all
  spatial movement (`transform: none`), disables spinners/pulses, snaps
  progress/chevron state changes, and keeps `100ms` (`80–120ms`) opacity and
  color transitions.

## Components / patterns

- Header is sticky; the 4 nav tabs are a workflow stepper
  (`.nav-step-num` number chips, `aria-current="step"` on the active tab).
- Buttons: `.btn` + `.btn-primary` / `.btn-secondary` / `.btn-danger-sm`,
  sizes `.btn-sm` / `.btn-compact`, min height 38px (30px for `.btn-sm` /
  `.btn-compact` / `.btn-danger-sm` on desktop; 44px touch target at
  `≤768px` or `@media (pointer: coarse)` including `.details-drawer summary`,
  `.nav-tab-btn`, `.form-input`, and `select`).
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

## Round 2 (2026-12-05): independent audit loop + update notification

Process: per the ui-design skill, the maker did not grade itself. An
independent auditor scored the round-1 UI on 10 items; every item under
8/10 received a CSS-level fix (full log: `docs/UI_REFRESH2_BRIEF.md`).

Audit scores (before → after re-audit): purpose fit 7→8, information
priority 6→7, gaze flow 6→7, whitespace 6→7, readability 7→6→fixed
(see below), material consistency 6→7, medium fit 6→7, originality 5→6,
explainability 7→8, feasibility 9.

Key changes:
- `.grid-2col` top-aligns (`align-items: start`) and widens the primary
  column at ≥1025px (`1.08fr / 0.92fr`); Screen 1's PDF card is the
  "primary stage" (`.card-primary-stage`, 3px Oxford Navy top rule).
- Radios/checkboxes use `accent-color: var(--color-primary)`; option
  labels are `--text-ui` (no more child-larger-than-parent inversion).
- Nav tabs: enabled-inactive = white paper + solid strong border;
  disabled = disabled surface + dashed border + muted text.
- Dropzone is a recessed tray: canvas background, 1.5px dashed strong
  border, `--radius-md`, min-height 220px, content centered.
- `--font-sans` starts with `"BIZ UDPGothic"` (built into Windows
  10/11) for sturdier strokes at 100–125% scaling; no external fonts.
- ≤480px: header is no longer sticky; buttons/inputs get 44px touch
  height. `.btn` min-height is 38px (matches this document).
- Start button area (`.start-job-actions`) is separated by a hairline
  and carries a static hint that hides itself via
  `:has(button:not(:disabled))` once the button enables — no JS.
- Readability regression found by re-audit and fixed: `ch`-based
  widths + `text-wrap: balance` split Japanese words mid-word.
  `.dropzone .text-ui` now uses `max-width: 28em` +
  `word-break: auto-phrase`; `.card-subtitle` uses `42em`.
  Rule: do not use `ch` units or `balance` for Japanese UI text.

Update notification (new):
- On startup the app silently checks `GET /api/system/update/check`
  once (errors swallowed; offline startup unaffected).
- When an update exists: a slim notice bar under the header
  (Screen 1 only, `role="status"`, launch tokens
  `--color-launch-bg/text/border`, dismissible per version, buttons
  only navigate to Screen 4 — never apply from the bar) plus a static
  8px launch-colored dot on the Screen-4 nav tab (hidden while that
  tab is active; the button gains an aria-label). No red/amber, no
  animation — red is reserved for errors, amber for warnings, claret
  for formulas.

Deferred by design (auditor suggestions not adopted this round):
right-column background demotion, sticky primary card on desktop,
horizontal-scroll nav stepper on mobile. Each changes identity or
navigation pattern and needs a deliberate decision first.
(Serif editorial headings were adopted in Round 3 below.)

## Round 3 (2026-12-05): copy diet, first-run guide, ETA hero

Owner request: less text, first-time friendly, cleaner/stylish, better
remaining-time display. Plan: `docs/UI_REFRESH3_PLAN.md` (copy audit
KEEP / SHORTEN / MOVE per screen). Measured visible characters on
initial views (details bodies closed): Screen 1 ≈ -44%, Screen 4 ≈ -73%.

- Progressive disclosure: model file paths, verification history,
  geometry tables, glossary bulk import, disconnected-server guide and
  similar detail now live in `.details-drawer` / `.details-drawer-compact`
  (compact drawers render borderless while closed). Asserted test
  strings were preserved inside their original `data-testid` elements.
- First-run guide (`.first-run-guide`): one slim 3-step bar on Screen 1
  （① PDFを登録 → ② 設定を確認して翻訳開始 → ③ 結果を確認して保存）,
  dismissible, step 1 checks itself once a PDF is registered. When no
  model is registered, the model button becomes primary and reads
  「モデルを導入・追加」.
- Progress hero (Screen 3): remaining time is now a co-hero with the
  percent — `.hero-eta-block` (label 残り時間の目安 + large value) and
  `.hero-percent-block` side by side; a plain-language activity line
  (`.hero-activity-line`, e.g. 「6 / 10 ページ目を翻訳しています
  （120 / 200 ブロック完了）」) replaces the raw stage string on the
  surface (raw detail moved into the technical drawer).
- ETA smoothing (`useSmoothedEtaSeconds`): asymmetric EWMA — fast
  follow downward (α=0.40), damped upward (α=0.15) with a per-update
  rise cap of max(5s, 10%); first render and job/stage changes show
  the raw backend value; completed state unchanged. Progress bar is
  10px with a 0.6s cubic-bezier width transition (reduced-motion safe)
  and turns success-green when done (`.is-done`).
- Editorial serif adopted: `--font-editorial` ("Yu Mincho",
  "Hiragino Mincho ProN", "Noto Serif CJK JP", Georgia, serif) for the
  brand h1 and `.card-title` only. Card padding and 2-col gap widened
  to `--space-6`. `.card-header-row` carries the full-width hairline
  for cards with header actions (title itself has no border there).
- `.btn` never wraps or shrinks (`white-space: nowrap; flex-shrink: 0`)
  — this fixed a clipped glossary save button on Screen 4.
- Re-audit scores (independent): progress clarity 8/10; copy lightness
  7, first-time friendliness 7, consistency 7, style 6 (residual:
  spacing rhythm unification across cards). The empty-message update
  banner is now guarded (no empty alert box).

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
