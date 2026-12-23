import { ApiHttpError } from "../api/client";
import type { ExecutionProvenance, Job, JobState } from "../types/api";

export const DEFAULT_DOCUMENT_TITLE =
  "PaperBridge Local — 数式保護優先 ローカル学術PDF翻訳";

export const JOB_STATE_LABEL_JA: Record<JobState, string> = {
  created: "準備中",
  preflight: "事前確認中",
  parsing: "解析中",
  awaiting_review: "保護確認待ち",
  translating: "翻訳中",
  validating: "検証中",
  typesetting: "組版中",
  completed: "完了",
  completed_with_warnings: "完了",
  failed: "失敗",
  canceled: "停止済み",
  interrupted: "一時停止中",
};

export const STAGE_CODE_LABEL_JA: Record<string, string> = {
  created: "準備中",
  preflight: "事前確認",
  parsing: "レイアウト解析",
  awaiting_review: "保護確認待ち",
  translating: "翻訳中",
  validating: "保護検証",
  typesetting: "PDF組版",
  exporting: "PDF出力",
  visual_verify: "表示確認",
  layout_metrics: "レイアウト計測",
  completed: "完了",
  completed_with_warnings: "完了",
  failed: "失敗",
  canceled: "停止済み",
  interrupted: "一時停止中",
};

export type JobActionKind = "cancel" | "resume" | "retranslate";

const ACTION_LABEL_JA: Record<JobActionKind, string> = {
  cancel: "停止",
  resume: "再開",
  retranslate: "部分再翻訳",
};

export function getJobStateLabelJa(state: JobState): string {
  return JOB_STATE_LABEL_JA[state] ?? state;
}

export function getStageCodeLabelJa(
  stageCode: string | null | undefined
): string | null {
  if (!stageCode) return null;
  return STAGE_CODE_LABEL_JA[stageCode] ?? null;
}

export const COMPLETION_FALLBACK_PLAIN_MAX_COUNT = 3;
export const COMPLETION_FALLBACK_NOTE_MIN_RATIO = 0.05;
export const COMPLETION_FALLBACK_ATTENTION_MIN_RATIO = 0.2;

export type CompletionDisplayTier = "plain" | "note" | "attention";

export interface CompletionDisplay {
  tier: CompletionDisplayTier;
  fallbackCount: number;
  ratio: number;
}

export type CompletionDisplayJobInput = Pick<Job, "state"> &
  Partial<Pick<Job, "warning_count" | "total_blocks">> & {
    execution_provenance?: Pick<
      ExecutionProvenance,
      "fallback_original_blocks" | "protected_skip_blocks"
    > | null;
  };

/**
 * Classifies how a completed job's fallback-to-original count should be surfaced
 * in the UI so minor isolated fallbacks do not look like failures.
 */
export function getCompletionDisplay(
  job: CompletionDisplayJobInput
): CompletionDisplay {
  if (job.state !== "completed_with_warnings") {
    return { tier: "plain", fallbackCount: 0, ratio: 0 };
  }

  const rawFallback =
    job.execution_provenance?.fallback_original_blocks ??
    job.warning_count ??
    0;
  const fallbackCount = Number.isFinite(rawFallback)
    ? Math.max(0, rawFallback)
    : 0;

  const totalBlocks = job.total_blocks ?? 0;
  const protectedSkipBlocks =
    job.execution_provenance?.protected_skip_blocks ?? 0;
  const denominator = Math.max(
    (Number.isFinite(totalBlocks) ? totalBlocks : 0) -
      (Number.isFinite(protectedSkipBlocks) ? protectedSkipBlocks : 0),
    0
  );

  if (denominator === 0) {
    return { tier: "plain", fallbackCount, ratio: 0 };
  }

  const ratio = fallbackCount / denominator;
  if (
    fallbackCount <= COMPLETION_FALLBACK_PLAIN_MAX_COUNT ||
    ratio < COMPLETION_FALLBACK_NOTE_MIN_RATIO
  ) {
    return { tier: "plain", fallbackCount, ratio };
  }
  if (ratio >= COMPLETION_FALLBACK_ATTENTION_MIN_RATIO) {
    return { tier: "attention", fallbackCount, ratio };
  }
  return { tier: "note", fallbackCount, ratio };
}

export function formatJobStateBadgeText(
  job: Pick<Job, "state" | "stage_code">
): string {
  const stateLabel = getJobStateLabelJa(job.state);
  if (
    job.state === "typesetting" &&
    job.stage_code &&
    job.stage_code !== "typesetting"
  ) {
    const substageLabel = getStageCodeLabelJa(job.stage_code);
    if (substageLabel) {
      return `状態: ${stateLabel}（${substageLabel}）`;
    }
  }
  return `状態: ${stateLabel}`;
}

export function computeDisplayPercent(
  job: Pick<
    Job,
    "state" | "progress_percent" | "total_blocks" | "processed_blocks"
  >
): number {
  if (job.state === "completed" || job.state === "completed_with_warnings") {
    return 100;
  }
  if (
    typeof job.progress_percent === "number" &&
    Number.isFinite(job.progress_percent) &&
    job.progress_percent > 0
  ) {
    return Math.max(0, Math.min(100, Math.round(job.progress_percent)));
  }
  if (
    job.total_blocks > 0 &&
    job.processed_blocks > 0 &&
    job.state === "translating"
  ) {
    return Math.min(
      75,
      Math.max(8, Math.round(8 + (67 * job.processed_blocks) / job.total_blocks))
    );
  }
  switch (job.state) {
    case "preflight":
      return 2;
    case "parsing":
      return 5;
    case "awaiting_review":
      return 8;
    case "translating":
      return 8;
    case "validating":
      return 76;
    case "typesetting":
      return 82;
    default:
      return 0;
  }
}

