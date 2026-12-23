/**
 * PaperBridge Local Main Application (Phase 3: Screens 1–4 Integration).
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiHttpError,
  applySystemUpdate,
  browseLocalModelFile,
  browseManagedModelsDir,
  cancelModelDownload,
  cancelTranslationJob,
  checkSystemUpdate,
  createBlockSplit,
  createGlossary,
  createProtectionRegion,
  deleteBlockSplit,
  deleteGlossary,
  deleteProtectionRegion,
  deleteRegisteredModel,
  downloadArtifactFile,
  ensureSessionToken,
  fetchArtifactPdfBytes,
  fetchBlockSplits,
  fetchDocument,
  fetchDocumentBlocks,
  fetchDocumentPdfBytes,
  fetchGlossaries,
  fetchJob,
  fetchJobArtifacts,
  fetchJobIssues,
  fetchRecentJobs,
  fetchModelDownload,
  fetchModelsOverview,
  fetchProtectionRegions,
  fetchSystemDiagnostics,
  previewBlockSplit,
  registerLocalModel,
  restartLlamaServerForActiveModel,
  saveArtifactWithPicker,
  selectActiveModel,
  startModelDownload,
  updateBlockProtection,
  updateManagedModelsDir,
  reapplyAutoProtection,
  parseDocumentBlocks,
  purgeRuntimeTempData,
  retranslateSpecificBlocks,
  retypesetJob,
  resumeTranslationJob,
  rotateSessionToken,
  saveBlockManualEdit,
  startTranslationJob,
  updateGlossary,
  uploadPdfDocument,
} from "./api/client";
import { LastJobCard, type LastJobCandidate } from "./components/LastJobCard";
import { Screen1HomePreflight } from "./components/Screen1HomePreflight";
import { Screen2ProtectionEditor } from "./components/Screen2ProtectionEditor";
import { Screen3ProgressReview } from "./components/Screen3ProgressReview";
import { Screen4GlossaryDiagnostics } from "./components/Screen4GlossaryDiagnostics";
import { ToastViewport, useToastQueue } from "./components/ToastHost";
import type {
  ArtifactSaveResult,
  ArtifactType,
  Block,
  BlockSplitPreviewResult,
  BlockSplitSpec,
  Document,
  ExportArtifact,
  Glossary,
  GlossaryEntry,
  Job,
  JobState,
  ModelDownloadJob,
  ModelServerRestartResponse,
  ModelsOverviewResponse,
  ProtectionMode,
  ProtectionRegion,
  RegisterLocalModelRequest,
  RegisteredModel,
  StartModelDownloadRequest,
  SystemDiagnostics,
  SystemUpdateApplyResponse,
  SystemUpdateCheckResponse,
  TranslationJobConfig,
  ValidationIssue,
} from "./types/api";
import {
  buildServerMatchFromDiagnostics,
  INITIAL_SHARED_CONNECTION_STATE,
  isServerMatchConnected,
  type SharedServerConnectionState,
} from "./types/connection";
import type { BBox4 } from "./utils/coordinates";
import {
  DEFAULT_DOCUMENT_TITLE,
  formatDocumentTitle,
  formatJobActionError,
  getCompletionDisplay,
  getExpectedJobModelLabel,
} from "./utils/jobStatusText";
import {
  clearLastJobRef,
  markLastJobDismissed,
  readLastJobRef,
  writeLastJobRef,
} from "./utils/lastJobStorage";

export type ScreenId = "screen1" | "screen2" | "screen3" | "screen4";

const DEFAULT_JOB_CONFIG: TranslationJobConfig = {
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
  min_font_size_pt: 8.0,
  glossary_id: null,
  output_mono_pdf: true,
  output_dual_pdf: true,
  only_roundtrip_preservation: false,
  pause_for_review: false,
  use_mock_translator: false, // Real hardware is the strict default (Section 5)
};

export interface AppProps {
  runJobsInBackground?: boolean;
}

export const UPDATE_RECONNECT_TIMEOUT_SEC = 180;

const ACTIVE_JOB_STATES = new Set<JobState>([
  "created",
  "preflight",
  "parsing",
  "translating",
  "validating",
  "typesetting",
]);

const COMPLETED_JOB_STATES = new Set<JobState>([
  "completed",
  "completed_with_warnings",
]);

export const App: React.FC<AppProps> = ({ runJobsInBackground = true }) => {
  const [activeScreen, setActiveScreen] = useState<ScreenId>("screen1");
  const prevActiveScreenRef = useRef<ScreenId>(activeScreen);
  const [pendingNavScreen, setPendingNavScreen] = useState<ScreenId | null>(null);
  const [pendingUnsavedSource, setPendingUnsavedSource] = useState<"screen2" | "screen3" | null>(
    null
  );
  const [isScreen2Dirty, setIsScreen2Dirty] = useState<boolean>(false);
  const isScreen2DirtyRef = useRef<boolean>(false);
  isScreen2DirtyRef.current = isScreen2Dirty;
  const loadedMonoPdfKeyRef = useRef<string | null>(null);
  const pollInFlightRef = useRef<boolean>(false);
  const userActedRef = useRef<boolean>(false);
  const restoreStartedRef = useRef<boolean>(false);
  const [isScreen3Dirty, setIsScreen3Dirty] = useState<boolean>(false);
  const [lastJobCandidate, setLastJobCandidate] = useState<LastJobCandidate | null>(null);
  const [lastJobCardError, setLastJobCardError] = useState<string | null>(null);
  const [isOpeningLastJob, setIsOpeningLastJob] = useState<boolean>(false);

  // Shared Domain State
  const [currentDocument, setCurrentDocument] = useState<Document | null>(null);
  const [originalPdfBytes, setOriginalPdfBytes] = useState<Uint8Array | null>(null);
  const [translatedPdfBytes, setTranslatedPdfBytes] = useState<Uint8Array | null>(null);
  const [jobConfig, setJobConfig] = useState<TranslationJobConfig>(DEFAULT_JOB_CONFIG);
  const [blocks, setBlocks] = useState<Block[]>([]);
  const [protectionRegions, setProtectionRegions] = useState<ProtectionRegion[]>([]);
  const [blockSplits, setBlockSplits] = useState<BlockSplitSpec[]>([]);
  const [currentJob, setCurrentJob] = useState<Job | null>(null);
  const currentJobRef = useRef<Job | null>(null);
  const [issues, setIssues] = useState<ValidationIssue[]>([]);
  const [artifacts, setArtifacts] = useState<ExportArtifact[]>([]);
  const [isLoadingArtifacts, setIsLoadingArtifacts] = useState<boolean>(false);
  const jobDetailsSeqRef = useRef<number>(0);
  const [glossaries, setGlossaries] = useState<Glossary[]>([]);
  const [diagnostics, setDiagnostics] = useState<SystemDiagnostics | null>(null);
  const [hasProbedLlama, setHasProbedLlama] = useState<boolean>(false);
  const [connectionState, setConnectionState] = useState<SharedServerConnectionState>(
    INITIAL_SHARED_CONNECTION_STATE
  );
  const overviewRequestSeqRef = useRef<number>(0);
  const probeRequestSeqRef = useRef<number>(0);
  const { toasts, pushToast, dismissToast } = useToastQueue();
  const [modelsOverview, setModelsOverview] = useState<ModelsOverviewResponse | null>(null);
  const initialAutoProbeEvaluatedRef = useRef<boolean>(false);
  const [activeModelDownload, setActiveModelDownload] = useState<ModelDownloadJob | null>(null);
  const [isLoadingModels, setIsLoadingModels] = useState<boolean>(true);
  const [isSwitchingServer, setIsSwitchingServer] = useState<boolean>(false);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const startJobLockRef = useRef<boolean>(false);
  const serverRestartLockRef = useRef<boolean>(false);
  const cancelJobLockRef = useRef<boolean>(false);
  const resumeJobLockRef = useRef<boolean>(false);
  const retranslateLockRef = useRef<boolean>(false);
  const retypesetLockRef = useRef<boolean>(false);

  // Loading & Error Flags
  const [isUploading, setIsUploading] = useState<boolean>(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [isStartingJob, setIsStartingJob] = useState<boolean>(false);
  const [jobStartError, setJobStartError] = useState<string | null>(null);
  const [isParsingBlocks, setIsParsingBlocks] = useState<boolean>(false);
  const [screen2SyncStatus, setScreen2SyncStatus] = useState<"loading" | "synced" | "error">(
    "synced"
  );
  const [screen2SyncError, setScreen2SyncError] = useState<string | null>(null);
  const [screen2UnsavedSyncBlocked, setScreen2UnsavedSyncBlocked] = useState<boolean>(false);
  const screen2SyncSeqRef = useRef<number>(0);
  const [protectionSaveStatus, setProtectionSaveStatus] = useState<
    "saved" | "saving" | "error"
  >("saved");
  const [protectionSaveMessage, setProtectionSaveMessage] = useState<string | null>(null);

  const [isCancelingJob, setIsCancelingJob] = useState<boolean>(false);
  const [isResumingJob, setIsResumingJob] = useState<boolean>(false);
  const [isRetypesetting, setIsRetypesetting] = useState<boolean>(false);
  const [isRetranslatingBlock, setIsRetranslatingBlock] = useState<boolean>(false);
  const [jobActionError, setJobActionError] = useState<string | null>(null);
  const [isPollDisconnected, setIsPollDisconnected] = useState<boolean>(false);
  const [lastPollUpdatedAtMs, setLastPollUpdatedAtMs] = useState<number | null>(null);
  const pollFailureCountRef = useRef<number>(0);
  const [retypesetMessage, setRetypesetMessage] = useState<string | null>(null);
  const [retypesetError, setRetypesetError] = useState<string | null>(null);

  const [isLoadingDiagnostics, setIsLoadingDiagnostics] = useState<boolean>(true);
  const [diagnosticsError, setDiagnosticsError] = useState<string | null>(null);
  const notifiedCompletedJobsRef = useRef<Set<string>>(new Set());

  const updateCurrentJob = useCallback(
    (
      nextJob: Job | null,
      options?: { suppressCompletionToast?: boolean }
    ) => {
      const prevJob = currentJobRef.current;
      currentJobRef.current = nextJob;
      setCurrentJob(nextJob);
      if (!nextJob || options?.suppressCompletionToast) {
        return;
      }
      if (
        COMPLETED_JOB_STATES.has(nextJob.state) &&
        prevJob !== null &&
        prevJob.id === nextJob.id &&
        ACTIVE_JOB_STATES.has(prevJob.state) &&
        !notifiedCompletedJobsRef.current.has(nextJob.id)
      ) {
        notifiedCompletedJobsRef.current.add(nextJob.id);
        const completionDisplay = getCompletionDisplay(nextJob);
        pushToast(
          completionDisplay.tier === "plain"
            ? "翻訳が完了しました"
            : `翻訳が完了しました。${completionDisplay.fallbackCount}か所は原文のまま残しています`
        );
      }
    },
    [pushToast]
  );

  const [updateCheckResult, setUpdateCheckResult] = useState<SystemUpdateCheckResponse | null>(
    null
  );
  const [dismissedUpdateVersion, setDismissedUpdateVersion] = useState<string | null | undefined>(
    undefined
  );
  const startupUpdateCheckedRef = useRef<boolean>(false);
  const [isCheckingUpdate, setIsCheckingUpdate] = useState<boolean>(false);
  const [isApplyingUpdate, setIsApplyingUpdate] = useState<boolean>(false);
  const [updateApplyingMessage, setUpdateApplyingMessage] = useState<string | null>(null);
  const [updateError, setUpdateError] = useState<string | null>(null);
  const [updateLogPath, setUpdateLogPath] = useState<string | null>(null);
  const [updateElapsedSeconds, setUpdateElapsedSeconds] = useState<number>(0);
  const [updateReconnectTimedOut, setUpdateReconnectTimedOut] = useState<boolean>(false);
  const [updateReconnectNonce, setUpdateReconnectNonce] = useState<number>(0);

  const syncJobConfigWithOverview = useCallback((overview: ModelsOverviewResponse) => {
    const active = overview.active_model;
    if (active) {
      const cat = overview.catalog.find((c) => c.model_id === active.catalog_model_id);
      setJobConfig((prev) => ({
        ...prev,
        model_id: active.catalog_model_id,
        model_name: active.file_name || active.display_name || prev.model_name,
        model_sha256: active.measured_sha256 || null,
        quantization: active.quantization || prev.quantization,
        context_length: cat?.context_length_default ?? prev.context_length,
      }));
      return;
    }
    const defaultCat = overview.catalog.find((c) => c.is_default) ?? overview.catalog[0];
    if (defaultCat) {
      const stem = defaultCat.filename.toLowerCase().endsWith(".gguf")
        ? defaultCat.filename.slice(0, -5)
        : defaultCat.filename;
      setJobConfig((prev) => ({
        ...prev,
        model_id: prev.model_id ?? defaultCat.model_id,
        model_name: stem || prev.model_name,
        quantization: defaultCat.quantization || prev.quantization,
        context_length: defaultCat.context_length_default ?? prev.context_length,
      }));
    }
  }, []);

  const applyOverviewMetadata = useCallback(
    (overview: ModelsOverviewResponse, overviewSeq: number): boolean => {
      if (overviewSeq !== overviewRequestSeqRef.current) return false;
      setModelsOverview(overview);
      syncJobConfigWithOverview(overview);
      const runningDl = overview.downloads.find(
        (dl) => dl.status === "downloading" || dl.status === "verifying"
      );
      if (runningDl) {
        setActiveModelDownload(runningDl);
      }
      return true;
    },
    [syncJobConfigWithOverview]
  );

  const applyOverviewToSharedStore = useCallback(
    (
      overview: ModelsOverviewResponse,
      probeLlama: boolean,
      overviewSeq: number,
      probeSeq?: number
    ) => {
      applyOverviewMetadata(overview, overviewSeq);
      if (probeLlama) {
        if (probeSeq === undefined || probeSeq !== probeRequestSeqRef.current) return;
        const sm = overview.server_match ?? null;
        setConnectionState({
          probeState: "done",
          serverMatch: sm,
          loadedModelName:
            sm?.running_loaded_alias || sm?.running_identified_display_name || null,
          requestSeq: probeSeq,
        });
        return;
      }
      if (overviewSeq !== overviewRequestSeqRef.current) return;
      setConnectionState((prev) => {
        if (prev.probeState === "probing") {
          return prev;
        }
        if (!overview.active_model) {
          if (prev.probeState === "idle" && prev.serverMatch === null) {
            return prev;
          }
          return {
            probeState: "idle",
            serverMatch: null,
            loadedModelName: null,
            requestSeq: probeRequestSeqRef.current,
          };
        }
        if (overview.server_match) {
          const sm = overview.server_match;
          return {
            probeState: "done",
            serverMatch: sm,
            loadedModelName:
              sm.running_loaded_alias || sm.running_identified_display_name || null,
            requestSeq: probeRequestSeqRef.current,
          };
        }
        const activeChanged =
          Boolean(prev.serverMatch?.active_registration_id) &&
          prev.serverMatch?.active_registration_id !== overview.active_model_id;
        if (activeChanged) {
          return {
            probeState: "idle",
            serverMatch: null,
            loadedModelName: null,
            requestSeq: probeRequestSeqRef.current,
          };
        }
        return prev;
      });
    },
    [applyOverviewMetadata]
  );

  const refreshModelsOverview = useCallback(
    async (
      probeLlama: boolean = false,
      opts?: {
        silent?: boolean;
        markProbed?: boolean;
        overviewSeq?: number;
        probeSeq?: number;
      }
    ) => {
      const silent = opts?.silent ?? false;
      const markProbed = opts?.markProbed ?? probeLlama;
      const overviewSeq = opts?.overviewSeq ?? ++overviewRequestSeqRef.current;
      const probeSeq = probeLlama
        ? (opts?.probeSeq ?? ++probeRequestSeqRef.current)
        : undefined;
      if (!silent) {
        setIsLoadingModels(true);
        setModelsError(null);
      }
      if (probeLlama && probeSeq !== undefined) {
        setConnectionState((prev) => ({
          ...prev,
          probeState: "probing",
          requestSeq: probeSeq,
        }));
      }
      try {
        const overview = await fetchModelsOverview(probeLlama);
        applyOverviewToSharedStore(overview, probeLlama, overviewSeq, probeSeq);
        if (markProbed && probeSeq === probeRequestSeqRef.current) {
          setHasProbedLlama(true);
        }
      } catch (err) {
        if (probeLlama && probeSeq === probeRequestSeqRef.current) {
          setConnectionState({
            probeState: "failed",
            serverMatch: null,
            loadedModelName: null,
            requestSeq: probeSeq,
          });
        }
        if (!silent && overviewSeq === overviewRequestSeqRef.current) {
          setModelsError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (!silent) {
          setIsLoadingModels(false);
        }
      }
    },
    [applyOverviewToSharedStore]
  );

  useEffect(() => {
    if (initialAutoProbeEvaluatedRef.current || !modelsOverview) {
      return;
    }
    initialAutoProbeEvaluatedRef.current = true;
    const hasRunningJob =
      Boolean(modelsOverview.has_active_translation_job) ||
      Boolean(currentJob && ACTIVE_JOB_STATES.has(currentJob.state));
    if (
      modelsOverview.active_model &&
      jobConfig.use_mock_translator === false &&
      !hasRunningJob
    ) {
      void refreshModelsOverview(true, { silent: true, markProbed: false });
    }
  }, [
    modelsOverview,
    jobConfig.use_mock_translator,
    currentJob,
    refreshModelsOverview,
  ]);

  const loadInitialSessionAndData = useCallback(async () => {
    setIsLoadingDiagnostics(true);
    setDiagnosticsError(null);
    setIsLoadingModels(true);
    setModelsError(null);
    try {
      await ensureSessionToken();
      const [gls, diag] = await Promise.all([
        fetchGlossaries(),
        fetchSystemDiagnostics(false),
      ]);
      setGlossaries(gls);
      setDiagnostics(diag);
      void refreshModelsOverview(false);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setDiagnosticsError(msg);
      setModelsError(msg);
      setIsLoadingModels(false);
    } finally {
      setIsLoadingDiagnostics(false);
    }
  }, [refreshModelsOverview]);

  useEffect(() => {
    void loadInitialSessionAndData();
  }, [loadInitialSessionAndData]);

  // Silent startup check for available updates (swallow errors; never touch updateError/isCheckingUpdate)
  useEffect(() => {
    if (startupUpdateCheckedRef.current) return;
    startupUpdateCheckedRef.current = true;
    void (async () => {
      try {
        const res = await checkSystemUpdate();
        if (res && typeof res === "object") {
          setUpdateCheckResult(res);
        }
      } catch {
        // Swallow all errors so offline startup is unaffected
      }
    })();
  }, []);

  // Poll model download status while downloading or verifying
  useEffect(() => {
    if (
      !activeModelDownload ||
      (activeModelDownload.status !== "downloading" &&
        activeModelDownload.status !== "verifying")
    ) {
      return;
    }

    const timer = window.setInterval(async () => {
      try {
        const updated = await fetchModelDownload(activeModelDownload.download_id);
        setActiveModelDownload(updated);
        if (
          updated.status === "completed" ||
          updated.status === "canceled" ||
          updated.status === "failed"
        ) {
          await refreshModelsOverview(false);
          try {
            const diag = await fetchSystemDiagnostics(false);
            setDiagnostics(diag);
          } catch {
            // ignore diagnostics refresh failure on background download finish
          }
        }
      } catch {
        // ignore transient poll error
      }
    }, 600);

    return () => window.clearInterval(timer);
  }, [activeModelDownload?.download_id, activeModelDownload?.status, refreshModelsOverview]);

  const maybeRefreshModelsAfterRealJob = useCallback(
    (job: Job | null | undefined) => {
      if (
        job &&
        (job.state === "completed" || job.state === "completed_with_warnings") &&
        !job.is_mock_run
      ) {
        void refreshModelsOverview(false);
      }
    },
    [refreshModelsOverview]
  );

  const fetchJobDetails = useCallback(async (jobId: string, docId: string) => {
    const [job, blks, iss, arts, doc, splits] = await Promise.all([
      fetchJob(jobId),
      fetchDocumentBlocks(docId),
      fetchJobIssues(jobId),
      fetchJobArtifacts(jobId),
      fetchDocument(docId),
      fetchBlockSplits(docId),
    ]);
    return { job, blks, iss, arts, doc, splits };
  }, []);

  const applyJobDetails = useCallback(
    async (
      jobId: string,
      details: {
        job: Job;
        blks: Block[];
        iss: ValidationIssue[];
        arts: ExportArtifact[];
        doc: Document;
        splits: Awaited<ReturnType<typeof fetchBlockSplits>>;
      },
      options?: {
        shouldApply?: () => boolean;
        forceReloadMonoPdf?: boolean;
        suppressCompletionToast?: boolean;
      }
    ): Promise<Job | null> => {
      if (options?.shouldApply && !options.shouldApply()) {
        return null;
      }
      const { job, blks, iss, arts, doc, splits } = details;
      let monoPdfData: Uint8Array | null = null;
      let monoPdfKey: string | null = null;
      const monoArt = arts.find(
        (a) => a.artifact_type === "mono_ja_pdf" && a.is_finalized
      );
      if (monoArt) {
        const pdfKey = `${jobId}:${monoArt.sha256_hash}`;
        if (options?.forceReloadMonoPdf || loadedMonoPdfKeyRef.current !== pdfKey) {
          try {
            const pdfRes = await fetchArtifactPdfBytes(jobId, "mono_ja_pdf");
            monoPdfData = pdfRes.data;
            monoPdfKey = pdfKey;
          } catch {
            // ignore if preview bytes unavailable
          }
        }
      }
      if (options?.shouldApply && !options.shouldApply()) {
        return null;
      }
      updateCurrentJob(job, {
        suppressCompletionToast: options?.suppressCompletionToast,
      });
      setBlocks(blks);
      setIssues(iss);
      setArtifacts(arts);
      setCurrentDocument(doc);
      setBlockSplits(splits);
      if (monoPdfData !== null && monoPdfKey !== null) {
        setTranslatedPdfBytes(monoPdfData);
        loadedMonoPdfKeyRef.current = monoPdfKey;
      } else if (options?.forceReloadMonoPdf) {
        setTranslatedPdfBytes(null);
        loadedMonoPdfKeyRef.current = null;
      }
      return job;
    },
    [updateCurrentJob]
  );

  const refreshJobDetails = useCallback(
    async (
      jobId: string,
      docId: string,
      options?: { suppressCompletionToast?: boolean }
    ): Promise<Job | null> => {
      const seq = ++jobDetailsSeqRef.current;
      setIsLoadingArtifacts(true);
      try {
        const details = await fetchJobDetails(jobId, docId);
        return await applyJobDetails(jobId, details, {
          shouldApply: () => seq === jobDetailsSeqRef.current,
          suppressCompletionToast: options?.suppressCompletionToast,
        });
      } finally {
        if (seq === jobDetailsSeqRef.current) {
          setIsLoadingArtifacts(false);
        }
      }
    },
    [fetchJobDetails, applyJobDetails]
  );

  const openJob = useCallback(
    async (
      jobId: string,
      documentId: string,
      opts?: { abortIfUserActed?: boolean }
    ) => {
      const canApply = () =>
        !(opts?.abortIfUserActed && userActedRef.current);
      if (!canApply()) return;

      setIsOpeningLastJob(true);
      setLastJobCardError(null);
      if (!opts?.abortIfUserActed) {
        loadedMonoPdfKeyRef.current = null;
        setTranslatedPdfBytes(null);
        pollFailureCountRef.current = 0;
        setIsPollDisconnected(false);
        setLastPollUpdatedAtMs(null);
        setJobActionError(null);
      }
      try {
        const details = await fetchJobDetails(jobId, documentId);
        if (!canApply()) return;

        let originalBytes: Uint8Array | null = null;
        try {
          const pdfRes = await fetchDocumentPdfBytes(documentId);
          originalBytes = pdfRes.data;
        } catch {
          originalBytes = null;
        }
        if (!canApply()) return;

        const applied = await applyJobDetails(jobId, details, {
          shouldApply: canApply,
          forceReloadMonoPdf: true,
          suppressCompletionToast: true,
        });
        if (!applied || !canApply()) return;

        pollFailureCountRef.current = 0;
        setIsPollDisconnected(false);
        setLastPollUpdatedAtMs(null);
        setJobActionError(null);
        setOriginalPdfBytes(originalBytes);
        writeLastJobRef({ jobId, documentId, dismissed: false });
        setLastJobCandidate(null);
        if (!canApply()) return;
        setActiveScreen("screen3");
      } catch (err) {
        if (!canApply()) return;
        if (err instanceof ApiHttpError && err.status === 404) {
          clearLastJobRef();
          setLastJobCardError(
            "前回のジョブが見つかりません（削除された可能性があります）。"
          );
        } else {
          setLastJobCardError(
            "前回のジョブを開けませんでした。サーバーの起動状態を確認してから再度お試しください。"
          );
        }
        throw err;
      } finally {
        setIsOpeningLastJob(false);
      }
    },
    [fetchJobDetails, applyJobDetails]
  );

  // Restore active job or surface last job card on startup (runs once after mount)
  useEffect(() => {
    if (restoreStartedRef.current) return;
    restoreStartedRef.current = true;
    void (async () => {
      try {
        await ensureSessionToken();
        if (userActedRef.current) return;

        const ACTIVE_RESTORE_STATES = new Set<JobState>([
          "created",
          "preflight",
          "parsing",
          "translating",
          "validating",
          "typesetting",
        ]);
        const COMPLETED_STATES = new Set<JobState>([
          "completed",
          "completed_with_warnings",
        ]);
        const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

        const ref = readLastJobRef();
        let jobId: string;
        let documentId: string;
        let state: JobState;
        let progressPercent: number;
        let updatedAt: string;
        let recoveredFromState: string | null;
        let documentFilename: string | null = null;
        let dismissed = false;

        if (ref) {
          let job: Job;
          try {
            job = await fetchJob(ref.jobId);
          } catch (err) {
            if (err instanceof ApiHttpError && err.status === 404) {
              clearLastJobRef();
            }
            return;
          }
          if (userActedRef.current) return;
          jobId = job.id;
          documentId = job.document_id;
          state = job.state;
          progressPercent = job.progress_percent ?? 0;
          updatedAt = job.updated_at;
          recoveredFromState = job.recovered_from_state ?? null;
          dismissed = ref.dismissed;
        } else {
          const list = await fetchRecentJobs({ limit: 1 });
          if (userActedRef.current) return;
          if (!Array.isArray(list) || !list[0] || typeof list[0].id !== "string") {
            return;
          }
          const summary = list[0];
          writeLastJobRef({
            jobId: summary.id,
            documentId: summary.document_id,
            dismissed: false,
          });
          jobId = summary.id;
          documentId = summary.document_id;
          state = summary.state;
          progressPercent = summary.progress_percent;
          updatedAt = summary.updated_at;
          recoveredFromState = summary.recovered_from_state ?? null;
          documentFilename = summary.document_filename ?? null;
        }

        if (userActedRef.current) return;

        if (ACTIVE_RESTORE_STATES.has(state)) {
          await openJob(jobId, documentId, { abortIfUserActed: true });
          return;
        }

        if (dismissed) return;

        if (COMPLETED_STATES.has(state)) {
          const updatedMs = Date.parse(updatedAt);
          if (!Number.isFinite(updatedMs) || Date.now() - updatedMs > SEVEN_DAYS_MS) {
            return;
          }
        } else if (
          state !== "interrupted" &&
          state !== "canceled" &&
          state !== "failed" &&
          state !== "awaiting_review"
        ) {
          return;
        }

        if (ref) {
          try {
            const doc = await fetchDocument(documentId);
            if (userActedRef.current) return;
            documentFilename = doc.original_filename;
          } catch (err) {
            if (err instanceof ApiHttpError && err.status === 404) {
              clearLastJobRef();
            }
            return;
          }
        }

        if (userActedRef.current) return;
        setLastJobCandidate({
          jobId,
          documentId,
          documentFilename,
          state,
          progressPercent,
          updatedAt,
          recoveredFromState,
        });
      } catch {
        // Swallow unexpected errors so normal startup is never blocked
      }
    })();
  }, [openJob]);

  // Poll while currentJob is in an active running state (lightweight job status every 800ms)
  useEffect(() => {
    if (!currentJob || !currentDocument) {
      pollFailureCountRef.current = 0;
      setIsPollDisconnected(false);
      return;
    }
    const activeStates = new Set([
      "created",
      "preflight",
      "parsing",
      "translating",
      "validating",
      "typesetting",
    ]);
    if (!activeStates.has(currentJob.state)) {
      pollFailureCountRef.current = 0;
      setIsPollDisconnected(false);
      return;
    }

    let tickCount = 0;
    let cancelled = false;
    let activeController: AbortController | null = null;
    const prevState = currentJob.state;
    const timer = window.setInterval(async () => {
      if (pollInFlightRef.current) return;
      pollInFlightRef.current = true;
      tickCount += 1;
      const controller = new AbortController();
      activeController = controller;
      const timeoutId = window.setTimeout(() => {
        controller.abort(
          new DOMException("Polling request timed out", "TimeoutError")
        );
      }, 5000);
      try {
        const updatedJob = await fetchJob(currentJob.id, {
          signal: controller.signal,
        });
        if (cancelled) return;
        pollFailureCountRef.current = 0;
        setIsPollDisconnected(false);
        setLastPollUpdatedAtMs(Date.now());
        const stateChanged = updatedJob.state !== prevState;
        const leftRunning = !activeStates.has(updatedJob.state);
        const shouldRefresh = stateChanged || leftRunning || tickCount % 6 === 0;
        if (shouldRefresh) {
          setIsLoadingArtifacts(true);
        }
        updateCurrentJob(updatedJob);
        if (shouldRefresh) {
          const refreshed = await refreshJobDetails(currentJob.id, currentDocument.id);
          if (cancelled) return;
          maybeRefreshModelsAfterRealJob(refreshed);
        }
      } catch {
        if (cancelled) return;
        pollFailureCountRef.current += 1;
        if (pollFailureCountRef.current > 5) {
          setIsPollDisconnected(true);
        }
      } finally {
        window.clearTimeout(timeoutId);
        if (activeController === controller) {
          activeController = null;
        }
        if (!cancelled) {
          pollInFlightRef.current = false;
        }
      }
    }, 800);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
      activeController?.abort();
      pollInFlightRef.current = false;
    };
  }, [
    currentJob?.id,
    currentJob?.state,
    currentDocument?.id,
    refreshJobDetails,
    maybeRefreshModelsAfterRealJob,
    updateCurrentJob,
  ]);

  // Keep browser tab title synced with job progress even when viewing other screens
  useEffect(() => {
    document.title = formatDocumentTitle(currentJob);
  }, [
    currentJob?.id,
    currentJob?.state,
    currentJob?.progress_percent,
    currentJob?.processed_blocks,
    currentJob?.total_blocks,
  ]);

  useEffect(() => {
    return () => {
      document.title = DEFAULT_DOCUMENT_TITLE;
    };
  }, []);

  // Scroll window to top immediately on screen transitions without moving focus.
  useEffect(() => {
    if (prevActiveScreenRef.current === activeScreen) return;
    prevActiveScreenRef.current = activeScreen;
    if (typeof window.scrollTo !== "function") return;
    window.scrollTo({ top: 0, left: 0, behavior: "instant" });
  }, [activeScreen]);

  const syncScreen2Data = useCallback(
    async (docId: string, options?: { forceDiscardUnsaved?: boolean }) => {
      if (isScreen2DirtyRef.current && !options?.forceDiscardUnsaved) {
        setScreen2UnsavedSyncBlocked(true);
        return;
      }
      if (options?.forceDiscardUnsaved) {
        isScreen2DirtyRef.current = false;
        setIsScreen2Dirty(false);
        setScreen2UnsavedSyncBlocked(false);
      }
      const reqSeq = ++screen2SyncSeqRef.current;
      setScreen2SyncStatus("loading");
      setScreen2SyncError(null);
      setScreen2UnsavedSyncBlocked(false);
      try {
        const [latestDoc, latestBlocks, latestSplits, latestRegs] = await Promise.all([
          fetchDocument(docId),
          fetchDocumentBlocks(docId),
          fetchBlockSplits(docId),
          fetchProtectionRegions(docId),
        ]);
        if (reqSeq !== screen2SyncSeqRef.current) return;
        setCurrentDocument(latestDoc);
        setBlocks(latestBlocks);
        setBlockSplits(latestSplits);
        setProtectionRegions(latestRegs);
        setScreen2SyncStatus("synced");
        setScreen2SyncError(null);
      } catch (err) {
        if (reqSeq !== screen2SyncSeqRef.current) return;
        setScreen2SyncStatus("error");
        setScreen2SyncError(err instanceof Error ? err.message : String(err));
      }
    },
    []
  );

  const handleNavigate = (targetScreen: ScreenId) => {
    if (activeScreen === "screen3" && isScreen3Dirty && targetScreen !== "screen3") {
      setPendingUnsavedSource("screen3");
      setPendingNavScreen(targetScreen);
      return;
    }
    if (activeScreen === "screen2" && isScreen2Dirty && targetScreen !== "screen2") {
      setPendingUnsavedSource("screen2");
      setPendingNavScreen(targetScreen);
      return;
    }
    if (targetScreen === "screen2") {
      setActiveScreen("screen2");
      if (currentDocument) {
        void syncScreen2Data(currentDocument.id);
      }
      return;
    }
    setActiveScreen(targetScreen);
  };

  // --- Screen 1 Handlers ---
  const handleUploadFile = async (file: File) => {
    userActedRef.current = true;
    setLastJobCandidate(null);
    setLastJobCardError(null);
    setIsUploading(true);
    setUploadError(null);
    setJobStartError(null);
    try {
      const doc = await uploadPdfDocument(file);
      jobDetailsSeqRef.current += 1;
      setIsLoadingArtifacts(false);
      setCurrentDocument(doc);
      updateCurrentJob(null);
      pollFailureCountRef.current = 0;
      setIsPollDisconnected(false);
      setLastPollUpdatedAtMs(null);
      setJobActionError(null);
      loadedMonoPdfKeyRef.current = null;
      setTranslatedPdfBytes(null);
      setIssues([]);
      setArtifacts([]);
      setIsScreen2Dirty(false);
      isScreen2DirtyRef.current = false;
      setScreen2UnsavedSyncBlocked(false);
      setScreen2SyncStatus("synced");
      setScreen2SyncError(null);

      // Fetch authenticated PDF bytes & pre-parse blocks if extractable
      const pdfRes = await fetchDocumentPdfBytes(doc.id);
      setOriginalPdfBytes(pdfRes.data);

      if (
        !doc.is_corrupted &&
        !doc.is_encrypted &&
        !doc.is_scanned_pdf &&
        doc.extractable_Sync_status === "ok"
      ) {
        const [parsed, regs, splits, refreshedDoc] = await Promise.all([
          parseDocumentBlocks(doc.id, jobConfig),
          fetchProtectionRegions(doc.id),
          fetchBlockSplits(doc.id),
          fetchDocument(doc.id),
        ]);
        setBlocks(parsed);
        setProtectionRegions(regs);
        setBlockSplits(splits);
        setCurrentDocument(refreshedDoc);
      } else {
        setBlocks([]);
        setProtectionRegions([]);
        setBlockSplits([]);
      }
      pushToast("PDFを登録しました");
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setIsUploading(false);
    }
  };

  const handleStartTranslationJob = async (options?: {
    allowPendingSplits?: boolean;
  }) => {
    userActedRef.current = true;
    if (!currentDocument || startJobLockRef.current) return;
    startJobLockRef.current = true;
    setIsStartingJob(true);
    setJobStartError(null);
    setJobActionError(null);
    setRetypesetMessage(null);
    setRetypesetError(null);
    try {
      const activeModel = modelsOverview?.active_model;
      const baseConfig: TranslationJobConfig = activeModel
        ? {
            ...jobConfig,
            model_id: activeModel.catalog_model_id,
            model_name: activeModel.file_name || activeModel.display_name || jobConfig.model_name,
            model_sha256: activeModel.measured_sha256 || jobConfig.model_sha256 || null,
          }
        : jobConfig;
      const effectiveConfig: TranslationJobConfig = options?.allowPendingSplits
        ? { ...baseConfig, allow_pending_splits: true }
        : baseConfig;
      const job = await startTranslationJob(
        currentDocument.id,
        effectiveConfig,
        runJobsInBackground
      );
      loadedMonoPdfKeyRef.current = null;
      pollFailureCountRef.current = 0;
      setIsPollDisconnected(false);
      setLastPollUpdatedAtMs(Date.now());
      setArtifacts([]);
      setIsLoadingArtifacts(true);
      updateCurrentJob(job);
      writeLastJobRef({
        jobId: job.id,
        documentId: currentDocument.id,
        dismissed: false,
      });
      setLastJobCandidate(null);
      const refreshedJob = await refreshJobDetails(job.id, currentDocument.id);
      maybeRefreshModelsAfterRealJob(refreshedJob);
      setActiveScreen("screen3");
    } catch (err) {
      setJobStartError(err instanceof Error ? err.message : String(err));
    } finally {
      startJobLockRef.current = false;
      setIsStartingJob(false);
    }
  };

  const formatProtectionError = (err: unknown): string => {
    if (err instanceof ApiHttpError && err.status === 409) {
      return `他処理との競合または状態更新により実行できませんでした（${err.detail}）。最新状態を再取得してからお試しください。`;
    }
    return err instanceof Error ? err.message : String(err);
  };

  // --- Screen 2 Handlers ---
  const handleReparseBlocks = async () => {
    if (!currentDocument) return;
    setIsParsingBlocks(true);
    setProtectionSaveStatus("saving");
    try {
      const [parsed, updatedDoc, splits] = await Promise.all([
        parseDocumentBlocks(currentDocument.id, jobConfig),
        fetchDocument(currentDocument.id),
        fetchBlockSplits(currentDocument.id),
      ]);
      setBlocks(parsed);
      setCurrentDocument(updatedDoc);
      setBlockSplits(splits);
      setProtectionSaveStatus("saved");
      setProtectionSaveMessage(
        `保護領域と分割指定を反映して全 ${parsed.length} ブロックを再解析しました。`
      );
    } catch (err) {
      setProtectionSaveStatus("error");
      setProtectionSaveMessage(formatProtectionError(err));
    } finally {
      setIsParsingBlocks(false);
    }
  };

  const handleSetBlockOverride = async (
    blockId: string,
    override: "force_translate" | "force_protect" | null
  ) => {
    if (!currentDocument) return;
    setProtectionSaveStatus("saving");
    try {
      await updateBlockProtection(currentDocument.id, blockId, override);
      const [blks, updatedDoc] = await Promise.all([
        fetchDocumentBlocks(currentDocument.id),
        fetchDocument(currentDocument.id),
      ]);
      setBlocks(blks);
      setCurrentDocument(updatedDoc);
      setProtectionSaveStatus("saved");
      setProtectionSaveMessage("ブロックの翻訳／非翻訳指定を更新しました。");
    } catch (err) {
      setProtectionSaveStatus("error");
      setProtectionSaveMessage(formatProtectionError(err));
    }
  };

  const handleReapplyAutoProtection = async () => {
    if (!currentDocument) return;
    setProtectionSaveStatus("saving");
    try {
      await reapplyAutoProtection(currentDocument.id, true, false);
      const [blks, updatedDoc] = await Promise.all([
        fetchDocumentBlocks(currentDocument.id),
        fetchDocument(currentDocument.id),
      ]);
      setBlocks(blks);
      setCurrentDocument(updatedDoc);
      setProtectionSaveStatus("saved");
      setProtectionSaveMessage(
        "初期非翻訳判定を再適用しました（完了済みジョブの成果物は変更していません）。"
      );
    } catch (err) {
      setProtectionSaveStatus("error");
      setProtectionSaveMessage(formatProtectionError(err));
    }
  };

  const handleAddProtectionRegion = async (payload: {
    page_index: number;
    bbox: BBox4;
    mode: ProtectionMode;
    note?: string | null;
  }) => {
    if (!currentDocument) return;
    setProtectionSaveStatus("saving");
    try {
      await createProtectionRegion(currentDocument.id, payload);
      const [regs, parsed, updatedDoc, splits] = await Promise.all([
        fetchProtectionRegions(currentDocument.id),
        parseDocumentBlocks(currentDocument.id, jobConfig),
        fetchDocument(currentDocument.id),
        fetchBlockSplits(currentDocument.id),
      ]);
      setProtectionRegions(regs);
      setBlocks(parsed);
      setCurrentDocument(updatedDoc);
      setBlockSplits(splits);
      setProtectionSaveStatus("saved");
    } catch (err) {
      setProtectionSaveStatus("error");
      setProtectionSaveMessage(formatProtectionError(err));
    }
  };

  const handleDeleteProtectionRegion = async (regionId: string) => {
    if (!currentDocument) return;
    setProtectionSaveStatus("saving");
    try {
      await deleteProtectionRegion(currentDocument.id, regionId);
      const [regs, parsed, updatedDoc, splits] = await Promise.all([
        fetchProtectionRegions(currentDocument.id),
        parseDocumentBlocks(currentDocument.id, jobConfig),
        fetchDocument(currentDocument.id),
        fetchBlockSplits(currentDocument.id),
      ]);
      setProtectionRegions(regs);
      setBlocks(parsed);
      setCurrentDocument(updatedDoc);
      setBlockSplits(splits);
      setProtectionSaveStatus("saved");
      setProtectionSaveMessage("手動保護領域を削除し、ブロック保護判定を更新しました。");
    } catch (err) {
      setProtectionSaveStatus("error");
      setProtectionSaveMessage(formatProtectionError(err));
    }
  };

  const handlePreviewBlockSplit = async (payload: {
    page_index: number;
    requested_bbox: BBox4;
    include_equation_number: boolean;
  }): Promise<BlockSplitPreviewResult> => {
    if (!currentDocument) {
      throw new Error("Document not loaded");
    }
    return previewBlockSplit(currentDocument.id, payload);
  };

  const handleCreateBlockSplit = async (payload: {
    page_index: number;
    requested_bbox: BBox4;
    include_equation_number: boolean;
    note?: string | null;
    expected_protection_revision?: number | null;
    expected_parse_revision?: number | null;
    expected_parent_signature?: string | null;
  }) => {
    if (!currentDocument) return;
    setProtectionSaveStatus("saving");
    try {
      const res = await createBlockSplit(currentDocument.id, payload);
      setBlocks(res.blocks);
      setBlockSplits(res.splits);
      setCurrentDocument(res.document);
      setProtectionSaveStatus("saved");
      setProtectionSaveMessage(
        "選択範囲を数式（原文保護）と本文へ分割・保存しました。変更があった本文ブロックには再翻訳が必要です。"
      );
      return res;
    } catch (err) {
      setProtectionSaveStatus("error");
      setProtectionSaveMessage(formatProtectionError(err));
      throw err;
    }
  };

  const handleDeleteBlockSplit = async (splitId: string) => {
    if (!currentDocument) return;
    setProtectionSaveStatus("saving");
    try {
      const res = await deleteBlockSplit(currentDocument.id, splitId);
      setBlocks(res.blocks);
      setBlockSplits(res.splits);
      setCurrentDocument(res.document);
      setProtectionSaveStatus("saved");
      setProtectionSaveMessage(
        "分割指定を削除し、元の親ブロック構成へ復元しました（他の手動保護領域は維持されています）。"
      );
    } catch (err) {
      setProtectionSaveStatus("error");
      setProtectionSaveMessage(formatProtectionError(err));
    }
  };

  // --- Screen 3 Handlers ---
  const handleCancelJob = async () => {
    if (!currentJob || !currentDocument || cancelJobLockRef.current) return;
    cancelJobLockRef.current = true;
    setIsCancelingJob(true);
    setJobActionError(null);
    try {
      const updated = await cancelTranslationJob(currentJob.id);
      setIsLoadingArtifacts(true);
      updateCurrentJob(updated);
      setLastPollUpdatedAtMs(Date.now());
      await refreshJobDetails(currentJob.id, currentDocument.id);
    } catch (err) {
      setJobActionError(
        formatJobActionError("cancel", err, getExpectedJobModelLabel(currentJob))
      );
    } finally {
      cancelJobLockRef.current = false;
      setIsCancelingJob(false);
    }
  };

  const handleResumeJob = async () => {
    if (!currentJob || !currentDocument || resumeJobLockRef.current) return;
    resumeJobLockRef.current = true;
    setIsResumingJob(true);
    setJobActionError(null);
    try {
      const resumed = await resumeTranslationJob(
        currentJob.id,
        runJobsInBackground
      );
      pollFailureCountRef.current = 0;
      setIsPollDisconnected(false);
      setLastPollUpdatedAtMs(Date.now());
      setIsLoadingArtifacts(true);
      updateCurrentJob(resumed);
      writeLastJobRef({
        jobId: resumed.id,
        documentId: currentDocument.id,
        dismissed: false,
      });
      setLastJobCandidate(null);
      const refreshedJob = await refreshJobDetails(currentJob.id, currentDocument.id);
      maybeRefreshModelsAfterRealJob(refreshedJob);
    } catch (err) {
      setJobActionError(
        formatJobActionError("resume", err, getExpectedJobModelLabel(currentJob))
      );
    } finally {
      resumeJobLockRef.current = false;
      setIsResumingJob(false);
    }
  };

  const handleSaveManualEdit = async (
    blockId: string,
    manualText: string | null,
    expectedEditRevision?: number
  ): Promise<Block> => {
    if (!currentDocument) {
      throw new Error("Document not loaded");
    }
    const updatedBlock = await saveBlockManualEdit(
      currentDocument.id,
      blockId,
      manualText,
      expectedEditRevision
    );
    const updatedDoc = await fetchDocument(currentDocument.id);
    setCurrentDocument(updatedDoc);
    setBlocks((prev) =>
      prev.map((b) => (b.id === updatedBlock.id ? updatedBlock : b))
    );
    pushToast("手動修正を保存しました");
    return updatedBlock;
  };

  const handleRetranslateBlock = async (blockId: string) => {
    if (!currentJob || !currentDocument || retranslateLockRef.current) return;
    retranslateLockRef.current = true;
    setIsRetranslatingBlock(true);
    setJobActionError(null);
    try {
      const job = await retranslateSpecificBlocks(currentJob.id, [blockId]);
      loadedMonoPdfKeyRef.current = null;
      pollFailureCountRef.current = 0;
      setIsPollDisconnected(false);
      setLastPollUpdatedAtMs(Date.now());
      setIsLoadingArtifacts(true);
      updateCurrentJob(job);
      writeLastJobRef({
        jobId: job.id,
        documentId: currentDocument.id,
        dismissed: false,
      });
      setLastJobCandidate(null);
      const refreshedJob = await refreshJobDetails(job.id, currentDocument.id);
      maybeRefreshModelsAfterRealJob(refreshedJob);
    } catch (err) {
      setJobActionError(
        formatJobActionError("retranslate", err, getExpectedJobModelLabel(currentJob))
      );
    } finally {
      retranslateLockRef.current = false;
      setIsRetranslatingBlock(false);
    }
  };

  const handleRetypesetJob = async (allowValidationWarnings: boolean): Promise<boolean> => {
    if (!currentJob || !currentDocument || retypesetLockRef.current) return false;
    retypesetLockRef.current = true;
    setIsRetypesetting(true);
    setRetypesetMessage(null);
    setRetypesetError(null);
    try {
      const res = await retypesetJob(currentJob.id, {
        expected_edit_revision: currentDocument.edit_revision,
        allow_validation_warnings: allowValidationWarnings,
      });
      updateCurrentJob(res.job, { suppressCompletionToast: true });
      setArtifacts(res.artifacts);
      setIssues(res.issues);
      await refreshJobDetails(currentJob.id, currentDocument.id, {
        suppressCompletionToast: true,
      });
      setRetypesetMessage(
        `LLM再呼び出しなし（LLM呼び出し ${res.llm_calls_made} 回）でPDF再組版が完了しました (retypeset_revision=${res.job.retypeset_revision}, based_on_edit_revision=${res.job.based_on_edit_revision})${
          res.requires_reparse_or_retranslate
            ? " ※保護領域解除により未翻訳となったブロックは原文保持されています。"
            : "。"
        }`
      );
      pushToast("PDFの再組版が完了しました");
      return true;
    } catch (err) {
      setRetypesetError(err instanceof Error ? err.message : String(err));
      return false;
    } finally {
      retypesetLockRef.current = false;
      setIsRetypesetting(false);
    }
  };

  const handleDownloadArtifact = async (
    artifactType: ArtifactType,
    fallbackName: string,
    options?: { chooseLocation?: boolean }
  ): Promise<ArtifactSaveResult | void> => {
    if (!currentJob) return;
    if (options?.chooseLocation === false) {
      const dl = await downloadArtifactFile(currentJob.id, artifactType, fallbackName);
      pushToast("成果物をダウンロードしました");
      return {
        canceled: false,
        filename: dl.filename,
        savedPath: null,
        byteSize: dl.byteSize,
        method: "blob_download",
        revokedUrl: dl.revokedUrl,
      };
    }
    const saved = await saveArtifactWithPicker(currentJob.id, artifactType, fallbackName);
    if (!saved.canceled) {
      pushToast("成果物を保存しました");
    }
    return saved;
  };

  // --- Screen 4 & Model Management Handlers ---
  const handleRefreshDiagnostics = async (probeLlama: boolean): Promise<boolean> => {
    const overviewSeq = ++overviewRequestSeqRef.current;
    const probeSeq = probeLlama ? ++probeRequestSeqRef.current : undefined;
    setIsLoadingDiagnostics(true);
    setDiagnosticsError(null);
    if (probeLlama && probeSeq !== undefined) {
      setConnectionState((prev) => ({
        ...prev,
        probeState: "probing",
        requestSeq: probeSeq,
      }));
    }
    try {
      // Only fetchSystemDiagnostics probes llama when probeLlama=true; overview refreshes metadata without double-probing.
      const [diagResult, overviewResult] = await Promise.allSettled([
        fetchSystemDiagnostics(probeLlama),
        fetchModelsOverview(false),
      ]);

      if (overviewResult.status === "fulfilled") {
        if (probeLlama) {
          applyOverviewMetadata(overviewResult.value, overviewSeq);
        } else {
          applyOverviewToSharedStore(overviewResult.value, false, overviewSeq);
        }
      }

      if (probeLlama && probeSeq !== undefined && probeSeq !== probeRequestSeqRef.current) {
        return false;
      }

      if (diagResult.status === "rejected") {
        const err = diagResult.reason;
        setDiagnosticsError(err instanceof Error ? err.message : String(err));
        if (probeLlama && probeSeq !== undefined) {
          setConnectionState({
            probeState: "failed",
            serverMatch: null,
            loadedModelName: null,
            requestSeq: probeSeq,
          });
        }
        return false;
      }

      const diag = diagResult.value;
      setDiagnostics(diag);
      if (!probeLlama) {
        return true;
      }

      setHasProbedLlama(true);
      const derivedMatch = buildServerMatchFromDiagnostics(diag);
      if (!derivedMatch) {
        setConnectionState({
          probeState: "failed",
          serverMatch: null,
          loadedModelName: null,
          requestSeq: probeSeq ?? probeRequestSeqRef.current,
        });
        return false;
      }

      setConnectionState({
        probeState: "done",
        serverMatch: derivedMatch,
        loadedModelName:
          diag.loaded_model_name ?? derivedMatch.running_loaded_alias ?? null,
        requestSeq: probeSeq ?? probeRequestSeqRef.current,
      });

      const connected = isServerMatchConnected(diag, derivedMatch);
      if (connected) {
        pushToast("推論サーバーの接続を確認しました");
      }
      return connected;
    } finally {
      setIsLoadingDiagnostics(false);
    }
  };

  const handleRefreshModels = async (probeLlama: boolean): Promise<void> => {
    const overviewSeq = ++overviewRequestSeqRef.current;
    const probeSeq = probeLlama ? ++probeRequestSeqRef.current : undefined;
    await refreshModelsOverview(probeLlama, { overviewSeq, probeSeq });
    try {
      // Avoid double-probing llama: refreshModelsOverview(true) already probed when probeLlama=true.
      const diag = await fetchSystemDiagnostics(false);
      if (probeLlama && probeSeq !== probeRequestSeqRef.current) return;
      setDiagnostics(diag);
      setDiagnosticsError(null);
      if (probeLlama) {
        setHasProbedLlama(true);
        if (diag.loaded_model_name) {
          setConnectionState((prev) => ({
            ...prev,
            loadedModelName:
              prev.loadedModelName || diag.loaded_model_name || null,
          }));
        }
      }
    } catch (err) {
      if (probeLlama && probeSeq !== probeRequestSeqRef.current) return;
      setDiagnosticsError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleBrowseLocalModelFile = async (): Promise<string | null> => {
    const res = await browseLocalModelFile();
    return res.canceled ? null : res.file_path;
  };

  const handleBrowseManagedModelsDir = async (): Promise<string | null> => {
    const res = await browseManagedModelsDir();
    return res.canceled ? null : res.models_dir;
  };

  const handleUpdateManagedModelsDir = async (modelsDir: string): Promise<void> => {
    await updateManagedModelsDir(modelsDir);
    await handleRefreshModels(false);
  };

  const handleRegisterLocalModel = async (
    payload: RegisterLocalModelRequest
  ): Promise<RegisteredModel> => {
    const reg = await registerLocalModel(payload);
    await handleRefreshModels(false);
    return reg;
  };

  const handleSelectModel = async (registrationId: string): Promise<void> => {
    // Invalidate any in-flight probe started for the previous active model
    probeRequestSeqRef.current += 1;
    await selectActiveModel(registrationId, true);
    await handleRefreshModels(true);
  };

  const handleDeleteModel = async (registrationId: string): Promise<void> => {
    await deleteRegisteredModel(registrationId);
    await handleRefreshModels(false);
  };

  const handleStartModelDownload = async (
    payload: StartModelDownloadRequest
  ): Promise<ModelDownloadJob> => {
    const dlJob = await startModelDownload(payload);
    setActiveModelDownload(dlJob);
    if (
      dlJob.status === "completed" ||
      dlJob.status === "canceled" ||
      dlJob.status === "failed"
    ) {
      await handleRefreshModels(false);
    }
    return dlJob;
  };

  const handleCancelModelDownload = async (downloadId: string): Promise<void> => {
    const canceled = await cancelModelDownload(downloadId);
    setActiveModelDownload(canceled);
    await handleRefreshModels(false);
  };

  const handleRestartLlamaServer = async (
    registrationId?: string | null
  ): Promise<ModelServerRestartResponse> => {
    if (serverRestartLockRef.current) {
      throw new Error("推論サーバーの起動・切替処理を実行中です。");
    }
    serverRestartLockRef.current = true;
    setIsSwitchingServer(true);
    setModelsError(null);
    try {
      const res = await restartLlamaServerForActiveModel(
        registrationId ? { registration_id: registrationId } : {}
      );
      await handleRefreshModels(true);
      pushToast("推論サーバーの準備が完了しました");
      return res;
    } catch (err) {
      try {
        await handleRefreshModels(true);
      } catch {
        // preserve original server restart error
      }
      throw err;
    } finally {
      serverRestartLockRef.current = false;
      setIsSwitchingServer(false);
    }
  };

  const handleCreateGlossary = async (
    name: string,
    entries: GlossaryEntry[]
  ): Promise<Glossary> => {
    const created = await createGlossary(name, entries);
    const gls = await fetchGlossaries();
    setGlossaries(gls);
    pushToast("用語集を保存しました");
    return created;
  };

  const handleUpdateGlossary = async (
    glossaryId: string,
    name: string,
    entries: GlossaryEntry[]
  ): Promise<Glossary> => {
    const updated = await updateGlossary(glossaryId, name, entries);
    const gls = await fetchGlossaries();
    setGlossaries(gls);
    pushToast("用語集を保存しました");
    return updated;
  };

  const handleDeleteGlossary = async (glossaryId: string): Promise<void> => {
    await deleteGlossary(glossaryId);
    const gls = await fetchGlossaries();
    setGlossaries(gls);
    if (jobConfig.glossary_id === glossaryId) {
      setJobConfig((prev) => ({ ...prev, glossary_id: null }));
    }
  };

  const handlePurgeTempData = async (): Promise<string> => {
    try {
      const res = await purgeRuntimeTempData();
      return res.directory;
    } catch (err) {
      if (err instanceof ApiHttpError && err.status === 409) {
        throw new Error(
          `実行中の翻訳ジョブがあるため削除できません： ${err.detail}`
        );
      }
      throw err;
    }
  };

  const handleRotateToken = async (): Promise<void> => {
    await rotateSessionToken();
  };

  const handleCheckSystemUpdate = async (): Promise<SystemUpdateCheckResponse> => {
    setIsCheckingUpdate(true);
    setUpdateError(null);
    try {
      const res = await checkSystemUpdate();
      setUpdateCheckResult(res);
      return res;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setUpdateError(msg);
      throw err;
    } finally {
      setIsCheckingUpdate(false);
    }
  };

  const handleApplySystemUpdate = async (): Promise<SystemUpdateApplyResponse> => {
    setUpdateError(null);
    setIsApplyingUpdate(true);
    setUpdateLogPath(null);
    setUpdateElapsedSeconds(0);
    setUpdateReconnectTimedOut(false);
    setUpdateApplyingMessage("アップデートを要求しています...");
    try {
      const res = await applySystemUpdate();
      setUpdateLogPath(res.log_path ?? null);
      setUpdateApplyingMessage(
        res.message || "アップデートを適用して再起動しています。しばらくお待ちください..."
      );
      return res;
    } catch (err) {
      setIsApplyingUpdate(false);
      setUpdateApplyingMessage(null);
      setUpdateLogPath(null);
      setUpdateElapsedSeconds(0);
      setUpdateReconnectTimedOut(false);
      const msg =
        err instanceof ApiHttpError && err.status === 409
          ? `実行中の処理があるため更新できません： ${err.detail}`
          : err instanceof Error
          ? err.message
          : String(err);
      setUpdateError(msg);
      throw err;
    }
  };

  const handleRetryUpdateReconnect = (): void => {
    setUpdateElapsedSeconds(0);
    setUpdateReconnectTimedOut(false);
    setUpdateReconnectNonce((prev) => prev + 1);
  };

  const handleDismissUpdateOverlay = (): void => {
    setIsApplyingUpdate(false);
    setUpdateReconnectTimedOut(false);
    setUpdateApplyingMessage(null);
    setUpdateElapsedSeconds(0);
  };

  // While updating, poll session endpoint after brief grace period to reload once restarted,
  // tracking elapsed time and stopping with recovery controls on timeout.
  useEffect(() => {
    if (!isApplyingUpdate || updateReconnectTimedOut) return;
    let cancelled = false;
    let pollTimer: number | null = null;
    const elapsedTimer = window.setInterval(() => {
      if (cancelled) return;
      setUpdateElapsedSeconds((prev) => {
        const next = prev + 1;
        if (next >= UPDATE_RECONNECT_TIMEOUT_SEC) {
          setUpdateReconnectTimedOut(true);
        }
        return next;
      });
    }, 1000);

    const startTimer = window.setTimeout(() => {
      pollTimer = window.setInterval(async () => {
        if (cancelled) return;
        try {
          const resp = await fetch("/api/auth/session", { method: "GET" });
          if (resp.ok && !cancelled) {
            window.location.reload();
          }
        } catch {
          // Server is restarting; keep waiting
        }
      }, 2000);
    }, 4500);

    return () => {
      cancelled = true;
      window.clearInterval(elapsedTimer);
      window.clearTimeout(startTimer);
      if (pollTimer !== null) {
        window.clearInterval(pollTimer);
      }
    };
  }, [isApplyingUpdate, updateReconnectTimedOut, updateReconnectNonce]);

  return (
    <div data-testid="paperbridge-app">
      {/* Global Navigation Header */}
      <header className="app-header">
        <div className="app-brand">
          <h1>PaperBridge Local</h1>
          <span className="badge badge-info">ローカル完結・数式保護</span>
        </div>

        <nav className="nav-tabs" aria-label="画面切り替えナビゲーション">
          <button
            type="button"
            data-testid="nav-screen1-btn"
            aria-current={activeScreen === "screen1" ? "step" : undefined}
            className={`nav-tab-btn ${activeScreen === "screen1" ? "active" : ""}`}
            onClick={() => handleNavigate("screen1")}
          >
            <span className="nav-step-num" aria-hidden="true">1</span>
            <span>ホーム・設定</span>
          </button>
          <button
            type="button"
            data-testid="nav-screen2-btn"
            disabled={!currentDocument}
            aria-current={activeScreen === "screen2" ? "step" : undefined}
            className={`nav-tab-btn ${activeScreen === "screen2" ? "active" : ""}`}
            onClick={() => handleNavigate("screen2")}
          >
            <span className="nav-step-num" aria-hidden="true">2</span>
            <span>PDF・保護編集</span>
          </button>
          <button
            type="button"
            data-testid="nav-screen3-btn"
            disabled={!currentJob || !currentDocument}
            aria-current={activeScreen === "screen3" ? "step" : undefined}
            className={`nav-tab-btn ${activeScreen === "screen3" ? "active" : ""}`}
            onClick={() => handleNavigate("screen3")}
          >
            <span className="nav-step-num" aria-hidden="true">3</span>
            <span>進行・対訳レビュー</span>
          </button>
          <button
            type="button"
            data-testid="nav-screen4-btn"
            aria-current={activeScreen === "screen4" ? "step" : undefined}
            aria-label={
              updateCheckResult?.update_available
                ? "用語集・診断（新しいバージョンがあります）"
                : undefined
            }
            className={`nav-tab-btn ${activeScreen === "screen4" ? "active" : ""}`}
            onClick={() => handleNavigate("screen4")}
          >
            <span className="nav-step-num" aria-hidden="true">4</span>
            <span>用語集・診断</span>
            {updateCheckResult?.update_available && activeScreen !== "screen4" && (
              <span className="nav-update-dot" aria-hidden="true" />
            )}
          </button>
        </nav>
      </header>

      {/* Startup Update Notice Bar (Screen 1 only, outside header) */}
      {updateCheckResult?.update_available &&
        (updateCheckResult.latest_version ?? null) !== dismissedUpdateVersion &&
        activeScreen === "screen1" &&
        !pendingNavScreen &&
        !isApplyingUpdate && (
          <div
            role="status"
            data-testid="update-notice-bar"
            className="update-notice-bar"
          >
            <div>
              {updateCheckResult.latest_version
                ? `更新版（${updateCheckResult.latest_version}）が利用可能です。画面4「用語集・診断」で確認できます。`
                : "新しいバージョンがあります。画面4「用語集・診断」で確認できます。"}
            </div>
            <div className="update-notice-actions">
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                data-testid="update-notice-open-btn"
                onClick={() => handleNavigate("screen4")}
              >
                画面4で確認
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                data-testid="update-notice-close-btn"
                onClick={() =>
                  setDismissedUpdateVersion(updateCheckResult.latest_version ?? null)
                }
              >
                閉じる
              </button>
            </div>
          </div>
        )}

      {/* Unsaved Screen Switch Confirmation Modal Banner */}
      {pendingNavScreen && (
        <div
          role="alert"
          data-testid="nav-unsaved-warning"
          className="alert alert-warning nav-unsaved-banner"
        >
          <div>
            <strong>画面移動の確認:</strong>{" "}
            {pendingUnsavedSource === "screen2"
              ? "画面2に未確定の編集があります。破棄して移動しますか？"
              : "未保存の手動修正があります。破棄して移動しますか？"}
          </div>
          <div className="nav-unsaved-actions">
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => {
                setPendingNavScreen(null);
                setPendingUnsavedSource(null);
              }}
            >
              現在の画面に留まる
            </button>
            <button
              type="button"
              className="btn btn-danger-sm"
              data-testid="confirm-nav-discard-btn"
              onClick={() => {
                const target = pendingNavScreen;
                const source = pendingUnsavedSource;
                setPendingNavScreen(null);
                setPendingUnsavedSource(null);
                if (source === "screen2") {
                  isScreen2DirtyRef.current = false;
                  setIsScreen2Dirty(false);
                  setScreen2UnsavedSyncBlocked(false);
                } else {
                  setIsScreen3Dirty(false);
                }
                setActiveScreen(target);
                if (target === "screen2" && currentDocument) {
                  void syncScreen2Data(currentDocument.id, { forceDiscardUnsaved: true });
                }
              }}
            >
              破棄して移動
            </button>
          </div>
        </div>
      )}

      {/* Active Screen Content */}
      <main key={activeScreen} className="screen-enter">
        {activeScreen === "screen1" && (
          <>
            {lastJobCandidate && !currentJob && !currentDocument && (
              <LastJobCard
                candidate={lastJobCandidate}
                isOpening={isOpeningLastJob}
                error={lastJobCardError}
                onOpen={() => {
                  if (lastJobCandidate) {
                    void openJob(
                      lastJobCandidate.jobId,
                      lastJobCandidate.documentId
                    ).catch(() => {
                      // Error message is already recorded in lastJobCardError
                    });
                  }
                }}
                onDismiss={() => {
                  if (lastJobCandidate) {
                    markLastJobDismissed(lastJobCandidate.jobId);
                  }
                  setLastJobCandidate(null);
                  setLastJobCardError(null);
                }}
              />
            )}
            <Screen1HomePreflight
            currentDocument={currentDocument}
            currentJob={currentJob}
            lastJobCandidate={lastJobCandidate}
            jobConfig={jobConfig}
            glossaries={glossaries}
            llamaServerUrl={diagnostics?.llama_server_url ?? null}
            modelsOverview={modelsOverview}
            modelsProbeState={connectionState.probeState}
            serverConnectionState={connectionState}
            activeModelDownload={activeModelDownload}
            isLoadingModels={isLoadingModels}
            isSwitchingServer={isSwitchingServer}
            modelsError={modelsError}
            isUploading={isUploading}
            uploadError={uploadError}
            isStartingJob={isStartingJob}
            jobStartError={jobStartError}
            onUploadFile={handleUploadFile}
            onUpdateJobConfig={setJobConfig}
            onOpenProtectionScreen={() => handleNavigate("screen2")}
            onOpenModelsScreen={() => handleNavigate("screen4")}
            onRefreshModels={handleRefreshModels}
            onProbeServer={() => refreshModelsOverview(true)}
            onStartServer={() =>
              handleRestartLlamaServer(modelsOverview?.active_model_id ?? null)
            }
            onBrowseLocalModelFile={handleBrowseLocalModelFile}
            onRegisterLocalModel={handleRegisterLocalModel}
            onSelectModel={handleSelectModel}
            onDeleteModel={handleDeleteModel}
            onStartModelDownload={handleStartModelDownload}
            onCancelModelDownload={handleCancelModelDownload}
            onRestartLlamaServer={handleRestartLlamaServer}
            onBrowseManagedModelsDir={handleBrowseManagedModelsDir}
            onUpdateManagedModelsDir={handleUpdateManagedModelsDir}
            onStartTranslationJob={handleStartTranslationJob}
          />
          </>
        )}

        {activeScreen === "screen2" && currentDocument && (
          <Screen2ProtectionEditor
            document={currentDocument}
            pdfBytes={originalPdfBytes}
            blocks={blocks}
            protectionRegions={protectionRegions}
            blockSplits={blockSplits}
            isParsing={isParsingBlocks}
            saveStatus={protectionSaveStatus}
            saveMessage={protectionSaveMessage}
            syncStatus={screen2SyncStatus}
            syncError={screen2SyncError}
            unsavedSyncBlocked={screen2UnsavedSyncBlocked}
            onSyncDocumentData={(opts) => syncScreen2Data(currentDocument.id, opts)}
            onDismissUnsavedSyncWarning={() => setScreen2UnsavedSyncBlocked(false)}
            onDirtyStateChange={setIsScreen2Dirty}
            onReparseBlocks={handleReparseBlocks}
            onAddProtectionRegion={handleAddProtectionRegion}
            onDeleteProtectionRegion={handleDeleteProtectionRegion}
            onPreviewBlockSplit={handlePreviewBlockSplit}
            onCreateBlockSplit={handleCreateBlockSplit}
            onDeleteBlockSplit={handleDeleteBlockSplit}
            onProceedToStartJob={handleStartTranslationJob}
            jobStartError={jobStartError}
            onSetBlockOverride={handleSetBlockOverride}
            onReapplyAutoProtection={handleReapplyAutoProtection}
          />
        )}

        {activeScreen === "screen3" && currentDocument && currentJob && (
          <Screen3ProgressReview
            document={currentDocument}
            originalPdfBytes={originalPdfBytes}
            translatedPdfBytes={translatedPdfBytes}
            job={currentJob}
            blocks={blocks}
            issues={issues}
            artifacts={artifacts}
            isLoadingArtifacts={isLoadingArtifacts}
            isCanceling={isCancelingJob}
            isResuming={isResumingJob}
            isRetypesetting={isRetypesetting}
            isRetranslatingBlock={isRetranslatingBlock}
            jobActionError={jobActionError}
            isPollDisconnected={isPollDisconnected}
            lastPollUpdatedAtMs={lastPollUpdatedAtMs}
            retypesetMessage={retypesetMessage}
            retypesetError={retypesetError}
            onCancelJob={handleCancelJob}
            onResumeJob={handleResumeJob}
            onSaveManualEdit={handleSaveManualEdit}
            onRetranslateBlock={handleRetranslateBlock}
            onRetypesetJob={handleRetypesetJob}
            onDownloadArtifact={handleDownloadArtifact}
            onDirtyStateChange={setIsScreen3Dirty}
          />
        )}

        {activeScreen === "screen4" && (
          <Screen4GlossaryDiagnostics
            glossaries={glossaries}
            diagnostics={diagnostics}
            hasProbedLlama={hasProbedLlama}
            serverConnectionState={connectionState}
            isLoadingDiagnostics={isLoadingDiagnostics}
            diagnosticsError={diagnosticsError}
            modelsOverview={modelsOverview}
            activeModelDownload={activeModelDownload}
            isLoadingModels={isLoadingModels}
            isSwitchingServer={isSwitchingServer}
            modelsError={modelsError}
            onRefreshDiagnostics={handleRefreshDiagnostics}
            onRefreshModels={handleRefreshModels}
            onBrowseLocalModelFile={handleBrowseLocalModelFile}
            onRegisterLocalModel={handleRegisterLocalModel}
            onSelectModel={handleSelectModel}
            onDeleteModel={handleDeleteModel}
            onStartModelDownload={handleStartModelDownload}
            onCancelModelDownload={handleCancelModelDownload}
            onRestartLlamaServer={handleRestartLlamaServer}
            onBrowseManagedModelsDir={handleBrowseManagedModelsDir}
            onUpdateManagedModelsDir={handleUpdateManagedModelsDir}
            onCreateGlossary={handleCreateGlossary}
            onUpdateGlossary={handleUpdateGlossary}
            onDeleteGlossary={handleDeleteGlossary}
            onPurgeTempData={handlePurgeTempData}
            onRotateToken={handleRotateToken}
            hasActiveTranslationJob={Boolean(
              modelsOverview?.has_active_translation_job ||
                (currentJob && ACTIVE_JOB_STATES.has(currentJob.state))
            )}
            updateCheckResult={updateCheckResult}
            isCheckingUpdate={isCheckingUpdate}
            isApplyingUpdate={isApplyingUpdate}
            updateApplyingMessage={updateApplyingMessage}
            updateError={updateError}
            updateLogPath={updateLogPath}
            updateElapsedSeconds={updateElapsedSeconds}
            updateReconnectTimedOut={updateReconnectTimedOut}
            onRetryUpdateReconnect={handleRetryUpdateReconnect}
            onDismissUpdateOverlay={handleDismissUpdateOverlay}
            onCheckUpdate={handleCheckSystemUpdate}
            onApplyUpdate={handleApplySystemUpdate}
          />
        )}
      </main>
      <ToastViewport toasts={toasts} onDismiss={dismissToast} />
    </div>
  );
};
