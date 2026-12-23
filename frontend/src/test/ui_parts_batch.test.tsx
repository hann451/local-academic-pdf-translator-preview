import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type {
  Block,
  CatalogModel,
  Document,
  ExportArtifact,
  Glossary,
  Job,
  JobState,
  ModelsOverviewResponse,
  SystemDiagnostics,
  TranslationJobConfig,
} from "../types/api";
import { LAST_JOB_STORAGE_KEY } from "../utils/lastJobStorage";

const mockApi = vi.hoisted(() => ({
  ensureSessionToken: vi.fn(),
  fetchGlossaries: vi.fn(),
  fetchSystemDiagnostics: vi.fn(),
  fetchModelsOverview: vi.fn(),
  uploadPdfDocument: vi.fn(),
  fetchDocumentPdfBytes: vi.fn(),
  parseDocumentBlocks: vi.fn(),
  fetchProtectionRegions: vi.fn(),
  fetchBlockSplits: vi.fn(),
  fetchDocument: vi.fn(),
  startTranslationJob: vi.fn(),
  fetchJob: vi.fn(),
  fetchRecentJobs: vi.fn(),
  fetchDocumentBlocks: vi.fn(),
  fetchJobIssues: vi.fn(),
  fetchJobArtifacts: vi.fn(),
  fetchArtifactPdfBytes: vi.fn(),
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

function resetMockApi() {
  for (const fn of Object.values(mockApi)) {
    fn.mockReset();
  }
  mockApi.ensureSessionToken.mockImplementation(async () => "tok-ui-parts");
  mockApi.fetchGlossaries.mockImplementation(async (): Promise<Glossary[]> => []);
  mockApi.fetchSystemDiagnostics.mockImplementation(
    async (): Promise<SystemDiagnostics> => ({
      os_name: "Linux",
      os_version: "6.8",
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
    })
  );
  mockApi.fetchModelsOverview.mockImplementation(
    async (): Promise<ModelsOverviewResponse> => ({
      catalog: [],
      unsupported_policies: {},
      registered: [],
      active_model_id: null,
      active_model: null,
      has_active_translation_job: false,
      managed_models_dir: "C:\\models",
      downloads: [],
      server_match: null,
    })
  );
  mockApi.fetchDocumentPdfBytes.mockImplementation(async () => ({
    data: new Uint8Array([37, 80, 68, 70]),
    httpHeaders: { "X-PaperBridge-Token": "tok-ui-parts" },
  }));
  mockApi.parseDocumentBlocks.mockImplementation(async () => []);
  mockApi.fetchProtectionRegions.mockImplementation(async () => []);
  mockApi.fetchBlockSplits.mockImplementation(async () => []);
  mockApi.fetchRecentJobs.mockImplementation(async () => []);
  mockApi.fetchDocumentBlocks.mockImplementation(async (): Promise<Block[]> => []);
  mockApi.fetchJobIssues.mockImplementation(async () => []);
  mockApi.fetchJobArtifacts.mockImplementation(async () => []);
  mockApi.fetchArtifactPdfBytes.mockImplementation(async () => ({
    data: new Uint8Array([37, 80, 68, 70, 45]),
    httpHeaders: { "X-PaperBridge-Token": "tok-ui-parts" },
  }));
}

beforeEach(() => {
  resetMockApi();
  window.localStorage.clear();
});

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
import { ModelSelectionPanel } from "../components/ModelSelectionPanel";
import { Screen3ProgressReview } from "../components/Screen3ProgressReview";
import { Screen4GlossaryDiagnostics } from "../components/Screen4GlossaryDiagnostics";

const BASE_DOC: Document = {
  id: "doc-uiparts-1",
  original_filename: "paper.pdf",
  safe_storage_path: "/tmp/paper.pdf",
  sha256_hash: "abc123",
  file_size_bytes: 1024,
  page_count: 4,
  pages: [
    {
      document_id: "doc-uiparts-1",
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
  created_at: "2026-12-17T00:00:00Z",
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

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: "job-uiparts-1",
    document_id: BASE_DOC.id,
    state: "translating",
    current_stage: "Stage 8: translating",
    stage_code: "translating",
    stage_detail: "翻訳中",
    progress_percent: 50,
    estimated_remaining_seconds: 120,
    config: BASE_CFG,
    total_pages: 4,
    processed_pages: 2,
    total_blocks: 10,
    processed_blocks: 5,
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
    created_at: "2026-12-17T00:00:00Z",
    started_at: "2026-12-17T00:00:05Z",
    updated_at: "2026-12-17T00:01:00Z",
    completed_at: null,
    ...overrides,
  };
}

const SAMPLE_GLOSSARY: Glossary = {
  id: "gls-uiparts-1",
  name: "ML Glossary",
  source_lang: "en",
  target_lang: "ja",
  version: 1,
  entries: [{ source: "gradient", target: "勾配", notes: null }],
  updated_at: "2026-12-17T00:00:00Z",
};

const SAMPLE_DIAG: SystemDiagnostics = {
  os_name: "Linux",
  os_version: "6.8",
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
};

describe("AlertDialog for Screen 4 destructive actions", () => {
  it("supports cancel, Esc (ignored while busy), Tab/Shift+Tab trap, busy backdrop ignore, confirm, focus return (and fallback after glossary delete), and failure stays open with role=alert", async () => {
    let resolveDelete: (() => void) | null = null;
    const onDeleteGlossary = vi
      .fn()
      .mockRejectedValueOnce(new Error("削除に失敗しました: 409 Conflict"))
      .mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            resolveDelete = resolve;
          })
      );
    const onPurgeTempData = vi.fn().mockResolvedValue("C:\\runtime\\working");
    const onRotateToken = vi.fn().mockResolvedValue(undefined);

    render(
      <Screen4GlossaryDiagnostics
        glossaries={[SAMPLE_GLOSSARY]}
        diagnostics={SAMPLE_DIAG}
        hasProbedLlama={true}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={onDeleteGlossary}
        onPurgeTempData={onPurgeTempData}
        onRotateToken={onRotateToken}
      />
    );

    // 1. Glossary delete: open -> initial focus on cancel -> Tab/Shift+Tab wraps inside -> cancel & backdrop click return focus
    const deleteBtn = screen.getByTestId("delete-glossary-btn");
    deleteBtn.focus();
    fireEvent.click(deleteBtn);

    const deleteDialog = screen.getByTestId("delete-glossary-dialog");
    const cancelBtn = screen.getByTestId("delete-glossary-cancel-btn");
    const confirmBtn = screen.getByTestId("delete-glossary-confirm-btn");
    expect(deleteDialog).toHaveAttribute("role", "alertdialog");
    expect(deleteDialog).toHaveAttribute("aria-modal", "true");
    expect(deleteDialog).toHaveAttribute("tabindex", "-1");
    expect(document.activeElement).toBe(cancelBtn);
    expect(onDeleteGlossary).not.toHaveBeenCalled();

    // Shift+Tab on first focusable wraps to last focusable (confirm)
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(confirmBtn);
    // Tab on last focusable wraps back to first focusable (cancel)
    fireEvent.keyDown(document, { key: "Tab" });
    expect(document.activeElement).toBe(cancelBtn);

    fireEvent.click(cancelBtn);
    expect(screen.queryByTestId("delete-glossary-dialog")).toBeNull();
    expect(document.activeElement).toBe(deleteBtn);
    expect(onDeleteGlossary).not.toHaveBeenCalled();

    // Backdrop click closes when not busy
    fireEvent.click(deleteBtn);
    const idleBackdrop = screen.getByTestId("delete-glossary-dialog").parentElement!;
    fireEvent.click(idleBackdrop);
    expect(screen.queryByTestId("delete-glossary-dialog")).toBeNull();
    expect(document.activeElement).toBe(deleteBtn);

    // 2. Esc closes when not busy and returns focus
    deleteBtn.focus();
    fireEvent.click(deleteBtn);
    expect(screen.getByTestId("delete-glossary-dialog")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByTestId("delete-glossary-dialog")).toBeNull();
    expect(document.activeElement).toBe(deleteBtn);

    // 3. Failure keeps dialog open, renders role=alert error inside dialog, and returns focus inside dialog
    fireEvent.click(deleteBtn);
    fireEvent.click(screen.getByTestId("delete-glossary-confirm-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("delete-glossary-error")).toHaveAttribute(
        "role",
        "alert"
      );
    });
    expect(screen.getByTestId("delete-glossary-error")).toHaveTextContent(
      "削除に失敗しました: 409 Conflict"
    );
    expect(screen.getByTestId("delete-glossary-dialog")).toBeInTheDocument();
    expect(
      screen.getByTestId("delete-glossary-dialog").contains(document.activeElement)
    ).toBe(true);
    expect(document.activeElement).toBe(screen.getByTestId("delete-glossary-cancel-btn"));

    // 4. Retry confirm while pending: focus moves to dialog container (not body), Tab/Shift+Tab trapped, Esc & backdrop click ignored;
    //    on resolve, trigger unmounts so focus falls back to new-glossary-btn
    fireEvent.click(screen.getByTestId("delete-glossary-confirm-btn"));
    expect(screen.getByTestId("delete-glossary-confirm-btn")).toBeDisabled();
    expect(screen.getByTestId("delete-glossary-cancel-btn")).toBeDisabled();
    const busyDialog = screen.getByTestId("delete-glossary-dialog");
    expect(document.activeElement).toBe(busyDialog);
    expect(document.activeElement).not.toBe(document.body);

    const busyTabEvent = new KeyboardEvent("keydown", {
      key: "Tab",
      bubbles: true,
      cancelable: true,
    });
    document.dispatchEvent(busyTabEvent);
    expect(busyTabEvent.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(busyDialog);

    const busyShiftTabEvent = new KeyboardEvent("keydown", {
      key: "Tab",
      shiftKey: true,
      bubbles: true,
      cancelable: true,
    });
    document.dispatchEvent(busyShiftTabEvent);
    expect(busyShiftTabEvent.defaultPrevented).toBe(true);
    expect(document.activeElement).toBe(busyDialog);

    fireEvent.click(busyDialog.parentElement!);
    expect(screen.getByTestId("delete-glossary-dialog")).toBeInTheDocument();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.getByTestId("delete-glossary-dialog")).toBeInTheDocument();

    await act(async () => {
      resolveDelete?.();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.queryByTestId("delete-glossary-dialog")).toBeNull();
    });
    expect(screen.queryByTestId("delete-glossary-btn")).toBeNull();
    expect(document.activeElement).toBe(screen.getByTestId("new-glossary-btn"));

    // 5. Purge temp data & rotate token require confirmation and return focus to trigger button
    const rotateBtn = screen.getByTestId("rotate-token-btn");
    rotateBtn.focus();
    fireEvent.click(rotateBtn);
    expect(onRotateToken).not.toHaveBeenCalled();
    expect(screen.getByTestId("rotate-token-dialog")).toBeInTheDocument();
    expect(document.activeElement).toBe(
      screen.getByTestId("rotate-token-cancel-btn")
    );
    fireEvent.click(screen.getByTestId("rotate-token-confirm-btn"));
    await waitFor(() => {
      expect(screen.queryByTestId("rotate-token-dialog")).toBeNull();
    });
    expect(onRotateToken).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(rotateBtn);

    const purgeBtn = screen.getByTestId("purge-temp-btn");
    purgeBtn.focus();
    fireEvent.click(purgeBtn);
    expect(onPurgeTempData).not.toHaveBeenCalled();
    expect(screen.getByTestId("purge-temp-dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("purge-temp-cancel-btn"));
    expect(screen.queryByTestId("purge-temp-dialog")).toBeNull();
    expect(onPurgeTempData).not.toHaveBeenCalled();
    expect(document.activeElement).toBe(purgeBtn);

    fireEvent.click(purgeBtn);
    fireEvent.click(screen.getByTestId("purge-temp-confirm-btn"));
    await waitFor(() => {
      expect(screen.queryByTestId("purge-temp-dialog")).toBeNull();
    });
    expect(onPurgeTempData).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(purgeBtn);
  });

  it("disables purge-temp-btn while translation job is active and renders 409 error inside AlertDialog", async () => {
    const onPurgeTempData = vi
      .fn()
      .mockRejectedValueOnce(new ApiHttpError(409, "翻訳ジョブ実行中は一時作業データを削除できません。"));

    const { rerender } = render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        hasActiveTranslationJob={true}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={onPurgeTempData}
        onRotateToken={vi.fn()}
      />
    );

    const purgeBtnDisabled = screen.getByTestId("purge-temp-btn") as HTMLButtonElement;
    expect(purgeBtnDisabled.disabled).toBe(true);
    fireEvent.click(purgeBtnDisabled);
    expect(screen.queryByTestId("purge-temp-dialog")).toBeNull();

    rerender(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        hasActiveTranslationJob={false}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={onPurgeTempData}
        onRotateToken={vi.fn()}
      />
    );

    const purgeBtnEnabled = screen.getByTestId("purge-temp-btn") as HTMLButtonElement;
    expect(purgeBtnEnabled.disabled).toBe(false);
    fireEvent.click(purgeBtnEnabled);
    expect(screen.getByTestId("purge-temp-dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("purge-temp-confirm-btn"));

    await waitFor(() => {
      const dialog = screen.getByTestId("purge-temp-dialog");
      expect(within(dialog).getByRole("alert")).toHaveTextContent("実行中の翻訳ジョブがあるため削除できません");
    });
    expect(screen.getByTestId("purge-temp-dialog")).toBeInTheDocument();
  });
});

describe("Translation completion toast", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("shows completion toast once when polling transitions from running to completed", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runningJob = makeJob({ id: "job-toast-1", state: "translating", progress_percent: 60 });
    const completedJob = makeJob({
      id: "job-toast-1",
      state: "completed",
      progress_percent: 100,
      completed_at: "2026-12-17T00:05:00Z",
    });

    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.startTranslationJob.mockResolvedValue(runningJob);
    mockApi.fetchJob
      .mockResolvedValueOnce(runningJob) // initial refreshJobDetails on start
      .mockResolvedValue(completedJob); // poll transitions to completed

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
    // No completion toast yet while running
    expect(screen.getByTestId("toast-viewport")).not.toHaveTextContent(
      "翻訳が完了しました"
    );

    // Advance one poll interval -> transitions to completed -> toast shown once
    await act(async () => {
      await vi.advanceTimersByTimeAsync(850);
    });
    await waitFor(() => {
      expect(screen.getByTestId("toast-viewport")).toHaveTextContent(
        "翻訳が完了しました"
      );
    });

    // Advance additional time -> still only 1 completion toast for this job.id
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1600);
    });
    const completionToasts = screen
      .getAllByTestId("toast-item")
      .filter((el) => el.textContent?.includes("翻訳が完了しました"));
    expect(completionToasts).toHaveLength(1);
  });

  it("shows completion toast via refreshJobDetails/applyJobDetails when refresh sets completed before polling sees transition", async () => {
    const runningJob = makeJob({ id: "job-toast-refresh", state: "translating", progress_percent: 60 });
    const completedJob = makeJob({
      id: "job-toast-refresh",
      state: "completed",
      progress_percent: 100,
      completed_at: "2026-12-17T00:05:00Z",
    });

    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.startTranslationJob.mockResolvedValue(runningJob);
    mockApi.fetchJob.mockResolvedValueOnce(completedJob);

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

    await waitFor(() => {
      expect(screen.getByTestId("screen3-progress-review")).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(screen.getByTestId("toast-viewport")).toHaveTextContent(
        "翻訳が完了しました"
      );
    });
    const completionToasts = screen
      .getAllByTestId("toast-item")
      .filter((el) => el.textContent?.includes("翻訳が完了しました"));
    expect(completionToasts).toHaveLength(1);
  });

  it("shows plain completion toast on active -> completed_with_warnings when fallback count is minor (tier A)", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runningJob = makeJob({ id: "job-toast-warn", state: "translating", progress_percent: 80 });
    const warnJob = makeJob({
      id: "job-toast-warn",
      state: "completed_with_warnings",
      progress_percent: 100,
      warning_count: 2,
      completed_at: "2026-12-17T00:05:00Z",
    });

    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.startTranslationJob.mockResolvedValue(runningJob);
    mockApi.fetchJob
      .mockResolvedValueOnce(runningJob)
      .mockResolvedValue(warnJob);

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

    await act(async () => {
      await vi.advanceTimersByTimeAsync(850);
    });
    await waitFor(() => {
      expect(screen.getByTestId("toast-viewport")).toHaveTextContent(
        "翻訳が完了しました"
      );
    });
    expect(screen.getByTestId("toast-viewport")).not.toHaveTextContent("要確認箇所あり");
  });

  it("shows fallback count in completion toast when tier is note or attention", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const runningJob = makeJob({
      id: "job-toast-fallback-note",
      state: "translating",
      progress_percent: 80,
      total_blocks: 40,
    });
    const warnJob = makeJob({
      id: "job-toast-fallback-note",
      state: "completed_with_warnings",
      progress_percent: 100,
      total_blocks: 40,
      warning_count: 4,
      execution_provenance: { fallback_original_blocks: 4 },
      completed_at: "2026-12-17T00:05:00Z",
    });

    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.startTranslationJob.mockResolvedValue(runningJob);
    mockApi.fetchJob
      .mockResolvedValueOnce(runningJob)
      .mockResolvedValue(warnJob);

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

    await act(async () => {
      await vi.advanceTimersByTimeAsync(850);
    });
    await waitFor(() => {
      expect(screen.getByTestId("toast-viewport")).toHaveTextContent(
        "翻訳が完了しました。4か所は原文のまま残しています"
      );
    });
  });

  it("does NOT show completion toast when restoring or opening an already-completed job, and does NOT double-fire on retypeset", async () => {
    const completedJob = makeJob({
      id: "job-restored-done",
      state: "completed",
      progress_percent: 100,
      updated_at: new Date().toISOString(),
      completed_at: new Date().toISOString(),
    });
    window.localStorage.setItem(
      LAST_JOB_STORAGE_KEY,
      JSON.stringify({
        jobId: completedJob.id,
        documentId: BASE_DOC.id,
        dismissed: false,
      })
    );
    mockApi.fetchJob.mockResolvedValue(completedJob);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.retypesetJob.mockResolvedValue({
      job: { ...completedJob, retypeset_revision: 1 },
      artifacts: [],
      issues: [],
      llm_calls_made: 0,
      requires_reparse_or_retranslate: false,
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("last-job-card")).toBeInTheDocument();
    });
    expect(screen.getByTestId("toast-viewport")).not.toHaveTextContent(
      "翻訳が完了しました"
    );

    fireEvent.click(screen.getByTestId("last-job-open-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("screen3-progress-review")).toBeInTheDocument();
    });
    expect(screen.getByTestId("toast-viewport")).not.toHaveTextContent(
      "翻訳が完了しました"
    );

    await act(async () => {
      fireEvent.click(screen.getByTestId("retypeset-btn"));
    });
    await waitFor(() => {
      expect(screen.getByTestId("toast-viewport")).toHaveTextContent(
        "PDFの再組版が完了しました"
      );
    });
    expect(screen.getByTestId("toast-viewport")).not.toHaveTextContent(
      "翻訳が完了しました"
    );
    expect(screen.getAllByTestId("toast-item")).toHaveLength(1);
  });
});

