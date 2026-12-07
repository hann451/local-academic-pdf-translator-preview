# Screen 2 PDF Viewer — Zoom & Pan Independent Code Audit

- **Scope:** Uncommitted zoom/pan changes in `frontend/src/components/Screen2ProtectionEditor.tsx` and `frontend/src/styles.css`, audited against `~/workspace/paperbridge-zoom-pan-brief.md` and `docs/ZOOM_PAN_FIXLOG.md`.
- **Role:** Independent read-only code auditor (no source files modified).
- **Independent Verification Performed:**
  - Inspected `git diff frontend/src/components/Screen2ProtectionEditor.tsx frontend/src/styles.css` and verified `git diff frontend/src/test/ frontend/src/components/PdfPageCanvas.tsx` is empty.
  - Ran `cd frontend && npx tsc --noEmit` — **passed (0 errors)**.
  - Ran `cd frontend && npx vitest run` — **passed (`8 passed (8)` files, `44 passed (44)` tests)**.

---

## Executive Summary & Checklist Coverage

The core layout bounds, scrollable margin, non-passive wheel registration, and normalized `(u, v)` anchor geometry are well-structured and preserve all 44 existing Vitest tests without touching `PdfPageCanvas.tsx` or `frontend/src/test/`. However, the audit identified **2 High**, **5 Medium**, and **4 Low** findings—chiefly around **pan vs. region-drawing state collisions**, a **latched pan-drag race/outside-release bug**, **toolbar focus trapping after `ev.preventDefault()`**, **mid-drag wheel zoom corruption**, **trackpad pinch hyperspeed**, and a **React StrictMode state-updater purity violation**.

| Audit Area | Status | Summary |
|---|---|---|
| **(1) Anchor math & drift** | Mostly sound (1 Low) | Live `getBoundingClientRect()` + `scrollLeft`/`scrollTop` + `clientLeft`/`clientTop` formula handles `padding`, `margin: 0 auto` collapse, scrollbar toggle, and `0°/90°/180°/270°` rotations cleanly. Minor ~1–4px drift from `.pdf-canvas-wrapper`'s 1px `border-box` border (`F-9`). |
| **(2) Wheel listener & `passive: false`** | Good registration; 2 Medium behavior gaps | Properly uses native `addEventListener("wheel", ..., { passive: false })` on the stable ref node, cleans up on unmount, and calls `preventDefault()` even at min/max scale. Missing mid-drag guard (`F-4`) and delta accumulation for trackpad pinch/smooth wheel (`F-6`). |
| **(3) Pan vs. region-draw conflicts** | **Needs fixes (2 High, 2 Medium)** | Middle-drag and region-draw can run concurrently and commit bogus regions on middle-button release (`F-1`); releasing a region drag in the new 56px margin leaves `dragStart` stuck (`F-1`); async `useEffect` listener attach + missing `ev.buttons` check can latch pan-drag (`F-2`); Space mid-draw skips `preventDefault()` (`F-5`); wheel zoom mid-draw corrupts bbox (`F-4`). |
| **(4) Space key guarding** | Partially sound (1 Medium, 1 Low) | Properly guards `INPUT`, `TEXTAREA`, `SELECT`, `BUTTON`, `A`, and `contentEditable`. However, `ev.preventDefault()` in `handleViewerMouseDown` prevents viewer focus transfer so Space keeps firing old toolbar buttons after panning (`F-3`), and `<summary>` (`Screen2ProtectionEditor.tsx:1197`) is omitted (`F-8`). |
| **(5) Regression risk (44 tests & pan-off draw)** | Low test risk; 1 real pan-off edge case | All 44 tests pass untouched; `overflow: "auto"`, `minWidth: 0`, non-flex display, `zoom-select`, and default pan-off drawing path remain intact. Adding the 56px outer margin amplifies the SVG-only `mouseup` gap when dragging to page edges (`F-1`). |
| **(6) React hygiene** | 1 Medium violation + minor smells | No listener leaks or stale closures in the three `useEffect` hooks. Calling `setDragStart`/`setDragCurrent` inside `setIsPanMode`'s updater (`F-7`) violates React purity under `<React.StrictMode>` (`main.tsx:7`); render-body ref writes (`lines 307, 464`) and an untracked `setTimeout` (`lines 615-617`) are minor hygiene issues. |

---

## Severity-Ranked Findings

### High

