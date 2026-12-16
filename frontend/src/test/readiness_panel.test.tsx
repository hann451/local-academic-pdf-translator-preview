import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type {
  CatalogModel,
  Document,
  ModelDownloadJob,
  ModelsOverviewResponse,
  RegisteredModel,
  SystemDiagnostics,
  TranslationJobConfig,
} from "../types/api";

const mockApi = vi.hoisted(() => ({
  ensureSessionToken: vi.fn(async () => "tok-readiness-test"),
  fetchGlossaries: vi.fn(async () => []),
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
      llama_server_url: "http://127.0.0.1:8000/v1",
      llama_connection_status: "not_connected",
      loaded_model_name: null,
      loopback_only_enforced: true,
    })
  ),
  fetchModelsOverview: vi.fn(),
  uploadPdfDocument: vi.fn(),
  fetchDocumentPdfBytes: vi.fn(async () => ({
    data: new Uint8Array([37, 80, 68, 70]),
    httpHeaders: { "X-PaperBridge-Token": "tok-readiness-test" },
  })),
  parseDocumentBlocks: vi.fn(async () => []),
  fetchProtectionRegions: vi.fn(async () => []),
  fetchBlockSplits: vi.fn(async () => []),
  fetchDocument: vi.fn(),
  startTranslationJob: vi.fn(),
  fetchJob: vi.fn(),
  fetchRecentJobs: vi.fn(async () => []),
  fetchDocumentBlocks: vi.fn(async () => []),
  fetchJobIssues: vi.fn(async () => []),
  fetchJobArtifacts: vi.fn(async () => []),
  fetchArtifactPdfBytes: vi.fn(async () => ({
    data: new Uint8Array([37, 80, 68, 70, 45]),
    httpHeaders: { "X-PaperBridge-Token": "tok-readiness-test" },
  })),
  fetchModelDownload: vi.fn(),
  cancelTranslationJob: vi.fn(),
  resumeTranslationJob: vi.fn(),
  saveBlockManualEdit: vi.fn(),
  retranslateSpecificBlocks: vi.fn(),
  retypesetJob: vi.fn(),
  downloadArtifactFile: vi.fn(),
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
  checkSystemUpdate: vi.fn(async () => ({
    update_available: false,
    current_version: "1.0.0",
    latest_version: "1.0.0",
    message: "最新です",
    status: "up_to_date" as const,
  })),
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

const DEFAULT_CFG: TranslationJobConfig = {
  page_range_spec: null,
  source_lang: "en",
  target_lang: "ja",
  form: "plain",
  model_name: "plamo-3-translate-0.8b-Q4_K_M",
  model_id: "plamo-3-translate-0.8b-q4_k_m",
  quantization: "Q4_K_M",
  context_length: 8192,
  translate_captions: true,
  translate_tables: false,
  translate_references: false,
  translate_figures: false,
  min_font_size_pt: 8,
  glossary_id: null,
  output_mono_pdf: true,
  output_dual_pdf: false,
  only_roundtrip_preservation: false,
  pause_for_review: false,
  use_mock_translator: false,
};

const SAMPLE_DOC: Document = {
  id: "doc-ready-1",
  original_filename: "sample_paper.pdf",
  safe_storage_path: "/tmp/sample_paper.pdf",
  sha256_hash: "a".repeat(64),
  file_size_bytes: 120000,
  page_count: 5,
  is_encrypted: false,
  is_corrupted: false,
  is_scanned_pdf: false,
  extractable_Sync_status: "ok",
  unsupported_reason: null,
  protection_revision: 0,
  edit_revision: 0,
  created_at: "2026-12-01T00:00:00Z",
  pages: [
    {
      document_id: "doc-ready-1",
      page_index: 0,
      width_pt: 595,
      height_pt: 842,
      rotation_deg: 0,
      media_box: [0, 0, 595, 842],
      crop_box: [0, 0, 595, 842],
      has_extractable_text: true,
      is_scanned_like: false,
      column_count: 1,
      cid_ratio: 0,
    },
  ],
};

