"""Job Manager and 13-Stage Translation Pipeline Orchestrator (Section 6, 11, 14).

Handles:
- State machine transitions (`created -> preflight -> parsing -> awaiting_review -> translating -> validating -> typesetting -> completed / completed_with_warnings`, plus `failed / canceled / interrupted`).
- Block-by-block persistence for crash recovery and resumption without re-translating completed blocks.
- Up to 2 retries + sentence-level re-splitting on validation failure.
- Strict fallback-to-original when validation or typesetting fails (never silently deleting placeholders).
- Separation of temporary working files from finalized export artifacts.
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import math
import re
import shutil
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from time import monotonic

from typing import Any

from backend.config import AppConfig
from backend.domain.models import (
    Block,
    BlockKind,
    BlockSplitPreviewResult,
    BlockSplitSpec,
    BlockStatus,
    Document,
    ExportArtifact,
    GlossaryEntry,
    InlineMathSpan,
    IssueSeverity,
    Job,
    JobState,
    ProtectionMode,
    ProtectionRegion,
    TranslationJobConfig,
    ValidationIssue,
    utc_now_iso,
)
from backend.pdf.adapters.base import PdfEngineAdapter
from backend.pdf.adapters.native_preserving_adapter import (
    TYPESETTING_ISSUE_CODES,
    NativePreservingAdapter,
)
from backend.pdf.coordinates import bbox_iou, parse_page_range_spec
from backend.pdf.hyphenation import (
    PREPROCESSING_VERSION_DEHYPHENATED,
    PREPROCESSING_VERSION_RAW,
)
from backend.pdf.inline_math_vars import (
    INLINE_MASK_VERSION_LEGACY,
    INLINE_MASK_VERSION_STANDALONE_VAR,
)
from backend.pdf.validation.layout_regression_metrics import (
    evaluate_document_layout_regression,
)
from backend.pdf.validation.preflight import (
    compute_sha256,
    inspect_pdf_preflight,
    verify_original_unchanged,
)
from backend.storage.cache import compute_translation_cache_key
from backend.storage.database import DatabaseRepository
from backend.models.registry import ModelRegistryManager, ModelValidationError
from backend.models.server_process import LlamaServerProcessManager
from backend.translation.adapters.base import (
    TranslationAdapter,
    TranslationConnectionError,
)
from backend.translation.adapters.llama_cpp_adapter import LlamaCppPlamoAdapter
from backend.translation.adapters.mock_adapter import MockPlamoAdapter
from backend.translation.continuation import (
    attach_continuation_candidates,
    build_continuation_contexts,
)
from backend.translation.prompts.pfml3 import (
    HistoryPair,
    split_paragraph_preserving_placeholders,
)

_TRANSIENT_BLOCK_WARNING_CODES: frozenset[str] = TYPESETTING_ISSUE_CODES | frozenset(
    {
        "UNTRANSLATED_AFTER_PROTECTION_CHANGE",
        "EMPTY_OUTPUT",
        "TRUNCATED_BY_LENGTH",
        "SPECIAL_TOKEN_RESIDUE",
        "PLACEHOLDER_ALTERED",
        "PLACEHOLDER_MISSING",
        "PLACEHOLDER_DUPLICATED",
        "PLACEHOLDER_HALLUCINATED",
        "REFERENCE_MARKER_MISSING",
        "ABNORMAL_REPETITION",
        "EXPLANATION_CONTAMINATION",
        "UNTRANSLATED_SOURCE_RETURNED",
        "ABNORMALLY_SHORT_TRANSLATION",
        "NUMERIC_VALUE_MISMATCH",
        "MATH_VARIABLE_MISSING",
        "SHORTENED_REGENERATION_APPLIED",
    }
)


_COMPLETED_JOB_STATES: frozenset[JobState] = frozenset(
    {JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS}
)
_ORPHANABLE_JOB_STATES: tuple[JobState, ...] = (
    JobState.CREATED,
    JobState.PREFLIGHT,
    JobState.PARSING,
    JobState.TRANSLATING,
    JobState.VALIDATING,
    JobState.TYPESETTING,
)
RECOVERY_STAGE_TEXT = "アプリ再起動により一時停止（再開可能）"
RECOVERY_ERROR_MESSAGE = (
    "前回の終了時に処理中だったため一時停止しました。「再開」で続きから処理できます。"
)


def _is_block_translation_done(
    item: Block,
    *,
    resume: bool,
    is_mock: bool,
    target_block_ids: set[str] | None,
) -> bool:
    """Return True when a block already has a reusable/final state for this run."""
    if item.status == BlockStatus.PROTECTED_SKIP:
        return True
    if item.status == BlockStatus.MANUALLY_EDITED and (
        target_block_ids is None or item.id not in target_block_ids
    ):
        return True
    item_is_mock_origin = bool(item.translation_is_mock) or str(
        item.translation_text or ""
    ).lstrip().startswith("[MOCK")
    if item.status == BlockStatus.FALLBACK_ORIGINAL and (
        (target_block_ids is not None and item.id not in target_block_ids)
        or (
            resume
            and not item.needs_retranslation
            and not (not is_mock and item_is_mock_origin)
        )
    ):
        return True
    if (
        item.status == BlockStatus.TRANSLATED
        and item.translation_text
        and not item.needs_retranslation
        and not (not is_mock and item_is_mock_origin)
        and (target_block_ids is None or item.id not in target_block_ids)
    ):
        return True
    return False


def _inherit_prov_str(
    prev_prov: dict[str, Any],
    key: str,
    *,
    invalid_values: tuple[str, ...] = (),
) -> str | None:
    """Return a non-empty string provenance field unless it equals an excluded sentinel."""
    val = prev_prov.get(key)
    if isinstance(val, str) and val and val not in invalid_values:
        return val
    return None


def _clear_transient_block_warnings(warnings: list[str]) -> list[str]:
    """Remove transient translation/typesetting warnings before re-evaluation."""
    return [w for w in warnings if w not in _TRANSIENT_BLOCK_WARNING_CODES]


def _apply_reused_block_postprocessing(blk: Block) -> bool:
    """Apply uniform provenance and transient warning cleanup to a reused block.

    Returns True when a translated block was reused.
    """
    if blk.status == BlockStatus.PROTECTED_SKIP:
        blk.translation_provenance = "protected_skip"
        blk.needs_retranslation = False
        blk.warnings = _clear_transient_block_warnings(blk.warnings)
        return False
    if blk.status == BlockStatus.MANUALLY_EDITED:
        blk.translation_provenance = "manual_edit"
        blk.warnings = _clear_transient_block_warnings(blk.warnings)
        return False
    if blk.status == BlockStatus.FALLBACK_ORIGINAL:
        blk.translation_provenance = "fallback_original"
        return False
    if blk.status == BlockStatus.TRANSLATED:
        blk.translation_provenance = "reused_block"
        blk.warnings = _clear_transient_block_warnings(blk.warnings)
        return True
    return False


def _resolve_block_llm_input(
    block: Block, cfg: TranslationJobConfig
) -> tuple[str, str]:
    """Return `(llm_input_text, preprocessing_version)` honoring `normalize_line_break_hyphens`."""
    if cfg.normalize_line_break_hyphens:
        return (
            block.llm_input_text or block.masked_source_text or block.source_text,
            PREPROCESSING_VERSION_DEHYPHENATED,
        )
    return (
        block.masked_source_text or block.source_text,
        PREPROCESSING_VERSION_RAW,
    )


_SHORTEN_MAX_CANDIDATES_PER_JOB: int = 8
_SHORTEN_MIN_LENGTH_RATIO: float = 0.5
_SHORTEN_MAX_LENGTH_RATIO: float = 0.95
_SHORTEN_UNCONDITIONAL_LEAK_PHRASES: tuple[str, ...] = (
    "目標文字数",
    "以下の制約",
    "簡潔に翻訳",
    "文字以内",
    "元の訳文の約75%以下",
    "重要な意味を落とさず",
)
_SHORTEN_INSTRUCTION_LEAK_PHRASES: tuple[str, ...] = (
    "短縮",
    "プレースホルダ",
    "冗長表現",
)
_AXIS_UNIT_BRACKET_RE = re.compile(
    r"[\[\(]\s*(?:dB|dBm|dBi|dBc|dBV|dBu|dBA|Hz|kHz|MHz|GHz|THz|ms|us|ns|ps|s|m|cm|mm|um|nm|km|V|mV|uV|kV|A|mA|uA|W|mW|kW|%|deg|rad|bps|kbps|Mbps|Gbps)\s*[\]\)]"
)


def _kana_kanji_ratio(text: str) -> tuple[int, float]:
    """Return `(kana_kanji_count, ratio_excluding_placeholders_punct_and_ws)` for Japanese dominance check."""
    cleaned = re.sub(r"\{v\d+\}|[\s、。．，・「」『』（）()\[\],.!?:;]+", "", text or "")
    if not cleaned:
        return 0, 0.0
    ja_count = len(re.findall(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]", cleaned))
    return ja_count, ja_count / len(cleaned)


def _evaluate_shortened_translation(
    *,
    block: Block,
    masked_src: str,
    orig_translation: str,
    candidate_text: str | None,
    finish_reason: str | None,
) -> tuple[bool, str | None]:
    """Evaluate a shortened regeneration candidate and return `(accepted, rejection_reason)`."""
    val_res = validate_translation_output(
        source_text=block.source_text,
        masked_source_text=masked_src,
        translated_text=candidate_text,
        protected_items=block.protected_items,
        finish_reason=finish_reason,
        unmasked_math_variables=block.unmasked_math_variables,
    )
    if not val_res.is_valid:
        return False, "validation"
    orig_s = (orig_translation or "").strip()
    cand_s = (candidate_text or "").strip()
    if not orig_s or not cand_s:
        return False, "empty"
    ratio = len(cand_s) / len(orig_s)
    if ratio < _SHORTEN_MIN_LENGTH_RATIO - 1e-9 or ratio > _SHORTEN_MAX_LENGTH_RATIO + 1e-9:
        return False, "ratio"
    if any(phrase in cand_s for phrase in _SHORTEN_UNCONDITIONAL_LEAK_PHRASES):
        return False, "leak"
    src_s = block.source_text or ""
    if any(
        phrase in cand_s and phrase not in orig_s and phrase not in src_s
        for phrase in _SHORTEN_INSTRUCTION_LEAK_PHRASES
    ):
        return False, "leak"
    orig_ja_cnt, orig_ja_ratio = _kana_kanji_ratio(orig_s)
    cand_ja_cnt, cand_ja_ratio = _kana_kanji_ratio(cand_s)
    if cand_ja_cnt <= 0:
        return False, "kana"
    if orig_ja_cnt > 0 and cand_ja_ratio + 1e-9 < orig_ja_ratio:
        return False, "kana"
    return True, None


def _is_shortened_translation_acceptable(
    *,
    block: Block,
    masked_src: str,
    orig_translation: str,
    candidate_text: str | None,
    finish_reason: str | None,
) -> bool:
    """Strictly validate a shortened regeneration candidate (items 1 & 6)."""
    accepted, _ = _evaluate_shortened_translation(
        block=block,
        masked_src=masked_src,
        orig_translation=orig_translation,
        candidate_text=candidate_text,
        finish_reason=finish_reason,
    )
    return accepted


def _snapshot_blocks_for_typeset(blocks: list[Block]) -> dict[str, dict[str, Any]]:
    """Capture mutable pre-typeset block fields (with deepcopied inline_math_spans)."""
    return {
        b.id: {
            "status": b.status,
            "warnings": list(b.warnings),
            "fitted_font_size_pt": b.fitted_font_size_pt,
            "translation_provenance": b.translation_provenance,
            "inline_math_spans": copy.deepcopy(b.inline_math_spans),
            "translation_text": b.translation_text,
        }
        for b in blocks
    }


def _restore_blocks_from_snapshot(
    blocks: list[Block],
    snapshot: dict[str, dict[str, Any]],
) -> None:
    """Restore mutable pre-typeset block fields from `snapshot`."""
    for b in blocks:
        snap = snapshot.get(b.id)
        if snap is None:
            continue
        b.status = snap["status"]
        b.warnings = list(snap["warnings"])
        b.fitted_font_size_pt = snap["fitted_font_size_pt"]
        b.translation_provenance = snap["translation_provenance"]
        b.inline_math_spans = copy.deepcopy(snap["inline_math_spans"])
        b.translation_text = snap["translation_text"]


def _is_large_paragraph_block(blk: Block) -> bool:
    """Return True when `blk` is a large paragraph bbox (width > 150pt and height > 30pt)."""
    return (
        len(blk.bbox) == 4
        and (float(blk.bbox[2]) - float(blk.bbox[0])) > 150.0
        and (float(blk.bbox[3]) - float(blk.bbox[1])) > 30.0
    )


def _is_harmless_fallback_block(blk: Block) -> bool:
    """Deterministically identify harmless fallbacks (pure numbers/symbols or axis-label-like short text)."""
    if (
        _is_large_paragraph_block(blk)
        or blk.semantic_category == "section_heading"
        or blk.kind == BlockKind.HEADING
    ):
        return False
    src = (blk.source_text or "").strip()
    if not src:
        return True
    if not re.search(r"[A-Za-z\u3040-\u9fff]", src):
        return True
    words = src.split()
    if len(src) <= 32 and len(words) <= 4:
        if _AXIS_UNIT_BRACKET_RE.search(src):
            return True
        if (
            len(src) <= 16
            and len(words) <= 2
            and re.fullmatch(r"[A-Za-z0-9_./+\-×*:%°℃\[\]\(\)\s]+", src)
            and (
                any(ch.isdigit() for ch in src)
                or src.isupper()
                or all((w[0].isupper() or not w[0].isalpha()) for w in words if w)
            )
        ):
            return True
    return False


def _compute_fallback_breakdown(
    blocks: list[Block],
    issues: list[ValidationIssue],
) -> dict[str, int]:
    """Classify fallback blocks deterministically and count relaxed-font rescues for visual review."""
    large_paragraph = 0
    heading_or_fragment = 0
    harmless = 0
    other_small = 0

    for blk in blocks:
        if blk.status != BlockStatus.FALLBACK_ORIGINAL:
            continue
        if _is_large_paragraph_block(blk) and blk.semantic_category != "section_heading":
            large_paragraph += 1
        elif _is_harmless_fallback_block(blk):
            harmless += 1
        elif (
            blk.semantic_category == "section_heading"
            or blk.kind == BlockKind.HEADING
            or blk.split_role is not None
            or (
                blk.semantic_category == "body"
                and blk.kind == BlockKind.PARAGRAPH
                and len(blk.bbox) == 4
                and (
                    (float(blk.bbox[2]) - float(blk.bbox[0])) > 60.0
                    or len((blk.source_text or "").split()) >= 3
                )
            )
        ):
            heading_or_fragment += 1
        else:
            other_small += 1

    review_keys: set[str] = set()
    for iss in issues:
        if iss.fallback_applied:
            continue
        is_relaxed = isinstance(iss.details, dict) and (
            iss.details.get("relaxed_min_font_pt") is not None
            or (
                isinstance(iss.details.get("line_height_factor"), (int, float))
                and float(iss.details["line_height_factor"]) < 1.32 - 1e-6
            )
        )
        is_para_expanded = iss.code in (
            "PARAGRAPH_OVERFLOW_EXPANDED",
            "PARAGRAPH_OVERFLOW_RESCUED",
        )
        if is_relaxed or is_para_expanded:
            review_keys.add(iss.block_id or iss.id)

    total_fb = large_paragraph + heading_or_fragment + harmless + other_small
    return {
        "total_fallback_blocks": total_fb,
        "large_paragraph": large_paragraph,
        "heading_or_fragment": heading_or_fragment,
        "harmless": harmless,
        "other_small": other_small,
        "actionable_fallback_blocks": large_paragraph + heading_or_fragment + other_small,
        "visual_review_recommended_blocks": len(review_keys),
    }


def _extract_layout_regression_summary(
    layout_regression_metrics: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Extract compact 4-metric summary fields from `layout_regression_metrics`."""
    if not isinstance(layout_regression_metrics, dict):
        return None
    summary = layout_regression_metrics.get("summary")
    if not isinstance(summary, dict):
        summary = {}
    return {
        "total_pages_evaluated": int(
            layout_regression_metrics.get("total_pages_evaluated", 0) or 0
        ),
        "flagged_page_count": int(summary.get("flagged_page_count", 0) or 0),
        "flagged_pages": list(layout_regression_metrics.get("flagged_pages") or []),
        "formula_count_mismatch_pages": list(
            summary.get("formula_count_mismatch_pages") or []
        ),
        "min_numeric_preservation_ratio": summary.get("min_numeric_preservation_ratio"),
        "min_body_masking_preservation_ratio": summary.get(
            "min_body_masking_preservation_ratio"
        ),
        "total_column_order_inversions": int(
            summary.get("total_column_order_inversions", 0) or 0
        ),
        "total_protected_misaligned": int(summary.get("total_protected_misaligned", 0) or 0),
        "total_protected_overlaps": int(summary.get("total_protected_overlaps", 0) or 0),
        "total_protected_order_inversions": int(
            summary.get("total_protected_order_inversions", 0) or 0
        ),
        "total_protected_abnormal_gaps": int(
            summary.get("total_protected_abnormal_gaps", 0) or 0
        ),
    }
from backend.translation.validation.validator import (
    TRANSLATION_VALIDATION_ISSUE_CODES,
    validate_translation_output,
)

PROTECTION_CHANGE_ISSUE_CODES: frozenset[str] = frozenset(
    {"UNTRANSLATED_AFTER_PROTECTION_CHANGE"}
)
VISUAL_PRESERVATION_ISSUE_CODES: frozenset[str] = frozenset(
    {"VISUAL_PRESERVATION_DIFF_DETECTED"}
)
_BLOCK_IDENTITY_BBOX_IOU_MIN: float = 0.45


def _issue_check_scope(code: str) -> str:
    """Classify a ValidationIssue code into its re-evaluation check scope (never uses message text)."""
    if code in TRANSLATION_VALIDATION_ISSUE_CODES:
        return "translation_validation"
    if code in TYPESETTING_ISSUE_CODES:
        return "typesetting"
    if code in PROTECTION_CHANGE_ISSUE_CODES:
        return "protection_change"
    if code in VISUAL_PRESERVATION_ISSUE_CODES:
        return "visual_preservation"
    return "other"


def _issue_matches_block(issue: ValidationIssue, block: Block) -> bool:
    """Verify a block-scoped issue matches the target block by id, page, and spatial IoU."""
    if issue.block_id != block.id or issue.page_index != block.page_index:
        return False
    if issue.bbox and len(issue.bbox) == 4 and block.bbox and len(block.bbox) == 4:
        return bbox_iou(issue.bbox, block.bbox) >= _BLOCK_IDENTITY_BBOX_IOU_MIN
    return True


def _reconcile_retypeset_issues_and_warnings(
    *,
    existing_issues: list[ValidationIssue],
    new_issues: list[ValidationIssue],
    working_blocks: list[Block],
    evaluated_page_indices: set[int],
    reevaluated_scopes_by_block: dict[str, set[str]],
    evaluated_visual_pages: set[int],
    orig_warnings_by_block: dict[str, list[str]] | None = None,
) -> list[ValidationIssue]:
    """Reconcile existing issues with newly evaluated ones and sync block.warnings.

    Preserves existing issues and fallback reasons for non-re-evaluated blocks/scopes,
    replaces only re-evaluated check scopes per block/page, clears resolved issues,
    guards against orphaned/shifted issues leaking onto unrelated blocks, deduplicates
    repeated outputs, and sorts deterministically by (page_index, id).
    """
    block_by_id = {b.id: b for b in working_blocks}
    kept_existing: list[ValidationIssue] = []

    for old in existing_issues:
        scope = _issue_check_scope(old.code)
        if scope == "visual_preservation":
            if old.page_index not in evaluated_visual_pages:
                kept_existing.append(old)
            continue

        if old.block_id is None:
            kept_existing.append(old)
            continue

        if old.page_index not in evaluated_page_indices:
            kept_existing.append(old)
            continue

        blk = block_by_id.get(old.block_id)
        if blk is None or not _issue_matches_block(old, blk):
            continue

        if scope in reevaluated_scopes_by_block.get(blk.id, set()):
            continue

        kept_existing.append(old)

    deduped = _deduplicate_validation_issues(kept_existing + list(new_issues))
    reconciled = sorted(deduped, key=lambda item: (item.page_index, item.id))

    issues_by_block: dict[str, list[ValidationIssue]] = {}
    for iss in reconciled:
        if iss.block_id is None or _issue_check_scope(iss.code) == "visual_preservation":
            continue
        blk = block_by_id.get(iss.block_id)
        if blk is not None and _issue_matches_block(iss, blk):
            issues_by_block.setdefault(blk.id, []).append(iss)

    orig_map = orig_warnings_by_block or {}
    for blk in working_blocks:
        blk_issues = issues_by_block.get(blk.id, [])
        present_codes = {iss.code for iss in blk_issues}
        synced: list[str] = []
        seen: set[str] = set()
        for code in orig_map.get(blk.id, []):
            if code in present_codes and code not in seen:
                synced.append(code)
                seen.add(code)
        for iss in blk_issues:
            if iss.code not in seen:
                synced.append(iss.code)
                seen.add(iss.code)
        blk.warnings = synced

    return reconciled


def _deduplicate_validation_issues(
    issues: list[ValidationIssue],
) -> list[ValidationIssue]:
    unique: dict[tuple[Any, ...], ValidationIssue] = {}
    for issue in issues:
        identity = (
            issue.job_id,
            issue.document_id,
            issue.page_index,
            issue.block_id,
            tuple(issue.bbox) if issue.bbox is not None else None,
            issue.code,
            issue.severity.value,
            issue.fallback_applied,
            issue.message,
            json.dumps(issue.details, ensure_ascii=False, sort_keys=True, default=str),
        )
        unique.setdefault(identity, issue)
    return list(unique.values())


_STAGE_WEIGHTS_FULL: dict[str, tuple[float, float]] = {
    "preflight": (0.0, 2.0),
    "parsing": (2.0, 8.0),
    "translating": (8.0, 75.0),
    "validating": (75.0, 76.0),
    "typesetting": (76.0, 86.0),
    "exporting": (86.0, 90.0),
    "visual_verify": (90.0, 96.0),
    "layout_metrics": (96.0, 99.0),
}
_STAGE_WEIGHTS_RETYPESET: dict[str, tuple[float, float]] = {
    "typesetting": (0.0, 35.0),
    "exporting": (35.0, 55.0),
    "visual_verify": (55.0, 80.0),
    "layout_metrics": (80.0, 99.0),
}

