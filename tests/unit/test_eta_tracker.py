"""Unit tests for character-weighted unified _JobProgressTracker ETA estimation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import backend.jobs.manager as manager_mod
from backend.domain.models import Document, Job, TranslationJobConfig
from backend.jobs.manager import (
    ETA_BLOCK_OVERHEAD_UNITS,
    ETA_DEFAULT_SEC_PER_KUNIT,
    ETA_DEFAULT_UNITS_PER_PAGE,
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
        id="job-eta-1",
        document_id=doc.id,
        config=TranslationJobConfig(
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

    expected_tr = 10 * ETA_DEFAULT_UNITS_PER_PAGE / 1000.0 * ETA_DEFAULT_SEC_PER_KUNIT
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

    # Prior at parsing c=0: translation u=0.30 (1200s), other stages u=0.35 (192s)
    tracker.update("parsing", current=0, total=10, force_save=True)
    assert job.eta_basis == "prior"
    assert job.estimated_remaining_seconds == pytest.approx(1392.0)
    assert job.eta_low_seconds == pytest.approx(964.8)
    assert job.eta_high_seconds == pytest.approx(1819.2)
    assert job.eta_high_seconds / job.eta_low_seconds < 2.0

    # Measured per-page parsing (c=1) lowers current stage u from 0.35 to 0.20
    clock.advance(3.0)
    tracker.update("parsing", current=1, total=10, force_save=True)
    assert job.eta_basis == "measured"
    assert job.eta_low_seconds is not None and job.eta_high_seconds is not None
    assert job.eta_low_seconds <= job.estimated_remaining_seconds <= job.eta_high_seconds

    # During translating, relative interval width narrows monotonically as samples grow and hits 0.08 floor
    db2, job2 = _make_db_and_job(tmp_path, output_mono=False, output_dual=False)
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