function makeCatalog(): CatalogModel[] {
  return [
    {
      model_id: "plamo-3-translate-0.8b-q4_k_m",
      display_name: "PLaMo 3 Translate 0.8B (Q4_K_M)",
      short_name: "PLaMo 3 Translate 0.8B",
      provider: "Preferred Networks, Inc.",
      family: "plamo-3-translate",
      parameter_size: "0.8B",
      quantization: "Q4_K_M",
      is_default: true,
      source_repo: "pfnet/plamo-3-translate-0.8b-GGUF",
      source_repo_type: "huggingface",
      pinned_revision: "1cf96ae",
      filename: "plamo-3-translate-0.8b-Q4_K_M.gguf",
      relative_subdir: "plamo-3-translate-0.8b-GGUF",
      download_url: "https://example.org/0.8b.gguf",
      model_card_url: "https://example.org/card",
      known_size_bytes: 573126848,
      known_sha256: "70891ec",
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
        alias: "plamo-3-translate-0.8b-q4_k_m",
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
        summary_ja: "テスト要約",
        requires_agreement: true,
      },
    },
  ];
}

function makeRegistered(overrides: Partial<RegisteredModel> = {}): RegisteredModel {
  return {
    registration_id: "reg-08b",
    catalog_model_id: "plamo-3-translate-0.8b-q4_k_m",
    display_name: "PLaMo 3 Translate 0.8B",
    short_name: "PLaMo 3 Translate 0.8B",
    provider: "Preferred Networks, Inc.",
    parameter_size: "0.8B",
    quantization: "Q4_K_M",
    source_type: "downloaded",
    file_path: "/models/plamo-3-translate-0.8b-Q4_K_M.gguf",
    file_name: "plamo-3-translate-0.8b-Q4_K_M.gguf",
    file_size_bytes: 573126848,
    file_mtime_ns: 1,
    measured_sha256: "70891ec",
    gguf_architecture: "plamo3",
    gguf_model_name: "plamo-3-translate-0.8b",
    verification: {
      file_exists: true,
      format_valid: true,
      hash_status: "matched_known",
      backend_compatible: true,
      launch_verified: true,
      translation_verified: false,
      validation_error: null,
      validated_at: "2026-12-01T00:00:00Z",
    },
    license_accepted: true,
    license_accepted_at: "2026-12-01T00:00:00Z",
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

function makeOverview(
  overrides: Partial<ModelsOverviewResponse> = {}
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

function makeScreen1Props(overrides: Partial<Screen1Props> = {}): Screen1Props {
  return {
    currentDocument: null,
    jobConfig: DEFAULT_CFG,
    glossaries: [],
    llamaServerUrl: "http://127.0.0.1:8000/v1",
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

describe("Batch C1: Readiness Panel (Screen1HomePreflight unit tests)", () => {
  it("1. PDF 未登録 / モデル未導入 / サーバー未確認(モデル未導入) と PDFを選択 フォーカス移動", () => {
    render(<Screen1HomePreflight {...makeScreen1Props()} />);

    const pdfRow = screen.getByTestId("readiness-pdf");
    expect(pdfRow).toHaveAttribute("data-state", "todo");
    expect(pdfRow).toHaveTextContent("未登録");
    expect(pdfRow).toHaveTextContent("PDFを登録してください");

    const selectPdfBtn = screen.getByTestId("readiness-select-pdf-btn");
    expect(selectPdfBtn).toHaveTextContent("PDFを選択");
    fireEvent.click(selectPdfBtn);
    expect(screen.getByTestId("select-pdf-btn")).toHaveFocus();

    const modelRow = screen.getByTestId("readiness-model");
    expect(modelRow).toHaveTextContent("未導入");
    expect(modelRow).toHaveTextContent("翻訳にはモデルが必要です（0.8B 約0.6GB）");
    const drawerBtn = screen.getByTestId("toggle-screen1-model-drawer-btn");
    expect(drawerBtn).toHaveTextContent("モデルを導入");
    fireEvent.click(drawerBtn);
    expect(screen.getByTestId("screen1-model-drawer")).toBeInTheDocument();

    const serverRow = screen.getByTestId("readiness-server");
    expect(serverRow).toHaveTextContent("―");
    expect(serverRow).toHaveTextContent("モデル導入後に確認します");
    expect(screen.queryByTestId("readiness-probe-server-btn")).not.toBeInTheDocument();
  });

  it("2. PDF 準備完了 / モデル読込中・ダウンロード中", () => {
    const downloadingJob: ModelDownloadJob = {
      download_id: "dl-1",
      catalog_model_id: "plamo-3-translate-0.8b-q4_k_m",
      display_name: "PLaMo 3 Translate 0.8B (Q4_K_M)",
      destination_path: "/models/0.8b.gguf",
      status: "downloading",
      bytes_downloaded: 42000,
      total_bytes: 100000,
      percent: 42.3,
      started_at: "2026-12-01T00:00:00Z",
    };

    const { rerender } = render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: null,
          isLoadingModels: true,
        })}
      />
    );

    const pdfRow = screen.getByTestId("readiness-pdf");
    expect(pdfRow).toHaveAttribute("data-state", "ok");
    expect(pdfRow).toHaveTextContent("準備完了");
    expect(pdfRow).toHaveTextContent("sample_paper.pdf（5ページ）");
    expect(screen.queryByTestId("readiness-select-pdf-btn")).not.toBeInTheDocument();

    const modelRowLoading = screen.getByTestId("readiness-model");
    expect(modelRowLoading).toHaveTextContent("確認中");
    expect(screen.queryByTestId("toggle-screen1-model-drawer-btn")).not.toBeInTheDocument();

    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview(),
          activeModelDownload: downloadingJob,
        })}
      />
    );
    expect(screen.getByTestId("readiness-model")).toHaveTextContent("取得中 42%");
    expect(screen.queryByTestId("toggle-screen1-model-drawer-btn")).not.toBeInTheDocument();
  });

  it("3. PDF 非対応 と モデル準備完了・サーバー未確認 + 接続を確認コールバック", () => {
    const reg = makeRegistered();
    const onProbeServer = vi.fn().mockResolvedValue(undefined);
    const scannedDoc: Document = {
      ...SAMPLE_DOC,
      is_scanned_pdf: true,
      extractable_Sync_status: "unsupported_scanned",
    };

    render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: scannedDoc,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            server_match: null,
          }),
          modelsProbeState: "idle",
          onProbeServer,
        })}
      />
    );

    const pdfRow = screen.getByTestId("readiness-pdf");
    expect(pdfRow).toHaveAttribute("data-state", "error");
    expect(pdfRow).toHaveTextContent("非対応");
    expect(pdfRow).toHaveTextContent("このPDFは翻訳できません");

    const modelRow = screen.getByTestId("readiness-model");
    expect(modelRow).toHaveTextContent("準備完了");
    expect(modelRow).toHaveTextContent("PLaMo 3 Translate 0.8B（Q4_K_M）");
    expect(screen.getByTestId("toggle-screen1-model-drawer-btn")).toHaveTextContent("変更");

    const serverRow = screen.getByTestId("readiness-server");
    expect(serverRow).toHaveTextContent("未確認");
    expect(serverRow).toHaveTextContent("まだ接続を確認していません");

    const probeBtn = screen.getByTestId("readiness-probe-server-btn");
    expect(probeBtn).toHaveTextContent("接続を確認");
    fireEvent.click(probeBtn);
    expect(onProbeServer).toHaveBeenCalledTimes(1);
  });

  it("4. サーバー確認中 (probing / aria-busy)", () => {
    const reg = makeRegistered();
    render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            server_match: null,
          }),
          modelsProbeState: "probing",
        })}
      />
    );

    const serverRow = screen.getByTestId("readiness-server");
    expect(serverRow).toHaveAttribute("aria-busy", "true");
    expect(serverRow).toHaveTextContent("確認中");
    const probeBtn = screen.getByTestId("readiness-probe-server-btn");
    expect(probeBtn).toBeInTheDocument();
    expect(probeBtn).toHaveAttribute("aria-busy", "true");
    expect(probeBtn).toHaveAttribute("aria-disabled", "true");
    expect(probeBtn).toHaveTextContent("確認中...");
    expect(probeBtn.querySelector(".btn-spinner")).not.toBeNull();
  });

  it("4b. 確認失敗から再確認を押して確認中になってもボタンとフォーカスを保持する", async () => {
    const reg = makeRegistered();
    let resolveProbe: (() => void) | null = null;
    const onProbeServer = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveProbe = resolve;
        })
    );

    render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            server_match: null,
          }),
          modelsProbeState: "failed",
          onProbeServer,
        })}
      />
    );

    const probeBtn = screen.getByTestId("readiness-probe-server-btn");
    expect(probeBtn).toHaveTextContent("再確認");
    probeBtn.focus();
    expect(document.activeElement).toBe(probeBtn);

    fireEvent.click(probeBtn);
    expect(onProbeServer).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("readiness-probe-server-btn")).toBe(probeBtn);
    expect(document.activeElement).toBe(probeBtn);
    expect(probeBtn).toHaveAttribute("aria-busy", "true");

    await act(async () => {
      resolveProbe?.();
      await Promise.resolve();
    });
  });

  it("5. サーバー未起動 (server_unreachable / failed) -> 推論サーバーを起動、ジョブ実行中は無効、開始ボタンは有効のまま", () => {
    const reg = makeRegistered();
    const onStartServer = vi.fn().mockResolvedValue(undefined);

    const { rerender } = render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            server_match: {
              match_status: "server_unreachable",
              is_matched: false,
              message_ja: "接続できません",
            },
          }),
          modelsProbeState: "done",
          onStartServer,
        })}
      />
    );

    const serverRow = screen.getByTestId("readiness-server");
    expect(serverRow).toHaveTextContent("未起動");
    expect(serverRow).toHaveTextContent("推論サーバーが起動していません");

    const startServerBtn = screen.getByTestId("readiness-start-server-btn");
    expect(startServerBtn).toHaveTextContent("推論サーバーを起動");
    expect(startServerBtn).not.toBeDisabled();
    fireEvent.click(startServerBtn);
    expect(onStartServer).toHaveBeenCalledTimes(1);

    // 厳守: 開始ボタンはサーバー未起動でも無効にしない
    expect(screen.getByTestId("start-job-btn")).not.toBeDisabled();

    // Audit #2: probe例外時は「確認失敗」＋「再確認」ボタン（未起動ではない）
    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            has_active_translation_job: true,
            server_match: null,
          }),
          modelsProbeState: "failed",
          onProbeServer: vi.fn().mockResolvedValue(undefined),
          onStartServer,
        })}
      />
    );
    expect(screen.getByTestId("readiness-server")).toHaveTextContent("確認失敗");
    expect(screen.getByTestId("readiness-probe-server-btn")).toHaveTextContent("再確認");
    expect(screen.queryByTestId("readiness-start-server-btn")).not.toBeInTheDocument();

    // ジョブ実行中で server_unreachable のときは「推論サーバーを起動」が無効
    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            has_active_translation_job: true,
            server_match: {
              match_status: "server_unreachable",
              is_matched: false,
              message_ja: "接続できません",
            },
          }),
          modelsProbeState: "done",
          onStartServer,
        })}
      />
    );
    expect(screen.getByTestId("readiness-server")).toHaveTextContent("未起動");
    expect(screen.getByTestId("readiness-start-server-btn")).toBeDisabled();
  });

  it("6. サーバー不一致 (mismatch) と接続済み (matched / server_path_unverified)", () => {
    const reg = makeRegistered();
    const onRestartLlamaServer = vi.fn().mockResolvedValue(undefined);

    const { rerender } = render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            server_match: {
              match_status: "mismatch",
              is_matched: false,
              message_ja: "別モデルが起動中です",
            },
          }),
          modelsProbeState: "done",
          onStartServer: undefined,
          onRestartLlamaServer,
        })}
      />
    );

    const serverRow = screen.getByTestId("readiness-server");
    expect(serverRow).toHaveAttribute("data-state", "error");
    expect(serverRow).toHaveTextContent("不一致");
    expect(screen.getByTestId("screen1-model-server-mismatch")).toHaveTextContent(
      "別モデルが起動中です"
    );
    fireEvent.click(screen.getByTestId("screen1-restart-llama-server-btn"));
    expect(onRestartLlamaServer).toHaveBeenCalledWith(reg.registration_id);

    rerender(
      <Screen1HomePreflight
        {...makeScreen1Props({
          currentDocument: SAMPLE_DOC,
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
            server_match: {
              match_status: "matched",
              is_matched: true,
              message_ja: "一致しています",
            },
          }),
          modelsProbeState: "done",
        })}
      />
    );

    expect(screen.getByTestId("readiness-server")).toHaveAttribute("data-state", "ok");
    expect(screen.getByTestId("readiness-server")).toHaveTextContent("接続済み");
    expect(screen.queryByTestId("readiness-start-server-btn")).not.toBeInTheDocument();
  });

  it("7. モック選択中はモデル行・サーバー行とも「不要」になりボタンが出ない", () => {
    const reg = makeRegistered();
    render(
      <Screen1HomePreflight
        {...makeScreen1Props({
          jobConfig: { ...DEFAULT_CFG, use_mock_translator: true },
          modelsOverview: makeOverview({
            registered: [reg],
            active_model_id: reg.registration_id,
            active_model: reg,
          }),
        })}
      />
    );

    const modelRow = screen.getByTestId("readiness-model");
    expect(modelRow).toHaveTextContent("不要");
    expect(modelRow).toHaveTextContent("モック翻訳ではモデルとサーバーを使いません");

    const serverRow = screen.getByTestId("readiness-server");
    expect(serverRow).toHaveTextContent("不要");
    expect(serverRow).toHaveTextContent("モック翻訳ではモデルとサーバーを使いません");

    expect(screen.queryByTestId("toggle-screen1-model-drawer-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("readiness-probe-server-btn")).not.toBeInTheDocument();
    expect(screen.queryByTestId("readiness-start-server-btn")).not.toBeInTheDocument();
  });
});

