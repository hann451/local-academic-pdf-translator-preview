# Screen 2 PDF Viewer — Zoom & Pan Fix Log

## Summary of Changes

Implemented all five items from `~/workspace/paperbridge-zoom-pan-brief.md` in `frontend/src/components/Screen2ProtectionEditor.tsx` and `frontend/src/styles.css`, leaving `PdfPageCanvas.tsx` and `frontend/src/test/` completely untouched.

### 1. Bound the viewer height
- Added inline `maxHeight: "min(78vh, 1100px)"` to `[data-testid="pdf-viewer-scroll-container"]` (`frontend/src/components/Screen2ProtectionEditor.tsx:1272-1300`).
- Preserved `overflow: "auto"`, `minWidth: 0`, and non-flex block layout (`display` is unset) so both vertical and horizontal scrollbars remain reachable inside the visible viewport and existing layout assertions pass unchanged.

### 2. Scrollable margin around the page
- Updated the inner page wrapper around `<PdfPageCanvas>` (`frontend/src/components/Screen2ProtectionEditor.tsx:1302-1309`) with `padding: "56px"` and `boxSizing: "content-box"` alongside `width: "fit-content"` and `margin: "0 auto"`.
- Keeps the page horizontally centered when it fits at small zoom levels (`0.5x`–`1.0x`), while ensuring all four page edges can be scrolled away from the scroll frame at high zoom (`1.5x`–`2.5x`).

### 3. Zoom anchoring (center & cursor)
- Added geometry-based anchor capture (`captureZoomAnchor`, lines 398-435) and synchronous post-layout scroll restoration (`useLayoutEffect`, lines 466-511) using live `getBoundingClientRect()` on `[data-testid="pdf-page-container"]` and `[data-testid="pdf-viewer-scroll-container"]` together with `scrollLeft`, `scrollTop`, `clientLeft`, `clientTop`, `clientWidth`, and `clientHeight` (no hardcoded padding assumptions).
- Changing zoom via `[data-testid="zoom-select"]` or `[data-testid="zoom-out-btn"]` / `[data-testid="zoom-in-btn"]` preserves the content point at the center of the scroll container's viewport (`requestAnchoredZoom(..., "center")`).
- Added a non-passive `wheel` listener (`{ passive: false }`, lines 514-537) on the scroll container for `Ctrl`/`⌘` + mouse wheel: calls `ev.preventDefault()` to block browser page zoom, steps through `ZOOM_SCALES`, and anchors the scale change to the cursor position (`ev.clientX`, `ev.clientY`).

### 4. Drag-to-pan
- Added the `移動モード` toggle button (`data-testid="pan-mode-toggle"`, `aria-pressed={isPanMode}`, lines 930-948) next to the zoom controls using existing `.btn` / `.btn-primary` / `.btn-secondary` classes.
- When `移動モード` is ON (default OFF), dragging anywhere in the viewer pans by updating `scrollLeft` and `scrollTop` directly (natural scroll clamping, no CSS `transform`) and region drawing is disabled (`handleMouseDown`, lines 746-757).
- Added temporary **Space+drag** panning via `keydown` / `keyup` / `blur` listeners (lines 540-592) active only when the viewer has focus (`tabIndex={0}`) or pointer hover, without toggling `移動モード`.
- Added **middle-mouse-button (`button === 1`)** drag panning (`handleViewerMouseDown`, lines 633-667) without toggling `移動モード` and without triggering region drawing.
- Added cursor styling classes `.pdf-viewer-pan-ready` (`grab`) and `.pdf-viewer-panning` (`grabbing` + `user-select: none`) in `frontend/src/styles.css:1151-1160` targeting both the scroll container and `[data-testid="pdf-svg-overlay"]` so the cursor overrides the SVG's inline `crosshair` without modifying `PdfPageCanvas.tsx`.

### 5. Zoom step buttons
- Added `－` (`data-testid="zoom-out-btn"`) and `＋` (`data-testid="zoom-in-btn"`) buttons beside `[data-testid="zoom-select"]` (`frontend/src/components/Screen2ProtectionEditor.tsx:881-928`) styled with `.btn.btn-secondary.zoom-step-btn` (`frontend/src/styles.css:1146-1149`).
- Both step through `ZOOM_SCALES` (`[0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5]`) with center anchoring and disable at the min/max ends.

## Edge Cases Handled

