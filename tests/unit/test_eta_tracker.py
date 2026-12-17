"""Unit tests for character-weighted unified _JobProgressTracker ETA estimation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import backend.jobs.manager as manager_mod
from backend.domain.models import Document, Job, JobState, TranslationJobConfig
from backend.jobs.manager import (
    ETA_BLOCK_OVERHEAD_UNITS,
    ETA_DEFAULT_SEC_PER_KUNIT,
    ETA_DEFAULT_UNITS_PER_PAGE,
    ETA_MOCK_SEC_PER_KUNIT,
    _JobProgressTracker,
)
from backend.storage.database import DatabaseRepository

pytestmark = pytest.mark.unit


def _make_db_and_job(
    tmp_path: Path,
    *,
    use_mock: bool = False,
    output_mono: bool = True,
    output_dual: bool = True,
    model_name: str = "plamo-3-translate-0.8b-Q4_K_M",
    job_id: str = "job-eta-1",
) -> tuple[DatabaseRepository, Job]:
    db = DatabaseRepository(tmp_path / "test.db")
    doc = Document(
        id="doc-eta-1",
        original_filename="eta.pdf",
        safe_storage_path=str(tmp_path / "eta.pdf"),
        sha256_hash="0" * 64,
        file_size_bytes=100,
        page_count=10,
        extractable_Sync_status="ok",
    )
    db.save_document(doc)
    job = Job(
        id=job_id,
        document_id=doc.id,
        config=TranslationJobConfig(
            model_name=model_name,
            use_mock_translator=use_mock,
            output_mono_pdf=output_mono,
            output_dual_pdf=output_dual,
        ),
        total_pages=10,
    )
    db.save_job(job)
    return db, job


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_1_parsing_eta_includes_translation_estimate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path)
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=10,
        include_translation=True,
        output_mono=True,
        output_dual=True,
    )
    tracker.update("parsing", current=0, total=10, force_save=True)
    clock.advance(15.0)
    tracker.update("parsing", current=5, total=10, force_save=True)

    # Default TranslationJobConfig uses 0.8B model -> model-size scaled prior = 10.0 s/kunit
    assert tracker.prior_spk == pytest.approx(10.0)
    expected_tr = 10 * ETA_DEFAULT_UNITS_PER_PAGE / 1000.0 * tracker.prior_spk
    assert job.estimated_remaining_seconds is not None
    assert job.estimated_remaining_seconds > expected_tr * 0.9


def test_2_parsing_end_to_translating_start_transition_within_10_percent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path)
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=10,
        include_translation=True,
        output_mono=True,
        output_dual=True,
    )
    tracker.update("parsing", current=0, total=10, force_save=True)
    clock.advance(30.0)
    tracker.update("parsing", current=10, total=10, force_save=True)
    eta_parsing_end = job.estimated_remaining_seconds
    assert eta_parsing_end is not None and eta_parsing_end > 0

    rem_units = 10.0 * ETA_DEFAULT_UNITS_PER_PAGE
    tracker.begin_translation(total_units=rem_units, remaining_units=rem_units)
    tracker.update(
        "translating",
        current=0,
        total=100,
        remaining_translate_units=rem_units,
        force_save=True,
    )
    eta_translating_start = job.estimated_remaining_seconds
    assert eta_translating_start is not None
    diff_ratio = abs(eta_translating_start - eta_parsing_end) / eta_parsing_end
    assert diff_ratio <= 0.10


def test_3_alternating_short_and_long_blocks_stabilizes_within_15_percent_and_no_spikes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(
        tmp_path,
        output_mono=False,
        output_dual=False,
    )
    job.total_pages = 1
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=1,
        include_translation=True,
        output_mono=False,
        output_dual=False,
    )

    # 30 blocks alternating 100 and 3000 chars; run first 20 so remaining units stay substantial
    char_lengths = [100 if i % 2 == 0 else 3000 for i in range(30)]
    block_units = [c + ETA_BLOCK_OVERHEAD_UNITS for c in char_lengths]
    total_units = sum(block_units)
    remaining_units = total_units
    tracker.begin_translation(total_units=total_units, remaining_units=remaining_units)

    prev_eta: float | None = None
    for idx in range(20):
        u = block_units[idx]
        dt = 0.03 * u
        clock.advance(dt)
        remaining_units -= u
        tracker.update(
            "translating",
            current=idx + 1,
            total=30,
            remaining_translate_units=remaining_units,
            sample_units=u,
            sample_dt=dt,
            force_save=True,
        )
        eta = job.estimated_remaining_seconds
        assert eta is not None
        if idx >= 10:
            target = remaining_units * 0.03
            assert abs(eta - target) <= target * 0.15
            if prev_eta is not None:
                assert eta <= prev_eta * 1.05
        prev_eta = eta


def test_4_single_20x_outlier_sample_limits_eta_rise_to_15_percent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path)
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=5,
        include_translation=True,
        output_mono=True,
        output_dual=True,
    )
    unit = 400.0
    total_units = 20 * unit
    remaining = total_units
    tracker.begin_translation(total_units=total_units, remaining_units=remaining)

    for i in range(5):
        dt = 0.025 * unit
        clock.advance(dt)
        remaining -= unit
        tracker.update(
            "translating",
            current=i + 1,
            total=20,
            remaining_translate_units=remaining,
            sample_units=unit,
            sample_dt=dt,
            force_save=True,
        )

    eta_before_outlier = job.estimated_remaining_seconds
    assert eta_before_outlier is not None

    outlier_dt = 20.0 * (0.025 * unit)
    clock.advance(outlier_dt)
    remaining -= unit
    tracker.update(
        "translating",
        current=6,
        total=20,
        remaining_translate_units=remaining,
        sample_units=unit,
        sample_dt=outlier_dt,
        force_save=True,
    )
    eta_after_outlier = job.estimated_remaining_seconds
    assert eta_after_outlier is not None
    assert eta_after_outlier <= eta_before_outlier * 1.15


def test_5_validating_after_translation_remaining_zero_is_positive_and_smaller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path)
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=5,
        include_translation=True,
        output_mono=True,
        output_dual=True,
    )
    tracker.begin_translation(total_units=1000.0, remaining_units=0.0)
    tracker.update(
        "translating",
        current=10,
        total=10,
        remaining_translate_units=0.0,
        force_save=True,
    )
    eta_tr_end = job.estimated_remaining_seconds
    assert eta_tr_end is not None

    clock.advance(0.5)
    tracker.update("validating", current=1, total=1, force_save=True)
    eta_val = job.estimated_remaining_seconds
    assert eta_val is not None
    assert 0.0 < eta_val < eta_tr_end


def test_6_bounds_invariant_and_basis_transition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path)
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=4,
        include_translation=True,
        output_mono=True,
        output_dual=True,
    )
    tracker.begin_translation(total_units=6000.0, remaining_units=6000.0)
    tracker.update(
        "translating",
        current=0,
        total=4,
        remaining_translate_units=6000.0,
        force_save=True,
    )
    assert job.eta_basis == "prior"
    assert job.eta_low_seconds is not None
    assert job.estimated_remaining_seconds is not None
    assert job.eta_high_seconds is not None
    assert job.eta_low_seconds <= job.estimated_remaining_seconds <= job.eta_high_seconds

    # Sample 1000 units (< 1500) -> still prior
    clock.advance(25.0)
    tracker.update(
        "translating",
        current=1,
        total=4,
        remaining_translate_units=5000.0,
        sample_units=1000.0,
        sample_dt=25.0,
        force_save=True,
    )
    assert job.eta_basis == "prior"
    assert job.eta_low_seconds <= job.estimated_remaining_seconds <= job.eta_high_seconds

    # Sample another 600 units (total 1600 >= 1500) -> measured
    clock.advance(15.0)
    tracker.update(
        "translating",
        current=2,
        total=4,
        remaining_translate_units=4400.0,
        sample_units=600.0,
        sample_dt=15.0,
        force_save=True,
    )
    assert job.eta_basis == "measured"
    assert job.eta_low_seconds <= job.estimated_remaining_seconds <= job.eta_high_seconds


def test_7_retypeset_excludes_translation_from_eta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path)
    tracker = _JobProgressTracker(db, job, is_retypeset=True, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=5,
        include_translation=False,
        output_mono=True,
        output_dual=True,
    )
    tracker.update("typesetting", current=0, total=5, force_save=True)

    # Without translating, typesetting(30) + exporting(10) + visual_verify(20) + layout_metrics(20) = 80s
    assert job.estimated_remaining_seconds is not None
    assert job.estimated_remaining_seconds == pytest.approx(80.0)


def test_8_legacy_job_json_without_new_fields_loads_with_defaults(
    tmp_path: Path,
) -> None:
    db, job = _make_db_and_job(tmp_path)
    legacy_payload = json.loads(job.model_dump_json())
    for key in (
        "eta_low_seconds",
        "eta_high_seconds",
        "eta_basis",
        "eta_calibration",
        "recovered_from_state",
    ):
        legacy_payload.pop(key, None)

    with db._connect() as conn:
        conn.execute(
            "INSERT INTO jobs (id, document_id, state, payload_json, updated_at) VALUES (?, ?, ?, ?, ?)",
            (
                "job-legacy-1",
                job.document_id,
                "completed",
                json.dumps({**legacy_payload, "id": "job-legacy-1", "state": "completed"}),
                job.updated_at,
            ),
        )

    loaded = db.get_job("job-legacy-1")
    assert loaded is not None
    assert loaded.eta_low_seconds is None
    assert loaded.eta_high_seconds is None
    assert loaded.eta_basis is None
    assert loaded.eta_calibration == {}
    assert loaded.recovered_from_state is None


def test_9_uncertainty_bounds_narrow_initially_and_converge_with_samples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path)
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    tracker.set_plan(
        total_pages=10,
        include_translation=True,
        output_mono=True,
        output_dual=True,
    )

    # Prior at parsing c=0 for default 0.8B (10.0 s/kunit): translation u=0.30 (480s), other stages u=0.35 (192s)
    tracker.update("parsing", current=0, total=10, force_save=True)
    assert job.eta_basis == "prior"
    assert job.estimated_remaining_seconds == pytest.approx(672.0)
    assert job.eta_low_seconds == pytest.approx(460.8)
    assert job.eta_high_seconds == pytest.approx(883.2)
    assert job.eta_high_seconds / job.eta_low_seconds < 2.0

    # Measured per-page parsing (c=1) lowers current stage u from 0.35 to 0.20
    clock.advance(3.0)
    tracker.update("parsing", current=1, total=10, force_save=True)
    assert job.eta_basis == "measured"
    assert job.eta_low_seconds is not None and job.eta_high_seconds is not None
    assert job.eta_low_seconds <= job.estimated_remaining_seconds <= job.eta_high_seconds

    # During translating (using 2B baseline 25.0 s/kunit), relative interval width narrows monotonically and hits 0.08 floor
    db2, job2 = _make_db_and_job(
        tmp_path,
        output_mono=False,
        output_dual=False,
        model_name="plamo-3-translate-2b-Q4_K_M",
    )
    job2.id = "job-eta-2"
    db2.save_job(job2)
    t2 = _JobProgressTracker(db2, job2, min_save_interval_s=0.0)
    t2.set_plan(total_pages=10, include_translation=True, output_mono=False, output_dual=False)
    total_units = 48000.0
    rem = total_units
    t2.begin_translation(total_units=total_units, remaining_units=rem)
    t2.update("translating", current=0, total=40, remaining_translate_units=rem, force_save=True)

    widths: list[float] = []
    for sample in (0.0, 2000.0, 4000.0, 18000.0):
        if sample > 0:
            dt = 0.025 * sample
            clock.advance(dt)
            rem -= sample
            t2.update(
                "translating",
                current=1,
                total=40,
                remaining_translate_units=rem,
                sample_units=sample,
                sample_dt=dt,
                force_save=True,
            )
        assert job2.eta_low_seconds is not None
        assert job2.estimated_remaining_seconds is not None
        assert job2.eta_high_seconds is not None
        assert job2.eta_low_seconds <= job2.estimated_remaining_seconds <= job2.eta_high_seconds
        widths.append(
            (job2.eta_high_seconds - job2.eta_low_seconds)
            / job2.estimated_remaining_seconds
        )

    # Initial u_tr=0.30, then 2000 -> ~0.260, 6000 -> 0.150, 24000 -> 0.08 floor
    assert widths[1] < widths[0]
    assert widths[2] < widths[1]
    assert widths[3] < widths[2]
    # At 24000 sampled units, translation u_tr reaches floor 0.08 (16% full width plus small non-tr stages)
    tr_sec = 24000.0 / 1000.0 * 25.0
    other_sec = 10 * (0.2 + 6.0 + 4.0)
    expected_low = round(tr_sec * (1.0 - 0.08) + other_sec * (1.0 - 0.35), 1)
    expected_high = round(tr_sec * (1.0 + 0.08) + other_sec * (1.0 + 0.35), 1)
    assert job2.eta_low_seconds == pytest.approx(expected_low)
    assert job2.eta_high_seconds == pytest.approx(expected_high)


def _save_past_job(
    db: DatabaseRepository,
    *,
    job_id: str,
    model_name: str,
    state: JobState = JobState.COMPLETED,
    is_mock: bool = False,
    total_pages: int = 10,
    updated_at: str = "2026-12-10T00:00:00Z",
    eta_calibration: dict[str, float] | None = None,
) -> Job:
    j = Job(
        id=job_id,
        document_id="doc-eta-1",
        state=state,
        is_mock_run=is_mock,
        config=TranslationJobConfig(
            model_name=model_name,
            use_mock_translator=is_mock,
        ),
        total_pages=total_pages,
        updated_at=updated_at,
        eta_calibration=eta_calibration or {},
    )
    db.save_job(j)
    return j


def test_10_model_size_prior_scaling_and_mock_unchanged(tmp_path: Path) -> None:
    for idx, (model_name, expected_spk) in enumerate(
        [
            ("plamo-3-translate-0.8b-Q4_K_M", 10.0),
            ("plamo-3-translate-2b-Q4_K_M", 25.0),
            ("plamo-3-translate-8b-Q4_K_M", 100.0),
            ("custom-unknown-model", ETA_DEFAULT_SEC_PER_KUNIT),
        ]
    ):
        sub = tmp_path / f"m_{idx}"
        sub.mkdir()
        db, job = _make_db_and_job(sub, model_name=model_name)
        tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
        assert tracker.prior_source == "default"
        assert tracker.prior_spk == pytest.approx(expected_spk)

    sub_mock = tmp_path / "m_mock"
    sub_mock.mkdir()
    db_m, job_m = _make_db_and_job(sub_mock, use_mock=True, model_name="plamo-3-translate-8b-Q4_K_M")
    tracker_m = _JobProgressTracker(db_m, job_m, min_save_interval_s=0.0)
    assert tracker_m.prior_source == "mock"
    assert tracker_m.prior_spk == pytest.approx(ETA_MOCK_SEC_PER_KUNIT)


def test_11_history_learning_lowers_initial_eta_and_uses_phase_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(
        tmp_path,
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        job_id="job-current",
    )
    job.total_pages = 13
    db.save_job(job)

    # Ineligible jobs that must be ignored: small sample (<1.5 kunit), failed, and mock
    _save_past_job(
        db,
        job_id="job-too-small",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        updated_at="2026-12-16T00:00:00Z",
        eta_calibration={"sec_per_kunit": 99.0, "sampled_kunits": 1.0},
    )
    _save_past_job(
        db,
        job_id="job-failed",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        state=JobState.FAILED,
        updated_at="2026-12-16T01:00:00Z",
        eta_calibration={"sec_per_kunit": 88.0, "sampled_kunits": 10.0},
    )
    _save_past_job(
        db,
        job_id="job-mock",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        is_mock=True,
        updated_at="2026-12-16T02:00:00Z",
        eta_calibration={"sec_per_kunit": 0.02, "sampled_kunits": 20.0},
    )
    # Eligible completed job with fast desktop speed + phase calibration
    _save_past_job(
        db,
        job_id="job-fast-desktop",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        state=JobState.COMPLETED_WITH_WARNINGS,
        updated_at="2026-12-15T12:00:00Z",
        eta_calibration={
            "sec_per_kunit": 1.6,
            "sampled_kunits": 8.0,
            "parsing": 0.4,
            "typesetting": 0.8,
            "exporting": 0.3,
            "visual_verify": 0.5,
            "layout_metrics": 0.5,
        },
    )

    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    assert tracker.prior_source == "history"
    assert tracker.prior_spk == pytest.approx(1.6)
    tracker.set_plan(total_pages=13, include_translation=True, output_mono=True, output_dual=True)
    tracker.update("parsing", current=0, total=13, force_save=True)

    # 13 pages: translation 13 * 4.8 * 1.6 = 99.84s; stages 13 * (0.4+0.2+0.8+0.3+0.5+0.5) = 35.1s -> 134.9s
    assert job.eta_basis == "history"
    assert job.estimated_remaining_seconds == pytest.approx(134.9, abs=0.2)

    # Without phase calibration in history, translation ratio discounts default stage priors conservatively
    sub2 = tmp_path / "no_phase"
    sub2.mkdir()
    db2, job2 = _make_db_and_job(
        sub2,
        model_name="plamo-3-translate-2b-Q4_K_M",
        job_id="job-current-2",
    )
    job2.total_pages = 13
    db2.save_job(job2)
    _save_past_job(
        db2,
        job_id="job-hist-tr-only",
        model_name="plamo-3-translate-2b-Q4_K_M",
        eta_calibration={"sec_per_kunit": 2.0, "sampled_kunits": 10.0},
    )
    t2 = _JobProgressTracker(db2, job2, min_save_interval_s=0.0)
    assert t2.prior_source == "history"
    assert t2.prior_spk == pytest.approx(2.0)
    # Discount factor = max(0.4, sqrt(2.0 / 25.0)) = 0.4 on per-page stages
    assert t2.stage_priors["typesetting"] == pytest.approx(6.0 * 0.4)


def test_12_history_prefers_same_model_and_scales_other_model_robustly(
    tmp_path: Path,
) -> None:
    # A: same model_name takes priority over other model sizes
    sub_a = tmp_path / "same"
    sub_a.mkdir()
    db_a, job_a = _make_db_and_job(sub_a, model_name="plamo-3-translate-0.8b-Q4_K_M", job_id="cur-a")
    _save_past_job(
        db_a,
        job_id="hist-2b",
        model_name="plamo-3-translate-2b-Q4_K_M",
        updated_at="2026-12-16T10:00:00Z",
        eta_calibration={"sec_per_kunit": 2.0, "sampled_kunits": 10.0},
    )
    _save_past_job(
        db_a,
        job_id="hist-08b",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        updated_at="2026-12-15T10:00:00Z",
        eta_calibration={"sec_per_kunit": 1.1, "sampled_kunits": 5.0},
    )
    t_a = _JobProgressTracker(db_a, job_a, min_save_interval_s=0.0)
    assert t_a.prior_source == "history"
    assert t_a.prior_spk == pytest.approx(1.1)

    # B: cross-model size scaling when only another model exists
    sub_b = tmp_path / "cross"
    sub_b.mkdir()
    db_b, job_b = _make_db_and_job(sub_b, model_name="plamo-3-translate-0.8b-Q4_K_M", job_id="cur-b")
    _save_past_job(
        db_b,
        job_id="hist-2b-only",
        model_name="plamo-3-translate-2b-Q4_K_M",
        eta_calibration={"sec_per_kunit": 2.0, "sampled_kunits": 10.0},
    )
    t_b = _JobProgressTracker(db_b, job_b, min_save_interval_s=0.0)
    assert t_b.prior_source == "history"
    assert t_b.prior_spk == pytest.approx(0.8)

    # C: robust against an extreme outlier in recent history
    sub_c = tmp_path / "outlier"
    sub_c.mkdir()
    db_c, job_c = _make_db_and_job(sub_c, model_name="plamo-3-translate-2b-Q4_K_M", job_id="cur-c")
    _save_past_job(
        db_c,
        job_id="hist-outlier-recent",
        model_name="plamo-3-translate-2b-Q4_K_M",
        updated_at="2026-12-16T12:00:00Z",
        eta_calibration={"sec_per_kunit": 80.0, "sampled_kunits": 5.0},
    )
    for k, (ts, spk) in enumerate(
        [
            ("2026-12-16T11:00:00Z", 2.0),
            ("2026-12-16T10:00:00Z", 2.2),
            ("2026-12-16T09:00:00Z", 1.9),
        ]
    ):
        _save_past_job(
            db_c,
            job_id=f"hist-normal-{k}",
            model_name="plamo-3-translate-2b-Q4_K_M",
            updated_at=ts,
            eta_calibration={"sec_per_kunit": spk, "sampled_kunits": 6.0},
        )
    t_c = _JobProgressTracker(db_c, job_c, min_save_interval_s=0.0)
    assert t_c.prior_source == "history"
    assert 1.8 <= t_c.prior_spk <= 2.3


def test_13_fast_machine_early_convergence_simulation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(
        tmp_path,
        model_name="plamo-3-translate-2b-Q4_K_M",
        output_mono=False,
        output_dual=False,
    )
    tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
    assert tracker.prior_spk == pytest.approx(25.0)
    tracker.set_plan(total_pages=10, include_translation=True, output_mono=False, output_dual=False)
    unit = 700.0
    rem = 20 * unit
    tracker.begin_translation(total_units=rem, remaining_units=rem)

    spk_after_5: float | None = None
    spk_after_10: float | None = None
    for idx in range(10):
        dt = 0.002 * unit  # 2.0 s/kunit
        clock.advance(dt)
        rem -= unit
        tracker.update(
            "translating",
            current=idx + 1,
            total=20,
            remaining_translate_units=rem,
            sample_units=unit,
            sample_dt=dt,
            force_save=True,
        )
        if idx == 4:
            spk_after_5 = tracker._spk()
        if idx == 9:
            spk_after_10 = tracker._spk()

    assert spk_after_5 is not None and spk_after_5 <= 5.5
    assert spk_after_10 is not None and spk_after_10 <= 3.5


def test_14_retypeset_learns_phase_calibration_from_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)
    db, job = _make_db_and_job(tmp_path, job_id="job-rt-cur")
    _save_past_job(
        db,
        job_id="job-rt-hist",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        eta_calibration={
            "typesetting": 0.6,
            "exporting": 0.2,
            "visual_verify": 0.4,
            "layout_metrics": 0.4,
        },
    )
    rt = _JobProgressTracker(db, job, is_retypeset=True, min_save_interval_s=0.0)
    assert rt.prior_source == "history"
    rt.set_plan(total_pages=5, include_translation=False, output_mono=True, output_dual=True)
    rt.update("typesetting", current=0, total=5, force_save=True)
    assert job.eta_basis == "history"
    assert job.estimated_remaining_seconds == pytest.approx(5 * (0.6 + 0.2 + 0.4 + 0.4))

    clock.advance(0.6)
    rt.update("typesetting", current=1, total=5, force_save=True)
    assert job.eta_basis == "measured"


def test_15_measured_sec_per_kunit_saved_without_prior_and_preferred_in_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)

    # A: short job on fast hardware saves prior-free measured_sec_per_kunit (with clamping)
    sub_a = tmp_path / "save"
    sub_a.mkdir()
    db_a, job_a = _make_db_and_job(
        sub_a,
        model_name="plamo-3-translate-2b-Q4_K_M",
        job_id="job-measured-save",
    )
    t_a = _JobProgressTracker(db_a, job_a, min_save_interval_s=0.0)
    assert t_a.prior_spk == pytest.approx(25.0)
    t_a.set_plan(total_pages=2, include_translation=True, output_mono=False, output_dual=False)
    t_a.begin_translation(total_units=3000.0, remaining_units=3000.0)

    # Sample 1: expected=25.0, early clamp floor=2.5s; raw dt=2.0 -> clamped obs=2.5
    clock.advance(2.0)
    t_a.update(
        "translating",
        current=1,
        total=2,
        remaining_translate_units=2000.0,
        sample_units=1000.0,
        sample_dt=2.0,
        force_save=True,
    )
    # Sample 2: expected ~11.919, early clamp floor=1.192; raw dt=2.0 -> obs=2.0
    clock.advance(2.0)
    t_a.update(
        "translating",
        current=2,
        total=2,
        remaining_translate_units=1000.0,
        sample_units=1000.0,
        sample_dt=2.0,
        force_save=True,
    )
    # Total clamped obs = 2.5 + 2.0 = 4.5s over 2000 units -> 2.25 s/kunit (no prior contamination)
    assert job_a.eta_calibration["measured_sec_per_kunit"] == pytest.approx(2.25, abs=0.01)
    assert job_a.eta_calibration["sec_per_kunit"] > 5.0

    # B: history learning prefers measured_sec_per_kunit over sec_per_kunit, and falls back when absent
    sub_b = tmp_path / "prefer"
    sub_b.mkdir()
    db_b, job_b = _make_db_and_job(
        sub_b,
        model_name="plamo-3-translate-2b-Q4_K_M",
        job_id="job-prefer-measured",
    )
    _save_past_job(
        db_b,
        job_id="hist-measured-and-ewma",
        model_name="plamo-3-translate-2b-Q4_K_M",
        eta_calibration={
            "sec_per_kunit": 9.5,
            "measured_sec_per_kunit": 2.25,
            "sampled_kunits": 2.0,
        },
    )
    t_b = _JobProgressTracker(db_b, job_b, min_save_interval_s=0.0)
    assert t_b.prior_source == "history"
    assert t_b.prior_spk == pytest.approx(2.25)

    sub_c = tmp_path / "fallback"
    sub_c.mkdir()
    db_c, job_c = _make_db_and_job(
        sub_c,
        model_name="plamo-3-translate-2b-Q4_K_M",
        job_id="job-fallback-legacy",
    )
    _save_past_job(
        db_c,
        job_id="hist-legacy-only",
        model_name="plamo-3-translate-2b-Q4_K_M",
        eta_calibration={
            "sec_per_kunit": 4.2,
            "sampled_kunits": 5.0,
        },
    )
    t_c = _JobProgressTracker(db_c, job_c, min_save_interval_s=0.0)
    assert t_c.prior_source == "history"
    assert t_c.prior_spk == pytest.approx(4.2)


def test_16_moe_active_params_priority_and_scaling_clamps(tmp_path: Path) -> None:
    # A: MoE active params (-a3b, -A22B, -A2.4B) override total params, with 0.25x..4x prior clamp
    cases = [
        ("Qwen3-30B-A3B-Q4_K_M", 37.5),  # 3B / 2B = 1.5x -> 37.5
        ("DeepSeek-V2-Lite-16B-A2.4B", 30.0),  # 2.4B / 2B = 1.2x -> 30.0
        ("qwen3-235b-a22b-instruct", 100.0),  # 22B / 2B = 11x -> clamped 4x -> 100.0
        ("dense-32b-q4_k_m", 100.0),  # 32B / 2B = 16x -> clamped 4x -> 100.0
        ("tiny-0.2b-q4_k_m", 6.25),  # 0.2B / 2B = 0.1x -> clamped 0.25x -> 6.25
    ]
    for idx, (model_name, expected_spk) in enumerate(cases):
        sub = tmp_path / f"moe_{idx}"
        sub.mkdir()
        db, job = _make_db_and_job(sub, model_name=model_name)
        tracker = _JobProgressTracker(db, job, min_save_interval_s=0.0)
        assert tracker.prior_spk == pytest.approx(expected_spk)

    # B: cross-model history scaling clamps ratio to [0.25, 4.0] and uses active params
    sub_hi = tmp_path / "clamp_hi"
    sub_hi.mkdir()
    db_hi, job_hi = _make_db_and_job(
        sub_hi, model_name="dense-32b-q4_k_m", job_id="cur-32b"
    )
    _save_past_job(
        db_hi,
        job_id="hist-08b",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        eta_calibration={"measured_sec_per_kunit": 2.0, "sampled_kunits": 5.0},
    )
    t_hi = _JobProgressTracker(db_hi, job_hi, min_save_interval_s=0.0)
    assert t_hi.prior_spk == pytest.approx(2.0 * 4.0)

    sub_lo = tmp_path / "clamp_lo"
    sub_lo.mkdir()
    db_lo, job_lo = _make_db_and_job(
        sub_lo, model_name="plamo-3-translate-0.8b-Q4_K_M", job_id="cur-08b"
    )
    _save_past_job(
        db_lo,
        job_id="hist-32b",
        model_name="dense-32b-q4_k_m",
        eta_calibration={"measured_sec_per_kunit": 8.0, "sampled_kunits": 5.0},
    )
    t_lo = _JobProgressTracker(db_lo, job_lo, min_save_interval_s=0.0)
    assert t_lo.prior_spk == pytest.approx(8.0 * 0.25)

    sub_moe = tmp_path / "moe_hist"
    sub_moe.mkdir()
    db_moe, job_moe = _make_db_and_job(
        sub_moe, model_name="custom-1.5b-q4", job_id="cur-1.5b"
    )
    _save_past_job(
        db_moe,
        job_id="hist-moe-30b-a3b",
        model_name="qwen3-30b-a3b-q4_k_m",
        eta_calibration={"measured_sec_per_kunit": 3.0, "sampled_kunits": 5.0},
    )
    t_moe = _JobProgressTracker(db_moe, job_moe, min_save_interval_s=0.0)
    # 1.5B / 3.0B (active) = 0.5x -> 1.5 s/kunit
    assert t_moe.prior_spk == pytest.approx(1.5)


def test_17_eta_basis_history_requires_used_history_elements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _FakeClock()
    monkeypatch.setattr(manager_mod, "monotonic", clock)

    # A: translation job with only stage calibration in history (no translation speed) -> prior
    sub_tr_no_spk = tmp_path / "tr_stage_only"
    sub_tr_no_spk.mkdir()
    db1, job1 = _make_db_and_job(sub_tr_no_spk, job_id="cur-tr-1")
    _save_past_job(
        db1,
        job_id="hist-stage-only",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        eta_calibration={"parsing": 0.5, "typesetting": 0.9},
    )
    t1 = _JobProgressTracker(db1, job1, min_save_interval_s=0.0)
    assert t1.prior_source == "default"
    t1.set_plan(total_pages=5, include_translation=True, output_mono=True, output_dual=True)
    t1.update("parsing", current=0, total=5, force_save=True)
    assert job1.eta_basis == "prior"

    # B: translation job with translation history, but include_translation=False -> prior
    sub_tr_skipped = tmp_path / "tr_skipped"
    sub_tr_skipped.mkdir()
    db2, job2 = _make_db_and_job(sub_tr_skipped, job_id="cur-tr-2")
    _save_past_job(
        db2,
        job_id="hist-tr-only",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        eta_calibration={"measured_sec_per_kunit": 2.0, "sampled_kunits": 5.0},
    )
    t2 = _JobProgressTracker(db2, job2, min_save_interval_s=0.0)
    assert t2.prior_source == "history"
    t2.set_plan(total_pages=5, include_translation=False, output_mono=True, output_dual=True)
    t2.skip_translation()
    t2.update("parsing", current=0, total=5, force_save=True)
    assert job2.eta_basis == "prior"

    # C: retypeset job with only translation speed / parsing history (no retypeset stage) -> prior
    sub_rt_no_stage = tmp_path / "rt_tr_only"
    sub_rt_no_stage.mkdir()
    db3, job3 = _make_db_and_job(sub_rt_no_stage, job_id="cur-rt-1")
    _save_past_job(
        db3,
        job_id="hist-tr-and-parsing",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        eta_calibration={
            "measured_sec_per_kunit": 2.0,
            "sampled_kunits": 5.0,
            "parsing": 0.4,
        },
    )
    rt3 = _JobProgressTracker(db3, job3, is_retypeset=True, min_save_interval_s=0.0)
    assert rt3.prior_source == "default"
    rt3.set_plan(total_pages=5, include_translation=False, output_mono=True, output_dual=True)
    rt3.update("typesetting", current=0, total=5, force_save=True)
    assert job3.eta_basis == "prior"

    # D: retypeset job where only exporting stage is in history respects output_dual plan
    sub_rt_export = tmp_path / "rt_export_only"
    sub_rt_export.mkdir()
    db4, job4 = _make_db_and_job(sub_rt_export, job_id="cur-rt-2")
    _save_past_job(
        db4,
        job_id="hist-export-only",
        model_name="plamo-3-translate-0.8b-Q4_K_M",
        eta_calibration={"exporting": 0.5},
    )
    rt4 = _JobProgressTracker(db4, job4, is_retypeset=True, min_save_interval_s=0.0)
    assert rt4.prior_source == "history"
    rt4.set_plan(total_pages=5, include_translation=False, output_mono=True, output_dual=False)
    rt4.update("typesetting", current=0, total=5, force_save=True)
    assert job4.eta_basis == "prior"
    rt4.set_plan(total_pages=5, include_translation=False, output_mono=True, output_dual=True)
    rt4.update("typesetting", current=0, total=5, force_save=True)
    assert job4.eta_basis == "history"
