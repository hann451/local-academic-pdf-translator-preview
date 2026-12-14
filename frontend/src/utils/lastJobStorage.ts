export const LAST_JOB_STORAGE_KEY = "paperbridge.lastJob.v1";

export interface LastJobRef {
  jobId: string;
  documentId: string;
  dismissed: boolean;
}

export function readLastJobRef(): LastJobRef | null {
  try {
    const raw = window.localStorage.getItem(LAST_JOB_STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    const obj = parsed as Record<string, unknown>;
    if (
      typeof obj.jobId !== "string" ||
      !obj.jobId ||
      typeof obj.documentId !== "string" ||
      !obj.documentId ||
      typeof obj.dismissed !== "boolean"
    ) {
      return null;
    }
    return {
      jobId: obj.jobId,
      documentId: obj.documentId,
      dismissed: obj.dismissed,
    };
  } catch {
    return null;
  }
}

export function writeLastJobRef(ref: LastJobRef): void {
  try {
    window.localStorage.setItem(LAST_JOB_STORAGE_KEY, JSON.stringify(ref));
  } catch {
    // Ignore storage quota or security restrictions
  }
}

export function markLastJobDismissed(jobId: string): void {
  const existing = readLastJobRef();
  if (existing && existing.jobId === jobId) {
    writeLastJobRef({ ...existing, dismissed: true });
  }
}

export function clearLastJobRef(): void {
  try {
    window.localStorage.removeItem(LAST_JOB_STORAGE_KEY);
  } catch {
    // Ignore storage restrictions
  }
}
