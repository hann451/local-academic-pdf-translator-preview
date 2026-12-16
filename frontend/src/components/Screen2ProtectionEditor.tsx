/**
 * Screen 2: PDF.js Viewer & SVG Protection Region Editor (Section 6).
 *
 * Features:
 * - Renders PDF page via local PDF.js worker (`PdfPageCanvas`) with 1-indexed page navigation,
 *   zoom (`0.5x` .. `2.5x`), and user view rotation (`0°`, `90°`, `180°`, `270°`).
 * - Displays all 6 core block kinds (`paragraph`, `heading`/`title`, `isolated_formula`,
 *   `figure`, `table`, `reference`) with a comprehensive Legend that uses labels, icons,
 *   and stroke dash patterns in addition to color.
 * - Clearly distinguishes Auto-detected (`auto`), Manual (`manual`), and Fallback (`fallback_original`).
 * - Allows drag creation & deletion of manual protection regions (`do_not_translate`,
 *   `protect_as_formula`, `protect_as_figure`, `translate_as_body`), handling reverse drag,
 *   tiny accidental clicks, and out-of-bounds clamping.
 */

import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type {
  Block,
  BlockKind,
  BlockSplitPreviewResult,
  BlockSplitRole,
  BlockSplitSpec,
  Document,
  ProtectionMode,
  ProtectionRegion,
} from "../types/api";
import {
  backendToViewportBbox,
  getRotatedViewportDimensions,
  normalizeDragSelection,
  viewportToBackendBbox,
  type BBox4,
} from "../utils/coordinates";
import { displayPageToIndex0 } from "../utils/pageRange";
import { ButtonSpinner } from "../utils/useActionButtonState";
import { PdfPageCanvas } from "./PdfPageCanvas";

export interface Screen2Props {
  document: Document;
  pdfBytes: Uint8Array | null;
  blocks: Block[];
  protectionRegions: ProtectionRegion[];
  blockSplits?: BlockSplitSpec[];
  isParsing: boolean;
  saveStatus: "saved" | "saving" | "error";
  saveMessage: string | null;
  onReparseBlocks: () => Promise<void>;
  onAddProtectionRegion: (payload: {
    page_index: number;
    bbox: BBox4;
    mode: ProtectionMode;
    note?: string | null;
  }) => Promise<void>;
  onDeleteProtectionRegion: (regionId: string) => Promise<void>;
  onPreviewBlockSplit?: (payload: {
    page_index: number;
    requested_bbox: BBox4;
    include_equation_number: boolean;
  }) => Promise<BlockSplitPreviewResult>;
  onCreateBlockSplit?: (payload: {
    page_index: number;
    requested_bbox: BBox4;
    include_equation_number: boolean;
    note?: string | null;
    expected_protection_revision?: number | null;
    expected_parse_revision?: number | null;
    expected_parent_signature?: string | null;
  }) => Promise<unknown>;
  onDeleteBlockSplit?: (splitId: string) => Promise<void>;
  onProceedToStartJob: (options?: { allowPendingSplits?: boolean }) => Promise<void>;
  jobStartError?: string | null;
  onSetBlockOverride?: (
    blockId: string,
    override: "force_translate" | "force_protect" | null
  ) => Promise<void>;
  onReapplyAutoProtection?: () => Promise<void>;
  syncStatus?: "loading" | "synced" | "error";
  syncError?: string | null;
  unsavedSyncBlocked?: boolean;
  onSyncDocumentData?: (options?: { forceDiscardUnsaved?: boolean }) => Promise<void>;
  onDismissUnsavedSyncWarning?: () => void;
  onDirtyStateChange?: (isDirty: boolean) => void;
}

interface BlockVisualStyle {
  labelJa: string;
  shortIcon: string;
  stroke: string;
  fill: string;
  dashArray: string;
}

const BLOCK_KIND_STYLES: Record<BlockKind, BlockVisualStyle> = {
  title: {
    labelJa: "タイトル",
    shortIcon: "[T]",
    stroke: "#1E3A5F",
    fill: "rgba(30, 58, 95, 0.08)",
    dashArray: "none",
  },
  heading: {
    labelJa: "見出し",
    shortIcon: "[§]",
    stroke: "#1E3A5F",
    fill: "rgba(30, 58, 95, 0.08)",
    dashArray: "none",
  },
  paragraph: {
    labelJa: "本文段落",
    shortIcon: "[¶]",
    stroke: "#115E59",
    fill: "rgba(17, 94, 89, 0.07)",
    dashArray: "none",
  },
  caption: {
    labelJa: "キャプション",
    shortIcon: "[Cap]",
    stroke: "#1B4980",
    fill: "rgba(27, 73, 128, 0.08)",
    dashArray: "4 2",
  },
  isolated_formula: {
    labelJa: "独立数式 (保護)",
    shortIcon: "[∑]",
    stroke: "#732343",
    fill: "rgba(115, 35, 67, 0.16)",
    dashArray: "6 3",
  },
  figure: {
    labelJa: "図・ベクター (保護)",
    shortIcon: "[▣]",
    stroke: "#7C4206",
    fill: "rgba(124, 66, 6, 0.12)",
    dashArray: "8 3 2 3",
  },
  table: {
    labelJa: "表・グリッド (保護)",
    shortIcon: "[⊞]",
    stroke: "#981B1B",
    fill: "rgba(152, 27, 27, 0.11)",
    dashArray: "3 3",
  },
  reference: {
    labelJa: "参考文献 (保護)",
    shortIcon: "[Ref]",
    stroke: "#3F4650",
    fill: "rgba(63, 70, 80, 0.10)",
    dashArray: "2 2",
  },
  header_footer: {
    labelJa: "ヘッダ/フッタ (保護)",
    shortIcon: "[H/F]",
    stroke: "#555D68",
    fill: "rgba(85, 93, 104, 0.08)",
    dashArray: "2 4",
  },
  unknown: {
    labelJa: "未分類",
    shortIcon: "[?]",
    stroke: "#555D68",
    fill: "rgba(85, 93, 104, 0.08)",
    dashArray: "4 4",
  },
};

const PROTECTION_MODE_LABELS: Record<
  ProtectionMode,
  { label: string; icon: string; color: string; dash: string }
> = {
  do_not_translate: {
    label: "翻訳しない (DO_NOT_TRANSLATE)",
    icon: "[🔒不翻訳]",
    color: "#981B1B",
    dash: "5 2",
  },
  protect_as_formula: {
    label: "数式として保護 (PROTECT_AS_FORMULA)",
    icon: "[🔒∑数式]",
    color: "#732343",
    dash: "7 3",
  },
  protect_as_figure: {
    label: "図として保護 (PROTECT_AS_FIGURE)",
    icon: "[🔒▣図]",
    color: "#7C4206",
    dash: "9 3 2 3",
  },
  translate_as_body: {
    label: "本文として翻訳 (TRANSLATE_AS_BODY)",
    icon: "[✎本文指定]",
    color: "#155734",
    dash: "none",
  },
};

const ZOOM_SCALES = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5];
const ROTATION_OPTIONS: Array<0 | 90 | 180 | 270> = [0, 90, 180, 270];
const WHEEL_ZOOM_THRESHOLD_PX = 45;
const WHEEL_ZOOM_IDLE_RESET_MS = 180;

interface PendingZoomAnchor {
  mode: "center" | "cursor";
  u: number;
  v: number;
  anchorViewportX: number;
  anchorViewportY: number;
  pageIndex: number;
  totalRotationDeg: number;
}

interface ActivePanDrag {
  startClientX: number;
  startClientY: number;
  startScrollLeft: number;
  startScrollTop: number;
  expectedButtons: number;
  moved: boolean;
}

interface MeasuredPageContent {
  scrollRect: DOMRect;
  contentLeft: number;
  contentTop: number;
  contentWidth: number;
  contentHeight: number;
}

function measurePageContentRect(scrollEl: HTMLDivElement): MeasuredPageContent | null {
  const scrollRect = scrollEl.getBoundingClientRect();
  const svgEl = scrollEl.querySelector<SVGSVGElement>('[data-testid="pdf-svg-overlay"]');
  if (svgEl) {
    const svgRect = svgEl.getBoundingClientRect();
    if (svgRect.width > 0 && svgRect.height > 0) {
      return {
        scrollRect,
        contentLeft: svgRect.left,
        contentTop: svgRect.top,
        contentWidth: svgRect.width,
        contentHeight: svgRect.height,
      };
    }
  }

  const pageEl = scrollEl.querySelector<HTMLElement>('[data-testid="pdf-page-container"]');
  if (!pageEl) return null;

  const pageRect = pageEl.getBoundingClientRect();
  const contentWidth = pageEl.clientWidth > 0 ? pageEl.clientWidth : pageRect.width;
  const contentHeight = pageEl.clientHeight > 0 ? pageEl.clientHeight : pageRect.height;
  if (contentWidth <= 0 || contentHeight <= 0) {
    return null;
  }

  return {
    scrollRect,
    contentLeft: pageRect.left + pageEl.clientLeft,
    contentTop: pageRect.top + pageEl.clientTop,
    contentWidth,
    contentHeight,
  };
}

function parseCssPx(value: string | null | undefined): number {
  const parsed = Number.parseFloat(value || "0");
  return Number.isFinite(parsed) ? parsed : 0;
}

function findClosestZoomIndex(value: number): number {
  const exactIdx = ZOOM_SCALES.indexOf(value);
  if (exactIdx !== -1) return exactIdx;
  let bestIdx = 0;
  let bestDist = Math.abs(ZOOM_SCALES[0] - value);
  for (let i = 1; i < ZOOM_SCALES.length; i += 1) {
    const dist = Math.abs(ZOOM_SCALES[i] - value);
    if (dist < bestDist) {
      bestDist = dist;
      bestIdx = i;
    }
  }
  return bestIdx;
}

const SPLIT_STATUS_LABELS: Record<
  BlockSplitSpec["applied_status"],
  { labelJa: string; badgeClass: string }
> = {
  applied: { labelJa: "✅ 適用中", badgeClass: "badge-success" },
  pending_ambiguous: { labelJa: "⚠ 適用保留（曖昧）", badgeClass: "badge-warning" },
  pending_missing: { labelJa: "⚠ 適用保留（対象消失）", badgeClass: "badge-warning" },
  pending_changed: { labelJa: "⚠ 適用保留（親内容変更）", badgeClass: "badge-warning" },
};

const SPLIT_ROLE_LABELS: Record<BlockSplitRole, { labelJa: string; shortTag: string }> = {
  top: { labelJa: "上の本文（翻訳対象）", shortTag: "✂上本文" },
  formula: { labelJa: "選択数式（原文保護）", shortTag: "✂数式保護" },
  bottom: { labelJa: "下の本文（翻訳対象）", shortTag: "✂下本文" },
};

