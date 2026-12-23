import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { Block, Document, Job, JobState, TranslationJobConfig } from "../types/api";
import { Screen3ProgressReview } from "../components/Screen3ProgressReview";

const mockApi = vi.hoisted(() => ({
  ensureSessionToken: vi.fn(async () => "tok-test"),
  fetchGlossaries: vi.fn(async () => []),
  fetchSystemDiagnostics: vi.fn(async () => ({
    os_name: "Windows",
    os_version: "11",
    cpu_name: "Ryzen",
    cpu_cores: 8,
    cpu_threads: 16,
    ram_total_mb: 32768,
    gpu_name: "Radeon",
    gpu_vram_mb: 8192,
    gpu_driver_version: "1.0",
    python_version: "3.13",
    pdf_engine_primary: "PyMuPDF",
    babeldoc_installed: false,
    babeldoc_version: null,
    babeldoc_assets_cached: false,
    japanese_font_available: true,
    japanese_font_path: "NotoSerifJP",
    llama_server_url: "http://127.0.0.1:8089",
    llama_connection_status: "connected",
    loaded_model_name: "plamo",
    loopback_only_enforced: true,
    active_model_status: "ready",
    active_model_display_name: "PLaMo",
    model_server_match_status: "matched",
    model_server_mismatch: false,
  })),
  fetchModelsOverview: vi.fn(async () => ({
    catalog: [],
    unsupported_policies: {},
    registered: [],
    active_model_id: null,
    active_model: null,
    has_active_translation_job: false,
    managed_models_dir: "C:\\models",
    downloads: [],
    server_match: null,
  })),
  uploadPdfDocument: vi.fn(),
  fetchDocumentPdfBytes: vi.fn(async () => ({
    data: new Uint8Array([37, 80, 68, 70]),
    httpHeaders: { "X-PaperBridge-Token": "tok-test" },
  })),
  parseDocumentBlocks: vi.fn(async () => []),
  fetchProtectionRegions: vi.fn(async () => []),
  fetchBlockSplits: vi.fn(async () => []),
  fetchDocument: vi.fn(),
  startTranslationJob: vi.fn(),
  fetchJob: vi.fn(),
  fetchRecentJobs: vi.fn(async () => []),
  fetchDocumentBlocks: vi.fn(async (): Promise<Block[]> => []),
  fetchJobIssues: vi.fn(async () => []),
  fetchJobArtifacts: vi.fn(async () => []),
  fetchArtifactPdfBytes: vi.fn(async () => ({
    data: new Uint8Array([37, 80, 68, 70, 45]),
    httpHeaders: { "X-PaperBridge-Token": "tok-test" },
  })),
  fetchModelDownload: vi.fn(),
  cancelTranslationJob: vi.fn(),
  resumeTranslationJob: vi.fn(),
  saveBlockManualEdit: vi.fn(),
  retranslateSpecificBlocks: vi.fn(),
  retypesetJob: vi.fn(),
  downloadArtifactFile: vi.fn(),
  saveArtifactViaNativeDialog: vi.fn(),
  saveArtifactWithPicker: vi.fn(),
  createGlossary: vi.fn(),
  updateGlossary: vi.fn(),
  deleteGlossary: vi.fn(),
  createProtectionRegion: vi.fn(),
  deleteProtectionRegion: vi.fn(),
  createBlockSplit: vi.fn(),
  deleteBlockSplit: vi.fn(),
  previewBlockSplit: vi.fn(),
  updateBlockProtection: vi.fn(),
  reapplyAutoProtection: vi.fn(),
  selectActiveModel: vi.fn(),
  registerLocalModel: vi.fn(),
  browseLocalModelFile: vi.fn(),
  browseManagedModelsDir: vi.fn(),
  updateManagedModelsDir: vi.fn(),
  deleteRegisteredModel: vi.fn(),
  startModelDownload: vi.fn(),
  cancelModelDownload: vi.fn(),
  restartLlamaServerForActiveModel: vi.fn(),
  purgeRuntimeTempData: vi.fn(),
  rotateSessionToken: vi.fn(),
  checkSystemUpdate: vi.fn(),
  applySystemUpdate: vi.fn(),
}));

