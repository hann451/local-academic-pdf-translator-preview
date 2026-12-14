export function etaGranularityMinutes(highSec: number): 5 | 10 | 30 {
  const highMin = Math.max(0, highSec) / 60;
  if (highMin <= 60) return 5;
  if (highMin <= 180) return 10;
  return 30;
}

function formatMinutesJa(minutes: number): string {
  if (minutes < 60) {
    return `${minutes}分`;
  }
  const hours = Math.floor(minutes / 60);
  const remMin = minutes % 60;
  return remMin === 0 ? `${hours}時間` : `${hours}時間${remMin}分`;
}

export function formatEtaRangeJa(lowSec: number, highSec: number): string {
  const lo = Math.max(0, Math.min(lowSec, highSec));
  const hi = Math.max(0, Math.max(lowSec, highSec));

  if (hi < 60) {
    return "まもなく完了";
  }
  if (hi <= 300) {
    return "残り約 5分以内";
  }

  const g = etaGranularityMinutes(hi);
  const a = Math.floor(lo / 60 / g) * g;
  let b = Math.ceil(hi / 60 / g) * g;
  if (b <= a) {
    b = a + g;
  }

  if (a === 0) {
    return `残り約 ${formatMinutesJa(b)}以内`;
  }
  if (b <= 60) {
    return `残り約 ${a}〜${b}分`;
  }
  return `残り約 ${formatMinutesJa(a)}〜${formatMinutesJa(b)}`;
}

export interface EtaTrackState {
  jobId: string;
  displayAtAnchor: number;
  anchorMs: number;
  lastKey: string;
  lowRatio: number;
  highRatio: number;
}

export interface EtaView {
  pointSec: number;
  lowSec: number;
  highSec: number;
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

export function stepEtaTrack(
  prev: EtaTrackState | null,
  jobId: string,
  raw: {
    pointSec: number | null | undefined;
    lowSec?: number | null;
    highSec?: number | null;
    key: string;
  },
  nowMs: number,
  frozen: boolean
): { state: EtaTrackState | null; view: EtaView | null } {
  const isValidRaw =
    raw.pointSec !== null &&
    raw.pointSec !== undefined &&
    Number.isFinite(raw.pointSec) &&
    raw.pointSec >= 0;

  const computeCur = (st: EtaTrackState): number => {
    if (frozen) return st.displayAtAnchor;
    const elapsed = Math.max(0, (nowMs - st.anchorMs) / 1000);
    const floorSec = Math.min(st.displayAtAnchor, 30);
    return Math.max(floorSec, st.displayAtAnchor - elapsed);
  };

  const makeView = (
    pointSec: number,
    lowRatio: number,
    highRatio: number
  ): EtaView => ({
    pointSec,
    lowSec: pointSec * lowRatio,
    highSec: pointSec * highRatio,
  });

  if (!isValidRaw) {
    if (prev && prev.jobId === jobId) {
      const cur = computeCur(prev);
      const nextState = frozen ? { ...prev, anchorMs: nowMs } : prev;
      return {
        state: nextState,
        view: makeView(cur, prev.lowRatio, prev.highRatio),
      };
    }
    return { state: null, view: null };
  }

  const target = raw.pointSec as number;
  const lowRatio =
    target > 0 &&
    raw.lowSec !== null &&
    raw.lowSec !== undefined &&
    Number.isFinite(raw.lowSec)
      ? clamp(raw.lowSec / target, 0.3, 1)
      : 1;
  const highRatio =
    target > 0 &&
    raw.highSec !== null &&
    raw.highSec !== undefined &&
    Number.isFinite(raw.highSec)
      ? clamp(raw.highSec / target, 1, 3)
      : 1;

  if (!prev || prev.jobId !== jobId) {
    const state: EtaTrackState = {
      jobId,
      displayAtAnchor: target,
      anchorMs: nowMs,
      lastKey: raw.key,
      lowRatio,
      highRatio,
    };
    return {
      state,
      view: makeView(target, lowRatio, highRatio),
    };
  }

  const cur = computeCur(prev);

  if (raw.key === prev.lastKey) {
    const state: EtaTrackState = frozen ? { ...prev, anchorMs: nowMs } : prev;
    return {
      state,
      view: makeView(cur, prev.lowRatio, prev.highRatio),
    };
  }

  let next: number;
  if (target <= cur) {
    next = cur + (target - cur) * 0.5;
  } else {
    next = cur + Math.min((target - cur) * 0.2, Math.max(30, cur * 0.1));
  }
  next = Math.max(0, next);

  const state: EtaTrackState = {
    jobId,
    displayAtAnchor: next,
    anchorMs: nowMs,
    lastKey: raw.key,
    lowRatio,
    highRatio,
  };
  return {
    state,
    view: makeView(next, lowRatio, highRatio),
  };
}
