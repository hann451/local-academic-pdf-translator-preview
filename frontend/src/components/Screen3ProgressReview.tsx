/**
 * Screen 3: 13-Stage Job Progress, Side-by-Side Review, Separated Manual Edit & Zero-LLM Retypeset (Section 7).
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  PIPELINE_STAGES_13,
  type ArtifactSaveResult,
  type ArtifactType,
  type Block,
  type Document,
  type ExportArtifact,
  type Job,
  type JobState,
  type ValidationIssue,
} from "../types/api";
import { buildSuggestedArtifactFilename } from "../utils/artifactFilename";
import { backendToViewportBbox } from "../utils/coordinates";
import {
  etaGranularityMinutes,
  formatEtaRangeJa,
  stepEtaTrack,
  type EtaTrackState,
  type EtaView,
} from "../utils/eta";
import {
  computeDisplayPercent,
  formatClockHm,
  formatEstimatedCompletionTime,
  formatJobStateBadgeText,
  getCompletionDisplay,
} from "../utils/jobStatusText";
import { validateManualEditClientSide } from "../utils/manualEditValidator";
import { displayPageToIndex0 } from "../utils/pageRange";
import { ButtonSpinner, useTransientSuccess } from "../utils/useActionButtonState";
import { PdfPageCanvas } from "./PdfPageCanvas";

export interface Screen3Props {
  document: Document;
  originalPdfBytes: Uint8Array | null;
  translatedPdfBytes: Uint8Array | null;
  job: Job;
  blocks: Block[];
  issues: ValidationIssue[];
  artifacts: ExportArtifact[];
  isLoadingArtifacts?: boolean;
  isCanceling: boolean;
  isResuming: boolean;
  isRetypesetting: boolean;
  isRetranslatingBlock: boolean;
  jobActionError?: string | null;
  isPollDisconnected?: boolean;
  lastPollUpdatedAtMs?: number | null;
  retypesetMessage: string | null;
  retypesetError: string | null;
  onCancelJob: () => Promise<void>;
  onResumeJob: () => Promise<void>;
  onSaveManualEdit: (
    blockId: string,
    manualText: string | null,
    expectedEditRevision?: number
  ) => Promise<Block>;
  onRetranslateBlock: (blockId: string) => Promise<void>;
  onRetypesetJob: (allowValidationWarnings: boolean) => Promise<boolean | void>;
  onDownloadArtifact: (
    artifactType: ArtifactType,
    fallbackName: string,
    options?: { chooseLocation?: boolean }
  ) => Promise<ArtifactSaveResult | void>;
  onDirtyStateChange?: (isDirty: boolean) => void;
}

const STAGE_ORDER_INDEX: Record<JobState, number> = {
  created: 0,
  preflight: 1,
  parsing: 2,
  awaiting_review: 2,
  translating: 3,
  validating: 4,
  typesetting: 5,
  completed: 6,
  completed_with_warnings: 6,
  failed: -1,
  canceled: -1,
  interrupted: -1,
};

function getArtifactEmptyStateCopy(jobState: JobState): {
  title: string;
  reason: string;
  action: string;
} {
  switch (jobState) {
    case "created":
    case "preflight":
    case "parsing":
    case "translating":
    case "validating":
    case "typesetting":
      return {
        title: "翻訳・組版処理の実行中です",
        reason:
          "完了済みの出力成果物はまだありません。処理が完了するとダウンロードカードが表示されます。",
        action:
          "次の操作: 上の進行状況バーを確認しながら、完了までこのままお待ちください。",
      };
    case "awaiting_review":
      return {
        title: "保護範囲の確認待ちで停止しています",
        reason:
          "翻訳とPDF組版がまだ開始されていないため、出力成果物は生成されていません。",
        action:
          "次の操作: 内容を確認後、上部の「中断箇所からジョブを再開 (Resume)」を押してください。",
      };
    case "canceled":
      return {
        title: "翻訳が安全停止されました",
        reason:
          "PDF出力の完了前に停止されたため、出力成果物はまだ作成されていません。",
        action:
          "次の操作: 続きから出力を作成する場合は、上部の「中断箇所からジョブを再開 (Resume)」を押してください。",
      };
    case "interrupted":
      return {
        title: "処理が中断されています",
        reason:
          "中断前にPDF組版まで到達していないため、出力成果物はまだありません。",
        action:
          "次の操作: 上部の案内を確認し、準備が整ったら「中断箇所からジョブを再開 (Resume)」を押してください。",
      };
    case "failed":
      return {
        title: "エラーにより処理が停止しました",
        reason:
          "エラー発生によりPDF組版が完了しなかったため、出力成果物は生成されていません。",
        action:
          "次の操作: 上部のエラー内容と画面4の診断を確認し、再開または画面1から再実行してください。",
      };
    case "completed":
    case "completed_with_warnings":
      return {
        title: "表示できる出力成果物がありません",
        reason:
          "ジョブは完了していますが、出力対象のPDFまたは検証レポートが見つかりませんでした。",
        action:
          "次の操作: 上部の「PDFを再組版」を実行して成果物を再生成するか、画面1の出力設定を確認してください。",
      };
  }
}

function getStageStatus(
  stagePhase: JobState,
  currentJobState: JobState
): "done" | "active" | "pending" {
  if (
    currentJobState === "completed" ||
    currentJobState === "completed_with_warnings"
  ) {
    return "done";
  }
  const curIdx = STAGE_ORDER_INDEX[currentJobState] ?? 0;
  const stIdx = STAGE_ORDER_INDEX[stagePhase] ?? 0;
  if (curIdx > stIdx) return "done";
  if (curIdx === stIdx && curIdx > 0) return "active";
  return "pending";
}

function formatDurationJa(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) {
    return "-";
  }
  const rounded = Math.max(0, Math.round(seconds));
  const h = Math.floor(rounded / 3600);
  const m = Math.floor((rounded % 3600) / 60);
  const s = rounded % 60;
  if (h > 0) {
    return `${h}時間 ${String(m).padStart(2, "0")}分`;
  }
  if (m > 0) {
    return `${m}分 ${String(s).padStart(2, "0")}秒`;
  }
  return `${s}秒`;
}

function getMilestoneStepStatus(
  stepIdx: number,
  jobState: JobState
): "done" | "active" | "pending" {
  if (jobState === "completed" || jobState === "completed_with_warnings") {
    return "done";
  }
  const map: Record<JobState, number> = {
    created: 0,
    preflight: 0,
    parsing: 0,
    awaiting_review: 0,
    translating: 1,
    validating: 1,
    typesetting: 2,
    completed: 3,
    completed_with_warnings: 3,
    failed: -1,
    canceled: -1,
    interrupted: -1,
  };
  const activeIdx = map[jobState] ?? 0;
  if (activeIdx < 0) return "pending";
  if (stepIdx < activeIdx) return "done";
  if (stepIdx === activeIdx) return "active";
  return "pending";
}

function isInferenceConnectionError(job: Job): boolean {
  const combined = `${job.error_message ?? ""} ${job.current_stage ?? ""}`;
  return (
    combined.includes("推論サーバー接続中断") ||
    combined.includes("推論サーバ接続中断") ||
    combined.includes("推論サーバー切断") ||
    combined.includes("推論サーバ切断") ||
    combined.includes("TranslationConnectionError") ||
    /Failed to communicate with llama-server/i.test(combined) ||
    /llama-server returned empty choices/i.test(combined) ||
    /Connection refused|ConnectError|TimeoutException|NetworkError/i.test(combined)
  );
}

function sanitizeJobErrorMessage(rawMessage: string | null | undefined, fallbackStage: string): string {
  const base = (rawMessage && rawMessage.trim().length > 0 ? rawMessage : fallbackStage).trim();
  if (!base) {
    return "エラーが発生しました（詳細は診断情報を確認してください）。";
  }
  let safe = base.replace(/\r?\n+/g, " ");
  // Mask header / bearer / query tokens or API keys if present
  safe = safe.replace(
    /(X-PaperBridge-Token|Authorization|Bearer|api[_-]?key|token)\s*[:=]\s*[^\s,;'"&]+/gi,
    "$1=[REDACTED]"
  );
  safe = safe.replace(/([?&](?:token|key|auth|secret)=)[^&\s'"]+/gi, "$1[REDACTED]");
  // Mask PFML3 prompt tags or JSON prompt/text fields if accidentally echoed in an exception
  safe = safe.replace(/<\|plamo:[\s\S]*$/i, "[プロンプト・本文情報を省略]");
  safe = safe.replace(
    /("(?:prompt|source_text|translated_text|manual_translation_text|raw_output|text)"\s*:\s*")[^"]*(")/gi,
    "$1[REDACTED]$2"
  );
  // Mask local Windows user directory paths
  safe = safe.replace(/[A-Za-z]:\\Users\\[^\\\s"']+/g, "C:\\Users\\[USER]");
  safe = safe.replace(/\/Users\/[^/\s"']+/g, "/Users/[USER]");
  if (safe.length > 240) {
    safe = `${safe.slice(0, 240)}...（省略）`;
  }
  return safe;
}

function derivePlainActivityLine(job: Job): string {
  const totalPages = Math.max(0, job.total_pages || 0);
  const activePage =
    typeof job.current_page === "number" && job.current_page > 0
      ? Math.min(job.current_page, totalPages || job.current_page)
      : totalPages > 0
      ? Math.min(job.processed_pages + 1, totalPages)
      : null;
  const pageLabel =
    totalPages > 0 && activePage !== null ? `${activePage} / ${totalPages} ページ目` : null;

  switch (job.state) {
    case "created":
    case "preflight":
      return "PDFファイルを確認して翻訳の準備をしています...";
    case "parsing":
      return pageLabel
        ? `${pageLabel}のレイアウトと数式を解析しています...`
        : "PDFのレイアウトと数式を解析しています...";
    case "awaiting_review":
      return "保護範囲の確認待ちです。準備ができたら再開してください。";
    case "translating":
      if (pageLabel && job.total_blocks > 0) {
        return `${pageLabel}を翻訳しています（${job.processed_blocks} / ${job.total_blocks} ブロック完了）`;
      }
      if (pageLabel) {
        return `${pageLabel}を翻訳しています...`;
      }
      return "本文を翻訳しています...";
    case "validating":
      return "訳文と数式・記号の保護状態を確認しています...";
    case "typesetting":
      return pageLabel
        ? `${pageLabel}の日本語PDFを組版・出力しています...`
        : "日本語PDFを組版・出力しています...";
    case "completed":
    case "completed_with_warnings": {
      const base =
        totalPages > 0
          ? `全 ${totalPages} ページの翻訳とPDF作成が完了しました。`
          : "翻訳とPDF作成が完了しました。";
      const completionDisplay = getCompletionDisplay(job);
      if (completionDisplay.tier !== "plain") {
        return `${base.replace(/。$/, "")}（${completionDisplay.fallbackCount}か所は原文のままです）。`;
      }
      return base;
    }
    case "canceled":
      return "安全停止により翻訳を停止しました。続きから再開できます。";
    case "interrupted":
      return job.recovered_from_state
        ? "アプリの再起動で処理が止まりました。「再開」で続きから処理できます。"
        : "処理が中断されました。問題を確認のうえ再開できます。";
    case "failed":
      return "エラーにより停止しました。下のエラー内容を確認してください。";
    default:
      return job.current_stage || "処理を進めています...";
  }
}

function useEtaView(
  job: Job,
  isRunning: boolean,
  isPollDisconnected: boolean,
  nowMs: number
): EtaView | null {
  const stateRef = useRef<EtaTrackState | null>(null);

  if (!isRunning) {
    stateRef.current = null;
    return null;
  }

  const key = `${job.updated_at}|${job.estimated_remaining_seconds}`;
  const { state, view } = stepEtaTrack(
    stateRef.current,
    job.id,
    {
      pointSec: job.estimated_remaining_seconds,
      lowSec: job.eta_low_seconds,
      highSec: job.eta_high_seconds,
      key,
    },
    nowMs,
    isPollDisconnected
  );
  stateRef.current = state;
  return view;
}

export const Screen3ProgressReview: React.FC<Screen3Props> = ({
  document,
  originalPdfBytes,
  translatedPdfBytes,
  job,
  blocks,
  issues,
  artifacts,
  isLoadingArtifacts = false,
  isCanceling,
  isResuming,
  isRetypesetting,
  isRetranslatingBlock,
  jobActionError = null,
  isPollDisconnected = false,
  lastPollUpdatedAtMs = null,
  retypesetMessage,
  retypesetError,
  onCancelJob,
  onResumeJob,
  onSaveManualEdit,
  onRetranslateBlock,
  onRetypesetJob,
  onDownloadArtifact,
  onDirtyStateChange,
}) => {
  const [displayPage, setDisplayPage] = useState<number>(1);
  const [selectedBlockId, setSelectedBlockId] = useState<string | null>(
    blocks[0]?.id || null
  );
  const [draftManualText, setDraftManualText] = useState<string>("");
  const [isDirty, setIsDirty] = useState<boolean>(false);
  const [pendingSwitchTarget, setPendingSwitchTarget] = useState<{
    page: number;
    blockId: string | null;
  } | null>(null);
  const [saveFeedback, setSaveFeedback] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [isSavingBlock, setIsSavingBlock] = useState<boolean>(false);
  const [strictRetypesetGate, setStrictRetypesetGate] = useState<boolean>(false);
  const [downloadFeedback, setDownloadFeedback] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);
  const saveManualLockRef = useRef<boolean>(false);
  const retypesetLockRef = useRef<boolean>(false);
  const manualSaveSuccess = useTransientSuccess(1800);
  const retypesetSuccess = useTransientSuccess(1800);
  const isJobRunning = [
    "created",
    "preflight",
    "parsing",
    "translating",
    "validating",
    "typesetting",
  ].includes(job.state);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const prevRunningRef = useRef<boolean>(isJobRunning);

  useEffect(() => {
    if (!isJobRunning) {
      prevRunningRef.current = false;
      return;
    }
    if (!prevRunningRef.current) {
      prevRunningRef.current = true;
      setNowMs(Date.now());
    }
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [isJobRunning]);

  const totalPages = Math.max(1, document.page_count);
  const safeDisplayPage = Math.max(1, Math.min(totalPages, displayPage));
  const currentPageIndex0 = displayPageToIndex0(safeDisplayPage, totalPages);

  const pageBlocks = useMemo(
    () => blocks.filter((b) => b.page_index === currentPageIndex0),
    [blocks, currentPageIndex0]
  );

  const selectedBlock = useMemo(
    () => blocks.find((b) => b.id === selectedBlockId) || pageBlocks[0] || null,
    [blocks, selectedBlockId, pageBlocks]
  );

  // Sync draft editor text when selectedBlock changes (and not dirty)
  useEffect(() => {
    if (!selectedBlock) {
      setDraftManualText("");
      setIsDirty(false);
      onDirtyStateChange?.(false);
      return;
    }
    const initialDraft =
      selectedBlock.manual_translation_text ??
      selectedBlock.translation_text ??
      "";
    setDraftManualText(initialDraft);
    setIsDirty(false);
    onDirtyStateChange?.(false);
    setSaveFeedback(null);
    setSaveError(null);
  }, [selectedBlock?.id, selectedBlock?.edit_revision]);

  // Warn on browser unload when manual edit has unsaved changes
  useEffect(() => {
    if (!isDirty) return;
    const handler = (ev: BeforeUnloadEvent) => {
      ev.preventDefault();
      ev.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [isDirty]);

  const requestSelectPageAndBlock = (targetDisplayPage: number, targetBlockId: string | null) => {
    if (isDirty && targetBlockId !== selectedBlock?.id) {
      setPendingSwitchTarget({ page: targetDisplayPage, blockId: targetBlockId });
      return;
    }
    setDisplayPage(targetDisplayPage);
    if (targetBlockId) {
      setSelectedBlockId(targetBlockId);
    }
  };

  const confirmDiscardAndSwitch = () => {
    if (!pendingSwitchTarget) return;
    setIsDirty(false);
    onDirtyStateChange?.(false);
    setDisplayPage(pendingSwitchTarget.page);
    if (pendingSwitchTarget.blockId) {
      setSelectedBlockId(pendingSwitchTarget.blockId);
    }
    setPendingSwitchTarget(null);
  };

  const liveValidation = useMemo(() => {
    if (!selectedBlock || !isDirty) return { errors: [], warnings: [] };
    return validateManualEditClientSide(selectedBlock, draftManualText);
  }, [selectedBlock, isDirty, draftManualText]);

  const handleSaveManual = async () => {
    if (!selectedBlock || saveManualLockRef.current || isSavingBlock) return;
    saveManualLockRef.current = true;
    setIsSavingBlock(true);
    setSaveFeedback(null);
    setSaveError(null);
    manualSaveSuccess.resetSuccess();
    try {
      const updated = await onSaveManualEdit(
        selectedBlock.id,
        draftManualText,
        selectedBlock.edit_revision
      );
      setIsDirty(false);
      onDirtyStateChange?.(false);
      setSaveFeedback(
        `ブロック #${updated.reading_order + 1} の手動修正を保存しました (edit_revision=${updated.edit_revision})。AI訳 (translation_text) は上書きせずそのまま保持されています。`
      );
      manualSaveSuccess.triggerSuccess();
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : String(err));
    } finally {
      saveManualLockRef.current = false;
      setIsSavingBlock(false);
    }
  };

  const handleRevertToAiTranslation = async () => {
    if (!selectedBlock || saveManualLockRef.current || isSavingBlock) return;
    saveManualLockRef.current = true;
    setIsSavingBlock(true);
    setSaveFeedback(null);
    setSaveError(null);
    try {
      const updated = await onSaveManualEdit(
        selectedBlock.id,
        null,
        selectedBlock.edit_revision
      );
      setDraftManualText(updated.translation_text || "");
      setIsDirty(false);
      onDirtyStateChange?.(false);
      manualSaveSuccess.resetSuccess();
      setSaveFeedback("手動修正を解除し、モデル出力訳文 (translation_text) に戻しました。");
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : String(err));
    } finally {
      saveManualLockRef.current = false;
      setIsSavingBlock(false);
    }
  };

  const handleRetypesetClick = async () => {
    if (retypesetLockRef.current || isRetypesetting || isJobRunning) return;
    retypesetLockRef.current = true;
    retypesetSuccess.resetSuccess();
    try {
      const ok = await onRetypesetJob(!strictRetypesetGate);
      if (ok !== false) {
        retypesetSuccess.triggerSuccess();
      }
    } catch {
      // Do not display success morph if retypeset throws
    } finally {
      retypesetLockRef.current = false;
    }
  };

  const isCancelRequestedWaiting = job.cancel_requested && job.state !== "canceled";
  const isCancelCompleted = job.state === "canceled";
  const canResume =
    job.state === "interrupted" ||
    job.state === "canceled" ||
    job.state === "awaiting_review" ||
    job.state === "failed";

  const isCompleted =
    job.state === "completed" || job.state === "completed_with_warnings";
  const completionDisplay = getCompletionDisplay(job);
  const completionFallbackPercent = Math.round(completionDisplay.ratio * 100);
  const completionChipText =
    completionDisplay.tier === "attention"
      ? `原文のまま ${completionDisplay.fallbackCount}か所（${completionFallbackPercent}%）`
      : `原文のまま ${completionDisplay.fallbackCount}か所`;
  const displayPercent = computeDisplayPercent(job);
  const startIso = job.started_at || job.created_at;
  const startMs = Date.parse(startIso);
  const endMs =
    job.completed_at && !isJobRunning ? Date.parse(job.completed_at) : nowMs;
  const elapsedSeconds =
    Number.isFinite(startMs) && Number.isFinite(endMs)
      ? Math.max(0, (endMs - startMs) / 1000)
      : null;
  const isPriorUnmeasured =
    isJobRunning &&
    !job.is_mock_run &&
    !job.config.only_roundtrip_preservation &&
    job.eta_basis === "prior";
  const etaView = useEtaView(
    job,
    isJobRunning && !isPriorUnmeasured,
    isPollDisconnected,
    nowMs
  );
  const etaText =
    job.state === "completed" || job.state === "completed_with_warnings"
      ? "完了"
      : isPriorUnmeasured
      ? "初回速度を計測中..."
      : isJobRunning
      ? etaView !== null
        ? formatEtaRangeJa(etaView.lowSec, etaView.highSec)
        : "計算中..."
      : job.state === "canceled"
      ? "停止済み"
      : "中断中";
  const activityLine = derivePlainActivityLine(job);
  const estimatedCompletionText =
    isJobRunning && !isPollDisconnected && etaView !== null
      ? formatEstimatedCompletionTime(
          etaView.pointSec,
          nowMs,
          etaGranularityMinutes(etaView.highSec)
        )
      : null;
  const parsedJobUpdatedAt = Date.parse(job.updated_at);
  const lastUpdatedHm = formatClockHm(
    lastPollUpdatedAtMs ??
      (Number.isFinite(parsedJobUpdatedAt) ? parsedJobUpdatedAt : null)
  );

  const pageMeta = document.pages.find((p) => p.page_index === currentPageIndex0) || {
    width_pt: 595,
    height_pt: 842,
    rotation_deg: 0 as const,
  };

  return (
    <div className="screen-container" data-testid="screen3-progress-review">
      {/* Unsaved Changes Confirmation Banner */}
      {pendingSwitchTarget && (
        <div
          role="alert"
          data-testid="unsaved-leave-warning"
          className="alert alert-warning"
          style={{
            marginBottom: "var(--space-4)",
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            flexWrap: "wrap",
            gap: "var(--space-3)",
          }}
        >
          <div>
            <strong>未保存の手動修正があります:</strong>{" "}
            保存せずに別のブロックまたはページへ移動すると編集中の内容が破棄されます。移動しますか？
          </div>
          <div style={{ display: "flex", gap: "var(--space-2)" }}>
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="cancel-switch-btn"
              onClick={() => setPendingSwitchTarget(null)}
            >
              編集を続ける
            </button>
            <button
              type="button"
              className="btn btn-danger-sm"
              data-testid="confirm-discard-switch-btn"
              onClick={confirmDiscardAndSwitch}
            >
              未保存の変更を破棄して移動
            </button>
          </div>
        </div>
      )}

      {/* Top Panel: Hero Progress Card, 4-Step Stepper & Job Control */}
      <section className={`hero-progress-card${isCompleted ? " is-completed" : ""}`}>
        {/* Top Title + Badges Row */}
        <div className="hero-top-row">
          <h2 className="card-title" style={{ margin: 0, paddingBottom: 0, borderBottom: "none" }}>
            翻訳の進行状況
          </h2>
          <div className="hero-badge-group">
            <span
              data-testid="job-state-badge"
              className={`badge ${
                job.state === "completed" ||
                job.state === "completed_with_warnings"
                  ? "badge-success"
                  : job.state === "interrupted" ||
                    job.state === "awaiting_review"
                  ? "badge-warning"
                  : job.state === "failed"
                  ? "badge-error"
                  : job.state === "canceled"
                  ? "badge-neutral"
                  : "badge-info"
              }`}
            >
              {formatJobStateBadgeText(job)}
            </span>

            {completionDisplay.tier !== "plain" && (
              <span
                data-testid="completion-fallback-chip"
                className={`badge ${
                  completionDisplay.tier === "attention"
                    ? "badge-warning"
                    : "badge-neutral"
                }`}
                aria-label={completionChipText}
              >
                {completionChipText}
              </span>
            )}

            <span
              data-testid="job-engine-mode-badge"
              className={`badge ${job.is_mock_run ? "badge-warning" : "badge-success"}`}
            >
              {job.is_mock_run
                ? "[MOCK 疑似翻訳]"
                : `[実機 ${
                    job.execution_provenance?.model_display_name ||
                    (job.config.model_name === "plamo-3-translate-0.8b-Q4_K_M"
                      ? "PLaMo 3 Translate 0.8B"
                      : job.config.model_name === "plamo-3-translate-2b-Q4_K_M"
                      ? "PLaMo 3 Translate 2B"
                      : job.config.model_name)
                  }]`}
            </span>

            {job.outputs_stale && (
              <span data-testid="job-stale-badge" className="badge badge-warning">
                ⚠ 成果物未同期（要再翻訳・再組版）
              </span>
            )}

            {isCancelRequestedWaiting && (
              <span
                data-testid="cancel-requested-badge"
                className="badge badge-warning"
              >
                ⏳ 停止要求中（安全区切り待機中）
              </span>
            )}
            {isCancelCompleted && (
              <span
                data-testid="cancel-completed-badge"
                className="badge badge-error"
              >
                ⏹ 停止完了（キャンセル済み）
              </span>
            )}
          </div>
        </div>

        {/* Primary KPI Strip: Remaining Time (Hero #1) + Percent (Hero #2) + Actions */}
        <div className="hero-progress-header">
          <div className="hero-kpi-pair">
            <div className="hero-eta-block" data-testid="job-eta">
              <span className="hero-kpi-label">
                {isCompleted
                  ? "ステータス"
                  : isPriorUnmeasured || !isJobRunning
                  ? "残り時間の目安"
                  : isPollDisconnected
                  ? "残り時間の目安（最終値）"
                  : job.eta_basis === "prior"
                  ? "残り時間の目安（計測前の概算）"
                  : job.eta_basis === "history"
                  ? "残り時間の目安（過去実績ベースの概算）"
                  : "残り時間の目安"}
              </span>
              <strong className={`hero-eta-value${isCompleted ? " is-done" : ""}`}>
                {etaText}
              </strong>
            </div>

            {estimatedCompletionText && (
              <div className="hero-completion-block" data-testid="job-completion-time">
                <span className="hero-kpi-label">完了予定時刻</span>
                <div className="hero-completion-value">{estimatedCompletionText}</div>
              </div>
            )}

            <span className="hero-kpi-divider" aria-hidden="true" />

            <div className="hero-percent-block">
              <span className="hero-kpi-label">
                {isPollDisconnected ? "進捗（最終値）" : "進捗"}
              </span>
              <div className="hero-percent" data-testid="job-progress-percent">
                {displayPercent}%
              </div>
            </div>
          </div>

          <div className="hero-action-group">
            {isJobRunning && (
              <button
                type="button"
                className="btn btn-danger-sm"
                data-testid="cancel-job-btn"
                disabled={isCanceling || job.cancel_requested}
                aria-busy={(isCanceling || job.cancel_requested) || undefined}
                onClick={() => void onCancelJob()}
              >
                {isCanceling && <ButtonSpinner />}
                <span>
                  {job.cancel_requested ? "停止要求送信済み..." : "安全停止"}
                </span>
              </button>
            )}

            {canResume && (
              <button
                type="button"
                className="btn btn-primary"
                data-testid="resume-job-btn"
                disabled={isResuming}
                aria-busy={isResuming || undefined}
                onClick={() => void onResumeJob()}
              >
                {isResuming ? (
                  <>
                    <ButtonSpinner />
                    <span>再開処理中...</span>
                  </>
                ) : (
                  "中断箇所からジョブを再開 (Resume)"
                )}
              </button>
            )}
          </div>
        </div>

        {/* Smooth Progress Bar */}
        <div
          className="progress-bar-track"
          role="progressbar"
          data-testid="job-progress-bar"
          aria-valuenow={displayPercent}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div
            className={`progress-bar-fill${
              isCompleted ? " is-done" : isPollDisconnected ? " is-stale" : ""
            }`}
            style={{
              transform: `scaleX(${Math.max(0, Math.min(100, displayPercent)) / 100})`,
            }}
          />
        </div>

        {/* Plain-Language Current Activity + Elapsed Time */}
        <div className="hero-eta-row">
          <div className="hero-activity-line" data-testid="job-activity-summary">
            {activityLine}
          </div>
          <span className="hero-elapsed-meta" data-testid="job-elapsed-time">
            経過時間: <strong>{formatDurationJa(elapsedSeconds)}</strong>
          </span>
        </div>

        {/* 4-Step High-Level Milestone Stepper */}
        <div className="milestone-stepper">
          {[
            "1. 準備・解析",
            "2. 翻訳",
            "3. 組版・検証",
            "4. 完了",
          ].map((label, stepIdx) => {
            const st = getMilestoneStepStatus(stepIdx, job.state);
            const icon = st === "done" ? "✓" : st === "active" ? "●" : "○";
            return (
              <div key={label} className={`milestone-step ${st}`}>
                <span>{icon}</span>
                <span>{label}</span>
              </div>
            );
          })}
        </div>

        {(() => {
          if (isJobRunning) return null;
          const untranslatedCount = blocks.filter(
            (b) =>
              b.status === "pending" ||
              (b.needs_retranslation &&
                b.status !== "protected_skip" &&
                b.manual_translation_text == null)
          ).length;
          if (untranslatedCount === 0) return null;
          return (
            <div
              data-testid="unprotected-pending-notice"
              className="badge badge-warning"
              style={{ marginTop: "var(--space-3)" }}
            >
              未翻訳・再翻訳待ちのブロックがあります（
              {untranslatedCount}件）。ブロックを選択して「再翻訳」を実行し、再組版してください。
            </div>
          );
        })()}

        {jobActionError && (
          <div
            role="alert"
            data-testid="job-action-error-banner"
            className="alert alert-error hero-alert"
          >
            <strong>操作エラー:</strong> {jobActionError}
          </div>
        )}

        {isPollDisconnected && (
          <div
            role="alert"
            data-testid="poll-disconnected-banner"
            className="alert alert-warning hero-alert"
          >
            サーバーと通信できません
            {lastUpdatedHm ? `（最終更新 ${lastUpdatedHm}）` : ""}
            。『起動する』から再起動すると、続きから再開できます。
          </div>
        )}

        {(job.error_message || job.state === "interrupted" || job.state === "failed") && (() => {
          const isConnectionError = isInferenceConnectionError(job);
          const safeErrorSummary = sanitizeJobErrorMessage(job.error_message, job.current_stage);
          return (
            <div
              role="alert"
              data-testid="job-error-banner"
              className={`alert ${job.state === "interrupted" ? "alert-warning" : "alert-error"}`}
              style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
            >
              <div>
                <strong>
                  {job.state === "interrupted" && isConnectionError
                    ? "推論サーバ接続中断（再開可能）:"
                    : job.state === "interrupted"
                    ? "ジョブ一時中断（再開可能）:"
                    : "ジョブエラー:"}
                </strong>{" "}
                <span data-testid="job-error-summary">{safeErrorSummary}</span>
              </div>
              {isConnectionError ? (
                <div
                  data-testid="job-error-recovery-guide"
                  style={{ marginTop: "var(--space-1)", fontSize: "var(--text-meta)" }}
                >
                  対処方法：別ターミナルで選択中の翻訳モデルを指定して <code>llama-server</code>{" "}
                  を起動し、画面4の「推論サーバ疎通確認」（翻訳リクエストは送信しません）で接続を確認してください。
                  {canResume && (
                    <>
                      接続確認後、「中断箇所からジョブを再開 (Resume)」で続きから再開できます。
                    </>
                  )}
                  モデル未導入で画面動作のみ確認する場合は、画面1で「モック推論」（疑似翻訳であり実翻訳ではありません）を選択して新規ジョブを開始してください。
                </div>
              ) : (
                <div
                  data-testid="job-error-recovery-guide"
                  style={{ marginTop: "var(--space-1)", fontSize: "var(--text-meta)" }}
                >
                  対処方法：この停止は推論サーバ未接続によるものではありません（サーバの再起動だけでは解消しない場合があります）。上記のエラー要約や画面1のPreflight検査結果・設定内容を確認してください。
                  {job.state === "interrupted" && canResume && (
                    <>
                      一時中断からの再開を行う場合は「中断箇所からジョブを再開 (Resume)」を使用できます。
                    </>
                  )}
                </div>
              )}
            </div>
          );
        })()}

        {/* Collapsible Technical Pipeline Details Drawer */}
        <details className="details-drawer">
          <summary>処理の詳細（13ステージ・実行情報）</summary>
          <div className="hero-tech-meta">
            <div data-testid="job-stage-detail" className="text-meta">
              {job.stage_detail || job.current_stage}
            </div>
            <div className="text-mono text-meta">ジョブID: {job.id}</div>
          </div>
          <div
            data-testid="job-internal-state"
            className="text-mono text-meta"
            style={{ marginBottom: "var(--space-2)" }}
          >
            内部状態: state={job.state}
            {job.stage_code ? ` / stage_code=${job.stage_code}` : ""}
            {job.current_stage ? ` / current_stage=${job.current_stage}` : ""}
          </div>
          <div className="stat-strip" style={{ marginBottom: "var(--space-3)" }}>
            <span className="stat-chip" data-testid="job-progress-counts">
              ページ: {job.processed_pages}/{job.total_pages} | ブロック:{" "}
              {job.processed_blocks}/{job.total_blocks} | 再試行: {job.retry_count}回 | 要確認:{" "}
              {job.warning_count}件 | 再組版rev: {job.retypeset_revision}
            </span>
          </div>
          {job.execution_provenance && job.execution_provenance.total_blocks !== undefined && (
            <div
              data-testid="job-execution-provenance"
              className="text-meta"
              style={{ marginBottom: "var(--space-3)", color: "var(--color-text-secondary)" }}
            >
              <div>
                実行経路: {job.execution_provenance.adapter_name ?? "不明"}（
                {job.execution_provenance.engine_process ?? "-"}） / モデル:{" "}
                {job.execution_provenance.model_display_name
                  ? `${job.execution_provenance.model_display_name} (${
                      job.execution_provenance.model_file ??
                      job.execution_provenance.model_name ??
                      "不明"
                    })`
                  : job.execution_provenance.model_file ??
                    job.execution_provenance.model_name ??
                    "不明"}
                {job.execution_provenance.model_sha256
                  ? ` [SHA:${job.execution_provenance.model_sha256.slice(0, 12)}]`
                  : ""}{" "}
                / 計算: {job.execution_provenance.compute_backend ?? "不明"}
                {job.execution_provenance.is_mock ? "（疑似翻訳）" : ""}
              </div>
              <div>
                新規LLM推論 {job.execution_provenance.newly_inferenced_blocks ?? 0} / キャッシュ利用{" "}
                {job.execution_provenance.cache_hit_blocks ?? 0} / 再利用{" "}
                {job.execution_provenance.reused_existing_blocks ?? 0} / 手動修正{" "}
                {job.execution_provenance.manual_translation_blocks ?? 0} / 非翻訳保護{" "}
                {job.execution_provenance.protected_skip_blocks ?? 0} / 原文のまま{" "}
                {job.execution_provenance.fallback_original_blocks ?? 0}（LLM呼出し{" "}
                {job.execution_provenance.llm_api_calls_made ?? 0}回）
              </div>
              {job.execution_provenance.fallback_breakdown && (
                <div data-testid="job-fallback-breakdown">
                  原文保持内訳: 本文大段落{" "}
                  {job.execution_provenance.fallback_breakdown.large_paragraph} / 見出し・断片{" "}
                  {job.execution_provenance.fallback_breakdown.heading_or_fragment} / 無害(数値等){" "}
                  {job.execution_provenance.fallback_breakdown.harmless} / その他小ブロック{" "}
                  {job.execution_provenance.fallback_breakdown.other_small}
                  {(job.execution_provenance.fallback_breakdown.visual_review_recommended_blocks ?? 0) > 0 &&
                    ` / フォント緩和の目視確認推奨 ${job.execution_provenance.fallback_breakdown.visual_review_recommended_blocks}件`}
                </div>
              )}
              {job.execution_provenance.layout_summary && (
                <div data-testid="job-layout-summary">
                  目視確認推奨ページ数:{" "}
                  {job.execution_provenance.layout_summary.flagged_page_count ?? 0}ページ
                  {job.execution_provenance.layout_summary.flagged_pages &&
                    job.execution_provenance.layout_summary.flagged_pages.length > 0 &&
                    `（P.${job.execution_provenance.layout_summary.flagged_pages.join(", P.")}）`}
                  {" / "}数式数差分{" "}
                  {job.execution_provenance.layout_summary.formula_count_mismatch_pages?.length ?? 0}
                  ページ / 数値保持最小{" "}
                  {job.execution_provenance.layout_summary.min_numeric_preservation_ratio != null
                    ? `${Math.round(
                        job.execution_provenance.layout_summary.min_numeric_preservation_ratio * 100
                      )}%`
                    : "-"}
                  {" / "}カラム順逆転{" "}
                  {job.execution_provenance.layout_summary.total_column_order_inversions ?? 0}
                  件 / 保護整列異常{" "}
                  {(job.execution_provenance.layout_summary.total_protected_misaligned ?? 0) +
                    (job.execution_provenance.layout_summary.total_protected_overlaps ?? 0) +
                    (job.execution_provenance.layout_summary.total_protected_order_inversions ?? 0) +
                    (job.execution_provenance.layout_summary.total_protected_abnormal_gaps ?? 0)}
                  件
                </div>
              )}
            </div>
          )}

          <div
            data-testid="pipeline-13-stages"
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(175px, 1fr))",
              gap: "var(--space-2)",
            }}
          >
            {PIPELINE_STAGES_13.map((st) => {
              const status = getStageStatus(st.phaseKey, job.state);
              return (
                <div
                  key={st.stageNumber}
                  data-testid={`stage-item-${st.stageNumber}`}
                  data-stage-status={status}
                  style={{
                    padding: "var(--space-2)",
                    borderRadius: "var(--radius-md)",
                    fontSize: "var(--text-meta)",
                    color:
                      status === "active"
                        ? "var(--color-primary)"
                        : status === "done"
                        ? "var(--color-success-text)"
                        : "var(--color-text-secondary)",
                    border:
                      status === "active"
                        ? "2px solid var(--color-primary)"
                        : status === "done"
                        ? "1px solid var(--color-success-border)"
                        : "1px solid var(--color-border-subtle)",
                    backgroundColor:
                      status === "active"
                        ? "var(--color-primary-soft)"
                        : status === "done"
                        ? "var(--color-success-bg)"
                        : "var(--color-surface)",
                  }}
                >
                  <strong>Stage {st.stageNumber}:</strong> {st.title}
                </div>
              );
            })}
          </div>
        </details>
      </section>

      {/* Artifacts & Zero-LLM Retypeset Bar */}
      <section className="card" style={{ marginBottom: "var(--space-4)" }}>
        <div className="card-header-row">
          <div>
            <h3
              className="card-title"
              style={{ fontSize: "var(--text-h3)", marginBottom: "2px" }}
            >
              PDFの保存・再組版
            </h3>
            <div className="text-meta">
              手動修正をPDFへ即反映できます（AI再翻訳なし）。
            </div>
          </div>

          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: "var(--space-3)",
              flexWrap: "wrap",
            }}
          >
            <label
              className="text-meta"
              style={{
                color: "var(--color-text-secondary)",
                display: "flex",
                alignItems: "center",
                gap: "var(--space-1)",
              }}
            >
              <input
                type="checkbox"
                data-testid="strict-retypeset-checkbox"
                checked={strictRetypesetGate}
                onChange={(ev) => setStrictRetypesetGate(ev.target.checked)}
              />
              警告があれば再組版を中止
            </label>
            <button
              type="button"
              className={`btn btn-primary${retypesetSuccess.isSuccess ? " btn-success-morph" : ""}`}
              data-testid="retypeset-btn"
              disabled={isRetypesetting || isJobRunning}
              aria-busy={isRetypesetting || undefined}
              onClick={() => void handleRetypesetClick()}
            >
              {isRetypesetting ? (
                <>
                  <ButtonSpinner />
                  <span>再組版中...</span>
                </>
              ) : retypesetSuccess.isSuccess ? (
                "✓ 再組版完了"
              ) : (
                "PDFを再組版"
              )}
            </button>
            <span className="sr-only" aria-live="polite">
              {retypesetSuccess.isSuccess ? "PDFの再組版が完了しました" : ""}
            </span>
          </div>
        </div>

        {job.outputs_stale && (
          <div
            role="alert"
            data-testid="outputs-stale-banner"
            className="alert alert-warning"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            <strong>⚠ 成果物は古い解析状態に基づいています:</strong>{" "}
            {job.outputs_stale_reason ||
              "ブロック分割または保護設定が変更されたため、最新のブロック構成へ反映するには再翻訳または再組版を実行してください。"}
          </div>
        )}
        {retypesetMessage && (
          <div
            data-testid="retypeset-success-banner"
            className="alert alert-info"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            {retypesetMessage}
          </div>
        )}
        {retypesetError && (
          <div
            role="alert"
            data-testid="retypeset-error-banner"
            className="alert alert-error"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            <strong>再組版エラー（直前の成功済み成果物は保持されています）:</strong>{" "}
            {retypesetError}
          </div>
        )}
        {downloadFeedback && (
          <div
            data-testid="download-feedback-banner"
            className="alert alert-info"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            {downloadFeedback}
          </div>
        )}
        {downloadError && (
          <div
            role="alert"
            data-testid="download-error-banner"
            className="alert alert-error"
            style={{ marginTop: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            <strong>成果物保存エラー:</strong> {downloadError}
          </div>
        )}

        {/* Artifact Download Buttons */}
        <div
          data-testid="artifact-list"
          className="artifact-card-grid"
        >
          {artifacts.length === 0 ? (
            isCompleted && isLoadingArtifacts ? (
              <div
                data-testid="artifact-loading-state"
                className="empty-state"
                role="status"
                aria-busy="true"
              >
                <p className="empty-state-title">出力成果物を確認しています...</p>
                <p className="empty-state-reason">
                  完了したジョブの出力ファイル一覧を取得しています。
                </p>
                <p className="empty-state-action">
                  次の操作: 一覧の読み込みが完了するまでこのままお待ちください。
                </p>
              </div>
            ) : (
              (() => {
                const emptyCopy = getArtifactEmptyStateCopy(job.state);
                return (
                  <div data-testid="artifact-empty-state" className="empty-state">
                    <p className="empty-state-title">{emptyCopy.title}</p>
                    <p className="empty-state-reason">{emptyCopy.reason}</p>
                    <p className="empty-state-action">{emptyCopy.action}</p>
                  </div>
                );
              })()
            )
          ) : (
            artifacts.map((art) => {
              const labelMap: Record<ArtifactType, string> = {
                mono_ja_pdf: "📄 日本語PDF",
                dual_bilingual_pdf: "📖 見開き対訳PDF",
                roundtrip_pdf: "🔁 検証用ラウンドトリップPDF",
                validation_report_json: "📊 検証レポートJSON",
              };
              const suggestedName = buildSuggestedArtifactFilename(
                document.original_filename,
                document.id,
                art.artifact_type
              );
              const chooseKey = `${art.artifact_type}:choose`;
              const quickKey = `${art.artifact_type}:quick`;
              const isBusyAny = downloadingKey !== null;

              const handleArtifactSave = async (chooseLocation: boolean) => {
                setDownloadingKey(chooseLocation ? chooseKey : quickKey);
                setDownloadFeedback(null);
                setDownloadError(null);
                try {
                  const res = await onDownloadArtifact(
                    art.artifact_type,
                    suggestedName,
                    { chooseLocation }
                  );
                  if (!res) {
                    setDownloadFeedback(
                      chooseLocation
                        ? `${suggestedName} の保存処理を実行しました。`
                        : `${suggestedName} をブラウザの既定ダウンロードフォルダへ保存しました（一時Blob URLを解放済み）。`
                    );
                    return;
                  }
                  if (res.canceled) {
                    setDownloadFeedback(
                      `${res.filename || suggestedName} の保存をキャンセルしました。`
                    );
                    return;
                  }
                  if (res.method === "native_dialog") {
                    setDownloadFeedback(
                      `${res.savedPath ?? res.filename} に保存しました（${res.byteSize.toLocaleString()} bytes）。`
                    );
                  } else if (res.method === "file_picker") {
                    setDownloadFeedback(
                      `選択した保存先に「${res.filename}」を保存しました（${res.byteSize.toLocaleString()} bytes）。`
                    );
                  } else {
                    setDownloadFeedback(
                      `${res.filename} をブラウザの既定ダウンロードフォルダへ保存しました（一時Blob URLを解放済み）。`
                    );
                  }
                } catch (err) {
                  setDownloadError(err instanceof Error ? err.message : String(err));
                } finally {
                  setDownloadingKey(null);
                }
              };

              return (
                <div
                  key={art.id}
                  data-testid={`artifact-card-${art.artifact_type}`}
                  className="subpanel-subtle"
                  style={{
                    fontSize: "var(--text-meta)",
                    display: "flex",
                    flexDirection: "column",
                    gap: "var(--space-1)",
                  }}
                >
                  <div style={{ fontWeight: 600 }}>
                    {labelMap[art.artifact_type] || art.artifact_type}{" "}
                    {art.is_mock_translation && (
                      <span className="badge badge-warning">[MOCK]</span>
                    )}
                  </div>
                  <div
                    className="text-mono"
                    style={{ color: "var(--color-text-muted)" }}
                    title={`SHA-256: ${art.sha256_hash}`}
                  >
                    サイズ: {art.file_size_bytes.toLocaleString()} bytes
                  </div>
                  <div className="artifact-card-actions">
                    <button
                      type="button"
                      className="btn btn-primary"
                      data-testid={`download-artifact-${art.artifact_type}`}
                      disabled={isBusyAny}
                      onClick={() => void handleArtifactSave(true)}
                    >
                      {downloadingKey === chooseKey
                        ? "保存先を選択中..."
                        : "保存先を選んで保存"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary btn-compact"
                      data-testid={`quick-download-artifact-${art.artifact_type}`}
                      disabled={isBusyAny}
                      onClick={() => void handleArtifactSave(false)}
                    >
                      {downloadingKey === quickKey
                        ? "ダウンロード中..."
                        : "既定フォルダへダウンロード"}
                    </button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </section>

      {/* Validation Issues List (Jump to Page & Block) */}
      {issues.length > 0 && (
        <section
          className="card"
          data-testid="validation-issues-panel"
          style={{ marginBottom: "var(--space-4)" }}
        >
          <h3
            className="card-title"
            style={{ fontSize: "var(--text-h3)", marginBottom: "var(--space-2)" }}
          >
            要確認箇所 ({issues.length}件)
          </h3>
          <div style={{ maxHeight: "160px", overflowY: "auto" }}>
            <table className="compact-table">
              <thead>
                <tr>
                  <th>重要度</th>
                  <th>ページ</th>
                  <th>コード</th>
                  <th>内容</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {issues.map((iss) => (
                  <tr key={iss.id} data-testid={`issue-row-${iss.id}`}>
                    <td>
                      <span
                        className={`badge ${
                          iss.severity === "error" || iss.severity === "warning"
                            ? "badge-warning"
                            : "badge-info"
                        }`}
                      >
                        {iss.severity === "error" || iss.severity === "warning"
                          ? "要確認"
                          : "情報"}
                      </span>
                    </td>
                    <td>Page {iss.page_index + 1}</td>
                    <td>
                      <code>{iss.code}</code>
                    </td>
                    <td>{iss.message}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-secondary"
                        data-testid={`jump-to-issue-${iss.id}`}
                        onClick={() =>
                          requestSelectPageAndBlock(
                            iss.page_index + 1,
                            iss.block_id
                          )
                        }
                      >
                        該当箇所へ移動
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* Side-by-Side PDF & Block Review + Separated Manual Editor */}
      <div className="grid-2col">
        {/* Left: Original PDF Preview + Page Block Selector */}
        <section className="card">
          <div className="card-header-row">
            <h3 className="card-title" style={{ fontSize: "var(--text-h3)" }}>
              原本とブロック一覧 (P.{safeDisplayPage}/{totalPages})
            </h3>
            <div style={{ display: "flex", gap: "var(--space-2)" }}>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={safeDisplayPage <= 1}
                onClick={() => requestSelectPageAndBlock(safeDisplayPage - 1, null)}
              >
                ◀ 前へ
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                disabled={safeDisplayPage >= totalPages}
                onClick={() => requestSelectPageAndBlock(safeDisplayPage + 1, null)}
              >
                次へ ▶
              </button>
            </div>
          </div>

          <div
            className="subpanel-subtle"
            style={{
              display: "flex",
              gap: "var(--space-3)",
              overflowX: "auto",
              padding: "var(--space-2)",
              marginBottom: "var(--space-3)",
            }}
          >
            <div>
              <div
                className="text-meta"
                style={{
                  fontWeight: 600,
                  color: "var(--color-text-secondary)",
                  marginBottom: "var(--space-1)",
                }}
              >
                英語原本 PDF (Page {safeDisplayPage})
              </div>
              <PdfPageCanvas
                pdfBytes={originalPdfBytes}
                displayPageNumber={safeDisplayPage}
                pageWidthPt={pageMeta.width_pt}
                pageHeightPt={pageMeta.height_pt}
                pageRotationDeg={pageMeta.rotation_deg}
                scale={0.65}
                userViewRotationDeg={0}
              >
                {pageBlocks.map((b) => {
                  const vp = backendToViewportBbox(
                    b.bbox,
                    pageMeta.width_pt,
                    pageMeta.height_pt,
                    0.65,
                    pageMeta.rotation_deg,
                    0
                  );
                  const isSel = selectedBlock?.id === b.id;
                  return (
                    <rect
                      key={b.id}
                      x={vp[0]}
                      y={vp[1]}
                      width={Math.max(2, vp[2] - vp[0])}
                      height={Math.max(2, vp[3] - vp[1])}
                      fill={
                        isSel
                          ? "rgba(30, 58, 95, 0.22)"
                          : "rgba(17, 94, 89, 0.06)"
                      }
                      stroke={isSel ? "var(--color-primary)" : "var(--color-field-hint)"}
                      strokeWidth={isSel ? 2.5 : 1}
                      onClick={() => requestSelectPageAndBlock(safeDisplayPage, b.id)}
                    />
                  );
                })}
              </PdfPageCanvas>
            </div>

            {translatedPdfBytes && (
              <div>
                <div
                  className="text-meta"
                  style={{
                    fontWeight: 600,
                    color: "var(--color-text-secondary)",
                    marginBottom: "var(--space-1)",
                  }}
                >
                  日本語組版 PDF (Page {safeDisplayPage})
                </div>
                <PdfPageCanvas
                  pdfBytes={translatedPdfBytes}
                  displayPageNumber={safeDisplayPage}
                  pageWidthPt={pageMeta.width_pt}
                  pageHeightPt={pageMeta.height_pt}
                  pageRotationDeg={pageMeta.rotation_deg}
                  scale={0.65}
                  userViewRotationDeg={0}
                />
              </div>
            )}
          </div>

          {/* Block list on current page */}
          <div
            data-testid="review-block-list"
            style={{ maxHeight: "280px", overflowY: "auto" }}
          >
            {pageBlocks.map((b) => {
              const isSel = selectedBlock?.id === b.id;
              return (
                <div
                  key={b.id}
                  data-testid={`review-block-item-${b.id}`}
                  className={`selectable-item${isSel ? " is-selected" : ""}`}
                  onClick={() => requestSelectPageAndBlock(safeDisplayPage, b.id)}
                  style={{ marginBottom: "var(--space-2)" }}
                >
                  <div
                    className="text-meta"
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      gap: "var(--space-2)",
                      color: "var(--color-text-primary)",
                    }}
                  >
                    <strong>
                      #{b.reading_order + 1} [{b.kind}] ({b.id})
                    </strong>
                    <div style={{ display: "flex", gap: "var(--space-1)", flexWrap: "wrap" }}>
                      {b.split_role === "formula" && (
                        <span className="badge badge-info">✂ 数式保護</span>
                      )}
                      {b.needs_retranslation && (
                        <span
                          className="badge badge-warning"
                          data-testid={`review-needs-retranslation-${b.id}`}
                        >
                          要再翻訳
                        </span>
                      )}
                      <span
                        className={`badge ${
                          b.status === "manually_edited"
                            ? "badge-info"
                            : b.status === "translated"
                            ? "badge-success"
                            : b.status === "fallback_original"
                            ? "badge-warning"
                            : "badge-neutral"
                        }`}
                      >
                        {b.status === "manually_edited"
                          ? "✎ 手動修正済み"
                          : b.status === "translated"
                          ? "AI翻訳済み"
                          : b.status === "fallback_original"
                          ? "原文のまま"
                          : "🔒 保護スキップ"}
                      </span>
                    </div>
                  </div>
                  <div className="text-ui" style={{ marginTop: "var(--space-1)" }}>
                    {b.source_text.slice(0, 120)}
                    {b.source_text.length > 120 ? "..." : ""}
                  </div>
                </div>
              );
            })}
          </div>
        </section>

        {/* Right: Selected Block Inspector & Separated Manual Translation Editor */}
        <section className="card" data-testid="manual-editor-panel">
          {!selectedBlock ? (
            <div>ブロックを選択してください。</div>
          ) : (
            <>
              <div className="card-header-row">
                <h3 className="card-title" style={{ fontSize: "var(--text-h3)" }}>
                  対訳の確認・手動修正
                </h3>
                <div style={{ display: "flex", alignItems: "center", gap: "var(--space-2)", flexWrap: "wrap" }}>
                  <span className="text-mono text-meta" title={selectedBlock.id}>
                    {selectedBlock.id}
                  </span>
                  <span className="badge badge-neutral" data-testid="selected-block-rev">
                    edit_revision: {selectedBlock.edit_revision}
                  </span>
                </div>
              </div>

              {/* 1. Original Source & Masked Source */}
              <div className="form-group">
                <label className="form-label">原文（英語）</label>
                <div
                  data-testid="inspector-source-text"
                  className="subpanel-subtle text-prose"
                >
                  {selectedBlock.source_text}
                </div>
              </div>

              {selectedBlock.protected_items.length > 0 && (
                <div className="form-group">
                  <label className="form-label">
                    保護記号（削除しないでください）
                  </label>
                  <div
                    data-testid="inspector-protected-items"
                    style={{ display: "flex", flexWrap: "wrap", gap: "var(--space-2)" }}
                  >
                    {selectedBlock.protected_items.map((pi) => (
                      <span
                        key={pi.placeholder}
                        className="badge badge-info"
                        style={{ fontFamily: "var(--font-mono)" }}
                      >
                        {pi.placeholder} = {pi.original_text} ({pi.kind})
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {/* 2. Read-only Model Translation (translation_text) — NEVER overwritten by manual edits */}
              <div className="form-group">
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                  }}
                >
                  <label className="form-label">
                    AI訳文（読み取り専用）
                  </label>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    data-testid="retranslate-block-btn"
                    disabled={
                      isRetranslatingBlock ||
                      isJobRunning ||
                      selectedBlock.split_role === "formula"
                    }
                    aria-busy={isRetranslatingBlock || undefined}
                    title={
                      selectedBlock.split_role === "formula"
                        ? "分割指定で原文保護された数式のため部分再翻訳できません（解除は画面2で分割を削除）"
                        : undefined
                    }
                    onClick={() => void onRetranslateBlock(selectedBlock.id)}
                  >
                    {isRetranslatingBlock ? (
                      <>
                        <ButtonSpinner />
                        <span>部分再翻訳中...</span>
                      </>
                    ) : selectedBlock.split_role === "formula" ? (
                      "分割数式（原文保護）"
                    ) : (
                      "このブロックを再翻訳"
                    )}
                  </button>
                </div>
                <div
                  data-testid="inspector-model-translation"
                  className="subpanel-subtle text-prose"
                  style={{ minHeight: "42px" }}
                >
                  {selectedBlock.translation_text ?? "（訳文なし・原文保護）"}
                </div>
              </div>

              {/* 3. Editable Manual Translation (manual_translation_text) */}
              <div className="form-group">
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                  }}
                >
                  <label className="form-label" htmlFor="manual-translation-textarea">
                    手動修正（任意）
                    {isDirty && (
                      <span
                        data-testid="dirty-indicator"
                        className="badge badge-warning"
                        style={{ marginLeft: "var(--space-2)" }}
                      >
                        未保存の変更あり
                      </span>
                    )}
                  </label>
                  {selectedBlock.manual_translation_text !== null && (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      data-testid="revert-manual-edit-btn"
                      disabled={isSavingBlock}
                      onClick={() => void handleRevertToAiTranslation()}
                    >
                      AI訳に戻す
                    </button>
                  )}
                </div>
                <textarea
                  id="manual-translation-textarea"
                  data-testid="manual-translation-textarea"
                  className="form-input text-prose"
                  rows={4}
                  value={draftManualText}
                  onChange={(ev) => {
                    setDraftManualText(ev.target.value);
                    setIsDirty(true);
                    onDirtyStateChange?.(true);
                  }}
                />
              </div>

              {/* Pre-save Live Validation: Separated Errors vs Warnings */}
              {liveValidation.errors.length > 0 && (
                <div
                  role="alert"
                  data-testid="manual-validation-errors"
                  className="alert alert-error"
                  style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
                >
                  <strong>保存前検査エラー ({liveValidation.errors.length}件):</strong>
                  <ul style={{ margin: "var(--space-1) 0 0 18px", padding: 0 }}>
                    {liveValidation.errors.map((e, idx) => (
                      <li key={idx} data-code={e.code}>
                        {e.message}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {liveValidation.warnings.length > 0 && (
                <div
                  data-testid="manual-validation-warnings"
                  className="alert alert-warning"
                  style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
                >
                  <strong>保存前検査警告 ({liveValidation.warnings.length}件):</strong>
                  <ul style={{ margin: "var(--space-1) 0 0 18px", padding: 0 }}>
                    {liveValidation.warnings.map((w, idx) => (
                      <li key={idx} data-code={w.code}>
                        {w.message}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {saveFeedback && (
                <div
                  data-testid="manual-save-feedback"
                  className="alert alert-info"
                  style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
                >
                  {saveFeedback}
                </div>
              )}
              {saveError && (
                <div
                  role="alert"
                  data-testid="manual-save-error"
                  className="alert alert-error"
                  style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
                >
                  {saveError}
                </div>
              )}

              <div style={{ display: "flex", gap: "var(--space-3)" }}>
                <button
                  type="button"
                  className={`btn btn-primary${manualSaveSuccess.isSuccess ? " btn-success-morph" : ""}`}
                  data-testid="save-manual-edit-btn"
                  disabled={isSavingBlock || draftManualText.trim().length === 0}
                  aria-busy={isSavingBlock || undefined}
                  onClick={() => void handleSaveManual()}
                >
                  {isSavingBlock ? (
                    <>
                      <ButtonSpinner />
                      <span>保存中...</span>
                    </>
                  ) : manualSaveSuccess.isSuccess ? (
                    "✓ 保存しました"
                  ) : (
                    "手動修正を保存"
                  )}
                </button>
                <span className="sr-only" aria-live="polite">
                  {manualSaveSuccess.isSuccess ? "手動修正を保存しました" : ""}
                </span>
              </div>
            </>
          )}
        </section>
      </div>
    </div>
  );
};