- **Anchor during rotation and page changes:** Normalized anchor coordinates `(u, v)` are computed directly from the rendered `pdf-page-container` rect (which already reflects combined `pageMeta.rotation_deg` + `userRotation`), so zoom anchoring works identically at `0°`, `90°`, `180°`, and `270°`. Changing `userRotation` or page clears `pendingZoomAnchorRef`, and `useLayoutEffect` guards on matching `pageIndex` and `totalRotationDeg` so a stale anchor can never be applied across rotation or page transitions.
- **Scrollbar appearance on zoom-in:** For center-anchored zoom, `useLayoutEffect` targets the post-layout `clientWidth / 2` and `clientHeight / 2`, keeping the content centered even when a scrollbar appears or disappears across the zoom threshold.
- **Rapid batched zoom events & zero-size test layouts:** `scaleRef` and `renderedScaleRef` ensure rapid wheel ticks before React commit measure against the current DOM scale without leaving stale anchors; zero-dimension rects (such as unmocked jsdom) exit cleanly without `NaN`.
- **Wheel listener cleanup & boundary prevention:** The non-passive `wheel` listener is registered once on mount and removed on unmount; `ev.preventDefault()` still runs at the min/max zoom boundaries (`50%` / `250%`) so `Ctrl`/`⌘` + wheel never leaks into browser page zoom.
- **Space+drag safety:** Space is ignored while typing in inputs/textareas/selects/buttons/links/contenteditable elements outside the viewer or while a region drag is active, calls `preventDefault()` to prevent page jump-scrolling, and resets on `window` `blur` (e.g., Alt+Tab).
- **Native scrollbars & post-pan click suppression:** Clicking directly on the scroll container's native scrollbar track/thumb is excluded from pan capture (`handleViewerMouseDown`, lines 644-655). Moving >3px during a pan drag suppresses the trailing synthetic `click` (`handleViewerClickCapture`, lines 669-675) so releasing a pan drag over a block/region does not accidentally select it.
- **Window drag cleanup:** Active pan drag attaches `mousemove`, `mouseup`, and `blur` on `window` and always removes them when dragging ends or on unmount.

## Verification Results

Ran from `frontend/`:
- `npx tsc --noEmit` — passed (0 errors)
- `npx vitest run` — passed (`8 passed (8)` test files, `44 passed (44)` tests; `frontend/src/test/` unedited)
- `npm run build` (`tsc -b && vite build`) — passed (`dist/` built cleanly in 7.16s)


---

## Fix round

Addressed all independent audit findings (`F-1` through `F-10`, plus `F-11` items 1–2; `F-11` item 3 intentionally skipped per brief) and added the user-requested 「全体表示」 fit-view button in `frontend/src/components/Screen2ProtectionEditor.tsx` (with `frontend/src/components/PdfPageCanvas.tsx` and `frontend/src/test/` untouched).

### Audit Findings Fixed

- **F-1 (High) — Pan vs. region-draw mutual exclusion & outside-SVG release cleanup:**
  - Guarded `handleViewerMouseDown` with `if (isRegionDraggingRef.current) return;` (`Screen2ProtectionEditor.tsx:813-816`).
  - Guarded `handleMouseDown` with `isPanMode || isSpacePanningRef.current || panDragRef.current !== null || (ev && ev.button !== 0)` and set `isRegionDraggingRef.current = true` synchronously (`Screen2ProtectionEditor.tsx:994-1011`).
  - Forwarded `ev` into `handleMouseMove` and `handleMouseUp` (`Screen2ProtectionEditor.tsx:1013-1033, 1631-1633`), rejecting non-primary buttons (`ev.button !== 0`) and active pan drags (`panDragRef.current !== null`), and clearing `isRegionDraggingRef.current` synchronously on completion or via `cancelRegionDrag` on page change, rotation change, or enabling pan mode (`Screen2ProtectionEditor.tsx:443-456, 1250-1256, 1268-1272`).
  - Added a `window` `mouseup` / `blur` `useEffect` whenever `dragStart !== null` (`Screen2ProtectionEditor.tsx:1089-1126`) so drags released outside `<svg>` (including the 56px margin) finalize via SVG-relative coordinates (preserving edge clamping) and window `blur` cleanly cancels the drag.
- **F-2 (High) — Synchronous pan-drag listener attach & `ev.buttons` release check:**
  - Replaced the deferred `useEffect([isDraggingPan])` pan listener hook with synchronous `window` `mousemove` / `mouseup` / `blur` attachment inside `handleViewerMouseDown`, tracking teardown via `panDragCleanupRef` and running cleanup on unmount (`Screen2ProtectionEditor.tsx:358, 803-811, 844-914`).
  - Recorded `expectedButtons` on `ActivePanDrag` (`Screen2ProtectionEditor.tsx:215, 849-863`) and ended the drag immediately in `handleWindowMouseMove` whenever `drag.expectedButtons !== 0 && (moveEv.buttons & drag.expectedButtons) === 0` (`Screen2ProtectionEditor.tsx:896-899`), preserving compatibility with synthetic jsdom events where `ev.buttons === 0`.
- **F-3 (Medium) — Focus transfer on viewer `mousedown`:**
  - Called `scrollEl.focus({ preventScroll: true })` right before `ev.preventDefault()` in `handleViewerMouseDown` (`Screen2ProtectionEditor.tsx:841-842`) so clicking or panning inside the viewer transfers focus away from toolbar buttons and Space+drag works reliably afterward.
