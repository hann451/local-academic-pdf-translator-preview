/**
 * Screen 4: Glossary Management (CRUD + TSV/CSV/JSON Import Preview) & Dynamic System Diagnostics (Section 8 & 9).
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import { ApiHttpError } from "../api/client";
import type {
  Glossary,
  GlossaryEntry,
  ModelDownloadJob,
  ModelServerRestartResponse,
  ModelsOverviewResponse,
  RegisteredModel,
  RegisterLocalModelRequest,
  StartModelDownloadRequest,
  SystemDiagnostics,
  SystemUpdateApplyResponse,
  SystemUpdateCheckResponse,
} from "../types/api";
import type { SharedServerConnectionState } from "../types/connection";
import { decodeTextFile, type DetectedTextEncoding } from "../utils/fileDecoder";
import { parseGlossaryInput, type GlossaryParseReport } from "../utils/glossaryParser";
import { ButtonSpinner, useTransientSuccess } from "../utils/useActionButtonState";
import { AlertDialog } from "./AlertDialog";
import { ModelLicenseNotice, resolveActiveCatalogModel } from "./ModelLicenseNotice";
import {
  describeServerMatchStatus,
  ModelSelectionPanel,
  verificationStatusLabel,
} from "./ModelSelectionPanel";

export interface Screen4Props {
  glossaries: Glossary[];
  diagnostics: SystemDiagnostics | null;
  hasProbedLlama: boolean;
  serverConnectionState?: SharedServerConnectionState;
  isLoadingDiagnostics: boolean;
  diagnosticsError: string | null;
  modelsOverview?: ModelsOverviewResponse | null;
  activeModelDownload?: ModelDownloadJob | null;
  isLoadingModels?: boolean;
  isSwitchingServer?: boolean;
  modelsError?: string | null;
  onRefreshDiagnostics: (probeLlama: boolean) => Promise<boolean | void>;
  onRefreshModels?: (probeLlama: boolean) => Promise<void>;
  onBrowseLocalModelFile?: () => Promise<string | null>;
  onRegisterLocalModel?: (payload: RegisterLocalModelRequest) => Promise<RegisteredModel>;
  onSelectModel?: (registrationId: string) => Promise<void>;
  onDeleteModel?: (registrationId: string) => Promise<void>;
  onStartModelDownload?: (payload: StartModelDownloadRequest) => Promise<ModelDownloadJob>;
  onCancelModelDownload?: (downloadId: string) => Promise<void>;
  onRestartLlamaServer?: (registrationId?: string | null) => Promise<ModelServerRestartResponse | void>;
  onBrowseManagedModelsDir?: () => Promise<string | null>;
  onUpdateManagedModelsDir?: (modelsDir: string) => Promise<void>;
  onCreateGlossary: (name: string, entries: GlossaryEntry[]) => Promise<Glossary>;
  onUpdateGlossary: (
    glossaryId: string,
    name: string,
    entries: GlossaryEntry[]
  ) => Promise<Glossary>;
  onDeleteGlossary: (glossaryId: string) => Promise<void>;
  onPurgeTempData: () => Promise<string>;
  onRotateToken: () => Promise<void>;
  hasActiveTranslationJob?: boolean;
  updateCheckResult?: SystemUpdateCheckResponse | null;
  isCheckingUpdate?: boolean;
  isApplyingUpdate?: boolean;
  updateApplyingMessage?: string | null;
  updateError?: string | null;
  updateLogPath?: string | null;
  updateElapsedSeconds?: number;
  updateReconnectTimedOut?: boolean;
  onRetryUpdateReconnect?: () => void;
  onDismissUpdateOverlay?: () => void;
  onCheckUpdate?: () => Promise<SystemUpdateCheckResponse | void>;
  onApplyUpdate?: () => Promise<SystemUpdateApplyResponse | void>;
}

function formatElapsedMmSs(totalSeconds: number): string {
  const safe = Math.max(0, Math.floor(totalSeconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

const ALLOWED_GLOSSARY_IMPORT_EXTENSIONS = ["csv", "tsv", "txt", "json"];

/** True only for drags that carry files (not plain text / links). */
function dataTransferHasFiles(dt: DataTransfer | null | undefined): boolean {
  if (!dt || !dt.types) return false;
  return Array.from(dt.types).includes("Files");
}

