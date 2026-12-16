import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type {
  Block,
  CatalogModel,
  Document,
  Glossary,
  Job,
  ModelDownloadJob,
  ModelsOverviewResponse,
  RegisteredModel,
  SystemDiagnostics,
  TranslationJobConfig,
} from "../types/api";

const mockApi = vi.hoisted(() => ({
  ensureSessionToken: vi.fn(async () => "tok-c2a-test"),
  fetchGlossaries: vi.fn(async (): Promise<Glossary[]> => []),
  fetchSystemDiagnostics: vi.fn(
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
      llama_connection_status: "not_probed",
      loaded_model_name: null,
      loopback_only_enforced: true,
      active_model_status: "ready",
      active_model_display_name: "PLaMo",
      model_server_match_status: "not_probed",
      model_server_mismatch: false,
    })
  ),
  fetchModelsOverview: vi.fn(),
  uploadPdfDocument: vi.fn(),
  fetchDocumentPdfBytes: vi.fn(async () => ({
    data: new Uint8Array([37, 80, 68, 70]),
    httpHeaders: { "X-PaperBridge-Token": "tok-c2a-test" },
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
    httpHeaders: { "X-PaperBridge-Token": "tok-c2a-test" },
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

import { App } from "../App";
import { Screen1HomePreflight, type Screen1Props } from "../components/Screen1HomePreflight";
import { Screen3ProgressReview } from "../components/Screen3ProgressReview";
import { Screen4GlossaryDiagnostics } from "../components/Screen4GlossaryDiagnostics";
import { ToastViewport, useToastQueue } from "../components/ToastHost";

const DEFAULT_CFG: TranslationJobConfig = {
  page_range_spec: null,
  source_lang: "en",
  target_lang: "ja",
  form: "plain",
  model_name: "plamo-3-translate-0.8b-Q4_K_M",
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
  use_mock_translator: false,
};

const SAMPLE_DOC: Document = {
  id: "doc-c2a-1",
  original_filename: "paper.pdf",
  safe_storage_path: "/tmp/paper.pdf",
  sha256_hash: "deadbeef1234",
  file_size_bytes: 204800,
  page_count: 8,
  pages: [
    {
      document_id: "doc-c2a-1",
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
  created_at: "2026-12-16T01:00:00Z",
};

const SAMPLE_BLOCK: Block = {
  id: "blk-c2a-1",
  page_index: 0,
  bbox: [40, 80, 320, 130],
  kind: "paragraph",
  reading_order: 0,
  column_index: 0,
  source_text: "We propose a local method.",
  masked_source_text: "We propose a local method.",
  protected_items: [],
  translation_text: "ローカル手法を提案する。",
  manual_translation_text: null,
  translation_provenance: "model",
  translation_is_mock: false,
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

const SAMPLE_JOB: Job = {
  id: "job-c2a-1",
  document_id: SAMPLE_DOC.id,
  state: "completed",
  current_stage: "completed",
  stage_detail: "完了",
  progress_percent: 100,
  estimated_remaining_seconds: 0,
  config: DEFAULT_CFG,
  total_pages: 8,
  processed_pages: 8,
  total_blocks: 20,
  processed_blocks: 20,
  retry_count: 0,
  warning_count: 0,
  error_message: null,
  original_sha256: SAMPLE_DOC.sha256_hash,
  original_hash_verified: true,
  is_mock_run: false,
  cancel_requested: false,
  glossary_version_used: null,
  retypeset_revision: 0,
  based_on_edit_revision: 0,
  based_on_protection_revision: 0,
  applied_block_revisions: {},
  execution_provenance: {},
  created_at: "2026-12-16T01:00:00Z",
  started_at: "2026-12-16T01:00:05Z",
  updated_at: "2026-12-16T01:02:00Z",
  completed_at: "2026-12-16T01:02:00Z",
};

function makeCatalog(): CatalogModel[] {
  return [
    {
      model_id: "plamo-3-translate-0.8b-q4_k_m",
      display_name: "PLaMo 3 Translate 0.8B",
      short_name: "PLaMo 3 Translate 0.8B",
      provider: "PFN",
      family: "plamo-3-translate",
      parameter_size: "0.8B",
      quantization: "Q4_K_M",
      is_default: true,
      source_repo: "pfnet/plamo-3-translate-0.8b-GGUF",
      source_repo_type: "huggingface",
      pinned_revision: "rev08",
      filename: "plamo-3-translate-0.8b-Q4_K_M.gguf",
      relative_subdir: "plamo-3-translate-0.8b-GGUF",
      download_url: "https://example.invalid/0.8b.gguf",
      model_card_url: "https://example.invalid/card",
      known_size_bytes: 573126848,
      known_sha256: "abc",
      accepted_artifacts: [],
      supported_backends: ["llama.cpp"],
      expected_gguf_architecture: "plamo3",
      expected_gguf_name_prefix: "plamo-3-translate-0.8b",
      prompt_format: "pfml3",
      prompt_version: "pfml3-v1",
      stop_tokens: [],
      context_length_default: 8192,
      context_length_max: 32768,
      launch_settings: {
        alias: "plamo-3-translate-0.8b",
        context_length: 8192,
        parallel_slots: 1,
        gpu_layers_auto: 99,
        extra_args: [],
      },
      catalog_verification_status: "verified_runtime",
      hardware_note_ja: "軽量",
      license: {
        id: "plamo-community-license",
        name: "PLaMoコミュニティライセンス契約",
        tagline: "Built with PLaMo",
        url_ja: "https://plamo.preferredai.jp/info/plamo-community-license-ja",
        url_en: "https://plamo.preferredai.jp/info/plamo-community-license-en",
        model_card_url: "https://huggingface.co/pfnet/plamo-3-translate-0.8b-GGUF",
        summary_ja: "要約",
        disclosure_note_ja: "Built with PLaMo 注記",
        requires_agreement: true,
      },
    },
  ];
}

function makeRegistered(overrides?: Partial<RegisteredModel>): RegisteredModel {
  return {
    registration_id: "reg-08b",
    catalog_model_id: "plamo-3-translate-0.8b-q4_k_m",
    display_name: "PLaMo 3 Translate 0.8B",
    short_name: "PLaMo 3 Translate 0.8B",
    provider: "Preferred Networks, Inc.",
    parameter_size: "0.8B",
    quantization: "Q4_K_M",
    source_type: "downloaded",
    file_path: "/models/0.8b.gguf",
    file_name: "plamo-3-translate-0.8b-Q4_K_M.gguf",
    file_size_bytes: 573126848,
    file_mtime_ns: 1,
    measured_sha256: "abc",
    gguf_architecture: "plamo3",
    gguf_model_name: "plamo-3-translate-0.8b",
    verification: {
      file_exists: true,
      format_valid: true,
      hash_status: "matched_known",
      backend_compatible: true,
      launch_verified: true,
      translation_verified: true,
      matched_revision: "rev08",
      matched_label: "official",
      validation_error: null,
      validated_at: "2026-12-16T00:00:00Z",
    },
    license_accepted: true,
    license_accepted_at: "2026-12-16T00:00:00Z",
    created_at: "2026-12-16T00:00:00Z",
    updated_at: "2026-12-16T00:00:00Z",
    ...overrides,
  };
}

function makeOverview(
  overrides?: Partial<ModelsOverviewResponse>
): ModelsOverviewResponse {
  return {
    catalog: makeCatalog(),
    unsupported_policies: {},
    registered: [],
    active_model_id: null,
    active_model: null,
    has_active_translation_job: false,
    managed_models_dir: "/models",
    downloads: [],
    server_match: null,
    ...overrides,
  };
}

function makeScreen1Props(overrides?: Partial<Screen1Props>): Screen1Props {
  return {
    currentDocument: null,
    jobConfig: { ...DEFAULT_CFG },
    glossaries: [],
    llamaServerUrl: "http://127.0.0.1:8089/v1",
    modelsOverview: makeOverview(),
    modelsProbeState: "idle",
    activeModelDownload: null,
    isLoadingModels: false,
    isSwitchingServer: false,
    modelsError: null,
    isUploading: false,
    uploadError: null,
    isStartingJob: false,
    jobStartError: null,
    onUploadFile: vi.fn().mockResolvedValue(undefined),
    onUpdateJobConfig: vi.fn(),
    onOpenProtectionScreen: vi.fn(),
    onOpenModelsScreen: vi.fn(),
    onRefreshModels: vi.fn().mockResolvedValue(undefined),
    onProbeServer: vi.fn().mockResolvedValue(undefined),
    onStartServer: vi.fn().mockResolvedValue(undefined),
    onBrowseLocalModelFile: vi.fn().mockResolvedValue(null),
    onRegisterLocalModel: vi.fn(),
    onSelectModel: vi.fn().mockResolvedValue(undefined),
    onDeleteModel: vi.fn().mockResolvedValue(undefined),
    onStartModelDownload: vi.fn(),
    onCancelModelDownload: vi.fn().mockResolvedValue(undefined),
    onRestartLlamaServer: vi.fn().mockResolvedValue(undefined),
    onStartTranslationJob: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
}

describe("Batch C2a: Shared Connection Store, Soft Gate, Layout & Button UX", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("shared connection store keeps Screen1 row, Screen1 drawer, and Screen4 consistent on probe failure and overwrites failed on next result", async () => {
    const reg = makeRegistered();
    let failProbe = true;
    mockApi.fetchModelsOverview.mockImplementation(async (probe?: boolean) => {
      if (probe && failProbe) {
        throw new Error("timeout");
      }
      return makeOverview({
        registered: [reg],
        active_model_id: reg.registration_id,
        active_model: reg,
        server_match: probe
          ? {
              match_status: "matched",
              is_matched: true,
              running_loaded_alias: "plamo-0.8b",
              message_ja: "一致しました",
            }
          : null,
      });
    });

    render(<App />);

    // 1. Auto-probe fails -> Screen1 server row AND drawer both say 確認失敗 (not 未起動)
    await waitFor(() => {
      expect(screen.getByTestId("readiness-server")).toHaveTextContent("確認失敗");
    });
    expect(screen.getByTestId("screen1-current-server-status")).toHaveTextContent("確認失敗");

    // 2. Navigate to Screen 4 -> diag-llama-status also reflects 確認失敗 from shared store
    fireEvent.click(screen.getByTestId("nav-screen4-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("screen4-glossary-diagnostics")).toBeInTheDocument();
    });
    expect(screen.getByTestId("diag-llama-status")).toHaveTextContent("確認失敗 (probe_failed)");

    // 3. Re-probe succeeds -> failed is overwritten everywhere with connected state
    failProbe = false;
    fireEvent.click(screen.getByTestId("nav-screen1-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("readiness-probe-server-btn")).toHaveTextContent("再確認");
    });
    fireEvent.click(screen.getByTestId("readiness-probe-server-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("readiness-server")).toHaveTextContent("接続済み");
    });
    expect(screen.getByTestId("screen1-current-server-status")).toHaveTextContent(
      "接続可・一致 (matched)"
    );

    fireEvent.click(screen.getByTestId("nav-screen4-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("diag-llama-status")).toHaveTextContent(
        "実機接続正常 (connected — モデル: plamo-0.8b)"
      );
    });
  });

  it("prevents stale out-of-order probe response from overwriting newer model selection", async () => {
    const reg08 = makeRegistered({ registration_id: "reg-08b" });
    const reg2b = makeRegistered({
      registration_id: "reg-2b",
      catalog_model_id: "plamo-3-translate-2b-q4_k_m",
      display_name: "PLaMo 3 Translate 2B",
      short_name: "PLaMo 3 Translate 2B",
    });

    let resolveStaleProbe: ((val: ModelsOverviewResponse) => void) | null = null;
    let probeCallIdx = 0;

    mockApi.fetchModelsOverview.mockImplementation(async (probe?: boolean) => {
      if (!probe) {
        return makeOverview({
          registered: [reg08, reg2b],
          active_model_id: reg08.registration_id,
          active_model: reg08,
          server_match: null,
        });
      }
      probeCallIdx += 1;
      if (probeCallIdx === 1) {
        // Slow initial auto-probe that resolves LATE with old reg-08b matched
        return new Promise<ModelsOverviewResponse>((resolve) => {
          resolveStaleProbe = resolve;
        });
      }
      // Newer probe after model switch returns mismatch for reg-2b
      return makeOverview({
        registered: [reg08, reg2b],
        active_model_id: reg2b.registration_id,
        active_model: reg2b,
        server_match: {
          match_status: "mismatch",
          is_matched: false,
          active_registration_id: reg2b.registration_id,
          message_ja: "2Bと不一致です",
        },
      });
    });
    mockApi.selectActiveModel.mockResolvedValue({
      active_model_id: reg2b.registration_id,
      selected_model: reg2b,
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("screen1-quick-model-select")).toBeInTheDocument();
    });
    expect(resolveStaleProbe).not.toBeNull();

    // User switches model BEFORE slow auto-probe finishes
    fireEvent.change(screen.getByTestId("screen1-quick-model-select"), {
      target: { value: reg2b.registration_id },
    });

    await waitFor(() => {
      expect(screen.getByTestId("readiness-server")).toHaveTextContent("不一致");
    });

    // Now the stale initial auto-probe resolves with "matched" -> MUST be ignored!
    await act(async () => {
      resolveStaleProbe!(
        makeOverview({
          registered: [reg08, reg2b],
          active_model_id: reg08.registration_id,
          active_model: reg08,
          server_match: {
            match_status: "matched",
            is_matched: true,
            message_ja: "古い応答",
          },
        })
      );
      await Promise.resolve();
    });

    expect(screen.getByTestId("readiness-server")).toHaveTextContent("不一致");
    expect(screen.getByTestId("screen1-model-server-mismatch")).toHaveTextContent(
      "2Bと不一致です"
    );
  });

  it("soft-gates start-job-btn without disabled: skips API, displays reasons, links aria-describedby, and focuses incomplete step", () => {
    const onStartTranslationJob = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: null,
          onStartTranslationJob,
        })}
      />
    );

    const startBtn = screen.getByTestId("start-job-btn");
    expect(startBtn).not.toBeDisabled();
    expect(startBtn).toHaveAttribute("aria-disabled", "true");
    expect(startBtn).toHaveAttribute(
      "aria-describedby",
      "start-job-summary start-blockers"
    );
    expect(screen.getByTestId("start-blockers")).toHaveTextContent(
      "PDFを登録してください"
    );

    // Click when PDF missing -> no API call, role="alert", focus moves to select-pdf-btn
    fireEvent.click(startBtn);
    expect(onStartTranslationJob).not.toHaveBeenCalled();
    expect(screen.getByTestId("start-blockers")).toHaveAttribute("role", "alert");
    expect(document.activeElement).toBe(screen.getByTestId("select-pdf-btn"));

    // Register PDF, enter invalid page range -> focus moves to page-range-input
    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          onStartTranslationJob,
        })}
      />
    );
    fireEvent.click(screen.getByTestId("range-mode-custom"));
    fireEvent.change(screen.getByTestId("page-range-input"), {
      target: { value: "5-2" },
    });
    fireEvent.click(screen.getByTestId("start-job-btn"));
    expect(onStartTranslationJob).not.toHaveBeenCalled();
    expect(screen.getByTestId("start-blockers")).toHaveTextContent(
      "ページ指定を直してください"
    );
    expect(document.activeElement).toBe(screen.getByTestId("page-range-input"));

    // Fix page range, uncheck outputs -> focus moves to output-mono-checkbox
    fireEvent.change(screen.getByTestId("page-range-input"), {
      target: { value: "1-2" },
    });
    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          jobConfig: {
            ...DEFAULT_CFG,
            output_mono_pdf: false,
            output_dual_pdf: false,
          },
          onStartTranslationJob,
        })}
      />
    );
    fireEvent.click(screen.getByTestId("start-job-btn"));
    expect(onStartTranslationJob).not.toHaveBeenCalled();
    expect(screen.getByTestId("start-blockers")).toHaveTextContent(
      "出力するPDFを1つ以上選んでください"
    );
    expect(document.activeElement).toBe(screen.getByTestId("output-mono-checkbox"));
  });

  it("organizes right column into advanced-settings-drawer, keeps mock warning outside, compacts dropzone, and persists first-run guide", () => {
    const reg = makeRegistered();
    const { unmount } = render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          lastJobCandidate: {
            jobId: SAMPLE_JOB.id,
            documentId: SAMPLE_DOC.id,
            documentFilename: SAMPLE_DOC.original_filename,
            state: "completed",
            progressPercent: 100,
            updatedAt: SAMPLE_JOB.updated_at,
            recoveredFromState: null,
          },
          jobConfig: { ...DEFAULT_CFG, use_mock_translator: true },
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
          }),
        })}
      />
    );

    // Compact dropzone when PDF registered
    expect(screen.getByTestId("pdf-dropzone")).toHaveClass("dropzone-compact");
    expect(screen.getByTestId("select-pdf-btn")).toHaveTextContent("別のPDFを選ぶ");

    // Advanced settings drawer houses style, inference mode, roundtrip, license
    const advDrawer = screen.getByTestId("advanced-settings-drawer");
    expect(advDrawer).toContainElement(screen.getByTestId("style-form-select"));
    expect(advDrawer).toContainElement(screen.getByTestId("inference-mode-select"));
    expect(advDrawer).toContainElement(screen.getByTestId("roundtrip-only-checkbox"));
    expect(advDrawer).toContainElement(
      screen.getByTestId("plamo-model-notice-screen1")
    );

    // Mock warning stays OUTSIDE advanced-settings-drawer
    const mockWarn = screen.getByTestId("mock-selected-warning");
    expect(advDrawer).not.toContainElement(mockWarn);

    // Guide step 3 marked done when last job is completed; dismissing persists in localStorage
    const guide = screen.getByTestId("first-run-guide");
    expect(guide.querySelectorAll(".first-run-step.is-done").length).toBeGreaterThanOrEqual(2);
    fireEvent.click(screen.getByTestId("dismiss-first-run-guide-btn"));
    expect(screen.queryByTestId("first-run-guide")).not.toBeInTheDocument();
    expect(window.localStorage.getItem("pb.firstRunGuideDismissed")).toBe("1");

    unmount();
    render(<Screen1HomePreflight {...makeScreen1Props()} />);
    expect(screen.queryByTestId("first-run-guide")).not.toBeInTheDocument();
  });

  it("enforces Double-Submit Guard on start-job-btn and displays Busy State + Determinate Progress matching Screen3", async () => {
    let resolveStart: (() => void) | null = null;
    const onStartTranslationJob = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveStart = resolve;
        })
    );

    const { rerender } = render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          onStartTranslationJob,
        })}
      />
    );

    const startBtn = screen.getByTestId("start-job-btn");
    fireEvent.click(startBtn);
    fireEvent.click(startBtn);
    expect(onStartTranslationJob).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveStart?.();
      await Promise.resolve();
    });

    // Running job determinate progress inside button matches Screen 3 format
    const runningJob: Job = {
      ...SAMPLE_JOB,
      state: "translating",
      progress_percent: 64.2,
      processed_blocks: 120,
      total_blocks: 200,
    };
    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          currentJob: runningJob,
          onStartTranslationJob,
        })}
      />
    );

    const busyBtn = screen.getByTestId("start-job-btn");
    expect(busyBtn).toHaveAttribute("aria-busy", "true");
    expect(busyBtn).toHaveTextContent("翻訳中 64%（120/200 ブロック）");
    expect(busyBtn.querySelector(".btn-spinner")).not.toBeNull();

    // Determinate progress on model download readiness row & ModelSelectionPanel download button
    const dl: ModelDownloadJob = {
      download_id: "dl-1",
      catalog_model_id: "plamo-3-translate-0.8b-q4_k_m",
      display_name: "PLaMo 3 Translate 0.8B",
      destination_path: "/models/0.8b.gguf",
      total_bytes: 1000,
      bytes_downloaded: 420,
      percent: 42.4,
      status: "downloading",
      error: null,
      registration_id: null,
      started_at: "2026-12-16T00:00:00Z",
      finished_at: null,
    };
    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview(),
          activeModelDownload: dl,
          onStartTranslationJob,
        })}
      />
    );
    expect(screen.getByTestId("readiness-model")).toHaveTextContent("取得中 42%");
  });

  it("applies Double-Submit Guard and 1.8s Success Morph on Glossary Save, Manual Edit Save, and Retypeset", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });

    // 1. Screen 4: Glossary save double-submit guard & Success Morph
    let resolveGlossary: ((g: Glossary) => void) | null = null;
    const onCreateGlossary = vi.fn(
      (name: string) =>
        new Promise<Glossary>((resolve) => {
          resolveGlossary = () =>
            resolve({
              id: "gls-new",
              name,
              source_lang: "en",
              target_lang: "ja",
              version: 1,
              entries: [],
              updated_at: "2026-12-16T00:00:00Z",
            });
        })
    );

    render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn().mockResolvedValue(undefined)}
        onCreateGlossary={onCreateGlossary}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("/tmp")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );

    const saveGlossaryBtn = screen.getByTestId("save-glossary-btn");
    fireEvent.click(saveGlossaryBtn);
    fireEvent.click(saveGlossaryBtn);
    expect(onCreateGlossary).toHaveBeenCalledTimes(1);
    expect(saveGlossaryBtn).toHaveAttribute("aria-busy", "true");
    expect(saveGlossaryBtn.querySelector(".btn-spinner")).not.toBeNull();

    await act(async () => {
      resolveGlossary?.({} as Glossary);
      await Promise.resolve();
    });

    expect(saveGlossaryBtn).toHaveTextContent("✓ 保存しました");
    expect(saveGlossaryBtn).toHaveClass("btn-success-morph");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1850);
    });
    expect(saveGlossaryBtn).toHaveTextContent("更新を保存");
    expect(saveGlossaryBtn).not.toHaveClass("btn-success-morph");

    // 2. Screen 3: Manual Edit Save & Retypeset Success Morph
    const onSaveManualEdit = vi.fn().mockResolvedValue({
      ...SAMPLE_BLOCK,
      manual_translation_text: "手動訳文",
      edit_revision: 1,
    });
    const onRetypesetJob = vi.fn().mockResolvedValue(undefined);

    render(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={SAMPLE_JOB}
        blocks={[SAMPLE_BLOCK]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn().mockResolvedValue(undefined)}
        onResumeJob={vi.fn().mockResolvedValue(undefined)}
        onSaveManualEdit={onSaveManualEdit}
        onRetranslateBlock={vi.fn().mockResolvedValue(undefined)}
        onRetypesetJob={onRetypesetJob}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />
    );

    fireEvent.change(screen.getByTestId("manual-translation-textarea"), {
      target: { value: "手動訳文" },
    });
    const saveManualBtn = screen.getByTestId("save-manual-edit-btn");
    await act(async () => {
      fireEvent.click(saveManualBtn);
      await Promise.resolve();
    });
    expect(saveManualBtn).toHaveTextContent("✓ 保存しました");
    expect(saveManualBtn).toHaveClass("btn-success-morph");

    const retypesetBtn = screen.getByTestId("retypeset-btn");
    await act(async () => {
      fireEvent.click(retypesetBtn);
      await Promise.resolve();
    });
    expect(retypesetBtn).toHaveTextContent("✓ 再組版完了");
    expect(retypesetBtn).toHaveClass("btn-success-morph");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1850);
    });
    expect(saveManualBtn).toHaveTextContent("手動修正を保存");
    expect(retypesetBtn).toHaveTextContent("PDFを再組版");
  });

  it("does not display Success Morph when retypeset returns false/rejects or diagnostics probe fails/is unreachable (#1, #2)", async () => {
    const onRetypesetFalse = vi.fn().mockResolvedValue(false);
    const { rerender: rerenderS3, unmount: unmountS3 } = render(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={SAMPLE_JOB}
        blocks={[SAMPLE_BLOCK]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn().mockResolvedValue(undefined)}
        onResumeJob={vi.fn().mockResolvedValue(undefined)}
        onSaveManualEdit={vi.fn().mockResolvedValue(SAMPLE_BLOCK)}
        onRetranslateBlock={vi.fn().mockResolvedValue(undefined)}
        onRetypesetJob={onRetypesetFalse}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />
    );

    const retypesetBtn = screen.getByTestId("retypeset-btn");
    await act(async () => {
      fireEvent.click(retypesetBtn);
      await Promise.resolve();
    });
    expect(retypesetBtn).not.toHaveTextContent("✓ 再組版完了");
    expect(retypesetBtn).not.toHaveClass("btn-success-morph");

    const onRetypesetReject = vi.fn().mockRejectedValue(new Error("retypeset error"));
    rerenderS3(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={SAMPLE_JOB}
        blocks={[SAMPLE_BLOCK]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError="再組版失敗"
        onCancelJob={vi.fn().mockResolvedValue(undefined)}
        onResumeJob={vi.fn().mockResolvedValue(undefined)}
        onSaveManualEdit={vi.fn().mockResolvedValue(SAMPLE_BLOCK)}
        onRetranslateBlock={vi.fn().mockResolvedValue(undefined)}
        onRetypesetJob={onRetypesetReject}
        onDownloadArtifact={vi.fn().mockResolvedValue(undefined)}
      />
    );
    await act(async () => {
      fireEvent.click(screen.getByTestId("retypeset-btn"));
      await Promise.resolve();
    });
    expect(screen.getByTestId("retypeset-btn")).not.toHaveTextContent("✓ 再組版完了");
    expect(screen.getByTestId("retypeset-btn")).not.toHaveClass("btn-success-morph");
    unmountS3();

    // Screen 4: probe returns false / server_unreachable / failed -> no success morph
    const onRefreshFalse = vi.fn().mockResolvedValue(false);
    const { rerender: rerenderS4 } = render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        serverConnectionState={{
          probeState: "done",
          serverMatch: {
            match_status: "server_unreachable",
            is_matched: false,
            active_registration_id: null,
            active_catalog_model_id: null,
            active_display_name: null,
            active_file_path: null,
            running_loaded_alias: null,
            running_model_path: null,
            message_ja: "接続できません",
          },
          loadedModelName: null,
          requestSeq: 1,
        }}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={onRefreshFalse}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("/tmp")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );

    const probeBtn = screen.getByTestId("probe-llama-btn");
    await act(async () => {
      fireEvent.click(probeBtn);
      await Promise.resolve();
    });
    expect(probeBtn).not.toHaveTextContent("✓ 確認完了");
    expect(probeBtn).not.toHaveClass("btn-success-morph");

    rerenderS4(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={null}
        hasProbedLlama={false}
        serverConnectionState={{
          probeState: "failed",
          serverMatch: null,
          loadedModelName: null,
          requestSeq: 2,
        }}
        isLoadingDiagnostics={false}
        diagnosticsError="timeout"
        onRefreshDiagnostics={vi.fn().mockResolvedValue(true)}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("/tmp")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );
    expect(screen.getByTestId("probe-llama-btn")).not.toHaveTextContent("✓ 確認完了");
    expect(screen.getByTestId("probe-llama-btn")).not.toHaveClass("btn-success-morph");
  });

  it("shows explicit uploading blocker on Screen1 start button while PDF is uploading (#6)", () => {
    const onStartTranslationJob = vi.fn().mockResolvedValue(undefined);
    render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: null,
          isUploading: true,
          onStartTranslationJob,
        })}
      />
    );

    const startBtn = screen.getByTestId("start-job-btn");
    expect(startBtn).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByTestId("start-blockers")).toHaveTextContent("PDFをアップロード中です");

    fireEvent.click(startBtn);
    expect(onStartTranslationJob).not.toHaveBeenCalled();
  });

  it("separates probe vs non-probe generation sequences (#4), avoids double-probing (#7), and shows aria-live completion toast", async () => {
    const reg = makeRegistered();
    let resolveAutoProbe: ((v: ModelsOverviewResponse) => void) | null = null;
    mockApi.fetchModelsOverview.mockImplementation((probe?: boolean) => {
      if (probe) {
        return new Promise<ModelsOverviewResponse>((resolve) => {
          resolveAutoProbe = resolve;
        });
      }
      return Promise.resolve(
        makeOverview({
          registered: [reg],
          active_model_id: reg.registration_id,
          active_model: reg,
          server_match: null,
        })
      );
    });
    mockApi.fetchSystemDiagnostics.mockImplementation(async (probe?: boolean) => ({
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
      llama_connection_status: probe ? "connected" : "not_probed",
      loaded_model_name: probe ? "plamo-0.8b" : null,
      loopback_only_enforced: true,
      active_model_status: "ready",
      active_model_display_name: reg.display_name,
      active_registration_id: reg.registration_id,
      active_catalog_model_id: reg.catalog_model_id,
      model_server_match_status: probe ? "matched" : "not_probed",
      model_server_mismatch: false,
      model_server_match_message: probe ? "一致しました" : null,
    }));

    render(<App />);

    // Wait until auto-probe is in flight (probing)
    await waitFor(() => {
      expect(mockApi.fetchModelsOverview).toHaveBeenCalledWith(true);
    });

    // Navigate to Screen 4 while auto-probe is still pending, trigger non-probe refresh
    fireEvent.click(screen.getByTestId("nav-screen4-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("screen4-glossary-diagnostics")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByTestId("refresh-diag-btn"));
    await waitFor(() => {
      expect(mockApi.fetchSystemDiagnostics).toHaveBeenCalledWith(false);
    });

    // Now resolve the earlier auto-probe -> must NOT be discarded by the non-probe refresh (#4)
    await act(async () => {
      resolveAutoProbe?.(
        makeOverview({
          registered: [reg],
          active_model_id: reg.registration_id,
          active_model: reg,
          server_match: {
            match_status: "matched",
            is_matched: true,
            active_registration_id: reg.registration_id,
            running_loaded_alias: "plamo-0.8b",
            message_ja: "一致しました",
          },
        })
      );
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(screen.getByTestId("diag-llama-status")).toHaveTextContent(
        "実機接続正常 (connected — モデル: plamo-0.8b)"
      );
    });

    // Another non-probe refresh must keep the probed state (not revert to 未確認)
    fireEvent.click(screen.getByTestId("refresh-diag-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("diag-llama-status")).toHaveTextContent(
        "実機接続正常 (connected — モデル: plamo-0.8b)"
      );
    });

    // Manual diagnostics probe calls fetchSystemDiagnostics(true) and fetchModelsOverview(false) (no double probe #7)
    mockApi.fetchModelsOverview.mockClear();
    mockApi.fetchSystemDiagnostics.mockClear();
    fireEvent.click(screen.getByTestId("probe-llama-btn"));
    await waitFor(() => {
      expect(mockApi.fetchSystemDiagnostics).toHaveBeenCalledWith(true);
      expect(mockApi.fetchModelsOverview).toHaveBeenCalledWith(false);
      expect(mockApi.fetchModelsOverview).not.toHaveBeenCalledWith(true);
    });
    expect(screen.getByTestId("toast-viewport")).toHaveAttribute("aria-live", "polite");
    expect(screen.getByTestId("toast-viewport")).toHaveTextContent(
      "推論サーバーの接続を確認しました"
    );
  });

  it("ToastHost renders aria-live polite status toasts, dismisses manually, and auto-expires", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const ToastHarness: React.FC = () => {
      const { toasts, pushToast, dismissToast } = useToastQueue(3500);
      return (
        <div>
          <button
            type="button"
            data-testid="trigger-toast-btn"
            onClick={() => pushToast("用語集を保存しました")}
          >
            push
          </button>
          <ToastViewport toasts={toasts} onDismiss={dismissToast} />
        </div>
      );
    };

    render(<ToastHarness />);
    const viewport = screen.getByTestId("toast-viewport");
    expect(viewport).toHaveAttribute("aria-live", "polite");

    fireEvent.click(screen.getByTestId("trigger-toast-btn"));
    const items = screen.getAllByTestId("toast-item");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveAttribute("role", "status");
    expect(items[0]).toHaveTextContent("用語集を保存しました");

    // Manual dismiss
    fireEvent.click(screen.getByRole("button", { name: "通知を閉じる" }));
    expect(screen.queryByTestId("toast-item")).not.toBeInTheDocument();

    // Auto-expire after 3500ms
    fireEvent.click(screen.getByTestId("trigger-toast-btn"));
    expect(screen.getAllByTestId("toast-item")).toHaveLength(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3600);
    });
    expect(screen.queryByTestId("toast-item")).not.toBeInTheDocument();
  });
});
