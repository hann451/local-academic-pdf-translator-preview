# UI Refresh Plan (Antigravity Neon planner, 2026-12-04, approved by Muse)

Direction: **Scholarly Archival Desk** — Warm Paper + Oxford Navy + Editorial Claret.
Flat, calm, archival. No gradients, no neon purple, shadows only on sticky
header / PDF paper / modal+loading overlays. Disabled states use explicit
colors, never opacity < 1.

## Tokens
- --color-bg-canvas #F7F6F2; --color-surface #FFFFFF;
  --color-surface-subtle #EFEDE6; --color-surface-hover #E5E2D9;
  --color-surface-disabled #EAE7DF
- --color-border-subtle #DDD9CE; --color-border-strong #78756C
- --color-text-primary #1A1D21; --color-text-secondary #3F4650;
  --color-text-muted #555D68 (5.39:1 even on disabled bg)
- --color-primary #1E3A5F; --color-primary-hover #142945;
  --color-primary-soft #EBF1F8; --color-primary-border #9CB6D4;
  --color-link #1B4980; --color-focus-ring #1E3A5F
- success #155734 / #EAF6EE / #8CC7A3; warning #7C4206 / #FDF4E3 / #E2B96F;
  danger #981B1B / #FCECEC / #E3A2A2; danger-solid #A61B1B;
  launch #11535E / #E6F4F6 / #8CC4CE; field-hint #115E59
- formula (replaces #7c3aed): text #732343 / bg #F8ECF1 / border #CFA0B3;
  SVG overlay fill rgba(115,35,67,0.16); drag frame #2563eb -> #1E3A5F
- overlay backdrop rgba(26,29,33,0.56), loading 0.72

## Type / space / radius
- --font-sans: "Yu Gothic UI","Meiryo","Hiragino Kaku Gothic ProN","Segoe UI",-apple-system,BlinkMacSystemFont,sans-serif
- --font-mono: "Cascadia Mono","Consolas","SFMono-Regular","BIZ UDGothic",ui-monospace,monospace
- hero 32/800, h1 20/700, h2 18/700, h3 16/700, body 16/400 lh1.6,
  ui 14/500-600 lh1.5, meta 13/500-600, badge 12/700. **11px is banned.**
  tabular-nums on numeric KPI (.hero-percent etc.)
- space 4/8/12/16/20/24/32; radius 4/6/10/999;
  shadows: header 0 1px 3px rgba(26,29,33,.06), paper 0 2px 10px rgba(26,29,33,.12),
  modal 0 12px 32px rgba(26,29,33,.22); .card has NO shadow.
- Breakpoints: 1024 / 768 / 480 (nav-tabs become 2x2 grid <=480, min touch 40px)

## Tracks
1. styles.css full rewrite, ALL existing class names preserved. Add:
   .btn-sm (already used 11x, currently undefined), .pdf-canvas-wrapper,
   .nav-step-num, .nav-unsaved-banner, .nav-unsaved-actions, .subpanel,
   .subpanel-subtle, .selectable-item (+.is-selected), .formula-box,
   .formula-part-protected, .formula-part-translate, .dropzone (+.is-dragging),
   .text-prose, .text-ui, .text-meta, .text-mono, .license-notice, .table-scroll.
   Global :focus-visible (2px solid focus-ring, offset 2px), ::placeholder
   muted with opacity 1, prefers-reduced-motion block.
2. App.tsx header/nav ONLY (approx L1067-1170): keep <nav aria-label>, keep
   buttons type=button + data-testid nav-screen1..4-btn + disabled logic +
   exact Japanese labels; add aria-current="step" when active; wrap label as
   <span className="nav-step-num" aria-hidden="true">N</span><span>label</span>;
   unsaved banner inline styles -> className "alert alert-warning
   nav-unsaved-banner" and actions div -> "nav-unsaved-actions".
   Keep role="alert", data-testid="nav-unsaved-warning",
   "現在の画面に留まる", data-testid="confirm-nav-discard-btn".
3. Inline cleanup per file, in order: ModelLicenseNotice (6) ->
   ModelSelectionPanel (40) -> Screen1 (46) -> Screen4 (65) -> Screen3 (61)
   -> Screen2 (85) -> PdfPageCanvas (4, border/shadow + 11px note only).
   Rules: readable text 14-16px, meta 13px, badge min 12px; slate/blue/purple
   hexes -> classes or var(--color-*); Screen3 source/translation prose ->
   15-16px lh1.65 (.text-prose). NEVER touch: dynamic widths (%), PDF/SVG
   geometry, scroll maxHeight/overflow, visible copy, emoji label prefixes
   (🔄, [∑], [🔒手動], ⚠Fallback, 🔒Manual...), data-testid / data-* attrs,
   native select/option, aria-labels.
4. docs/UI_DESIGN.md: tokens, contrast table, font rationale, dark-mode note,
   anti-slop audit results.

## Verify
cd frontend && npm run build && npm test — all existing tests, unedited, pass.
grep: no 11px, no #7c3aed/#2563eb/linear-gradient left in src (except any
justified leftover reported explicitly).