export const Screen4GlossaryDiagnostics: React.FC<Screen4Props> = ({
  glossaries,
  diagnostics,
  hasProbedLlama,
  serverConnectionState,
  isLoadingDiagnostics,
  diagnosticsError,
  modelsOverview = null,
  activeModelDownload = null,
  isLoadingModels = false,
  isSwitchingServer = false,
  modelsError = null,
  onRefreshDiagnostics,
  onRefreshModels,
  onBrowseLocalModelFile,
  onRegisterLocalModel,
  onSelectModel,
  onDeleteModel,
  onStartModelDownload,
  onCancelModelDownload,
  onRestartLlamaServer,
  onBrowseManagedModelsDir,
  onUpdateManagedModelsDir,
  onCreateGlossary,
  onUpdateGlossary,
  onDeleteGlossary,
  onPurgeTempData,
  onRotateToken,
  hasActiveTranslationJob = false,
  updateCheckResult = null,
  isCheckingUpdate = false,
  isApplyingUpdate = false,
  updateApplyingMessage = null,
  updateError = null,
  updateLogPath = null,
  updateElapsedSeconds = 0,
  updateReconnectTimedOut = false,
  onRetryUpdateReconnect,
  onDismissUpdateOverlay,
  onCheckUpdate,
  onApplyUpdate,
}) => {
  const [selectedGlossaryId, setSelectedGlossaryId] = useState<string | null>(
    glossaries[0]?.id || null
  );
  const [glossaryName, setGlossaryName] = useState<string>(
    glossaries[0]?.name || "新規学術用語集"
  );
  const [editableEntries, setEditableEntries] = useState<GlossaryEntry[]>(
    glossaries[0]?.entries || []
  );
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [newSource, setNewSource] = useState<string>("");
  const [newTarget, setNewTarget] = useState<string>("");
  const [newNotes, setNewNotes] = useState<string>("");

  const [importRawText, setImportRawText] = useState<string>("");
  const [importFormat, setImportFormat] = useState<"auto" | "tsv" | "csv" | "json">("auto");
  const [importPreview, setImportPreview] = useState<GlossaryParseReport | null>(null);
  const importFileInputRef = useRef<HTMLInputElement | null>(null);
  const [isImportDragging, setIsImportDragging] = useState<boolean>(false);
  const importDragDepthRef = useRef<number>(0);
  const [importFileNotice, setImportFileNotice] = useState<string | null>(null);
  const [importFileError, setImportFileError] = useState<string | null>(null);

  const [glossaryMessage, setGlossaryMessage] = useState<string | null>(null);
  const [glossaryError, setGlossaryError] = useState<string | null>(null);
  const [isSavingGlossary, setIsSavingGlossary] = useState<boolean>(false);
  const [systemActionFeedback, setSystemActionFeedback] = useState<string | null>(null);
  const [diagSwitchError, setDiagSwitchError] = useState<string | null>(null);
  const saveGlossaryLockRef = useRef<boolean>(false);
  const deleteGlossaryLockRef = useRef<boolean>(false);
  const probeLockRef = useRef<boolean>(false);
  const restartLockRef = useRef<boolean>(false);
  const glossarySaveSuccess = useTransientSuccess(1800);
  const probeSuccess = useTransientSuccess(1800);
  const [showUpdateConfirmModal, setShowUpdateConfirmModal] = useState<boolean>(false);
  const [localUpdateError, setLocalUpdateError] = useState<string | null>(null);
  const [activeConfirmDialog, setActiveConfirmDialog] = useState<
    "delete-glossary" | "purge-temp" | "rotate-token" | null
  >(null);
  const [pendingDeleteGlossary, setPendingDeleteGlossary] = useState<{
    id: string;
    name: string;
  } | null>(null);
  const [confirmDialogBusy, setConfirmDialogBusy] = useState<boolean>(false);
  const [confirmDialogError, setConfirmDialogError] = useState<string | null>(null);
  const confirmDialogLockRef = useRef<boolean>(false);
  const newGlossaryBtnRef = useRef<HTMLButtonElement | null>(null);

  const selectGlossary = (g: Glossary | null) => {
    if (!g) {
      setSelectedGlossaryId(null);
      setGlossaryName("新規学術用語集");
      setEditableEntries([]);
      return;
    }
    setSelectedGlossaryId(g.id);
    setGlossaryName(g.name);
    setEditableEntries([...g.entries]);
    setGlossaryMessage(null);
    setGlossaryError(null);
  };

  const filteredEntries = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return editableEntries;
    return editableEntries.filter(
      (e) =>
        e.source.toLowerCase().includes(q) ||
        e.target.toLowerCase().includes(q) ||
        (e.notes || "").toLowerCase().includes(q)
    );
  }, [editableEntries, searchQuery]);

  // Display slice for fast rendering even with 1,200+ entries
  const visibleEntries = useMemo(() => filteredEntries.slice(0, 200), [filteredEntries]);

  const MAX_GLOSSARY_IMPORT_FILE_BYTES = 5 * 1024 * 1024;

  // Prevent the browser from navigating to a file dropped outside the dropzone
  // while this screen is shown. Only file drags are affected; text D&D stays native.
  useEffect(() => {
    const preventFileDropNavigation = (ev: DragEvent) => {
      if (dataTransferHasFiles(ev.dataTransfer)) {
        ev.preventDefault();
      }
    };
    window.addEventListener("dragover", preventFileDropNavigation);
    window.addEventListener("drop", preventFileDropNavigation);
    return () => {
      window.removeEventListener("dragover", preventFileDropNavigation);
      window.removeEventListener("drop", preventFileDropNavigation);
    };
  }, []);

  const formatEncodingLabel = (encoding: DetectedTextEncoding): string => {
    switch (encoding) {
      case "utf-8-bom":
        return "UTF-8 (BOM付き)";
      case "utf-16le":
        return "UTF-16 LE (Unicode テキスト)";
      case "utf-16be":
        return "UTF-16 BE";
      case "shift_jis":
        return "Shift_JIS";
      default:
        return "UTF-8";
    }
  };

  const handleImportFiles = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    const file = fileList[0];
    const fileCount = fileList.length;

    setImportFileError(null);
    setImportFileNotice(null);

    if (file.size > MAX_GLOSSARY_IMPORT_FILE_BYTES) {
      const sizeMb = (file.size / (1024 * 1024)).toFixed(1);
      setImportFileError(
        `ファイルサイズが上限（5MB）を超えています（${file.name}: ${sizeMb}MB）。`
      );
      return;
    }

    const extMatch = /\.([^.]+)$/.exec(file.name);
    const ext = extMatch ? extMatch[1].toLowerCase() : "";
    if (!ALLOWED_GLOSSARY_IMPORT_EXTENSIONS.includes(ext)) {
      if (ext === "xlsx" || ext === "xls" || ext === "xlsm") {
        setImportFileError(
          `Excel ファイル（${file.name}）は直接読み込めません。Excel で「CSV UTF-8（コンマ区切り）」または「Unicode テキスト」形式で保存し直してから読み込んでください。`
        );
      } else {
        setImportFileError(
          `対応していないファイル形式です（${file.name}）。.csv / .tsv / .txt / .json のファイルを指定してください。`
        );
      }
      return;
    }

    try {
      const decoded = await decodeTextFile(file);
      if (decoded.text.length === 0) {
        setImportFileError(`空のファイルです（${file.name}）。`);
        return;
      }
      if (decoded.text.includes("\u0000")) {
        setImportFileError(
          `${file.name} はテキストファイルとして読み込めませんでした（バイナリデータを含んでいます）。CSV / TSV / JSON 形式で保存し直してください。`
        );
        return;
      }
      setImportRawText(decoded.text);
      setImportPreview(null);
      const encodingLabel = formatEncodingLabel(decoded.encoding);
      const baseNotice = `${file.name} を ${encodingLabel} として読み込みました。内容を確認して「検査・プレビュー」を実行してください。`;
      setImportFileNotice(
        fileCount > 1
          ? `${fileCount}件のファイルが指定されたため、先頭の ${baseNotice}`
          : baseNotice
      );
    } catch (err) {
      setImportFileError(
        err instanceof Error
          ? `ファイルの読み込みに失敗しました: ${err.message}`
          : "ファイルの読み込みに失敗しました。"
      );
    }
  };

  const handlePreviewImport = () => {
    const report = parseGlossaryInput(importRawText, importFormat);
    setImportPreview(report);
  };

  const handleApplyImportPreview = () => {
    if (!importPreview || importPreview.entries.length === 0) return;
    const existingBySource = new Map<string, GlossaryEntry>();
    for (const e of editableEntries) {
      existingBySource.set(e.source, e);
    }
    for (const e of importPreview.entries) {
      existingBySource.set(e.source, e);
    }
    const merged = Array.from(existingBySource.values());
    setEditableEntries(merged);
    setGlossaryMessage(
      `プレビュー済みの ${importPreview.entries.length} 件を編集リストへ取り込みました（現在合計 ${merged.length} 語）。「用語集を保存」で確定してください。`
    );
    setImportPreview(null);
    setImportFileNotice(null);
  };

  const handleAddSingleEntry = () => {
    const s = newSource.trim();
    const t = newTarget.trim();
    const n = newNotes.trim() || null;
    if (!s || !t) {
      setGlossaryError("原語と訳語の両方を入力してください。");
      return;
    }
    if (editableEntries.some((e) => e.source === s)) {
      setGlossaryError(`原語 "${s}" は既に登録されています。`);
      return;
    }
    setEditableEntries((prev) => [...prev, { source: s, target: t, notes: n }]);
    setNewSource("");
    setNewTarget("");
    setNewNotes("");
    setGlossaryError(null);
  };

  const handleSaveGlossary = async () => {
    if (saveGlossaryLockRef.current || isSavingGlossary) return;
    if (!glossaryName.trim()) {
      setGlossaryError("用語集の名前を入力してください。");
      return;
    }
    saveGlossaryLockRef.current = true;
    setIsSavingGlossary(true);
    setGlossaryError(null);
    setGlossaryMessage(null);
    try {
      if (selectedGlossaryId) {
        const updated = await onUpdateGlossary(
          selectedGlossaryId,
          glossaryName.trim(),
          editableEntries
        );
        setGlossaryMessage(
          `用語集「${updated.name}」を更新しました (${updated.entries.length}語, v${updated.version})。`
        );
      } else {
        const created = await onCreateGlossary(glossaryName.trim(), editableEntries);
        setSelectedGlossaryId(created.id);
        setGlossaryMessage(
          `新規用語集「${created.name}」を作成しました (${created.entries.length}語, v${created.version})。`
        );
      }
      glossarySaveSuccess.triggerSuccess();
    } catch (err) {
      setGlossaryError(err instanceof Error ? err.message : String(err));
    } finally {
      saveGlossaryLockRef.current = false;
      setIsSavingGlossary(false);
    }
  };

  const openConfirmDialog = (
    kind: "delete-glossary" | "purge-temp" | "rotate-token"
  ) => {
    if (confirmDialogLockRef.current || confirmDialogBusy) return;
    if (kind === "delete-glossary") {
      if (!selectedGlossaryId || isSavingGlossary) return;
      setPendingDeleteGlossary({
        id: selectedGlossaryId,
        name: glossaryName.trim() || "選択中の用語集",
      });
    } else if (kind === "purge-temp") {
      if (isTranslationJobActive) return;
      setPendingDeleteGlossary(null);
    } else {
      setPendingDeleteGlossary(null);
    }
    setConfirmDialogError(null);
    setActiveConfirmDialog(kind);
  };

  const handleCloseConfirmDialog = () => {
    if (confirmDialogBusy || confirmDialogLockRef.current) return;
    setActiveConfirmDialog(null);
    setConfirmDialogError(null);
    setPendingDeleteGlossary(null);
  };

  const handleConfirmDestructiveAction = async () => {
    if (!activeConfirmDialog || confirmDialogLockRef.current) return;
    confirmDialogLockRef.current = true;
    setConfirmDialogBusy(true);
    setConfirmDialogError(null);
    try {
      if (activeConfirmDialog === "delete-glossary") {
        const targetId = pendingDeleteGlossary?.id ?? selectedGlossaryId;
        if (!targetId) {
          setActiveConfirmDialog(null);
          return;
        }
        deleteGlossaryLockRef.current = true;
        setIsSavingGlossary(true);
        setGlossaryError(null);
        try {
          await onDeleteGlossary(targetId);
          selectGlossary(null);
          glossarySaveSuccess.resetSuccess();
          setGlossaryMessage("用語集を削除しました。");
        } finally {
          deleteGlossaryLockRef.current = false;
          setIsSavingGlossary(false);
        }
      } else if (activeConfirmDialog === "purge-temp") {
        const dir = await onPurgeTempData();
        setSystemActionFeedback(`一時作業ディレクトリを消去しました (${dir})。`);
      } else if (activeConfirmDialog === "rotate-token") {
        await onRotateToken();
        setSystemActionFeedback(
          "X-PaperBridge-Token をローテーションしました（旧トークンは即時失効済み）。"
        );
      }
      setActiveConfirmDialog(null);
      setPendingDeleteGlossary(null);
    } catch (err) {
      if (err instanceof ApiHttpError && err.status === 409) {
        setConfirmDialogError(
          `実行中の翻訳ジョブがあるため削除できません： ${err.detail}`
        );
      } else {
        setConfirmDialogError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      confirmDialogLockRef.current = false;
      setConfirmDialogBusy(false);
    }
  };

  const handleProbeDiagnosticsClick = async () => {
    if (probeLockRef.current || isLoadingDiagnostics) return;
    probeLockRef.current = true;
    probeSuccess.resetSuccess();
    try {
      const ok = await onRefreshDiagnostics(true);
      if (ok !== false) {
        probeSuccess.triggerSuccess();
      }
    } catch {
      // Do not show success morph if diagnostics probe throws
    } finally {
      probeLockRef.current = false;
    }
  };

  const sharedConnectedStatuses = new Set([
    "matched",
    "matched_same_model_different_path",
    "server_path_unverified",
  ]);

  // Determine explicit connection label from shared connection store (or standalone diagnostics fallback)
  const renderConnectionBadge = (diag: SystemDiagnostics) => {
    if (serverConnectionState !== undefined) {
      const { probeState, serverMatch, loadedModelName } = serverConnectionState;
      if (probeState === "probing") {
        return (
          <span data-testid="diag-llama-status" className="badge badge-neutral">
            確認中 (probing)
          </span>
        );
      }
      if (probeState === "failed") {
        return (
          <span data-testid="diag-llama-status" className="badge badge-warning">
            確認失敗 (probe_failed)
          </span>
        );
      }
      if (probeState === "idle" || !serverMatch) {
        return (
          <span data-testid="diag-llama-status" className="badge badge-neutral">
            未確認 (not_probed)
          </span>
        );
      }
      if (serverMatch.match_status === "server_unreachable") {
        return (
          <span data-testid="diag-llama-status" className="badge badge-error">
            接続できない (server_unreachable)
          </span>
        );
      }
      if (
        sharedConnectedStatuses.has(serverMatch.match_status) ||
        serverMatch.match_status === "mismatch"
      ) {
        const modelLabel =
          loadedModelName ||
          serverMatch.running_loaded_alias ||
          serverMatch.running_identified_display_name ||
          diag.loaded_model_name ||
          "不明";
        return (
          <span data-testid="diag-llama-status" className="badge badge-success">
            実機接続正常 (connected — モデル: {modelLabel})
          </span>
        );
      }
      return (
        <span data-testid="diag-llama-status" className="badge badge-warning">
          ステータス: {serverMatch.match_status}
        </span>
      );
    }

    const status = diag.llama_connection_status;
    if (status === "not_probed" || (!hasProbedLlama && status === "not_connected")) {
      return (
        <span data-testid="diag-llama-status" className="badge badge-neutral">
          未確認 (not_probed)
        </span>
      );
    }
    if (status === "connected") {
      return (
        <span data-testid="diag-llama-status" className="badge badge-success">
          実機接続正常 (connected — モデル: {diag.loaded_model_name || "不明"})
        </span>
      );
    }
    if (status === "server_unreachable") {
      return (
        <span data-testid="diag-llama-status" className="badge badge-error">
          接続できない (server_unreachable)
        </span>
      );
    }
    return (
      <span data-testid="diag-llama-status" className="badge badge-warning">
        ステータス: {status}
      </span>
    );
  };

  const activeCatalogModel = resolveActiveCatalogModel(modelsOverview);
  const hasModelActions = Boolean(
    onRefreshModels &&
      onBrowseLocalModelFile &&
      onRegisterLocalModel &&
      onSelectModel &&
      onDeleteModel &&
      onStartModelDownload &&
      onCancelModelDownload
  );
  const currentVersionDisplay =
    updateCheckResult?.current_version || diagnostics?.app_version || "未取得";
  const isTranslationJobActive = Boolean(
    hasActiveTranslationJob || modelsOverview?.has_active_translation_job
  );
  const hasActiveJobForUpdate = isTranslationJobActive;
  const displayedUpdateError = localUpdateError || updateError;

  const handleCheckUpdateClick = async () => {
    if (!onCheckUpdate) return;
    setLocalUpdateError(null);
    try {
      await onCheckUpdate();
    } catch (err) {
      setLocalUpdateError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmApplyUpdate = async () => {
    setShowUpdateConfirmModal(false);
    if (!onApplyUpdate) return;
    setLocalUpdateError(null);
    try {
      await onApplyUpdate();
    } catch (err) {
      setLocalUpdateError(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="screen-container" data-testid="screen4-glossary-diagnostics">
      {/* Software Update Card */}
      <section
        className="card"
        data-testid="software-update-card"
        style={{ marginBottom: "var(--space-4)" }}
      >
        <div className="card-header-row">
          <div>
            <h2 className="card-title" style={{ margin: 0 }}>
              ソフトウェア更新
            </h2>
            <div className="text-meta" style={{ marginTop: "var(--space-1)" }}>
              現在のバージョン:{" "}
              <code
                data-testid="update-current-version"
                style={{ fontWeight: 700, color: "var(--color-text-primary)" }}
              >
                {currentVersionDisplay}
              </code>
              {updateCheckResult?.latest_version && (
                <>
                  {" "}
                  / 最新バージョン:{" "}
                  <code
                    data-testid="update-latest-version"
                    style={{ fontWeight: 700, color: "var(--color-text-primary)" }}
                  >
                    {updateCheckResult.latest_version}
                  </code>
                </>
              )}
            </div>
          </div>

          <div style={{ display: "flex", gap: "var(--space-2)", alignItems: "center", flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="check-update-btn"
              disabled={isCheckingUpdate || isApplyingUpdate || !onCheckUpdate}
              onClick={() => void handleCheckUpdateClick()}
            >
              {isCheckingUpdate ? "確認中..." : "更新を確認"}
            </button>
          </div>
        </div>

        {displayedUpdateError && (
          <div
            role="alert"
            data-testid="update-error-banner"
            className="alert alert-error"
            style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
          >
            <strong>更新エラー:</strong> {displayedUpdateError}
          </div>
        )}

        {updateCheckResult && updateCheckResult.update_available && (
          <div
            data-testid="update-available-banner"
            className="alert alert-info"
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              flexWrap: "wrap",
              gap: "var(--space-3)",
              fontSize: "var(--text-meta)",
            }}
          >
            <div>
              <div>
                <strong>新しいバージョンが利用可能です</strong>
                {updateCheckResult.latest_version && (
                  <span className="badge badge-info" style={{ marginLeft: "var(--space-2)" }}>
                    {updateCheckResult.latest_version}
                  </span>
                )}
              </div>
              <div style={{ marginTop: "var(--space-1)" }}>{updateCheckResult.message}</div>
              {updateCheckResult.latest_commit_message && (
                <div
                  className="text-meta"
                  style={{ color: "var(--color-text-secondary)", marginTop: "var(--space-1)" }}
                >
                  最新コミット: {updateCheckResult.latest_commit_message}
                </div>
              )}
              {hasActiveJobForUpdate && (
                <div
                  className="text-meta"
                  style={{ color: "var(--color-warning-text)", fontWeight: 600, marginTop: "var(--space-1)" }}
                >
                  翻訳ジョブ実行中はアップデートを実行できません。完了または停止後に再試行してください。
                </div>
              )}
            </div>
            {updateCheckResult.self_update_supported === false ? (
              <div
                data-testid="update-packaged-release-notice"
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: "var(--space-1)",
                  alignItems: "flex-end",
                }}
              >
                <a
                  href={
                    updateCheckResult.release_url ||
                    "https://github.com/hann451/local-academic-pdf-translator-preview/releases"
                  }
                  target="_blank"
                  rel="noopener noreferrer"
                  className="btn btn-primary"
                  data-testid="open-releases-link"
                >
                  GitHub Releases を開く
                </a>
                <span className="text-meta" style={{ color: "var(--color-text-secondary)" }}>
                  パッケージ版は配布ページから最新版を取得してください（設定・モデルは保持されます）
                </span>
              </div>
            ) : (
              <button
                type="button"
                className="btn btn-primary"
                data-testid="apply-update-btn"
                disabled={isApplyingUpdate || hasActiveJobForUpdate || !onApplyUpdate}
                onClick={() => setShowUpdateConfirmModal(true)}
              >
                今すぐアップデートして再起動
              </button>
            )}
          </div>
        )}

        {updateCheckResult && !updateCheckResult.update_available && updateCheckResult.message && (
          <div
            data-testid="update-status-banner"
            className={`alert ${
              updateCheckResult.status === "rate_limited" ||
              updateCheckResult.status === "offline_or_error"
                ? "alert-warning"
                : "alert-success"
            }`}
            style={{ fontSize: "var(--text-meta)" }}
          >
            {updateCheckResult.message}
          </div>
        )}

        {!updateCheckResult && !displayedUpdateError && (
          <div className="text-meta">
            最新版を確認し、ワンクリックで更新できます（モデルや設定は保持されます）。
          </div>
        )}
      </section>

      {/* Update Confirmation Modal */}
      {showUpdateConfirmModal && (
        <div
          className="modal-backdrop"
          data-testid="update-confirm-modal"
          role="dialog"
          aria-modal="true"
          aria-labelledby="update-confirm-modal-title"
        >
          <div className="modal-dialog">
            <h3
              id="update-confirm-modal-title"
              style={{ margin: "0 0 var(--space-3) 0", fontSize: "var(--text-h3)" }}
            >
              アップデートの確認
            </h3>
            <p
              className="text-ui"
              style={{ margin: "0 0 var(--space-3) 0", color: "var(--color-text-primary)" }}
            >
              アプリを更新して再起動します。よろしいですか？
            </p>
            <p className="text-meta" style={{ margin: "0 0 var(--space-4) 0" }}>
              ダウンロード済みの翻訳モデル（GGUF）、用語集・履歴などのユーザーデータ（
              <code>%LOCALAPPDATA%\PaperBridgeLocal</code>）、ローカル設定（<code>.env</code>
              ）は保持されます。
            </p>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: "var(--space-2)" }}>
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="update-confirm-cancel-btn"
                onClick={() => setShowUpdateConfirmModal(false)}
              >
                キャンセル
              </button>
              <button
                type="button"
                className="btn btn-primary"
                data-testid="update-confirm-ok-btn"
                onClick={() => void handleConfirmApplyUpdate()}
              >
                更新して再起動する
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Fullscreen Loading Overlay During Update Apply */}
      {isApplyingUpdate && (
        <div
          className="loading-overlay"
          data-testid="system-update-loading-overlay"
          role="status"
          aria-live="assertive"
          aria-busy={!updateReconnectTimedOut}
        >
          <div className="loading-card">
            {updateReconnectTimedOut ? (
              <div data-testid="system-update-timeout-panel">
                <div
                  className="alert alert-warning"
                  style={{ textAlign: "left", marginBottom: "var(--space-4)" }}
                >
                  <strong>
                    再接続がタイムアウトしました（
                    {updateElapsedSeconds > 0 ? updateElapsedSeconds : 180}秒経過）
                  </strong>
                  <p
                    style={{
                      margin: "var(--space-2) 0 0 0",
                      fontSize: "var(--text-meta)",
                      lineHeight: 1.5,
                    }}
                  >
                    アップデート処理に失敗したか、ネットワーク取得等に想定以上の時間がかかっています。
                    デスクトップ上の「アップデート進捗」ウィンドウ、および下記のログファイルをご確認ください。
                  </p>
                </div>
                <div
                  className="subpanel-subtle text-mono"
                  style={{
                    color: "var(--color-text-secondary)",
                    marginBottom: "var(--space-4)",
                    textAlign: "left",
                    wordBreak: "break-all",
                  }}
                >
                  ログファイル:{" "}
                  <code data-testid="system-update-log-path">
                    {updateLogPath || "%LOCALAPPDATA%\\PaperBridgeLocal\\logs\\updater.log"}
                  </code>
                </div>
                <div
                  style={{
                    display: "flex",
                    justifyContent: "center",
                    gap: "var(--space-2)",
                    flexWrap: "wrap",
                  }}
                >
                  {onRetryUpdateReconnect && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      data-testid="update-retry-reconnect-btn"
                      onClick={onRetryUpdateReconnect}
                    >
                      再接続を再試行
                    </button>
                  )}
                  {onDismissUpdateOverlay && (
                    <button
                      type="button"
                      className="btn btn-secondary"
                      data-testid="update-dismiss-overlay-btn"
                      onClick={onDismissUpdateOverlay}
                    >
                      この画面を閉じる
                    </button>
                  )}
                </div>
              </div>
            ) : (
              <>
                <div className="loading-spinner" aria-hidden="true" />
                <h3 style={{ margin: "var(--space-3) 0 var(--space-2) 0", fontSize: "var(--text-h2)" }}>
                  ソフトウェアを更新して再起動しています...
                </h3>
                <p
                  className="text-meta"
                  style={{ margin: "0 0 var(--space-2) 0", color: "var(--color-text-secondary)" }}
                >
                  {updateApplyingMessage ||
                    "最新版の取得・適用とサーバーの再起動を行っています。この画面のまましばらくお待ちください。"}
                </p>
                <div
                  className="update-progress-track"
                  aria-hidden="true"
                  data-testid="system-update-progress-bar"
                >
                  <div
                    className="update-progress-fill"
                    style={{
                      width: `${Math.min(
                        95,
                        Math.max(5, Math.round((updateElapsedSeconds / 60) * 90))
                      )}%`,
                    }}
                  />
                </div>
                <div
                  data-testid="system-update-elapsed"
                  style={{
                    fontSize: "var(--text-meta)",
                    fontWeight: 600,
                    fontVariantNumeric: "tabular-nums",
                    color: "var(--color-primary)",
                    marginBottom: "var(--space-2)",
                  }}
                >
                  経過時間: {formatElapsedMmSs(updateElapsedSeconds)}
                </div>
                <p className="text-meta" style={{ margin: "0 0 var(--space-2) 0" }}>
                  デスクトップの別ウィンドウに詳細なアップデート進捗（%）を表示しています。
                  更新と再起動が完了すると自動的に再接続します。
                </p>
                {updateLogPath && (
                  <p
                    data-testid="system-update-log-path"
                    className="text-meta"
                    style={{
                      margin: 0,
                      wordBreak: "break-all",
                    }}
                  >
                    ログ: <code className="text-mono">{updateLogPath}</code>
                  </p>
                )}
              </>
            )}
          </div>
        </div>
      )}
      {hasModelActions &&
        onRefreshModels &&
        onBrowseLocalModelFile &&
        onRegisterLocalModel &&
        onSelectModel &&
        onDeleteModel &&
        onStartModelDownload &&
        onCancelModelDownload && (
          <section
            className="card"
            data-testid="screen4-model-management-panel"
            style={{ marginBottom: "var(--space-4)" }}
          >
            <h2 className="card-title" style={{ marginBottom: "var(--space-2)" }}>
              1. 翻訳モデル管理
            </h2>
            <ModelSelectionPanel
              overview={modelsOverview}
              activeDownload={activeModelDownload}
              isLoading={isLoadingModels}
              isSwitchingServer={isSwitchingServer}
              error={modelsError}
              probeState={serverConnectionState?.probeState}
              serverMatchOverride={serverConnectionState?.serverMatch}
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
          </section>
        )}

      <div className="grid-2col">
        {/* Left Column: Glossary Management (Section 8) */}
        <section className="card" data-testid="glossary-management-panel">
          <div className="card-header-row">
            <h2 className="card-title">
              2. 用語集管理
            </h2>
            <button
              ref={newGlossaryBtnRef}
              type="button"
              className="btn btn-secondary"
              data-testid="new-glossary-btn"
              onClick={() => selectGlossary(null)}
            >
              ＋ 新規作成
            </button>
          </div>

          {/* Saved Glossaries Selector */}
          <div className="form-group">
            <label className="form-label">登録済み ({glossaries.length}件)</label>
            <div style={{ display: "flex", gap: "var(--space-2)", flexWrap: "wrap" }}>
              {glossaries.map((g) => (
                <button
                  key={g.id}
                  type="button"
                  data-testid={`select-glossary-${g.id}`}
                  className={`btn ${
                    selectedGlossaryId === g.id ? "btn-primary" : "btn-secondary"
                  }`}
                  onClick={() => selectGlossary(g)}
                >
                  {g.name} ({g.entries.length}語 / v{g.version})
                </button>
              ))}
            </div>
          </div>

          <div className="form-group">
            <label className="form-label" htmlFor="glossary-name-input">
              用語集名
            </label>
            <div style={{ display: "flex", gap: "var(--space-2)" }}>
              <input
                id="glossary-name-input"
                data-testid="glossary-name-input"
                type="text"
                className="form-input"
                style={{ flex: 1, minWidth: 0 }}
                value={glossaryName}
                onChange={(ev) => setGlossaryName(ev.target.value)}
              />
              <button
                type="button"
                className={`btn btn-primary${glossarySaveSuccess.isSuccess ? " btn-success-morph" : ""}`}
                data-testid="save-glossary-btn"
                disabled={isSavingGlossary}
                aria-busy={isSavingGlossary || undefined}
                onClick={() => void handleSaveGlossary()}
              >
                {isSavingGlossary ? (
                  <>
                    <ButtonSpinner />
                    <span>保存中...</span>
                  </>
                ) : glossarySaveSuccess.isSuccess ? (
                  "✓ 保存しました"
                ) : selectedGlossaryId ? (
                  "更新を保存"
                ) : (
                  "新規保存"
                )}
              </button>
              <span className="sr-only" aria-live="polite">
                {glossarySaveSuccess.isSuccess ? "用語集を保存しました" : ""}
              </span>
              {selectedGlossaryId && (
                <button
                  type="button"
                  className="btn btn-danger-sm"
                  data-testid="delete-glossary-btn"
                  disabled={isSavingGlossary}
                  onClick={() => openConfirmDialog("delete-glossary")}
                >
                  削除
                </button>
              )}
            </div>
          </div>

          {glossaryMessage && (
            <div
              data-testid="glossary-message-banner"
              className="alert alert-info"
              style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
            >
              {glossaryMessage}
            </div>
          )}
          {glossaryError && (
            <div
              role="alert"
              data-testid="glossary-error-banner"
              className="alert alert-error"
              style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
            >
              {glossaryError}
            </div>
          )}

          {/* TSV / CSV / JSON Bulk Import with Preview & Per-Row Error Display */}
          <details
            className="details-drawer"
            style={{ marginBottom: "var(--space-4)" }}
          >
            <summary>TSV / CSV / JSON から一括インポート</summary>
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
              <span className="text-meta">
                形式: TSV（原語&lt;TAB&gt;訳語）、CSV（例: <code>"channel state information",チャネル状態情報</code>）、JSON
              </span>
              <select
                data-testid="import-format-select"
                className="form-input"
                style={{ width: "auto" }}
                value={importFormat}
                onChange={(ev) =>
                  setImportFormat(ev.target.value as "auto" | "tsv" | "csv" | "json")
                }
              >
                <option value="auto">自動判定 (TSV/CSV/JSON)</option>
                <option value="tsv">TSV (原語&lt;TAB&gt;訳語)</option>
                <option value="csv">CSV (原語,訳語)</option>
                <option value="json">JSON ([&#123;source, target&#125;])</option>
              </select>
            </div>
            <div
              data-testid="glossary-import-dropzone"
              className={`dropzone-compact${isImportDragging ? " is-dragging" : ""}`}
              onDragEnter={(ev) => {
                if (!dataTransferHasFiles(ev.dataTransfer)) return;
                ev.preventDefault();
                importDragDepthRef.current += 1;
                setIsImportDragging(true);
              }}
              onDragOver={(ev) => {
                // Plain text drags fall through to the textarea's native behaviour.
                if (!dataTransferHasFiles(ev.dataTransfer)) return;
                ev.preventDefault();
                ev.dataTransfer.dropEffect = "copy";
              }}
              onDragLeave={(ev) => {
                if (!dataTransferHasFiles(ev.dataTransfer)) return;
                importDragDepthRef.current = Math.max(0, importDragDepthRef.current - 1);
                if (importDragDepthRef.current === 0) {
                  setIsImportDragging(false);
                }
              }}
              onDrop={(ev) => {
                const files = ev.dataTransfer?.files ?? null;
                if (!files || files.length === 0) return;
                ev.preventDefault();
                importDragDepthRef.current = 0;
                setIsImportDragging(false);
                void handleImportFiles(files);
              }}
            >
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  flexWrap: "wrap",
                  gap: "var(--space-2)",
                }}
              >
                <input
                  ref={importFileInputRef}
                  type="file"
                  accept=".csv,.tsv,.txt,.json"
                  data-testid="glossary-import-file-input"
                  style={{ display: "none" }}
                  onChange={(ev) => {
                    void handleImportFiles(ev.target.files);
                    ev.target.value = "";
                  }}
                />
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  data-testid="glossary-import-file-btn"
                  onClick={() => importFileInputRef.current?.click()}
                >
                  ファイルを選択
                </button>
                <span className="text-meta">
                  CSV / TSV / JSON / TXT をここにドロップ、または選択（UTF-8 / UTF-16 / Shift_JIS 自動判定・5MBまで。Excel は CSV で保存し直してください）
                </span>
              </div>
              <textarea
                data-testid="glossary-import-textarea"
                className="form-input"
                rows={5}
                placeholder={
                  '例 (TSV):\nstochastic gradient descent\t確率的勾配降下法\t最適化\n' +
                  '例 (CSV):\n"channel state information",チャネル状態情報,通信\nempirical risk,経験リスク'
                }
                value={importRawText}
                onChange={(ev) => {
                  setImportRawText(ev.target.value);
                  setImportFileNotice(null);
                  setImportFileError(null);
                }}
              />
            </div>

            {importFileNotice && (
              <div
                data-testid="glossary-import-file-notice"
                className="alert alert-info"
                style={{ marginTop: "var(--space-2)", fontSize: "var(--text-meta)" }}
              >
                {importFileNotice}
              </div>
            )}
            {importFileError && (
              <div
                role="alert"
                data-testid="glossary-import-file-error"
                className="alert alert-error"
                style={{ marginTop: "var(--space-2)", fontSize: "var(--text-meta)" }}
              >
                {importFileError}
              </div>
            )}
            <div style={{ display: "flex", gap: "var(--space-2)", marginTop: "var(--space-2)" }}>
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="preview-import-btn"
                onClick={handlePreviewImport}
              >
                インポート内容を検査・プレビュー
              </button>
              {importPreview && importPreview.validCount > 0 && (
                <button
                  type="button"
                  className="btn btn-primary"
                  data-testid="apply-import-btn"
                  onClick={handleApplyImportPreview}
                >
                  有効な {importPreview.validCount} 件を用語集へ反映
                </button>
              )}
            </div>

            {importPreview && (
              <div
                data-testid="import-preview-panel"
                className="text-meta"
                style={{ marginTop: "var(--space-3)", color: "var(--color-text-secondary)" }}
              >
                <div>
                  検出形式: <code data-testid="import-detected-format">{importPreview.detectedFormat.toUpperCase()}</code> | 有効:{" "}
                  <strong data-testid="import-valid-count">
                    {importPreview.validCount}件
                  </strong>{" "}
                  | 重複: {importPreview.duplicateCount}件 | 行エラー:{" "}
                  <strong data-testid="import-error-count">
                    {importPreview.rowErrors.length}件
                  </strong>
                  {importPreview.headerSkipped && (
                    <>
                      {" "}
                      |{" "}
                      <span
                        data-testid="import-header-skipped"
                        style={{ color: "var(--color-field-hint)" }}
                      >
                        ヘッダ行をスキップしました
                      </span>
                    </>
                  )}
                </div>

                {importPreview.rowErrors.length > 0 && (
                  <div
                    role="alert"
                    data-testid="import-row-errors"
                    className="alert alert-error"
                    style={{ marginTop: "var(--space-2)", maxHeight: "120px", overflowY: "auto" }}
                  >
                    <strong>行単位エラー検出:</strong>
                    <ul style={{ margin: "var(--space-1) 0 0 18px", padding: 0 }}>
                      {importPreview.rowErrors.map((re, idx) => (
                        <li key={idx}>
                          {re.reason} (<code>{re.rawText}</code>)
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </details>

          {/* Single Term Addition & Search Filter */}
          <div style={{ display: "flex", gap: "var(--space-2)", marginBottom: "var(--space-3)" }}>
            <input
              type="text"
              className="form-input"
              data-testid="new-term-source"
              placeholder="原語 (例: attention mechanism)"
              value={newSource}
              onChange={(ev) => setNewSource(ev.target.value)}
            />
            <input
              type="text"
              className="form-input"
              data-testid="new-term-target"
              placeholder="訳語 (例: 注意機構)"
              value={newTarget}
              onChange={(ev) => setNewTarget(ev.target.value)}
            />
            <input
              type="text"
              className="form-input"
              data-testid="new-term-notes"
              placeholder="備考 (任意)"
              value={newNotes}
              onChange={(ev) => setNewNotes(ev.target.value)}
            />
            <button
              type="button"
              className="btn btn-secondary"
              data-testid="add-single-term-btn"
              onClick={handleAddSingleEntry}
            >
              追加
            </button>
          </div>

          <div className="form-group">
            <input
              type="search"
              className="form-input"
              data-testid="glossary-search-input"
              placeholder={`用語を検索（${editableEntries.length}語）`}
              value={searchQuery}
              onChange={(ev) => setSearchQuery(ev.target.value)}
            />
          </div>

          <div
            data-testid="glossary-entries-count"
            className="text-meta"
            style={{ marginBottom: "var(--space-2)" }}
          >
            一致件数: {filteredEntries.length} / 総登録語数: {editableEntries.length}語
            {filteredEntries.length > 200 && " （先頭200件を表示中）"}
          </div>

          <div style={{ maxHeight: "260px", overflowY: "auto" }}>
            <table className="compact-table" data-testid="glossary-entries-table">
              <thead>
                <tr>
                  <th>原語</th>
                  <th>訳語</th>
                  <th>備考</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {visibleEntries.map((entry) => (
                  <tr key={entry.source}>
                    <td>{entry.source}</td>
                    <td>{entry.target}</td>
                    <td>{entry.notes || "-"}</td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-danger-sm"
                        onClick={() =>
                          setEditableEntries((prev) =>
                            prev.filter((item) => item.source !== entry.source)
                          )
                        }
                      >
                        削除
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        {/* Right Column: Dynamic System Diagnostics & Security Controls (Section 9) */}
        <section className="card" data-testid="system-diagnostics-panel">
          <div className="card-header-row">
            <h2 className="card-title">
              3. システム診断
            </h2>
            <div style={{ display: "flex", gap: "var(--space-2)", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="refresh-diag-btn"
                disabled={isLoadingDiagnostics}
                onClick={() => void onRefreshDiagnostics(false)}
              >
                再取得
              </button>
              {(() => {
                const showProbeSuccess =
                  probeSuccess.isSuccess &&
                  serverConnectionState?.probeState !== "failed" &&
                  serverConnectionState?.serverMatch?.match_status !== "server_unreachable";
                return (
                  <>
                    <button
                      type="button"
                      className={`btn btn-primary${showProbeSuccess ? " btn-success-morph" : ""}`}
                      data-testid="probe-llama-btn"
                      disabled={isLoadingDiagnostics}
                      aria-busy={isLoadingDiagnostics || undefined}
                      onClick={() => void handleProbeDiagnosticsClick()}
                    >
                      {isLoadingDiagnostics ? (
                        <>
                          <ButtonSpinner />
                          <span>確認中...</span>
                        </>
                      ) : showProbeSuccess ? (
                        "✓ 確認完了"
                      ) : (
                        "推論サーバ疎通確認"
                      )}
                    </button>
                    <span className="sr-only" aria-live="polite">
                      {showProbeSuccess ? "推論サーバの接続を確認しました" : ""}
                    </span>
                  </>
                );
              })()}
            </div>
          </div>

          <p className="card-subtitle">
            GPUと推論サーバの接続状態を確認します。
          </p>

          {diagnosticsError && (
            <div
              role="alert"
              data-testid="diagnostics-error-banner"
              className="alert alert-error"
              style={{ marginBottom: "var(--space-3)" }}
            >
              {diagnosticsError}
            </div>
          )}

          {!diagnostics ? (
            isLoadingDiagnostics && !diagnosticsError ? (
              <div data-testid="diagnostics-loading">
                <div
                  data-testid="diagnostics-skeleton"
                  className="skeleton-grid"
                  role="status"
                  aria-busy="true"
                  aria-label="診断情報を読み込み中"
                >
                  <span className="sr-only">診断情報を取得中...</span>
                  {Array.from({ length: 4 }).map((_, idx) => (
                    <div key={idx} className="skeleton-field" aria-hidden="true">
                      <span className="skeleton-line" style={{ width: "42%" }} />
                      <span className="skeleton-line skeleton-line-lg" style={{ width: "86%" }} />
                    </div>
                  ))}
                </div>
              </div>
            ) : !diagnosticsError ? (
              <div data-testid="diagnostics-empty" className="text-meta">
                診断情報はまだ取得されていません。「再取得」を押して読み込んでください。
              </div>
            ) : null
          ) : (
            <>
              <dl className="meta-grid" data-testid="diagnostics-dl">
                <div>
                  <dt>GPU</dt>
                  <dd data-testid="diag-gpu">
                    {diagnostics.gpu_name} ({diagnostics.gpu_vram_mb.toLocaleString()} MB / Driver:{" "}
                    {diagnostics.gpu_driver_version})
                  </dd>
                </div>
                <div>
                  <dt>選択中の翻訳モデル</dt>
                  <dd data-testid="diag-active-model">
                    {diagnostics.active_model_display_name || "未登録 / 既定"} (
                    {diagnostics.active_model_status || "unregistered"})
                    {modelsOverview?.active_model &&
                      (() => {
                        const verInfo = verificationStatusLabel(modelsOverview.active_model);
                        return (
                          <span
                            data-testid="diag-active-model-verification-badge"
                            data-verification-stage={verInfo.stage}
                            title="この登録モデルについての過去の検証実績"
                            className={`badge ${verInfo.badgeClass}`}
                            style={{ marginLeft: "var(--space-2)" }}
                          >
                            {verInfo.label}
                          </span>
                        );
                      })()}
                    {(modelsOverview?.active_model || diagnostics.active_model_file_path) && (
                      <details className="details-drawer details-drawer-compact">
                        <summary>パス・検証履歴</summary>
                        {modelsOverview?.active_model && (
                          <div
                            data-testid="diag-verification-history-note"
                            className="text-meta"
                          >
                            {verificationStatusLabel(modelsOverview.active_model).detailText}
                          </div>
                        )}
                        {diagnostics.active_model_file_path && (
                          <code
                            className="text-mono"
                            style={{
                              display: "block",
                              marginTop: modelsOverview?.active_model ? "var(--space-1)" : 0,
                              wordBreak: "break-all",
                            }}
                          >
                            {diagnostics.active_model_file_path}
                          </code>
                        )}
                      </details>
                    )}
                  </dd>
                </div>
                <div>
                  <dt>モデル一致状態</dt>
                  <dd data-testid="diag-model-server-match">
                    {(() => {
                      if (serverConnectionState !== undefined) {
                        const info = describeServerMatchStatus(
                          serverConnectionState.serverMatch,
                          undefined,
                          serverConnectionState.probeState
                        );
                        const displayMessage =
                          serverConnectionState.serverMatch?.message_ja ||
                          info.detailJa;
                        return (
                          <>
                            <span className={`badge ${info.badgeClass}`}>{info.labelJa}</span>{" "}
                            {displayMessage && (
                              <span
                                className="text-meta"
                                style={{ color: "var(--color-text-secondary)" }}
                              >
                                {displayMessage}
                              </span>
                            )}
                          </>
                        );
                      }
                      const fallbackCode = diagnostics.model_server_match_status || "not_probed";
                      const syntheticMatch =
                        modelsOverview?.server_match ??
                        (fallbackCode === "not_probed"
                          ? null
                          : {
                              match_status: fallbackCode as NonNullable<
                                ModelsOverviewResponse["server_match"]
                              >["match_status"],
                              is_matched:
                                fallbackCode === "matched" ||
                                fallbackCode === "matched_same_model_different_path",
                              message_ja: diagnostics.model_server_match_message || "",
                            });
                      const info = describeServerMatchStatus(syntheticMatch, fallbackCode);
                      const displayMessage =
                        diagnostics.model_server_match_message ||
                        (fallbackCode === "not_probed" ? info.detailJa : "");
                      return (
                        <>
                          <span className={`badge ${info.badgeClass}`}>{info.labelJa}</span>{" "}
                          {displayMessage && (
                            <span
                              className="text-meta"
                              style={{ color: "var(--color-text-secondary)" }}
                            >
                              {displayMessage}
                            </span>
                          )}
                        </>
                      );
                    })()}
                  </dd>
                </div>
                <div style={{ gridColumn: "1 / -1" }}>
                  <dt>推論サーバ接続</dt>
                  <dd style={{ marginTop: "var(--space-1)" }}>
                    {renderConnectionBadge(diagnostics)}
                    {(() => {
                      const sharedMatch = serverConnectionState?.serverMatch;
                      const isSharedMismatch =
                        serverConnectionState !== undefined
                          ? sharedMatch?.match_status === "mismatch" ||
                            sharedMatch?.match_status === "selected_model_invalid"
                          : diagnostics.model_server_mismatch;
                      const mismatchMessage =
                        serverConnectionState !== undefined
                          ? sharedMatch?.message_ja ||
                            "選択したモデルの再起動または実機切替が必要です。"
                          : diagnostics.model_server_match_message ||
                            "選択したモデルの再起動または実機切替が必要です。";
                      const canRestartMismatch =
                        serverConnectionState !== undefined
                          ? sharedMatch?.match_status === "mismatch"
                          : diagnostics.model_server_match_status === "mismatch";
                      const isConnectedNow =
                        serverConnectionState !== undefined
                          ? serverConnectionState.probeState === "done" &&
                            Boolean(sharedMatch) &&
                            (sharedConnectedStatuses.has(sharedMatch!.match_status) ||
                              sharedMatch!.match_status === "mismatch")
                          : diagnostics.llama_connection_status === "connected";
                      const isUnreachableNow =
                        serverConnectionState !== undefined
                          ? sharedMatch?.match_status === "server_unreachable"
                          : diagnostics.llama_connection_status === "server_unreachable";
                      return (
                        <>
                          {isSharedMismatch && (
                      <div
                        role="alert"
                        data-testid="diag-model-server-mismatch-alert"
                        className="alert alert-error"
                        style={{ marginTop: "var(--space-2)", fontSize: "var(--text-meta)" }}
                      >
                        <div>
                          <strong>選択モデルと応答中 llama-server が一致していません:</strong>{" "}
                          {mismatchMessage}
                        </div>
                        {canRestartMismatch &&
                          onRestartLlamaServer && (
                            <div style={{ marginTop: "var(--space-2)" }}>
                              <button
                                type="button"
                                className="btn btn-primary btn-sm"
                                data-testid="diag-restart-llama-server-btn"
                                disabled={
                                  isSwitchingServer ||
                                  Boolean(modelsOverview?.has_active_translation_job)
                                }
                                aria-busy={isSwitchingServer || undefined}
                                onClick={async () => {
                                  if (restartLockRef.current || isSwitchingServer) return;
                                  restartLockRef.current = true;
                                  setDiagSwitchError(null);
                                  try {
                                    await onRestartLlamaServer(
                                      modelsOverview?.active_model_id ??
                                        diagnostics.active_registration_id ??
                                        null
                                    );
                                  } catch (err) {
                                    setDiagSwitchError(
                                      err instanceof Error ? err.message : String(err)
                                    );
                                  } finally {
                                    restartLockRef.current = false;
                                  }
                                }}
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
                              {diagSwitchError && (
                                <div
                                  role="alert"
                                  data-testid="diag-restart-llama-server-error"
                                  style={{
                                    marginTop: "var(--space-2)",
                                    color: "var(--color-danger-text)",
                                  }}
                                >
                                  {diagSwitchError}
                                </div>
                              )}
                            </div>
                          )}
                      </div>
                    )}
                    {!isConnectedNow && (
                      <details className="details-drawer details-drawer-compact">
                        <summary>接続できない場合の対処手順</summary>
                        <div
                          data-testid="diag-llama-disconnected-guide"
                          className="text-meta"
                          style={{
                            color: "var(--color-text-secondary)",
                          }}
                        >
                          {isUnreachableNow
                            ? "推論エンドポイントへ接続できません（サーバー未起動のほか、ポート・URL設定の差異や接続制限により接続できない可能性があります）。"
                            : "現在の推論エンドポイント接続状態はまだ確認されていません。"}{" "}
                          実機翻訳を行う場合は、選択中の翻訳モデルを指定した{" "}
                          <code>llama-server</code>（接続先設定:{" "}
                          <code>{diagnostics.llama_server_url}</code>
                          ）へ接続できる状態にしたうえで、上部の「推論サーバ疎通確認 (probe_llama=true)」を押してください（疎通確認は{" "}
                          <code>GET /v1/models</code>{" "}
                          の軽量確認のみを行い、翻訳リクエストは送信しません）。モデル未導入で画面遷移のみ試す場合は画面1で「モック推論」を選択できますが、モックは決定論的な疑似翻訳であり実翻訳ではありません。
                        </div>
                      </details>
                    )}
                        </>
                      );
                    })()}
                  </dd>
                </div>
              </dl>

              <details className="details-drawer">
                <summary>環境詳細（OS・CPU・URL）</summary>
                <dl className="meta-grid">
                  <div>
                    <dt>OS / バージョン</dt>
                    <dd data-testid="diag-os">
                      {diagnostics.os_name} ({diagnostics.os_version})
                    </dd>
                  </div>
                  <div>
                    <dt>CPU / コア・スレッド</dt>
                    <dd data-testid="diag-cpu">
                      {diagnostics.cpu_name} ({diagnostics.cpu_cores}C / {diagnostics.cpu_threads}T)
                    </dd>
                  </div>
                  <div>
                    <dt>システム RAM</dt>
                    <dd data-testid="diag-ram">{diagnostics.ram_total_mb.toLocaleString()} MB</dd>
                  </div>
                  <div>
                    <dt>推論サーバ（llama.cpp）</dt>
                    <dd data-testid="diag-llama-runtime">
                      モデル: {diagnostics.llama_model_path ?? "不明"} / ビルド:{" "}
                      {diagnostics.llama_build_info ?? "不明"} / 計算:{" "}
                      {diagnostics.llama_compute_backend ?? "不明"} / PID:{" "}
                      {diagnostics.llama_server_pid ?? "不明"}
                    </dd>
                  </div>
                  <div>
                    <dt>Python / PDFエンジン</dt>
                    <dd data-testid="diag-pdf-engine">
                      Python {diagnostics.python_version} / Primary: {diagnostics.pdf_engine_primary}
                    </dd>
                  </div>
                  <div>
                    <dt>OFL 日本語フォント</dt>
                    <dd data-testid="diag-font">
                      {diagnostics.japanese_font_available
                        ? `利用可能 (${diagnostics.japanese_font_path || ""})`
                        : "未検出"}
                    </dd>
                  </div>
                  <div>
                    <dt>ローカル限定強制 (127.0.0.1)</dt>
                    <dd data-testid="diag-loopback">
                      {diagnostics.loopback_only_enforced
                        ? "有効 (loopback_only_enforced = true)"
                        : "無効"}
                    </dd>
                  </div>
                  <div>
                    <dt>推論サーバ URL</dt>
                    <dd data-testid="diag-llama-url">
                      <code>{diagnostics.llama_server_url}</code>
                    </dd>
                  </div>
                </dl>
              </details>
            </>
          )}

          <details className="details-drawer">
            <summary>ライセンス・メンテナンス</summary>
            <ModelLicenseNotice
              variant="screen4"
              catalogModel={activeCatalogModel}
              activeModel={modelsOverview?.active_model ?? null}
            />

            <h3 style={{ fontSize: "var(--text-ui)", margin: "var(--space-3) 0 var(--space-2) 0" }}>
              セキュリティ・メンテナンス操作
            </h3>
            {systemActionFeedback && (
              <div
                data-testid="system-action-feedback"
                className="alert alert-info"
                style={{ marginBottom: "var(--space-3)", fontSize: "var(--text-meta)" }}
              >
                {systemActionFeedback}
              </div>
            )}
            <div style={{ display: "flex", gap: "var(--space-3)", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="rotate-token-btn"
                onClick={() => openConfirmDialog("rotate-token")}
              >
                セッショントークンを更新 (Rotate Token)
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                data-testid="purge-temp-btn"
                disabled={isTranslationJobActive}
                title={
                  isTranslationJobActive
                    ? "翻訳ジョブ実行中は一時作業データを削除できません"
                    : undefined
                }
                onClick={() => openConfirmDialog("purge-temp")}
              >
                一時作業データを削除 (Purge Working Data)
              </button>
            </div>
          </details>
        </section>
      </div>

      <AlertDialog
        open={activeConfirmDialog !== null}
        testIdPrefix={activeConfirmDialog ?? "confirm"}
        title={
          activeConfirmDialog === "delete-glossary"
            ? "用語集を削除しますか？"
            : activeConfirmDialog === "purge-temp"
            ? "一時作業データを削除しますか？"
            : "セッショントークンを更新しますか？"
        }
        description={
          activeConfirmDialog === "delete-glossary" ? (
            <>
              選択中の用語集「<strong>{pendingDeleteGlossary?.name ?? glossaryName}</strong>
              」を削除します。この操作は取り消せません。
            </>
          ) : activeConfirmDialog === "purge-temp" ? (
            "一時作業ディレクトリの中間データ・作業ファイルをすべて削除します。この操作は取り消せません。"
          ) : (
            "新しい X-PaperBridge-Token を発行し、現在のトークンを即時失効させます。他のクライアントやスクリプトで旧トークンを使用している場合は再認証が必要になります。"
          )
        }
        confirmLabel={
          activeConfirmDialog === "rotate-token" ? "更新する" : "削除する"
        }
        busyLabel={
          activeConfirmDialog === "rotate-token" ? "更新中..." : "削除中..."
        }
        tone="danger"
        isBusy={confirmDialogBusy}
        error={confirmDialogError}
        fallbackFocusRef={
          activeConfirmDialog === "delete-glossary" ? newGlossaryBtnRef : undefined
        }
        onConfirm={handleConfirmDestructiveAction}
        onCancel={handleCloseConfirmDialog}
      />
    </div>
  );
};
