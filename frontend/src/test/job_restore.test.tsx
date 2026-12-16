import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type {
  Block,
  Document,
  Job,
  JobSummary,
  TranslationJobConfig,
} from "../types/api";
import { LAST_JOB_STORAGE_KEY } from "../utils/lastJobStorage";
import { App } from "../App";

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
    server_match: null,
    downloads: [],
    has_active_translation_job: false,
    managed_models_dir: "C:\\models",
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
  fetchRecentJobs: vi.fn(async (): Promise<JobSummary[]> => []),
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

const BASE_DOC: Document = {
  id: "doc-restore-1",
  original_filename: "paper.pdf",
  safe_storage_path: "/tmp/paper.pdf",
  sha256_hash: "abc123",
  file_size_bytes: 1024,
  page_count: 4,
  pages: [
    {
      document_id: "doc-restore-1",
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
  model_id: null,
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
    id: "job-restore-1",
    document_id: BASE_DOC.id,
    state: "translating",
    current_stage: "Stage 8: 翻訳中",
    stage_code: "translating",
    stage_detail: "Stage 8: 翻訳中 1/4 ブロック",
    progress_percent: 42,
    estimated_remaining_seconds: 120,
    eta_low_seconds: 90,
    eta_high_seconds: 150,
    eta_basis: "measured",
    eta_calibration: {},
    recovered_from_state: null,
    config: BASE_CFG,
    total_pages: 4,
    processed_pages: 1,
    total_blocks: 4,
    processed_blocks: 1,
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
    started_at: "2026-12-13T05:01:00Z",
    updated_at: new Date().toISOString(),
    completed_at: null,
    ...overrides,
  };
}

describe("Job Startup Restoration & LastJobCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("1. auto-restores an active translating job from localStorage into screen3 and fetches PDF bytes", async () => {
    const runningJob = makeJob({ state: "translating" });
    window.localStorage.setItem(
      LAST_JOB_STORAGE_KEY,
      JSON.stringify({
        jobId: runningJob.id,
        documentId: BASE_DOC.id,
        dismissed: false,
      })
    );
    mockApi.fetchJob.mockResolvedValue(runningJob);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("screen3-progress-review")).toBeInTheDocument();
    });
    expect(mockApi.fetchDocumentPdfBytes).toHaveBeenCalledWith(BASE_DOC.id);
  });

  it("2. shows LastJobCard with restart hint for interrupted+recovered_from_state and opens screen3 with resume button", async () => {
    const interruptedJob = makeJob({
      state: "interrupted",
      stage_code: "interrupted",
      recovered_from_state: "translating",
      progress_percent: 55,
    });
    window.localStorage.setItem(
      LAST_JOB_STORAGE_KEY,
      JSON.stringify({
        jobId: interruptedJob.id,
        documentId: BASE_DOC.id,
        dismissed: false,
      })
    );
    mockApi.fetchJob.mockResolvedValue(interruptedJob);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("last-job-card")).toBeInTheDocument();
    });
    expect(screen.getByTestId("last-job-card-hint")).toHaveTextContent(
      "アプリの再起動で処理が止まりました"
    );

    fireEvent.click(screen.getByTestId("last-job-open-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("screen3-progress-review")).toBeInTheDocument();
    });
    expect(screen.getByTestId("resume-job-btn")).toBeInTheDocument();
  });

  it("3. clears localStorage and hides card when fetchJob returns 404", async () => {
    const { ApiHttpError } = await import("../api/client");
    window.localStorage.setItem(
      LAST_JOB_STORAGE_KEY,
      JSON.stringify({
        jobId: "job-missing",
        documentId: BASE_DOC.id,
        dismissed: false,
      })
    );
    mockApi.fetchJob.mockRejectedValue(new ApiHttpError(404, "Job not found"));

    render(<App />);

    await waitFor(() => {
      expect(mockApi.fetchJob).toHaveBeenCalledWith("job-missing");
    });
    await waitFor(() => {
      expect(window.localStorage.getItem(LAST_JOB_STORAGE_KEY)).toBeNull();
    });
    expect(screen.queryByTestId("last-job-card")).toBeNull();
  });

  it("4. falls back to fetchRecentJobs when localStorage is empty and persists summary ref", async () => {
    const summary: JobSummary = {
      id: "job-recent-1",
      document_id: BASE_DOC.id,
      document_filename: "recent.pdf",
      state: "interrupted",
      stage_code: "interrupted",
      progress_percent: 38,
      total_pages: 4,
      processed_pages: 1,
      is_active: false,
      is_mock_run: true,
      recovered_from_state: "translating",
      created_at: "2026-12-13T05:00:00Z",
      updated_at: new Date().toISOString(),
      started_at: "2026-12-13T05:01:00Z",
      completed_at: null,
    };
    mockApi.fetchRecentJobs.mockResolvedValue([summary]);

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("last-job-card")).toBeInTheDocument();
    });
    expect(screen.getByTestId("last-job-card-filename")).toHaveTextContent(
      "recent.pdf"
    );
    const saved = JSON.parse(
      window.localStorage.getItem(LAST_JOB_STORAGE_KEY) || "null"
    );
    expect(saved).toEqual({
      jobId: "job-recent-1",
      documentId: BASE_DOC.id,
      dismissed: false,
    });
  });

  it("5. dismisses LastJobCard, sets dismissed=true, and keeps it hidden on remount without calling fetchRecentJobs", async () => {
    const interruptedJob = makeJob({
      id: "job-dismiss-1",
      state: "interrupted",
      stage_code: "interrupted",
      recovered_from_state: "parsing",
    });
    window.localStorage.setItem(
      LAST_JOB_STORAGE_KEY,
      JSON.stringify({
        jobId: interruptedJob.id,
        documentId: BASE_DOC.id,
        dismissed: false,
      })
    );
    mockApi.fetchJob.mockResolvedValue(interruptedJob);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);

    const { unmount } = render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("last-job-card")).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId("last-job-dismiss-btn"));
    expect(screen.queryByTestId("last-job-card")).toBeNull();

    const stored = JSON.parse(
      window.localStorage.getItem(LAST_JOB_STORAGE_KEY) || "null"
    );
    expect(stored).toEqual({
      jobId: "job-dismiss-1",
      documentId: BASE_DOC.id,
      dismissed: true,
    });

    unmount();
    vi.clearAllMocks();
    mockApi.fetchJob.mockResolvedValue(interruptedJob);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);

    render(<App />);

    await waitFor(() => {
      expect(mockApi.fetchJob).toHaveBeenCalledWith("job-dismiss-1");
    });
    await act(async () => {
      for (let i = 0; i < 5; i += 1) {
        await new Promise((r) => setTimeout(r, 0));
      }
    });
    expect(mockApi.fetchDocument).not.toHaveBeenCalled();
    expect(mockApi.fetchRecentJobs).not.toHaveBeenCalled();
    expect(screen.queryByTestId("last-job-card")).toBeNull();
  });

  it("6. aborts startup restore when user uploads a PDF before delayed fetchJob resolves", async () => {
    let resolveDelayedJob!: (job: Job) => void;
    const delayedPromise = new Promise<Job>((resolve) => {
      resolveDelayedJob = resolve;
    });
    window.localStorage.setItem(
      LAST_JOB_STORAGE_KEY,
      JSON.stringify({
        jobId: "job-old",
        documentId: "doc-old",
        dismissed: false,
      })
    );
    mockApi.fetchJob.mockReturnValueOnce(delayedPromise);

    const uploadedDoc: Document = {
      ...BASE_DOC,
      id: "doc-uploaded-new",
      original_filename: "new-upload.pdf",
    };
    mockApi.uploadPdfDocument.mockResolvedValue(uploadedDoc);
    mockApi.fetchDocument.mockResolvedValue(uploadedDoc);

    render(<App />);

    await waitFor(() => {
      expect(mockApi.fetchJob).toHaveBeenCalledWith("job-old");
    });

    const fileInput = screen.getByTestId("pdf-file-input") as HTMLInputElement;
    const file = new File(["%PDF"], "new-upload.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [file] } });

    await waitFor(() => {
      expect(mockApi.uploadPdfDocument).toHaveBeenCalled();
    });

    await act(async () => {
      resolveDelayedJob(
        makeJob({
          id: "job-old",
          document_id: "doc-old",
          state: "translating",
        })
      );
      for (let i = 0; i < 5; i += 1) {
        await new Promise((r) => setTimeout(r, 0));
      }
    });

    expect(screen.queryByTestId("screen3-progress-review")).toBeNull();
    expect(screen.getByTestId("screen1-home")).toBeInTheDocument();
    expect(screen.getByText(/new-upload\.pdf/)).toBeInTheDocument();
    expect(mockApi.fetchDocumentBlocks).not.toHaveBeenCalled();
  });

  it("8. aborts in-flight openJob during startup restore when user uploads a PDF before details resolve", async () => {
    const oldJob = makeJob({
      id: "job-old",
      document_id: "doc-old",
      state: "translating",
    });
    let resolveDelayedBlocks!: (blocks: Block[]) => void;
    const delayedBlocksPromise = new Promise<Block[]>((resolve) => {
      resolveDelayedBlocks = resolve;
    });
    window.localStorage.setItem(
      LAST_JOB_STORAGE_KEY,
      JSON.stringify({
        jobId: "job-old",
        documentId: "doc-old",
        dismissed: false,
      })
    );
    mockApi.fetchJob.mockResolvedValue(oldJob);
    mockApi.fetchDocumentBlocks.mockReturnValueOnce(delayedBlocksPromise);

    const uploadedDoc: Document = {
      ...BASE_DOC,
      id: "doc-uploaded-new",
      original_filename: "new-upload.pdf",
    };
    mockApi.uploadPdfDocument.mockResolvedValue(uploadedDoc);
    mockApi.fetchDocument.mockImplementation(async (docId: string) =>
      docId === "doc-old"
        ? { ...BASE_DOC, id: "doc-old", original_filename: "old-doc.pdf" }
        : uploadedDoc
    );

    render(<App />);

    await waitFor(() => {
      expect(mockApi.fetchDocumentBlocks).toHaveBeenCalledWith("doc-old");
    });

    const fileInput = screen.getByTestId("pdf-file-input") as HTMLInputElement;
    const file = new File(["%PDF"], "new-upload.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [file] } });

    await waitFor(() => {
      expect(mockApi.uploadPdfDocument).toHaveBeenCalled();
    });

    await act(async () => {
      resolveDelayedBlocks([]);
      for (let i = 0; i < 5; i += 1) {
        await new Promise((r) => setTimeout(r, 0));
      }
    });

    expect(screen.queryByTestId("screen3-progress-review")).toBeNull();
    expect(screen.getByTestId("screen1-home")).toBeInTheDocument();
    expect(screen.getByText(/new-upload\.pdf/)).toBeInTheDocument();
    expect(screen.queryByText(/old-doc\.pdf/)).toBeNull();
  });

  it("7. writes jobId to paperbridge.lastJob.v1 when starting a translation job", async () => {
    const startedJob = makeJob({
      id: "job-started-99",
      document_id: BASE_DOC.id,
      state: "completed",
      progress_percent: 100,
    });
    mockApi.uploadPdfDocument.mockResolvedValue(BASE_DOC);
    mockApi.fetchDocument.mockResolvedValue(BASE_DOC);
    mockApi.startTranslationJob.mockResolvedValue(startedJob);
    mockApi.fetchJob.mockResolvedValue(startedJob);

    render(<App runJobsInBackground={false} />);

    const fileInput = screen.getByTestId("pdf-file-input") as HTMLInputElement;
    const file = new File(["%PDF"], "paper.pdf", { type: "application/pdf" });
    fireEvent.change(fileInput, { target: { files: [file] } });

    await waitFor(() => {
      expect(screen.getByTestId("start-job-btn")).toBeEnabled();
    });

    fireEvent.click(screen.getByTestId("start-job-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("screen3-progress-review")).toBeInTheDocument();
    });

    const saved = JSON.parse(
      window.localStorage.getItem(LAST_JOB_STORAGE_KEY) || "null"
    );
    expect(saved).toEqual({
      jobId: "job-started-99",
      documentId: BASE_DOC.id,
      dismissed: false,
    });
  });
});
