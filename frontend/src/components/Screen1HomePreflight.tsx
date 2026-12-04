/**
 * Screen 1: Home, PDF Registration, Preflight Inspection & Job Configuration (Section 5).
 */

import React, { useRef, useState } from "react";
import type {
  Document,
  Glossary,
  ModelDownloadJob,
  ModelServerRestartResponse,
  ModelsOverviewResponse,
  RegisteredModel,
  RegisterLocalModelRequest,
  StartModelDownloadRequest,
  TranslationJobConfig,
} from "../types/api";
import { validateAndParsePageRange } from "../utils/pageRange";
import { ModelLicenseNotice, resolveActiveCatalogModel } from "./ModelLicenseNotice";
import {
  describeServerMatchStatus,
  ModelSelectionPanel,
  verificationStatusLabel,
} from "./ModelSelectionPanel";

export interface Screen1Props {
  currentDocument: Document | null;
  jobConfig: TranslationJobConfig;
  glossaries: Glossary[];
  llamaServerUrl?: string | null;
  modelsOverview?: ModelsOverviewResponse | null;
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
  onBrowseLocalModelFile?: () => Promise<string | null>;
  onRegisterLocalModel?: (payload: RegisterLocalModelRequest) => Promise<RegisteredModel>;
  onSelectModel?: (registrationId: string) => Promise<void>;
  onDeleteModel?: (registrationId: string) => Promise<void>;
  onStartModelDownload?: (payload: StartModelDownloadRequest) => Promise<ModelDownloadJob>;
  onCancelModelDownload?: (downloadId: string) => Promise<void>;
  onRestartLlamaServer?: (registrationId?: string | null) => Promise<ModelServerRestartResponse | void>;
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
  jobConfig,
  glossaries,
  llamaServerUrl = null,
  modelsOverview = null,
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
  onBrowseLocalModelFile,
  onRegisterLocalModel,
  onSelectModel,
  onDeleteModel,
  onStartModelDownload,
  onCancelModelDownload,
  onRestartLlamaServer,
  onStartTranslationJob,
}) => {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [isDraggingOver, setIsDraggingOver] = useState(false);
  const [lastSelectedFile, setLastSelectedFile] = useState<File | null>(null);
  const endpointDisplay = formatLlamaEndpointDisplay(llamaServerUrl);
  const [showModelDrawer, setShowModelDrawer] = useState<boolean>(false);
  const [quickSwitchError, setQuickSwitchError] = useState<string | null>(null);
  const [quickSwitchMessage, setQuickSwitchMessage] = useState<string | null>(null);
  const [isQuickSwitching, setIsQuickSwitching] = useState<boolean>(false);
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

  const handleFileChosen = async (file: File) => {
    if (isUploading) return;
    setLastSelectedFile(file);
    await onUploadFile(file);
  };

  return (
    <div className="screen-container" data-testid="screen1-home">
      <div className="grid-2col">
        {/* Left Column: PDF Upload & Preflight Inspection */}
        <section className="card card-primary-stage" aria-labelledby="upload-section-title">
          <h2 id="upload-section-title" className="card-title">
            1. 論文PDFの登録
          </h2>
          <p className="card-subtitle">
            ローカル環境で安全に処理します（外部送信・Word変換・無断OCRは行いません）。
          </p>

          <div
            data-testid="pdf-dropzone"
            className={`dropzone${isDraggingOver ? " is-dragging" : ""}`}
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
            <div className="text-ui" style={{ fontWeight: 600, marginBottom: "var(--space-2)", color: "var(--color-text-primary)" }}>
              {isUploading
                ? "PDFを登録・プリフライト検査中..."
                : "ここに論文PDFをドラッグ＆ドロップ、またはファイルを選択"}
            </div>
            <button
              type="button"
              className="btn btn-primary"
              data-testid="select-pdf-btn"
              disabled={isUploading}
              onClick={() => fileInputRef.current?.click()}
            >
              {isUploading ? "処理中..." : "PDFファイルを選択"}
            </button>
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
                  プリフライト検査結果: {currentDocument.original_filename}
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
                <summary>詳細メタデータ（ID・SHA-256・検査内訳）</summary>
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

              {!isDocumentUnsupported && (
                <div style={{ marginTop: "var(--space-4)", display: "flex", gap: "var(--space-3)" }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    data-testid="open-screen2-btn"
                    onClick={onOpenProtectionScreen}
                  >
                    画面2へ：PDFプレビューと保護領域を確認・編集
                  </button>
                </div>
              )}
            </div>
          )}
        </section>

        {/* Right Column: Job Configuration */}
        <section className="card" aria-labelledby="job-config-title">
          <h2 id="job-config-title" className="card-title">
            2. 翻訳ジョブ設定
          </h2>

          {/* Page Range */}
          <div className="form-group">
            <label className="form-label">対象ページ範囲（1始まり）</label>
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
                全ページ ({totalPages}ページ)
              </label>
              <label style={{ display: "flex", alignItems: "flex-start", gap: "var(--space-2)" }}>
                <input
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
                範囲指定（「1, 3-5」形式）
              </label>
            </div>

            {rangeMode === "custom" && (
              <div>
                <input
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

          {/* Style Form */}
          <div className="form-group">
            <label className="form-label" htmlFor="style-form-select">
              日本語文体（PFML3 form タグ）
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
              <option value="plain">常体（plain: だ・である調 — 学術論文推奨・初期値）</option>
              <option value="polite">敬体（polite: です・ます調）</option>
            </select>
          </div>

          {/* Output Formats */}
          <div className="form-group">
            <label className="form-label">出力成果物モード</label>
            <div style={{ display: "flex", flexDirection: "column", gap: "var(--space-2)" }}>
              <label style={{ display: "flex", alignItems: "flex-start", gap: "var(--space-2)" }}>
                <input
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
                日本語単一PDF（数式・図表をそのまま保持）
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
                見開き対訳PDF（左：英語 ／ 右：日本語）
              </label>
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
                非翻訳ラウンドトリップ検証（PDF再構成のみ確認）
              </label>
            </div>
            {!hasAtLeastOneOutput && (
              <div className="field-error" role="alert">
                少なくとも1つの出力形式を選択してください。
              </div>
            )}
          </div>

          {/* Active Model Quick Card & Selector */}
          {(() => {
            const activeModel = modelsOverview?.active_model ?? null;
            const defaultCatalogModel =
              modelsOverview?.catalog.find((c) => c.is_default) ??
              modelsOverview?.catalog[0] ??
              null;
            const activeCatalogModel = resolveActiveCatalogModel(modelsOverview);
            const serverMatch = modelsOverview?.server_match ?? null;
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

            return (
              <>
                {modelsOverview && (
                  <div
                    data-testid="screen1-model-card"
                    className="subpanel-subtle"
                    style={{ marginBottom: "var(--space-4)" }}
                  >
                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                        flexWrap: "wrap",
                        gap: "var(--space-2)",
                        marginBottom: "var(--space-2)",
                      }}
                    >
                      <div className="text-ui" style={{ color: "var(--color-text-primary)" }}>
                        <strong>使用中の翻訳モデル:</strong>{" "}
                        <span data-testid="screen1-active-model-display">
                          {activeModel
                            ? `${activeModel.display_name} (${activeModel.quantization})`
                            : "未登録（画面4または下ボタンからダウンロード・参照登録してください）"}
                        </span>
                        {activeModel &&
                          (() => {
                            const verInfo = verificationStatusLabel(activeModel);
                            return (
                              <span
                                className="text-meta"
                                style={{ marginLeft: "var(--space-2)", color: "var(--color-text-secondary)" }}
                              >
                                （この登録モデルの過去の検証実績:{" "}
                                <span
                                  data-testid="screen1-active-model-verification-badge"
                                  data-verification-stage={verInfo.stage}
                                  title="この登録モデルについての過去の検証実績"
                                  className={`badge ${verInfo.badgeClass}`}
                                >
                                  {verInfo.label}
                                </span>
                                ）
                              </span>
                            );
                          })()}
                      </div>
                      <div style={{ display: "flex", gap: "var(--space-2)", flexWrap: "wrap" }}>
                        {hasModelActions && (
                          <button
                            type="button"
                            className="btn btn-secondary"
                            data-testid="toggle-screen1-model-drawer-btn"
                            onClick={() => setShowModelDrawer((prev) => !prev)}
                          >
                            {showModelDrawer
                              ? "▲ モデル選択・導入を閉じる"
                              : "📦 モデル選択・導入 / 参照登録"}
                          </button>
                        )}
                        {onOpenModelsScreen && (
                          <button
                            type="button"
                            className="btn btn-secondary"
                            data-testid="open-screen4-models-btn"
                            onClick={() => onOpenModelsScreen()}
                          >
                            画面4で詳細管理
                          </button>
                        )}
                      </div>
                    </div>

                    {activeModel && (
                      <div
                        className="text-meta"
                        style={{ color: "var(--color-text-secondary)", marginBottom: "var(--space-2)" }}
                      >
                        <div>
                          ファイル: <code>{activeModel.file_path}</code>
                        </div>
                        <div
                          data-testid="screen1-verification-history-note"
                          className="text-meta"
                          style={{ marginTop: "2px" }}
                        >
                          {verificationStatusLabel(activeModel).detailText}
                        </div>
                      </div>
                    )}

                    {(() => {
                      const matchDisplay = describeServerMatchStatus(serverMatch);
                      return (
                        <div
                          data-testid="screen1-current-server-status"
                          className="text-ui"
                          style={{ marginBottom: "var(--space-2)" }}
                        >
                          <strong>現在の接続・一致状態:</strong>{" "}
                          <span
                            className={`badge ${matchDisplay.badgeClass}`}
                            style={{ marginRight: "var(--space-2)" }}
                          >
                            {matchDisplay.summaryJa}
                          </span>
                          <span className="text-meta">
                            {matchDisplay.detailJa}
                          </span>
                        </div>
                      );
                    })()}

                    {usableRegistered.length > 0 && onSelectModel && (
                      <div style={{ display: "flex", alignItems: "center", gap: "var(--space-2)", flexWrap: "wrap" }}>
                        <label
                          htmlFor="screen1-quick-model-select"
                          className="text-meta"
                          style={{ fontWeight: 600, color: "var(--color-text-primary)" }}
                        >
                          登録済みモデル切替:
                        </label>
                        <select
                          id="screen1-quick-model-select"
                          data-testid="screen1-quick-model-select"
                          className="form-input"
                          style={{ width: "auto", minWidth: "240px", padding: "var(--space-1) var(--space-2)" }}
                          value={modelsOverview.active_model_id || ""}
                          disabled={
                            isQuickSwitching ||
                            isSwitchingServer ||
                            Boolean(modelsOverview.has_active_translation_job)
                          }
                          onChange={async (ev) => {
                            const nextId = ev.target.value;
                            if (!nextId || nextId === modelsOverview.active_model_id) return;
                            setQuickSwitchError(null);
                            setQuickSwitchMessage(null);
                            setIsQuickSwitching(true);
                            try {
                              await onSelectModel(nextId);
                            } catch (err) {
                              setQuickSwitchError(err instanceof Error ? err.message : String(err));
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
                        {modelsOverview.has_active_translation_job && (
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

                    {serverMatch &&
                      (serverMatch.match_status === "mismatch" ||
                        serverMatch.match_status === "selected_model_invalid") && (
                        <div
                          role="alert"
                          data-testid="screen1-model-server-mismatch"
                          className="alert alert-error"
                          style={{ marginTop: "var(--space-2)" }}
                        >
                          <div>
                            <strong>モデル不整合・起動切替が必要:</strong> {serverMatch.message_ja}
                          </div>
                          {serverMatch.match_status === "mismatch" && onRestartLlamaServer && (
                            <div style={{ marginTop: "var(--space-2)" }}>
                              <button
                                type="button"
                                className="btn btn-primary btn-sm"
                                data-testid="screen1-restart-llama-server-btn"
                                disabled={
                                  isSwitchingServer ||
                                  isQuickSwitching ||
                                  Boolean(modelsOverview.has_active_translation_job)
                                }
                                onClick={async () => {
                                  setQuickSwitchError(null);
                                  setQuickSwitchMessage(null);
                                  try {
                                    const res = await onRestartLlamaServer(
                                      modelsOverview.active_model_id ?? null
                                    );
                                    if (
                                      res &&
                                      typeof res === "object" &&
                                      "message_ja" in res &&
                                      res.message_ja
                                    ) {
                                      setQuickSwitchMessage(res.message_ja);
                                    }
                                  } catch (err) {
                                    setQuickSwitchError(
                                      err instanceof Error ? err.message : String(err)
                                    );
                                  }
                                }}
                              >
                                {isSwitchingServer
                                  ? "推論サーバーを再起動・モデルをロード中..."
                                  : "このモデルで推論サーバーを再起動して切り替える"}
                              </button>
                            </div>
                          )}
                        </div>
                      )}

                    {showModelDrawer &&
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
                            onRefreshModels={onRefreshModels}
                            onBrowseLocalFile={onBrowseLocalModelFile}
                            onRegisterLocalModel={onRegisterLocalModel}
                            onSelectModel={onSelectModel}
                            onDeleteModel={onDeleteModel}
                            onStartDownload={onStartModelDownload}
                            onCancelDownload={onCancelModelDownload}
                            onRestartLlamaServer={onRestartLlamaServer}
                          />
                        </div>
                      )}
                  </div>
                )}

                {/* Inference Mode (Real Default vs Explicit Mock) */}
                <div className="form-group">
                  <label className="form-label" htmlFor="inference-mode-select">
                    推論エンジン（選択中：
                    {activeModel
                      ? activeModel.display_name
                      : defaultCatalogModel
                      ? defaultCatalogModel.display_name
                      : "PLaMo 3 Translate 0.8B"}）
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
                      モック推論（UI・パイプライン検証用の決定論的疑似翻訳）
                    </option>
                  </select>
                  {jobConfig.use_mock_translator ? (
                    <div
                      data-testid="mock-selected-warning"
                      className="alert alert-warning"
                      style={{ marginTop: "var(--space-2)" }}
                    >
                      <strong>[MOCK 選択中]</strong>{" "}
                      現在はモック推論が明示選択されています。モックはUI・パイプライン確認用の決定論的疑似翻訳であり、実翻訳ではありません。生成される成果物には{" "}
                      <code>is_mock_translation: true</code> が記録され、実機翻訳とは区別されます。
                    </div>
                  ) : (
                    <details className="details-drawer">
                      <summary>接続要件・ローカル推論の前提条件</summary>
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

                  <details className="details-drawer">
                    <summary>モデル利用規約・ライセンス表示</summary>
                    <ModelLicenseNotice
                      variant="screen1"
                      catalogModel={activeCatalogModel}
                      activeModel={activeModel}
                    />
                  </details>
                </div>
              </>
            );
          })()}

          {/* Glossary Selection */}
          <div className="form-group">
            <label className="form-label" htmlFor="glossary-select">
              適用する用語集（任意）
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
              <option value="">用語集を使用しない</option>
              {glossaries.map((g) => (
                <option key={g.id} value={g.id}>
                  {g.name} ({g.entries.length}語 / v{g.version})
                </option>
              ))}
            </select>
          </div>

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
            <button
              type="button"
              className="btn btn-primary"
              data-testid="start-job-btn"
              disabled={!canStartJob}
              onClick={() => void onStartTranslationJob()}
            >
              {isStartingJob
                ? "翻訳ジョブを起動中..."
                : jobConfig.only_roundtrip_preservation
                ? "非翻訳ラウンドトリップ検証を実行"
                : jobConfig.use_mock_translator
                ? "モック翻訳ジョブを開始"
                : modelsOverview?.active_model
                ? `実機翻訳ジョブを開始 (${modelsOverview.active_model.short_name})`
                : "実機 PLaMo 翻訳ジョブを開始"}
            </button>
            <p className="text-meta start-job-hint">
              左の「1. 論文PDFの登録」完了後に開始できます。
            </p>
          </div>
        </section>
      </div>
    </div>
  );
};