#### F-1. Concurrent pan-drag / region-drawing state collision can commit bogus protection regions (amplified by the new 56px margin)
- **Severity:** High
- **Location:**
  - `frontend/src/components/Screen2ProtectionEditor.tsx:633-638` (`handleViewerMouseDown`)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:746-769` (`handleMouseDown`, `handleMouseMove`, `handleMouseUp`)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:1302-1309` (56px padding wrapper)
  - `frontend/src/components/PdfPageCanvas.tsx:407-424` (SVG-only mouse listeners)
- **Problem:**
  1. `handleViewerMouseDown` (`lines 633-638`) does not check `isRegionDraggingRef.current`, so pressing the middle mouse button (`button === 1`) while `dragStart !== null` starts a pan drag concurrently with an active region drag.
  2. `handleMouseDown` (`line 751`) does not check `panDragRef.current !== null`, so pressing the left mouse button during an active middle-button pan (or Space+drag after releasing Space mid-drag) starts a region drag mid-pan.
  3. `handleMouseMove` (`lines 759-762`) and `handleMouseUp` (`lines 764-769`) check neither `panDragRef.current !== null` nor `ev.button`. Consequently, if `dragStart !== null` and the user pans with the middle button over `<svg>`, `handleMouseMove` updates `dragCurrent` and **releasing the middle button over `<svg>` fires `handleMouseUp` and commits an unintended protection region or split preview**.
  4. This collision is easily triggered in normal use because the new `56px` scrollable margin (`line 1306`) surrounds `<svg>` on all four sides: dragging a protection region past a page edge (a supported clamping workflow, `lines 805-808`) and releasing in the `56px` padding margin misses `<svg>`'s `onMouseUp`, leaving `dragStart` stuck non-null, `hasUnsavedEdits` (`line 313`) stuck `true`, Space+pan disabled (`line 563`), and the editor armed to commit a bogus region on the next middle-drag release.
- **Recommended Fix:**
  - Guard `handleViewerMouseDown` with `if (isRegionDraggingRef.current) return;`.
  - Guard `handleMouseDown` with `if (isPanMode || isSpacePanningRef.current || panDragRef.current !== null || (ev && ev.button !== 0)) return;` and set `isRegionDraggingRef.current = true` synchronously (resetting to `false` on mouseup/cancel).
  - Pass `ev` into `handleMouseMove` / `handleMouseUp` (already forwarded by `PdfPageCanvas.tsx:416, 422`) and ignore non-primary buttons (`ev && ev.button !== 0` on `mouseup`) or active pan (`panDragRef.current !== null`).
  - Add a `window` `mouseup`/`blur` cleanup `useEffect` whenever `dragStart !== null` in `Screen2ProtectionEditor.tsx` (without touching `PdfPageCanvas.tsx`) to cancel or finalize any region drag released outside `<svg>` (e.g., in the 56px margin or outside the window).

