"""Unit tests for idempotent job resume behavior across all 12 JobState values."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import backend.jobs.manager as manager_mod
from backend.api.app import create_app
from backend.config import AppConfig
from backend.domain.models import (
    Block,
    BlockKind,
    BlockStatus,
    Document,
    Job,
    JobState,
    ProtectionRegion,
    TranslationJobConfig,
)
from backend.jobs.manager import JobManager
from backend.pdf.adapters.base import PdfEngineAdapter
from backend.pdf.validation.preflight import compute_sha256
from backend.pdf.validation.visual_diff import PageVisualComparisonReport
from backend.translation.adapters.base import (
    TranslationAdapter,
    TranslationAdapterResponse,
)
from backend.translation.prompts.pfml3 import HistoryPair

pytestmark = pytest.mark.unit


class _StubPdfAdapter(PdfEngineAdapter):
    adapter_name = "stub-pdf"
    adapter_version = "1.0"

    def __init__(
        self,
        *,
        typeset_started_event: threading.Event | None = None,
        unblock_typeset_event: threading.Event | None = None,
    ) -> None:
        self.parse_calls = 0
        self.typeset_calls = 0
        self.typeset_started_event = typeset_started_event
        self.unblock_typeset_event = unblock_typeset_event

    def parse_and_extract_blocks(
        self,
        document: Document,
        page_indices: list[int],
        manual_regions: list[ProtectionRegion],
        job_config: TranslationJobConfig,
        **kwargs: Any,
    ) -> list[Block]:
        self.parse_calls += 1
        return [
            Block(
                id=f"{document.id}:page-1:block-1",
                document_id=document.id,
                page_index=0,
                block_index=0,
                bbox=[50.0, 50.0, 300.0, 90.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Parsed paragraph.",
                status=BlockStatus.PENDING,
            )
        ]

    def typeset_and_export(
        self,
        document: Document,
        blocks: list[Block],
        page_indices: list[int],
        mono_output_path: Path | None,
        dual_output_path: Path | None,
        job_id: str,
        job_config: TranslationJobConfig,
        manual_regions: list[ProtectionRegion] | None = None,
        **kwargs: Any,
    ) -> tuple[list[Block], list[Any]]:
        self.typeset_calls += 1
        if self.typeset_started_event is not None:
            self.typeset_started_event.set()
        if self.unblock_typeset_event is not None:
            self.unblock_typeset_event.wait(timeout=5.0)
        if mono_output_path is not None:
            mono_output_path.parent.mkdir(parents=True, exist_ok=True)
            mono_output_path.write_bytes(b"%PDF-1.4\n%stub-mono\n")
        if dual_output_path is not None:
            dual_output_path.parent.mkdir(parents=True, exist_ok=True)
            dual_output_path.write_bytes(b"%PDF-1.4\n%stub-dual\n")
        return blocks, []

    def verify_preservation(
        self,
        document: Document,
        output_pdf_path: Path,
        blocks: list[Block],
        page_indices: list[int],
        manual_regions: list[ProtectionRegion],
        is_roundtrip_only: bool = False,
        **kwargs: Any,
    ) -> list[PageVisualComparisonReport]:
        return [
            PageVisualComparisonReport(
                page_index=p,
                dpi=150,
                all_protected_regions_preserved=True,
                non_translated_background_diff_ratio=0.0,
                full_page_diff_ratio=0.0,
                semantic_accuracy_guaranteed=True,
                protected_region_results=[],
            )
            for p in page_indices
        ]


class _CountingTranslationAdapter(TranslationAdapter):
    adapter_version = "stub-trans-1.0"
    prompt_version = "pfml3-v1"
    is_mock = True

    def __init__(self, *, translate_started_event: threading.Event | None = None, unblock_event: threading.Event | None = None) -> None:
        self.calls: list[str] = []
        self.translate_started_event = translate_started_event
        self.unblock_event = unblock_event

    def check_health(self) -> dict[str, str | bool | None]:
        return {"status": "connected", "model_name": "stub-mock"}

    def translate_segment(
        self,
        source_text: str,
        source_lang: str = "en",
        target_lang: str = "ja",
        form: str = "plain",
        context: str | None = None,
        history: list[HistoryPair] | None = None,
        glossary_entries: list[Any] | None = None,
        context_budget_tokens: int = 8192,
    ) -> TranslationAdapterResponse:
        self.calls.append(source_text)
        if self.translate_started_event is not None:
            self.translate_started_event.set()
        if self.unblock_event is not None:
            self.unblock_event.wait(timeout=5.0)
        translated = f"翻訳済み: {source_text}"
        return TranslationAdapterResponse(
            translated_text=translated,
            raw_output=translated,
            prompt_used=source_text,
            model_name="stub-mock",
            quantization="Q4_K_M",
            finish_reason="stop",
            is_mock=True,
        )


def _build_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    initial_state: JobState,
    seed_blocks: list[Block] | None = None,
    only_roundtrip_preservation: bool = False,
    pause_for_review: bool = False,
    translation_adapter: _CountingTranslationAdapter | None = None,
) -> tuple[JobManager, Document, Job, _StubPdfAdapter, _CountingTranslationAdapter]:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    cfg.ensure_directories()

    pdf_path = cfg.runtime_dir / "uploads" / "doc-test-1.pdf"
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")
    pdf_sha = compute_sha256(pdf_path)

    pdf_adapter = _StubPdfAdapter()
    trans_adapter = translation_adapter or _CountingTranslationAdapter()
    mgr = JobManager(
        config=cfg,
        pdf_adapter=pdf_adapter,
        translation_adapter=trans_adapter,
    )
    monkeypatch.setattr(
        manager_mod.JobManager,
        "_compute_layout_regression_report",
        staticmethod(lambda **kwargs: None),
    )

    doc = Document(
        id="doc-test-1",
        original_filename="paper.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=pdf_sha,
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
        extractable_Sync_status="ok",
    )
    mgr.db.save_document(doc)

    if seed_blocks is not None:
        mgr.db.save_blocks(doc.id, seed_blocks)

    job_cfg = TranslationJobConfig(
        use_mock_translator=True,
        output_mono_pdf=True,
        output_dual_pdf=False,
        only_roundtrip_preservation=only_roundtrip_preservation,
        pause_for_review=pause_for_review,
    )
    job = Job(
        id="job-test-1",
        document_id=doc.id,
        state=initial_state,
        current_stage=initial_state.value,
        stage_code=initial_state.value,
        config=job_cfg,
        original_sha256=pdf_sha,
        is_mock_run=True,
        total_pages=1,
        total_blocks=len(seed_blocks or []),
    )
    mgr.db.save_job(job)
    return mgr, doc, job, pdf_adapter, trans_adapter


def _seed_two_blocks(doc_id: str, *, first_translated: bool = False) -> list[Block]:
    b1 = Block(
        id=f"{doc_id}:page-1:block-1",
        document_id=doc_id,
        page_index=0,
        block_index=0,
        bbox=[50.0, 50.0, 300.0, 90.0],
        kind=BlockKind.PARAGRAPH,
        source_text="First sentence.",
        status=BlockStatus.TRANSLATED if first_translated else BlockStatus.PENDING,
        translation_text="最初の文。" if first_translated else None,
        translation_is_mock=True if first_translated else False,
    )
    b2 = Block(
        id=f"{doc_id}:page-1:block-2",
        document_id=doc_id,
        page_index=0,
        block_index=1,
        bbox=[50.0, 110.0, 300.0, 150.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Second sentence.",
        status=BlockStatus.PENDING,
    )
    return [b1, b2]


@pytest.mark.parametrize(
    "terminal_state",
    [JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS],
)
def test_resume_completed_jobs_is_noop_and_does_not_spawn_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal_state: JobState,
) -> None:
    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=terminal_state,
        seed_blocks=_seed_two_blocks(doc_id="doc-test-1", first_translated=True),
    )

    spawned_threads: list[Any] = []
    monkeypatch.setattr(
        manager_mod,
        "Thread",
        lambda *a, **kw: spawned_threads.append((a, kw)) or (_ for _ in ()).throw(AssertionError("Thread must not start")),
    )

    res_direct = mgr.run_job(job.id, resume=True)
    assert res_direct.state == terminal_state
    assert pdf_adapter.parse_calls == 0
    assert pdf_adapter.typeset_calls == 0
    assert trans_adapter.calls == []
    assert spawned_threads == []

    app = create_app(config=mgr.config, job_manager=mgr, session_token="tok-1")
    client = TestClient(app, base_url="http://127.0.0.1:8080")
    for bg in ("false", "true"):
        resp = client.post(
            f"/api/jobs/{job.id}/resume?background={bg}",
            headers={"X-PaperBridge-Token": "tok-1"},
        )
        assert resp.status_code == 200
        assert resp.json()["state"] == terminal_state.value
    assert spawned_threads == []
    assert trans_adapter.calls == []


def test_resume_translating_while_active_is_noop_200_and_does_not_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.TRANSLATING,
        seed_blocks=_seed_two_blocks("doc-test-1"),
    )

    spawned_threads: list[Any] = []
    monkeypatch.setattr(
        manager_mod,
        "Thread",
        lambda *a, **kw: spawned_threads.append((a, kw)) or (_ for _ in ()).throw(AssertionError("Thread must not start")),
    )

    with mgr._active_lock:
        mgr._active_jobs.add(job.id)
        mgr._active_doc_ops[doc.id] = ("translation_job", job.id)

    try:
        res_direct = mgr.run_job(job.id, resume=True)
        assert res_direct.id == job.id
        assert res_direct.state == JobState.TRANSLATING
        assert trans_adapter.calls == []
        assert pdf_adapter.typeset_calls == 0

        app = create_app(config=mgr.config, job_manager=mgr, session_token="tok-1")
        client = TestClient(app, base_url="http://127.0.0.1:8080")
        for bg in ("false", "true"):
            resp = client.post(
                f"/api/jobs/{job.id}/resume?background={bg}",
                headers={"X-PaperBridge-Token": "tok-1"},
            )
            assert resp.status_code == 200
            assert resp.json()["id"] == job.id
            assert resp.json()["state"] == "translating"
        assert spawned_threads == []
    finally:
        with mgr._active_lock:
            mgr._active_doc_ops.pop(doc.id, None)
            mgr._active_jobs.discard(job.id)

    # Also verify when only _active_jobs contains job_id (e.g. without _active_doc_ops entry)
    with mgr._active_lock:
        mgr._active_jobs.add(job.id)
    try:
        res_only_set = mgr.run_job(job.id, resume=True)
        assert res_only_set.id == job.id
        assert res_only_set.state == JobState.TRANSLATING
        assert spawned_threads == []
    finally:
        with mgr._active_lock:
            mgr._active_jobs.discard(job.id)


def test_resume_same_document_other_operation_returns_409_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, doc, job, _, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.INTERRUPTED,
        seed_blocks=_seed_two_blocks("doc-test-1"),
    )
    app = create_app(config=mgr.config, job_manager=mgr, session_token="tok-1")
    client = TestClient(app, base_url="http://127.0.0.1:8080")

    for active_op in (("parse_document", None), ("translation_job", "job-other-999")):
        with mgr._active_lock:
            mgr._active_doc_ops[doc.id] = active_op
        try:
            with pytest.raises(RuntimeError, match="JobConflict"):
                mgr.run_job(job.id, resume=True)

            resp = client.post(
                f"/api/jobs/{job.id}/resume",
                headers={"X-PaperBridge-Token": "tok-1"},
            )
            assert resp.status_code == 409
            assert "JobConflict" in resp.json()["detail"]
        finally:
            with mgr._active_lock:
                mgr._active_doc_ops.pop(doc.id, None)

    assert trans_adapter.calls == []


@pytest.mark.parametrize(
    ("frozen_state", "with_existing_blocks", "expect_translate_calls", "expect_parse_calls"),
    [
        (JobState.PREFLIGHT, False, 1, 1),
        (JobState.PREFLIGHT, True, 1, 1),
        (JobState.PARSING, False, 1, 1),
        (JobState.PARSING, True, 1, 1),
        (JobState.TRANSLATING, True, 1, 0),
        (JobState.VALIDATING, True, 0, 0),
        (JobState.TYPESETTING, True, 0, 0),
    ],
)
def test_resume_frozen_pipeline_states_recover_without_invalid_transition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen_state: JobState,
    with_existing_blocks: bool,
    expect_translate_calls: int,
    expect_parse_calls: int,
) -> None:
    seed = (
        _seed_two_blocks(
            "doc-test-1",
            first_translated=frozen_state in (JobState.TRANSLATING, JobState.VALIDATING, JobState.TYPESETTING),
        )
        if with_existing_blocks
        else None
    )
    if seed is not None and frozen_state in (JobState.VALIDATING, JobState.TYPESETTING):
        for blk in seed:
            blk.status = BlockStatus.TRANSLATED
            blk.translation_text = "翻訳済み"
            blk.translation_is_mock = True

    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=frozen_state,
        seed_blocks=seed,
    )
    assert not mgr.is_job_active(job.id)

    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert pdf_adapter.parse_calls == expect_parse_calls
    assert pdf_adapter.typeset_calls == 1
    assert len(trans_adapter.calls) == expect_translate_calls
    if frozen_state == JobState.TRANSLATING:
        assert trans_adapter.calls == ["Second sentence."]
    assert not mgr.is_job_active(job.id)
    assert not mgr.has_active_document_operation(doc.id)


@pytest.mark.parametrize(
    "resumable_state",
    [JobState.INTERRUPTED, JobState.FAILED, JobState.CANCELED, JobState.CREATED],
)
def test_resume_interrupted_failed_canceled_created_succeeds_and_clears_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resumable_state: JobState,
) -> None:
    seed = (
        None
        if resumable_state == JobState.CREATED
        else _seed_two_blocks("doc-test-1", first_translated=True)
    )
    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=resumable_state,
        seed_blocks=seed,
    )
    job.cancel_requested = True
    mgr.db.save_job(job)
    mgr._cancel_flags[job.id] = threading.Event()
    mgr._cancel_flags[job.id].set()
    mgr._interrupt_flags[job.id] = threading.Event()
    mgr._interrupt_flags[job.id].set()

    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert resumed.cancel_requested is False
    assert not mgr._cancel_flags[job.id].is_set()
    assert not mgr._interrupt_flags[job.id].is_set()
    assert pdf_adapter.typeset_calls == 1
    assert len(trans_adapter.calls) == 1


@pytest.mark.parametrize("only_roundtrip", [False, True])
def test_resume_awaiting_review_advances_to_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    only_roundtrip: bool,
) -> None:
    """awaiting_review uses POST /resume (resume=True) as its continuation path."""
    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.AWAITING_REVIEW,
        seed_blocks=_seed_two_blocks("doc-test-1", first_translated=False),
        only_roundtrip_preservation=only_roundtrip,
        pause_for_review=True,
    )

    app = create_app(config=mgr.config, job_manager=mgr, session_token="tok-1")
    client = TestClient(app, base_url="http://127.0.0.1:8080")
    resp = client.post(
        f"/api/jobs/{job.id}/resume",
        headers={"X-PaperBridge-Token": "tok-1"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["state"] == JobState.COMPLETED.value
    assert pdf_adapter.parse_calls == 0
    assert pdf_adapter.typeset_calls == 1
    if only_roundtrip:
        assert trans_adapter.calls == []
    else:
        assert trans_adapter.calls == ["First sentence.", "Second sentence."]


def test_parallel_resume_runs_worker_strictly_once_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    unblock = threading.Event()
    adapter = _CountingTranslationAdapter(
        translate_started_event=started,
        unblock_event=unblock,
    )
    mgr, doc, job, pdf_adapter, _ = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.TRANSLATING,
        seed_blocks=_seed_two_blocks("doc-test-1", first_translated=True),
        translation_adapter=adapter,
    )

    worker_runs = 0
    worker_lock = threading.Lock()
    orig_unlocked = mgr._run_job_unlocked

    def spy_unlocked(*args: Any, **kwargs: Any) -> Job:
        nonlocal worker_runs
        with worker_lock:
            worker_runs += 1
        return orig_unlocked(*args, **kwargs)

    monkeypatch.setattr(mgr, "_run_job_unlocked", spy_unlocked)

    barrier = threading.Barrier(2)
    results: list[Job] = []
    errors: list[BaseException] = []

    def invoke() -> None:
        try:
            barrier.wait(timeout=5.0)
            results.append(mgr.run_job(job.id, resume=True))
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    t1 = threading.Thread(target=invoke)
    t2 = threading.Thread(target=invoke)
    t1.start()
    t2.start()

    assert started.wait(timeout=5.0)
    # Give the second thread a moment to hit the active lock check while worker 1 is inside translate_segment
    unblock.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert errors == []
    assert len(results) == 2
    assert worker_runs == 1
    assert adapter.calls == ["Second sentence."]
    assert pdf_adapter.typeset_calls == 1
    final_job = mgr.db.get_job(job.id)
    assert final_job is not None
    assert final_job.state == JobState.COMPLETED


def test_parallel_resume_background_api_spawns_only_one_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    unblock = threading.Event()
    adapter = _CountingTranslationAdapter(
        translate_started_event=started,
        unblock_event=unblock,
    )
    mgr, doc, job, pdf_adapter, _ = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.TRANSLATING,
        seed_blocks=_seed_two_blocks("doc-test-1", first_translated=True),
        translation_adapter=adapter,
    )
    app = create_app(config=mgr.config, job_manager=mgr, session_token="tok-1")
    client = TestClient(app, base_url="http://127.0.0.1:8080")

    worker_runs = 0
    worker_lock = threading.Lock()
    orig_unlocked = mgr._run_job_unlocked

    def spy_unlocked(*args: Any, **kwargs: Any) -> Job:
        nonlocal worker_runs
        with worker_lock:
            worker_runs += 1
        return orig_unlocked(*args, **kwargs)

    monkeypatch.setattr(mgr, "_run_job_unlocked", spy_unlocked)

    barrier = threading.Barrier(2)
    responses: list[Any] = []

    def post_resume() -> None:
        barrier.wait(timeout=5.0)
        responses.append(
            client.post(
                f"/api/jobs/{job.id}/resume?background=true",
                headers={"X-PaperBridge-Token": "tok-1"},
            )
        )

    t1 = threading.Thread(target=post_resume)
    t2 = threading.Thread(target=post_resume)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(responses) == 2
    assert all(r.status_code == 200 for r in responses)
    assert started.wait(timeout=5.0)
    unblock.set()

    # Wait for background worker to finish and release lock
    deadline = threading.Event()
    for _ in range(100):
        if not mgr.is_job_active(job.id):
            break
        deadline.wait(0.02)

    assert worker_runs == 1
    assert adapter.calls == ["Second sentence."]
    assert pdf_adapter.typeset_calls == 1
    final_job = mgr.db.get_job(job.id)
    assert final_job is not None
    assert final_job.state == JobState.COMPLETED


def test_partial_retranslate_on_completed_job_is_not_treated_as_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed_two_blocks("doc-test-1", first_translated=True)
    seed[1].status = BlockStatus.TRANSLATED
    seed[1].translation_text = "二番目の文。"
    seed[1].translation_is_mock = True

    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.COMPLETED,
        seed_blocks=seed,
    )
    updated = mgr.run_job(job.id, resume=True, target_block_ids={seed[1].id})
    assert updated.state == JobState.COMPLETED
    assert trans_adapter.calls == ["Second sentence."]
    assert pdf_adapter.typeset_calls == 1


@pytest.mark.parametrize("frozen_state", [JobState.PREFLIGHT, JobState.PARSING])
def test_resume_frozen_preflight_or_parsing_reparses_and_preserves_existing_translations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen_state: JobState,
) -> None:
    existing_translated = Block(
        id="doc-test-1:page-1:block-1",
        document_id="doc-test-1",
        page_index=0,
        block_index=0,
        bbox=[50.0, 50.0, 300.0, 90.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Parsed paragraph.",
        status=BlockStatus.TRANSLATED,
        translation_text="解析済みの翻訳。",
        translation_is_mock=True,
    )
    mgr, _, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=frozen_state,
        seed_blocks=[existing_translated],
    )
    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert pdf_adapter.parse_calls == 1
    assert pdf_adapter.typeset_calls == 1
    assert trans_adapter.calls == []
    assert resumed.execution_provenance["reused_existing_blocks"] == 1
    assert resumed.execution_provenance["newly_inferenced_blocks"] == 0


@pytest.mark.parametrize("frozen_state", [JobState.VALIDATING, JobState.TYPESETTING])
@pytest.mark.parametrize("incomplete_kind", ["pending", "needs_retranslation"])
def test_resume_frozen_validating_or_typesetting_with_incomplete_blocks_enters_translation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen_state: JobState,
    incomplete_kind: str,
) -> None:
    seed = _seed_two_blocks("doc-test-1", first_translated=True)
    if incomplete_kind == "needs_retranslation":
        seed[1].status = BlockStatus.TRANSLATED
        seed[1].translation_text = "古い訳文。"
        seed[1].translation_is_mock = True
        seed[1].needs_retranslation = True

    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=frozen_state,
        seed_blocks=seed,
    )
    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert pdf_adapter.parse_calls == 0
    assert pdf_adapter.typeset_calls == 1
    assert trans_adapter.calls == ["Second sentence."]
    assert resumed.execution_provenance["translation_stage_skipped"] is False
    assert resumed.execution_provenance["newly_inferenced_blocks"] == 1
    assert resumed.execution_provenance["reused_existing_blocks"] == 1
    assert resumed.execution_provenance["resumed"] is True
    assert resumed.eta_calibration["was_resumed"] == 1
    assert not mgr.is_job_active(job.id)
    assert not mgr.has_active_document_operation(doc.id)


@pytest.mark.parametrize("frozen_state", [JobState.VALIDATING, JobState.TYPESETTING])
def test_resume_skip_translation_provenance_reflects_reuse_and_inherits_prior_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen_state: JobState,
) -> None:
    seed = _seed_two_blocks("doc-test-1", first_translated=True)
    seed[1].status = BlockStatus.TRANSLATED
    seed[1].translation_text = "二番目の文。"
    seed[1].translation_is_mock = True

    # Case 1: Empty prior execution_provenance (frozen before Stage 13)
    mgr, _, job, _, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=frozen_state,
        seed_blocks=seed,
    )
    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert trans_adapter.calls == []
    prov = resumed.execution_provenance
    assert prov["adapter_name"] == "mock"
    assert prov["engine_process"] != "none (roundtrip preservation)"
    assert "reused" in prov["engine_process"]
    assert prov["endpoint_url"] == "in-process://mock"
    assert prov["compute_backend"] == "mock (no GPU/CPU LLM)"
    assert prov["reused_existing_blocks"] == 2
    assert prov["newly_inferenced_blocks"] == 0
    assert prov["llm_api_calls_made"] == 0
    assert prov["translation_stage_skipped"] is True
    assert prov["reused_from_previous_provenance"] is False

    # Case 2: Populated prior execution_provenance is inherited and marked reused
    job_with_prev = mgr.db.get_job(job.id)
    assert job_with_prev is not None
    job_with_prev.state = frozen_state
    job_with_prev.execution_provenance = {
        "adapter_name": "plamo_llama_cpp",
        "engine_process": "llama-server.exe (PID 4242)",
        "endpoint_url": "http://127.0.0.1:18082/v1",
        "compute_backend": "Vulkan",
        "model_display_name": "PLaMo-2B",
        "model_file": "plamo-2b.gguf",
        "model_sha256": "deadbeef1234",
    }
    mgr.db.save_job(job_with_prev)

    resumed2 = mgr.run_job(job.id, resume=True)
    assert resumed2.state == JobState.COMPLETED
    prov2 = resumed2.execution_provenance
    assert prov2["adapter_name"] == "plamo_llama_cpp"
    assert "llama-server.exe (PID 4242)" in prov2["engine_process"]
    assert "reused" in prov2["engine_process"]
    assert prov2["endpoint_url"] == "http://127.0.0.1:18082/v1"
    assert prov2["compute_backend"] == "Vulkan"
    assert prov2["model_display_name"] == "PLaMo-2B"
    assert prov2["model_file"] == "plamo-2b.gguf"
    assert prov2["model_sha256"] == "deadbeef1234"
    assert prov2["reused_existing_blocks"] == 2
    assert prov2["translation_stage_skipped"] is True
    assert prov2["reused_from_previous_provenance"] is True


def test_resume_while_retypeset_active_for_same_job_is_noop_200(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = _seed_two_blocks("doc-test-1", first_translated=True)
    seed[1].status = BlockStatus.TRANSLATED
    seed[1].translation_text = "二番目の文。"
    seed[1].translation_is_mock = True

    mgr, doc, job, _, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.COMPLETED,
        seed_blocks=seed,
    )
    started = threading.Event()
    unblock = threading.Event()
    blocking_pdf = _StubPdfAdapter(
        typeset_started_event=started,
        unblock_typeset_event=unblock,
    )
    mgr.pdf_adapter = blocking_pdf

    retypeset_errors: list[BaseException] = []
    retypeset_results: list[dict[str, Any]] = []

    def _run_retypeset() -> None:
        try:
            retypeset_results.append(mgr.retypeset_job(job.id))
        except BaseException as exc:  # pragma: no cover
            retypeset_errors.append(exc)

    rt_thread = threading.Thread(target=_run_retypeset)
    rt_thread.start()
    assert started.wait(timeout=5.0)

    spawned_threads: list[Any] = []
    monkeypatch.setattr(
        manager_mod,
        "Thread",
        lambda *a, **kw: spawned_threads.append((a, kw)) or (_ for _ in ()).throw(AssertionError("Thread must not start")),
    )

    try:
        noop_direct = mgr.run_job(job.id, resume=True)
        assert noop_direct.id == job.id

        app = create_app(config=mgr.config, job_manager=mgr, session_token="tok-1")
        client = TestClient(app, base_url="http://127.0.0.1:8080")
        for bg in ("false", "true"):
            resp = client.post(
                f"/api/jobs/{job.id}/resume?background={bg}",
                headers={"X-PaperBridge-Token": "tok-1"},
            )
            assert resp.status_code == 200
            assert resp.json()["id"] == job.id

        assert spawned_threads == []
        assert blocking_pdf.typeset_calls == 1
        assert trans_adapter.calls == []
    finally:
        unblock.set()
        rt_thread.join(timeout=5.0)

    assert retypeset_errors == []
    assert len(retypeset_results) == 1
    assert not mgr.is_job_active(job.id)
    assert not mgr.has_active_document_operation(doc.id)


def test_background_resume_thread_start_failure_rolls_back_reservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.INTERRUPTED,
        seed_blocks=_seed_two_blocks("doc-test-1", first_translated=True),
    )

    class _FailingStartThread:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(manager_mod, "Thread", _FailingStartThread)
    with pytest.raises(RuntimeError, match="can't start new thread"):
        mgr.resume_job(job.id, background=True)

    assert not mgr.is_job_active(job.id)
    assert not mgr.has_active_document_operation(doc.id)

    def _failing_ctor(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("thread allocation failed")

    monkeypatch.setattr(manager_mod, "Thread", _failing_ctor)
    with pytest.raises(RuntimeError, match="thread allocation failed"):
        mgr.resume_job(job.id, background=True)

    assert not mgr.is_job_active(job.id)
    assert not mgr.has_active_document_operation(doc.id)

    # Reservation was cleanly rolled back so a subsequent resume succeeds
    resumed = mgr.resume_job(job.id, background=False)
    assert resumed.state == JobState.COMPLETED
    assert trans_adapter.calls == ["Second sentence."]
    assert pdf_adapter.typeset_calls == 1


@pytest.mark.parametrize("frozen_state", [JobState.VALIDATING, JobState.TYPESETTING])
def test_resume_skip_real_translations_in_mock_env_sets_is_mock_false_and_avoids_unverified_adapter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen_state: JobState,
) -> None:
    seed = _seed_two_blocks("doc-test-1", first_translated=True)
    seed[0].translation_is_mock = False
    seed[0].translation_provenance = "llm_inference"
    seed[1].status = BlockStatus.TRANSLATED
    seed[1].translation_text = "二番目の文。"
    seed[1].translation_is_mock = False
    seed[1].translation_provenance = "llm_inference"

    mgr, doc, job, _, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=frozen_state,
        seed_blocks=seed,
    )
    assert trans_adapter.is_mock is True

    # Case A: Prior real provenance exists, resumed in mock environment -> is_mock must be False
    job_with_real_prov = mgr.db.get_job(job.id)
    assert job_with_real_prov is not None
    job_with_real_prov.execution_provenance = {
        "adapter_name": "plamo_llama_cpp",
        "engine_process": "llama-server.exe (PID 777)",
        "endpoint_url": "http://127.0.0.1:18082/v1",
        "compute_backend": "Vulkan",
        "model_file": "plamo-2b.gguf",
        "is_mock": False,
    }
    mgr.db.save_job(job_with_real_prov)

    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert trans_adapter.calls == []
    assert resumed.is_mock_run is False
    prov = resumed.execution_provenance
    assert prov["is_mock"] is False
    assert prov["adapter_name"] == "plamo_llama_cpp"
    assert prov["translation_stage_skipped"] is True

    # Case B: Empty prior provenance + mixed (real + mock) blocks -> is_mock is False (only True when all mock)
    # and adapter_name does NOT hardcode unverified 'plamo_llama_cpp' or 'mock'
    seed[1].translation_is_mock = True
    mgr.db.save_blocks(doc.id, seed)
    job_empty_prov = mgr.db.get_job(job.id)
    assert job_empty_prov is not None
    job_empty_prov.state = frozen_state
    job_empty_prov.execution_provenance = {}
    mgr.db.save_job(job_empty_prov)

    resumed_empty = mgr.run_job(job.id, resume=True)
    assert resumed_empty.state == JobState.COMPLETED
    assert trans_adapter.calls == []
    assert resumed_empty.is_mock_run is False
    prov_empty = resumed_empty.execution_provenance
    assert prov_empty["is_mock"] is False
    assert prov_empty["adapter_name"] == "reused_prior_translation"
    assert prov_empty["endpoint_url"] == "reused_prior_translation"
    assert prov_empty["compute_backend"] == "reused_prior_translation"
    assert prov_empty["model_file"] == resumed_empty.config.model_name
    assert prov_empty["reused_from_previous_provenance"] is False


@pytest.mark.parametrize("frozen_state", [JobState.VALIDATING, JobState.TYPESETTING])
def test_resume_skip_clears_transient_block_warnings_and_sets_reused_block_provenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen_state: JobState,
) -> None:
    b1 = Block(
        id="doc-test-1:page-1:block-1",
        document_id="doc-test-1",
        page_index=0,
        block_index=0,
        bbox=[50.0, 50.0, 300.0, 90.0],
        kind=BlockKind.PARAGRAPH,
        source_text="First sentence.",
        status=BlockStatus.TRANSLATED,
        translation_text="最初の文。",
        translation_is_mock=True,
        translation_provenance="llm_inference",
        warnings=["ABNORMAL_REPETITION", "NUMERIC_VALUE_MISMATCH", "CUSTOM_NON_TRANSIENT_NOTE"],
    )
    b2 = Block(
        id="doc-test-1:page-1:block-2",
        document_id="doc-test-1",
        page_index=0,
        block_index=1,
        bbox=[50.0, 110.0, 300.0, 150.0],
        kind=BlockKind.ISOLATED_FORMULA,
        source_text="E = mc^2",
        status=BlockStatus.PROTECTED_SKIP,
        needs_retranslation=True,
        warnings=["ABNORMAL_REPETITION"],
    )
    b3 = Block(
        id="doc-test-1:page-1:block-3",
        document_id="doc-test-1",
        page_index=0,
        block_index=2,
        bbox=[50.0, 170.0, 300.0, 210.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Manual sentence.",
        status=BlockStatus.MANUALLY_EDITED,
        manual_translation_text="手動編集文。",
        warnings=["EXPLANATION_CONTAMINATION"],
    )

    mgr, doc, job, _, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=frozen_state,
        seed_blocks=[b1, b2, b3],
    )
    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert trans_adapter.calls == []
    assert resumed.execution_provenance["translation_stage_skipped"] is True

    by_id = {b.id: b for b in mgr.db.list_blocks(doc.id)}
    assert by_id[b1.id].translation_provenance == "reused_block"
    assert by_id[b1.id].warnings == ["CUSTOM_NON_TRANSIENT_NOTE"]
    assert by_id[b2.id].translation_provenance == "protected_skip"
    assert by_id[b2.id].needs_retranslation is False
    assert by_id[b2.id].warnings == []
    assert by_id[b3.id].translation_provenance == "manual_edit"
    assert by_id[b3.id].warnings == []


@pytest.mark.parametrize(
    ("frozen_state", "with_existing_blocks", "expect_translate_calls", "expect_parse_calls"),
    [
        (JobState.PREFLIGHT, False, 1, 1),
        (JobState.PREFLIGHT, True, 1, 1),
        (JobState.PARSING, False, 1, 1),
        (JobState.PARSING, True, 1, 1),
        (JobState.TRANSLATING, True, 1, 0),
        (JobState.VALIDATING, True, 0, 0),
        (JobState.TYPESETTING, True, 0, 0),
    ],
)
def test_recovered_frozen_states_resume_via_original_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    frozen_state: JobState,
    with_existing_blocks: bool,
    expect_translate_calls: int,
    expect_parse_calls: int,
) -> None:
    seed = (
        _seed_two_blocks(
            "doc-test-1",
            first_translated=frozen_state
            in (JobState.TRANSLATING, JobState.VALIDATING, JobState.TYPESETTING),
        )
        if with_existing_blocks
        else None
    )
    if seed is not None and frozen_state in (JobState.VALIDATING, JobState.TYPESETTING):
        for blk in seed:
            blk.status = BlockStatus.TRANSLATED
            blk.translation_text = "翻訳済み"
            blk.translation_is_mock = True

    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=frozen_state,
        seed_blocks=seed,
    )

    recovered = mgr.recover_orphaned_jobs()
    assert recovered == [job.id]
    parked = mgr.db.get_job(job.id)
    assert parked is not None
    assert parked.state == JobState.INTERRUPTED
    assert parked.recovered_from_state == frozen_state.value

    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert pdf_adapter.parse_calls == expect_parse_calls
    assert pdf_adapter.typeset_calls == 1
    assert len(trans_adapter.calls) == expect_translate_calls
    assert resumed.recovered_from_state is None
    persisted = mgr.db.get_job(job.id)
    assert persisted is not None
    assert persisted.recovered_from_state is None


def test_recovered_created_state_resumes_with_parse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr, doc, job, pdf_adapter, trans_adapter = _build_env(
        tmp_path,
        monkeypatch,
        initial_state=JobState.CREATED,
        seed_blocks=None,
    )
    recovered = mgr.recover_orphaned_jobs()
    assert recovered == [job.id]
    parked = mgr.db.get_job(job.id)
    assert parked is not None
    assert parked.state == JobState.INTERRUPTED
    assert parked.recovered_from_state == JobState.CREATED.value

    resumed = mgr.run_job(job.id, resume=True)
    assert resumed.state == JobState.COMPLETED
    assert pdf_adapter.parse_calls == 1
    assert pdf_adapter.typeset_calls == 1
    assert len(trans_adapter.calls) == 1
    assert resumed.recovered_from_state is None
