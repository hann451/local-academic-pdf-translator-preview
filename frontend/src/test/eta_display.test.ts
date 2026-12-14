import { describe, expect, it } from "vitest";
import {
  etaGranularityMinutes,
  formatEtaRangeJa,
  stepEtaTrack,
} from "../utils/eta";

describe("ETA Range Formatting & Continuity Tracker", () => {
  it.each([
    [30, 50, "まもなく完了"],
    [85, 85, "残り約 5分以内"],
    [100, 280, "残り約 5分以内"],
    [0, 400, "残り約 10分以内"],
    [600, 900, "残り約 10〜15分"],
    [1200, 1200, "残り約 20〜25分"],
    [1500, 2100, "残り約 25〜35分"],
    [3000, 4200, "残り約 50分〜1時間10分"],
    [4200, 6000, "残り約 1時間10分〜1時間40分"],
    [12000, 12000, "残り約 3時間〜3時間30分"],
    [10800, 14400, "残り約 3時間〜4時間"],
  ])(
    "formatEtaRangeJa(%s, %s) -> %s",
    (lowSec, highSec, expected) => {
      expect(formatEtaRangeJa(lowSec, highSec)).toBe(expected);
    }
  );

  it("etaGranularityMinutes selects 5 / 10 / 30 minute buckets", () => {
    expect(etaGranularityMinutes(3600)).toBe(5);
    expect(etaGranularityMinutes(3601)).toBe(10);
    expect(etaGranularityMinutes(10800)).toBe(10);
    expect(etaGranularityMinutes(10801)).toBe(30);
  });

  it("stepEtaTrack returns null state and view when initial raw value is invalid", () => {
    expect(
      stepEtaTrack(null, "job-1", { pointSec: null, key: "k0" }, 1000, false)
    ).toEqual({ state: null, view: null });
    expect(
      stepEtaTrack(
        null,
        "job-1",
        { pointSec: Number.NaN, key: "k0" },
        1000,
        false
      )
    ).toEqual({ state: null, view: null });
    expect(
      stepEtaTrack(null, "job-1", { pointSec: -5, key: "k0" }, 1000, false)
    ).toEqual({ state: null, view: null });
  });

  it("stepEtaTrack (a) counts down by 60s when key is unchanged and +60s passes", () => {
    const r0 = stepEtaTrack(
      null,
      "job-1",
      { pointSec: 600, lowSec: 450, highSec: 750, key: "t0|600" },
      100_000,
      false
    );
    expect(r0.view?.pointSec).toBe(600);

    const r1 = stepEtaTrack(
      r0.state,
      "job-1",
      { pointSec: 600, lowSec: 450, highSec: 750, key: "t0|600" },
      160_000,
      false
    );
    expect(r1.view?.pointSec).toBe(540);
  });

  it("stepEtaTrack (b) freezes countdown when frozen=true", () => {
    const r0 = stepEtaTrack(
      null,
      "job-1",
      { pointSec: 600, key: "t0|600" },
      100_000,
      false
    );
    const r1 = stepEtaTrack(
      r0.state,
      "job-1",
      { pointSec: 600, key: "t0|600" },
      160_000,
      true
    );
    expect(r1.view?.pointSec).toBe(600);
  });

  it("stepEtaTrack (c) caps upward jump from 600 to 1200 at cur + max(30, cur * 0.1)", () => {
    const r0 = stepEtaTrack(
      null,
      "job-1",
      { pointSec: 600, key: "t0|600" },
      100_000,
      false
    );
    const r1 = stepEtaTrack(
      r0.state,
      "job-1",
      { pointSec: 1200, key: "t1|1200" },
      100_000,
      false
    );
    expect(r1.view?.pointSec).toBeLessThanOrEqual(600 + Math.max(30, 600 * 0.1));
    expect(r1.view?.pointSec).toBe(660);
  });

  it("stepEtaTrack (d) moves halfway down when raw drops from 600 to 300", () => {
    const r0 = stepEtaTrack(
      null,
      "job-1",
      { pointSec: 600, key: "t0|600" },
      100_000,
      false
    );
    const r1 = stepEtaTrack(
      r0.state,
      "job-1",
      { pointSec: 300, key: "t1|300" },
      100_000,
      false
    );
    expect(r1.view?.pointSec).toBe(450);
  });

  it("stepEtaTrack (e) does not reset across stage key changes for the same jobId", () => {
    const r0 = stepEtaTrack(
      null,
      "job-1",
      { pointSec: 600, key: "parsing|600" },
      100_000,
      false
    );
    const r1 = stepEtaTrack(
      r0.state,
      "job-1",
      { pointSec: 600, key: "parsing|600" },
      110_000,
      false
    );
    expect(r1.view?.pointSec).toBe(590);

    // Stage changed and raw jumped slightly; smoothing continues from cur=590
    const r2 = stepEtaTrack(
      r1.state,
      "job-1",
      { pointSec: 900, key: "translating|900" },
      110_000,
      false
    );
    expect(r2.view?.pointSec).toBeLessThan(900);
    expect(r2.view?.pointSec).toBeCloseTo(590 + 59, 5);
  });

  it("stepEtaTrack (f) resets immediately when jobId changes", () => {
    const r0 = stepEtaTrack(
      null,
      "job-1",
      { pointSec: 600, key: "t0|600" },
      100_000,
      false
    );
    const r1 = stepEtaTrack(
      r0.state,
      "job-2",
      { pointSec: 1200, key: "t1|1200" },
      100_000,
      false
    );
    expect(r1.view?.pointSec).toBe(1200);
    expect(r1.state?.jobId).toBe("job-2");
  });

  it("stepEtaTrack (g) clamps running countdown floor at 30 seconds", () => {
    const r0 = stepEtaTrack(
      null,
      "job-1",
      { pointSec: 120, key: "t0|120" },
      100_000,
      false
    );
    const r1 = stepEtaTrack(
      r0.state,
      "job-1",
      { pointSec: 120, key: "t0|120" },
      250_000,
      false
    );
    expect(r1.view?.pointSec).toBe(30);
  });
});