ETA_BLOCK_OVERHEAD_UNITS = 200.0
# Baseline prior is anchored to the slower measured end so initial estimates never
# under-predict on low-power hardware without history:
# - Slow laptop (2B Q4_K_M): ~0.56 pages/min -> ~22-25 s/kunit (4800 units/page)
# - Desktop Ryzen 5 5600X CPU (0.8B Q4_K_M): ~12-22 pages/min -> ~0.5-1.0 s/kunit
# Hardware + compute-mode differences span ~25-40x; self-calibration snaps once measured.
ETA_DEFAULT_SEC_PER_KUNIT = 25.0
ETA_REFERENCE_MODEL_SIZE_B = 2.0
ETA_MODEL_SIZE_SCALE_MIN = 0.25
ETA_MODEL_SIZE_SCALE_MAX = 4.0
ETA_MOCK_SEC_PER_KUNIT = 0.02
ETA_DEFAULT_UNITS_PER_PAGE = 4800.0
ETA_PRIOR_WEIGHT_UNITS = 800.0
ETA_SAMPLE_DECAY = 0.90
ETA_HISTORY_MIN_SAMPLED_KUNITS = 1.5
ETA_HISTORY_MAX_JOBS = 50
ETA_HISTORY_RECENCY_DECAY = 0.80
ETA_OUTLIER_EARLY_LIMIT = 10.0
ETA_OUTLIER_DOWN_LIMIT = 4.0
ETA_OUTLIER_UP_LIMIT = 2.2
ETA_MEASURED_MIN_UNITS = 1500.0
ETA_SNAP_MIN_POST_SAMPLES = 3
ETA_SNAP_DIVERGENCE_RATIO = 4.0
ETA_WARMUP_EXCLUDE_MIN_POST_UNITS = 1000.0
ETA_DIFF_QUANT_WEIGHT = 0.25
ETA_QUANT_SCALE_MIN = 0.4
ETA_QUANT_SCALE_MAX = 2.5
ETA_DURATION_FALLBACK_TR_SHARE = 0.75
ETA_DURATION_FALLBACK_WEIGHT = 0.25
ETA_DURATION_MIN_SEC_PER_PAGE = 1.0
ETA_DURATION_MAX_SEC_PER_PAGE = 1800.0
ETA_DURATION_MIN_SPK = 0.1
ETA_DURATION_MAX_SPK = 200.0
ETA_TRANSLATION_INITIAL_U = 0.30
ETA_TRANSLATION_MIN_U = 0.08
ETA_STAGE_INITIAL_U = 0.35
ETA_STAGE_MEASURED_U = 0.20
ETA_STAGE_PRIOR_SEC_PER_PAGE: dict[str, float] = {
    "parsing": 3.0,
    "validating": 0.2,
    "typesetting": 6.0,
    "exporting": 2.0,
    "visual_verify": 4.0,
    "layout_metrics": 4.0,
}
ETA_STAGE_PSEUDO_PAGES = 2.0
_ETA_PER_PAGE_STAGES = (
    "parsing",
    "typesetting",
    "exporting",
    "visual_verify",
    "layout_metrics",
)
_ETA_FULL_SEQ = (
    "preflight",
    "parsing",
    "translating",
    "validating",
    "typesetting",
    "exporting",
    "visual_verify",
    "layout_metrics",
)
_ETA_RETYPESET_SEQ = (
    "typesetting",
    "exporting",
    "visual_verify",
    "layout_metrics",
)


_MODEL_ACTIVE_SIZE_B_RE = re.compile(
    r"(?:^|[^a-z0-9])[aA](\d+(?:\.\d+)?)\s*[bB](?=$|[^a-z0-9])"
)
_MODEL_SIZE_B_RE = re.compile(r"(?:^|[^a-z0-9.])(\d+(?:\.\d+)?)\s*[bB](?=$|[^a-z0-9])")


def _extract_size_b(pattern: re.Pattern[str], candidate: str | None) -> float | None:
    if not candidate:
        return None
    match = pattern.search(candidate)
    if not match:
        return None
    try:
        size_b = float(match.group(1))
    except ValueError:
        return None
    if size_b > 0.0 and math.isfinite(size_b):
        return size_b
    return None


def _parse_model_size_b(model_name: str | None, model_id: str | None = None) -> float | None:
    """Extract parameter count in billions, prioritizing MoE active params (e.g. -a3b)."""
    for pattern in (_MODEL_ACTIVE_SIZE_B_RE, _MODEL_SIZE_B_RE):
        for candidate in (model_name, model_id):
            size_b = _extract_size_b(pattern, candidate)
            if size_b is not None:
                return size_b
    return None


def _clamp_model_size_scale(ratio: float) -> float:
    return min(ETA_MODEL_SIZE_SCALE_MAX, max(ETA_MODEL_SIZE_SCALE_MIN, ratio))


def _default_prior_spk_for_model(
    model_name: str | None, model_id: str | None = None
) -> float:
    """Return baseline sec/kunit linearly scaled from the 2B reference (clamped 0.25x-4x)."""
    size_b = _parse_model_size_b(model_name, model_id)
    if size_b is None:
        return ETA_DEFAULT_SEC_PER_KUNIT
    scale = _clamp_model_size_scale(size_b / ETA_REFERENCE_MODEL_SIZE_B)
    return round(ETA_DEFAULT_SEC_PER_KUNIT * scale, 4)


def _normalize_model_key(model_name: str | None) -> str:
    return (model_name or "").strip().lower()


def _normalize_compute_mode(mode: Any) -> str | None:
    if not isinstance(mode, str):
        return None
    norm = mode.strip().lower()
    if norm in ("cpu", "vulkan"):
        return norm
    return None


def _normalize_quantization(quant: Any) -> str | None:
    if not isinstance(quant, str):
        return None
    norm = quant.strip().upper()
    if not norm or norm in ("UNKNOWN", "NONE", "MOCK"):
        return None
    return norm


_QUANT_BITS_TABLE: dict[int, float] = {
    1: 1.5,
    2: 2.5,
    3: 3.5,
    4: 4.5,
    5: 5.5,
    6: 6.5,
    8: 8.0,
}
_QUANT_NUM_RE = re.compile(r"^(?:I?Q)(\d+)")


def _parse_quant_bits(quant: str | None) -> float | None:
    norm = _normalize_quantization(quant)
    if norm is None:
        return None
    if norm in ("F32", "FP32"):
        return 32.0
    if norm in ("F16", "FP16", "BF16"):
        return 16.0
    m = _QUANT_NUM_RE.match(norm)
    if not m:
        return None
    bits = int(m.group(1))
    return _QUANT_BITS_TABLE.get(bits, float(bits) if bits > 0 else None)


def _clamp_quant_scale(ratio: float) -> float:
    return min(ETA_QUANT_SCALE_MAX, max(ETA_QUANT_SCALE_MIN, ratio))


def _parse_iso_datetime(raw: str | None) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _estimate_spk_from_job_duration(past: Job) -> tuple[float, int] | None:
    """Derive a rough fallback sec/kunit from started_at..completed_at for legacy jobs."""
    if past.config.only_roundtrip_preservation or past.config.pause_for_review:
        return None
    if past.retypeset_revision > 0:
        return None
    if past.recovered_from_state:
        return None
    cal = past.eta_calibration or {}
    if cal.get("was_resumed"):
        return None
    prov = past.execution_provenance or {}
    if (
        prov.get("translation_stage_skipped")
        or prov.get("reused_from_previous_provenance")
        or prov.get("resumed")
    ):
        return None
    reused_existing = prov.get("reused_existing_blocks")
    if (
        isinstance(reused_existing, int)
        and not isinstance(reused_existing, bool)
        and reused_existing > 0
    ):
        return None
    newly_inf = prov.get("newly_inferenced_blocks")
    cache_hits = prov.get("cache_hit_blocks")
    if isinstance(newly_inf, int) and not isinstance(newly_inf, bool) and newly_inf == 0:
        return None
    if (
        isinstance(newly_inf, int)
        and not isinstance(newly_inf, bool)
        and isinstance(cache_hits, int)
        and not isinstance(cache_hits, bool)
        and newly_inf < cache_hits
    ):
        return None

    pages = int(past.total_pages or 0)
    if pages <= 0:
        return None
    start_dt = _parse_iso_datetime(past.started_at)
    end_dt = _parse_iso_datetime(past.completed_at)
    if start_dt is None or end_dt is None:
        return None
    elapsed_sec = (end_dt - start_dt).total_seconds()
    if not math.isfinite(elapsed_sec) or elapsed_sec <= 0.0:
        return None
    if (
        elapsed_sec < pages * ETA_DURATION_MIN_SEC_PER_PAGE
        or elapsed_sec > pages * ETA_DURATION_MAX_SEC_PER_PAGE
    ):
        return None

    cal = past.eta_calibration or {}
    raw_upp = cal.get("units_per_page")
    upp = (
        float(raw_upp)
        if isinstance(raw_upp, (int, float))
        and not isinstance(raw_upp, bool)
        and math.isfinite(raw_upp)
        and raw_upp >= 200.0
        else ETA_DEFAULT_UNITS_PER_PAGE
    )
    est_kunits = pages * (upp / 1000.0)
    if est_kunits <= 0.0:
        return None
    est_spk = (elapsed_sec * ETA_DURATION_FALLBACK_TR_SHARE) / est_kunits
    if (
        not math.isfinite(est_spk)
        or est_spk < ETA_DURATION_MIN_SPK
        or est_spk > ETA_DURATION_MAX_SPK
    ):
        return None
    return (est_spk, pages)


def _robust_weighted_estimate(samples: list[tuple[float, float]]) -> float | None:
    """Compute an outlier-resistant weighted mean via weighted-median inlier gating."""
    valid = [
        (float(v), float(w))
        for v, w in samples
        if math.isfinite(v) and math.isfinite(w) and v > 0.0 and w > 0.0
    ]
    if not valid:
        return None
    valid.sort(key=lambda item: item[0])
    total_w = sum(w for _, w in valid)
    half_w = 0.5 * total_w
    acc_w = 0.0
    median_v = valid[-1][0]
    for v, w in valid:
        acc_w += w
        if acc_w >= half_w:
            median_v = v
            break
    lo = median_v / 3.0
    hi = median_v * 3.0
    inliers = [(v, w) for v, w in valid if lo <= v <= hi]
    inlier_w = sum(w for _, w in inliers)
    if inlier_w <= 0.0:
        return median_v
    return sum(v * w for v, w in inliers) / inlier_w


def _eta_units_for_block(block: Block, cfg: TranslationJobConfig) -> float:
    return float(len(_resolve_block_llm_input(block, cfg)[0])) + ETA_BLOCK_OVERHEAD_UNITS


class _JobProgressTracker:
    """Tracks fine-grained %, live page/substage counts, and smoothed ETA with throttled persistence."""

    def __init__(
        self,
        db: DatabaseRepository,
        job: Job,
        *,
        is_retypeset: bool = False,
        min_save_interval_s: float = 0.25,
        compute_mode: str | None = None,
    ) -> None:
        self.db = db
        self.job = job
        self.is_retypeset = is_retypeset
        self.weights = _STAGE_WEIGHTS_RETYPESET if is_retypeset else _STAGE_WEIGHTS_FULL
        self.min_save_interval_s = min_save_interval_s
        self.last_save_mono = 0.0
        self.current_phase = ""
        self.phase_start_mono = monotonic()

        is_mock = bool(self.job.config.use_mock_translator or self.job.is_mock_run)
        self.compute_mode = _normalize_compute_mode(
            compute_mode if compute_mode is not None else self.job.eta_calibration.get("compute_mode")
        )
        self.quantization = _normalize_quantization(
            self.job.config.quantization or self.job.eta_calibration.get("quantization")
        )
        if not is_mock and not is_retypeset:
            if self.compute_mode is not None:
                self.job.eta_calibration["compute_mode"] = self.compute_mode
            if self.quantization is not None:
                self.job.eta_calibration["quantization"] = self.quantization

        self.prior_spk = ETA_DEFAULT_SEC_PER_KUNIT
        self.prior_source = "default"
        self.has_translation_history = False
        self.learned_stages: set[str] = set()
        self.stage_priors: dict[str, float] = dict(ETA_STAGE_PRIOR_SEC_PER_PAGE)
        self._resolve_priors_from_history()
        self._w_units = ETA_PRIOR_WEIGHT_UNITS
        self._w_sec = self.prior_spk * ETA_PRIOR_WEIGHT_UNITS / 1000.0
        self.measured_obs_sec = 0.0
        self.sampled_units = 0.0
        self.sample_count = 0
        self._warmup_obs_sec = 0.0
        self._warmup_units = 0.0
        self._post_warmup_samples: list[tuple[float, float]] = []
        self._snapped_to_measured = False
        self.plan_pages = 0
        self.include_translation = True
        self.output_mono = True
        self.output_dual = True
        self.translate_remaining_units: float | None = None
        self.units_per_page = ETA_DEFAULT_UNITS_PER_PAGE
        self._phase_current = 0
        self._phase_total = 0

        if is_retypeset:
            self.job.progress_percent = 0.0
            self.job.estimated_remaining_seconds = None
            self.job.eta_low_seconds = None
            self.job.eta_high_seconds = None
            self.job.eta_basis = None

    def _resolve_priors_from_history(self) -> None:
        is_mock = bool(self.job.config.use_mock_translator or self.job.is_mock_run)
        if is_mock:
            self.prior_spk = ETA_MOCK_SEC_PER_KUNIT
            self.prior_source = "mock"
            return

        model_base_spk = _default_prior_spk_for_model(
            self.job.config.model_name, self.job.config.model_id
        )
        self.prior_spk = model_base_spk
        self.prior_source = "default"

        list_jobs_fn = getattr(self.db, "list_jobs", None)
        if not callable(list_jobs_fn):
            return
        completed_jobs = list_jobs_fn(
            states=[JobState.COMPLETED.value, JobState.COMPLETED_WITH_WARNINGS.value],
            limit=ETA_HISTORY_MAX_JOBS,
        )
        if not completed_jobs:
            return

        cur_key = _normalize_model_key(self.job.config.model_name)
        cur_size = _parse_model_size_b(self.job.config.model_name, self.job.config.model_id)
        cur_mode = self.compute_mode
        cur_quant = self.quantization
        cur_bpw = _parse_quant_bits(cur_quant)

        # Tiered buckets: mode_tier ("exact" | "unknown") x source_tier ("direct" | "duration")
        # x match_tier ("same_model_same_quant" | "scaled")
        tr_buckets: dict[tuple[str, str, str], list[tuple[float, float]]] = {
            (m, s, k): []
            for m in ("exact", "unknown")
            for s in ("direct", "duration")
            for k in ("same_model_same_quant", "scaled")
        }
        stage_samples: dict[str, list[tuple[float, float]]] = {
            s: [] for s in _ETA_PER_PAGE_STAGES
        }

        def _append_tr_candidate(
            *,
            mode_tier: str,
            source_tier: str,
            past: Job,
            cal: dict[str, Any],
            raw_spk: float,
            base_w: float,
        ) -> None:
            past_quant = _normalize_quantization(
                cal.get("quantization") or past.config.quantization
            )
            diff_quant = (
                cur_quant is not None
                and past_quant is not None
                and past_quant != cur_quant
            )
            if diff_quant:
                past_bpw = _parse_quant_bits(past_quant)
                q_scale = (
                    _clamp_quant_scale(cur_bpw / past_bpw)
                    if cur_bpw is not None and past_bpw is not None and past_bpw > 0.0
                    else 1.0
                )
                q_w = ETA_DIFF_QUANT_WEIGHT
            else:
                q_scale = 1.0
                q_w = 1.0

            past_key = _normalize_model_key(past.config.model_name)
            if cur_key and past_key == cur_key:
                match_tier = "scaled" if diff_quant else "same_model_same_quant"
                tr_buckets[(mode_tier, source_tier, match_tier)].append(
                    (float(raw_spk) * q_scale, base_w * q_w)
                )
                return

            past_size = _parse_model_size_b(past.config.model_name, past.config.model_id)
            if cur_size is not None and past_size is not None and past_size > 0.0:
                m_scale = _clamp_model_size_scale(cur_size / past_size)
                tr_buckets[(mode_tier, source_tier, "scaled")].append(
                    (float(raw_spk) * m_scale * q_scale, base_w * q_w)
                )

        has_any_direct_history = False
        hist_idx = 0
        for past in completed_jobs:
            if past.id == self.job.id:
                continue
            if past.is_mock_run or past.config.use_mock_translator:
                continue
            cal = past.eta_calibration or {}
            recency_w = ETA_HISTORY_RECENCY_DECAY ** hist_idx
            hist_idx += 1

            raw_measured = cal.get("measured_sec_per_kunit")
            raw_spk = cal.get("sec_per_kunit")
            spk = (
                raw_measured
                if isinstance(raw_measured, (int, float))
                and not isinstance(raw_measured, bool)
                and math.isfinite(raw_measured)
                and raw_measured > 0.0
                else raw_spk
            )
            sampled_kunits = cal.get("sampled_kunits")
            has_direct_spk = (
                isinstance(spk, (int, float))
                and not isinstance(spk, bool)
                and isinstance(sampled_kunits, (int, float))
                and not isinstance(sampled_kunits, bool)
                and math.isfinite(spk)
                and math.isfinite(sampled_kunits)
                and spk > 0.0
                and sampled_kunits >= ETA_HISTORY_MIN_SAMPLED_KUNITS
            )
            if has_direct_spk:
                has_any_direct_history = True

            past_mode = _normalize_compute_mode(cal.get("compute_mode"))
            if cur_mode is not None:
                if past_mode is not None and past_mode != cur_mode:
                    mode_tier: str | None = None
                else:
                    mode_tier = "exact" if past_mode == cur_mode else "unknown"
            else:
                # When current compute_mode is unknown, only use mode-unrecorded history
                # so CPU and Vulkan measurements are never mixed.
                mode_tier = "exact" if past_mode is None else None

            if mode_tier is not None:
                if has_direct_spk:
                    sample_w = min(float(sampled_kunits), 50.0) ** 0.5
                    _append_tr_candidate(
                        mode_tier=mode_tier,
                        source_tier="direct",
                        past=past,
                        cal=cal,
                        raw_spk=float(spk),
                        base_w=recency_w * sample_w,
                    )
                else:
                    dur_est = _estimate_spk_from_job_duration(past)
                    if dur_est is not None:
                        est_spk, dur_pages = dur_est
                        dur_w = (
                            recency_w
                            * (min(max(dur_pages, 1), 30) ** 0.5)
                            * ETA_DURATION_FALLBACK_WEIGHT
                        )
                        _append_tr_candidate(
                            mode_tier=mode_tier,
                            source_tier="duration",
                            past=past,
                            cal=cal,
                            raw_spk=est_spk,
                            base_w=dur_w,
                        )

            page_w = min(max(int(past.total_pages or 1), 1), 30) ** 0.5
            for stage in _ETA_PER_PAGE_STAGES:
                val = cal.get(stage)
                if isinstance(val, (int, float)) and math.isfinite(val) and val > 0.0:
                    stage_samples[stage].append((float(val), recency_w * page_w))

        tr_candidates: list[tuple[float, float]] = []
        for s_tier in ("direct", "duration"):
            if s_tier == "duration" and has_any_direct_history:
                continue
            for m_tier in ("exact", "unknown"):
                exact_match = tr_buckets[(m_tier, s_tier, "same_model_same_quant")]
                scaled_match = tr_buckets[(m_tier, s_tier, "scaled")]
                if exact_match:
                    tr_candidates = exact_match
                    break
                if scaled_match:
                    tr_candidates = scaled_match
                    break
            if tr_candidates:
                break
        learned_spk = _robust_weighted_estimate(tr_candidates)
        if learned_spk is not None:
            self.prior_spk = max(0.05, round(learned_spk, 4))
            self.has_translation_history = True

        # Apply direct phase calibration when available; otherwise conservatively discount
        # default stage priors on faster machines without inflating them on larger models.
        tr_discount: float | None = None
        if self.has_translation_history and model_base_spk > 0.0:
            ratio = self.prior_spk / model_base_spk
            if ratio < 1.0:
                tr_discount = max(0.4, math.sqrt(ratio))

        learned_any_retypeset_stage = False
        for stage in _ETA_PER_PAGE_STAGES:
            learned_stage = _robust_weighted_estimate(stage_samples[stage])
            if learned_stage is not None:
                self.stage_priors[stage] = max(
                    0.02,
                    min(ETA_STAGE_PRIOR_SEC_PER_PAGE[stage] * 5.0, round(learned_stage, 4)),
                )
                self.learned_stages.add(stage)
                if stage in _ETA_RETYPESET_SEQ:
                    learned_any_retypeset_stage = True
            elif tr_discount is not None:
                self.stage_priors[stage] = round(
                    ETA_STAGE_PRIOR_SEC_PER_PAGE[stage] * tr_discount, 4
                )

        if self.is_retypeset:
            self.prior_source = "history" if learned_any_retypeset_stage else "default"
        else:
            self.prior_source = "history" if self.has_translation_history else "default"

    def set_plan(
        self,
        *,
        total_pages: int,
        include_translation: bool,
        output_mono: bool,
        output_dual: bool,
    ) -> None:
        self.plan_pages = max(0, total_pages)
        self.include_translation = bool(include_translation)
        self.output_mono = bool(output_mono)
        self.output_dual = bool(output_dual)

    def set_translation_estimate(self, units: float) -> None:
        self.translate_remaining_units = max(0.0, float(units))

    def begin_translation(self, *, total_units: float, remaining_units: float) -> None:
        self.translate_remaining_units = max(0.0, float(remaining_units))
        if self.plan_pages > 0:
            self.job.eta_calibration["units_per_page"] = round(
                float(total_units) / self.plan_pages, 1
            )

    def skip_translation(self) -> None:
        self.include_translation = False
        self.translate_remaining_units = 0.0

    def _record_phase_calibration(self, phase: str, now: float) -> None:
        if phase in _ETA_PER_PAGE_STAGES and self._phase_current >= 1:
            elapsed = max(0.0, now - self.phase_start_mono)
            self.job.eta_calibration[phase] = round(elapsed / self._phase_current, 3)

    def finalize(self) -> None:
        self._record_phase_calibration(self.current_phase, monotonic())

    def _spk(self) -> float:
        if self._w_units <= 0:
            return self.prior_spk
        return self._w_sec / self._w_units * 1000.0

    def _maybe_snap_to_measured(self) -> None:
        """Drop prior weight once post-warmup samples consistently diverge >=4x from prior."""
        if self._snapped_to_measured:
            return
        if len(self._post_warmup_samples) < ETA_SNAP_MIN_POST_SAMPLES:
            return
        if self.prior_spk <= 0.0:
            return
        post_rates = [
            (s_obs / (s_u / 1000.0), s_u)
            for s_obs, s_u in self._post_warmup_samples
            if s_obs > 0.0 and s_u > 0.0
        ]
        robust_spk = _robust_weighted_estimate(post_rates)
        if robust_spk is None or robust_spk <= 0.0:
            return
        ratio = robust_spk / self.prior_spk
        if ratio < ETA_SNAP_DIVERGENCE_RATIO and ratio > (1.0 / ETA_SNAP_DIVERGENCE_RATIO):
            return
        # Require at least 2 independent post-warmup samples to agree near robust_spk
        # and diverge >=4x from prior so one large-unit outlier cannot trigger a snap.
        agreeing = sum(
            1
            for rate, _ in post_rates
            if (robust_spk / 3.0) <= rate <= (robust_spk * 3.0)
            and (
                rate / self.prior_spk >= ETA_SNAP_DIVERGENCE_RATIO
                or self.prior_spk / rate >= ETA_SNAP_DIVERGENCE_RATIO
            )
        )
        if agreeing < 2:
            return
        w_sec = 0.0
        w_units = 0.0
        for s_obs, s_u in self._post_warmup_samples:
            w_sec = w_sec * ETA_SAMPLE_DECAY + s_obs
            w_units = w_units * ETA_SAMPLE_DECAY + s_u
        if w_units > 0.0:
            self._w_sec = w_sec
            self._w_units = w_units
            self._snapped_to_measured = True

    def _compute_eta(
        self, stage: str, current: int, total: int, now: float
    ) -> tuple[float, float, float, str] | None:
        pages = self.plan_pages or self.job.total_pages
        if pages <= 0:
            return None
        seq = _ETA_RETYPESET_SEQ if self.is_retypeset else _ETA_FULL_SEQ
        if stage not in seq:
            return None

        parts: list[tuple[float, float]] = []
        used_tr_history = False
        used_stage_history = False

        def _tr(units: float) -> tuple[float, float]:
            nonlocal used_tr_history
            if self.has_translation_history:
                used_tr_history = True
            sec = max(0.0, units) / 1000.0 * self._spk()
            if self.sampled_units >= ETA_MEASURED_MIN_UNITS:
                raw_u = ETA_TRANSLATION_INITIAL_U * math.sqrt(
                    ETA_MEASURED_MIN_UNITS / self.sampled_units
                )
                u_tr = min(
                    ETA_TRANSLATION_INITIAL_U,
                    max(ETA_TRANSLATION_MIN_U, raw_u),
                )
            else:
                u_tr = ETA_TRANSLATION_INITIAL_U
            return (sec, u_tr)

        current_per_page_measured = False
        if stage == "translating":
            if self.translate_remaining_units is not None:
                parts.append(_tr(self.translate_remaining_units))
        elif stage in _ETA_PER_PAGE_STAGES:
            t_pages = total if total > 0 else pages
            c = max(0, min(current, t_pages))
            p = self.stage_priors[stage]
            if c >= 1:
                elapsed = max(0.0, now - self.phase_start_mono)
                k = ETA_STAGE_PSEUDO_PAGES
                rate = (p * k + elapsed) / (k + c)
                u = ETA_STAGE_MEASURED_U
                current_per_page_measured = True
            else:
                rate = p
                u = ETA_STAGE_INITIAL_U
                if stage in self.learned_stages:
                    used_stage_history = True
            parts.append((max(0, t_pages - c) * rate, u))

        idx = seq.index(stage)
        for s in seq[idx + 1 :]:
            if s == "translating":
                if self.include_translation:
                    units = (
                        self.translate_remaining_units
                        if self.translate_remaining_units is not None
                        else pages * self.units_per_page
                    )
                    parts.append(_tr(units))
            elif s == "exporting":
                if self.output_dual:
                    if s in self.learned_stages:
                        used_stage_history = True
                    parts.append(
                        (pages * self.stage_priors[s], ETA_STAGE_INITIAL_U)
                    )
            elif s == "visual_verify":
                if self.output_mono:
                    if s in self.learned_stages:
                        used_stage_history = True
                    parts.append(
                        (pages * self.stage_priors[s], ETA_STAGE_INITIAL_U)
                    )
            else:
                if s in self.learned_stages:
                    used_stage_history = True
                parts.append(
                    (pages * self.stage_priors[s], ETA_STAGE_INITIAL_U)
                )

        point = sum(sec for sec, _ in parts)
        low = sum(sec * (1.0 - u) for sec, u in parts)
        high = sum(sec * (1.0 + u) for sec, u in parts)
        if self.sampled_units >= ETA_MEASURED_MIN_UNITS or current_per_page_measured:
            basis = "measured"
        elif self.is_retypeset:
            basis = "history" if used_stage_history else "prior"
        elif used_tr_history:
            basis = "history"
        else:
            basis = "prior"
        return (
            max(0.0, round(point, 1)),
            max(0.0, round(low, 1)),
            max(0.0, round(high, 1)),
            basis,
        )

    def update(
        self,
        stage_code: str,
        *,
        current: int = 0,
        total: int = 0,
        current_page: int | None = None,
        processed_pages: int | None = None,
        stage_detail: str | None = None,
        current_stage_text: str | None = None,
        remaining_translate_units: float | None = None,
        sample_units: float | None = None,
        sample_dt: float | None = None,
        force_save: bool = False,
    ) -> None:
        now = monotonic()
        if stage_code != self.current_phase:
            self._record_phase_calibration(self.current_phase, now)
            self.current_phase = stage_code
            self.phase_start_mono = now
        self._phase_current = max(0, current)
        self._phase_total = max(0, total)

        lo, hi = self.weights.get(stage_code, (0.0, 99.0))
        frac = (max(0, min(current, total)) / total) if total > 0 else 0.0
        pct = lo + (hi - lo) * frac
        pct = max(0.0, min(99.5, max(float(self.job.progress_percent or 0.0), round(pct, 1))))

        self.job.stage_code = stage_code
        self.job.progress_percent = pct
        self.job.substage_current = max(0, current)
        self.job.substage_total = max(0, total)
        if current_page is not None:
            self.job.current_page = max(0, current_page)
        if processed_pages is not None:
            self.job.processed_pages = max(0, processed_pages)
        if stage_detail is not None:
            self.job.stage_detail = stage_detail
        if current_stage_text is not None:
            self.job.current_stage = current_stage_text

        if remaining_translate_units is not None:
            self.translate_remaining_units = max(0.0, float(remaining_translate_units))

        if (
            sample_dt is not None
            and sample_dt > 0.01
            and sample_units is not None
            and sample_units > 0
        ):
            u = float(sample_units)
            expected = self._spk() * u / 1000.0
            down_lim = ETA_OUTLIER_DOWN_LIMIT if self.sample_count >= 3 else ETA_OUTLIER_EARLY_LIMIT
            up_lim = ETA_OUTLIER_UP_LIMIT if self.sample_count >= 3 else ETA_OUTLIER_EARLY_LIMIT
            obs = min(max(float(sample_dt), expected / down_lim), expected * up_lim)
            self._w_sec = self._w_sec * ETA_SAMPLE_DECAY + obs
            self._w_units = self._w_units * ETA_SAMPLE_DECAY + u
            self.measured_obs_sec += obs
            self.sampled_units += u
            self.sample_count += 1
            if self.sample_count == 1:
                self._warmup_obs_sec = obs
                self._warmup_units = u
            else:
                self._post_warmup_samples.append((obs, u))
                self._maybe_snap_to_measured()

            post_warmup_units = self.sampled_units - self._warmup_units
            post_warmup_obs = self.measured_obs_sec - self._warmup_obs_sec
            if (
                self.sample_count >= 3
                and post_warmup_obs > 0.0
                and (
                    post_warmup_units >= ETA_WARMUP_EXCLUDE_MIN_POST_UNITS
                    or self.sample_count >= 4
                )
            ):
                measured_spk = post_warmup_obs / post_warmup_units * 1000.0
            else:
                measured_spk = self.measured_obs_sec / self.sampled_units * 1000.0

            self.job.eta_calibration["sec_per_kunit"] = round(self._spk(), 3)
            self.job.eta_calibration["measured_sec_per_kunit"] = round(
                measured_spk, 3
            )
            self.job.eta_calibration["sampled_kunits"] = round(
                self.sampled_units / 1000.0, 3
            )

        r = self._compute_eta(stage_code, current, total, now)
        if r is None:
            self.job.estimated_remaining_seconds = None
            self.job.eta_low_seconds = None
            self.job.eta_high_seconds = None
            self.job.eta_basis = None
        else:
            point, low, high, basis = r
            self.job.estimated_remaining_seconds = point
            self.job.eta_low_seconds = low
            self.job.eta_high_seconds = high
            self.job.eta_basis = basis

        if force_save or (now - self.last_save_mono >= self.min_save_interval_s):
            self.job.updated_at = utc_now_iso()
            self.db.save_job(self.job)
            self.last_save_mono = now