describe("Diagnostics & Model Catalog loading skeletons and error recovery", () => {
  it("renders diagnostics-loading + diagnostics-skeleton only when !diagnostics && isLoadingDiagnostics && !diagnosticsError, and hides both on error", () => {
    const { rerender } = render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        isLoadingDiagnostics={true}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn()}
        onRotateToken={vi.fn()}
      />
    );
    expect(screen.getByTestId("diagnostics-loading")).toBeInTheDocument();
    expect(screen.getByTestId("diagnostics-skeleton")).toBeInTheDocument();
    expect(screen.getByTestId("diagnostics-loading")).toContainElement(
      screen.getByTestId("diagnostics-skeleton")
    );
    expect(screen.queryByTestId("diagnostics-empty")).toBeNull();

    // Error present -> skeleton & loading wrapper must be absent
    rerender(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        isLoadingDiagnostics={false}
        diagnosticsError="診断APIへの接続に失敗しました"
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn()}
        onRotateToken={vi.fn()}
      />
    );
    expect(screen.queryByTestId("diagnostics-loading")).toBeNull();
    expect(screen.queryByTestId("diagnostics-skeleton")).toBeNull();
    expect(screen.getByTestId("diagnostics-error-banner")).toHaveTextContent(
      "診断APIへの接続に失敗しました"
    );

    // Even if isLoadingDiagnostics is true alongside an error, skeleton remains absent
    rerender(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        isLoadingDiagnostics={true}
        diagnosticsError="診断APIへの接続に失敗しました"
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn()}
        onRotateToken={vi.fn()}
      />
    );
    expect(screen.queryByTestId("diagnostics-loading")).toBeNull();
    expect(screen.queryByTestId("diagnostics-skeleton")).toBeNull();

    // Refreshing while diagnostics data exists -> no skeleton flash
    rerender(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={SAMPLE_DIAG}
        hasProbedLlama={true}
        isLoadingDiagnostics={true}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn()}
        onRotateToken={vi.fn()}
      />
    );
    expect(screen.queryByTestId("diagnostics-loading")).toBeNull();
    expect(screen.queryByTestId("diagnostics-skeleton")).toBeNull();
    expect(screen.getByTestId("diagnostics-dl")).toBeInTheDocument();
  });

  it("renders model-catalog-skeleton when loading and retry button on error", () => {
    const onRefreshModels = vi.fn(async () => {});
    const baseHandlers = {
      activeDownload: null,
      error: null,
      onRefreshModels,
      onBrowseLocalFile: vi.fn(),
      onRegisterLocalModel: vi.fn(),
      onSelectModel: vi.fn(),
      onDeleteModel: vi.fn(),
      onStartDownload: vi.fn(),
      onCancelDownload: vi.fn(),
    };

    const { rerender } = render(
      <ModelSelectionPanel
        overview={null}
        isLoading={true}
        {...baseHandlers}
      />
    );
    expect(screen.getByTestId("model-catalog-skeleton")).toBeInTheDocument();

    rerender(
      <ModelSelectionPanel
        overview={null}
        isLoading={false}
        {...baseHandlers}
        error="モデル一覧の取得に失敗しました"
      />
    );
    expect(screen.queryByTestId("model-catalog-skeleton")).toBeNull();
    expect(screen.getByTestId("model-panel-error")).toHaveTextContent(
      "モデル一覧の取得に失敗しました"
    );
    fireEvent.click(screen.getByTestId("retry-models-btn"));
    expect(onRefreshModels).toHaveBeenCalledWith(false);

    const overview: ModelsOverviewResponse = {
      catalog: [] as CatalogModel[],
      unsupported_policies: {},
      registered: [],
      active_model_id: null,
      active_model: null,
      has_active_translation_job: false,
      managed_models_dir: "/models",
      downloads: [],
      server_match: null,
    };
    rerender(
      <ModelSelectionPanel
        overview={overview}
        isLoading={true}
        {...baseHandlers}
      />
    );
    expect(screen.queryByTestId("model-catalog-skeleton")).toBeNull();
  });

  it("shows skeletons (not empty/not-loaded-yet) while session/diagnostics pending and shows error+retry on session failure", async () => {
    let resolveSession: ((token: string) => void) | null = null;
    mockApi.ensureSessionToken.mockImplementationOnce(
      () =>
        new Promise<string>((resolve) => {
          resolveSession = resolve;
        })
    );

    render(<App />);
    fireEvent.click(screen.getByTestId("nav-screen4-btn"));

    expect(screen.getByTestId("diagnostics-loading")).toBeInTheDocument();
    expect(screen.getByTestId("diagnostics-skeleton")).toBeInTheDocument();
    expect(screen.queryByTestId("diagnostics-empty")).toBeNull();
    expect(screen.getByTestId("model-catalog-skeleton")).toBeInTheDocument();
    expect(screen.queryByText("モデルカタログはまだ読み込まれていません。")).toBeNull();

    await act(async () => {
      resolveSession?.("tok-recovered");
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-dl")).toBeInTheDocument();
      expect(screen.getByTestId("registered-models-empty")).toBeInTheDocument();
    });
  });

  it("shows error and retry button in ModelSelectionPanel on session failure and recovers on retry", async () => {
    mockApi.ensureSessionToken.mockRejectedValueOnce(new Error("セッション取得失敗"));

    render(<App />);
    fireEvent.click(screen.getByTestId("nav-screen4-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("diagnostics-error-banner")).toHaveTextContent(
        "セッション取得失敗"
      );
      expect(screen.getByTestId("model-panel-error")).toHaveTextContent(
        "セッション取得失敗"
      );
    });
    expect(screen.queryByText("モデルカタログはまだ読み込まれていません。")).toBeNull();
    expect(screen.getByTestId("retry-models-btn")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("retry-models-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("registered-models-empty")).toBeInTheDocument();
      expect(screen.getByTestId("diagnostics-dl")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("diagnostics-error-banner")).toBeNull();
  });
});

