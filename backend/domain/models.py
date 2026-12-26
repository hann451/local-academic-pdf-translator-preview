"""Core domain models and validation schemas for PaperBridge Local.

Implements all entities required by Section 14 and Section 15:
Document, Page, Block, ProtectionRegion, Translation, Glossary, Job,
ValidationIssue, ExportArtifact, and SystemDiagnostics.
"""

from __future__ import annotations

import enum
import hashlib
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_source_text_hash(text: str) -> str:
    """Return a deterministic SHA-256 hex digest of an extracted block text."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class BlockKind(str, enum.Enum):
    TITLE = "title"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    CAPTION = "caption"
    ISOLATED_FORMULA = "isolated_formula"
    FIGURE = "figure"
    TABLE = "table"
    REFERENCE = "reference"
    HEADER_FOOTER = "header_footer"
    UNKNOWN = "unknown"


class BlockStatus(str, enum.Enum):
    PENDING = "pending"
    PROTECTED_SKIP = "protected_skip"
    TRANSLATING = "translating"
    TRANSLATED = "translated"
    MANUALLY_EDITED = "manually_edited"
    FALLBACK_ORIGINAL = "fallback_original"
    FAILED = "failed"


class ProtectionMode(str, enum.Enum):
    DO_NOT_TRANSLATE = "do_not_translate"
    TRANSLATE_AS_BODY = "translate_as_body"
    PROTECT_AS_FORMULA = "protect_as_formula"
    PROTECT_AS_FIGURE = "protect_as_figure"


class JobState(str, enum.Enum):
    CREATED = "created"
    PREFLIGHT = "preflight"
    PARSING = "parsing"
    AWAITING_REVIEW = "awaiting_review"
    TRANSLATING = "translating"
    VALIDATING = "validating"
    TYPESETTING = "typesetting"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed_with_warnings"
    FAILED = "failed"
    CANCELED = "canceled"
    INTERRUPTED = "interrupted"


VALID_JOB_TRANSITIONS: dict[JobState, set[JobState]] = {
    JobState.CREATED: {
        JobState.PREFLIGHT,
        JobState.CANCELED,
        JobState.FAILED,
    },
    JobState.PREFLIGHT: {
        JobState.PARSING,
        JobState.FAILED,
        JobState.CANCELED,
        JobState.INTERRUPTED,
    },
    JobState.PARSING: {
        JobState.AWAITING_REVIEW,
        JobState.TRANSLATING,
        JobState.TYPESETTING,
        JobState.FAILED,
        JobState.CANCELED,
        JobState.INTERRUPTED,
    },
    JobState.AWAITING_REVIEW: {
        JobState.TRANSLATING,
        JobState.TYPESETTING,
        JobState.CANCELED,
        JobState.FAILED,
    },
    JobState.TRANSLATING: {
        JobState.VALIDATING,
        JobState.FAILED,
        JobState.CANCELED,
        JobState.INTERRUPTED,
    },
    JobState.VALIDATING: {
        JobState.TYPESETTING,
        JobState.TRANSLATING,
        JobState.FAILED,
        JobState.CANCELED,
        JobState.INTERRUPTED,
    },
    JobState.TYPESETTING: {
        JobState.TRANSLATING,
        JobState.COMPLETED,
        JobState.COMPLETED_WITH_WARNINGS,
        JobState.FAILED,
        JobState.CANCELED,
        JobState.INTERRUPTED,
    },
    JobState.INTERRUPTED: {
        JobState.PREFLIGHT,
        JobState.PARSING,
        JobState.TRANSLATING,
        JobState.VALIDATING,
        JobState.TYPESETTING,
        JobState.CANCELED,
        JobState.FAILED,
    },
    JobState.CANCELED: {
        JobState.TRANSLATING,
        JobState.PREFLIGHT,
    },
    JobState.FAILED: {
        JobState.PREFLIGHT,
        JobState.TRANSLATING,
    },
    JobState.COMPLETED: {
        JobState.TRANSLATING,
        JobState.TYPESETTING,
    },
    JobState.COMPLETED_WITH_WARNINGS: {
        JobState.TRANSLATING,
        JobState.TYPESETTING,
    },
}


class IssueSeverity(str, enum.Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ProtectedItemKind(str, enum.Enum):
    INLINE_FORMULA = "inline_formula"
    GREEK_OR_MATH_SYMBOL = "greek_or_math_symbol"
    SUB_SUPERSCRIPT = "sub_superscript"
    EQUATION_NUMBER = "equation_number"
    CITATION_REF = "citation_ref"
    URL_OR_DOI = "url_or_doi"
    USER_PROTECTED = "user_protected"


class ProtectedItem(BaseModel):
    placeholder: str = Field(..., description="Placeholder token such as {v1}")
    kind: ProtectedItemKind
    original_text: str
    bbox: list[float] | None = None
    font_name: str | None = None

    @field_validator("bbox")
    @classmethod
    def _validate_bbox(cls, v: list[float] | None) -> list[float] | None:
        if v is None:
            return None
        if len(v) != 4:
            raise ValueError("bbox must contain [x0, y0, x1, y1]")
        if v[2] < v[0] or v[3] < v[1]:
            raise ValueError(f"Invalid bbox coordinates: {v}")
        return [float(x) for x in v]


class InlineMathSubRun(BaseModel):
    """Per-character hierarchical script run inside InlineMathSpan.target_text (0-based offsets)."""

    start: int = Field(..., ge=0)
    end: int = Field(..., gt=0)
    role: Literal["super", "sub"]
    level: int = Field(..., ge=1)
    scale: float = Field(..., gt=0)
    dy_em: float


class InlineMathSpan(BaseModel):
    """Structured geometric/typographic annotation for an inline mathematical element
    (superscript, subscript, circumflex hat over base symbol, or radical vinculum overbar)
    extracted from the original PDF's span coordinates and vector drawings.
    """

    context_text: str = Field(
        ...,
        description="Normalized substring context in the block text (e.g. '𝑎2', '𝐿𝑐𝑙𝑠', 'ˆ𝜙', '√(𝑎2 + 𝑏2)')",
    )
    target_text: str = Field(
        ...,
        description="The specific substring within context_text that receives this styling (e.g. '2', '𝑐𝑙𝑠', 'ˆ', '(𝑎2 + 𝑏2)')",
    )
    role: Literal["super", "sub", "hat", "radicand", "standalone_var"]
    scale: float = Field(default=1.0, gt=0)
    dy_em: float = Field(
        default=0.0,
        description="Vertical offset relative to font_size_pt (negative = up, positive = down)",
    )
    overbar: bool = Field(
        default=False,
        description="Whether to draw a horizontal radical vinculum over target_text",
    )
    orig_overbar_bbox: list[float] | None = Field(
        default=None,
        description="Original PDF bbox [x0, y0, x1, y1] of the inline radical vinculum bar to clear on redaction",
    )
    ambiguous: bool = Field(
        default=False,
        description="True when conflicting super/sub/normal roles exist for this context in the block",
    )
    mask_occurrence_indices: list[int] | None = Field(
        default=None,
        description=(
            "Optional 0-based word-boundary occurrence indices in block.source_text "
            "where this span is geometry-confirmed as script (used to mask math variables "
            "like `a_t` without corrupting colliding prose stopwords like `starts at`)."
        ),
    )
    sub_runs: list[InlineMathSubRun] = Field(
        default_factory=list,
        description=(
            "Optional hierarchical per-character sub-runs within target_text when nested "
            "scripts (e.g., Level-1 subscript containing Level-2 sub-subscript) are present."
        ),
    )
    unrepresentable_reason: str | None = Field(
        default=None,
        description=(
            "Set when the inline math structure exceeds safely representable nesting/layout "
            "(e.g. nesting depth >= 3) so rendering falls back to the original PDF."
        ),
    )


class UnmaskedMathVariableCandidate(BaseModel):
    """High-confidence standalone math-italic single-letter variable left unmasked
    in `Block.masked_source_text` (e.g. when standalone protection is disabled or
    skipped by formula-overlap guards), tracked for non-blocking missing-variable warnings.
    """

    symbol: str = Field(..., min_length=1, max_length=2)
    source_start: int = Field(..., ge=0)
    source_end: int = Field(..., gt=0)
    context_excerpt: str = ""
    evidence_basis: str = ""


class ContinuationCandidate(BaseModel):
    counterpart_block_id: str
    direction: Literal["previous", "next"]
    relation: Literal[
        "same_page_cross_column",
        "adjacent_pages_two_column",
        "adjacent_pages_one_column",
    ]
    confidence: Literal["high", "review_candidate"]
    reasons: list[str] = Field(default_factory=list)
    use_as_context: bool = False


class Block(BaseModel):
    """Canonical block representation matching Section 15 schema."""

    id: str = Field(..., description="Format: document-id:page-N:block-M (1-indexed page in ID)")
    page_index: int = Field(..., ge=0, description="0-indexed internal page index")
    bbox: list[float] = Field(..., description="[x0, y0, x1, y1] in backend PDF top-left pt coordinates")
    kind: BlockKind = BlockKind.PARAGRAPH
    reading_order: int = Field(default=0, ge=0)
    column_index: int = Field(default=0, ge=0)
    source_text: str
    masked_source_text: str | None = None
    llm_input_text: str | None = Field(
        default=None,
        description=(
            "Preprocessed text sent to the LLM (e.g. geometry-validated line-break "
            "dehyphenation of masked_source_text). Leaves source_text, bbox, and "
            "masked_source_text untouched."
        ),
    )
    protected_items: list[ProtectedItem] = Field(default_factory=list)
    inline_math_spans: list[InlineMathSpan] = Field(default_factory=list)
    unmasked_math_variables: list[UnmaskedMathVariableCandidate] = Field(
        default_factory=list,
        description=(
            "Unmasked high-confidence standalone math variable occurrences tracked "
            "separately from `{vN}` placeholders for non-blocking `MATH_VARIABLE_MISSING` warnings."
        ),
    )
    continuation_candidates: list[ContinuationCandidate] = Field(default_factory=list)
    translation_text: str | None = None
    manual_translation_text: str | None = None
    status: BlockStatus = BlockStatus.PENDING
    warnings: list[str] = Field(default_factory=list)
    font_size_pt: float = Field(default=10.0, gt=0)
    fitted_font_size_pt: float | None = None
    is_uncertain_region: bool = False
    protection_source: str = Field(default="auto", description="'auto' | 'manual' | 'none'")
    semantic_category: str = Field(
        default="body",
        description="Academic layout role: 'title' | 'author' | 'affiliation' | 'email_or_contact' | 'publishing_metadata' | 'running_header' | 'running_footer' | 'reference_heading' | 'reference' | 'abstract' | 'keywords' | 'acknowledgements' | 'section_heading' | 'body' | 'caption' | 'formula' | 'figure' | 'table'",
    )
    protection_reason: str | None = Field(
        default=None,
        description="Human-readable reason for protection or override (e.g. '自動：論文タイトル')",
    )
    protection_rule_id: str | None = Field(
        default=None,
        description="Rule ID that triggered auto-protection (e.g. 'RULE_FRONTMATTER_TITLE')",
    )
    protection_confidence: str = Field(
        default="high",
        description="'high' | 'review_candidate'",
    )
    user_protection_override: str | None = Field(
        default=None,
        description="Explicit user block-level override: 'force_translate' | 'force_protect' | None",
    )
    split_spec_id: str | None = Field(
        default=None,
        description="ID of the BlockSplitSpec that produced this child block, if split",
    )
    split_role: Literal["top", "formula", "bottom"] | None = Field(
        default=None,
        description="Role of a split child block within its parent raw block ('top' | 'formula' | 'bottom')",
    )
    parent_block_id: str | None = Field(
        default=None,
        description="Original parent block ID from which this split child was derived",
    )
    parent_bbox: list[float] | None = Field(
        default=None,
        description="Original parent raw block bbox [x0, y0, x1, y1]",
    )
    parent_source_hash: str | None = Field(
        default=None,
        description="SHA-256 hash of the original parent block source_text",
    )
    source_text_hash: str | None = Field(
        default=None,
        description="SHA-256 hash of this block's own source_text",
    )
    needs_retranslation: bool = Field(
        default=False,
        description="True when block content or processing unit changed via split/re-merge and requires retranslation",
    )
    translation_provenance: str = Field(
        default="none",
        description="'llm_inference' | 'shortened_regeneration' | 'cache_hit' | 'manual_edit' | 'reused_block' | 'protected_skip' | 'fallback_original' | 'none'",
    )
    translation_is_mock: bool = Field(
        default=False,
        description="True when translation_text was generated by a mock translator (never reused in real runs)",
    )
    edit_revision: int = Field(default=0, ge=0)
    manual_validation_errors: list[str] = Field(default_factory=list)
    manual_validation_warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ensure_source_text_hash(self) -> "Block":
        if self.source_text_hash is None:
            self.source_text_hash = compute_source_text_hash(self.source_text)
        return self

    @field_validator("bbox")
    @classmethod
    def _check_bbox(cls, v: list[float]) -> list[float]:
        if len(v) != 4:
            raise ValueError("bbox must have 4 elements [x0, y0, x1, y1]")
        x0, y0, x1, y1 = (float(x) for x in v)
        if x1 < x0 or y1 < y0:
            raise ValueError(f"bbox x1>=x0 and y1>=y0 required, got {v}")
        return [x0, y0, x1, y1]

    @property
    def display_page_number(self) -> int:
        """1-indexed page number for UI display."""
        return self.page_index + 1

    @property
    def effective_translation(self) -> str | None:
        """Manual edit takes precedence over model translation."""
        if self.manual_translation_text is not None:
            return self.manual_translation_text
        return self.translation_text


class ProtectionRegion(BaseModel):
    """Manual or detected protection region on a page (Section 7 & 8)."""

    id: str
    document_id: str
    page_index: int = Field(..., ge=0)
    bbox: list[float] = Field(..., description="[x0, y0, x1, y1] in backend PDF top-left pt coordinates")
    mode: ProtectionMode
    source: str = Field(default="manual", description="'manual' or 'auto'")
    note: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)

    @field_validator("bbox")
    @classmethod
    def _check_bbox(cls, v: list[float]) -> list[float]:
        if len(v) != 4:
            raise ValueError("bbox must have 4 elements [x0, y0, x1, y1]")
        x0, y0, x1, y1 = (float(x) for x in v)
        if x1 <= x0 or y1 <= y0:
            raise ValueError(f"ProtectionRegion bbox must have positive area: {v}")
        return [x0, y0, x1, y1]


BlockSplitRole = Literal["top", "formula", "bottom"]
BlockSplitAppliedStatus = Literal[
    "applied",
    "pending_ambiguous",
    "pending_missing",
    "pending_changed",
]


def _validate_positive_bbox(v: list[float], label: str) -> list[float]:
    if len(v) != 4:
        raise ValueError(f"{label} must have 4 elements [x0, y0, x1, y1]")
    x0, y0, x1, y1 = (float(x) for x in v)
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"{label} must have positive area: {v}")
    return [x0, y0, x1, y1]


class BlockSplitSpec(BaseModel):
    """Persistent drag-selection rule that splits a mixed formula/prose raw block."""

    id: str
    document_id: str
    page_index: int = Field(..., ge=0)
    requested_bbox: list[float]
    snapped_bbox: list[float]
    operation_mode: Literal["split_and_protect_formula"] = "split_and_protect_formula"
    parent_block_id: str | None = None
    parent_bbox: list[float]
    parent_source_hash: str
    parent_source_preview: str = ""
    include_equation_number: bool = True
    applied_status: BlockSplitAppliedStatus = "applied"
    status_reason: str | None = None
    note: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)

    @field_validator("requested_bbox")
    @classmethod
    def _check_req_bbox(cls, v: list[float]) -> list[float]:
        return _validate_positive_bbox(v, "requested_bbox")

    @field_validator("snapped_bbox")
    @classmethod
    def _check_snapped_bbox(cls, v: list[float]) -> list[float]:
        return _validate_positive_bbox(v, "snapped_bbox")

    @field_validator("parent_bbox")
    @classmethod
    def _check_parent_bbox(cls, v: list[float]) -> list[float]:
        return _validate_positive_bbox(v, "parent_bbox")


class BlockSplitPreviewPart(BaseModel):
    """Preview item for one resulting part of a candidate block split."""

    role: BlockSplitRole
    kind: BlockKind
    will_protect: bool
    bbox: list[float]
    source_text: str
    label_ja: str


class BlockSplitPreviewResult(BaseModel):
    """Server-verified candidate preview or rejection explanation before saving a BlockSplitSpec."""

    valid: bool
    document_id: str
    page_index: int = Field(..., ge=0)
    protection_revision: int = Field(default=0, ge=0)
    parse_revision: int = Field(default=0, ge=0)
    requested_bbox: list[float]
    snapped_bbox: list[float] | None = None
    equation_number_candidate_bbox: list[float] | None = None
    equation_number_text: str | None = None
    equation_number_auto_included: bool = False
    parent_block_id: str | None = None
    parent_bbox: list[float] | None = None
    parent_source_hash: str | None = None
    parent_signature: str | None = None
    parts: list[BlockSplitPreviewPart] = Field(default_factory=list)
    rejection_code: str | None = None
    rejection_reason: str | None = None
    retry_guidance: str | None = None
    warnings: list[str] = Field(default_factory=list)
    will_invalidate_manual_edits: bool = False
    affected_manual_block_ids: list[str] = Field(default_factory=list)
    has_active_job: bool = False


class Page(BaseModel):
    """Page metadata and coordinate box records (Section 8 & 15)."""

    document_id: str
    page_index: int = Field(..., ge=0, description="0-indexed internal representation")
    width_pt: float = Field(..., gt=0)
    height_pt: float = Field(..., gt=0)
    rotation_deg: int = Field(default=0)
    media_box: list[float] = Field(..., min_length=4, max_length=4)
    crop_box: list[float] = Field(..., min_length=4, max_length=4)
    has_extractable_text: bool = True
    is_scanned_like: bool = False
    cid_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    column_count: int = Field(default=1, ge=1)

    @property
    def display_page_number(self) -> int:
        return self.page_index + 1

    @field_validator("rotation_deg")
    @classmethod
    def _validate_rotation(cls, v: int) -> int:
        norm = v % 360
        if norm not in (0, 90, 180, 270):
            raise ValueError(f"Page rotation must be a multiple of 90, got {v}")
        return norm


class Document(BaseModel):
    """Registered PDF document metadata (Section 15)."""

    id: str
    original_filename: str
    safe_storage_path: str
    sha256_hash: str
    file_size_bytes: int = Field(..., ge=0)
    page_count: int = Field(..., ge=0)
    is_encrypted: bool = False
    is_corrupted: bool = False
    is_scanned_pdf: bool = False
    extractable_Sync_status: str = "ok"
    unsupported_reason: str | None = None
    protection_revision: int = Field(default=0, ge=0)
    edit_revision: int = Field(default=0, ge=0)
    parse_revision: int = Field(default=0, ge=0)
    pages: list[Page] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now_iso)


class GlossaryEntry(BaseModel):
    source: str = Field(..., min_length=1)
    target: str = Field(..., min_length=1)
    notes: str | None = None


class Glossary(BaseModel):
    id: str
    name: str
    source_lang: str = "en"
    target_lang: str = "ja"
    version: int = Field(default=1, ge=1)
    entries: list[GlossaryEntry] = Field(default_factory=list)
    updated_at: str = Field(default_factory=utc_now_iso)


class Translation(BaseModel):
    """Separated record of model translation vs manual edit (Section 15)."""

    id: str
    block_id: str
    document_id: str
    source_text: str
    masked_source_text: str
    model_output_text: str | None = None
    manual_edit_text: str | None = None
    model_name: str
    quantization: str = "unknown"
    is_mock: bool = False
    cache_key: str
    attempt_count: int = 1
    used_fallback_original: bool = False
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class ValidationIssue(BaseModel):
    """Detailed validation or typesetting issue (Section 11, 12, 15)."""

    id: str
    job_id: str
    document_id: str
    page_index: int = Field(..., ge=0)
    block_id: str | None = None
    bbox: list[float] | None = None
    code: str
    severity: IssueSeverity
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    fallback_applied: bool = False
    created_at: str = Field(default_factory=utc_now_iso)

    @property
    def display_page_number(self) -> int:
        return self.page_index + 1


class ExportArtifact(BaseModel):
    """Generated PDF or report artifact (Section 14 & 15)."""

    id: str
    job_id: str
    document_id: str
    artifact_type: str = Field(
        ...,
        description="'mono_ja_pdf' | 'dual_bilingual_pdf' | 'roundtrip_pdf' | 'validation_report_json'",
    )
    file_path: str
    sha256_hash: str
    file_size_bytes: int
    is_finalized: bool = True
    is_mock_translation: bool = False
    created_at: str = Field(default_factory=utc_now_iso)


class TranslationJobConfig(BaseModel):
    page_range_spec: str | None = Field(
        default=None, description="1-indexed page range e.g. '1,3-5' or None for all"
    )
    source_lang: str = "en"
    target_lang: str = "ja"
    form: str = Field(default="plain", pattern="^(plain|polite)$")
    model_id: str | None = None
    model_name: str = "plamo-3-translate-0.8b-Q4_K_M"
    model_sha256: str | None = None
    quantization: str = "Q4_K_M"
    context_length: int = Field(default=8192, ge=1024, le=32768)
    translate_captions: bool = True
    translate_tables: bool = False
    translate_references: bool = False
    translate_figures: bool = False
    min_font_size_pt: float = Field(default=8.0, ge=6.0, le=14.0)
    glossary_id: str | None = None
    output_mono_pdf: bool = True
    output_dual_pdf: bool = True
    only_roundtrip_preservation: bool = False
    pause_for_review: bool = False
    use_mock_translator: bool = False
    allow_pending_splits: bool = False
    normalize_line_break_hyphens: bool = True
    protect_isolated_math_vars: bool = True


class Job(BaseModel):
    """Job state and progress tracking (Section 14 & 15)."""

    id: str
    document_id: str
    state: JobState = JobState.CREATED
    current_stage: str = "created"
    config: TranslationJobConfig = Field(default_factory=TranslationJobConfig)
    total_pages: int = 0
    processed_pages: int = 0
    total_blocks: int = 0
    processed_blocks: int = 0
    progress_percent: float = 0.0
    stage_code: str = "created"
    stage_detail: str | None = None
    substage_current: int = 0
    substage_total: int = 0
    current_page: int = 0
    retry_count: int = 0
    warning_count: int = 0
    error_message: str | None = None
    original_sha256: str = ""
    original_hash_verified: bool = True
    is_mock_run: bool = False
    cancel_requested: bool = False
    glossary_version_used: int | None = None
    retypeset_revision: int = Field(default=0, ge=0)
    based_on_edit_revision: int = Field(default=0, ge=0)
    based_on_protection_revision: int = Field(default=0, ge=0)
    outputs_stale: bool = False
    outputs_stale_reason: str | None = None
    applied_block_revisions: dict[str, dict[str, Any]] = Field(default_factory=dict)
    execution_provenance: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    started_at: str | None = None
    completed_at: str | None = None
    estimated_remaining_seconds: float | None = None
    eta_low_seconds: float | None = None
    eta_high_seconds: float | None = None
    eta_basis: str | None = None
    eta_calibration: dict[str, Any] = Field(default_factory=dict)
    recovered_from_state: str | None = None

    def can_transition_to(self, next_state: JobState) -> bool:
        return next_state in VALID_JOB_TRANSITIONS.get(self.state, set())

    def transition_to(self, next_state: JobState, stage_description: str | None = None) -> None:
        if not self.can_transition_to(next_state):
            raise ValueError(
                f"Invalid job state transition: {self.state.value} -> {next_state.value}"
            )
        self.state = next_state
        self.stage_code = next_state.value
        if stage_description:
            self.current_stage = stage_description
        self.updated_at = utc_now_iso()
        if next_state in (JobState.COMPLETED, JobState.COMPLETED_WITH_WARNINGS):
            self.completed_at = self.updated_at
            self.progress_percent = 100.0
            self.estimated_remaining_seconds = 0.0
            self.eta_low_seconds = 0.0
            self.eta_high_seconds = 0.0
            if self.total_pages > 0:
                self.processed_pages = max(self.processed_pages, self.total_pages)
        elif next_state in (JobState.FAILED, JobState.CANCELED, JobState.INTERRUPTED):
            self.estimated_remaining_seconds = None
            self.eta_low_seconds = None
            self.eta_high_seconds = None
            self.eta_basis = None


class JobSummary(BaseModel):
    """Lightweight job summary for recent job listing and startup restoration."""

    id: str
    document_id: str
    document_filename: str | None = None
    state: JobState
    stage_code: str
    progress_percent: float
    total_pages: int
    processed_pages: int
    is_active: bool = False
    is_mock_run: bool = False
    recovered_from_state: str | None = None
    created_at: str
    updated_at: str
    started_at: str | None = None
    completed_at: str | None = None


class SystemDiagnostics(BaseModel):
    """Initial diagnostics information (Section 13.A)."""

    os_name: str
    os_version: str
    cpu_name: str
    cpu_cores: int
    cpu_threads: int
    ram_total_mb: int
    gpu_name: str
    gpu_vram_mb: int
    gpu_driver_version: str
    python_version: str
    pdf_engine_primary: str
    babeldoc_installed: bool
    babeldoc_version: str | None = None
    babeldoc_assets_cached: bool = False
    japanese_font_available: bool = False
    japanese_font_path: str | None = None
    llama_server_url: str
    llama_connection_status: str = Field(
        default="not_connected",
        description="'connected' | 'server_unreachable' | 'model_not_found' | 'model_load_failed'",
    )
    loaded_model_name: str | None = None
    llama_model_path: str | None = None
    llama_build_info: str | None = None
    llama_compute_backend: str = Field(
        default="unknown",
        description="Verified compute backend e.g. 'Vulkan GPU (ggml-vulkan.dll)' | 'CPU' | 'unknown'",
    )
    llama_server_pid: int | None = None
    loopback_only_enforced: bool = True
    active_registration_id: str | None = None
    active_catalog_model_id: str | None = None
    active_model_display_name: str | None = None
    active_model_file_path: str | None = None
    active_model_status: str | None = None
    running_server_model_path: str | None = None
    model_server_match_status: str = "unknown"
    model_server_match_message: str | None = None
    model_server_mismatch: bool = False
    app_version: str | None = None


class FormulaClusterCandidate(BaseModel):
    """Image-detected display formula cluster candidate on a page."""

    bbox: list[float] = Field(..., description="[x0, y0, x1, y1] in pt")
    height_pt: float
    column_index: int = Field(default=0, ge=0)
    height_ratio_to_median: float


class FormulaBlockCountMetrics(BaseModel):
    """Metric 1: Consistency between image-detected tall formula clusters and extracted formula blocks."""

    dpi: int = 150
    median_line_height_pt: float = 0.0
    height_ratio_threshold: float = 1.45
    image_formula_cluster_count: int = 0
    extracted_formula_block_count: int = 0
    count_diff: int = 0
    needs_visual_review: bool = False
    image_clusters: list[FormulaClusterCandidate] = Field(default_factory=list)
    extracted_formula_block_ids: list[str] = Field(default_factory=list)
    excluded_heading_clusters: int = 0
    excluded_non_formula_regions: int = 0


class NumericPreservationBreakdown(BaseModel):
    """Multiplicity-aware numeric and unit token comparison breakdown."""

    source_token_count: int = 0
    target_token_count: int = 0
    matched_token_count: int = 0
    preservation_ratio: float = 1.0
    missing_tokens: list[str] = Field(default_factory=list)
    extra_tokens: list[str] = Field(default_factory=list)


class NumericPreservationMetrics(BaseModel):
    """Metric 2: Preservation of comma-grouped numbers, decimals, and unit-attached numeric tokens."""

    source_token_count: int = 0
    target_token_count: int = 0
    matched_token_count: int = 0
    preservation_ratio: float = 1.0
    missing_tokens: list[str] = Field(default_factory=list)
    extra_tokens: list[str] = Field(default_factory=list)
    page_extraction: NumericPreservationBreakdown
    body_blocks_masking: NumericPreservationBreakdown
    body_blocks_output: NumericPreservationBreakdown | None = None
    page_output: NumericPreservationBreakdown | None = None
    needs_visual_review: bool = False


class ColumnOrderInversion(BaseModel):
    """Detected reading-order column regression (e.g. col 1 -> col 0)."""

    prev_block_id: str
    curr_block_id: str
    prev_col: int
    curr_col: int
    bbox: list[float]


class ColumnOrderMonotonicityMetrics(BaseModel):
    """Metric 3: Monotonicity of reading order across detected page columns."""

    detected_column_count: int = Field(default=1, ge=1)
    is_monotonic: bool = True
    inversion_count: int = 0
    inversions: list[ColumnOrderInversion] = Field(default_factory=list)
    evaluated_block_count: int = 0
    excluded_full_width_count: int = 0
    column_centers_pt: list[float] = Field(default_factory=list)
    column_sequence: list[int] = Field(default_factory=list)


class ProtectedBlockMisalignment(BaseModel):
    """Coordinate drift or missing placement for an untranslated protected block."""

    block_id: str
    target: Literal["mono", "dual", "provided"]
    orig_bbox: list[float]
    output_bbox: list[float] | None = None
    dx: float = 0.0
    dy: float = 0.0
    dw: float = 0.0
    dh: float = 0.0
    iou: float = 0.0
    reason: str = ""


class ProtectedOverlapPair(BaseModel):
    """Overlap detected between a protected block and an adjacent translated body block."""

    protected_block_id: str
    neighbor_block_id: str
    relation: Literal["above", "below"]
    target: Literal["mono", "dual", "provided"]
    overlap_area_pt2: float
    vertical_overlap_pt: float
    protected_bbox: list[float]
    neighbor_bbox: list[float]


class ProtectedOrderInversion(BaseModel):
    """Vertical order inversion between a protected block and its adjacent body block."""

    protected_block_id: str
    neighbor_block_id: str
    expected_relation: Literal["above", "below"]
    target: Literal["mono", "dual", "provided"]
    actual_gap_pt: float
    protected_bbox: list[float]
    neighbor_bbox: list[float]


class ProtectedAbnormalGap(BaseModel):
    """Excessive vertical gap between a protected block and an adjacent body block."""

    protected_block_id: str
    neighbor_block_id: str
    relation: Literal["above", "below"]
    target: Literal["mono", "dual", "provided"]
    orig_gap_pt: float
    output_gap_pt: float
    gap_delta_pt: float
    protected_bbox: list[float]
    neighbor_bbox: list[float]


class ProtectedBlockAlignmentMetrics(BaseModel):
    """Metric 4: Coordinate stability and adjacent body alignment of untranslated protected blocks."""

    checked_protected_blocks: int = 0
    misaligned_blocks: list[ProtectedBlockMisalignment] = Field(default_factory=list)
    overlapping_pairs: list[ProtectedOverlapPair] = Field(default_factory=list)
    order_inversions: list[ProtectedOrderInversion] = Field(default_factory=list)
    abnormal_gaps: list[ProtectedAbnormalGap] = Field(default_factory=list)
    all_aligned: bool = True
    checked_targets: list[str] = Field(default_factory=list)


class PageLayoutRegressionMetrics(BaseModel):
    """Aggregated 4-metric regression report for a single page."""

    page_index: int = Field(..., ge=0)
    display_page_number: int = Field(..., ge=1)
    formula_block_count: FormulaBlockCountMetrics
    numeric_preservation: NumericPreservationMetrics
    column_order: ColumnOrderMonotonicityMetrics
    protected_alignment: ProtectedBlockAlignmentMetrics | None = None
    needs_visual_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)


class LayoutRegressionReport(BaseModel):
    """Document-level summary of the 4 mechanical layout/math regression metrics."""

    schema_version: str = "1.0"
    document_id: str | None = None
    original_filename: str | None = None
    total_pages_evaluated: int = 0
    flagged_pages: list[int] = Field(default_factory=list)
    flagged_page_indices: list[int] = Field(default_factory=list)
    summary: dict[str, Any] = Field(default_factory=dict)
    pages: list[PageLayoutRegressionMetrics] = Field(default_factory=list)
