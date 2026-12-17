"""Unit tests for GET /api/jobs listing and startup orphan job recovery."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.config import AppConfig
from backend.domain.models import Document, Job, JobState
from backend.jobs.manager import (
    RECOVERY_ERROR_MESSAGE,
    RECOVERY_STAGE_TEXT,
    JobManager,
)
from backend.pdf.validation.preflight import compute_sha256

pytestmark = pytest.mark.unit


def _make_manager(tmp_path: Path) -> tuple[JobManager, Document]:
    cfg = AppConfig(runtime_dir=tmp_path / "runtime")
    cfg.ensure_directories()
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%test\n")
    mgr = JobManager(config=cfg)
    doc = Document(
        id="doc-1",
        original_filename="paper.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=2,
        extractable_Sync_status="ok",
    )
    mgr.db.save_document(doc)
    return mgr, doc


def _make_job(
    job_id: str,
    doc_id: str,
    state: JobState,
    *,
    updated_at: str | None = None,
    cancel_requested: bool = False,
) -> Job:
    ts = updated_at or datetime.now(timezone.utc).isoformat()
    return Job(
        id=job_id,
        document_id=doc_id,
        state=state,
        stage_code=state.value,
        current_stage=state.value,
        cancel_requested=cancel_requested,
        created_at=ts,
        updated_at=ts,
    )


def test_recover_orphaned_jobs_only_touches_orphanable_states(tmp_path: Path) -> None:
    mgr, doc = _make_manager(tmp_path)
    orphanable = {
        JobState.CREATED,
        JobState.PREFLIGHT,
        JobState.PARSING,
        JobState.TRANSLATING,
        JobState.VALIDATING,
        JobState.TYPESETTING,
    }
    non_orphan_before: dict[str, str] = {}
    for idx, state in enumerate(JobState):
        job = _make_job(f"job-{idx:02d}-{state.value}", doc.id, state)
        mgr.db.save_job(job)
        if state not in orphanable:
            non_orphan_before[job.id] = job.model_dump_json()

    recovered = set(mgr.recover_orphaned_jobs())
    assert len(recovered) == len(orphanable)

    for idx, state in enumerate(JobState):
        jid = f"job-{idx:02d}-{state.value}"
        loaded = mgr.db.get_job(jid)
        assert loaded is not None
        if state in orphanable:
            assert jid in recovered
            assert loaded.state == JobState.INTERRUPTED
            assert loaded.stage_code == "interrupted"
            assert loaded.current_stage == RECOVERY_STAGE_TEXT
            assert loaded.error_message == RECOVERY_ERROR_MESSAGE
            assert loaded.recovered_from_state == state.value
        else:
            assert jid not in recovered
            assert loaded.model_dump_json() == non_orphan_before[jid]


def test_recover_orphaned_jobs_skips_active_jobs(tmp_path: Path) -> None:
    mgr, doc = _make_manager(tmp_path)
    job = _make_job("job-active", doc.id, JobState.TRANSLATING)
    mgr.db.save_job(job)
    with mgr._active_lock:
        mgr._active_jobs.add(job.id)
    try:
        assert mgr.recover_orphaned_jobs() == []
    finally:
        with mgr._active_lock:
            mgr._active_jobs.discard(job.id)

    loaded = mgr.db.get_job(job.id)
    assert loaded is not None
    assert loaded.state == JobState.TRANSLATING


def test_recover_orphaned_jobs_cancels_when_cancel_requested(tmp_path: Path) -> None:
    mgr, doc = _make_manager(tmp_path)
    job = _make_job(
        "job-canceling",
        doc.id,
        JobState.TRANSLATING,
        cancel_requested=True,
    )
    mgr.db.save_job(job)

    recovered = mgr.recover_orphaned_jobs()
    assert recovered == ["job-canceling"]
    loaded = mgr.db.get_job(job.id)
    assert loaded is not None
    assert loaded.state == JobState.CANCELED
    assert loaded.recovered_from_state is None


def test_recover_orphaned_jobs_is_idempotent(tmp_path: Path) -> None:
    mgr, doc = _make_manager(tmp_path)
    job = _make_job("job-1", doc.id, JobState.PARSING)
    mgr.db.save_job(job)

    first = mgr.recover_orphaned_jobs()
    assert first == ["job-1"]
    after_first = mgr.db.get_job("job-1")
    assert after_first is not None

    second = mgr.recover_orphaned_jobs()
    assert second == []
    after_second = mgr.db.get_job("job-1")
    assert after_second is not None
    assert after_second.updated_at == after_first.updated_at


def test_create_app_lifespan_recovers_orphaned_jobs_when_enabled(tmp_path: Path) -> None:
    mgr1, doc1 = _make_manager(tmp_path / "enabled")
    mgr1.db.save_job(_make_job("job-en", doc1.id, JobState.TRANSLATING))
    app1 = create_app(config=mgr1.config, job_manager=mgr1, session_token="t")
    with TestClient(app1):
        pass
    assert mgr1.db.get_job("job-en").state == JobState.INTERRUPTED

    mgr2, doc2 = _make_manager(tmp_path / "disabled")
    mgr2.db.save_job(_make_job("job-dis", doc2.id, JobState.TRANSLATING))
    app2 = create_app(
        config=mgr2.config,
        job_manager=mgr2,
        session_token="t",
        recover_orphaned_jobs_on_startup=False,
    )
    with TestClient(app2):
        pass
    assert mgr2.db.get_job("job-dis").state == JobState.TRANSLATING


def test_list_jobs_endpoint_ordering_limit_filter_validation_and_malformed_row(
    tmp_path: Path,
) -> None:
    mgr, doc = _make_manager(tmp_path)
    base = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
    mgr.db.save_job(
        _make_job(
            "job-old-done",
            doc.id,
            JobState.COMPLETED,
            updated_at=(base + timedelta(minutes=1)).isoformat(),
        )
    )
    mgr.db.save_job(
        _make_job(
            "job-mid-active",
            doc.id,
            JobState.TRANSLATING,
            updated_at=(base + timedelta(minutes=2)).isoformat(),
        )
    )
    mgr.db.save_job(
        _make_job(
            "job-new-done",
            doc.id,
            JobState.COMPLETED,
            updated_at=(base + timedelta(minutes=3)).isoformat(),
        )
    )

    # Inject a malformed row directly into sqlite
    with mgr.db._connect() as conn:
        conn.execute(
            "INSERT INTO jobs (id, document_id, state, payload_json, updated_at) VALUES (?, ?, ?, ?, ?)",
            (
                "job-corrupt",
                doc.id,
                "completed",
                json.dumps({"broken": True}),
                (base + timedelta(minutes=0)).isoformat(),
            ),
        )

    app = create_app(
        config=mgr.config,
        job_manager=mgr,
        session_token="tok-1",
        recover_orphaned_jobs_on_startup=False,
    )
    client = TestClient(app, base_url="http://127.0.0.1:8080")
    headers = {"X-PaperBridge-Token": "tok-1"}

    # 6. limit=2 returns descending updated_at with document_filename and is_active=False
    resp = client.get("/api/jobs?limit=2", headers=headers)
    assert resp.status_code == 200
    items = resp.json()
    assert [it["id"] for it in items] == ["job-new-done", "job-mid-active"]
    assert all(it["document_filename"] == "paper.pdf" for it in items)
    assert all(it["is_active"] is False for it in items)

    # 7. active_only=true filters to active pipeline states
    resp_active = client.get("/api/jobs?active_only=true", headers=headers)
    assert resp_active.status_code == 200
    assert [it["id"] for it in resp_active.json()] == ["job-mid-active"]

    # 8. limit bounds
    assert client.get("/api/jobs?limit=0", headers=headers).status_code == 422
    assert client.get("/api/jobs?limit=51", headers=headers).status_code == 422

    # 9. missing token is rejected
    assert client.get("/api/jobs").status_code != 200

    # 10. malformed row is skipped when full list is fetched
    resp_all = client.get("/api/jobs?limit=10", headers=headers)
    assert resp_all.status_code == 200
    assert [it["id"] for it in resp_all.json()] == [
        "job-new-done",
        "job-mid-active",
        "job-old-done",
    ]
