# UI Refresh Round 2 Brief (2026-12-05)

Auditor: Antigravity Neon (independent, per ui-design skill "never let the
maker grade itself"). Scores: purpose 7, priority 6, gaze 6, whitespace 6,
readability 7, material 6, medium 6, originality 5, explainability 7,
feasibility 9. All fixes below are CSS-level or tiny markup. No logic
changes except Track A. No new deps, no external fonts, no test edits,
no visible-copy changes except Track A additions and the start-job hint.

## Track A — Startup update check + notification (feature)

App.tsx:
1. Silent auto-check once on startup: a `useEffect` (guarded by a ref)
   calls `checkSystemUpdate()`; on success with an object result, call
   `setUpdateCheckResult(res)`. NEVER set `updateError`, NEVER set
   `isCheckingUpdate` for this silent check; swallow all errors (offline
   startup must be unaffected). Handle a mocked/undefined result safely.
2. Notice bar (rendered OUTSIDE `<header>`, right after it) shown only
   when ALL of: `updateCheckResult?.update_available`,
   `updateCheckResult.latest_version !== dismissedUpdateVersion` (state,
   set by the close button), `activeScreen === "screen1"`,
   `!pendingNavScreen`, `!isApplyingUpdate`.
   - `role="status"`, `data-testid="update-notice-bar"`,
     className `update-notice-bar`.
   - Text: if latest_version: `更新版（{latest_version}）が利用可能です。画面4「用語集・診断」で確認できます。`
     else: `新しいバージョンがあります。画面4「用語集・診断」で確認できます。`
     No emoji, no exclamation, no "今すぐ".
   - Buttons: `画面4で確認` (class `btn btn-secondary btn-sm`,
     data-testid `update-notice-open-btn`, onClick = handleNavigate("screen4"))
     and `閉じる` (class `btn btn-secondary btn-sm`,
     data-testid `update-notice-close-btn`, sets dismissed version).
     NEVER an apply button in the bar.
3. Nav dot on the Screen-4 tab: when `update_available` and the tab is
   NOT active, render `<span className="nav-update-dot" aria-hidden="true" />`
   inline after the label span (flex item, NOT absolute). When available,
   also set the button's `aria-label="用語集・診断（新しいバージョンがあります）"`.
   Keep data-testid, disabled (none), label text unchanged.

styles.css:
- `.update-notice-bar`: launch tokens — background
  `var(--color-launch-bg)`, color `var(--color-launch-text)`, border
  `1px solid var(--color-launch-border)`, radius `var(--radius-lg)`,
  width/max-width/margin aligned with `.nav-unsaved-banner`
  (`calc(100% - 48px)`, max 1392px, `margin: var(--space-3) auto 0`),
  padding `var(--space-2) var(--space-4)`, font `var(--text-ui)`,
  flex row, gap `var(--space-3)`, align center, justify space-between;
  at ≤768px width `calc(100% - 32px)`, wrap allowed.
- `.nav-update-dot`: 8px circle, `border-radius: 50%`,
  background `var(--color-launch-text)`, `flex-shrink: 0`.
- NO animation on either (no pulse/blink).

## Track B — Audit fixes (styles.css unless noted)

1. `.grid-2col { align-items: start; }` and at `min-width: 1025px`:
   `grid-template-columns: minmax(0, 1.08fr) minmax(0, 0.92fr);`
2. `.app-header` padding-inline:
   `max(var(--space-6), calc((100% - 1440px) / 2 + var(--space-6)))`
   (≤768px rules already override).
3. `.dropzone`: `min-height: 220px; display: flex; flex-direction: column;
   align-items: center; justify-content: center; text-align: center;
   background-color: var(--color-bg-canvas);
   border: 1.5px dashed var(--color-border-strong);
   border-radius: var(--radius-md);`
   plus `.dropzone .text-ui { text-wrap: balance; line-break: strict;
   max-width: 34ch; }` (keep `.dropzone.is-dragging` as is).
4. Screen1 markup: left `<section className="card">` (the PDF registration
   card, ~L149) gains class `card-primary-stage`;
   CSS `.card-primary-stage { border-top: 3px solid var(--color-primary); }`.
5. Nav tab material split: enabled inactive `.nav-tab-btn` →
   background `var(--color-surface)`, color `var(--color-text-primary)`,
   border-color `var(--color-border-strong)`; `.nav-tab-btn:disabled` →
   background `var(--color-surface-disabled)`, color
   `var(--color-text-muted)`, `border-style: dashed` (keep active style).
6. `input[type="radio"], input[type="checkbox"] { accent-color:
   var(--color-primary); }` and
   `.form-group input[type="radio"], .form-group input[type="checkbox"]
   { margin-top: 3px; flex-shrink: 0; }`.
7. `.form-group label:not(.form-label) { font-size: var(--text-ui);
   line-height: 1.5; }`; `.form-group { margin-bottom: var(--space-5); }`.
8. `.details-drawer`: background `var(--color-bg-canvas)`,
   radius `var(--radius-md)`; its `summary`: `font-size: var(--text-meta);
   color: var(--color-text-secondary);`.
9. `.card-title`: add `border-bottom: 1px solid
   var(--color-border-subtle); padding-bottom: var(--space-3);
   margin-bottom: var(--space-4); font-variant-numeric: tabular-nums;`
   (keep existing margin shorthand consistent — merge carefully).
10. Brand badge claret point: `.app-brand .badge { display: inline-flex;
    align-items: center; }` and `.app-brand .badge::before { content: "";
    width: 6px; height: 6px; border-radius: 50%;
    background: var(--color-formula-text); margin-right: var(--space-2);
    flex-shrink: 0; }`.
11. `--font-sans` becomes: `"BIZ UDPGothic", "Yu Gothic UI", "Meiryo",
    "Hiragino Kaku Gothic ProN", "Segoe UI", -apple-system,
    BlinkMacSystemFont, sans-serif`.
12. `.btn { min-height: 38px; }` (was 36px). At `max-width: 480px`:
    `.app-header { position: static; padding: var(--space-2)
    var(--space-3); }` and `.btn, .nav-tab-btn, .form-input
    { min-height: 44px; }`.
13. `.card-subtitle, .text-prose { max-width: 65ch; }` (add the property
    to each rule).
14. Screen1 markup (~L404-521): the radio row container div gains
    `flexWrap: "wrap", rowGap: "var(--space-2)"`; the multi-line
    radio/checkbox `<label>`s (L405, L417, L493, L507, L521) change
    `alignItems: "center"` → `"flex-start"`. Nothing else in those blocks.
15. Screen1 start-job area (~L960): the container div of the start button
    gains `className="start-job-actions"`; immediately after the button
    add `<p className="text-meta start-job-hint">左の「1. 論文PDFの登録」完了後に開始できます。</p>`.
    CSS: `.start-job-actions { margin-top: var(--space-5);
    padding-top: var(--space-4); border-top: 1px solid
    var(--color-border-subtle); }` and
    `.start-job-actions:has(button:not(:disabled)) .start-job-hint
    { display: none; }`.

## Verify
`cd frontend && npm run build && npm test` — all 44 tests pass unedited.
Report per-track summary with line numbers, plus grep proof: no `11px`,
no `linear-gradient`, no `#2563eb`/`#7c3aed` reintroduced.