vi.mock("../api/client", () => ({
  ApiHttpError: class ApiHttpError extends Error {
    status: number;
    detail: string;
    constructor(status: number, detail: string) {
      super(`API Error (${status}): ${detail}`);
      this.name = "ApiHttpError";
      this.status = status;
      this.detail = detail;
    }
  },
  ...mockApi,
}));

vi.mock("../components/PdfPageCanvas", () => ({
  PdfPageCanvas: ({ children }: { children?: React.ReactNode }) => (
    <div data-testid="mock-pdf-canvas">{children}</div>
  ),
}));

import { ApiHttpError } from "../api/client";
import { App } from "../App";
import {
  DEFAULT_DOCUMENT_TITLE,
  JOB_STATE_LABEL_JA,
  STAGE_CODE_LABEL_JA,
  formatDocumentTitle,
  formatEstimatedCompletionTime,
  formatJobActionError,
  formatJobStateBadgeText,
  getCompletionDisplay,
} from "../utils/jobStatusText";

const BASE_DOC: Document = {
  id: "doc-feedback-1",
  original_filename: "paper.pdf",
  safe_storage_path: "/tmp/paper.pdf",
  sha256_hash: "abc123",
  file_size_bytes: 1024,
  page_count: 5,
  pages: [
    {
      document_id: "doc-feedback-1",
      page_index: 0,
      width_pt: 595,
      height_pt: 842,
      rotation_deg: 0,
      media_box: [0, 0, 595, 842],
      crop_box: [0, 0, 595, 842],
      has_extractable_text: true,
      is_scanned_like: false,
      cid_ratio: 0,
      column_count: 1,
    },
  ],
  is_scanned_pdf: false,
  is_corrupted: false,
  is_encrypted: false,
  extractable_Sync_status: "ok",
  unsupported_reason: null,
  protection_revision: 0,
  edit_revision: 0,
  created_at: "2026-12-13T05:00:00Z",
};

const BASE_CFG: TranslationJobConfig = {
  page_range_spec: null,
  source_lang: "en",
  target_lang: "ja",
  form: "plain",
  model_id: "plamo-3-translate-0.8b-q4_k_m",
  model_name: "plamo-3-translate-0.8b-Q4_K_M",
  model_sha256: null,
  quantization: "Q4_K_M",
  context_length: 8192,
  translate_captions: true,
  translate_tables: false,
  translate_references: false,
  translate_figures: false,
  min_font_size_pt: 8,
  glossary_id: null,
  output_mono_pdf: true,
  output_dual_pdf: true,
  only_roundtrip_preservation: false,
  pause_for_review: false,
  use_mock_translator: true,
};

const SAMPLE_BLOCK: Block = {
  id: "blk-fb-1",
  page_index: 0,
  bbox: [50, 100, 300, 140],
  kind: "paragraph",
  reading_order: 0,
  column_index: 0,
  source_text: "Sample paragraph.",
  masked_source_text: "Sample paragraph.",
  protected_items: [],
  translation_text: "サンプル段落。",
  manual_translation_text: null,
  translation_provenance: "model",
  translation_is_mock: true,
  status: "translated",
  font_size_pt: 10,
  fitted_font_size_pt: null,
  protection_source: "auto",
  semantic_category: "body",
  protection_reason: "",
  protection_rule_id: "",
  protection_confidence: "high",
  user_protection_override: null,
  is_uncertain_region: false,
  edit_revision: 0,
  warnings: [],
  needs_retranslation: false,
  manual_validation_errors: [],
  manual_validation_warnings: [],
};

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: "job-fb-1",
    document_id: BASE_DOC.id,
    state: "translating",
    current_stage: "Stage 8: translating",
    stage_code: "translating",
    stage_detail: "Stage 8: 45/100 ブロック",
    progress_percent: 45,
    estimated_remaining_seconds: 180,
    config: BASE_CFG,
    total_pages: 5,
    processed_pages: 2,
    total_blocks: 100,
    processed_blocks: 45,
    retry_count: 0,
    warning_count: 0,
    error_message: null,
    original_sha256: "abc123",
    original_hash_verified: true,
    is_mock_run: true,
    cancel_requested: false,
    glossary_version_used: null,
    retypeset_revision: 0,
    based_on_edit_revision: 0,
    based_on_protection_revision: 0,
    applied_block_revisions: {},
    execution_provenance: {},
    created_at: "2026-12-13T05:00:00Z",
    started_at: "2026-12-13T05:00:05Z",
    updated_at: "2026-12-13T05:02:00Z",
    completed_at: null,
    ...overrides,
  };
}

