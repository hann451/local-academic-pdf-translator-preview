"""Unit tests for Round 3 typesetting fallback rescues (D, B, C, A, E)."""

from __future__ import annotations

from pathlib import Path
import random
from typing import Any
import unicodedata

import pymupdf
import pytest

from backend.config import AppConfig
from backend.domain.models import (
    Block,
    BlockKind,
    BlockStatus,
    Document,
    Glossary,
    GlossaryEntry,
    InlineMathSpan,
    InlineMathSubRun,
    IssueSeverity,
    Job,
    JobState,
    ProtectionMode,
    ProtectionRegion,
    TranslationJobConfig,
    ValidationIssue,
)
from backend.jobs.manager import (
    JobManager,
    _compute_fallback_breakdown,
    _extract_layout_regression_summary,
    _is_shortened_translation_acceptable,
    _restore_blocks_from_snapshot,
    _snapshot_blocks_for_typeset,
)
from backend.pdf.adapters.base import PdfEngineAdapter
from backend.pdf.adapters.native_preserving_adapter import (
    NativePreservingAdapter,
    _ProtectedBoxEntry,
    _ProvisionalTypesetItem,
    _evaluate_joint_rescue_group,
    _filter_precheck0_obstacles_outside_group,
    _find_band_source_spans,
    _verify_joint_rescue_span_coverage,
    fit_japanese_text_in_bbox,
)
from backend.pdf.validation.preflight import compute_sha256
from backend.pdf.validation.visual_diff import PageVisualComparisonReport
from backend.translation.adapters.base import (
    TranslationAdapter,
    TranslationAdapterResponse,
)
from backend.translation.prompts.pfml3 import HistoryPair

pytestmark = pytest.mark.unit


def _make_doc(tmp_path: Path, filename: str, draw_fn: Any, *, width: float = 612, height: float = 792) -> Document:
    pdf_path = tmp_path / filename
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=width, height=height)
    draw_fn(page)
    pdf_doc.save(str(pdf_path))
    pdf_doc.close()
    return Document(
        id=f"doc-{filename.replace('.', '-')}",
        original_filename=filename,
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )


def _extract_pdf_text(pdf_path: Path) -> str:
    doc = pymupdf.open(str(pdf_path))
    try:
        return unicodedata.normalize("NFKC", doc[0].get_text("text"))
    finally:
        doc.close()