- **F-4 (Medium) — Block wheel zoom during active region/pan drags:**
  - Inside `handleWheel`, kept `ev.preventDefault()` and returned early (resetting the wheel delta accumulator) when `isRegionDraggingRef.current || panDragRef.current !== null` (`Screen2ProtectionEditor.tsx:673-679`).
- **F-5 (Medium) — Prevent Spacebar page scroll mid-region-drag:**
  - Called `ev.preventDefault()` before returning when `isRegionDraggingRef.current` is true in `handleKeyDown` (`Screen2ProtectionEditor.tsx:762-765`).
- **F-6 (Medium) — Wheel/pinch delta accumulation & thresholding:**
  - Added normalized `deltaY` accumulation (`WHEEL_ZOOM_THRESHOLD_PX = 45`, `WHEEL_ZOOM_IDLE_RESET_MS = 180`) in `handleWheel` via `wheelDeltaAccumRef` / `wheelLastEventTsRef` (`Screen2ProtectionEditor.tsx:197-198, 361-362, 682-720`), resetting on idle gaps and sign reversals and stepping one `ZOOM_SCALES` notch per threshold crossing (handling pixel, line, and page `deltaMode` cleanly).
- **F-7 (Medium) — React StrictMode purity & render-body ref writes:**
  - Moved `const next = !isPanMode` and `cancelRegionDrag()` out of the `setIsPanMode` updater in `pan-mode-toggle`'s `onClick` (`Screen2ProtectionEditor.tsx:1250-1256`).
  - Removed the render-body assignment to `isRegionDraggingRef.current` and moved `requestAnchoredZoomRef.current` syncing into `useLayoutEffect` (`Screen2ProtectionEditor.tsx:621-624`).
- **F-8 (Low) — Extended Space-key interactive element guard:**
  - Added `ev.isComposing`, `tag === "SUMMARY"`, and ARIA interactive role checks (`[role="button"], [role="checkbox"], [role="switch"], [role="menuitem"], [role="tab"]`) to `handleKeyDown` (`Screen2ProtectionEditor.tsx:733, 745-760`).
- **F-9 (Low) — Eliminate 1px border zoom-anchor drift:**
  - Added `measurePageContentRect` (`Screen2ProtectionEditor.tsx:227-260`) measuring `[data-testid="pdf-svg-overlay"]` directly (with fallback to `[data-testid="pdf-page-container"]` offset by `clientLeft` / `clientTop`) and used it in both `captureZoomAnchor` and the post-layout `useLayoutEffect` (`Screen2ProtectionEditor.tsx:460-492, 641-666`).
- **F-10 (Low) — Short-viewport `minHeight` clamp:**
  - Updated the scroll container's `minHeight` from `"520px"` to `"min(520px, 78vh)"` (`Screen2ProtectionEditor.tsx:1610-1611`) so `maxHeight: "min(78vh, 1100px)"` is respected on short viewports.
- **F-11 (Low) — Edge-case polish (items 1 & 2; item 3 skipped per brief):**
  - Item 1 (`ev && ev.button !== 0` right-click/non-primary drag guard) covered in `handleMouseDown` (`Screen2ProtectionEditor.tsx:1003`).
  - Item 2 (`endPanDrag` `setTimeout` ID stored in `suppressClickTimeoutRef` and cleared via `clearSuppressClickTimeout` on subsequent drag start, click suppression, and unmount) implemented (`Screen2ProtectionEditor.tsx:360, 796-811, 846, 879-883, 919`).
  - Item 3 (stacked `16px` + `56px` padding) intentionally skipped per brief.

### Fit-View Button (「全体表示」)

- Added the 「全体表示」 button (`data-testid="zoom-fit-btn"`, `Screen2ProtectionEditor.tsx:1232-1241`) immediately next to the zoom `－` / `＋` controls.
- Implemented `handleFitView` and `scrollPageToCenter` (`Screen2ProtectionEditor.tsx:494-512, 540-619`) using `pageWrapperRef` (`Screen2ProtectionEditor.tsx:350, 1615`) and `getComputedStyle` to subtract both scroll-container and inner-wrapper padding from `scrollContainer.clientWidth` / `clientHeight`, then selecting the largest `ZOOM_SCALES` step whose rotated dimensions (`getRotatedViewportDimensions`) fit within the available space (falling back to `0.5x` if none fits).
- Sets the chosen scale with page-center anchoring (`mode: "center"`, `u: 0.5, v: 0.5`) so `useLayoutEffect` scrolls the page to the center of the viewport (or centers immediately via `scrollPageToCenter` when the scale is already active).

### Fix Round Verification

Ran from `frontend/`:
- `npx tsc --noEmit` — passed (0 errors)
- `npx vitest run` — passed (`8 passed (8)` test files, `44 passed (44)` tests; `frontend/src/test/` and `PdfPageCanvas.tsx` untouched)
- `npm run build` (`tsc -b && vite build`) — passed (`dist/` built cleanly in 6.53s)