describe("jobStatusText helpers", () => {
  it("provides Japanese labels for all 12 JobState values and typesetting substages", () => {
    const allStates: JobState[] = [
      "created",
      "preflight",
      "parsing",
      "awaiting_review",
      "translating",
      "validating",
      "typesetting",
      "completed",
      "completed_with_warnings",
      "failed",
      "canceled",
      "interrupted",
    ];
    for (const st of allStates) {
      expect(JOB_STATE_LABEL_JA[st]).toBeTruthy();
      expect(formatJobStateBadgeText({ state: st })).toBe(
        `状態: ${JOB_STATE_LABEL_JA[st]}`
      );
    }

    expect(JOB_STATE_LABEL_JA.completed_with_warnings).toBe("完了");
    expect(STAGE_CODE_LABEL_JA.completed_with_warnings).toBe("完了");

    expect(
      formatJobStateBadgeText({ state: "typesetting", stage_code: "exporting" })
    ).toBe("状態: 組版中（PDF出力）");
    expect(
      formatJobStateBadgeText({ state: "typesetting", stage_code: "visual_verify" })
    ).toBe("状態: 組版中（表示確認）");
    expect(
      formatJobStateBadgeText({ state: "typesetting", stage_code: "layout_metrics" })
    ).toBe("状態: 組版中（レイアウト計測）");
    expect(
      formatJobStateBadgeText({ state: "typesetting", stage_code: "typesetting" })
    ).toBe("状態: 組版中");
  });

  it("formats estimated completion clock time for same-day and next-day", () => {
    const baseSameDay = new Date(2026, 11, 13, 14, 5, 0).getTime();
    expect(formatEstimatedCompletionTime(30 * 60, baseSameDay)).toBe(
      "14:35ごろ完了"
    );

    const baseLateNight = new Date(2026, 11, 13, 23, 35, 0).getTime();
    expect(formatEstimatedCompletionTime(9 * 60 * 60 + 30 * 60, baseLateNight)).toBe(
      "明日 9:05ごろ完了"
    );

    expect(formatEstimatedCompletionTime(null, baseSameDay)).toBeNull();
    expect(formatEstimatedCompletionTime(-5, baseSameDay)).toBeNull();
  });

  it("formats browser document.title for active, completed, warning, and idle states", () => {
    expect(formatDocumentTitle(null)).toBe(DEFAULT_DOCUMENT_TITLE);
    expect(
      formatDocumentTitle(makeJob({ state: "translating", progress_percent: 45 }))
    ).toBe("(45%) PaperBridge");
    expect(formatDocumentTitle(makeJob({ state: "completed" }))).toBe(
      "✓ 完了 - PaperBridge"
    );
    expect(
      formatDocumentTitle(makeJob({ state: "completed_with_warnings" }))
    ).toBe("✓ 完了 - PaperBridge");
    expect(formatDocumentTitle(makeJob({ state: "failed" }))).toBe(
      "! 失敗 - PaperBridge"
    );
    expect(formatDocumentTitle(makeJob({ state: "canceled" }))).toBe(
      "停止済み - PaperBridge"
    );
    expect(formatDocumentTitle(makeJob({ state: "interrupted" }))).toBe(
      "一時停止中 - PaperBridge"
    );
  });

  it("formats 409 ModelMismatchConflict, other 409, 400, 404, and network errors cleanly", () => {
    const mismatchMsg = formatJobActionError(
      "resume",
      new ApiHttpError(409, "ModelMismatchConflict: mismatch"),
      "PLaMo 3 Translate 0.8B"
    );
    expect(mismatchMsg).toContain("モデルが前回と違います");
    expect(mismatchMsg).toContain("PLaMo 3 Translate 0.8B");
    expect(mismatchMsg).toContain("画面4");
    expect(mismatchMsg).toContain("mismatch");

    const mismatchJaMsg = formatJobActionError(
      "resume",
      new ApiHttpError(
        409,
        "ModelMismatchConflict: llama-server が読み込んでいるモデルと選択中のモデルが一致しません。"
      )
    );
    expect(mismatchJaMsg).toContain("モデルが前回と違います");
    expect(mismatchJaMsg).toContain(
      "llama-server が読み込んでいるモデルと選択中のモデルが一致しません。"
    );

    const conflictMsg = formatJobActionError(
      "cancel",
      new ApiHttpError(409, "JobConflict: active")
    );
    expect(conflictMsg).toContain("停止できませんでした");
    expect(conflictMsg).toContain("別の処理が進行中");

    const badReqMsg = formatJobActionError(
      "retranslate",
      new ApiHttpError(400, "無効なブロックIDです")
    );
    expect(badReqMsg).toContain("部分再翻訳できませんでした");
    expect(badReqMsg).toContain("無効なブロックIDです");

    const notFoundMsg = formatJobActionError(
      "resume",
      new ApiHttpError(404, "Job not found")
    );
    expect(notFoundMsg).toContain("対象のジョブが見つかりません");

    const netMsg = formatJobActionError(
      "cancel",
      new TypeError("Failed to fetch")
    );
    expect(netMsg).toContain("サーバーに接続できないため停止できませんでした");
  });

  it("classifies completion display tiers across count, ratio, zero-denominator, and fallback/warning_count boundaries", () => {
    // completed state is always plain
    expect(
      getCompletionDisplay({
        state: "completed",
        warning_count: 10,
        total_blocks: 20,
        execution_provenance: { fallback_original_blocks: 10 },
      })
    ).toEqual({ tier: "plain", fallbackCount: 0, ratio: 0 });

    // count <= 3 is always plain even if ratio >= 20%
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 3,
        total_blocks: 10,
        execution_provenance: { fallback_original_blocks: 3 },
      })
    ).toEqual({ tier: "plain", fallbackCount: 3, ratio: 0.3 });

    // count > 3 but ratio < 5% -> plain
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 4,
        total_blocks: 100,
        execution_provenance: { fallback_original_blocks: 4 },
      })
    ).toEqual({ tier: "plain", fallbackCount: 4, ratio: 0.04 });

    // ratio === 5% (and count > 3) -> note
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 4,
        total_blocks: 80,
        execution_provenance: { fallback_original_blocks: 4 },
      })
    ).toEqual({ tier: "note", fallbackCount: 4, ratio: 0.05 });

    // 5% <= ratio < 20% (with protected_skip_blocks subtracted from denominator) -> note
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 19,
        total_blocks: 120,
        execution_provenance: {
          fallback_original_blocks: 19,
          protected_skip_blocks: 20,
        },
      })
    ).toEqual({ tier: "note", fallbackCount: 19, ratio: 0.19 });

    // ratio === 20% -> attention
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 20,
        total_blocks: 120,
        execution_provenance: {
          fallback_original_blocks: 20,
          protected_skip_blocks: 20,
        },
      })
    ).toEqual({ tier: "attention", fallbackCount: 20, ratio: 0.2 });

    // denominator <= 0 -> plain with ratio 0
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 5,
        total_blocks: 20,
        execution_provenance: {
          fallback_original_blocks: 5,
          protected_skip_blocks: 25,
        },
      })
    ).toEqual({ tier: "plain", fallbackCount: 5, ratio: 0 });
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 5,
        total_blocks: 0,
      })
    ).toEqual({ tier: "plain", fallbackCount: 5, ratio: 0 });

    // falls back to warning_count when fallback_original_blocks is undefined,
    // but respects explicit fallback_original_blocks = 0 via nullish coalescing
    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 10,
        total_blocks: 100,
      })
    ).toEqual({ tier: "note", fallbackCount: 10, ratio: 0.1 });

    expect(
      getCompletionDisplay({
        state: "completed_with_warnings",
        warning_count: 10,
        total_blocks: 100,
        execution_provenance: { fallback_original_blocks: 0 },
      })
    ).toEqual({ tier: "plain", fallbackCount: 0, ratio: 0 });
  });
});