#### F-2. Pan drag can latch permanently on fast `mouseup` or pointer release outside the browser viewport
- **Severity:** High
- **Location:**
  - `frontend/src/components/Screen2ProtectionEditor.tsx:595-631` (pan drag `useEffect`)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:659-666` (`handleViewerMouseDown`)
- **Problem:**
  1. `handleViewerMouseDown` sets `panDragRef.current` and triggers `setIsDraggingPan(true)`, but `window.addEventListener("mousemove" | "mouseup" | "blur", ...)` is deferred into a passive `useEffect([isDraggingPan])` (`lines 595-631`), which React 18 schedules asynchronously after paint. If a quick click/tap (or heavy main-thread PDF.js canvas render) delivers `mouseup` before `useEffect` attaches `endPanDrag`, the `mouseup` is missed and `isDraggingPan` stays permanently `true`.
  2. `handleWindowMouseMove` (`lines 598-609`) never checks `ev.buttons`. If a user drags outside the viewport and releases over browser chrome (tab bar/address bar) or another monitor where neither `window.mouseup` nor `window.blur` fires, re-entering the viewport with no buttons held (`ev.buttons === 0`) keeps scrolling the PDF uncontrollably on hover until another click occurs.
- **Recommended Fix:**
  - Either attach the `window` `mousemove`/`mouseup`/`blur` listeners **synchronously** inside `handleViewerMouseDown` (storing a teardown function in a ref and invoking it in an unmount `useEffect`) or migrate pan dragging to Pointer Events (`setPointerCapture` / `pointerup` / `pointercancel` / `lostpointercapture`).
  - Record `expectedButtons: ev.buttons` on drag start and, inside `handleWindowMouseMove`, end the drag immediately if `drag.expectedButtons !== 0 && (ev.buttons & drag.expectedButtons) === 0` (preserving compatibility with synthetic jsdom events where `ev.buttons` defaults to `0`).

---

### Medium

#### F-3. `ev.preventDefault()` on viewer `mousedown` blocks focus transfer, breaking Space+drag after toolbar or pan interactions
- **Severity:** Medium
- **Location:**
  - `frontend/src/components/Screen2ProtectionEditor.tsx:548-561` (`handleKeyDown` focus/interactive check)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:657` (`handleViewerMouseDown`)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:1275` (`tabIndex={0}`)
- **Problem:**
  Calling `ev.preventDefault()` inside `handleViewerMouseDown` (`line 657`) prevents native browser focus movement to `scrollEl` (`tabIndex={0}`). In a typical workflow—click `＋` (`zoom-in-btn`), `移動モード` (`pan-mode-toggle`), or `次へ ▶` → pan the PDF with middle-drag or pan mode → hover over the viewer and press **Space**—`document.activeElement` remains stuck on that toolbar `<button>`. `handleKeyDown` then hits `isInteractiveOutsideViewer` (`lines 553-561`) and lets Space re-trigger the toolbar button (zooming again, toggling pan mode back on, or changing pages) instead of entering Space+pan.
- **Recommended Fix:**
  Call `scrollEl.focus({ preventScroll: true });` inside `handleViewerMouseDown` (`line 657`, right before `ev.preventDefault()`), so explicit mouse interaction inside the viewer transfers focus cleanly away from toolbar controls while preserving keyboard accessibility when a user Tabs to a button without clicking the viewer.

#### F-4. `Ctrl/Cmd + wheel` zoom is allowed mid-region-drag (corrupting bbox coordinates) and mid-pan-drag (fighting scroll anchor)
- **Severity:** Medium
- **Location:**
  - `frontend/src/components/Screen2ProtectionEditor.tsx:518-531` (`handleWheel`)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:607-608` (`handleWindowMouseMove`)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:791-798` (`handleMouseUp` bbox conversion)
- **Problem:**
  1. `handleWheel` does not check `isRegionDraggingRef.current`. If the user zooms via `Ctrl/Cmd + wheel` while holding down a region drag, `dragStart` retains CSS pixel coordinates from the **old** scale, while `handleMouseUp` converts both `dragStart` and the endpoint using the **new** `scale` (`lines 791-798`), shifting the start corner by `oldScale / newScale` and saving a corrupted PDF bbox.
  2. If `Ctrl/Cmd + wheel` fires while `panDragRef.current !== null`, `useLayoutEffect` updates `scrollLeft`/`scrollTop` for the new zoom anchor, and the very next `mousemove` overwrites them from stale `drag.startScrollLeft` / `drag.startScrollTop` (`lines 607-608`).
- **Recommended Fix:**
  In `handleWheel` (`line 521`), keep `ev.preventDefault()` (so browser zoom stays blocked) and return early if `isRegionDraggingRef.current || panDragRef.current !== null` (or cancel/rebase the active drag cleanly).

#### F-5. Pressing Space mid-region-drag skips `ev.preventDefault()`, scrolling the viewer/page out from under the active drag
- **Severity:** Medium
- **Location:** `frontend/src/components/Screen2ProtectionEditor.tsx:563-565`
- **Problem:**
  ```tsx
  if (isRegionDraggingRef.current) return;

  ev.preventDefault();
  ```
  Because the early `return` runs before `ev.preventDefault()`, accidentally pressing Space while dragging a protection region does not enter Space+pan, but **allows the browser's default Spacebar page-down scroll** on the focused scroll container (or page), jumping the PDF viewport mid-drag.
- **Recommended Fix:**
  Call `ev.preventDefault();` before returning when `isRegionDraggingRef.current` is true:
  ```tsx
  if (isRegionDraggingRef.current) {
    ev.preventDefault();
    return;
  }
  ```

#### F-6. `Ctrl/Cmd + wheel` steps a full zoom notch on every non-zero `deltaY`, causing trackpad pinch and smooth wheels to jump straight to 50% or 250%
- **Severity:** Medium
- **Location:** `frontend/src/components/Screen2ProtectionEditor.tsx:521-526`
- **Problem:**
  Every `wheel` event with `ctrlKey || metaKey` and `ev.deltaY !== 0` immediately advances `ZOOM_SCALES` by one discrete step regardless of `ev.deltaY` magnitude or `ev.deltaMode`. On macOS/Windows/Linux laptops, trackpad pinch-to-zoom synthesizes `wheel` events with `ctrlKey: true` and small fractional `deltaY` (e.g. `±1` to `±5`) at 60–120 Hz, and high-resolution wheels emit dense micro-deltas. A tiny pinch sweeps across all 7 zoom stops in a fraction of a second.
- **Recommended Fix:**
  Accumulate normalized `deltaY` in a ref (resetting on sign reversal or after ~150–200 ms of idle) and step `ZOOM_SCALES` once per threshold crossing (e.g., `>= 40`–`50` px for pixel mode, or immediate step when `ev.deltaMode !== 0` / `Math.abs(ev.deltaY) >= 50` for discrete mouse wheel clicks).

#### F-7. React StrictMode purity violation: state setters called inside `setIsPanMode` updater function
- **Severity:** Medium
- **Location:**
  - `frontend/src/components/Screen2ProtectionEditor.tsx:936-945` (`pan-mode-toggle` `onClick`)
  - `frontend/src/main.tsx:7` (`<React.StrictMode>`)
  - Minor related hygiene: `frontend/src/components/Screen2ProtectionEditor.tsx:307, 464` (render-body ref writes)
- **Problem:**
  `pan-mode-toggle`'s `onClick` invokes `setDragStart(null)` and `setDragCurrent(null)` inside `setIsPanMode((prev) => ...)` (`lines 937-944`). React state updater functions must be pure; under `<React.StrictMode>` (enabled in `main.tsx:7`), React intentionally double-invokes state updaters in development, causing double side-effecting `setState` calls. Additionally, assigning `isRegionDraggingRef.current` (`line 307`) and `requestAnchoredZoomRef.current` (`line 464`) directly during render leaves a pre-render stale window for `isRegionDraggingRef` and violates React 18/19 concurrent render purity guidelines.
- **Recommended Fix:**
  Compute `const next = !isPanMode;` outside the updater, call `setIsPanMode(next)`, and conditionally call `setDragStart(null); setDragCurrent(null); isRegionDraggingRef.current = false;` at the top level of `onClick`. Sync `requestAnchoredZoomRef.current` inside `useLayoutEffect`.

---

### Low

#### F-8. `<summary>` element omitted from Space-key interactive element guard
- **Severity:** Low
- **Location:** `frontend/src/components/Screen2ProtectionEditor.tsx:552-561, 1197`
- **Problem:**
  `isInteractiveOutsideViewer` guards `INPUT`, `TEXTAREA`, `SELECT`, `BUTTON`, `A`, and `isContentEditable`, but omits `SUMMARY` (and ARIA interactive roles such as `role="button"`/`"checkbox"` and IME `ev.isComposing`). The collapsible legend `<summary>凡例を表示（色・記号・線種）</summary>` (`line 1197`) sits immediately above the viewer; if focused while the pointer hovers over the viewer, Space is intercepted for panning instead of toggling `<details>`.
- **Recommended Fix:**
  Add `tag === "SUMMARY"`, `ev.isComposing`, and `activeEl?.matches?.('[role="button"], [role="checkbox"], [role="switch"], [role="menuitem"], [role="tab"]')` to the Space guard.

#### F-9. Minor (~1–4 px) zoom-anchor drift from `.pdf-canvas-wrapper`'s 1px border
- **Severity:** Low
- **Location:**
  - `frontend/src/components/Screen2ProtectionEditor.tsx:402, 426-427, 494-495, 506-507`
  - `frontend/src/styles.css:104, 1162-1166`
  - `frontend/src/components/PdfPageCanvas.tsx:350-358`
- **Problem:**
  `.pdf-canvas-wrapper` (`[data-testid="pdf-page-container"]`) has `border: 1px solid var(--color-border-subtle)` under global `box-sizing: border-box`, whereas the `<canvas>` and `<svg>` content start at `pageRect.left + pageEl.clientLeft` (`+1px`). Using `pageRect.left`/`pageRect.top` directly includes the non-scaling 1px border in `(u, v)`, yielding a small deterministic drift of `1px * (1 - newScale / oldScale)` (about `-1.5 px` from `1.0x → 2.5x`, `-4 px` from `0.5x → 2.5x`).
- **Recommended Fix:**
  Offset the page origin by `pageEl.clientLeft` / `pageEl.clientTop` (or measure `[data-testid="pdf-svg-overlay"]` directly) in both `captureZoomAnchor` and `useLayoutEffect`.

#### F-10. `minHeight: "520px"` overrides `maxHeight: "min(78vh, 1100px)"` on short laptop viewports
- **Severity:** Low
- **Location:** `frontend/src/components/Screen2ProtectionEditor.tsx:1298-1299`
- **Problem:**
  In CSS, `min-height` takes precedence over `max-height`. On short viewports (`< 667 px` inner height, e.g., 1366×768 laptops with browser chrome/taskbar or split-screen windows where `78vh < 520px`), the scroll container stays `520px` tall rather than shrinking to `78vh`, risking pushing the horizontal scrollbar back toward the bottom edge.
- **Recommended Fix:**
  Change `minHeight: "520px"` to `minHeight: "min(520px, 78vh)"`.

#### F-11. Minor edge-case polish: right-click drag guard, untracked `setTimeout`, and stacked horizontal padding at `1.0x` on 1160px screens
- **Severity:** Low
- **Location:**
  - `frontend/src/components/Screen2ProtectionEditor.tsx:615-617` (`endPanDrag` timeout)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:751` (`handleMouseDown` button check)
  - `frontend/src/components/Screen2ProtectionEditor.tsx:1296, 1306` (`16px` + `56px` padding)
