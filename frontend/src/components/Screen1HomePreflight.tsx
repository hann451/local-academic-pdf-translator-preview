/**
 * Screen 1: Home, PDF Registration, Preflight Inspection & Job Configuration (Section 5).
 */

import React, { useRef, useState } from "react";
import type {
  Document,
  Glossary,
  Job,
  JobState,
  ModelDownloadJob,
  ModelServerRestartResponse,
  ModelsOverviewResponse,
  RegisteredModel,
  RegisterLocalModelRequest,
  StartModelDownloadRequest,
  TranslationJobConfig,
} from "../types/api";
import type {
  ModelsProbeState,
  SharedServerConnectionState,
} from "../types/connection";
import { validateAndParsePageRange } from "../utils/pageRange";
import { ButtonSpinner } from "../utils/useActionButtonState";
import type { LastJobCandidate } from "./LastJobCard";
import { ModelLicenseNotice, resolveActiveCatalogModel } from "./ModelLicenseNotice";
import {
  describeServerMatchStatus,
  ModelSelectionPanel,
  verificationStatusLabel,
} from "./ModelSelectionPanel";

export type { ModelsProbeState } from "../types/connection";

const FIRST_RUN_GUIDE_STORAGE_KEY = "pb.firstRunGuideDismissed";

const ACTIVE_JOB_STATES = new Set<JobState>([
  "created",
  "preflight",
  "parsing",
  "translating",
  "validating",
  "typesetting",
]);

export interface Screen1Props {
  currentDocument: Document | null;
  currentJob?: Job | null;
  lastJobCandidate?: LastJobCandidate | null;
  jobConfig: TranslationJobConfig;
  glossaries: Glossary[];
  llamaServerUrl?: string | null;
  modelsOverview?: ModelsOverviewResponse | null;
  modelsProbeState?: ModelsProbeState;
  serverConnectionState?: SharedServerConnectionState;
  activeModelDownload?: ModelDownloadJob | null;
  isLoadingModels?: boolean;
  isSwitchingServer?: boolean;
  modelsError?: string | null;
  isUploading: boolean;
  uploadError: string | null;
  isStartingJob: boolean;
  jobStartError: string | null;
  onUploadFile: (file: File) => Promise<void>;
  onUpdateJobConfig: (next: TranslationJobConfig) => void;
  onOpenProtectionScreen: () => void;
  onOpenModelsScreen?: () => void;
  onRefreshModels?: (probeLlama: boolean) => Promise<void>;
  onProbeServer?: () => Promise<void>;
  onStartServer?: () => Promise<ModelServerRestartResponse | void>;
  onBrowseLocalModelFile?: () => Promise<string | null>;
  onRegisterLocalModel?: (payload: RegisterLocalModelRequest) => Promise<RegisteredModel>;
  onSelectModel?: (registrationId: string) => Promise<void>;
  onDeleteModel?: (registrationId: string) => Promise<void>;
  onStartModelDownload?: (payload: StartModelDownloadRequest) => Promise<ModelDownloadJob>;
  onCancelModelDownload?: (downloadId: string) => Promise<void>;
  onRestartLlamaServer?: (registrationId?: string | null) => Promise<ModelServerRestartResponse | void>;
  onBrowseManagedModelsDir?: () => Promise<string | null>;
  onUpdateManagedModelsDir?: (modelsDir: string) => Promise<void>;
  onStartTranslationJob: () => Promise<void>;
}

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatLlamaEndpointDisplay(llamaServerUrl?: string | null): string | null {
  const raw = (llamaServerUrl || "").trim().replace(/\/+$/, "");
  if (!raw) return null;
  const httpMatch = raw.match(/^http:\/\/([^/]+)(?:\/v1)?$/i);
  if (httpMatch) {
    return httpMatch[1];
  }
  return raw.replace(/\/v1$/i, "");
}