class JobManager:
    def __init__(
        self,
        config: AppConfig | None = None,
        db: DatabaseRepository | None = None,
        pdf_adapter: PdfEngineAdapter | None = None,
        translation_adapter: TranslationAdapter | None = None,
        llama_server_manager: LlamaServerProcessManager | None = None,
    ) -> None:
        self.config = config or AppConfig()
        self.config.ensure_directories()
        self.db = db or DatabaseRepository(self.config.db_path)
        self.pdf_adapter = pdf_adapter or NativePreservingAdapter(self.config)
        self.default_translation_adapter = translation_adapter
        self.llama_server_manager = llama_server_manager
        self.model_registry = ModelRegistryManager(
            runtime_dir=self.config.runtime_dir,
            catalog_path=self.config.model_catalog_path,
            managed_models_dir=self.config.effective_models_dir,
        )
        self._cancel_flags: dict[str, threading.Event] = {}
        self._interrupt_flags: dict[str, threading.Event] = {}
        self._active_lock = threading.Lock()
        self._active_jobs: set[str] = set()
        # Single-process per-document exclusion map: document_id -> (op_name, job_id | None)
        self._active_doc_ops: dict[str, tuple[str, str | None]] = {}

    def is_job_active(self, job_id: str) -> bool:
        with self._active_lock:
            return job_id in self._active_jobs

    def has_any_active_job(self) -> bool:
        with self._active_lock:
            return bool(self._active_jobs)

    def has_active_document_operation(self, document_id: str) -> bool:
        with self._active_lock:
            return document_id in self._active_doc_ops

    def recover_orphaned_jobs(self) -> list[str]:
        """Park in-flight jobs left behind by a prior process exit into INTERRUPTED/CANCELED."""
        candidates = self.db.list_jobs(states=[s.value for s in _ORPHANABLE_JOB_STATES])
        recovered_ids: list[str] = []
        for job in candidates:
            with self._active_lock:
                if job.id in self._active_jobs or job.document_id in self._active_doc_ops:
                    continue
            prior = job.state
            if job.cancel_requested:
                job.transition_to(
                    JobState.CANCELED,
                    "ユーザーにより安全な区切りでキャンセルされました",
                )
                self.db.save_job(job)
                recovered_ids.append(job.id)
                continue

            job.recovered_from_state = prior.value
            job.error_message = RECOVERY_ERROR_MESSAGE
            if job.can_transition_to(JobState.INTERRUPTED):
                job.transition_to(JobState.INTERRUPTED, RECOVERY_STAGE_TEXT)
            else:
                # CREATED -> INTERRUPTED is intentionally omitted from VALID_JOB_TRANSITIONS
                # so normal execution paths cannot skip preflight; startup orphan recovery
                # is the sole intentional exception where a persisted CREATED job is parked.
                job.state = JobState.INTERRUPTED
                job.stage_code = "interrupted"
                job.current_stage = RECOVERY_STAGE_TEXT
                job.updated_at = utc_now_iso()
                job.estimated_remaining_seconds = None
                job.eta_low_seconds = None
                job.eta_high_seconds = None
                job.eta_basis = None
            self.db.save_job(job)
            recovered_ids.append(job.id)
        return recovered_ids

    def _reserve_document_operation(
        self,
        document_id: str,
        op_name: str,
        job_id: str | None = None,
        *,
        allow_self_active_noop: bool = False,
    ) -> bool:
        """Atomically check conflicts and reserve `(document_id, op_name, job_id)`.

        Returns True if acquired, False if `allow_self_active_noop` is True and this
        `job_id` itself is already running (same job in `_active_doc_ops` or `_active_jobs`).
        Policy: when `ex_job == job_id`, an active `retypeset_job` for the same job is
        intentionally treated as self-active no-op (HTTP 200 on resume) rather than 409.
        """
        with self._active_lock:
            existing = self._active_doc_ops.get(document_id)
            if existing is not None:
                ex_op, ex_job = existing
                if allow_self_active_noop and job_id is not None and ex_job == job_id:
                    return False
                detail = f" (job={ex_job})" if ex_job else ""
                raise RuntimeError(
                    f"JobConflict: Document '{document_id}' is busy running '{ex_op}'{detail}. Cannot start '{op_name}'."
                )
            if job_id is not None and job_id in self._active_jobs:
                if allow_self_active_noop:
                    return False
                raise RuntimeError(f"JobConflict: Job '{job_id}' is already running.")
            self._active_doc_ops[document_id] = (op_name, job_id)
            if job_id is not None:
                self._active_jobs.add(job_id)
            return True

    def _release_document_operation(
        self,
        document_id: str,
        op_name: str,
        job_id: str | None = None,
    ) -> None:
        with self._active_lock:
            if self._active_doc_ops.get(document_id) == (op_name, job_id):
                self._active_doc_ops.pop(document_id, None)
            if job_id is not None:
                self._active_jobs.discard(job_id)

    def _check_resume_preconditions(self, document_id: str, job_id: str) -> str:
        """Return 'idle' or 'self_active'; raise JobConflict if another op holds document_id.

        Policy: an active operation registered under the same `job_id` (including
        `retypeset_job`, not only `translation_job`) returns 'self_active' so resume
        stays an idempotent no-op (HTTP 200) rather than failing with 409 Conflict.
        """
        with self._active_lock:
            existing = self._active_doc_ops.get(document_id)
            if existing is not None:
                ex_op, ex_job = existing
                if ex_job == job_id:
                    return "self_active"
                detail = f" (job={ex_job})" if ex_job else ""
                raise RuntimeError(
                    f"JobConflict: Document '{document_id}' is busy running '{ex_op}'{detail}. Cannot start 'translation_job'."
                )
            if job_id in self._active_jobs:
                return "self_active"
            return "idle"

    @contextlib.contextmanager
    def acquire_document_operation(
        self,
        document_id: str,
        op_name: str,
        job_id: str | None = None,
    ) -> Iterator[None]:
        """Single-process mutual exclusion lock across document parsing, splits, edits, and jobs."""
        self._reserve_document_operation(
            document_id, op_name, job_id=job_id, allow_self_active_noop=False
        )
        try:
            yield
        finally:
            self._release_document_operation(document_id, op_name, job_id=job_id)

    def register_document(
        self,
        source_pdf_path: str | Path,
        original_filename: str | None = None,
    ) -> Document:
        """Copy uploaded PDF to a path-traversal-safe internal path while verifying original hash."""
        src = Path(source_pdf_path).resolve()
        orig_sha = compute_sha256(src)
        doc_id = f"doc-{uuid.uuid4().hex[:12]}"
        safe_dest = (self.config.runtime_dir / "uploads" / f"{doc_id}.pdf").resolve()
        safe_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, safe_dest)

        doc = inspect_pdf_preflight(
            pdf_path=safe_dest,
            original_filename=original_filename or src.name,
            document_id=doc_id,
            max_file_mb=self.config.max_upload_mb,
            max_pages=self.config.max_pages,
        )
        # Ensure original source file was not touched
        if not verify_original_unchanged(src, orig_sha):
            raise RuntimeError("Original source PDF hash changed during registration!")
        self.db.save_document(doc)
        return doc

    def _resolve_job_model_config(self, cfg: TranslationJobConfig) -> TranslationJobConfig:
        """Align job config with registered/catalog model metadata without forging identity."""
        catalog, reg = self.model_registry.get_registry_snapshot(auto_migrate=True, revalidate=True)
        resolved = cfg.model_copy(deep=True)
        active_reg = (
            next((m for m in reg.models if m.registration_id == reg.active_model_id), None)
            if reg.active_model_id
            else None
        )

        target_reg = None
        if resolved.model_id:
            if active_reg and active_reg.catalog_model_id == resolved.model_id:
                target_reg = active_reg
            else:
                target_reg = next(
                    (m for m in reg.models if m.catalog_model_id == resolved.model_id and m.is_usable),
                    None,
                )
        elif active_reg is not None:
            target_reg = active_reg

        if resolved.only_roundtrip_preservation or resolved.use_mock_translator:
            if target_reg is not None:
                resolved.model_id = resolved.model_id or target_reg.catalog_model_id
            return resolved

        if target_reg is not None:
            if not target_reg.is_usable:
                raise ModelValidationError(
                    target_reg.verification.validation_error
                    or f"選択中のモデル「{target_reg.display_name}」は検証エラーまたはファイル欠落のため使用できません。"
                )
            cat_m = catalog.get_model(target_reg.catalog_model_id)
            default_stems = {"plamo-3-translate-0.8b-Q4_K_M", "plamo-3-translate-2b-Q4_K_M"}
            if cat_m is not None:
                cat_stem = (
                    cat_m.filename[:-5] if cat_m.filename.lower().endswith(".gguf") else cat_m.filename
                )
                if not resolved.model_id or resolved.model_name in default_stems:
                    resolved.model_name = cat_stem
                resolved.model_id = cat_m.model_id
                resolved.quantization = cat_m.quantization
            else:
                resolved.model_id = target_reg.catalog_model_id
                resolved.quantization = target_reg.quantization
            resolved.model_sha256 = target_reg.measured_sha256
        elif resolved.model_id:
            cat_m = catalog.get_model(resolved.model_id)
            if cat_m is None:
                raise ModelValidationError(
                    f"指定されたモデルID '{resolved.model_id}' はモデルカタログに存在しません。"
                )
            cat_stem = (
                cat_m.filename[:-5] if cat_m.filename.lower().endswith(".gguf") else cat_m.filename
            )
            if resolved.model_name in {"plamo-3-translate-0.8b-Q4_K_M", "plamo-3-translate-2b-Q4_K_M"}:
                resolved.model_name = cat_stem
            resolved.quantization = cat_m.quantization
        return resolved

    def validate_real_model_preflight(self, cfg: TranslationJobConfig) -> None:
        """Preflight check ensuring active selected model matches any reachable llama-server."""
        if cfg.use_mock_translator or cfg.only_roundtrip_preservation:
            return
        if self.default_translation_adapter is not None:
            return
        catalog, reg = self.model_registry.get_registry_snapshot(auto_migrate=True, revalidate=True)
        active_reg = (
            next((m for m in reg.models if m.registration_id == reg.active_model_id), None)
            if reg.active_model_id
            else None
        )
        if active_reg is not None and not active_reg.is_usable:
            raise ModelValidationError(
                active_reg.verification.validation_error
                or f"選択中のモデル「{active_reg.display_name}」は無効またはファイル欠落のため開始できません。"
            )
        cat_m = catalog.get_model(cfg.model_id) if cfg.model_id else None
        alias_for_probe = cat_m.launch_settings.alias if cat_m else self.config.llama_model_alias
        try:
            probe = LlamaCppPlamoAdapter(
                config=self.config,
                model_alias=alias_for_probe,
                quantization=cfg.quantization,
                timeout_sec=2.0,
            )
            health = probe.check_health()
        except Exception:
            return
        if not isinstance(health, dict):
            return
        h_status = str(health.get("status", ""))
        if h_status in ("model_load_failed", "model_not_found", "blocked_external_host"):
            raise ModelValidationError(
                str(health.get("detail") or f"推論サーバモデル異常 ({h_status})")
            )
        if h_status == "connected" and active_reg is not None:
            if cfg.model_id and active_reg.catalog_model_id != cfg.model_id:
                raise RuntimeError(
                    f"ModelMismatchConflict: ジョブ構成モデル '{cfg.model_id}' と現在の選択中モデル '{active_reg.display_name}' が一致しません。"
                )
            match_res = self.model_registry.compare_with_running_server(health)
            if match_res.match_status in ("mismatch", "selected_model_invalid"):
                raise RuntimeError(f"ModelMismatchConflict: {match_res.message_ja}")

    def create_job(
        self,
        document_id: str,
        job_config: TranslationJobConfig | None = None,
    ) -> Job:
        doc = self.db.get_document(document_id)
        if not doc:
            raise KeyError(f"Document not found: {document_id}")
        cfg = self._resolve_job_model_config(job_config or TranslationJobConfig())
        pending_splits = [
            s
            for s in self.db.list_block_splits(document_id)
            if s.applied_status.startswith("pending_")
        ]
        if pending_splits:
            target_pages = (
                set(parse_page_range_spec(cfg.page_range_spec, doc.page_count))
                if doc.page_count > 0
                else None
            )
            relevant_pending = [
                s
                for s in pending_splits
                if target_pages is None or s.page_index in target_pages
            ]
            if relevant_pending and not cfg.allow_pending_splits:
                pages_label = ", ".join(
                    str(p + 1) for p in sorted({s.page_index for s in relevant_pending})
                )
                raise ValueError(
                    f"PendingSplitsConflict: 適用保留（pending）の分割設定が {len(relevant_pending)} 件残っています（対象ページ: {pages_label}）。再解析・分割設定の削除または再ドラッグで解消するか、保留設定を除いて続行を許可（allow_pending_splits=True）してください。"
                )
        job = Job(
            id=f"job-{uuid.uuid4().hex[:12]}",
            document_id=document_id,
            state=JobState.CREATED,
            current_stage="created",
            config=cfg,
            original_sha256=doc.sha256_hash,
            is_mock_run=cfg.use_mock_translator,
        )
        self.db.save_job(job)
        self._cancel_flags[job.id] = threading.Event()
        self._interrupt_flags[job.id] = threading.Event()
        return job

    def request_cancel(self, job_id: str) -> Job | None:
        if job_id not in self._cancel_flags:
            self._cancel_flags[job_id] = threading.Event()
        self._cancel_flags[job_id].set()

        job = self.db.get_job(job_id)
        if not job:
            return None
        job.cancel_requested = True
        if not self.is_job_active(job_id):
            if job.state != JobState.CANCELED and job.can_transition_to(JobState.CANCELED):
                job.transition_to(JobState.CANCELED, "ユーザーにより安全な区切りでキャンセルされました")
        self.db.save_job(job)
        return job

    def request_simulate_interrupt(self, job_id: str) -> None:
        if job_id not in self._interrupt_flags:
            self._interrupt_flags[job_id] = threading.Event()
        self._interrupt_flags[job_id].set()

    def _check_cancel_or_interrupt(self, job: Job) -> bool:
        if self._cancel_flags.get(job.id) and self._cancel_flags[job.id].is_set():
            job.cancel_requested = True
            if job.state != JobState.CANCELED:
                job.transition_to(JobState.CANCELED, "ユーザーにより安全な区切りでキャンセルされました")
            self.db.save_job(job)
            return True
        if self._interrupt_flags.get(job.id) and self._interrupt_flags[job.id].is_set():
            job.transition_to(JobState.INTERRUPTED, "中断されました（再開可能）")
            self.db.save_job(job)
            return True
        return False

    @staticmethod
    def _inline_spans_signature(
        spans: list[InlineMathSpan],
    ) -> tuple[
        tuple[
            str,
            str,
            str,
            bool,
            bool,
            tuple[int, ...] | None,
            str | None,
            tuple[tuple[int, int, str, int], ...],
        ],
        ...,
    ]:
        return tuple(
            (
                s.context_text,
                s.target_text,
                s.role,
                s.overbar,
                s.ambiguous,
                tuple(s.mask_occurrence_indices)
                if s.mask_occurrence_indices is not None
                else None,
                s.unrepresentable_reason,
                tuple(
                    (sr.start, sr.end, sr.role, sr.level)
                    for sr in s.sub_runs
                ),
            )
            for s in spans
        )

    def _merge_existing_block_state(
        self,
        parsed_blocks: list[Block],
        existing_blocks: list[Block],
        manual_regions: list[ProtectionRegion],
        cfg: TranslationJobConfig,
        reset_user_overrides: bool = False,
        target_block_ids: set[str] | None = None,
    ) -> set[str]:
        """Reconcile freshly extracted `parsed_blocks` with previous DB `existing_blocks`.

        Freshly recomputed `masked_source_text`, `protected_items`, and `inline_math_spans`
        are NEVER overwritten with stale historical values. Existing translations and manual
        edits are inherited strictly when source text, split role/spec, and inline masks
        remain identical. Returns block IDs whose persisted manual edits must be cleared.
        """
        clear_manual_ids: set[str] = set()
        if not existing_blocks:
            for pb in parsed_blocks:
                if pb.split_spec_id is not None and pb.status != BlockStatus.PROTECTED_SKIP:
                    pb.needs_retranslation = True
            return clear_manual_ids

        old_by_id = {b.id: b for b in existing_blocks}
        old_by_page: dict[int, list[Block]] = {}
        for b in existing_blocks:
            old_by_page.setdefault(b.page_index, []).append(b)
        manual_by_page: dict[int, list[ProtectionRegion]] = {}
        for r in manual_regions:
            manual_by_page.setdefault(r.page_index, []).append(r)

        for pb in parsed_blocks:
            old_b = old_by_id.get(pb.id)
            if old_b is not None:
                # Guard against accidental ID collision across unrelated units
                if (
                    bbox_iou(pb.bbox, old_b.bbox) < 0.25
                    or pb.split_spec_id != old_b.split_spec_id
                    or pb.split_role != old_b.split_role
                ):
                    old_b = None
            if old_b is None:
                candidates = old_by_page.get(pb.page_index, [])
                best_cand = None
                best_iou = 0.0
                for cand in candidates:
                    if (
                        cand.split_spec_id != pb.split_spec_id
                        or cand.split_role != pb.split_role
                        or cand.source_text_hash != pb.source_text_hash
                    ):
                        continue
                    iou = bbox_iou(pb.bbox, cand.bbox)
                    if iou > best_iou:
                        best_iou = iou
                        best_cand = cand
                if best_cand is not None and best_iou >= 0.80:
                    old_b = best_cand

            if old_b is None:
                if pb.split_spec_id is not None and pb.status != BlockStatus.PROTECTED_SKIP:
                    pb.needs_retranslation = True
                continue

            same_split_unit = (
                pb.split_spec_id == old_b.split_spec_id
                and pb.split_role == old_b.split_role
                and pb.source_text == old_b.source_text
                and pb.source_text_hash == old_b.source_text_hash
            )
            same_mask_unit = (
                same_split_unit
                and (pb.masked_source_text or "") == (old_b.masked_source_text or "")
                and self._inline_spans_signature(pb.inline_math_spans)
                == self._inline_spans_signature(old_b.inline_math_spans)
            )
            bbox_moved = any(
                abs(float(a) - float(c)) > 0.5 for a, c in zip(pb.bbox, old_b.bbox)
            )

            if pb.split_role == "formula":
                pb.user_protection_override = None
            elif (
                not reset_user_overrides
                and same_split_unit
                and old_b.user_protection_override in ("force_translate", "force_protect")
            ):
                pb.user_protection_override = old_b.user_protection_override
                if isinstance(self.pdf_adapter, NativePreservingAdapter):
                    self.pdf_adapter._apply_protection_and_masking(
                        pb, manual_by_page.get(pb.page_index, []), cfg
                    )

            if not same_mask_unit:
                clear_manual_ids.add(pb.id)
                pb.translation_text = None
                pb.translation_is_mock = False
                pb.manual_translation_text = None
                pb.manual_validation_errors = []
                pb.manual_validation_warnings = []
                pb.fitted_font_size_pt = None
                if pb.status != BlockStatus.PROTECTED_SKIP:
                    pb.needs_retranslation = True
                    pb.translation_provenance = "none"
                continue

            pb.edit_revision = old_b.edit_revision
            pb.manual_validation_errors = list(old_b.manual_validation_errors)
            pb.manual_validation_warnings = list(old_b.manual_validation_warnings)
            pb.translation_text = old_b.translation_text
            pb.translation_is_mock = old_b.translation_is_mock
            pb.manual_translation_text = old_b.manual_translation_text

            if not bbox_moved:
                pb.fitted_font_size_pt = old_b.fitted_font_size_pt
                pb.warnings = list(old_b.warnings)
            else:
                pb.fitted_font_size_pt = None
                pb.warnings = [
                    w
                    for w in old_b.warnings
                    if "TYPESET" not in w and "OVERLAP" not in w and "GLYPH" not in w
                ]

            if pb.status != BlockStatus.PROTECTED_SKIP:
                if (
                    target_block_ids is None or pb.id not in target_block_ids
                ) and old_b.status in (
                    BlockStatus.TRANSLATED,
                    BlockStatus.MANUALLY_EDITED,
                    BlockStatus.FALLBACK_ORIGINAL,
                ):
                    pb.status = old_b.status
                    pb.needs_retranslation = old_b.needs_retranslation
                    pb.translation_provenance = (
                        "manual_edit"
                        if old_b.status == BlockStatus.MANUALLY_EDITED
                        else (
                            "fallback_original"
                            if old_b.status == BlockStatus.FALLBACK_ORIGINAL
                            else (
                                old_b.translation_provenance
                                if old_b.translation_provenance != "none"
                                else "reused_block"
                            )
                        )
                    )
                elif target_block_ids is not None and pb.id in target_block_ids:
                    pb.status = BlockStatus.PENDING
                    pb.needs_retranslation = True
                    pb.translation_provenance = "none"
                elif old_b.manual_translation_text is not None:
                    pb.status = BlockStatus.MANUALLY_EDITED
                    pb.needs_retranslation = old_b.needs_retranslation
                    pb.translation_provenance = "manual_edit"
                elif old_b.translation_text is not None:
                    pb.status = BlockStatus.TRANSLATED
                    pb.needs_retranslation = old_b.needs_retranslation
                    pb.translation_provenance = (
                        old_b.translation_provenance
                        if old_b.translation_provenance != "none"
                        else "reused_block"
                    )

        return clear_manual_ids

    def _parse_document_blocks_unlocked(
        self,
        document_id: str,
        job_config: TranslationJobConfig | None = None,
        reset_user_overrides: bool = False,
        bump_parse_revision: bool = False,
    ) -> list[Block]:
        """Parse and extract blocks (caller must hold `acquire_document_operation`)."""
        doc = self.db.get_document(document_id)
        if not doc:
            raise KeyError(f"Document not found: {document_id}")
        if (
            doc.is_corrupted
            or doc.is_encrypted
            or doc.is_scanned_pdf
            or doc.extractable_Sync_status != "ok"
        ):
            return []
        cfg = job_config or TranslationJobConfig()
        page_indices = parse_page_range_spec(cfg.page_range_spec, doc.page_count)
        manual_regions = self.db.list_protection_regions(doc.id)
        split_specs = self.db.list_block_splits(doc.id)
        existing_blocks = self.db.list_blocks(doc.id)
        updated_splits: list[BlockSplitSpec] = []
        parsed_blocks = self.pdf_adapter.parse_and_extract_blocks(
            document=doc,
            page_indices=page_indices,
            manual_regions=manual_regions,
            job_config=cfg,
            split_specs=split_specs,
            updated_split_specs_out=updated_splits,
        )
        clear_ids = self._merge_existing_block_state(
            parsed_blocks=parsed_blocks,
            existing_blocks=existing_blocks,
            manual_regions=manual_regions,
            cfg=cfg,
            reset_user_overrides=reset_user_overrides,
        )
        if updated_splits:
            self.db.update_block_split_statuses(doc.id, updated_splits)
        self.db.save_blocks(
            doc.id,
            parsed_blocks,
            replace_all_for_pages=True,
            replace_page_indices=set(page_indices),
            allow_clear_manual_translation=True,
            clear_manual_translation_ids=clear_ids,
        )
        if bump_parse_revision and existing_blocks:
            self.db.increment_parse_revision(doc.id)
        return parsed_blocks

    def parse_document_blocks(
        self,
        document_id: str,
        job_config: TranslationJobConfig | None = None,
        reset_user_overrides: bool = False,
    ) -> list[Block]:
        """Parse and extract blocks for Screen 2 pre-translation protection region editing."""
        with self.acquire_document_operation(document_id, "parse_document"):
            return self._parse_document_blocks_unlocked(
                document_id=document_id,
                job_config=job_config,
                reset_user_overrides=reset_user_overrides,
                bump_parse_revision=False,
            )

    def update_block_protection(
        self,
        document_id: str,
        block_id: str,
        user_protection_override: str | None,
        job_config: TranslationJobConfig | None = None,
    ) -> Block:
        """Explicitly set or clear a user block-level protection override ('force_translate' | 'force_protect' | None)."""
        if user_protection_override not in ("force_translate", "force_protect", None):
            raise ValueError(
                f"Invalid user_protection_override: {user_protection_override}. Expected 'force_translate', 'force_protect', or None."
            )
        with self.acquire_document_operation(document_id, "update_block_protection"):
            doc = self.db.get_document(document_id)
            if not doc:
                raise KeyError(f"Document not found: {document_id}")
            blocks = self.db.list_blocks(document_id)
            target = next((b for b in blocks if b.id == block_id), None)
            if not target:
                raise KeyError(f"Block not found: {block_id}")

            if target.split_role == "formula":
                raise ValueError(
                    "分割により原文保護された数式ブロック（split_role='formula'）は単体で翻訳対象へ変更できません。翻訳対象に戻す場合は該当の分割設定を削除してください。"
                )

            cfg = job_config or TranslationJobConfig()
            manual_regions = self.db.list_protection_regions(
                document_id, page_index=target.page_index
            )
            saved_trans = target.translation_text
            saved_manual = target.manual_translation_text

            target.user_protection_override = user_protection_override
            if isinstance(self.pdf_adapter, NativePreservingAdapter):
                sibling_formula_bbox = None
                if target.split_spec_id and target.split_role in ("top", "bottom"):
                    split_spec = self.db.get_block_split(document_id, target.split_spec_id)
                    if split_spec is not None:
                        sibling_formula_bbox = split_spec.snapped_bbox
                self.pdf_adapter._apply_protection_and_masking(
                    target,
                    manual_regions,
                    cfg,
                    sibling_formula_bbox=sibling_formula_bbox,
                )

            target.translation_text = saved_trans
            target.manual_translation_text = saved_manual
            if target.status != BlockStatus.PROTECTED_SKIP:
                if saved_manual is not None:
                    target.status = BlockStatus.MANUALLY_EDITED
                    target.translation_provenance = "manual_edit"
                elif saved_trans is not None:
                    target.status = BlockStatus.TRANSLATED
                else:
                    target.status = BlockStatus.PENDING
                    target.translation_provenance = "none"

            self.db.save_blocks(document_id, [target])
            self.db.increment_protection_revision(document_id)
            return target

    def reapply_auto_protection(
        self,
        document_id: str,
        reset_user_overrides: bool = True,
        clear_manual_regions: bool = False,
        job_config: TranslationJobConfig | None = None,
    ) -> dict[str, Any]:
        """Re-apply initial academic non-translation auto-detection to an existing document
        without modifying already finalized job artifacts.
        """
        with self.acquire_document_operation(document_id, "reapply_auto_protection"):
            doc = self.db.get_document(document_id)
            if not doc:
                raise KeyError(f"Document not found: {document_id}")
            cleared_regions = 0
            if clear_manual_regions:
                cleared_regions = self.db.clear_protection_regions_for_document(document_id)
            updated_blocks = self._parse_document_blocks_unlocked(
                document_id=document_id,
                job_config=job_config,
                reset_user_overrides=reset_user_overrides,
                bump_parse_revision=True,
            )
            new_rev = self.db.increment_protection_revision(document_id)
            doc_after = self.db.get_document(document_id) or doc
            auto_protected = [
                b
                for b in updated_blocks
                if b.status == BlockStatus.PROTECTED_SKIP and b.protection_source == "auto"
            ]
            manual_protected = [
                b
                for b in updated_blocks
                if b.status == BlockStatus.PROTECTED_SKIP and b.protection_source == "manual"
            ]
            translatable = [b for b in updated_blocks if b.status != BlockStatus.PROTECTED_SKIP]
            category_counts: dict[str, int] = {}
            for b in auto_protected:
                category_counts[b.semantic_category] = category_counts.get(b.semantic_category, 0) + 1
            return {
                "document": doc_after,
                "blocks": updated_blocks,
                "protection_revision": new_rev,
                "cleared_manual_regions": cleared_regions,
                "auto_protected_count": len(auto_protected),
                "manual_protected_count": len(manual_protected),
                "translatable_count": len(translatable),
                "auto_protected_by_category": category_counts,
            }

    def add_protection_region(
        self,
        document_id: str,
        *,
        page_index: int,
        bbox: list[float],
        mode: ProtectionMode,
        note: str | None = None,
    ) -> ProtectionRegion:
        with self.acquire_document_operation(document_id, "add_protection_region"):
            doc = self.db.get_document(document_id)
            if not doc:
                raise KeyError(f"Document not found: {document_id}")
            if page_index < 0 or page_index >= max(1, doc.page_count):
                raise ValueError("page_index out of bounds")
            region = ProtectionRegion(
                id=f"reg-{uuid.uuid4().hex[:10]}",
                document_id=document_id,
                page_index=page_index,
                bbox=bbox,
                mode=mode,
                source="manual",
                note=note,
            )
            self.db.save_protection_region(region)
            return region

    def remove_protection_region(self, document_id: str, region_id: str) -> bool:
        with self.acquire_document_operation(document_id, "remove_protection_region"):
            doc = self.db.get_document(document_id)
            if not doc:
                raise KeyError(f"Document not found: {document_id}")
            return self.db.delete_protection_region(document_id, region_id)

    def manual_edit_block(
        self,
        document_id: str,
        block_id: str,
        manual_text: str | None,
        expected_edit_revision: int | None = None,
    ) -> Block:
        with self.acquire_document_operation(document_id, "manual_edit_block"):
            return self.db.update_block_manual_translation(
                document_id,
                block_id,
                manual_text,
                expected_edit_revision=expected_edit_revision,
            )

    def preview_block_split(
        self,
        document_id: str,
        page_index: int,
        requested_bbox: list[float],
        include_equation_number: bool = True,
    ) -> BlockSplitPreviewResult:
        """Preview drag-selection block splitting directly from immutable source PDF."""
        doc = self.db.get_document(document_id)
        if not doc:
            raise KeyError(f"Document not found: {document_id}")
        if page_index < 0 or page_index >= max(1, doc.page_count):
            raise ValueError(f"page_index {page_index} out of bounds")
        if len(requested_bbox) != 4:
            raise ValueError("bbox must have 4 elements [x0, y0, x1, y1]")
        existing_splits = self.db.list_block_splits(doc.id, page_index=page_index)
        existing_blocks = self.db.list_blocks(doc.id, page_index=page_index)
        manual_regions = self.db.list_protection_regions(doc.id, page_index=page_index)
        manual_edit_ids = {
            b.id
            for b in existing_blocks
            if b.manual_translation_text is not None or b.status == BlockStatus.MANUALLY_EDITED
        }
        if not isinstance(self.pdf_adapter, NativePreservingAdapter):
            raise RuntimeError("Active PDF adapter does not support drag-split preview")
        preview = self.pdf_adapter.preview_block_split(
            document=doc,
            page_index=page_index,
            drag_bbox=requested_bbox,
            existing_splits=existing_splits,
            include_equation_number=include_equation_number,
            manual_edit_block_ids=manual_edit_ids,
            manual_regions=manual_regions,
        )
        preview.protection_revision = doc.protection_revision
        preview.parse_revision = doc.parse_revision
        preview.has_active_job = self.has_active_document_operation(doc.id)
        return preview

    def create_block_split(
        self,
        document_id: str,
        *,
        page_index: int,
        requested_bbox: list[float],
        include_equation_number: bool = True,
        note: str | None = None,
        expected_protection_revision: int | None = None,
        expected_parse_revision: int | None = None,
        expected_parent_signature: str | None = None,
        job_config: TranslationJobConfig | None = None,
        fail_stage_for_test: str | None = None,
    ) -> dict[str, Any]:
        """Server-recomputed atomic confirmation of a drag-split specification."""
        with self.acquire_document_operation(document_id, "create_block_split"):
            doc = self.db.get_document(document_id)
            if not doc:
                raise KeyError(f"Document not found: {document_id}")
            if (
                expected_protection_revision is not None
                and doc.protection_revision != expected_protection_revision
            ):
                raise ValueError(
                    f"RevisionConflict: protection_revision expected={expected_protection_revision}, actual={doc.protection_revision}"
                )
            if (
                expected_parse_revision is not None
                and doc.parse_revision != expected_parse_revision
            ):
                raise ValueError(
                    f"RevisionConflict: parse_revision expected={expected_parse_revision}, actual={doc.parse_revision}"
                )

            existing_splits = self.db.list_block_splits(doc.id, page_index=page_index)
            existing_page_blocks = self.db.list_blocks(doc.id, page_index=page_index)
            manual_regions = self.db.list_protection_regions(doc.id, page_index=page_index)
            manual_edit_ids = {
                b.id
                for b in existing_page_blocks
                if b.manual_translation_text is not None or b.status == BlockStatus.MANUALLY_EDITED
            }
            if not isinstance(self.pdf_adapter, NativePreservingAdapter):
                raise RuntimeError("Active PDF adapter does not support drag-split creation")

            preview = self.pdf_adapter.preview_block_split(
                document=doc,
                page_index=page_index,
                drag_bbox=requested_bbox,
                existing_splits=existing_splits,
                include_equation_number=include_equation_number,
                manual_edit_block_ids=manual_edit_ids,
                manual_regions=manual_regions,
            )
            if not preview.valid:
                raise ValueError(
                    f"InvalidSplitSelection:{preview.rejection_code}:{preview.rejection_reason}"
                )
            if (
                expected_parent_signature is not None
                and preview.parent_signature != expected_parent_signature
            ):
                raise ValueError(
                    "RevisionConflict: 親ブロックの構成または解析状態が変化したため、再度プレビューしてから確定してください。"
                )

            parent_blk_existing = next(
                (b for b in existing_page_blocks if b.id == preview.parent_block_id), None
            )
            parent_preview_text = (
                (parent_blk_existing.source_text[:120] if parent_blk_existing else "")
                or (preview.parent_block_id or "")
            )
            spec = BlockSplitSpec(
                id=f"split-{uuid.uuid4().hex[:10]}",
                document_id=doc.id,
                page_index=page_index,
                requested_bbox=preview.requested_bbox,
                snapped_bbox=preview.snapped_bbox or preview.requested_bbox,
                parent_block_id=preview.parent_block_id,
                parent_bbox=preview.parent_bbox or preview.requested_bbox,
                parent_source_hash=preview.parent_source_hash or "",
                parent_source_preview=parent_preview_text,
                include_equation_number=include_equation_number,
                applied_status="applied",
                status_reason=None,
                note=note,
            )

            cfg = job_config or TranslationJobConfig()
            all_page_splits = existing_splits + [spec]
            updated_splits: list[BlockSplitSpec] = []
            new_page_blocks = self.pdf_adapter.parse_and_extract_blocks(
                document=doc,
                page_indices=[page_index],
                manual_regions=manual_regions,
                job_config=cfg,
                split_specs=all_page_splits,
                updated_split_specs_out=updated_splits,
            )
            spec_status = next((u for u in updated_splits if u.id == spec.id), spec)
            if spec_status.applied_status != "applied":
                raise ValueError(
                    f"InvalidSplitSelection:SPLIT_NOT_APPLIED:{spec_status.status_reason or '分割適用に失敗しました。'}"
                )

            clear_ids = self._merge_existing_block_state(
                parsed_blocks=new_page_blocks,
                existing_blocks=existing_page_blocks,
                manual_regions=manual_regions,
                cfg=cfg,
                reset_user_overrides=False,
            )
            # Re-attach continuations over full document view while only saving touched page
            other_blocks = [
                b for b in self.db.list_blocks(doc.id) if b.page_index != page_index
            ]
            attach_continuation_candidates(other_blocks + new_page_blocks)

            invalidated_ids = set(clear_ids) | set(preview.affected_manual_block_ids)
            if preview.parent_block_id:
                invalidated_ids.add(preview.parent_block_id)

            updated_doc = self.db.commit_split_transaction(
                document_id=doc.id,
                blocks_to_save=new_page_blocks,
                replace_page_indices={page_index},
                clear_manual_translation_ids=clear_ids,
                allow_clear_manual_translation=True,
                upsert_splits=updated_splits or [spec_status],
                expected_protection_revision=doc.protection_revision,
                expected_parse_revision=doc.parse_revision,
                bump_protection_revision=True,
                bump_parse_revision=True,
                stale_reason="block_split_added",
                invalidated_block_ids=invalidated_ids,
                fail_stage_for_test=fail_stage_for_test,
            )
            return {
                "split": spec_status,
                "preview": preview,
                "document": updated_doc,
                "blocks": self.db.list_blocks(doc.id),
                "splits": self.db.list_block_splits(doc.id),
            }

    def delete_block_split(
        self,
        document_id: str,
        split_id: str,
        *,
        job_config: TranslationJobConfig | None = None,
        fail_stage_for_test: str | None = None,
    ) -> dict[str, Any]:
        """Remove a single BlockSplitSpec, restore raw parent block cleanly, and preserve other regions/blocks."""
        with self.acquire_document_operation(document_id, "delete_block_split"):
            doc = self.db.get_document(document_id)
            if not doc:
                raise KeyError(f"Document not found: {document_id}")
            spec = self.db.get_block_split(document_id, split_id)
            if not spec:
                raise KeyError(f"BlockSplitSpec not found: {split_id}")

            page_index = spec.page_index
            remaining_page_splits = [
                s
                for s in self.db.list_block_splits(doc.id, page_index=page_index)
                if s.id != split_id
            ]
            existing_page_blocks = self.db.list_blocks(doc.id, page_index=page_index)
            cfg = job_config or TranslationJobConfig()
            manual_regions = self.db.list_protection_regions(doc.id, page_index=page_index)
            updated_splits: list[BlockSplitSpec] = []
            new_page_blocks = self.pdf_adapter.parse_and_extract_blocks(
                document=doc,
                page_indices=[page_index],
                manual_regions=manual_regions,
                job_config=cfg,
                split_specs=remaining_page_splits,
                updated_split_specs_out=updated_splits,
            )
            clear_ids = self._merge_existing_block_state(
                parsed_blocks=new_page_blocks,
                existing_blocks=existing_page_blocks,
                manual_regions=manual_regions,
                cfg=cfg,
                reset_user_overrides=False,
            )
            # Mark newly restored parent block as needing translation if previously split
            for nb in new_page_blocks:
                if (
                    spec.parent_block_id
                    and nb.id == spec.parent_block_id
                    and nb.status != BlockStatus.PROTECTED_SKIP
                ):
                    nb.needs_retranslation = True

            other_blocks = [
                b for b in self.db.list_blocks(doc.id) if b.page_index != page_index
            ]
            attach_continuation_candidates(other_blocks + new_page_blocks)

            removed_child_ids = {
                b.id for b in existing_page_blocks if b.split_spec_id == split_id
            }
            updated_doc = self.db.commit_split_transaction(
                document_id=doc.id,
                blocks_to_save=new_page_blocks,
                replace_page_indices={page_index},
                clear_manual_translation_ids=clear_ids,
                allow_clear_manual_translation=True,
                upsert_splits=updated_splits,
                delete_split_id=split_id,
                expected_protection_revision=doc.protection_revision,
                expected_parse_revision=doc.parse_revision,
                bump_protection_revision=True,
                bump_parse_revision=True,
                stale_reason="block_split_deleted",
                invalidated_block_ids=set(clear_ids) | removed_child_ids,
                fail_stage_for_test=fail_stage_for_test,
            )
            return {
                "deleted": True,
                "document": updated_doc,
                "blocks": self.db.list_blocks(doc.id),
                "splits": self.db.list_block_splits(doc.id),
            }

    def _resolve_current_compute_mode(self, job: Job) -> str | None:
        if job.config.use_mock_translator or job.is_mock_run:
            return None
        if self.default_translation_adapter is not None and getattr(
            self.default_translation_adapter, "is_mock", False
        ):
            return None
        mgr = self.llama_server_manager
        if mgr is None:
            mgr = LlamaServerProcessManager(
                config=self.config,
                registry=self.model_registry,
            )
        try:
            return mgr.detect_compute_mode()
        except Exception:
            return None

    def _resolve_translator(self, cfg: TranslationJobConfig) -> TranslationAdapter:
        if self.default_translation_adapter is not None:
            return self.default_translation_adapter
        if cfg.use_mock_translator:
            return MockPlamoAdapter(model_name=cfg.model_name, quantization=cfg.quantization)
        cat_m = None
        if cfg.model_id:
            try:
                cat_m = self.model_registry.get_catalog().get_model(cfg.model_id)
            except Exception:
                cat_m = None
        preferred_alias = (
            cat_m.launch_settings.alias
            if cat_m is not None
            else (self.config.llama_model_alias or cfg.model_name)
        )
        adapter = LlamaCppPlamoAdapter(
            config=self.config,
            model_alias=preferred_alias,
            quantization=cfg.quantization,
            prompt_version=cat_m.prompt_version if cat_m else None,
            stop_tokens=cat_m.stop_tokens if cat_m else None,
            timeout_sec=self.config.inference_timeout_sec,
        )
        return adapter

    @staticmethod
    def _compute_layout_regression_report(
        *,
        doc: Document,
        blocks: list[Block],
        page_indices: list[int],
        mono_pdf_path: Path | None,
        dual_pdf_path: Path | None,
        progress_callback: Callable[[int, int, int], None] | None = None,
    ) -> dict[str, Any] | None:
        if not Path(doc.safe_storage_path).exists():
            return None
        report = evaluate_document_layout_regression(
            original_pdf_path=doc.safe_storage_path,
            blocks=blocks,
            page_indices=page_indices,
            mono_pdf_path=mono_pdf_path,
            dual_pdf_path=dual_pdf_path,
            document_id=doc.id,
            original_filename=doc.original_filename,
            progress_callback=progress_callback,
        )
        return report.model_dump()

    def run_job(
        self,
        job_id: str,
        resume: bool = False,
        target_block_ids: set[str] | None = None,
    ) -> Job:
        """Execute or resume a job through all 13 stages under per-document exclusion."""
        job = self.db.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")
        is_plain_resume = resume and target_block_ids is None
        if is_plain_resume and job.state in _COMPLETED_JOB_STATES:
            return job
        acquired = self._reserve_document_operation(
            job.document_id,
            "translation_job",
            job_id=job_id,
            allow_self_active_noop=is_plain_resume,
        )
        if not acquired:
            return self.db.get_job(job_id) or job
        try:
            return self._run_reserved_job(
                job_id=job_id,
                resume=resume,
                target_block_ids=target_block_ids,
            )
        finally:
            self._release_document_operation(
                job.document_id, "translation_job", job_id=job_id
            )

    def resume_job(
        self,
        job_id: str,
        *,
        background: bool = False,
        validate_preflight: bool = False,
    ) -> Job:
        """Idempotently resume a job, returning current job as no-op if completed or already active.

        If the same `job_id` is actively running (either `translation_job` or `retypeset_job`),
        this intentionally returns the current job as a no-op (HTTP 200).
        """
        job = self.db.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")
        if job.state in _COMPLETED_JOB_STATES:
            return job
        if self._check_resume_preconditions(job.document_id, job_id) == "self_active":
            return self.db.get_job(job_id) or job
        if validate_preflight:
            self.validate_real_model_preflight(job.config)

        if not background:
            return self.run_job(job_id, resume=True)

        latest = self.db.get_job(job_id)
        if not latest:
            raise KeyError(f"Job not found: {job_id}")
        if latest.state in _COMPLETED_JOB_STATES:
            return latest

        acquired = self._reserve_document_operation(
            latest.document_id,
            "translation_job",
            job_id=job_id,
            allow_self_active_noop=True,
        )
        if not acquired:
            return self.db.get_job(job_id) or latest

        def _worker() -> None:
            try:
                self._run_reserved_job(job_id=job_id, resume=True)
            finally:
                self._release_document_operation(
                    latest.document_id, "translation_job", job_id=job_id
                )

        try:
            Thread(target=_worker, daemon=True).start()
        except BaseException:
            self._release_document_operation(
                latest.document_id, "translation_job", job_id=job_id
            )
            raise
        return self.db.get_job(job_id) or latest

    def _run_reserved_job(
        self,
        job_id: str,
        resume: bool = False,
        target_block_ids: set[str] | None = None,
    ) -> Job:
        if resume and target_block_ids is None:
            fresh_job = self.db.get_job(job_id)
            if not fresh_job:
                raise KeyError(f"Job not found: {job_id}")
            if fresh_job.state in _COMPLETED_JOB_STATES:
                return fresh_job
        return self._run_job_unlocked(
            job_id=job_id,
            resume=resume,
            target_block_ids=target_block_ids,
        )

    def _run_job_unlocked(
        self,
        job_id: str,
        resume: bool = False,
        target_block_ids: set[str] | None = None,
    ) -> Job:
        try:
            job = self.db.get_job(job_id)
            if not job:
                raise KeyError(f"Job not found: {job_id}")
            doc = self.db.get_document(job.document_id)
            if not doc:
                raise KeyError(f"Document not found: {job.document_id}")

            if resume:
                if job.state == JobState.INTERRUPTED and job.recovered_from_state:
                    try:
                        prior = JobState(job.recovered_from_state)
                    except ValueError:
                        prior = None
                    if prior in _ORPHANABLE_JOB_STATES:
                        # Restore frozen pipeline state so state-specific resume paths remain intact.
                        job.state = prior
                        job.stage_code = prior.value
                    if job.error_message == RECOVERY_ERROR_MESSAGE:
                        job.error_message = None
                job.recovered_from_state = None
                job.eta_calibration["was_resumed"] = 1
                job.cancel_requested = False
                if job.id in self._cancel_flags:
                    self._cancel_flags[job.id].clear()
                if job.id in self._interrupt_flags:
                    self._interrupt_flags[job.id].clear()
            elif job.cancel_requested or (
                self._cancel_flags.get(job.id) and self._cancel_flags[job.id].is_set()
            ):
                if job.state != JobState.CANCELED and job.can_transition_to(JobState.CANCELED):
                    job.transition_to(
                        JobState.CANCELED, "ユーザーにより安全な区切りでキャンセルされました"
                    )
                job.cancel_requested = True
                self.db.save_job(job)
                return job

            if not job.started_at:
                job.started_at = utc_now_iso()
            tracker = _JobProgressTracker(
                self.db,
                job,
                is_retypeset=False,
                compute_mode=self._resolve_current_compute_mode(job),
            )

            # Stage 1 - 3: Preflight verification
            if job.state == JobState.CREATED or (
                job.state in (JobState.INTERRUPTED, JobState.CANCELED, JobState.FAILED)
                and (not resume or job.config.only_roundtrip_preservation)
            ):
                job.transition_to(JobState.PREFLIGHT, "Stage 1-3: ファイル・ページ・抽出可否検証")
                tracker.update(
                    "preflight",
                    current=0,
                    total=1,
                    stage_detail="Stage 1-3: ファイル・SHA-256・抽出可否を検証中",
                    force_save=True,
                )

            if not verify_original_unchanged(doc.safe_storage_path, doc.sha256_hash):
                job.original_hash_verified = False
                job.error_message = "原本PDFのハッシュ不一致が検出されました。"
                job.transition_to(JobState.FAILED, "原本ハッシュ検証エラー")
                self.db.save_job(job)
                return job

            if doc.is_corrupted or doc.is_encrypted or doc.is_scanned_pdf or doc.extractable_Sync_status != "ok":
                job.error_message = doc.unsupported_reason or "非対応または破損したPDFです。"
                if job.can_transition_to(JobState.FAILED):
                    job.transition_to(JobState.FAILED, "Preflight 非対応検出")
                self.db.save_job(job)
                return job

            page_indices = parse_page_range_spec(job.config.page_range_spec, doc.page_count)
            job.total_pages = len(page_indices)
            tracker.set_plan(
                total_pages=len(page_indices),
                include_translation=not job.config.only_roundtrip_preservation,
                output_mono=job.config.output_mono_pdf,
                output_dual=job.config.output_dual_pdf,
            )
            tracker.update(
                "preflight",
                current=1,
                total=1,
                stage_detail=f"Stage 1-3: 対象 {len(page_indices)} ページを確認済み",
                force_save=True,
            )

            if self._check_cancel_or_interrupt(job):
                return job

            # Stage 4 - 7: Parsing, Reading Order, Protection Regions, Translation Units
            existing_blocks = self.db.list_blocks(doc.id)
            manual_regions = self.db.list_protection_regions(doc.id)
            split_specs = self.db.list_block_splits(doc.id)

            # Frozen PREFLIGHT/PARSING jobs may have incomplete or stale block rows;
            # always re-parse them and preserve prior translations via _merge_existing_block_state.
            should_reparse = (
                not existing_blocks
                or not resume
                or job.state in (JobState.PREFLIGHT, JobState.PARSING)
            )
            if should_reparse:
                if job.state != JobState.PARSING and job.can_transition_to(JobState.PARSING):
                    job.transition_to(JobState.PARSING, "Stage 4-7: 構造・数式解析および保護領域決定")
                if job.state == JobState.PARSING:
                    tracker.update(
                        "parsing",
                        current=0,
                        total=max(1, len(page_indices)),
                        processed_pages=0,
                        stage_detail="Stage 4-7: PDF構造と数式領域を解析中",
                        force_save=True,
                    )

                def _on_parse_page(done: int, total: int, p_idx: int) -> None:
                    tracker.update(
                        "parsing",
                        current=done,
                        total=total,
                        current_page=p_idx + 1,
                        processed_pages=done,
                        stage_detail=f"Stage 4-7: PDF構造を解析中 ({done}/{total} ページ・P.{p_idx + 1})",
                    )

                updated_splits: list[BlockSplitSpec] = []
                parse_kwargs: dict[str, Any] = {
                    "document": doc,
                    "page_indices": page_indices,
                    "manual_regions": manual_regions,
                    "job_config": job.config,
                    "split_specs": split_specs,
                    "updated_split_specs_out": updated_splits,
                }
                if isinstance(self.pdf_adapter, NativePreservingAdapter):
                    parse_kwargs["progress_callback"] = _on_parse_page
                parsed_blocks = self.pdf_adapter.parse_and_extract_blocks(**parse_kwargs)
                # Preserve existing translations/manual edits and user overrides safely
                clear_ids = self._merge_existing_block_state(
                    parsed_blocks=parsed_blocks,
                    existing_blocks=existing_blocks,
                    manual_regions=manual_regions,
                    cfg=job.config,
                    reset_user_overrides=False,
                    target_block_ids=target_block_ids,
                )
                if updated_splits:
                    self.db.update_block_split_statuses(doc.id, updated_splits)
                self.db.save_blocks(
                    doc.id,
                    parsed_blocks,
                    replace_all_for_pages=True,
                    replace_page_indices=set(page_indices),
                    allow_clear_manual_translation=True,
                    clear_manual_translation_ids=clear_ids,
                )
                blocks = parsed_blocks
            else:
                blocks = [b for b in existing_blocks if b.page_index in set(page_indices)]

            is_mock_mode = (
                self.default_translation_adapter.is_mock
                if self.default_translation_adapter is not None
                else job.config.use_mock_translator
            )
            job.total_blocks = len(blocks)
            tracker.set_translation_estimate(
                sum(
                    _eta_units_for_block(b, job.config)
                    for b in blocks
                    if not _is_block_translation_done(
                        b,
                        resume=resume,
                        is_mock=is_mock_mode,
                        target_block_ids=target_block_ids,
                    )
                )
            )
            attach_continuation_candidates(blocks)
            self.db.save_blocks(doc.id, blocks)
            continuation_contexts = build_continuation_contexts(
                blocks,
                normalize_line_break_hyphens=job.config.normalize_line_break_hyphens,
            )
            self.db.save_job(job)

            if job.config.pause_for_review and not resume:
                job.transition_to(JobState.AWAITING_REVIEW, "保護領域・解析結果のユーザー確認待ち")
                self.db.save_job(job)
                return job

            issues: list[ValidationIssue] = self.db.list_validation_issues(job.id) if resume else []
            if not resume:
                latest_splits = self.db.list_block_splits(doc.id)
                for sp in latest_splits:
                    if sp.page_index in set(page_indices) and sp.applied_status.startswith("pending_"):
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job.id,
                                document_id=doc.id,
                                page_index=sp.page_index,
                                bbox=sp.snapped_bbox,
                                code="PENDING_BLOCK_SPLIT_UNAPPLIED",
                                severity=IssueSeverity.WARNING,
                                message=(
                                    f"ページ {sp.page_index + 1} の分割設定 {sp.id} は"
                                    f"保留状態（{sp.applied_status}）のため適用されず、"
                                    "元の親ブロック構成で処理されました。"
                                ),
                                details={"split_id": sp.id, "applied_status": sp.applied_status, "reason": sp.status_reason},
                            )
                        )
            newly_inferenced_blocks = 0
            llm_api_calls_made = 0
            cache_hit_blocks = 0
            reused_existing_blocks = 0
            adapter_name = "roundtrip_noop"
            engine_process = "none (roundtrip preservation)"
            endpoint_url = "none"
            model_file_used = job.config.model_name
            model_display_used = job.config.model_name
            model_sha256_used = job.config.model_sha256
            active_reg_for_verify = None
            match_res_for_verify = None
            compute_backend = "not_applicable"

            skip_translation_stage = (
                not job.config.only_roundtrip_preservation
                and resume
                and target_block_ids is None
                and job.state in (JobState.VALIDATING, JobState.TYPESETTING)
                and all(
                    _is_block_translation_done(
                        b,
                        resume=resume,
                        is_mock=is_mock_mode,
                        target_block_ids=target_block_ids,
                    )
                    for b in blocks
                )
            )
            if skip_translation_stage or job.config.only_roundtrip_preservation:
                tracker.skip_translation()
            reused_from_previous_provenance = False
            if not job.config.only_roundtrip_preservation and skip_translation_stage:
                prev_prov = job.execution_provenance or {}
                reused_model_blocks = [
                    b
                    for b in blocks
                    if b.status in (BlockStatus.TRANSLATED, BlockStatus.FALLBACK_ORIGINAL)
                ]
                if reused_model_blocks:
                    reused_is_mock = all(
                        bool(b.translation_is_mock) for b in reused_model_blocks
                    )
                else:
                    prev_is_mock = prev_prov.get("is_mock")
                    reused_is_mock = (
                        prev_is_mock
                        if isinstance(prev_is_mock, bool)
                        else is_mock_mode
                    )
                job.is_mock_run = reused_is_mock
                adapter_name = _inherit_prov_str(
                    prev_prov,
                    "adapter_name",
                    invalid_values=("roundtrip_noop",)
                    if reused_is_mock
                    else ("roundtrip_noop", "mock"),
                ) or ("mock" if reused_is_mock else "reused_prior_translation")

                invalid_engine_values = (
                    ("none (roundtrip preservation)",)
                    if reused_is_mock
                    else (
                        "none (roundtrip preservation)",
                        "MockPlamoAdapter (in-process)",
                        "MockPlamoAdapter (reused; translation skipped on resume)",
                    )
                )
                prev_engine = _inherit_prov_str(
                    prev_prov,
                    "engine_process",
                    invalid_values=invalid_engine_values,
                )
                if prev_engine is not None:
                    reused_from_previous_provenance = True
                    engine_process = (
                        prev_engine
                        if "reused" in prev_engine
                        else f"{prev_engine} [reused; translation skipped on resume]"
                    )
                else:
                    engine_process = (
                        "MockPlamoAdapter (reused; translation skipped on resume)"
                        if reused_is_mock
                        else "reused_prior_translation (translation skipped on resume)"
                    )

                endpoint_url = _inherit_prov_str(
                    prev_prov,
                    "endpoint_url",
                    invalid_values=("none",)
                    if reused_is_mock
                    else ("none", "in-process://mock"),
                ) or ("in-process://mock" if reused_is_mock else "reused_prior_translation")
                compute_backend = _inherit_prov_str(
                    prev_prov,
                    "compute_backend",
                    invalid_values=("not_applicable",)
                    if reused_is_mock
                    else ("not_applicable", "mock (no GPU/CPU LLM)"),
                ) or ("mock (no GPU/CPU LLM)" if reused_is_mock else "reused_prior_translation")

                prev_display = _inherit_prov_str(prev_prov, "model_display_name")
                if prev_display is not None:
                    model_display_used = prev_display
                elif job.config.model_id:
                    _cat_lookup = self.model_registry.get_catalog().get_model(job.config.model_id)
                    if _cat_lookup is not None:
                        model_display_used = _cat_lookup.display_name

                prev_model_file = _inherit_prov_str(prev_prov, "model_file")
                if (
                    not reused_is_mock
                    and prev_model_file
                    and prev_model_file.endswith(" (mock)")
                ):
                    prev_model_file = None
                model_file_used = prev_model_file or (
                    f"{job.config.model_name} (mock)" if reused_is_mock else job.config.model_name
                )
                if prev_prov.get("model_sha256"):
                    model_sha256_used = prev_prov.get("model_sha256")
                for blk in blocks:
                    if _apply_reused_block_postprocessing(blk):
                        reused_existing_blocks += 1
                self.db.save_blocks(doc.id, blocks)

            # Stage 8 & 9: Translation & Validation (skipped in roundtrip-only mode)
            translator: TranslationAdapter | None = None
            glossary_entries: list[GlossaryEntry] = []
            if not job.config.only_roundtrip_preservation and not skip_translation_stage:
                if job.config.model_id:
                    _cat_lookup = self.model_registry.get_catalog().get_model(job.config.model_id)
                    if _cat_lookup is not None:
                        model_display_used = _cat_lookup.display_name
                translator = self._resolve_translator(job.config)
                job.is_mock_run = translator.is_mock
                if translator.is_mock:
                    adapter_name = "mock"
                    engine_process = "MockPlamoAdapter (in-process)"
                    endpoint_url = "in-process://mock"
                    model_file_used = f"{job.config.model_name} (mock)"
                    compute_backend = "mock (no GPU/CPU LLM)"
                else:
                    adapter_name = "plamo_llama_cpp"
                    endpoint_url = getattr(translator, "base_url", self.config.llama_base_url)
                    engine_process = "unverified_from_api"
                    compute_backend = "unverified_from_api"
                    try:
                        from backend.diagnostics import _probe_llama_server_process_and_vulkan

                        pid, vk_status = _probe_llama_server_process_and_vulkan(endpoint_url)
                        compute_backend = vk_status
                        if pid is not None:
                            engine_process = f"llama-server.exe (PID {pid})"
                    except Exception:
                        pass
                    health_checked: dict[str, Any] | None = None
                    try:
                        check_fn = getattr(translator, "check_health", None)
                        if callable(check_fn):
                            health = check_fn()
                            if isinstance(health, dict):
                                health_checked = health
                                if isinstance(health.get("model_file"), str) and health["model_file"]:
                                    model_file_used = str(health["model_file"])
                                if isinstance(health.get("build_info"), str) and health["build_info"]:
                                    engine_process = f"{engine_process} [{health['build_info']}]"
                    except Exception:
                        pass

                    if self.default_translation_adapter is None and isinstance(health_checked, dict):
                        h_status = str(health_checked.get("status", ""))
                        if h_status in ("model_load_failed", "model_not_found", "blocked_external_host"):
                            raise RuntimeError(
                                str(health_checked.get("detail") or f"ModelLoadError: {h_status}")
                            )
                        if h_status == "connected":
                            served_id = health_checked.get("model_name")
                            if isinstance(served_id, str) and served_id and hasattr(translator, "model_alias"):
                                translator.model_alias = served_id
                            active_reg, _ = self.model_registry.get_active_model()
                            active_reg_for_verify = active_reg
                            if active_reg is not None:
                                if job.config.model_id and active_reg.catalog_model_id != job.config.model_id:
                                    raise RuntimeError(
                                        f"ModelMismatchConflict: ジョブ構成モデル '{job.config.model_id}' と現在選択中のモデル '{active_reg.display_name}' が一致しません。"
                                    )
                                match_res = self.model_registry.compare_with_running_server(health_checked)
                                match_res_for_verify = match_res
                                if match_res.match_status in ("mismatch", "selected_model_invalid"):
                                    raise RuntimeError(f"ModelMismatchConflict: {match_res.message_ja}")
                                model_display_used = active_reg.display_name
                                model_sha256_used = active_reg.measured_sha256 or model_sha256_used

                if job.state != JobState.TRANSLATING:
                    job.transition_to(JobState.TRANSLATING, "Stage 8: PLaMo PFML3 段落翻訳中")
                else:
                    job.current_stage = "Stage 8: PLaMo PFML3 段落翻訳中"
                    job.stage_code = JobState.TRANSLATING.value
                    job.updated_at = utc_now_iso()
                self.db.save_job(job)

                if job.config.glossary_id:
                    gl = self.db.get_glossary(job.config.glossary_id)
                    if gl:
                        glossary_entries = gl.entries
                        job.glossary_version_used = gl.version

                recent_heading: str | None = None
                history_window: list[HistoryPair] = []
                processed_statuses = {
                    BlockStatus.PROTECTED_SKIP,
                    BlockStatus.TRANSLATED,
                    BlockStatus.MANUALLY_EDITED,
                    BlockStatus.FALLBACK_ORIGINAL,
                }

                def processed_block_count() -> int:
                    return sum(
                        1
                        for item in blocks
                        if item.status in processed_statuses
                        and not (target_block_ids and item.id in target_block_ids)
                    )

                def _block_is_done(item: Block) -> bool:
                    return _is_block_translation_done(
                        item,
                        resume=resume,
                        is_mock=translator.is_mock,
                        target_block_ids=target_block_ids,
                    )

                page_total_counts: dict[int, int] = {}
                page_done_ids: dict[int, set[str]] = {}
                pending_work_ids: set[str] = set()
                for item in blocks:
                    page_total_counts[item.page_index] = page_total_counts.get(item.page_index, 0) + 1
                    s = page_done_ids.setdefault(item.page_index, set())
                    if item.status in processed_statuses and _block_is_done(item):
                        s.add(item.id)
                    else:
                        pending_work_ids.add(item.id)

                unit_by_id = {b.id: _eta_units_for_block(b, job.config) for b in blocks}
                remaining_units_box = [sum(unit_by_id[i] for i in pending_work_ids)]
                tracker.begin_translation(
                    total_units=sum(
                        unit_by_id[b.id]
                        for b in blocks
                        if b.status != BlockStatus.PROTECTED_SKIP
                    ),
                    remaining_units=remaining_units_box[0],
                )

                def _settle(bid: str) -> None:
                    if bid in pending_work_ids:
                        pending_work_ids.discard(bid)
                        remaining_units_box[0] = max(
                            0.0, remaining_units_box[0] - unit_by_id[bid]
                        )

                def _finished_page_count() -> int:
                    return sum(
                        1
                        for p in page_indices
                        if page_total_counts.get(p, 0) > 0
                        and len(page_done_ids.get(p, set())) >= page_total_counts[p]
                    )

                job.processed_blocks = processed_block_count()
                tracker.update(
                    "translating",
                    current=job.processed_blocks,
                    total=max(1, job.total_blocks),
                    processed_pages=_finished_page_count(),
                    stage_detail=f"Stage 8: 翻訳を開始中 (0/{len(pending_work_ids)} 件残)",
                    remaining_translate_units=remaining_units_box[0],
                    force_save=True,
                )

                for blk in blocks:
                    if self._check_cancel_or_interrupt(job):
                        return job

                    if blk.kind in (BlockKind.TITLE, BlockKind.HEADING):
                        recent_heading = blk.source_text

                    # Skip blocks that are protected or already translated (unless targeted for partial re-translation)
                    if blk.status == BlockStatus.PROTECTED_SKIP:
                        _apply_reused_block_postprocessing(blk)
                        _settle(blk.id)
                        continue
                    if blk.status == BlockStatus.MANUALLY_EDITED and (
                        target_block_ids is None or blk.id not in target_block_ids
                    ):
                        _apply_reused_block_postprocessing(blk)
                        _settle(blk.id)
                        continue
                    blk_is_mock_origin = bool(blk.translation_is_mock) or str(
                        blk.translation_text or ""
                    ).lstrip().startswith("[MOCK")
                    if (
                        blk.status == BlockStatus.FALLBACK_ORIGINAL
                        and (
                            (target_block_ids is not None and blk.id not in target_block_ids)
                            or (
                                resume
                                and not blk.needs_retranslation
                                and not (not translator.is_mock and blk_is_mock_origin)
                            )
                        )
                    ):
                        _apply_reused_block_postprocessing(blk)
                        _settle(blk.id)
                        continue
                    if (
                        blk.status == BlockStatus.TRANSLATED
                        and blk.translation_text
                        and not blk.needs_retranslation
                        and not (not translator.is_mock and blk_is_mock_origin)
                        and (target_block_ids is None or blk.id not in target_block_ids)
                    ):
                        _apply_reused_block_postprocessing(blk)
                        reused_existing_blocks += 1
                        hist_src, _ = _resolve_block_llm_input(blk, job.config)
                        history_window.append(
                            HistoryPair(
                                source_text=hist_src,
                                target_text=blk.translation_text,
                            )
                        )
                        history_window = history_window[-2:]
                        _settle(blk.id)
                        continue

                    context_parts = []
                    if recent_heading:
                        context_parts.append(f"Section heading: {recent_heading}")
                    if blk.id in continuation_contexts:
                        context_parts.append(continuation_contexts[blk.id])
                    context_hint = "\n".join(context_parts) or None

                    t0_blk = monotonic()
                    block_source_outcome, block_llm_calls = self._translate_and_validate_single_block(
                        job=job,
                        doc=doc,
                        block=blk,
                        translator=translator,
                        glossary_entries=glossary_entries,
                        context_hint=context_hint,
                        history_window=history_window,
                        issues=issues,
                    )
                    blk_dt = monotonic() - t0_blk
                    llm_api_calls_made += block_llm_calls
                    if block_source_outcome == "cache_hit":
                        cache_hit_blocks += 1
                    elif block_source_outcome == "llm_inference":
                        newly_inferenced_blocks += 1
                    self.db.save_blocks(doc.id, [blk])
                    page_done_ids.setdefault(blk.page_index, set()).add(blk.id)
                    _settle(blk.id)
                    job.processed_blocks = sum(
                        1
                        for b in blocks
                        if b.status in processed_statuses
                        and not (target_block_ids and b.id in target_block_ids)
                    )
                    job.warning_count = len(_deduplicate_validation_issues(issues))
                    tracker.update(
                        "translating",
                        current=job.processed_blocks,
                        total=max(1, job.total_blocks),
                        current_page=blk.page_index + 1,
                        processed_pages=_finished_page_count(),
                        stage_detail=(
                            f"Stage 8: 翻訳中 {job.processed_blocks}/{job.total_blocks} ブロック"
                            f" (P.{blk.page_index + 1})"
                        ),
                        remaining_translate_units=remaining_units_box[0],
                        sample_units=(
                            unit_by_id[blk.id]
                            if block_source_outcome == "llm_inference"
                            else None
                        ),
                        sample_dt=blk_dt if block_source_outcome == "llm_inference" else None,
                    )

                    if blk.status == BlockStatus.TRANSLATED and blk.translation_text:
                        hist_src, _ = _resolve_block_llm_input(blk, job.config)
                        history_window.append(
                            HistoryPair(
                                source_text=hist_src,
                                target_text=blk.translation_text,
                            )
                        )
                        history_window = history_window[-2:]

                if job.state != JobState.VALIDATING:
                    job.transition_to(JobState.VALIDATING, "Stage 9: 訳文および保護記号の整合性検証")

            if not job.config.only_roundtrip_preservation and (
                not skip_translation_stage or job.state == JobState.VALIDATING
            ):
                tracker.update(
                    "validating",
                    current=1,
                    total=1,
                    processed_pages=len(page_indices),
                    stage_detail="Stage 9: 訳文と数式プレースホルダの整合性を確認中",
                    force_save=True,
                )

            if self._check_cancel_or_interrupt(job):
                return job

            # Stage 10 - 13: Typesetting, Preservation Verification, Final Export, Report
            if job.state == JobState.TRANSLATING:
                job.transition_to(JobState.VALIDATING, "Stage 9: 訳文および保護記号の整合性検証")
            if job.state != JobState.TYPESETTING:
                job.transition_to(JobState.TYPESETTING, "Stage 10-12: 日本語再配置・数式保持検証・PDF出力")
            else:
                job.current_stage = "Stage 10-12: 日本語再配置・数式保持検証・PDF出力"
                job.stage_code = JobState.TYPESETTING.value
                job.updated_at = utc_now_iso()
            tracker.update(
                "typesetting",
                current=0,
                total=max(1, len(page_indices)),
                processed_pages=0,
                stage_detail="Stage 10: 日本語PDFの組版・出力を開始中",
                force_save=True,
            )

            work_dir = self.config.runtime_dir / "working" / job.id
            final_dir = self.config.runtime_dir / "outputs" / job.id
            work_dir.mkdir(parents=True, exist_ok=True)
            final_dir.mkdir(parents=True, exist_ok=True)

            work_mono = work_dir / f"{doc.id}.ja.pdf" if job.config.output_mono_pdf else None
            work_dual = work_dir / f"{doc.id}.dual.pdf" if job.config.output_dual_pdf else None

            def _on_typeset_or_export(stage: str, done: int, total: int, p_idx: int) -> None:
                label = "Stage 12: 見開き対訳PDF出力中" if stage == "exporting" else "Stage 10: 日本語PDF組版中"
                tracker.update(
                    stage,
                    current=done,
                    total=total,
                    current_page=p_idx + 1,
                    processed_pages=done,
                    stage_detail=f"{label} ({done}/{total} ページ・P.{p_idx + 1})",
                )

            pre_typeset_snapshot = _snapshot_blocks_for_typeset(blocks)
            pre_typeset_issues = list(issues)

            typeset_kwargs: dict[str, Any] = {
                "document": doc,
                "blocks": blocks,
                "page_indices": page_indices,
                "mono_output_path": work_mono,
                "dual_output_path": work_dual,
                "job_id": job.id,
                "job_config": job.config,
                "manual_regions": manual_regions,
            }
            if isinstance(self.pdf_adapter, NativePreservingAdapter):
                typeset_kwargs["progress_callback"] = _on_typeset_or_export
            blocks, first_typeset_issues = self.pdf_adapter.typeset_and_export(**typeset_kwargs)
            issues = list(pre_typeset_issues) + list(first_typeset_issues)
            first_typeset_snapshot = _snapshot_blocks_for_typeset(blocks)
            first_typeset_blocks = blocks

            shortened_regeneration_calls = 0
            shortened_regeneration_accepted = 0
            shortened_regeneration_applied = 0
            shortened_regeneration_errors = 0
            shortened_regeneration_rejections: dict[str, int] = {}
            if (
                translator is not None
                and not job.config.only_roundtrip_preservation
                and not skip_translation_stage
            ):
                shorten_candidates = [
                    b
                    for b in blocks
                    if b.id in pre_typeset_snapshot
                    and pre_typeset_snapshot[b.id]["status"] == BlockStatus.TRANSLATED
                    and pre_typeset_snapshot[b.id]["translation_text"]
                    and b.manual_translation_text is None
                    and (target_block_ids is None or b.id in target_block_ids)
                    and b.status == BlockStatus.FALLBACK_ORIGINAL
                    and "TYPESETTING_OVERFLOW_FALLBACK" in b.warnings
                    and _is_large_paragraph_block(b)
                    and b.semantic_category != "section_heading"
                ]
                shorten_candidates.sort(
                    key=lambda b: (
                        b.page_index,
                        round(float(b.bbox[1]), 3),
                        round(float(b.bbox[0]), 3),
                        b.id,
                    )
                )
                shorten_candidates = shorten_candidates[:_SHORTEN_MAX_CANDIDATES_PER_JOB]
                if shorten_candidates:
                    accepted_shortened: dict[str, str] = {}
                    for cand_blk in shorten_candidates:
                        if self._check_cancel_or_interrupt(job):
                            return job
                        orig_trans = str(pre_typeset_snapshot[cand_blk.id]["translation_text"])
                        masked_src, _ = _resolve_block_llm_input(cand_blk, job.config)
                        target_chars = max(10, int(len(orig_trans.strip()) * 0.75))
                        shorten_ctx = (
                            f"以下の制約で簡潔に翻訳してください: 目標文字数{target_chars}文字以内"
                            f"（元の訳文の約75%以下）。数値・{{vN}}プレースホルダ・引用番号は保持し、"
                            "重要な意味を落とさず簡潔にしてください。"
                        )
                        try:
                            shortened_regeneration_calls += 1
                            llm_api_calls_made += 1
                            s_resp = translator.translate_segment(
                                source_text=masked_src,
                                source_lang=job.config.source_lang,
                                target_lang=job.config.target_lang,
                                form=job.config.form,
                                context=shorten_ctx,
                                history=None,
                                glossary_entries=glossary_entries,
                                context_budget_tokens=job.config.context_length,
                            )
                        except Exception as exc:
                            shortened_regeneration_errors += 1
                            logging.getLogger(__name__).warning(
                                "Shortened regeneration LLM call failed for block %s: %s",
                                cand_blk.id,
                                exc,
                            )
                            continue
                        shorten_ok, shorten_rej_reason = _evaluate_shortened_translation(
                            block=cand_blk,
                            masked_src=masked_src,
                            orig_translation=orig_trans,
                            candidate_text=s_resp.translated_text,
                            finish_reason=s_resp.finish_reason,
                        )
                        if shorten_ok:
                            accepted_shortened[cand_blk.id] = s_resp.translated_text.strip()
                        else:
                            rej_key = shorten_rej_reason or "unknown"
                            shortened_regeneration_rejections[rej_key] = (
                                shortened_regeneration_rejections.get(rej_key, 0) + 1
                            )

                    shortened_regeneration_accepted = len(accepted_shortened)
                    if accepted_shortened:
                        if self._check_cancel_or_interrupt(job):
                            return job
                        _restore_blocks_from_snapshot(blocks, pre_typeset_snapshot)
                        for b in blocks:
                            if b.id in accepted_shortened:
                                b.translation_text = accepted_shortened[b.id]

                        retry_mono = (
                            work_dir / f"{doc.id}.ja.shorten_retry.pdf"
                            if work_mono is not None
                            else None
                        )
                        retry_dual = (
                            work_dir / f"{doc.id}.dual.shorten_retry.pdf"
                            if work_dual is not None
                            else None
                        )
                        tracker.update(
                            "typesetting",
                            current=0,
                            total=max(1, len(page_indices)),
                            processed_pages=0,
                            stage_detail="Stage 10: 短縮再組版を開始中",
                            force_save=True,
                        )

                        def _on_shorten_typeset(stage: str, done: int, total: int, p_idx: int) -> None:
                            label = (
                                "Stage 12: 短縮再組版 見開き対訳PDF出力中"
                                if stage == "exporting"
                                else "Stage 10: 短縮再組版中"
                            )
                            tracker.update(
                                stage,
                                current=done,
                                total=total,
                                current_page=p_idx + 1,
                                processed_pages=done,
                                stage_detail=f"{label} ({done}/{total} ページ・P.{p_idx + 1})",
                            )

                        retry_kwargs: dict[str, Any] = {
                            "document": doc,
                            "blocks": blocks,
                            "page_indices": page_indices,
                            "mono_output_path": retry_mono,
                            "dual_output_path": retry_dual,
                            "job_id": job.id,
                            "job_config": job.config,
                            "manual_regions": manual_regions,
                        }
                        if isinstance(self.pdf_adapter, NativePreservingAdapter):
                            retry_kwargs["progress_callback"] = _on_shorten_typeset

                        retry_succeeded = False
                        retry_typeset_issues: list[ValidationIssue] = []
                        retry_blocks: list[Block] = []
                        try:
                            retry_blocks, retry_typeset_issues = self.pdf_adapter.typeset_and_export(
                                **retry_kwargs
                            )
                            regressed_to_fallback = any(
                                b.id in first_typeset_snapshot
                                and first_typeset_snapshot[b.id]["status"]
                                in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED)
                                and b.status == BlockStatus.FALLBACK_ORIGINAL
                                for b in retry_blocks
                            )
                            if regressed_to_fallback:
                                blocks = first_typeset_blocks
                                _restore_blocks_from_snapshot(blocks, first_typeset_snapshot)
                                issues = list(pre_typeset_issues) + list(first_typeset_issues)
                            else:
                                if retry_mono is not None and retry_mono.exists() and work_mono is not None:
                                    retry_mono.replace(work_mono)
                                if retry_dual is not None and retry_dual.exists() and work_dual is not None:
                                    retry_dual.replace(work_dual)
                                blocks = retry_blocks
                                retry_succeeded = True
                        except Exception as exc:
                            logging.getLogger(__name__).warning(
                                "Shortened regeneration retry typesetting failed, restoring first pass: %s",
                                exc,
                            )
                            blocks = first_typeset_blocks
                            _restore_blocks_from_snapshot(blocks, first_typeset_snapshot)
                            issues = list(pre_typeset_issues) + list(first_typeset_issues)
                        finally:
                            if retry_mono is not None and retry_mono.exists():
                                retry_mono.unlink(missing_ok=True)
                            if retry_dual is not None and retry_dual.exists():
                                retry_dual.unlink(missing_ok=True)

                        if retry_succeeded:
                            retry_issues_list = list(retry_typeset_issues)
                            for b in blocks:
                                if b.id not in accepted_shortened:
                                    continue
                                if b.status == BlockStatus.FALLBACK_ORIGINAL:
                                    b.translation_text = pre_typeset_snapshot[b.id]["translation_text"]
                                else:
                                    shortened_regeneration_applied += 1
                                    b.translation_provenance = "shortened_regeneration"
                                    if "SHORTENED_REGENERATION_APPLIED" not in b.warnings:
                                        b.warnings.append("SHORTENED_REGENERATION_APPLIED")
                                    retry_issues_list.append(
                                        ValidationIssue(
                                            id=f"iss-{uuid.uuid4().hex[:10]}",
                                            job_id=job.id,
                                            document_id=doc.id,
                                            page_index=b.page_index,
                                            block_id=b.id,
                                            bbox=b.bbox,
                                            code="SHORTENED_REGENERATION_APPLIED",
                                            severity=IssueSeverity.WARNING,
                                            message=(
                                                "枠内収容のため短縮再生成した訳文を適用して再組版しました。"
                                            ),
                                            details={
                                                "orig_chars": len(
                                                    str(
                                                        pre_typeset_snapshot[b.id]["translation_text"]
                                                        or ""
                                                    ).strip()
                                                ),
                                                "shortened_chars": len(
                                                    (b.translation_text or "").strip()
                                                ),
                                            },
                                            fallback_applied=False,
                                        )
                                    )
                            issues = list(pre_typeset_issues) + retry_issues_list

            self.db.save_blocks(doc.id, blocks)

            # Stage 11: Verify visual preservation of protected formulas and figures
            visual_reports = []
            if work_mono and work_mono.exists():
                def _on_verify_page(done: int, total: int, p_idx: int) -> None:
                    tracker.update(
                        "visual_verify",
                        current=done,
                        total=total,
                        current_page=p_idx + 1,
                        processed_pages=done,
                        stage_detail=f"Stage 11: 数式・図表の視覚保持検証中 ({done}/{total} ページ・P.{p_idx + 1})",
                    )

                tracker.update(
                    "visual_verify",
                    current=0,
                    total=max(1, len(page_indices)),
                    processed_pages=0,
                    stage_detail="Stage 11: 保護領域の視覚保持検証を実行中",
                    force_save=True,
                )
                verify_kwargs: dict[str, Any] = {
                    "document": doc,
                    "output_pdf_path": work_mono,
                    "blocks": blocks,
                    "page_indices": page_indices,
                    "manual_regions": manual_regions,
                    "is_roundtrip_only": job.config.only_roundtrip_preservation,
                }
                if isinstance(self.pdf_adapter, NativePreservingAdapter):
                    verify_kwargs["progress_callback"] = _on_verify_page
                v_reps = self.pdf_adapter.verify_preservation(**verify_kwargs)
                for rep in v_reps:
                    visual_reports.append(
                        {
                            "page_index": rep.page_index,
                            "display_page": rep.page_index + 1,
                            "all_protected_regions_preserved": rep.all_protected_regions_preserved,
                            "non_translated_background_diff_ratio": round(
                                rep.non_translated_background_diff_ratio, 6
                            ),
                            "full_page_diff_ratio": round(rep.full_page_diff_ratio, 6),
                            "semantic_accuracy_guaranteed": rep.semantic_accuracy_guaranteed,
                            "regions": [
                                {
                                    "region_id": r.region_id,
                                    "bbox_pt": r.bbox_pt,
                                    "max_channel_diff": r.max_channel_diff,
                                    "mean_abs_diff": round(r.mean_abs_diff, 6),
                                    "differing_pixel_ratio": round(r.differing_pixel_ratio, 6),
                                    "passed": r.passed,
                                    "note": r.note,
                                }
                                for r in rep.protected_region_results
                            ],
                        }
                    )
                    if not rep.all_protected_regions_preserved:
                        failing_regs = [
                            {
                                "region_id": r.region_id,
                                "bbox_pt": r.bbox_pt,
                                "differing_pixel_ratio": round(r.differing_pixel_ratio, 6),
                                "max_channel_diff": r.max_channel_diff,
                            }
                            for r in rep.protected_region_results
                            if not r.passed
                        ]
                        first_reg_id = failing_regs[0]["region_id"] if failing_regs else None
                        first_bbox = failing_regs[0]["bbox_pt"] if failing_regs else None
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job.id,
                                document_id=doc.id,
                                page_index=rep.page_index,
                                block_id=first_reg_id if (first_reg_id and ":block-" in str(first_reg_id)) else None,
                                bbox=first_bbox,
                                code="VISUAL_PRESERVATION_DIFF_DETECTED",
                                severity=IssueSeverity.WARNING,
                                message=(
                                    f"ページ {rep.page_index + 1} の保護領域（{first_reg_id or '背景'}）に視覚差分が検出されました。"
                                ),
                                details={
                                    "background_diff_ratio": round(rep.non_translated_background_diff_ratio, 6),
                                    "failing_regions": failing_regs,
                                },
                            )
                        )

            # Stage 12: Promote working files to finalized export artifacts
            if work_mono and work_mono.exists():
                final_mono = final_dir / f"{doc.id}.ja.pdf"
                shutil.copy2(work_mono, final_mono)
                art_type = "roundtrip_pdf" if job.config.only_roundtrip_preservation else "mono_ja_pdf"
                self.db.save_export_artifact(
                    ExportArtifact(
                        id=f"art-{uuid.uuid4().hex[:10]}",
                        job_id=job.id,
                        document_id=doc.id,
                        artifact_type=art_type,
                        file_path=str(final_mono),
                        sha256_hash=compute_sha256(final_mono),
                        file_size_bytes=final_mono.stat().st_size,
                        is_finalized=True,
                        is_mock_translation=job.is_mock_run,
                    )
                )

            if work_dual and work_dual.exists():
                final_dual = final_dir / f"{doc.id}.dual.pdf"
                shutil.copy2(work_dual, final_dual)
                self.db.save_export_artifact(
                    ExportArtifact(
                        id=f"art-{uuid.uuid4().hex[:10]}",
                        job_id=job.id,
                        document_id=doc.id,
                        artifact_type="dual_bilingual_pdf",
                        file_path=str(final_dual),
                        sha256_hash=compute_sha256(final_dual),
                        file_size_bytes=final_dual.stat().st_size,
                        is_finalized=True,
                        is_mock_translation=job.is_mock_run,
                    )
                )

            # Stage 13: Generate detailed JSON validation report
            original_intact = verify_original_unchanged(doc.safe_storage_path, doc.sha256_hash)
            job.original_hash_verified = original_intact
            if not original_intact:
                raise RuntimeError("CRITICAL: Original PDF hash changed!")

            doc_latest = self.db.get_document(doc.id) or doc
            job.based_on_edit_revision = doc_latest.edit_revision
            job.based_on_protection_revision = doc_latest.protection_revision
            job.applied_block_revisions = {
                b.id: {
                    "source": (
                        "manual"
                        if b.manual_translation_text is not None
                        else ("model" if b.translation_text is not None else "original")
                    ),
                    "provenance": b.translation_provenance,
                    "edit_revision": b.edit_revision,
                    "status": b.status.value,
                }
                for b in blocks
            }
            manual_translation_blocks = sum(
                1 for b in blocks if b.status == BlockStatus.MANUALLY_EDITED
            )
            protected_skip_blocks = sum(
                1 for b in blocks if b.status == BlockStatus.PROTECTED_SKIP
            )
            fallback_original_blocks = sum(
                1 for b in blocks if b.status == BlockStatus.FALLBACK_ORIGINAL
            )
            job.execution_provenance = {
                "adapter_name": adapter_name,
                "engine_process": engine_process,
                "endpoint_url": endpoint_url,
                "model_id": job.config.model_id,
                "model_display_name": model_display_used,
                "model_name": job.config.model_name,
                "model_file": model_file_used,
                "model_sha256": model_sha256_used,
                "quantization": job.config.quantization,
                "compute_backend": compute_backend,
                "is_mock": job.is_mock_run,
                "only_roundtrip_preservation": job.config.only_roundtrip_preservation,
                "normalize_line_break_hyphens": job.config.normalize_line_break_hyphens,
                "protect_isolated_math_vars": job.config.protect_isolated_math_vars,
                "preprocessing_version": (
                    PREPROCESSING_VERSION_DEHYPHENATED
                    if job.config.normalize_line_break_hyphens
                    else PREPROCESSING_VERSION_RAW
                ),
                "masking_version": (
                    INLINE_MASK_VERSION_STANDALONE_VAR
                    if job.config.protect_isolated_math_vars
                    else INLINE_MASK_VERSION_LEGACY
                ),
                "line_break_hyphen_normalized_blocks": sum(
                    1
                    for b in blocks
                    if job.config.normalize_line_break_hyphens and b.llm_input_text is not None
                ),
                "standalone_math_var_protected_blocks": sum(
                    1
                    for b in blocks
                    if job.config.protect_isolated_math_vars
                    and any(s.role == "standalone_var" for s in b.inline_math_spans)
                ),
                "protection_policy_version": (
                    "v2.1-inline-standalone-var"
                    if job.config.protect_isolated_math_vars
                    else "v2.0-academic-auto-protect"
                ),
                "total_blocks": len(blocks),
                "newly_inferenced_blocks": newly_inferenced_blocks,
                "llm_api_calls_made": llm_api_calls_made,
                "cache_hit_blocks": cache_hit_blocks,
                "reused_existing_blocks": reused_existing_blocks,
                "manual_translation_blocks": manual_translation_blocks,
                "protected_skip_blocks": protected_skip_blocks,
                "fallback_original_blocks": fallback_original_blocks,
                "translation_stage_skipped": bool(
                    skip_translation_stage and not job.config.only_roundtrip_preservation
                ),
                "reused_from_previous_provenance": reused_from_previous_provenance,
                "resumed": bool(resume or (job.eta_calibration or {}).get("was_resumed")),
                "shortened_regeneration_calls": shortened_regeneration_calls,
                "shortened_regeneration_accepted": shortened_regeneration_accepted,
                "shortened_regeneration_applied": shortened_regeneration_applied,
                "shortened_regeneration_errors": shortened_regeneration_errors,
                "shortened_regeneration_rejections": shortened_regeneration_rejections,
            }
            if active_reg_for_verify is not None and not job.is_mock_run:
                try:
                    verified_translation = newly_inferenced_blocks > 0
                    verified_launch = verified_translation or (
                        match_res_for_verify is not None
                        and getattr(match_res_for_verify, "match_status", None) == "matched"
                    )
                    if verified_launch or verified_translation:
                        self.model_registry.mark_runtime_verified(
                            active_reg_for_verify.registration_id,
                            launch_verified=verified_launch,
                            translation_verified=verified_translation,
                        )
                except Exception:
                    pass

            issues = _deduplicate_validation_issues(issues)
            job.processed_blocks = sum(
                1
                for block in blocks
                if block.status
                in (
                    BlockStatus.PROTECTED_SKIP,
                    BlockStatus.TRANSLATED,
                    BlockStatus.MANUALLY_EDITED,
                    BlockStatus.FALLBACK_ORIGINAL,
                )
            )
            self.db.replace_validation_issues_for_job(job.id, issues)
            mono_for_metrics = (
                final_dir / f"{doc.id}.ja.pdf"
                if work_mono and (final_dir / f"{doc.id}.ja.pdf").exists()
                else work_mono
            )
            dual_for_metrics = (
                final_dir / f"{doc.id}.dual.pdf"
                if work_dual and (final_dir / f"{doc.id}.dual.pdf").exists()
                else work_dual
            )
            def _on_layout_metric_page(done: int, total: int, p_idx: int) -> None:
                tracker.update(
                    "layout_metrics",
                    current=done,
                    total=total,
                    current_page=p_idx + 1,
                    processed_pages=done,
                    stage_detail=f"Stage 11: レイアウト・数式整合性検証中 ({done}/{total} ページ・P.{p_idx + 1})",
                )

            tracker.update(
                "layout_metrics",
                current=0,
                total=max(1, len(page_indices)),
                processed_pages=0,
                stage_detail="Stage 11: レイアウト・数式整合性レポートを作成中",
                force_save=True,
            )
            layout_regression_metrics = self._compute_layout_regression_report(
                doc=doc,
                blocks=blocks,
                page_indices=page_indices,
                mono_pdf_path=mono_for_metrics if (mono_for_metrics and mono_for_metrics.exists()) else None,
                dual_pdf_path=dual_for_metrics if (dual_for_metrics and dual_for_metrics.exists()) else None,
                progress_callback=_on_layout_metric_page,
            )
            fallback_breakdown = _compute_fallback_breakdown(blocks, issues)
            layout_summary = _extract_layout_regression_summary(layout_regression_metrics)
            job.execution_provenance["fallback_breakdown"] = fallback_breakdown
            if layout_summary is not None:
                job.execution_provenance["layout_summary"] = layout_summary
            report_path = final_dir / f"{doc.id}.report.json"
            report_payload = {
                "job_id": job.id,
                "document_id": doc.id,
                "original_filename": doc.original_filename,
                "original_sha256": doc.sha256_hash,
                "original_hash_unchanged": original_intact,
                "is_mock_translation": job.is_mock_run,
                "only_roundtrip_preservation": job.config.only_roundtrip_preservation,
                "retypeset_revision": job.retypeset_revision,
                "based_on_edit_revision": job.based_on_edit_revision,
                "based_on_protection_revision": job.based_on_protection_revision,
                "execution_provenance": job.execution_provenance,
                "applied_block_revisions": job.applied_block_revisions,
                "total_pages_processed": len(page_indices),
                "total_blocks": len(blocks),
                "translated_blocks": sum(
                    1 for b in blocks if b.status in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED)
                ),
                "protected_blocks": protected_skip_blocks,
                "fallback_original_blocks": fallback_original_blocks,
                "fallback_breakdown": fallback_breakdown,
                "validation_issues_count": len(issues),
                "validation_issues": [i.model_dump() for i in issues],
                "visual_preservation_reports": visual_reports,
                "layout_regression_metrics": layout_regression_metrics,
                "layout_summary": layout_summary,
            }
            report_path.write_text(
                json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            self.db.save_export_artifact(
                ExportArtifact(
                    id=f"art-{uuid.uuid4().hex[:10]}",
                    job_id=job.id,
                    document_id=doc.id,
                    artifact_type="validation_report_json",
                    file_path=str(report_path),
                    sha256_hash=compute_sha256(report_path),
                    file_size_bytes=report_path.stat().st_size,
                    is_finalized=True,
                    is_mock_translation=job.is_mock_run,
                )
            )

            job.processed_pages = len(page_indices)
            job.warning_count = len(issues)
            job.outputs_stale = False
            job.outputs_stale_reason = None
            has_fallbacks = any(b.status == BlockStatus.FALLBACK_ORIGINAL for b in blocks)

            tracker.finalize()
            if issues or has_fallbacks:
                job.transition_to(
                    JobState.COMPLETED_WITH_WARNINGS,
                    f"完了（要確認警告 {len(issues)} 件・原文保持フォールバックあり）",
                )
            else:
                job.transition_to(JobState.COMPLETED, "全工程正常完了")

            self.db.save_job(job)
            return job

        except TranslationConnectionError as exc:
            job.error_message = f"推論サーバー接続中断（再開可能）: {exc}"
            if job.can_transition_to(JobState.INTERRUPTED):
                job.transition_to(JobState.INTERRUPTED, "推論サーバー切断により一時停止")
            self.db.save_job(job)
            return job
        except Exception as exc:
            job.error_message = f"{type(exc).__name__}: {exc}"
            if job.can_transition_to(JobState.FAILED):
                job.transition_to(JobState.FAILED, f"エラー発生: {type(exc).__name__}")
            self.db.save_job(job)
            raise

    def retypeset_job(
        self,
        job_id: str,
        expected_edit_revision: int | None = None,
        allow_validation_warnings: bool = True,
        fail_stage_for_test: bool = False,
    ) -> dict[str, Any]:
        """Re-run Stages 10-13 without LLM calls under per-document exclusion."""
        job = self.db.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")
        with self.acquire_document_operation(job.document_id, "retypeset_job", job_id=job_id):
            return self._retypeset_job_unlocked(
                job_id=job_id,
                expected_edit_revision=expected_edit_revision,
                allow_validation_warnings=allow_validation_warnings,
                fail_stage_for_test=fail_stage_for_test,
            )

    def _retypeset_job_unlocked(
        self,
        job_id: str,
        expected_edit_revision: int | None = None,
        allow_validation_warnings: bool = True,
        fail_stage_for_test: bool = False,
    ) -> dict[str, Any]:
        staging_dir: Path | None = None
        prev_job_snapshot: Job | None = None
        try:
            job = self.db.get_job(job_id)
            if not job:
                raise KeyError(f"Job not found: {job_id}")
            prev_job_snapshot = job.model_copy(deep=True)
            doc = self.db.get_document(job.document_id)
            if not doc:
                raise KeyError(f"Document not found: {job.document_id}")

            if (
                expected_edit_revision is not None
                and doc.edit_revision != expected_edit_revision
            ):
                raise ValueError(
                    f"RevisionConflict: Document '{doc.id}' expected edit_revision={expected_edit_revision}, actual={doc.edit_revision}"
                )

            if not verify_original_unchanged(doc.safe_storage_path, doc.sha256_hash):
                raise RuntimeError("CRITICAL: Original PDF SHA-256 mismatch detected before retypeset!")

            page_indices = parse_page_range_spec(job.config.page_range_spec, doc.page_count)
            page_index_set = set(page_indices)
            manual_regions = self.db.list_protection_regions(doc.id)
            manual_by_page: dict[int, list[ProtectionRegion]] = {}
            for r in manual_regions:
                manual_by_page.setdefault(r.page_index, []).append(r)

            stored_blocks = [
                b for b in self.db.list_blocks(doc.id) if b.page_index in page_index_set
            ]
            # Work on deep copies so DB blocks are not mutated if staging fails
            working_blocks = [b.model_copy(deep=True) for b in stored_blocks]
            existing_issues = self.db.list_validation_issues(job.id)
            orig_status_by_id = {b.id: b.status for b in stored_blocks}
            orig_warnings_by_id = {b.id: list(b.warnings) for b in stored_blocks}
            reevaluated_scopes_by_block: dict[str, set[str]] = {}
            evaluated_visual_pages: set[int] = set()
            issues: list[ValidationIssue] = []
            requires_reparse_or_retranslate = False

            protection_changed = doc.protection_revision != job.based_on_protection_revision
            split_formula_bbox_by_spec = {
                s.id: s.snapped_bbox for s in self.db.list_block_splits(doc.id)
            }

            for blk in working_blocks:
                blk.warnings = []
                saved_trans = blk.translation_text
                saved_manual = blk.manual_translation_text
                saved_masked = blk.masked_source_text
                saved_items = list(blk.protected_items)
                prev_status = orig_status_by_id.get(blk.id, blk.status)

                if protection_changed and isinstance(self.pdf_adapter, NativePreservingAdapter):
                    self.pdf_adapter._apply_protection_and_masking(
                        blk,
                        manual_by_page.get(blk.page_index, []),
                        job.config,
                        sibling_formula_bbox=(
                            split_formula_bbox_by_spec.get(blk.split_spec_id)
                            if blk.split_spec_id and blk.split_role in ("top", "bottom")
                            else None
                        ),
                    )
                    blk.translation_text = saved_trans
                    blk.manual_translation_text = saved_manual
                    if blk.status == BlockStatus.PROTECTED_SKIP:
                        reevaluated_scopes_by_block.setdefault(blk.id, set()).update(
                            {"translation_validation", "typesetting", "protection_change"}
                        )
                    elif prev_status == BlockStatus.FALLBACK_ORIGINAL and not blk.needs_retranslation:
                        # Existing FALLBACK_ORIGINAL blocks not newly protected stay
                        # untouched so their original fallback reason is never overwritten.
                        blk.status = BlockStatus.FALLBACK_ORIGINAL
                    else:
                        reevaluated_scopes_by_block.setdefault(blk.id, set()).add("protection_change")
                        if saved_manual is not None:
                            blk.status = BlockStatus.MANUALLY_EDITED
                        elif saved_trans is not None and not blk.needs_retranslation:
                            blk.status = BlockStatus.TRANSLATED
                        else:
                            requires_reparse_or_retranslate = True
                            blk.needs_retranslation = True
                            blk.status = BlockStatus.FALLBACK_ORIGINAL
                            blk.warnings.append("UNTRANSLATED_AFTER_PROTECTION_CHANGE")
                            issues.append(
                                ValidationIssue(
                                    id=f"iss-{uuid.uuid4().hex[:10]}",
                                    job_id=job.id,
                                    document_id=doc.id,
                                    page_index=blk.page_index,
                                    block_id=blk.id,
                                    bbox=blk.bbox,
                                    code="UNTRANSLATED_AFTER_PROTECTION_CHANGE",
                                    severity=IssueSeverity.WARNING,
                                    message="保護領域の変更により翻訳対象となったブロックに訳文が存在しないため、LLM再推論を行わず原文を保持しました。",
                                    fallback_applied=True,
                                )
                            )
                elif blk.status == BlockStatus.PROTECTED_SKIP:
                    reevaluated_scopes_by_block.setdefault(blk.id, set()).update(
                        {"translation_validation", "typesetting", "protection_change"}
                    )
                elif blk.status == BlockStatus.PENDING or (
                    blk.needs_retranslation and saved_manual is None
                ):
                    requires_reparse_or_retranslate = True
                    blk.needs_retranslation = True
                    reevaluated_scopes_by_block.setdefault(blk.id, set()).add("protection_change")
                    blk.status = BlockStatus.FALLBACK_ORIGINAL
                    blk.warnings.append("UNTRANSLATED_AFTER_PROTECTION_CHANGE")
                    issues.append(
                        ValidationIssue(
                            id=f"iss-{uuid.uuid4().hex[:10]}",
                            job_id=job.id,
                            document_id=doc.id,
                            page_index=blk.page_index,
                            block_id=blk.id,
                            bbox=blk.bbox,
                            code="UNTRANSLATED_AFTER_PROTECTION_CHANGE",
                            severity=IssueSeverity.WARNING,
                            message="再翻訳待ちまたは未翻訳のブロックが残った状態で再組版されたため、該当箇所は原文を保持しています。",
                            fallback_applied=True,
                        )
                    )

                if blk.status in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED):
                    block_scopes = reevaluated_scopes_by_block.setdefault(blk.id, set())
                    block_scopes.update({"translation_validation", "protection_change"})
                    eff = blk.effective_translation
                    val_res = validate_translation_output(
                        source_text=blk.source_text,
                        masked_source_text=blk.masked_source_text or blk.source_text,
                        translated_text=eff or "",
                        protected_items=blk.protected_items,
                        finish_reason="stop",
                        unmasked_math_variables=blk.unmasked_math_variables,
                    )
                    if blk.status == BlockStatus.MANUALLY_EDITED:
                        blk.manual_validation_errors = list(val_res.error_codes)
                        blk.manual_validation_warnings = list(val_res.warning_codes)

                    is_empty_eff = eff is None or not eff.strip()
                    if not val_res.is_valid or val_res.findings:
                        if not allow_validation_warnings:
                            codes = [f.code for f in val_res.findings]
                            raise ValueError(
                                f"RetypesetValidationFailed: Block '{blk.id}' has validation findings {codes}"
                            )
                        should_fallback = not val_res.is_valid and (
                            blk.status != BlockStatus.MANUALLY_EDITED or is_empty_eff
                        )
                        for f in val_res.findings:
                            blk.warnings.append(f.code)
                            issues.append(
                                ValidationIssue(
                                    id=f"iss-{uuid.uuid4().hex[:10]}",
                                    job_id=job.id,
                                    document_id=doc.id,
                                    page_index=blk.page_index,
                                    block_id=blk.id,
                                    bbox=blk.bbox,
                                    code=f.code,
                                    severity=f.severity,
                                    message=f.message,
                                    details=f.details,
                                    fallback_applied=should_fallback,
                                )
                            )
                        if should_fallback:
                            blk.status = BlockStatus.FALLBACK_ORIGINAL
                            block_scopes.add("typesetting")
                    if (
                        blk.status == BlockStatus.TRANSLATED
                        and blk.translation_provenance == "shortened_regeneration"
                    ):
                        for old_iss in existing_issues:
                            if (
                                old_iss.block_id == blk.id
                                and old_iss.code == "SHORTENED_REGENERATION_APPLIED"
                                and _issue_matches_block(old_iss, blk)
                            ):
                                if "SHORTENED_REGENERATION_APPLIED" not in blk.warnings:
                                    blk.warnings.append("SHORTENED_REGENERATION_APPLIED")
                                issues.append(old_iss)
                                break

            next_rev = job.retypeset_revision + 1
            staging_dir = (
                self.config.runtime_dir / "working" / f"{job.id}_retypeset_rev{next_rev}"
            )
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)
            staging_dir.mkdir(parents=True, exist_ok=True)

            if fail_stage_for_test:
                raise RuntimeError("Simulated typesetting failure during retypeset staging")

            staging_mono = (
                staging_dir / f"{doc.id}.ja.pdf" if job.config.output_mono_pdf else None
            )
            staging_dual = (
                staging_dir / f"{doc.id}.dual.pdf" if job.config.output_dual_pdf else None
            )

            if not job.config.only_roundtrip_preservation:
                for b in working_blocks:
                    if b.status in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED):
                        reevaluated_scopes_by_block.setdefault(b.id, set()).add("typesetting")

            job.started_at = utc_now_iso()
            rt_tracker = _JobProgressTracker(self.db, job, is_retypeset=True)
            rt_tracker.set_plan(
                total_pages=len(page_indices),
                include_translation=False,
                output_mono=job.config.output_mono_pdf,
                output_dual=job.config.output_dual_pdf,
            )
            if job.can_transition_to(JobState.TYPESETTING):
                job.transition_to(JobState.TYPESETTING, "Stage 10-12: 手動修正のPDF再組版（LLM呼び出しなし）")
            rt_tracker.update(
                "typesetting",
                current=0,
                total=max(1, len(page_indices)),
                processed_pages=0,
                stage_detail="Stage 10: PDF再組版を開始中（LLM呼び出しなし）",
                force_save=True,
            )

            def _on_rt_typeset_or_export(stage: str, done: int, total: int, p_idx: int) -> None:
                label = "Stage 12: 見開き対訳PDF出力中" if stage == "exporting" else "Stage 10: PDF再組版中"
                rt_tracker.update(
                    stage,
                    current=done,
                    total=total,
                    current_page=p_idx + 1,
                    processed_pages=done,
                    stage_detail=f"{label} ({done}/{total} ページ・P.{p_idx + 1})",
                )

            rt_typeset_kwargs: dict[str, Any] = {
                "document": doc,
                "blocks": working_blocks,
                "page_indices": page_indices,
                "mono_output_path": staging_mono,
                "dual_output_path": staging_dual,
                "job_id": job.id,
                "job_config": job.config,
                "manual_regions": manual_regions,
            }
            if isinstance(self.pdf_adapter, NativePreservingAdapter):
                rt_typeset_kwargs["progress_callback"] = _on_rt_typeset_or_export
            working_blocks, typeset_issues = self.pdf_adapter.typeset_and_export(**rt_typeset_kwargs)
            for ts_iss in typeset_issues:
                if ts_iss.block_id:
                    reevaluated_scopes_by_block.setdefault(ts_iss.block_id, set()).add(
                        _issue_check_scope(ts_iss.code)
                    )
            issues.extend(typeset_issues)

            visual_reports = []
            if staging_mono and staging_mono.exists():
                evaluated_visual_pages.update(page_indices)

                def _on_rt_verify_page(done: int, total: int, p_idx: int) -> None:
                    rt_tracker.update(
                        "visual_verify",
                        current=done,
                        total=total,
                        current_page=p_idx + 1,
                        processed_pages=done,
                        stage_detail=f"Stage 11: 数式・図表の視覚保持検証中 ({done}/{total} ページ・P.{p_idx + 1})",
                    )

                rt_tracker.update(
                    "visual_verify",
                    current=0,
                    total=max(1, len(page_indices)),
                    processed_pages=0,
                    stage_detail="Stage 11: 保護領域の視覚保持検証を実行中",
                    force_save=True,
                )
                rt_verify_kwargs: dict[str, Any] = {
                    "document": doc,
                    "output_pdf_path": staging_mono,
                    "blocks": working_blocks,
                    "page_indices": page_indices,
                    "manual_regions": manual_regions,
                    "is_roundtrip_only": job.config.only_roundtrip_preservation,
                }
                if isinstance(self.pdf_adapter, NativePreservingAdapter):
                    rt_verify_kwargs["progress_callback"] = _on_rt_verify_page
                v_reps = self.pdf_adapter.verify_preservation(**rt_verify_kwargs)
                for rep in v_reps:
                    visual_reports.append(
                        {
                            "page_index": rep.page_index,
                            "display_page": rep.page_index + 1,
                            "all_protected_regions_preserved": rep.all_protected_regions_preserved,
                            "non_translated_background_diff_ratio": round(
                                rep.non_translated_background_diff_ratio, 6
                            ),
                            "full_page_diff_ratio": round(rep.full_page_diff_ratio, 6),
                            "semantic_accuracy_guaranteed": rep.semantic_accuracy_guaranteed,
                            "regions": [
                                {
                                    "region_id": r.region_id,
                                    "bbox_pt": r.bbox_pt,
                                    "max_channel_diff": r.max_channel_diff,
                                    "mean_abs_diff": round(r.mean_abs_diff, 6),
                                    "differing_pixel_ratio": round(r.differing_pixel_ratio, 6),
                                    "passed": r.passed,
                                    "note": r.note,
                                }
                                for r in rep.protected_region_results
                            ],
                        }
                    )
                    if not rep.all_protected_regions_preserved:
                        failing_regs = [
                            {
                                "region_id": r.region_id,
                                "bbox_pt": r.bbox_pt,
                                "differing_pixel_ratio": round(r.differing_pixel_ratio, 6),
                                "max_channel_diff": r.max_channel_diff,
                            }
                            for r in rep.protected_region_results
                            if not r.passed
                        ]
                        first_reg_id = failing_regs[0]["region_id"] if failing_regs else None
                        first_bbox = failing_regs[0]["bbox_pt"] if failing_regs else None
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job.id,
                                document_id=doc.id,
                                page_index=rep.page_index,
                                block_id=first_reg_id
                                if (first_reg_id and ":block-" in str(first_reg_id))
                                else None,
                                bbox=first_bbox,
                                code="VISUAL_PRESERVATION_DIFF_DETECTED",
                                severity=IssueSeverity.WARNING,
                                message=f"ページ {rep.page_index + 1} の保護領域（{first_reg_id or '背景'}）に視覚差分が検出されました。",
                                details={
                                    "background_diff_ratio": round(
                                        rep.non_translated_background_diff_ratio, 6
                                    ),
                                    "failing_regions": failing_regs,
                                },
                            )
                        )

            original_intact = verify_original_unchanged(doc.safe_storage_path, doc.sha256_hash)
            if not original_intact:
                raise RuntimeError("CRITICAL: Original PDF hash changed during retypeset!")

            issues = _reconcile_retypeset_issues_and_warnings(
                existing_issues=existing_issues,
                new_issues=issues,
                working_blocks=working_blocks,
                evaluated_page_indices=page_index_set,
                reevaluated_scopes_by_block=reevaluated_scopes_by_block,
                evaluated_visual_pages=evaluated_visual_pages,
                orig_warnings_by_block=orig_warnings_by_id,
            )

            applied_revisions = {
                b.id: {
                    "source": (
                        "manual"
                        if b.manual_translation_text is not None
                        else ("model" if b.translation_text is not None else "original")
                    ),
                    "edit_revision": b.edit_revision,
                    "status": b.status.value,
                }
                for b in working_blocks
            }

            prov = dict(job.execution_provenance or {})
            prov["last_retypeset_revision"] = next_rev
            prov["last_retypeset_llm_calls_made"] = 0
            prov["manual_translation_blocks"] = sum(
                1 for b in working_blocks if b.status == BlockStatus.MANUALLY_EDITED
            )
            prov["protected_skip_blocks"] = sum(
                1 for b in working_blocks if b.status == BlockStatus.PROTECTED_SKIP
            )
            prov["fallback_original_blocks"] = sum(
                1 for b in working_blocks if b.status == BlockStatus.FALLBACK_ORIGINAL
            )
            job.execution_provenance = prov

            staging_report = staging_dir / f"{doc.id}.report.json"
            def _on_rt_layout_page(done: int, total: int, p_idx: int) -> None:
                rt_tracker.update(
                    "layout_metrics",
                    current=done,
                    total=total,
                    current_page=p_idx + 1,
                    processed_pages=done,
                    stage_detail=f"Stage 11: レイアウト・数式整合性検証中 ({done}/{total} ページ・P.{p_idx + 1})",
                )

            rt_tracker.update(
                "layout_metrics",
                current=0,
                total=max(1, len(page_indices)),
                processed_pages=0,
                stage_detail="Stage 11: レイアウト・数式整合性レポートを作成中",
                force_save=True,
            )
            layout_regression_metrics = self._compute_layout_regression_report(
                doc=doc,
                blocks=working_blocks,
                page_indices=page_indices,
                mono_pdf_path=staging_mono if (staging_mono and staging_mono.exists()) else None,
                dual_pdf_path=staging_dual if (staging_dual and staging_dual.exists()) else None,
                progress_callback=_on_rt_layout_page,
            )
            fallback_breakdown = _compute_fallback_breakdown(working_blocks, issues)
            layout_summary = _extract_layout_regression_summary(layout_regression_metrics)
            prov["fallback_breakdown"] = fallback_breakdown
            if layout_summary is not None:
                prov["layout_summary"] = layout_summary
            job.execution_provenance = prov
            report_payload = {
                "job_id": job.id,
                "document_id": doc.id,
                "original_filename": doc.original_filename,
                "original_sha256": doc.sha256_hash,
                "original_hash_unchanged": original_intact,
                "is_mock_translation": job.is_mock_run,
                "only_roundtrip_preservation": job.config.only_roundtrip_preservation,
                "retypeset_revision": next_rev,
                "based_on_edit_revision": doc.edit_revision,
                "based_on_protection_revision": doc.protection_revision,
                "applied_block_revisions": applied_revisions,
                "execution_provenance": job.execution_provenance,
                "llm_calls_made": 0,
                "total_pages_processed": len(page_indices),
                "total_blocks": len(working_blocks),
                "translated_blocks": sum(
                    1
                    for b in working_blocks
                    if b.status in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED)
                ),
                "protected_blocks": sum(
                    1 for b in working_blocks if b.status == BlockStatus.PROTECTED_SKIP
                ),
                "fallback_original_blocks": sum(
                    1 for b in working_blocks if b.status == BlockStatus.FALLBACK_ORIGINAL
                ),
                "fallback_breakdown": fallback_breakdown,
                "validation_issues_count": len(issues),
                "validation_issues": [i.model_dump() for i in issues],
                "visual_preservation_reports": visual_reports,
                "layout_regression_metrics": layout_regression_metrics,
                "layout_summary": layout_summary,
            }
            staging_report.write_text(
                json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )

            # Staging succeeded completely -> atomically promote artifacts to outputs/{job.id}/
            final_dir = self.config.runtime_dir / "outputs" / job.id
            final_dir.mkdir(parents=True, exist_ok=True)
            new_artifacts: list[ExportArtifact] = []

            if staging_mono and staging_mono.exists():
                final_mono = final_dir / f"{doc.id}.ja.pdf"
                shutil.copy2(staging_mono, final_mono)
                art_type = (
                    "roundtrip_pdf"
                    if job.config.only_roundtrip_preservation
                    else "mono_ja_pdf"
                )
                new_artifacts.append(
                    ExportArtifact(
                        id=f"art-{uuid.uuid4().hex[:10]}",
                        job_id=job.id,
                        document_id=doc.id,
                        artifact_type=art_type,
                        file_path=str(final_mono),
                        sha256_hash=compute_sha256(final_mono),
                        file_size_bytes=final_mono.stat().st_size,
                        is_finalized=True,
                        is_mock_translation=job.is_mock_run,
                    )
                )

            if staging_dual and staging_dual.exists():
                final_dual = final_dir / f"{doc.id}.dual.pdf"
                shutil.copy2(staging_dual, final_dual)
                new_artifacts.append(
                    ExportArtifact(
                        id=f"art-{uuid.uuid4().hex[:10]}",
                        job_id=job.id,
                        document_id=doc.id,
                        artifact_type="dual_bilingual_pdf",
                        file_path=str(final_dual),
                        sha256_hash=compute_sha256(final_dual),
                        file_size_bytes=final_dual.stat().st_size,
                        is_finalized=True,
                        is_mock_translation=job.is_mock_run,
                    )
                )

            final_report = final_dir / f"{doc.id}.report.json"
            shutil.copy2(staging_report, final_report)
            new_artifacts.append(
                ExportArtifact(
                    id=f"art-{uuid.uuid4().hex[:10]}",
                    job_id=job.id,
                    document_id=doc.id,
                    artifact_type="validation_report_json",
                    file_path=str(final_report),
                    sha256_hash=compute_sha256(final_report),
                    file_size_bytes=final_report.stat().st_size,
                    is_finalized=True,
                    is_mock_translation=job.is_mock_run,
                )
            )

            self.db.save_blocks(doc.id, working_blocks)
            self.db.replace_validation_issues_for_job(job.id, issues)
            self.db.replace_export_artifacts_for_job(job.id, new_artifacts)

            job.retypeset_revision = next_rev
            job.based_on_edit_revision = doc.edit_revision
            job.based_on_protection_revision = doc.protection_revision
            job.applied_block_revisions = applied_revisions
            job.original_hash_verified = original_intact
            job.warning_count = len(issues)

            untranslated_remaining = [
                b
                for b in working_blocks
                if b.status == BlockStatus.PENDING
                or (
                    b.needs_retranslation
                    and b.status != BlockStatus.PROTECTED_SKIP
                    and b.manual_translation_text is None
                )
            ]
            if untranslated_remaining or requires_reparse_or_retranslate:
                job.outputs_stale = True
                job.outputs_stale_reason = (
                    f"未翻訳または再翻訳待ちのブロックが {len(untranslated_remaining)} 件残った状態で再組版されました"
                    "（未翻訳箇所は原文のまま保持されています）。完全な翻訳成果物にするには「ブロック再翻訳」または新規翻訳を実行してから再組版してください。"
                )
            else:
                job.outputs_stale = False
                job.outputs_stale_reason = None

            has_fallbacks = any(
                b.status == BlockStatus.FALLBACK_ORIGINAL for b in working_blocks
            )
            rt_tracker.finalize()
            if issues or has_fallbacks or untranslated_remaining or requires_reparse_or_retranslate:
                job.transition_to(
                    JobState.COMPLETED_WITH_WARNINGS,
                    (
                        f"暫定再組版完了（rev {next_rev}・未翻訳 {len(untranslated_remaining)} 件残存・要再翻訳）"
                        if untranslated_remaining
                        else f"再組版完了（rev {next_rev}・要確認警告 {len(issues)} 件）"
                    ),
                )
            else:
                job.transition_to(
                    JobState.COMPLETED,
                    f"再組版完了（rev {next_rev}・LLM呼び出し0回）",
                )

            self.db.save_job(job)
            return {
                "job": job,
                "artifacts": new_artifacts,
                "issues": issues,
                "requires_reparse_or_retranslate": requires_reparse_or_retranslate,
                "llm_calls_made": 0,
            }
        except Exception:
            if prev_job_snapshot is not None:
                self.db.save_job(prev_job_snapshot)
            raise
        finally:
            if staging_dir and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    def _translate_and_validate_single_block(
        self,
        job: Job,
        doc: Document,
        block: Block,
        translator: TranslationAdapter,
        glossary_entries: list[GlossaryEntry],
        context_hint: str | None,
        history_window: list[HistoryPair],
        issues: list[ValidationIssue],
    ) -> tuple[str, int]:
        """Translate a single block with cache lookup, 10-point validation,
        up to 2 retries (including sentence-level re-splitting), and strict
        fallback-to-original if still invalid.
        """
        llm_calls = 0

        def _counted(**kw: Any) -> Any:
            nonlocal llm_calls
            llm_calls += 1
            return translator.translate_segment(**kw)

        block.warnings = _clear_transient_block_warnings(block.warnings)
        masked_src, preprocessing_version = _resolve_block_llm_input(block, job.config)
        masking_version = (
            INLINE_MASK_VERSION_STANDALONE_VAR
            if job.config.protect_isolated_math_vars
            else INLINE_MASK_VERSION_LEGACY
        )
        cache_key = compute_translation_cache_key(
            masked_source_text=masked_src,
            model_id=job.config.model_id or "",
            model_name=job.config.model_name,
            model_hash=job.config.model_sha256 or "",
            quantization=job.config.quantization,
            prompt_version=translator.prompt_version,
            source_lang=job.config.source_lang,
            target_lang=job.config.target_lang,
            form=job.config.form,
            glossary_entries=glossary_entries,
            context=context_hint,
            history=history_window,
            protected_items=block.protected_items,
            adapter_version=translator.adapter_version,
            is_mock=translator.is_mock,
            preprocessing_version=preprocessing_version,
            masking_version=masking_version,
        )

        cached = self.db.get_cached_translation(
            cache_key,
            expected_is_mock=translator.is_mock,
        )
        if cached is not None:
            val_res = validate_translation_output(
                source_text=block.source_text,
                masked_source_text=masked_src,
                translated_text=cached["model_output_text"],
                protected_items=block.protected_items,
                finish_reason="stop",
                unmasked_math_variables=block.unmasked_math_variables,
            )
            if val_res.is_valid:
                block.translation_text = cached["model_output_text"]
                block.status = BlockStatus.TRANSLATED
                block.needs_retranslation = False
                for w_find in val_res.findings:
                    if w_find.code not in block.warnings:
                        block.warnings.append(w_find.code)
                    issues.append(
                        ValidationIssue(
                            id=f"iss-{uuid.uuid4().hex[:10]}",
                            job_id=job.id,
                            document_id=doc.id,
                            page_index=block.page_index,
                            block_id=block.id,
                            bbox=block.bbox,
                            code=w_find.code,
                            severity=w_find.severity,
                            message=w_find.message,
                            details=w_find.details,
                            fallback_applied=False,
                        )
                    )
                block.translation_provenance = "cache_hit"
                block.translation_is_mock = bool(cached.get("is_mock", translator.is_mock))
                return "cache_hit", 0

        max_attempts = 3  # Initial attempt + up to 2 retries (Section 11)
        last_val_res = None

        for attempt in range(1, max_attempts + 1):
            if attempt > 1:
                job.retry_count += 1

            # On retry 2+, if resplit was recommended or paragraph is long, translate sentence by sentence
            use_sentence_split = (
                attempt >= 2
                and (
                    (last_val_res is not None and last_val_res.recommend_resplit)
                    or len(masked_src) > 450
                )
            )

            try:
                if use_sentence_split:
                    sentences = split_paragraph_preserving_placeholders(
                        masked_src, max_segment_chars=250
                    )
                    seg_outputs: list[str] = []
                    combined_finish = "stop"
                    for s_seg in sentences:
                        resp = _counted(
                            source_text=s_seg,
                            source_lang=job.config.source_lang,
                            target_lang=job.config.target_lang,
                            form=job.config.form,
                            context=context_hint if attempt == 1 else None,
                            history=None,
                            glossary_entries=glossary_entries,
                            context_budget_tokens=job.config.context_length,
                        )
                        seg_outputs.append(resp.translated_text)
                        if resp.finish_reason == "length":
                            combined_finish = "length"
                    candidate_text = "".join(seg_outputs)
                    finish_reason = combined_finish
                else:
                    try:
                        resp = _counted(
                            source_text=masked_src,
                            source_lang=job.config.source_lang,
                            target_lang=job.config.target_lang,
                            form=job.config.form,
                            context=context_hint if attempt == 1 else None,
                            history=history_window if attempt == 1 else None,
                            glossary_entries=glossary_entries,
                            context_budget_tokens=job.config.context_length,
                        )
                        candidate_text = resp.translated_text
                        finish_reason = resp.finish_reason
                    except ValueError:
                        # Single paragraph exceeded token budget -> split into sentences
                        sentences = split_paragraph_preserving_placeholders(
                            masked_src, max_segment_chars=300
                        )
                        seg_outputs = []
                        combined_finish = "stop"
                        for s_seg in sentences:
                            r_seg = _counted(
                                source_text=s_seg,
                                source_lang=job.config.source_lang,
                                target_lang=job.config.target_lang,
                                form=job.config.form,
                                context=None,
                                history=None,
                                glossary_entries=glossary_entries,
                                context_budget_tokens=job.config.context_length,
                            )
                            seg_outputs.append(r_seg.translated_text)
                            if r_seg.finish_reason == "length":
                                combined_finish = "length"
                        candidate_text = "".join(seg_outputs)
                        finish_reason = combined_finish
            except TranslationConnectionError:
                raise

            val_res = validate_translation_output(
                source_text=block.source_text,
                masked_source_text=masked_src,
                translated_text=candidate_text,
                protected_items=block.protected_items,
                finish_reason=finish_reason,
                unmasked_math_variables=block.unmasked_math_variables,
            )
            last_val_res = val_res

            if val_res.is_valid:
                block.translation_text = candidate_text
                block.status = BlockStatus.TRANSLATED
                block.needs_retranslation = False
                self.db.put_cached_translation(
                    cache_key=cache_key,
                    model_output_text=candidate_text,
                    model_id=job.config.model_id or "",
                    model_name=job.config.model_name,
                    model_hash=job.config.model_sha256 or "",
                    quantization=job.config.quantization,
                    is_mock=translator.is_mock,
                )
                # Record any non-fatal warnings (e.g., numeric formatting notice)
                for w_find in val_res.findings:
                    block.warnings.append(w_find.code)
                    issues.append(
                        ValidationIssue(
                            id=f"iss-{uuid.uuid4().hex[:10]}",
                            job_id=job.id,
                            document_id=doc.id,
                            page_index=block.page_index,
                            block_id=block.id,
                            bbox=block.bbox,
                            code=w_find.code,
                            severity=w_find.severity,
                            message=w_find.message,
                            details=w_find.details,
                            fallback_applied=False,
                        )
                    )
                block.translation_provenance = "llm_inference"
                block.translation_is_mock = translator.is_mock
                return "llm_inference", llm_calls

        # All attempts (initial + 2 retries) failed validation!
        # Section 11: Never delete placeholders to fake repair. Keep original source and record issue.
        block.translation_text = None
        block.status = BlockStatus.FALLBACK_ORIGINAL
        block.needs_retranslation = False
        block.translation_is_mock = translator.is_mock
        if last_val_res:
            for f in last_val_res.findings:
                block.warnings.append(f.code)
                issues.append(
                    ValidationIssue(
                        id=f"iss-{uuid.uuid4().hex[:10]}",
                        job_id=job.id,
                        document_id=doc.id,
                        page_index=block.page_index,
                        block_id=block.id,
                        bbox=block.bbox,
                        code=f.code,
                        severity=f.severity,
                        message=f"{f.message}（最大再試行回数超過のため原文を保持しました）",
                        details=f.details,
                        fallback_applied=True,
                    )
                )
        block.translation_provenance = "fallback_original"
        return "fallback_original", llm_calls