- **Problem:**
  1. `handleMouseDown` (`line 751`) filters `ev?.button === 1` rather than `ev && ev.button !== 0`; right-clicking `<svg>` (`button === 2`) opens the browser context menu (suppressing `mouseup`) while setting `dragStart`, leaving a stuck drag state.
  2. `window.setTimeout` in `endPanDrag` (`lines 615-617`) does not store/clear its timer ID on subsequent drag start or unmount (harmless since it only touches a ref, but clearing via ref is cleaner).
  3. On the brief's reference `1160px` window (`clientW ≈ 710`), stacking `scrollContainer` `padding: 16px` (`line 1296`) with inner wrapper `padding: 56px` (`line 1306`) adds `144px` horizontally, so an A4 page at `1.0x` (`595px`) totals `739px > 710px`, producing ~29px of horizontal scroll at default `1.0x` zoom and offsetting initial visual centering (`scrollLeft = 0` gives 72px left vs. 43px right). (Follows the brief's `56px` suggestion, so informational/optional unless `1.0x` zero-scroll centering on 1160px is desired.)

---

## Verification Notes & Post-Audit Test Gap

- **Verified passing:** `npx tsc --noEmit` (0 errors) and `npx vitest run` (8/8 files, 44/44 tests passed with `frontend/src/test/` untouched).
- **Test coverage note:** Per the brief, `frontend/src/test/` was intentionally left unedited, so none of the new zoom-anchoring, wheel-zoom, pan-mode, Space+drag, or middle-drag behaviors currently have automated regression tests. Adding a dedicated test file after addressing the must-fix items is strongly recommended.