describe("Screen 3 Artifact Empty State", () => {
  const renderScreen3 = (
    state: JobState,
    artifacts: ExportArtifact[] = [],
    isLoadingArtifacts: boolean = false
  ) =>
    render(
      <Screen3ProgressReview
        document={BASE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={makeJob({ state })}
        blocks={[]}
        issues={[]}
        artifacts={artifacts}
        isLoadingArtifacts={isLoadingArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn(async () => {})}
        onResumeJob={vi.fn(async () => {})}
        onSaveManualEdit={vi.fn(async () => {
          throw new Error("unused");
        })}
        onRetranslateBlock={vi.fn(async () => {})}
        onRetypesetJob={vi.fn(async () => {})}
        onDownloadArtifact={vi.fn(async () => {})}
      />
    );

  it("shows neutral loading copy while completed artifacts fetch is in flight, then branches by job.state once settled", () => {
    const { rerender } = renderScreen3("completed", [], true);
    expect(screen.queryByTestId("artifact-empty-state")).toBeNull();
    const loadingEl = screen.getByTestId("artifact-loading-state");
    expect(loadingEl).toHaveTextContent("出力成果物を確認しています");
    expect(loadingEl).not.toHaveTextContent("表示できる出力成果物がありません");

    rerender(
      <Screen3ProgressReview
        document={BASE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={makeJob({ state: "translating" })}
        blocks={[]}
        issues={[]}
        artifacts={[]}
        isLoadingArtifacts={false}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn(async () => {})}
        onResumeJob={vi.fn(async () => {})}
        onSaveManualEdit={vi.fn(async () => {
          throw new Error("unused");
        })}
        onRetranslateBlock={vi.fn(async () => {})}
        onRetypesetJob={vi.fn(async () => {})}
        onDownloadArtifact={vi.fn(async () => {})}
      />
    );
    const empty = screen.getByTestId("artifact-empty-state");
    expect(empty).toHaveTextContent("翻訳・組版処理の実行中です");
    expect(empty).toHaveTextContent("次の操作:");

    const cases: Array<{ state: JobState; expectedTitle: string; expectedAction: string }> = [
      {
        state: "awaiting_review",
        expectedTitle: "保護範囲の確認待ちで停止しています",
        expectedAction: "再開",
      },
      {
        state: "canceled",
        expectedTitle: "翻訳が安全停止されました",
        expectedAction: "再開",
      },
      {
        state: "interrupted",
        expectedTitle: "処理が中断されています",
        expectedAction: "再開",
      },
      {
        state: "failed",
        expectedTitle: "エラーにより処理が停止しました",
        expectedAction: "再実行",
      },
      {
        state: "completed",
        expectedTitle: "表示できる出力成果物がありません",
        expectedAction: "PDFを再組版",
      },
    ];

    for (const c of cases) {
      rerender(
        <Screen3ProgressReview
          document={BASE_DOC}
          originalPdfBytes={null}
          translatedPdfBytes={null}
          job={makeJob({ state: c.state })}
          blocks={[]}
          issues={[]}
          artifacts={[]}
          isCanceling={false}
          isResuming={false}
          isRetypesetting={false}
          isRetranslatingBlock={false}
          retypesetMessage={null}
          retypesetError={null}
          onCancelJob={vi.fn(async () => {})}
          onResumeJob={vi.fn(async () => {})}
          onSaveManualEdit={vi.fn(async () => {
            throw new Error("unused");
          })}
          onRetranslateBlock={vi.fn(async () => {})}
          onRetypesetJob={vi.fn(async () => {})}
          onDownloadArtifact={vi.fn(async () => {})}
        />
      );
      const stateEl = screen.getByTestId("artifact-empty-state");
      expect(stateEl).toHaveTextContent(c.expectedTitle);
      expect(stateEl).toHaveTextContent(c.expectedAction);
    }

    const artifact: ExportArtifact = {
      id: "art-1",
      job_id: "job-uiparts-1",
      document_id: BASE_DOC.id,
      artifact_type: "mono_ja_pdf",
      file_path: "/tmp/out.pdf",
      sha256_hash: "deadbeef",
      file_size_bytes: 1234,
      is_finalized: true,
      is_mock_translation: true,
      created_at: "2026-12-17T00:05:00Z",
    };
    rerender(
      <Screen3ProgressReview
        document={BASE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={makeJob({ state: "completed" })}
        blocks={[]}
        issues={[]}
        artifacts={[artifact]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn(async () => {})}
        onResumeJob={vi.fn(async () => {})}
        onSaveManualEdit={vi.fn(async () => {
          throw new Error("unused");
        })}
        onRetranslateBlock={vi.fn(async () => {})}
        onRetypesetJob={vi.fn(async () => {})}
        onDownloadArtifact={vi.fn(async () => {})}
      />
    );
    expect(screen.queryByTestId("artifact-empty-state")).toBeNull();
    expect(screen.getByTestId("artifact-card-mono_ja_pdf")).toBeInTheDocument();
  });

  it("does not flicker abnormal completed empty state in App while artifacts refetch is still pending", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const runningJob = makeJob({ id: "job-art-flicker", state: "translating", progress_percent: 70 });
      const completedJob = makeJob({
        id: "job-art-flicker",
        state: "completed",
        progress_percent: 100,
        completed_at: "2026-12-17T00:05:00Z",
      });
      const artifact: ExportArtifact = {
        id: "art-flicker-1",
        job_id: "job-art-flicker",
        document_id: BASE_DOC.id,
        artifact_type: "mono_ja_pdf",
        file_path: "/tmp/out.pdf",
        sha256_hash: "deadbeef",
        file_size_bytes: 1234,
        is_finalized: true,
        is_mock_translation: true,
        created_at: "2026-12-17T00:05:00Z",
      };

      let resolveArtifacts: ((arts: ExportArtifact[]) => void) | null = null;
      mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
      mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
      mockApi.startTranslationJob.mockResolvedValue(runningJob);
      mockApi.fetchJob
        .mockResolvedValueOnce(runningJob)
        .mockResolvedValue(completedJob);
      mockApi.fetchJobArtifacts
        .mockResolvedValueOnce([]) // initial refreshJobDetails on start
        .mockImplementationOnce(
          () =>
            new Promise<ExportArtifact[]>((resolve) => {
              resolveArtifacts = resolve;
            })
        );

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

      // Advance one poll interval -> job transitions to completed while fetchJobArtifacts is still pending
      await act(async () => {
        await vi.advanceTimersByTimeAsync(850);
      });
      await waitFor(() => {
        expect(screen.getByTestId("job-state-badge")).toHaveTextContent("完了");
      });
      expect(screen.queryByTestId("artifact-empty-state")).toBeNull();
      expect(screen.getByTestId("artifact-loading-state")).toBeInTheDocument();

      await act(async () => {
        resolveArtifacts?.([artifact]);
        await Promise.resolve();
      });
      await waitFor(() => {
        expect(screen.getByTestId("artifact-card-mono_ja_pdf")).toBeInTheDocument();
      });
      expect(screen.queryByTestId("artifact-loading-state")).toBeNull();
      expect(screen.queryByTestId("artifact-empty-state")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});