export const Screen1HomePreflight: React.FC<Screen1Props> = ({
  currentDocument,
  currentJob = null,
  lastJobCandidate = null,
  jobConfig,
  glossaries,
  llamaServerUrl = null,
  modelsOverview = null,
  modelsProbeState = "idle",
  serverConnectionState,
  activeModelDownload = null,
  isLoadingModels = false,
  isSwitchingServer = false,
  modelsError = null,
  isUploading,
  uploadError,
  isStartingJob,
  jobStartError,
  onUploadFile,
  onUpdateJobConfig,
  onOpenProtectionScreen,
  onOpenModelsScreen,
  onRefreshModels,
  onProbeServer,
  onStartServer,
  onBrowseLocalModelFile,
  onRegisterLocalModel,
  onSelectModel,
  onDeleteModel,
  onStartModelDownload,
  onCancelModelDownload,
  onRestartLlamaServer,
  onBrowseManagedModelsDir,
  onUpdateManagedModelsDir,
  onStartTranslationJob,
}) => {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const selectPdfBtnRef = useRef<HTMLButtonElement | null>(null);
  const startBlockersRef = useRef<HTMLDivElement | null>(null);
  const rangeModeCustomRef = useRef<HTMLInputElement | null>(null);
  const pageRangeInputRef = useRef<HTMLInputElement | null>(null);
  const outputMonoCheckboxRef = useRef<HTMLInputElement | null>(null);
  const startSubmitLockRef = useRef<boolean>(false);
  const serverActionLockRef = useRef<boolean>(false);
  const probeActionLockRef = useRef<boolean>(false);
  const [isDraggingOver, setIsDraggingOver] = useState(false);
  const [lastSelectedFile, setLastSelectedFile] = useState<File | null>(null);
  const endpointDisplay = formatLlamaEndpointDisplay(llamaServerUrl);
  const [showModelDrawer, setShowModelDrawer] = useState<boolean>(false);
  const [quickSwitchError, setQuickSwitchError] = useState<string | null>(null);
  const [quickSwitchMessage, setQuickSwitchMessage] = useState<string | null>(null);
  const [isQuickSwitching, setIsQuickSwitching] = useState<boolean>(false);
  const [isLocalProbing, setIsLocalProbing] = useState<boolean>(false);
  const [softGateTriggered, setSoftGateTriggered] = useState<boolean>(false);
  const [isGuideDismissed, setIsGuideDismissed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(FIRST_RUN_GUIDE_STORAGE_KEY) === "1";
    } catch {
      return false;
    }
  });
  const [rangeMode, setRangeMode] = useState<"all" | "custom">(
    jobConfig.page_range_spec ? "custom" : "all"
  );
  const [customRangeInput, setCustomRangeInput] = useState<string>(
    jobConfig.page_range_spec || "1"
  );

  const totalPages = currentDocument?.page_count || 1;
  const pageRangeValidation =
    rangeMode === "all"
      ? validateAndParsePageRange(null, totalPages)
      : validateAndParsePageRange(customRangeInput, totalPages);

  const isDocumentUnsupported =
    !!currentDocument &&
    (currentDocument.is_corrupted ||
      currentDocument.is_encrypted ||
      currentDocument.is_scanned_pdf ||
      currentDocument.extractable_Sync_status !== "ok");

  const isPdfReady = Boolean(currentDocument && !isDocumentUnsupported);

  const hasAtLeastOneOutput =
    jobConfig.output_mono_pdf ||
    jobConfig.output_dual_pdf ||
    jobConfig.only_roundtrip_preservation;

  const canStartJob =
    !!currentDocument &&
    !isDocumentUnsupported &&
    !isUploading &&
    !isStartingJob &&
    pageRangeValidation.valid &&
    hasAtLeastOneOutput;

  const activeModel = modelsOverview?.active_model ?? null;
  const defaultCatalogModel =
    modelsOverview?.catalog.find((c) => c.is_default) ??
    modelsOverview?.catalog[0] ??
    null;
  const activeCatalogModel = resolveActiveCatalogModel(modelsOverview);
  const effectiveProbeState: ModelsProbeState =
    serverConnectionState?.probeState ?? modelsProbeState;
  const serverMatch =
    serverConnectionState !== undefined
      ? serverConnectionState.serverMatch
      : modelsOverview?.server_match ?? null;
  const matchDisplay = describeServerMatchStatus(
    serverMatch,
    undefined,
    effectiveProbeState
  );
  const usableRegistered = (modelsOverview?.registered ?? []).filter(
    (r) => r.verification.file_exists && r.verification.format_valid
  );
  const hasModelActions = Boolean(
    onRefreshModels &&
      onBrowseLocalModelFile &&
      onRegisterLocalModel &&
      onSelectModel &&
      onDeleteModel &&
      onStartModelDownload &&
      onCancelModelDownload
  );
  const isMockMode = jobConfig.use_mock_translator;
  const isDownloadingModel = Boolean(
    activeModelDownload &&
      (activeModelDownload.status === "downloading" ||
        activeModelDownload.status === "verifying")
  );
  const isJobRunning = Boolean(currentJob && ACTIVE_JOB_STATES.has(currentJob.state));
  const hasActiveJob =
    Boolean(modelsOverview?.has_active_translation_job) || isJobRunning;
  const isLastJobCompleted =
    currentJob?.state === "completed" ||
    currentJob?.state === "completed_with_warnings" ||
    lastJobCandidate?.state === "completed" ||
    lastJobCandidate?.state === "completed_with_warnings";

  const handleServerStartOrRestart = async () => {
    if (serverActionLockRef.current || isSwitchingServer) return;
    serverActionLockRef.current = true;
    setQuickSwitchError(null);
    setQuickSwitchMessage(null);
    try {
      const action = onStartServer
        ? () => onStartServer()
        : onRestartLlamaServer
        ? () => onRestartLlamaServer(modelsOverview?.active_model_id ?? null)
        : null;
      if (!action) return;
      const res = await action();
      if (res && typeof res === "object" && "message_ja" in res && res.message_ja) {
        setQuickSwitchMessage(res.message_ja);
      }
    } catch (err) {
      setQuickSwitchError(err instanceof Error ? err.message : String(err));
    } finally {
      serverActionLockRef.current = false;
    }
  };

  const handleProbeServerClick = async () => {
    if (
      probeActionLockRef.current ||
      isLocalProbing ||
      effectiveProbeState === "probing"
    ) {
      return;
    }
    const probeFn = onProbeServer ?? (onRefreshModels ? () => onRefreshModels(true) : null);
    if (!probeFn) return;
    probeActionLockRef.current = true;
    setIsLocalProbing(true);
    try {
      await probeFn();
    } finally {
      probeActionLockRef.current = false;
      setIsLocalProbing(false);
    }
  };

  const handleFileChosen = async (file: File) => {
    if (isUploading) return;
    setLastSelectedFile(file);
    await onUploadFile(file);
  };

  const handleDismissGuide = () => {
    setIsGuideDismissed(true);
    try {
      window.localStorage.setItem(FIRST_RUN_GUIDE_STORAGE_KEY, "1");
    } catch {
      /* noop */
    }
  };

  const hardBlockers: Array<{ key: string; message: string; focus: () => void }> = [];
  if (isUploading) {
    hardBlockers.push({
      key: "uploading-pdf",
      message: "PDFをアップロード中です",
      focus: () => {
        startBlockersRef.current?.focus();
        startBlockersRef.current?.scrollIntoView?.({ block: "nearest" });
      },
    });
  } else if (!currentDocument) {
    hardBlockers.push({
      key: "no-pdf",
      message: "PDFを登録してください",
      focus: () => {
        selectPdfBtnRef.current?.focus();
        selectPdfBtnRef.current?.scrollIntoView?.({ block: "nearest" });
      },
    });
  } else if (isDocumentUnsupported) {
    hardBlockers.push({
      key: "unsupported-pdf",
      message: "このPDFは翻訳できません",
      focus: () => {
        selectPdfBtnRef.current?.focus();
        selectPdfBtnRef.current?.scrollIntoView?.({ block: "nearest" });
      },
    });
  }
  if (!pageRangeValidation.valid) {
    hardBlockers.push({
      key: "invalid-range",
      message: "ページ指定を直してください",
      focus: () => {
        const target = pageRangeInputRef.current ?? rangeModeCustomRef.current;
        target?.focus();
        target?.scrollIntoView?.({ block: "nearest" });
      },
    });
  }
  if (!hasAtLeastOneOutput) {
    hardBlockers.push({
      key: "no-output",
      message: "出力するPDFを1つ以上選んでください",
      focus: () => {
        outputMonoCheckboxRef.current?.focus();
        outputMonoCheckboxRef.current?.scrollIntoView?.({ block: "nearest" });
      },
    });
  }

  const warningBlockers: string[] = [];
  if (!isMockMode && !jobConfig.only_roundtrip_preservation) {
    if (modelsOverview && !activeModel) {
      warningBlockers.push("翻訳モデルを導入してください");
    } else if (serverMatch?.match_status === "server_unreachable") {
      warningBlockers.push("推論サーバーが起動していません");
    } else if (
      serverMatch?.match_status === "mismatch" ||
      serverMatch?.match_status === "selected_model_invalid"
    ) {
      warningBlockers.push("モデルと推論サーバーが一致していません");
    }
  }

  const outputLabels: string[] = [];
  if (jobConfig.output_mono_pdf) outputLabels.push("日本語PDF");
  if (jobConfig.output_dual_pdf) outputLabels.push("対訳PDF");
  if (jobConfig.only_roundtrip_preservation) outputLabels.push("ラウンドトリップ検証");
  const startSummaryText = currentDocument
    ? `対象: ${
        rangeMode === "all"
          ? `${currentDocument.page_count}ページ`
          : pageRangeValidation.valid
          ? `${pageRangeValidation.displayPages.length}ページ`
          : "ページ指定エラー"
      } ・ 出力: ${outputLabels.length > 0 ? outputLabels.join("・") : "未選択"}`
    : "対象: PDF未登録";

  const hasBlockers = hardBlockers.length > 0 || warningBlockers.length > 0;

  const handleStartClick = async () => {
    if (isStartingJob || startSubmitLockRef.current || isJobRunning) {
      return;
    }
    if (hardBlockers.length > 0 || !canStartJob) {
      setSoftGateTriggered(true);
      hardBlockers[0]?.focus();
      return;
    }
    setSoftGateTriggered(false);
    startSubmitLockRef.current = true;
    try {
      await onStartTranslationJob();
    } finally {
      startSubmitLockRef.current = false;
    }
  };

  return (
    <div className="screen-container" data-testid="screen1-home">
      {!isGuideDismissed && (
        <aside
          className="first-run-guide"
          data-testid="first-run-guide"
          aria-label="はじめての使い方"
        >
          <div className="first-run-guide-body">
            <span className="first-run-guide-title">はじめての使い方</span>
            <ol className="first-run-steps">
              <li className={`first-run-step${isPdfReady ? " is-done" : " is-current"}`}>
                <span className="first-run-step-num" aria-hidden="true">
                  {isPdfReady ? "✓" : "1"}
                </span>
                <span>PDFを登録</span>
              </li>
              <li className={`first-run-step${isPdfReady ? " is-current" : ""}`}>
                <span className="first-run-step-num" aria-hidden="true">2</span>
                <span>設定を確認して翻訳開始</span>
              </li>
              <li className={`first-run-step${isLastJobCompleted ? " is-done" : ""}`}>
                <span className="first-run-step-num" aria-hidden="true">
                  {isLastJobCompleted ? "✓" : "3"}
                </span>
                <span>結果を確認して保存</span>
              </li>
            </ol>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            data-testid="dismiss-first-run-guide-btn"
            aria-label="はじめての使い方を閉じる"
            onClick={handleDismissGuide}
          >
            閉じる
          </button>
        </aside>
      )}
      <div className="grid-2col">
        {/* Left Column: PDF Upload & Preflight Inspection */}
        <section className="card card-primary-stage" aria-labelledby="upload-section-title">
          <h2 id="upload-section-title" className="card-title">
            論文PDF
          </h2>
          <p className="card-subtitle">
            外部送信なし・PC内だけで安全に翻訳します。
          </p>

          <div
            data-testid="pdf-dropzone"
            className={`${currentDocument ? "dropzone-compact" : "dropzone"}${
              isDraggingOver ? " is-dragging" : ""
            }`}
            onDragOver={(ev) => {
              ev.preventDefault();
              setIsDraggingOver(true);
            }}
            onDragLeave={() => setIsDraggingOver(false)}
            onDrop={(ev) => {
              ev.preventDefault();
              setIsDraggingOver(false);
              const file = ev.dataTransfer.files?.[0];
              if (file) {
                void handleFileChosen(file);
              }
            }}
            style={{ marginBottom: "var(--space-4)" }}
          >
            <input
              ref={fileInputRef}
              type="file"
              accept=".pdf,application/pdf"
              data-testid="pdf-file-input"
              disabled={isUploading}
              style={{ display: "none" }}
              onChange={(ev) => {
                const file = ev.target.files?.[0];
                if (file) {
                  void handleFileChosen(file);
                }
              }}
            />
            {currentDocument ? (
              <div className="cluster" style={{ justifyContent: "space-between", width: "100%" }}>
                <button
                  ref={selectPdfBtnRef}
                  type="button"
                  className="btn btn-secondary btn-sm"
                  data-testid="select-pdf-btn"
                  disabled={isUploading}
                  aria-busy={isUploading || undefined}
                  onClick={() => fileInputRef.current?.click()}
                >
                  {isUploading ? (
                    <>
                      <ButtonSpinner />
                      <span>処理中...</span>
                    </>
                  ) : (
                    "別のPDFを選ぶ"
                  )}
                </button>
                <span className="text-meta">
                  PDFのドロップでも差し替えできます
                </span>
              </div>
            ) : (
              <>
                <div className="text-ui" style={{ fontWeight: 600, marginBottom: "var(--space-2)", color: "var(--color-text-primary)" }}>
                  {isUploading
                    ? "PDFを確認中..."
                    : "PDFをここにドロップ、または選択"}
                </div>
                <button
                  ref={selectPdfBtnRef}
                  type="button"
                  className="btn btn-primary"
                  data-testid="select-pdf-btn"
                  disabled={isUploading}
                  aria-busy={isUploading || undefined}
                  onClick={() => fileInputRef.current?.click()}
                >
                  {isUploading ? (
                    <>
                      <ButtonSpinner />
                      <span>処理中...</span>
                    </>
                  ) : (
                    "PDFファイルを選択"
                  )}
                </button>
              </>
            )}
          </div>

          {uploadError && (
            <div
              role="alert"
              data-testid="upload-error-banner"
              className="alert alert-error"
              style={{ marginBottom: "var(--space-4)" }}
            >
              <div>
                <strong>アップロード失敗:</strong> {uploadError}
              </div>
              {lastSelectedFile && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  data-testid="retry-upload-btn"
                  disabled={isUploading}
                  style={{ marginTop: "var(--space-2)" }}
                  onClick={() => void handleFileChosen(lastSelectedFile)}
                >
                  同じファイルで再試行 ({lastSelectedFile.name})
                </button>
              )}
            </div>
          )}

          {currentDocument && (
            <div
              data-testid="preflight-result-card"
              className="subpanel"
              style={{ padding: "var(--space-4)" }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  flexWrap: "wrap",
                  gap: "var(--space-2)",
                  marginBottom: "var(--space-3)",
                }}
              >
                <h3 style={{ margin: 0, fontSize: "var(--text-h3)" }}>
                  登録済みPDF
                </h3>
                <span
                  data-testid="preflight-status-badge"
                  className={`badge ${
                    isDocumentUnsupported ? "badge-error" : "badge-success"
                  }`}
                >
                  {isDocumentUnsupported
                    ? `非対応 (${currentDocument.extractable_Sync_status})`
                    : "テキスト抽出可能 (OK)"}
                </span>
              </div>

              <dl className="meta-grid">
                <div>
                  <dt>総ページ数</dt>
                  <dd data-testid="doc-page-count">{currentDocument.page_count} ページ</dd>
                </div>
                <div>
                  <dt>ファイルサイズ</dt>
                  <dd data-testid="doc-file-size">
                    {formatBytes(currentDocument.file_size_bytes)} (
                    {currentDocument.file_size_bytes.toLocaleString()} bytes)
                  </dd>
                </div>
              </dl>

              <details className="details-drawer">
                <summary>PDFの詳細情報（ID・SHA-256・ページ詳細）</summary>
                <dl className="meta-grid">
                  <div>
                    <dt>ドキュメントID</dt>
                    <dd data-testid="doc-id-value">{currentDocument.id}</dd>
                  </div>
                  <div>
                    <dt>抽出ステータス</dt>
                    <dd data-testid="doc-extract-status">
                      {currentDocument.extractable_Sync_status}
                    </dd>
                  </div>
                  <div style={{ gridColumn: "1 / -1" }}>
                    <dt>原本 SHA-256 ハッシュ</dt>
                    <dd
                      data-testid="doc-sha256"
                      className="text-mono"
                      style={{ wordBreak: "break-all" }}
                    >
                      {currentDocument.sha256_hash}
                    </dd>
                  </div>
                </dl>

                <div
                  style={{
                    display: "flex",
                    gap: "var(--space-2)",
                    flexWrap: "wrap",
                    marginTop: "var(--space-3)",
                  }}
                >
                  <span
                    className={`badge ${
                      currentDocument.is_scanned_pdf ? "badge-error" : "badge-neutral"
                    }`}
                  >
                    スキャン判定: {currentDocument.is_scanned_pdf ? "スキャンPDF (非対応)" : "デジタルテキストPDF"}
                  </span>
                  <span
                    className={`badge ${
                      currentDocument.is_corrupted ? "badge-error" : "badge-neutral"
                    }`}
                  >
                    破損判定: {currentDocument.is_corrupted ? "破損あり" : "正常"}
                  </span>
                  <span
                    className={`badge ${
                      currentDocument.is_encrypted ? "badge-error" : "badge-neutral"
                    }`}
                  >
                    暗号化判定: {currentDocument.is_encrypted ? "暗号化あり" : "なし"}
                  </span>
                </div>

                {currentDocument.pages.length > 0 && (
                  <div style={{ marginTop: "var(--space-4)" }}>
                    <div className="form-label" style={{ marginBottom: "var(--space-2)" }}>
                      ページ別ジオメトリ・CropBox情報（1始まり表示）:
                    </div>
                    <div style={{ maxHeight: "140px", overflowY: "auto" }}>
                      <table className="compact-table">
                        <thead>
                          <tr>
                            <th>ページ</th>
                            <th>寸法 (pt)</th>
                            <th>回転</th>
                            <th>段組推定</th>
                            <th>CID率</th>
                          </tr>
                        </thead>
                        <tbody>
                          {currentDocument.pages.map((p) => (
                            <tr key={p.page_index}>
                              <td>Page {p.page_index + 1}</td>
                              <td>
                                {p.width_pt.toFixed(1)} × {p.height_pt.toFixed(1)}
                              </td>
                              <td>{p.rotation_deg}°</td>
                              <td>{p.column_count}段</td>
                              <td>{(p.cid_ratio * 100).toFixed(1)}%</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </details>

              {isDocumentUnsupported && (
                <div
                  role="alert"
                  data-testid="unsupported-pdf-alert"
                  className="alert alert-error"
                  style={{ marginTop: "var(--space-3)" }}
                >
                  <strong>処理対象外PDF（無断OCR・暗黙変換は行いません）:</strong>{" "}
                  {currentDocument.unsupported_reason ||
                    "テキスト抽出不可、スキャン画像、暗号化、または破損が検出されたため翻訳ジョブを開始できません。"}
                </div>
              )}

              {!isDocumentUnsupported && (
                <div style={{ marginTop: "var(--space-4)", display: "flex", gap: "var(--space-3)" }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    data-testid="open-screen2-btn"
                    onClick={onOpenProtectionScreen}
                  >
                    画面2へ：数式・図表の保護を確認
                  </button>
                </div>
              )}
            </div>
          )}
        </section>

        {/* Right Column: Job Configuration */}
        <section className="card" aria-labelledby="job-config-title">
          <h2 id="job-config-title" className="card-title">
            翻訳設定
          </h2>

          {/* Readiness Panel */}
          <section
            aria-labelledby="readiness-title"
            data-testid="readiness-panel"
            className="readiness-panel"
          >
            <h3 id="readiness-title" className="readiness-title">
              準備状況
            </h3>
            <ul className="readiness-list">
              <li
                data-testid="readiness-pdf"
                data-state={
                  !currentDocument ? "todo" : isDocumentUnsupported ? "error" : "ok"
                }
              >
                <span className="readiness-label">PDF</span>
                <div className="readiness-status">
                  {!currentDocument ? (
                    <>
                      <span className="badge badge-neutral">未登録</span>
                      <span className="readiness-desc">PDFを登録してください</span>
                    </>
                  ) : isDocumentUnsupported ? (
                    <>
                      <span className="badge badge-error">非対応</span>
                      <span className="readiness-desc">このPDFは翻訳できません</span>
                    </>
                  ) : (
                    <>
                      <span className="badge badge-success">準備完了</span>
                      <span className="readiness-desc">
                        {currentDocument.original_filename}（{currentDocument.page_count}ページ）
                      </span>
                    </>
                  )}
                </div>
                <div className="readiness-action">
                  {!currentDocument && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      data-testid="readiness-select-pdf-btn"
                      onClick={() => {
                        selectPdfBtnRef.current?.focus();
                        selectPdfBtnRef.current?.scrollIntoView?.({ block: "nearest" });
                      }}
                    >
                      PDFを選択
                    </button>
                  )}
                </div>
              </li>
            </ul>

            <div data-testid="screen1-model-card" className="readiness-model-group">
              <ul className="readiness-list">
                <li
                  data-testid="readiness-model"
                  data-state={
                    isMockMode
                      ? "ok"
                      : !modelsOverview || isDownloadingModel
                      ? "loading"
                      : !activeModel
                      ? "todo"
                      : "ok"
                  }
                >
                  <span className="readiness-label">翻訳モデル</span>
                  <div className="readiness-status">
                    {isMockMode ? (
                      <>
                        <span className="badge badge-neutral">不要</span>
                        <span className="readiness-desc">
                          モック翻訳ではモデルとサーバーを使いません
                        </span>
                      </>
                    ) : !modelsOverview ? (
                      <>
                        <span className="badge badge-neutral">確認中</span>
                        <span className="readiness-desc">―</span>
                      </>
                    ) : isDownloadingModel && activeModelDownload ? (
                      <>
                        <span className="badge badge-info">
                          取得中 {Math.round(activeModelDownload.percent)}%
                        </span>
                        <span className="readiness-desc">―</span>
                      </>
                    ) : !activeModel ? (
                      <>
                        <span className="badge badge-warning">未導入</span>
                        <span
                          data-testid="screen1-active-model-display"
                          className="readiness-desc"
                        >
                          翻訳にはモデルが必要です（0.8B 約0.6GB）
                        </span>
                      </>
                    ) : (
                      <>
                        <span className="badge badge-success">準備完了</span>
                        <span
                          data-testid="screen1-active-model-display"
                          className="readiness-desc"
                        >
                          {activeModel.display_name}（{activeModel.quantization}）
                        </span>
                        {(() => {
                          const verInfo = verificationStatusLabel(activeModel);
                          return (
                            <span
                              data-testid="screen1-active-model-verification-badge"
                              data-verification-stage={verInfo.stage}
                              title="この登録モデルについての過去の検証実績"
                              className={`badge ${verInfo.badgeClass}`}
                            >
                              {verInfo.label}
                            </span>
                          );
                        })()}
                      </>
                    )}
                  </div>
                  <div className="readiness-action">
                    {!isMockMode &&
                      modelsOverview &&
                      !isDownloadingModel &&
                      hasModelActions && (
                        <button
                          type="button"
                          className={
                            activeModel
                              ? "btn btn-secondary btn-sm"
                              : "btn btn-primary btn-sm"
                          }
                          data-testid="toggle-screen1-model-drawer-btn"
                          onClick={() => setShowModelDrawer((prev) => !prev)}
                        >
                          {showModelDrawer
                            ? "閉じる"
                            : activeModel
                            ? "変更"
                            : "モデルを導入"}
                        </button>
                      )}
                  </div>
                </li>

                {(() => {
                  if (isMockMode) {
                    return (
                      <li data-testid="readiness-server" data-state="ok">
                        <span className="readiness-label">推論サーバー</span>
                        <div className="readiness-status">
                          <span className="badge badge-neutral">不要</span>
                          <span className="readiness-desc">
                            モック翻訳ではモデルとサーバーを使いません
                          </span>
                        </div>
                        <div className="readiness-action" />
                      </li>
                    );
                  }

                  if (!modelsOverview || !activeModel) {
                    return (
                      <li data-testid="readiness-server" data-state="todo">
                        <span className="readiness-label">推論サーバー</span>
                        <div className="readiness-status">
                          <span className="badge badge-neutral">―</span>
                          <span className="readiness-desc">
                            モデル導入後に確認します
                          </span>
                        </div>
                        <div className="readiness-action" />
                      </li>
                    );
                  }

                  const matchCode = serverMatch?.match_status ?? null;
                  const isMismatch =
                    matchCode === "mismatch" ||
                    matchCode === "selected_model_invalid";
                  const isProbing =
                    (effectiveProbeState === "probing" || isLocalProbing) &&
                    !isSwitchingServer;
                  const isServerUnreachable = matchCode === "server_unreachable";
                  const isConnected =
                    matchCode === "matched" ||
                    matchCode === "matched_same_model_different_path" ||
                    matchCode === "server_path_unverified";
                  const isProbeFailed =
                    effectiveProbeState === "failed" &&
                    !isServerUnreachable &&
                    !isMismatch &&
                    !isConnected;

                  if (isMismatch && !isProbing) {
                    return (
                      <li
                        data-testid="readiness-server"
                        data-state="error"
                        aria-busy={isSwitchingServer || undefined}
                      >
                        <span className="readiness-label">推論サーバー</span>
                        <div className="readiness-status">
                          <span className="badge badge-error">不一致</span>
                          <span className="readiness-desc">
                            {isSwitchingServer
                              ? "推論サーバーを再起動・モデルをロード中..."
                              : matchCode === "selected_model_invalid"
                              ? "選択中のモデルを利用できません"
                              : "別のモデルが起動しています"}
                          </span>
                        </div>
                        <div className="readiness-action">
                          {matchCode === "mismatch" &&
                            (onRestartLlamaServer || onStartServer) && (
                              <button
                                type="button"
                                className="btn btn-primary btn-sm"
                                data-testid="screen1-restart-llama-server-btn"
                                disabled={
                                  isSwitchingServer ||
                                  isQuickSwitching ||
                                  hasActiveJob
                                }
                                aria-busy={isSwitchingServer || undefined}
                                onClick={() => void handleServerStartOrRestart()}
                              >
                                {isSwitchingServer ? (
                                  <>
                                    <ButtonSpinner />
                                    <span>推論サーバーを再起動・モデルをロード中...</span>
                                  </>
                                ) : (
                                  "このモデルで推論サーバーを再起動して切り替える"
                                )}
                              </button>
                            )}
                        </div>
                      </li>
                    );
                  }

                  if (isServerUnreachable && !isProbing) {
                    return (
                      <li
                        data-testid="readiness-server"
                        data-state="warn"
                        aria-busy={isSwitchingServer || undefined}
                      >
                        <span className="readiness-label">推論サーバー</span>
                        <div className="readiness-status">
                          <span className="badge badge-warning">未起動</span>
                          <span className="readiness-desc">
                            {isSwitchingServer
                              ? "推論サーバーを再起動・モデルをロード中..."
                              : "推論サーバーが起動していません"}
                          </span>
                        </div>
                        <div className="readiness-action">
                          {(onStartServer || onRestartLlamaServer) && (
                            <button
                              type="button"
                              className="btn btn-primary btn-sm"
                              data-testid="readiness-start-server-btn"
                              disabled={
                                isSwitchingServer ||
                                isQuickSwitching ||
                                hasActiveJob
                              }
                              aria-busy={isSwitchingServer || undefined}
                              onClick={() => void handleServerStartOrRestart()}
                            >
                              {isSwitchingServer ? (
                                <>
                                  <ButtonSpinner />
                                  <span>推論サーバーを再起動・モデルをロード中...</span>
                                </>
                              ) : (
                                "推論サーバーを起動"
                              )}
                            </button>
                          )}
                        </div>
                      </li>
                    );
                  }

                  if (isConnected && !isProbing) {
                    return (
                      <li data-testid="readiness-server" data-state="ok">
                        <span className="readiness-label">推論サーバー</span>
                        <div className="readiness-status">
                          <span className="badge badge-success">接続済み</span>
                          <span className="readiness-desc">―</span>
                        </div>
                        <div className="readiness-action" />
                      </li>
                    );
                  }

                  const canProbe = Boolean(onProbeServer || onRefreshModels);
                  const probeBtnBusy = isProbing;
                  return (
                    <li
                      data-testid="readiness-server"
                      data-state={isProbing ? "loading" : isProbeFailed ? "warn" : "todo"}
                      aria-busy={isProbing || isSwitchingServer || undefined}
                    >
                      <span className="readiness-label">推論サーバー</span>
                      <div className="readiness-status">
                        <span
                          className={`badge ${
                            isProbing
                              ? "badge-neutral"
                              : isProbeFailed
                              ? "badge-warning"
                              : "badge-neutral"
                          }`}
                        >
                          {isProbing ? "確認中" : isProbeFailed ? "確認失敗" : "未確認"}
                        </span>
                        <span className="readiness-desc">
                          {isProbing
                            ? "―"
                            : isSwitchingServer
                            ? "推論サーバーを再起動・モデルをロード中..."
                            : isProbeFailed
                            ? "推論サーバーの接続確認に失敗しました"
                            : "まだ接続を確認していません"}
                        </span>
                      </div>
                      <div className="readiness-action">
                        {canProbe && (
                          <button
                            key="readiness-probe-server-btn"
                            type="button"
                            className="btn btn-secondary btn-sm"
                            data-testid="readiness-probe-server-btn"
                            disabled={isSwitchingServer || isQuickSwitching}
                            aria-disabled={
                              probeBtnBusy ||
                              isSwitchingServer ||
                              isQuickSwitching ||
                              undefined
                            }
                            aria-busy={probeBtnBusy || undefined}
                            onClick={() => void handleProbeServerClick()}
                          >
                            {probeBtnBusy ? (
                              <>
                                <ButtonSpinner />
                                <span>確認中...</span>
                              </>
                            ) : isProbeFailed ? (
                              "再確認"
                            ) : (
                              "接続を確認"
                            )}
                          </button>
                        )}
                      </div>
                    </li>
                  );
                })()}
              </ul>

              {!isMockMode &&
                modelsOverview &&
                serverMatch &&
                (serverMatch.match_status === "mismatch" ||
                  serverMatch.match_status === "selected_model_invalid") && (
                  <div
                    role="alert"
                    data-testid="screen1-model-server-mismatch"
                    className="alert alert-error"
                    style={{ marginTop: "var(--space-2)" }}
                  >
                    <strong>モデル不整合・起動切替が必要:</strong>{" "}
                    {serverMatch.message_ja}
                  </div>
                )}

              {modelsOverview && (
                <details
                  className="details-drawer details-drawer-compact"
                  style={{ marginTop: "var(--space-2)" }}
                >
                  <summary>モデル詳細・検証履歴・接続メモ</summary>
                  {activeModel && (
                    <div
                      className="text-meta"
                      style={{ color: "var(--color-text-secondary)" }}
                    >
                      <div>
                        ファイル: <code>{activeModel.file_path}</code>
                      </div>
                      <div
                        data-testid="screen1-verification-history-note"
                        className="text-meta"
                        style={{ marginTop: "var(--space-1)" }}
                      >
                        過去の検証実績:{" "}
                        {verificationStatusLabel(activeModel).detailText}
                      </div>
                    </div>
                  )}
                  <div
                    data-testid="screen1-current-server-status"
                    className="text-meta"
                    style={{ marginTop: activeModel ? "var(--space-1)" : 0 }}
                  >
                    接続状態:{" "}
                    <span className={`badge ${matchDisplay.badgeClass}`}>
                      {matchDisplay.summaryJa}
                    </span>
                    {matchDisplay.detailJa ? ` — ${matchDisplay.detailJa}` : ""}
                  </div>
                  {onOpenModelsScreen && (
                    <div style={{ marginTop: "var(--space-2)" }}>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        data-testid="open-screen4-models-btn"
                        onClick={() => onOpenModelsScreen()}
                      >
                        詳細管理
                      </button>
                    </div>
                  )}
                </details>
              )}

              {modelsOverview && usableRegistered.length > 0 && onSelectModel && (
                <div
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: "var(--space-2)",
                    flexWrap: "wrap",
                    marginTop: "var(--space-2)",
                  }}
                >
                  <label
                    htmlFor="screen1-quick-model-select"
                    className="text-meta"
                    style={{ fontWeight: 600, color: "var(--color-text-primary)" }}
                  >
                    モデル切替:
                  </label>
                  <select
                    id="screen1-quick-model-select"
                    data-testid="screen1-quick-model-select"
                    className="form-input"
                    style={{
                      width: "auto",
                      minWidth: "240px",
                      padding: "var(--space-1) var(--space-2)",
                    }}
                    value={modelsOverview.active_model_id || ""}
                    disabled={
                      isQuickSwitching || isSwitchingServer || hasActiveJob
                    }
                    onChange={async (ev) => {
                      const nextId = ev.target.value;
                      if (!nextId || nextId === modelsOverview.active_model_id)
                        return;
                      setQuickSwitchError(null);
                      setQuickSwitchMessage(null);
                      setIsQuickSwitching(true);
                      try {
                        await onSelectModel(nextId);
                      } catch (err) {
                        setQuickSwitchError(
                          err instanceof Error ? err.message : String(err)
                        );
                      } finally {
                        setIsQuickSwitching(false);
                      }
                    }}
                  >
                    {usableRegistered.map((reg) => (
                      <option key={reg.registration_id} value={reg.registration_id}>
                        {reg.display_name} ({reg.quantization}) - {reg.file_name}
                      </option>
                    ))}
                  </select>
                  {hasActiveJob && (
                    <span
                      className="text-meta"
                      style={{ color: "var(--color-warning-text)", fontWeight: 600 }}
                    >
                      翻訳ジョブ実行中のため切替不可
                    </span>
                  )}
                </div>
              )}

              {quickSwitchError && (
                <div
                  role="alert"
                  data-testid="screen1-quick-switch-error"
                  className="alert alert-error"
                  style={{ marginTop: "var(--space-2)" }}
                >
                  {quickSwitchError}
                </div>
              )}

              {quickSwitchMessage && (
                <div
                  data-testid="screen1-quick-switch-feedback"
                  className="alert alert-success"
                  style={{ marginTop: "var(--space-2)" }}
                >
                  {quickSwitchMessage}
                </div>
              )}

              {modelsOverview &&
                showModelDrawer &&
                hasModelActions &&
                onRefreshModels &&
                onBrowseLocalModelFile &&
                onRegisterLocalModel &&
                onSelectModel &&
                onDeleteModel &&
                onStartModelDownload &&
                onCancelModelDownload && (
                  <div
                    data-testid="screen1-model-drawer"
                    style={{
                      marginTop: "var(--space-3)",
                      paddingTop: "var(--space-3)",
                      borderTop: "1px solid var(--color-border-subtle)",
                    }}
                  >
                    <ModelSelectionPanel
                      compact
                      overview={modelsOverview}
                      activeDownload={activeModelDownload}
                      isLoading={isLoadingModels}
                      isSwitchingServer={isSwitchingServer}
                      error={modelsError}
                      probeState={effectiveProbeState}
                      serverMatchOverride={serverMatch}
                      onRefreshModels={onRefreshModels}
                      onBrowseLocalFile={onBrowseLocalModelFile}
                      onRegisterLocalModel={onRegisterLocalModel}
                      onSelectModel={onSelectModel}
                      onDeleteModel={onDeleteModel}
                      onStartDownload={onStartModelDownload}
                      onCancelDownload={onCancelModelDownload}
                      onRestartLlamaServer={onRestartLlamaServer}
                      onBrowseManagedDir={onBrowseManagedModelsDir}
                      onUpdateManagedDir={onUpdateManagedModelsDir}
                    />
                  </div>
                )}
            </div>
          </section>

          {/* Page Range */}
          <div className="form-group">
            <label className="form-label">翻訳するページ</label>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "var(--space-4)", rowGap: "var(--space-2)", marginBottom: "var(--space-2)" }}>
              <label style={{ display: "flex", alignItems: "flex-start", gap: "var(--space-2)" }}>
                <input
                  type="radio"
                  name="pageRangeMode"
                  checked={rangeMode === "all"}
                  onChange={() => {
                    setRangeMode("all");
                    onUpdateJobConfig({ ...jobConfig, page_range_spec: null });
                  }}
                />
                {currentDocument ? `全ページ (${totalPages}ページ)` : "全ページ"}
              </label>
              <label style={{ display: "flex", alignItems: "flex-start", gap: "var(--space-2)" }}>
                <input
                  ref={rangeModeCustomRef}
                  type="radio"
                  name="pageRangeMode"
                  data-testid="range-mode-custom"
                  checked={rangeMode === "custom"}
                  onChange={() => {
                    setRangeMode("custom");
                    onUpdateJobConfig({
                      ...jobConfig,
                      page_range_spec: customRangeInput,
                    });
                  }}
                />
                ページを指定
              </label>
            </div>

            {rangeMode === "custom" && (
              <div>
                <input
                  ref={pageRangeInputRef}
                  type="text"
                  className="form-input"
                  data-testid="page-range-input"
                  placeholder="例: 1, 3-5"
                  value={customRangeInput}
                  onChange={(ev) => {
                    const val = ev.target.value;
                    setCustomRangeInput(val);
                    onUpdateJobConfig({ ...jobConfig, page_range_spec: val });
                  }}
                />
                {!pageRangeValidation.valid ? (
                  <div
                    role="alert"
                    data-testid="page-range-error"
                    className="field-error"
                  >
                    {pageRangeValidation.error}
                  </div>
                ) : (
                  <div className="field-hint" data-testid="page-range-preview">
                    対象ページ (1始まり): {pageRangeValidation.displayPages.join(", ")} (
                    計 {pageRangeValidation.displayPages.length} ページ)
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Output Formats */}
          <div className="form-group">
            <label className="form-label">出力するPDF</label>
            <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
              <label style={{ display: "flex", alignItems: "flex-start", gap: "var(--space-2)" }}>
                <input
                  ref={outputMonoCheckboxRef}
                  type="checkbox"
                  data-testid="output-mono-checkbox"
                  checked={jobConfig.output_mono_pdf}
                  onChange={(ev) =>
                    onUpdateJobConfig({
                      ...jobConfig,
                      output_mono_pdf: ev.target.checked,
                    })
                  }
                />
                日本語PDF（数式・図表を保持）
              </label>
              <label style={{ display: "flex", alignItems: "flex-start", gap: "var(--space-2)" }}>
                <input
                  type="checkbox"
                  data-testid="output-dual-checkbox"
                  checked={jobConfig.output_dual_pdf}
                  onChange={(ev) =>
                    onUpdateJobConfig({
                      ...jobConfig,
                      output_dual_pdf: ev.target.checked,
                    })
                  }
                />
                見開き対訳PDF（英日並記）
              </label>
            </div>
            {!hasAtLeastOneOutput && (
              <div className="field-error" role="alert">
                少なくとも1つの出力形式を選択してください。
              </div>
            )}
          </div>

          {/* Glossary Selection */}
          <div className="form-group">
            <label className="form-label" htmlFor="glossary-select">
              用語集（任意）
            </label>
            <select
              id="glossary-select"
              data-testid="glossary-select"
              className="form-input"
              value={jobConfig.glossary_id || ""}
              onChange={(ev) =>
                onUpdateJobConfig({
                  ...jobConfig,
                  glossary_id: ev.target.value || null,
                })
              }
            >
              <option value="">使用しない</option>
              {glossaries.map((g) => (
                <option key={g.id} value={g.id}>
                  {g.name} ({g.entries.length}語 / v{g.version})
                </option>
              ))}
            </select>
          </div>

          {/* Advanced Settings Drawer (Style, Inference Engine, Roundtrip, License) */}
          <details
            className="details-drawer"
            data-testid="advanced-settings-drawer"
            style={{ marginBottom: "var(--space-4)" }}
          >
            <summary>詳細設定（文体・翻訳エンジン・詳細オプション・ライセンス）</summary>
            <div className="stack-3">
              {/* Style Form */}
              <div>
                <label className="form-label" htmlFor="style-form-select">
                  日本語の文体
                </label>
                <select
                  id="style-form-select"
                  data-testid="style-form-select"
                  className="form-input"
                  value={jobConfig.form}
                  onChange={(ev) =>
                    onUpdateJobConfig({
                      ...jobConfig,
                      form: ev.target.value as "plain" | "polite",
                    })
                  }
                >
                  <option value="plain">だ・である調（論文向け・既定）</option>
                  <option value="polite">です・ます調</option>
                </select>
              </div>

              {/* Inference Mode (Real Default vs Explicit Mock) */}
              <div>
                <label className="form-label" htmlFor="inference-mode-select">
                  翻訳エンジン
                </label>
                <select
                  id="inference-mode-select"
                  data-testid="inference-mode-select"
                  className="form-input"
                  value={jobConfig.use_mock_translator ? "mock" : "real"}
                  onChange={(ev) =>
                    onUpdateJobConfig({
                      ...jobConfig,
                      use_mock_translator: ev.target.value === "mock",
                    })
                  }
                >
                  <option value="real">
                    実機推論（llama.cpp +{" "}
                    {activeModel
                      ? `${activeModel.display_name} ${activeModel.quantization}`
                      : defaultCatalogModel
                      ? `${defaultCatalogModel.display_name} ${defaultCatalogModel.quantization}`
                      : "PLaMo 3 Translate 0.8B Q4_K_M"}{" "}
                    {endpointDisplay ? `@ ${endpointDisplay}` : "/ 設定済みllama-server"}）
                  </option>
                  <option value="mock">
                    テスト用モック（疑似翻訳・動作確認用）
                  </option>
                </select>
                {!jobConfig.use_mock_translator && (
                  <details className="details-drawer">
                    <summary>接続の前提条件</summary>
                    <div
                      data-testid="real-inference-prerequisite-note"
                      className="field-hint"
                      style={{ marginTop: "var(--space-2)" }}
                    >
                      実機翻訳には、本アプリとは別ターミナルで推論サーバ（選択中の翻訳モデルを指定した{" "}
                      <code>llama-server</code>、
                      {endpointDisplay ? (
                        <>
                          接続先設定: <code>{endpointDisplay}</code>
                        </>
                      ) : (
                        "設定済み接続先"
                      )}
                      ）が応答し、接続できる状態である必要があります。接続できない場合（未起動のほか、ポート・URL設定差異や接続制限の可能性があります）や別モデルが応答する場合は、開始時エラーまたは中断となります。事前確認は画面4の「推論サーバ疎通確認」（翻訳リクエストは送信しません）で行えます。モデル未導入で画面動作のみ確認する場合は「モック推論」（実翻訳ではありません）を選択してください。
                    </div>
                  </details>
                )}
              </div>

              {/* Roundtrip-only */}
              <div>
                <label style={{ display: "flex", alignItems: "flex-start", gap: "var(--space-2)" }}>
                  <input
                    type="checkbox"
                    data-testid="roundtrip-only-checkbox"
                    checked={jobConfig.only_roundtrip_preservation}
                    onChange={(ev) =>
                      onUpdateJobConfig({
                        ...jobConfig,
                        only_roundtrip_preservation: ev.target.checked,
                      })
                    }
                  />
                  非翻訳ラウンドトリップ検証（PDF再構成のみ）
                </label>
              </div>

              {/* License */}
              <div>
                <ModelLicenseNotice
                  variant="screen1"
                  catalogModel={activeCatalogModel}
                  activeModel={activeModel}
                />
              </div>
            </div>
          </details>

          {jobConfig.use_mock_translator && (
            <div
              data-testid="mock-selected-warning"
              className="alert alert-warning"
              style={{ marginBottom: "var(--space-3)" }}
            >
              <strong>[MOCK 選択中]</strong>{" "}
              現在はモック推論が明示選択されています。モックはUI・パイプライン確認用の決定論的疑似翻訳であり、実翻訳ではありません。生成される成果物には{" "}
              <code>is_mock_translation: true</code> が記録され、実機翻訳とは区別されます。
            </div>
          )}

          {jobStartError && (
            <div
              role="alert"
              data-testid="job-start-error"
              className="alert alert-error"
              style={{ marginBottom: "var(--space-3)" }}
            >
              <strong>ジョブ開始エラー:</strong> {jobStartError}
            </div>
          )}

          <div className="start-job-actions">
            <p
              id="start-job-summary"
              data-testid="start-job-summary"
              className="text-meta start-job-summary"
            >
              {startSummaryText}
            </p>
            {hasBlockers && (
              <div
                ref={startBlockersRef}
                tabIndex={-1}
                id="start-blockers"
                data-testid="start-blockers"
                className="start-blockers"
                role={softGateTriggered ? "alert" : undefined}
              >
                {hardBlockers.length > 0 && (
                  <div
                    className={`start-blockers-hard-box${
                      softGateTriggered ? " is-highlighted" : ""
                    }`}
                  >
                    <ul className="start-blockers-hard">
                      {hardBlockers.map((b) => (
                        <li key={b.key}>{b.message}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {warningBlockers.length > 0 && (
                  <div className="alert alert-warning start-blockers-warn">
                    このまま開始すると失敗します: {warningBlockers.join(" / ")}
                  </div>
                )}
              </div>
            )}
            <button
              type="button"
              className={`btn btn-primary${
                !canStartJob && !isStartingJob && !isJobRunning
                  ? " btn-soft-blocked"
                  : ""
              }`}
              data-testid="start-job-btn"
              aria-disabled={!canStartJob || isStartingJob || isJobRunning || undefined}
              aria-busy={(isStartingJob || isJobRunning) || undefined}
              aria-describedby={
                hasBlockers ? "start-job-summary start-blockers" : "start-job-summary"
              }
              onClick={() => void handleStartClick()}
            >
              {isStartingJob ? (
                <>
                  <ButtonSpinner />
                  <span>翻訳ジョブを起動中...</span>
                </>
              ) : isJobRunning && currentJob ? (
                <>
                  <ButtonSpinner />
                  <span>
                    翻訳中 {Math.round(currentJob.progress_percent ?? 0)}%（
                    {currentJob.processed_blocks}/{currentJob.total_blocks} ブロック）
                  </span>
                </>
              ) : jobConfig.only_roundtrip_preservation ? (
                "非翻訳ラウンドトリップ検証を実行"
              ) : jobConfig.use_mock_translator ? (
                "モック翻訳ジョブを開始"
              ) : modelsOverview?.active_model ? (
                `実機翻訳ジョブを開始 (${modelsOverview.active_model.short_name})`
              ) : (
                "実機 PLaMo 翻訳ジョブを開始"
              )}
            </button>
          </div>
        </section>
      </div>
    </div>
  );
};
