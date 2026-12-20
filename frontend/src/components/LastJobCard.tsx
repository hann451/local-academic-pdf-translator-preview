import React from "react";
import type { JobState } from "../types/api";
import { getJobStateLabelJa } from "../utils/jobStatusText";

export interface LastJobCandidate {
  jobId: string;
  documentId: string;
  documentFilename: string | null;
  state: JobState;
  progressPercent: number;
  updatedAt: string;
  recoveredFromState: string | null;
}

export interface LastJobCardProps {
  candidate: LastJobCandidate;
  isOpening?: boolean;
  error?: string | null;
  onOpen: () => void;
  onDismiss: () => void;
}

function formatMonthDayHm(iso: string): string | null {
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return null;
  const d = new Date(ms);
  const m = d.getMonth() + 1;
  const day = d.getDate();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${m}/${day} ${hh}:${mm}`;
}

function getLastJobHint(state: JobState, recoveredFromState: string | null): string {
  if (state === "interrupted" && recoveredFromState) {
    return "アプリの再起動で処理が止まりました。「開く」から続きを再開できます。";
  }
  if (state === "interrupted" || state === "canceled" || state === "failed") {
    return "「開く」から状態を確認し、続きを再開できます。";
  }
  if (state === "awaiting_review") {
    return "保護範囲の確認待ちです。「開く」から確認して再開できます。";
  }
  return "翻訳済みのPDFを「開く」から保存できます。";
}

export const LastJobCard: React.FC<LastJobCardProps> = ({
  candidate,
  isOpening = false,
  error = null,
  onOpen,
  onDismiss,
}) => {
  const { documentFilename, state, progressPercent, updatedAt, recoveredFromState } =
    candidate;
  const updatedText = formatMonthDayHm(updatedAt);
  const hint = getLastJobHint(state, recoveredFromState);

  return (
    <section
      className="last-job-card"
      data-testid="last-job-card"
      aria-label="前回のジョブ"
    >
      <div className="last-job-card-body">
        <span className="last-job-card-title">前回のジョブ</span>
        <div className="last-job-card-filename" data-testid="last-job-card-filename">
          {documentFilename ?? "（ファイル名不明）"}
        </div>
        <div className="last-job-card-status" data-testid="last-job-card-status">
          {getJobStateLabelJa(state)}・{Math.round(progressPercent)}%
          {updatedText ? `（最終更新 ${updatedText}）` : ""}
        </div>
        <p className="last-job-card-hint" data-testid="last-job-card-hint">
          {hint}
        </p>
        {error && (
          <div className="alert alert-error" data-testid="last-job-card-error">
            {error}
          </div>
        )}
      </div>
      <div className="last-job-card-actions">
        <button
          type="button"
          className="btn btn-primary"
          data-testid="last-job-open-btn"
          disabled={isOpening}
          aria-busy={isOpening || undefined}
          onClick={onOpen}
        >
          開く
        </button>
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          data-testid="last-job-dismiss-btn"
          disabled={isOpening}
          onClick={onDismiss}
        >
          閉じる
        </button>
      </div>
    </section>
  );
};