describe("Screen3ProgressReview UI feedback & App integration", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    document.title = DEFAULT_DOCUMENT_TITLE;
  });

  afterEach(() => {
    vi.useRealTimers();
    document.title = DEFAULT_DOCUMENT_TITLE;
  });

  it("renders Japanese state badge, internal state in drawer, external completion time, and disconnected stale state", () => {
    const nowSpy = vi
      .spyOn(Date, "now")
      .mockReturnValue(new Date(2026, 11, 13, 14, 0, 0).getTime());

    const job = makeJob({
      state: "typesetting",
      stage_code: "exporting",
      current_stage: "exporting_mono_pdf",
      stage_detail: "日本語PDFを出力しています",
      estimated_remaining_seconds: 300,
    });

    const { rerender } = render(
      <Screen3ProgressReview
        document={BASE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={job}
        blocks={[SAMPLE_BLOCK]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        jobActionError="モデルが前回と違います。画面4で「PLaMo 3 Translate 0.8B」に戻すか、新規ジョブで開始してください。"
        isPollDisconnected={false}
        lastPollUpdatedAtMs={new Date(2026, 11, 13, 13, 59, 0).getTime()}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn(async () => {})}
        onResumeJob={vi.fn(async () => {})}
        onSaveManualEdit={vi.fn(async () => SAMPLE_BLOCK)}
        onRetranslateBlock={vi.fn(async () => {})}
        onRetypesetJob={vi.fn(async () => {})}
        onDownloadArtifact={vi.fn(async () => {})}
      />
    );

    expect(screen.getByTestId("job-state-badge")).toHaveTextContent(
      "状態: 組版中（PDF出力）"
    );
    expect(screen.getByTestId("job-internal-state")).toHaveTextContent(
      "state=typesetting / stage_code=exporting / current_stage=exporting_mono_pdf"
    );
    expect(screen.getByTestId("job-completion-time")).toHaveTextContent(
      "14:05ごろ完了"
    );
    expect(screen.getByTestId("job-eta")).not.toHaveTextContent("14:05ごろ完了");
    expect(screen.getByTestId("job-action-error-banner")).toHaveClass(
      "alert-error"
    );
    expect(screen.queryByTestId("poll-disconnected-banner")).toBeNull();

    rerender(
      <Screen3ProgressReview
        document={BASE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={job}
        blocks={[SAMPLE_BLOCK]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        jobActionError={null}
        isPollDisconnected={true}
        lastPollUpdatedAtMs={new Date(2026, 11, 13, 14, 2, 0).getTime()}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn(async () => {})}
        onResumeJob={vi.fn(async () => {})}
        onSaveManualEdit={vi.fn(async () => SAMPLE_BLOCK)}
        onRetranslateBlock={vi.fn(async () => {})}
        onRetypesetJob={vi.fn(async () => {})}
        onDownloadArtifact={vi.fn(async () => {})}
      />
    );

    const warnBanner = screen.getByTestId("poll-disconnected-banner");
    expect(warnBanner).toHaveClass("alert-warning");
    expect(warnBanner).toHaveTextContent("サーバーと通信できません（最終更新 14:02）");
    expect(warnBanner).toHaveTextContent("『起動する』から再起動すると、続きから再開できます");
    expect(screen.getByTestId("job-eta")).toHaveTextContent("残り時間の目安（最終値）");
    expect(screen.getByText("進捗（最終値）")).toBeInTheDocument();
    expect(screen.queryByTestId("job-completion-time")).toBeNull();
    const progressFill = screen
      .getByTestId("job-progress-bar")
      .querySelector(".progress-bar-fill");
    expect(progressFill).toHaveClass("is-stale");

    nowSpy.mockRestore();
  });

  it("shows poll disconnect warning after >5 consecutive failures and clears on recovery, while syncing document.title", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runningJob = makeJob({ state: "translating", progress_percent: 45 });
    const doneJob = makeJob({
      state: "completed_with_warnings",
      progress_percent: 100,
      completed_at: "2026-12-13T05:05:00Z",
    });

    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocumentBlocks.mockResolvedValue([SAMPLE_BLOCK]);
    mockApi.startTranslationJob.mockResolvedValue(runningJob);
    mockApi.fetchJob.mockResolvedValue(runningJob);

    const { unmount } = render(<App />);

    const fileInput = screen.getByTestId("pdf-file-input") as HTMLInputElement;
    const file = new File(["%PDF"], "paper.pdf", { type: "application/pdf" });
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [file] } });
    });

    await waitFor(() => expect(screen.getByTestId("start-job-btn")).toBeEnabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("start-job-btn"));
    });

    await waitFor(() =>
      expect(screen.getByTestId("screen3-progress-review")).toBeInTheDocument()
    );
    expect(document.title).toBe("(45%) PaperBridge");

    // Navigate to Screen 1: title continues to reflect running job
    await act(async () => {
      fireEvent.click(screen.getByTestId("nav-screen1-btn"));
    });
    expect(document.title).toBe("(45%) PaperBridge");

    await act(async () => {
      fireEvent.click(screen.getByTestId("nav-screen3-btn"));
    });

    // Simulate 5 consecutive poll failures (<= 5 -> no disconnect banner yet)
    mockApi.fetchJob.mockRejectedValue(new TypeError("Failed to fetch"));
    for (let i = 0; i < 5; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(800);
      });
    }
    expect(screen.queryByTestId("poll-disconnected-banner")).toBeNull();

    // 6th consecutive failure (> 5) -> disconnect banner appears
    await act(async () => {
      await vi.advanceTimersByTimeAsync(800);
    });
    expect(screen.getByTestId("poll-disconnected-banner")).toBeInTheDocument();

    // Server recovers -> banner clears and title updates on completion
    mockApi.fetchJob.mockResolvedValue(doneJob);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(800);
    });
    await waitFor(() =>
      expect(screen.queryByTestId("poll-disconnected-banner")).toBeNull()
    );
    expect(document.title).toBe("✓ 完了 - PaperBridge");

    unmount();
    expect(document.title).toBe(DEFAULT_DOCUMENT_TITLE);
  });

  it("displays jobActionError on cancel/resume/retranslate failures and clears it when retried", async () => {
    const runningJob = makeJob({ state: "translating", progress_percent: 30 });
    const interruptedJob = makeJob({
      state: "interrupted",
      progress_percent: 30,
      error_message: "推論サーバー接続中断（再開可能）: Connection refused",
    });

    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocumentBlocks.mockResolvedValue([SAMPLE_BLOCK]);
    mockApi.startTranslationJob.mockResolvedValue(runningJob);
    mockApi.fetchJob.mockResolvedValue(runningJob);

    render(<App />);

    const fileInput = screen.getByTestId("pdf-file-input") as HTMLInputElement;
    const file = new File(["%PDF"], "paper.pdf", { type: "application/pdf" });
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [file] } });
    });

    await waitFor(() => expect(screen.getByTestId("start-job-btn")).toBeEnabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("start-job-btn"));
    });

    await waitFor(() =>
      expect(screen.getByTestId("cancel-job-btn")).toBeInTheDocument()
    );

    // 1. Cancel fails with 409 JobConflict
    mockApi.cancelTranslationJob.mockRejectedValueOnce(
      new ApiHttpError(409, "JobConflict: busy")
    );
    await act(async () => {
      fireEvent.click(screen.getByTestId("cancel-job-btn"));
    });
    expect(screen.getByTestId("job-action-error-banner")).toHaveTextContent(
      "停止できませんでした"
    );

    // 2. Cancel succeeds -> job transitions to interrupted, error clears
    mockApi.cancelTranslationJob.mockResolvedValueOnce(interruptedJob);
    mockApi.fetchJob.mockResolvedValue(interruptedJob);
    await act(async () => {
      fireEvent.click(screen.getByTestId("cancel-job-btn"));
    });
    await waitFor(() =>
      expect(screen.queryByTestId("job-action-error-banner")).toBeNull()
    );

    // 3. Resume fails with 409 ModelMismatchConflict
    mockApi.resumeTranslationJob.mockRejectedValueOnce(
      new ApiHttpError(409, "ModelMismatchConflict: mismatch")
    );
    await act(async () => {
      fireEvent.click(screen.getByTestId("resume-job-btn"));
    });
    expect(screen.getByTestId("job-action-error-banner")).toHaveTextContent(
      "モデルが前回と違います"
    );
    expect(screen.getByTestId("job-action-error-banner")).toHaveTextContent(
      "PLaMo 3 Translate 0.8B"
    );

    // 4. Retranslate block fails with 400 -> error updates, then clears on success
    mockApi.retranslateSpecificBlocks.mockRejectedValueOnce(
      new ApiHttpError(400, "対象ブロックが無効です")
    );
    await act(async () => {
      fireEvent.click(screen.getByTestId("retranslate-block-btn"));
    });
    expect(screen.getByTestId("job-action-error-banner")).toHaveTextContent(
      "部分再翻訳できませんでした"
    );
    expect(screen.getByTestId("job-action-error-banner")).toHaveTextContent(
      "対象ブロックが無効です"
    );

    mockApi.retranslateSpecificBlocks.mockResolvedValueOnce(runningJob);
    mockApi.fetchJob.mockResolvedValue(runningJob);
    await act(async () => {
      fireEvent.click(screen.getByTestId("retranslate-block-btn"));
    });
    await waitFor(() =>
      expect(screen.queryByTestId("job-action-error-banner")).toBeNull()
    );
  });

  it("aborts unresponsive fetchJob polls after 5000ms and counts them as consecutive failures", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runningJob = makeJob({ state: "translating", progress_percent: 45 });

    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocumentBlocks.mockResolvedValue([SAMPLE_BLOCK]);
    mockApi.startTranslationJob.mockResolvedValue(runningJob);
    mockApi.fetchJob.mockResolvedValue(runningJob);

    render(<App />);

    const fileInput = screen.getByTestId("pdf-file-input") as HTMLInputElement;
    const file = new File(["%PDF"], "paper.pdf", { type: "application/pdf" });
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [file] } });
    });

    await waitFor(() => expect(screen.getByTestId("start-job-btn")).toBeEnabled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("start-job-btn"));
    });

    await waitFor(() =>
      expect(screen.getByTestId("screen3-progress-review")).toBeInTheDocument()
    );

    mockApi.fetchJob.mockImplementation(
      (_jobId: string, options?: { signal?: AbortSignal }) =>
        new Promise((_resolve, reject) => {
          const signal = options?.signal;
          if (!signal) return;
          if (signal.aborted) {
            reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
            return;
          }
          signal.addEventListener(
            "abort",
            () => {
              reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
            },
            { once: true }
          );
        })
    );

    // 5 consecutive hanging polls (each 800ms interval + 5000ms timeout) -> still <= 5
    for (let i = 0; i < 5; i += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(800 + 5000);
      });
    }
    expect(screen.queryByTestId("poll-disconnected-banner")).toBeNull();

    // 6th hanging poll times out -> > 5 failures -> disconnect banner appears
    await act(async () => {
      await vi.advanceTimersByTimeAsync(800 + 5000);
    });
    expect(screen.getByTestId("poll-disconnected-banner")).toBeInTheDocument();
  });
});
