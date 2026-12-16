import type { ModelServerMatchResult, SystemDiagnostics } from "./api";

export type ModelsProbeState = "idle" | "probing" | "done" | "failed";

/**
 * Single source of truth for llama-server connection & model-match state,
 * managed in App and consumed by Screen 1 (readiness row + drawer) and Screen 4.
 */
export interface SharedServerConnectionState {
  probeState: ModelsProbeState;
  serverMatch: ModelServerMatchResult | null;
  loadedModelName: string | null;
  requestSeq: number;
}

export const INITIAL_SHARED_CONNECTION_STATE: SharedServerConnectionState = {
  probeState: "idle",
  serverMatch: null,
  loadedModelName: null,
  requestSeq: 0,
};

type MatchStatus = ModelServerMatchResult["match_status"];

const CONNECTED_MATCH_STATUSES: ReadonlySet<MatchStatus> = new Set([
  "matched",
  "matched_same_model_different_path",
  "server_path_unverified",
  "mismatch",
]);

function resolveMatchStatusFromDiagnostics(
  diag: SystemDiagnostics
): MatchStatus | null {
  switch (diag.model_server_match_status) {
    case "matched":
    case "matched_same_model_different_path":
    case "mismatch":
    case "server_unreachable":
    case "no_active_model":
    case "server_path_unverified":
    case "selected_model_invalid":
      return diag.model_server_match_status;
    default:
      if (diag.llama_connection_status === "server_unreachable") {
        return "server_unreachable";
      }
      if (diag.llama_connection_status === "connected") {
        return "matched";
      }
      return null;
  }
}

export function buildServerMatchFromDiagnostics(
  diag: SystemDiagnostics
): ModelServerMatchResult | null {
  const matchStatus = resolveMatchStatusFromDiagnostics(diag);
  if (!matchStatus) {
    return null;
  }
  return {
    match_status: matchStatus,
    is_matched:
      !diag.model_server_mismatch &&
      diag.llama_connection_status === "connected" &&
      (matchStatus === "matched" ||
        matchStatus === "matched_same_model_different_path" ||
        matchStatus === "server_path_unverified"),
    active_registration_id: diag.active_registration_id ?? null,
    active_catalog_model_id: diag.active_catalog_model_id ?? null,
    active_display_name: diag.active_model_display_name ?? null,
    active_file_path: diag.active_model_file_path ?? null,
    running_loaded_alias: diag.loaded_model_name ?? null,
    running_model_path: diag.running_server_model_path ?? null,
    message_ja: diag.model_server_match_message ?? "",
  };
}

export function isServerMatchConnected(
  diag: SystemDiagnostics,
  serverMatch: ModelServerMatchResult | null
): boolean {
  return (
    diag.llama_connection_status === "connected" &&
    serverMatch !== null &&
    CONNECTED_MATCH_STATUSES.has(serverMatch.match_status)
  );
}