---

## Score & Verdict

**Score: 6.5 / 10**

**Verdict: MUST-FIX ITEMS REQUIRED (NOT PASS)**

### Must-Fix List Before Merge
1. **[F-1 / High]** Enforce mutual exclusion between pan dragging and region drawing (`handleViewerMouseDown`, `handleMouseDown`, `handleMouseMove`, `handleMouseUp`), filter non-primary buttons (`ev.button !== 0`), and add a `window` `mouseup`/`blur` guard for `dragStart` so releasing in the new 56px margin or outside the window cannot leave `dragStart` stuck or commit a bogus region on middle-drag release.
2. **[F-2 / High]** Attach pan-drag `window` listeners synchronously on `mousedown` (or use Pointer Events with `setPointerCapture`/`lostpointercapture`) and verify `ev.buttons` during `mousemove` so fast clicks or outside-viewport releases cannot permanently latch `isDraggingPan`.
3. **[F-3 / Medium]** Call `scrollEl.focus({ preventScroll: true })` in `handleViewerMouseDown` before `ev.preventDefault()` so clicking/panning the viewer transfers focus off toolbar controls and Space+drag works reliably afterward.
4. **[F-4 / Medium]** Ignore zoom changes inside `handleWheel` (while still calling `ev.preventDefault()`) whenever a region drag or pan drag is active so mid-drag zooming cannot corrupt bboxes or fight pan scroll state.
5. **[F-5 / Medium]** Call `ev.preventDefault()` before returning on `isRegionDraggingRef.current` in `handleKeyDown` (`line 563`) so pressing Space mid-draw does not scroll the page.
6. **[F-6 / Medium]** Add delta accumulation/thresholding in `handleWheel` so trackpad pinch-to-zoom and high-resolution smooth wheels do not jump straight to `50%` or `250%`.
7. **[F-7 / Medium]** Move `setDragStart(null)` and `setDragCurrent(null)` out of the `setIsPanMode` updater function (`lines 937-944`) so state updates remain pure under `<React.StrictMode>`.