describe("Batch C1/C2a: App auto-probe and shared connection store", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("calls fetchModelsOverview(true) exactly once when active_model exists in real mode, and shares connection status with Screen4", async () => {
    const reg = makeRegistered();
    mockApi.fetchModelsOverview.mockImplementation(async (probe?: boolean) => {
      if (probe) {
        return makeOverview({
          registered: [reg],
          active_model_id: reg.registration_id,
          active_model: reg,
          server_match: {
            match_status: "matched",
            is_matched: true,
            running_loaded_alias: "plamo-3-translate",
            message_ja: "一致しています",
          },
        });
      }
      return makeOverview({
        registered: [reg],
        active_model_id: reg.registration_id,
        active_model: reg,
        server_match: null,
      });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("readiness-server")).toHaveTextContent("接続済み");
    });

    const probeCalls = mockApi.fetchModelsOverview.mock.calls.filter(
      (args) => args[0] === true
    );
    expect(probeCalls).toHaveLength(1);
    expect(mockApi.fetchSystemDiagnostics).toHaveBeenCalledTimes(1);
    expect(mockApi.fetchSystemDiagnostics).toHaveBeenCalledWith(false);

    // 画面4でも共有接続ストアから一致した接続状態を表示する（C1監査#1対応）
    fireEvent.click(screen.getByTestId("nav-screen4-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("screen4-glossary-diagnostics")).toBeInTheDocument();
    });
    expect(screen.getByTestId("diag-llama-status")).toHaveTextContent(
      "実機接続正常 (connected — モデル: plamo-3-translate)"
    );
  });

  it("does not call fetchModelsOverview(true) when active_model is null", async () => {
    mockApi.fetchModelsOverview.mockResolvedValue(makeOverview());

    render(<App />);

    await waitFor(() => {
      expect(screen.getByTestId("readiness-model")).toHaveTextContent("未導入");
    });

    expect(mockApi.fetchModelsOverview).toHaveBeenCalledTimes(1);
    expect(mockApi.fetchModelsOverview).toHaveBeenCalledWith(false);
    const probeCalls = mockApi.fetchModelsOverview.mock.calls.filter(
      (args) => args[0] === true
    );
    expect(probeCalls).toHaveLength(0);
  });

  it("handles silent auto-probe failure with 確認失敗 + 再確認, then server_unreachable -> 推論サーバーを起動", async () => {
    const reg = makeRegistered();
    let stage: "probe_error" | "unreachable" | "started" = "probe_error";
    mockApi.fetchModelsOverview.mockImplementation(async (probe?: boolean) => {
      if (probe && stage === "probe_error") {
        throw new Error("Network failure during auto-probe");
      }
      return makeOverview({
        registered: [reg],
        active_model_id: reg.registration_id,
        active_model: reg,
        server_match: probe
          ? stage === "unreachable"
            ? {
                match_status: "server_unreachable",
                is_matched: false,
                message_ja: "未起動",
              }
            : {
                match_status: "matched",
                is_matched: true,
                message_ja: "一致しました",
              }
          : null,
      });
    });
    mockApi.restartLlamaServerForActiveModel.mockImplementation(async () => {
      stage = "started";
      return {
        status: "restarted",
        pid: 12345,
        model_path: reg.file_path,
        model_alias: reg.catalog_model_id,
        registration_id: reg.registration_id,
        catalog_model_id: reg.catalog_model_id,
        display_name: reg.display_name,
        endpoint_url: "http://127.0.0.1:8000/v1",
        compute_mode: "vulkan",
        executable_path: "/bin/llama-server",
        connection_status: "connected",
        server_match: {
          match_status: "matched",
          is_matched: true,
          message_ja: "一致しました",
        },
        stopped_pids: [],
        message_ja: "推論サーバーを起動しました。",
      };
    });

    render(<App />);

    // 1. probe 例外時は「確認失敗」＋「再確認」（「未起動」にはしない）
    await waitFor(() => {
      expect(screen.getByTestId("readiness-server")).toHaveTextContent("確認失敗");
    });
    expect(screen.getByTestId("readiness-probe-server-btn")).toHaveTextContent("再確認");
    expect(screen.queryByTestId("readiness-start-server-btn")).not.toBeInTheDocument();

    // 2. 再確認で server_unreachable が返ったら「未起動」＋「推論サーバーを起動」
    stage = "unreachable";
    fireEvent.click(screen.getByTestId("readiness-probe-server-btn"));
    await waitFor(() => {
      expect(screen.getByTestId("readiness-server")).toHaveTextContent("未起動");
    });
    expect(screen.getByTestId("readiness-start-server-btn")).toHaveTextContent(
      "推論サーバーを起動"
    );

    // 3. 起動で接続済みになる
    fireEvent.click(screen.getByTestId("readiness-start-server-btn"));

    await waitFor(() => {
      expect(screen.getByTestId("readiness-server")).toHaveTextContent("接続済み");
    });
    expect(mockApi.restartLlamaServerForActiveModel).toHaveBeenCalledWith({
      registration_id: reg.registration_id,
    });
  });
});