export const Screen2ProtectionEditor: React.FC<Screen2Props> = ({
  document,
  pdfBytes,
  blocks,
  protectionRegions,
  blockSplits = [],
  isParsing,
  saveStatus,
  saveMessage,
  onReparseBlocks,
  onSetBlockOverride,
  onReapplyAutoProtection,
  onAddProtectionRegion,
  onDeleteProtectionRegion,
  onPreviewBlockSplit,
  onCreateBlockSplit,
  onDeleteBlockSplit,
  onProceedToStartJob,
  jobStartError = null,
  syncStatus = "synced",
  syncError = null,
  unsavedSyncBlocked = false,
  onSyncDocumentData,
  onDismissUnsavedSyncWarning,
  onDirtyStateChange,
}) => {
  const [displayPage, setDisplayPage] = useState<number>(1);
  const [scale, setScale] = useState<number>(1.0);
  const [userRotation, setUserRotation] = useState<0 | 90 | 180 | 270>(0);
  const [dragToolMode, setDragToolMode] = useState<"protection_region" | "split_formula">(
    "protection_region"
  );
  const [newRegionMode, setNewRegionMode] = useState<ProtectionMode>("do_not_translate");
  const [newRegionNote, setNewRegionNote] = useState<string>("");
  const [splitIncludeEqNum, setSplitIncludeEqNum] = useState<boolean>(true);
  const [splitNote, setSplitNote] = useState<string>("");
  const [splitPreview, setSplitPreview] = useState<BlockSplitPreviewResult | null>(null);
  const [isPreviewLoading, setIsPreviewLoading] = useState<boolean>(false);
  const [isConfirmingSplit, setIsConfirmingSplit] = useState<boolean>(false);
  const [splitActionError, setSplitActionError] = useState<string | null>(null);
  const [selectedRegionId, setSelectedRegionId] = useState<string | null>(null);
  const [selectedBlockId, setSelectedBlockId] = useState<string | null>(null);
  const [dragNotice, setDragNotice] = useState<string | null>(null);
  const [allowPendingSplitsStart, setAllowPendingSplitsStart] = useState<boolean>(false);
  const [localUnsavedSyncPrompt, setLocalUnsavedSyncPrompt] = useState<boolean>(false);
  const [dragStart, setDragStart] = useState<[number, number] | null>(null);
  const [dragCurrent, setDragCurrent] = useState<[number, number] | null>(null);
  const [isPanMode, setIsPanMode] = useState<boolean>(false);
  const [isSpacePanning, setIsSpacePanning] = useState<boolean>(false);
  const [isDraggingPan, setIsDraggingPan] = useState<boolean>(false);

  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const pageWrapperRef = useRef<HTMLDivElement | null>(null);
  const pendingZoomAnchorRef = useRef<PendingZoomAnchor | null>(null);
  const scaleRef = useRef<number>(scale);
  const renderedScaleRef = useRef<number>(scale);
  const isViewerHoveredRef = useRef<boolean>(false);
  const isSpacePanningRef = useRef<boolean>(false);
  const isRegionDraggingRef = useRef<boolean>(false);
  const panDragRef = useRef<ActivePanDrag | null>(null);
  const panDragCleanupRef = useRef<(() => void) | null>(null);
  const suppressNextClickRef = useRef<boolean>(false);
  const suppressClickTimeoutRef = useRef<number | null>(null);
  const wheelDeltaAccumRef = useRef<number>(0);
  const wheelLastEventTsRef = useRef<number>(0);
  const startJobLockRef = useRef<boolean>(false);
  const [isLocalStartingJob, setIsLocalStartingJob] = useState<boolean>(false);

  const hasUnsavedEdits = Boolean(
    splitPreview !== null ||
      splitNote.trim().length > 0 ||
      newRegionNote.trim().length > 0 ||
      dragStart !== null
  );

  useEffect(() => {
    onDirtyStateChange?.(hasUnsavedEdits);
  }, [hasUnsavedEdits, onDirtyStateChange]);

  const handleRequestSync = async (forceDiscardUnsaved: boolean = false) => {
    if (!forceDiscardUnsaved && hasUnsavedEdits) {
      setLocalUnsavedSyncPrompt(true);
      await onSyncDocumentData?.({ forceDiscardUnsaved: false });
      return;
    }
    if (forceDiscardUnsaved) {
      setSplitPreview(null);
      setSplitNote("");
      setNewRegionNote("");
      setSplitActionError(null);
      setLocalUnsavedSyncPrompt(false);
    }
    await onSyncDocumentData?.({ forceDiscardUnsaved });
  };

  const pendingSplits = blockSplits.filter((sp) =>
    sp.applied_status.startsWith("pending_")
  );
  const pendingSplitSignature = pendingSplits
    .map((sp) => `${sp.id}:${sp.applied_status}`)
    .join("|");

  useEffect(() => {
    setAllowPendingSplitsStart(false);
  }, [pendingSplitSignature]);

  const totalPages = Math.max(1, document.page_count);
  const safeDisplayPage = Math.max(1, Math.min(totalPages, displayPage));
  const currentPageIndex0 = displayPageToIndex0(safeDisplayPage, totalPages);

  const pageMeta = document.pages.find((p) => p.page_index === currentPageIndex0) || {
    document_id: document.id,
    page_index: currentPageIndex0,
    width_pt: 595,
    height_pt: 842,
    rotation_deg: 0 as const,
    media_box: [0, 0, 595, 842] as BBox4,
    crop_box: [0, 0, 595, 842] as BBox4,
    has_extractable_text: true,
    is_scanned_like: false,
    cid_ratio: 0,
    column_count: 1,
  };

  const dims = getRotatedViewportDimensions(
    pageMeta.width_pt,
    pageMeta.height_pt,
    scale,
    pageMeta.rotation_deg,
    userRotation,
    1
  );

  const toVp = (bbox: BBox4): BBox4 =>
    backendToViewportBbox(
      bbox,
      pageMeta.width_pt,
      pageMeta.height_pt,
      scale,
      pageMeta.rotation_deg,
      userRotation
    );

  const pageBlocks = blocks.filter((b) => b.page_index === currentPageIndex0);
  const pageRegions = protectionRegions.filter((r) => r.page_index === currentPageIndex0);
  const pageSplits = blockSplits.filter((s) => s.page_index === currentPageIndex0);

  const cancelRegionDrag = useCallback(() => {
    isRegionDraggingRef.current = false;
    setDragStart(null);
    setDragCurrent(null);
  }, []);

  const handlePageChange = (nextPage: number) => {
    pendingZoomAnchorRef.current = null;
    cancelRegionDrag();
    setDisplayPage(nextPage);
    setSplitPreview(null);
    setSplitActionError(null);
    setDragNotice(null);
  };

  const currentZoomIndex = findClosestZoomIndex(scale);

  const captureZoomAnchor = useCallback(
    (anchor: "center" | { clientX: number; clientY: number }): PendingZoomAnchor | null => {
      const scrollEl = scrollContainerRef.current;
      if (!scrollEl) return null;
      const measured = measurePageContentRect(scrollEl);
      if (!measured) return null;

      const { scrollRect, contentLeft, contentTop, contentWidth, contentHeight } = measured;
      const scrollContentLeft = scrollRect.left + scrollEl.clientLeft;
      const scrollContentTop = scrollRect.top + scrollEl.clientTop;
      const viewportWidth = scrollEl.clientWidth || scrollRect.width;
      const viewportHeight = scrollEl.clientHeight || scrollRect.height;

      const anchorViewportX =
        anchor === "center" ? viewportWidth / 2 : anchor.clientX - scrollContentLeft;
      const anchorViewportY =
        anchor === "center" ? viewportHeight / 2 : anchor.clientY - scrollContentTop;

      const anchorClientX = scrollContentLeft + anchorViewportX;
      const anchorClientY = scrollContentTop + anchorViewportY;

      return {
        mode: anchor === "center" ? "center" : "cursor",
        u: (anchorClientX - contentLeft) / contentWidth,
        v: (anchorClientY - contentTop) / contentHeight,
        anchorViewportX,
        anchorViewportY,
        pageIndex: currentPageIndex0,
        totalRotationDeg: dims.totalRotationDeg,
      };
    },
    [currentPageIndex0, dims.totalRotationDeg]
  );

  const scrollPageToCenter = useCallback((scrollEl: HTMLDivElement) => {
    const measured = measurePageContentRect(scrollEl);
    if (!measured) return;

    const { scrollRect, contentLeft, contentTop, contentWidth, contentHeight } = measured;
    const scrollContentLeft = scrollRect.left + scrollEl.clientLeft;
    const scrollContentTop = scrollRect.top + scrollEl.clientTop;
    const pageOriginInScrollX = contentLeft - scrollContentLeft + scrollEl.scrollLeft;
    const pageOriginInScrollY = contentTop - scrollContentTop + scrollEl.scrollTop;

    const targetViewportX = (scrollEl.clientWidth || scrollRect.width) / 2;
    const targetViewportY = (scrollEl.clientHeight || scrollRect.height) / 2;

    const nextScrollLeft = pageOriginInScrollX + 0.5 * contentWidth - targetViewportX;
    const nextScrollTop = pageOriginInScrollY + 0.5 * contentHeight - targetViewportY;

    scrollEl.scrollLeft = Math.max(0, nextScrollLeft);
    scrollEl.scrollTop = Math.max(0, nextScrollTop);
  }, []);

  const requestAnchoredZoom = useCallback(
    (nextScale: number, anchor: "center" | { clientX: number; clientY: number }) => {
      if (!Number.isFinite(nextScale) || nextScale === scaleRef.current) {
        return;
      }
      if (nextScale === renderedScaleRef.current) {
        pendingZoomAnchorRef.current = null;
      } else {
        pendingZoomAnchorRef.current = captureZoomAnchor(anchor);
      }
      scaleRef.current = nextScale;
      setScale(nextScale);
    },
    [captureZoomAnchor]
  );

  const handleZoomStep = useCallback(
    (delta: -1 | 1) => {
      const curIdx = findClosestZoomIndex(scaleRef.current);
      const nextIdx = Math.max(0, Math.min(ZOOM_SCALES.length - 1, curIdx + delta));
      const nextScale = ZOOM_SCALES[nextIdx];
      requestAnchoredZoom(nextScale, "center");
    },
    [requestAnchoredZoom]
  );

  const handleFitView = useCallback(() => {
    const scrollEl = scrollContainerRef.current;
    if (!scrollEl) return;

    const scrollStyle = window.getComputedStyle(scrollEl);
    const scrollPadX =
      parseCssPx(scrollStyle.paddingLeft) + parseCssPx(scrollStyle.paddingRight);
    const scrollPadY =
      parseCssPx(scrollStyle.paddingTop) + parseCssPx(scrollStyle.paddingBottom);

    const wrapperEl = pageWrapperRef.current;
    const wrapperStyle = wrapperEl ? window.getComputedStyle(wrapperEl) : null;
    const wrapperPadX = wrapperStyle
      ? parseCssPx(wrapperStyle.paddingLeft) + parseCssPx(wrapperStyle.paddingRight)
      : 0;
    const wrapperPadY = wrapperStyle
      ? parseCssPx(wrapperStyle.paddingTop) + parseCssPx(wrapperStyle.paddingBottom)
      : 0;

    const availWidth = Math.max(0, scrollEl.clientWidth - scrollPadX - wrapperPadX);
    const availHeight = Math.max(0, scrollEl.clientHeight - scrollPadY - wrapperPadY);

    let bestScale = ZOOM_SCALES[0];
    for (let i = ZOOM_SCALES.length - 1; i >= 0; i -= 1) {
      const candidate = ZOOM_SCALES[i];
      const candidateDims = getRotatedViewportDimensions(
        pageMeta.width_pt,
        pageMeta.height_pt,
        candidate,
        pageMeta.rotation_deg,
        userRotation,
        1
      );
      if (
        candidateDims.cssWidthPx <= availWidth &&
        candidateDims.cssHeightPx <= availHeight
      ) {
        bestScale = candidate;
        break;
      }
    }

    if (bestScale === scaleRef.current && bestScale === renderedScaleRef.current) {
      pendingZoomAnchorRef.current = null;
      scrollPageToCenter(scrollEl);
      return;
    }

    const scrollRect = scrollEl.getBoundingClientRect();
    const viewportWidth = scrollEl.clientWidth || scrollRect.width;
    const viewportHeight = scrollEl.clientHeight || scrollRect.height;

    if (bestScale === renderedScaleRef.current) {
      pendingZoomAnchorRef.current = null;
      scaleRef.current = bestScale;
      setScale(bestScale);
      scrollPageToCenter(scrollEl);
      return;
    }

    pendingZoomAnchorRef.current = {
      mode: "center",
      u: 0.5,
      v: 0.5,
      anchorViewportX: viewportWidth / 2,
      anchorViewportY: viewportHeight / 2,
      pageIndex: currentPageIndex0,
      totalRotationDeg: dims.totalRotationDeg,
    };
    scaleRef.current = bestScale;
    setScale(bestScale);
  }, [
    currentPageIndex0,
    dims.totalRotationDeg,
    pageMeta.height_pt,
    pageMeta.rotation_deg,
    pageMeta.width_pt,
    scrollPageToCenter,
    userRotation,
  ]);

  const requestAnchoredZoomRef = useRef(requestAnchoredZoom);
  useLayoutEffect(() => {
    requestAnchoredZoomRef.current = requestAnchoredZoom;
  }, [requestAnchoredZoom]);

  useLayoutEffect(() => {
    renderedScaleRef.current = scale;
    scaleRef.current = scale;

    const pending = pendingZoomAnchorRef.current;
    if (!pending) return;
    pendingZoomAnchorRef.current = null;

    if (
      pending.pageIndex !== currentPageIndex0 ||
      pending.totalRotationDeg !== dims.totalRotationDeg
    ) {
      return;
    }

    const scrollEl = scrollContainerRef.current;
    if (!scrollEl) return;
    const measured = measurePageContentRect(scrollEl);
    if (!measured) return;

    const { scrollRect, contentLeft, contentTop, contentWidth, contentHeight } = measured;
    const scrollContentLeft = scrollRect.left + scrollEl.clientLeft;
    const scrollContentTop = scrollRect.top + scrollEl.clientTop;
    const pageOriginInScrollX = contentLeft - scrollContentLeft + scrollEl.scrollLeft;
    const pageOriginInScrollY = contentTop - scrollContentTop + scrollEl.scrollTop;

    const targetViewportX =
      pending.mode === "center"
        ? (scrollEl.clientWidth || scrollRect.width) / 2
        : pending.anchorViewportX;
    const targetViewportY =
      pending.mode === "center"
        ? (scrollEl.clientHeight || scrollRect.height) / 2
        : pending.anchorViewportY;

    const nextScrollLeft = pageOriginInScrollX + pending.u * contentWidth - targetViewportX;
    const nextScrollTop = pageOriginInScrollY + pending.v * contentHeight - targetViewportY;

    scrollEl.scrollLeft = Math.max(0, nextScrollLeft);
    scrollEl.scrollTop = Math.max(0, nextScrollTop);
  }, [scale, currentPageIndex0, dims.totalRotationDeg]);

  // Ctrl/Cmd + mouse wheel zoom anchored to cursor (non-passive so browser zoom is prevented)
  useEffect(() => {
    const scrollEl = scrollContainerRef.current;
    if (!scrollEl) return;

    const handleWheel = (ev: WheelEvent) => {
      if (!ev.ctrlKey && !ev.metaKey) return;
      ev.preventDefault();
      if (isRegionDraggingRef.current || panDragRef.current !== null) {
        wheelDeltaAccumRef.current = 0;
        return;
      }
      if (ev.deltaY === 0) return;

      const now = typeof performance !== "undefined" ? performance.now() : Date.now();
      if (now - wheelLastEventTsRef.current > WHEEL_ZOOM_IDLE_RESET_MS) {
        wheelDeltaAccumRef.current = 0;
      }
      wheelLastEventTsRef.current = now;

      let deltaPx: number;
      if (ev.deltaMode === 1) {
        deltaPx =
          Math.sign(ev.deltaY) *
          Math.max(WHEEL_ZOOM_THRESHOLD_PX, Math.abs(ev.deltaY) * 16);
      } else if (ev.deltaMode === 2) {
        deltaPx = Math.sign(ev.deltaY) * WHEEL_ZOOM_THRESHOLD_PX;
      } else {
        deltaPx = ev.deltaY;
      }

      if (
        wheelDeltaAccumRef.current !== 0 &&
        Math.sign(wheelDeltaAccumRef.current) !== Math.sign(deltaPx)
      ) {
        wheelDeltaAccumRef.current = 0;
      }

      wheelDeltaAccumRef.current += deltaPx;
      if (Math.abs(wheelDeltaAccumRef.current) < WHEEL_ZOOM_THRESHOLD_PX) {
        return;
      }

      const step = wheelDeltaAccumRef.current < 0 ? 1 : -1;
      wheelDeltaAccumRef.current = 0;

      const curIdx = findClosestZoomIndex(scaleRef.current);
      const nextIdx = Math.max(0, Math.min(ZOOM_SCALES.length - 1, curIdx + step));
      const nextScale = ZOOM_SCALES[nextIdx];
      requestAnchoredZoomRef.current(nextScale, {
        clientX: ev.clientX,
        clientY: ev.clientY,
      });
    };

    scrollEl.addEventListener("wheel", handleWheel, { passive: false });
    return () => {
      scrollEl.removeEventListener("wheel", handleWheel);
      wheelDeltaAccumRef.current = 0;
    };
  }, []);

  // Temporary Space+drag pan while the viewer is focused or hovered
  useEffect(() => {
    const handleKeyDown = (ev: KeyboardEvent) => {
      if (ev.isComposing) return;
      if (ev.code !== "Space" && ev.key !== " ") return;
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;

      const scrollEl = scrollContainerRef.current;
      if (!scrollEl) return;

      const activeEl = window.document.activeElement as HTMLElement | null;
      const viewerHasFocus = Boolean(activeEl && scrollEl.contains(activeEl));
      if (!viewerHasFocus && !isViewerHoveredRef.current) return;

      const tag = activeEl?.tagName?.toUpperCase();
      const hasInteractiveRole = Boolean(
        activeEl?.matches?.(
          '[role="button"], [role="checkbox"], [role="switch"], [role="menuitem"], [role="tab"]'
        )
      );
      const isInteractiveOutsideViewer =
        !viewerHasFocus &&
        (tag === "INPUT" ||
          tag === "TEXTAREA" ||
          tag === "SELECT" ||
          tag === "BUTTON" ||
          tag === "A" ||
          tag === "SUMMARY" ||
          hasInteractiveRole ||
          Boolean(activeEl?.isContentEditable));
      if (isInteractiveOutsideViewer) return;

      if (isRegionDraggingRef.current) {
        ev.preventDefault();
        return;
      }

      ev.preventDefault();
      if (!ev.repeat && !isSpacePanningRef.current) {
        isSpacePanningRef.current = true;
        setIsSpacePanning(true);
      }
    };

    const releaseSpacePan = (ev?: KeyboardEvent) => {
      if (ev && ev.code !== "Space" && ev.key !== " ") return;
      if (isSpacePanningRef.current) {
        isSpacePanningRef.current = false;
        setIsSpacePanning(false);
      }
    };

    const handleBlur = () => {
      releaseSpacePan();
    };

    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("keyup", releaseSpacePan);
    window.addEventListener("blur", handleBlur);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("keyup", releaseSpacePan);
      window.removeEventListener("blur", handleBlur);
    };
  }, []);

  const clearSuppressClickTimeout = useCallback(() => {
    if (suppressClickTimeoutRef.current !== null) {
      window.clearTimeout(suppressClickTimeoutRef.current);
      suppressClickTimeoutRef.current = null;
    }
  }, []);

  // Ensure any synchronously attached pan listeners and timers are cleaned up on unmount
  useEffect(() => {
    return () => {
      panDragCleanupRef.current?.();
      panDragCleanupRef.current = null;
      panDragRef.current = null;
      clearSuppressClickTimeout();
    };
  }, [clearSuppressClickTimeout]);

  const handleViewerMouseDown = (ev: React.MouseEvent<HTMLDivElement>) => {
    if (isRegionDraggingRef.current) {
      return;
    }

    const isMiddleButton = ev.button === 1;
    const isPrimaryPan = ev.button === 0 && (isPanMode || isSpacePanningRef.current);
    if (!isMiddleButton && !isPrimaryPan) {
      return;
    }

    const scrollEl = scrollContainerRef.current;
    if (!scrollEl) return;

    // Allow clicking/dragging native scrollbars when clicking directly on the scroll container's scrollbar area
    if (
      ev.target === scrollEl &&
      scrollEl.clientWidth > 0 &&
      scrollEl.clientHeight > 0
    ) {
      const rect = scrollEl.getBoundingClientRect();
      const relX = ev.clientX - (rect.left + scrollEl.clientLeft);
      const relY = ev.clientY - (rect.top + scrollEl.clientTop);
      if (relX > scrollEl.clientWidth || relY > scrollEl.clientHeight || relX < 0 || relY < 0) {
        return;
      }
    }

    scrollEl.focus({ preventScroll: true });
    ev.preventDefault();

    panDragCleanupRef.current?.();
    panDragCleanupRef.current = null;
    clearSuppressClickTimeout();
    suppressNextClickRef.current = false;

    const expectedButtons =
      ev.buttons !== 0
        ? isMiddleButton
          ? (ev.buttons & 4) || ev.buttons
          : (ev.buttons & 1) || ev.buttons
        : 0;

    panDragRef.current = {
      startClientX: ev.clientX,
      startClientY: ev.clientY,
      startScrollLeft: scrollEl.scrollLeft,
      startScrollTop: scrollEl.scrollTop,
      expectedButtons,
      moved: false,
    };

    function detachListeners() {
      window.removeEventListener("mousemove", handleWindowMouseMove);
      window.removeEventListener("mouseup", endPanDrag);
      window.removeEventListener("blur", endPanDrag);
      if (panDragCleanupRef.current === detachListeners) {
        panDragCleanupRef.current = null;
      }
    }

    function endPanDrag() {
      detachListeners();
      const drag = panDragRef.current;
      if (drag?.moved) {
        suppressNextClickRef.current = true;
        clearSuppressClickTimeout();
        suppressClickTimeoutRef.current = window.setTimeout(() => {
          suppressClickTimeoutRef.current = null;
          suppressNextClickRef.current = false;
        }, 0);
      }
      panDragRef.current = null;
      setIsDraggingPan(false);
    }

    function handleWindowMouseMove(moveEv: MouseEvent) {
      const drag = panDragRef.current;
      const currentScrollEl = scrollContainerRef.current;
      if (!drag || !currentScrollEl) {
        endPanDrag();
        return;
      }
      if (drag.expectedButtons !== 0 && (moveEv.buttons & drag.expectedButtons) === 0) {
        endPanDrag();
        return;
      }
      const dx = moveEv.clientX - drag.startClientX;
      const dy = moveEv.clientY - drag.startClientY;
      if (!drag.moved && (Math.abs(dx) > 3 || Math.abs(dy) > 3)) {
        drag.moved = true;
      }
      currentScrollEl.scrollLeft = drag.startScrollLeft - dx;
      currentScrollEl.scrollTop = drag.startScrollTop - dy;
    }

    panDragCleanupRef.current = detachListeners;
    window.addEventListener("mousemove", handleWindowMouseMove);
    window.addEventListener("mouseup", endPanDrag);
    window.addEventListener("blur", endPanDrag);
    setIsDraggingPan(true);
  };

  const handleViewerClickCapture = (ev: React.MouseEvent<HTMLDivElement>) => {
    if (suppressNextClickRef.current) {
      suppressNextClickRef.current = false;
      clearSuppressClickTimeout();
      ev.stopPropagation();
      ev.preventDefault();
    }
  };

  const requestSplitPreview = async (
    pageIndex: number,
    backendBbox: BBox4,
    includeEqNum: boolean
  ) => {
    if (!onPreviewBlockSplit) return;
    setIsPreviewLoading(true);
    setSplitActionError(null);
    try {
      const preview = await onPreviewBlockSplit({
        page_index: pageIndex,
        requested_bbox: backendBbox,
        include_equation_number: includeEqNum,
      });
      setSplitPreview(preview);
      if (preview.valid) {
        setDragNotice(
          `分割プレビューを取得しました（分割数: ${preview.parts.length}）。右パネルで内容を確認し、「分割を確定」を押してください。`
        );
      } else {
        setDragNotice(
          `選択範囲を分割できませんでした: ${preview.rejection_reason || preview.rejection_code || "不明な理由"}`
        );
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setSplitActionError(msg);
      setDragNotice(`分割プレビュー取得に失敗しました: ${msg}`);
    } finally {
      setIsPreviewLoading(false);
    }
  };

  const handleToggleSplitEqNum = async (includeEqNum: boolean) => {
    setSplitIncludeEqNum(includeEqNum);
    if (splitPreview && splitPreview.page_index === currentPageIndex0 && onPreviewBlockSplit) {
      await requestSplitPreview(
        splitPreview.page_index,
        splitPreview.requested_bbox,
        includeEqNum
      );
    }
  };

  const handleConfirmSplit = async () => {
    if (!splitPreview || !splitPreview.valid || !onCreateBlockSplit) return;
    setIsConfirmingSplit(true);
    setSplitActionError(null);
    try {
      await onCreateBlockSplit({
        page_index: splitPreview.page_index,
        requested_bbox: splitPreview.requested_bbox,
        include_equation_number: splitIncludeEqNum,
        note: splitNote.trim() || null,
        expected_protection_revision: splitPreview.protection_revision,
        expected_parse_revision: splitPreview.parse_revision,
        expected_parent_signature: splitPreview.parent_signature,
      });
      setSplitPreview(null);
      setSplitNote("");
      setDragNotice("選択範囲の数式保護と本文への分割を確定しました。");
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setSplitActionError(msg);
    } finally {
      setIsConfirmingSplit(false);
    }
  };

  const handleMouseDown = (
    xPx: number,
    yPx: number,
    ev?: React.MouseEvent<SVGSVGElement>
  ) => {
    if (
      isPanMode ||
      isSpacePanningRef.current ||
      panDragRef.current !== null ||
      (ev && ev.button !== 0)
    ) {
      return;
    }
    isRegionDraggingRef.current = true;
    setDragStart([xPx, yPx]);
    setDragCurrent([xPx, yPx]);
    setDragNotice(null);
  };

  const handleMouseMove = (
    xPx: number,
    yPx: number,
    _ev?: React.MouseEvent<SVGSVGElement>
  ) => {
    if (!dragStart || !isRegionDraggingRef.current || panDragRef.current !== null) return;
    setDragCurrent([xPx, yPx]);
  };

  const handleMouseUp = async (
    xPx: number,
    yPx: number,
    ev?: React.MouseEvent<SVGSVGElement> | MouseEvent
  ) => {
    if (panDragRef.current !== null) return;
    if (ev && ev.button !== 0) return;
    if (!dragStart || !isRegionDraggingRef.current) return;
    const [sx, sy] = dragStart;
    isRegionDraggingRef.current = false;
    setDragStart(null);
    setDragCurrent(null);

    const norm = normalizeDragSelection(
      sx,
      sy,
      xPx,
      yPx,
      dims.cssWidthPx,
      dims.cssHeightPx,
      8
    );

    if (!norm.valid || !norm.viewportBboxPx) {
      if (norm.rejectedReason === "too_small") {
        setDragNotice(
          "ドラッグ範囲が極小（8px未満）のためクリックと判定し、領域追加をスキップしました。"
        );
      } else {
        setDragNotice("ページ領域外のドラッグのため棄却しました。");
      }
      return;
    }

    const backendBbox = viewportToBackendBbox(
      norm.viewportBboxPx,
      pageMeta.width_pt,
      pageMeta.height_pt,
      scale,
      pageMeta.rotation_deg,
      userRotation
    );

    if (dragToolMode === "split_formula") {
      await requestSplitPreview(currentPageIndex0, backendBbox, splitIncludeEqNum);
      return;
    }

    if (norm.clampedOutOfBounds) {
      setDragNotice(
        `ページ境界外のドラッグをページ枠内へクランプして登録しました: [${backendBbox.join(", ")}] pt`
      );
    } else {
      setDragNotice(
        `手動保護領域を追加しました (Page ${safeDisplayPage}, [${backendBbox.join(", ")}] pt)`
      );
    }

    await onAddProtectionRegion({
      page_index: currentPageIndex0,
      bbox: backendBbox,
      mode: newRegionMode,
      note: newRegionNote.trim() || null,
    });
    setNewRegionNote("");
  };

  const handleMouseUpRef = useRef(handleMouseUp);
  useLayoutEffect(() => {
    handleMouseUpRef.current = handleMouseUp;
  });

  // Finalize or cancel any region drag released outside <svg> (e.g. in the 56px margin or on window blur)
  const isRegionDragging = dragStart !== null;
  useEffect(() => {
    if (!isRegionDragging) return;

    const handleWindowMouseUp = (ev: MouseEvent) => {
      if (!isRegionDraggingRef.current || panDragRef.current !== null) return;
      if (ev.button !== 0) return;

      const scrollEl = scrollContainerRef.current;
      const svgEl = scrollEl?.querySelector<SVGSVGElement>('[data-testid="pdf-svg-overlay"]');
      if (svgEl) {
        const rect = svgEl.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          void handleMouseUpRef.current(ev.clientX - rect.left, ev.clientY - rect.top, ev);
          return;
        }
      }
      cancelRegionDrag();
    };

    const handleWindowBlur = () => {
      if (!isRegionDraggingRef.current) return;
      cancelRegionDrag();
    };

    window.addEventListener("mouseup", handleWindowMouseUp);
    window.addEventListener("blur", handleWindowBlur);
    return () => {
      window.removeEventListener("mouseup", handleWindowMouseUp);
      window.removeEventListener("blur", handleWindowBlur);
    };
  }, [isRegionDragging, cancelRegionDrag]);

  const activeDragRect: BBox4 | null =
    dragStart && dragCurrent
      ? [
          Math.max(0, Math.min(dims.cssWidthPx, Math.min(dragStart[0], dragCurrent[0]))),
          Math.max(0, Math.min(dims.cssHeightPx, Math.min(dragStart[1], dragCurrent[1]))),
          Math.max(0, Math.min(dims.cssWidthPx, Math.max(dragStart[0], dragCurrent[0]))),
          Math.max(0, Math.min(dims.cssHeightPx, Math.max(dragStart[1], dragCurrent[1]))),
        ]
      : null;

  return (
    <div className="screen-container" data-testid="screen2-protection-editor">
      {/* Toolbar */}
      <div className="card" style={{ marginBottom: "var(--space-4)", padding: "var(--space-3) var(--space-4)" }}>
        <div
          style={{
            display: "flex",
            flexWrap: "wrap",
            gap: "var(--space-3)",
            alignItems: "center",
            justifyContent: "space-between",
          }}
        >
          {/* Page Navigation (1-indexed) */}
          <div style={{ display: "flex", alignItems: "center", gap: "var(--space-2)" }}>
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="prev-page-btn"
              disabled={safeDisplayPage <= 1}
              onClick={() => handlePageChange(Math.max(1, safeDisplayPage - 1))}
            >
              ◀ 前へ
            </button>
            <span data-testid="page-indicator" style={{ fontWeight: 600 }}>
              ページ {safeDisplayPage} / {totalPages}
            </span>
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="next-page-btn"
              disabled={safeDisplayPage >= totalPages}
              onClick={() => handlePageChange(Math.min(totalPages, safeDisplayPage + 1))}
            >
              次へ ▶
            </button>
          </div>

          {/* Zoom, Pan Mode & Rotation */}
          <div
            style={{
              display: "flex",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "var(--space-3)",
            }}
          >
            <div style={{ display: "inline-flex", alignItems: "center", gap: "var(--space-1)" }}>
              <label
                htmlFor="screen2-zoom-select"
                style={{
                  fontSize: "var(--text-meta)",
                  fontWeight: 600,
                  marginRight: "var(--space-1)",
                }}
              >
                倍率:
              </label>
              <button
                type="button"
                className="btn btn-secondary zoom-step-btn"
                data-testid="zoom-out-btn"
                aria-label="縮小"
                title="縮小"
                disabled={currentZoomIndex <= 0}
                onClick={() => handleZoomStep(-1)}
              >
                －
              </button>
              <select
                id="screen2-zoom-select"
                data-testid="zoom-select"
                className="form-input"
                style={{ width: "auto", display: "inline-block" }}
                value={scale}
                onChange={(ev) => requestAnchoredZoom(Number(ev.target.value), "center")}
              >
                {ZOOM_SCALES.map((s) => (
                  <option key={s} value={s}>
                    {Math.round(s * 100)}%
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn btn-secondary zoom-step-btn"
                data-testid="zoom-in-btn"
                aria-label="拡大"
                title="拡大"
                disabled={currentZoomIndex >= ZOOM_SCALES.length - 1}
                onClick={() => handleZoomStep(1)}
              >
                ＋
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="zoom-fit-btn"
                aria-label="全体表示"
                title="ページ全体が収まる倍率に合わせて中央表示"
                onClick={handleFitView}
              >
                全体表示
              </button>
            </div>

            <button
              type="button"
              className={`btn ${isPanMode ? "btn-primary" : "btn-secondary"}`}
              data-testid="pan-mode-toggle"
              aria-pressed={isPanMode}
              title="ドラッグで表示位置を移動（Space+ドラッグまたは中ボタンドラッグでも移動可）"
              onClick={() => {
                const next = !isPanMode;
                setIsPanMode(next);
                if (next) {
                  cancelRegionDrag();
                }
              }}
            >
              移動モード
            </button>

            <label style={{ fontSize: "var(--text-meta)", fontWeight: 600 }}>
              表示回転:
              <select
                data-testid="rotation-select"
                className="form-input"
                style={{ width: "auto", marginLeft: "var(--space-2)", display: "inline-block" }}
                value={userRotation}
                onChange={(ev) => {
                  pendingZoomAnchorRef.current = null;
                  cancelRegionDrag();
                  setUserRotation(Number(ev.target.value) as 0 | 90 | 180 | 270);
                }}
              >
                {ROTATION_OPTIONS.map((r) => (
                  <option key={r} value={r}>
                    +{r}°（元: {pageMeta.rotation_deg}°）
                  </option>
                ))}
              </select>
            </label>
          </div>

          {/* Save Status & Actions */}
          <div style={{ display: "flex", alignItems: "center", gap: "var(--space-3)", flexWrap: "wrap" }}>
            <span
              data-testid="screen2-sync-status"
              className={`badge ${
                syncStatus === "error"
                  ? "badge-error"
                  : syncStatus === "loading"
                  ? "badge-info"
                  : "badge-success"
              }`}
            >
              {syncStatus === "loading"
                ? "最新状態を取得中..."
                : syncStatus === "error"
                ? "同期失敗（古い状態の可能性）"
                : "最新同期済み"}
            </span>
            <span
              data-testid="protection-save-status"
              className={`badge ${
                saveStatus === "error"
                  ? "badge-error"
                  : saveStatus === "saving" || syncStatus === "error"
                  ? "badge-warning"
                  : syncStatus === "loading"
                  ? "badge-neutral"
                  : "badge-success"
              }`}
            >
              {saveStatus === "saving"
                ? "保存・反映中..."
                : saveStatus === "error"
                ? "保存エラー"
                : syncStatus === "error"
                ? `前回取得状態 (rev ${document.protection_revision} / 要再同期)`
                : syncStatus === "loading"
                ? `同期確認中 (rev ${document.protection_revision})`
                : `保存済み (rev ${document.protection_revision})`}
            </span>
            {onSyncDocumentData && (
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="screen2-refresh-sync-btn"
                disabled={syncStatus === "loading" || isParsing || saveStatus === "saving"}
                aria-busy={syncStatus === "loading" || undefined}
                onClick={() => void handleRequestSync(false)}
              >
                {syncStatus === "loading" ? (
                  <>
                    <ButtonSpinner />
                    <span>取得中...</span>
                  </>
                ) : (
                  "再同期"
                )}
              </button>
            )}
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="reparse-blocks-btn"
              disabled={isParsing || syncStatus === "loading"}
              aria-busy={isParsing || undefined}
              onClick={() => void onReparseBlocks()}
            >
              {isParsing ? (
                <>
                  <ButtonSpinner />
                  <span>解析中...</span>
                </>
              ) : (
                "ブロック再解析"
              )}
            </button>
            {onReapplyAutoProtection && (
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="reapply-auto-protection-btn"
                disabled={isParsing || syncStatus === "loading"}
                onClick={() => void onReapplyAutoProtection()}
              >
                自動判定を再適用
              </button>
            )}
            <button
              type="button"
              className="btn btn-primary"
              data-testid="screen2-start-job-btn"
              disabled={
                isLocalStartingJob ||
                syncStatus === "loading" ||
                syncStatus === "error" ||
                (pendingSplits.length > 0 && !allowPendingSplitsStart)
              }
              aria-busy={isLocalStartingJob || undefined}
              onClick={async () => {
                if (startJobLockRef.current || isLocalStartingJob) return;
                startJobLockRef.current = true;
                setIsLocalStartingJob(true);
                try {
                  await onProceedToStartJob(
                    allowPendingSplitsStart ? { allowPendingSplits: true } : undefined
                  );
                } finally {
                  startJobLockRef.current = false;
                  setIsLocalStartingJob(false);
                }
              }}
            >
              {isLocalStartingJob ? (
                <>
                  <ButtonSpinner />
                  <span>翻訳ジョブを起動中...</span>
                </>
              ) : (
                "この設定で翻訳を開始"
              )}
            </button>
          </div>
        </div>

        {syncStatus === "loading" && (
          <div
            data-testid="screen2-sync-loading-banner"
            className="alert alert-info"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            選択中文書の最新のブロック一覧およびブロック分割指定を取得しています...
          </div>
        )}

        {syncStatus === "error" && (
          <div
            role="alert"
            data-testid="screen2-sync-error-banner"
            className="alert alert-error"
            style={{
              marginTop: "var(--space-3)",
              fontSize: "var(--text-meta)",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "var(--space-2)",
            }}
          >
            <div>
              <strong>最新状態の取得に失敗しました:</strong>{" "}
              {syncError ? `${syncError} — ` : ""}
              下の表示内容（rev {document.protection_revision}）は前回取得時の古い状態である可能性があり、最新状態ではありません。操作や翻訳開始の前に再取得してください。
            </div>
            {onSyncDocumentData && (
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="screen2-retry-sync-btn"
                onClick={() => void handleRequestSync(false)}
              >
                再取得
              </button>
            )}
          </div>
        )}

        {(unsavedSyncBlocked || localUnsavedSyncPrompt) && (
          <div
            role="alert"
            data-testid="screen2-unsaved-sync-warning"
            className="alert alert-warning"
            style={{
              marginTop: "var(--space-3)",
              fontSize: "var(--text-meta)",
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "var(--space-2)",
            }}
          >
            <div>
              <strong>未保存の編集を保護しました:</strong>{" "}
              未確定の分割プレビューまたは入力中のメモがあるため、最新状態による無断上書きを行っていません。
            </div>
            <div style={{ display: "flex", gap: "var(--space-2)", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="screen2-keep-unsaved-btn"
                onClick={() => {
                  setLocalUnsavedSyncPrompt(false);
                  onDismissUnsavedSyncWarning?.();
                }}
              >
                このまま編集を続ける
              </button>
              <button
                type="button"
                className="btn btn-danger-sm"
                data-testid="screen2-discard-and-sync-btn"
                onClick={() => void handleRequestSync(true)}
              >
                未保存の編集を破棄して最新状態を取得
              </button>
            </div>
          </div>
        )}

        {pendingSplits.length > 0 && (
          <div
            role="alert"
            data-testid="pending-splits-job-warning"
            className="alert alert-warning"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            <div>
              <strong>⚠ 適用保留中の分割設定が {pendingSplits.length} 件あります</strong>（P.
              {Array.from(new Set(pendingSplits.map((s) => `${s.page_index + 1}`))).join(", ")}）。
              このまま開始すると元のブロックのまま処理されます。
            </div>
            <label
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "var(--space-2)",
                marginTop: "var(--space-2)",
                fontWeight: 600,
              }}
            >
              <input
                type="checkbox"
                data-testid="allow-pending-splits-checkbox"
                checked={allowPendingSplitsStart}
                onChange={(ev) => setAllowPendingSplitsStart(ev.target.checked)}
              />
              保留中の分割を除いて翻訳を開始する
            </label>
          </div>
        )}

        {jobStartError && (
          <div
            role="alert"
            data-testid="screen2-job-start-error"
            className="alert alert-error"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            <strong>ジョブ開始エラー:</strong> {jobStartError}
          </div>
        )}

        {/* Legend (Color + Icon + Line Style + Source Distinction) */}
        <details
          className="details-drawer details-drawer-compact"
          data-testid="block-legend"
          style={{ marginTop: "var(--space-3)" }}
        >
          <summary>凡例を表示（色・記号・線種）</summary>
          <div className="block-legend-items">
            {(
              [
                "paragraph",
                "heading",
                "isolated_formula",
                "figure",
                "table",
                "reference",
              ] as BlockKind[]
            ).map((k) => {
              const st = BLOCK_KIND_STYLES[k];
              return (
                <span
                  key={k}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "var(--space-1)",
                    padding: "2px 6px",
                    borderRadius: "var(--radius-sm)",
                    border: `2px ${st.dashArray === "none" ? "solid" : "dashed"} ${st.stroke}`,
                    backgroundColor: st.fill,
                    color: "var(--color-text-primary)",
                  }}
                >
                  <code>{st.shortIcon}</code> {st.labelJa}
                </span>
              );
            })}
            <span
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "var(--space-1)",
                padding: "2px 6px",
                borderRadius: "var(--radius-sm)",
                border: "2px dashed var(--color-danger-solid)",
                backgroundColor: "var(--color-danger-bg)",
                color: "var(--color-danger-text)",
              }}
            >
              <code>[🔒手動]</code> 手動保護領域 (Manual)
            </span>
            <span
              style={{
                display: "inline-flex",
                alignItems: "center",
                gap: "var(--space-1)",
                padding: "2px 6px",
                borderRadius: "var(--radius-sm)",
                border: "2px dotted var(--color-warning-text)",
                backgroundColor: "var(--color-warning-bg)",
                color: "var(--color-warning-text)",
              }}
            >
              <code>[⚠原文保持]</code> フォールバック (Fallback)
            </span>
          </div>
        </details>
      </div>

      {(dragNotice || saveMessage) && (
        <div
          data-testid="screen2-notice-banner"
          className="alert alert-info"
          style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
        >
          {dragNotice || saveMessage}
        </div>
      )}

      {/* Main Split View: Left = PDF + SVG Overlay, Right = Region Tools & List */}
      <div className="grid-viewer-sidebar">
        <div
          ref={scrollContainerRef}
          data-testid="pdf-viewer-scroll-container"
          tabIndex={0}
          className={
            isDraggingPan
              ? "pdf-viewer-panning"
              : isPanMode || isSpacePanning
              ? "pdf-viewer-pan-ready"
              : undefined
          }
          onMouseEnter={() => {
            isViewerHoveredRef.current = true;
          }}
          onMouseLeave={() => {
            isViewerHoveredRef.current = false;
          }}
          onMouseDown={handleViewerMouseDown}
          onClickCapture={handleViewerClickCapture}
          style={{
            overflow: "auto",
            minWidth: 0,
            backgroundColor: "var(--color-surface-subtle)",
            border: "1px solid var(--color-border-subtle)",
            padding: "var(--space-4)",
            borderRadius: "var(--radius-lg)",
            minHeight: "min(520px, 78vh)",
            maxHeight: "min(78vh, 1100px)",
          }}
        >
          <div
            ref={pageWrapperRef}
            style={{
              width: "fit-content",
              margin: "0 auto",
              padding: "56px",
              boxSizing: "content-box",
            }}
          >
          <PdfPageCanvas
            pdfBytes={pdfBytes}
            displayPageNumber={safeDisplayPage}
            pageWidthPt={pageMeta.width_pt}
            pageHeightPt={pageMeta.height_pt}
            pageRotationDeg={pageMeta.rotation_deg}
            scale={scale}
            userViewRotationDeg={userRotation}
            onViewportMouseDown={handleMouseDown}
            onViewportMouseMove={handleMouseMove}
            onViewportMouseUp={(x, y, ev) => void handleMouseUp(x, y, ev)}
          >
            {/* 1. Render detected blocks */}
            {pageBlocks.map((blk) => {
              const vp = backendToViewportBbox(
                blk.bbox,
                pageMeta.width_pt,
                pageMeta.height_pt,
                scale,
                pageMeta.rotation_deg,
                userRotation
              );
              const x = vp[0];
              const y = vp[1];
              const w = Math.max(2, vp[2] - vp[0]);
              const h = Math.max(2, vp[3] - vp[1]);
              const st = BLOCK_KIND_STYLES[blk.kind] || BLOCK_KIND_STYLES.unknown;
              const isFallback = blk.status === "fallback_original";
              const isManualOverride = blk.protection_source === "manual";
              const isSelected = selectedBlockId === blk.id;
              const isSplitChild = Boolean(blk.split_role);
              const splitTag = blk.split_role
                ? SPLIT_ROLE_LABELS[blk.split_role]?.shortTag
                : null;
              const isManualProtected =
                blk.status === "protected_skip" && isManualOverride;
              const isManualTranslatable =
                blk.status !== "protected_skip" &&
                (isManualOverride || blk.user_protection_override === "force_translate");
              const sourceBadge = isFallback
                ? "⚠Fallback"
                : splitTag
                ? splitTag
                : isManualProtected
                ? "🔒Manual"
                : blk.status === "protected_skip"
                ? "Auto保護"
                : isManualTranslatable
                ? "翻訳(手動)"
                : "翻訳対象";

              return (
                <g
                  key={blk.id}
                  data-testid={`svg-block-${blk.id}`}
                  data-block-kind={blk.kind}
                  data-protection-source={blk.protection_source}
                  data-split-role={blk.split_role || ""}
                  onClick={(ev) => {
                    ev.stopPropagation();
                    setSelectedBlockId(blk.id);
                  }}
                >
                  <rect
                    x={x}
                    y={y}
                    width={w}
                    height={h}
                    fill={
                      isFallback
                        ? "rgba(124, 66, 6, 0.16)"
                        : blk.split_role === "formula"
                        ? "rgba(115, 35, 67, 0.16)"
                        : st.fill
                    }
                    stroke={
                      isFallback
                        ? "#7C4206"
                        : blk.split_role === "formula"
                        ? "#732343"
                        : isManualProtected
                        ? "#981B1B"
                        : st.stroke
                    }
                    strokeWidth={isSelected ? 2.5 : isSplitChild ? 2 : 1.4}
                    strokeDasharray={isFallback ? "3 2" : st.dashArray}
                  />
                  <text
                    x={x + 3}
                    y={Math.max(11, y + 11)}
                    fontSize={10}
                    fontWeight={700}
                    fill="#1A1D21"
                    style={{ pointerEvents: "none" }}
                  >
                    {st.shortIcon} #{blk.reading_order + 1} ({sourceBadge})
                  </text>
                </g>
              );
            })}

            {/* 2. Render manual protection regions */}
            {pageRegions.map((reg) => {
              const vp = backendToViewportBbox(
                reg.bbox,
                pageMeta.width_pt,
                pageMeta.height_pt,
                scale,
                pageMeta.rotation_deg,
                userRotation
              );
              const x = vp[0];
              const y = vp[1];
              const w = Math.max(4, vp[2] - vp[0]);
              const h = Math.max(4, vp[3] - vp[1]);
              const modeInfo = PROTECTION_MODE_LABELS[reg.mode];
              const isSelected = selectedRegionId === reg.id;

              return (
                <g
                  key={reg.id}
                  data-testid={`svg-manual-region-${reg.id}`}
                  onClick={(ev) => {
                    ev.stopPropagation();
                    setSelectedRegionId(reg.id);
                  }}
                >
                  <rect
                    x={x}
                    y={y}
                    width={w}
                    height={h}
                    fill="rgba(152, 27, 27, 0.12)"
                    stroke={modeInfo.color}
                    strokeWidth={isSelected ? 3 : 2}
                    strokeDasharray={modeInfo.dash}
                  />
                  <text
                    x={x + 4}
                    y={Math.max(12, y + 13)}
                    fontSize={11}
                    fontWeight={700}
                    fill={modeInfo.color}
                    style={{ pointerEvents: "none" }}
                  >
                    {modeInfo.icon} ({reg.source === "manual" ? "手動指定" : "自動"})
                  </text>
                </g>
              );
            })}

            {/* 3. Pending block split warnings (not currently matched uniquely) */}
            {pageSplits
              .filter((sp) => sp.applied_status !== "applied")
              .map((sp) => {
                const vp = backendToViewportBbox(
                  sp.snapped_bbox,
                  pageMeta.width_pt,
                  pageMeta.height_pt,
                  scale,
                  pageMeta.rotation_deg,
                  userRotation
                );
                return (
                  <rect
                    key={sp.id}
                    data-testid={`svg-pending-split-${sp.id}`}
                    x={vp[0]}
                    y={vp[1]}
                    width={Math.max(4, vp[2] - vp[0])}
                    height={Math.max(4, vp[3] - vp[1])}
                    fill="rgba(124, 66, 6, 0.12)"
                    stroke="#7C4206"
                    strokeWidth={2}
                    strokeDasharray="6 3"
                  />
                );
              })}

            {/* 4. Interactive Split Preview Overlay */}
            {splitPreview &&
              splitPreview.page_index === currentPageIndex0 &&
              (splitPreview.valid ? (
                <g data-testid="svg-split-preview-group">
                  {splitPreview.parts.map((part) => {
                    const pvp = toVp(part.bbox);
                    const isFormulaPart = part.role === "formula";
                    return (
                      <g key={part.role} data-testid={`svg-split-part-${part.role}`}>
                        <rect
                          x={pvp[0]}
                          y={pvp[1]}
                          width={Math.max(4, pvp[2] - pvp[0])}
                          height={Math.max(4, pvp[3] - pvp[1])}
                          fill={
                            isFormulaPart
                              ? "rgba(115, 35, 67, 0.16)"
                              : "rgba(17, 94, 89, 0.14)"
                          }
                          stroke={isFormulaPart ? "#732343" : "#115E59"}
                          strokeWidth={2}
                          strokeDasharray={isFormulaPart ? "none" : "5 3"}
                        />
                        <text
                          x={pvp[0] + 4}
                          y={Math.max(12, pvp[1] + 12)}
                          fontSize={10}
                          fontWeight={700}
                          fill={isFormulaPart ? "#732343" : "#115E59"}
                          style={{ pointerEvents: "none" }}
                        >
                          {part.will_protect ? "🔒" : "📝"} {part.label_ja}
                        </text>
                      </g>
                    );
                  })}
                  {splitPreview.snapped_bbox &&
                    (() => {
                      const svp = toVp(splitPreview.snapped_bbox);
                      return (
                        <rect
                          data-testid="svg-split-preview-snapped"
                          x={svp[0]}
                          y={svp[1]}
                          width={Math.max(4, svp[2] - svp[0])}
                          height={Math.max(4, svp[3] - svp[1])}
                          fill="none"
                          stroke="#732343"
                          strokeWidth={2}
                          strokeDasharray="2 2"
                        />
                      );
                    })()}
                  {splitPreview.equation_number_candidate_bbox &&
                    (() => {
                      const evp = toVp(splitPreview.equation_number_candidate_bbox);
                      return (
                        <rect
                          data-testid="svg-split-preview-eqnum"
                          x={evp[0]}
                          y={evp[1]}
                          width={Math.max(4, evp[2] - evp[0])}
                          height={Math.max(4, evp[3] - evp[1])}
                          fill="rgba(124, 66, 6, 0.22)"
                          stroke="#7C4206"
                          strokeWidth={2}
                        />
                      );
                    })()}
                </g>
              ) : (
                (() => {
                  const rvp = toVp(splitPreview.requested_bbox);
                  return (
                    <rect
                      data-testid="svg-split-preview-rejected"
                      x={rvp[0]}
                      y={rvp[1]}
                      width={Math.max(4, rvp[2] - rvp[0])}
                      height={Math.max(4, rvp[3] - rvp[1])}
                      fill="rgba(152, 27, 27, 0.14)"
                      stroke="#981B1B"
                      strokeWidth={2}
                      strokeDasharray="4 2"
                    />
                  );
                })()
              ))}

            {/* 5. Active drag preview rectangle */}
            {activeDragRect && (
              <rect
                data-testid="active-drag-rect"
                x={activeDragRect[0]}
                y={activeDragRect[1]}
                width={Math.max(1, activeDragRect[2] - activeDragRect[0])}
                height={Math.max(1, activeDragRect[3] - activeDragRect[1])}
                fill={
                  dragToolMode === "split_formula"
                    ? "rgba(115, 35, 67, 0.16)"
                    : "rgba(30, 58, 95, 0.16)"
                }
                stroke={dragToolMode === "split_formula" ? "#732343" : "#1E3A5F"}
                strokeWidth={2}
                strokeDasharray="4 2"
              />
            )}
          </PdfPageCanvas>
          </div>
        </div>

        {/* Right Sidebar: Drag Mode Configuration, Manual Regions List & Block Inspector */}
        <aside className="card" style={{ alignSelf: "start" }}>
          <h3 className="card-title" style={{ fontSize: "var(--text-h3)" }}>
            保護・分割ツール
          </h3>

          <div
            data-testid="drag-tool-selector"
            style={{
              display: "flex",
              gap: "var(--space-2)",
              marginBottom: "var(--space-3)",
              flexWrap: "wrap",
            }}
          >
            <button
              type="button"
              data-testid="drag-tool-protection-btn"
              className={`btn ${
                dragToolMode === "protection_region" ? "btn-primary" : "btn-secondary"
              }`}
              onClick={() => {
                setDragToolMode("protection_region");
                setSplitActionError(null);
              }}
            >
              保護領域を追加
            </button>
            <button
              type="button"
              data-testid="drag-tool-split-btn"
              className={`btn ${
                dragToolMode === "split_formula" ? "btn-primary" : "btn-secondary"
              }`}
              onClick={() => {
                setDragToolMode("split_formula");
                setDragNotice(
                  "分離対象の数式と式番号を左のPDFページ上でドラッグしてください（保存前にプレビュー表示されます）。"
                );
              }}
            >
              数式を分離・保護
            </button>
          </div>

          {dragToolMode === "protection_region" ? (
            <>
              <p className="card-subtitle" style={{ fontSize: "var(--text-meta)" }}>
                PDF上をドラッグして保護範囲を追加します。
              </p>

              <div className="form-group">
                <label className="form-label" htmlFor="protection-mode-select">
                  保護モード
                </label>
                <select
                  id="protection-mode-select"
                  data-testid="protection-mode-select"
                  className="form-input"
                  value={newRegionMode}
                  onChange={(ev) => setNewRegionMode(ev.target.value as ProtectionMode)}
                >
                  <option value="do_not_translate">
                    🔒 翻訳しない
                  </option>
                  <option value="protect_as_formula">
                    ∑ 数式として保護
                  </option>
                  <option value="protect_as_figure">
                    ▣ 図として保護
                  </option>
                  <option value="translate_as_body">
                    ✎ 本文として翻訳
                  </option>
                </select>
              </div>

              <div className="form-group">
                <label className="form-label" htmlFor="protection-note-input">
                  メモ（任意）
                </label>
                <input
                  id="protection-note-input"
                  data-testid="protection-note-input"
                  type="text"
                  className="form-input"
                  placeholder="例: 定理1の図式・可換図"
                  value={newRegionNote}
                  onChange={(ev) => setNewRegionNote(ev.target.value)}
                />
              </div>
            </>
          ) : (
            <div data-testid="split-tool-panel">
              <p className="card-subtitle" style={{ fontSize: "var(--text-meta)" }}>
                数式をドラッグで囲むと、前後の本文と分離して原文保護できます。
              </p>

              <label
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: "var(--space-2)",
                  fontSize: "var(--text-meta)",
                  marginBottom: "var(--space-3)",
                }}
              >
                <input
                  type="checkbox"
                  data-testid="split-include-eqnum-checkbox"
                  checked={splitIncludeEqNum}
                  disabled={isPreviewLoading || isConfirmingSplit}
                  onChange={(ev) => void handleToggleSplitEqNum(ev.target.checked)}
                />
                式番号（例: (6)）を数式保護範囲へ含める
              </label>

              <div data-testid="split-preview-panel">
                {isPreviewLoading && (
                  <div className="alert alert-info" style={{ fontSize: "var(--text-meta)" }}>
                    分割候補を解析しています...
                  </div>
                )}

                {!isPreviewLoading && !splitPreview && (
                  <div className="text-meta" style={{ marginBottom: "var(--space-2)" }}>
                    PDFページ上で独立数式をドラッグして分割プレビューを生成してください。
                  </div>
                )}

                {splitPreview && splitPreview.valid && (
                  <div
                    data-testid="split-preview-valid-box"
                    className="formula-box"
                    style={{
                      borderWidth: "2px",
                      borderColor: "var(--color-formula-text)",
                      marginBottom: "var(--space-3)",
                      fontSize: "var(--text-meta)",
                    }}
                  >
                    <div
                      style={{
                        fontWeight: 700,
                        marginBottom: "var(--space-2)",
                        color: "var(--color-formula-text)",
                      }}
                    >
                      分割プレビュー（確定前）— 親ブロック: {splitPreview.parent_block_id}
                    </div>
                    {splitPreview.equation_number_text && (
                      <div
                        data-testid="split-preview-eqnum-info"
                        style={{
                          marginBottom: "var(--space-2)",
                          color: "var(--color-warning-text)",
                        }}
                      >
                        検出された式番号: <code>{splitPreview.equation_number_text}</code>{" "}
                        （{splitIncludeEqNum ? "数式保護に含む" : "除外"}）
                      </div>
                    )}
                    {splitPreview.will_invalidate_manual_edits && (
                      <div
                        data-testid="split-manual-warning"
                        className="alert alert-warning"
                        style={{
                          padding: "var(--space-2)",
                          marginBottom: "var(--space-2)",
                          fontSize: "var(--text-meta)",
                        }}
                      >
                        ⚠ 対象ブロック（{splitPreview.affected_manual_block_ids.join(", ")}）の手動修正訳文は分割確定後に無効化され、再翻訳または再編集が必要になります。
                      </div>
                    )}
                    {splitPreview.has_active_job && (
                      <div
                        className="alert alert-warning"
                        style={{
                          padding: "var(--space-2)",
                          marginBottom: "var(--space-2)",
                          fontSize: "var(--text-meta)",
                        }}
                      >
                        実行中ジョブがあるため確定時に 409 Conflict で拒否される場合があります。
                      </div>
                    )}
                    {splitPreview.warnings.map((w, idx) => (
                      <div
                        key={idx}
                        style={{
                          color: "var(--color-warning-text)",
                          marginBottom: "var(--space-1)",
                        }}
                      >
                        ※ {w}
                      </div>
                    ))}
                    <ul
                      data-testid="split-preview-parts"
                      style={{
                        listStyle: "none",
                        padding: 0,
                        margin: "var(--space-2) 0",
                        display: "flex",
                        flexDirection: "column",
                        gap: "var(--space-2)",
                      }}
                    >
                      {splitPreview.parts.map((p) => (
                        <li
                          key={p.role}
                          data-testid={`split-preview-part-${p.role}`}
                          className={p.will_protect ? "formula-box" : "subpanel"}
                          style={{ padding: "var(--space-2)" }}
                        >
                          <div
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              marginBottom: "2px",
                            }}
                          >
                            <strong>{p.label_ja}</strong>
                            <span
                              className={`badge ${
                                p.will_protect ? "badge-warning" : "badge-success"
                              }`}
                            >
                              {p.will_protect ? "原文保護" : "翻訳対象"}
                            </span>
                          </div>
                          <div
                            className={
                              p.will_protect ? "formula-part-protected" : "formula-part-translate"
                            }
                            style={{
                              display: "block",
                              wordBreak: "break-word",
                              marginTop: "var(--space-1)",
                            }}
                          >
                            {p.source_text}
                          </div>
                        </li>
                      ))}
                    </ul>
                    <div className="form-group" style={{ marginBottom: "var(--space-2)" }}>
                      <label className="form-label" htmlFor="split-note-input">
                        分割メモ（任意）
                      </label>
                      <input
                        id="split-note-input"
                        data-testid="split-note-input"
                        type="text"
                        className="form-input"
                        placeholder="例: 式(6)と直後本文の分離"
                        value={splitNote}
                        onChange={(ev) => setSplitNote(ev.target.value)}
                      />
                    </div>
                    {splitActionError && (
                      <div
                        data-testid="split-action-error"
                        className="alert alert-error"
                        style={{
                          padding: "var(--space-2)",
                          marginBottom: "var(--space-2)",
                          fontSize: "var(--text-meta)",
                        }}
                      >
                        {splitActionError}
                      </div>
                    )}
                    <div style={{ display: "flex", gap: "var(--space-2)" }}>
                      <button
                        type="button"
                        className="btn btn-primary"
                        data-testid="confirm-split-btn"
                        disabled={isConfirmingSplit}
                        onClick={() => void handleConfirmSplit()}
                      >
                        {isConfirmingSplit ? "確定・保存中..." : "分割を確定して保存"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-secondary"
                        data-testid="cancel-split-btn"
                        disabled={isConfirmingSplit}
                        onClick={() => {
                          setSplitPreview(null);
                          setSplitActionError(null);
                        }}
                      >
                        キャンセル
                      </button>
                    </div>
                  </div>
                )}

                {splitPreview && !splitPreview.valid && (
                  <div
                    data-testid="split-rejection-box"
                    className="alert alert-error"
                    style={{ fontSize: "var(--text-meta)", marginBottom: "var(--space-3)" }}
                  >
                    <div style={{ fontWeight: 700, marginBottom: "var(--space-1)" }}>
                      分割できません（{splitPreview.rejection_code || "REJECTED"}）
                    </div>
                    <div>{splitPreview.rejection_reason}</div>
                    {splitPreview.retry_guidance && (
                      <div
                        style={{
                          marginTop: "var(--space-1)",
                          color: "var(--color-danger-text)",
                        }}
                      >
                        <strong>対処方法:</strong> {splitPreview.retry_guidance}
                      </div>
                    )}
                    <button
                      type="button"
                      className="btn btn-secondary"
                      style={{ marginTop: "var(--space-2)" }}
                      onClick={() => setSplitPreview(null)}
                    >
                      閉じる
                    </button>
                  </div>
                )}

                {!splitPreview && splitActionError && (
                  <div
                    data-testid="split-action-error"
                    className="alert alert-error"
                    style={{ fontSize: "var(--text-meta)", marginBottom: "var(--space-3)" }}
                  >
                    {splitActionError}
                  </div>
                )}
              </div>
            </div>
          )}

          <hr
            style={{
              border: "none",
              borderTop: "1px solid var(--color-border-subtle)",
              margin: "var(--space-4) 0",
            }}
          />

          <h4 style={{ margin: "0 0 var(--space-2) 0", fontSize: "var(--text-ui)" }}>
            このページの分割指定 ({pageSplits.length}件)
            {syncStatus === "error" && (
              <span className="badge badge-error" style={{ marginLeft: "var(--space-2)" }}>
                古い表示の可能性
              </span>
            )}
          </h4>
          {pageSplits.length === 0 ? (
            <div className="text-meta" style={{ marginBottom: "var(--space-3)" }}>
              分割指定はありません。
            </div>
          ) : (
            <ul
              data-testid="block-split-list"
              style={{
                listStyle: "none",
                padding: 0,
                margin: "0 0 var(--space-4) 0",
                display: "flex",
                flexDirection: "column",
                gap: "var(--space-2)",
              }}
            >
              {pageSplits.map((sp) => {
                const stInfo =
                  SPLIT_STATUS_LABELS[sp.applied_status] || SPLIT_STATUS_LABELS.applied;
                return (
                  <li
                    key={sp.id}
                    data-testid={`split-item-${sp.id}`}
                    className={
                      sp.applied_status === "applied" ? "formula-box" : "alert alert-warning"
                    }
                    style={{
                      padding: "var(--space-2)",
                      fontSize: "var(--text-meta)",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        gap: "var(--space-2)",
                      }}
                    >
                      <span
                        className={`badge ${stInfo.badgeClass}`}
                        data-testid={`split-status-${sp.id}`}
                      >
                        {stInfo.labelJa}
                      </span>
                      {onDeleteBlockSplit && (
                        <button
                          type="button"
                          className="btn btn-danger-sm"
                          data-testid={`delete-split-${sp.id}`}
                          onClick={() => void onDeleteBlockSplit(sp.id)}
                        >
                          削除
                        </button>
                      )}
                    </div>
                    <div
                      className="text-mono"
                      style={{ marginTop: "var(--space-1)", color: "var(--color-text-primary)" }}
                    >
                      親: {sp.parent_block_id || "-"} / snapped: [
                      {sp.snapped_bbox.map((v) => v.toFixed(1)).join(", ")}] pt
                    </div>
                    {sp.status_reason && (
                      <div
                        data-testid={`split-status-reason-${sp.id}`}
                        style={{ color: "var(--color-warning-text)", marginTop: "var(--space-1)" }}
                      >
                        理由: {sp.status_reason}
                      </div>
                    )}
                    {sp.parent_source_preview && (
                      <div
                        style={{ color: "var(--color-text-secondary)", marginTop: "var(--space-1)" }}
                      >
                        {sp.parent_source_preview}
                      </div>
                    )}
                    {sp.note && (
                      <div style={{ color: "var(--color-text-secondary)", marginTop: "2px" }}>
                        備考: {sp.note}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}

          <hr
            style={{
              border: "none",
              borderTop: "1px solid var(--color-border-subtle)",
              margin: "var(--space-4) 0",
            }}
          />

          <h4 style={{ margin: "0 0 var(--space-2) 0", fontSize: "var(--text-ui)" }}>
            このページの手動保護領域 ({pageRegions.length}件)
          </h4>
          {pageRegions.length === 0 ? (
            <div className="text-meta" style={{ marginBottom: "var(--space-3)" }}>
              まだありません（PDF上をドラッグして追加）。
            </div>
          ) : (
            <ul
              data-testid="manual-region-list"
              style={{
                listStyle: "none",
                padding: 0,
                margin: "0 0 var(--space-4) 0",
                display: "flex",
                flexDirection: "column",
                gap: "var(--space-2)",
              }}
            >
              {pageRegions.map((reg) => {
                const modeInfo = PROTECTION_MODE_LABELS[reg.mode];
                return (
                  <li
                    key={reg.id}
                    data-testid={`region-item-${reg.id}`}
                    className={`selectable-item${selectedRegionId === reg.id ? " is-selected" : ""}`}
                    style={{
                      padding: "var(--space-2)",
                      fontSize: "var(--text-meta)",
                    }}
                    onClick={() => setSelectedRegionId(reg.id)}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                      }}
                    >
                      <strong style={{ color: modeInfo.color }}>{modeInfo.icon}</strong>
                      <button
                        type="button"
                        className="btn btn-danger-sm"
                        data-testid={`delete-region-${reg.id}`}
                        onClick={(ev) => {
                          ev.stopPropagation();
                          void onDeleteProtectionRegion(reg.id);
                        }}
                      >
                        削除
                      </button>
                    </div>
                    <div className="text-mono" style={{ marginTop: "var(--space-1)" }}>
                      pt: [{reg.bbox.map((v) => v.toFixed(1)).join(", ")}]
                    </div>
                    {reg.note && <div className="text-meta">備考: {reg.note}</div>}
                  </li>
                );
              })}
            </ul>
          )}

          <hr
            style={{
              border: "none",
              borderTop: "1px solid var(--color-border-subtle)",
              margin: "var(--space-4) 0",
            }}
          />

          <h4 style={{ margin: "0 0 var(--space-2) 0", fontSize: "var(--text-ui)" }}>
            検出ブロック一覧 (Page {safeDisplayPage}: {pageBlocks.length}件)
            {syncStatus === "error" && (
              <span className="badge badge-error" style={{ marginLeft: "var(--space-2)" }}>
                古い表示の可能性
              </span>
            )}
          </h4>
          <div style={{ maxHeight: "260px", overflowY: "auto" }}>
            {pageBlocks.map((b) => {
              const st = BLOCK_KIND_STYLES[b.kind] || BLOCK_KIND_STYLES.unknown;
              return (
                <div
                  key={b.id}
                  data-testid={`block-list-item-${b.id}`}
                  className={`selectable-item${selectedBlockId === b.id ? " is-selected" : ""}`}
                  onClick={() => setSelectedBlockId(b.id)}
                  style={{
                    padding: "var(--space-2)",
                    marginBottom: "var(--space-2)",
                    fontSize: "var(--text-meta)",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span>
                      <strong>
                        {st.shortIcon} {st.labelJa}
                      </strong>{" "}
                      (#{b.reading_order + 1})
                    </span>
                    <span
                      className={`badge ${
                        b.status === "fallback_original" ? "badge-error" : "badge-neutral"
                      }`}
                      data-testid={`block-status-badge-${b.id}`}
                    >
                      {b.status === "fallback_original"
                        ? `⚠ 原文保持フォールバック${
                            b.warnings && b.warnings.length > 0
                              ? ` (${b.warnings.join(", ")})`
                              : ""
                          }`
                        : b.split_role === "formula"
                        ? "✂ 分割数式・原文保護"
                        : b.status === "protected_skip"
                        ? b.protection_source === "manual"
                          ? "🔒手動保護"
                          : b.protection_reason || "自動保護"
                        : b.protection_source === "manual" ||
                          b.user_protection_override === "force_translate"
                        ? b.protection_reason || "翻訳対象（手動指定）"
                        : "翻訳対象"}
                    </span>
                  </div>
                  {(b.split_role || b.needs_retranslation) && (
                    <div
                      style={{
                        display: "flex",
                        gap: "var(--space-1)",
                        flexWrap: "wrap",
                        marginTop: "var(--space-1)",
                      }}
                    >
                      {b.split_role && (
                        <span
                          className="badge badge-info"
                          data-testid={`block-split-role-${b.id}`}
                        >
                          {SPLIT_ROLE_LABELS[b.split_role]?.labelJa || b.split_role}
                        </span>
                      )}
                      {b.needs_retranslation && (
                        <span
                          className="badge badge-warning"
                          data-testid={`block-needs-retranslation-${b.id}`}
                        >
                          ⚠ 要再翻訳
                        </span>
                      )}
                    </div>
                  )}
                  {(b.user_protection_override ||
                    b.protection_confidence === "review_candidate") && (
                    <div
                      style={{
                        marginTop: "var(--space-1)",
                        color: "var(--color-warning-text)",
                      }}
                    >
                      {b.user_protection_override === "force_translate" && "利用者指定：翻訳対象"}
                      {b.user_protection_override === "force_protect" && "利用者指定：非翻訳"}
                      {!b.user_protection_override && "要確認候補"}
                    </div>
                  )}
                  {b.split_role === "formula" ? (
                    <div
                      data-testid={`split-formula-immutable-note-${b.id}`}
                      style={{
                        marginTop: "var(--space-1)",
                        fontSize: "var(--text-meta)",
                        color: "var(--color-formula-text)",
                      }}
                    >
                      数式保護に固定中（解除は上の「分割指定」を削除）。
                    </div>
                  ) : (
                    onSetBlockOverride && (
                      <div style={{ display: "flex", gap: "var(--space-1)", marginTop: "var(--space-1)" }}>
                        {b.status === "protected_skip" ? (
                          <button
                            type="button"
                            className="btn btn-secondary"
                            data-testid={`override-translate-${b.id}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              void onSetBlockOverride(b.id, "force_translate");
                            }}
                          >
                            翻訳対象にする
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="btn btn-secondary"
                            data-testid={`override-protect-${b.id}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              void onSetBlockOverride(b.id, "force_protect");
                            }}
                          >
                            非翻訳にする
                          </button>
                        )}
                        {b.user_protection_override && (
                          <button
                            type="button"
                            className="btn btn-secondary"
                            data-testid={`override-reset-${b.id}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              void onSetBlockOverride(b.id, null);
                            }}
                          >
                            自動判定に戻す
                          </button>
                        )}
                      </div>
                    )
                  )}
                  <div
                    style={{
                      color: "var(--color-text-secondary)",
                      marginTop: "var(--space-1)",
                      whiteSpace: "nowrap",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                    }}
                  >
                    {b.source_text}
                  </div>
                </div>
              );
            })}
          </div>
        </aside>
      </div>
    </div>
  );
};