export function formatEstimatedCompletionTime(
  remainingSeconds: number | null | undefined,
  nowMs: number = Date.now(),
  roundToMinutes: number = 1
): string | null {
  if (
    remainingSeconds === null ||
    remainingSeconds === undefined ||
    !Number.isFinite(remainingSeconds) ||
    remainingSeconds < 0 ||
    !Number.isFinite(nowMs)
  ) {
    return null;
  }
  let targetMs = nowMs + remainingSeconds * 1000;
  if (roundToMinutes > 1 && Number.isFinite(roundToMinutes)) {
    const stepMs = roundToMinutes * 60000;
    targetMs = Math.round(targetMs / stepMs) * stepMs;
  }
  const targetDate = new Date(targetMs);
  const nowDate = new Date(nowMs);
  const nowDayStart = new Date(
    nowDate.getFullYear(),
    nowDate.getMonth(),
    nowDate.getDate()
  ).getTime();
  const targetDayStart = new Date(
    targetDate.getFullYear(),
    targetDate.getMonth(),
    targetDate.getDate()
  ).getTime();
  const dayDiff = Math.round((targetDayStart - nowDayStart) / 86400000);

  const hh = String(targetDate.getHours());
  const mm = String(targetDate.getMinutes()).padStart(2, "0");
  const timeText = `${hh}:${mm}ごろ完了`;

  if (dayDiff <= 0) {
    return timeText;
  }
  if (dayDiff === 1) {
    return `明日 ${timeText}`;
  }
  return `${targetDate.getMonth() + 1}/${targetDate.getDate()} ${timeText}`;
}

export function formatClockHm(timestampMs: number | null | undefined): string | null {
  if (
    timestampMs === null ||
    timestampMs === undefined ||
    !Number.isFinite(timestampMs)
  ) {
    return null;
  }
  const d = new Date(timestampMs);
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${hh}:${mm}`;
}

export function formatDocumentTitle(job: Job | null): string {
  if (!job) {
    return DEFAULT_DOCUMENT_TITLE;
  }
  switch (job.state) {
    case "completed":
    case "completed_with_warnings":
      return "✓ 完了 - PaperBridge";
    case "failed":
      return "! 失敗 - PaperBridge";
    case "canceled":
      return "停止済み - PaperBridge";
    case "interrupted":
      return "一時停止中 - PaperBridge";
    case "awaiting_review":
      return "確認待ち - PaperBridge";
    default: {
      const pct = computeDisplayPercent(job);
      return `(${pct}%) PaperBridge`;
    }
  }
}

export function getExpectedJobModelLabel(job: Job | null | undefined): string | null {
  if (!job) return null;
  if (job.execution_provenance?.model_display_name) {
    return job.execution_provenance.model_display_name;
  }
  const modelName = job.config?.model_name;
  if (!modelName) return null;
  if (modelName === "plamo-3-translate-0.8b-Q4_K_M") {
    return "PLaMo 3 Translate 0.8B";
  }
  if (modelName === "plamo-3-translate-2b-Q4_K_M") {
    return "PLaMo 3 Translate 2B";
  }
  return modelName;
}

export function formatJobActionError(
  action: JobActionKind,
  err: unknown,
  expectedModelName?: string | null
): string {
  const actionLabel = ACTION_LABEL_JA[action];

  if (err instanceof ApiHttpError) {
    const detail = err.detail?.trim() ?? "";
    if (err.status === 409) {
      if (detail.includes("ModelMismatchConflict")) {
        const targetModel = expectedModelName?.trim();
        const guidance = targetModel
          ? `モデルが前回と違います。画面4で「${targetModel}」に戻すか、新規ジョブで開始してください。`
          : "モデルが前回と違います。画面4でジョブ開始時のモデルに戻すか、新規ジョブで開始してください。";
        const marker = "ModelMismatchConflict:";
        const markerIndex = detail.indexOf(marker);
        const backendReason =
          markerIndex >= 0
            ? detail.slice(markerIndex + marker.length).trim()
            : "";
        return backendReason ? `${guidance}（詳細: ${backendReason}）` : guidance;
      }
      return `${actionLabel}できませんでした（別の処理が進行中です）。進行状況を確認してから再度お試しください。`;
    }
    if (err.status === 400) {
      return detail
        ? `${actionLabel}できませんでした（設定または状態を確認してください: ${detail}）。`
        : `${actionLabel}できませんでした（入力または設定が不正です）。画面1・画面4の設定を確認してください。`;
    }
    if (err.status === 404) {
      return `${actionLabel}できませんでした（対象のジョブが見つかりません）。ページを再読み込みして新しいジョブを開始してください。`;
    }
    return `${actionLabel}に失敗しました（HTTP ${err.status}）。時間をおいて再試行するか、画面4の診断を確認してください。`;
  }

  const rawMessage = err instanceof Error ? err.message : String(err);
  if (
    !rawMessage ||
    /failed to fetch|networkerror|load failed|connect/i.test(rawMessage)
  ) {
    return `サーバーに接続できないため${actionLabel}できませんでした。サーバーの起動状態を確認してから再度お試しください。`;
  }
  return `${actionLabel}に失敗しました: ${rawMessage}`;
}