# ----------------------------------------------------------------------
# Track D: Section heading overflow rescue
# ----------------------------------------------------------------------
def test_track_d_heading_right_and_down_expansion_and_rejection_with_shuffle_invariance(
    tmp_path: Path,
) -> None:
    def _draw(page: pymupdf.Page) -> None:
        # Heading 1: narrow bbox [50, 60, 140, 74] with clear column space to the right
        page.insert_text(pymupdf.Point(50, 70), "2.3. Smart meter", fontsize=10.0, fontname="helv")
        # Heading 2: right side blocked by another block, downward gap free [50, 120, 220, 134]
        page.insert_text(pymupdf.Point(50, 130), "2.4. CO2 Sensor", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(225, 130), "RightObstacle", fontsize=10.0, fontname="helv")
        # Heading 3: right side blocked AND stray PDF span in downward band -> downward expansion REJECTED
        page.insert_text(pymupdf.Point(50, 200), "3.1. CSI platform", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(225, 200), "RightObstacle2", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 220), "StrayOriginalSpanBelow", fontsize=9.0, fontname="helv")

    doc = _make_doc(tmp_path, "track_d.pdf", _draw)
    base_blocks = [
        Block(
            id="h1-right",
            page_index=0,
            bbox=[50.0, 60.0, 140.0, 74.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="2.3. Smart meter",
            translation_text="2.3. スマートメーター計測基盤",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="h2-down",
            page_index=0,
            bbox=[50.0, 120.0, 220.0, 134.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="2.4. CO2 Sensor",
            translation_text="2.4. 二酸化炭素濃度センサーによる室内環境測定システム",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="obs-right-2",
            page_index=0,
            bbox=[222.0, 118.0, 310.0, 136.0],
            kind=BlockKind.PARAGRAPH,
            source_text="RightObstacle",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="h3-blocked-down",
            page_index=0,
            bbox=[50.0, 190.0, 220.0, 204.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="3.1. CSI platform",
            translation_text="3.1. 非常に長いチャネル状態情報対応型マルチプロトコルIoTプラットフォーム",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="obs-right-3",
            page_index=0,
            bbox=[222.0, 188.0, 310.0, 206.0],
            kind=BlockKind.PARAGRAPH,
            source_text="RightObstacle2",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono1 = tmp_path / "d1.pdf"
    res1, iss1 = adapter.typeset_and_export(
        document=doc,
        blocks=[b.model_copy(deep=True) for b in base_blocks],
        page_indices=[0],
        mono_output_path=mono1,
        dual_output_path=None,
        job_id="job-d1",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )

    # Shuffled order run + repeat determinism check
    shuffled = [b.model_copy(deep=True) for b in reversed(base_blocks)]
    mono2 = tmp_path / "d2.pdf"
    res2, iss2 = adapter.typeset_and_export(
        document=doc,
        blocks=shuffled,
        page_indices=[0],
        mono_output_path=mono2,
        dual_output_path=None,
        job_id="job-d2",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )

    by1 = {b.id: b for b in res1}
    by2 = {b.id: b for b in res2}
    iss1_by_blk = {iss.block_id: iss for iss in iss1 if iss.block_id}

    assert by1["h1-right"].status == BlockStatus.TRANSLATED
    assert "HEADING_OVERFLOW_RESCUED" in by1["h1-right"].warnings
    assert iss1_by_blk["h1-right"].code == "HEADING_OVERFLOW_RESCUED"
    assert iss1_by_blk["h1-right"].fallback_applied is False
    assert iss1_by_blk["h1-right"].details["rescue_mode"] == "expand_right"

    assert by1["h2-down"].status == BlockStatus.TRANSLATED
    assert "HEADING_OVERFLOW_RESCUED" in by1["h2-down"].warnings
    assert iss1_by_blk["h2-down"].details["rescue_mode"] == "expand_down"

    # h3 had a stray PDF span in the downward extension band -> downward expansion rejected!
    # Because the text is too long even at 7.5pt in [50,190,220,204], it safely falls back
    # without touching StrayOriginalSpanBelow.
    assert by1["h3-blocked-down"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TYPESETTING_OVERFLOW_FALLBACK" in by1["h3-blocked-down"].warnings

    # Shuffle invariance & deterministic text extraction
    for bid in by1:
        assert by1[bid].status == by2[bid].status
        assert by1[bid].warnings == by2[bid].warnings
        assert by1[bid].fitted_font_size_pt == by2[bid].fitted_font_size_pt

    txt1 = _extract_pdf_text(mono1)
    txt2 = _extract_pdf_text(mono2)
    assert txt1 == txt2
    assert "スマートメーター計測基盤" in txt1
    assert "2.3. Smart meter" not in txt1
    assert "二酸化炭素濃度センサー" in txt1
    assert "StrayOriginalSpanBelow" in txt1
    assert "RightObstacle" in txt1


def test_track_d_heading_75pt_floor_rescues_when_expansion_unavailable(tmp_path: Path) -> None:
    def _draw(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(50, 70), "2.5. Title", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(175, 70), "BlockR", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(50, 86), "BlockD", fontsize=9.0, fontname="helv")

    doc = _make_doc(tmp_path, "track_d_75.pdf", _draw)
    # Pick a Japanese heading text that fits at 7.5pt in width=120pt, height=11.5pt,
    # but overflows at 8.0pt (8.0*1.32 = 10.56 vs 7.5*1.32 = 9.90 with 2 lines or 1 line wrap).
    ja_text = "環境感知ノード構成"
    _, _, fits_at_8 = fit_japanese_text_in_bbox(ja_text, [50.0, 60.0, 142.0, 73.0], 9.0, 8.0)
    sz_75, _, fits_at_75 = fit_japanese_text_in_bbox(ja_text, [50.0, 60.0, 142.0, 73.0], 9.0, 7.5)
    # Adjust width dynamically if font metrics differ slightly on host
    w_box = 142.0
    for cand_w in range(95, 190, 2):
        _, _, f8 = fit_japanese_text_in_bbox(ja_text, [50.0, 60.0, float(cand_w), 73.0], 9.0, 8.0)
        sz75, _, f75 = fit_japanese_text_in_bbox(ja_text, [50.0, 60.0, float(cand_w), 73.0], 9.0, 7.5)
        if not f8 and f75 and sz75 == 7.5:
            w_box = float(cand_w)
            break

    blocks = [
        Block(
            id="h-75",
            page_index=0,
            bbox=[50.0, 60.0, w_box, 73.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="2.5. Title",
            translation_text=ja_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=9.0,
        ),
        Block(
            id="obs-r",
            page_index=0,
            bbox=[w_box + 0.5, 58.0, w_box + 60.0, 75.0],
            kind=BlockKind.PARAGRAPH,
            source_text="BlockR",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=9.0,
        ),
        Block(
            id="obs-d",
            page_index=0,
            bbox=[50.0, 73.5, w_box, 92.0],
            kind=BlockKind.PARAGRAPH,
            source_text="BlockD",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=9.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono = tmp_path / "d75.pdf"
    res, issues = adapter.typeset_and_export(
        document=doc,
        blocks=blocks,
        page_indices=[0],
        mono_output_path=mono,
        dual_output_path=None,
        job_id="job-d75",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_id = {b.id: b for b in res}
    assert by_id["h-75"].status == BlockStatus.TRANSLATED
    assert by_id["h-75"].fitted_font_size_pt == 7.5
    h_issues = [iss for iss in issues if iss.block_id == "h-75" and iss.code == "HEADING_OVERFLOW_RESCUED"]
    assert len(h_issues) == 1
    assert h_issues[0].details.get("relaxed_min_font_pt") == 7.5


# ----------------------------------------------------------------------
# Track B: Large-paragraph refit rescue (line-height compression -> 7.0pt floor)
# ----------------------------------------------------------------------
def test_track_b_prefers_line_height_compression_before_relaxing_user_min_font(
    tmp_path: Path,
) -> None:
    # Build a large body block [50, 100, 300, 200] (w=250>150, h=100>30) overlapping
    # a bottom protected formula [50, 180, 300, 200] -> trimmed to [50, 100, 300, 179] (h=79, loss=21%<=40%).
    # At 8.0pt: lhf=1.32 fits 7 lines (73.92 <= 82.6 < 84.48), lhf=1.22 fits 8 lines (78.08 <= 82.6).
    trimmed_box = [50.0, 100.0, 300.0, 179.0]
    chosen_text = None
    cur_text = "提案手法は各時刻における受信電力の振幅成分を正規化し高精度に推定する。"
    for _ in range(80):
        _, _, fits_132 = fit_japanese_text_in_bbox(
            cur_text, trimmed_box, 10.0, 8.0, line_height_factor=1.32
        )
        sz_122, _, fits_122 = fit_japanese_text_in_bbox(
            cur_text, trimmed_box, 10.0, 8.0, line_height_factor=1.22
        )
        if not fits_132 and fits_122 and sz_122 >= 8.0:
            chosen_text = cur_text
            break
        cur_text += "さらに精度を高める。"
    assert chosen_text is not None

    def _draw(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(50, 120), "Large body paragraph trimmed.", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(50, 192), "y = ax + b", fontsize=10.0, fontname="helv")

    doc = _make_doc(tmp_path, "track_b_lhf.pdf", _draw)
    blocks = [
        Block(
            id="b-large-lhf",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 200.0],
            kind=BlockKind.PARAGRAPH,
            semantic_category="body",
            source_text="Large body paragraph trimmed.",
            translation_text=chosen_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="f-bot",
            page_index=0,
            bbox=[50.0, 180.0, 300.0, 200.0],
            kind=BlockKind.ISOLATED_FORMULA,
            semantic_category="formula",
            source_text="y = ax + b",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono = tmp_path / "b_lhf.pdf"
    res, issues = adapter.typeset_and_export(
        document=doc,
        blocks=blocks,
        page_indices=[0],
        mono_output_path=mono,
        dual_output_path=None,
        job_id="job-b-lhf",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_id = {b.id: b for b in res}
    assert by_id["b-large-lhf"].status == BlockStatus.TRANSLATED
    assert by_id["b-large-lhf"].fitted_font_size_pt >= 8.0
    trim_issues = [iss for iss in issues if iss.block_id == "b-large-lhf" and iss.code == "PROTECTED_OVERLAP_TRIMMED"]
    assert len(trim_issues) == 1
    assert trim_issues[0].details.get("line_height_factor") in (1.28, 1.25, 1.22)
    assert "relaxed_min_font_pt" not in trim_issues[0].details


def test_track_b_relaxes_floor_to_max_7_or_min_minus_1_only_when_compression_insufficient(
    tmp_path: Path,
) -> None:
    trimmed_box = [50.0, 100.0, 300.0, 171.0]
    base_unit = "提案手法は各時刻における受信電力の振幅成分を正規化し高精度に推定する。"
    chosen_text = None
    for reps in range(3, 15):
        cand = base_unit * reps
        _, _, fits_8_122 = fit_japanese_text_in_bbox(
            cand, trimmed_box, 10.0, 8.0, line_height_factor=1.22
        )
        sz_7, _, fits_7_122 = fit_japanese_text_in_bbox(
            cand, trimmed_box, 10.0, 7.0, line_height_factor=1.22
        )
        if not fits_8_122 and fits_7_122 and 7.0 <= sz_7 < 8.0:
            chosen_text = cand
            break
    assert chosen_text is not None

    def _draw(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(50, 120), "Dense large paragraph.", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(50, 188), "y = cx + d", fontsize=10.0, fontname="helv")

    doc = _make_doc(tmp_path, "track_b_relax.pdf", _draw)
    blocks = [
        Block(
            id="b-large-relax",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 200.0],
            kind=BlockKind.PARAGRAPH,
            semantic_category="body",
            source_text="Dense large paragraph.",
            translation_text=chosen_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="f-bot2",
            page_index=0,
            bbox=[50.0, 172.0, 300.0, 200.0],
            kind=BlockKind.ISOLATED_FORMULA,
            semantic_category="formula",
            source_text="y = cx + d",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono = tmp_path / "b_relax.pdf"
    res, issues = adapter.typeset_and_export(
        document=doc,
        blocks=blocks,
        page_indices=[0],
        mono_output_path=mono,
        dual_output_path=None,
        job_id="job-b-relax",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_id = {b.id: b for b in res}
    assert by_id["b-large-relax"].status == BlockStatus.TRANSLATED
    assert 7.0 <= by_id["b-large-relax"].fitted_font_size_pt < 8.0
    trim_issues = [iss for iss in issues if iss.block_id == "b-large-relax" and iss.code == "PROTECTED_OVERLAP_TRIMMED"]
    assert len(trim_issues) == 1
    assert trim_issues[0].details.get("relaxed_min_font_pt") == 7.0
    assert "line_height_factor" in trim_issues[0].details

    # Also verify user min_font_size_pt=9.0 relaxes only down to max(7.0, 9.0-1.0) = 8.0
    # -> for a text requiring 7.5pt, min_font_size_pt=9.0 must NOT drop below 8.0 and must fallback!
    _, _, fits_80_122 = fit_japanese_text_in_bbox(
        chosen_text, trimmed_box, 10.0, 8.0, line_height_factor=1.22
    )
    assert not fits_80_122
    blocks_strict = [b.model_copy(deep=True) for b in blocks]
    res_strict, _ = adapter.typeset_and_export(
        document=doc,
        blocks=blocks_strict,
        page_indices=[0],
        mono_output_path=tmp_path / "b_strict.pdf",
        dual_output_path=None,
        job_id="job-b-strict",
        job_config=TranslationJobConfig(min_font_size_pt=9.0),
    )
    assert {b.id: b for b in res_strict}["b-large-relax"].status == BlockStatus.FALLBACK_ORIGINAL


# ----------------------------------------------------------------------
# Track C: Joint sibling rescue (all-approve / 1-fails-all-fallback / outside-span reject / shuffle)
# ----------------------------------------------------------------------
def test_track_c_joint_sibling_rescue_approve_reject_and_shuffle_invariance(
    tmp_path: Path,
) -> None:
    # Siblings s1 and s2 share parent_block_id="p-sir", and their original bboxes overlap
    # in y=[145..165] where spans of BOTH s1 and s2 live, plus a formula below at [50, 210, 300, 230].
    # Because s1 and s2 overlap in y, Phase 2 creates a circular dependency:
    # s1 trims against s2's fallback_text box, leaving s1's span inside s2's box -> double_printing_risk!
    # Joint rescue removes {s1, s2} from protected set, splits at seam y=155, verifies all spans covered,
    # and approves both together (preserving MANUALLY_EDITED on s2!).
    def _draw_ok(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "First sibling top line alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Shared band line beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "Second sibling bottom gamma", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 224), "E = mc^2", fontsize=10.0, fontname="helv")

    doc_ok = _make_doc(tmp_path, "track_c_ok.pdf", _draw_ok)
    sib_blocks = [
        Block(
            id="c-s1",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 165.0],
            kind=BlockKind.PARAGRAPH,
            source_text="First sibling top line alpha Shared band line beta",
            translation_text="最初の兄弟断片の上側。",
            status=BlockStatus.TRANSLATED,
            translation_provenance="llm_inference",
            font_size_pt=10.0,
            parent_block_id="p-sir",
            split_spec_id="sp-sir",
            split_role="top",
        ),
        Block(
            id="c-s2",
            page_index=0,
            bbox=[50.0, 145.0, 300.0, 212.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Shared band line beta Second sibling bottom gamma",
            manual_translation_text="二番目の兄弟断片の下側。",
            status=BlockStatus.MANUALLY_EDITED,
            translation_provenance="manual_edit",
            font_size_pt=10.0,
            parent_block_id="p-sir",
            split_spec_id="sp-sir",
            split_role="bottom",
        ),
        Block(
            id="c-formula",
            page_index=0,
            bbox=[50.0, 210.0, 300.0, 232.0],
            kind=BlockKind.ISOLATED_FORMULA,
            semantic_category="formula",
            source_text="E = mc^2",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_fwd = tmp_path / "c_fwd.pdf"
    res_fwd, iss_fwd = adapter.typeset_and_export(
        document=doc_ok,
        blocks=[b.model_copy(deep=True) for b in sib_blocks],
        page_indices=[0],
        mono_output_path=mono_fwd,
        dual_output_path=None,
        job_id="job-c-fwd",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    mono_rev = tmp_path / "c_rev.pdf"
    res_rev, iss_rev = adapter.typeset_and_export(
        document=doc_ok,
        blocks=[b.model_copy(deep=True) for b in reversed(sib_blocks)],
        page_indices=[0],
        mono_output_path=mono_rev,
        dual_output_path=None,
        job_id="job-c-rev",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )

    by_fwd = {b.id: b for b in res_fwd}
    by_rev = {b.id: b for b in res_rev}
    assert by_fwd["c-s1"].status == BlockStatus.TRANSLATED
    assert by_fwd["c-s2"].status == BlockStatus.MANUALLY_EDITED
    assert by_fwd["c-s2"].translation_provenance == "manual_edit"
    for bid in ("c-s1", "c-s2"):
        assert "PROTECTED_OVERLAP_TRIMMED" in by_fwd[bid].warnings
        assert "PROTECTED_REGION_OVERLAP_FALLBACK" not in by_fwd[bid].warnings
        trim_iss = [i for i in iss_fwd if i.block_id == bid and i.code == "PROTECTED_OVERLAP_TRIMMED"]
        assert len(trim_iss) == 1
        assert trim_iss[0].details.get("joint_rescue") is True
        assert by_fwd[bid].status == by_rev[bid].status
        assert by_fwd[bid].warnings == by_rev[bid].warnings
    assert not any(i.code == "PROTECTED_REGION_OVERLAP_FALLBACK" for i in iss_fwd)

    # Check non-overlap of fit_bboxes in issue details
    b1_fit = [i.details["trimmed_bbox"] for i in iss_fwd if i.block_id == "c-s1"][0]
    b2_fit = [i.details["trimmed_bbox"] for i in iss_fwd if i.block_id == "c-s2"][0]
    assert b1_fit[3] <= b2_fit[1]

    txt_fwd = _extract_pdf_text(mono_fwd)
    txt_rev = _extract_pdf_text(mono_rev)
    assert txt_fwd == txt_rev
    assert "最初の兄弟断片の上側" in txt_fwd
    assert "二番目の兄弟断片の下側" in txt_fwd
    assert "First sibling" not in txt_fwd
    assert "Shared band" not in txt_fwd
    assert "Second sibling" not in txt_fwd
    assert "E = mc^2" in txt_fwd

    # 1-fails-all-fallback: use a tighter c-s2 overlap [50,145,300,212] vs c-s1 [50,100,300,185]
    # (seam y=165 -> c-s2 trimmed to [50,166,300,209], h=43, loss=35.8% <= 40%)
    # so c-s2 fits orig bbox at 8.0pt yet fails trimmed [50,166,300,209] at 7.0pt -> BOTH must fall back!
    fail_blocks = [b.model_copy(deep=True) for b in sib_blocks]
    fail_blocks[0].bbox = [50.0, 100.0, 300.0, 186.0]
    fail_blocks[1].bbox = [50.0, 145.0, 300.0, 215.0]
    fail_cand = "二番目の兄弟断片の下側。"
    chosen_fail_text = None
    for _ in range(120):
        _, _, f_orig = fit_japanese_text_in_bbox(fail_cand, [50.0, 145.0, 300.0, 215.0], 10.0, 8.0)
        _, _, f_trim = fit_japanese_text_in_bbox(
            fail_cand, [50.0, 167.0, 300.0, 209.0], 10.0, 7.0, line_height_factor=1.22
        )
        if f_orig and not f_trim:
            chosen_fail_text = fail_cand
            break
        fail_cand += "領域圧迫。"
    assert chosen_fail_text is not None
    fail_blocks[1].manual_translation_text = chosen_fail_text
    res_fail, iss_fail = adapter.typeset_and_export(
        document=doc_ok,
        blocks=fail_blocks,
        page_indices=[0],
        mono_output_path=tmp_path / "c_fail.pdf",
        dual_output_path=None,
        job_id="job-c-fail",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_fail = {b.id: b for b in res_fail}
    assert by_fail["c-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_fail["c-s2"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_fail["c-s1"].translation_provenance == "fallback_original"
    assert by_fail["c-s2"].translation_provenance == "fallback_original"
    assert any(
        i.block_id == "c-s1"
        and i.code in ("TRANSLATED_BLOCK_OVERLAP_FALLBACK", "PROTECTED_REGION_OVERLAP_FALLBACK")
        for i in iss_fail
    )
    assert any(
        i.block_id == "c-s2"
        and i.code in ("TRANSLATED_BLOCK_OVERLAP_FALLBACK", "PROTECTED_REGION_OVERLAP_FALLBACK")
        for i in iss_fail
    )

    # Outside-span rejection: add a top-right corner formula [200, 100, 300, 115] so c-s1 trims
    # its top band [100..116], and place an unrelated outside span at (55, 111) in that trimmed band
    # outside the formula and outside c-s2.fit_bbox -> whiteout guard rejects the group cleanly!
    def _draw_outside_span(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 111), "UnrelatedOutsideLabel", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(210, 111), "x = 1", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 130), "First sibling top line alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Shared band line beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "Second sibling bottom gamma", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 224), "E = mc^2", fontsize=10.0, fontname="helv")

    doc_out = _make_doc(tmp_path, "track_c_outside.pdf", _draw_outside_span)
    out_blocks = [b.model_copy(deep=True) for b in sib_blocks] + [
        Block(
            id="c-top-corner-formula",
            page_index=0,
            bbox=[200.0, 100.0, 300.0, 115.0],
            kind=BlockKind.ISOLATED_FORMULA,
            semantic_category="formula",
            source_text="x = 1",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=8.0,
        )
    ]
    res_out, _ = adapter.typeset_and_export(
        document=doc_out,
        blocks=out_blocks,
        page_indices=[0],
        mono_output_path=tmp_path / "c_outside.pdf",
        dual_output_path=None,
        job_id="job-c-out",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_out = {b.id: b for b in res_out}
    assert by_out["c-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_out["c-s2"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "UnrelatedOutsideLabel" in _extract_pdf_text(tmp_path / "c_outside.pdf")

    # Geometric coverage rejection: an outside fallback block partially overlaps c-s1's
    # original bbox where a group-originated span lives -> redaction clamps away from it,
    # leaving the group span uncovered -> _verify_joint_rescue_span_coverage rejects the group!
    out_cov_blocks = [b.model_copy(deep=True) for b in sib_blocks] + [
        Block(
            id="c-outside-fb",
            page_index=0,
            bbox=[50.0, 145.0, 190.0, 156.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Outside fallback",
            status=BlockStatus.FALLBACK_ORIGINAL,
            font_size_pt=10.0,
        )
    ]
    res_cov, _ = adapter.typeset_and_export(
        document=doc_ok,
        blocks=out_cov_blocks,
        page_indices=[0],
        mono_output_path=tmp_path / "c_cov_rej.pdf",
        dual_output_path=None,
        job_id="job-c-cov",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_cov = {b.id: b for b in res_cov}
    assert by_cov["c-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_cov["c-s2"].status == BlockStatus.FALLBACK_ORIGINAL


# ----------------------------------------------------------------------
# Track A: Adapter downward expansion + Manager shortened regeneration & snapshot completeness
# ----------------------------------------------------------------------
def test_track_a_adapter_large_paragraph_downward_expansion_without_llm(tmp_path: Path) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None
    box = [50.0, 100.0, 260.0, 140.0]  # w=210>150, h=40>30
    exp_box = [50.0, 100.0, 260.0, 154.0]  # +14pt down
    unit = "提案手法は受信信号を時系列で平滑化し雑音を抑制する。"
    chosen = None
    for reps in range(2, 16):
        cand = unit * reps
        _, _, f_orig = fit_japanese_text_in_bbox(
            cand, box, 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0
        )
        _, _, f_exp = fit_japanese_text_in_bbox(
            cand, exp_box, 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0
        )
        if not f_orig and f_exp:
            chosen = cand
            break
    assert chosen is not None

    def _draw(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 120), "Large paragraph overflow.", fontsize=10.0, fontname="helv")

    doc = _make_doc(tmp_path, "track_a_exp.pdf", _draw)
    blk = Block(
        id="a-exp",
        page_index=0,
        bbox=box,
        kind=BlockKind.PARAGRAPH,
        semantic_category="body",
        source_text="Large paragraph overflow.",
        translation_text=chosen,
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    adapter = NativePreservingAdapter(config=cfg)
    mono = tmp_path / "a_exp.pdf"
    res, iss = adapter.typeset_and_export(
        document=doc,
        blocks=[blk],
        page_indices=[0],
        mono_output_path=mono,
        dual_output_path=None,
        job_id="job-a-exp",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert res[0].status == BlockStatus.TRANSLATED
    assert "PARAGRAPH_OVERFLOW_EXPANDED" in res[0].warnings
    exp_issues = [i for i in iss if i.block_id == "a-exp" and i.code == "PARAGRAPH_OVERFLOW_EXPANDED"]
    assert len(exp_issues) == 1
    assert exp_issues[0].fallback_applied is False
    assert exp_issues[0].details.get("rescue_mode") == "expand_down"
    assert exp_issues[0].details.get("fit_bbox") == exp_box
    breakdown = _compute_fallback_breakdown(res, iss)
    assert breakdown["visual_review_recommended_blocks"] == 1
    assert "提案手法は受信信号を時系列で平滑化し雑音を抑制する" in _extract_pdf_text(mono)


def test_track_a_snapshot_restoration_completeness_and_acceptance_guards() -> None:
    span = InlineMathSpan(
        context_text="x1",
        target_text="1",
        role="sub",
        sub_runs=[InlineMathSubRun(start=0, end=1, role="sub", level=1, scale=0.72, dy_em=0.2)],
    )
    blk = Block(
        id="snap-1",
        page_index=0,
        bbox=[50.0, 50.0, 260.0, 110.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Source text for snapshot.",
        translation_text="元の翻訳文です。十分な長さを確保するための表現が含まれています。",
        status=BlockStatus.TRANSLATED,
        warnings=["NUMERIC_VALUE_MISMATCH"],
        fitted_font_size_pt=9.5,
        translation_provenance="llm_inference",
        inline_math_spans=[span],
    )
    snap = _snapshot_blocks_for_typeset([blk])

    # Mutate all tracked fields and nested inline_math_spans
    blk.status = BlockStatus.FALLBACK_ORIGINAL
    blk.warnings.append("TYPESETTING_OVERFLOW_FALLBACK")
    blk.fitted_font_size_pt = 8.0
    blk.translation_provenance = "fallback_original"
    blk.inline_math_spans[0].sub_runs[0].dy_em = 9.9
    blk.translation_text = "changed"

    _restore_blocks_from_snapshot([blk], snap)
    assert blk.status == BlockStatus.TRANSLATED
    assert blk.warnings == ["NUMERIC_VALUE_MISMATCH"]
    assert blk.fitted_font_size_pt == 9.5
    assert blk.translation_provenance == "llm_inference"
    assert blk.inline_math_spans[0].sub_runs[0].dy_em == 0.2
    assert blk.translation_text == "元の翻訳文です。十分な長さを確保するための表現が含まれています。"

    # Acceptance guard tests
    orig_ja = "本論文では、提案手法が従来の手法と比較して大幅な精度向上を達成することを実験的に示している。"
    # Reject > 0.95
    assert not _is_shortened_translation_acceptable(
        block=blk, masked_src=blk.source_text, orig_translation=orig_ja,
        candidate_text=orig_ja[:-1], finish_reason="stop",
    )
    # Accept 0.90 < ratio <= 0.95 (42/45 = 0.9333)
    ratio_93_text = "本論文では提案手法が従来の手法と比較して大幅な精度向上を達成することを実験的に示した。"
    assert 0.90 < len(ratio_93_text) / len(orig_ja) <= 0.95
    assert _is_shortened_translation_acceptable(
        block=blk, masked_src=blk.source_text, orig_translation=orig_ja,
        candidate_text=ratio_93_text, finish_reason="stop",
    )
    # Reject < 0.5
    assert not _is_shortened_translation_acceptable(
        block=blk, masked_src=blk.source_text, orig_translation=orig_ja,
        candidate_text="本手法は高精度である。", finish_reason="stop",
    )
    # Reject leaked instruction phrase
    assert not _is_shortened_translation_acceptable(
        block=blk, masked_src=blk.source_text, orig_translation=orig_ja,
        candidate_text="短縮: 本論文では提案手法が従来比で高い精度を示すことを実験で確認した。", finish_reason="stop",
    )
    # Reject non-Japanese / low kana-kanji ratio
    assert not _is_shortened_translation_acceptable(
        block=blk, masked_src=blk.source_text, orig_translation=orig_ja,
        candidate_text="This paper demonstrates higher accuracy than prior work.", finish_reason="stop",
    )
    # Accept valid 0.5..0.9 Japanese translation
    valid_short = "本論文では提案手法が従来法より高い精度を達成することを実験的に示す。"
    assert _is_shortened_translation_acceptable(
        block=blk, masked_src=blk.source_text, orig_translation=orig_ja,
        candidate_text=valid_short, finish_reason="stop",
    )


class _ShortenMockTranslator(TranslationAdapter):
    adapter_version = "mock-shorten-1.0"
    prompt_version = "pfml3-v1"
    is_mock = True

    def __init__(self, *, still_too_long_ids: set[str] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.still_too_long_ids = still_too_long_ids or set()

    def check_health(self) -> dict[str, str | bool | None]:
        return {"status": "connected_mock", "is_mock": True, "model_name": "mock", "quantization": "MOCK", "detail": "ok"}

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
        self.calls.append({"source_text": source_text, "context": context})
        is_shorten = bool(context and "約75%以下" in context)
        if not is_shorten:
            # Initial long Japanese translation that overflows
            txt = "本論文では提案手法が高い精度を達成することを詳細な実験および統計分析を通じて一貫して明確に示している。"
        else:
            if any(k in source_text for k in self.still_too_long_ids):
                # 0.72 ratio (accepted by guard) but still overflows on 2nd pass
                txt = "本論文では提案手法が高い精度を達成することを詳細な実験および統計分析により示している。"
            else:
                txt = "提案手法の高精度を実験で示した。手法は安定で高速だ。"
        return TranslationAdapterResponse(
            translated_text=txt,
            raw_output=txt,
            prompt_used="",
            model_name="mock",
            quantization="MOCK",
            finish_reason="stop",
            is_mock=True,
        )


class _ShortenStubPdfAdapter(PdfEngineAdapter):
    adapter_name = "stub-shorten-pdf"
    adapter_version = "1.0"

    def __init__(self, *, blocks_to_seed: list[Block]) -> None:
        self.blocks_to_seed = blocks_to_seed
        self.typeset_paths: list[Path | None] = []

    def parse_and_extract_blocks(
        self,
        document: Document,
        page_indices: list[int],
        manual_regions: list[ProtectionRegion],
        job_config: TranslationJobConfig,
        **kwargs: Any,
    ) -> list[Block]:
        return [b.model_copy(deep=True) for b in self.blocks_to_seed]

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
    ) -> tuple[list[Block], list[ValidationIssue]]:
        self.typeset_paths.append(mono_output_path)
        if mono_output_path is not None:
            mono_output_path.parent.mkdir(parents=True, exist_ok=True)
            mono_output_path.write_bytes(b"%PDF-1.4\n%stub\n")
        if dual_output_path is not None:
            dual_output_path.parent.mkdir(parents=True, exist_ok=True)
            dual_output_path.write_bytes(b"%PDF-1.4\n%stub-dual\n")

        ts_issues: list[ValidationIssue] = []
        for b in blocks:
            if b.status not in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED):
                continue
            txt = b.effective_translation or ""
            if len(txt) > 35:
                b.status = BlockStatus.FALLBACK_ORIGINAL
                b.translation_provenance = "fallback_original"
                if "TYPESETTING_OVERFLOW_FALLBACK" not in b.warnings:
                    b.warnings.append("TYPESETTING_OVERFLOW_FALLBACK")
                ts_issues.append(
                    ValidationIssue(
                        id=f"iss-ovf-{b.id}",
                        job_id=job_id,
                        document_id=document.id,
                        page_index=b.page_index,
                        block_id=b.id,
                        bbox=b.bbox,
                        code="TYPESETTING_OVERFLOW_FALLBACK",
                        severity=IssueSeverity.WARNING,
                        message="overflow",
                        fallback_applied=True,
                    )
                )
        return blocks, ts_issues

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
                page_index=0,
                dpi=150,
                all_protected_regions_preserved=True,
                non_translated_background_diff_ratio=0.0,
                full_page_diff_ratio=0.0,
                semantic_accuracy_guaranteed=True,
                protected_region_results=[],
            )
        ]


def test_track_a_manager_shortened_regeneration_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _make_doc(tmp_path, "track_a_mgr.pdf", lambda p: p.insert_text(pymupdf.Point(50, 80), "Body", fontsize=10.0))
    seed_blocks = [
        # b-rescue: overflows 1st pass, succeeds on 2nd pass after shortening
        Block(
            id=f"{doc.id}:page-1:block-1",
            page_index=0,
            bbox=[50.0, 50.0, 260.0, 100.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Paragraph one should be rescued after shortening.",
            status=BlockStatus.PENDING,
        ),
        # b-still-fb: overflows 1st pass, accepted by shortening guard, still overflows 2nd pass -> restores orig translation_text
        Block(
            id=f"{doc.id}:page-1:block-2",
            page_index=0,
            bbox=[50.0, 120.0, 260.0, 170.0],
            kind=BlockKind.PARAGRAPH,
            source_text="STILL_TOO_LONG paragraph two stays fallback.",
            status=BlockStatus.PENDING,
        ),
        # b-manual: manual_translation_text set -> NOT a shortening candidate
        Block(
            id=f"{doc.id}:page-1:block-3",
            page_index=0,
            bbox=[50.0, 190.0, 260.0, 240.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Manual edit block.",
            manual_translation_text="手動編集された非常に長いテキスト。" * 4,
            status=BlockStatus.MANUALLY_EDITED,
        ),
    ]
    pdf_adapter = _ShortenStubPdfAdapter(blocks_to_seed=seed_blocks)
    translator = _ShortenMockTranslator(still_too_long_ids={"STILL_TOO_LONG"})

    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    mgr = JobManager(config=cfg, pdf_adapter=pdf_adapter, translation_adapter=translator)
    monkeypatch.setattr(mgr, "_compute_layout_regression_report", lambda **kw: None)

    mgr.db.save_document(doc)
    job = Job(
        id="job-a-mgr",
        document_id=doc.id,
        state=JobState.CREATED,
        config=TranslationJobConfig(use_mock_translator=True, output_dual_pdf=False),
    )
    mgr.db.save_job(job)

    finished = mgr.run_job(job.id)
    assert finished.state == JobState.COMPLETED_WITH_WARNINGS
    assert finished.retry_count == 0  # Item 7: never increments job.retry_count
    assert finished.execution_provenance["shortened_regeneration_calls"] == 2
    assert finished.execution_provenance["shortened_regeneration_accepted"] == 2
    assert finished.execution_provenance["shortened_regeneration_applied"] == 1
    # 2nd pass wrote to a temporary path before replacing work_mono
    assert len(pdf_adapter.typeset_paths) == 2
    assert "shorten_retry" in str(pdf_adapter.typeset_paths[1])

    saved_blocks = {b.id: b for b in mgr.db.list_blocks(doc.id)}
    b1 = saved_blocks[f"{doc.id}:page-1:block-1"]
    b2 = saved_blocks[f"{doc.id}:page-1:block-2"]
    b3 = saved_blocks[f"{doc.id}:page-1:block-3"]
    assert b1.status == BlockStatus.TRANSLATED
    assert b1.translation_provenance == "shortened_regeneration"
    assert "SHORTENED_REGENERATION_APPLIED" in b1.warnings
    assert b1.translation_text == "提案手法の高精度を実験で示した。手法は安定で高速だ。"
    assert finished.applied_block_revisions[b1.id]["provenance"] == "shortened_regeneration"
    assert finished.execution_provenance["shortened_regeneration_errors"] == 0
    # Item 6: b2 still fell back on 2nd pass -> original translation_text restored!
    assert b2.status == BlockStatus.FALLBACK_ORIGINAL
    assert b2.translation_provenance == "fallback_original"
    assert b2.translation_text == "本論文では提案手法が高い精度を達成することを詳細な実験および統計分析を通じて一貫して明確に示している。"
    assert "SHORTENED_REGENERATION_APPLIED" not in b2.warnings
    assert b3.status == BlockStatus.FALLBACK_ORIGINAL

    # Retypeset path never triggers shortened regeneration LLM calls
    calls_before_rt = len(translator.calls)
    mgr.retypeset_job(job.id)
    assert len(translator.calls) == calls_before_rt


# ----------------------------------------------------------------------
# Track E: Fallback breakdown + layout regression summary
# ----------------------------------------------------------------------
def test_track_e_fallback_breakdown_and_layout_summary() -> None:
    blocks = [
        Block(
            id="fb-large",
            page_index=0,
            bbox=[50.0, 50.0, 260.0, 120.0],
            kind=BlockKind.PARAGRAPH,
            semantic_category="body",
            source_text="Large paragraph fallback.",
            status=BlockStatus.FALLBACK_ORIGINAL,
        ),
        Block(
            id="fb-head",
            page_index=0,
            bbox=[50.0, 140.0, 180.0, 154.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="2.3. Smart meter",
            status=BlockStatus.FALLBACK_ORIGINAL,
        ),
        Block(
            id="fb-num",
            page_index=0,
            bbox=[50.0, 170.0, 70.0, 180.0],
            kind=BlockKind.PARAGRAPH,
            source_text="-20.5",
            status=BlockStatus.FALLBACK_ORIGINAL,
        ),
        Block(
            id="fb-axis",
            page_index=0,
            bbox=[50.0, 190.0, 110.0, 200.0],
            kind=BlockKind.PARAGRAPH,
            source_text="RX1 [dB]",
            status=BlockStatus.FALLBACK_ORIGINAL,
        ),
        Block(
            id="fb-other",
            page_index=0,
            bbox=[50.0, 210.0, 95.0, 222.0],
            kind=BlockKind.CAPTION,
            semantic_category="caption",
            source_text="left",
            status=BlockStatus.FALLBACK_ORIGINAL,
        ),
        Block(
            id="ok-relaxed",
            page_index=0,
            bbox=[50.0, 250.0, 260.0, 310.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Relaxed block.",
            status=BlockStatus.TRANSLATED,
        ),
    ]
    issues = [
        ValidationIssue(
            id="iss-rel",
            job_id="j1",
            document_id="d1",
            page_index=0,
            block_id="ok-relaxed",
            bbox=[50.0, 250.0, 260.0, 310.0],
            code="PROTECTED_OVERLAP_TRIMMED",
            severity=IssueSeverity.WARNING,
            message="relaxed",
            details={"relaxed_min_font_pt": 7.0, "line_height_factor": 1.22},
            fallback_applied=False,
        )
    ]
    breakdown = _compute_fallback_breakdown(blocks, issues)
    assert breakdown == {
        "total_fallback_blocks": 5,
        "large_paragraph": 1,
        "heading_or_fragment": 1,
        "harmless": 2,
        "other_small": 1,
        "actionable_fallback_blocks": 3,
        "visual_review_recommended_blocks": 1,
    }

    layout_summary = _extract_layout_regression_summary(
        {
            "total_pages_evaluated": 8,
            "flagged_pages": [4, 7],
            "summary": {
                "flagged_page_count": 2,
                "formula_count_mismatch_pages": [7],
                "min_numeric_preservation_ratio": 0.985,
                "min_body_masking_preservation_ratio": 1.0,
                "total_column_order_inversions": 0,
                "total_protected_misaligned": 1,
                "total_protected_overlaps": 0,
                "total_protected_order_inversions": 0,
                "total_protected_abnormal_gaps": 0,
            },
        }
    )
    assert layout_summary is not None
    assert layout_summary["flagged_page_count"] == 2
    assert layout_summary["flagged_pages"] == [4, 7]
    assert layout_summary["total_pages_evaluated"] == 8
    assert layout_summary["total_protected_misaligned"] == 1


# ----------------------------------------------------------------------
# Pass 2 Mandatory & Recommended Audit Verification Tests
# ----------------------------------------------------------------------
def test_mandatory_1_track_c_respects_external_approved_fit_bbox_as_obstacle_and_non_overlap(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None

    # External large paragraph at [50, 225, 260, 265] (w=210, h=40) expands downward (+14pt -> 279)
    # ONLY if needed, wait: here put external block ABOVE s2 or BELOW s2!
    # Put ext_exp at [50, 175, 260, 215] (w=210, h=40) -> expands down to [50, 175, 260, 229]!
    # Siblings s1=[50, 100, 300, 150] and s2=[50, 138, 300, 228] — wait: ext_exp's orig_bbox [50..260, 175..215]
    # overlaps s2's orig_bbox, so s2 would see ext_exp in obstacles anyway unless ext_exp is shifted in x or above!
    # Place ext_exp at [50, 165, 210, 205] and wait: _collect_page_original_obstacles checks x overlap with ext_exp,
    # so put ext_exp at [50, 170, 210, 210] (below s1, NOT overlapping s2=[220..420, 138..228] wait: to hit s2's orig_bbox,
    # ext_exp must NOT overlap s2's orig_bbox initially).
    # Geometry:
    # - ext_exp: [50, 160, 260, 200] (w=210, h=40). Below ext_exp at x=[50..260] is empty!
    # - s1: [270, 100, 480, 165] (x=[270..480], does NOT overlap ext_exp in orig_bbox!)
    # - s2: [270, 145, 480, 212] (x=[270..480] — wait: ext_exp only expands DOWN at x=[50..260], not into x=[270..480]!)
    # How CAN ext_exp's expanded fit_bbox overlap s2's orig_bbox without ext_exp's orig_bbox overlapping s2's orig_bbox?
    # Track D heading right expansion! Wait: _compute_safe_right_expanded_bbox checks orig_bbox obstacles.
    # What if ext_exp is Track D right-expanded [50, 180, 140, 194] -> expands right to [50, 180, 300, 194]?
    # No, _compute_safe_right_expanded_bbox checks all page_blocks!
    # Wait: WHEN does an external approved item's fit_bbox differ from what _collect_page_original_obstacles saw?
    # Case 1: An external approved Track C joint group (g1, g2) or an external Phase 2 approved block
    # whose orig_bbox wasn't in `converged_protected_entries`!
    # Specifically: `ext_ok` is a TRANSLATED block [50, 195, 300, 225] that SURVIVED Phase 2!
    # Because `ext_ok` is TRANSLATED (approved in Phase 2), `ext_ok` is NOT in `converged_protected_entries`!
    # Before Mandatory 1, Track C ONLY put `grp_eval_prot_boxes` (fallback/protected blocks) into `obstacles`,
    # completely IGNORING `ext_ok` (which was an approved translated block in `approved_typeset_items`)!
    # So if s2=[50, 145, 300, 215] overlapped `ext_ok`=[50, 195, 300, 225], Precheck0 didn't collide s2 & ext_ok
    # (say y_ov=20? Wait: Precheck0 would collide if ir>=0.20, so set y_ov=10: ext_ok=[50, 205, 300, 275] h=70,
    # area=17500, ov=10*250=2500, ir=2500/17500=0.14<0.20 -> no Precheck0 collision, and put formula [50,255,300,275]
    # inside union or ext_ok trimmed to [50,205,300,254] so merge fails!).
    # Wait: if s2=[50, 145, 300, 215] and ext_ok=[50, 205, 300, 265], Precheck0 tries merge on (s2, ext_ok) unless blocked.
    # To avoid Precheck0 merge cleanly: set ext_ok=[50, 208, 300, 290] (h=82, y_ov=7pt -> ov=7*250=1750, ir=1750/17500=0.10,
    # or y_ov=5pt: ext_ok=[50, 210, 300, 290], s2=[50, 145, 300, 215], ov=1250/17500=0.071 < 0.10 -> Precheck0 ignores!).
    # Even simpler: `ext_ok` has `x=[50..200], y=[208..260]` (w=150) and `s2=[50, 145, 300, 215]` (w=250, h=70):
    # overlap is [50..200, 208..215] = 150*7 = 1050, ext_ok area = 150*52 = 7800 -> ir=0.134, block merge by putting a
    # small formula at [210, 240, 240, 255] inside union_bbox [50..300, 145..260]!
    # OR even cleaner: `y_ov = 4.0pt` (`_MERGE_Y_OVERLAP_MIN_PT = 4.5` -> Precheck0 does NOT touch `ext_ok` and `s2` at all)!
    # With `s2=[50, 145, 300, 215]` and `ext_ok=[50, 211, 300, 250]`, `y_ov = 4.0 < 4.5`!
    # Look what happens WITHOUT Mandatory 1:
    # Track C trims s2 against seam y=155 -> `s2.fit_bbox = [50, 156, 300, 215]`, which OVERLAPS `ext_ok.fit_bbox = [50, 211, 300, 250]`!
    # Look what happens WITH Mandatory 1:
    # `ext_ok.fit_bbox` is in `obstacles`, so Track C trims s2 to `[50, 156, 300, 210]`, avoiding `ext_ok` with zero overlap!
    def _draw(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "Sibling top line", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Sibling shared line", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 190), "Sibling bot line", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 232), "External approved line", fontsize=10.0, fontname="helv")

    doc = _make_doc(tmp_path, "mand1.pdf", _draw)
    # Use m1-s1=[50, 100, 300, 178], m1-s2=[50, 145, 300, 215] (seam_y=161.5 -> s2 y0=162.5) and
    # m1-ext=[50, 212.0, 300, 360] (h=148): y_ov with m1-s2 is 3.0pt (<4.5pt -> Precheck0 skips),
    # and ir = 3.0/70 = 0.0428 <= 0.05, iou = 0.0139 <= 0.02 -> Phase 2 does NOT trim m1-ext!
    # Thus m1-ext remains approved with fit_bbox=[50, 212.0, 300, 360], and Track C trims m1-s2 to 211.0!
    blocks_a = [
        Block(
            id="m1-s1",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 178.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Sibling top line Sibling shared line",
            translation_text="兄弟上段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-m1",
            split_spec_id="sp-m1",
            split_role="top",
        ),
        Block(
            id="m1-s2",
            page_index=0,
            bbox=[50.0, 145.0, 300.0, 215.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Sibling shared line Sibling bot line",
            translation_text="兄弟下段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-m1",
            split_spec_id="sp-m1",
            split_role="bottom",
        ),
        Block(
            id="m1-ext",
            page_index=0,
            bbox=[50.0, 212.0, 300.0, 360.0],
            kind=BlockKind.PARAGRAPH,
            source_text="External approved line",
            translation_text="外部承認済み段落。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=cfg)
    mono_a = tmp_path / "mand1_a.pdf"
    res_a, iss_a = adapter.typeset_and_export(
        document=doc,
        blocks=blocks_a,
        page_indices=[0],
        mono_output_path=mono_a,
        dual_output_path=None,
        job_id="job-m1-a",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_a = {b.id: b for b in res_a}
    assert by_a["m1-s1"].status == BlockStatus.TRANSLATED
    assert by_a["m1-s2"].status == BlockStatus.TRANSLATED
    assert by_a["m1-ext"].status == BlockStatus.TRANSLATED
    s2_trim = [i.details["trimmed_bbox"] for i in iss_a if i.block_id == "m1-s2" and i.code == "PROTECTED_OVERLAP_TRIMMED"][0]
    assert s2_trim[3] <= 211.0  # Trimmed above m1-ext's fit_bbox y0=212.0
    txt_a = _extract_pdf_text(mono_a)
    assert "兄弟上段" in txt_a and "兄弟下段" in txt_a and "外部承認済み段落" in txt_a

    # Case B: external approved item trims s2 from 215 (h=52.5) down to 211.0 (h=48.5), causing refit_failed -> Track C rejects (s1, s2), keeps ext!
    chosen_b = "\n".join(f"行{i}。" for i in range(6))
    _, _, f_orig_8 = fit_japanese_text_in_bbox(
        chosen_b, [50.0, 145.0, 300.0, 215.0], 10.0, 8.0,
        ja_font=ja_font_obj, first_baseline_em=1.20, vertical_slack_em=0.45, source_font_size=10.0,
    )
    _, _, f_no_ext = fit_japanese_text_in_bbox(
        chosen_b, [50.0, 162.5, 300.0, 215.0], 10.0, 7.0,
        ja_font=ja_font_obj, first_baseline_em=1.20, vertical_slack_em=0.45, line_height_factor=1.22, source_font_size=10.0,
    )
    _, _, f_with_ext = fit_japanese_text_in_bbox(
        chosen_b, [50.0, 162.5, 300.0, 211.0], 10.0, 7.0,
        ja_font=ja_font_obj, first_baseline_em=1.20, vertical_slack_em=0.45, line_height_factor=1.22, source_font_size=10.0,
    )
    assert f_orig_8 and f_no_ext and not f_with_ext
    blocks_b = [b.model_copy(deep=True) for b in blocks_a]
    blocks_b[1].translation_text = chosen_b
    res_b, iss_b = adapter.typeset_and_export(
        document=doc,
        blocks=blocks_b,
        page_indices=[0],
        mono_output_path=tmp_path / "mand1_b.pdf",
        dual_output_path=None,
        job_id="job-m1-b",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_b = {b.id: b for b in res_b}
    assert by_b["m1-ext"].status == BlockStatus.TRANSLATED
    assert by_b["m1-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_b["m1-s2"].status == BlockStatus.FALLBACK_ORIGINAL
    s2_iss = [i for i in iss_b if i.block_id == "m1-s2"]
    assert s2_iss and s2_iss[0].details.get("joint_rescue_rejected_reason") == "refit_failed"


def test_mandatory_2_expanded_collision_deterministic_cancel_and_shuffle_invariance(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None

    # Geometry where BOTH blocks expand into the shared empty box [200, 60, 300, 70]:
    # - exp_top (heading): orig [200, 42, 300, 56] -> right blocked by obs_top_r=[302, 40, 360, 58],
    #   expands DOWN into [200, 42, 300, 70] (because at y=[56..70], x=[200..300] has NO original obstacle!).
    # - exp_bot (heading): orig [50, 60, 140, 74] -> expands RIGHT into [50, 60, 300, 74]
    #   (because at y=[60..74], x=[140..300] has NO original obstacle!).
    # After Phase 2 convergence, exp_top.fit_bbox and exp_bot.fit_bbox collide in [200, 60, 300, 70]!
    # Deterministic order keeps exp_top (y0=42) and cancels exp_bot (y0=60) to fallback!
    top_text = "2.1. センサー配置最適化手法"
    bot_text = "2.2. 長距離無線ネットワークにおける高速チャネル推定方式"
    _, _, f_top_orig = fit_japanese_text_in_bbox(top_text, [200.0, 42.0, 300.0, 56.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
    _, _, f_top_down = fit_japanese_text_in_bbox(top_text, [200.0, 42.0, 300.0, 70.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
    if f_top_orig or not f_top_down:
        top_text = "2.1. 高密度センサー配置"
        for cand in (
            "2.1. 室内環境における高密度無線センサー配置設計",
            "2.1. 室内無線計測に向けた高密度センサーノード配置最適化",
        ):
            _, _, fo = fit_japanese_text_in_bbox(cand, [200.0, 42.0, 300.0, 56.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
            _, _, fd = fit_japanese_text_in_bbox(cand, [200.0, 42.0, 300.0, 70.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
            if not fo and fd:
                top_text = cand
                break
    _, _, f_bot_orig = fit_japanese_text_in_bbox(bot_text, [50.0, 60.0, 140.0, 74.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
    _, _, f_bot_right = fit_japanese_text_in_bbox(bot_text, [50.0, 60.0, 300.0, 74.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
    assert not f_bot_orig and f_bot_right

    def _draw(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(200, 52), "2.1. Sensor", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(305, 52), "ObsR", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(50, 70), "2.2. Channel", fontsize=10.0, fontname="helv")

    doc = _make_doc(tmp_path, "mand2.pdf", _draw)
    base_blocks = [
        Block(
            id="exp-top",
            page_index=0,
            bbox=[200.0, 42.0, 300.0, 56.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="2.1. Sensor",
            translation_text=top_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="obs-top-r",
            page_index=0,
            bbox=[302.0, 40.0, 360.0, 58.0],
            kind=BlockKind.PARAGRAPH,
            source_text="ObsR",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="exp-bot",
            page_index=0,
            bbox=[50.0, 60.0, 140.0, 74.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="2.2. Channel",
            translation_text=bot_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=cfg)
    orders: list[list[Block]] = [
        [b.model_copy(deep=True) for b in base_blocks],
        [b.model_copy(deep=True) for b in reversed(base_blocks)],
    ]
    for seed in (7, 42, 99):
        shuf = [b.model_copy(deep=True) for b in base_blocks]
        random.Random(seed).shuffle(shuf)
        orders.append(shuf)

    baseline_state = None
    baseline_txt = None
    for idx, order_blocks in enumerate(orders):
        mono = tmp_path / f"mand2_{idx}.pdf"
        res, iss = adapter.typeset_and_export(
            document=doc,
            blocks=order_blocks,
            page_indices=[0],
            mono_output_path=mono,
            dual_output_path=None,
            job_id=f"job-m2-{idx}",
            job_config=TranslationJobConfig(min_font_size_pt=8.0),
        )
        by_id = {b.id: b for b in res}
        assert by_id["exp-top"].status == BlockStatus.TRANSLATED
        assert "HEADING_OVERFLOW_RESCUED" in by_id["exp-top"].warnings
        assert by_id["exp-bot"].status == BlockStatus.FALLBACK_ORIGINAL
        assert "TYPESETTING_OVERFLOW_FALLBACK" in by_id["exp-bot"].warnings
        bot_iss = [i for i in iss if i.block_id == "exp-bot" and i.code == "TYPESETTING_OVERFLOW_FALLBACK"]
        assert len(bot_iss) == 1
        assert bot_iss[0].details.get("reason") == "expanded_bbox_collision"

        cur_state = {
            b.id: (b.status, tuple(b.warnings), b.fitted_font_size_pt)
            for b in sorted(res, key=lambda x: x.id)
        }
        cur_txt = _extract_pdf_text(mono)
        if baseline_state is None:
            baseline_state = cur_state
            baseline_txt = cur_txt
        else:
            assert cur_state == baseline_state
            assert cur_txt == baseline_txt

    assert baseline_txt is not None
    assert "2.2. Channel" in baseline_txt
    assert "長距離無線ネットワーク" not in baseline_txt
    assert "ObsR" in baseline_txt


def test_mandatory_3_find_band_source_spans_uses_intersection_area_not_midpoint(
    tmp_path: Path,
) -> None:
    def _draw(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(50, 70), "2.3. Head", fontsize=10.0, fontname="helv")
        # Wide span starting at x=160 and extending to x=360 -> midpoint x=260 is OUTSIDE band [140..220],
        # yet intersection [160..220] has positive area!
        page.insert_text(pymupdf.Point(160, 70), "WideSpanExtendingFarBeyondBandEdge", fontsize=10.0, fontname="helv")

    doc = _make_doc(tmp_path, "mand3.pdf", _draw)
    src = pymupdf.open(doc.safe_storage_path)
    try:
        spans = _find_band_source_spans(
            src[0],
            [140.0, 60.0, 220.0, 74.0],
            exclude_bbox=[50.0, 60.0, 140.0, 74.0],
        )
        assert len(spans) >= 1
        assert any(sp[0] >= 155.0 and sp[2] > 220.0 for sp in spans)
    finally:
        src.close()

    # Verify Track D right expansion refuses to cross x=160 even though midpoint is outside band
    # Block downward expansion below [50, 60, 140, 74] so only right expansion can rescue.
    def _draw_r(page: pymupdf.Page) -> None:
        _draw(page)
        page.insert_text(pymupdf.Point(50, 86), "DownObs", fontsize=9.0, fontname="helv")

    doc_r = _make_doc(tmp_path, "mand3_r.pdf", _draw_r)
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    adapter = NativePreservingAdapter(config=cfg)
    mono = tmp_path / "mand3_out.pdf"
    blk = Block(
        id="m3-h",
        page_index=0,
        bbox=[50.0, 60.0, 140.0, 74.0],
        kind=BlockKind.HEADING,
        semantic_category="section_heading",
        source_text="2.3. Head",
        translation_text="2.3. 非常に長い見出しテキストで幅150pt以上必要な項目",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    obs_down = Block(
        id="m3-down-obs",
        page_index=0,
        bbox=[50.0, 74.5, 140.0, 92.0],
        kind=BlockKind.PARAGRAPH,
        source_text="DownObs",
        status=BlockStatus.PROTECTED_SKIP,
        font_size_pt=9.0,
    )
    res, _ = adapter.typeset_and_export(
        document=doc_r,
        blocks=[blk, obs_down],
        page_indices=[0],
        mono_output_path=mono,
        dual_output_path=None,
        job_id="job-m3",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b.status for b in res}["m3-h"] == BlockStatus.FALLBACK_ORIGINAL
    assert "WideSpanExtendingFarBeyondBandEdge" in _extract_pdf_text(mono)


def test_track_c_secondary_grouping_70pct_threshold_and_gate_rejection_details(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    adapter = NativePreservingAdapter(config=cfg)

    # 1) Secondary grouping threshold: Phase 2 rejected blocks (parent_block_id=None, split_spec_id=None)
    #    with y_ov=4.0 (< 4.5 so Precheck0 ignores) and formula overlapping both.
    #    - 75% x-overlap -> grouped in sec_comps_map, reaches Track C gates, sets joint_rescue_rejected_reason
    #    - 60% x-overlap -> NOT grouped in sec_comps_map, joint_rescue_rejected_reason absent
    def _draw_sec(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "Sec one line", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 175), "Sec two line", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 196), "F_SEC", fontsize=10.0, fontname="helv")

    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None
    # Formula at [50, 163, 330, 225] trims sec1 [100..200] to [100..162] (h=62, loss=38%<=40%)
    # and trims sec2 [196..280] (h=84) to [226..280] (h=54, loss=35.7%<=40%).
    # Pick lengths that fit orig bboxes at 8pt yet fail trimmed bboxes even at 7pt / lhf=1.22 -> refit_failed!
    chosen_sec1 = None
    for reps in range(5, 60):
        cand = "第一段落の長い訳文。" * reps
        _, _, fo = fit_japanese_text_in_bbox(cand, [50.0, 100.0, 250.0, 200.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
        _, _, ft = fit_japanese_text_in_bbox(cand, [50.0, 100.0, 250.0, 162.0], 10.0, 7.0, ja_font=ja_font_obj, line_height_factor=1.22, source_font_size=10.0)
        if fo and not ft:
            chosen_sec1 = cand
            break
    assert chosen_sec1 is not None

    chosen_sec2 = None
    for reps in range(5, 60):
        cand = "第二段落の長い訳文。" * reps
        _, _, fo = fit_japanese_text_in_bbox(cand, [100.0, 196.0, 300.0, 280.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
        _, _, ft = fit_japanese_text_in_bbox(cand, [100.0, 226.0, 300.0, 280.0], 10.0, 7.0, ja_font=ja_font_obj, line_height_factor=1.22, source_font_size=10.0)
        if fo and not ft:
            chosen_sec2 = cand
            break
    assert chosen_sec2 is not None

    doc_sec = _make_doc(tmp_path, "track_c_sec.pdf", _draw_sec)
    for tag, x0_b, x1_b, expect_grouped in (
        ("ge70", 100.0, 300.0, True),   # w1=200 [50..250], w2=200 [100..300] -> x_ov=150 (75% >= 70%)
        ("lt70", 130.0, 330.0, False),  # w1=200 [50..250], w2=200 [130..330] -> x_ov=120 (60% < 70%)
    ):
        sec_blocks = [
            Block(
                id=f"sec1-{tag}",
                page_index=0,
                bbox=[50.0, 100.0, 250.0, 200.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Sec one line",
                translation_text=chosen_sec1,
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id=f"sec2-{tag}",
                page_index=0,
                bbox=[x0_b, 196.0, x1_b, 280.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Sec two line",
                translation_text=chosen_sec2,
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id=f"sec-f-{tag}",
                page_index=0,
                bbox=[50.0, 163.0, 330.0, 225.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F_SEC",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
        ]
        res_s, iss_s = adapter.typeset_and_export(
            document=doc_sec,
            blocks=sec_blocks,
            page_indices=[0],
            mono_output_path=tmp_path / f"sec_{tag}.pdf",
            dual_output_path=None,
            job_id=f"job-sec-{tag}",
            job_config=TranslationJobConfig(min_font_size_pt=8.0),
        )
        assert {b.id: b.status for b in res_s}[f"sec1-{tag}"] == BlockStatus.FALLBACK_ORIGINAL
        s1_iss = [i for i in iss_s if i.block_id == f"sec1-{tag}"]
        assert len(s1_iss) == 1
        if expect_grouped:
            assert "joint_rescue_rejected_reason" in s1_iss[0].details
        else:
            assert "joint_rescue_rejected_reason" not in s1_iss[0].details

    # 2) Gate-by-gate rejection reasons in details:
    #    - overbar_protected_overlap
    #    - trim_height_loss_exceeded
    #    - trim_no_free_y_interval
    #    - double_printing_risk (outside span)
    #    - span_coverage_insufficient (including 5% < uncovered <= 15% tightened by Recommended 1!)
    def _draw_gates(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "Top sibling alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Shared sibling beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "Bottom sibling gamma", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 224), "G_FORMULA", fontsize=10.0, fontname="helv")

    doc_g = _make_doc(tmp_path, "track_c_gates.pdf", _draw_gates)
    base_sib = [
        Block(
            id="g-s1",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 165.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Top sibling alpha Shared sibling beta",
            translation_text="兄弟上段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-g",
            split_spec_id="sp-g",
            split_role="top",
        ),
        Block(
            id="g-s2",
            page_index=0,
            bbox=[50.0, 145.0, 300.0, 212.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Shared sibling beta Bottom sibling gamma",
            translation_text="兄弟下段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-g",
            split_spec_id="sp-g",
            split_role="bottom",
        ),
    ]

    # Gate 1: overbar_protected_overlap
    ob_blocks = [b.model_copy(deep=True) for b in base_sib] + [
        Block(
            id="g-ob-f",
            page_index=0,
            bbox=[180.0, 102.0, 240.0, 118.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="G_FORMULA",
            status=BlockStatus.PROTECTED_SKIP,
        )
    ]
    ob_blocks[0].inline_math_spans = [
        InlineMathSpan(
            context_text="兄弟上段。",
            target_text="上",
            role="sub",
            orig_overbar_bbox=[185.0, 104.0, 225.0, 114.0],
        )
    ]
    _, iss_ob = adapter.typeset_and_export(
        document=doc_g, blocks=ob_blocks, page_indices=[0],
        mono_output_path=tmp_path / "gate_ob.pdf", dual_output_path=None,
        job_id="job-g-ob", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert [i for i in iss_ob if i.block_id == "g-s1"][0].details["joint_rescue_rejected_reason"] == "overbar_protected_overlap"

    # Gate 2a: trim_height_loss_exceeded (> 40%)
    hl_blocks = [b.model_copy(deep=True) for b in base_sib] + [
        Block(
            id="g-hl-f",
            page_index=0,
            bbox=[50.0, 180.0, 300.0, 212.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="G_FORMULA",
            status=BlockStatus.PROTECTED_SKIP,
        )
    ]
    _, iss_hl = adapter.typeset_and_export(
        document=doc_g, blocks=hl_blocks, page_indices=[0],
        mono_output_path=tmp_path / "gate_hl.pdf", dual_output_path=None,
        job_id="job-g-hl", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert [i for i in iss_hl if i.block_id == "g-s1"][0].details["joint_rescue_rejected_reason"] == "trim_height_loss_exceeded"

    # Gate 2b: trim_no_free_y_interval
    nf_blocks = [b.model_copy(deep=True) for b in base_sib] + [
        Block(
            id="g-nf-f",
            page_index=0,
            bbox=[50.0, 140.0, 300.0, 220.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="G_FORMULA",
            status=BlockStatus.PROTECTED_SKIP,
        )
    ]
    _, iss_nf = adapter.typeset_and_export(
        document=doc_g, blocks=nf_blocks, page_indices=[0],
        mono_output_path=tmp_path / "gate_nf.pdf", dual_output_path=None,
        job_id="job-g-nf", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert [i for i in iss_nf if i.block_id == "g-s1"][0].details["joint_rescue_rejected_reason"] == "trim_no_free_y_interval"

    # Gate 4a: double_printing_risk (outside span in trimmed band)
    def _draw_out(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 111), "OutsideSpan", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(210, 111), "x=1", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 130), "Top sibling alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Shared sibling beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "Bottom sibling gamma", fontsize=10.0, fontname="helv")

    doc_out = _make_doc(tmp_path, "track_c_gate_dbl.pdf", _draw_out)
    dbl_blocks = [b.model_copy(deep=True) for b in base_sib] + [
        Block(
            id="g-dbl-f",
            page_index=0,
            bbox=[200.0, 100.0, 300.0, 115.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="x=1",
            status=BlockStatus.PROTECTED_SKIP,
        )
    ]
    _, iss_dbl = adapter.typeset_and_export(
        document=doc_out, blocks=dbl_blocks, page_indices=[0],
        mono_output_path=tmp_path / "gate_dbl.pdf", dual_output_path=None,
        job_id="job-g-dbl", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert [i for i in iss_dbl if i.block_id == "g-s1"][0].details["joint_rescue_rejected_reason"] == "double_printing_risk"

    # Gate 5: span_coverage_insufficient + Recommended 1 (5% tolerance: ~8% uncovered must fail!)
    # Place an adjacent fallback block touching x0=50.0 (no y-overlap trim, Gate 4 passes),
    # so _compute_clamped_redaction_rect clamps rx0 from 50.0 -> 51.0, leaving >5% of span "Top" (7pt) uncovered!
    def _draw_cov(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(50, 118), "Top", fontsize=7.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Shared sibling beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "Bottom sibling gamma", fontsize=10.0, fontname="helv")

    doc_cov = _make_doc(tmp_path, "track_c_gate_cov.pdf", _draw_cov)
    cov_blocks = [b.model_copy(deep=True) for b in base_sib] + [
        Block(
            id="g-cov-fb",
            page_index=0,
            bbox=[30.0, 100.0, 50.0, 130.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Outside fallback",
            status=BlockStatus.FALLBACK_ORIGINAL,
        )
    ]
    cov_blocks[0].source_text = "Top Shared sibling beta"
    _, iss_cov = adapter.typeset_and_export(
        document=doc_cov, blocks=cov_blocks, page_indices=[0],
        mono_output_path=tmp_path / "gate_cov.pdf", dual_output_path=None,
        job_id="job-g-cov", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert [i for i in iss_cov if i.block_id == "g-s1"][0].details["joint_rescue_rejected_reason"] == "span_coverage_insufficient"

    # Direct verification of Recommended 1 (5% threshold): a span with ~10% uncovered area must return False
    def _draw_10pct(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(50, 115), "SpanTenPct", fontsize=12.0, fontname="helv")

    doc_10 = _make_doc(tmp_path, "cov_10pct.pdf", _draw_10pct)
    src_10 = pymupdf.open(doc_10.safe_storage_path)
    try:
        sp_rects = _find_band_source_spans(src_10[0], [40.0, 95.0, 200.0, 130.0])
        assert sp_rects
        sx0, sy0, sx1, sy1 = sp_rects[0]
        sw = sx1 - sx0
        # Cover 90% of width (leave 10% uncovered: > 5%, <= 15%)
        partial_fit = [round(sx0, 2), round(sy0 - 2.0, 2), round(sx0 + sw * 0.90, 2), round(sy1 + 2.0, 2)]
        dummy_blk = Block(
            id="cov-1", page_index=0, bbox=[sx0, sy0 - 2.0, sx1, sy1 + 2.0],
            kind=BlockKind.PARAGRAPH, source_text="SpanTenPct", translation_text="ダミー",
            status=BlockStatus.TRANSLATED,
        )
        dummy_item = _ProvisionalTypesetItem(
            blk=dummy_blk, fitted_size=9.0, wrapped_lines=["ダミー"],
            active_math_spans=[], fit_bbox=partial_fit, first_baseline_em=0.95,
            vertical_slack_em=0.45, trimmed_top=False, trimmed_bot=False,
            orig_bbox=list(dummy_blk.bbox), render_ready_text="ダミー",
            fit_initial_font=10.0, phase1_fitted_size=9.0, effective_min_font=8.0,
            source_ref_font_size=10.0,
        )
        assert not _verify_joint_rescue_span_coverage(
            src_page=src_10[0],
            group_orig_bboxes=[list(dummy_blk.bbox)],
            group_source_texts=["SpanTenPct"],
            group_eval_protected_entries=[],
            group_items=[dummy_item],
        )
    finally:
        src_10.close()


def test_rendered_pdf_preserves_adjacent_protected_glyphs_text_and_pixels(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None

    def _draw(page: pymupdf.Page) -> None:
        # Track D heading right-expanded next to protected formula at x=262
        page.insert_text(pymupdf.Point(50, 70), "2.3. Head", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(264, 70), "PROT_RIGHT", fontsize=10.0, fontname="helv")
        # Track B trimmed paragraph next to protected formula at y=[170..190]
        page.insert_text(pymupdf.Point(50, 130), "Body trimmed above formula", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(50, 184), "PROT_FORMULA", fontsize=10.0, fontname="helv")
        # Track C joint siblings next to bottom protected formula at y=[310..330]
        page.insert_text(pymupdf.Point(55, 228), "Sib top", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 255), "Sib shared", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 292), "Sib bot", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 324), "PROT_JOINT", fontsize=10.0, fontname="helv")

    doc = _make_doc(tmp_path, "glyph_preserve.pdf", _draw)
    b_trim_txt = "受信信号の振幅成分を正規化して高精度に推定する手法。" * 3
    for reps in range(1, 8):
        cand = "受信信号の振幅成分を正規化し高精度に推定する。" * reps
        _, _, f_t = fit_japanese_text_in_bbox(
            cand, [50.0, 110.0, 260.0, 169.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0
        )
        if f_t:
            b_trim_txt = cand
            break

    blocks = [
        Block(
            id="gp-head", page_index=0, bbox=[50.0, 60.0, 120.0, 74.0],
            kind=BlockKind.HEADING, semantic_category="section_heading",
            source_text="2.3. Head", translation_text="2.3. 節見出しの日本語訳文",
            status=BlockStatus.TRANSLATED, font_size_pt=10.0,
        ),
        Block(
            id="gp-prot-r", page_index=0, bbox=[262.0, 58.0, 350.0, 76.0],
            kind=BlockKind.ISOLATED_FORMULA, source_text="PROT_RIGHT",
            status=BlockStatus.PROTECTED_SKIP, font_size_pt=10.0,
        ),
        Block(
            id="gp-body", page_index=0, bbox=[50.0, 110.0, 260.0, 188.0],
            kind=BlockKind.PARAGRAPH, semantic_category="body",
            source_text="Body trimmed above formula", translation_text=b_trim_txt,
            status=BlockStatus.TRANSLATED, font_size_pt=10.0,
        ),
        Block(
            id="gp-prot-f", page_index=0, bbox=[50.0, 170.0, 260.0, 192.0],
            kind=BlockKind.ISOLATED_FORMULA, source_text="PROT_FORMULA",
            status=BlockStatus.PROTECTED_SKIP, font_size_pt=10.0,
        ),
        Block(
            id="gp-s1", page_index=0, bbox=[50.0, 210.0, 300.0, 270.0],
            kind=BlockKind.PARAGRAPH, source_text="Sib top Sib shared",
            translation_text="兄弟上。", status=BlockStatus.TRANSLATED, font_size_pt=10.0,
            parent_block_id="p-gp", split_spec_id="sp-gp", split_role="top",
        ),
        Block(
            id="gp-s2", page_index=0, bbox=[50.0, 248.0, 300.0, 312.0],
            kind=BlockKind.PARAGRAPH, source_text="Sib shared Sib bot",
            translation_text="兄弟下。", status=BlockStatus.TRANSLATED, font_size_pt=10.0,
            parent_block_id="p-gp", split_spec_id="sp-gp", split_role="bottom",
        ),
        Block(
            id="gp-prot-j", page_index=0, bbox=[50.0, 310.0, 300.0, 332.0],
            kind=BlockKind.ISOLATED_FORMULA, source_text="PROT_JOINT",
            status=BlockStatus.PROTECTED_SKIP, font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=cfg)
    mono = tmp_path / "gp_out.pdf"
    res, _ = adapter.typeset_and_export(
        document=doc, blocks=blocks, page_indices=[0],
        mono_output_path=mono, dual_output_path=None,
        job_id="job-gp", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_id = {b.id: b for b in res}
    assert by_id["gp-head"].status == BlockStatus.TRANSLATED
    assert by_id["gp-body"].status == BlockStatus.TRANSLATED
    assert by_id["gp-s1"].status == BlockStatus.TRANSLATED
    assert by_id["gp-s2"].status == BlockStatus.TRANSLATED

    # Inspect rendered PDF words & pixel ink inside each protected bbox
    out_doc = pymupdf.open(str(mono))
    try:
        out_page = out_doc[0]
        words = out_page.get_text("words")
        word_texts = {w[4] for w in words}
        for label, clip_box in (
            ("PROT_RIGHT", [262.0, 58.0, 350.0, 76.0]),
            ("PROT_FORMULA", [50.0, 170.0, 260.0, 192.0]),
            ("PROT_JOINT", [50.0, 310.0, 300.0, 332.0]),
        ):
            assert label in word_texts
            pix = out_page.get_pixmap(dpi=150, clip=pymupdf.Rect(clip_box), colorspace=pymupdf.csGRAY)
            dark_pixels = sum(1 for px in pix.samples if px < 220)
            assert dark_pixels > 20, f"Protected glyph {label} pixels erased!"
    finally:
        out_doc.close()


def test_recommended_3_and_4_heading_trim_cleanup_and_precheck0_control_char_issue(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None

    # Recommended 3: Section heading expanded in Phase 1 is trimmed in Phase 2 against a
    # Pass-0 fallback block overlapping its orig_bbox -> HEADING_OVERFLOW_RESCUED details must NOT emit stale expand_right!
    def _draw_h_trim(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(50, 70), "2.3. Title", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(50, 62), "FB", fontsize=8.0, fontname="helv")

    doc_h = _make_doc(tmp_path, "rec3_h.pdf", _draw_h_trim)
    h_text = "2.3. 節見出しの長めテキスト"
    for cand in ("2.3. 無線センサ構成の概要", "2.3. 無線センサ構成と実験システム概要"):
        _, _, f_orig = fit_japanese_text_in_bbox(cand, [50.0, 60.0, 130.0, 74.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
        _, _, f_right = fit_japanese_text_in_bbox(cand, [50.0, 60.0, 300.0, 74.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
        if not f_orig and f_right:
            h_text = cand
            break

    h_blocks = [
        Block(
            id="r3-h",
            page_index=0,
            bbox=[50.0, 60.0, 130.0, 74.0],
            kind=BlockKind.HEADING,
            semantic_category="section_heading",
            source_text="2.3. Title",
            translation_text=h_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Unrelated block that stays FALLBACK_ORIGINAL -> triggers Phase 2 trim on r3-h
        # (does not overlap r3-h horizontally past 130, only top [50..80, 58..63])
        Block(
            id="r3-fb",
            page_index=0,
            bbox=[50.0, 58.0, 80.0, 63.0],
            kind=BlockKind.PARAGRAPH,
            source_text="FB",
            status=BlockStatus.FALLBACK_ORIGINAL,
            font_size_pt=8.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=cfg)
    res_h, iss_h = adapter.typeset_and_export(
        document=doc_h, blocks=h_blocks, page_indices=[0],
        mono_output_path=tmp_path / "rec3_h_out.pdf", dual_output_path=None,
        job_id="job-r3", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    # After Phase 2 trims r3-h back to orig_bbox width [50..130, 64..74], it falls back and never emits HEADING_OVERFLOW_RESCUED
    assert res_h[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert not any(i.code == "HEADING_OVERFLOW_RESCUED" for i in iss_h)

    # Recommended 4: Precheck0 sibling rescue preserves/records CONTROL_CHAR_DROPPED
    def _draw_ctrl(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "Ctrl sib top", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Ctrl shared", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "Ctrl sib bot", fontsize=10.0, fontname="helv")

    doc_c = _make_doc(tmp_path, "rec4_ctrl.pdf", _draw_ctrl)
    ctrl_blocks = [
        Block(
            id="r4-s1",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 165.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Ctrl sib top Ctrl shared",
            translation_text="兄弟上段 \x02 の訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-r4",
            split_spec_id="sp-r4",
            split_role="top",
        ),
        Block(
            id="r4-s2",
            page_index=0,
            bbox=[50.0, 145.0, 300.0, 212.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Ctrl shared Ctrl sib bot",
            translation_text="兄弟下段の訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-r4",
            split_spec_id="sp-r4",
            split_role="bottom",
        ),
    ]
    res_c, iss_c = adapter.typeset_and_export(
        document=doc_c, blocks=ctrl_blocks, page_indices=[0],
        mono_output_path=tmp_path / "rec4_ctrl_out.pdf", dual_output_path=None,
        job_id="job-r4", job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_c = {b.id: b for b in res_c}
    assert by_c["r4-s1"].status == BlockStatus.TRANSLATED
    assert by_c["r4-s2"].status == BlockStatus.TRANSLATED
    assert "CONTROL_CHAR_DROPPED" in by_c["r4-s1"].warnings
    ctrl_iss = [i for i in iss_c if i.block_id == "r4-s1" and i.code == "CONTROL_CHAR_DROPPED"]
    assert len(ctrl_iss) == 1
    assert ctrl_iss[0].fallback_applied is False


class _RecordingShortenTranslator(TranslationAdapter):
    adapter_version = "mock-rec-shorten-1.0"
    prompt_version = "pfml3-v1"
    is_mock = True

    def __init__(
        self,
        *,
        raise_on_call_indices: set[int] | None = None,
        on_shorten_call: Any = None,
        emit_numeric_mismatch_block_key: str | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.raise_on_call_indices = raise_on_call_indices or set()
        self.on_shorten_call = on_shorten_call
        self.emit_numeric_mismatch_block_key = emit_numeric_mismatch_block_key
        self._shorten_idx = 0

    def check_health(self) -> dict[str, str | bool | None]:
        return {"status": "connected_mock", "is_mock": True, "model_name": "mock", "quantization": "MOCK", "detail": "ok"}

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
        self.calls.append(
            {
                "source_text": source_text,
                "context": context,
                "glossary_entries": list(glossary_entries or []),
            }
        )
        is_shorten = bool(context and "約75%以下" in context)
        if is_shorten:
            cur_s_idx = self._shorten_idx
            self._shorten_idx += 1
            if self.on_shorten_call is not None:
                self.on_shorten_call(cur_s_idx)
            if cur_s_idx in self.raise_on_call_indices:
                raise RuntimeError("simulated LLM failure during shorten")
            if self.emit_numeric_mismatch_block_key and self.emit_numeric_mismatch_block_key in source_text:
                # 56-char orig_trans (51/55=0.927 ja_ratio) -> 30-char shortened (28/30=0.933 ja_ratio, 0.536 len_ratio, <=35 stub)
                txt = "提案手法では99件の実験において高い精度を実証したのだ。"
            else:
                txt = "提案手法の高精度を実験で示した。手法は安定で高速だ。"
        else:
            if self.emit_numeric_mismatch_block_key and self.emit_numeric_mismatch_block_key in source_text:
                # 100 vs 9999 triggers non-fatal NUMERIC_VALUE_MISMATCH warning in Stage 8
                txt = "本論文では9999件の実験において提案手法が高い精度を達成することを詳細な統計分析を通じて一貫して示している。"
            elif "SHORT_OK" in source_text:
                txt = "通常の短い訳文。"
            else:
                txt = "本論文では提案手法が高い精度を達成することを詳細な実験および統計分析を通じて一貫して明確に示している。"
        return TranslationAdapterResponse(
            translated_text=txt,
            raw_output=txt,
            prompt_used="",
            model_name="mock",
            quantization="MOCK",
            finish_reason="stop",
            is_mock=True,
        )


class _HookableStubPdfAdapter(_ShortenStubPdfAdapter):
    def __init__(
        self,
        *,
        blocks_to_seed: list[Block],
        raise_on_second_pass: bool = False,
        regress_block_id_on_second_pass: str | None = None,
    ) -> None:
        super().__init__(blocks_to_seed=blocks_to_seed)
        self.raise_on_second_pass = raise_on_second_pass
        self.regress_block_id_on_second_pass = regress_block_id_on_second_pass
        self.call_count = 0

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
    ) -> tuple[list[Block], list[ValidationIssue]]:
        self.call_count += 1
        if self.call_count == 2 and self.raise_on_second_pass:
            raise RuntimeError("simulated second pass typeset crash")

        self.typeset_paths.append(mono_output_path)
        marker = f"%pass-{self.call_count}".encode("ascii")
        if mono_output_path is not None:
            mono_output_path.parent.mkdir(parents=True, exist_ok=True)
            mono_output_path.write_bytes(b"%PDF-1.4\n" + marker + b"\n")
        if dual_output_path is not None:
            dual_output_path.parent.mkdir(parents=True, exist_ok=True)
            dual_output_path.write_bytes(b"%PDF-1.4\n" + marker + b"\n")

        ts_issues: list[ValidationIssue] = []
        for b in blocks:
            if b.status not in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED):
                continue
            txt = b.effective_translation or ""
            should_fb = len(txt) > 35 or (
                self.call_count == 2 and b.id == self.regress_block_id_on_second_pass
            )
            if should_fb:
                b.status = BlockStatus.FALLBACK_ORIGINAL
                b.translation_provenance = "fallback_original"
                if "TYPESETTING_OVERFLOW_FALLBACK" not in b.warnings:
                    b.warnings.append("TYPESETTING_OVERFLOW_FALLBACK")
                ts_issues.append(
                    ValidationIssue(
                        id=f"iss-ovf-{self.call_count}-{b.id}",
                        job_id=job_id,
                        document_id=document.id,
                        page_index=b.page_index,
                        block_id=b.id,
                        bbox=b.bbox,
                        code="TYPESETTING_OVERFLOW_FALLBACK",
                        severity=IssueSeverity.WARNING,
                        message="overflow",
                        fallback_applied=True,
                    )
                )
        return blocks, ts_issues


def test_track_a_manager_glossary_unconditional_leak_no_cache_and_issue_persistence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unconditional boilerplate leak guard even when phrase exists in orig_s / src_s
    guard_blk = Block(
        id="leak-1",
        page_index=0,
        bbox=[50.0, 50.0, 260.0, 110.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Please follow 以下の制約 and 目標文字数 in your report.",
        status=BlockStatus.TRANSLATED,
    )
    orig_with_phrases = (
        "以下の制約および目標文字数に従って実験結果を詳細に記述し、高い精度を示した。"
    )
    assert not _is_shortened_translation_acceptable(
        block=guard_blk,
        masked_src=guard_blk.source_text,
        orig_translation=orig_with_phrases,
        candidate_text="以下の制約で高精度を実験で示した。",
        finish_reason="stop",
    )
    assert not _is_shortened_translation_acceptable(
        block=guard_blk,
        masked_src=guard_blk.source_text,
        orig_translation=orig_with_phrases,
        candidate_text="目標文字数20文字で高精度を実験で示した。",
        finish_reason="stop",
    )

    doc = _make_doc(tmp_path, "track_a_gl.pdf", lambda p: p.insert_text(pymupdf.Point(50, 80), "Body", fontsize=10.0))
    seed_blocks = [
        Block(
            id=f"{doc.id}:page-1:block-1",
            page_index=0,
            bbox=[50.0, 50.0, 260.0, 100.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Paragraph MISMATCH_KEY evaluated across 100 trials.",
            status=BlockStatus.PENDING,
        ),
        Block(
            id=f"{doc.id}:page-1:block-2",
            page_index=0,
            bbox=[50.0, 120.0, 260.0, 170.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SHORT_OK short paragraph.",
            status=BlockStatus.PENDING,
        ),
    ]
    pdf_adapter = _HookableStubPdfAdapter(blocks_to_seed=seed_blocks)
    translator = _RecordingShortenTranslator(emit_numeric_mismatch_block_key="MISMATCH_KEY")
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    mgr = JobManager(config=cfg, pdf_adapter=pdf_adapter, translation_adapter=translator)
    monkeypatch.setattr(mgr, "_compute_layout_regression_report", lambda **kw: None)

    glossary = Glossary(
        id="gl-1",
        name="Test Glossary",
        version=1,
        entries=[GlossaryEntry(source="trials", target="試行")],
    )
    mgr.db.save_glossary(glossary)
    mgr.db.save_document(doc)
    job = Job(
        id="job-a-gl",
        document_id=doc.id,
        state=JobState.CREATED,
        config=TranslationJobConfig(
            use_mock_translator=True,
            output_dual_pdf=False,
            glossary_id="gl-1",
        ),
    )
    mgr.db.save_job(job)

    finished = mgr.run_job(job.id)
    assert finished.state == JobState.COMPLETED_WITH_WARNINGS

    # Same glossary_entries passed to shortened regeneration call as normal translation calls
    shorten_calls = [c for c in translator.calls if c["context"] and "約75%以下" in c["context"]]
    assert len(shorten_calls) == 1
    assert len(shorten_calls[0]["glossary_entries"]) == 1
    assert shorten_calls[0]["glossary_entries"][0].source == "trials"

    # Adopted block has provenance="shortened_regeneration" & retains Stage 8 translation-stage issue
    saved_blocks = {b.id: b for b in mgr.db.list_blocks(doc.id)}
    b1 = saved_blocks[f"{doc.id}:page-1:block-1"]
    assert b1.translation_provenance == "shortened_regeneration"
    assert "NUMERIC_VALUE_MISMATCH" in b1.warnings
    assert "SHORTENED_REGENERATION_APPLIED" in b1.warnings
    job_issues = mgr.db.list_validation_issues(job.id)
    b1_codes = {i.code for i in job_issues if i.block_id == b1.id}
    assert {"NUMERIC_VALUE_MISMATCH", "SHORTENED_REGENERATION_APPLIED"} <= b1_codes

    # Translation cache must still hold the ORIGINAL long translation, NOT the shortened one
    with mgr.db._connect() as conn:
        cached = conn.execute("SELECT model_output_text FROM translation_cache").fetchall()
    cached_texts = [row[0] for row in cached]
    assert all("99件の実験において高い精度を実証したのだ" not in t for t in cached_texts)
    assert any("詳細な統計分析を通じて一貫して示している" in t for t in cached_texts)

    # Retypeset preserves both NUMERIC_VALUE_MISMATCH and SHORTENED_REGENERATION_APPLIED
    mgr.retypeset_job(job.id)
    rt_codes = {i.code for i in mgr.db.list_validation_issues(job.id) if i.block_id == b1.id}
    assert {"NUMERIC_VALUE_MISMATCH", "SHORTENED_REGENERATION_APPLIED"} <= rt_codes


def test_track_a_manager_llm_exception_second_typeset_exception_and_regression_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1) Mandatory 5: LLM exception skips candidate, records shortened_regeneration_errors, continues
    doc1 = _make_doc(tmp_path, "track_a_llm_err.pdf", lambda p: p.insert_text(pymupdf.Point(50, 80), "Body", fontsize=10.0))
    seed1 = [
        Block(
            id=f"{doc1.id}:page-1:block-1", page_index=0, bbox=[50.0, 50.0, 260.0, 100.0],
            kind=BlockKind.PARAGRAPH, source_text="First overflow fails LLM.", status=BlockStatus.PENDING,
        ),
        Block(
            id=f"{doc1.id}:page-1:block-2", page_index=0, bbox=[50.0, 120.0, 260.0, 170.0],
            kind=BlockKind.PARAGRAPH, source_text="Second overflow succeeds LLM.", status=BlockStatus.PENDING,
        ),
    ]
    mgr1 = JobManager(
        config=AppConfig(runtime_dir=tmp_path / "rt1"),
        pdf_adapter=_HookableStubPdfAdapter(blocks_to_seed=seed1),
        translation_adapter=_RecordingShortenTranslator(raise_on_call_indices={0}),
    )
    monkeypatch.setattr(mgr1, "_compute_layout_regression_report", lambda **kw: None)
    mgr1.db.save_document(doc1)
    mgr1.db.save_job(Job(id="job-llm-err", document_id=doc1.id, state=JobState.CREATED, config=TranslationJobConfig(use_mock_translator=True, output_dual_pdf=False)))
    fin1 = mgr1.run_job("job-llm-err")
    assert fin1.state == JobState.COMPLETED_WITH_WARNINGS
    assert fin1.execution_provenance["shortened_regeneration_calls"] == 2
    assert fin1.execution_provenance["shortened_regeneration_errors"] == 1
    assert fin1.execution_provenance["shortened_regeneration_accepted"] == 1
    assert fin1.execution_provenance["shortened_regeneration_applied"] == 1

    # 2) Mandatory 4: 2nd typeset exception restores 1st-pass blocks, issues, and PDF
    doc2 = _make_doc(tmp_path, "track_a_ts_err.pdf", lambda p: p.insert_text(pymupdf.Point(50, 80), "Body", fontsize=10.0))
    seed2 = [
        Block(
            id=f"{doc2.id}:page-1:block-1", page_index=0, bbox=[50.0, 50.0, 260.0, 100.0],
            kind=BlockKind.PARAGRAPH, source_text="Overflow triggers 2nd typeset crash.", status=BlockStatus.PENDING,
        ),
        Block(
            id=f"{doc2.id}:page-1:block-2", page_index=0, bbox=[50.0, 120.0, 260.0, 170.0],
            kind=BlockKind.PARAGRAPH, source_text="SHORT_OK normal block.", status=BlockStatus.PENDING,
        ),
    ]
    mgr2 = JobManager(
        config=AppConfig(runtime_dir=tmp_path / "rt2"),
        pdf_adapter=_HookableStubPdfAdapter(blocks_to_seed=seed2, raise_on_second_pass=True),
        translation_adapter=_RecordingShortenTranslator(),
    )
    monkeypatch.setattr(mgr2, "_compute_layout_regression_report", lambda **kw: None)
    mgr2.db.save_document(doc2)
    mgr2.db.save_job(Job(id="job-ts-err", document_id=doc2.id, state=JobState.CREATED, config=TranslationJobConfig(use_mock_translator=True, output_dual_pdf=False)))
    fin2 = mgr2.run_job("job-ts-err")
    assert fin2.state == JobState.COMPLETED_WITH_WARNINGS
    assert fin2.execution_provenance["shortened_regeneration_applied"] == 0
    saved2 = {b.id: b for b in mgr2.db.list_blocks(doc2.id)}
    assert saved2[f"{doc2.id}:page-1:block-1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TYPESETTING_OVERFLOW_FALLBACK" in saved2[f"{doc2.id}:page-1:block-1"].warnings
    assert saved2[f"{doc2.id}:page-1:block-2"].status == BlockStatus.TRANSLATED
    out_pdf2 = Path(mgr2.config.runtime_dir) / "outputs" / "job-ts-err" / f"{doc2.id}.ja.pdf"
    assert b"%pass-1" in out_pdf2.read_bytes()
    assert any(i.code == "TYPESETTING_OVERFLOW_FALLBACK" for i in mgr2.db.list_validation_issues("job-ts-err"))

    # 3) Mandatory 6: 2nd typeset regression (1st-pass translated -> fallback) discards 2nd pass
    doc3 = _make_doc(tmp_path, "track_a_reg.pdf", lambda p: p.insert_text(pymupdf.Point(50, 80), "Body", fontsize=10.0))
    b_unrel_id = f"{doc3.id}:page-1:block-2"
    seed3 = [
        Block(
            id=f"{doc3.id}:page-1:block-1", page_index=0, bbox=[50.0, 50.0, 260.0, 100.0],
            kind=BlockKind.PARAGRAPH, source_text="Overflow block.", status=BlockStatus.PENDING,
        ),
        Block(
            id=b_unrel_id, page_index=0, bbox=[50.0, 120.0, 260.0, 170.0],
            kind=BlockKind.PARAGRAPH, source_text="SHORT_OK unrelated block.", status=BlockStatus.PENDING,
        ),
    ]
    mgr3 = JobManager(
        config=AppConfig(runtime_dir=tmp_path / "rt3"),
        pdf_adapter=_HookableStubPdfAdapter(
            blocks_to_seed=seed3, regress_block_id_on_second_pass=b_unrel_id
        ),
        translation_adapter=_RecordingShortenTranslator(),
    )
    monkeypatch.setattr(mgr3, "_compute_layout_regression_report", lambda **kw: None)
    mgr3.db.save_document(doc3)
    mgr3.db.save_job(Job(id="job-reg", document_id=doc3.id, state=JobState.CREATED, config=TranslationJobConfig(use_mock_translator=True, output_dual_pdf=False)))
    fin3 = mgr3.run_job("job-reg")
    assert fin3.state == JobState.COMPLETED_WITH_WARNINGS
    assert fin3.execution_provenance["shortened_regeneration_applied"] == 0
    saved3 = {b.id: b for b in mgr3.db.list_blocks(doc3.id)}
    assert saved3[b_unrel_id].status == BlockStatus.TRANSLATED
    assert "SHORTENED_REGENERATION_APPLIED" not in saved3[f"{doc3.id}:page-1:block-1"].warnings
    out_pdf3 = Path(mgr3.config.runtime_dir) / "outputs" / "job-reg" / f"{doc3.id}.ja.pdf"
    assert b"%pass-1" in out_pdf3.read_bytes()


def test_track_a_manager_cancellation_during_shortened_regeneration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _make_doc(tmp_path, "track_a_cancel.pdf", lambda p: p.insert_text(pymupdf.Point(50, 80), "Body", fontsize=10.0))
    seed = [
        Block(
            id=f"{doc.id}:page-1:block-1", page_index=0, bbox=[50.0, 50.0, 260.0, 100.0],
            kind=BlockKind.PARAGRAPH, source_text="Overflow block 1.", status=BlockStatus.PENDING,
        ),
        Block(
            id=f"{doc.id}:page-1:block-2", page_index=0, bbox=[50.0, 120.0, 260.0, 170.0],
            kind=BlockKind.PARAGRAPH, source_text="Overflow block 2.", status=BlockStatus.PENDING,
        ),
    ]
    pdf_adapter = _HookableStubPdfAdapter(blocks_to_seed=seed)
    mgr_box: list[JobManager] = []

    def _cancel_on_first_shorten(_idx: int) -> None:
        mgr_box[0].request_cancel("job-cancel-shorten")

    translator = _RecordingShortenTranslator(on_shorten_call=_cancel_on_first_shorten)
    mgr = JobManager(
        config=AppConfig(runtime_dir=tmp_path / "rt"),
        pdf_adapter=pdf_adapter,
        translation_adapter=translator,
    )
    mgr_box.append(mgr)
    monkeypatch.setattr(mgr, "_compute_layout_regression_report", lambda **kw: None)
    mgr.db.save_document(doc)
    mgr.db.save_job(Job(id="job-cancel-shorten", document_id=doc.id, state=JobState.CREATED, config=TranslationJobConfig(use_mock_translator=True, output_dual_pdf=False)))

    res = mgr.run_job("job-cancel-shorten")
    assert res.state == JobState.CANCELED
    assert pdf_adapter.call_count == 1  # 2nd typeset never ran
    assert not any(
        "SHORTENED_REGENERATION_APPLIED" in b.warnings for b in mgr.db.list_blocks(doc.id)
    )
    out_dir = Path(mgr.config.runtime_dir) / "outputs" / "job-cancel-shorten"
    assert not list(out_dir.iterdir()) if out_dir.exists() else True


# ----------------------------------------------------------------------
# Pass 3 Tests: Phase 1 B rescue, Track C transitive closure, Ratio 0.95 + rejections
# ----------------------------------------------------------------------
def test_pass3_phase1_large_paragraph_b_rescue_approve_floor_and_mandatory2(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None
    adapter = NativePreservingAdapter(config=cfg)

    # 1) Line-height compression (1.28/1.25/1.22) rescues Phase 1 intrinsic overflow
    #    when downward expansion is blocked by a protected block right below [50..260, 181..200].
    box_lhf = [50.0, 100.0, 260.0, 180.0]  # w=210>150, h=80>30
    unit = "提案手法は受信電力の振幅成分を正規化して高精度に推定する。"
    chosen_lhf = None
    for reps in range(2, 30):
        cand = unit * reps
        _, _, f_132 = fit_japanese_text_in_bbox(
            cand, box_lhf, 10.0, 8.0, ja_font=ja_font_obj, line_height_factor=1.32, source_font_size=10.0
        )
        sz_c, _, f_122 = fit_japanese_text_in_bbox(
            cand, box_lhf, 10.0, 8.0, ja_font=ja_font_obj, line_height_factor=1.22, source_font_size=10.0
        )
        if not f_132 and f_122 and sz_c >= 8.0:
            chosen_lhf = cand
            break
    assert chosen_lhf is not None

    def _draw_lhf(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 130), "Intrinsic overflow body", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "PROT_BELOW", fontsize=10.0, fontname="helv")

    doc_lhf = _make_doc(tmp_path, "p3_p1_lhf.pdf", _draw_lhf)
    blocks_lhf = [
        Block(
            id="p3-lhf",
            page_index=0,
            bbox=box_lhf,
            kind=BlockKind.PARAGRAPH,
            semantic_category="body",
            source_text="Intrinsic overflow body",
            translation_text=chosen_lhf,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p3-prot-below",
            page_index=0,
            bbox=[50.0, 181.0, 260.0, 200.0],
            kind=BlockKind.ISOLATED_FORMULA,
            semantic_category="formula",
            source_text="PROT_BELOW",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
    ]
    mono_lhf = tmp_path / "p3_p1_lhf_out.pdf"
    res_lhf, iss_lhf = adapter.typeset_and_export(
        document=doc_lhf,
        blocks=blocks_lhf,
        page_indices=[0],
        mono_output_path=mono_lhf,
        dual_output_path=None,
        job_id="job-p3-lhf",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_lhf = {b.id: b for b in res_lhf}
    assert by_lhf["p3-lhf"].status == BlockStatus.TRANSLATED
    assert by_lhf["p3-lhf"].fitted_font_size_pt >= 8.0
    assert "PARAGRAPH_OVERFLOW_RESCUED" in by_lhf["p3-lhf"].warnings
    lhf_issues = [i for i in iss_lhf if i.block_id == "p3-lhf" and i.code == "PARAGRAPH_OVERFLOW_RESCUED"]
    assert len(lhf_issues) == 1
    assert lhf_issues[0].fallback_applied is False
    used_lhf = lhf_issues[0].details.get("line_height_factor")
    assert used_lhf in (1.28, 1.25, 1.22)
    assert "relaxed_min_font_pt" not in lhf_issues[0].details
    assert _compute_fallback_breakdown(res_lhf, iss_lhf)["visual_review_recommended_blocks"] == 1

    # Verify rendered PDF actually drew lines using the compressed line_height_factor (< 1.30 * fs)
    out_doc_lhf = pymupdf.open(str(mono_lhf))
    try:
        line_ys: list[float] = []
        for b_d in out_doc_lhf[0].get_text("dict").get("blocks", []):
            if b_d.get("type", 0) != 0:
                continue
            for ln in b_d.get("lines", []):
                ln_txt = "".join(sp.get("text", "") for sp in ln.get("spans", []))
                if "提案手法" in ln_txt or "推定" in ln_txt or "振幅" in ln_txt:
                    line_ys.append(float(ln["bbox"][1]))
        assert len(line_ys) >= 2
        deltas = [line_ys[i + 1] - line_ys[i] for i in range(len(line_ys) - 1) if line_ys[i + 1] > line_ys[i] + 1.0]
        assert deltas
        assert min(deltas) < float(by_lhf["p3-lhf"].fitted_font_size_pt) * 1.30
    finally:
        out_doc_lhf.close()

    # 2) Font floor relaxation max(7.0, min_font_size_pt - 1.0) + line-height compression
    #    when compression alone fails at user min_font_size_pt.
    chosen_relax = None
    for reps in range(4, 40):
        cand = unit * reps
        _, _, f_8_122 = fit_japanese_text_in_bbox(
            cand, box_lhf, 10.0, 8.0, ja_font=ja_font_obj, line_height_factor=1.22, source_font_size=10.0
        )
        sz_7, _, f_7_122 = fit_japanese_text_in_bbox(
            cand, box_lhf, 10.0, 7.0, ja_font=ja_font_obj, line_height_factor=1.22, source_font_size=10.0
        )
        if not f_8_122 and f_7_122 and 7.0 <= sz_7 < 8.0:
            chosen_relax = cand
            break
    assert chosen_relax is not None

    blocks_relax = [
        Block(
            id="p3-relax",
            page_index=0,
            bbox=box_lhf,
            kind=BlockKind.PARAGRAPH,
            semantic_category="body",
            source_text="Intrinsic overflow body",
            translation_text=chosen_relax,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p3-prot-below2",
            page_index=0,
            bbox=[50.0, 181.0, 260.0, 200.0],
            kind=BlockKind.ISOLATED_FORMULA,
            semantic_category="formula",
            source_text="PROT_BELOW",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
    ]
    mono_relax = tmp_path / "p3_p1_relax_out.pdf"
    res_relax, iss_relax = adapter.typeset_and_export(
        document=doc_lhf,
        blocks=blocks_relax,
        page_indices=[0],
        mono_output_path=mono_relax,
        dual_output_path=None,
        job_id="job-p3-relax",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_relax = {b.id: b for b in res_relax}
    assert by_relax["p3-relax"].status == BlockStatus.TRANSLATED
    assert 7.0 <= by_relax["p3-relax"].fitted_font_size_pt < 8.0
    rel_issues = [i for i in iss_relax if i.block_id == "p3-relax" and i.code == "PARAGRAPH_OVERFLOW_RESCUED"]
    assert len(rel_issues) == 1
    assert rel_issues[0].details.get("relaxed_min_font_pt") == 7.0
    assert rel_issues[0].details.get("line_height_factor") in (1.32, 1.28, 1.25, 1.22)
    assert _compute_fallback_breakdown(res_relax, iss_relax)["visual_review_recommended_blocks"] == 1
    assert "提案手法は受信電力の振幅成分を正規化" in _extract_pdf_text(mono_relax)

    # With min_font_size_pt=9.0, floor only relaxes to max(7.0, 9.0-1.0) = 8.0 -> must fallback!
    res_strict, _ = adapter.typeset_and_export(
        document=doc_lhf,
        blocks=[b.model_copy(deep=True) for b in blocks_relax],
        page_indices=[0],
        mono_output_path=tmp_path / "p3_p1_strict_out.pdf",
        dual_output_path=None,
        job_id="job-p3-strict",
        job_config=TranslationJobConfig(min_font_size_pt=9.0),
    )
    assert {b.id: b for b in res_strict}["p3-relax"].status == BlockStatus.FALLBACK_ORIGINAL

    # 3) Mandatory 2 collision check applies when Phase 1 B-rescue uses downward expansion:
    #    para_exp [200, 42, 360, 82] fails orig AND fails orig@7.0/1.22, yet fits down_box [200, 42, 360, 96]
    #    with line_height_factor=1.22; head_bot [50, 84, 140, 98] expands right into [50, 84, 360, 98].
    #    Mandatory 2 cancels the lower-positioned expansion (`head_bot`) or whichever overlaps deterministically!
    para_box = [200.0, 38.0, 360.0, 82.0]  # w=160>150, h=44>30
    para_down = [200.0, 38.0, 360.0, 96.0]  # +14pt down -> collides with [50, 84, 360, 98]
    chosen_m2 = None
    cand_m2 = unit
    for _ in range(40):
        _, _, f_orig_7_122 = fit_japanese_text_in_bbox(
            cand_m2, para_box, 10.0, 7.0, ja_font=ja_font_obj, line_height_factor=1.22, source_font_size=10.0
        )
        _, _, f_down_8_132 = fit_japanese_text_in_bbox(
            cand_m2, para_down, 10.0, 8.0, ja_font=ja_font_obj, line_height_factor=1.32, source_font_size=10.0
        )
        sz_dm, _, f_down_8_122 = fit_japanese_text_in_bbox(
            cand_m2, para_down, 10.0, 8.0, ja_font=ja_font_obj, line_height_factor=1.22, source_font_size=10.0
        )
        if not f_orig_7_122 and not f_down_8_132 and f_down_8_122 and sz_dm >= 8.0:
            chosen_m2 = cand_m2
            break
        cand_m2 += "精度向上。"
    assert chosen_m2 is not None

    head_bot_text = None
    for h_cand in ("2.4. 無線通信実験の拡張見出し", "2.4. 無線通信実験における詳細設定見出し"):
        _, _, fh_o = fit_japanese_text_in_bbox(h_cand, [50.0, 84.0, 140.0, 98.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
        _, _, fh_r = fit_japanese_text_in_bbox(h_cand, [50.0, 84.0, 360.0, 98.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0)
        if not fh_o and fh_r:
            head_bot_text = h_cand
            break
    assert head_bot_text is not None

    def _draw_m2(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(205, 62), "Para exp top", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 94), "2.4. Head", fontsize=10.0, fontname="helv")

    doc_m2 = _make_doc(tmp_path, "p3_p1_m2.pdf", _draw_m2)
    res_m2, iss_m2 = adapter.typeset_and_export(
        document=doc_m2,
        blocks=[
            Block(
                id="p3-para-exp",
                page_index=0,
                bbox=para_box,
                kind=BlockKind.PARAGRAPH,
                semantic_category="body",
                source_text="Para exp top",
                translation_text=chosen_m2,
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p3-head-bot",
                page_index=0,
                bbox=[50.0, 84.0, 140.0, 98.0],
                kind=BlockKind.HEADING,
                semantic_category="section_heading",
                source_text="2.4. Head",
                translation_text=head_bot_text,
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
        ],
        page_indices=[0],
        mono_output_path=tmp_path / "p3_p1_m2_out.pdf",
        dual_output_path=None,
        job_id="job-p3-m2",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_m2 = {b.id: b for b in res_m2}
    assert by_m2["p3-para-exp"].status == BlockStatus.TRANSLATED
    assert "PARAGRAPH_OVERFLOW_EXPANDED" in by_m2["p3-para-exp"].warnings
    assert by_m2["p3-head-bot"].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p3-head-bot" and i.details.get("reason") == "expanded_bbox_collision"
        for i in iss_m2
    )


def test_pass3_track_c_secondary_transitive_closure_and_exclusions(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    adapter = NativePreservingAdapter(config=cfg)

    # Transitive closure: p2_a (Phase 2 double_printing_risk) -> p2_b (Phase 2 double_printing_risk)
    # -> ov_c (TRANSLATED_BLOCK_OVERLAP_FALLBACK winner, height=26<=30, no parent/split)
    # -> ov_d (TRANSLATED_BLOCK_OVERLAP_FALLBACK winner, height=26<=30, no parent/split),
    # while ov_c_loser and ov_d_loser are one-sided Precheck 0 losers (`one_sided_loser_ids`) -> MUST remain excluded!
    # Also verify: ov_c does NOT directly overlap p2_a, and ov_d does NOT directly overlap p2_a or p2_b!
    def _draw_tc(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "P2A top", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 148), "P2A P2B shared", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 168), "P2B OVC shared", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(160, 178), "LOSER_C_KEEP", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 198), "OVC OVD shared", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(160, 208), "LOSER_D_KEEP", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 224), "OVD bottom", fontsize=10.0, fontname="helv")

    doc_tc = _make_doc(tmp_path, "p3_tc.pdf", _draw_tc)
    # Geometry carefully arranged so:
    # - p2_a [50, 100, 300, 155] (h=55) overlaps p2_b [50, 142, 300, 174] (h=32):
    #   Wait: p2_a & p2_b have y_ov=13 -> to skip Precheck 0 merge/seam between p2_a and p2_b,
    #   give y_ov=4.0 (<4.5) between p2_a [50, 100, 300, 148] and p2_b [50, 144, 300, 174] (Wait: formula overlaps p2_b,
    #   OR let p2_a & p2_b share a non-blocking y_ov=4.0 and a formula at [50, 144, 300, 156] -> actually let formula
    #   overlap p2_a [50, 100, 300, 148] or place formula at [50, 100, 300, 110] and p2_a<->p2_b y_ov=4.0)!
    # Let's place:
    # - f_top: [50, 100, 300, 112] -> trims p2_a top!
    # - p2_a: [50, 100, 300, 154] (h=54) -> y_ov with p2_b [50, 150, 300, 180] is 4.0 (< 4.5 -> Precheck 0 ignores!)
    #   Wait: p2_a & p2_b must BOTH be Phase 2 rejected! So put a tiny formula [50, 160, 300, 164] (no, that's only in p2_b),
    #   OR put p2_b overlapping f_bot? No, put p2_a [50, 100, 300, 154] (span at y=148) and p2_b [50, 144, 300, 180]:
    #   If p2_a & p2_b have y_ov=4.0, p2_a gets trimmed by f_top? No, p2_a overlaps p2_b in Phase 2 ONLY if p2_b is in fallback!
    #   How does p2_b become fallback in Phase 2? If p2_b overlaps f_mid [50, 152, 300, 158], wait: f_mid is inside p2_b!
    #   Better: p2_a [50, 100, 300, 150] (y_ov=4 with p2_b [50, 146, 300, 182]):
    #   Put f_a [50, 100, 300, 110] (p2_a trims top -> p2_a stays TRANSLATED if no span at 105! We want p2_a rejected in Phase 2!).
    #   How to make BOTH p2_a and p2_b rejected in Phase 2?
    #   Put p2_a [50, 100, 300, 150] and p2_b [50, 146, 300, 182] and formula f_p2 [210, 142, 300, 154] (h=12)!
    #   - f_p2 overlaps BOTH p2_a bottom [142..150] AND p2_b top [142..154]!
    #   - In Phase 2, p2_a trims [100..141] -> span "P2A P2B shared" at (55, 148) is in p2_a's trimmed band [141..150]
    #     and covered by p2_b (not f_p2!) -> wait: at Phase 2 Pass 0, p2_b is not yet in protected_entries, so p2_a's span
    #     at (55, 148) is NOT inside f_p2 -> p2_a whites it out in Pass 0!
    #   Wait: we want p2_a rejected with `double_printing_risk` or `refit_failed`, OR even simpler:
    #   Just ONE Phase 2 rejected seed `p2_seed` + `ov_c` + `ov_d`! Remember Requirement 2 starts from ANY Phase 2 rejected block!
    #   AND we can ALSO have `p2_a` (`double_printing_risk` because `ov_c` is ALREADY in `protected_entries` at Pass 0 since `ov_c` fell back in Precheck 0!!).
    #   OH!! YES!! Because `ov_c` fell back in Precheck 0, `ov_c` IS ALREADY IN `protected_entries` AT PASS 0 OF PHASE 2!!
    #   So when `p2_a` (or `p2_b`) overlaps `ov_c` AND `f_p2` (or just `ov_c`!), `p2_b`'s span in `ov_c` triggers `double_printing_risk` in Pass 0!!
    def _draw_tc2(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "P2SeedTop", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 158), "SharedSeedC", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 180), "ExpOwnC", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(160, 180), "LOSER_C", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 183), "SharedCD", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 220), "ExpOwnD", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(160, 220), "LOSER_D", fontsize=8.0, fontname="helv")

    doc_tc2 = _make_doc(tmp_path, "p3_tc2.pdf", _draw_tc2)
    tc_blocks = [
        Block(
            id="tc-p2-seed",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 156.0],
            kind=BlockKind.PARAGRAPH,
            source_text="P2SeedTop SharedSeedC",
            translation_text="起点ブロックの訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="tc-ov-c",
            page_index=0,
            bbox=[50.0, 152.0, 300.0, 182.0],  # h=30 (<=30 -> not large paragraph!), y_ov with seed = 4.0 (<4.5)
            kind=BlockKind.PARAGRAPH,
            source_text="SharedSeedC ExpOwnC SharedCD",
            translation_text="中間Cの訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="tc-loser-c",
            page_index=0,
            bbox=[155.0, 175.0, 220.0, 182.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LOSER_C",
            translation_text="敗者Cの極めて長い訳文で統合や継ぎ目には収まらないテキスト。" * 12,
            status=BlockStatus.TRANSLATED,
            font_size_pt=6.0,
        ),
        Block(
            id="tc-ov-d",
            page_index=0,
            bbox=[50.0, 179.0, 300.0, 225.0],  # y_ov with ov-c = 3.0 (<4.5)
            kind=BlockKind.PARAGRAPH,
            source_text="SharedCD ExpOwnD",
            translation_text="連鎖Dの訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="tc-loser-d",
            page_index=0,
            bbox=[155.0, 212.0, 220.0, 225.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LOSER_D",
            translation_text="敗者Dの極めて長い訳文で統合や継ぎ目には収まらないテキスト。" * 12,
            status=BlockStatus.TRANSLATED,
            font_size_pt=8.0,
        ),
    ]
    mono_tc = tmp_path / "p3_tc2_out.pdf"
    res_tc, iss_tc = adapter.typeset_and_export(
        document=doc_tc2,
        blocks=[b.model_copy(deep=True) for b in tc_blocks],
        page_indices=[0],
        mono_output_path=mono_tc,
        dual_output_path=None,
        job_id="job-p3-tc",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_tc = {b.id: b for b in res_tc}
    for rescued_id in ("tc-p2-seed", "tc-ov-c", "tc-ov-d"):
        assert by_tc[rescued_id].status == BlockStatus.TRANSLATED
        j_iss = [i for i in iss_tc if i.block_id == rescued_id and i.code == "PROTECTED_OVERLAP_TRIMMED"]
        assert len(j_iss) == 1
        assert j_iss[0].details.get("joint_rescue") is True
        assert set(j_iss[0].details.get("joint_group_block_ids", [])) == {"tc-p2-seed", "tc-ov-c", "tc-ov-d"}
    # One-sided Precheck 0 losers remain excluded & preserved
    assert by_tc["tc-loser-c"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_tc["tc-loser-d"].status == BlockStatus.FALLBACK_ORIGINAL
    txt_tc = _extract_pdf_text(mono_tc)
    assert "起点ブロックの訳文" in txt_tc
    assert "中間Cの訳文" in txt_tc
    assert "連鎖Dの訳文" in txt_tc
    assert "LOSER_C" in txt_tc
    assert "LOSER_D" in txt_tc

    # Guard rejection on transitive closure group ("1人でも落ちれば全員fallback"):
    # Make tc-ov-d fail refit in its trimmed bbox -> all 3 (tc-p2-seed, tc-ov-c, tc-ov-d) must fallback!
    fail_d_text = None
    cand_d = "連鎖Dの長い訳文。"
    for _ in range(80):
        _, _, fo = fit_japanese_text_in_bbox(cand_d, [50.0, 179.0, 300.0, 225.0], 10.0, 8.0)
        _, _, ft = fit_japanese_text_in_bbox(cand_d, [50.0, 181.5, 300.0, 211.0], 10.0, 7.0, line_height_factor=1.22)
        if fo and not ft:
            fail_d_text = cand_d
            break
        cand_d += "領域不足。"
    assert fail_d_text is not None
    tc_fail_blocks = [b.model_copy(deep=True) for b in tc_blocks]
    tc_fail_blocks[3].translation_text = fail_d_text
    res_tc_fail, iss_tc_fail = adapter.typeset_and_export(
        document=doc_tc2,
        blocks=tc_fail_blocks,
        page_indices=[0],
        mono_output_path=tmp_path / "p3_tc2_fail.pdf",
        dual_output_path=None,
        job_id="job-p3-tc-fail",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_tc_fail = {b.id: b for b in res_tc_fail}
    for bid in ("tc-p2-seed", "tc-ov-c", "tc-ov-d"):
        assert by_tc_fail[bid].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "tc-p2-seed" and i.details.get("joint_rescue_rejected_reason") == "refit_failed"
        for i in iss_tc_fail
    )

    # Exclusion of overflow/glyph fallback + geometric coverage guard rejection on transitive group:
    # 1) An overflow fallback block overlapping tc-ov-d at y=[222..250] (y_ov=3.0<4.5, x_ov=100%>=70%)
    #    is NOT pulled into the group (excluded as TYPESETTING_OVERFLOW_FALLBACK), yet stays FALLBACK_ORIGINAL.
    ovf_blocks = [b.model_copy(deep=True) for b in tc_blocks] + [
        Block(
            id="tc-ovf-excl",
            page_index=0,
            bbox=[50.0, 222.0, 300.0, 250.0],
            kind=BlockKind.PARAGRAPH,
            source_text="OvfExcl",
            translation_text="絶対に枠に収まらない極めて長い過剰翻訳テキスト。" * 10,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
    ]
    res_tc_excl, iss_tc_excl = adapter.typeset_and_export(
        document=doc_tc2,
        blocks=ovf_blocks,
        page_indices=[0],
        mono_output_path=tmp_path / "p3_tc2_excl.pdf",
        dual_output_path=None,
        job_id="job-p3-tc-excl",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_tc_excl = {b.id: b for b in res_tc_excl}
    assert by_tc_excl["tc-ovf-excl"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TYPESETTING_OVERFLOW_FALLBACK" in by_tc_excl["tc-ovf-excl"].warnings
    # Group is only {tc-p2-seed, tc-ov-c, tc-ov-d} (tc-ovf-excl never pulled in!)
    for rescued_id in ("tc-p2-seed", "tc-ov-c", "tc-ov-d"):
        j_iss_ex = [i for i in iss_tc_excl if i.block_id == rescued_id and i.code == "PROTECTED_OVERLAP_TRIMMED"]
        if j_iss_ex:
            assert "tc-ovf-excl" not in j_iss_ex[0].details.get("joint_group_block_ids", [])

    # 2) Outside span in tc-ov-d's trimmed band -> whiteout guard rejects entire transitive group!
    def _draw_tc2_out(page: pymupdf.Page) -> None:
        _draw_tc2(page)
        page.insert_text(pymupdf.Point(240, 220), "OutsideDLabel", fontsize=8.0, fontname="helv")

    doc_tc2_out = _make_doc(tmp_path, "p3_tc2_out.pdf", _draw_tc2_out)
    res_tc_out, iss_tc_out = adapter.typeset_and_export(
        document=doc_tc2_out,
        blocks=[b.model_copy(deep=True) for b in tc_blocks],
        page_indices=[0],
        mono_output_path=tmp_path / "p3_tc2_out_rej.pdf",
        dual_output_path=None,
        job_id="job-p3-tc-out",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_tc_out = {b.id: b for b in res_tc_out}
    for bid in ("tc-p2-seed", "tc-ov-c", "tc-ov-d"):
        assert by_tc_out[bid].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "tc-p2-seed" and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
        for i in iss_tc_out
    )
    assert "OutsideDLabel" in _extract_pdf_text(tmp_path / "p3_tc2_out_rej.pdf")


def test_pass3_shortened_regeneration_ratio_095_and_rejection_reasons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _RejectingShortenTranslator(TranslationAdapter):
        adapter_version = "mock-rej-shorten-1.0"
        prompt_version = "pfml3-v1"
        is_mock = True

        def check_health(self) -> dict[str, str | bool | None]:
            return {"status": "connected_mock", "is_mock": True, "model_name": "mock", "quantization": "MOCK", "detail": "ok"}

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
            is_shorten = bool(context and "約75%以下" in context)
            if not is_shorten:
                # > 35 chars triggers overflow in _HookableStubPdfAdapter
                if "PH_CASE" in source_text:
                    txt = "本実験では変数{v0}を用いた手法が高い精度を示すことを詳細な評価実験で確認した。"
                else:
                    txt = "本論文では提案手法が従来法と比較して高い精度を示すことを実験的に確認した。"
            else:
                if "RATIO_CASE" in source_text:
                    # 40 chars > 0.95 * 40 (ratio = 1.0)
                    txt = "本論文では提案手法が従来法と比較して高い精度を示すことを実験的に確認した。"
                elif "LEAK_CASE" in source_text:
                    # Within 0.5..0.95 ratio yet contains instruction leak
                    txt = "以下の制約で提案手法が従来法より高精度なことを示した。"
                elif "KANA_CASE" in source_text:
                    # Valid length 0.5..0.95, passes validation, yet lower kana/kanji ratio due to ASCII words
                    txt = "提案methodはbaselineより高精度なresultを示した。"
                elif "PH_CASE" in source_text:
                    # Drops {v0} placeholder -> fails validate_translation_output ("validation")
                    txt = "本実験では提案手法が高い精度を示すことを確認した。"
                else:
                    txt = "提案手法の高精度を実験で示した。"
            return TranslationAdapterResponse(
                translated_text=txt,
                raw_output=txt,
                prompt_used="",
                model_name="mock",
                quantization="MOCK",
                finish_reason="stop",
                is_mock=True,
            )

    doc = _make_doc(tmp_path, "p3_rej.pdf", lambda p: p.insert_text(pymupdf.Point(50, 80), "Body", fontsize=10.0))
    seed_blocks = [
        Block(
            id=f"{doc.id}:page-1:block-1",
            page_index=0,
            bbox=[50.0, 50.0, 260.0, 100.0],
            kind=BlockKind.PARAGRAPH,
            source_text="RATIO_CASE paragraph one.",
            status=BlockStatus.PENDING,
        ),
        Block(
            id=f"{doc.id}:page-1:block-2",
            page_index=0,
            bbox=[50.0, 110.0, 260.0, 160.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LEAK_CASE paragraph two.",
            status=BlockStatus.PENDING,
        ),
        Block(
            id=f"{doc.id}:page-1:block-3",
            page_index=0,
            bbox=[50.0, 170.0, 260.0, 220.0],
            kind=BlockKind.PARAGRAPH,
            source_text="KANA_CASE paragraph three.",
            status=BlockStatus.PENDING,
        ),
        Block(
            id=f"{doc.id}:page-1:block-4",
            page_index=0,
            bbox=[50.0, 230.0, 260.0, 280.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PH_CASE with x_1.",
            masked_source_text="PH_CASE with {v0}.",
            protected_items=[
                {"placeholder": "{v0}", "kind": "inline_formula", "original_text": "x_1", "bbox": None, "font_name": None}
            ],
            status=BlockStatus.PENDING,
        ),
    ]
    mgr = JobManager(
        config=AppConfig(runtime_dir=tmp_path / "rt"),
        pdf_adapter=_HookableStubPdfAdapter(blocks_to_seed=seed_blocks),
        translation_adapter=_RejectingShortenTranslator(),
    )
    monkeypatch.setattr(mgr, "_compute_layout_regression_report", lambda **kw: None)
    mgr.db.save_document(doc)
    mgr.db.save_job(
        Job(
            id="job-p3-rej",
            document_id=doc.id,
            state=JobState.CREATED,
            config=TranslationJobConfig(use_mock_translator=True, output_dual_pdf=False),
        )
    )
    finished = mgr.run_job("job-p3-rej")
    assert finished.state == JobState.COMPLETED_WITH_WARNINGS
    assert finished.execution_provenance["shortened_regeneration_calls"] == 4
    assert finished.execution_provenance["shortened_regeneration_accepted"] == 0
    assert finished.execution_provenance["shortened_regeneration_applied"] == 0
    assert finished.execution_provenance["shortened_regeneration_errors"] == 0
    assert finished.execution_provenance["shortened_regeneration_rejections"] == {
        "ratio": 1,
        "leak": 1,
        "kana": 1,
        "validation": 1,
    }


def test_pass4_track_c_precheck0_in_group_box_filtered_and_outside_box_rejected_with_span_diag(
    tmp_path: Path,
) -> None:
    import json

    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None

    # 1) Direct Track C group evaluation:
    #    - In-group precheck0 obstacle matching a group member's orig_bbox within 1pt
    #      is excluded from both Pass 1 obstacles and Pass 2 orig_ov_entries -> APPROVED.
    #    - Outside precheck0 obstacle (not matching any member's orig_bbox within 1pt)
    #      is retained -> REJECTED with double_printing_risk and non-textual span diag.
    def _draw_grp(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 118), "Top sibling alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 152), "Shared band line beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 192), "Bottom sibling gamma", fontsize=10.0, fontname="helv")

    doc_grp = _make_doc(tmp_path, "p4_precheck0_grp.pdf", _draw_grp)
    b1 = Block(
        id="p4-s1",
        page_index=0,
        bbox=[50.0, 100.0, 300.0, 165.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Top sibling alpha Shared band line beta",
        translation_text="兄弟上段の翻訳文。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
        parent_block_id="p-p4",
        split_spec_id="sp-p4",
        split_role="top",
    )
    b2 = Block(
        id="p4-s2",
        page_index=0,
        bbox=[50.0, 145.0, 300.0, 212.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Shared band line beta Bottom sibling gamma",
        translation_text="兄弟下段の翻訳文。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
        parent_block_id="p-p4",
        split_spec_id="sp-p4",
        split_role="bottom",
    )

    filtered = _filter_precheck0_obstacles_outside_group(
        [
            [50.5, 145.8, 299.4, 211.2],  # matches b2.bbox within 1.0pt -> dropped
            [50.0, 146.5, 300.0, 212.0],  # 1.5pt diff on y0 -> kept
        ],
        [b1.bbox, b2.bbox],
        tol_pt=1.0,
    )
    assert filtered == [[50.0, 146.5, 300.0, 212.0]]

    def _make_item(blk: Block, precheck0_boxes: list[list[float]]) -> _ProvisionalTypesetItem:
        fb_em = 1.20 if blk.split_role == "bottom" else 0.95
        vs_em = 0.15 if blk.split_role == "top" else 0.45
        sz, lines, fits = fit_japanese_text_in_bbox(
            blk.translation_text or "",
            blk.bbox,
            10.0,
            8.0,
            ja_font=ja_font_obj,
            first_baseline_em=fb_em,
            vertical_slack_em=vs_em,
            source_font_size=10.0,
        )
        assert fits
        return _ProvisionalTypesetItem(
            blk=blk,
            fitted_size=sz,
            wrapped_lines=lines,
            active_math_spans=[],
            fit_bbox=list(blk.bbox),
            first_baseline_em=fb_em,
            vertical_slack_em=vs_em,
            trimmed_top=False,
            trimmed_bot=False,
            orig_bbox=list(blk.bbox),
            render_ready_text=blk.translation_text or "",
            fit_initial_font=10.0,
            phase1_fitted_size=sz,
            effective_min_font=8.0,
            source_ref_font_size=10.0,
            precheck0_obstacle_boxes=precheck0_boxes,
        )

    def _simple_try_refit(
        it: _ProvisionalTypesetItem,
        cand_bbox: list[float],
        fb_em: float,
        vs_em: float,
        _members: Any,
    ) -> Any:
        sz, lines, fits = fit_japanese_text_in_bbox(
            it.render_ready_text,
            cand_bbox,
            it.fit_initial_font,
            8.0,
            ja_font=ja_font_obj,
            first_baseline_em=fb_em,
            vertical_slack_em=vs_em,
            source_font_size=it.source_ref_font_size,
        )
        if not fits:
            return None, sz, fits
        return (sz, lines, 1.32, None, 8.0), sz, fits

    src_doc = pymupdf.open(doc_grp.safe_storage_path)
    try:
        # Case A: precheck0 obstacle matches sibling b2.orig_bbox within 1pt -> filtered & APPROVED
        it1_in = _make_item(b1.model_copy(deep=True), [[50.6, 145.9, 299.2, 211.3]])
        it2_in = _make_item(b2.model_copy(deep=True), [])
        approved_items, rej_reason_in, rej_span_in = _evaluate_joint_rescue_group(
            src_page=src_doc[0],
            joint_gid="joint-0-p4-s1",
            grp_ids=["p4-s1", "p4-s2"],
            grp_items_orig=[it1_in, it2_in],
            grp_eval_prot_entries=[],
            external_approved_fit_boxes=[],
            try_refit_fn=_simple_try_refit,
            reconcile_rescue_details_fn=lambda _it, _box, _sz: (None, None),
        )
        assert rej_reason_in is None
        assert rej_span_in is None
        assert approved_items is not None and len(approved_items) == 2

        # Case B: outside precheck0 obstacle (not matching any group orig_bbox) covers
        # the shared band span -> retained & REJECTED with double_printing_risk + span diag
        it1_out = _make_item(b1.model_copy(deep=True), [[50.0, 144.0, 300.0, 162.0]])
        it2_out = _make_item(b2.model_copy(deep=True), [])
        rejected_items, rej_reason_out, rej_span_out = _evaluate_joint_rescue_group(
            src_page=src_doc[0],
            joint_gid="joint-0-p4-s1",
            grp_ids=["p4-s1", "p4-s2"],
            grp_items_orig=[it1_out, it2_out],
            grp_eval_prot_entries=[],
            external_approved_fit_boxes=[],
            try_refit_fn=_simple_try_refit,
            reconcile_rescue_details_fn=lambda _it, _box, _sz: (None, None),
        )
        assert rejected_items is None
        assert rej_reason_out == "double_printing_risk"
        assert rej_span_out is not None
        assert rej_span_out["block_id"] == "p4-s1"
        assert len(rej_span_out["span_bbox"]) == 4
        assert rej_span_out["inside_ratio"] > 0.5
        assert rej_span_out["covering_origins"] == ["fallback_text"]
        assert "Shared" not in json.dumps(rej_span_out)
    finally:
        src_doc.close()

    # 2) End-to-end typeset_and_export check with an outside Precheck 0 obstacle:
    #    p4e-out-loser is a one-sided Precheck 0 loser inside p4e-seed's top band,
    #    and p4e-sib is a Precheck 0 winner-fallback overlapping p4e-seed's bottom edge
    #    (y_ov=4.0 < 4.5). In Phase 2 Pass 0, p4e-seed re-trims against p4e-sib, hits
    #    double_printing_risk on its top band covered by p4e-out-loser, and enters Track C
    #    with p4e-sib. Because p4e-out-loser is outside the group, Track C retains it,
    #    rejects with double_printing_risk, and records joint_rescue_rejected_span.
    def _draw_e2e(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(55, 110), "SeedCoveredByLoser", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(220, 110), "OutLoserKeep", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 136), "SeedBodyAlpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 178), "SibBodyLine", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 202), "SibExposedOwnSpan", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(220, 202), "SibLoserKeep", fontsize=8.0, fontname="helv")

    doc_e2e = _make_doc(tmp_path, "p4_e2e_outside.pdf", _draw_e2e)
    e2e_blocks = [
        Block(
            id="p4e-seed",
            page_index=0,
            bbox=[50.0, 100.0, 300.0, 165.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SeedCoveredByLoser SeedBodyAlpha",
            translation_text="シード段落の翻訳。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p4e-out-loser",
            page_index=0,
            bbox=[50.0, 100.0, 290.0, 115.0],
            kind=BlockKind.PARAGRAPH,
            source_text="OutLoserKeep",
            translation_text="敗者ブロックの極めて長い訳文で領域には収まらないテキスト。" * 12,
            status=BlockStatus.TRANSLATED,
            font_size_pt=8.0,
        ),
        Block(
            id="p4e-sib",
            page_index=0,
            bbox=[50.0, 161.0, 300.0, 210.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SibBodyLine SibExposedOwnSpan",
            translation_text="兄弟段落の翻訳。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p4e-sib-loser",
            page_index=0,
            bbox=[180.0, 195.0, 290.0, 210.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SibLoserKeep",
            translation_text="敗者二号の極めて長い訳文で領域には収まらないテキスト。" * 12,
            status=BlockStatus.TRANSLATED,
            font_size_pt=8.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=cfg)
    mono_e2e = tmp_path / "p4_e2e_out.pdf"
    res_e2e, iss_e2e = adapter.typeset_and_export(
        document=doc_e2e,
        blocks=e2e_blocks,
        page_indices=[0],
        mono_output_path=mono_e2e,
        dual_output_path=None,
        job_id="job-p4-e2e",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_e2e = {b.id: b for b in res_e2e}
    assert by_e2e["p4e-seed"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_e2e["p4e-sib"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_e2e["p4e-out-loser"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_e2e["p4e-sib-loser"].status == BlockStatus.FALLBACK_ORIGINAL

    seed_iss = [
        i
        for i in iss_e2e
        if i.block_id == "p4e-seed"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
    ]
    assert len(seed_iss) == 1
    rej_span = seed_iss[0].details.get("joint_rescue_rejected_span")
    assert isinstance(rej_span, dict)
    assert rej_span.get("block_id") == "p4e-seed"
    assert isinstance(rej_span.get("span_bbox"), list) and len(rej_span["span_bbox"]) == 4
    assert float(rej_span.get("inside_ratio", 0.0)) > 0.5
    assert "fallback_text" in rej_span.get("covering_origins", [])
    serialized_diag = json.dumps(rej_span)
    assert "SeedCoveredByLoser" not in serialized_diag
    assert "OutLoserKeep" not in serialized_diag
    assert "SeedCoveredByLoser" in _extract_pdf_text(mono_e2e)


def test_pass5_joint_rescue_keeps_math_glyph_outside_spans_and_rejects_words_or_fit_overlap(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None
    adapter = NativePreservingAdapter(config=cfg)

    def _base_siblings() -> list[Block]:
        return [
            Block(
                id="p5-s1",
                page_index=0,
                bbox=[50.0, 100.0, 300.0, 165.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Top sibling alpha Shared sibling beta",
                translation_text="兄弟上段。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
                parent_block_id="p-p5",
                split_spec_id="sp-p5",
                split_role="top",
            ),
            Block(
                id="p5-s2",
                page_index=0,
                bbox=[50.0, 145.0, 300.0, 212.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Shared sibling beta Bottom sibling gamma",
                translation_text="兄弟下段。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
                parent_block_id="p-p5",
                split_spec_id="sp-p5",
                split_role="bottom",
            ),
            Block(
                id="p5-f",
                page_index=0,
                bbox=[200.0, 100.0, 300.0, 115.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="z=1",
                status=BlockStatus.PROTECTED_SKIP,
            ),
        ]

    # 1) Small math-glyph-like outside span (no [A-Za-z]{2,}, width <= 8pt,
    #    disjoint from all approved fit_bboxes) -> kept without whiteout & APPROVED
    def _draw_small_glyph(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(99.5, 110.0), "x", fontsize=7.0, fontname="helv")
        page.insert_text(pymupdf.Point(210.0, 110.0), "z=1", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 130.0), "Top sibling alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 152.0), "Shared sibling beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 192.0), "Bottom sibling gamma", fontsize=10.0, fontname="helv")

    doc_ok = _make_doc(tmp_path, "p5_small_glyph_ok.pdf", _draw_small_glyph)
    mono_ok = tmp_path / "p5_small_glyph_ok_out.pdf"
    res_ok, iss_ok = adapter.typeset_and_export(
        document=doc_ok,
        blocks=_base_siblings(),
        page_indices=[0],
        mono_output_path=mono_ok,
        dual_output_path=None,
        job_id="job-p5-ok",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_ok = {b.id: b for b in res_ok}
    assert by_ok["p5-s1"].status == BlockStatus.TRANSLATED
    assert by_ok["p5-s2"].status == BlockStatus.TRANSLATED
    s1_trim_iss = [
        i
        for i in iss_ok
        if i.block_id == "p5-s1" and i.code == "PROTECTED_OVERLAP_TRIMMED"
    ]
    assert len(s1_trim_iss) == 1
    assert s1_trim_iss[0].details.get("joint_rescue") is True
    kept_spans = s1_trim_iss[0].details.get("joint_rescue_kept_outside_spans")
    assert isinstance(kept_spans, list) and len(kept_spans) == 1
    assert len(kept_spans[0]) == 4
    assert 0.0 < (kept_spans[0][2] - kept_spans[0][0]) <= 8.0
    assert all(isinstance(v, float) for v in kept_spans[0])
    out_txt_ok = _extract_pdf_text(mono_ok)
    assert "兄弟上段" in out_txt_ok
    assert "兄弟下段" in out_txt_ok
    assert "x" in out_txt_ok

    # 2) English word outside span ([A-Za-z]{2,}) even with width <= 8pt -> REJECTED
    def _draw_alpha_word(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(99.5, 110.0), "ab", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(210.0, 110.0), "z=1", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 130.0), "Top sibling alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 152.0), "Shared sibling beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 192.0), "Bottom sibling gamma", fontsize=10.0, fontname="helv")

    doc_word = _make_doc(tmp_path, "p5_alpha_word_rej.pdf", _draw_alpha_word)
    mono_word = tmp_path / "p5_alpha_word_rej_out.pdf"
    res_word, iss_word = adapter.typeset_and_export(
        document=doc_word,
        blocks=_base_siblings(),
        page_indices=[0],
        mono_output_path=mono_word,
        dual_output_path=None,
        job_id="job-p5-word",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_word = {b.id: b for b in res_word}
    assert by_word["p5-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_word["p5-s2"].status == BlockStatus.FALLBACK_ORIGINAL
    word_iss = [
        i
        for i in iss_word
        if i.block_id == "p5-s1"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
    ]
    assert len(word_iss) == 1
    assert word_iss[0].details["joint_rescue_rejected_span"]["trigger"] == "outside_span_whiteout"
    assert "ab" in _extract_pdf_text(mono_word)

    # 2b) Non-alpha span wider than 8pt -> REJECTED
    def _draw_wide_nonalpha(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(99.5, 110.0), "12345", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(210.0, 110.0), "z=1", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 130.0), "Top sibling alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 152.0), "Shared sibling beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 192.0), "Bottom sibling gamma", fontsize=10.0, fontname="helv")

    doc_wide = _make_doc(tmp_path, "p5_wide_nonalpha_rej.pdf", _draw_wide_nonalpha)
    res_wide, iss_wide = adapter.typeset_and_export(
        document=doc_wide,
        blocks=_base_siblings(),
        page_indices=[0],
        mono_output_path=tmp_path / "p5_wide_nonalpha_rej_out.pdf",
        dual_output_path=None,
        job_id="job-p5-wide",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b for b in res_wide}["p5-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p5-s1"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
        and i.details.get("joint_rescue_rejected_span", {}).get("trigger") == "outside_span_whiteout"
        for i in iss_wide
    )

    # 3a) Kept small glyph overlapping own fit_bbox -> REJECTED
    #     Baseline at y=118 with fontsize=10pt gives mid_y <= 116 (in top trim band)
    #     yet bottom sy1 > 116 (overlaps p5-s1's trimmed fit_bbox [50, 116, 300, 155]).
    def _draw_overlap_own_fit(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(99.5, 118.0), "x", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(210.0, 110.0), "z=1", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 130.0), "Top sibling alpha", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 152.0), "Shared sibling beta", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55.0, 192.0), "Bottom sibling gamma", fontsize=10.0, fontname="helv")

    doc_ov_own = _make_doc(tmp_path, "p5_ov_own_fit.pdf", _draw_overlap_own_fit)
    mono_ov_own = tmp_path / "p5_ov_own_fit_out.pdf"
    res_ov_own, iss_ov_own = adapter.typeset_and_export(
        document=doc_ov_own,
        blocks=_base_siblings(),
        page_indices=[0],
        mono_output_path=mono_ov_own,
        dual_output_path=None,
        job_id="job-p5-ov-own",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_ov_own = {b.id: b for b in res_ov_own}
    assert by_ov_own["p5-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_ov_own["p5-s2"].status == BlockStatus.FALLBACK_ORIGINAL
    ov_own_iss = [
        i
        for i in iss_ov_own
        if i.block_id == "p5-s1"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
    ]
    assert len(ov_own_iss) == 1
    assert ov_own_iss[0].details["joint_rescue_rejected_span"]["trigger"] == "kept_outside_span_fit_overlap"
    assert "x" in _extract_pdf_text(mono_ov_own)

    # 3b) Kept small glyph overlapping an external approved fit_bbox -> REJECTED
    def _make_item(blk: Block) -> _ProvisionalTypesetItem:
        fb_em = 1.20 if blk.split_role == "bottom" else 0.95
        vs_em = 0.15 if blk.split_role == "top" else 0.45
        sz, lines, fits = fit_japanese_text_in_bbox(
            blk.translation_text or "",
            blk.bbox,
            10.0,
            8.0,
            ja_font=ja_font_obj,
            first_baseline_em=fb_em,
            vertical_slack_em=vs_em,
            source_font_size=10.0,
        )
        assert fits
        return _ProvisionalTypesetItem(
            blk=blk,
            fitted_size=sz,
            wrapped_lines=lines,
            active_math_spans=[],
            fit_bbox=list(blk.bbox),
            first_baseline_em=fb_em,
            vertical_slack_em=vs_em,
            trimmed_top=False,
            trimmed_bot=False,
            orig_bbox=list(blk.bbox),
            render_ready_text=blk.translation_text or "",
            fit_initial_font=10.0,
            phase1_fitted_size=sz,
            effective_min_font=8.0,
            source_ref_font_size=10.0,
        )

    def _simple_try_refit(
        it: _ProvisionalTypesetItem,
        cand_bbox: list[float],
        fb_em: float,
        vs_em: float,
        _members: Any,
    ) -> Any:
        sz, lines, fits = fit_japanese_text_in_bbox(
            it.render_ready_text,
            cand_bbox,
            it.fit_initial_font,
            8.0,
            ja_font=ja_font_obj,
            first_baseline_em=fb_em,
            vertical_slack_em=vs_em,
            source_font_size=it.source_ref_font_size,
        )
        if not fits:
            return None, sz, fits
        return (sz, lines, 1.32, None, 8.0), sz, fits

    sibs = _base_siblings()
    ext_prot = _ProtectedBoxEntry(
        bbox=[200.0, 100.0, 300.0, 115.0],
        origin="formula",
        source_block_id="p5-f",
    )
    src_ok = pymupdf.open(doc_ok.safe_storage_path)
    try:
        # Disjoint external fit_bbox -> APPROVED
        app_items, app_reason, _ = _evaluate_joint_rescue_group(
            src_page=src_ok[0],
            joint_gid="joint-0-p5-s1",
            grp_ids=["p5-s1", "p5-s2"],
            grp_items_orig=[_make_item(sibs[0].model_copy(deep=True)), _make_item(sibs[1].model_copy(deep=True))],
            grp_eval_prot_entries=[ext_prot],
            external_approved_fit_boxes=[[120.0, 95.0, 190.0, 114.0]],
            try_refit_fn=_simple_try_refit,
            reconcile_rescue_details_fn=lambda _it, _box, _sz: (None, None),
        )
        assert app_reason is None
        assert app_items is not None
        assert "joint_rescue_kept_outside_spans" in app_items[0].protected_overlap_details

        # External approved fit_bbox overlapping kept small glyph "x" at x~99.5..103 -> REJECTED
        rej_items, rej_reason, rej_span = _evaluate_joint_rescue_group(
            src_page=src_ok[0],
            joint_gid="joint-0-p5-s1",
            grp_ids=["p5-s1", "p5-s2"],
            grp_items_orig=[_make_item(sibs[0].model_copy(deep=True)), _make_item(sibs[1].model_copy(deep=True))],
            grp_eval_prot_entries=[ext_prot],
            external_approved_fit_boxes=[[80.0, 95.0, 150.0, 114.0]],
            try_refit_fn=_simple_try_refit,
            reconcile_rescue_details_fn=lambda _it, _box, _sz: (None, None),
        )
        assert rej_items is None
        assert rej_reason == "double_printing_risk"
        assert rej_span is not None
        assert rej_span["block_id"] == "p5-s1"
        assert rej_span["trigger"] == "kept_outside_span_fit_overlap"
    finally:
        src_ok.close()


def test_pass6_joint_rescue_two_char_span_requires_member_bbox_and_substring(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    adapter = NativePreservingAdapter(config=cfg)

    def _make_blocks(*, s2_x0: float = 50.0) -> list[Block]:
        return [
            Block(
                id="p6-s1",
                page_index=0,
                bbox=[50.0, 100.0, 300.0, 170.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Top sibling alpha",
                translation_text="兄弟上段。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
                parent_block_id="p-p6",
                split_spec_id="sp-p6",
                split_role="top",
            ),
            Block(
                id="p6-s2",
                page_index=0,
                bbox=[s2_x0, 145.0, 300.0, 220.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Prefix we use x Bottom sibling gamma",
                translation_text="兄弟下段。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
                parent_block_id="p-p6",
                split_spec_id="sp-p6",
                split_role="bottom",
            ),
            Block(
                id="p6-f",
                page_index=0,
                bbox=[200.0, 145.0, 300.0, 162.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="z=1",
                status=BlockStatus.PROTECTED_SKIP,
            ),
        ]

    # 1) 2-char span inside member orig_bbox AND substring of that member's normalized source_text
    #    on a math-mixed line (full line fails line-level match) -> APPROVED & whited out
    def _draw_case(span_text: str, *, bot_x: float = 55.0) -> Any:
        def _draw(page: pymupdf.Page) -> None:
            page.insert_text(pymupdf.Point(55.0, 120.0), "Top sibling alpha", fontsize=10.0, fontname="helv")
            page.insert_text(pymupdf.Point(55.0, 156.0), span_text, fontsize=10.0, fontname="helv")
            page.insert_text(pymupdf.Point(90.0, 156.0), "x", fontsize=7.0, fontname="helv")
            page.insert_text(pymupdf.Point(210.0, 156.0), "z=1", fontsize=8.0, fontname="helv")
            page.insert_text(pymupdf.Point(bot_x, 192.0), "Bottom sibling gamma", fontsize=10.0, fontname="helv")
        return _draw

    def _span_bbox_for_text(pdf_path: Path, target_text: str) -> list[float]:
        pdf_doc = pymupdf.open(str(pdf_path))
        try:
            for blk_d in pdf_doc[0].get_text("dict").get("blocks", []):
                for ln_d in blk_d.get("lines", []):
                    for sp_d in ln_d.get("spans", []):
                        if str(sp_d.get("text", "")).strip() == target_text:
                            return [float(v) for v in sp_d["bbox"]]
        finally:
            pdf_doc.close()
        raise AssertionError(f"Span {target_text!r} not found in {pdf_path}")

    def _dark_pixel_count(pdf_path: Path, clip_box: list[float]) -> int:
        pdf_doc = pymupdf.open(str(pdf_path))
        try:
            pix = pdf_doc[0].get_pixmap(
                dpi=150,
                clip=pymupdf.Rect(clip_box),
                colorspace=pymupdf.csGRAY,
            )
            return sum(1 for px in pix.samples if px < 220)
        finally:
            pdf_doc.close()

    doc_ok = _make_doc(tmp_path, "p6_ok.pdf", _draw_case("we"))
    we_bbox = _span_bbox_for_text(Path(doc_ok.safe_storage_path), "we")
    x_bbox = _span_bbox_for_text(Path(doc_ok.safe_storage_path), "x")
    mono_ok = tmp_path / "p6_ok_out.pdf"
    res_ok, iss_ok = adapter.typeset_and_export(
        document=doc_ok,
        blocks=_make_blocks(s2_x0=50.0),
        page_indices=[0],
        mono_output_path=mono_ok,
        dual_output_path=None,
        job_id="job-p6-ok",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_ok = {b.id: b for b in res_ok}
    assert by_ok["p6-s1"].status == BlockStatus.TRANSLATED
    assert by_ok["p6-s2"].status == BlockStatus.TRANSLATED
    assert any(
        i.block_id == "p6-s1"
        and i.code == "PROTECTED_OVERLAP_TRIMMED"
        and i.details.get("joint_rescue") is True
        for i in iss_ok
    )
    out_txt_ok = _extract_pdf_text(mono_ok)
    assert "兄弟上段" in out_txt_ok
    assert "兄弟下段" in out_txt_ok
    assert _dark_pixel_count(mono_ok, we_bbox) == 0
    # 1-char span "x" (len < 2) stays outside Pass 6 and is kept by Pass 5 small-glyph retention
    assert _dark_pixel_count(mono_ok, x_bbox) > 5

    # 1b) Whitespace-containing span ("w e" -> compact "we", len==2) also matches & approves
    doc_ws = _make_doc(tmp_path, "p6_ws_ok.pdf", _draw_case("w e"))
    ws_bbox = _span_bbox_for_text(Path(doc_ws.safe_storage_path), "w e")
    mono_ws = tmp_path / "p6_ws_ok_out.pdf"
    res_ws, _ = adapter.typeset_and_export(
        document=doc_ws,
        blocks=_make_blocks(s2_x0=50.0),
        page_indices=[0],
        mono_output_path=mono_ws,
        dual_output_path=None,
        job_id="job-p6-ws",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b for b in res_ws}["p6-s1"].status == BlockStatus.TRANSLATED
    assert {b.id: b for b in res_ws}["p6-s2"].status == BlockStatus.TRANSLATED
    assert _dark_pixel_count(mono_ws, ws_bbox) == 0

    # 2) Substring of p6-s2.source_text, but span center (x~55..68) is OUTSIDE p6-s2.orig_bbox
    #    (s2_x0=100.0) while p6-s1.source_text does not contain "we" -> REJECTED
    doc_out_bbox = _make_doc(tmp_path, "p6_out_bbox.pdf", _draw_case("we", bot_x=105.0))
    we_out_bbox = _span_bbox_for_text(Path(doc_out_bbox.safe_storage_path), "we")
    mono_out_bbox = tmp_path / "p6_out_bbox_out.pdf"
    res_out_bbox, iss_out_bbox = adapter.typeset_and_export(
        document=doc_out_bbox,
        blocks=_make_blocks(s2_x0=100.0),
        page_indices=[0],
        mono_output_path=mono_out_bbox,
        dual_output_path=None,
        job_id="job-p6-out-bbox",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_out_bbox = {b.id: b for b in res_out_bbox}
    assert by_out_bbox["p6-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_out_bbox["p6-s2"].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p6-s1"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
        and i.details.get("joint_rescue_rejected_span", {}).get("trigger") == "outside_span_whiteout"
        for i in iss_out_bbox
    )
    assert "we" in _extract_pdf_text(mono_out_bbox)
    assert _dark_pixel_count(mono_out_bbox, we_out_bbox) > 20

    # 3) Inside p6-s2.orig_bbox, but NOT a substring of any member's normalized source_text -> REJECTED
    doc_non_sub = _make_doc(tmp_path, "p6_non_sub.pdf", _draw_case("zz"))
    zz_bbox = _span_bbox_for_text(Path(doc_non_sub.safe_storage_path), "zz")
    mono_non_sub = tmp_path / "p6_non_sub_out.pdf"
    res_non_sub, iss_non_sub = adapter.typeset_and_export(
        document=doc_non_sub,
        blocks=_make_blocks(s2_x0=50.0),
        page_indices=[0],
        mono_output_path=mono_non_sub,
        dual_output_path=None,
        job_id="job-p6-non-sub",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_non_sub = {b.id: b for b in res_non_sub}
    assert by_non_sub["p6-s1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert by_non_sub["p6-s2"].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p6-s1"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
        and i.details.get("joint_rescue_rejected_span", {}).get("trigger") == "outside_span_whiteout"
        for i in iss_non_sub
    )
    assert "zz" in _extract_pdf_text(mono_non_sub)
    assert _dark_pixel_count(mono_non_sub, zz_bbox) > 20


def test_pass7_joint_rescue_one_sided_loser_inclusion_exclusion_and_guards(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None
    adapter = NativePreservingAdapter(config=cfg)

    # 1) Secondary group: winner `p7-b13` is inside the group (`p7-b12` Phase 2 seed + `p7-b13`
    #    Precheck 0 winner fallback), `p7-b15` is a one-sided Precheck 0 loser of `p7-b13`,
    #    and `p7-b16` is connected transitively ONLY through `p7-b15` (y_ov=3.0 < 4.5).
    #    - `p7-f-top` [99, 280, 288, 297] blocks Precheck 0 merge (17/97 >= 15%) and triggers
    #      Phase 2 double_printing_risk on `p7-b12`.
    #    - `p7-b13` [99, 280, 288, 372] has a span at x=102 inside [363..372] outside `p7-b15`
    #      [115, 363, 288, 377], so Precheck 0 seam-split and winner-trim reject `p7-b13` into
    #      `precheck0_winner_fallback_info` while `p7-b15` becomes `one_sided_loser`.
    #    - Track C incorporates `p7-b15` (and transitively `p7-b16`) and approves ALL 4!
    def _draw_p7_ok(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(102, 238), "SeedTopLine", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 283.5), "SeedB13Shared", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(210, 291), "F_TOP", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 330), "B13BodyLine", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 370), "ExposedEdge", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(140, 370), "SharedB13B15", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(140, 384), "B15B16Shared", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 410), "TailB16Bottom", fontsize=10.0, fontname="helv")

    doc_ok = _make_doc(tmp_path, "p7_ok.pdf", _draw_p7_ok)

    def _make_p7_ok_blocks() -> list[Block]:
        return [
            Block(
                id="p7-b12",
                page_index=0,
                bbox=[99.0, 220.0, 288.0, 284.0],  # y_ov with b13 = 4.0 (< 4.5)
                kind=BlockKind.PARAGRAPH,
                source_text="SeedTopLine SeedB13Shared",
                translation_text="上段シード段落。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p7-f-top",
                page_index=0,
                bbox=[200.0, 280.0, 288.0, 297.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F_TOP",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=8.0,
            ),
            Block(
                id="p7-b13",
                page_index=0,
                bbox=[99.0, 280.0, 288.0, 372.0],
                kind=BlockKind.PARAGRAPH,
                source_text="SeedB13Shared B13BodyLine ExposedEdge SharedB13B15",
                translation_text="本文十三段。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p7-b15",
                page_index=0,
                bbox=[115.0, 363.0, 288.0, 385.0],
                kind=BlockKind.PARAGRAPH,
                source_text="SharedB13B15 B15B16Shared",
                translation_text="片側敗者十五。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=8.0,
            ),
            Block(
                id="p7-b16",
                page_index=0,
                bbox=[99.0, 382.0, 288.0, 420.0],  # y_ov with b15 = 3.0 (< 4.5), disjoint from b13
                kind=BlockKind.PARAGRAPH,
                source_text="B15B16Shared TailB16Bottom",
                translation_text="末尾十六段。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
        ]

    mono_fwd = tmp_path / "p7_ok_fwd.pdf"
    res_fwd, iss_fwd = adapter.typeset_and_export(
        document=doc_ok,
        blocks=_make_p7_ok_blocks(),
        page_indices=[0],
        mono_output_path=mono_fwd,
        dual_output_path=None,
        job_id="job-p7-ok-fwd",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    mono_rev = tmp_path / "p7_ok_rev.pdf"
    res_rev, _ = adapter.typeset_and_export(
        document=doc_ok,
        blocks=list(reversed(_make_p7_ok_blocks())),
        page_indices=[0],
        mono_output_path=mono_rev,
        dual_output_path=None,
        job_id="job-p7-ok-rev",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )

    by_fwd = {b.id: b for b in res_fwd}
    by_rev = {b.id: b for b in res_rev}
    expected_ids = {"p7-b12", "p7-b13", "p7-b15", "p7-b16"}
    for bid in expected_ids:
        assert by_fwd[bid].status == BlockStatus.TRANSLATED
        assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" not in by_fwd[bid].warnings
        j_iss = [
            i
            for i in iss_fwd
            if i.block_id == bid and i.code == "PROTECTED_OVERLAP_TRIMMED"
        ]
        assert len(j_iss) == 1
        assert j_iss[0].details.get("joint_rescue") is True
        assert set(j_iss[0].details.get("joint_group_block_ids", [])) == expected_ids
        assert by_fwd[bid].status == by_rev[bid].status
        assert by_fwd[bid].warnings == by_rev[bid].warnings
    assert not any(i.fallback_applied for i in iss_fwd)

    txt_fwd = _extract_pdf_text(mono_fwd)
    txt_rev = _extract_pdf_text(mono_rev)
    assert txt_fwd == txt_rev
    for ja_part in ("上段シード段落", "本文十三段", "片側敗者十五", "末尾十六段"):
        assert ja_part in txt_fwd
    for en_part in ("SeedTopLine", "B13BodyLine", "ExposedEdge", "SharedB13B15", "TailB16Bottom"):
        assert en_part not in txt_fwd
    assert "F_TOP" in txt_fwd

    # 2) Guards unchanged on incorporated one-sided loser:
    # 2a) Incorporated loser `p7-b15` fails refit in its trimmed bbox -> ALL 4 fall back!
    fail_b15_text = None
    cand_b15 = "片側敗者十五の長文。"
    for _ in range(60):
        _, _, f_orig = fit_japanese_text_in_bbox(
            cand_b15, [115.0, 363.0, 288.0, 385.0], 6.5, 6.5, ja_font=ja_font_obj, source_font_size=6.0
        )
        _, _, f_trim = fit_japanese_text_in_bbox(
            cand_b15,
            [115.0, 368.5, 288.0, 382.5],
            6.5,
            6.5,
            ja_font=ja_font_obj,
            first_baseline_em=1.20,
            vertical_slack_em=0.15,
            source_font_size=6.0,
        )
        if f_orig and not f_trim:
            fail_b15_text = cand_b15
            break
        cand_b15 += "追加語。"
    assert fail_b15_text is not None
    refit_fail_blocks = _make_p7_ok_blocks()
    refit_fail_blocks[3].translation_text = fail_b15_text
    res_rf, iss_rf = adapter.typeset_and_export(
        document=doc_ok,
        blocks=refit_fail_blocks,
        page_indices=[0],
        mono_output_path=tmp_path / "p7_refit_fail.pdf",
        dual_output_path=None,
        job_id="job-p7-rf",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_rf = {b.id: b for b in res_rf}
    for bid in expected_ids:
        assert by_rf[bid].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p7-b12" and i.details.get("joint_rescue_rejected_reason") == "refit_failed"
        for i in iss_rf
    )

    # 2b) Incorporated loser `p7-b15` has an unrelated outside span in its trimmed band ->
    #     `double_printing_risk` (`outside_span_whiteout`) rejects ALL 4!
    def _draw_p7_outside(page: pymupdf.Page) -> None:
        _draw_p7_ok(page)
        page.insert_text(pymupdf.Point(290, 366.5), "OutSp", fontsize=4.0, fontname="helv")

    doc_out_sp = _make_doc(tmp_path, "p7_out_sp.pdf", _draw_p7_outside)
    out_sp_blocks = _make_p7_ok_blocks()
    out_sp_blocks[3].bbox = [115.0, 363.0, 310.0, 385.0]
    mono_out_sp = tmp_path / "p7_out_sp_out.pdf"
    res_os, iss_os = adapter.typeset_and_export(
        document=doc_out_sp,
        blocks=out_sp_blocks,
        page_indices=[0],
        mono_output_path=mono_out_sp,
        dual_output_path=None,
        job_id="job-p7-os",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_os = {b.id: b for b in res_os}
    for bid in expected_ids:
        assert by_os[bid].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p7-b15"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
        and i.details.get("joint_rescue_rejected_span", {}).get("trigger") == "outside_span_whiteout"
        for i in iss_os
    )
    assert "OutSp" in _extract_pdf_text(mono_out_sp)

    # 3) Outside-group winner: `p7o-loser` has winner `p7o-win-out` (stays TRANSLATED outside
    #    the group `{p7o-seed, p7o-sib}`), even though `p7o-loser` fits its own orig_bbox and
    #    overlaps `p7o-seed` (x_ov=100%, y_ov=4.0). `p7o-loser` MUST remain excluded (`FALLBACK_ORIGINAL`).
    loser_ow_text = None
    cand_ow = "外勝者の敗者領域に収まる訳文。"
    for _ in range(40):
        _, _, f_orig_ow = fit_japanese_text_in_bbox(
            cand_ow, [50.0, 145.0, 300.0, 175.0], 10.0, 8.0, ja_font=ja_font_obj, source_font_size=10.0
        )
        _, _, f_seam_ow = fit_japanese_text_in_bbox(
            cand_ow,
            [50.0, 152.5, 300.0, 175.0],
            10.0,
            8.0,
            ja_font=ja_font_obj,
            first_baseline_em=1.20,
            vertical_slack_em=0.45,
            source_font_size=10.0,
        )
        if f_orig_ow and not f_seam_ow:
            loser_ow_text = cand_ow
            break
        cand_ow += "詳細。"
    assert loser_ow_text is not None

    def _draw_p7_outside_winner(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(210, 90), "F_WIN_OUT", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 118), "WinOutBody", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 162), "LoserOutKeep", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 173.5), "SeedInLoser", fontsize=4.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 194), "SeedBodyLine", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(55, 224), "SibBodyLine", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(210, 224), "F_SIB", fontsize=8.0, fontname="helv")

    doc_ow = _make_doc(tmp_path, "p7_out_winner.pdf", _draw_p7_outside_winner)
    ow_blocks = [
        Block(
            id="p7o-f-top",
            page_index=0,
            bbox=[50.0, 80.0, 300.0, 95.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="F_WIN_OUT",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=8.0,
        ),
        Block(
            id="p7o-win-out",
            page_index=0,
            bbox=[50.0, 80.0, 300.0, 160.0],
            kind=BlockKind.PARAGRAPH,
            source_text="WinOutBody",
            translation_text="グループ外勝者。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p7o-loser",
            page_index=0,
            bbox=[50.0, 145.0, 300.0, 175.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LoserOutKeep",
            translation_text=loser_ow_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p7o-seed",
            page_index=0,
            bbox=[50.0, 171.0, 300.0, 215.0],  # y_ov with loser = 4.0 (< 4.5)
            kind=BlockKind.PARAGRAPH,
            source_text="SeedInLoser SeedBodyLine",
            translation_text="種段落。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p7o-sib",
            page_index=0,
            bbox=[50.0, 211.0, 300.0, 240.0],  # y_ov with seed = 4.0 (< 4.5)
            kind=BlockKind.PARAGRAPH,
            source_text="SibBodyLine",
            translation_text="兄弟段落。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p7o-f",
            page_index=0,
            bbox=[200.0, 210.0, 300.0, 232.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="F_SIB",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=8.0,
        ),
    ]
    mono_ow = tmp_path / "p7_out_winner_out.pdf"
    res_ow, iss_ow = adapter.typeset_and_export(
        document=doc_ow,
        blocks=ow_blocks,
        page_indices=[0],
        mono_output_path=mono_ow,
        dual_output_path=None,
        job_id="job-p7-ow",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_ow = {b.id: b for b in res_ow}
    assert by_ow["p7o-win-out"].status == BlockStatus.TRANSLATED
    assert by_ow["p7o-loser"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_ow["p7o-loser"].warnings
    # Because `p7o-loser` is excluded (its winner `p7o-win-out` is outside the group),
    # `p7o-loser` is NOT in any joint group and its original span stays intact.
    assert not any(
        i.block_id == "p7o-loser" and i.details.get("joint_rescue") is True
        for i in iss_ow
    )
    assert "LoserOutKeep" in _extract_pdf_text(mono_ow)

    # 4) Primary joint group (`parent_block_id` / `split_spec_id`) also incorporates an
    #    eligible one-sided loser whose winner belongs to that primary group!
    def _draw_p7_prim(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(102, 118), "PrimTopLine", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 156), "PrimSharedLine", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 198), "PrimExposed", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(140, 198), "PrimLoserSpan", fontsize=6.0, fontname="helv")

    doc_prim = _make_doc(tmp_path, "p7_prim.pdf", _draw_p7_prim)
    prim_blocks = [
        Block(
            id="p7p-s1",
            page_index=0,
            bbox=[99.0, 100.0, 288.0, 165.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PrimTopLine PrimSharedLine",
            translation_text="一次上段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-p7p",
            split_spec_id="sp-p7p",
            split_role="top",
        ),
        Block(
            id="p7p-s2",
            page_index=0,
            bbox=[99.0, 145.0, 288.0, 200.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PrimSharedLine PrimExposed PrimLoserSpan",
            translation_text="一次下段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-p7p",
            split_spec_id="sp-p7p",
            split_role="bottom",
        ),
        Block(
            id="p7p-loser",
            page_index=0,
            bbox=[115.0, 191.0, 288.0, 212.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PrimLoserSpan",
            translation_text="一次片側敗者。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=8.0,
        ),
    ]
    mono_prim = tmp_path / "p7_prim_out.pdf"
    res_prim, iss_prim = adapter.typeset_and_export(
        document=doc_prim,
        blocks=prim_blocks,
        page_indices=[0],
        mono_output_path=mono_prim,
        dual_output_path=None,
        job_id="job-p7-prim",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_prim = {b.id: b for b in res_prim}
    for bid in ("p7p-s1", "p7p-s2", "p7p-loser"):
        assert by_prim[bid].status == BlockStatus.TRANSLATED
        j_iss = [
            i for i in iss_prim if i.block_id == bid and i.code == "PROTECTED_OVERLAP_TRIMMED"
        ]
        assert len(j_iss) == 1
        assert set(j_iss[0].details.get("joint_group_block_ids", [])) == {
            "p7p-s1",
            "p7p-s2",
            "p7p-loser",
        }
    prim_txt = _extract_pdf_text(mono_prim)
    assert "一次上段" in prim_txt
    assert "一次下段" in prim_txt
    assert "一次片側敗者" in prim_txt
    assert "PrimLoserSpan" not in prim_txt


def test_pass8_joint_rescue_mixed_group_and_approved_winners_and_guards(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = pymupdf.Font(fontfile=str(font_path)) if (font_path and font_path.exists()) else None
    adapter = NativePreservingAdapter(config=cfg)

    # 1) Secondary group: `p8-loser` has mixed winners `{"p8-win-app", "p8-win-grp"}` where
    #    `p8-win-app` is already TRANSLATED (approved outside the group) and `p8-win-grp`
    #    is inside the secondary group `{p8-win-grp, p8-seed}`.
    #    Track C incorporates `p8-loser` into `{p8-loser, p8-win-grp, p8-seed}` while
    #    preserving `p8-win-app` and keeping fit_bboxes disjoint.
    def _draw_p8_sec(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(102, 120), "WinAppTop", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(140, 174), "LoserMidSpan", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 191), "GrpExposed", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(140, 191), "LoserGrpShared", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(210, 191), "F_MID", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 225), "GrpBody", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 253.5), "SeedShared", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(210, 260), "F_P8_BOT", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 286), "SeedBody", fontsize=10.0, fontname="helv")

    doc_p8_sec = _make_doc(tmp_path, "p8_sec.pdf", _draw_p8_sec)

    def _make_p8_sec_blocks() -> list[Block]:
        return [
            Block(
                id="p8-win-app",
                page_index=0,
                bbox=[99.0, 100.0, 288.0, 170.0],
                kind=BlockKind.PARAGRAPH,
                source_text="WinAppTop",
                translation_text="既承認勝者。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p8-loser",
                page_index=0,
                bbox=[115.0, 161.0, 288.0, 195.0],
                kind=BlockKind.PARAGRAPH,
                source_text="LoserMidSpan LoserGrpShared",
                translation_text="混在勝者敗者。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=8.0,
            ),
            Block(
                id="p8-f-mid",
                page_index=0,
                bbox=[200.0, 186.0, 288.0, 196.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F_MID",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=6.0,
            ),
            Block(
                id="p8-win-grp",
                page_index=0,
                bbox=[99.0, 185.0, 288.0, 255.0],
                kind=BlockKind.PARAGRAPH,
                source_text="GrpExposed LoserGrpShared GrpBody SeedShared",
                translation_text="群内勝者。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p8-f-bot",
                page_index=0,
                bbox=[200.0, 251.0, 288.0, 266.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F_P8_BOT",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=8.0,
            ),
            Block(
                id="p8-seed",
                page_index=0,
                bbox=[99.0, 251.0, 288.0, 300.0],  # y_ov with p8-win-grp = 4.0 (< 4.5)
                kind=BlockKind.PARAGRAPH,
                source_text="SeedShared SeedBody",
                translation_text="群内シード。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
        ]

    mono_p8_fwd = tmp_path / "p8_sec_fwd.pdf"
    res_p8_fwd, iss_p8_fwd = adapter.typeset_and_export(
        document=doc_p8_sec,
        blocks=_make_p8_sec_blocks(),
        page_indices=[0],
        mono_output_path=mono_p8_fwd,
        dual_output_path=None,
        job_id="job-p8-sec-fwd",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    mono_p8_rev = tmp_path / "p8_sec_rev.pdf"
    res_p8_rev, _ = adapter.typeset_and_export(
        document=doc_p8_sec,
        blocks=list(reversed(_make_p8_sec_blocks())),
        page_indices=[0],
        mono_output_path=mono_p8_rev,
        dual_output_path=None,
        job_id="job-p8-sec-rev",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_p8_fwd = {b.id: b for b in res_p8_fwd}
    by_p8_rev = {b.id: b for b in res_p8_rev}
    assert by_p8_fwd["p8-win-app"].status == BlockStatus.TRANSLATED
    assert by_p8_fwd["p8-win-app"].status == by_p8_rev["p8-win-app"].status
    expected_p8_grp = {"p8-loser", "p8-win-grp", "p8-seed"}
    for bid in expected_p8_grp:
        assert by_p8_fwd[bid].status == BlockStatus.TRANSLATED
        assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" not in by_p8_fwd[bid].warnings
        j_iss = [
            i for i in iss_p8_fwd if i.block_id == bid and i.code == "PROTECTED_OVERLAP_TRIMMED"
        ]
        assert len(j_iss) == 1
        assert j_iss[0].details.get("joint_rescue") is True
        assert set(j_iss[0].details.get("joint_group_block_ids", [])) == expected_p8_grp
        assert by_p8_fwd[bid].status == by_p8_rev[bid].status
        assert by_p8_fwd[bid].warnings == by_p8_rev[bid].warnings
    assert not any(i.fallback_applied for i in iss_p8_fwd)

    txt_p8_fwd = _extract_pdf_text(mono_p8_fwd)
    txt_p8_rev = _extract_pdf_text(mono_p8_rev)
    assert txt_p8_fwd == txt_p8_rev
    for ja_part in ("既承認勝者", "混在勝者敗者", "群内勝者", "群内シード"):
        assert ja_part in txt_p8_fwd
    for en_part in ("WinAppTop", "LoserMidSpan", "GrpBody", "SeedBody"):
        assert en_part not in txt_p8_fwd
    assert "F_MID" in txt_p8_fwd
    assert "F_P8_BOT" in txt_p8_fwd

    def _p8_span_dark_pixels(pdf_path: Path, text_target: str) -> int:
        src_doc_tmp = pymupdf.open(str(doc_p8_sec.safe_storage_path))
        clip_b = None
        try:
            for b_d in src_doc_tmp[0].get_text("dict").get("blocks", []):
                for l_d in b_d.get("lines", []):
                    for s_d in l_d.get("spans", []):
                        if str(s_d.get("text", "")).strip() == text_target:
                            clip_b = [float(v) for v in s_d["bbox"]]
        finally:
            src_doc_tmp.close()
        assert clip_b is not None
        out_doc_tmp = pymupdf.open(str(pdf_path))
        try:
            pix = out_doc_tmp[0].get_pixmap(
                dpi=150, clip=pymupdf.Rect(clip_b), colorspace=pymupdf.csGRAY
            )
            return sum(1 for px in pix.samples if px < 220)
        finally:
            out_doc_tmp.close()

    assert _p8_span_dark_pixels(mono_p8_fwd, "GrpExposed") == 0
    assert _p8_span_dark_pixels(mono_p8_fwd, "LoserGrpShared") == 0
    assert _p8_span_dark_pixels(mono_p8_fwd, "F_MID") > 20

    # 2) Guards unchanged on mixed-winner incorporated loser:
    # 2a) `p8-loser` fails refit in trimmed bbox -> entire group falls back, `p8-win-app` stays TRANSLATED
    fail_loser_txt = None
    cand_l = "混在勝者敗者の長文。"
    for _ in range(80):
        sz0_l, _, f_orig_l = fit_japanese_text_in_bbox(
            cand_l, [115.0, 161.0, 288.0, 195.0], 8.0, 6.0, ja_font=ja_font_obj, source_font_size=6.0
        )
        _, _, f_trim_l = fit_japanese_text_in_bbox(
            cand_l,
            [115.0, 161.0, 288.0, 185.0],
            8.0,
            6.0,
            ja_font=ja_font_obj,
            vertical_slack_em=0.15,
            source_font_size=6.0,
            line_height_factor=1.22,
        )
        if f_orig_l and not f_trim_l:
            fail_loser_txt = cand_l
            break
        cand_l += "追加語。"
    assert fail_loser_txt is not None
    p8_rf_blocks = _make_p8_sec_blocks()
    p8_rf_blocks[1].translation_text = fail_loser_txt
    res_p8_rf, iss_p8_rf = adapter.typeset_and_export(
        document=doc_p8_sec,
        blocks=p8_rf_blocks,
        page_indices=[0],
        mono_output_path=tmp_path / "p8_sec_rf.pdf",
        dual_output_path=None,
        job_id="job-p8-rf",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_p8_rf = {b.id: b for b in res_p8_rf}
    assert by_p8_rf["p8-win-app"].status == BlockStatus.TRANSLATED
    for bid in expected_p8_grp:
        assert by_p8_rf[bid].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p8-seed" and i.details.get("joint_rescue_rejected_reason") == "refit_failed"
        for i in iss_p8_rf
    )

    # 2b) `p8-loser` has an unrelated outside span in its trimmed band -> `outside_span_whiteout`
    #     rejects the whole group while `p8-win-app` stays TRANSLATED.
    def _draw_p8_outside(page: pymupdf.Page) -> None:
        _draw_p8_sec(page)
        page.insert_text(pymupdf.Point(290, 192.5), "P8OutSp", fontsize=4.0, fontname="helv")

    doc_p8_out = _make_doc(tmp_path, "p8_sec_out.pdf", _draw_p8_outside)
    p8_out_blocks = _make_p8_sec_blocks()
    p8_out_blocks[1].bbox = [115.0, 161.0, 325.0, 195.0]
    mono_p8_out = tmp_path / "p8_sec_out_pdf.pdf"
    res_p8_out, iss_p8_out = adapter.typeset_and_export(
        document=doc_p8_out,
        blocks=p8_out_blocks,
        page_indices=[0],
        mono_output_path=mono_p8_out,
        dual_output_path=None,
        job_id="job-p8-out",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_p8_out = {b.id: b for b in res_p8_out}
    assert by_p8_out["p8-win-app"].status == BlockStatus.TRANSLATED
    for bid in expected_p8_grp:
        assert by_p8_out[bid].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(
        i.block_id == "p8-loser"
        and i.details.get("joint_rescue_rejected_reason") == "double_printing_risk"
        and i.details.get("joint_rescue_rejected_span", {}).get("trigger") == "outside_span_whiteout"
        for i in iss_p8_out
    )
    assert "P8OutSp" in _extract_pdf_text(mono_p8_out)

    # 3) Primary joint group also incorporates a loser whose winners mix an approved
    #    block (`p8p-win-app`) and a primary sibling member (`p8p-s1`).
    def _draw_p8_prim(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(102, 120), "P8PWinApp", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(210, 154), "F_P8P", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(140, 168), "P8PLoserMid", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 184), "P8PS1Exposed", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(140, 184), "P8PLoserS1", fontsize=6.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 218), "P8PSharedSib", fontsize=10.0, fontname="helv")
        page.insert_text(pymupdf.Point(102, 250), "P8PS2Bottom", fontsize=10.0, fontname="helv")

    doc_p8_prim = _make_doc(tmp_path, "p8_prim.pdf", _draw_p8_prim)
    p8_prim_blocks = [
        Block(
            id="p8p-win-app",
            page_index=0,
            bbox=[99.0, 100.0, 288.0, 160.0],
            kind=BlockKind.PARAGRAPH,
            source_text="P8PWinApp",
            translation_text="一次既承認勝者。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p8p-f-mid",
            page_index=0,
            bbox=[200.0, 149.0, 288.0, 156.0],
            kind=BlockKind.ISOLATED_FORMULA,
            semantic_category="formula",
            source_text="F_P8P",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=6.0,
        ),
        Block(
            id="p8p-loser",
            page_index=0,
            bbox=[115.0, 148.0, 288.0, 192.0],
            kind=BlockKind.PARAGRAPH,
            source_text="P8PLoserMid P8PLoserS1",
            translation_text="一次混在敗者。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=8.0,
        ),
        Block(
            id="p8p-s1",
            page_index=0,
            bbox=[99.0, 178.0, 288.0, 228.0],
            kind=BlockKind.PARAGRAPH,
            source_text="P8PS1Exposed P8PLoserS1 P8PSharedSib",
            translation_text="一次兄上段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-p8p",
            split_spec_id="sp-p8p",
            split_role="top",
        ),
        Block(
            id="p8p-s2",
            page_index=0,
            bbox=[99.0, 208.0, 288.0, 265.0],
            kind=BlockKind.PARAGRAPH,
            source_text="P8PSharedSib P8PS2Bottom",
            translation_text="一次弟下段。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            parent_block_id="p-p8p",
            split_spec_id="sp-p8p",
            split_role="bottom",
        ),
    ]
    mono_p8_prim = tmp_path / "p8_prim_out.pdf"
    res_p8_prim, iss_p8_prim = adapter.typeset_and_export(
        document=doc_p8_prim,
        blocks=p8_prim_blocks,
        page_indices=[0],
        mono_output_path=mono_p8_prim,
        dual_output_path=None,
        job_id="job-p8-prim",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_p8_prim = {b.id: b for b in res_p8_prim}
    assert by_p8_prim["p8p-win-app"].status == BlockStatus.TRANSLATED
    for bid in ("p8p-loser", "p8p-s1", "p8p-s2"):
        assert by_p8_prim[bid].status == BlockStatus.TRANSLATED
        j_iss = [
            i for i in iss_p8_prim if i.block_id == bid and i.code == "PROTECTED_OVERLAP_TRIMMED"
        ]
        assert len(j_iss) == 1
        assert set(j_iss[0].details.get("joint_group_block_ids", [])) == {
            "p8p-loser",
            "p8p-s1",
            "p8p-s2",
        }
    p8_prim_txt = _extract_pdf_text(mono_p8_prim)
    for ja_part in ("一次既承認勝者", "一次混在敗者", "一次兄上段", "一次弟下段"):
        assert ja_part in p8_prim_txt
    for en_part in ("P8PWinApp", "P8PLoserMid", "P8PLoserS1", "P8PS2Bottom"):
        assert en_part not in p8_prim_txt
    assert "F_P8P" in p8_prim_txt


def test_pass9_wifree_p8_geometry_repro_probe_exclusion_and_rejection_group_ids(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    adapter = NativePreservingAdapter(config=cfg)

    def _draw_wifree_p8(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(35.0, 220.0), "Block10 top text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 251.0), "Shared10_11 line", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 275.0), "Block11 mid text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(54.0, 307.0), "F12_eq", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(100.0, 305.0), "Shared11_13 line", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 335.0), "Block13 body text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(40.0, 371.0), "F14_eq", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(140.28, 371.0), "Shared13_15", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 395.0), "Block16 body text", fontsize=9.0, fontname="helv")

    doc_p8 = _make_doc(tmp_path, "p9_wifree_p8.pdf", _draw_wifree_p8)

    def _make_wifree_p8_blocks(
        *, b15_text: str, b14_x1: float = 109.0
    ) -> list[Block]:
        return [
            Block(
                id="block-10",
                page_index=0,
                bbox=[33.0, 205.0, 288.0, 255.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Block10 top text Shared10_11 line",
                translation_text="ブロック十の翻訳テキストです。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=9.0,
            ),
            Block(
                id="block-11",
                page_index=0,
                bbox=[33.0, 247.0, 288.0, 308.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Shared10_11 line Block11 mid text Shared11_13 line",
                translation_text="ブロック十一の翻訳テキストです。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=9.0,
            ),
            Block(
                id="block-12",
                page_index=0,
                bbox=[52.0, 298.0, 94.0, 312.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F12_eq",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=8.0,
            ),
            Block(
                id="block-13",
                page_index=0,
                bbox=[33.0, 299.0, 288.0, 372.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Shared11_13 line Block13 body text Shared13_15",
                translation_text="ブロック十三の翻訳テキストです。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=9.0,
            ),
            Block(
                id="block-14",
                page_index=0,
                bbox=[38.0, 362.0, b14_x1, 376.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F14_eq",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=8.0,
            ),
            Block(
                id="block-15",
                page_index=0,
                bbox=[99.0, 363.0, 288.0, 377.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Shared13_15",
                translation_text=b15_text,
                status=BlockStatus.TRANSLATED,
                font_size_pt=8.0,
            ),
            Block(
                id="block-16",
                page_index=0,
                bbox=[33.0, 376.0, 288.0, 426.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Block16 body text",
                translation_text="ブロック十六の翻訳テキストです。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=9.0,
            ),
        ]

    # A) WiFree p8 repro: block-15 wraps to 2 lines in 14pt height -> probe B-rescue
    #    (7.0pt / lhf=1.22) incorporates block-15 into the 4-block group, x-trim clears
    #    block-14 [38,362,109,376], and then 2-line block-15 fails refit in the seam-trimmed
    #    9.5pt height -> all 4 reject with refit_failed and record all 4 in joint_group_block_ids.
    two_line_b15 = "これはブロック十五の二行に折り返される長い翻訳テキストです。"
    mono_a_fwd = tmp_path / "p9_a_fwd.pdf"
    res_a_fwd, iss_a_fwd = adapter.typeset_and_export(
        document=doc_p8,
        blocks=_make_wifree_p8_blocks(b15_text=two_line_b15),
        page_indices=[0],
        mono_output_path=mono_a_fwd,
        dual_output_path=None,
        job_id="job-p9-a-fwd",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    mono_a_rev = tmp_path / "p9_a_rev.pdf"
    res_a_rev, _ = adapter.typeset_and_export(
        document=doc_p8,
        blocks=list(reversed(_make_wifree_p8_blocks(b15_text=two_line_b15))),
        page_indices=[0],
        mono_output_path=mono_a_rev,
        dual_output_path=None,
        job_id="job-p9-a-rev",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_a = {b.id: b for b in res_a_fwd}
    by_a_rev = {b.id: b for b in res_a_rev}
    for bid in ("block-10", "block-11", "block-13", "block-15"):
        assert by_a[bid].status == BlockStatus.FALLBACK_ORIGINAL
        assert by_a[bid].status == by_a_rev[bid].status
        assert by_a[bid].warnings == by_a_rev[bid].warnings
    assert by_a["block-16"].status == BlockStatus.TRANSLATED
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_a["block-13"].warnings
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_a["block-15"].warnings

    iss_a_by_blk = {i.block_id: i for i in iss_a_fwd if i.block_id}
    assert iss_a_by_blk["block-15"].details.get("colliding_block_ids") == ["block-13"]
    assert "joint_rescue_pool_excluded_reason" not in iss_a_by_blk["block-15"].details

    for gbid in ("block-10", "block-11", "block-13", "block-15"):
        det = iss_a_by_blk[gbid].details
        assert det.get("joint_rescue_rejected_reason") == "refit_failed"
        assert det.get("joint_group_block_ids") == [
            "block-10",
            "block-11",
            "block-13",
            "block-15",
        ]

    txt_a_fwd = _extract_pdf_text(mono_a_fwd)
    txt_a_rev = _extract_pdf_text(mono_a_rev)
    assert txt_a_fwd == txt_a_rev
    assert "F12_eq" in txt_a_fwd
    assert "F14_eq" in txt_a_fwd
    assert "Shared13_15" in txt_a_fwd
    assert "ブロック十六の翻訳テキストです" in txt_a_fwd

    # B) With b14_x1=109.0 overlapping block-15's left edge [99..109] over full height,
    #    x-trim shrinks block-15 x0 -> 110.0 and seam y-trim yields [110.0, 367.5, 288.0, 377.0]
    #    so all 4 group members + block-16 rescue cleanly as TRANSLATED (order-independent).
    def _draw_wifree_p8_clean(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(35.0, 220.0), "Block10 top text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 254.0), "Shared10_11 line", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 275.0), "Block11 mid text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(54.0, 307.0), "F12_eq", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(100.0, 307.0), "Shared11_13 line", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 335.0), "Block13 body text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(40.0, 371.0), "F14_eq", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(140.28, 374.5), "Shared13_15", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 395.0), "Block16 body text", fontsize=9.0, fontname="helv")

    doc_p8_clean = _make_doc(tmp_path, "p9_wifree_p8_clean.pdf", _draw_wifree_p8_clean)
    one_line_b15 = "ブロック十五の翻訳。"
    mono_b_fwd = tmp_path / "p9_b_fwd.pdf"
    res_b_fwd, iss_b_fwd = adapter.typeset_and_export(
        document=doc_p8_clean,
        blocks=_make_wifree_p8_blocks(b15_text=one_line_b15, b14_x1=109.0),
        page_indices=[0],
        mono_output_path=mono_b_fwd,
        dual_output_path=None,
        job_id="job-p9-b-fwd",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    mono_b_rev = tmp_path / "p9_b_rev.pdf"
    res_b_rev, _ = adapter.typeset_and_export(
        document=doc_p8_clean,
        blocks=list(reversed(_make_wifree_p8_blocks(b15_text=one_line_b15, b14_x1=109.0))),
        page_indices=[0],
        mono_output_path=mono_b_rev,
        dual_output_path=None,
        job_id="job-p9-b-rev",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_b = {b.id: b for b in res_b_fwd}
    by_b_rev = {b.id: b for b in res_b_rev}
    for bid in ("block-10", "block-11", "block-13", "block-15", "block-16"):
        assert by_b[bid].status == BlockStatus.TRANSLATED
        assert by_b[bid].status == by_b_rev[bid].status
        assert by_b[bid].warnings == by_b_rev[bid].warnings
    for gbid in ("block-10", "block-11", "block-13", "block-15"):
        j_iss = [
            i for i in iss_b_fwd if i.block_id == gbid and i.code == "PROTECTED_OVERLAP_TRIMMED"
        ]
        assert len(j_iss) == 1
        assert j_iss[0].details.get("joint_rescue") is True
        assert set(j_iss[0].details.get("joint_group_block_ids", [])) == {
            "block-10",
            "block-11",
            "block-13",
            "block-15",
        }
    b15_iss = [
        i for i in iss_b_fwd if i.block_id == "block-15" and i.code == "PROTECTED_OVERLAP_TRIMMED"
    ][0]
    assert b15_iss.details.get("x_trimmed") is True
    assert b15_iss.details.get("trimmed_bbox") == [110.0, 367.5, 288.0, 377.0]
    assert not any(i.fallback_applied for i in iss_b_fwd)
    txt_b_fwd = _extract_pdf_text(mono_b_fwd)
    txt_b_rev = _extract_pdf_text(mono_b_rev)
    assert txt_b_fwd == txt_b_rev
    for ja_part in ("ブロック十", "ブロック十一", "ブロック十三", "ブロック十五", "ブロック十六"):
        assert ja_part in txt_b_fwd
    assert "Shared13_15" not in txt_b_fwd
    assert "F12_eq" in txt_b_fwd
    assert "F14_eq" in txt_b_fwd

    # C) When block-14 does not overlap block-15 horizontally (b14_x1=98.0), spans do not
    #    straddle seam boundaries, and block-15 fits 1 line, all 4 group members + block-16
    #    rescue cleanly as TRANSLATED.
    mono_c = tmp_path / "p9_c.pdf"
    res_c, iss_c = adapter.typeset_and_export(
        document=doc_p8_clean,
        blocks=_make_wifree_p8_blocks(b15_text=one_line_b15, b14_x1=98.0),
        page_indices=[0],
        mono_output_path=mono_c,
        dual_output_path=None,
        job_id="job-p9-c",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_c = {b.id: b for b in res_c}
    for bid in ("block-10", "block-11", "block-13", "block-15", "block-16"):
        assert by_c[bid].status == BlockStatus.TRANSLATED
    for gbid in ("block-10", "block-11", "block-13", "block-15"):
        j_iss = [
            i for i in iss_c if i.block_id == gbid and i.code == "PROTECTED_OVERLAP_TRIMMED"
        ]
        assert len(j_iss) == 1
        assert j_iss[0].details.get("joint_rescue") is True
        assert set(j_iss[0].details.get("joint_group_block_ids", [])) == {
            "block-10",
            "block-11",
            "block-13",
            "block-15",
        }
    assert not any(i.fallback_applied for i in iss_c)
    txt_c = _extract_pdf_text(mono_c)
    for ja_part in ("ブロック十", "ブロック十一", "ブロック十三", "ブロック十五", "ブロック十六"):
        assert ja_part in txt_c
    assert "Shared13_15" not in txt_c
    assert "F12_eq" in txt_c
    assert "F14_eq" in txt_c


def test_pass10_probe_b_rescue_non_large_and_x_trim_guards(
    tmp_path: Path,
) -> None:
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    font_path = cfg.font_serif_path or cfg.font_sans_path
    ja_font_obj = (
        pymupdf.Font(fontfile=str(font_path))
        if (font_path and font_path.exists())
        else None
    )
    adapter = NativePreservingAdapter(config=cfg)

    def _draw_p10_clean(
        page: pymupdf.Page, *, b15_span_x: float = 140.28, b15_span_sz: float = 8.0, b15_span_y: float = 375.5
    ) -> None:
        page.insert_text(pymupdf.Point(35.0, 220.0), "Block10 top text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 254.0), "Shared10_11 line", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 275.0), "Block11 mid text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(54.0, 307.0), "F12_eq", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(100.0, 307.0), "Shared11_13 line", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 335.0), "Block13 body text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(40.0, 371.0), "F14_eq", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(b15_span_x, b15_span_y), "Shared13_15", fontsize=b15_span_sz, fontname="helv")

    doc_p10 = _make_doc(tmp_path, "p10_clean.pdf", _draw_p10_clean)
    doc_p10_guard = _make_doc(
        tmp_path,
        "p10_guard.pdf",
        lambda page: _draw_p10_clean(page, b15_span_sz=5.0, b15_span_y=375.5),
    )

    def _p10_blocks(
        *,
        b15_txt: str,
        b15_box: list[float] | None = None,
        f14_box: list[float] | None = None,
        b15_font: float = 8.0,
        b13_y1: float = 368.0,
    ) -> list[Block]:
        return [
            Block(
                id="block-10",
                page_index=0,
                bbox=[33.0, 205.0, 288.0, 255.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Block10 top text Shared10_11 line",
                translation_text="ブロック十の翻訳テキストです。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=9.0,
            ),
            Block(
                id="block-11",
                page_index=0,
                bbox=[33.0, 247.0, 288.0, 308.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Shared10_11 line Block11 mid text Shared11_13 line",
                translation_text="ブロック十一の翻訳テキストです。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=9.0,
            ),
            Block(
                id="block-12",
                page_index=0,
                bbox=[52.0, 298.0, 94.0, 312.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F12_eq",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=8.0,
            ),
            Block(
                id="block-13",
                page_index=0,
                bbox=[33.0, 299.0, 288.0, b13_y1],
                kind=BlockKind.PARAGRAPH,
                source_text="Shared11_13 line Block13 body text Shared13_15",
                translation_text="ブロック十三の翻訳テキストです。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=9.0,
            ),
            Block(
                id="block-14",
                page_index=0,
                bbox=f14_box or [38.0, 362.0, 109.0, 378.0],
                kind=BlockKind.ISOLATED_FORMULA,
                semantic_category="formula",
                source_text="F14_eq",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=8.0,
            ),
            Block(
                id="block-15",
                page_index=0,
                bbox=b15_box or [99.0, 363.0, 288.0, 378.0],
                kind=BlockKind.PARAGRAPH,
                source_text="Shared13_15",
                translation_text=b15_txt,
                status=BlockStatus.TRANSLATED,
                font_size_pt=b15_font,
            ),
        ]

    # 1a) Non-large block (h=15 <= 30) passes probe via B-rescue (7.0pt relaxation),
    #     x-trims around left formula [38, 362, 109, 378], records line_height_factor &
    #     relaxed_min_font_pt, and is counted in visual_review_recommended_blocks.
    b15_relax_txt = None
    for extra in range(25):
        cand = "非大段落を緩和下限で救済" + ("処理" * extra) + "文。"
        _, _, f8_orig = fit_japanese_text_in_bbox(
            cand, [99.0, 363.0, 288.0, 378.0], 8.0, 8.0,
            ja_font=ja_font_obj, first_baseline_em=0.95, source_font_size=8.0, line_height_factor=1.22,
        )
        sz7_trim, ln7_trim, f7_trim = fit_japanese_text_in_bbox(
            cand, [110.0, 365.5, 288.0, 378.0], 8.0, 7.0,
            ja_font=ja_font_obj, first_baseline_em=1.20, source_font_size=8.0, line_height_factor=1.22,
        )
        if not f8_orig and f7_trim and sz7_trim < 8.0 and len(ln7_trim) == 1:
            b15_relax_txt = cand
            break
    assert b15_relax_txt is not None

    mono_p10_rel = tmp_path / "p10_rel.pdf"
    res_p10_rel, iss_p10_rel = adapter.typeset_and_export(
        document=doc_p10,
        blocks=_p10_blocks(b15_txt=b15_relax_txt),
        page_indices=[0],
        mono_output_path=mono_p10_rel,
        dual_output_path=None,
        job_id="job-p10-rel",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_p10_rel = {b.id: b for b in res_p10_rel}
    for bid in ("block-10", "block-11", "block-13", "block-15"):
        assert by_p10_rel[bid].status == BlockStatus.TRANSLATED
    assert by_p10_rel["block-15"].fitted_font_size_pt == 7.0
    b15_rel_iss = [
        i for i in iss_p10_rel if i.block_id == "block-15" and i.code == "PROTECTED_OVERLAP_TRIMMED"
    ]
    assert len(b15_rel_iss) == 1
    assert b15_rel_iss[0].details.get("relaxed_min_font_pt") == 7.0
    assert "line_height_factor" in b15_rel_iss[0].details
    assert b15_rel_iss[0].details.get("x_trimmed") is True
    assert b15_rel_iss[0].details.get("trimmed_bbox") == [110.0, 365.5, 288.0, 378.0]
    assert _compute_fallback_breakdown(res_p10_rel, iss_p10_rel)["visual_review_recommended_blocks"] == 1
    txt_rel = _extract_pdf_text(mono_p10_rel)
    assert b15_relax_txt in txt_rel
    assert "Shared13_15" not in txt_rel
    assert "F14_eq" in txt_rel

    # 1b) Line-height compression only (without font relaxation) on non-large block (h=21 <= 30)
    lhf_only_txt = None
    for extra in range(1, 20):
        cand = "非大段落の行間圧縮で収まる" + ("短い語" * extra) + "。"
        _, _, f_trim_132 = fit_japanese_text_in_bbox(
            cand, [110.0, 365.5, 288.0, 384.0], 8.0, 8.0,
            ja_font=ja_font_obj, first_baseline_em=1.20, source_font_size=8.0, line_height_factor=1.32,
        )
        _, ln_trim_122, f_trim_122 = fit_japanese_text_in_bbox(
            cand, [110.0, 365.5, 288.0, 384.0], 8.0, 8.0,
            ja_font=ja_font_obj, first_baseline_em=1.20, source_font_size=8.0, line_height_factor=1.22,
        )
        if not f_trim_132 and f_trim_122 and len(ln_trim_122) == 2:
            lhf_only_txt = cand
            break
    assert lhf_only_txt is not None
    res_lhf, iss_lhf = adapter.typeset_and_export(
        document=doc_p10,
        blocks=_p10_blocks(
            b15_txt=lhf_only_txt,
            b15_box=[99.0, 363.0, 288.0, 384.0],
            f14_box=[38.0, 362.0, 109.0, 384.5],
        ),
        page_indices=[0],
        mono_output_path=tmp_path / "p10_lhf.pdf",
        dual_output_path=None,
        job_id="job-p10-lhf",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_lhf = {b.id: b for b in res_lhf}
    assert by_lhf["block-15"].status == BlockStatus.TRANSLATED
    assert by_lhf["block-15"].fitted_font_size_pt == 8.0
    b15_lhf_iss = [
        i for i in iss_lhf if i.block_id == "block-15" and i.code == "PROTECTED_OVERLAP_TRIMMED"
    ][0]
    assert b15_lhf_iss.details.get("line_height_factor") in (1.28, 1.25, 1.22)
    assert "relaxed_min_font_pt" not in b15_lhf_iss.details
    assert _compute_fallback_breakdown(res_lhf, iss_lhf)["visual_review_recommended_blocks"] == 1

    # 1c) Respect user min_font_size_pt - 1.0 floor in probe (min=9.0 -> floor=8.0, text needing 7.5pt excluded)
    res_s9, iss_s9 = adapter.typeset_and_export(
        document=doc_p10,
        blocks=_p10_blocks(b15_txt=b15_relax_txt, b15_font=9.0),
        page_indices=[0],
        mono_output_path=tmp_path / "p10_s9.pdf",
        dual_output_path=None,
        job_id="job-p10-s9",
        job_config=TranslationJobConfig(min_font_size_pt=9.0),
    )
    by_s9 = {b.id: b for b in res_s9}
    assert by_s9["block-15"].status == BlockStatus.FALLBACK_ORIGINAL
    iss_s9_b15 = [i for i in iss_s9 if i.block_id == "block-15"][0]
    assert iss_s9_b15.details.get("joint_rescue_pool_excluded_reason") == "probe_fit_failed"

    # 2) Right-edge x-trim approval + whiteout of group span in the x-trimmed band
    def _draw_p10_right(page: pymupdf.Page) -> None:
        page.insert_text(pymupdf.Point(35.0, 220.0), "Block10 top text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 254.0), "Shared10_11 line", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 275.0), "Block11 mid text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(54.0, 307.0), "F12_eq", fontsize=8.0, fontname="helv")
        page.insert_text(pymupdf.Point(100.0, 307.0), "Shared11_13 line", fontsize=5.0, fontname="helv")
        page.insert_text(pymupdf.Point(35.0, 335.0), "Block13 body text", fontsize=9.0, fontname="helv")
        page.insert_text(pymupdf.Point(140.0, 375.5), "Shared13_15", fontsize=4.0, fontname="helv")
        page.insert_text(pymupdf.Point(215.0, 375.5), "RightBandSpan", fontsize=3.5, fontname="helv")
        page.insert_text(pymupdf.Point(245.0, 374.0), "F14_right", fontsize=8.0, fontname="helv")

    doc_p10_right = _make_doc(tmp_path, "p10_right.pdf", _draw_p10_right)
    right_blocks = _p10_blocks(
        b15_txt="右側トリム救済。",
        f14_box=[240.0, 362.0, 300.0, 378.0],
        b13_y1=375.0,
    )
    right_blocks[3].source_text = "Shared11_13 line Block13 body text Shared13_15 RightBandSpan"
    right_blocks[4].source_text = "F14_right"
    right_blocks[5].source_text = "Shared13_15 RightBandSpan"
    mono_p10_r = tmp_path / "p10_right_out.pdf"
    res_r, iss_r = adapter.typeset_and_export(
        document=doc_p10_right,
        blocks=right_blocks,
        page_indices=[0],
        mono_output_path=mono_p10_r,
        dual_output_path=None,
        job_id="job-p10-r",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    by_r = {b.id: b for b in res_r}
    for bid in ("block-10", "block-11", "block-13", "block-15"):
        assert by_r[bid].status == BlockStatus.TRANSLATED
    r_b15_iss = [
        i for i in iss_r if i.block_id == "block-15" and i.code == "PROTECTED_OVERLAP_TRIMMED"
    ][0]
    assert r_b15_iss.details.get("x_trimmed") is True
    assert r_b15_iss.details.get("trimmed_bbox") == [99.0, 369.0, 239.0, 378.0]
    txt_r = _extract_pdf_text(mono_p10_r)
    assert "右側トリム救済" in txt_r
    assert "RightBandSpan" not in txt_r
    assert "F14_right" in txt_r

    # 3) x-trim guard rejections:
    # 3a) Remaining width < 50% -> trim_width_loss_exceeded
    res_wloss, iss_wloss = adapter.typeset_and_export(
        document=doc_p10_guard,
        blocks=_p10_blocks(
            b15_txt="短い訳文。",
            f14_box=[38.0, 362.0, 210.0, 378.0],  # cand_x0=211 -> new_w=77 < 94.5 (50% of 189)
            b13_y1=375.0,
        ),
        page_indices=[0],
        mono_output_path=tmp_path / "p10_wloss.pdf",
        dual_output_path=None,
        job_id="job-p10-wloss",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b for b in res_wloss}["block-15"].status == BlockStatus.FALLBACK_ORIGINAL
    assert [i for i in iss_wloss if i.block_id == "block-15"][0].details.get(
        "joint_rescue_rejected_reason"
    ) == "trim_width_loss_exceeded"

    # 3b) Middle obstacle (not edge-only) -> trim_no_free_y_interval
    res_mid, iss_mid = adapter.typeset_and_export(
        document=doc_p10_guard,
        blocks=_p10_blocks(
            b15_txt="短い訳文。",
            f14_box=[150.0, 362.0, 180.0, 378.0],
            b13_y1=375.0,
        ),
        page_indices=[0],
        mono_output_path=tmp_path / "p10_mid.pdf",
        dual_output_path=None,
        job_id="job-p10-mid",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b for b in res_mid}["block-15"].status == BlockStatus.FALLBACK_ORIGINAL
    assert [i for i in iss_mid if i.block_id == "block-15"][0].details.get(
        "joint_rescue_rejected_reason"
    ) == "trim_no_free_y_interval"

    # 3c) Unrelated English word span in the x-trimmed band -> double_printing_risk (outside_span_whiteout)
    def _draw_p10_outside_word(page: pymupdf.Page) -> None:
        _draw_p10_clean(page, b15_span_sz=5.0, b15_span_y=375.5)
        page.insert_text(pymupdf.Point(109.1, 374.0), "OutWord", fontsize=4.0, fontname="helv")

    doc_p10_out = _make_doc(tmp_path, "p10_out_word.pdf", _draw_p10_outside_word)
    mono_out_w = tmp_path / "p10_out_word_out.pdf"
    res_out_w, iss_out_w = adapter.typeset_and_export(
        document=doc_p10_out,
        blocks=_p10_blocks(b15_txt="短い訳文。", b13_y1=375.0),
        page_indices=[0],
        mono_output_path=mono_out_w,
        dual_output_path=None,
        job_id="job-p10-outw",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b for b in res_out_w}["block-15"].status == BlockStatus.FALLBACK_ORIGINAL
    out_w_det = [i for i in iss_out_w if i.block_id == "block-15"][0].details
    assert out_w_det.get("joint_rescue_rejected_reason") == "double_printing_risk"
    assert out_w_det.get("joint_rescue_rejected_span", {}).get("trigger") == "outside_span_whiteout"
    assert "OutWord" in _extract_pdf_text(mono_out_w)

    # 3d) Group span partially inside obstacle (<=50%) leaves >5% uncovered -> span_coverage_insufficient
    def _draw_p10_uncov_grp(page: pymupdf.Page) -> None:
        _draw_p10_clean(page, b15_span_sz=5.0, b15_span_y=375.5)
        page.insert_text(pymupdf.Point(100.0, 374.0), "Shared13_15", fontsize=3.0, fontname="helv")

    doc_p10_uncov = _make_doc(tmp_path, "p10_uncov_grp.pdf", _draw_p10_uncov_grp)
    res_uncov, iss_uncov = adapter.typeset_and_export(
        document=doc_p10_uncov,
        blocks=_p10_blocks(b15_txt="短い訳文。", b13_y1=375.0),
        page_indices=[0],
        mono_output_path=tmp_path / "p10_uncov_grp_out.pdf",
        dual_output_path=None,
        job_id="job-p10-uncov",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b for b in res_uncov}["block-15"].status == BlockStatus.FALLBACK_ORIGINAL
    assert [i for i in iss_uncov if i.block_id == "block-15"][0].details.get(
        "joint_rescue_rejected_reason"
    ) == "span_coverage_insufficient"

    # 3e) Group span > 50% covered inside obstacle in x-trimmed band -> inside_ratio_exceeded
    def _draw_p10_inside_grp(page: pymupdf.Page) -> None:
        _draw_p10_clean(page, b15_span_sz=5.0, b15_span_y=375.5)
        page.insert_text(pymupdf.Point(99.5, 374.0), "Shared13_15", fontsize=2.2, fontname="helv")

    doc_p10_in = _make_doc(tmp_path, "p10_in_grp.pdf", _draw_p10_inside_grp)
    res_in_g, iss_in_g = adapter.typeset_and_export(
        document=doc_p10_in,
        blocks=_p10_blocks(b15_txt="短い訳文。", b13_y1=375.0),
        page_indices=[0],
        mono_output_path=tmp_path / "p10_in_grp_out.pdf",
        dual_output_path=None,
        job_id="job-p10-ing",
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
    )
    assert {b.id: b for b in res_in_g}["block-15"].status == BlockStatus.FALLBACK_ORIGINAL
    in_g_det = [i for i in iss_in_g if i.block_id == "block-15"][0].details
    assert in_g_det.get("joint_rescue_rejected_reason") == "double_printing_risk"
    assert in_g_det.get("joint_rescue_rejected_span", {}).get("trigger") == "inside_ratio_exceeded"




