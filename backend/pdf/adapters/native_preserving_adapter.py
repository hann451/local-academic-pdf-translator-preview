"""Native Preserving PDF Engine Adapter (Section 6, 7, 8, 12).

Implements all 13 PDF processing stages natively using PyMuPDF and OFL Japanese fonts
(`NotoSerifJP-VF.ttf` / `NotoSansJP-VF.ttf`), without requiring any unauthorized external
asset download.

Key guarantees:
1. Original PDF is never modified (verified by SHA-256 before and after).
2. Non-translated elements (isolated equations, figures, tables, references, manual
   protection regions) remain untouched native PDF vector/glyph objects.
3. Inline equations, Greek letters, sub/superscripts, equation numbers, citations, and
   URLs/DOIs are masked as `{v1}`, `{v2}`, ... in `Block.masked_source_text` and tracked
   in `Block.protected_items`.
4. Japanese typesetting applies Kinsoku Shori (line-start/line-end prohibition rules),
   never shrinks below `min_font_size_pt` (default 8.0pt), never overlaps protected
   elements, and never deletes overflowing translations—instead falling back to original
   for that block and emitting a `TYPESETTING_OVERFLOW_FALLBACK` warning.
"""

from __future__ import annotations

import logging
import re
import shutil
import statistics
import unicodedata
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pymupdf

logger = logging.getLogger(__name__)

from backend.config import AppConfig
from backend.domain.models import (
    Block,
    BlockKind,
    BlockSplitPreviewResult,
    BlockSplitRole,
    BlockSplitSpec,
    BlockStatus,
    Document,
    InlineMathSpan,
    InlineMathSubRun,
    IssueSeverity,
    ProtectedItem,
    ProtectedItemKind,
    ProtectionMode,
    ProtectionRegion,
    TranslationJobConfig,
    UnmaskedMathVariableCandidate,
    ValidationIssue,
    compute_source_text_hash,
)
from backend.pdf.adapters.base import PdfEngineAdapter
from backend.pdf.coordinates import bbox_intersection_ratio, bbox_iou
from backend.translation.validation.validator import find_placeholder_variant_tokens
from backend.pdf.splitting import (
    SplitExecutionOutcome,
    build_raw_page_candidates,
    evaluate_drag_split_candidate,
    match_split_specs_to_page_candidates,
)
from backend.pdf.validation.preflight import verify_original_unchanged
from backend.pdf.validation.visual_diff import (
    PageVisualComparisonReport,
    compare_protected_regions_visually,
)
from backend.pdf.hyphenation import (
    DocumentTokenInventory,
    LineBreakHyphenEdit,
    build_document_token_inventory,
    detect_line_break_hyphen_edits,
    project_line_break_edits_to_masked,
)
from backend.pdf.inline_math_vars import (
    collect_unmasked_math_candidates,
    extract_standalone_math_variable_spans,
    is_block_eligible_for_standalone_math_vars,
)
from backend.translation.continuation import attach_continuation_candidates

# Kinsoku Shori character sets (Section 12)
KINSOKU_LINE_START_PROHIBITED = set(
    "、。，．・：；？！゛゜´｀¨＾￣＿ヽヾゝゞ〃仝々〆〇ー—‐／＼〜‖｜…‥’”）〕］｝〉》」』】°′″℃％‰)]},.:;?!"
)
KINSOKU_LINE_END_PROHIBITED = set("‘“（〔［｛〈《「『【([{$￥£€")

# Patterns for inline math, Greek symbols, sub/superscripts, citations, URLs/DOIs
_URL_DOI_RE = re.compile(
    r"(?:https?://\S+|doi:\s*10\.\d{4,9}/[-._;()/:A-Za-z0-9]+|10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)",
    re.IGNORECASE,
)
_EQUATION_REFERENCE_RE = re.compile(
    r"\b(?:Eq(?:uation)?\.?\s*)\(\d+(?:\.\d+)*[a-z]?\)",
    re.IGNORECASE,
)
_KNOWN_MATH_FUNCS = (
    r"(?:arcsin|arccos|arctan|sinh|cosh|tanh|sin|cos|tan|cot|sec|csc"
    r"|log|ln|lg|exp|lim|sup|inf|max|min|arg\s*max|arg\s*min"
    r"|det|dim|ker|rank|diag|sgn|sign|erf|cov|var|Prob|Pr"
    r"|MSE|MAE|RMSE|BCE|KL|IoU|sqrt)"
)
_SMP_OR_GREEK_OR_OP = r"[\U0001d400-\U0001d7ff\u0370-\u03ff∇∂∑∏∐∫∬∭∮√]"
_HAT_CHARS = r"[\u02c6\u0302]"
_VS_CHARS = r"\ufe00\ufe01"
_SUBSUP_TAIL = (
    r"(?:\s*[_^]\s*(?:\{[^}]+\}|[0-9A-Za-z\u0370-\u03ff\U0001d400-\U0001d7ff+\-()∗]+))*"
)
_PROSE_SHORT_WORDS = (
    r"(?:in|of|on|to|at|by|or|as|is|it|we|be|do|no|so|up|us|an|if|he|me|my|go|am)"
)
_PROSE_STOPWORD_SET: frozenset[str] = frozenset(_PROSE_SHORT_WORDS[3:-1].split("|")) | {
    "the",
    "and",
    "for",
    "not",
    "but",
    "are",
    "was",
    "has",
    "had",
    "can",
    "may",
    "out",
    "off",
    "per",
    "via",
}
_WORD_MATH_CHAR_RE = re.compile(r"[A-Za-z0-9\U0001d400-\U0001d7ff]")

# Font-family regexes for decoding legacy TeX PDF font encodings (OT1 / OML / OMS)
# where PyMuPDF extracts glyphs at slots 0x00..0x1F as raw C0 control characters
# when a ToUnicode CMap is missing or incomplete. Delimiter extension fonts
# (txex/cmex/mtex/txexs/txsya/b/c) are explicitly excluded so brace/bracket delimiter
# detection in `_is_pure_math_delimiter_block` remains intact.
_TEX_DELIMITER_EXT_FONT_RE = re.compile(
    r"(?:^|[+_-])(?:cmex|mtex[bh]?|txex|txexs|txsya|txsyb|txsyc)\d*(?:$|[+_-])",
    re.IGNORECASE,
)
_TEX_OML_FONT_RE = re.compile(
    r"(?:^|[+_-])(?:cmmi|cmmib|lmmi|lmmib|txmia?|pxmi|rtxmi|zplmi|zptmi|eurm)\d*(?:$|[+_-])",
    re.IGNORECASE,
)
_TEX_OT1_FONT_RE = re.compile(
    r"(?:^|[+_-])(?:cmr|cmbx|cmti|cmsl|lmr|lmbx|lmti|txr|txb|txi|pxr|rtxr)\d*(?:$|[+_-])",
    re.IGNORECASE,
)
_TEX_OMS_FONT_RE = re.compile(
    r"(?:^|[+_-])(?:cmsy|lmsy|pxsy|rtxsy|txsy(?!a|b|c))\d*(?:$|[+_-])",
    re.IGNORECASE,
)
# MathTime math-italic fonts (RMTMI/RMTMIB/MTMI/MTMIB) use a non-OML slot layout
# where 0x02/0x03 differ from standard OML (OML 0x02 is Θ, 0x08 is Φ).
# Contextual evidence from WiFree IEEE PDF (MathTime fonts):
# - 0x03 in RMTMIB: "where \x03 = diag{λ1...} are nonnegative eigenspectrum parameters" -> Λ
# - 0x02 in RMTMIB: eigenvector matrix in "K_T \x02T = \x02T \x03T" (Eq. 12) -> Φ
# Only these two verified slots are mapped; other slots are NOT speculatively mapped
# and remain protected via `_is_tex_math_ctrl_preserved_font`.
_TEX_MATHTIME_ITALIC_FONT_RE = re.compile(
    r"(?:^|[+_-])(?:r?mtmib?)\d*(?:$|[+_-])",
    re.IGNORECASE,
)
_TEX_AMS_MATH_FONT_RE = re.compile(
    r"(?:^|[+_-])(?:msam|msbm|eufm)\d*(?:$|[+_-])",
    re.IGNORECASE,
)
_TEX_STMARY_FONT_RE = re.compile(
    r"(?:^|[+_-])stmary(?:rd)?\d*(?:$|[+_-])",
    re.IGNORECASE,
)


def _is_tex_math_ctrl_preserved_font(font_name: str) -> bool:
    """Return True for TeX math/delimiter fonts (OML, OMS, MathTime italic/delimiter,
    delimiter-ext, msam/msbm/eufm, stmary) whose unmapped C0/control slots represent
    math symbols and must never be stripped.
    """
    if not font_name:
        return False
    return bool(
        _TEX_DELIMITER_EXT_FONT_RE.search(font_name)
        or _TEX_OML_FONT_RE.search(font_name)
        or _TEX_OMS_FONT_RE.search(font_name)
        or _TEX_MATHTIME_ITALIC_FONT_RE.search(font_name)
        or _TEX_AMS_MATH_FONT_RE.search(font_name)
        or _TEX_STMARY_FONT_RE.search(font_name)
    )

# Verified slot subset for MathTime math-italic fonts (RMTMI/RMTMIB/MTMI/MTMIB).
# Evidence from WiFree IEEE PDF: 0x02 -> Φ (eigenvector matrix in Eq. 12: K_T ΦT = ΦT ΛT),
# 0x03 -> Λ ("where Λ = diag{λ1...} are nonnegative eigenspectrum parameters").
# Do not add unverified slots here.
_TEX_MATHTIME_ITALIC_SYMBOLS: dict[int, str] = {
    0x02: "Φ",
    0x03: "Λ",
}

_TEX_OML_OT1_UPPER_GREEK: dict[int, str] = {
    0x00: "Γ",
    0x01: "Δ",
    0x02: "Θ",
    0x03: "Λ",
    0x04: "Ξ",
    0x05: "Π",
    0x06: "Σ",
    0x07: "Υ",
    0x08: "Φ",
    0x09: "Ψ",
    0x0A: "Ω",
}
_TEX_OML_LOWER_GREEK: dict[int, str] = {
    0x0B: "α",
    0x0C: "β",
    0x0D: "γ",
    0x0E: "δ",
    0x0F: "ϵ",
    0x10: "ζ",
    0x11: "η",
    0x12: "θ",
    0x13: "ι",
    0x14: "κ",
    0x15: "λ",
    0x16: "μ",
    0x17: "ν",
    0x18: "ξ",
    0x19: "π",
    0x1A: "ρ",
    0x1B: "σ",
    0x1C: "τ",
    0x1D: "υ",
    0x1E: "φ",
    0x1F: "χ",
}
_TEX_OT1_LIGATURES: dict[int, str] = {
    0x0B: "ff",
    0x0C: "fi",
    0x0D: "fl",
    0x0E: "ffi",
    0x0F: "ffl",
    0x10: "ı",
    0x11: "ȷ",
}
_TEX_OMS_SYMBOLS: dict[int, str] = {
    0x00: "−",
    0x01: "⋅",
    0x02: "×",
    0x03: "∗",
    0x04: "÷",
    0x05: "⋄",
    0x06: "±",
    0x07: "∓",
    0x08: "⊕",
    0x09: "⊖",
    0x0A: "⊗",
    0x0B: "⊘",
    0x0C: "⊙",
    0x0D: "○",
    0x0E: "∘",
    0x0F: "∙",
    0x10: "≍",
    0x11: "≡",
    0x12: "⊆",
    0x13: "⊇",
    0x14: "≤",
    0x15: "≥",
    0x16: "⪯",
    0x17: "⪰",
    0x18: "∼",
    0x19: "≈",
    0x1A: "⊂",
    0x1B: "⊃",
    0x1C: "≪",
    0x1D: "≫",
    0x1E: "≺",
    0x1F: "≻",
}

ABSOLUTE_MIN_FONT_SIZE_PT: float = 6.5


def resolve_effective_min_font_size(
    min_font_size: float,
    source_font_size: float | None = None,
) -> float:
    """Resolve the minimum Japanese font size for a block.

    Body paragraphs (>= `min_font_size`, default 8.0pt) keep `min_font_size` so
    readability is never degraded. Smaller elements such as <8pt figure axis labels
    are allowed to shrink down to their original `source_font_size`, floored by
    `ABSOLUTE_MIN_FONT_SIZE_PT` (6.5pt), and never below `source_font_size` itself
    when `source_font_size >= ABSOLUTE_MIN_FONT_SIZE_PT`.
    """
    if source_font_size is None or source_font_size <= 0.0:
        return float(min_font_size)
    return round(
        max(ABSOLUTE_MIN_FONT_SIZE_PT, min(float(min_font_size), float(source_font_size))),
        2,
    )


def _estimate_non_subscript_mode_font_size(lines: list[dict]) -> float | None:
    """Compute character-count-weighted mode font size excluding subscript/superscript spans.

    Falls back to all non-whitespace spans if every span in the lines looks like a
    subscript/superscript, and returns None when no text spans exist.
    """
    weighted_non_sub: dict[float, int] = {}
    weighted_all: dict[float, int] = {}
    for line in lines:
        spans = line.get("spans", [])
        if not spans:
            continue
        line_sizes = [
            float(s.get("size", 0.0))
            for s in spans
            if str(s.get("text", "")).strip() and float(s.get("size", 0.0)) > 0.0
        ]
        if not line_sizes:
            continue
        max_line_size = max(line_sizes)
        for s in spans:
            t = str(s.get("text", "")).replace("\xa0", " ")
            non_ws_len = sum(1 for ch in t if not ch.isspace())
            if non_ws_len <= 0:
                continue
            sz = float(s.get("size", 0.0))
            if sz <= 0.0:
                continue
            bucket = round(sz, 1)
            weighted_all[bucket] = weighted_all.get(bucket, 0) + non_ws_len
            flags = int(s.get("flags", 0))
            is_sub_or_sup = bool(flags & 1) or (
                sz < max_line_size * 0.78 and non_ws_len <= 16
            )
            if not is_sub_or_sup:
                weighted_non_sub[bucket] = weighted_non_sub.get(bucket, 0) + non_ws_len

    counts = weighted_non_sub or weighted_all
    if not counts:
        return None
    # Tie-break toward the larger font size so main body text wins over smaller noise.
    return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]


def _is_disallowed_control_codepoint(cp: int) -> bool:
    """Return True for C0/DEL/C1 control codepoints excluding standard whitespace (\\t, \\n, \\r)."""
    return (
        (cp < 0x20 and cp not in (0x09, 0x0A, 0x0D))
        or cp == 0x7F
        or (0x0080 <= cp <= 0x009F)
    )


def _is_isolated_control_at(
    text: str,
    idx: int,
    *,
    left_boundary_char: str | None = None,
    right_boundary_char: str | None = None,
) -> bool:
    """Return True iff `text[idx]` is an isolated disallowed control char adjacent to whitespace.

    Control characters sandwiched between non-whitespace (e.g. inside math `x\\x02y`)
    or attached to a non-whitespace token (`x\\x02 `, ` \\x02y`) return False so they are
    preserved for normal fallback instead of being silently dropped.
    """
    ch = text[idx]
    if not _is_disallowed_control_codepoint(ord(ch)):
        return False
    left_ch = text[idx - 1] if idx > 0 else left_boundary_char
    right_ch = text[idx + 1] if idx + 1 < len(text) else right_boundary_char
    left_ws_or_edge = left_ch is None or left_ch.isspace()
    right_ws_or_edge = right_ch is None or right_ch.isspace()
    has_adjacent_ws = (left_ch is not None and left_ch.isspace()) or (
        right_ch is not None and right_ch.isspace()
    )
    return left_ws_or_edge and right_ws_or_edge and has_adjacent_ws


def _normalize_extracted_span_text(
    text: str,
    font_name: str = "",
) -> str:
    """Normalize PDF span text during extraction: map TeX OML/OT1/OMS and verified
    MathTime italic control-slot glyphs to their corresponding Greek/math Unicode
    characters when identifiable from font metadata.
    """
    if not text:
        return ""
    cleaned = text.replace("\xa0", " ")
    if _TEX_DELIMITER_EXT_FONT_RE.search(font_name or ""):
        return cleaned

    is_mathtime_italic = bool(_TEX_MATHTIME_ITALIC_FONT_RE.search(font_name or ""))
    is_oml = not is_mathtime_italic and bool(_TEX_OML_FONT_RE.search(font_name or ""))
    is_ot1 = (
        not is_mathtime_italic
        and not is_oml
        and bool(_TEX_OT1_FONT_RE.search(font_name or ""))
    )
    is_oms = (
        not is_mathtime_italic
        and not is_oml
        and not is_ot1
        and bool(_TEX_OMS_FONT_RE.search(font_name or ""))
    )

    out: list[str] = []
    for ch in cleaned:
        cp = ord(ch)
        if is_mathtime_italic:
            if cp in _TEX_MATHTIME_ITALIC_SYMBOLS:
                out.append(_TEX_MATHTIME_ITALIC_SYMBOLS[cp])
                continue
        elif is_oml:
            if cp in _TEX_OML_OT1_UPPER_GREEK and not (cp in (0x09, 0x0A) and cleaned in ("\t", "\n", "\r\n")):
                out.append(_TEX_OML_OT1_UPPER_GREEK[cp])
                continue
            if cp in _TEX_OML_LOWER_GREEK and not (cp == 0x0D and cleaned in ("\r", "\r\n")):
                out.append(_TEX_OML_LOWER_GREEK[cp])
                continue
        elif is_ot1:
            if cp in _TEX_OML_OT1_UPPER_GREEK and not (cp in (0x09, 0x0A) and cleaned in ("\t", "\n", "\r\n")):
                out.append(_TEX_OML_OT1_UPPER_GREEK[cp])
                continue
            if cp in _TEX_OT1_LIGATURES:
                out.append(_TEX_OT1_LIGATURES[cp])
                continue
        elif is_oms:
            if cp in _TEX_OMS_SYMBOLS and not (cp in (0x09, 0x0A, 0x0D) and cleaned in ("\t", "\n", "\r", "\r\n")):
                out.append(_TEX_OMS_SYMBOLS[cp])
                continue
        out.append(ch)

    return "".join(out)


def _sanitize_minority_control_chars(
    text: str,
    *,
    preserved_chars: set[str] | frozenset[str] = frozenset(),
) -> tuple[str, list[dict[str, str]]]:
    """Strip unrenderable C0/DEL/C1 control characters ONLY when they are isolated
    (adjacent to whitespace and not sandwiched/attached to non-whitespace) AND form
    a strict minority (< 50%) of non-whitespace characters in `text`.
    Characters in `preserved_chars` (e.g., unmapped TeX math font glyphs) are never
    stripped so downstream glyph checks fall back safely.

    Returns `(sanitized_text, dropped_records)` where `dropped_records` lists each
    dropped control codepoint and its local line context.
    """
    if not text:
        return text, []
    non_ws_chars = [ch for ch in text if not ch.isspace()]
    if not non_ws_chars:
        return text, []
    ctrl_count = sum(1 for ch in non_ws_chars if _is_disallowed_control_codepoint(ord(ch)))
    if ctrl_count == 0 or ctrl_count >= len(non_ws_chars) * 0.5 or (len(non_ws_chars) - ctrl_count) < 1:
        return text, []

    dropped_records: list[dict[str, str]] = []
    sanitized_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        kept_chars: list[str] = []
        line_dropped = False
        for idx, ch in enumerate(line):
            if ch not in preserved_chars and _is_isolated_control_at(line, idx):
                dropped_records.append(
                    {
                        "codepoint": f"U+{ord(ch):04X}",
                        "context": line.strip()[:80],
                    }
                )
                line_dropped = True
                continue
            kept_chars.append(ch)
        if not line_dropped:
            sanitized_lines.append(line)
            continue
        filtered = "".join(kept_chars)
        # Collapse runs of spaces left by removing an isolated control token, preserving newline suffix
        line_body = filtered.rstrip("\r\n")
        line_end = filtered[len(line_body) :]
        line_body = re.sub(r" {2,}", " ", line_body).strip()
        sanitized_lines.append(f"{line_body}{line_end}")
    if not dropped_records:
        return text, []
    return "".join(sanitized_lines), dropped_records


def _span_boundary_gap_is_space(left_sp: dict, right_sp: dict) -> bool:
    """Return True when horizontal gap between adjacent spans implies whitespace."""
    lb = left_sp.get("bbox")
    rb = right_sp.get("bbox")
    if not (isinstance(lb, (list, tuple)) and len(lb) == 4 and isinstance(rb, (list, tuple)) and len(rb) == 4):
        return False
    min_sz = min(float(left_sp.get("size", 10.0)), float(right_sp.get("size", 10.0)))
    gap = float(rb[0]) - float(lb[2])
    return gap > max(1.2, min_sz * 0.22)


def _normalize_lines_for_extraction(
    raw_lines: list[dict],
    *,
    dropped_records_out: list[dict[str, str]] | None = None,
    emit_log: bool = True,
) -> list[dict]:
    """Return a shallow-copied list of line dicts whose span texts have TeX control-slot
    glyphs mapped to Unicode and minority isolated (whitespace-adjacent) unmapped control
    characters in non-math fonts stripped. TeX math font spans (OML/OMS, MathTime italic,
    delimiter-ext, msam/msbm/eufm, stmary) never have control characters stripped during extraction.
    """
    mapped_lines: list[dict] = []
    total_non_ws = 0
    unmapped_ctrl = 0
    for ln in raw_lines:
        new_spans: list[dict] = []
        for sp in ln.get("spans", []):
            font_name = str(sp.get("font", ""))
            mapped_txt = _normalize_extracted_span_text(
                str(sp.get("text", "")),
                font_name,
            )
            preserve_ctrl = _is_tex_math_ctrl_preserved_font(font_name)
            for ch in mapped_txt:
                if not ch.isspace():
                    total_non_ws += 1
                    if not preserve_ctrl and _is_disallowed_control_codepoint(ord(ch)):
                        unmapped_ctrl += 1
            sp_copy = dict(sp)
            sp_copy["text"] = mapped_txt
            new_spans.append(sp_copy)
        ln_copy = dict(ln)
        ln_copy["spans"] = new_spans
        mapped_lines.append(ln_copy)

    if (
        unmapped_ctrl > 0
        and total_non_ws > 0
        and unmapped_ctrl < total_non_ws * 0.5
        and (total_non_ws - unmapped_ctrl) >= 1
    ):
        dropped_records: list[dict[str, str]] = []
        for ln in mapped_lines:
            non_empty_indices = [
                i for i, sp in enumerate(ln["spans"]) if sp.get("text")
            ]
            for pos, sp_idx in enumerate(non_empty_indices):
                sp = ln["spans"][sp_idx]
                font_name = str(sp.get("font", ""))
                if _is_tex_math_ctrl_preserved_font(font_name):
                    continue
                txt = sp["text"]
                if not any(_is_disallowed_control_codepoint(ord(ch)) for ch in txt):
                    continue
                left_boundary: str | None = None
                if pos > 0:
                    prev_sp = ln["spans"][non_empty_indices[pos - 1]]
                    if _span_boundary_gap_is_space(prev_sp, sp):
                        left_boundary = " "
                    else:
                        left_boundary = prev_sp["text"][-1]
                right_boundary: str | None = None
                if pos + 1 < len(non_empty_indices):
                    next_sp = ln["spans"][non_empty_indices[pos + 1]]
                    if _span_boundary_gap_is_space(sp, next_sp):
                        right_boundary = " "
                    else:
                        right_boundary = next_sp["text"][0]

                out_chars: list[str] = []
                dropped_here = False
                for c_idx, ch in enumerate(txt):
                    if _is_isolated_control_at(
                        txt,
                        c_idx,
                        left_boundary_char=left_boundary,
                        right_boundary_char=right_boundary,
                    ):
                        dropped_records.append(
                            {
                                "codepoint": f"U+{ord(ch):04X}",
                                "font": font_name,
                                "context": txt.strip()[:80],
                            }
                        )
                        dropped_here = True
                        continue
                    out_chars.append(ch)
                if dropped_here:
                    sp["text"] = re.sub(r" {2,}", " ", "".join(out_chars))
        if dropped_records:
            if dropped_records_out is not None:
                dropped_records_out.extend(dropped_records)
            if emit_log:
                logger.warning(
                    "Dropped isolated unmapped control characters during PDF line extraction: %s",
                    [rec["codepoint"] for rec in dropped_records],
                )
    return mapped_lines


def _are_split_siblings(b1: Block, b2: Block) -> bool:
    """Return True when two blocks are split fragments of the same parent paragraph."""
    if b1.split_role is None or b2.split_role is None:
        return False
    if b1.split_spec_id is not None or b2.split_spec_id is not None:
        if b1.split_spec_id == b2.split_spec_id:
            return True
    if b1.parent_block_id is not None or b2.parent_block_id is not None:
        if b1.parent_block_id == b2.parent_block_id:
            return True
    return (
        b1.split_spec_id is None
        and b2.split_spec_id is None
        and b1.parent_block_id is None
        and b2.parent_block_id is None
    )


def _trim_bbox_avoiding_y_overlap(
    winner_bbox: list[float],
    loser_bboxes: list[list[float]],
    margin: float = 1.0,
) -> tuple[list[float] | None, bool, bool]:
    """Trim `winner_bbox` in the y-direction to remove bands overlapping `loser_bboxes`.

    Returns `(trimmed_bbox_or_None, trimmed_top, trimmed_bottom)`.
    """
    wx0, wy0, wx1, wy1 = (
        float(winner_bbox[0]),
        float(winner_bbox[1]),
        float(winner_bbox[2]),
        float(winner_bbox[3]),
    )
    trimmed_top = False
    trimmed_bottom = False
    for lb in loser_bboxes:
        lx0, ly0, lx1, ly1 = float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])
        if min(wx1, lx1) - max(wx0, lx0) <= 0.0:
            continue
        if min(wy1, ly1 + margin) - max(wy0, ly0 - margin) <= 0.0:
            continue
        top_y1 = min(wy1, ly0 - margin)
        bot_y0 = max(wy0, ly1 + margin)
        top_h = top_y1 - wy0
        bot_h = wy1 - bot_y0
        if top_h <= 0.0 and bot_h <= 0.0:
            return None, trimmed_top, trimmed_bottom
        if top_h >= bot_h:
            if top_y1 < wy1:
                trimmed_bottom = True
            wy1 = top_y1
        else:
            if bot_y0 > wy0:
                trimmed_top = True
            wy0 = bot_y0
    if wy1 <= wy0 or wx1 <= wx0:
        return None, trimmed_top, trimmed_bottom
    return [round(wx0, 2), round(wy0, 2), round(wx1, 2), round(wy1, 2)], trimmed_top, trimmed_bottom


ProtectedOrigin = Literal["formula", "figure", "table", "manual", "fallback_text"]

_MERGE_X_OVERLAP_MIN_PT: float = 5.0
_MERGE_Y_OVERLAP_MIN_PT: float = 4.5
_MERGE_INTERSECTION_RATIO_MIN: float = 0.10
_MERGE_IOU_MIN: float = 0.05
_STRICT_OVERLAP_INTERSECTION_RATIO_MIN: float = 0.20
_STRICT_OVERLAP_IOU_MIN: float = 0.08
_MERGE_PROTECTED_UNION_OCCUPANCY_MAX: float = 0.15
_MERGE_PROTECTED_INTERIOR_RATIO_MIN: float = 0.50
_MERGE_PROTECTED_EDGE_TOL_PT: float = 4.0
_MERGE_MIN_FONT_FLOOR_PT: float = 8.0


@dataclass(frozen=True)
class _ProtectedBoxEntry:
    """Protected bounding box tracked with its provenance for double-printing checks."""

    bbox: list[float]
    origin: ProtectedOrigin
    source_block_id: str | None = None


@dataclass
class _IntrinsicBlockEval:
    """Order-independent intrinsic extraction/glyph/math evaluation of a block."""

    render_ready_text: str
    dropped_ctrl_records: list[dict[str, str]]
    source_ref_font_size: float | None
    active_math_spans: list[InlineMathSpan]
    effective_min_font: float
    fit_initial_font: float


@dataclass
class _MergedComponentPlan:
    """Precomputed fragment-merge rendering plan for an overlapping non-sibling component."""

    ordered_blocks: list[Block]
    representative_block: Block
    excluded_duplicate_ids: set[str]
    union_bbox: list[float]
    merged_text: str
    merged_source_text: str
    active_math_spans: list[InlineMathSpan]
    fitted_size: float
    wrapped_lines: list[str]
    first_baseline_em: float
    vertical_slack_em: float
    effective_min_font: float
    fit_initial_font: float
    source_ref_font_size: float | None
    dropped_ctrl_by_block_id: dict[str, list[dict[str, str]]]


@dataclass
class _SeamSplitPlan:
    """Precomputed seam-split trimming and fitting plan for one block in a component."""

    fit_bbox: list[float]
    trimmed_top: bool
    trimmed_bot: bool
    seam_top_y: float | None
    seam_top_partner_id: str | None
    seam_bot_y: float | None
    seam_bot_partner_id: str | None
    fitted_size: float
    wrapped_lines: list[str]
    first_baseline_em: float
    vertical_slack_em: float
    phase1_fitted_size: float


@dataclass
class _ProvisionalTypesetItem:
    """Phase 1/2 provisional typesetting state with full re-fit metadata."""

    blk: Block
    fitted_size: float
    wrapped_lines: list[str]
    active_math_spans: list[InlineMathSpan]
    fit_bbox: list[float]
    first_baseline_em: float
    vertical_slack_em: float
    trimmed_top: bool
    trimmed_bot: bool
    orig_bbox: list[float]
    render_ready_text: str
    fit_initial_font: float
    phase1_fitted_size: float
    effective_min_font: float
    source_ref_font_size: float | None
    seam_top_y: float | None = None
    seam_top_partner_id: str | None = None
    seam_bot_y: float | None = None
    seam_bot_partner_id: str | None = None
    precheck0_obstacle_boxes: list[list[float]] = field(default_factory=list)
    was_protected_trimmed: bool = False
    protected_overlap_details: dict[str, Any] = field(default_factory=dict)
    trim_whiteout_rects: list[tuple[float, float, float, float]] = field(default_factory=list)
    source_text_for_checks: str | None = None
    merged_member_blocks: list[Block] = field(default_factory=list)
    merged_excluded_dup_ids: list[str] = field(default_factory=list)
    merged_union_bbox: list[float] | None = None
    line_height_factor: float = 1.32
    heading_rescue_details: dict[str, Any] | None = None
    paragraph_expand_details: dict[str, Any] | None = None
    paragraph_rescue_details: dict[str, Any] | None = None
    dropped_ctrl_records: list[dict[str, str]] = field(default_factory=list)
    joint_group_id: str | None = None


def _union_bboxes(bboxes: Sequence[Sequence[float]]) -> list[float]:
    """Return the tight [x0, y0, x1, y1] union of one or more bounding boxes."""
    return [
        round(min(float(b[0]) for b in bboxes), 2),
        round(min(float(b[1]) for b in bboxes), 2),
        round(max(float(b[2]) for b in bboxes), 2),
        round(max(float(b[3]) for b in bboxes), 2),
    ]


def _normalize_ws_source_for_containment(text: str) -> str:
    """Normalize source text whitespace, NFKC, and hyphen variants for containment checks."""
    norm = unicodedata.normalize("NFKC", text or "")
    norm = norm.replace("\u00ad", "").replace("\u2010", "-").replace("\u2011", "-")
    return re.sub(r"\s+", " ", norm).strip()


def _filter_contained_source_fragments(
    ordered_blocks: list[Block],
) -> tuple[list[Block], set[str]]:
    """Drop fragments whose `source_text` is contained in another fragment of the component.

    Preserves the y-order of surviving fragments; on exact duplicates keeps only the
    largest-area (then earliest) fragment so duplicate extractions are never double-joined.
    """
    if len(ordered_blocks) <= 1:
        return list(ordered_blocks), set()

    ws_forms = [_normalize_ws_source_for_containment(b.source_text) for b in ordered_blocks]
    compact_forms = [_normalize_for_source_match(b.source_text) for b in ordered_blocks]
    areas = [
        max(0.0, float(b.bbox[2]) - float(b.bbox[0]))
        * max(0.0, float(b.bbox[3]) - float(b.bbox[1]))
        for b in ordered_blocks
    ]

    excluded_ids: set[str] = set()
    for i, b_i in enumerate(ordered_blocks):
        s_i = ws_forms[i]
        c_i = compact_forms[i]
        if not s_i and not c_i:
            continue
        rank_i = (len(s_i), round(areas[i], 2), -i)
        for j, b_j in enumerate(ordered_blocks):
            if i == j:
                continue
            s_j = ws_forms[j]
            c_j = compact_forms[j]
            if not s_j and not c_j:
                continue
            if (s_i and s_i == s_j) or (c_i and c_i == c_j):
                rank_j = (len(s_j), round(areas[j], 2), -j)
                if rank_j > rank_i:
                    excluded_ids.add(b_i.id)
                    break
                continue
            contained_ws = False
            if s_i and s_j and len(s_i) < len(s_j):
                if len(s_i) >= 4:
                    contained_ws = s_i in s_j
                elif len(s_i) >= 2:
                    contained_ws = bool(
                        re.search(rf"(?<!\w){re.escape(s_i)}(?!\w)", s_j)
                    )
                elif bbox_intersection_ratio(b_i.bbox, b_j.bbox) >= 0.50:
                    contained_ws = bool(
                        re.search(rf"(?<!\w){re.escape(s_i)}(?!\w)", s_j)
                    )
            contained_compact = (
                bool(c_i and c_j)
                and len(c_i) < len(c_j)
                and len(c_i) >= 6
                and (c_i in c_j)
            )
            if contained_ws or contained_compact:
                excluded_ids.add(b_i.id)
                break

    kept = [b for b in ordered_blocks if b.id not in excluded_ids]
    if not kept:
        kept = [ordered_blocks[0]]
        excluded_ids.discard(ordered_blocks[0].id)
    return kept, excluded_ids


def _union_has_blocking_protected_overlap(
    union_bbox: Sequence[float],
    protected_entries: Sequence[_ProtectedBoxEntry],
) -> bool:
    """Return True if protected regions occupy a substantial portion or interior of `union_bbox`.

    Shallow boundary overlaps (<15% union area and not strictly interior) are permitted so
    Phase 2 can trim and rescue the merged box; interior or high-occupancy overlaps abort
    merging so display math/figures/tables are never spanned across or erased.
    """
    ux0, uy0, ux1, uy1 = (
        float(union_bbox[0]),
        float(union_bbox[1]),
        float(union_bbox[2]),
        float(union_bbox[3]),
    )
    union_area = max(0.0, ux1 - ux0) * max(0.0, uy1 - uy0)
    if union_area <= 0.0:
        return True

    intersecting_boxes: list[list[float]] = []
    for pe in protected_entries:
        px0, py0, px1, py1 = (
            float(pe.bbox[0]),
            float(pe.bbox[1]),
            float(pe.bbox[2]),
            float(pe.bbox[3]),
        )
        if min(ux1, px1) - max(ux0, px0) > 0.0 and min(uy1, py1) - max(uy0, py0) > 0.0:
            intersecting_boxes.append([px0, py0, px1, py1])

    if not intersecting_boxes:
        return False

    remaining_rects = _subtract_protected_boxes(
        [ux0, uy0, ux1, uy1],
        intersecting_boxes,
        margin=0.0,
    )
    remaining_area = sum(
        max(0.0, rx1 - rx0) * max(0.0, ry1 - ry0)
        for rx0, ry0, rx1, ry1 in remaining_rects
    )
    occupancy_ratio = max(0.0, union_area - remaining_area) / union_area
    if occupancy_ratio >= _MERGE_PROTECTED_UNION_OCCUPANCY_MAX - 1e-9:
        return True

    u_list = [ux0, uy0, ux1, uy1]
    for pb in intersecting_boxes:
        if bbox_intersection_ratio(pb, u_list) >= _MERGE_PROTECTED_INTERIOR_RATIO_MIN - 1e-9:
            iy0 = max(pb[1], uy0)
            iy1 = min(pb[3], uy1)
            if (
                iy0 > uy0 + _MERGE_PROTECTED_EDGE_TOL_PT
                and iy1 < uy1 - _MERGE_PROTECTED_EDGE_TOL_PT
            ):
                return True

    return False


def _merged_union_has_exposed_spans(
    src_page: pymupdf.Page,
    comp_blocks: Sequence[Block],
    union_bbox: Sequence[float],
    protected_boxes: Sequence[Sequence[float]],
) -> bool:
    """Return True if any own source span of `comp_blocks` extends outside `union_bbox`."""
    ux0, uy0, ux1, uy1 = (
        float(union_bbox[0]),
        float(union_bbox[1]),
        float(union_bbox[2]),
        float(union_bbox[3]),
    )
    for blk in comp_blocks:
        bx0, by0, bx1, by1 = (
            float(blk.bbox[0]),
            float(blk.bbox[1]),
            float(blk.bbox[2]),
            float(blk.bbox[3]),
        )
        try:
            clip_dict = src_page.get_text("dict", clip=pymupdf.Rect(blk.bbox))
        except Exception:
            return True
        for b_item in clip_dict.get("blocks", []):
            if b_item.get("type", 0) != 0:
                continue
            for ln in b_item.get("lines", []):
                spans_in_box: list[tuple[float, float, float, float, str]] = []
                for sp in ln.get("spans", []):
                    raw_txt = str(sp.get("text", ""))
                    if not raw_txt.strip():
                        continue
                    sb = sp.get("bbox")
                    if not (isinstance(sb, (list, tuple)) and len(sb) == 4):
                        continue
                    sx0, sy0, sx1, sy1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                    mid_x = (sx0 + sx1) * 0.5
                    mid_y = (sy0 + sy1) * 0.5
                    if mid_x < bx0 - 0.5 or mid_x > bx1 + 0.5:
                        continue
                    if mid_y < by0 - 0.5 or mid_y > by1 + 0.5:
                        continue
                    norm_sp = _normalize_extracted_span_text(
                        raw_txt, str(sp.get("font", ""))
                    ).strip()
                    spans_in_box.append((sx0, sy0, sx1, sy1, norm_sp))

                if not spans_in_box:
                    continue
                line_norm_text = re.sub(
                    r"\s+",
                    " ",
                    " ".join(item[4] for item in spans_in_box if item[4]),
                ).strip()
                for sx0, sy0, sx1, sy1, norm_sp in spans_in_box:
                    protrudes = (
                        sx0 < ux0 - 1.5
                        or sx1 > ux1 + 1.5
                        or sy0 < uy0 - 1.5
                        or sy1 > uy1 + 1.5
                    )
                    if not protrudes:
                        continue
                    covered_by_prot = any(
                        float(pb[0]) - 1.0 <= sx0
                        and sx1 <= float(pb[2]) + 1.0
                        and float(pb[1]) - 1.0 <= sy0
                        and sy1 <= float(pb[3]) + 1.0
                        for pb in protected_boxes
                    )
                    if covered_by_prot:
                        continue
                    if not blk.source_text or _span_belongs_to_source_text(
                        norm_sp, line_norm_text, blk.source_text
                    ):
                        return True
    return False


def _classify_block_protected_origin(blk: Block) -> ProtectedOrigin:
    """Classify the origin of a protected/fallback Block into one of the five tracked kinds."""
    if blk.kind == BlockKind.ISOLATED_FORMULA or blk.semantic_category == "formula":
        return "formula"
    if blk.kind == BlockKind.FIGURE or blk.semantic_category == "figure":
        return "figure"
    if blk.kind == BlockKind.TABLE or blk.semantic_category == "table":
        return "table"
    if blk.protection_source == "manual":
        return "manual"
    return "fallback_text"


def _trim_bbox_max_free_y_interval(
    orig_bbox: list[float],
    obstacle_bboxes: list[list[float]],
    margin: float = 1.0,
) -> tuple[list[float] | None, bool, bool]:
    """Deterministically subtract all overlapping `obstacle_bboxes` from `orig_bbox` in y
    and return the tallest remaining free y-interval (tie-break: topmost interval).

    Unlike sequential trimming, this interval-union subtraction is strictly order-independent
    and monotonic: adding obstacles can never increase the returned free height.
    Returns `(trimmed_bbox_or_None, trimmed_top, trimmed_bottom)`.
    """
    wx0, wy0, wx1, wy1 = (
        float(orig_bbox[0]),
        float(orig_bbox[1]),
        float(orig_bbox[2]),
        float(orig_bbox[3]),
    )
    if wx1 <= wx0 or wy1 <= wy0:
        return None, False, False

    blocked: list[tuple[float, float]] = []
    for ob in obstacle_bboxes:
        ox0, oy0, ox1, oy1 = float(ob[0]), float(ob[1]), float(ob[2]), float(ob[3])
        if min(wx1, ox1) - max(wx0, ox0) <= 0.0:
            continue
        if min(wy1, oy1) - max(wy0, oy0) <= 0.0:
            continue
        b0 = max(wy0, oy0 - margin)
        b1 = min(wy1, oy1 + margin)
        if b1 > b0:
            blocked.append((b0, b1))

    if not blocked:
        return [round(wx0, 2), round(wy0, 2), round(wx1, 2), round(wy1, 2)], False, False

    blocked.sort(key=lambda iv: (iv[0], iv[1]))
    merged: list[list[float]] = [[blocked[0][0], blocked[0][1]]]
    for b0, b1 in blocked[1:]:
        if b0 <= merged[-1][1] + 1e-9:
            if b1 > merged[-1][1]:
                merged[-1][1] = b1
        else:
            merged.append([b0, b1])

    free_intervals: list[tuple[float, float]] = []
    cursor = wy0
    for b0, b1 in merged:
        if b0 > cursor + 1e-6:
            free_intervals.append((cursor, b0))
        if b1 > cursor:
            cursor = b1
    if wy1 > cursor + 1e-6:
        free_intervals.append((cursor, wy1))

    valid_intervals = [
        (fy0, fy1)
        for fy0, fy1 in free_intervals
        if round(fy1, 2) > round(fy0, 2)
    ]
    if not valid_intervals:
        return None, False, False

    # Tallest interval wins; ties break toward the topmost interval (smallest fy0).
    best_y0, best_y1 = max(
        valid_intervals,
        key=lambda iv: (round(iv[1] - iv[0], 6), -iv[0]),
    )
    rx0 = round(wx0, 2)
    ry0 = round(best_y0, 2)
    rx1 = round(wx1, 2)
    ry1 = round(best_y1, 2)
    if ry1 <= ry0 or rx1 <= rx0:
        return None, False, False
    trimmed_top = best_y0 > wy0 + 1e-6
    trimmed_bot = best_y1 < wy1 - 1e-6
    return [rx0, ry0, rx1, ry1], trimmed_top, trimmed_bot


def _trim_joint_rescue_bbox(
    orig_bbox: list[float],
    obstacle_boxes: list[list[float]],
    margin: float = 1.0,
) -> tuple[list[float] | None, bool, bool, bool, bool, float, float, str | None]:
    """Trim `orig_bbox` in y, falling back to left/right x-trim when an edge-only obstacle blocks full height.

    Returns `(trimmed_bbox_or_None, trimmed_top, trimmed_bot, trimmed_left, trimmed_right,
    height_loss_ratio, width_loss_ratio, fail_reason_or_None)`.
    """
    wx0, wy0, wx1, wy1 = (
        float(orig_bbox[0]),
        float(orig_bbox[1]),
        float(orig_bbox[2]),
        float(orig_bbox[3]),
    )
    orig_w = wx1 - wx0
    orig_h = wy1 - wy0
    t_box, t_top, t_bot = _trim_bbox_max_free_y_interval(
        orig_bbox, obstacle_boxes, margin=margin
    )
    if t_box is not None:
        new_h = float(t_box[3]) - float(t_box[1])
        loss_ratio = (orig_h - new_h) / orig_h if orig_h > 0.0 else 1.0
        if orig_h <= 0.0 or loss_ratio > 0.40 + 1e-9:
            return None, False, False, False, False, loss_ratio, 0.0, "trim_height_loss_exceeded"
        return t_box, t_top, t_bot, False, False, loss_ratio, 0.0, None

    if orig_w <= 0.0 or orig_h <= 0.0:
        return None, False, False, False, False, 1.0, 1.0, "trim_no_free_y_interval"

    ov_obs: list[list[float]] = []
    full_width_obs: list[list[float]] = []
    for ob in obstacle_boxes:
        ox0, oy0, ox1, oy1 = float(ob[0]), float(ob[1]), float(ob[2]), float(ob[3])
        if min(wx1, ox1) - max(wx0, ox0) <= 0.0 or min(wy1, oy1) - max(wy0, oy0) <= 0.0:
            continue
        ov_obs.append([ox0, oy0, ox1, oy1])
        if ox0 <= wx0 + 0.5 and ox1 >= wx1 - 0.5:
            full_width_obs.append([ox0, oy0, ox1, oy1])

    if full_width_obs:
        fw_box, _, _ = _trim_bbox_max_free_y_interval(
            orig_bbox, full_width_obs, margin=margin
        )
        if fw_box is None:
            return None, False, False, False, False, 1.0, 0.0, "trim_no_free_y_interval"
        req_y0, req_y1 = float(fw_box[1]), float(fw_box[3])
    else:
        req_y0, req_y1 = wy0, wy1

    left_full_obs = [
        ob
        for ob in ov_obs
        if ob[0] <= wx0 + 0.5
        and ob[2] < wx1 - 1.0
        and ob[1] - margin <= req_y0 + 1e-6
        and ob[3] + margin >= req_y1 - 1e-6
    ]
    right_full_obs = [
        ob
        for ob in ov_obs
        if ob[2] >= wx1 - 0.5
        and ob[0] > wx0 + 1.0
        and ob[1] - margin <= req_y0 + 1e-6
        and ob[3] + margin >= req_y1 - 1e-6
    ]

    if left_full_obs and not right_full_obs:
        cand_x0 = round(max(ob[2] + margin for ob in left_full_obs), 2)
        cand_x1 = round(wx1, 2)
        t_left, t_right = True, False
    elif right_full_obs and not left_full_obs:
        cand_x0 = round(wx0, 2)
        cand_x1 = round(min(ob[0] - margin for ob in right_full_obs), 2)
        t_left, t_right = False, True
    else:
        return None, False, False, False, False, 1.0, 0.0, "trim_no_free_y_interval"

    new_w = cand_x1 - cand_x0
    width_loss_ratio = (orig_w - new_w) / orig_w
    if new_w <= 0.0 or new_w < orig_w * 0.50 - 1e-9:
        return (
            None,
            False,
            False,
            False,
            False,
            1.0,
            width_loss_ratio,
            "trim_width_loss_exceeded",
        )

    t_box2, t_top2, t_bot2 = _trim_bbox_max_free_y_interval(
        [cand_x0, wy0, cand_x1, wy1],
        obstacle_boxes,
        margin=margin,
    )
    if t_box2 is None:
        return (
            None,
            False,
            False,
            False,
            False,
            1.0,
            width_loss_ratio,
            "trim_no_free_y_interval",
        )
    new_h2 = float(t_box2[3]) - float(t_box2[1])
    loss_ratio2 = (orig_h - new_h2) / orig_h
    if loss_ratio2 > 0.40 + 1e-9:
        return (
            None,
            False,
            False,
            False,
            False,
            loss_ratio2,
            width_loss_ratio,
            "trim_height_loss_exceeded",
        )
    return t_box2, t_top2, t_bot2, t_left, t_right, loss_ratio2, width_loss_ratio, None


def _normalize_for_source_match(text: str, *, strip_trailing_hyphen: bool = False) -> str:
    """Normalize text with NFKC, soft/unicode-hyphen handling, line-break dehyphenation,
    and whitespace compaction for source-span ownership matching.
    """
    norm = unicodedata.normalize("NFKC", text or "")
    norm = norm.replace("\u00ad", "")
    norm = norm.replace("\u2010", "-").replace("\u2011", "-")
    norm = re.sub(r"([A-Za-z0-9])-\s*\r?\n\s*([A-Za-z0-9])", r"\1\2", norm)
    compact = re.sub(r"\s+", "", norm)
    if strip_trailing_hyphen:
        compact = re.sub(r"(?<=[A-Za-z0-9])-+$", "", compact)
    return compact


def _normalized_source_forms(source_text: str) -> tuple[str, ...]:
    """Return normalized compact source-text variants for span ownership checks."""
    src_dehyphen = _normalize_for_source_match(source_text)
    src_raw_norm = unicodedata.normalize("NFKC", source_text or "").replace("\u00ad", "")
    src_raw_norm = src_raw_norm.replace("\u2010", "-").replace("\u2011", "-")
    src_raw_compact = re.sub(r"\s+", "", src_raw_norm)
    return tuple(s for s in (src_dehyphen, src_raw_compact) if s)


def _span_belongs_to_source_text(
    span_norm_text: str,
    line_norm_text: str,
    source_text: str,
) -> bool:
    """Return True if a PDF text span inside a trimmed band belongs to `source_text`."""
    src_forms = _normalized_source_forms(source_text)
    if not src_forms:
        return False

    sp_compact = _normalize_for_source_match(span_norm_text, strip_trailing_hyphen=True)
    ln_compact = _normalize_for_source_match(line_norm_text, strip_trailing_hyphen=True)
    if not sp_compact:
        return False

    for src_compact in src_forms:
        if len(ln_compact) >= 3 and ln_compact in src_compact:
            return True
        if len(sp_compact) >= 3 and sp_compact in src_compact:
            return True
        if len(ln_compact) >= 2 and (
            src_compact.startswith(ln_compact) or src_compact.endswith(ln_compact)
        ):
            return True
        if len(ln_compact) >= 1 and ln_compact == src_compact:
            return True
    return False


def _span_matches_joint_group_member(
    span_norm_text: str,
    mid_x: float,
    mid_y: float,
    member_orig_bbox: Sequence[float],
    member_source_text: str,
) -> bool:
    """Return True when span center is inside `member_orig_bbox` and normalized span text
    (whitespace removed, length >= 2) is a substring of normalized `member_source_text`.
    """
    if len(member_orig_bbox) != 4:
        return False
    ox0, oy0, ox1, oy1 = (
        float(member_orig_bbox[0]),
        float(member_orig_bbox[1]),
        float(member_orig_bbox[2]),
        float(member_orig_bbox[3]),
    )
    if not (ox0 - 0.5 <= mid_x <= ox1 + 0.5 and oy0 - 0.5 <= mid_y <= oy1 + 0.5):
        return False
    src_forms = _normalized_source_forms(member_source_text)
    if not src_forms:
        return False
    sp_compact = _normalize_for_source_match(span_norm_text, strip_trailing_hyphen=True)
    sp_raw_compact = _normalize_for_source_match(span_norm_text, strip_trailing_hyphen=False)
    sp_forms = tuple(dict.fromkeys(s for s in (sp_compact, sp_raw_compact) if len(s) >= 2))
    if not sp_forms:
        return False
    return any(
        sp_form in src_compact
        for sp_form in sp_forms
        for src_compact in src_forms
    )


def _is_joint_group_originated_span(
    span_norm_text: str,
    line_norm_text: str,
    mid_x: float,
    mid_y: float,
    group_source_texts: Sequence[str],
    group_orig_bboxes: Sequence[Sequence[float]] | None = None,
) -> bool:
    """Return True if a span belongs to a joint-rescue group member by standard matching
    or by geometric member-orig_bbox containment combined with >=2-char substring matching.
    """
    if any(
        _span_belongs_to_source_text(span_norm_text, line_norm_text, g_src)
        for g_src in group_source_texts
    ):
        return True
    if group_orig_bboxes and len(group_orig_bboxes) == len(group_source_texts):
        return any(
            _span_matches_joint_group_member(
                span_norm_text,
                mid_x,
                mid_y,
                g_bbox,
                g_src,
            )
            for g_bbox, g_src in zip(group_orig_bboxes, group_source_texts)
        )
    return False


def _build_rejected_span_diag(
    sx0: float,
    sy0: float,
    sx1: float,
    sy1: float,
    inside_ratio: float,
    overlapping_prot_entries: Sequence[_ProtectedBoxEntry],
    trigger: str,
) -> dict[str, Any]:
    """Build non-textual diagnostic payload for a span that triggered double-printing rejection."""
    covering_origins = sorted(
        {
            pe.origin
            for pe in overlapping_prot_entries
            if min(sx1, float(pe.bbox[2])) - max(sx0, float(pe.bbox[0])) > 0.0
            and min(sy1, float(pe.bbox[3])) - max(sy0, float(pe.bbox[1])) > 0.0
        }
    )
    return {
        "span_bbox": [round(sx0, 2), round(sy0, 2), round(sx1, 2), round(sy1, 2)],
        "inside_ratio": round(inside_ratio, 4),
        "covering_origins": covering_origins,
        "trigger": trigger,
    }


_MATH_GLYPH_REJECT_ALPHA_RE = re.compile(r"[A-Za-z]{2,}")
_JOINT_RESCUE_KEPT_OUTSIDE_MAX_WIDTH_PT: float = 8.0


def _evaluate_phase2_trim_double_printing_with_diag(
    src_page: pymupdf.Page,
    source_text: str,
    orig_bbox: list[float],
    trimmed_bbox: list[float],
    trimmed_top: bool,
    trimmed_bottom: bool,
    overlapping_prot_entries: list[_ProtectedBoxEntry],
    extra_covered_bboxes: list[list[float]] | None = None,
    group_source_texts: Sequence[str] | None = None,
    group_orig_bboxes: Sequence[Sequence[float]] | None = None,
    approved_fit_boxes: Sequence[Sequence[float]] | None = None,
    kept_outside_spans_out: list[list[float]] | None = None,
    trimmed_left: bool = False,
    trimmed_right: bool = False,
) -> tuple[bool, list[tuple[float, float, float, float]], dict[str, Any] | None]:
    """Evaluate double-printing risk in trimmed-off bands, collecting whiteout rects and span diag.

    Returns `(has_risk, whiteout_rects, rejected_span_diag)`:
    - Fail closed (`(True, [], None)`) on PyMuPDF text extraction errors.
    - Spans wholly inside an active seam partner (`extra_covered_bboxes`) or a non-fallback
      protected box (`formula`/`figure`/`table`/`manual`) are kept without whiteout.
    - For own spans (and completely uncovered spans) in the trimmed-off band, compute the
      fraction of span area covered by `overlapping_prot_entries`:
      - If >50% of an own span's area lies inside protected boxes (cannot be erased safely),
        return `(True, [], diag)` to prevent double printing.
      - Otherwise, the exterior portion can be erased via `_subtract_protected_boxes(..., margin=0.25)`
        after redaction; append those whiteout rects and approve (`has_risk=False`).
    """
    if not (trimmed_top or trimmed_bottom or trimmed_left or trimmed_right):
        return False, [], None
    wx0, wy0, wx1, wy1 = (
        float(orig_bbox[0]),
        float(orig_bbox[1]),
        float(orig_bbox[2]),
        float(orig_bbox[3]),
    )
    tx0, ty0, tx1, ty1 = (
        float(trimmed_bbox[0]),
        float(trimmed_bbox[1]),
        float(trimmed_bbox[2]),
        float(trimmed_bbox[3]),
    )
    try:
        clip_dict = src_page.get_text("dict", clip=pymupdf.Rect(orig_bbox))
    except Exception:
        return True, [], None

    all_prot_boxes = [list(pe.bbox) for pe in overlapping_prot_entries]
    whiteout_rects: list[tuple[float, float, float, float]] = []

    for b_item in clip_dict.get("blocks", []):
        if b_item.get("type", 0) != 0:
            continue
        for ln in b_item.get("lines", []):
            spans_in_box: list[tuple[dict[str, Any], float, float, float, float, float, float, str]] = []
            for sp in ln.get("spans", []):
                raw_txt = str(sp.get("text", ""))
                if not raw_txt.strip():
                    continue
                sb = sp.get("bbox")
                if not (isinstance(sb, (list, tuple)) and len(sb) == 4):
                    continue
                sx0, sy0, sx1, sy1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                mid_x = (sx0 + sx1) * 0.5
                mid_y = (sy0 + sy1) * 0.5
                if mid_x < wx0 - 0.5 or mid_x > wx1 + 0.5:
                    continue
                if mid_y < wy0 - 0.5 or mid_y > wy1 + 0.5:
                    continue
                norm_sp = _normalize_extracted_span_text(
                    raw_txt, str(sp.get("font", ""))
                ).strip()
                spans_in_box.append((sp, sx0, sy0, sx1, sy1, mid_x, mid_y, norm_sp))

            if not spans_in_box:
                continue
            line_norm_text = re.sub(
                r"\s+",
                " ",
                " ".join(item[7] for item in spans_in_box if item[7]),
            ).strip()

            for _sp, sx0, sy0, sx1, sy1, mid_x, mid_y, norm_sp in spans_in_box:
                in_top_band = trimmed_top and mid_y <= ty0
                in_bot_band = trimmed_bottom and mid_y >= ty1
                in_left_band = trimmed_left and (mid_x <= tx0 or sx0 < tx0 - 0.5)
                in_right_band = trimmed_right and (mid_x >= tx1 or sx1 > tx1 + 0.5)
                if not (in_top_band or in_bot_band or in_left_band or in_right_band):
                    continue
                covering_extra = any(
                    (float(eb[0]) - 1.0 <= sx0 and sx1 <= float(eb[2]) + 1.0)
                    and (float(eb[1]) - 1.0 <= mid_y <= float(eb[3]) + 1.0)
                    for eb in (extra_covered_bboxes or [])
                )
                if covering_extra:
                    continue
                covering_non_fb = any(
                    pe.origin != "fallback_text"
                    and (float(pe.bbox[0]) - 1.0 <= sx0 and sx1 <= float(pe.bbox[2]) + 1.0)
                    and (float(pe.bbox[1]) - 1.0 <= mid_y <= float(pe.bbox[3]) + 1.0)
                    for pe in overlapping_prot_entries
                )
                if covering_non_fb:
                    continue

                if (sx1 - sx0) <= 0.1 or (sy1 - sy0) <= 0.1:
                    continue
                span_rect = [sx0, sy0, sx1, sy1]
                span_area = (sx1 - sx0) * (sy1 - sy0)
                if all_prot_boxes:
                    outside_no_margin = _subtract_protected_boxes(
                        span_rect, all_prot_boxes, margin=0.0
                    )
                    outside_area = sum(
                        (rx1 - rx0) * (ry1 - ry0)
                        for rx0, ry0, rx1, ry1 in outside_no_margin
                    )
                    inside_area = max(0.0, span_area - outside_area)
                else:
                    inside_area = 0.0
                inside_ratio = inside_area / span_area

                is_own_span = _span_belongs_to_source_text(
                    norm_sp, line_norm_text, source_text
                )
                is_group_span = is_own_span or (
                    bool(group_source_texts)
                    and _is_joint_group_originated_span(
                        norm_sp,
                        line_norm_text,
                        mid_x,
                        mid_y,
                        group_source_texts or (),
                        group_orig_bboxes=group_orig_bboxes,
                    )
                )
                if is_group_span:
                    if inside_ratio > 0.50 + 1e-9:
                        return (
                            True,
                            [],
                            _build_rejected_span_diag(
                                sx0,
                                sy0,
                                sx1,
                                sy1,
                                inside_ratio,
                                overlapping_prot_entries,
                                "inside_ratio_exceeded",
                            ),
                        )
                    whiteout_rects.extend(
                        _subtract_protected_boxes(
                            [sx0 - 0.5, sy0 - 0.5, sx1 + 0.5, sy1 + 0.5],
                            all_prot_boxes,
                            margin=0.25,
                        )
                    )
                elif group_source_texts is not None:
                    # Reject if an unrelated outside span in the trimmed band would be erased,
                    # except math-glyph-like small spans (no >=2 consecutive ASCII letters, width <= 8pt)
                    # that do not overlap any approved fit_bbox.
                    if inside_area <= 1e-6:
                        raw_sp_txt = str(_sp.get("text", ""))
                        span_w = sx1 - sx0
                        has_multi_alpha = bool(
                            _MATH_GLYPH_REJECT_ALPHA_RE.search(raw_sp_txt)
                            or _MATH_GLYPH_REJECT_ALPHA_RE.search(norm_sp)
                        )
                        if (
                            not has_multi_alpha
                            and span_w <= _JOINT_RESCUE_KEPT_OUTSIDE_MAX_WIDTH_PT + 1e-9
                        ):
                            if any(
                                _bboxes_overlap([sx0, sy0, sx1, sy1], fb)
                                for fb in (approved_fit_boxes or ())
                            ):
                                return (
                                    True,
                                    [],
                                    _build_rejected_span_diag(
                                        sx0,
                                        sy0,
                                        sx1,
                                        sy1,
                                        inside_ratio,
                                        overlapping_prot_entries,
                                        "kept_outside_span_fit_overlap",
                                    ),
                                )
                            if kept_outside_spans_out is not None:
                                kept_outside_spans_out.append(
                                    [
                                        round(sx0, 2),
                                        round(sy0, 2),
                                        round(sx1, 2),
                                        round(sy1, 2),
                                    ]
                                )
                        else:
                            return (
                                True,
                                [],
                                _build_rejected_span_diag(
                                    sx0,
                                    sy0,
                                    sx1,
                                    sy1,
                                    inside_ratio,
                                    overlapping_prot_entries,
                                    "outside_span_whiteout",
                                ),
                            )
                elif inside_area <= 1e-6:
                    whiteout_rects.extend(
                        _subtract_protected_boxes(
                            [sx0 - 0.5, sy0 - 0.5, sx1 + 0.5, sy1 + 0.5],
                            all_prot_boxes,
                            margin=0.25,
                        )
                    )
    return False, whiteout_rects, None


def _evaluate_phase2_trim_double_printing(
    src_page: pymupdf.Page,
    source_text: str,
    orig_bbox: list[float],
    trimmed_bbox: list[float],
    trimmed_top: bool,
    trimmed_bottom: bool,
    overlapping_prot_entries: list[_ProtectedBoxEntry],
    extra_covered_bboxes: list[list[float]] | None = None,
    group_source_texts: Sequence[str] | None = None,
    group_orig_bboxes: Sequence[Sequence[float]] | None = None,
) -> tuple[bool, list[tuple[float, float, float, float]]]:
    """Evaluate double-printing risk in trimmed-off bands and collect whiteout rects."""
    has_risk, whiteout_rects, _ = _evaluate_phase2_trim_double_printing_with_diag(
        src_page=src_page,
        source_text=source_text,
        orig_bbox=orig_bbox,
        trimmed_bbox=trimmed_bbox,
        trimmed_top=trimmed_top,
        trimmed_bottom=trimmed_bottom,
        overlapping_prot_entries=overlapping_prot_entries,
        extra_covered_bboxes=extra_covered_bboxes,
        group_source_texts=group_source_texts,
        group_orig_bboxes=group_orig_bboxes,
    )
    return has_risk, whiteout_rects


def _phase2_trim_has_double_printing_risk(
    src_page: pymupdf.Page,
    source_text: str,
    orig_bbox: list[float],
    trimmed_bbox: list[float],
    trimmed_top: bool,
    trimmed_bottom: bool,
    overlapping_prot_entries: list[_ProtectedBoxEntry],
    extra_covered_bboxes: list[list[float]] | None = None,
) -> bool:
    """Return True if trimming `orig_bbox` -> `trimmed_bbox` risks un-erasable double printing."""
    has_risk, _ = _evaluate_phase2_trim_double_printing(
        src_page=src_page,
        source_text=source_text,
        orig_bbox=orig_bbox,
        trimmed_bbox=trimmed_bbox,
        trimmed_top=trimmed_top,
        trimmed_bottom=trimmed_bottom,
        overlapping_prot_entries=overlapping_prot_entries,
        extra_covered_bboxes=extra_covered_bboxes,
    )
    return has_risk


def _seam_split_has_exposed_spans(
    src_page: pymupdf.Page,
    trimmed_items: Sequence[tuple[list[float], list[float]]],
) -> bool:
    """Return True if seam-splitting `trimmed_items` (`[(orig_bbox, trimmed_bbox), ...]`)
    would leave any non-whitespace span protruding outside the union of trimmed redaction rects.
    """
    all_trims = [t for _, t in trimmed_items]
    for own_idx, (orig_box, own_trim) in enumerate(trimmed_items):
        wx0, wy0, wx1, wy1 = (
            float(orig_box[0]),
            float(orig_box[1]),
            float(orig_box[2]),
            float(orig_box[3]),
        )
        try:
            clip_dict = src_page.get_text("dict", clip=pymupdf.Rect(orig_box))
        except Exception:
            return True
        partner_trims = [t for j, t in enumerate(all_trims) if j != own_idx]
        for b_item in clip_dict.get("blocks", []):
            if b_item.get("type", 0) != 0:
                continue
            for ln in b_item.get("lines", []):
                for sp in ln.get("spans", []):
                    if not str(sp.get("text", "")).strip():
                        continue
                    sb = sp.get("bbox")
                    if not (isinstance(sb, (list, tuple)) and len(sb) == 4):
                        continue
                    sx0, sy0, sx1, sy1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                    mid_x = (sx0 + sx1) * 0.5
                    mid_y = (sy0 + sy1) * 0.5
                    if mid_x < wx0 - 0.5 or mid_x > wx1 + 0.5:
                        continue
                    if mid_y < wy0 - 0.5 or mid_y > wy1 + 0.5:
                        continue

                    needed_y: list[tuple[float, float]] = []
                    if sy0 < float(own_trim[1]) - 0.5:
                        needed_y.append((sy0, min(sy1, float(own_trim[1]))))
                    if sy1 > float(own_trim[3]) + 0.5:
                        needed_y.append((max(sy0, float(own_trim[3])), sy1))
                    if not needed_y:
                        continue

                    x_covering = sorted(
                        (float(pt[1]), float(pt[3]))
                        for pt in partner_trims
                        if float(pt[0]) - 1.0 <= sx0 and sx1 <= float(pt[2]) + 1.0
                    )
                    if not x_covering:
                        return True
                    merged_y: list[list[float]] = [[x_covering[0][0], x_covering[0][1]]]
                    for py0, py1 in x_covering[1:]:
                        if py0 <= merged_y[-1][1] + 1e-6:
                            if py1 > merged_y[-1][1]:
                                merged_y[-1][1] = py1
                        else:
                            merged_y.append([py0, py1])
                    for ny0, ny1 in needed_y:
                        if not any(
                            my0 - 1.0 <= ny0 and ny1 <= my1 + 1.0
                            for my0, my1 in merged_y
                        ):
                            return True
    return False


def _has_broken_nested_math(
    blk: Block,
    render_ready_text: str,
    wrapped_lines: list[str],
) -> list[str]:
    """Return sorted nested inline-math context strings broken across wrapped line boundaries."""
    compact_render = re.sub(r"\s+", "", render_ready_text)
    return sorted(
        {
            ms.context_text
            for ms in blk.inline_math_spans
            if not ms.ambiguous
            and any(sr.level >= 2 for sr in ms.sub_runs)
            and (
                ms.context_text in render_ready_text
                or (
                    len(re.sub(r"\s+", "", normalize_for_pdf_rendering(ms.context_text))) >= 4
                    and ms.context_text in blk.source_text
                    and re.sub(r"\s+", "", normalize_for_pdf_rendering(ms.context_text)) in compact_render
                )
            )
            and not any(
                normalize_for_pdf_rendering(ms.context_text) in wline
                for wline in wrapped_lines
            )
        }
    )


def _trimmed_band_has_exposed_winner_spans(
    src_page: pymupdf.Page,
    winner_bbox: list[float],
    trimmed_bbox: list[float],
    trimmed_top: bool,
    trimmed_bottom: bool,
    loser_bboxes: list[list[float]],
) -> bool:
    """Return True if any non-whitespace source span inside a band removed by y-trimming
    (span center y inside the removed band) lies outside every loser bbox.
    """
    if not (trimmed_top or trimmed_bottom):
        return False
    wx0, wy0, wx1, wy1 = (
        float(winner_bbox[0]),
        float(winner_bbox[1]),
        float(winner_bbox[2]),
        float(winner_bbox[3]),
    )
    ty0, ty1 = float(trimmed_bbox[1]), float(trimmed_bbox[3])
    try:
        clip_dict = src_page.get_text("dict", clip=pymupdf.Rect(winner_bbox))
    except Exception:
        return False
    for b_item in clip_dict.get("blocks", []):
        if b_item.get("type", 0) != 0:
            continue
        for ln in b_item.get("lines", []):
            for sp in ln.get("spans", []):
                if not str(sp.get("text", "")).strip():
                    continue
                sb = sp.get("bbox")
                if not (isinstance(sb, (list, tuple)) and len(sb) == 4):
                    continue
                sx0, sy0, sx1, sy1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                mid_x = (sx0 + sx1) * 0.5
                mid_y = (sy0 + sy1) * 0.5
                if mid_x < wx0 - 0.5 or mid_x > wx1 + 0.5:
                    continue
                if mid_y < wy0 - 0.5 or mid_y > wy1 + 0.5:
                    continue
                in_top_band = trimmed_top and mid_y <= ty0
                in_bot_band = trimmed_bottom and mid_y >= ty1
                if not (in_top_band or in_bot_band):
                    continue
                covered_by_loser = any(
                    (float(lb[0]) - 1.0 <= sx0 and sx1 <= float(lb[2]) + 1.0)
                    and (float(lb[1]) - 1.0 <= mid_y <= float(lb[3]) + 1.0)
                    for lb in loser_bboxes
                )
                if not covered_by_loser:
                    return True
    return False


_LARGE_PARAGRAPH_MIN_WIDTH_PT: float = 150.0
_LARGE_PARAGRAPH_MIN_HEIGHT_PT: float = 30.0
_HEADING_MAX_EXPAND_DOWN_PT: float = 14.0
_HEADING_RESCUE_MIN_FONT_PT: float = 7.5
_LARGE_PARAGRAPH_RESCUE_MIN_FONT_FLOOR_PT: float = 7.0
_LARGE_PARAGRAPH_COMPRESSED_LINE_HEIGHTS: tuple[float, ...] = (1.28, 1.25, 1.22)
_JOINT_RESCUE_MIN_X_OVERLAP_RATIO: float = 0.70


def _is_large_paragraph_bbox(bbox: Sequence[float]) -> bool:
    """Return True when `bbox` qualifies as a body large paragraph (w > 150pt and h > 30pt)."""
    return (
        (float(bbox[2]) - float(bbox[0])) > _LARGE_PARAGRAPH_MIN_WIDTH_PT
        and (float(bbox[3]) - float(bbox[1])) > _LARGE_PARAGRAPH_MIN_HEIGHT_PT
    )


def _find_band_source_spans(
    src_page: pymupdf.Page,
    band_bbox: Sequence[float],
    exclude_bbox: Sequence[float] | None = None,
) -> list[tuple[float, float, float, float]]:
    """Return bounding boxes of non-whitespace spans inside `band_bbox` outside `exclude_bbox`.

    Fails closed by raising or returning a sentinel span on extraction error via caller.
    """
    bx0, by0, bx1, by1 = (
        float(band_bbox[0]),
        float(band_bbox[1]),
        float(band_bbox[2]),
        float(band_bbox[3]),
    )
    found: list[tuple[float, float, float, float]] = []
    clip_dict = src_page.get_text("dict", clip=pymupdf.Rect(bx0, by0, bx1, by1))
    ex0 = float(exclude_bbox[0]) if exclude_bbox is not None else None
    ey0 = float(exclude_bbox[1]) if exclude_bbox is not None else None
    ex1 = float(exclude_bbox[2]) if exclude_bbox is not None else None
    ey1 = float(exclude_bbox[3]) if exclude_bbox is not None else None
    for b_item in clip_dict.get("blocks", []):
        if b_item.get("type", 0) != 0:
            continue
        for ln in b_item.get("lines", []):
            for sp in ln.get("spans", []):
                if not str(sp.get("text", "")).strip():
                    continue
                sb = sp.get("bbox")
                if not (isinstance(sb, (list, tuple)) and len(sb) == 4):
                    continue
                sx0, sy0, sx1, sy1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                if min(sx1, bx1) - max(sx0, bx0) <= 0.0 or min(sy1, by1) - max(sy0, by0) <= 0.0:
                    continue
                mid_x = (sx0 + sx1) * 0.5
                mid_y = (sy0 + sy1) * 0.5
                if (
                    ex0 is not None
                    and ey0 is not None
                    and ex1 is not None
                    and ey1 is not None
                    and (ex0 - 0.5 <= mid_x <= ex1 + 0.5)
                    and (ey0 - 0.5 <= mid_y <= ey1 + 0.5)
                ):
                    continue
                found.append((sx0, sy0, sx1, sy1))
    return found


def _band_has_source_spans(
    src_page: pymupdf.Page,
    band_bbox: Sequence[float],
    exclude_bbox: Sequence[float] | None = None,
) -> bool:
    """Return True if any non-whitespace source span sits inside `band_bbox` outside `exclude_bbox`."""
    try:
        return bool(_find_band_source_spans(src_page, band_bbox, exclude_bbox=exclude_bbox))
    except Exception:
        return True


def _resolve_column_right_edge(
    blk: Block,
    page_blocks: Sequence[Block],
    page_w: float,
) -> float:
    """Deterministically resolve the column right edge limit for `blk` independent of block order."""
    x0, x1 = float(blk.bbox[0]), float(blk.bbox[2])
    if page_w <= 0.0:
        return x1
    mid_x = page_w * 0.5
    narrow_left = [
        b
        for b in page_blocks
        if b.kind in (BlockKind.PARAGRAPH, BlockKind.HEADING)
        and float(b.bbox[2]) <= mid_x + 15.0
        and (float(b.bbox[2]) - float(b.bbox[0])) < page_w * 0.48
    ]
    narrow_right = [
        b
        for b in page_blocks
        if b.kind in (BlockKind.PARAGRAPH, BlockKind.HEADING)
        and float(b.bbox[0]) >= mid_x - 15.0
        and (float(b.bbox[2]) - float(b.bbox[0])) < page_w * 0.48
    ]
    is_two_col = len(narrow_left) >= 1 and len(narrow_right) >= 1

    in_left_col = blk.column_index == 1 or (
        is_two_col
        and blk.column_index == 0
        and x1 <= mid_x + 15.0
        and (x1 - x0) < page_w * 0.48
    )
    in_right_col = blk.column_index == 2 or (
        is_two_col
        and blk.column_index == 0
        and x0 >= mid_x - 15.0
        and (x1 - x0) < page_w * 0.48
    )

    if in_left_col:
        right_min_x0 = min((float(b.bbox[0]) for b in narrow_right), default=mid_x + 10.0)
        gutter_limit = min(mid_x - 4.0, right_min_x0 - 4.0)
        same_col_x1 = max((float(b.bbox[2]) for b in narrow_left if b.id != blk.id), default=0.0)
        col_right = max(x1, gutter_limit, min(same_col_x1, right_min_x0 - 4.0))
        return round(min(col_right, page_w - 10.0), 2)

    if in_right_col:
        left_min_x0 = min((float(b.bbox[0]) for b in narrow_left), default=36.0)
        same_col_x1 = max((float(b.bbox[2]) for b in narrow_right if b.id != blk.id), default=0.0)
        sym_right = page_w - max(12.0, min(left_min_x0, 72.0))
        col_right = max(x1, same_col_x1, sym_right)
        return round(min(col_right, page_w - 10.0), 2)

    other_x1 = max(
        (
            float(b.bbox[2])
            for b in page_blocks
            if b.id != blk.id and float(b.bbox[2]) <= page_w - 5.0
        ),
        default=0.0,
    )
    sym_right = page_w - max(12.0, min(x0, 72.0))
    return round(min(max(x1, other_x1, sym_right), page_w - 10.0), 2)


def _collect_page_original_obstacles(
    blk_id: str,
    page_blocks: Sequence[Block],
    page_manual: Sequence[ProtectionRegion],
) -> list[list[float]]:
    """Collect original bboxes of all other blocks and active protection regions on the page."""
    obstacles: list[list[float]] = [
        list(b.bbox) for b in page_blocks if b.id != blk_id
    ]
    for reg in page_manual:
        if reg.mode in (
            ProtectionMode.DO_NOT_TRANSLATE,
            ProtectionMode.PROTECT_AS_FORMULA,
            ProtectionMode.PROTECT_AS_FIGURE,
        ):
            obstacles.append(list(reg.bbox))
    return obstacles


def _compute_safe_right_expanded_bbox(
    blk: Block,
    page_blocks: Sequence[Block],
    page_manual: Sequence[ProtectionRegion],
    src_page: pymupdf.Page,
) -> list[float] | None:
    """Expand `blk.bbox` rightward up to the column edge without overlapping obstacles or PDF spans."""
    x0, y0, x1, y1 = (
        float(blk.bbox[0]),
        float(blk.bbox[1]),
        float(blk.bbox[2]),
        float(blk.bbox[3]),
    )
    col_right = _resolve_column_right_edge(blk, page_blocks, float(src_page.rect.width))
    if col_right <= x1 + 1.0:
        return None
    for ob in _collect_page_original_obstacles(blk.id, page_blocks, page_manual):
        ox0, oy0, ox1, oy1 = float(ob[0]), float(ob[1]), float(ob[2]), float(ob[3])
        if min(y1, oy1) - max(y0, oy0) <= 0.0:
            continue
        if ox0 < x1 - 1.0 and ox1 > x1 - 1.0:
            return None
        if ox0 >= x1 - 1.0:
            col_right = min(col_right, ox0 - 1.0)
    if col_right <= x1 + 1.0:
        return None
    try:
        band_spans = _find_band_source_spans(
            src_page,
            [x1, y0, col_right, y1],
            exclude_bbox=blk.bbox,
        )
    except Exception:
        return None
    if band_spans:
        min_span_x0 = min(sp[0] for sp in band_spans)
        col_right = min(col_right, min_span_x0 - 1.0)
        if col_right <= x1 + 1.0:
            return None
        if _band_has_source_spans(src_page, [x1, y0, col_right, y1], exclude_bbox=blk.bbox):
            return None
    return [round(x0, 2), round(y0, 2), round(col_right, 2), round(y1, 2)]


def _compute_safe_downward_expanded_bbox(
    blk_orig_bbox: Sequence[float],
    cand_x1: float,
    blk_id: str,
    page_blocks: Sequence[Block],
    page_manual: Sequence[ProtectionRegion],
    src_page: pymupdf.Page,
) -> list[float] | None:
    """Expand `blk_orig_bbox` downward by up to `min(height, 14pt)` when obstacle- and span-free."""
    x0, y0, _, y1 = (
        float(blk_orig_bbox[0]),
        float(blk_orig_bbox[1]),
        float(blk_orig_bbox[2]),
        float(blk_orig_bbox[3]),
    )
    orig_h = y1 - y0
    if orig_h <= 0.0:
        return None
    max_dy = min(orig_h, _HEADING_MAX_EXPAND_DOWN_PT)
    page_h = float(src_page.rect.height)
    max_page_y1 = page_h - 6.0 if page_h > 12.0 else page_h
    cand_y1 = min(max_page_y1, y1 + max_dy)
    if cand_y1 <= y1 + 0.5:
        return None
    for ob in _collect_page_original_obstacles(blk_id, page_blocks, page_manual):
        ox0, oy0, ox1, oy1 = float(ob[0]), float(ob[1]), float(ob[2]), float(ob[3])
        if min(cand_x1, ox1) - max(x0, ox0) <= 0.0:
            continue
        if oy0 < y1 - 1.0 and oy1 > y1 - 1.0:
            return None
        if oy0 >= y1 - 1.0:
            cand_y1 = min(cand_y1, oy0 - 1.0)
    if cand_y1 <= y1 + 0.5:
        return None
    if _band_has_source_spans(src_page, [x0, y1, cand_x1, cand_y1], exclude_bbox=blk_orig_bbox):
        return None
    return [round(x0, 2), round(y0, 2), round(cand_x1, 2), round(cand_y1, 2)]


def _compute_clamped_redaction_rect(
    fit_bbox: Sequence[float],
    prot_boxes: Sequence[Sequence[float]],
) -> list[float] | None:
    """Clamp `fit_bbox` away from adjacent `prot_boxes` so MuPDF redactions never clip protected glyphs."""
    rx0, ry0, rx1, ry1 = (
        float(fit_bbox[0]),
        float(fit_bbox[1]),
        float(fit_bbox[2]),
        float(fit_bbox[3]),
    )
    for pb in prot_boxes:
        px0, py0, px1, py1 = float(pb[0]), float(pb[1]), float(pb[2]), float(pb[3])
        if min(rx1, px1) - max(rx0, px0) > 0:
            if py0 >= ry0 and py0 <= ry1 + 1.2 and py0 > (ry0 + ry1) / 2.0:
                ry1 = min(ry1, py0 - 1.0)
            elif py1 <= ry1 and py1 >= ry0 - 1.2 and py1 < (ry0 + ry1) / 2.0:
                ry0 = max(ry0, py1 + 1.0)
        if min(ry1, py1) - max(ry0, py0) > 0:
            if px0 >= rx0 and px0 <= rx1 + 1.2 and px0 > (rx0 + rx1) / 2.0:
                rx1 = min(rx1, px0 - 1.0)
            elif px1 <= rx1 and px1 >= rx0 - 1.2 and px1 < (rx0 + rx1) / 2.0:
                rx0 = max(rx0, px1 + 1.0)
    if rx1 <= rx0 or ry1 <= ry0:
        return None
    return [rx0, ry0, rx1, ry1]


def _verify_joint_rescue_span_coverage(
    src_page: pymupdf.Page,
    group_orig_bboxes: Sequence[Sequence[float]],
    group_source_texts: Sequence[str],
    group_eval_protected_entries: Sequence[_ProtectedBoxEntry],
    group_items: Sequence[_ProvisionalTypesetItem],
) -> bool:
    """Verify geometrically that every group-originated span inside the group's original bboxes
    is covered by the group's redaction rects or whiteout rects before any drawing occurs.
    """
    if not group_orig_bboxes or not group_items:
        return False
    prot_boxes = [pe.bbox for pe in group_eval_protected_entries]
    eraser_rects: list[list[float]] = []
    for item in group_items:
        clamped = _compute_clamped_redaction_rect(item.fit_bbox, prot_boxes)
        if clamped is not None:
            eraser_rects.append(clamped)
        for mspan in item.active_math_spans:
            if mspan.orig_overbar_bbox and len(mspan.orig_overbar_bbox) == 4:
                ox0, oy0, ox1, oy1 = (
                    float(mspan.orig_overbar_bbox[0]),
                    float(mspan.orig_overbar_bbox[1]),
                    float(mspan.orig_overbar_bbox[2]),
                    float(mspan.orig_overbar_bbox[3]),
                )
                for wx0, wy0, wx1, wy1 in _subtract_protected_boxes(
                    [ox0 - 0.5, oy0 - 1.0, ox1 + 0.5, oy1 + 1.0],
                    prot_boxes,
                    margin=0.25,
                ):
                    eraser_rects.append([wx0, wy0, wx1, wy1])
        for wr in item.trim_whiteout_rects:
            for wx0, wy0, wx1, wy1 in _subtract_protected_boxes(
                [float(wr[0]), float(wr[1]), float(wr[2]), float(wr[3])],
                prot_boxes,
                margin=0.25,
            ):
                eraser_rects.append([wx0, wy0, wx1, wy1])

    if not eraser_rects:
        return False

    group_union = _union_bboxes(group_orig_bboxes)
    try:
        clip_dict = src_page.get_text("dict", clip=pymupdf.Rect(group_union))
    except Exception:
        return False

    for b_item in clip_dict.get("blocks", []):
        if b_item.get("type", 0) != 0:
            continue
        for ln in b_item.get("lines", []):
            spans_in_group: list[tuple[float, float, float, float, float, float, str]] = []
            for sp in ln.get("spans", []):
                raw_txt = str(sp.get("text", ""))
                if not raw_txt.strip():
                    continue
                sb = sp.get("bbox")
                if not (isinstance(sb, (list, tuple)) and len(sb) == 4):
                    continue
                sx0, sy0, sx1, sy1 = float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])
                mid_x = (sx0 + sx1) * 0.5
                mid_y = (sy0 + sy1) * 0.5
                inside_any_orig = any(
                    float(ob[0]) - 0.5 <= mid_x <= float(ob[2]) + 0.5
                    and float(ob[1]) - 0.5 <= mid_y <= float(ob[3]) + 0.5
                    for ob in group_orig_bboxes
                )
                if not inside_any_orig:
                    continue
                norm_sp = _normalize_extracted_span_text(
                    raw_txt, str(sp.get("font", ""))
                ).strip()
                spans_in_group.append((sx0, sy0, sx1, sy1, mid_x, mid_y, norm_sp))

            if not spans_in_group:
                continue
            line_norm_text = re.sub(
                r"\s+",
                " ",
                " ".join(item[6] for item in spans_in_group if item[6]),
            ).strip()

            for sx0, sy0, sx1, sy1, mid_x, mid_y, norm_sp in spans_in_group:
                covering_non_fb = any(
                    pe.origin != "fallback_text"
                    and (float(pe.bbox[0]) - 1.0 <= sx0 and sx1 <= float(pe.bbox[2]) + 1.0)
                    and (float(pe.bbox[1]) - 1.0 <= mid_y <= float(pe.bbox[3]) + 1.0)
                    for pe in group_eval_protected_entries
                )
                if covering_non_fb:
                    continue
                is_group_span = _is_joint_group_originated_span(
                    norm_sp,
                    line_norm_text,
                    mid_x,
                    mid_y,
                    group_source_texts,
                    group_orig_bboxes=group_orig_bboxes,
                )
                if not is_group_span:
                    continue
                span_area = max(0.0, sx1 - sx0) * max(0.0, sy1 - sy0)
                if span_area <= 0.01:
                    continue
                uncovered = _subtract_protected_boxes(
                    [sx0, sy0, sx1, sy1],
                    eraser_rects,
                    margin=0.0,
                )
                uncovered_area = sum(
                    max(0.0, rx1 - rx0) * max(0.0, ry1 - ry0)
                    for rx0, ry0, rx1, ry1 in uncovered
                )
                if uncovered_area / span_area > 0.05 + 1e-9:
                    return False
    return True


def _bboxes_overlap(b1: Sequence[float], b2: Sequence[float]) -> bool:
    """Return True when two `[x0, y0, x1, y1]` boxes have positive intersection area."""
    return (
        min(float(b1[2]), float(b2[2])) - max(float(b1[0]), float(b2[0])) > 0.0
        and min(float(b1[3]), float(b2[3])) - max(float(b1[1]), float(b2[1])) > 0.0
    )


def _joint_blocks_overlap_connected(ba: Block, bb: Block) -> bool:
    """Return True when two blocks share >=70% x-overlap of narrower width and positive y-overlap."""
    wa = float(ba.bbox[2]) - float(ba.bbox[0])
    wb = float(bb.bbox[2]) - float(bb.bbox[0])
    min_w = min(wa, wb)
    if min_w <= 0.0:
        return False
    x_ov = min(float(ba.bbox[2]), float(bb.bbox[2])) - max(
        float(ba.bbox[0]), float(bb.bbox[0])
    )
    y_ov = min(float(ba.bbox[3]), float(bb.bbox[3])) - max(
        float(ba.bbox[1]), float(bb.bbox[1])
    )
    return (
        x_ov >= _JOINT_RESCUE_MIN_X_OVERLAP_RATIO * min_w - 1e-6
        and y_ov > 0.0
    )


def _connected_components_by_joint_overlap(
    node_ids: Sequence[str],
    blocks_by_id: Mapping[str, Block],
    *,
    pre_merged_ids: Sequence[str] = (),
) -> list[list[str]]:
    """Group deterministically ordered `node_ids` into connected components via joint overlap."""
    n = len(node_ids)
    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    idx_by_id = {nid: i for i, nid in enumerate(node_ids)}
    if len(pre_merged_ids) >= 2:
        anchor_idx = idx_by_id[pre_merged_ids[0]]
        for pid in pre_merged_ids[1:]:
            _union(anchor_idx, idx_by_id[pid])

    for ia in range(n):
        ba = blocks_by_id[node_ids[ia]]
        for ib in range(ia + 1, n):
            bb = blocks_by_id[node_ids[ib]]
            if _joint_blocks_overlap_connected(ba, bb):
                _union(ia, ib)

    comps: dict[int, list[str]] = {}
    for idx, nid in enumerate(node_ids):
        comps.setdefault(_find(idx), []).append(nid)
    return list(comps.values())


def _bbox_matches_any_with_tolerance(
    box: Sequence[float],
    candidates: Sequence[Sequence[float]],
    *,
    tol_pt: float = 1.0,
) -> bool:
    """Return True if every coordinate of `box` matches any candidate within `tol_pt`."""
    if len(box) != 4:
        return False
    bx0, by0, bx1, by1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
    for cand in candidates:
        if len(cand) != 4:
            continue
        if (
            abs(bx0 - float(cand[0])) <= tol_pt + 1e-9
            and abs(by0 - float(cand[1])) <= tol_pt + 1e-9
            and abs(bx1 - float(cand[2])) <= tol_pt + 1e-9
            and abs(by1 - float(cand[3])) <= tol_pt + 1e-9
        ):
            return True
    return False


def _filter_precheck0_obstacles_outside_group(
    precheck0_boxes: Sequence[Sequence[float]],
    group_orig_bboxes: Sequence[Sequence[float]],
    *,
    tol_pt: float = 1.0,
) -> list[list[float]]:
    """Drop `precheck0_boxes` matching any group member's `orig_bbox` within `tol_pt`."""
    return [
        [float(v) for v in lb]
        for lb in precheck0_boxes
        if not _bbox_matches_any_with_tolerance(lb, group_orig_bboxes, tol_pt=tol_pt)
    ]


def _evaluate_joint_rescue_group(
    *,
    src_page: pymupdf.Page,
    joint_gid: str,
    grp_ids: Sequence[str],
    grp_items_orig: Sequence[_ProvisionalTypesetItem],
    grp_eval_prot_entries: Sequence[_ProtectedBoxEntry],
    external_approved_fit_boxes: Sequence[Sequence[float]],
    try_refit_fn: Callable[
        [_ProvisionalTypesetItem, list[float], float, float, Sequence[Block]],
        tuple[tuple[float, list[str], float, float | None, float] | None, float, bool],
    ],
    reconcile_rescue_details_fn: Callable[
        [_ProvisionalTypesetItem, list[float], float],
        tuple[dict[str, Any] | None, dict[str, Any] | None],
    ],
) -> tuple[list[_ProvisionalTypesetItem] | None, str | None, dict[str, Any] | None]:
    """Evaluate all Track C gates for a candidate sibling group without mutating blocks/issues.

    Returns `(approved_items_or_None, rejection_reason_or_None, rejected_span_or_None)`.
    """
    grp_blocks = [it.blk for it in grp_items_orig]
    grp_source_texts = [
        it.source_text_for_checks or it.blk.source_text for it in grp_items_orig
    ]
    grp_orig_bboxes = [list(it.orig_bbox) for it in grp_items_orig]
    grp_eval_prot_boxes = [list(pe.bbox) for pe in grp_eval_prot_entries]
    external_fit_boxes_list = [list(eb) for eb in external_approved_fit_boxes]

    # Check overbar overlap against group_eval_prot_boxes
    for it in grp_items_orig:
        for ms in it.active_math_spans:
            if ms.orig_overbar_bbox and len(ms.orig_overbar_bbox) == 4:
                ob_box = [float(v) for v in ms.orig_overbar_bbox]
                if any(
                    bbox_iou(ob_box, pb) > 0.02
                    or bbox_intersection_ratio(pb, ob_box) > 0.05
                    or bbox_intersection_ratio(ob_box, pb) > 0.05
                    for pb in grp_eval_prot_boxes
                ):
                    return None, "overbar_protected_overlap", None

    # Compute consecutive seam boundaries for overlapping consecutive members
    seam_obs_by_id: dict[str, list[list[float]]] = {bid: [] for bid in grp_ids}
    for idx_g in range(len(grp_blocks) - 1):
        b_cur = grp_blocks[idx_g]
        b_nxt = grp_blocks[idx_g + 1]
        x_ov = min(float(b_cur.bbox[2]), float(b_nxt.bbox[2])) - max(
            float(b_cur.bbox[0]), float(b_nxt.bbox[0])
        )
        ov_y0 = max(float(b_cur.bbox[1]), float(b_nxt.bbox[1]))
        ov_y1 = min(float(b_cur.bbox[3]), float(b_nxt.bbox[3]))
        if x_ov > 0.0 and ov_y1 > ov_y0:
            seam_y = round((ov_y0 + ov_y1) * 0.5, 2)
            cx0, cx1 = float(b_cur.bbox[0]), float(b_cur.bbox[2])
            cy1 = float(b_cur.bbox[3])
            seam_obs_by_id[b_cur.id].append(
                [cx0, seam_y + 1.0, cx1, max(cy1, seam_y + 2.0)]
            )
            nx0, ny0, nx1 = (
                float(b_nxt.bbox[0]),
                float(b_nxt.bbox[1]),
                float(b_nxt.bbox[2]),
            )
            seam_obs_by_id[b_nxt.id].append(
                [nx0, min(ny0, seam_y - 2.0), nx1, seam_y - 1.0]
            )

    filtered_precheck0_by_id: dict[str, list[list[float]]] = {
        it.blk.id: _filter_precheck0_obstacles_outside_group(
            it.precheck0_obstacle_boxes,
            grp_orig_bboxes,
            tol_pt=1.0,
        )
        for it in grp_items_orig
    }

    # First pass: trim all members (y-trim, falling back to x-trim) and verify non-overlap
    trimmed_by_id: dict[str, tuple[list[float], bool, bool, bool, bool, float, float]] = {}
    for it in grp_items_orig:
        obstacles = (
            list(grp_eval_prot_boxes)
            + list(filtered_precheck0_by_id[it.blk.id])
            + external_fit_boxes_list
            + seam_obs_by_id[it.blk.id]
        )
        t_box, t_top, t_bot, t_left, t_right, loss_ratio, width_loss_ratio, trim_fail = (
            _trim_joint_rescue_bbox(
                it.orig_bbox,
                obstacles,
                margin=1.0,
            )
        )
        if trim_fail is not None or t_box is None:
            return None, trim_fail or "trim_no_free_y_interval", None
        trimmed_by_id[it.blk.id] = (
            t_box,
            t_top,
            t_bot,
            t_left,
            t_right,
            loss_ratio,
            width_loss_ratio,
        )

    # Approval condition #9 & Mandatory 1: no two fit_bboxes within the group
    # or against external approved items may overlap
    grp_fit_boxes = [trimmed_by_id[bid][0] for bid in grp_ids]
    for ia in range(len(grp_fit_boxes)):
        for ib in range(ia + 1, len(grp_fit_boxes)):
            if _bboxes_overlap(grp_fit_boxes[ia], grp_fit_boxes[ib]):
                return None, "internal_fit_overlap", None

    if any(
        _bboxes_overlap(gf, eb)
        for gf in grp_fit_boxes
        for eb in external_fit_boxes_list
    ):
        return None, "external_approved_overlap", None

    # Second pass: double-printing check (with sibling fit_bboxes as extra coverage) + refit
    approved_fit_boxes = list(grp_fit_boxes) + list(external_fit_boxes_list)
    candidate_grp_items: list[_ProvisionalTypesetItem] = []
    for it in grp_items_orig:
        t_box, t_top, t_bot, t_left, t_right, loss_ratio, width_loss_ratio = trimmed_by_id[
            it.blk.id
        ]
        extra_cov = [
            trimmed_by_id[oid][0] for oid in grp_ids if oid != it.blk.id
        ]
        orig_ov_entries = [
            pe
            for pe in grp_eval_prot_entries
            if min(float(it.orig_bbox[2]), float(pe.bbox[2]))
            - max(float(it.orig_bbox[0]), float(pe.bbox[0]))
            > 0.0
            and min(float(it.orig_bbox[3]), float(pe.bbox[3]))
            - max(float(it.orig_bbox[1]), float(pe.bbox[1]))
            > 0.0
        ] + [
            _ProtectedBoxEntry(bbox=lb, origin="fallback_text")
            for lb in filtered_precheck0_by_id[it.blk.id]
        ]
        kept_outside_spans: list[list[float]] = []
        has_dbl, t_whiteouts, dbl_diag = _evaluate_phase2_trim_double_printing_with_diag(
            src_page=src_page,
            source_text=it.source_text_for_checks or it.blk.source_text,
            orig_bbox=it.orig_bbox,
            trimmed_bbox=t_box,
            trimmed_top=t_top,
            trimmed_bottom=t_bot,
            overlapping_prot_entries=orig_ov_entries,
            extra_covered_bboxes=extra_cov,
            group_source_texts=grp_source_texts,
            group_orig_bboxes=grp_orig_bboxes,
            approved_fit_boxes=approved_fit_boxes,
            kept_outside_spans_out=kept_outside_spans,
            trimmed_left=t_left,
            trimmed_right=t_right,
        )
        if has_dbl:
            rej_span = (
                {"block_id": it.blk.id, **dbl_diag}
                if dbl_diag is not None
                else None
            )
            return None, "double_printing_risk", rej_span
        n_fb_em = 1.20 if (it.blk.split_role == "bottom" or t_top) else 0.95
        n_vs_em = 0.15 if (it.blk.split_role == "top" or t_bot) else 0.45
        refit_res, _, _ = try_refit_fn(
            it,
            t_box,
            n_fb_em,
            n_vs_em,
            [it.blk],
        )
        if refit_res is None:
            return None, "refit_failed", None
        n_sz, n_lines, n_lhf, n_relaxed_pt, _ = refit_res
        j_details: dict[str, Any] = {
            "orig_bbox": list(it.orig_bbox),
            "trimmed_bbox": list(t_box),
            "height_loss_ratio": round(loss_ratio, 4),
            "joint_rescue": True,
            "joint_group_block_ids": list(grp_ids),
        }
        if t_left or t_right:
            j_details["x_trimmed"] = True
            j_details["width_loss_ratio"] = round(width_loss_ratio, 4)
        if kept_outside_spans:
            j_details["joint_rescue_kept_outside_spans"] = [
                list(kb) for kb in kept_outside_spans
            ]
        if n_lhf != 1.32 or n_relaxed_pt is not None:
            j_details["line_height_factor"] = n_lhf
        if n_relaxed_pt is not None:
            j_details["relaxed_min_font_pt"] = n_relaxed_pt

        upd_h_details, upd_p_details = reconcile_rescue_details_fn(
            it, t_box, n_sz
        )
        candidate_grp_items.append(
            _ProvisionalTypesetItem(
                blk=it.blk,
                fitted_size=n_sz,
                wrapped_lines=n_lines,
                active_math_spans=it.active_math_spans,
                fit_bbox=t_box,
                first_baseline_em=n_fb_em,
                vertical_slack_em=n_vs_em,
                trimmed_top=t_top,
                trimmed_bot=t_bot,
                orig_bbox=it.orig_bbox,
                render_ready_text=it.render_ready_text,
                fit_initial_font=it.fit_initial_font,
                phase1_fitted_size=it.phase1_fitted_size,
                effective_min_font=it.effective_min_font,
                source_ref_font_size=it.source_ref_font_size,
                precheck0_obstacle_boxes=it.precheck0_obstacle_boxes,
                was_protected_trimmed=bool(t_top or t_bot or t_left or t_right),
                protected_overlap_details=j_details,
                trim_whiteout_rects=t_whiteouts,
                source_text_for_checks=it.source_text_for_checks,
                line_height_factor=n_lhf,
                heading_rescue_details=upd_h_details,
                paragraph_expand_details=upd_p_details,
                dropped_ctrl_records=list(it.dropped_ctrl_records),
                joint_group_id=joint_gid,
            )
        )

    if len(candidate_grp_items) != len(grp_ids):
        return None, "refit_failed", None

    # Approval condition #10: geometric verification that every group-originated
    # span within the group's original bboxes is covered by redactions or whiteouts.
    if not _verify_joint_rescue_span_coverage(
        src_page=src_page,
        group_orig_bboxes=[list(b.bbox) for b in grp_blocks],
        group_source_texts=grp_source_texts,
        group_eval_protected_entries=grp_eval_prot_entries,
        group_items=candidate_grp_items,
    ):
        return None, "span_coverage_insufficient", None

    return candidate_grp_items, None, None


def _build_math_span_boundary_regex(cand: str) -> re.Pattern[str]:
    """Compile a word-boundary-aware regex for matching `cand` without splitting ASCII/math tokens."""
    left_guard = (
        r"(?<![A-Za-z0-9\U0001d400-\U0001d7ff])"
        if cand and _WORD_MATH_CHAR_RE.match(cand[0])
        else ""
    )
    right_guard = (
        r"(?![A-Za-z0-9\U0001d400-\U0001d7ff])"
        if cand and _WORD_MATH_CHAR_RE.match(cand[-1])
        else ""
    )
    return re.compile(left_guard + re.escape(cand) + right_guard)


def _join_line_spans_with_ranges(
    spans: list[dict],
) -> tuple[str, list[tuple[int, int] | None]]:
    """Join raw spans in a PDF line inserting missing horizontal word gaps, and return span char ranges."""
    line_sizes = [float(s.get("size", 10.0)) for s in spans if str(s.get("text", "")).strip()]
    max_line_size = max(line_sizes) if line_sizes else 10.0
    line_parts: list[str] = []
    span_ranges: list[tuple[int, int] | None] = [None] * len(spans)
    cur_len = 0
    prev_span: dict | None = None
    prev_text_out = ""

    for s_idx, s in enumerate(spans):
        t = _normalize_extracted_span_text(str(s.get("text", "")), str(s.get("font", "")))
        if not t:
            continue
        if prev_span is not None:
            prev_t = prev_text_out
            prev_bbox = prev_span.get("bbox")
            cur_bbox = s.get("bbox")
            if (
                prev_t
                and prev_t[-1] == " "
                and t[0] == " "
            ):
                t = t.lstrip(" ")
                if not t:
                    continue
            if (
                prev_t
                and not prev_t[-1].isspace()
                and not t[0].isspace()
                and isinstance(prev_bbox, (list, tuple))
                and len(prev_bbox) == 4
                and isinstance(cur_bbox, (list, tuple))
                and len(cur_bbox) == 4
            ):
                dx = float(cur_bbox[0]) - float(prev_bbox[2])
                if dx >= max(1.8, max_line_size * 0.22):
                    has_prose_boundary = bool(
                        re.search(r"(?:[A-Za-z]{2,}|\b[aI])$", prev_t)
                        or re.match(r"^\(?([A-Za-z]{2,}|[aI])\b", t)
                    )
                    if (
                        has_prose_boundary
                        and t[0] not in ".,;:!?)]}’”'"
                        and prev_t[-1] not in "([{‘“"
                    ):
                        line_parts.append(" ")
                        cur_len += 1
        span_start = cur_len
        line_parts.append(t)
        cur_len += len(t)
        span_ranges[s_idx] = (span_start, cur_len)
        prev_span = s
        prev_text_out = t

    return "".join(line_parts), span_ranges
# Disallow 3+ letter plain ASCII prose words inside math function args unless they are known math functions
_NON_PROSE_ARG = (
    r"\((?!(?:(?!"
    + _KNOWN_MATH_FUNCS
    + r"\b)[^()\n])*\b(?!(?:"
    + _KNOWN_MATH_FUNCS
    + r")\b)[A-Za-z]{3,}\b)[^()\n]+\)"
)
_MATH_FUNC_CALL = (
    r"(?<![A-Za-z0-9\U0001d400-\U0001d7ff])(?:"
    + _KNOWN_MATH_FUNCS
    + r"\s*"
    + _NON_PROSE_ARG
    + r"|(?:"
    + _HAT_CHARS
    + r"\s*)?"
    + _SMP_OR_GREEK_OR_OP
    + r"[\U0001d400-\U0001d7ff\u0370-\u03ff∇∂∑∏∐∫∬∭∮√A-Za-z0-9′″'\u2217∗"
    + _VS_CHARS
    + r"]*"
    + _SUBSUP_TAIL
    + _NON_PROSE_ARG
    + r"|(?!(?:"
    + _PROSE_SHORT_WORDS
    + r")\b)(?:"
    + _HAT_CHARS
    + r"\s*)?[A-Za-z]{1,2}(?:[′″']+)+"
    + _SUBSUP_TAIL
    + r"\([^()\n]+\)"
    + r"|(?!(?:"
    + _PROSE_SHORT_WORDS
    + r")\b)(?:"
    + _HAT_CHARS
    + r"\s*)?[A-Za-z]{1,2}"
    + _SUBSUP_TAIL
    + _NON_PROSE_ARG
    + r")"
)
_MATH_SET_ATOM = r"\{(?!v\d+\})[^}\n]*" + _SMP_OR_GREEK_OR_OP + r"[^}\n]*\}"
_MATH_NORM_ATOM = (
    r"∥(?![^\n∥]*\b[A-Za-z]{4,}\s+[A-Za-z]{4,}\b)[^∥\n]{1,48}∥" + _SUBSUP_TAIL
)
_MATH_DIM_ATOM = r"\b\d+(?:\.\d+)?(?:\s*[×±]\s*\d+(?:\.\d+)?)+\b"
_MATH_SCI_ATOM = (
    r"(?<![A-Za-z\U0001d400-\U0001d7ff])\d+(?:\.\d+)?(?:e|E|\U0001d452)[+\-−]?\d+\b"
)
_MATH_SYMBOL_ATOM = (
    r"(?:[−\-]\s*)?(?:"
    + _HAT_CHARS
    + r"\s*)?"
    + _SMP_OR_GREEK_OR_OP
    + r"(?:\s*[_^]\s*(?:\{[^}]+\}|[0-9A-Za-z\u0370-\u03ff\U0001d400-\U0001d7ff+\-()∗]+)|[\U0001d400-\U0001d7ff\u0370-\u03ff∇∂∑∏∐∫∬∭∮√0-9′″'\u2217∗"
    + _VS_CHARS
    + r"]|(?<=[\u2217∗])\s+\d+)*"
)
_MATH_ASCII_SUBSUP_ATOM = (
    r"(?<![A-Za-z0-9\U0001d400-\U0001d7ff])[A-Za-z0-9]+(?:[′″']+)?(?:\s*[_^]\s*(?:\{[^}]+\}|[0-9A-Za-z\u0370-\u03ff\U0001d400-\U0001d7ff+\-()∗]+))+"
    r"|(?<![A-Za-z0-9\U0001d400-\U0001d7ff])[A-Za-z]+(?:[′″']+)(?:[0-9A-Za-z_^{}\(\)]*)"
)
_MATH_ATOM = (
    r"(?:"
    + _MATH_SET_ATOM
    + r"|"
    + _MATH_NORM_ATOM
    + r"|"
    + _MATH_FUNC_CALL
    + r"|"
    + _MATH_DIM_ATOM
    + r"|"
    + _MATH_SCI_ATOM
    + r"|"
    + _MATH_SYMBOL_ATOM
    + r"|"
    + _MATH_ASCII_SUBSUP_ATOM
    + r"|(?<![A-Za-z0-9\U0001d400-\U0001d7ff])[\u2200-\u22ff\u2190-\u21ff]+[\ufe00\ufe01]?[A-Za-z\u0370-\u03ff\U0001d400-\U0001d7ff0-9_^{}\(\)′″']*"
    + r")"
)
_MATH_RHS_ATOM = (
    r"(?:"
    + _MATH_ATOM
    + r"|"
    + _NON_PROSE_ARG
    + r"|[A-Za-z\u0370-\u03ff\U0001d400-\U0001d7ff][A-Za-z0-9_′″']*"
    + _NON_PROSE_ARG
    + r"|[0-9]+(?:\.[0-9]+)?(?:e[+\-]?\d+)?"
    + r"|(?<![A-Za-z\U0001d400-\U0001d7ff])[A-Za-z0-9_^{}′″']+(?:\([^()\n]*\))?(?![A-Za-z])"
    + r")"
)
_INLINE_MATH_EXPR_RE = re.compile(
    r"(?:"
    r"\$[^$]+\$"
    r"|"
    + _MATH_ATOM
    + r"(?:\s*[=<>≤≥≈≠±+\-−*/×⋅·∈∉⊂⊆∪∩]\s*"
    + _MATH_RHS_ATOM
    + r")*"
    r"|(?<![A-Za-z0-9\U0001d400-\U0001d7ff])[A-Za-z\u0370-\u03ff\U0001d400-\U0001d7ff][A-Za-z0-9\u0370-\u03ff\U0001d400-\U0001d7ff_^{}′″']*\s*[=≈≠≤≥]\s*"
    + _MATH_RHS_ATOM
    + r"(?:\s*[+\-−*/×⋅·]\s*"
    + _MATH_RHS_ATOM
    + r")*"
    r")"
)
_EQUATION_NUM_ONLY_RE = re.compile(r"^\s*\(\d+(?:\.\d+)*[a-z]?\)\s*$")
# Known TeX extension font (e.g. txexs) operator + Variation Selector-1/2 pairs where
# U+FE00/U+FE01 selects operator display/text size in TeX but has no standalone PDF glyph.
_KNOWN_TEX_OPERATOR_VS_RE = re.compile(r"([√∑∏∐∫∬∭∮⋀⋁⋂⋃])[\ufe00\ufe01]")
_SMP_TOUNICODE_HEX_RE = re.compile(rb"<([0-9a-fA-F]{5,6})>")
_BFCHAR_SECTION_RE = re.compile(rb"(beginbfchar\b)(.*?)(\bendbfchar)", re.DOTALL)
_BFRANGE_SECTION_RE = re.compile(rb"(beginbfrange\b)(.*?)(\bendbfrange)", re.DOTALL)
_BFCHAR_PAIR_RE = re.compile(rb"(<[0-9A-Fa-f]+>)(\s*)(<[0-9A-Fa-f]+>)")
_BFRANGE_TRIPLE_RE = re.compile(
    rb"(<[0-9A-Fa-f]+>)(\s*)(<[0-9A-Fa-f]+>)(\s*)(<[0-9A-Fa-f]+>|\[[^\]]*\])",
    re.DOTALL,
)
_HEX_TOKEN_RE = re.compile(rb"<([0-9A-Fa-f]+)>")


def normalize_for_pdf_rendering(text: str) -> str:
    """Normalize text strictly for PDF glyph measurement and rendering by stripping
    only known TeX operator variation selectors (e.g. √+U+FE01, ∑+U+FE01) and converting
    non-breaking spaces (`\\xa0`) to standard spaces, while keeping any unknown/unsupported
    variation selector intact so pre-redaction glyph checks can safely fall back.
    """
    if not text:
        return ""
    return _KNOWN_TEX_OPERATOR_VS_RE.sub(r"\1", text.replace("\xa0", " "))


def _is_math_preferred_codepoint(cp: int) -> bool:
    """Return True for Unicode codepoints that should prefer the math fallback font
    over the Japanese text font when available (avoids CJK ambiguous-width glyphs
    and shared-GID ToUnicode collisions such as U+2212/U+FF0D or U+02C6/U+0302 in YuGothR).
    """
    return (
        (0x1D400 <= cp <= 0x1D7FF)  # Mathematical Alphanumeric Symbols (SMP)
        or (0x2200 <= cp <= 0x22FF)  # Mathematical Operators (−, √, ∑, ∏, ∫, ≤, ≥, ≠, ≈)
        or (0x2A00 <= cp <= 0x2AFF)  # Supplemental Mathematical Operators
        or (0x27C0 <= cp <= 0x27EF)  # Miscellaneous Mathematical Symbols-A
        or (0x2980 <= cp <= 0x29FF)  # Miscellaneous Mathematical Symbols-B
        or (0x2190 <= cp <= 0x21FF)  # Arrows
        or (0x2100 <= cp <= 0x214F)  # Letterlike Symbols
        or (0x2070 <= cp <= 0x209F)  # Superscripts and Subscripts
        or (0x0370 <= cp <= 0x03FF)  # Greek and Coptic (Φ, π, φ, etc.)
        or (0x0300 <= cp <= 0x036F)  # Combining Diacritical Marks
        or (0x20D0 <= cp <= 0x20FF)  # Combining Diacritical Marks for Symbols
        or cp in (0x02C6, 0x02DC, 0x2032, 0x2033, 0x2034, 0x00B1, 0x00D7, 0x00F7)
    )


def _is_disallowed_font_codepoint(cp: int) -> bool:
    """Return True for control, variation-selector, replacement/specials, and PUA
    codepoints that must never be selected for rendering via any font tier.
    """
    return (
        cp < 0x20
        or cp == 0x7F
        or (0x0080 <= cp <= 0x009F)  # C1 controls
        or (0x180B <= cp <= 0x180D)  # Mongolian Free Variation Selectors 1..3
        or cp == 0x180F  # Mongolian Free Variation Selector 4
        or (0xFE00 <= cp <= 0xFE0F)  # Variation Selectors 1..16
        or (0xE0100 <= cp <= 0xE01EF)  # Variation Selectors Supplement (17..256)
        or (0xFFF9 <= cp <= 0xFFFD)  # Specials (interlinear annotations, U+FFFC, U+FFFD)
        or (0xE000 <= cp <= 0xF8FF)  # BMP Private Use Area
        or (0xF0000 <= cp <= 0x10FFFF)  # Supplementary PUA-A / PUA-B
    )


def _select_char_font(
    ch: str,
    ja_font_tag: str,
    ja_font: pymupdf.Font,
    math_font_tag: str | None = None,
    math_font: pymupdf.Font | None = None,
    symbol_font_tag: str | None = None,
    symbol_font: pymupdf.Font | None = None,
) -> tuple[str, pymupdf.Font] | None:
    """Select the exact `(font_tag, pymupdf.Font)` for a single character `ch`, used
    identically across glyph verification, width measurement, and PDF rendering.
    Returns `None` if none of `ja_font`, `math_font`, or `symbol_font` has a glyph for `ch`.
    """
    cp = ord(ch)
    if ch in (" ", "\t", "\n", "\r", "\xa0") or (
        cp >= 0x20 and not (0x0080 <= cp <= 0x009F) and ch.isspace()
    ):
        return (ja_font_tag, ja_font)
    if _is_disallowed_font_codepoint(cp):
        return None
    if _is_math_preferred_codepoint(cp):
        if math_font is not None and math_font_tag and math_font.has_glyph(cp) != 0:
            return (math_font_tag, math_font)
        if ja_font.has_glyph(cp) != 0:
            return (ja_font_tag, ja_font)
    else:
        if ja_font.has_glyph(cp) != 0:
            return (ja_font_tag, ja_font)
        if math_font is not None and math_font_tag and math_font.has_glyph(cp) != 0:
            return (math_font_tag, math_font)
    # Never route format control characters (Cf, e.g. U+200B..U+200F, U+202A..U+202E,
    # U+2060..U+2064) to the 3rd-tier symbol fallback font (fonts such as DejaVuSerif map
    # dummy/control glyphs for them), while preserving existing ja/math font behavior.
    if unicodedata.category(ch) == "Cf":
        return None
    if symbol_font is not None and symbol_font_tag and symbol_font.has_glyph(cp) != 0:
        return (symbol_font_tag, symbol_font)
    return None


def _segment_line_into_font_runs(
    line_str: str,
    ja_font_tag: str,
    ja_font: pymupdf.Font,
    math_font_tag: str | None = None,
    math_font: pymupdf.Font | None = None,
    symbol_font_tag: str | None = None,
    symbol_font: pymupdf.Font | None = None,
) -> list[tuple[str, pymupdf.Font, str]]:
    """Split a single normalized line string into contiguous `(font_tag, font_obj, run_text)` runs."""
    runs: list[tuple[str, pymupdf.Font, str]] = []
    for ch in line_str:
        sel = _select_char_font(
            ch,
            ja_font_tag,
            ja_font,
            math_font_tag,
            math_font,
            symbol_font_tag,
            symbol_font,
        )
        tag, fobj = sel if sel is not None else (ja_font_tag, ja_font)
        if runs and runs[-1][0] == tag:
            runs[-1] = (tag, fobj, runs[-1][2] + ch)
        else:
            runs.append((tag, fobj, ch))
    return runs


def _merge_horizontal_visual_lines(raw_lines: list[dict]) -> list[dict]:
    """Merge consecutive PyMuPDF line dicts that belong to the same horizontal visual line
    (e.g. when a superscript+subscript stack like `𝑃^∗_2` or a radical `√(𝑎^2 + 𝑏^2)` caused
    PyMuPDF to split one line into consecutive horizontal segments).
    """
    merged: list[dict] = []
    for ln in raw_lines:
        spans = [s for s in ln.get("spans", []) if str(s.get("text", ""))]
        if not spans:
            continue
        raw_bbox = ln.get("bbox")
        if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
            lb = [float(x) for x in raw_bbox]
        else:
            s_boxes = [
                s["bbox"]
                for s in spans
                if isinstance(s.get("bbox"), (list, tuple)) and len(s["bbox"]) == 4
            ]
            lb = (
                [
                    min(float(b[0]) for b in s_boxes),
                    min(float(b[1]) for b in s_boxes),
                    max(float(b[2]) for b in s_boxes),
                    max(float(b[3]) for b in s_boxes),
                ]
                if s_boxes
                else [0.0, 0.0, 0.0, 0.0]
            )
        if merged:
            prev = merged[-1]
            pb = prev["bbox"]
            y_ov = min(pb[3], lb[3]) - max(pb[1], lb[1])
            if y_ov >= 4.0 and lb[0] >= pb[2] - 6.0:
                prev["spans"].extend(spans)
                prev["bbox"] = [
                    min(pb[0], lb[0]),
                    min(pb[1], lb[1]),
                    max(pb[2], lb[2]),
                    max(pb[3], lb[3]),
                ]
                continue
        merged.append({"bbox": lb, "spans": list(spans)})
    return merged


def _sub_runs_signature(
    sub_runs: list[InlineMathSubRun],
) -> tuple[tuple[int, int, str, int], ...]:
    """Return a canonical structural signature for nested script sub-runs."""
    return tuple((sr.start, sr.end, sr.role, sr.level) for sr in sub_runs)


def _build_script_sub_runs(
    part_records: list[tuple[str, float, float]],
    role_lit: Literal["super", "sub"],
    base_sz: float,
    lead_ws: int,
    end_ws_limit: int,
) -> tuple[list[InlineMathSubRun], str | None]:
    """Classify span size/offset tiers inside a compound super/sub group into L1/L2 `InlineMathSubRun`s.

    Returns `(sub_runs, unrepresentable_reason)`. Single-tier L1 scripts yield `([], None)`.
    Nesting depth >= 3 sets `unrepresentable_reason="UNREPRESENTABLE_DEEP_NESTED_MATH"`
    so rendering falls back explicitly instead of silently flattening deep scripts.
    """
    non_ws_sizes = [p_sz for p_t, p_sz, _ in part_records if p_t.strip()]
    if not non_ws_sizes:
        return [], None
    l1_sz = max(non_ws_sizes)
    tier2_sizes = [sz for sz in non_ws_sizes if sz < l1_sz * 0.84]
    if not tier2_sizes:
        return [], None
    l2_sz = max(tier2_sizes)
    if any(sz < l2_sz * 0.84 for sz in tier2_sizes):
        return [], "UNREPRESENTABLE_DEEP_NESTED_MATH"

    t1_oys = [
        p_oy for p_t, p_sz, p_oy in part_records if p_t.strip() and p_sz >= l1_sz * 0.84
    ]
    l1_ref_oy = statistics.median(t1_oys) if t1_oys else part_records[0][2]

    sub_runs: list[InlineMathSubRun] = []
    raw_cursor = 0
    for p_t, p_sz, p_oy in part_records:
        raw_s = raw_cursor
        raw_e = raw_cursor + len(p_t)
        raw_cursor = raw_e
        cs = max(raw_s, lead_ws) - lead_ws
        ce = min(raw_e, end_ws_limit) - lead_ws
        if cs >= ce:
            continue
        if not p_t.strip() or p_sz >= l1_sz * 0.84:
            sr_role: Literal["super", "sub"] = role_lit
            sr_level = 1
            sr_scale = 0.78
            sr_dy = -0.29 if role_lit == "super" else 0.18
        else:
            sr_level = 2
            sr_scale = round(
                max(0.42, min(0.78 * 0.82, 0.78 * (p_sz / max(l1_sz, 1e-3)))),
                3,
            )
            delta_oy_em = (p_oy - l1_ref_oy) / max(base_sz, 1e-3)
            if role_lit == "sub":
                if delta_oy_em >= 0.03:
                    sr_role = "sub"
                    sr_dy = round(0.18 + max(0.08, min(0.16, delta_oy_em)), 3)
                elif delta_oy_em <= -0.03:
                    sr_role = "super"
                    sr_dy = round(0.18 + min(-0.07, max(-0.14, delta_oy_em)), 3)
                else:
                    sr_role = "sub"
                    sr_dy = 0.18
            else:
                if delta_oy_em <= -0.03:
                    sr_role = "super"
                    sr_dy = round(-0.29 + min(-0.08, max(-0.16, delta_oy_em)), 3)
                elif delta_oy_em >= 0.03:
                    sr_role = "sub"
                    sr_dy = round(-0.29 + max(0.07, min(0.14, delta_oy_em)), 3)
                else:
                    sr_role = "super"
                    sr_dy = -0.29

        if (
            sub_runs
            and sub_runs[-1].end == cs
            and sub_runs[-1].role == sr_role
            and sub_runs[-1].level == sr_level
            and sub_runs[-1].scale == sr_scale
            and sub_runs[-1].dy_em == sr_dy
        ):
            sub_runs[-1] = sub_runs[-1].model_copy(update={"end": ce})
        else:
            sub_runs.append(
                InlineMathSubRun(
                    start=cs,
                    end=ce,
                    role=sr_role,
                    level=sr_level,
                    scale=sr_scale,
                    dy_em=sr_dy,
                )
            )
    return sub_runs, None


def _is_maskable_math_script_span(
    prev_span_dict: dict | None,
    base_tok: str,
    group_text: str,
    role_lit: Literal["super", "sub"],
) -> bool:
    """Return True if a base+script math token (e.g. `h_t`, `t_0`, `t_N`, `a_t`) should be masked,
    while excluding English ordinals (`1st`, `2nd`) and upright prose footnotes (`method^1`).
    """
    if role_lit == "super" and base_tok.isdigit():
        if group_text.lower() in ("st", "nd", "rd", "th"):
            return False
    prev_font = str(prev_span_dict.get("font", "")).lower() if prev_span_dict else ""
    prev_is_math_font = any(
        tok in prev_font for tok in ("cmmi", "cmsy", "cmex", "math", "italic", "oblique")
    ) or bool(re.search(r"[\u0370-\u03ff\U0001d400-\U0001d7ff]", base_tok))
    if role_lit == "super" and not prev_is_math_font:
        if (
            base_tok.isdigit()
            and len(base_tok) >= 3
            and re.fullmatch(r"[0-9,\s]+", group_text)
        ):
            return False
        if (
            base_tok.isascii()
            and base_tok.isalpha()
            and re.fullmatch(r"[0-9,\-−–\s*∗†‡§¶]+", group_text)
            and (
                (len(base_tok) >= 3 and not re.fullmatch(_KNOWN_MATH_FUNCS, base_tok))
                or base_tok.lower() in _PROSE_STOPWORD_SET
            )
        ):
            return False
    return True


def extract_inline_math_spans_with_candidates(
    raw_lines: list[dict],
    page_drawings: list[dict] | None = None,
    *,
    allow_standalone_math_vars: bool = True,
) -> tuple[list[InlineMathSpan], list[UnmaskedMathVariableCandidate]]:
    """Extract structured `InlineMathSpan` annotations and unmasked single-letter math variable
    candidates strictly from the PDF's span geometry and vector line drawings.
    """
    lines = _normalize_lines_for_extraction(
        _merge_horizontal_visual_lines(raw_lines), emit_log=False
    )
    block_line_parts: list[str] = []
    block_cursor = 0
    span_global_ranges: dict[tuple[int, int], tuple[int, int]] = {}
    for line_idx, line in enumerate(lines):
        spans = line.get("spans", [])
        if not spans:
            continue
        joined_line, local_ranges = _join_line_spans_with_ranges(spans)
        stripped_line = joined_line.strip()
        if not stripped_line:
            continue
        lstrip_delta = len(joined_line) - len(joined_line.lstrip())
        if block_line_parts:
            block_cursor += 1
        line_base = block_cursor
        for s_idx, rng in enumerate(local_ranges):
            if rng is None:
                continue
            ls, le = rng
            gs = line_base + max(0, ls - lstrip_delta)
            ge = line_base + max(0, min(le - lstrip_delta, len(stripped_line)))
            span_global_ranges[(line_idx, s_idx)] = (gs, ge)
        block_line_parts.append(stripped_line)
        block_cursor += len(stripped_line)
    block_text = " ".join(block_line_parts)

    spans_out: list[InlineMathSpan] = []
    seen_keys: set[tuple[str, str, str, tuple[tuple[int, int, str, int], ...]]] = set()
    script_char_ranges: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    all_protected_span_ranges: list[tuple[int, int]] = []
    script_base_positions: set[tuple[int, int]] = set()
    line_span_roles: list[list[str]] = [[] for _ in lines]
    maskable_script_keys: set[tuple[str, str, str]] = set()

    def _add(
        item: InlineMathSpan,
        script_range: tuple[int, int] | None = None,
        maskable: bool = False,
    ) -> None:
        base_key = (item.role, item.context_text, item.target_text)
        sig_key = (
            item.role,
            item.context_text,
            item.target_text,
            _sub_runs_signature(item.sub_runs),
        )
        if script_range is not None:
            script_char_ranges.setdefault(base_key, []).append(script_range)
            all_protected_span_ranges.append(script_range)
        if maskable:
            maskable_script_keys.add(base_key)
        if sig_key not in seen_keys:
            seen_keys.add(sig_key)
            spans_out.append(item)

    for line_idx, line in enumerate(lines):
        spans = line["spans"]
        line_sizes = [
            float(s.get("size", 10.0)) for s in spans if str(s.get("text", "")).strip()
        ]
        if not line_sizes:
            continue
        max_sz = max(line_sizes)
        base_origins = [
            float(s["origin"][1])
            for s in spans
            if isinstance(s.get("origin"), (list, tuple))
            and len(s["origin"]) >= 2
            and float(s.get("size", 10.0)) >= max_sz * 0.86
            and str(s.get("text", "")).strip() != "ˆ"
        ]
        if base_origins:
            baseline_y = statistics.median(base_origins)
        else:
            first_orig = spans[0].get("origin")
            baseline_y = (
                float(first_orig[1])
                if isinstance(first_orig, (list, tuple)) and len(first_orig) >= 2
                else 0.0
            )

        script_base_by_idx: dict[int, tuple[str, Literal["super", "sub"], str]] = {}
        span_roles: list[str] = []
        for s in spans:
            s_raw = normalize_for_pdf_rendering(str(s.get("text", "")))
            s_st = s_raw.strip()
            if not s_st:
                span_roles.append("space")
                continue
            if s_st == "ˆ":
                span_roles.append("hat")
                continue
            s_sz = float(s.get("size", 10.0))
            s_orig = s.get("origin")
            if not (isinstance(s_orig, (list, tuple)) and len(s_orig) >= 2):
                span_roles.append("normal")
                continue
            s_oy = float(s_orig[1])
            s_is_sup = s_sz < max_sz * 0.86 and s_oy < baseline_y - max_sz * 0.10
            s_is_sub = (
                not s_is_sup
                and s_sz < max_sz * 0.86
                and s_oy > baseline_y + max_sz * 0.08
            )
            if s_is_sup:
                span_roles.append("super")
            elif s_is_sub:
                span_roles.append("sub")
            else:
                span_roles.append("normal")
        line_span_roles[line_idx] = span_roles

        idx = 0
        while idx < len(spans):
            cur_idx = idx
            idx += 1
            s = spans[cur_idx]
            raw_t = normalize_for_pdf_rendering(str(s.get("text", "")))
            st = raw_t.strip()
            if not st:
                continue
            s_bbox = s.get("bbox")
            if not (isinstance(s_bbox, (list, tuple)) and len(s_bbox) == 4):
                continue

            # 1. Circumflex hat over immediately following math symbol
            if st == "ˆ" and cur_idx + 1 < len(spans):
                ns = spans[cur_idx + 1]
                nt = normalize_for_pdf_rendering(str(ns.get("text", ""))).strip()
                ns_bbox = ns.get("bbox")
                s_orig = s.get("origin")
                ns_orig = ns.get("origin")
                has_horiz_overlap = (
                    isinstance(ns_bbox, (list, tuple))
                    and len(ns_bbox) == 4
                    and float(ns_bbox[0]) < float(s_bbox[2])
                )
                has_raised_origin = (
                    isinstance(s_orig, (list, tuple))
                    and len(s_orig) >= 2
                    and float(s_orig[1]) < baseline_y - 0.8
                )
                if nt and (has_horiz_overlap or has_raised_origin):
                    dy_em = -0.23
                    if (
                        isinstance(s_orig, (list, tuple))
                        and len(s_orig) >= 2
                        and isinstance(ns_orig, (list, tuple))
                        and len(ns_orig) >= 2
                        and max_sz > 0
                    ):
                        raw_dy = (float(s_orig[1]) - float(ns_orig[1])) / max_sz
                        dy_em = round(min(-0.15, max(-0.35, raw_dy)), 3)
                    script_base_positions.add((line_idx, cur_idx + 1))
                    hat_tgt_rng = span_global_ranges.get((line_idx, cur_idx + 1))
                    if hat_tgt_rng is not None:
                        all_protected_span_ranges.append(hat_tgt_rng)
                    _add(
                        InlineMathSpan(
                            context_text=f"ˆ{nt[0]}",
                            target_text="ˆ",
                            role="hat",
                            scale=1.0,
                            dy_em=dy_em,
                        )
                    )
                    continue

            # 2. Radical vinculum overbar (`√` + horizontal line matching radicand extent)
            if "√" in st and page_drawings:
                rx0, ry0, rx1, ry1 = (
                    float(s_bbox[0]),
                    float(s_bbox[1]),
                    float(s_bbox[2]),
                    float(s_bbox[3]),
                )
                rad_suffix = raw_t.split("√", 1)[1] if "√" in raw_t else ""
                for d in page_drawings:
                    r = d.get("rect")
                    if r is None:
                        continue
                    dx0, dy0, dx1, dy1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
                    if abs(dy1 - dy0) <= 1.2 and (dx1 - dx0) >= 3.0:
                        starts_at_radical = (
                            abs(dx0 - rx1) <= 3.0
                            if not rad_suffix.strip()
                            else (rx0 <= dx0 <= rx1 + 3.0)
                        )
                        if starts_at_radical and (ry0 - 3.0 <= dy0 <= ry1 + 2.0):
                            acc = rad_suffix
                            for j in range(cur_idx + 1, len(spans)):
                                jt = normalize_for_pdf_rendering(str(spans[j].get("text", "")))
                                j_bbox = spans[j].get("bbox")
                                if not (isinstance(j_bbox, (list, tuple)) and len(j_bbox) == 4):
                                    break
                                jx1 = float(j_bbox[2])
                                acc += jt
                                if abs(jx1 - dx1) <= 3.0 or (
                                    jt.rstrip().endswith((").", "),", ");", "):"))
                                    and abs(jx1 - dx1) <= 6.0
                                ):
                                    rad_t = acc.rstrip().rstrip(".,;:")
                                    if rad_t:
                                        for rk in range(cur_idx, j + 1):
                                            rrng = span_global_ranges.get((line_idx, rk))
                                            if rrng is not None:
                                                all_protected_span_ranges.append(rrng)
                                        _add(
                                            InlineMathSpan(
                                                context_text=f"√{rad_t}",
                                                target_text=rad_t,
                                                role="radicand",
                                                scale=1.0,
                                                dy_em=0.0,
                                                overbar=True,
                                                orig_overbar_bbox=[
                                                    round(dx0, 2),
                                                    round(dy0, 2),
                                                    round(dx1, 2),
                                                    round(dy1, 2),
                                                ],
                                            )
                                        )
                                    break

            # 3. Superscript / Subscript contiguous span run attached to preceding base token
            cur_role = span_roles[cur_idx]
            is_sup = cur_role == "super"
            is_sub = cur_role == "sub"
            if (is_sup or is_sub) and cur_idx > 0:
                ps_idx = cur_idx - 1
                ps = spans[ps_idx]
                crossed_ws = False
                if ps_idx >= 1 and not normalize_for_pdf_rendering(str(ps.get("text", ""))).strip():
                    ws_raw = str(ps.get("text", ""))
                    if len(ws_raw) <= 2:
                        ps_idx -= 1
                        ps = spans[ps_idx]
                        crossed_ws = True
                ps_bbox = ps.get("bbox")
                if not (isinstance(ps_bbox, (list, tuple)) and len(ps_bbox) == 4):
                    continue
                dx = float(s_bbox[0]) - float(ps_bbox[2])
                max_dx = max(2.0, max_sz * 0.40) if crossed_ws else 2.0
                if dx <= max_dx:
                    pt = normalize_for_pdf_rendering(str(ps.get("text", "")))
                    role_lit: Literal["super", "sub"] = "super" if is_sup else "sub"
                    dy_val = -0.29 if is_sup else 0.18

                    # Group contiguous same-role script spans (plus smaller-tier Level-2 nested scripts
                    # even when their offset sits near/across baseline_y without rewinding under base)
                    # into a single compound run tracking tier sizes and y-origins.
                    end_idx = cur_idx
                    cur_s_orig = s.get("origin")
                    cur_oy = (
                        float(cur_s_orig[1])
                        if isinstance(cur_s_orig, (list, tuple)) and len(cur_s_orig) >= 2
                        else baseline_y
                    )
                    cur_sz = float(s.get("size", 10.0))
                    part_records: list[tuple[str, float, float]] = [
                        (raw_t.lstrip(), cur_sz, cur_oy)
                    ]
                    l1_anchor_sz = cur_sz
                    while end_idx + 1 < len(spans):
                        nxt = end_idx + 1
                        prev_box = spans[end_idx].get("bbox")
                        if not (isinstance(prev_box, (list, tuple)) and len(prev_box) == 4):
                            break
                        nxt_s = spans[nxt]
                        nxt_role = span_roles[nxt]
                        nxt_box = nxt_s.get("bbox")
                        nxt_raw = normalize_for_pdf_rendering(str(nxt_s.get("text", "")))
                        nxt_st = nxt_raw.strip()
                        nxt_sz = float(nxt_s.get("size", 10.0))
                        nxt_orig = nxt_s.get("origin")
                        nxt_oy = (
                            float(nxt_orig[1])
                            if isinstance(nxt_orig, (list, tuple)) and len(nxt_orig) >= 2
                            else baseline_y
                        )
                        if nxt_role == role_lit:
                            if not (isinstance(nxt_box, (list, tuple)) and len(nxt_box) == 4):
                                break
                            gap_x = float(nxt_box[0]) - float(prev_box[2])
                            if -max_sz * 0.30 <= gap_x <= max(2.5, max_sz * 0.40):
                                part_records.append((nxt_raw, nxt_sz, nxt_oy))
                                l1_anchor_sz = max(l1_anchor_sz, nxt_sz)
                                end_idx = nxt
                                continue
                            break
                        if (
                            nxt_role in ("normal", "super", "sub")
                            and isinstance(nxt_box, (list, tuple))
                            and len(nxt_box) == 4
                            and nxt_sz < l1_anchor_sz * 0.84
                            and nxt_st not in ("", "ˆ")
                            and not _EQUATION_NUM_ONLY_RE.match(nxt_raw)
                        ):
                            gap_x = float(nxt_box[0]) - float(prev_box[2])
                            not_rewound = (
                                nxt_role == "normal"
                                or float(nxt_box[0]) >= float(prev_box[0]) + 0.5
                            )
                            if (
                                not_rewound
                                and not (nxt_raw[0].isspace() and gap_x > max_sz * 0.15)
                                and -max_sz * 0.15 <= gap_x <= max(1.5, max_sz * 0.25)
                            ):
                                part_records.append((nxt_raw, nxt_sz, nxt_oy))
                                end_idx = nxt
                                continue
                        if (
                            nxt_role == "space"
                            and nxt + 1 < len(spans)
                            and span_roles[nxt + 1] == role_lit
                            and nxt_sz < max_sz * 0.86
                            and len(str(nxt_s.get("text", ""))) <= 2
                        ):
                            nxt2_s = spans[nxt + 1]
                            nxt2_box = nxt2_s.get("bbox")
                            if (
                                isinstance(nxt2_box, (list, tuple))
                                and len(nxt2_box) == 4
                                and -max_sz * 0.30
                                <= (float(nxt2_box[0]) - float(prev_box[2]))
                                <= max(2.5, max_sz * 0.40)
                            ):
                                nxt2_raw = normalize_for_pdf_rendering(
                                    str(nxt2_s.get("text", ""))
                                )
                                nxt2_sz = float(nxt2_s.get("size", 10.0))
                                nxt2_orig = nxt2_s.get("origin")
                                nxt2_oy = (
                                    float(nxt2_orig[1])
                                    if isinstance(nxt2_orig, (list, tuple))
                                    and len(nxt2_orig) >= 2
                                    else baseline_y
                                )
                                part_records.append((nxt_raw, nxt_sz, nxt_oy))
                                part_records.append((nxt2_raw, nxt2_sz, nxt2_oy))
                                l1_anchor_sz = max(l1_anchor_sz, nxt2_sz)
                                end_idx = nxt + 1
                                continue
                        break

                    raw_group = "".join(p_t for p_t, _, _ in part_records)
                    lead_ws = len(raw_group) - len(raw_group.lstrip())
                    group_text = raw_group.strip()
                    if not group_text:
                        continue
                    end_ws_limit = lead_ws + len(group_text)
                    sub_runs, unrep_reason = _build_script_sub_runs(
                        part_records=part_records,
                        role_lit=role_lit,
                        base_sz=max_sz,
                        lead_ws=lead_ws,
                        end_ws_limit=end_ws_limit,
                    )
                    r0 = span_global_ranges.get((line_idx, cur_idx))
                    r1 = span_global_ranges.get((line_idx, end_idx))
                    script_rng: tuple[int, int] | None = None
                    if r0 is not None and r1 is not None:
                        s0, s1 = r0[0], r1[1]
                        while s0 < s1 and block_text[s0].isspace():
                            s0 += 1
                        while s1 > s0 and block_text[s1 - 1].isspace():
                            s1 -= 1
                        if s1 > s0:
                            script_rng = (s0, s1)

                    prev_script = script_base_by_idx.get(ps_idx)
                    if prev_script is not None and prev_script[1] != role_lit:
                        base_tok = prev_script[0] + prev_script[2]
                        _add(
                            InlineMathSpan(
                                context_text=f"{base_tok} {group_text}",
                                target_text=group_text,
                                role=role_lit,
                                scale=0.78,
                                dy_em=dy_val,
                                sub_runs=sub_runs,
                                unrepresentable_reason=unrep_reason,
                            ),
                            script_range=script_rng,
                            maskable=_is_maskable_math_script_span(
                                None, prev_script[0], group_text, role_lit
                            ),
                        )
                        _add(
                            InlineMathSpan(
                                context_text=f"{base_tok}{group_text}",
                                target_text=group_text,
                                role=role_lit,
                                scale=0.78,
                                dy_em=dy_val,
                                sub_runs=sub_runs,
                                unrepresentable_reason=unrep_reason,
                            ),
                            script_range=script_rng,
                            maskable=_is_maskable_math_script_span(
                                None, prev_script[0], group_text, role_lit
                            ),
                        )
                        idx = end_idx + 1
                    elif prev_script is not None:
                        continue
                    elif pt.strip() == "∗" and ps_idx >= 1:
                        pps_idx = ps_idx - 1
                        if pps_idx >= 1 and not normalize_for_pdf_rendering(str(spans[pps_idx].get("text", ""))).strip():
                            pps_idx -= 1
                        ppt = normalize_for_pdf_rendering(str(spans[pps_idx].get("text", "")))
                        p_parts = [
                            tok for tok in re.split(r"[\s(\[{,=+\-−*/√]+", ppt) if tok
                        ]
                        p_tok = p_parts[-1] if p_parts else ""
                        if p_tok:
                            base_tok = p_tok + "∗"
                            script_base_positions.add((line_idx, ps_idx))
                            script_base_positions.add((line_idx, pps_idx))
                            for base_rng in (
                                span_global_ranges.get((line_idx, ps_idx)),
                                span_global_ranges.get((line_idx, pps_idx)),
                            ):
                                if base_rng is not None:
                                    all_protected_span_ranges.append(base_rng)
                            is_m = _is_maskable_math_script_span(
                                spans[pps_idx], p_tok, group_text, role_lit
                            )
                            _add(
                                InlineMathSpan(
                                    context_text=f"{base_tok} {group_text}",
                                    target_text=group_text,
                                    role=role_lit,
                                    scale=0.78,
                                    dy_em=dy_val,
                                    sub_runs=sub_runs,
                                    unrepresentable_reason=unrep_reason,
                                ),
                                script_range=script_rng,
                                maskable=is_m,
                            )
                            _add(
                                InlineMathSpan(
                                    context_text=f"{base_tok}{group_text}",
                                    target_text=group_text,
                                    role=role_lit,
                                    scale=0.78,
                                    dy_em=dy_val,
                                    sub_runs=sub_runs,
                                    unrepresentable_reason=unrep_reason,
                                ),
                                script_range=script_rng,
                                maskable=is_m,
                            )
                            idx = end_idx + 1
                    else:
                        pt_parts = [
                            tok for tok in re.split(r"[\s(\[{,=+\-−*/√]+", pt) if tok
                        ]
                        base_tok = pt_parts[-1] if pt_parts else ""
                        if not base_tok or not re.search(
                            r"[A-Za-z0-9\u0370-\u03ff\U0001d400-\U0001d7ff]", base_tok
                        ):
                            continue
                        if is_sub and base_tok.isdigit():
                            continue
                        if base_tok:
                            script_base_positions.add((line_idx, ps_idx))
                            base_rng = span_global_ranges.get((line_idx, ps_idx))
                            if base_rng is not None:
                                all_protected_span_ranges.append(base_rng)
                            script_base_by_idx[end_idx] = (base_tok, role_lit, group_text)
                            _add(
                                InlineMathSpan(
                                    context_text=f"{base_tok}{group_text}",
                                    target_text=group_text,
                                    role=role_lit,
                                    scale=0.78,
                                    dy_em=dy_val,
                                    sub_runs=sub_runs,
                                    unrepresentable_reason=unrep_reason,
                                ),
                                script_range=script_rng,
                                maskable=_is_maskable_math_script_span(
                                    ps, base_tok, group_text, role_lit
                                ),
                            )
                            idx = end_idx + 1

    # Detect any super/sub InlineMathSpan whose `context_text` appears multiple times
    # in the same block with conflicting structures (e.g. both super and sub, sub/super and
    # normal plain text, or different split target_text like `a1^2` vs `a_{12}`).
    # Instead of silently dropping spans into flat plain text, mark conflicting spans `ambiguous=True`
    # so `typeset_and_export` safely falls back to original PDF with an explicit warning before redaction.
    if spans_out:
        variants_by_ctx: dict[
            str, set[tuple[str, str, tuple[tuple[int, int, str, int], ...]]]
        ] = {}
        for item in spans_out:
            if item.role in ("super", "sub"):
                variants_by_ctx.setdefault(item.context_text, set()).add(
                    (
                        item.role,
                        item.target_text,
                        _sub_runs_signature(item.sub_runs),
                    )
                )
        if variants_by_ctx:
            normal_chunks: list[list[tuple[str, bool]]] = []
            for line in lines:
                spans = line["spans"]
                line_sizes = [
                    float(s.get("size", 10.0))
                    for s in spans
                    if str(s.get("text", "")).strip()
                ]
                if not line_sizes:
                    continue
                max_sz = max(line_sizes)
                base_origins = [
                    float(s["origin"][1])
                    for s in spans
                    if isinstance(s.get("origin"), (list, tuple))
                    and len(s["origin"]) >= 2
                    and float(s.get("size", 10.0)) >= max_sz * 0.86
                    and str(s.get("text", "")).strip() != "ˆ"
                ]
                baseline_y = (
                    statistics.median(base_origins)
                    if base_origins
                    else (
                        float(spans[0]["origin"][1])
                        if isinstance(spans[0].get("origin"), (list, tuple))
                        and len(spans[0]["origin"]) >= 2
                        else 0.0
                    )
                )
                cur_normal: list[tuple[str, bool]] = []
                for s in spans:
                    raw_t = normalize_for_pdf_rendering(str(s.get("text", "")))
                    st = raw_t.strip()
                    if not st:
                        continue
                    sz = float(s.get("size", 10.0))
                    s_orig = s.get("origin")
                    oy = (
                        float(s_orig[1])
                        if (isinstance(s_orig, (list, tuple)) and len(s_orig) >= 2)
                        else baseline_y
                    )
                    is_sup = st != "ˆ" and (
                        sz < max_sz * 0.86 and oy < baseline_y - max_sz * 0.10
                    )
                    is_sub = (
                        st != "ˆ"
                        and not is_sup
                        and (sz < max_sz * 0.86 and oy > baseline_y + max_sz * 0.08)
                    )
                    if is_sup or is_sub or st == "ˆ":
                        if cur_normal:
                            normal_chunks.append(cur_normal)
                            cur_normal = []
                    else:
                        s_font = str(s.get("font", "")).lower()
                        is_math_or_italic = any(
                            tok in s_font
                            for tok in ("cmmi", "cmsy", "cmex", "math", "italic", "oblique")
                        ) or bool(re.search(r"[\u0370-\u03ff\U0001d400-\U0001d7ff]", raw_t))
                        cur_normal.append((raw_t, is_math_or_italic))
                if cur_normal:
                    normal_chunks.append(cur_normal)

            for ctx, vset in variants_by_ctx.items():
                pat = _build_math_span_boundary_regex(ctx)
                is_lower_stopword = ctx.islower() and ctx in _PROSE_STOPWORD_SET
                for chunk_parts in normal_chunks:
                    chunk_text = "".join(t for t, _ in chunk_parts)
                    found_non_stopword_match = False
                    for m in pat.finditer(chunk_text):
                        if not is_lower_stopword:
                            found_non_stopword_match = True
                            break
                        # Check whether matched span uses italic/math font or sits outside English prose words
                        m_start, m_end = m.start(), m.end()
                        pos = 0
                        touches_math_font = False
                        for seg_t, seg_is_math in chunk_parts:
                            seg_end = pos + len(seg_t)
                            if seg_end > m_start and pos < m_end and seg_is_math:
                                touches_math_font = True
                                break
                            pos = seg_end
                        has_adjacent_prose_word = bool(
                            re.search(
                                r"(?:[A-Za-z]{2,}\s+"
                                + re.escape(ctx)
                                + r"\b|\b"
                                + re.escape(ctx)
                                + r"\s+[A-Za-z]{2,})",
                                chunk_text,
                            )
                        )
                        if touches_math_font or not has_adjacent_prose_word:
                            found_non_stopword_match = True
                            break
                    if found_non_stopword_match:
                        vset.add(("normal", ctx, ()))
                        break

            final_spans: list[InlineMathSpan] = []
            seen_ambiguous: set[tuple[str, str]] = set()
            for item in spans_out:
                if item.role in ("super", "sub"):
                    if len(variants_by_ctx.get(item.context_text, set())) > 1:
                        key = (item.context_text, item.target_text)
                        if key not in seen_ambiguous:
                            seen_ambiguous.add(key)
                            final_spans.append(item.model_copy(update={"ambiguous": True}))
                        continue
                    ctx_clean = item.context_text.strip()
                    tgt_clean = item.target_text.strip()
                    base_key = (item.role, item.context_text, item.target_text)
                    is_compound_tgt = any(ch in tgt_clean for ch in ",+-−*/.")
                    should_compute_occ = bool(ctx_clean) and not is_compound_tgt and (
                        ctx_clean.lower() in _PROSE_STOPWORD_SET
                        or base_key in maskable_script_keys
                    )
                    if should_compute_occ:
                        ranges = script_char_ranges.get(base_key, [])
                        if ranges and block_text:
                            pat = _build_math_span_boundary_regex(ctx_clean)
                            occ_indices = [
                                occ_i
                                for occ_i, m in enumerate(pat.finditer(block_text))
                                if any(
                                    rs >= m.start() and re_ <= m.end()
                                    for rs, re_ in ranges
                                )
                            ]
                            if occ_indices:
                                item = item.model_copy(
                                    update={"mask_occurrence_indices": occ_indices}
                                )
                final_spans.append(item)
            spans_out = final_spans

    standalone_spans, unmasked_candidates = extract_standalone_math_variable_spans(
        lines=lines,
        block_text=block_text,
        span_global_ranges=span_global_ranges,
        line_span_roles=line_span_roles,
        script_base_positions=script_base_positions,
        existing_script_ranges=all_protected_span_ranges,
        normalize_fn=normalize_for_pdf_rendering,
        boundary_regex_fn=_build_math_span_boundary_regex,
        allow_extraction=allow_standalone_math_vars,
    )
    spans_out.extend(standalone_spans)
    return spans_out, unmasked_candidates


def extract_inline_math_spans(
    raw_lines: list[dict],
    page_drawings: list[dict] | None = None,
    *,
    allow_standalone_math_vars: bool = True,
) -> list[InlineMathSpan]:
    """Extract structured `InlineMathSpan` annotations strictly from PDF geometry and drawings."""
    spans_out, _ = extract_inline_math_spans_with_candidates(
        raw_lines,
        page_drawings=page_drawings,
        allow_standalone_math_vars=allow_standalone_math_vars,
    )
    return spans_out


def _is_math_ident_continuation_char(ch: str) -> bool:
    """Return True if `ch` can continue a Latin/Greek/numeric math token.

    Used by `_build_styled_line_plan()` trailing boundary checks so that
    ASCII/math/Greek alphanumerics (e.g., `20`, `abc`, `𝑙𝑠`, `β`) suppress
    partial `InlineMathSpan` suffix matches, whereas directly following
    Japanese particles or words (e.g., `は`, `の`, `および`, `個`) do not.
    """
    if not ch or not ch.isalnum():
        return False
    if ch.isascii():
        return True
    cp = ord(ch)
    return (
        cp in (0x00B2, 0x00B3, 0x00B9)
        or (0x00C0 <= cp <= 0x024F)
        or (0x0370 <= cp <= 0x03FF)
        or (0x2070 <= cp <= 0x209F)
        or (0x2100 <= cp <= 0x214F)
        or (0x1D400 <= cp <= 0x1D7FF)
    )


def _build_styled_line_plan(
    line_str: str,
    font_size_pt: float,
    ja_font_tag: str,
    ja_font: pymupdf.Font | None,
    math_font_tag: str | None = None,
    math_font: pymupdf.Font | None = None,
    inline_math_spans: list[InlineMathSpan] | None = None,
    *,
    symbol_font_tag: str | None = None,
    symbol_font: pymupdf.Font | None = None,
    _char_cache: dict[tuple[str, float], tuple[str, pymupdf.Font | None, float]] | None = None,
) -> tuple[
    list[tuple[str, pymupdf.Font | None, str, float, float, float]],
    list[tuple[float, float, float, float]],
    float,
    float,
    float,
]:
    """Compute exact styled glyph runs, radical overbar segments, total horizontal width,
    and vertical ascent/descent extents (in `em` units) for `line_str`.
    """
    n = len(line_str)
    if n == 0:
        return [], [], 0.0, 0.78, 0.22

    char_role = ["normal"] * n
    char_scale = [1.0] * n
    char_dy_em = [0.0] * n
    overbar_ranges: list[tuple[int, int]] = []

    if inline_math_spans:
        # Process longer contexts first (e.g. `𝑃abci` before `𝑃abc`) so stacked
        # subscript characters are already classified when shorter super spans check boundaries.
        ordered_spans = sorted(
            inline_math_spans,
            key=lambda m: (len(m.context_text), 1 if m.role == "sub" else 0),
            reverse=True,
        )
        for mspan in ordered_spans:
            if mspan.ambiguous or mspan.role == "standalone_var":
                continue
            ctx = mspan.context_text
            tgt = mspan.target_text
            if not ctx or not tgt:
                continue
            start = 0
            while True:
                pos = line_str.find(ctx, start)
                if pos == -1:
                    break
                start = pos + 1
                if mspan.role == "hat" and ctx.startswith(tgt):
                    t0 = pos
                    t1 = pos + len(tgt)
                    for k in range(t0, t1):
                        char_role[k] = "hat"
                        char_scale[k] = mspan.scale
                        char_dy_em[k] = mspan.dy_em
                elif mspan.role in ("super", "sub") and ctx.endswith(tgt):
                    t1 = pos + len(ctx)
                    t0 = t1 - len(tgt)
                    if (
                        pos > 0
                        and line_str[pos].isascii()
                        and line_str[pos].isalpha()
                        and line_str[pos - 1].isascii()
                        and line_str[pos - 1].isalnum()
                    ):
                        continue
                    if (
                        t1 < n
                        and _is_math_ident_continuation_char(line_str[t1 - 1])
                        and _is_math_ident_continuation_char(line_str[t1])
                        and char_role[t1] == "normal"
                    ):
                        continue
                    if any(char_role[k] != "normal" for k in range(t0, t1)):
                        continue
                    for k in range(t0, t1):
                        char_role[k] = mspan.role
                        char_scale[k] = mspan.scale
                        char_dy_em[k] = mspan.dy_em
                    if mspan.sub_runs:
                        for sr in mspan.sub_runs:
                            s0 = max(0, sr.start)
                            s1 = min(len(tgt), sr.end)
                            for rel_k in range(s0, s1):
                                k = t0 + rel_k
                                char_scale[k] = sr.scale
                                char_dy_em[k] = sr.dy_em
                elif mspan.role == "radicand" and mspan.overbar and ctx.endswith(tgt):
                    t1 = pos + len(ctx)
                    t0 = t1 - len(tgt)
                    if (t0, t1) not in overbar_ranges:
                        overbar_ranges.append((t0, t1))

    def _measure_char(ch: str, fs: float) -> tuple[str, pymupdf.Font | None, float]:
        if _char_cache is not None:
            cached = _char_cache.get((ch, fs))
            if cached is not None:
                return cached
        if ja_font is not None:
            sel = _select_char_font(
                ch,
                ja_font_tag,
                ja_font,
                math_font_tag,
                math_font,
                symbol_font_tag,
                symbol_font,
            )
            tag, fobj = sel if sel is not None else (ja_font_tag, ja_font)
            res: tuple[str, pymupdf.Font | None, float] = (
                tag,
                fobj,
                float(fobj.text_length(ch, fontsize=fs)),
            )
        else:
            w = fs * 0.56 if (ord(ch) < 128 or (0x1D400 <= ord(ch) <= 0x1D7FF)) else fs * 1.02
            res = (ja_font_tag, None, w)
        if _char_cache is not None:
            _char_cache[(ch, fs)] = res
        return res

    styled_runs: list[tuple[str, pymupdf.Font | None, str, float, float, float]] = []
    # Buffer the active contiguous run and call `text_length` once on flush instead of per char (O(L^2) -> O(L)).
    open_run: list[Any] | None = None
    char_x0 = [0.0] * n
    char_x1 = [0.0] * n
    cursor_x = 0.0
    last_run_end_x = 0.0
    max_rendered_x1 = 0.0
    sup_group_x0: float | None = None
    sup_group_x1 = 0.0
    sub_group_x1 = 0.0
    in_stacked_sub = False

    def _flush_open_run() -> None:
        nonlocal open_run, cursor_x, last_run_end_x, max_rendered_x1, sup_group_x1, sub_group_x1
        if open_run is None:
            return
        r_tag, r_fobj, r_chars, r_x0, r_y, r_fs, r_last_i, r_role, r_stacked = open_run
        run_txt = "".join(r_chars)
        styled_runs.append((r_tag, r_fobj, run_txt, r_x0, r_y, r_fs))
        if r_fobj is not None and len(r_chars) > 1:
            actual_w = float(r_fobj.text_length(run_txt, fontsize=r_fs))
            end_x = r_x0 + actual_w
            last_run_end_x = end_x
            if end_x > cursor_x:
                cursor_x = end_x
                char_x1[r_last_i] = cursor_x
                if r_role == "super":
                    sup_group_x1 = max(sup_group_x1, cursor_x)
                if r_stacked:
                    sub_group_x1 = max(sub_group_x1, cursor_x)
            max_rendered_x1 = max(max_rendered_x1, cursor_x, last_run_end_x)
        open_run = None

    for i in range(n):
        ch = line_str[i]
        role = char_role[i]
        # Collapse artificial space between stacked superscript and subscript (`𝑃^∗_3`, `𝑃^{abc}_{i}`)
        if (
            ch == " "
            and i > 0
            and i + 1 < n
            and char_role[i - 1] == "super"
            and char_role[i + 1] == "sub"
        ):
            _flush_open_run()
            char_x0[i] = cursor_x
            char_x1[i] = cursor_x
            continue

        if role == "hat" and i + 1 < n:
            _flush_open_run()
            hat_fs = font_size_pt * char_scale[i]
            hat_tag, hat_fobj, hat_w = _measure_char(ch, hat_fs)
            base_fs = font_size_pt * char_scale[i + 1]
            _, _, base_w = _measure_char(line_str[i + 1], base_fs)
            hat_x = cursor_x + max(0.0, (base_w - hat_w) * 0.5)
            hat_y = font_size_pt * char_dy_em[i]
            styled_runs.append((hat_tag, hat_fobj, ch, hat_x, hat_y, hat_fs))
            last_run_end_x = hat_x + hat_w
            max_rendered_x1 = max(max_rendered_x1, last_run_end_x)
            char_x0[i] = cursor_x
            char_x1[i] = cursor_x + base_w
            sup_group_x0 = None
            in_stacked_sub = False
            continue

        if role == "super":
            if i == 0 or char_role[i - 1] != "super":
                sup_group_x0 = cursor_x
                sup_group_x1 = cursor_x
            in_stacked_sub = False
        elif role == "sub":
            is_sub_start = i == 0 or char_role[i - 1] != "sub"
            preceded_by_super = (
                (i > 0 and char_role[i - 1] == "super")
                or (i >= 2 and line_str[i - 1] == " " and char_role[i - 2] == "super")
            )
            if is_sub_start and preceded_by_super and sup_group_x0 is not None:
                _flush_open_run()
                in_stacked_sub = True
                sub_group_x1 = sup_group_x0
                cursor_x = sup_group_x0
        else:
            in_stacked_sub = False
            sup_group_x0 = None

        c_fs = font_size_pt * char_scale[i]
        c_y = font_size_pt * char_dy_em[i]
        c_tag, c_fobj, c_w = _measure_char(ch, c_fs)
        c_x0 = cursor_x
        char_x0[i] = c_x0
        cursor_x += c_w
        char_x1[i] = cursor_x
        if role == "super":
            sup_group_x1 = max(sup_group_x1, cursor_x)
        if in_stacked_sub:
            sub_group_x1 = max(sub_group_x1, cursor_x)

        can_merge = (
            open_run is not None
            and (i == 0 or char_role[i - 1] != "hat")
            and not (role == "sub" and in_stacked_sub and (i == 0 or char_role[i - 1] != "sub"))
            and open_run[0] == c_tag
            and abs(open_run[4] - c_y) < 1e-4
            and abs(open_run[5] - c_fs) < 1e-4
            and abs(last_run_end_x - c_x0) < 1e-4
        )
        if can_merge and open_run is not None:
            open_run[2].append(ch)
            open_run[6] = i
            open_run[7] = role
            open_run[8] = in_stacked_sub
            last_run_end_x = cursor_x
        else:
            _flush_open_run()
            open_run = [c_tag, c_fobj, [ch], c_x0, c_y, c_fs, i, role, in_stacked_sub]
            last_run_end_x = cursor_x

        max_rendered_x1 = max(max_rendered_x1, cursor_x, last_run_end_x)

        # At the end of a stacked sub/super group, advance cursor_x past the wider group
        if in_stacked_sub and (i + 1 >= n or char_role[i + 1] != "sub"):
            _flush_open_run()
            cursor_x = max(sup_group_x1, sub_group_x1)
            max_rendered_x1 = max(max_rendered_x1, cursor_x)
            in_stacked_sub = False
            sup_group_x0 = None

    _flush_open_run()

    overbars: list[tuple[float, float, float, float]] = []
    for t0, t1 in overbar_ranges:
        if 0 <= t0 < t1 <= n:
            bx0 = char_x0[t0]
            bx1 = char_x1[t1 - 1]
            by_off = -font_size_pt * 0.88
            bw = max(0.45, font_size_pt * 0.055)
            overbars.append((bx0, bx1, by_off, bw))
            max_rendered_x1 = max(max_rendered_x1, bx1)

    top_em = 0.78
    if any(r in ("super", "hat") for r in char_role):
        top_em = max(top_em, 0.86)
    if overbars:
        top_em = max(top_em, 0.90)
    bot_em = 0.22
    if any(r == "sub" for r in char_role):
        bot_em = max(bot_em, 0.36)
    for idx_c in range(n):
        if char_role[idx_c] in ("super", "sub", "hat"):
            top_em = max(top_em, round(-char_dy_em[idx_c] + 0.76 * char_scale[idx_c], 3))
            bot_em = max(bot_em, round(char_dy_em[idx_c] + 0.24 * char_scale[idx_c], 3))

    return styled_runs, overbars, max_rendered_x1, top_em, bot_em


def _subtract_protected_boxes(
    rect_coords: list[float],
    protected_boxes: list[list[float]],
    margin: float = 0.25,
) -> list[tuple[float, float, float, float]]:
    """Return non-overlapping sub-rectangles of `rect_coords` strictly outside every
    box in `protected_boxes` (inflated by `margin`). Used so whiteout rects such as
    `orig_overbar_bbox` never paint over protected text or vector graphics.
    """
    rects: list[tuple[float, float, float, float]] = [
        (float(rect_coords[0]), float(rect_coords[1]), float(rect_coords[2]), float(rect_coords[3]))
    ]
    for pb in protected_boxes:
        cx0 = float(pb[0]) - margin
        cy0 = float(pb[1]) - margin
        cx1 = float(pb[2]) + margin
        cy1 = float(pb[3]) + margin
        next_rects: list[tuple[float, float, float, float]] = []
        for rx0, ry0, rx1, ry1 in rects:
            ix0 = max(rx0, cx0)
            iy0 = max(ry0, cy0)
            ix1 = min(rx1, cx1)
            iy1 = min(ry1, cy1)
            if ix0 >= ix1 or iy0 >= iy1:
                next_rects.append((rx0, ry0, rx1, ry1))
                continue
            if ry0 < iy0:
                next_rects.append((rx0, ry0, rx1, iy0))
            if iy1 < ry1:
                next_rects.append((rx0, iy1, rx1, ry1))
            if rx0 < ix0:
                next_rects.append((rx0, iy0, ix0, iy1))
            if ix1 < rx1:
                next_rects.append((ix1, iy0, rx1, iy1))
        rects = [
            (x0, y0, x1, y1)
            for (x0, y0, x1, y1) in next_rects
            if (x1 - x0) > 0.1 and (y1 - y0) > 0.1
        ]
        if not rects:
            break
    return rects


def _rewrite_tounicode_cmap_smp_bytes(raw: bytes) -> bytes:
    """Rewrite 5- or 6-hex-digit SMP Unicode scalar values (`<10000>`..`<10FFFF>`) emitted by
    MuPDF 1.27.x inside `beginbfchar ... endbfchar` and `beginbfrange ... endbfrange` sections
    of a `/ToUnicode` CMap stream into PDF-compliant 8-digit UTF-16BE surrogate pairs (`<D8xxDCxx>`).

    Guarantees:
    - 4-digit BMP targets (`<0041>`, `<3042>`) are never modified.
    - 8-digit valid UTF-16BE surrogate pairs (`<D835DC43>`) or BMP ligatures are never modified.
    - Source glyph codes (`<src>` in `bfchar` and `<src_lo> <src_hi>` in `bfrange`) are never modified.
    - Unsupported CMap sections (`begincidchar`, `begincidrange`, headers/footers) are never modified.
    - Idempotent: applying this function two or more times produces the exact same bytes.
    """
    if not raw or (b"beginbfchar" not in raw and b"beginbfrange" not in raw):
        return raw

    def _fix_dst_hex_token(m: re.Match) -> bytes:
        hex_bytes = m.group(1)
        if len(hex_bytes) in (5, 6):
            cp = int(hex_bytes, 16)
            if 0x10000 <= cp <= 0x10FFFF:
                u16 = chr(cp).encode("utf-16-be").hex().upper().encode("ascii")
                return b"<" + u16 + b">"
        return m.group(0)

    def _fix_bfchar_section(sec_match: re.Match) -> bytes:
        prefix, body, suffix = sec_match.group(1), sec_match.group(2), sec_match.group(3)
        fixed_body = _BFCHAR_PAIR_RE.sub(
            lambda pm: pm.group(1) + pm.group(2) + _HEX_TOKEN_RE.sub(_fix_dst_hex_token, pm.group(3)),
            body,
        )
        return prefix + fixed_body + suffix

    def _fix_bfrange_section(sec_match: re.Match) -> bytes:
        prefix, body, suffix = sec_match.group(1), sec_match.group(2), sec_match.group(3)
        fixed_body = _BFRANGE_TRIPLE_RE.sub(
            lambda rm: (
                rm.group(1)
                + rm.group(2)
                + rm.group(3)
                + rm.group(4)
                + _HEX_TOKEN_RE.sub(_fix_dst_hex_token, rm.group(5))
            ),
            body,
        )
        return prefix + fixed_body + suffix

    out = _BFCHAR_SECTION_RE.sub(_fix_bfchar_section, raw)
    out = _BFRANGE_SECTION_RE.sub(_fix_bfrange_section, out)
    return out


def _preserve_page_transparency_groups(
    src_doc: pymupdf.Document,
    dst_doc: pymupdf.Document,
    page_pairs: list[tuple[int, int]],
) -> int:
    """Copy page-level `/Group` transparency dicts and referenced color spaces from `src_doc` to `dst_doc`.

    PyMuPDF's `insert_pdf()` and `show_pdf_page()` omit each page's `/Group` entry (such as
    `<< /Type /Group /S /Transparency /CS ... >>`), causing CMYK/ICCBased or isolated-group pages
    to blend under the default sRGB transparency space on re-render. Grafting the `/Group` object
    via a shared `Graftmap` remaps all referenced indirect objects (e.g., `/ICCBased` streams)
    into `dst_doc` cleanly, preserves attributes (`/CS`, `/S`, `/Type`, `/I`, `/K`), and
    deduplicates shared ICC profile streams across pages without hardcoding resource names or xrefs.
    All low-level MuPDF handles remain local so file descriptors release cleanly on close.
    """
    mupdf = getattr(pymupdf, "mupdf", None)
    if mupdf is None or not page_pairs:
        return 0
    src_pdf = mupdf.pdf_specifics(src_doc.this)
    dst_pdf = mupdf.pdf_specifics(dst_doc.this)
    gmap = pymupdf.Graftmap(dst_doc)
    restored = 0
    src_len = len(src_doc)
    dst_len = len(dst_doc)
    for src_idx, dst_idx in page_pairs:
        if src_idx < 0 or src_idx >= src_len or dst_idx < 0 or dst_idx >= dst_len:
            continue
        src_page_obj = mupdf.pdf_lookup_page_obj(src_pdf, src_idx)
        src_group = mupdf.pdf_dict_gets(src_page_obj, "Group")
        if src_group is None or getattr(src_group, "m_internal", None) is None or mupdf.pdf_is_null(src_group):
            continue
        if hasattr(mupdf, "pdf_is_dict") and not mupdf.pdf_is_dict(src_group):
            continue
        dst_page_obj = mupdf.pdf_lookup_page_obj(dst_pdf, dst_idx)
        existing_group = mupdf.pdf_dict_gets(dst_page_obj, "Group")
        if (
            existing_group is not None
            and getattr(existing_group, "m_internal", None) is not None
            and not mupdf.pdf_is_null(existing_group)
        ):
            continue
        dst_group = mupdf.pdf_graft_mapped_object(gmap.this, src_group)
        if (
            dst_group is not None
            and getattr(dst_group, "m_internal", None) is not None
            and not mupdf.pdf_is_null(dst_group)
        ):
            mupdf.pdf_dict_puts(dst_page_obj, "Group", dst_group)
            restored += 1
    return restored


def _find_separation_colorspace_names(doc: pymupdf.Document, page: pymupdf.Page) -> set[str]:
    """Return resource names (without leading '/') under `/Resources/ColorSpace` that resolve to `/Separation`."""
    sep_names: set[str] = set()
    try:
        res_type, res_val = doc.xref_get_key(page.xref, "Resources")
        if res_type == "xref":
            res_xref = int(res_val.split()[0])
            cs_type, cs_val = doc.xref_get_key(res_xref, "ColorSpace")
        else:
            cs_type, cs_val = doc.xref_get_key(page.xref, "Resources/ColorSpace")
    except Exception:
        return sep_names
    cs_text = ""
    if cs_type == "xref":
        try:
            cs_xref = int(cs_val.split()[0])
            cs_text = doc.xref_object(cs_xref)
        except Exception:
            cs_text = ""
    elif cs_type in ("dict", "array"):
        cs_text = cs_val
    if not cs_text:
        return sep_names

    # Match `/Name <num> 0 R` entries inside the ColorSpace dict
    for m in re.finditer(r"/([^\s/\[\]<>()]+)\s+(\d+)\s+\d+\s+R\b", cs_text):
        name, ref_xref = m.group(1), int(m.group(2))
        try:
            obj_str = doc.xref_object(ref_xref)
        except Exception:
            continue
        if "/Separation" in obj_str:
            sep_names.add(name)

    # Also match inline `/Name [/Separation ...]` entries
    for m in re.finditer(r"/([^\s/\[\]<>()]+)\s*\[([^\]]*)\]", cs_text):
        if "/Separation" in m.group(2):
            sep_names.add(m.group(1))
    return sep_names


def _tokenize_pdf_content_stream(raw: bytes) -> list[tuple[int, int, bytes]]:
    """Lex PDF content stream bytes into `(start, end, token_bytes)`, preserving inline image boundaries."""
    tokens: list[tuple[int, int, bytes]] = []
    n = len(raw)
    i = 0
    _DELIM = frozenset(b" \t\r\n\f\x00()<>[]{}/%")
    _WS = frozenset(b" \t\r\n\f\x00")
    while i < n:
        ch = raw[i]
        if ch in _WS:
            i += 1
            continue
        if ch == 0x25:  # % comment
            end_nl = raw.find(b"\n", i)
            end_cr = raw.find(b"\r", i)
            if end_nl == -1 and end_cr == -1:
                break
            if end_nl == -1:
                i = end_cr + 1
            elif end_cr == -1:
                i = end_nl + 1
            else:
                i = min(end_nl, end_cr) + 1
            continue
        if ch == 0x28:  # ( ... ) string literal
            start = i
            depth = 1
            i += 1
            while i < n and depth > 0:
                if raw[i] == 0x5C:  # backslash escape
                    i += 2
                    continue
                if raw[i] == 0x28:
                    depth += 1
                elif raw[i] == 0x29:
                    depth -= 1
                i += 1
            tokens.append((start, i, raw[start:i]))
            continue
        if ch == 0x3C:  # < or <<
            start = i
            if i + 1 < n and raw[i + 1] == 0x3C:
                i += 2
                tokens.append((start, i, b"<<"))
            else:
                i += 1
                while i < n and raw[i] != 0x3E:
                    i += 1
                if i < n:
                    i += 1
                tokens.append((start, i, raw[start:i]))
            continue
        if ch == 0x3E:  # > or >>
            start = i
            if i + 1 < n and raw[i + 1] == 0x3E:
                i += 2
                tokens.append((start, i, b">>"))
            else:
                i += 1
                tokens.append((start, i, b">"))
            continue
        if ch in (0x5B, 0x5D, 0x7B, 0x7D):  # [ ] { }
            tokens.append((i, i + 1, raw[i : i + 1]))
            i += 1
            continue
        if ch == 0x2F:  # /Name
            start = i
            i += 1
            while i < n and raw[i] not in _DELIM:
                i += 1
            tokens.append((start, i, raw[start:i]))
            continue

        start = i
        while i < n and raw[i] not in _DELIM:
            i += 1
        tok = raw[start:i]
        tokens.append((start, i, tok))
        if tok == b"BI":
            # Skip inline image dictionary and raw image bytes until `<ws>EI(<ws>|$)`
            m_id = re.search(rb"\bID[\x00\t\n\f\r ]", raw[i:])
            if m_id is None:
                break
            data_pos = i + m_id.end()
            m_ei = re.search(rb"[\x00\t\n\f\r ]EI(?:[\x00\t\n\f\r ]|$)", raw[data_pos:])
            if m_ei is None:
                break
            ei_pos = data_pos + m_ei.start() + 1
            tokens.append((ei_pos, ei_pos + 2, b"EI"))
            i = ei_pos + 2
    return tokens


def _restore_elided_separation_scn(
    doc: pymupdf.Document,
    page: pymupdf.Page,
) -> int:
    """Restore default `1 scn` / `1 SCN` right after `/CS* cs`/`CS` when MuPDF's `apply_redactions`
    elided it (leaving PDFium/PDF.js rendering Separation text white/invisible).
    """
    sep_names = _find_separation_colorspace_names(doc, page)
    if not sep_names:
        return 0
    stream_xrefs = list(page.get_contents())
    if not stream_xrefs:
        return 0

    _NONSTROKING_RESET_OPS = frozenset({b"scn", b"sc", b"g", b"rg", b"k"})
    _STROKING_RESET_OPS = frozenset({b"SCN", b"SC", b"G", b"RG", b"K"})
    _FILL_PAINT_OPS = frozenset({b"Tj", b"TJ", b"'", b'"', b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"sh"})
    _STROKE_PAINT_OPS = frozenset({b"S", b"s", b"B", b"B*", b"b", b"b*"})

    # Track `(stream_idx, insert_offset)` where `cs`/`CS` lacked a tint before paint
    pending_cs: tuple[int, int] | None = None
    pending_CS: tuple[int, int] | None = None
    gs_stack: list[tuple[tuple[int, int] | None, tuple[int, int] | None]] = []
    insertions_by_stream: dict[int, list[tuple[int, bytes]]] = {}
    stream_bytes_map: dict[int, bytes] = {}

    for s_idx, xref in enumerate(stream_xrefs):
        try:
            raw = doc.xref_stream(xref)
        except Exception:
            continue
        if not raw:
            continue
        stream_bytes_map[s_idx] = raw
        prev_tok = b""
        for start, end, tok in _tokenize_pdf_content_stream(raw):
            if tok == b"q":
                gs_stack.append((pending_cs, pending_CS))
            elif tok == b"Q":
                if gs_stack:
                    pending_cs, pending_CS = gs_stack.pop()
            elif tok == b"cs":
                if prev_tok.startswith(b"/") and prev_tok[1:].decode("latin-1", "ignore") in sep_names:
                    pending_cs = (s_idx, end)
                else:
                    pending_cs = None
            elif tok == b"CS":
                if prev_tok.startswith(b"/") and prev_tok[1:].decode("latin-1", "ignore") in sep_names:
                    pending_CS = (s_idx, end)
                else:
                    pending_CS = None
            elif tok in _NONSTROKING_RESET_OPS:
                pending_cs = None
            elif tok in _STROKING_RESET_OPS:
                pending_CS = None
            else:
                if pending_cs is not None and tok in _FILL_PAINT_OPS:
                    ins_s_idx, ins_off = pending_cs
                    insertions_by_stream.setdefault(ins_s_idx, []).append((ins_off, b" 1 scn"))
                    pending_cs = None
                if pending_CS is not None and tok in _STROKE_PAINT_OPS:
                    ins_s_idx, ins_off = pending_CS
                    insertions_by_stream.setdefault(ins_s_idx, []).append((ins_off, b" 1 SCN"))
                    pending_CS = None
            prev_tok = tok

    restored = 0
    for s_idx, ins_list in insertions_by_stream.items():
        orig_raw = stream_bytes_map[s_idx]
        # Deduplicate & splice in ascending offset order
        unique_sorted = sorted(set(ins_list), key=lambda x: x[0])
        parts: list[bytes] = []
        cursor = 0
        for off, snippet in unique_sorted:
            parts.append(orig_raw[cursor:off])
            parts.append(snippet)
            cursor = off
            restored += 1
        parts.append(orig_raw[cursor:])
        doc.update_stream(stream_xrefs[s_idx], b"".join(parts))
    return restored


def _collect_document_tounicode_xrefs(doc: pymupdf.Document) -> set[int]:
    """Return the set of all `/ToUnicode` stream xrefs currently referenced anywhere in `doc`."""
    tu_xrefs: set[int] = set()
    for xref in range(1, doc.xref_length()):
        try:
            obj = doc.xref_object(xref)
        except Exception:
            continue
        if "/ToUnicode " in obj:
            try:
                tu_xref = int(obj.split("/ToUnicode ")[1].split()[0])
                tu_xrefs.add(tu_xref)
            except Exception:
                continue
    return tu_xrefs


def _fix_embedded_tounicode_smp(
    doc: pymupdf.Document,
    target_font_tags: tuple[str, ...] = ("F_JA", "F_MATH", "F_SYM"),
    protected_tounicode_xrefs: set[int] | None = None,
) -> int:
    """Fix MuPDF's 5-digit hex `<1xxxx>` entries for SMP codepoints (`U+10000`..`U+10FFFF`)
    in embedded `/ToUnicode` CMap streams of newly inserted translation/math/symbol fonts (`F_JA`, `F_MATH`, `F_SYM`)
    into valid PDF 8-digit UTF-16BE surrogate pairs (`<D8xxDCxx>`), without touching any original
    PDF font CMap streams. Returns the number of `/ToUnicode` streams updated.
    """
    target_tag_set = set(target_font_tags)
    candidate_font_xrefs: set[int] = set()
    for p_idx in range(len(doc)):
        try:
            for f_entry in doc.get_page_fonts(p_idx):
                # f_entry = (xref, ext, type, basefont, name, encoding, ...)
                if len(f_entry) >= 5 and f_entry[4] in target_tag_set:
                    candidate_font_xrefs.add(int(f_entry[0]))
        except Exception:
            continue

    seen_tu_xrefs: set[int] = set()
    updated_count = 0
    for font_xref in sorted(candidate_font_xrefs):
        try:
            obj = doc.xref_object(font_xref)
        except Exception:
            continue
        if "/ToUnicode " not in obj:
            continue
        try:
            tu_xref = int(obj.split("/ToUnicode ")[1].split()[0])
            if tu_xref in seen_tu_xrefs:
                continue
            seen_tu_xrefs.add(tu_xref)
            if protected_tounicode_xrefs and tu_xref in protected_tounicode_xrefs:
                continue
            raw = doc.xref_stream(tu_xref)
            if raw:
                fixed = _rewrite_tounicode_cmap_smp_bytes(raw)
                if fixed != raw:
                    doc.update_stream(tu_xref, fixed)
                    updated_count += 1
        except Exception:
            continue
    return updated_count


def _find_unresolved_placeholders(restored_text: str, source_text: str) -> list[str]:
    """Return any placeholder-like tokens remaining in restored_text that were not
    literally present in the original source_text (detecting fullwidth/space variants).
    """
    found = find_placeholder_variant_tokens(restored_text)
    if not found:
        return []
    src_tokens = find_placeholder_variant_tokens(source_text or "")
    unresolved: list[str] = []
    remaining_src = list(src_tokens)
    for tok in found:
        if tok in remaining_src:
            remaining_src.remove(tok)
        else:
            unresolved.append(tok)
    return unresolved


def _find_unrenderable_chars(
    text: str,
    ja_font_tag: str,
    ja_font: pymupdf.Font,
    math_font_tag: str | None = None,
    math_font: pymupdf.Font | None = None,
    symbol_font_tag: str | None = None,
    symbol_font: pymupdf.Font | None = None,
) -> list[str]:
    """Return a list of unique characters (formatted as 'ch(U+XXXX)') in `normalize_for_pdf_rendering(text)`
    that have no glyph (`has_glyph == 0`) in the active fonts.
    """
    norm_text = normalize_for_pdf_rendering(text)
    missing: list[str] = []
    seen: set[int] = set()
    for ch in norm_text:
        cp = ord(ch)
        if (
            ch in (" ", "\t", "\n", "\r", "\xa0")
            or (cp >= 0x20 and not (0x0080 <= cp <= 0x009F) and ch.isspace())
            or cp in seen
        ):
            continue
        if (
            _select_char_font(
                ch,
                ja_font_tag,
                ja_font,
                math_font_tag,
                math_font,
                symbol_font_tag,
                symbol_font,
            )
            is None
        ):
            seen.add(cp)
            if cp < 0x20 or cp == 0x7F or (0x0080 <= cp <= 0x009F):
                missing.append(f"CTRL(U+{cp:04X})")
            else:
                missing.append(f"{ch}(U+{cp:04X})")
    return missing

_ISOLATED_FORMULA_LINE_RE = re.compile(
    r"^\s*(?:[A-Za-zα-ωΑ-Ω\U0001d400-\U0001d7ff0-9_^\(\)\[\]{}+*−×÷·⋅/.,\s|∥′″'ˆ˜~√∗…-]*[=<>≤≥≈≠±∑∏∫∬∭∮∂∇∞∈∉⊂⊆∪∩∀∃≡∝∼≃≅≪≫]+\s*[A-Za-zα-ωΑ-Ω\U0001d400-\U0001d7ff0-9_^\(\)\[\]{}+*−×÷·⋅/.,\s|∥′″'ˆ˜~√∗…-]+)\s*(?:\(\s*\d+(?:\.\d+)*[A-Za-z]?\s*\))?\s*$"
)
_DISPLAY_MATH_FUNC_WORDS: frozenset[str] = frozenset(
    {
        "mean",
        "median",
        "mode",
        "std",
        "var",
        "cov",
        "corr",
        "norm",
        "max",
        "min",
        "argmax",
        "argmin",
        "sup",
        "inf",
        "lim",
        "exp",
        "log",
        "ln",
        "lg",
        "sin",
        "cos",
        "tan",
        "cot",
        "sec",
        "csc",
        "sinh",
        "cosh",
        "tanh",
        "arcsin",
        "arccos",
        "arctan",
        "sqrt",
        "det",
        "dim",
        "ker",
        "rank",
        "diag",
        "sgn",
        "sign",
        "erf",
        "prob",
        "pr",
        "mse",
        "mae",
        "rmse",
        "bce",
        "kl",
        "iou",
        "softmax",
        "sigmoid",
        "relu",
        "abs",
        "sum",
        "prod",
        "mod",
        "gcd",
        "lcm",
        "trace",
        "tr",
        "span",
        "proj",
        "grad",
        "div",
        "curl",
        "fft",
        "ifft",
        "dft",
    }
)
_MATH_FONT_KEYWORDS: tuple[str, ...] = (
    "cmmi",
    "cmsy",
    "cmex",
    "math",
    "symbol",
    "txsys",
    "txexs",
    "txmia",
    "txex",
    "txsy",
    "rtxmi",
    "rtxr",
    "txsya",
    "txsyb",
    "txsyc",
    "linlibertinei",
    "linlibertinezi",
    "newtx",
    "stix",
    "mt2",
    "mtmi",
    "mtex",
    "eufm",
    "eurm",
    "msam",
    "msbm",
    "stmary",
)
_STRONG_MATH_OP_RE = re.compile(
    r"[=<>≤≥≈≠±∑∏∫∬∭∮∂∇∞∈∉⊂⊆∪∩∀∃≡∝∼≃≅≪≫√+−×÷*/·⋅^_∥]"
)
_MATH_ALPHA_SYMBOL_RE = re.compile(r"[α-ωΑ-Ω\U0001d400-\U0001d7ff]")
_TRAILING_EQ_NUM_RE = re.compile(r"\(\s*\d+(?:\.\d+)*[A-Za-z]?\s*\)\s*$")
_PROSE_SENTENCE_VERB_RE = re.compile(
    r"\b(?:where|which|that|when|while|if|then|here|this|these|those|is|are|was|were|be|can|may|will|should|would|could|has|have|had|remains|converges|represents|denotes|defined|identified|exceeds|obtained|follows|shows|indicates|means|expressed|calculated|determined|used|satisfies|propose|demonstrate)\b",
    re.IGNORECASE,
)
_PROSE_LHS_STARTER_RE = re.compile(
    r"^\s*(?:In|We|The|This|These|Those|If|When|Where|While|Here|Let|As|For|From|Note|Thus|Therefore|However)\b"
)
_HEADING_RE = re.compile(
    r"^(?:Abstract|Introduction|Related Work|Background|Method(?:ology|s)?|Experiments?|Experimental Results|Results|Discussion|Conclusion(?:s)?|References|Bibliography|Acknowledgments?|Appendix(?:\s+[A-Z0-9]+)?|\d+(?:\.\d+)*\.?\s+[A-Z][A-Za-z0-9\ufb00-\ufb06\s,:;()'’/–-]{2,75})$"
)
_CAPTION_RE = re.compile(r"^(?:Figure|Fig\.|Table|Tab\.|Algorithm)\s*\d+\s*[:.]", re.IGNORECASE)
_REFERENCE_HEADING_RE = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*\.?\s+|[IVX]+\.?\s+)?(?:References|Bibliography|Literature Cited)\s*$",
    re.IGNORECASE,
)
_POST_REFERENCE_HEADING_RE = re.compile(
    r"^\s*(?:Appendix|Appendices|Supplementary(?:\s+Material)?|Biography|Author\s+Biographies)\b",
    re.IGNORECASE,
)
_REFERENCE_ITEM_RE = re.compile(r"^\s*(?:\[\d+\]|\d+\.\s+[A-Z])")
_EMAIL_RE = re.compile(
    r"(?:\{[A-Za-z0-9._,+\-]+\}|[A-Za-z0-9._%+\-]+)@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}",
    re.IGNORECASE,
)
_ORCID_RE = re.compile(r"\b(?:orcid\.org/)?\d{4}-\d{4}-\d{4}-\d{3}[0-9X]\b", re.IGNORECASE)
_PUBLISHING_META_RE = re.compile(
    r"(?:©|c\s*⃝|Copyright\s+|Springer\s+International\s+Publishing|IEEE\b.*?\b\d{4}\b|ACM\s+ISBN|LNCS\s+\d+|DOI:\s*10\.\d{4,9}/|https?://doi\.org/10\.\d{4,9}/|arXiv:\d{4}\.\d{4,5}|ISSN\s+\d{4}-\d{3}[\dX])",
    re.IGNORECASE,
)
_AFFILIATION_KEYWORD_RE = re.compile(
    r"\b(?:University|Universit[aä]t|Universit[eé]|Institute|Institution|College|Department|Dept\.|School|Laboratory|Lab\.|Faculty|Center|Centre|Academy|Hospital|Corporation|Corp\.|Inc\.|Ltd\.|GmbH|National|Research|Science|Engineering|Technology|Shenzhen|Beijing|Shanghai|Tokyo|China|USA|Japan|UK|Germany|Canada|France|Italy|Korea|Singapore|Australia)\b",
    re.IGNORECASE,
)
_ABSTRACT_START_RE = re.compile(r"^\s*Abstract(?:[\.\s:—-]|$)", re.IGNORECASE)
_KEYWORDS_START_RE = re.compile(r"^\s*(?:Keywords?|Index\s+Terms)(?:[\.\s:—-]|$)", re.IGNORECASE)
_ACK_START_RE = re.compile(r"^\s*Acknowledge?ments?(?:[\.\s:—-]|$)", re.IGNORECASE)
_INTRO_HEADING_RE = re.compile(
    r"^\s*(?:1\.?\s+|I\.?\s+)?Introduction\s*$", re.IGNORECASE
)
_RUNNING_HEADER_PATTERN_RE = re.compile(
    r"(?:^\s*\d{1,4}\s+[A-Z]\.\s*[A-Za-z\-]+|^\s*\d{1,3}:\d{1,4}(?:\s|$)|et\s+al\.\s*$|^\s*[A-Z]\.\s*[A-Za-z\-]+\s+et\s+al\.|\s+\d{1,3}:\d{1,4}\s*$|\s+\d{1,4}\s*$|^\s*\d{1,4}\s*$)"
)


class NativePreservingAdapter(PdfEngineAdapter):
    engine_name: str = "native_preserving_pymupdf"
    engine_version: str = "0.1.0"

    def __init__(self, config: AppConfig | None = None) -> None:
        self.config = config or AppConfig()

    # ------------------------------------------------------------------
    # Stages 4 - 7: Parsing, Reading Order, Protection, Inline Masking
    # ------------------------------------------------------------------
    def _build_text_block_from_lines(
        self,
        *,
        block_id: str,
        page_index: int,
        bbox: list[float],
        lines: list[dict],
        drawings: list[dict],
        page_w: float,
        page_h: float,
        body_font_size: float,
        frontmatter_end_y: float,
        drawing_boxes: list[list[float]],
        in_references_section: bool,
        page_manual: list[ProtectionRegion],
        cfg: TranslationJobConfig,
        spatial_fraction_equation: bool = False,
        grouped_display_equation: bool = False,
        token_inventory: DocumentTokenInventory | None = None,
        split_spec_id: str | None = None,
        split_role: BlockSplitRole | None = None,
        parent_block_id: str | None = None,
        parent_bbox: list[float] | None = None,
        parent_source_hash: str | None = None,
        sibling_formula_bbox: list[float] | None = None,
    ) -> tuple[Block | None, bool]:
        if not lines:
            return None, in_references_section

        extraction_dropped_records: list[dict[str, str]] = []
        lines = _normalize_lines_for_extraction(
            lines,
            dropped_records_out=extraction_dropped_records,
            emit_log=False,
        )
        text_lines, avg_font_size, has_math_font, has_sub_super = (
            self._extract_lines_and_style(lines)
        )
        full_text = " ".join(t.strip() for t in text_lines if t.strip()).strip()
        if not full_text:
            return None, in_references_section

        (
            kind,
            semantic_cat,
            prot_reason,
            prot_rule_id,
            prot_conf,
            is_uncertain,
            in_references_section,
        ) = self._classify_academic_block(
            text=full_text,
            line_count=len(text_lines),
            p_idx=page_index,
            bbox=bbox,
            page_w=page_w,
            page_h=page_h,
            avg_font_size=avg_font_size,
            body_font_size=body_font_size,
            frontmatter_end_y=frontmatter_end_y,
            has_math_font=has_math_font,
            has_sub_super=has_sub_super,
            drawing_boxes=drawing_boxes,
            in_references_section=in_references_section,
        )
        if spatial_fraction_equation and split_role is None:
            kind = BlockKind.ISOLATED_FORMULA
            semantic_cat = "formula"
            prot_reason = "自動：分数線・上下テキスト・式番号の幾何構造"
            prot_rule_id = "RULE_SPATIAL_FRACTION_EQUATION"
            prot_conf = "high"
            is_uncertain = False
        elif grouped_display_equation and split_role is None:
            kind = BlockKind.ISOLATED_FORMULA
            semantic_cat = "formula"
            prot_reason = "自動：独立数式"
            prot_rule_id = "RULE_ISOLATED_FORMULA"
            prot_conf = "high"
            is_uncertain = False

        if split_role == "formula":
            kind = BlockKind.ISOLATED_FORMULA
            semantic_cat = "formula"
            prot_reason = "手動分割：独立数式として原文保護"
            prot_rule_id = "RULE_MANUAL_DRAG_SPLIT_FORMULA"
            prot_conf = "high"
            is_uncertain = False
        elif split_role in ("top", "bottom") and (
            kind == BlockKind.ISOLATED_FORMULA or is_uncertain
        ):
            # User explicitly split the display equation out; keep remaining prose translatable
            kind = BlockKind.PARAGRAPH
            semantic_cat = "body"
            prot_reason = None
            prot_rule_id = None
            prot_conf = "high"
            is_uncertain = False

        allow_standalone_vars = is_block_eligible_for_standalone_math_vars(
            kind, semantic_cat
        )
        inline_spans, standalone_candidates = extract_inline_math_spans_with_candidates(
            lines,
            drawings,
            allow_standalone_math_vars=allow_standalone_vars,
        )
        blk_bbox = [round(float(x), 2) for x in bbox]
        line_break_edits = (
            detect_line_break_hyphen_edits(
                lines,
                text_lines,
                blk_bbox,
                full_text,
                inventory=token_inventory,
            )
            if cfg.normalize_line_break_hyphens
            else []
        )
        blk = Block(
            id=block_id,
            page_index=page_index,
            bbox=blk_bbox,
            kind=kind,
            source_text=full_text,
            source_text_hash=compute_source_text_hash(full_text),
            inline_math_spans=inline_spans,
            font_size_pt=round(avg_font_size, 2),
            is_uncertain_region=is_uncertain,
            semantic_category=semantic_cat,
            protection_reason=prot_reason,
            protection_rule_id=prot_rule_id,
            protection_confidence=prot_conf,
            split_spec_id=split_spec_id,
            split_role=split_role,
            parent_block_id=parent_block_id,
            parent_bbox=list(parent_bbox) if parent_bbox else None,
            parent_source_hash=parent_source_hash,
        )
        if extraction_dropped_records:
            dropped_summary = [
                f"{rec['codepoint']}@{rec['font']}"
                for rec in extraction_dropped_records
            ]
            logger.warning(
                "Dropped isolated unmapped control characters during PDF block extraction "
                "(block=%s, page=%d): %s",
                block_id,
                page_index,
                dropped_summary,
            )
            if "EXTRACTION_CONTROL_CHAR_DROPPED" not in blk.warnings:
                blk.warnings.append("EXTRACTION_CONTROL_CHAR_DROPPED")
        self._apply_protection_and_masking(
            blk,
            page_manual,
            cfg,
            sibling_formula_bbox=sibling_formula_bbox,
            line_break_edits=line_break_edits,
            standalone_candidates=standalone_candidates,
        )
        return blk, in_references_section

    def _collect_document_token_inventory(
        self, mupdf_doc: pymupdf.Document
    ) -> DocumentTokenInventory:
        """Scan single-line tokens across the whole document for hyphenation safety."""
        doc_line_texts: list[str] = []
        for d_idx in range(len(mupdf_doc)):
            raw_blocks_d = mupdf_doc[d_idx].get_text("dict").get("blocks", [])
            for b_d in raw_blocks_d:
                if b_d.get("type") == 0:
                    doc_line_texts.extend(
                        self._extract_lines_and_style(b_d.get("lines", []))[0]
                    )
        return build_document_token_inventory(doc_line_texts)

    def _prepare_page_raw_blocks(
        self,
        raw_blocks: list[dict],
        drawings: list[dict],
        *,
        p_idx: int,
        page_w: float,
        page_h: float,
        body_font_size: float,
    ) -> tuple[list[dict], list[list[float]], float]:
        """Run raw-block splitting, prose coalescing, spatial fractions, and formula grouping."""
        prepared = self._preprocess_page_raw_blocks(
            raw_blocks,
            p_idx=p_idx,
            page_w=page_w,
        )
        prepared = self._group_spatial_fraction_equations(prepared, drawings)
        drawing_boxes = self._cluster_vector_drawings(drawings, page_w, page_h)
        table_boxes = self._detect_ruled_table_boxes(drawings, prepared, page_w, page_h)
        frontmatter_end_y = (
            self._find_page1_frontmatter_boundary_y(prepared, page_h, body_font_size)
            if p_idx == 0
            else 0.0
        )
        prepared = self._group_fragmented_display_equations(
            prepared,
            p_idx=p_idx,
            page_w=page_w,
            page_h=page_h,
            body_font_size=body_font_size,
            frontmatter_end_y=frontmatter_end_y,
            drawing_boxes=drawing_boxes,
            extra_blockers=table_boxes,
        )
        return prepared, drawing_boxes, frontmatter_end_y

    def parse_and_extract_blocks(
        self,
        document: Document,
        page_indices: list[int],
        manual_regions: list[ProtectionRegion] | None = None,
        job_config: TranslationJobConfig | None = None,
        split_specs: list[BlockSplitSpec] | None = None,
        updated_split_specs_out: list[BlockSplitSpec] | None = None,
        progress_callback: Callable[[int, int, int], None] | None = None,
    ) -> list[Block]:
        cfg = job_config or TranslationJobConfig()
        manual_by_page: dict[int, list[ProtectionRegion]] = {}
        for reg in manual_regions or []:
            manual_by_page.setdefault(reg.page_index, []).append(reg)

        splits_by_page: dict[int, list[BlockSplitSpec]] = {}
        for sp in split_specs or []:
            splits_by_page.setdefault(sp.page_index, []).append(sp)

        mupdf_doc = pymupdf.open(document.safe_storage_path)
        all_blocks: list[Block] = []

        try:
            body_font_size = self._estimate_document_body_font_size(mupdf_doc, page_indices)
            token_inventory = (
                self._collect_document_token_inventory(mupdf_doc)
                if cfg.normalize_line_break_hyphens
                else None
            )
            in_references_section = False

            valid_pages = [p for p in page_indices if 0 <= p < len(mupdf_doc)]
            for seq_p_idx, p_idx in enumerate(valid_pages):
                mpage = mupdf_doc[p_idx]
                page_w = float(mpage.cropbox.width)
                page_h = float(mpage.cropbox.height)
                page_manual = manual_by_page.get(p_idx, [])
                page_splits = splits_by_page.get(p_idx, [])

                raw_dict = mpage.get_text("dict")
                drawings = mpage.get_drawings()
                raw_blocks, drawing_boxes, frontmatter_end_y = self._prepare_page_raw_blocks(
                    raw_dict.get("blocks", []),
                    drawings,
                    p_idx=p_idx,
                    page_w=page_w,
                    page_h=page_h,
                    body_font_size=body_font_size,
                )

                page_candidates: list[Block] = []
                raw_candidates = build_raw_page_candidates(
                    document_id=document.id,
                    page_index=p_idx,
                    drawing_boxes=drawing_boxes,
                    raw_blocks=raw_blocks,
                    drawings=drawings,
                    body_font_size=body_font_size,
                    extract_text_fn=self._extract_lines_and_style,
                )

                matched_splits: dict[str, tuple[BlockSplitSpec, SplitExecutionOutcome]] = {}
                consumed_eq_ids: set[str] = set()
                if page_splits:
                    matched_splits, consumed_eq_ids, updated_specs = match_split_specs_to_page_candidates(
                        document_id=document.id,
                        page_index=p_idx,
                        page_w=page_w,
                        candidates=raw_candidates,
                        page_specs=page_splits,
                        drawings=drawings,
                        extract_text_fn=self._extract_lines_and_style,
                    )
                    if updated_split_specs_out is not None:
                        updated_split_specs_out.extend(updated_specs)

                for cand in raw_candidates:
                    if cand.item_type == "vector_drawing":
                        d_blk = Block(
                            id=cand.base_block_id,
                            page_index=p_idx,
                            bbox=list(cand.bbox),
                            kind=BlockKind.FIGURE,
                            source_text="[Vector Figure / Diagram]",
                            masked_source_text="[Vector Figure / Diagram]",
                            status=BlockStatus.PROTECTED_SKIP,
                            protection_source="auto",
                            semantic_category="figure",
                            protection_reason="自動：図・ベクター要素",
                            protection_rule_id="RULE_FIGURE_VECTOR",
                            protection_confidence="high",
                        )
                        self._apply_protection_and_masking(d_blk, page_manual, cfg)
                        page_candidates.append(d_blk)
                        continue

                    if cand.item_type == "raster_image":
                        img_blk = Block(
                            id=cand.base_block_id,
                            page_index=p_idx,
                            bbox=list(cand.bbox),
                            kind=BlockKind.FIGURE,
                            source_text="[Raster Image]",
                            masked_source_text="[Raster Image]",
                            status=BlockStatus.PROTECTED_SKIP,
                            protection_source="auto",
                            semantic_category="figure",
                            protection_reason="自動：画像・図表要素",
                            protection_rule_id="RULE_FIGURE_RASTER",
                            protection_confidence="high",
                        )
                        self._apply_protection_and_masking(img_blk, page_manual, cfg)
                        page_candidates.append(img_blk)
                        continue

                    if cand.base_block_id in consumed_eq_ids:
                        continue

                    split_entry = matched_splits.get(cand.base_block_id)
                    if split_entry is not None:
                        spec, outcome = split_entry
                        child_specs: list[tuple[BlockSplitRole, list[float] | None, list[dict]]] = [
                            (
                                "top",
                                outcome.top_bbox,
                                outcome.top_lines,
                            ),
                            (
                                "formula",
                                outcome.formula_bbox,
                                outcome.formula_lines,
                            ),
                            (
                                "bottom",
                                outcome.bottom_bbox,
                                outcome.bottom_lines,
                            ),
                        ]
                        for c_role, c_bbox, c_lines in child_specs:
                            if not c_lines or c_bbox is None:
                                continue
                            child_blk, in_references_section = self._build_text_block_from_lines(
                                block_id=f"{cand.base_block_id}:split-{spec.id}:{c_role}",
                                page_index=p_idx,
                                bbox=c_bbox,
                                lines=c_lines,
                                drawings=drawings,
                                page_w=page_w,
                                page_h=page_h,
                                body_font_size=body_font_size,
                                frontmatter_end_y=frontmatter_end_y,
                                drawing_boxes=drawing_boxes,
                                in_references_section=in_references_section,
                                page_manual=page_manual,
                                cfg=cfg,
                                token_inventory=token_inventory,
                                split_spec_id=spec.id,
                                split_role=c_role,
                                parent_block_id=cand.base_block_id,
                                parent_bbox=cand.bbox,
                                parent_source_hash=cand.source_text_hash,
                                sibling_formula_bbox=(
                                    outcome.formula_bbox if c_role in ("top", "bottom") else None
                                ),
                            )
                            if child_blk is not None:
                                page_candidates.append(child_blk)
                        continue

                    b_item = cand.raw_item or {}
                    lines = b_item.get("lines", [])
                    blk, in_references_section = self._build_text_block_from_lines(
                        block_id=cand.base_block_id,
                        page_index=p_idx,
                        bbox=cand.bbox,
                        lines=lines,
                        drawings=drawings,
                        page_w=page_w,
                        page_h=page_h,
                        body_font_size=body_font_size,
                        frontmatter_end_y=frontmatter_end_y,
                        drawing_boxes=drawing_boxes,
                        in_references_section=in_references_section,
                        page_manual=page_manual,
                        cfg=cfg,
                        spatial_fraction_equation=bool(b_item.get("_spatial_fraction_equation")),
                        grouped_display_equation=bool(b_item.get("_grouped_display_equation")),
                        token_inventory=token_inventory,
                    )
                    if blk is not None:
                        page_candidates.append(blk)

                # Reclassify vector drawing boxes and internal cells adjacent to Table captions as TABLE
                table_captions = [
                    b
                    for b in page_candidates
                    if b.kind == BlockKind.CAPTION
                    and re.match(r"^(?:Table|Tab\.)\s*\d+\s*[:.]", b.source_text.strip(), re.IGNORECASE)
                ]
                if table_captions:
                    table_boxes: list[list[float]] = []
                    for cap in table_captions:
                        cx0, cy0, cx1, cy1 = cap.bbox
                        for cand in page_candidates:
                            if cand.id == cap.id:
                                continue
                            bx0, by0, bx1, by1 = cand.bbox
                            horiz_overlap = min(cx1, bx1) - max(cx0, bx0)
                            vert_dist = min(abs(cy0 - by1), abs(by0 - cy1))
                            if (
                                cand.kind == BlockKind.FIGURE
                                and cand.source_text == "[Vector Figure / Diagram]"
                                and horiz_overlap > 20.0
                                and vert_dist <= 45.0
                            ):
                                cand.kind = BlockKind.TABLE
                                cand.semantic_category = "table"
                                cand.protection_reason = "自動：表グリッド要素"
                                cand.protection_rule_id = "RULE_TABLE_GRID"
                                cand.source_text = "[Table Grid]"
                                cand.masked_source_text = "[Table Grid]"
                                self._apply_protection_and_masking(cand, page_manual, cfg)
                                table_boxes.append(cand.bbox)
                    if table_boxes:
                        for cand in page_candidates:
                            if cand.kind == BlockKind.FIGURE and cand.source_text != "[Table Grid]":
                                if any(bbox_intersection_ratio(cand.bbox, tb) >= 0.65 for tb in table_boxes):
                                    cand.kind = BlockKind.TABLE
                                    cand.semantic_category = "table"
                                    cand.protection_reason = "自動：表内部セル"
                                    cand.protection_rule_id = "RULE_TABLE_CELL"
                                    self._apply_protection_and_masking(cand, page_manual, cfg)

                # Reclassify blocks inside ruled/booktabs tables as TABLE
                ruled_table_boxes = self._detect_ruled_table_boxes(
                    drawings, raw_blocks, page_w, page_h
                )
                if ruled_table_boxes:
                    for cand in page_candidates:
                        if cand.kind in (
                            BlockKind.CAPTION,
                            BlockKind.TITLE,
                            BlockKind.HEADER_FOOTER,
                        ) or cand.split_role is not None:
                            continue
                        if cand.kind == BlockKind.TABLE:
                            continue
                        if any(
                            bbox_intersection_ratio(cand.bbox, tb) >= 0.50
                            for tb in ruled_table_boxes
                        ):
                            cand.kind = BlockKind.TABLE
                            cand.semantic_category = "table"
                            cand.is_uncertain_region = False
                            if cand.source_text == "[Vector Figure / Diagram]":
                                cand.source_text = "[Table Grid]"
                                cand.masked_source_text = "[Table Grid]"
                                cand.protection_reason = "自動：表グリッド要素"
                                cand.protection_rule_id = "RULE_TABLE_GRID"
                            else:
                                cand.protection_reason = "自動：表内部セル"
                                cand.protection_rule_id = "RULE_TABLE_CELL"
                            self._apply_protection_and_masking(cand, page_manual, cfg)

                # Sort reading order (Stage 5)
                ordered_page_blocks = self._assign_reading_order(page_candidates, page_w)
                all_blocks.extend(ordered_page_blocks)
                if progress_callback is not None:
                    progress_callback(seq_p_idx + 1, len(valid_pages), p_idx)

            attach_continuation_candidates(all_blocks)
            return all_blocks
        finally:
            mupdf_doc.close()

    def preview_block_split(
        self,
        document: Document,
        page_index: int,
        drag_bbox: list[float],
        *,
        existing_splits: list[BlockSplitSpec] | None = None,
        include_equation_number: bool = True,
        manual_edit_block_ids: set[str] | None = None,
        manual_regions: list[ProtectionRegion] | None = None,
    ) -> BlockSplitPreviewResult:
        """Compute live drag-split snapping/rejection preview from immutable original PDF."""
        mupdf_doc = pymupdf.open(document.safe_storage_path)
        try:
            if page_index < 0 or page_index >= len(mupdf_doc):
                return BlockSplitPreviewResult(
                    valid=False,
                    document_id=document.id,
                    page_index=page_index,
                    requested_bbox=list(drag_bbox),
                    rejection_code="INVALID_PAGE",
                    rejection_reason=f"ページ番号 {page_index + 1} は範囲外です。",
                    retry_guidance="有効なページ内で数式範囲をドラッグしてください。",
                )
            body_font_size = self._estimate_document_body_font_size(
                mupdf_doc, list(range(len(mupdf_doc)))
            )
            mpage = mupdf_doc[page_index]
            page_w = float(mpage.cropbox.width)
            page_h = float(mpage.cropbox.height)
            raw_dict = mpage.get_text("dict")
            drawings = mpage.get_drawings()
            raw_blocks, drawing_boxes, _ = self._prepare_page_raw_blocks(
                raw_dict.get("blocks", []),
                drawings,
                p_idx=page_index,
                page_w=page_w,
                page_h=page_h,
                body_font_size=body_font_size,
            )
            candidates = build_raw_page_candidates(
                document_id=document.id,
                page_index=page_index,
                drawing_boxes=drawing_boxes,
                raw_blocks=raw_blocks,
                drawings=drawings,
                body_font_size=body_font_size,
                extract_text_fn=self._extract_lines_and_style,
            )
            page_splits = [s for s in (existing_splits or []) if s.page_index == page_index]
            preview, _ = evaluate_drag_split_candidate(
                document_id=document.id,
                page_index=page_index,
                page_w=page_w,
                candidates=candidates,
                drag_bbox=drag_bbox,
                existing_splits=page_splits,
                drawings=drawings,
                extract_text_fn=self._extract_lines_and_style,
                include_equation_number=include_equation_number,
                manual_edit_block_ids=manual_edit_block_ids,
            )
            if preview.valid and manual_regions and preview.snapped_bbox:
                page_manual = [r for r in manual_regions if r.page_index == page_index]
                has_prose_region_overlap = False
                suppressed_conflict_labels: list[str] = []
                for part in preview.parts:
                    if part.role not in ("top", "bottom"):
                        continue
                    for reg in page_manual:
                        if self._manual_region_suppressed_by_split_formula(
                            part_role=part.role,
                            part_bbox=part.bbox,
                            reg=reg,
                            sibling_formula_bbox=preview.snapped_bbox,
                        ):
                            if (
                                bbox_intersection_ratio(part.bbox, reg.bbox) >= 0.15
                                or bbox_iou(part.bbox, reg.bbox) >= 0.10
                            ):
                                label = (reg.note or reg.mode.value).strip()
                                if label not in suppressed_conflict_labels:
                                    suppressed_conflict_labels.append(label)
                            continue
                        if (
                            bbox_intersection_ratio(part.bbox, reg.bbox) >= 0.35
                            or bbox_iou(part.bbox, reg.bbox) >= 0.25
                        ):
                            if reg.mode != ProtectionMode.TRANSLATE_AS_BODY:
                                part.will_protect = True
                                has_prose_region_overlap = True
                            elif reg.mode == ProtectionMode.TRANSLATE_AS_BODY:
                                part.will_protect = False
                                break
                if suppressed_conflict_labels:
                    labels_txt = "、".join(suppressed_conflict_labels)
                    preview.warnings.append(
                        f"既存の手動保護領域（{labels_txt}）は本文側にも一部重なっていますが、数式分離指定を優先し分割後の本文は翻訳対象としています（本文も非翻訳にする場合は確定後に「非翻訳にする」を選択してください）。"
                    )
                if has_prose_region_overlap:
                    preview.warnings.append(
                        "既存の手動保護領域が上下の本文部分とも大きく重なっているため、該当本文にも保護設定が引き継がれます（翻訳対象にする場合は確定後に「翻訳対象にする」または該当保護領域の削除を行ってください）。"
                    )
            return preview
        finally:
            mupdf_doc.close()

    def _estimate_document_body_font_size(
        self, mupdf_doc: pymupdf.Document, page_indices: list[int]
    ) -> float:
        prose_sizes: list[float] = []
        for p_idx in page_indices[:5]:
            if p_idx < 0 or p_idx >= len(mupdf_doc):
                continue
            raw_dict = mupdf_doc[p_idx].get_text("dict")
            for b in raw_dict.get("blocks", []):
                if b.get("type") != 0:
                    continue
                lines = b.get("lines", [])
                if len(lines) < 3:
                    continue
                _, avg_sz, _, _ = self._extract_lines_and_style(lines)
                if 7.5 <= avg_sz <= 12.5:
                    prose_sizes.append(avg_sz)
        if not prose_sizes:
            return 10.0
        prose_sizes.sort()
        return prose_sizes[len(prose_sizes) // 2]

    def _cluster_vector_drawings(
        self, drawings: list[dict], page_w: float, page_h: float
    ) -> list[list[float]]:
        boxes: list[list[float]] = []
        for d in drawings:
            r = d.get("rect")
            if not r:
                continue
            x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
            w, h = x1 - x0, y1 - y0
            # Ignore tiny underlines or full-page border frames
            if (w < 20 and h < 12) or (w > page_w * 0.95 and h > page_h * 0.95):
                continue
            boxes.append([round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)])

        # Merge overlapping drawing boxes
        merged = True
        while merged and len(boxes) > 1:
            merged = False
            new_boxes: list[list[float]] = []
            used = [False] * len(boxes)
            for i in range(len(boxes)):
                if used[i]:
                    continue
                cur = list(boxes[i])
                for j in range(i + 1, len(boxes)):
                    if used[j]:
                        continue
                    if (
                        bbox_iou(cur, boxes[j]) > 0.01
                        or bbox_intersection_ratio(boxes[j], cur) > 0.1
                        or self._boxes_close(cur, boxes[j], margin=8.0)
                    ):
                        cur = [
                            min(cur[0], boxes[j][0]),
                            min(cur[1], boxes[j][1]),
                            max(cur[2], boxes[j][2]),
                            max(cur[3], boxes[j][3]),
                        ]
                        used[j] = True
                        merged = True
                new_boxes.append(cur)
            boxes = new_boxes

        return [b for b in boxes if (b[2] - b[0]) >= 30 and (b[3] - b[1]) >= 18]

    def _detect_ruled_table_boxes(
        self,
        drawings: list[dict],
        raw_blocks: list[dict],
        page_w: float,
        page_h: float,
    ) -> list[list[float]]:
        """Detect grid/semi-grid and booktabs ruled tables on a page without false-positiving on Page 1 rules."""
        min_h_len = max(80.0, page_w * 0.16)
        raw_h_rules: list[list[float]] = []
        v_rules: list[list[float]] = []
        for d in drawings:
            r = d.get("rect")
            if not r:
                continue
            x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
            w, h = x1 - x0, y1 - y0
            if h <= 3.0 and w >= min_h_len and page_h * 0.05 < y0 < page_h * 0.94:
                raw_h_rules.append([x0, y0, x1, y1])
            elif w <= 3.0 and h >= 8.0 and page_w * 0.04 < x0 < page_w * 0.94:
                v_rules.append([x0, y0, x1, y1])

        if not raw_h_rules:
            return []

        # Deduplicate nearly identical horizontal rules (e.g. double lines or split segments)
        raw_h_rules.sort(key=lambda b: ((b[1] + b[3]) / 2.0, b[0]))
        h_rules: list[list[float]] = []
        for hr in raw_h_rules:
            hy = (hr[1] + hr[3]) / 2.0
            merged_dup = False
            for existing in h_rules:
                ey = (existing[1] + existing[3]) / 2.0
                if abs(hy - ey) <= 2.5:
                    x_ov = min(hr[2], existing[2]) - max(hr[0], existing[0])
                    min_w = min(hr[2] - hr[0], existing[2] - existing[0])
                    if x_ov >= 0.80 * max(min_w, 1e-3):
                        existing[0] = min(existing[0], hr[0])
                        existing[1] = min(existing[1], hr[1])
                        existing[2] = max(existing[2], hr[2])
                        existing[3] = max(existing[3], hr[3])
                        merged_dup = True
                        break
            if not merged_dup:
                h_rules.append(list(hr))

        text_blocks = [
            b for b in raw_blocks if b.get("type", 0) == 0 and b.get("lines")
        ]
        table_boxes: list[list[float]] = []
        used_h: set[int] = set()

        # 1) Grid / Semi-grid tables: horizontal rules linked vertically by vertical rules
        if v_rules and len(h_rules) >= 1:
            n_h = len(h_rules)
            h_adj: dict[int, set[int]] = {i: set() for i in range(n_h)}
            h_attached_v: dict[int, list[list[float]]] = {i: [] for i in range(n_h)}
            for vr in v_rules:
                vx = (vr[0] + vr[2]) / 2.0
                vy0, vy1 = vr[1], vr[3]
                touching_h: list[int] = []
                for hi, hr in enumerate(h_rules):
                    if hr[0] - 4.0 <= vx <= hr[2] + 4.0 and (vy0 <= hr[3] + 4.0 and vy1 >= hr[1] - 4.0):
                        touching_h.append(hi)
                        h_attached_v[hi].append(vr)
                for a_pos in range(len(touching_h)):
                    for b_pos in range(a_pos + 1, len(touching_h)):
                        ia, ib = touching_h[a_pos], touching_h[b_pos]
                        h_adj[ia].add(ib)
                        h_adj[ib].add(ia)
            # Also link horizontally aligned H rules that both intersect vertical rules within shared X span
            for vr in v_rules:
                vx = (vr[0] + vr[2]) / 2.0
                for ia in range(n_h):
                    if not h_attached_v[ia]:
                        continue
                    ha = h_rules[ia]
                    if not (ha[0] - 4.0 <= vx <= ha[2] + 4.0):
                        continue
                    for ib in range(ia + 1, n_h):
                        hb = h_rules[ib]
                        if not (hb[0] - 4.0 <= vx <= hb[2] + 4.0):
                            continue
                        x_ov = min(ha[2], hb[2]) - max(ha[0], hb[0])
                        if x_ov >= 0.55 * min(ha[2] - ha[0], hb[2] - hb[0]):
                            min_y = min(ha[1], hb[1])
                            max_y = max(ha[3], hb[3])
                            # Bridge through any chain of vertical rules inside shared X span
                            spanning_v = [
                                v
                                for v in v_rules
                                if (ha[0] - 4.0 <= (v[0] + v[2]) / 2.0 <= ha[2] + 4.0)
                                and v[3] >= min_y - 4.0
                                and v[1] <= max_y + 4.0
                            ]
                            if spanning_v:
                                span_y0 = min(v[1] for v in spanning_v)
                                span_y1 = max(v[3] for v in spanning_v)
                                if span_y0 <= min_y + 24.0 and span_y1 >= max_y - 24.0:
                                    h_adj[ia].add(ib)
                                    h_adj[ib].add(ia)

            visited: set[int] = set()
            for hi in range(n_h):
                if hi in visited or not h_attached_v[hi]:
                    continue
                comp_h: list[int] = []
                stack = [hi]
                visited.add(hi)
                while stack:
                    cur = stack.pop()
                    comp_h.append(cur)
                    for nxt in h_adj[cur]:
                        if nxt not in visited:
                            visited.add(nxt)
                            stack.append(nxt)
                parts = [h_rules[idx] for idx in comp_h]
                for idx in comp_h:
                    parts.extend(h_attached_v[idx])
                tx0 = min(p[0] for p in parts)
                ty0 = min(p[1] for p in parts)
                tx1 = max(p[2] for p in parts)
                ty1 = max(p[3] for p in parts)
                # Pull in remaining v_rules strictly inside `[tx0-4, tx1+4]` adjacent to component y-range
                changed = True
                while changed:
                    changed = False
                    for vr in v_rules:
                        vx = (vr[0] + vr[2]) / 2.0
                        if tx0 - 4.0 <= vx <= tx1 + 4.0 and vr[1] <= ty1 + 4.0 and vr[3] >= ty0 - 4.0:
                            new_y0 = min(ty0, vr[1])
                            new_y1 = max(ty1, vr[3])
                            if new_y0 < ty0 - 0.5 or new_y1 > ty1 + 0.5:
                                ty0, ty1 = new_y0, new_y1
                                changed = True
                if (tx1 - tx0) < 80.0 or (ty1 - ty0) < 24.0:
                    continue
                cand_box = [round(tx0, 2), round(ty0, 2), round(tx1, 2), round(ty1, 2)]
                inside_count = sum(
                    1
                    for tb in text_blocks
                    if bbox_intersection_ratio([float(x) for x in tb.get("bbox", [0, 0, 0, 0])], cand_box) >= 0.40
                )
                if inside_count >= 2:
                    table_boxes.append(cand_box)
                    used_h.update(comp_h)

        # 2) Pure horizontal Booktabs tables (>= 3 aligned rules with tight header band, zero abstract/intro)
        rem_h = [i for i in range(len(h_rules)) if i not in used_h]
        used_booktabs: set[int] = set()
        for start_pos, hi in enumerate(rem_h):
            if hi in used_booktabs:
                continue
            hx0, _, hx1, _ = h_rules[hi]
            hw = hx1 - hx0
            group = [hi]
            for nxt_i in rem_h[start_pos + 1 :]:
                if nxt_i in used_booktabs:
                    continue
                nx0, _, nx1, _ = h_rules[nxt_i]
                nw = nx1 - nx0
                x_ov = min(hx1, nx1) - max(hx0, nx0)
                if (
                    abs(nx0 - hx0) <= 12.0
                    and abs(nx1 - hx1) <= 12.0
                    and x_ov >= 0.75 * max(hw, nw, 1e-3)
                ):
                    group.append(nxt_i)
            if len(group) < 3:
                continue
            # Segment into sub-groups if a huge vertical gap separates distinct tables
            sub_group = [group[0]]
            sub_groups: list[list[int]] = []
            for gi in group[1:]:
                gap = (h_rules[gi][1] + h_rules[gi][3]) / 2.0 - (
                    h_rules[sub_group[-1]][1] + h_rules[sub_group[-1]][3]
                ) / 2.0
                if gap <= page_h * 0.45:
                    sub_group.append(gi)
                else:
                    sub_groups.append(sub_group)
                    sub_group = [gi]
            sub_groups.append(sub_group)

            for sg in sub_groups:
                if len(sg) < 3:
                    continue
                gaps = [
                    (h_rules[sg[k + 1]][1] + h_rules[sg[k + 1]][3]) / 2.0
                    - (h_rules[sg[k]][1] + h_rules[sg[k]][3]) / 2.0
                    for k in range(len(sg) - 1)
                ]
                if not any(8.0 <= g <= 60.0 for g in gaps):
                    continue
                tx0 = min(h_rules[idx][0] for idx in sg)
                ty0 = min(h_rules[idx][1] for idx in sg)
                tx1 = max(h_rules[idx][2] for idx in sg)
                ty1 = max(h_rules[idx][3] for idx in sg)
                cand_box = [round(tx0, 2), round(ty0, 2), round(tx1, 2), round(ty1, 2)]
                inside_tbs = [
                    tb
                    for tb in text_blocks
                    if bbox_intersection_ratio([float(x) for x in tb.get("bbox", [0, 0, 0, 0])], cand_box) >= 0.40
                ]
                if len(inside_tbs) < 4:
                    continue
                word_counts: list[int] = []
                has_non_table_heading = False
                row_boxes: list[list[float]] = []
                for tb in inside_tbs:
                    txt_lines, _, _, _ = self._extract_lines_and_style(tb.get("lines", []))
                    txt = " ".join(txt_lines).strip()
                    if _ABSTRACT_START_RE.match(txt) or _INTRO_HEADING_RE.match(txt):
                        has_non_table_heading = True
                        break
                    word_counts.append(len(txt.split()))
                    tbb = tb.get("bbox")
                    if tbb and len(tbb) == 4:
                        row_boxes.append([float(v) for v in tbb])
                if has_non_table_heading:
                    continue
                side_by_side_pairs = 0
                for ra_i in range(len(row_boxes)):
                    ra = row_boxes[ra_i]
                    for rb in row_boxes[ra_i + 1 :]:
                        y_ov = min(ra[3], rb[3]) - max(ra[1], rb[1])
                        x_gap = max(0.0, rb[0] - ra[2], ra[0] - rb[2])
                        if y_ov >= 2.0 and x_gap >= 4.0:
                            side_by_side_pairs += 1
                med_words = statistics.median(word_counts) if word_counts else 999
                if side_by_side_pairs >= 2 or med_words <= 25:
                    table_boxes.append(cand_box)
                    used_booktabs.update(sg)

        return table_boxes

    @staticmethod
    def _group_spatial_fraction_equations(
        raw_blocks: list[dict], drawings: list[dict]
    ) -> list[dict]:
        """Group equation text only when a fraction bar and equation label establish layout."""
        span_rows: list[dict] = []
        for block_index, item in enumerate(raw_blocks):
            if item.get("type", 0) != 0:
                continue
            for line_index, line in enumerate(item.get("lines", [])):
                baselines: list[dict] = []
                for span_index, span in enumerate(line.get("spans", [])):
                    span_bbox = [float(value) for value in span.get("bbox", [0, 0, 0, 0])]
                    if len(span_bbox) != 4 or not str(span.get("text", "")):
                        continue
                    center_y = (span_bbox[1] + span_bbox[3]) / 2.0
                    row = next(
                        (
                            candidate
                            for candidate in baselines
                            if abs(candidate["center_y"] - center_y) <= 1.5
                        ),
                        None,
                    )
                    if row is None:
                        row = {"center_y": center_y, "spans": []}
                        baselines.append(row)
                    row["spans"].append(
                        (block_index, line_index, span_index, span, span_bbox)
                    )

                for row in baselines:
                    row_spans = sorted(row["spans"], key=lambda item: item[4][0])
                    row_boxes = [item[4] for item in row_spans]
                    span_rows.append(
                        {
                            "block_index": block_index,
                            "text": "".join(str(item[3].get("text", "")) for item in row_spans).strip(),
                            "bbox": [
                                min(box[0] for box in row_boxes),
                                min(box[1] for box in row_boxes),
                                max(box[2] for box in row_boxes),
                                max(box[3] for box in row_boxes),
                            ],
                            "spans": row_spans,
                        }
                    )

        groups: list[dict] = []
        used_spans: set[tuple[int, int, int]] = set()
        for drawing in drawings:
            for operation in drawing.get("items", []):
                if len(operation) < 2 or operation[0] != "l":
                    continue
                if len(operation) >= 3:
                    start, end = operation[1], operation[2]
                else:
                    start, end = operation[1]
                x0, x1 = sorted((float(start.x), float(end.x)))
                y0, y1 = sorted((float(start.y), float(end.y)))
                if x1 - x0 < 30.0 or y1 - y0 > 1.5:
                    continue
                bar_y = (y0 + y1) / 2.0

                above: list[tuple[dict, float]] = []
                below: list[tuple[dict, float]] = []
                labels: list[dict] = []
                left_sides: list[dict] = []
                for row in span_rows:
                    if any(
                        (block_index, line_index, span_index) in used_spans
                        for block_index, line_index, span_index, _, _ in row["spans"]
                    ):
                        continue
                    text = row["text"]
                    bbox = row["bbox"]
                    center_y = (bbox[1] + bbox[3]) / 2.0
                    if re.search(r"\(\s*\d+(?:\.\d+)*[a-z]?\s*\)\s*$", text, re.IGNORECASE):
                        if (
                            abs(center_y - bar_y) <= 12.0
                            and abs((bbox[0] + bbox[2]) / 2.0 - (x0 + x1) / 2.0) <= 110.0
                        ):
                            labels.append(row)

                    overlap = min(x1, bbox[2]) - max(x0, bbox[0])
                    required_overlap = min(24.0, max(4.0, (bbox[2] - bbox[0]) * 0.35))
                    if overlap >= required_overlap:
                        if bbox[3] <= bar_y + 1.0 and bar_y - bbox[3] <= 24.0:
                            if re.search(r"[A-Za-z]{2,}", text):
                                above.append((row, bar_y - bbox[3]))
                        if bbox[1] >= bar_y - 1.0 and bbox[1] - bar_y <= 24.0:
                            if re.search(r"[A-Za-z]{2,}", text):
                                below.append((row, bbox[1] - bar_y))

                    if (
                        bbox[2] <= x0 + 5.0
                        and abs(center_y - bar_y) <= 8.0
                        and len(re.findall(r"[A-Za-z]{2,}", text)) >= 2
                        and re.search(r"=\s*$", text)
                    ):
                        left_sides.append(row)

                if not above or not below or not labels or not left_sides:
                    continue
                numerator, _ = min(above, key=lambda candidate: candidate[1])
                denominator, _ = min(below, key=lambda candidate: candidate[1])
                numerator_center_x = (numerator["bbox"][0] + numerator["bbox"][2]) / 2.0
                denominator_center_x = (denominator["bbox"][0] + denominator["bbox"][2]) / 2.0
                if abs(numerator_center_x - denominator_center_x) > max(
                    18.0, (x1 - x0) * 0.25
                ):
                    continue
                lhs = min(
                    left_sides,
                    key=lambda candidate: abs(
                        (candidate["bbox"][1] + candidate["bbox"][3]) / 2.0 - bar_y
                    ),
                )
                equation_number = min(
                    labels,
                    key=lambda candidate: abs(
                        (candidate["bbox"][1] + candidate["bbox"][3]) / 2.0 - bar_y
                    ),
                )
                selected_rows = []
                selected_keys: set[tuple[int, int, int]] = set()
                for row in (lhs, numerator, denominator, equation_number):
                    row_keys = {
                        (block_index, line_index, span_index)
                        for block_index, line_index, span_index, _, _ in row["spans"]
                    }
                    if row_keys & selected_keys:
                        continue
                    selected_rows.append(row)
                    selected_keys.update(row_keys)
                if selected_keys & used_spans:
                    continue

                member_lines = [
                    {
                        "bbox": row["bbox"],
                        "spans": [span for _, _, _, span, _ in row["spans"]],
                    }
                    for row in selected_rows
                ]
                member_boxes = [row["bbox"] for row in selected_rows]
                union_bbox = [
                    min(x0 - 1.0, *(bbox[0] for bbox in member_boxes)),
                    min(y0 - 1.0, *(bbox[1] for bbox in member_boxes)),
                    max(x1 + 1.0, *(bbox[2] for bbox in member_boxes)),
                    max(y1 + 1.0, *(bbox[3] for bbox in member_boxes)),
                ]
                grouped_block = {
                    "type": 0,
                    "bbox": union_bbox,
                    "lines": member_lines,
                    "_spatial_fraction_equation": True,
                }
                groups.append(
                    {
                        "start": min(key[0] for key in selected_keys),
                        "keys": selected_keys,
                        "block": grouped_block,
                    }
                )
                used_spans.update(selected_keys)

        if not groups:
            return raw_blocks

        groups_by_start: dict[int, list[dict]] = {}
        selected_by_block: dict[int, set[tuple[int, int, int]]] = {}
        for group in groups:
            groups_by_start.setdefault(group["start"], []).append(group["block"])
            for block_index, line_index, span_index in group["keys"]:
                selected_by_block.setdefault(block_index, set()).add(
                    (block_index, line_index, span_index)
                )

        result: list[dict] = []
        for index, item in enumerate(raw_blocks):
            result.extend(groups_by_start.get(index, []))
            selected = selected_by_block.get(index, set())
            if not selected:
                result.append(item)
                continue

            remaining_lines = []
            remaining_boxes = []
            for line_index, line in enumerate(item.get("lines", [])):
                spans = [
                    span
                    for span_index, span in enumerate(line.get("spans", []))
                    if (index, line_index, span_index) not in selected
                ]
                if not spans:
                    continue
                line_boxes = [
                    [float(value) for value in span.get("bbox", [0, 0, 0, 0])]
                    for span in spans
                ]
                remaining_boxes.extend(line_boxes)
                remaining_lines.append(
                    {
                        **line,
                        "bbox": [
                            min(box[0] for box in line_boxes),
                            min(box[1] for box in line_boxes),
                            max(box[2] for box in line_boxes),
                            max(box[3] for box in line_boxes),
                        ],
                        "spans": spans,
                    }
                )
            if remaining_lines:
                result.append(
                    {
                        **item,
                        "bbox": [
                            min(box[0] for box in remaining_boxes),
                            min(box[1] for box in remaining_boxes),
                            max(box[2] for box in remaining_boxes),
                            max(box[3] for box in remaining_boxes),
                        ],
                        "lines": remaining_lines,
                    }
                )
        return result

    @staticmethod
    def _boxes_close(a: list[float], b: list[float], margin: float = 8.0) -> bool:
        expanded_a = [a[0] - margin, a[1] - margin, a[2] + margin, a[3] + margin]
        return bbox_iou(expanded_a, b) > 0.0

    def _extract_lines_and_style(
        self, lines: list[dict]
    ) -> tuple[list[str], float, bool, bool]:
        lines = _normalize_lines_for_extraction(lines, emit_log=False)
        text_lines: list[str] = []
        sizes: list[float] = []
        has_math_font = False
        has_sub_super = False

        for line in lines:
            spans = line.get("spans", [])
            if not spans:
                continue
            line_sizes = [float(s.get("size", 10.0)) for s in spans if s.get("text", "").strip()]
            max_line_size = max(line_sizes) if line_sizes else 10.0

            for s in spans:
                t = str(s.get("text", "")).replace("\xa0", " ")
                if not t:
                    continue
                sz = float(s.get("size", 10.0))
                font_name = str(s.get("font", "")).lower()
                flags = int(s.get("flags", 0))
                sizes.append(sz)

                if any(k in font_name for k in _MATH_FONT_KEYWORDS):
                    has_math_font = True
                if (flags & 1) or (sz < max_line_size * 0.78 and len(t.strip()) <= 4):
                    has_sub_super = True

            joined_line, _ = _join_line_spans_with_ranges(spans)
            if joined_line.strip():
                text_lines.append(joined_line)

        avg_size = sum(sizes) / len(sizes) if sizes else 10.0
        return text_lines, avg_size, has_math_font, has_sub_super

    @staticmethod
    def _same_column_for_math(
        a_bbox: list[float], b_bbox: list[float], page_w: float
    ) -> bool:
        mid_x = page_w / 2.0
        if a_bbox[2] <= mid_x + 12.0 and b_bbox[0] >= mid_x - 12.0:
            return False
        if b_bbox[2] <= mid_x + 12.0 and a_bbox[0] >= mid_x - 12.0:
            return False
        return True

    @staticmethod
    def _compute_lines_union_bbox(lines: list[dict]) -> list[float]:
        boxes = [
            [float(x) for x in ln["bbox"]]
            for ln in lines
            if isinstance(ln.get("bbox"), (list, tuple)) and len(ln["bbox"]) == 4
        ]
        if not boxes:
            return [0.0, 0.0, 0.0, 0.0]
        return [
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        ]

    @staticmethod
    def _is_pure_math_delimiter_block(lines: list[dict]) -> bool:
        """Return True for raw blocks containing only math-font delimiter glyphs (e.g. CMEX10 brackets)."""
        if not lines or len(lines) > 2:
            return False
        raw_texts: list[str] = []
        for ln in lines:
            for sp in ln.get("spans", []):
                txt = str(sp.get("text", "")).replace("\xa0", " ")
                if not txt:
                    continue
                font_lower = str(sp.get("font", "")).lower()
                if not any(k in font_lower for k in _MATH_FONT_KEYWORDS):
                    return False
                raw_texts.append(txt)
        if not raw_texts:
            return False
        joined = "".join(raw_texts).strip()
        if not joined:
            return True
        if re.search(r"[A-Za-z0-9]", joined):
            return False
        if len(joined) <= 3:
            return True
        return all(
            ord(c) < 0x20 or c.isspace() or not c.isalnum()
            for c in joined
        ) and any(ord(c) < 0x20 for c in joined if not c.isspace())

    @staticmethod
    def _extract_block_non_func_alpha_words(text: str) -> list[str]:
        return [
            w
            for w in re.findall(r"[A-Za-z]{4,}", text)
            if w.lower() not in _DISPLAY_MATH_FUNC_WORDS
        ]

    @staticmethod
    def _is_labeled_display_equation(
        stripped: str,
        line_count: int,
        has_math_font: bool,
        has_sub_super: bool,
    ) -> bool:
        """Return True for short display equations with descriptive multi-word LHS or math functions."""
        if not stripped or line_count > 3 or len(stripped) >= 220:
            return False
        if (
            _EMAIL_RE.search(stripped)
            or _CAPTION_RE.match(stripped)
            or _HEADING_RE.match(stripped)
            or _REFERENCE_ITEM_RE.match(stripped)
        ):
            return False
        if re.search(r"[A-Za-z]{2,}\.\s*$", stripped):
            return False
        if _PROSE_SENTENCE_VERB_RE.search(stripped):
            return False
        rel_m = re.search(r"(?::=|[=≈≤≥≠≡∝])", stripped)
        if not rel_m:
            return False
        lhs = stripped[: rel_m.start()].strip()
        rhs = stripped[rel_m.end() :].strip()
        if not lhs or not rhs or _PROSE_LHS_STARTER_RE.match(lhs):
            return False
        lhs_words = re.findall(r"[A-Za-z]{2,}", lhs)
        if len(lhs_words) > 4:
            return False
        rhs_body = _TRAILING_EQ_NUM_RE.sub("", rhs).strip()
        if not rhs_body:
            return False
        rhs_long_prose = [
            w
            for w in re.findall(r"[A-Za-z]{4,}", rhs_body)
            if w.lower() not in _DISPLAY_MATH_FUNC_WORDS
        ]
        rhs_short_prose = [
            w
            for w in re.findall(r"[A-Za-z]{3,}", rhs_body)
            if w.lower() not in _DISPLAY_MATH_FUNC_WORDS
        ]
        if len(rhs_long_prose) > 2 or len(rhs_short_prose) > 3:
            return False
        has_math_evidence = (
            has_math_font
            or has_sub_super
            or bool(_TRAILING_EQ_NUM_RE.search(stripped))
            or bool(_MATH_ALPHA_SYMBOL_RE.search(stripped))
            or bool(re.search(r"[+−×÷*/∑∏∫√^_∥]", rhs_body))
        )
        return has_math_evidence

    def _looks_like_display_equation_candidate(
        self,
        text: str,
        line_count: int,
        has_math_font: bool,
        has_sub_super: bool,
    ) -> bool:
        """Return True if a short raw block looks like a standalone display equation (not prose)."""
        stripped = text.strip()
        if not stripped or line_count > 4 or len(stripped) >= 220:
            return False
        if (
            _EMAIL_RE.search(stripped)
            or _CAPTION_RE.match(stripped)
            or _HEADING_RE.match(stripped)
            or _REFERENCE_ITEM_RE.match(stripped)
        ):
            return False
        if self._is_labeled_display_equation(stripped, line_count, has_math_font, has_sub_super):
            return True
        if _PROSE_SENTENCE_VERB_RE.search(stripped):
            return False
        non_func_words = self._extract_block_non_func_alpha_words(stripped)
        if len(non_func_words) > 2:
            return False
        if _ISOLATED_FORMULA_LINE_RE.match(stripped):
            return True
        if (
            has_math_font
            and not re.search(r"[A-Za-z]{2,}\.\s*$", stripped)
            and (bool(_STRONG_MATH_OP_RE.search(stripped)) or bool(_TRAILING_EQ_NUM_RE.search(stripped)))
        ):
            return True
        return False

    def _split_mixed_math_font_display_block(
        self, raw_block: dict, page_w: float
    ) -> list[dict]:
        """Split a single raw block that mixes prose with a math-font display equation row.

        Leaves plain text/non-math-font fixtures untouched so manual drag-split workflows still apply.
        """
        _ = page_w
        lines = raw_block.get("lines", [])
        if len(lines) < 2:
            return [raw_block]

        line_entries: list[dict] = []
        for ln in lines:
            lb = ln.get("bbox")
            spans = ln.get("spans", [])
            if not lb or len(lb) != 4 or not spans:
                continue
            lb_f = [float(v) for v in lb]
            szs = [float(s.get("size", 10.0)) for s in spans if str(s.get("text", "")).strip()]
            max_sz = max(szs) if szs else 10.0
            line_entries.append(
                {
                    "line": ln,
                    "bbox": lb_f,
                    "mid_y": (lb_f[1] + lb_f[3]) / 2.0,
                    "max_sz": max_sz,
                }
            )
        if len(line_entries) < 2:
            return [raw_block]

        # Group primary host lines first, then attach small script/subscript lines vertically close
        host_entries = [e for e in line_entries if e["max_sz"] > 8.0] or list(line_entries)
        script_entries = [e for e in line_entries if e not in host_entries]
        host_entries.sort(key=lambda e: (round(e["mid_y"], 2), round(e["bbox"][0], 2)))

        row_groups: list[list[dict]] = []
        for e in host_entries:
            placed = False
            for grp in row_groups:
                grp_mid_y = sum(item["mid_y"] for item in grp) / len(grp)
                grp_max_sz = max(item["max_sz"] for item in grp)
                if abs(e["mid_y"] - grp_mid_y) <= max(grp_max_sz, e["max_sz"], 8.0) * 0.45:
                    grp.append(e)
                    placed = True
                    break
            if not placed:
                row_groups.append([e])

        for sc in script_entries:
            best_idx = 0
            best_dist = float("inf")
            for idx, grp in enumerate(row_groups):
                grp_mid_y = sum(item["mid_y"] for item in grp) / len(grp)
                dist = abs(sc["mid_y"] - grp_mid_y)
                if dist < best_dist:
                    best_dist = dist
                    best_idx = idx
            if best_dist <= 9.0:
                row_groups[best_idx].append(sc)
            else:
                row_groups.append([sc])

        row_groups.sort(
            key=lambda grp: (
                round(min(item["bbox"][1] for item in grp), 2),
                round(min(item["bbox"][0] for item in grp), 2),
            )
        )

        rows: list[dict] = []
        for grp in row_groups:
            grp_lines = [item["line"] for item in grp]
            txt_lines, _, has_math_font, has_sub_super = self._extract_lines_and_style(grp_lines)
            row_text = " ".join(t.strip() for t in txt_lines if t.strip()).strip()
            if not row_text:
                continue
            row_bbox = self._compute_lines_union_bbox(grp_lines)
            is_eq_num_only = bool(_EQUATION_NUM_ONLY_RE.match(row_text))
            is_math_eq = has_math_font and self._looks_like_display_equation_candidate(
                row_text,
                len(txt_lines),
                True,
                has_sub_super,
            )
            is_prose = (
                not is_math_eq
                and not is_eq_num_only
                and (
                    len(re.findall(r"[A-Za-z]{3,}", row_text)) >= 3
                    or bool(_PROSE_SENTENCE_VERB_RE.search(row_text))
                )
            )
            rows.append(
                {
                    "lines": grp_lines,
                    "bbox": row_bbox,
                    "text": row_text,
                    "is_eq_num_only": is_eq_num_only,
                    "is_math_eq": is_math_eq,
                    "is_prose": is_prose,
                }
            )

        if not any(r["is_prose"] for r in rows):
            return [raw_block]
        prose_min_x0 = min(r["bbox"][0] for r in rows if r["is_prose"])

        qualified_eq_indices: set[int] = set()
        consumed_eq_num_indices: set[int] = set()
        for idx, r in enumerate(rows):
            if not r["is_math_eq"]:
                continue
            has_inline_num = bool(_TRAILING_EQ_NUM_RE.search(r["text"]))
            has_next_num = (
                idx + 1 < len(rows)
                and rows[idx + 1]["is_eq_num_only"]
                and rows[idx + 1]["bbox"][0] > prose_min_x0 + 40.0
                and rows[idx + 1]["bbox"][1] <= r["bbox"][3] + 16.0
            )
            is_indented = r["bbox"][0] >= prose_min_x0 + 4.0
            if has_inline_num or has_next_num or is_indented:
                qualified_eq_indices.add(idx)
                if has_next_num:
                    consumed_eq_num_indices.add(idx + 1)

        if not qualified_eq_indices:
            return [raw_block]

        sub_blocks: list[dict] = []
        pending_prose_lines: list[dict] = []

        def _flush_prose() -> None:
            if not pending_prose_lines:
                return
            sub_blocks.append(
                {
                    "type": 0,
                    "bbox": self._compute_lines_union_bbox(pending_prose_lines),
                    "lines": list(pending_prose_lines),
                }
            )
            pending_prose_lines.clear()

        for idx, r in enumerate(rows):
            if idx in consumed_eq_num_indices:
                continue
            if idx in qualified_eq_indices:
                _flush_prose()
                eq_lines = list(r["lines"])
                if idx + 1 in consumed_eq_num_indices:
                    eq_lines.extend(rows[idx + 1]["lines"])
                sub_blocks.append(
                    {
                        "type": 0,
                        "bbox": self._compute_lines_union_bbox(eq_lines),
                        "lines": eq_lines,
                    }
                )
            else:
                pending_prose_lines.extend(r["lines"])
        _flush_prose()

        return sub_blocks if len(sub_blocks) >= 2 else [raw_block]

    def _preprocess_page_raw_blocks(
        self, raw_blocks: list[dict], p_idx: int, page_w: float
    ) -> list[dict]:
        """1. Split raw blocks mixing Page 1 front-matter with Abstract/Keywords or mixing
              math-font display equations with prose rows at the exact row boundary.
           2. Across all pages, re-attach flush-right equation numbers dropped onto the start
              of a following prose block, and coalesce vertically overlapping prose blocks
              split at inline prime/fraction boundaries.
        """
        split_blocks: list[dict] = []
        for b in raw_blocks:
            if b.get("type", 0) != 0:
                split_blocks.append(b)
                continue
            lines = b.get("lines", [])
            if p_idx == 0 and len(lines) >= 2:
                # Check if an interior line begins `Abstract.` or `Keywords:`
                split_indices: list[int] = []
                for idx, ln in enumerate(lines):
                    if idx == 0:
                        continue
                    ln_txt = "".join(str(s.get("text", "")) for s in ln.get("spans", [])).strip()
                    if _ABSTRACT_START_RE.match(ln_txt) or _KEYWORDS_START_RE.match(ln_txt):
                        split_indices.append(idx)
                if split_indices:
                    boundaries = [0] + split_indices + [len(lines)]
                    for s_i, e_i in zip(boundaries[:-1], boundaries[1:]):
                        sub_lines = lines[s_i:e_i]
                        if not sub_lines:
                            continue
                        sub_bbox = self._compute_lines_union_bbox(sub_lines)
                        split_blocks.extend(
                            self._split_mixed_math_font_display_block(
                                {"type": 0, "bbox": sub_bbox, "lines": sub_lines},
                                page_w=page_w,
                            )
                        )
                    continue
            split_blocks.extend(
                self._split_mixed_math_font_display_block(b, page_w=page_w)
            )

        # Pass 2: Attach dropped flush-right equation numbers and coalesce split prose paragraphs
        coalesced: list[dict] = []
        for b in split_blocks:
            if b.get("type", 0) != 0 or not coalesced or coalesced[-1].get("type", 0) != 0:
                coalesced.append(b)
                continue

            prev = coalesced[-1]
            prev_lines = prev.get("lines", [])
            cur_lines = b.get("lines", [])
            if not prev_lines or not cur_lines:
                coalesced.append(b)
                continue

            prev_txt_lines, _, prev_has_math_font, prev_has_sub_super = (
                self._extract_lines_and_style(prev_lines)
            )
            cur_txt_lines, _, _, _ = self._extract_lines_and_style(cur_lines)
            prev_text = " ".join(t.strip() for t in prev_txt_lines if t.strip()).strip()
            cur_text = " ".join(t.strip() for t in cur_txt_lines if t.strip()).strip()
            if not prev_text or not cur_text:
                coalesced.append(b)
                continue

            p_bbox = [float(x) for x in prev.get("bbox", [0, 0, 0, 0])]
            c_bbox = [float(x) for x in b.get("bbox", [0, 0, 0, 0])]
            prev_is_display_eq = self._looks_like_display_equation_candidate(
                prev_text,
                len(prev_txt_lines),
                prev_has_math_font,
                prev_has_sub_super,
            )
            first_cur_line = cur_txt_lines[0].strip() if cur_txt_lines else ""
            first_cur_is_eq_num = bool(_EQUATION_NUM_ONLY_RE.match(first_cur_line))

            # Case 0a: Leading flush-right equation number `(N)` attached to following prose block
            if (
                prev_is_display_eq
                and not _TRAILING_EQ_NUM_RE.search(prev_text)
                and first_cur_is_eq_num
                and len(cur_lines) >= 2
            ):
                l0_bbox = [float(x) for x in cur_lines[0].get("bbox", [0, 0, 0, 0])]
                rest_lines = cur_lines[1:]
                rest_bbox = self._compute_lines_union_bbox(rest_lines)
                if (
                    self._same_column_for_math(p_bbox, l0_bbox, page_w)
                    and l0_bbox[0] >= p_bbox[0] + max(40.0, (p_bbox[2] - p_bbox[0]) * 0.45)
                    and l0_bbox[0] <= p_bbox[2] + 95.0
                    and l0_bbox[0] > rest_bbox[0] + 40.0
                    and l0_bbox[1] <= p_bbox[3] + 16.0
                    and l0_bbox[3] >= p_bbox[1] - 4.0
                ):
                    prev["lines"] = list(prev_lines) + [cur_lines[0]]
                    prev["bbox"] = self._compute_lines_union_bbox(prev["lines"])
                    coalesced.append(
                        {
                            **b,
                            "bbox": rest_bbox,
                            "lines": rest_lines,
                        }
                    )
                    continue

            # Case 0b: Standalone flush-right equation number `(N)` block following a display equation
            if (
                prev_is_display_eq
                and not _TRAILING_EQ_NUM_RE.search(prev_text)
                and len(cur_lines) == 1
                and first_cur_is_eq_num
                and self._same_column_for_math(p_bbox, c_bbox, page_w)
                and c_bbox[0] >= p_bbox[0] + max(40.0, (p_bbox[2] - p_bbox[0]) * 0.45)
                and c_bbox[0] <= p_bbox[2] + 95.0
                and c_bbox[1] <= p_bbox[3] + 16.0
                and c_bbox[3] >= p_bbox[1] - 4.0
            ):
                prev["lines"] = list(prev_lines) + [cur_lines[0]]
                prev["bbox"] = self._compute_lines_union_bbox(prev["lines"])
                continue

            y_overlap = min(p_bbox[3], c_bbox[3]) - max(p_bbox[1], c_bbox[1])
            x_overlap = min(p_bbox[2], c_bbox[2]) - max(p_bbox[0], c_bbox[0])

            prev_prose_words = re.findall(r"[A-Za-z]{3,}", prev_text)
            prev_ends_sentence = bool(re.search(r"[.?!:;]\s*$", prev_text))

            # Case A: Prose block split at inline prime/superscript (`N` + `′′(f)` or `N` + `′′ D(f)`)
            if (
                not prev_is_display_eq
                and not first_cur_is_eq_num
                and len(prev_prose_words) >= 4
                and not prev_ends_sentence
                and y_overlap >= 3.0
                and x_overlap >= 15.0
                and re.match(r"^[′″'_^\(\)]", cur_text)
                and not re.match(r"^\(\s*\d+(?:\.\d+)*[A-Za-z]?\s*\)", cur_text)
            ):
                # Join prime/sub/superscript directly onto the last line of prev while preserving span objects
                if (
                    len(cur_txt_lines) >= 2
                    and re.match(r"^[′″']+$", first_cur_line)
                    and re.match(r"^[A-Za-z0-9(\[]", cur_txt_lines[1].strip())
                ):
                    head_lines = cur_lines[:2]
                    remaining_cur_lines = cur_lines[2:]
                else:
                    head_lines = cur_lines[:1]
                    remaining_cur_lines = cur_lines[1:]

                if prev_lines[-1].get("spans"):
                    prev_lines[-1]["spans"][-1]["text"] = str(
                        prev_lines[-1]["spans"][-1].get("text", "")
                    ).rstrip()
                    for hl in head_lines:
                        hl_spans = [dict(s) for s in hl.get("spans", []) if str(s.get("text", ""))]
                        if hl_spans:
                            hl_spans[0]["text"] = str(hl_spans[0].get("text", "")).lstrip()
                            prev_lines[-1]["spans"].extend(hl_spans)
                prev["lines"] = prev_lines + remaining_cur_lines
                prev["bbox"] = [
                    min(p_bbox[0], c_bbox[0]),
                    min(p_bbox[1], c_bbox[1]),
                    max(p_bbox[2], c_bbox[2]),
                    max(p_bbox[3], c_bbox[3]),
                ]
                continue

            # Case B: Prose block with an embedded inline fraction denominator at the end (`H = y` + `x.`)
            if (
                not prev_is_display_eq
                and not first_cur_is_eq_num
                and len(prev_prose_words) >= 4
                and not prev_ends_sentence
                and len(cur_text) <= 8
                and (
                    bbox_intersection_ratio(c_bbox, p_bbox) >= 0.45
                    or (y_overlap >= 4.0 and c_bbox[0] >= p_bbox[0] and c_bbox[2] <= p_bbox[2] + 6.0)
                )
            ):
                sep = "/" if re.search(r"=\s*[A-Za-z0-9α-ωΑ-Ω]+\s*$", prev_text) else ""
                if prev_lines[-1].get("spans"):
                    if not sep:
                        for cl in cur_lines:
                            cl_spans = [
                                dict(s) for s in cl.get("spans", []) if str(s.get("text", ""))
                            ]
                            prev_lines[-1]["spans"].extend(cl_spans)
                    else:
                        prev_lines[-1]["spans"][-1]["text"] = (
                            str(prev_lines[-1]["spans"][-1].get("text", "")).rstrip()
                            + sep
                            + cur_text
                        )
                prev["bbox"] = [
                    min(p_bbox[0], c_bbox[0]),
                    min(p_bbox[1], c_bbox[1]),
                    max(p_bbox[2], c_bbox[2]),
                    max(p_bbox[3], c_bbox[3]),
                ]
                continue

            coalesced.append(b)

        return coalesced

    def _group_fragmented_display_equations(
        self,
        raw_blocks: list[dict],
        *,
        p_idx: int,
        page_w: float,
        page_h: float,
        body_font_size: float,
        frontmatter_end_y: float,
        drawing_boxes: list[list[float]],
        extra_blockers: list[list[float]] | None = None,
    ) -> list[dict]:
        """Merge spatially adjacent raw blocks belonging to one multi-part display equation."""
        if len(raw_blocks) < 2:
            return raw_blocks

        eligible: dict[int, dict] = {}
        underbrace_labels: dict[int, list[float]] = {}
        blocker_boxes: list[list[float]] = [list(d_box) for d_box in drawing_boxes]
        if extra_blockers:
            blocker_boxes.extend(list(b) for b in extra_blockers)

        for idx, b in enumerate(raw_blocks):
            b_box = [float(x) for x in b.get("bbox", [0, 0, 0, 0])]
            if len(b_box) != 4:
                continue
            if b.get("type", 0) != 0 or b.get("_spatial_fraction_equation"):
                blocker_boxes.append(b_box)
                continue
            if b_box[3] < page_h * 0.075 or b_box[1] > page_h * 0.935:
                blocker_boxes.append(b_box)
                continue
            if p_idx == 0 and b_box[1] < frontmatter_end_y - 1.0:
                blocker_boxes.append(b_box)
                continue
            if any(bbox_intersection_ratio(b_box, d_box) >= 0.50 for d_box in drawing_boxes):
                blocker_boxes.append(b_box)
                continue

            lines = b.get("lines", [])
            if self._is_pure_math_delimiter_block(lines):
                eligible[idx] = {
                    "idx": idx,
                    "bbox": b_box,
                    "tag": "F1",
                    "has_eq_num": False,
                }
                continue

            txt_lines, avg_sz, has_math_font, has_sub_super = self._extract_lines_and_style(lines)
            full_text = " ".join(t.strip() for t in txt_lines if t.strip()).strip()
            if (
                not full_text
                or _CAPTION_RE.match(full_text)
                or _HEADING_RE.match(full_text)
                or _REFERENCE_ITEM_RE.match(full_text)
                or _EMAIL_RE.search(full_text)
                or _ABSTRACT_START_RE.match(full_text)
                or _KEYWORDS_START_RE.match(full_text)
            ):
                blocker_boxes.append(b_box)
                continue

            if _EQUATION_NUM_ONLY_RE.match(full_text):
                eligible[idx] = {
                    "idx": idx,
                    "bbox": b_box,
                    "tag": "F2",
                    "has_eq_num": True,
                }
                continue

            non_func_words = self._extract_block_non_func_alpha_words(full_text)
            is_frag = (
                len(lines) <= 4
                and len(full_text) < 160
                and not _PROSE_SENTENCE_VERB_RE.search(full_text)
                and not re.search(r"[A-Za-z]{2,}\.\s*$", full_text)
                and (
                    len(non_func_words) <= 2
                    or self._is_labeled_display_equation(
                        full_text, len(txt_lines), has_math_font, has_sub_super
                    )
                )
                and (
                    has_math_font
                    or has_sub_super
                    or bool(_STRONG_MATH_OP_RE.search(full_text))
                    or bool(_MATH_ALPHA_SYMBOL_RE.search(full_text))
                    or (
                        len(full_text) <= 10
                        and avg_sz <= body_font_size * 0.85
                        and bool(re.search(r"[0-9A-Za-z]", full_text))
                    )
                )
            )
            if is_frag:
                eligible[idx] = {
                    "idx": idx,
                    "bbox": b_box,
                    "tag": "F3",
                    "has_eq_num": bool(_TRAILING_EQ_NUM_RE.search(full_text)),
                }
            elif (
                len(txt_lines) <= 2
                and 0 < len(full_text) <= 45
                and avg_sz <= body_font_size * 0.82
                and len(re.findall(r"[A-Za-z]{2,}", full_text)) <= 4
                and not _PROSE_SENTENCE_VERB_RE.search(full_text)
                and not re.search(r"[A-Za-z]{2,}[.,;:?!]\s*$", full_text)
            ):
                underbrace_labels[idx] = b_box
            else:
                blocker_boxes.append(b_box)

        if len(eligible) < 2:
            return raw_blocks

        wide_prose = 0
        left_col_prose = 0
        right_col_prose = 0
        excluded_for_cols = [list(d_box) for d_box in drawing_boxes]
        if extra_blockers:
            excluded_for_cols.extend(list(eb) for eb in extra_blockers)
        for idx, rb in enumerate(raw_blocks):
            if idx in eligible or idx in underbrace_labels or rb.get("type", 0) != 0:
                continue
            r_box = [float(x) for x in rb.get("bbox", [0, 0, 0, 0])]
            if len(r_box) != 4 or len(rb.get("lines", [])) < 2:
                continue
            if r_box[1] < page_h * 0.08 or r_box[3] > page_h * 0.92:
                continue
            if p_idx == 0 and r_box[1] < frontmatter_end_y:
                continue
            if any(bbox_intersection_ratio(r_box, ex) >= 0.40 for ex in excluded_for_cols):
                continue
            rw = r_box[2] - r_box[0]
            if rw >= page_w * 0.56 and r_box[0] < page_w * 0.35 and r_box[2] > page_w * 0.65:
                wide_prose += 1
            elif r_box[2] <= page_w * 0.52:
                left_col_prose += 1
            elif r_box[0] >= page_w * 0.48:
                right_col_prose += 1
        is_two_column_page = left_col_prose >= 1 and right_col_prose >= 1 and wide_prose == 0
        max_eqnum_h_gap = 95.0 if is_two_column_page else max(95.0, page_w * 0.48)

        parent: dict[int, int] = {i: i for i in eligible}
        comp_has_eq_num: dict[int, bool] = {i: bool(eligible[i]["has_eq_num"]) for i in eligible}

        def _find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _can_link(idx_a: int, idx_b: int) -> bool:
            a, b = eligible[idx_a], eligible[idx_b]
            ba, bb = a["bbox"], b["bbox"]
            if is_two_column_page and not self._same_column_for_math(ba, bb, page_w):
                return False

            v_gap = max(0.0, bb[1] - ba[3], ba[1] - bb[3])
            y_ov = min(ba[3], bb[3]) - max(ba[1], bb[1])
            h_gap = max(0.0, bb[0] - ba[2], ba[0] - bb[2])
            mid_y_diff = abs((ba[1] + ba[3]) / 2.0 - (bb[1] + bb[3]) / 2.0)

            horiz_band_match = (y_ov >= 4.0 or mid_y_diff <= 10.0) and (
                h_gap <= 32.0
                or ((a["tag"] == "F2" or b["tag"] == "F2") and h_gap <= max_eqnum_h_gap)
            )
            stacked_match = v_gap <= 10.0 and h_gap <= 22.0
            if not (horiz_band_match or stacked_match):
                return False

            # Reject linking if a non-formula blocker sits vertically between ba and bb
            if ba[3] < bb[1]:
                gap_y0, gap_y1 = ba[3], bb[1]
            elif bb[3] < ba[1]:
                gap_y0, gap_y1 = bb[3], ba[1]
            else:
                gap_y0, gap_y1 = 0.0, 0.0
            if gap_y1 > gap_y0:
                pair_x0 = min(ba[0], bb[0])
                pair_x1 = max(ba[2], bb[2])
                for nb in blocker_boxes:
                    nb_x_ov = min(pair_x1, nb[2]) - max(pair_x0, nb[0])
                    nb_mid_y = (nb[1] + nb[3]) / 2.0
                    if nb_x_ov > 4.0 and gap_y0 < nb_mid_y < gap_y1:
                        return False

            # Reject linking if a non-formula blocker sits horizontally between ba and bb
            if ba[2] < bb[0]:
                gap_x0, gap_x1 = ba[2], bb[0]
            elif bb[2] < ba[0]:
                gap_x0, gap_x1 = bb[2], ba[0]
            else:
                gap_x0, gap_x1 = 0.0, 0.0
            if gap_x1 > gap_x0 + 8.0:
                pair_y0 = min(ba[1], bb[1])
                pair_y1 = max(ba[3], bb[3])
                for nb in blocker_boxes:
                    nb_y_ov = min(pair_y1, nb[3]) - max(pair_y0, nb[1])
                    nb_mid_x = (nb[0] + nb[2]) / 2.0
                    if nb_y_ov > 4.0 and gap_x0 < nb_mid_x < gap_x1:
                        return False
            return True

        eligible_indices = sorted(eligible)
        for pos, idx_a in enumerate(eligible_indices):
            for idx_b in eligible_indices[pos + 1 :]:
                ra, rb = _find(idx_a), _find(idx_b)
                if ra == rb:
                    continue
                if comp_has_eq_num[ra] and comp_has_eq_num[rb]:
                    continue
                if _can_link(idx_a, idx_b):
                    parent[rb] = ra
                    comp_has_eq_num[ra] = comp_has_eq_num[ra] or comp_has_eq_num[rb]

        components: dict[int, list[int]] = {}
        for idx in eligible_indices:
            components.setdefault(_find(idx), []).append(idx)

        # Attach small underbrace/annotation labels sitting directly below multi-part equation components
        attached_label_indices: set[int] = set()
        if underbrace_labels:
            for members in components.values():
                if len(members) < 2:
                    continue
                comp_boxes: list[list[float]] = [list(eligible[m]["bbox"]) for m in members]
                label_boxes: list[list[float]] = []
                changed = True
                while changed:
                    changed = False
                    for l_idx, l_box in underbrace_labels.items():
                        if l_idx in attached_label_indices:
                            continue
                        lx0, ly0, lx1, ly1 = l_box
                        attached = False
                        for mb in comp_boxes:
                            if is_two_column_page and not self._same_column_for_math(mb, l_box, page_w):
                                continue
                            v_gap = ly0 - mb[3]
                            x_ov = min(lx1, mb[2]) - max(lx0, mb[0])
                            if -2.0 <= v_gap <= 16.0 and x_ov > 4.0:
                                attached = True
                                break
                        if not attached:
                            for lb in label_boxes:
                                if is_two_column_page and not self._same_column_for_math(lb, l_box, page_w):
                                    continue
                                v_gap = ly0 - lb[3]
                                x_ov = min(lx1, lb[2]) - max(lx0, lb[0])
                                if -1.0 <= v_gap <= 6.0 and x_ov > 4.0:
                                    attached = True
                                    break
                        if attached:
                            members.append(l_idx)
                            label_boxes.append(list(l_box))
                            attached_label_indices.add(l_idx)
                            changed = True

        # Any remaining unattached small labels act as blockers to avoid false merging
        for l_idx, l_box in underbrace_labels.items():
            if l_idx not in attached_label_indices:
                blocker_boxes.append(l_box)

        merged_blocks_by_start: dict[int, dict] = {}
        absorbed_indices: set[int] = set()
        for members in components.values():
            if len(members) < 2:
                continue
            if not any(m in eligible and eligible[m]["tag"] == "F3" for m in members):
                continue
            member_boxes = [
                eligible[m]["bbox"] if m in eligible else underbrace_labels[m]
                for m in members
            ]
            union_bbox = [
                min(bx[0] for bx in member_boxes),
                min(bx[1] for bx in member_boxes),
                max(bx[2] for bx in member_boxes),
                max(bx[3] for bx in member_boxes),
            ]
            if union_bbox[3] - union_bbox[1] > 120.0:
                continue
            if any(bbox_intersection_ratio(nb, union_bbox) >= 0.15 for nb in blocker_boxes):
                continue

            combined_lines: list[dict] = []
            for m in members:
                combined_lines.extend(raw_blocks[m].get("lines", []))
            combined_lines.sort(
                key=lambda ln: (
                    round(float(ln["bbox"][1]), 1),
                    round(float(ln["bbox"][0]), 1),
                )
            )
            start_idx = min(members)
            merged_blocks_by_start[start_idx] = {
                "type": 0,
                "bbox": union_bbox,
                "lines": combined_lines,
                "_grouped_display_equation": True,
            }
            for m in members:
                if m != start_idx:
                    absorbed_indices.add(m)

        if not merged_blocks_by_start:
            return raw_blocks

        result: list[dict] = []
        for idx, b in enumerate(raw_blocks):
            if idx in merged_blocks_by_start:
                result.append(merged_blocks_by_start[idx])
            elif idx not in absorbed_indices:
                result.append(b)
        return result

    def _find_page1_frontmatter_boundary_y(
        self, raw_blocks: list[dict], page_h: float, body_font_size: float
    ) -> float:
        """Find the vertical Y coordinate on Page 1 where Abstract, Keywords, or Section 1 starts."""
        for b in raw_blocks:
            if b.get("type", 0) != 0:
                continue
            lines = b.get("lines", [])
            if not lines:
                continue
            text_lines, avg_sz, _, _ = self._extract_lines_and_style(lines)
            full_text = " ".join(t.strip() for t in text_lines if t.strip()).strip()
            if not full_text:
                continue
            y0 = float(b.get("bbox", [0, 0, 0, 0])[1])
            if (
                _ABSTRACT_START_RE.match(full_text)
                or _KEYWORDS_START_RE.match(full_text)
                or _INTRO_HEADING_RE.match(full_text)
                or re.match(r"^\s*1(?:\.0)?\.?\s+[A-Z]", full_text)
            ):
                return y0
        return page_h * 0.30

    def _classify_academic_block(
        self,
        text: str,
        line_count: int,
        p_idx: int,
        bbox: list[float],
        page_w: float,
        page_h: float,
        avg_font_size: float,
        body_font_size: float,
        frontmatter_end_y: float,
        has_math_font: bool,
        has_sub_super: bool,
        drawing_boxes: list[list[float]],
        in_references_section: bool,
    ) -> tuple[BlockKind, str, str | None, str | None, str, bool, bool]:
        """Classify block into (BlockKind, semantic_category, protection_reason,
        protection_rule_id, protection_confidence, is_uncertain, next_in_references_section).
        """
        stripped = text.strip()
        is_large_page1_title = (
            p_idx == 0
            and avg_font_size >= max(12.2, body_font_size + 1.8)
            and bbox[1] < page_h * 0.28
            and len(stripped) < 220
        )

        # 1. Running Header / Footer check (top 7.5% or bottom 7% of page)
        if not is_large_page1_title and len(stripped) <= 130 and line_count <= 2:
            in_top_strict = bbox[1] < page_h * 0.075 and bbox[3] < page_h * 0.095
            in_top_acm = (
                p_idx >= 1
                and line_count <= 2
                and (bbox[3] - bbox[1]) <= max(16.0, body_font_size * 1.8)
                and bbox[1] < page_h * 0.088
                and bbox[3] < page_h * 0.105
                and (
                    bool(_RUNNING_HEADER_PATTERN_RE.search(stripped))
                    or avg_font_size <= body_font_size - 0.3
                )
            )
            if (
                in_top_strict
                and (
                    p_idx >= 1
                    or _RUNNING_HEADER_PATTERN_RE.search(stripped)
                    or avg_font_size <= body_font_size - 0.4
                )
            ) or in_top_acm:
                return (
                    BlockKind.HEADER_FOOTER,
                    "running_header",
                    "自動：ランニングヘッダ・ページ番号",
                    "RULE_RUNNING_HEADER_FOOTER",
                    "high",
                    False,
                    in_references_section,
                )
            if bbox[3] > page_h * 0.935 and bbox[1] > page_h * 0.90 and not _PUBLISHING_META_RE.search(stripped):
                return (
                    BlockKind.HEADER_FOOTER,
                    "running_footer",
                    "自動：ランニングフッタ・ページ番号",
                    "RULE_RUNNING_HEADER_FOOTER",
                    "high",
                    False,
                    in_references_section,
                )

        # 2. Publishing Metadata / Copyright / DOI notice on Page 1 (or bottom footnote)
        if not in_references_section and _PUBLISHING_META_RE.search(stripped):
            if (
                (p_idx == 0 and (bbox[1] > page_h * 0.75 or bbox[3] < page_h * 0.14 or avg_font_size <= body_font_size - 1.0))
                or (avg_font_size <= body_font_size - 1.2 and bbox[1] > page_h * 0.82)
            ) and len(stripped) <= 360:
                return (
                    BlockKind.HEADER_FOOTER,
                    "publishing_metadata",
                    "自動：DOI・出版・著作権表記",
                    "RULE_PUBLISHING_METADATA",
                    "high",
                    False,
                    in_references_section,
                )

        # 3. Inside or tightly attached outside a vector drawing / table box -> classify as FIGURE
        is_small_drawing_label = (
            not _CAPTION_RE.match(stripped)
            and len(stripped) <= 32
            and line_count <= 2
            and avg_font_size <= min(body_font_size - 1.4, body_font_size * 0.86)
        )
        has_custom_ctrl_glyph = any(ord(c) < 0x20 and c not in "\t\n\r" for c in stripped)
        is_ctrl_drawing_label = (
            has_custom_ctrl_glyph
            and not _CAPTION_RE.match(stripped)
            and len(stripped) <= 32
            and line_count == 1
            and avg_font_size < body_font_size
        )
        for d_box in drawing_boxes:
            inside_drawing = bbox_intersection_ratio(bbox, d_box) >= 0.65
            near_drawing_label = False
            if (is_small_drawing_label or is_ctrl_drawing_label) and not inside_drawing:
                gap_x = max(0.0, d_box[0] - bbox[2], bbox[0] - d_box[2])
                gap_y = max(0.0, d_box[1] - bbox[3], bbox[1] - d_box[3])
                max_gap = 8.0 if is_ctrl_drawing_label else 5.0
                near_drawing_label = (gap_x == 0.0 and gap_y <= max_gap) or (
                    gap_y == 0.0 and gap_x <= max_gap
                )
            if (inside_drawing and not _CAPTION_RE.match(stripped)) or near_drawing_label:
                return (
                    BlockKind.FIGURE,
                    "figure",
                    "自動：図表内部テキスト",
                    "RULE_FIGURE_INTERNAL_TEXT",
                    "high",
                    False,
                    in_references_section,
                )

        # 4. Caption check
        if _CAPTION_RE.match(stripped):
            return (
                BlockKind.CAPTION,
                "caption",
                None,
                None,
                "high",
                False,
                in_references_section,
            )

        # 5. References section heading & multi-page continuation
        if _REFERENCE_HEADING_RE.match(stripped) and len(stripped) <= 40:
            return (
                BlockKind.HEADING,
                "reference_heading",
                "自動：参考文献見出し",
                "RULE_REFERENCES_HEADING",
                "high",
                False,
                True,
            )

        if in_references_section:
            if _POST_REFERENCE_HEADING_RE.match(stripped) and (
                avg_font_size >= body_font_size + 0.8 or len(stripped) <= 70
            ):
                in_references_section = False
            else:
                return (
                    BlockKind.REFERENCE,
                    "reference",
                    "自動：参考文献リスト",
                    "RULE_REFERENCES_ENTRY",
                    "high",
                    False,
                    True,
                )

        if _REFERENCE_ITEM_RE.match(stripped) and (
            re.search(r"\b(?:19\d\d|20\d\d)\b", stripped)
            or re.search(r"\b(?:pp\.|vol\.|IEEE|ACM|Springer|Journal|Proc\.|Trans\.)\b", stripped, re.IGNORECASE)
        ):
            return (
                BlockKind.REFERENCE,
                "reference",
                "自動：参考文献リスト",
                "RULE_REFERENCES_ENTRY",
                "high",
                False,
                in_references_section,
            )

        # 6. Page 1 Front-Matter (Title, Authors, Affiliations, Emails/ORCID) before Abstract/Section 1
        if is_large_page1_title:
            return (
                BlockKind.TITLE,
                "title",
                "自動：論文タイトル",
                "RULE_FRONTMATTER_TITLE",
                "high",
                False,
                in_references_section,
            )

        if (
            p_idx == 0
            and bbox[1] < frontmatter_end_y - 1.0
            and not _ABSTRACT_START_RE.match(stripped)
            and not _KEYWORDS_START_RE.match(stripped)
            and not _INTRO_HEADING_RE.match(stripped)
            and not _HEADING_RE.match(stripped)
        ):
            has_email_or_orcid = bool(_EMAIL_RE.search(stripped) or _ORCID_RE.search(stripped))
            has_affiliation_kw = bool(_AFFILIATION_KEYWORD_RE.search(stripped))
            if has_email_or_orcid and not has_affiliation_kw:
                return (
                    BlockKind.HEADER_FOOTER,
                    "email_or_contact",
                    "自動：メールアドレス・識別情報",
                    "RULE_FRONTMATTER_EMAIL",
                    "high",
                    False,
                    in_references_section,
                )
            if has_affiliation_kw:
                return (
                    BlockKind.HEADER_FOOTER,
                    "affiliation",
                    "自動：所属・連絡先",
                    "RULE_FRONTMATTER_AFFILIATION",
                    "high",
                    False,
                    in_references_section,
                )
            # Author name line check: capitalized personal names, commas, 'and', superscripts/(B)
            prose_verbs = re.findall(
                r"\b(?:is|are|was|were|be|have|has|propose|present|introduce|show|demonstrate|study|investigate|develop)\b",
                stripped,
                re.IGNORECASE,
            )
            has_person_name = bool(
                re.search(r"\b[A-Z][a-z]+(?:\s+[A-Z]\.?)?\s+[A-Z][a-z]+", stripped)
            )
            if has_person_name and not prose_verbs and len(stripped) <= 250 and line_count <= 4:
                return (
                    BlockKind.HEADER_FOOTER,
                    "author",
                    "自動：著者名",
                    "RULE_FRONTMATTER_AUTHOR",
                    "high",
                    False,
                    in_references_section,
                )
            # Short ambiguous front-matter line above Abstract -> protect as review_candidate
            if len(stripped) <= 200 and line_count <= 3 and not prose_verbs:
                return (
                    BlockKind.HEADER_FOOTER,
                    "affiliation",
                    "自動：フロントマター（要確認候補）",
                    "RULE_FRONTMATTER_CANDIDATE",
                    "review_candidate",
                    True,
                    in_references_section,
                )

        # Also protect standalone email/ORCID blocks anywhere on Page 1
        if p_idx == 0 and (_EMAIL_RE.search(stripped) or _ORCID_RE.search(stripped)) and len(stripped) <= 160:
            if not _AFFILIATION_KEYWORD_RE.search(stripped):
                return (
                    BlockKind.HEADER_FOOTER,
                    "email_or_contact",
                    "自動：メールアドレス・識別情報",
                    "RULE_FRONTMATTER_EMAIL",
                    "high",
                    False,
                    in_references_section,
                )

        # 7. Isolated equation check (excluding emails and prose sentences)
        cleaned_for_math_tokens = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", " ", stripped)
        math_Tokens = len(
            re.findall(
                r"[=<>≤≥≈≠±∑∏∫∂∇∞∈∉⊂⊆∪∩∀∃≡∝∼α-ωΑ-Ω\U0001d400-\U0001d7ff_^\(\)\[\]{}+*\-/|∥′″'−×÷·⋅ˆ…∗]",
                cleaned_for_math_tokens,
            )
        )
        non_func_alpha_words = self._extract_block_non_func_alpha_words(stripped)
        prose_clause_words = re.findall(
            r"\b(?:where|which|that|with|from|into|given|by|is|are|can|be|obtained|represents|denotes|follows)\b",
            stripped,
            re.IGNORECASE,
        )
        if _EQUATION_NUM_ONLY_RE.match(stripped):
            return (
                BlockKind.ISOLATED_FORMULA,
                "formula",
                "自動：独立数式・式番号",
                "RULE_ISOLATED_FORMULA",
                "high",
                False,
                in_references_section,
            )
        if (
            len(non_func_alpha_words) <= 2
            and len(prose_clause_words) < 2
            and not _EMAIL_RE.search(stripped)
            and _ISOLATED_FORMULA_LINE_RE.match(stripped)
        ):
            return (
                BlockKind.ISOLATED_FORMULA,
                "formula",
                "自動：独立数式",
                "RULE_ISOLATED_FORMULA",
                "high",
                False,
                in_references_section,
            )

        if self._is_labeled_display_equation(
            stripped, line_count, has_math_font, has_sub_super
        ):
            return (
                BlockKind.ISOLATED_FORMULA,
                "formula",
                "自動：独立数式",
                "RULE_ISOLATED_FORMULA",
                "high",
                False,
                in_references_section,
            )

        # High symbol density check for multi-part display equations (e.g. fractions, integrals, matrices)
        has_math_ctrl = any(ord(c) < 0x20 and c not in "\t\n\r" for c in stripped)
        has_strong_math_cue = (
            has_math_font
            or has_math_ctrl
            or has_sub_super
            or bool(_STRONG_MATH_OP_RE.search(cleaned_for_math_tokens))
            or bool(_MATH_ALPHA_SYMBOL_RE.search(stripped))
            or bool(_TRAILING_EQ_NUM_RE.search(stripped))
        )
        if (
            len(non_func_alpha_words) <= 2
            and len(prose_clause_words) < 2
            and not _EMAIL_RE.search(stripped)
            and has_strong_math_cue
            and (math_Tokens >= max(3, int(len(stripped) * 0.22)) or has_math_font or has_math_ctrl)
            and len(stripped) < 180
        ):
            return (
                BlockKind.ISOLATED_FORMULA,
                "formula",
                "自動：独立数式",
                "RULE_ISOLATED_FORMULA",
                "high",
                False,
                in_references_section,
            )

        # 8. Abstract / Keywords / Acknowledgements / Section Heading / Body Paragraph
        if _ABSTRACT_START_RE.match(stripped) and len(stripped) > 12:
            is_uncertain = has_math_font or (has_sub_super and math_Tokens >= 6)
            return (
                BlockKind.PARAGRAPH,
                "abstract",
                None,
                None,
                "high",
                is_uncertain,
                in_references_section,
            )
        if _KEYWORDS_START_RE.match(stripped):
            return (
                BlockKind.PARAGRAPH,
                "keywords",
                None,
                None,
                "high",
                False,
                in_references_section,
            )
        if _ACK_START_RE.match(stripped) and len(stripped) > 20:
            return (
                BlockKind.PARAGRAPH,
                "acknowledgements",
                None,
                None,
                "high",
                False,
                in_references_section,
            )

        if _HEADING_RE.match(stripped) or (
            avg_font_size >= max(11.5, body_font_size + 1.5) and len(stripped) < 110
        ):
            return (
                BlockKind.HEADING,
                "section_heading",
                None,
                None,
                "high",
                False,
                in_references_section,
            )

        is_uncertain = has_math_font or (has_sub_super and math_Tokens >= 6)
        return (
            BlockKind.PARAGRAPH,
            "body",
            None,
            None,
            "high",
            is_uncertain,
            in_references_section,
        )

    @staticmethod
    def _manual_region_suppressed_by_split_formula(
        *,
        part_role: BlockSplitRole | None,
        part_bbox: list[float],
        reg: ProtectionRegion,
        sibling_formula_bbox: list[float] | None,
    ) -> bool:
        """Avoid letting a formula-targeted manual ProtectionRegion re-protect split prose."""
        if (
            part_role not in ("top", "bottom")
            or sibling_formula_bbox is None
            or reg.mode
            not in (
                ProtectionMode.DO_NOT_TRANSLATE,
                ProtectionMode.PROTECT_AS_FORMULA,
                ProtectionMode.PROTECT_AS_FIGURE,
            )
        ):
            return False
        formula_cov = bbox_intersection_ratio(sibling_formula_bbox, reg.bbox)
        if formula_cov < 0.50:
            return False
        return bbox_intersection_ratio(part_bbox, reg.bbox) < 0.85

    def _apply_protection_and_masking(
        self,
        block: Block,
        page_manual_regions: list[ProtectionRegion],
        cfg: TranslationJobConfig,
        sibling_formula_bbox: list[float] | None = None,
        line_break_edits: list[LineBreakHyphenEdit] | None = None,
        standalone_candidates: list[UnmaskedMathVariableCandidate] | None = None,
    ) -> None:
        prev_unmasked_candidates = list(block.unmasked_math_variables)
        block.llm_input_text = None
        block.unmasked_math_variables = []
        # -1. Split formula child blocks stay strictly protected regardless of force_translate or TRANSLATE_AS_BODY
        if block.split_role == "formula":
            block.kind = BlockKind.ISOLATED_FORMULA
            block.semantic_category = "formula"
            block.status = BlockStatus.PROTECTED_SKIP
            block.protection_source = "manual"
            block.protection_reason = "手動分割：独立数式として原文保護"
            block.protection_rule_id = "RULE_MANUAL_DRAG_SPLIT_FORMULA"
            block.protection_confidence = "high"
            block.masked_source_text = block.source_text
            block.translation_provenance = "protected_skip"
            block.user_protection_override = None
            return

        # 0. Explicit block-level user override (`force_translate` or `force_protect`) takes top precedence
        if block.user_protection_override == "force_protect":
            block.status = BlockStatus.PROTECTED_SKIP
            block.protection_source = "manual"
            block.protection_reason = "手動指定：非翻訳保護（ブロック指定）"
            block.masked_source_text = block.source_text
            block.translation_provenance = "protected_skip"
            return

        manual_override_translate = block.user_protection_override == "force_translate"
        if manual_override_translate:
            block.protection_source = "manual"
            block.protection_reason = "手動解除：翻訳対象に変更"

        # 1. Check if a manual protection region rectangle overrides this block (Stage 6)
        if not manual_override_translate:
            for reg in page_manual_regions:
                if self._manual_region_suppressed_by_split_formula(
                    part_role=block.split_role,
                    part_bbox=block.bbox,
                    reg=reg,
                    sibling_formula_bbox=sibling_formula_bbox,
                ):
                    continue
                overlap = bbox_intersection_ratio(block.bbox, reg.bbox)
                iou = bbox_iou(block.bbox, reg.bbox)
                if overlap >= 0.35 or iou >= 0.25:
                    if reg.mode == ProtectionMode.DO_NOT_TRANSLATE:
                        block.status = BlockStatus.PROTECTED_SKIP
                        block.protection_source = "manual"
                        block.protection_reason = f"手動：非翻訳矩形 ({reg.note or '指定領域'})"
                        block.masked_source_text = block.source_text
                        block.translation_provenance = "protected_skip"
                        return
                    if reg.mode == ProtectionMode.PROTECT_AS_FORMULA:
                        block.kind = BlockKind.ISOLATED_FORMULA
                        block.semantic_category = "formula"
                        block.status = BlockStatus.PROTECTED_SKIP
                        block.protection_source = "manual"
                        block.protection_reason = "手動：数式として保護"
                        block.masked_source_text = block.source_text
                        block.translation_provenance = "protected_skip"
                        return
                    if reg.mode == ProtectionMode.PROTECT_AS_FIGURE:
                        block.kind = BlockKind.FIGURE
                        block.semantic_category = "figure"
                        block.status = BlockStatus.PROTECTED_SKIP
                        block.protection_source = "manual"
                        block.protection_reason = "手動：図表として保護"
                        block.masked_source_text = block.source_text
                        block.translation_provenance = "protected_skip"
                        return
                    if reg.mode == ProtectionMode.TRANSLATE_AS_BODY:
                        block.kind = BlockKind.PARAGRAPH
                        block.status = BlockStatus.PENDING
                        block.protection_source = "manual"
                        block.protection_reason = "手動：本文として翻訳"
                        manual_override_translate = True
                        break

        # 2. Automatic non-translation rules based on kind, semantic_category & config (Section 3, 4, 7, 13.C)
        if not manual_override_translate:
            auto_protected_categories = {
                "title",
                "author",
                "affiliation",
                "email_or_contact",
                "publishing_metadata",
                "running_header",
                "running_footer",
            }
            if block.semantic_category in auto_protected_categories or block.kind in (
                BlockKind.TITLE,
                BlockKind.ISOLATED_FORMULA,
                BlockKind.HEADER_FOOTER,
            ):
                block.status = BlockStatus.PROTECTED_SKIP
                block.protection_source = "auto"
                if not block.protection_reason:
                    block.protection_reason = (
                        "自動：論文タイトル"
                        if block.kind == BlockKind.TITLE
                        else (
                            "自動：独立数式"
                            if block.kind == BlockKind.ISOLATED_FORMULA
                            else "自動：ヘッダ・フッタ・メタ情報"
                        )
                    )
                block.masked_source_text = block.source_text
                block.translation_provenance = "protected_skip"
                return
            if block.kind == BlockKind.FIGURE and not cfg.translate_figures:
                block.status = BlockStatus.PROTECTED_SKIP
                block.protection_source = "auto"
                if not block.protection_reason:
                    block.protection_reason = "自動：図表要素"
                block.masked_source_text = block.source_text
                block.translation_provenance = "protected_skip"
                return
            if block.kind == BlockKind.TABLE and not cfg.translate_tables:
                block.status = BlockStatus.PROTECTED_SKIP
                block.protection_source = "auto"
                if not block.protection_reason:
                    block.protection_reason = "自動：表要素"
                block.masked_source_text = block.source_text
                block.translation_provenance = "protected_skip"
                return
            if (
                block.kind == BlockKind.REFERENCE
                or block.semantic_category in ("reference_heading", "reference")
            ) and not cfg.translate_references:
                block.status = BlockStatus.PROTECTED_SKIP
                block.protection_source = "auto"
                if not block.protection_reason:
                    block.protection_reason = (
                        "自動：参考文献見出し"
                        if block.semantic_category == "reference_heading"
                        else "自動：参考文献リスト"
                    )
                block.masked_source_text = block.source_text
                block.translation_provenance = "protected_skip"
                return
            if block.kind == BlockKind.CAPTION and not cfg.translate_captions:
                block.status = BlockStatus.PROTECTED_SKIP
                block.protection_source = "auto"
                block.protection_reason = "自動：キャプション（非翻訳設定）"
                block.masked_source_text = block.source_text
                block.translation_provenance = "protected_skip"
                return

        # 3. Stage 7: Inline formula, symbol, URL/DOI, and equation-ref masking (`{v1}`, `{v2}`, ...)
        masked, items, orig_to_masked = mask_inline_protected_elements_with_mapping(
            block.source_text,
            inline_math_spans=block.inline_math_spans,
            include_standalone_vars=cfg.protect_isolated_math_vars,
        )
        block.masked_source_text = masked
        block.protected_items = items
        cand_source = (
            standalone_candidates
            if standalone_candidates is not None
            else prev_unmasked_candidates
        )
        block.unmasked_math_variables = collect_unmasked_math_candidates(
            block.source_text, orig_to_masked, cand_source
        )
        if cfg.normalize_line_break_hyphens and line_break_edits:
            block.llm_input_text = project_line_break_edits_to_masked(
                block.source_text,
                masked,
                orig_to_masked,
                line_break_edits,
            )
        else:
            block.llm_input_text = None
        block.status = BlockStatus.PENDING
        if not manual_override_translate:
            block.protection_source = "none"
            block.protection_reason = None

    def _assign_reading_order(self, blocks: list[Block], page_w: float) -> list[Block]:
        """Stage 5: Determine reading order supporting 1-column and 2-column layouts."""
        if not blocks:
            return []

        mid_x = page_w / 2.0
        spanning_top: list[Block] = []
        left_col: list[Block] = []
        right_col: list[Block] = []
        spanning_bottom: list[Block] = []

        # Check if page actually has two-column text blocks
        narrow_left = sum(
            1
            for b in blocks
            if b.kind in (BlockKind.PARAGRAPH, BlockKind.HEADING)
            and b.bbox[2] <= mid_x + 15.0
            and (b.bbox[2] - b.bbox[0]) < page_w * 0.48
        )
        narrow_right = sum(
            1
            for b in blocks
            if b.kind in (BlockKind.PARAGRAPH, BlockKind.HEADING)
            and b.bbox[0] >= mid_x - 15.0
            and (b.bbox[2] - b.bbox[0]) < page_w * 0.48
        )
        is_two_column = narrow_left >= 1 and narrow_right >= 1

        if not is_two_column:
            ordered = sorted(blocks, key=lambda b: (round(b.bbox[1], 1), round(b.bbox[0], 1)))
            for idx, blk in enumerate(ordered):
                blk.reading_order = idx
                blk.column_index = 0
            return ordered

        for b in blocks:
            w = b.bbox[2] - b.bbox[0]
            if w >= page_w * 0.55 or (b.bbox[0] < mid_x - 20.0 and b.bbox[2] > mid_x + 20.0):
                b.column_index = 0
                if b.bbox[1] < 220.0:
                    spanning_top.append(b)
                else:
                    spanning_bottom.append(b)
            elif (b.bbox[0] + b.bbox[2]) / 2.0 <= mid_x:
                b.column_index = 1
                left_col.append(b)
            else:
                b.column_index = 2
                right_col.append(b)

        key_fn = lambda b: (round(b.bbox[1], 1), round(b.bbox[0], 1))
        ordered = (
            sorted(spanning_top, key=key_fn)
            + sorted(left_col, key=key_fn)
            + sorted(right_col, key=key_fn)
            + sorted(spanning_bottom, key=key_fn)
        )
        for idx, blk in enumerate(ordered):
            blk.reading_order = idx
        return ordered

    # ------------------------------------------------------------------
    # Stages 10 & 12: Japanese Typesetting & PDF Export
    # ------------------------------------------------------------------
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
        progress_callback: Callable[[str, int, int, int], None] | None = None,
    ) -> tuple[list[Block], list[ValidationIssue]]:
        issues: list[ValidationIssue] = []

        # Verify original PDF hash before starting
        if not verify_original_unchanged(document.safe_storage_path, document.sha256_hash):
            raise RuntimeError("CRITICAL: Original PDF SHA-256 mismatch detected before typesetting!")

        # If roundtrip preservation mode (Phase 1 non-translation roundtrip test):
        if job_config.only_roundtrip_preservation:
            if mono_output_path:
                self._export_roundtrip_preserving_pdf(
                    Path(document.safe_storage_path), mono_output_path, page_indices
                )
            if dual_output_path:
                self._export_dual_bilingual_pdf(
                    Path(document.safe_storage_path),
                    mono_output_path or Path(document.safe_storage_path),
                    dual_output_path,
                    page_indices,
                )
            if not verify_original_unchanged(document.safe_storage_path, document.sha256_hash):
                raise RuntimeError("CRITICAL: Original PDF SHA-256 changed after roundtrip export!")
            return blocks, issues

        font_path = self.config.font_serif_path or self.config.font_sans_path
        if font_path and font_path.exists():
            ja_font_tag = "F_JA"
            ja_font_obj = pymupdf.Font(fontfile=str(font_path))
        else:
            ja_font_tag = "japan-s"
            ja_font_obj = pymupdf.Font("japan-s")

        math_font_path = getattr(self.config, "font_math_path", None)
        if math_font_path and Path(math_font_path).exists():
            math_font_tag: str | None = "F_MATH"
            math_font_obj: pymupdf.Font | None = pymupdf.Font(fontfile=str(math_font_path))
        else:
            math_font_tag = None
            math_font_obj = None

        def _is_same_font_file(p1: Path | str | None, p2: Path | str | None) -> bool:
            if not p1 or not p2:
                return False
            path1, path2 = Path(p1), Path(p2)
            try:
                if path1.resolve() == path2.resolve():
                    return True
                return path1.is_file() and path2.is_file() and path1.samefile(path2)
            except OSError:
                return False

        symbol_font_path = getattr(self.config, "font_symbol_path", None)
        symbol_font_tag: str | None = None
        symbol_font_obj: pymupdf.Font | None = None
        if (
            symbol_font_path
            and Path(symbol_font_path).is_file()
            and not _is_same_font_file(symbol_font_path, font_path)
            and not _is_same_font_file(symbol_font_path, math_font_path)
        ):
            symbol_font_tag = "F_SYM"
            symbol_font_obj = pymupdf.Font(fontfile=str(symbol_font_path))
        else:
            symbol_font_path = None

        blocks_by_page: dict[int, list[Block]] = {}
        for b in blocks:
            blocks_by_page.setdefault(b.page_index, []).append(b)

        manual_by_page: dict[int, list[ProtectionRegion]] = {}
        for r in manual_regions or []:
            manual_by_page.setdefault(r.page_index, []).append(r)

        src_doc = pymupdf.open(document.safe_storage_path)
        out_doc = pymupdf.open()

        try:
            out_doc.insert_pdf(src_doc)
            orig_tounicode_xrefs = _collect_document_tounicode_xrefs(out_doc)
            target_set = sorted(i for i in set(page_indices) if 0 <= i < len(out_doc))

            for seq_t_idx, p_idx in enumerate(target_set):
                mpage = out_doc[p_idx]
                raw_page_blocks = blocks_by_page.get(p_idx, [])
                # Sort deterministically by geometry/id so protection decisions and rendering
                # never depend on the caller's input list ordering.
                page_blocks = sorted(
                    raw_page_blocks,
                    key=lambda b: (
                        round(float(b.bbox[1]), 3),
                        round(float(b.bbox[0]), 3),
                        round(float(b.bbox[3]), 3),
                        round(float(b.bbox[2]), 3),
                        b.id,
                    ),
                )
                page_manual = manual_by_page.get(p_idx, [])

                # Pre-check 0: Detect translatable block collisions whose bounding boxes deeply overlap
                # (e.g. when PyMuPDF split a single paragraph mid-line across an inline math stack
                # or stacked fraction like 1/10, or a small label overlaps a paragraph).
                # - Split sibling blocks (`split_role` on both fragments of the same paragraph)
                #   are excluded from one-sided keep and fall back on BOTH sides so we never
                #   create a mixed Japanese/English paragraph.
                # - Non-sibling overlaps resolve deterministically (larger area, then char count,
                #   then geometry/id): the smaller loser falls back to original and remains in
                #   `protected_boxes`, while the winner trims its render bbox in the y-direction to
                #   exclude the band overlapping the loser and re-fits; if it does not fit, both fall back.
                candidate_trans_blocks = [
                    b
                    for b in page_blocks
                    if b.status in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED)
                    and b.effective_translation
                ]
                pre_typeset_state_by_id: dict[
                    str, tuple[BlockStatus, str, list[str], float | None]
                ] = {
                    b.id: (
                        b.status,
                        b.translation_provenance,
                        list(b.warnings),
                        b.fitted_font_size_pt,
                    )
                    for b in candidate_trans_blocks
                }
                colliding_block_ids: dict[str, set[str]] = {}
                sibling_colliding_ids: dict[str, set[str]] = {}
                merge_candidate_ids: dict[str, set[str]] = {}
                for i_b, b1 in enumerate(candidate_trans_blocks):
                    for b2 in candidate_trans_blocks[i_b + 1 :]:
                        x_ov = min(float(b1.bbox[2]), float(b2.bbox[2])) - max(
                            float(b1.bbox[0]), float(b2.bbox[0])
                        )
                        y_ov = min(float(b1.bbox[3]), float(b2.bbox[3])) - max(
                            float(b1.bbox[1]), float(b2.bbox[1])
                        )
                        if x_ov > _MERGE_X_OVERLAP_MIN_PT and y_ov >= _MERGE_Y_OVERLAP_MIN_PT:
                            ir1 = bbox_intersection_ratio(b1.bbox, b2.bbox)
                            ir2 = bbox_intersection_ratio(b2.bbox, b1.bbox)
                            iou_val = bbox_iou(b1.bbox, b2.bbox)
                            is_sib = _are_split_siblings(b1, b2)
                            if (
                                max(ir1, ir2) >= _STRICT_OVERLAP_INTERSECTION_RATIO_MIN
                                or iou_val >= _STRICT_OVERLAP_IOU_MIN
                            ):
                                if is_sib:
                                    sibling_colliding_ids.setdefault(b1.id, set()).add(b2.id)
                                    sibling_colliding_ids.setdefault(b2.id, set()).add(b1.id)
                                else:
                                    colliding_block_ids.setdefault(b1.id, set()).add(b2.id)
                                    colliding_block_ids.setdefault(b2.id, set()).add(b1.id)
                            if not is_sib and (
                                max(ir1, ir2) >= _MERGE_INTERSECTION_RATIO_MIN
                                or iou_val >= _MERGE_IOU_MIN
                            ):
                                merge_candidate_ids.setdefault(b1.id, set()).add(b2.id)
                                merge_candidate_ids.setdefault(b2.id, set()).add(b1.id)

                both_fallback_ids: set[str] = set(sibling_colliding_ids.keys())
                precheck0_sibling_fallback_info: dict[str, str] = {}
                for b_sib in candidate_trans_blocks:
                    if b_sib.id not in both_fallback_ids:
                        continue
                    peer_ids = sorted(
                        sibling_colliding_ids[b_sib.id] | colliding_block_ids.get(b_sib.id, set())
                    )
                    b_sib.status = BlockStatus.FALLBACK_ORIGINAL
                    b_sib.translation_provenance = "fallback_original"
                    if "TRANSLATED_BLOCK_OVERLAP_FALLBACK" not in b_sib.warnings:
                        b_sib.warnings.append("TRANSLATED_BLOCK_OVERLAP_FALLBACK")
                    sib_iss_id = f"iss-{uuid.uuid4().hex[:10]}"
                    precheck0_sibling_fallback_info[b_sib.id] = sib_iss_id
                    issues.append(
                        ValidationIssue(
                            id=sib_iss_id,
                            job_id=job_id,
                            document_id=document.id,
                            page_index=p_idx,
                            block_id=b_sib.id,
                            bbox=b_sib.bbox,
                            code="TRANSLATED_BLOCK_OVERLAP_FALLBACK",
                            severity=IssueSeverity.WARNING,
                            message=(
                                f"分割された兄弟ブロック（{peer_ids}）と矩形が大きく重複しているため、"
                                "日英混在や分割数式の崩れを防ぎ両方とも原文要素を保持しました。"
                            ),
                            details={"colliding_block_ids": peer_ids},
                            fallback_applied=True,
                        )
                    )

                src_page = src_doc[p_idx]

                def _evaluate_intrinsic_block(
                    blk_obj: Block,
                ) -> tuple[
                    _IntrinsicBlockEval | None,
                    tuple[str, str, dict[str, Any]] | None,
                ]:
                    effective_txt = blk_obj.effective_translation
                    if not effective_txt:
                        return None, None

                    restored_text = unmask_inline_protected_elements(
                        effective_txt, blk_obj.protected_items
                    )

                    unresolved_phs = _find_unresolved_placeholders(
                        restored_text, blk_obj.source_text
                    )
                    if unresolved_phs:
                        return None, (
                            "UNRESOLVED_PLACEHOLDER_FALLBACK",
                            (
                                f"未解決の保護プレースホルダー（{unresolved_phs}）が残存しているため、"
                                "不完全な出力を避けて原文要素を保持しました。"
                            ),
                            {"unresolved_placeholders": unresolved_phs},
                        )

                    raw_clip_lines: list[dict] = []
                    try:
                        clip_dict = src_page.get_text("dict", clip=pymupdf.Rect(blk_obj.bbox))
                        for b_item in clip_dict.get("blocks", []):
                            if b_item.get("type", 0) != 0:
                                continue
                            for ln in b_item.get("lines", []):
                                lb = ln.get("bbox")
                                if isinstance(lb, (list, tuple)) and len(lb) == 4:
                                    mid_y = (float(lb[1]) + float(lb[3])) * 0.5
                                    if (
                                        mid_y < float(blk_obj.bbox[1]) - 0.5
                                        or mid_y > float(blk_obj.bbox[3]) + 0.5
                                    ):
                                        continue
                                raw_clip_lines.append(ln)
                    except Exception:
                        raw_clip_lines = []

                    preserved_tex_ctrls: set[str] = set()
                    if any(_is_disallowed_control_codepoint(ord(c)) for c in restored_text):
                        for ln in raw_clip_lines:
                            for sp in ln.get("spans", []):
                                font_name = str(sp.get("font", ""))
                                if not _is_tex_math_ctrl_preserved_font(font_name):
                                    continue
                                norm_sp = _normalize_extracted_span_text(
                                    str(sp.get("text", "")),
                                    font_name,
                                )
                                for ch in norm_sp:
                                    if _is_disallowed_control_codepoint(ord(ch)):
                                        preserved_tex_ctrls.add(ch)

                    restored_text, dropped_ctrl_records = _sanitize_minority_control_chars(
                        restored_text,
                        preserved_chars=preserved_tex_ctrls,
                    )

                    missing_glyphs = _find_unrenderable_chars(
                        restored_text,
                        ja_font_tag,
                        ja_font_obj,
                        math_font_tag,
                        math_font_obj,
                        symbol_font_tag,
                        symbol_font_obj,
                    )
                    if missing_glyphs:
                        return None, (
                            "UNRENDERABLE_GLYPH_FALLBACK",
                            (
                                f"利用可能なフォントにグリフが存在しない文字（{missing_glyphs}）が含まれるため、"
                                "文字欠け（.notdef）を防ぎ原文要素を保持しました。"
                            ),
                            {"missing_glyphs": missing_glyphs},
                        )

                    render_ready_text = normalize_for_pdf_rendering(restored_text)
                    source_ref_font_size = (
                        _estimate_non_subscript_mode_font_size(raw_clip_lines)
                        if raw_clip_lines
                        else None
                    )

                    if not blk_obj.inline_math_spans and raw_clip_lines:
                        try:
                            blk_obj.inline_math_spans = extract_inline_math_spans(
                                _merge_horizontal_visual_lines(raw_clip_lines),
                                src_page.get_drawings(),
                            )
                        except Exception:
                            pass

                    if blk_obj.status == BlockStatus.MANUALLY_EDITED:
                        all_prot_texts = [
                            normalize_for_pdf_rendering(it.original_text)
                            for it in blk_obj.protected_items
                        ]
                        kept_orig_texts = [
                            normalize_for_pdf_rendering(it.original_text)
                            for it in blk_obj.protected_items
                            if it.placeholder in effective_txt
                        ]
                        stripped_manual = normalize_for_pdf_rendering(
                            re.sub(r"\{v\d+\}", " ", effective_txt)
                        )
                        active_math_spans = [
                            ms
                            for ms in blk_obj.inline_math_spans
                            if ms.role != "standalone_var"
                            and ms.context_text in render_ready_text
                            and (
                                (
                                    any(ms.context_text in orig_t for orig_t in kept_orig_texts)
                                    and ms.context_text not in stripped_manual
                                )
                                or (
                                    not any(ms.context_text in orig_t for orig_t in all_prot_texts)
                                    and ms.context_text in stripped_manual
                                )
                            )
                        ]
                    else:
                        active_math_spans = [
                            ms
                            for ms in blk_obj.inline_math_spans
                            if ms.role != "standalone_var"
                            and ms.context_text in render_ready_text
                        ]

                    ambiguous_ctxs = sorted(
                        {
                            ms.context_text
                            for ms in active_math_spans
                            if ms.ambiguous and ms.context_text in render_ready_text
                        }
                    )
                    if ambiguous_ctxs:
                        if blk_obj.status == BlockStatus.MANUALLY_EDITED:
                            amb_set = set(ambiguous_ctxs)
                            active_math_spans = [
                                ms for ms in active_math_spans if ms.context_text not in amb_set
                            ]
                        else:
                            return None, (
                                "AMBIGUOUS_INLINE_MATH_FALLBACK",
                                (
                                    f"同一ブロック内で上付き・下付き・通常表記が競合する数式表現（{ambiguous_ctxs}）があり、"
                                    "意味を損なわず安全に組版できないため原文要素を保持しました。"
                                ),
                                {"ambiguous_contexts": ambiguous_ctxs},
                            )

                    unrep_ctxs = sorted(
                        {
                            ms.context_text
                            for ms in active_math_spans
                            if ms.unrepresentable_reason and ms.context_text in render_ready_text
                        }
                    )
                    if unrep_ctxs:
                        if blk_obj.status == BlockStatus.MANUALLY_EDITED:
                            unrep_set = set(unrep_ctxs)
                            active_math_spans = [
                                ms for ms in active_math_spans if ms.context_text not in unrep_set
                            ]
                        else:
                            return None, (
                                "UNREPRESENTABLE_DEEP_NESTED_MATH_FALLBACK",
                                (
                                    f"安全に表現できない多重ネスト添字（{unrep_ctxs}）を含むため、"
                                    "階層構造を潰さず原文要素を保持しました（要手動確認）。"
                                ),
                                {"unrepresentable_contexts": unrep_ctxs},
                            )

                    effective_min_font = resolve_effective_min_font_size(
                        job_config.min_font_size_pt,
                        source_ref_font_size,
                    )
                    fit_initial_font = min(
                        source_ref_font_size
                        if source_ref_font_size is not None
                        else blk_obj.font_size_pt,
                        11.0,
                    )
                    return (
                        _IntrinsicBlockEval(
                            render_ready_text=render_ready_text,
                            dropped_ctrl_records=dropped_ctrl_records,
                            source_ref_font_size=source_ref_font_size,
                            active_math_spans=active_math_spans,
                            effective_min_font=effective_min_font,
                            fit_initial_font=fit_initial_font,
                        ),
                        None,
                    )

                block_by_id_page = {b.id: b for b in candidate_trans_blocks}
                intrinsic_cache: dict[
                    str,
                    tuple[
                        _IntrinsicBlockEval | None,
                        tuple[str, str, dict[str, Any]] | None,
                    ],
                ] = {}

                precheck0_protected_entries: list[_ProtectedBoxEntry] = [
                    _ProtectedBoxEntry(
                        bbox=b.bbox,
                        origin=_classify_block_protected_origin(b),
                    )
                    for b in page_blocks
                    if b.status in (BlockStatus.PROTECTED_SKIP, BlockStatus.FALLBACK_ORIGINAL)
                    or b.kind in (BlockKind.ISOLATED_FORMULA, BlockKind.FIGURE, BlockKind.TABLE)
                ]
                for reg in page_manual:
                    if reg.mode in (
                        ProtectionMode.DO_NOT_TRANSLATE,
                        ProtectionMode.PROTECT_AS_FORMULA,
                        ProtectionMode.PROTECT_AS_FIGURE,
                    ):
                        precheck0_protected_entries.append(
                            _ProtectedBoxEntry(bbox=reg.bbox, origin="manual")
                        )

                def _try_plan_merged_component(
                    comp_ids: Sequence[str],
                ) -> _MergedComponentPlan | None:
                    if len(comp_ids) < 2:
                        return None
                    ordered_blocks = sorted(
                        (block_by_id_page[cid] for cid in comp_ids),
                        key=lambda b: (
                            round(float(b.bbox[1]), 3),
                            round(float(b.bbox[3]), 3),
                            round(float(b.bbox[0]), 3),
                            round(float(b.bbox[2]), 3),
                            b.id,
                        ),
                    )
                    comp_id_set = {b.id for b in ordered_blocks}
                    union_bbox = _union_bboxes([b.bbox for b in ordered_blocks])
                    ux0, uy0, ux1, uy1 = union_bbox
                    if ux1 <= ux0 or uy1 <= uy0:
                        return None

                    # Do not merge across unrelated outside translatable blocks on the page
                    for b_out in candidate_trans_blocks:
                        if b_out.id in comp_id_set or b_out.id in both_fallback_ids:
                            continue
                        ox0, oy0, ox1, oy1 = (
                            float(b_out.bbox[0]),
                            float(b_out.bbox[1]),
                            float(b_out.bbox[2]),
                            float(b_out.bbox[3]),
                        )
                        x_ov_out = min(ux1, ox1) - max(ux0, ox0)
                        y_ov_out = min(uy1, oy1) - max(uy0, oy0)
                        if x_ov_out > _MERGE_X_OVERLAP_MIN_PT and y_ov_out >= _MERGE_Y_OVERLAP_MIN_PT:
                            if (
                                max(
                                    bbox_intersection_ratio(b_out.bbox, union_bbox),
                                    bbox_intersection_ratio(union_bbox, b_out.bbox),
                                )
                                >= _MERGE_INTERSECTION_RATIO_MIN
                                or bbox_iou(b_out.bbox, union_bbox) >= _MERGE_IOU_MIN
                            ):
                                return None

                    if _union_has_blocking_protected_overlap(
                        union_bbox, precheck0_protected_entries
                    ):
                        return None
                    if _merged_union_has_exposed_spans(
                        src_page,
                        ordered_blocks,
                        union_bbox,
                        [pe.bbox for pe in precheck0_protected_entries],
                    ):
                        return None

                    evals_by_id: dict[str, _IntrinsicBlockEval] = {}
                    dropped_ctrl_by_id: dict[str, list[dict[str, str]]] = {}
                    for blk_m in ordered_blocks:
                        if blk_m.id not in intrinsic_cache:
                            intrinsic_cache[blk_m.id] = _evaluate_intrinsic_block(blk_m)
                        blk_eval, blk_err = intrinsic_cache[blk_m.id]
                        if blk_eval is None or blk_err is not None:
                            return None
                        evals_by_id[blk_m.id] = blk_eval
                        if blk_eval.dropped_ctrl_records:
                            dropped_ctrl_by_id[blk_m.id] = blk_eval.dropped_ctrl_records

                    kept_blocks, excluded_dup_ids = _filter_contained_source_fragments(
                        ordered_blocks
                    )
                    merged_parts = [
                        evals_by_id[b.id].render_ready_text.strip()
                        for b in kept_blocks
                        if evals_by_id[b.id].render_ready_text.strip()
                    ]
                    if not merged_parts:
                        return None
                    merged_text = " ".join(merged_parts)
                    merged_source_text = " ".join(
                        b.source_text.strip()
                        for b in ordered_blocks
                        if b.source_text and b.source_text.strip()
                    )

                    # Merge inline math spans across kept fragments; abort on conflicting structures
                    merged_math_spans: list[InlineMathSpan] = []
                    math_sig_by_ctx: dict[str, tuple[Any, ...]] = {}
                    for kb in kept_blocks:
                        for ms in evals_by_id[kb.id].active_math_spans:
                            sig = (
                                ms.target_text,
                                ms.role,
                                ms.overbar,
                                tuple((sr.text, sr.role, sr.level) for sr in ms.sub_runs),
                            )
                            prev_sig = math_sig_by_ctx.get(ms.context_text)
                            if prev_sig is not None:
                                if prev_sig != sig:
                                    return None
                                continue
                            math_sig_by_ctx[ms.context_text] = sig
                            merged_math_spans.append(ms)

                    src_refs = [
                        evals_by_id[b.id].source_ref_font_size
                        for b in kept_blocks
                        if evals_by_id[b.id].source_ref_font_size is not None
                    ]
                    merged_source_ref = max(src_refs) if src_refs else None
                    merged_effective_min = max(
                        max(evals_by_id[b.id].effective_min_font for b in kept_blocks),
                        _MERGE_MIN_FONT_FLOOR_PT,
                    )
                    merged_initial_font = min(
                        merged_source_ref
                        if merged_source_ref is not None
                        else max(b.font_size_pt for b in kept_blocks),
                        11.0,
                    )
                    fb_em = 1.20 if ordered_blocks[0].split_role == "bottom" else 0.95
                    vs_em = 0.15 if ordered_blocks[-1].split_role == "top" else 0.45

                    fitted_sz, wrapped_lines, fits = fit_japanese_text_in_bbox(
                        text=merged_text,
                        bbox=union_bbox,
                        initial_font_size=merged_initial_font,
                        min_font_size=max(job_config.min_font_size_pt, _MERGE_MIN_FONT_FLOOR_PT),
                        ja_font=ja_font_obj,
                        math_font=math_font_obj,
                        inline_math_spans=merged_math_spans,
                        first_baseline_em=fb_em,
                        vertical_slack_em=vs_em,
                        symbol_font=symbol_font_obj,
                        source_font_size=merged_source_ref,
                    )
                    if not fits or fitted_sz + 1e-6 < merged_effective_min:
                        return None
                    if any(
                        _has_broken_nested_math(kb, merged_text, wrapped_lines)
                        for kb in kept_blocks
                    ):
                        return None

                    return _MergedComponentPlan(
                        ordered_blocks=ordered_blocks,
                        representative_block=ordered_blocks[0],
                        excluded_duplicate_ids=excluded_dup_ids,
                        union_bbox=union_bbox,
                        merged_text=merged_text,
                        merged_source_text=merged_source_text,
                        active_math_spans=merged_math_spans,
                        fitted_size=fitted_sz,
                        wrapped_lines=wrapped_lines,
                        first_baseline_em=fb_em,
                        vertical_slack_em=vs_em,
                        effective_min_font=merged_effective_min,
                        fit_initial_font=merged_initial_font,
                        source_ref_font_size=merged_source_ref,
                        dropped_ctrl_by_block_id=dropped_ctrl_by_id,
                    )

                # Step 0a: Attempt merged-fragment rendering on non-sibling overlapping components
                # (including relaxed overlap candidates) BEFORE seam-split or one-sided fallback.
                merged_plan_by_rep_id: dict[str, _MergedComponentPlan] = {}
                merged_member_to_rep: dict[str, str] = {}
                merge_nodes = [
                    b.id
                    for b in candidate_trans_blocks
                    if b.id in merge_candidate_ids and b.id not in both_fallback_ids
                ]
                visited_merge: set[str] = set()
                for start_id in merge_nodes:
                    if start_id in visited_merge:
                        continue
                    m_comp: list[str] = []
                    m_queue = deque([start_id])
                    visited_merge.add(start_id)
                    while m_queue:
                        cur_id = m_queue.popleft()
                        m_comp.append(cur_id)
                        for nbr_id in sorted(merge_candidate_ids.get(cur_id, set())):
                            if nbr_id in both_fallback_ids or nbr_id in visited_merge:
                                continue
                            visited_merge.add(nbr_id)
                            m_queue.append(nbr_id)

                    m_plan = _try_plan_merged_component(m_comp)
                    if m_plan is not None:
                        rep_id = m_plan.representative_block.id
                        merged_plan_by_rep_id[rep_id] = m_plan
                        for mb in m_plan.ordered_blocks:
                            merged_member_to_rep[mb.id] = rep_id
                    elif any(cid in colliding_block_ids for cid in m_comp):
                        # If a mixed strict+relaxed component failed to merge as a whole,
                        # retry merge on any strictly smaller strict-collision sub-components.
                        visited_sub: set[str] = set()
                        for sub_start in m_comp:
                            if (
                                sub_start not in colliding_block_ids
                                or sub_start in visited_sub
                            ):
                                continue
                            sub_comp: list[str] = []
                            sub_q = deque([sub_start])
                            visited_sub.add(sub_start)
                            while sub_q:
                                cur_sub = sub_q.popleft()
                                sub_comp.append(cur_sub)
                                for nbr_sub in sorted(colliding_block_ids.get(cur_sub, set())):
                                    if (
                                        nbr_sub in both_fallback_ids
                                        or nbr_sub in visited_sub
                                        or nbr_sub in merged_member_to_rep
                                    ):
                                        continue
                                    visited_sub.add(nbr_sub)
                                    sub_q.append(nbr_sub)
                            if 2 <= len(sub_comp) < len(m_comp):
                                sub_plan = _try_plan_merged_component(sub_comp)
                                if sub_plan is not None:
                                    rep_id = sub_plan.representative_block.id
                                    merged_plan_by_rep_id[rep_id] = sub_plan
                                    for mb in sub_plan.ordered_blocks:
                                        merged_member_to_rep[mb.id] = rep_id

                # Step 0b: Build connected components of remaining strict non-sibling colliding blocks:
                # - Components of size >= 2 attempt seam-split rendering ordered by bbox top y0,
                #   splitting consecutive y-overlap bands at their midpoint y.
                #   If ALL blocks satisfy <=40% height loss, font-floor, and no exposed spans,
                #   all render with OVERLAP_SEAM_SPLIT; otherwise the entire component falls back
                #   to the traditional one-sided logic.
                non_sib_nodes = [
                    b.id
                    for b in candidate_trans_blocks
                    if b.id in colliding_block_ids
                    and b.id not in both_fallback_ids
                    and b.id not in merged_member_to_rep
                ]
                visited_comp: set[str] = set()
                one_sided_colliding_ids: dict[str, set[str]] = {}
                seam_split_by_id: dict[str, _SeamSplitPlan] = {}

                for start_id in non_sib_nodes:
                    if start_id in visited_comp:
                        continue
                    comp: list[str] = []
                    queue = deque([start_id])
                    visited_comp.add(start_id)
                    while queue:
                        cur_id = queue.popleft()
                        comp.append(cur_id)
                        for nbr_id in sorted(colliding_block_ids.get(cur_id, set())):
                            if (
                                nbr_id in both_fallback_ids
                                or nbr_id in merged_member_to_rep
                                or nbr_id in visited_comp
                            ):
                                continue
                            visited_comp.add(nbr_id)
                            queue.append(nbr_id)

                    if len(comp) >= 2:
                        ordered_blocks = sorted(
                            (block_by_id_page[cid] for cid in comp),
                            key=lambda b: (
                                round(float(b.bbox[1]), 3),
                                round(float(b.bbox[3]), 3),
                                round(float(b.bbox[0]), 3),
                                round(float(b.bbox[2]), 3),
                                b.id,
                            ),
                        )
                        seams: list[float] = []
                        chain_valid = True
                        for idx_c in range(len(ordered_blocks) - 1):
                            b_cur = ordered_blocks[idx_c]
                            b_nxt = ordered_blocks[idx_c + 1]
                            x_ov = min(float(b_cur.bbox[2]), float(b_nxt.bbox[2])) - max(
                                float(b_cur.bbox[0]), float(b_nxt.bbox[0])
                            )
                            ov_y0 = max(float(b_cur.bbox[1]), float(b_nxt.bbox[1]))
                            ov_y1 = min(float(b_cur.bbox[3]), float(b_nxt.bbox[3]))
                            if x_ov <= 0.0 or ov_y1 <= ov_y0:
                                chain_valid = False
                                break
                            seams.append(round((ov_y0 + ov_y1) * 0.5, 2))

                        if chain_valid:
                            trimmed_list: list[tuple[Block, list[float], bool, bool]] = []
                            n_comp = len(ordered_blocks)
                            for idx_c, blk_c in enumerate(ordered_blocks):
                                y0_trim = (
                                    seams[idx_c - 1]
                                    if idx_c > 0
                                    else round(float(blk_c.bbox[1]), 2)
                                )
                                y1_trim = (
                                    seams[idx_c]
                                    if idx_c < n_comp - 1
                                    else round(float(blk_c.bbox[3]), 2)
                                )
                                t_box = [
                                    round(float(blk_c.bbox[0]), 2),
                                    y0_trim,
                                    round(float(blk_c.bbox[2]), 2),
                                    y1_trim,
                                ]
                                orig_h = float(blk_c.bbox[3]) - float(blk_c.bbox[1])
                                new_h = float(t_box[3]) - float(t_box[1])
                                loss_ratio = (
                                    (orig_h - new_h) / orig_h if orig_h > 0.0 else 1.0
                                )
                                if (
                                    t_box[3] <= t_box[1]
                                    or orig_h <= 0.0
                                    or loss_ratio > 0.40 + 1e-9
                                ):
                                    chain_valid = False
                                    break
                                trimmed_list.append(
                                    (blk_c, t_box, idx_c > 0, idx_c < n_comp - 1)
                                )

                        if chain_valid and not _seam_split_has_exposed_spans(
                            src_page,
                            [(blk_c.bbox, t_box) for blk_c, t_box, _, _ in trimmed_list],
                        ):
                            pending_plans: dict[str, _SeamSplitPlan] = {}
                            all_fit_ok = True
                            for idx_c, (blk_c, t_box, t_top, t_bot) in enumerate(trimmed_list):
                                if blk_c.id not in intrinsic_cache:
                                    intrinsic_cache[blk_c.id] = _evaluate_intrinsic_block(blk_c)
                                blk_eval, blk_err = intrinsic_cache[blk_c.id]
                                if blk_eval is None or blk_err is not None:
                                    all_fit_ok = False
                                    break
                                p1_fb_em = 1.20 if blk_c.split_role == "bottom" else 0.95
                                p1_vs_em = 0.15 if blk_c.split_role == "top" else 0.45
                                p1_sz, _, p1_fits = fit_japanese_text_in_bbox(
                                    text=blk_eval.render_ready_text,
                                    bbox=blk_c.bbox,
                                    initial_font_size=blk_eval.fit_initial_font,
                                    min_font_size=job_config.min_font_size_pt,
                                    ja_font=ja_font_obj,
                                    math_font=math_font_obj,
                                    inline_math_spans=blk_eval.active_math_spans,
                                    first_baseline_em=p1_fb_em,
                                    vertical_slack_em=p1_vs_em,
                                    symbol_font=symbol_font_obj,
                                    source_font_size=blk_eval.source_ref_font_size,
                                )
                                if not p1_fits:
                                    all_fit_ok = False
                                    break
                                fb_em = (
                                    1.20 if (blk_c.split_role == "bottom" or t_top) else 0.95
                                )
                                vs_em = (
                                    0.15 if (blk_c.split_role == "top" or t_bot) else 0.45
                                )
                                sz, lines, fits = fit_japanese_text_in_bbox(
                                    text=blk_eval.render_ready_text,
                                    bbox=t_box,
                                    initial_font_size=blk_eval.fit_initial_font,
                                    min_font_size=job_config.min_font_size_pt,
                                    ja_font=ja_font_obj,
                                    math_font=math_font_obj,
                                    inline_math_spans=blk_eval.active_math_spans,
                                    first_baseline_em=fb_em,
                                    vertical_slack_em=vs_em,
                                    symbol_font=symbol_font_obj,
                                    source_font_size=blk_eval.source_ref_font_size,
                                )
                                min_allowed = max(
                                    blk_eval.effective_min_font,
                                    p1_sz - 1.0,
                                )
                                if (
                                    not fits
                                    or sz + 1e-6 < min_allowed
                                    or _has_broken_nested_math(
                                        blk_c, blk_eval.render_ready_text, lines
                                    )
                                ):
                                    all_fit_ok = False
                                    break
                                pending_plans[blk_c.id] = _SeamSplitPlan(
                                    fit_bbox=t_box,
                                    trimmed_top=t_top,
                                    trimmed_bot=t_bot,
                                    seam_top_y=seams[idx_c - 1] if idx_c > 0 else None,
                                    seam_top_partner_id=(
                                        ordered_blocks[idx_c - 1].id if idx_c > 0 else None
                                    ),
                                    seam_bot_y=(
                                        seams[idx_c] if idx_c < len(ordered_blocks) - 1 else None
                                    ),
                                    seam_bot_partner_id=(
                                        ordered_blocks[idx_c + 1].id
                                        if idx_c < len(ordered_blocks) - 1
                                        else None
                                    ),
                                    fitted_size=sz,
                                    wrapped_lines=lines,
                                    first_baseline_em=fb_em,
                                    vertical_slack_em=vs_em,
                                    phase1_fitted_size=p1_sz,
                                )
                            if all_fit_ok and len(pending_plans) == len(ordered_blocks):
                                seam_split_by_id.update(pending_plans)
                                continue

                    for cid in comp:
                        peers = {
                            nbr
                            for nbr in colliding_block_ids.get(cid, set())
                            if nbr not in both_fallback_ids
                        }
                        if peers:
                            one_sided_colliding_ids[cid] = peers

                def _overlap_keep_sort_key(
                    b: Block,
                ) -> tuple[float, int, int, float, float, str]:
                    area = max(0.0, float(b.bbox[2]) - float(b.bbox[0])) * max(
                        0.0, float(b.bbox[3]) - float(b.bbox[1])
                    )
                    trans_chars = len((b.effective_translation or "").strip())
                    src_chars = len((b.source_text or "").strip())
                    return (
                        -round(area, 2),
                        -trans_chars,
                        -src_chars,
                        round(float(b.bbox[1]), 3),
                        round(float(b.bbox[0]), 3),
                        b.id,
                    )

                kept_overlap_ids: set[str] = set()
                one_sided_loser_ids: set[str] = set()
                loser_bboxes_by_winner: dict[str, list[list[float]]] = {}
                loser_ids_by_winner: dict[str, list[str]] = {}
                winners_by_loser: dict[str, set[str]] = {}
                for b_col in sorted(
                    (
                        b
                        for b in candidate_trans_blocks
                        if b.id in one_sided_colliding_ids
                        and b.id not in both_fallback_ids
                        and b.id not in merged_member_to_rep
                    ),
                    key=_overlap_keep_sort_key,
                ):
                    kept_peers = sorted(
                        pid
                        for pid in one_sided_colliding_ids[b_col.id]
                        if pid in kept_overlap_ids and pid not in both_fallback_ids
                    )
                    if not kept_peers:
                        kept_overlap_ids.add(b_col.id)
                        continue
                    one_sided_loser_ids.add(b_col.id)
                    winners_by_loser[b_col.id] = set(kept_peers)
                    b_col.status = BlockStatus.FALLBACK_ORIGINAL
                    b_col.translation_provenance = "fallback_original"
                    if "TRANSLATED_BLOCK_OVERLAP_FALLBACK" not in b_col.warnings:
                        b_col.warnings.append("TRANSLATED_BLOCK_OVERLAP_FALLBACK")
                    issues.append(
                        ValidationIssue(
                            id=f"iss-{uuid.uuid4().hex[:10]}",
                            job_id=job_id,
                            document_id=document.id,
                            page_index=p_idx,
                            block_id=b_col.id,
                            bbox=b_col.bbox,
                            code="TRANSLATED_BLOCK_OVERLAP_FALLBACK",
                            severity=IssueSeverity.WARNING,
                            message=(
                                f"より大きい翻訳ブロック（{kept_peers}）と矩形が大きく重複しているため、"
                                "行の重なりを防ぎ小さい側のみ原文要素を保持しました。"
                            ),
                            details={"colliding_block_ids": kept_peers},
                            fallback_applied=True,
                        )
                    )
                    for pid in kept_peers:
                        loser_bboxes_by_winner.setdefault(pid, []).append(b_col.bbox)
                        loser_ids_by_winner.setdefault(pid, []).append(b_col.id)

                render_bbox_by_id: dict[str, tuple[list[float], bool, bool]] = {}
                precheck0_winner_fallback_info: dict[str, str] = {}
                for winner_id, loser_boxes in loser_bboxes_by_winner.items():
                    w_blk = block_by_id_page[winner_id]
                    trimmed_bbox, trimmed_top, trimmed_bot = _trim_bbox_avoiding_y_overlap(
                        w_blk.bbox,
                        loser_boxes,
                        margin=1.0,
                    )
                    exposed_in_band = (
                        trimmed_bbox is not None
                        and _trimmed_band_has_exposed_winner_spans(
                            src_page,
                            w_blk.bbox,
                            trimmed_bbox,
                            trimmed_top,
                            trimmed_bot,
                            loser_boxes,
                        )
                    )
                    if trimmed_bbox is None or exposed_in_band:
                        loser_peers = sorted(loser_ids_by_winner.get(winner_id, []))
                        w_blk.status = BlockStatus.FALLBACK_ORIGINAL
                        w_blk.translation_provenance = "fallback_original"
                        if "TRANSLATED_BLOCK_OVERLAP_FALLBACK" not in w_blk.warnings:
                            w_blk.warnings.append("TRANSLATED_BLOCK_OVERLAP_FALLBACK")
                        fb_msg = (
                            f"重複ブロック（{loser_peers}）を回避してトリムすると外れる帯に自身の原文スパンが残るため、"
                            "日英重複を防ぎ両方とも原文要素を保持しました。"
                            if exposed_in_band
                            else (
                                f"重複ブロック（{loser_peers}）を回避した残り領域が狭く収まらないため、"
                                "両方とも原文要素を保持しました。"
                            )
                        )
                        fb_details: dict = {"colliding_block_ids": loser_peers}
                        if exposed_in_band and trimmed_bbox is not None:
                            fb_details["trimmed_bbox"] = trimmed_bbox
                        w_iss_id = f"iss-{uuid.uuid4().hex[:10]}"
                        precheck0_winner_fallback_info[w_blk.id] = w_iss_id
                        issues.append(
                            ValidationIssue(
                                id=w_iss_id,
                                job_id=job_id,
                                document_id=document.id,
                                page_index=p_idx,
                                block_id=w_blk.id,
                                bbox=w_blk.bbox,
                                code="TRANSLATED_BLOCK_OVERLAP_FALLBACK",
                                severity=IssueSeverity.WARNING,
                                message=fb_msg,
                                details=fb_details,
                                fallback_applied=True,
                            )
                        )
                        continue
                    render_bbox_by_id[winner_id] = (trimmed_bbox, trimmed_top, trimmed_bot)

                # Collect all initial protected bounding boxes on this page with origin tracking
                # so overlap losers & protected elements are never redacted or overwritten.
                protected_entries: list[_ProtectedBoxEntry] = list(precheck0_protected_entries)
                for b in page_blocks:
                    if b.id in loser_ids_by_winner or b.status == BlockStatus.FALLBACK_ORIGINAL:
                        pass
                # Refresh protected_entries after one-sided loser & winner fallbacks in Pre-check 0
                protected_entries = [
                    _ProtectedBoxEntry(
                        bbox=b.bbox,
                        origin=_classify_block_protected_origin(b),
                        source_block_id=b.id,
                    )
                    for b in page_blocks
                    if b.status in (BlockStatus.PROTECTED_SKIP, BlockStatus.FALLBACK_ORIGINAL)
                    or b.kind in (BlockKind.ISOLATED_FORMULA, BlockKind.FIGURE, BlockKind.TABLE)
                ]
                for reg in page_manual:
                    if reg.mode in (
                        ProtectionMode.DO_NOT_TRANSLATE,
                        ProtectionMode.PROTECT_AS_FORMULA,
                        ProtectionMode.PROTECT_AS_FIGURE,
                    ):
                        protected_entries.append(
                            _ProtectedBoxEntry(bbox=reg.bbox, origin="manual")
                        )

                def _record_fallback(
                    blk_obj: Block,
                    code: str,
                    message: str,
                    details: dict | None = None,
                ) -> str:
                    blk_obj.status = BlockStatus.FALLBACK_ORIGINAL
                    blk_obj.translation_provenance = "fallback_original"
                    if code not in blk_obj.warnings:
                        blk_obj.warnings.append(code)
                    protected_entries.append(
                        _ProtectedBoxEntry(
                            bbox=blk_obj.bbox,
                            origin="fallback_text",
                            source_block_id=blk_obj.id,
                        )
                    )
                    iss_id = f"iss-{uuid.uuid4().hex[:10]}"
                    issues.append(
                        ValidationIssue(
                            id=iss_id,
                            job_id=job_id,
                            document_id=document.id,
                            page_index=p_idx,
                            block_id=blk_obj.id,
                            bbox=blk_obj.bbox,
                            code=code,
                            severity=IssueSeverity.WARNING,
                            message=message,
                            details=details or {},
                            fallback_applied=True,
                        )
                    )
                    return iss_id

                # Phase 1: Intrinsic per-block checks (order-independent) before spatial convergence
                provisional_items: list[_ProvisionalTypesetItem] = []
                phase1_overflow_fallback_ids: set[str] = set()
                phase1_overlap_winner_fallback_info: dict[str, str] = {}
                intrinsic_error_fallback_ids: set[str] = set()
                pre_phase2_state_by_id: dict[str, tuple[BlockStatus, str, list[str], float | None]] = {}
                for blk in page_blocks:
                    if blk.status not in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED):
                        continue
                    blk.warnings = [w for w in blk.warnings if w not in TYPESETTING_ISSUE_CODES]
                    effective_txt = blk.effective_translation
                    if not effective_txt:
                        continue

                    if blk.id in merged_member_to_rep:
                        if blk.id in merged_plan_by_rep_id:
                            m_plan = merged_plan_by_rep_id[blk.id]
                            for m_blk in m_plan.ordered_blocks:
                                dropped_recs = m_plan.dropped_ctrl_by_block_id.get(m_blk.id)
                                if dropped_recs:
                                    dropped_cps = [rec["codepoint"] for rec in dropped_recs]
                                    if "CONTROL_CHAR_DROPPED" not in m_blk.warnings:
                                        m_blk.warnings.append("CONTROL_CHAR_DROPPED")
                                    issues.append(
                                        ValidationIssue(
                                            id=f"iss-{uuid.uuid4().hex[:10]}",
                                            job_id=job_id,
                                            document_id=document.id,
                                            page_index=p_idx,
                                            block_id=m_blk.id,
                                            bbox=m_blk.bbox,
                                            code="CONTROL_CHAR_DROPPED",
                                            severity=IssueSeverity.WARNING,
                                            message=(
                                                f"空白に隣接する未マップ制御文字（{', '.join(dropped_cps)}）を除去して組版しました。"
                                            ),
                                            details={
                                                "dropped_codepoints": dropped_cps,
                                                "dropped_chars": dropped_recs,
                                            },
                                            fallback_applied=False,
                                        )
                                    )
                            blk.fitted_font_size_pt = m_plan.fitted_size
                            provisional_items.append(
                                _ProvisionalTypesetItem(
                                    blk=blk,
                                    fitted_size=m_plan.fitted_size,
                                    wrapped_lines=m_plan.wrapped_lines,
                                    active_math_spans=m_plan.active_math_spans,
                                    fit_bbox=list(m_plan.union_bbox),
                                    first_baseline_em=m_plan.first_baseline_em,
                                    vertical_slack_em=m_plan.vertical_slack_em,
                                    trimmed_top=False,
                                    trimmed_bot=False,
                                    orig_bbox=list(m_plan.union_bbox),
                                    render_ready_text=m_plan.merged_text,
                                    fit_initial_font=m_plan.fit_initial_font,
                                    phase1_fitted_size=m_plan.fitted_size,
                                    effective_min_font=m_plan.effective_min_font,
                                    source_ref_font_size=m_plan.source_ref_font_size,
                                    source_text_for_checks=m_plan.merged_source_text,
                                    merged_member_blocks=list(m_plan.ordered_blocks),
                                    merged_excluded_dup_ids=sorted(m_plan.excluded_duplicate_ids),
                                    merged_union_bbox=list(m_plan.union_bbox),
                                )
                            )
                        continue

                    if blk.id in intrinsic_cache:
                        intrinsic_eval, intrinsic_err = intrinsic_cache[blk.id]
                    else:
                        intrinsic_eval, intrinsic_err = _evaluate_intrinsic_block(blk)

                    if intrinsic_err is not None:
                        err_code, err_msg, err_details = intrinsic_err
                        intrinsic_error_fallback_ids.add(blk.id)
                        _record_fallback(blk, err_code, err_msg, err_details)
                        continue
                    if intrinsic_eval is None:
                        continue

                    if intrinsic_eval.dropped_ctrl_records:
                        dropped_cps = [
                            rec["codepoint"] for rec in intrinsic_eval.dropped_ctrl_records
                        ]
                        if "CONTROL_CHAR_DROPPED" not in blk.warnings:
                            blk.warnings.append("CONTROL_CHAR_DROPPED")
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job_id,
                                document_id=document.id,
                                page_index=p_idx,
                                block_id=blk.id,
                                bbox=blk.bbox,
                                code="CONTROL_CHAR_DROPPED",
                                severity=IssueSeverity.WARNING,
                                message=(
                                    f"空白に隣接する未マップ制御文字（{', '.join(dropped_cps)}）を除去して組版しました。"
                                ),
                                details={
                                    "dropped_codepoints": dropped_cps,
                                    "dropped_chars": intrinsic_eval.dropped_ctrl_records,
                                },
                                fallback_applied=False,
                            )
                        )

                    if blk.id in seam_split_by_id:
                        s_plan = seam_split_by_id[blk.id]
                        blk.fitted_font_size_pt = s_plan.fitted_size
                        provisional_items.append(
                            _ProvisionalTypesetItem(
                                blk=blk,
                                fitted_size=s_plan.fitted_size,
                                wrapped_lines=s_plan.wrapped_lines,
                                active_math_spans=intrinsic_eval.active_math_spans,
                                fit_bbox=s_plan.fit_bbox,
                                first_baseline_em=s_plan.first_baseline_em,
                                vertical_slack_em=s_plan.vertical_slack_em,
                                trimmed_top=s_plan.trimmed_top,
                                trimmed_bot=s_plan.trimmed_bot,
                                orig_bbox=list(blk.bbox),
                                render_ready_text=intrinsic_eval.render_ready_text,
                                fit_initial_font=intrinsic_eval.fit_initial_font,
                                phase1_fitted_size=s_plan.phase1_fitted_size,
                                effective_min_font=intrinsic_eval.effective_min_font,
                                source_ref_font_size=intrinsic_eval.source_ref_font_size,
                                seam_top_y=s_plan.seam_top_y,
                                seam_top_partner_id=s_plan.seam_top_partner_id,
                                seam_bot_y=s_plan.seam_bot_y,
                                seam_bot_partner_id=s_plan.seam_bot_partner_id,
                            )
                        )
                        continue

                    fit_bbox, trimmed_top, trimmed_bot = render_bbox_by_id.get(
                        blk.id, (blk.bbox, False, False)
                    )
                    first_baseline_em = (
                        1.20 if (blk.split_role == "bottom" or trimmed_top) else 0.95
                    )
                    vertical_slack_em = (
                        0.15 if (blk.split_role == "top" or trimmed_bot) else 0.45
                    )
                    fitted_size, wrapped_lines, fits = fit_japanese_text_in_bbox(
                        text=intrinsic_eval.render_ready_text,
                        bbox=fit_bbox,
                        initial_font_size=intrinsic_eval.fit_initial_font,
                        min_font_size=job_config.min_font_size_pt,
                        ja_font=ja_font_obj,
                        math_font=math_font_obj,
                        inline_math_spans=intrinsic_eval.active_math_spans,
                        first_baseline_em=first_baseline_em,
                        vertical_slack_em=vertical_slack_em,
                        symbol_font=symbol_font_obj,
                        source_font_size=intrinsic_eval.source_ref_font_size,
                    )
                    heading_rescue_details: dict[str, Any] | None = None
                    paragraph_expand_details: dict[str, Any] | None = None
                    paragraph_rescue_details: dict[str, Any] | None = None
                    item_line_height_factor: float = 1.32
                    if not fits and blk.id not in render_bbox_by_id:
                        if blk.semantic_category == "section_heading":
                            # Track D: section_heading overflow rescue
                            # 1) Expand rightward up to column edge (respecting original obstacles & PDF spans)
                            right_box = _compute_safe_right_expanded_bbox(
                                blk, page_blocks, page_manual, src_page
                            )
                            if right_box is not None:
                                r_sz, r_lines, r_fits = fit_japanese_text_in_bbox(
                                    text=intrinsic_eval.render_ready_text,
                                    bbox=right_box,
                                    initial_font_size=intrinsic_eval.fit_initial_font,
                                    min_font_size=job_config.min_font_size_pt,
                                    ja_font=ja_font_obj,
                                    math_font=math_font_obj,
                                    inline_math_spans=intrinsic_eval.active_math_spans,
                                    first_baseline_em=first_baseline_em,
                                    vertical_slack_em=vertical_slack_em,
                                    symbol_font=symbol_font_obj,
                                    source_font_size=intrinsic_eval.source_ref_font_size,
                                )
                                if r_fits:
                                    fit_bbox = right_box
                                    fitted_size, wrapped_lines, fits = r_sz, r_lines, True
                                    heading_rescue_details = {
                                        "rescue_mode": "expand_right",
                                        "orig_bbox": list(blk.bbox),
                                        "fit_bbox": list(right_box),
                                        "fitted_font_size_pt": r_sz,
                                        "min_font_size_pt": intrinsic_eval.effective_min_font,
                                    }

                            # 2) Expand downward up to +min(height, 14pt) (respecting original obstacles & spans)
                            down_box_expanded: list[float] | None = None
                            if not fits:
                                cand_down_boxes: list[tuple[str, list[float]]] = []
                                if right_box is not None:
                                    db_right = _compute_safe_downward_expanded_bbox(
                                        blk.bbox,
                                        right_box[2],
                                        blk.id,
                                        page_blocks,
                                        page_manual,
                                        src_page,
                                    )
                                    if db_right is not None:
                                        cand_down_boxes.append(("expand_right_and_down", db_right))
                                db_orig = _compute_safe_downward_expanded_bbox(
                                    blk.bbox,
                                    float(blk.bbox[2]),
                                    blk.id,
                                    page_blocks,
                                    page_manual,
                                    src_page,
                                )
                                if db_orig is not None:
                                    cand_down_boxes.append(("expand_down", db_orig))
                                if cand_down_boxes:
                                    down_box_expanded = cand_down_boxes[0][1]
                                for mode_name, d_box in cand_down_boxes:
                                    d_sz, d_lines, d_fits = fit_japanese_text_in_bbox(
                                        text=intrinsic_eval.render_ready_text,
                                        bbox=d_box,
                                        initial_font_size=intrinsic_eval.fit_initial_font,
                                        min_font_size=job_config.min_font_size_pt,
                                        ja_font=ja_font_obj,
                                        math_font=math_font_obj,
                                        inline_math_spans=intrinsic_eval.active_math_spans,
                                        first_baseline_em=first_baseline_em,
                                        vertical_slack_em=vertical_slack_em,
                                        symbol_font=symbol_font_obj,
                                        source_font_size=intrinsic_eval.source_ref_font_size,
                                    )
                                    if d_fits:
                                        fit_bbox = d_box
                                        fitted_size, wrapped_lines, fits = d_sz, d_lines, True
                                        heading_rescue_details = {
                                            "rescue_mode": mode_name,
                                            "orig_bbox": list(blk.bbox),
                                            "fit_bbox": list(d_box),
                                            "fitted_font_size_pt": d_sz,
                                            "min_font_size_pt": intrinsic_eval.effective_min_font,
                                        }
                                        break

                            # 3) Section-heading-specific font floor relaxation down to 7.5pt
                            if not fits:
                                heading_floor = min(
                                    intrinsic_eval.effective_min_font,
                                    _HEADING_RESCUE_MIN_FONT_PT,
                                )
                                floor_candidates: list[tuple[str, list[float]]] = [
                                    ("heading_min_font_relaxed", list(blk.bbox))
                                ]
                                if right_box is not None:
                                    floor_candidates.append(("expand_right_min_font_relaxed", right_box))
                                if down_box_expanded is not None:
                                    floor_candidates.append(("expand_down_min_font_relaxed", down_box_expanded))
                                for mode_name, f_box in floor_candidates:
                                    f_sz, f_lines, f_fits = fit_japanese_text_in_bbox(
                                        text=intrinsic_eval.render_ready_text,
                                        bbox=f_box,
                                        initial_font_size=intrinsic_eval.fit_initial_font,
                                        min_font_size=heading_floor,
                                        ja_font=ja_font_obj,
                                        math_font=math_font_obj,
                                        inline_math_spans=intrinsic_eval.active_math_spans,
                                        first_baseline_em=first_baseline_em,
                                        vertical_slack_em=vertical_slack_em,
                                        symbol_font=symbol_font_obj,
                                        source_font_size=intrinsic_eval.source_ref_font_size,
                                    )
                                    if f_fits and f_sz + 1e-6 >= heading_floor:
                                        fit_bbox = f_box
                                        fitted_size, wrapped_lines, fits = f_sz, f_lines, True
                                        heading_rescue_details = {
                                            "rescue_mode": mode_name,
                                            "orig_bbox": list(blk.bbox),
                                            "fit_bbox": list(f_box),
                                            "fitted_font_size_pt": f_sz,
                                            "relaxed_min_font_pt": round(heading_floor, 2),
                                        }
                                        break
                        elif _is_large_paragraph_bbox(blk.bbox):
                            # Track A deterministic alternative: safe downward expansion up to +min(h, 14pt)
                            down_box = _compute_safe_downward_expanded_bbox(
                                blk.bbox,
                                float(blk.bbox[2]),
                                blk.id,
                                page_blocks,
                                page_manual,
                                src_page,
                            )
                            if down_box is not None:
                                d_sz, d_lines, d_fits = fit_japanese_text_in_bbox(
                                    text=intrinsic_eval.render_ready_text,
                                    bbox=down_box,
                                    initial_font_size=intrinsic_eval.fit_initial_font,
                                    min_font_size=job_config.min_font_size_pt,
                                    ja_font=ja_font_obj,
                                    math_font=math_font_obj,
                                    inline_math_spans=intrinsic_eval.active_math_spans,
                                    first_baseline_em=first_baseline_em,
                                    vertical_slack_em=vertical_slack_em,
                                    symbol_font=symbol_font_obj,
                                    source_font_size=intrinsic_eval.source_ref_font_size,
                                )
                                if d_fits and not _has_broken_nested_math(
                                    blk, intrinsic_eval.render_ready_text, d_lines
                                ):
                                    fit_bbox = down_box
                                    fitted_size, wrapped_lines, fits = d_sz, d_lines, True
                                    paragraph_expand_details = {
                                        "rescue_mode": "expand_down",
                                        "orig_bbox": list(blk.bbox),
                                        "fit_bbox": list(down_box),
                                        "fitted_font_size_pt": d_sz,
                                        "min_font_size_pt": intrinsic_eval.effective_min_font,
                                    }

                            # Track B on Phase 1 intrinsic overflow:
                            # 1) Line-height compression (1.28 -> 1.25 -> 1.22) at user min_font
                            if not fits:
                                b1_boxes: list[tuple[str, list[float], bool]] = [
                                    ("line_height_compressed", list(blk.bbox), False)
                                ]
                                if down_box is not None:
                                    b1_boxes.append(("expand_down_compressed", down_box, True))
                                for mode_name, cand_box, is_exp in b1_boxes:
                                    best_p1_b1: tuple[float, list[str], float] | None = None
                                    for lhf in _LARGE_PARAGRAPH_COMPRESSED_LINE_HEIGHTS:
                                        c_sz, c_lines, c_fits = fit_japanese_text_in_bbox(
                                            text=intrinsic_eval.render_ready_text,
                                            bbox=cand_box,
                                            initial_font_size=intrinsic_eval.fit_initial_font,
                                            min_font_size=job_config.min_font_size_pt,
                                            ja_font=ja_font_obj,
                                            math_font=math_font_obj,
                                            inline_math_spans=intrinsic_eval.active_math_spans,
                                            first_baseline_em=first_baseline_em,
                                            vertical_slack_em=vertical_slack_em,
                                            symbol_font=symbol_font_obj,
                                            source_font_size=intrinsic_eval.source_ref_font_size,
                                            line_height_factor=lhf,
                                        )
                                        if (
                                            c_fits
                                            and c_sz + 1e-6 >= intrinsic_eval.effective_min_font
                                            and not _has_broken_nested_math(
                                                blk, intrinsic_eval.render_ready_text, c_lines
                                            )
                                        ):
                                            if best_p1_b1 is None or (c_sz, lhf) > (
                                                best_p1_b1[0],
                                                best_p1_b1[2],
                                            ):
                                                best_p1_b1 = (c_sz, c_lines, lhf)
                                    if best_p1_b1 is not None:
                                        fit_bbox = cand_box
                                        fitted_size, wrapped_lines, fits = (
                                            best_p1_b1[0],
                                            best_p1_b1[1],
                                            True,
                                        )
                                        item_line_height_factor = best_p1_b1[2]
                                        b1_details = {
                                            "rescue_mode": mode_name,
                                            "orig_bbox": list(blk.bbox),
                                            "fit_bbox": list(cand_box),
                                            "fitted_font_size_pt": best_p1_b1[0],
                                            "min_font_size_pt": intrinsic_eval.effective_min_font,
                                            "line_height_factor": best_p1_b1[2],
                                        }
                                        if is_exp:
                                            paragraph_expand_details = b1_details
                                        else:
                                            paragraph_rescue_details = b1_details
                                        break

                            # 2) Font floor relaxation max(7.0, min_font - 1.0) + line-height compression
                            if not fits:
                                p1_relaxed_floor = min(
                                    intrinsic_eval.effective_min_font,
                                    max(
                                        _LARGE_PARAGRAPH_RESCUE_MIN_FONT_FLOOR_PT,
                                        float(job_config.min_font_size_pt) - 1.0,
                                    ),
                                )
                                if p1_relaxed_floor < intrinsic_eval.effective_min_font - 1e-6:
                                    b2_boxes: list[tuple[str, list[float], bool]] = [
                                        ("min_font_relaxed", list(blk.bbox), False)
                                    ]
                                    if down_box is not None:
                                        b2_boxes.append(
                                            ("expand_down_min_font_relaxed", down_box, True)
                                        )
                                    for mode_name, cand_box, is_exp in b2_boxes:
                                        best_p1_b2: tuple[float, list[str], float] | None = None
                                        for lhf in (1.32, *_LARGE_PARAGRAPH_COMPRESSED_LINE_HEIGHTS):
                                            r_sz, r_lines, r_fits = fit_japanese_text_in_bbox(
                                                text=intrinsic_eval.render_ready_text,
                                                bbox=cand_box,
                                                initial_font_size=intrinsic_eval.fit_initial_font,
                                                min_font_size=p1_relaxed_floor,
                                                ja_font=ja_font_obj,
                                                math_font=math_font_obj,
                                                inline_math_spans=intrinsic_eval.active_math_spans,
                                                first_baseline_em=first_baseline_em,
                                                vertical_slack_em=vertical_slack_em,
                                                symbol_font=symbol_font_obj,
                                                source_font_size=intrinsic_eval.source_ref_font_size,
                                                line_height_factor=lhf,
                                            )
                                            if (
                                                r_fits
                                                and r_sz + 1e-6 >= p1_relaxed_floor
                                                and not _has_broken_nested_math(
                                                    blk, intrinsic_eval.render_ready_text, r_lines
                                                )
                                            ):
                                                if best_p1_b2 is None or (r_sz, lhf) > (
                                                    best_p1_b2[0],
                                                    best_p1_b2[2],
                                                ):
                                                    best_p1_b2 = (r_sz, r_lines, lhf)
                                        if best_p1_b2 is not None:
                                            fit_bbox = cand_box
                                            fitted_size, wrapped_lines, fits = (
                                                best_p1_b2[0],
                                                best_p1_b2[1],
                                                True,
                                            )
                                            item_line_height_factor = best_p1_b2[2]
                                            b2_details = {
                                                "rescue_mode": mode_name,
                                                "orig_bbox": list(blk.bbox),
                                                "fit_bbox": list(cand_box),
                                                "fitted_font_size_pt": best_p1_b2[0],
                                                "line_height_factor": best_p1_b2[2],
                                                "relaxed_min_font_pt": round(p1_relaxed_floor, 2),
                                            }
                                            if is_exp:
                                                paragraph_expand_details = b2_details
                                            else:
                                                paragraph_rescue_details = b2_details
                                            break
                    if not fits:
                        if blk.id in render_bbox_by_id:
                            loser_peers = sorted(loser_ids_by_winner.get(blk.id, []))
                            p1_ov_iss_id = _record_fallback(
                                blk,
                                "TRANSLATED_BLOCK_OVERLAP_FALLBACK",
                                (
                                    f"重複ブロック（{loser_peers}）を回避した残り領域に最小フォントサイズ"
                                    f"（{intrinsic_eval.effective_min_font}pt）でも収まらないため、両方とも原文要素を保持しました。"
                                ),
                                {
                                    "colliding_block_ids": loser_peers,
                                    "trimmed_bbox": fit_bbox,
                                    "min_font_size_pt": intrinsic_eval.effective_min_font,
                                },
                            )
                            phase1_overlap_winner_fallback_info[blk.id] = p1_ov_iss_id
                        else:
                            phase1_overflow_fallback_ids.add(blk.id)
                            _record_fallback(
                                blk,
                                "TYPESETTING_OVERFLOW_FALLBACK",
                                (
                                    f"最小フォントサイズ（{intrinsic_eval.effective_min_font}pt）でも枠内に収まらないため、"
                                    "訳文の切り捨てや数式への重なりを避けて原文要素を保持しました（要手動確認）。"
                                ),
                                {
                                    "min_font_size_pt": intrinsic_eval.effective_min_font,
                                    "restored_text": unmask_inline_protected_elements(
                                        effective_txt, blk.protected_items
                                    ),
                                },
                            )
                        continue

                    broken_nested_ctxs = _has_broken_nested_math(
                        blk, intrinsic_eval.render_ready_text, wrapped_lines
                    )
                    if broken_nested_ctxs:
                        intrinsic_error_fallback_ids.add(blk.id)
                        _record_fallback(
                            blk,
                            "INLINE_MATH_HIERARCHY_FALLBACK",
                            (
                                f"ネスト添字を含む数式表現（{broken_nested_ctxs}）が折り返し行境界で分断され、"
                                "階層構造を保持して組版できないため原文要素を保持しました。"
                            ),
                            {"broken_nested_contexts": broken_nested_ctxs},
                        )
                        continue

                    blk.fitted_font_size_pt = fitted_size
                    provisional_items.append(
                        _ProvisionalTypesetItem(
                            blk=blk,
                            fitted_size=fitted_size,
                            wrapped_lines=wrapped_lines,
                            active_math_spans=intrinsic_eval.active_math_spans,
                            fit_bbox=list(fit_bbox),
                            first_baseline_em=first_baseline_em,
                            vertical_slack_em=vertical_slack_em,
                            trimmed_top=trimmed_top,
                            trimmed_bot=trimmed_bot,
                            orig_bbox=list(blk.bbox),
                            render_ready_text=intrinsic_eval.render_ready_text,
                            fit_initial_font=intrinsic_eval.fit_initial_font,
                            phase1_fitted_size=fitted_size,
                            effective_min_font=intrinsic_eval.effective_min_font,
                            source_ref_font_size=intrinsic_eval.source_ref_font_size,
                            precheck0_obstacle_boxes=[
                                list(lb) for lb in loser_bboxes_by_winner.get(blk.id, [])
                            ],
                            line_height_factor=item_line_height_factor,
                            heading_rescue_details=heading_rescue_details,
                            paragraph_expand_details=paragraph_expand_details,
                            paragraph_rescue_details=paragraph_rescue_details,
                        )
                    )

                for p_it in provisional_items:
                    pre_phase2_state_by_id[p_it.blk.id] = (
                        p_it.blk.status,
                        p_it.blk.translation_provenance,
                        list(p_it.blk.warnings),
                        p_it.blk.fitted_font_size_pt,
                    )

                def _try_phase2_refit_with_rescue(
                    it: _ProvisionalTypesetItem,
                    cand_bbox: list[float],
                    fb_em: float,
                    vs_em: float,
                    member_blocks_for_math: Sequence[Block],
                    *,
                    allow_non_large_b_rescue: bool = False,
                ) -> tuple[
                    tuple[float, list[str], float, float | None, float] | None,
                    float,
                    bool,
                ]:
                    """Attempt Phase 2 refit, falling back to line-height compression (1.32->1.22)
                    and then large-paragraph floor relaxation (max(7.0, min_font-1.0)).

                    Returns `(result_or_None, base_fitted_size, base_fits)`.
                    When `base_fits` is already True (only failing the `phase1 - 1.0` drop guard),
                    only line-height compression meeting `min_allowed_sz` is tried; floor
                    relaxation only runs when `base_fits` is False at `effective_min_font`.
                    """
                    min_allowed_sz = max(
                        it.effective_min_font,
                        it.phase1_fitted_size - 1.0,
                    )

                    def _fits_clean(sz: float, lines: list[str], fits_flag: bool, floor_pt: float) -> bool:
                        if not fits_flag or sz + 1e-6 < floor_pt:
                            return False
                        return not any(
                            _has_broken_nested_math(mb, it.render_ready_text, lines)
                            for mb in member_blocks_for_math
                        )

                    sz0, lines0, fits0 = fit_japanese_text_in_bbox(
                        text=it.render_ready_text,
                        bbox=cand_bbox,
                        initial_font_size=it.fit_initial_font,
                        min_font_size=job_config.min_font_size_pt,
                        ja_font=ja_font_obj,
                        math_font=math_font_obj,
                        inline_math_spans=it.active_math_spans,
                        first_baseline_em=fb_em,
                        vertical_slack_em=vs_em,
                        symbol_font=symbol_font_obj,
                        source_font_size=it.source_ref_font_size,
                        line_height_factor=1.32,
                    )
                    if _fits_clean(sz0, lines0, fits0, min_allowed_sz):
                        return (sz0, lines0, 1.32, None, min_allowed_sz), sz0, fits0

                    allow_b_rescue = (
                        (_is_large_paragraph_bbox(it.orig_bbox) or allow_non_large_b_rescue)
                        and it.blk.semantic_category != "section_heading"
                    )
                    if not allow_b_rescue:
                        return None, sz0, fits0

                    # Step B1: Line-height compression (1.32 -> 1.22) without breaking user floor.
                    # If `fits0` is already True (only rejected by phase1 - 1.0 drop guard), do not
                    # drop below `min_allowed_sz`.
                    b1_floors = (
                        (min_allowed_sz,)
                        if fits0
                        else (min_allowed_sz, it.effective_min_font)
                    )
                    for req_floor in b1_floors:
                        best_b1: tuple[float, list[str], float] | None = None
                        for lhf in _LARGE_PARAGRAPH_COMPRESSED_LINE_HEIGHTS:
                            sz_c, lines_c, fits_c = fit_japanese_text_in_bbox(
                                text=it.render_ready_text,
                                bbox=cand_bbox,
                                initial_font_size=it.fit_initial_font,
                                min_font_size=job_config.min_font_size_pt,
                                ja_font=ja_font_obj,
                                math_font=math_font_obj,
                                inline_math_spans=it.active_math_spans,
                                first_baseline_em=fb_em,
                                vertical_slack_em=vs_em,
                                symbol_font=symbol_font_obj,
                                source_font_size=it.source_ref_font_size,
                                line_height_factor=lhf,
                            )
                            if _fits_clean(sz_c, lines_c, fits_c, req_floor):
                                if best_b1 is None or (sz_c, lhf) > (best_b1[0], best_b1[2]):
                                    best_b1 = (sz_c, lines_c, lhf)
                        if best_b1 is not None:
                            return (best_b1[0], best_b1[1], best_b1[2], None, min_allowed_sz), sz0, fits0

                    if fits0:
                        return None, sz0, fits0

                    # Step B2: Large-paragraph font floor relaxation down to max(7.0, min_font - 1.0)
                    relaxed_floor = min(
                        it.effective_min_font,
                        max(
                            _LARGE_PARAGRAPH_RESCUE_MIN_FONT_FLOOR_PT,
                            float(job_config.min_font_size_pt) - 1.0,
                        ),
                    )
                    if relaxed_floor < it.effective_min_font - 1e-6:
                        best_b2: tuple[float, list[str], float] | None = None
                        for lhf in (1.32, *_LARGE_PARAGRAPH_COMPRESSED_LINE_HEIGHTS):
                            sz_r, lines_r, fits_r = fit_japanese_text_in_bbox(
                                text=it.render_ready_text,
                                bbox=cand_bbox,
                                initial_font_size=it.fit_initial_font,
                                min_font_size=relaxed_floor,
                                ja_font=ja_font_obj,
                                math_font=math_font_obj,
                                inline_math_spans=it.active_math_spans,
                                first_baseline_em=fb_em,
                                vertical_slack_em=vs_em,
                                symbol_font=symbol_font_obj,
                                source_font_size=it.source_ref_font_size,
                                line_height_factor=lhf,
                            )
                            if _fits_clean(sz_r, lines_r, fits_r, relaxed_floor):
                                if best_b2 is None or (sz_r, lhf) > (best_b2[0], best_b2[2]):
                                    best_b2 = (sz_r, lines_r, lhf)
                        if best_b2 is not None:
                            return (
                                (
                                    best_b2[0],
                                    best_b2[1],
                                    best_b2[2],
                                    round(relaxed_floor, 2),
                                    round(relaxed_floor, 2),
                                ),
                                sz0,
                                fits0,
                            )

                    return None, sz0, fits0

                def _reconcile_rescue_details_after_trim(
                    it: _ProvisionalTypesetItem,
                    new_box: Sequence[float],
                    new_sz: float,
                ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
                    ox0, oy0, ox1, oy1 = (
                        float(it.orig_bbox[0]),
                        float(it.orig_bbox[1]),
                        float(it.orig_bbox[2]),
                        float(it.orig_bbox[3]),
                    )
                    nx0, ny0, nx1, ny1 = (
                        float(new_box[0]),
                        float(new_box[1]),
                        float(new_box[2]),
                        float(new_box[3]),
                    )
                    exp_right = nx1 > ox1 + 0.1
                    exp_down = ny1 > oy1 + 0.1

                    new_h_details: dict[str, Any] | None = None
                    if it.heading_rescue_details is not None:
                        font_relaxed = new_sz < it.effective_min_font - 1e-6
                        if exp_right or exp_down or font_relaxed:
                            updated_h = dict(it.heading_rescue_details)
                            updated_h["orig_bbox"] = list(it.orig_bbox)
                            updated_h["fit_bbox"] = list(new_box)
                            updated_h["fitted_font_size_pt"] = new_sz
                            if exp_right and exp_down:
                                updated_h["rescue_mode"] = (
                                    "expand_down_min_font_relaxed"
                                    if font_relaxed
                                    else "expand_right_and_down"
                                )
                            elif exp_right:
                                updated_h["rescue_mode"] = (
                                    "expand_right_min_font_relaxed"
                                    if font_relaxed
                                    else "expand_right"
                                )
                            elif exp_down:
                                updated_h["rescue_mode"] = (
                                    "expand_down_min_font_relaxed"
                                    if font_relaxed
                                    else "expand_down"
                                )
                            else:
                                updated_h["rescue_mode"] = "heading_min_font_relaxed"
                            if not font_relaxed:
                                updated_h.pop("relaxed_min_font_pt", None)
                            else:
                                updated_h["relaxed_min_font_pt"] = round(new_sz, 2)
                            new_h_details = updated_h

                    new_p_details: dict[str, Any] | None = None
                    if it.paragraph_expand_details is not None and exp_down:
                        updated_p = dict(it.paragraph_expand_details)
                        updated_p["orig_bbox"] = list(it.orig_bbox)
                        updated_p["fit_bbox"] = list(new_box)
                        updated_p["fitted_font_size_pt"] = new_sz
                        new_p_details = updated_p

                    return new_h_details, new_p_details

                phase2_rejected_info: dict[str, tuple[_ProvisionalTypesetItem, str, str]] = {}

                # Phase 2: Order-independent fixed-point convergence with monotonic y-trim rescue.
                # Each pass freezes `protected_entries` at pass start and applies rejections
                # together at pass end; trims always start from `item.orig_bbox`.
                prev_prot_count = len(protected_entries)
                pass_idx = 0
                while provisional_items:
                    pass_protected_entries = list(protected_entries)
                    pass_protected_boxes = [pe.bbox for pe in pass_protected_entries]
                    newly_added_entries = (
                        pass_protected_entries[prev_prot_count:] if pass_idx > 0 else []
                    )
                    prev_prot_count = len(pass_protected_entries)

                    active_items_by_id = {it.blk.id: it for it in provisional_items}
                    rejected_in_pass: list[
                        tuple[_ProvisionalTypesetItem, str, str, dict[str, Any] | None]
                    ] = []
                    next_provisional: list[_ProvisionalTypesetItem] = []

                    for item in provisional_items:
                        overbar_boxes = [
                            [
                                float(ms.orig_overbar_bbox[0]),
                                float(ms.orig_overbar_bbox[1]),
                                float(ms.orig_overbar_bbox[2]),
                                float(ms.orig_overbar_bbox[3]),
                            ]
                            for ms in item.active_math_spans
                            if ms.orig_overbar_bbox and len(ms.orig_overbar_bbox) == 4
                        ]
                        overbar_overlaps = any(
                            bbox_iou(ob_box, pb) > 0.02
                            or bbox_intersection_ratio(pb, ob_box) > 0.05
                            or bbox_intersection_ratio(ob_box, pb) > 0.05
                            for ob_box in overbar_boxes
                            for pb in pass_protected_boxes
                        )
                        if overbar_overlaps:
                            rejected_in_pass.append(
                                (
                                    item,
                                    "PROTECTED_REGION_OVERLAP_FALLBACK",
                                    "翻訳領域内の数式オーバーバーが保護対象（数式・図）と近接・重複するため、数式保護を優先して原文要素を保持しました。",
                                    {"reason": "overbar_protected_overlap"},
                                )
                            )
                            continue

                        overlapping_prot_entries = [
                            pe
                            for pe in pass_protected_entries
                            if (
                                bbox_iou(item.fit_bbox, pe.bbox) > 0.02
                                or bbox_intersection_ratio(pe.bbox, item.fit_bbox) > 0.05
                                or bbox_intersection_ratio(item.fit_bbox, pe.bbox) > 0.05
                            )
                        ]
                        needs_retrim_on_growth = item.was_protected_trimmed and any(
                            min(float(item.orig_bbox[2]), float(pe.bbox[2]))
                            - max(float(item.orig_bbox[0]), float(pe.bbox[0]))
                            > 0.0
                            and min(float(item.orig_bbox[3]), float(pe.bbox[3]))
                            - max(float(item.orig_bbox[1]), float(pe.bbox[1]))
                            > 0.0
                            for pe in newly_added_entries
                        )
                        top_partner_lost = (
                            item.seam_top_partner_id is not None
                            and item.seam_top_partner_id not in active_items_by_id
                        )
                        bot_partner_lost = (
                            item.seam_bot_partner_id is not None
                            and item.seam_bot_partner_id not in active_items_by_id
                        )
                        seam_partner_lost = top_partner_lost or bot_partner_lost
                        if (
                            not overlapping_prot_entries
                            and not needs_retrim_on_growth
                            and not seam_partner_lost
                        ):
                            next_provisional.append(item)
                            continue

                        obstacle_boxes = list(pass_protected_boxes) + list(
                            item.precheck0_obstacle_boxes
                        )
                        extra_covered_bboxes: list[list[float]] = []
                        wx0, wy0, wx1, wy1 = (
                            float(item.orig_bbox[0]),
                            float(item.orig_bbox[1]),
                            float(item.orig_bbox[2]),
                            float(item.orig_bbox[3]),
                        )
                        if (
                            item.seam_top_partner_id is not None
                            and item.seam_top_partner_id in active_items_by_id
                            and item.seam_top_y is not None
                        ):
                            obstacle_boxes.append(
                                [wx0, min(wy0, item.seam_top_y - 2.0), wx1, item.seam_top_y - 1.0]
                            )
                            extra_covered_bboxes.append(
                                active_items_by_id[item.seam_top_partner_id].fit_bbox
                            )
                        if (
                            item.seam_bot_partner_id is not None
                            and item.seam_bot_partner_id in active_items_by_id
                            and item.seam_bot_y is not None
                        ):
                            obstacle_boxes.append(
                                [wx0, item.seam_bot_y + 1.0, wx1, max(wy1, item.seam_bot_y + 2.0)]
                            )
                            extra_covered_bboxes.append(
                                active_items_by_id[item.seam_bot_partner_id].fit_bbox
                            )

                        new_bbox, new_trimmed_top, new_trimmed_bot = _trim_bbox_max_free_y_interval(
                            item.orig_bbox,
                            obstacle_boxes,
                            margin=1.0,
                        )
                        if new_bbox is None:
                            rejected_in_pass.append(
                                (
                                    item,
                                    "PROTECTED_REGION_OVERLAP_FALLBACK",
                                    "翻訳領域が保護対象（数式・図）と重複し、回避後に利用可能な空き領域が残らないため原文要素を保持しました。",
                                    {"reason": "no_free_y_interval"},
                                )
                            )
                            continue

                        orig_h = float(item.orig_bbox[3]) - float(item.orig_bbox[1])
                        new_h = float(new_bbox[3]) - float(new_bbox[1])
                        height_loss_ratio = (
                            (orig_h - new_h) / orig_h if orig_h > 0.0 else 1.0
                        )
                        if orig_h <= 0.0 or height_loss_ratio > 0.40 + 1e-9:
                            rejected_in_pass.append(
                                (
                                    item,
                                    "PROTECTED_REGION_OVERLAP_FALLBACK",
                                    "保護対象（数式・図）を回避してトリムすると高さ損失が40%を超えるため、原文要素を保持しました。",
                                    {
                                        "reason": "height_loss_exceeded",
                                        "height_loss_ratio": round(height_loss_ratio, 4),
                                        "trimmed_bbox": new_bbox,
                                    },
                                )
                            )
                            continue

                        orig_overlapping_entries = [
                            pe
                            for pe in pass_protected_entries
                            if min(float(item.orig_bbox[2]), float(pe.bbox[2]))
                            - max(float(item.orig_bbox[0]), float(pe.bbox[0]))
                            > 0.0
                            and min(float(item.orig_bbox[3]), float(pe.bbox[3]))
                            - max(float(item.orig_bbox[1]), float(pe.bbox[1]))
                            > 0.0
                        ] + [
                            _ProtectedBoxEntry(bbox=lb, origin="fallback_text")
                            for lb in item.precheck0_obstacle_boxes
                        ]

                        has_dbl_risk, trim_whiteout_rects = _evaluate_phase2_trim_double_printing(
                            src_page=src_page,
                            source_text=item.source_text_for_checks or item.blk.source_text,
                            orig_bbox=item.orig_bbox,
                            trimmed_bbox=new_bbox,
                            trimmed_top=new_trimmed_top,
                            trimmed_bottom=new_trimmed_bot,
                            overlapping_prot_entries=orig_overlapping_entries,
                            extra_covered_bboxes=extra_covered_bboxes,
                        )
                        if has_dbl_risk:
                            rejected_in_pass.append(
                                (
                                    item,
                                    "PROTECTED_REGION_OVERLAP_FALLBACK",
                                    "保護対象との重複回避トリム帯に自身の原文スパンが過半数残存するため、二重印字を防ぎ原文要素を保持しました。",
                                    {
                                        "reason": "double_printing_risk",
                                        "trimmed_bbox": new_bbox,
                                    },
                                )
                            )
                            continue

                        new_first_baseline_em = (
                            1.20 if (item.blk.split_role == "bottom" or new_trimmed_top) else 0.95
                        )
                        new_vertical_slack_em = (
                            0.15 if (item.blk.split_role == "top" or new_trimmed_bot) else 0.45
                        )
                        refit_res, base_fitted_sz, base_fits = _try_phase2_refit_with_rescue(
                            item,
                            new_bbox,
                            new_first_baseline_em,
                            new_vertical_slack_em,
                            item.merged_member_blocks or [item.blk],
                        )
                        if refit_res is None:
                            min_allowed_sz = max(
                                item.effective_min_font,
                                item.phase1_fitted_size - 1.0,
                            )
                            rejected_in_pass.append(
                                (
                                    item,
                                    "PROTECTED_REGION_OVERLAP_FALLBACK",
                                    "保護対象との重複を回避した空き領域に許容フォントサイズで収まらないため、原文要素を保持しました。",
                                    {
                                        "reason": "refit_failed",
                                        "trimmed_bbox": new_bbox,
                                        "new_fitted_size": base_fitted_sz,
                                        "new_fits": base_fits,
                                        "min_allowed_size": round(min_allowed_sz, 2),
                                        "phase1_fitted_size": item.phase1_fitted_size,
                                    },
                                )
                            )
                            continue

                        (
                            new_fitted_size,
                            new_wrapped_lines,
                            new_line_height_factor,
                            relaxed_min_font_pt,
                            _,
                        ) = refit_res

                        prot_details: dict[str, Any] = {
                            "orig_bbox": list(item.orig_bbox),
                            "trimmed_bbox": list(new_bbox),
                            "height_loss_ratio": round(height_loss_ratio, 4),
                        }
                        if new_line_height_factor != 1.32 or relaxed_min_font_pt is not None:
                            prot_details["line_height_factor"] = new_line_height_factor
                        if relaxed_min_font_pt is not None:
                            prot_details["relaxed_min_font_pt"] = relaxed_min_font_pt

                        upd_h_details, upd_p_details = _reconcile_rescue_details_after_trim(
                            item, new_bbox, new_fitted_size
                        )
                        item.blk.fitted_font_size_pt = new_fitted_size
                        next_provisional.append(
                            _ProvisionalTypesetItem(
                                blk=item.blk,
                                fitted_size=new_fitted_size,
                                wrapped_lines=new_wrapped_lines,
                                active_math_spans=item.active_math_spans,
                                fit_bbox=new_bbox,
                                first_baseline_em=new_first_baseline_em,
                                vertical_slack_em=new_vertical_slack_em,
                                trimmed_top=new_trimmed_top,
                                trimmed_bot=new_trimmed_bot,
                                orig_bbox=item.orig_bbox,
                                render_ready_text=item.render_ready_text,
                                fit_initial_font=item.fit_initial_font,
                                phase1_fitted_size=item.phase1_fitted_size,
                                effective_min_font=item.effective_min_font,
                                source_ref_font_size=item.source_ref_font_size,
                                seam_top_y=None if top_partner_lost else item.seam_top_y,
                                seam_top_partner_id=(
                                    None if top_partner_lost else item.seam_top_partner_id
                                ),
                                seam_bot_y=None if bot_partner_lost else item.seam_bot_y,
                                seam_bot_partner_id=(
                                    None if bot_partner_lost else item.seam_bot_partner_id
                                ),
                                precheck0_obstacle_boxes=item.precheck0_obstacle_boxes,
                                was_protected_trimmed=bool(
                                    new_trimmed_top or new_trimmed_bot
                                ),
                                protected_overlap_details=prot_details,
                                trim_whiteout_rects=trim_whiteout_rects,
                                source_text_for_checks=item.source_text_for_checks,
                                merged_member_blocks=item.merged_member_blocks,
                                merged_excluded_dup_ids=item.merged_excluded_dup_ids,
                                merged_union_bbox=item.merged_union_bbox,
                                line_height_factor=new_line_height_factor,
                                heading_rescue_details=upd_h_details,
                                paragraph_expand_details=upd_p_details,
                            )
                        )

                    for rej_item, fb_code, fb_msg, fb_details in rejected_in_pass:
                        fb_blk = rej_item.blk
                        fb_targets = (
                            merged_plan_by_rep_id[fb_blk.id].ordered_blocks
                            if fb_blk.id in merged_plan_by_rep_id
                            else [fb_blk]
                        )
                        for target_fb_blk in fb_targets:
                            iss_id = _record_fallback(target_fb_blk, fb_code, fb_msg, fb_details)
                            if (
                                fb_blk.id not in merged_plan_by_rep_id
                                and target_fb_blk.id == fb_blk.id
                            ):
                                phase2_rejected_info[fb_blk.id] = (
                                    rej_item,
                                    str((fb_details or {}).get("reason", "")),
                                    iss_id,
                                )
                    provisional_items = next_provisional
                    pass_idx += 1
                    if not rejected_in_pass:
                        break

                approved_typeset_items = list(provisional_items)

                def _is_bbox_expanded(it: _ProvisionalTypesetItem) -> bool:
                    return (
                        float(it.fit_bbox[0]) < float(it.orig_bbox[0]) - 0.1
                        or float(it.fit_bbox[1]) < float(it.orig_bbox[1]) - 0.1
                        or float(it.fit_bbox[2]) > float(it.orig_bbox[2]) + 0.1
                        or float(it.fit_bbox[3]) > float(it.orig_bbox[3]) + 0.1
                    )

                # Mandatory 2: Post-Phase-2 pairwise check between D/A-expanded approved items
                # and all other approved items; cancel collided expansions in deterministic order.
                expanded_collision_cancelled_ids: set[str] = set()
                if approved_typeset_items:
                    non_expanded_items = [
                        it for it in approved_typeset_items if not _is_bbox_expanded(it)
                    ]
                    expanded_items = sorted(
                        (it for it in approved_typeset_items if _is_bbox_expanded(it)),
                        key=lambda it: (
                            round(float(it.orig_bbox[1]), 3),
                            round(float(it.orig_bbox[0]), 3),
                            round(float(it.orig_bbox[3]), 3),
                            round(float(it.orig_bbox[2]), 3),
                            it.blk.id,
                        ),
                    )
                    if expanded_items:
                        kept_expanded: list[_ProvisionalTypesetItem] = []
                        cancelled_expanded: list[_ProvisionalTypesetItem] = []
                        for exp_it in expanded_items:
                            hits_non_exp = any(
                                _bboxes_overlap(exp_it.fit_bbox, non_it.fit_bbox)
                                for non_it in non_expanded_items
                            )
                            if hits_non_exp:
                                cancelled_expanded.append(exp_it)
                                continue
                            hits_kept_exp = any(
                                _bboxes_overlap(exp_it.fit_bbox, k_it.fit_bbox)
                                for k_it in kept_expanded
                            )
                            if hits_kept_exp:
                                cancelled_expanded.append(exp_it)
                                continue
                            kept_expanded.append(exp_it)

                        if cancelled_expanded:
                            cancelled_ids = {it.blk.id for it in cancelled_expanded}
                            expanded_collision_cancelled_ids.update(cancelled_ids)
                            approved_typeset_items = [
                                it for it in approved_typeset_items if it.blk.id not in cancelled_ids
                            ]
                            for c_it in cancelled_expanded:
                                pre_st = pre_typeset_state_by_id.get(c_it.blk.id)
                                c_it.blk.fitted_font_size_pt = (
                                    pre_st[3] if pre_st is not None else None
                                )
                                _record_fallback(
                                    c_it.blk,
                                    "TYPESETTING_OVERFLOW_FALLBACK",
                                    (
                                        f"領域拡張後の枠が他の組版領域と重複するため拡張を取り消し、"
                                        f"最小フォントサイズ（{c_it.effective_min_font}pt）での原文要素を保持しました。"
                                    ),
                                    {
                                        "min_font_size_pt": c_it.effective_min_font,
                                        "reason": "expanded_bbox_collision",
                                        "restored_text": unmask_inline_protected_elements(
                                            c_it.blk.effective_translation or "",
                                            c_it.blk.protected_items,
                                        ),
                                    },
                                )

                group_eval_protected_boxes_by_group: dict[str, list[list[float]]] = {}

                # Track C: Post-convergence joint sibling rescue evaluated once against fixed
                # converged protected entries (excluding only each candidate group's own boxes).
                joint_candidates_by_id: dict[str, tuple[_ProvisionalTypesetItem, str, str]] = {
                    bid: (r_item, r_reason, iss_id)
                    for bid, (r_item, r_reason, iss_id) in phase2_rejected_info.items()
                    if r_reason in ("double_printing_risk", "refit_failed")
                    and not r_item.merged_member_blocks
                    and bid not in merged_member_to_rep
                    and bid not in merged_plan_by_rep_id
                    and bid not in both_fallback_ids
                    and bid not in phase1_overflow_fallback_ids
                }
                def _probe_joint_fallback_candidate(
                    fb_blk: Block,
                    reason_tag: str,
                    fb_iss_id: str,
                    *,
                    allow_large_b_rescue: bool = False,
                    diag_out: dict[str, Any] | None = None,
                ) -> tuple[_ProvisionalTypesetItem, str, str] | None:
                    pre_st = pre_typeset_state_by_id.get(fb_blk.id)
                    if pre_st is None or not fb_blk.effective_translation:
                        if diag_out is not None:
                            diag_out["joint_rescue_pool_excluded_reason"] = (
                                "missing_pre_typeset_state"
                                if pre_st is None
                                else "missing_effective_translation"
                            )
                        return None
                    probe_blk = fb_blk.model_copy(
                        update={
                            "status": pre_st[0],
                            "translation_provenance": pre_st[1],
                            "warnings": [w for w in pre_st[2] if w not in TYPESETTING_ISSUE_CODES],
                        }
                    )
                    sib_eval, sib_err = _evaluate_intrinsic_block(probe_blk)
                    if sib_eval is None or sib_err is not None:
                        if diag_out is not None:
                            diag_out["joint_rescue_pool_excluded_reason"] = "probe_intrinsic_error"
                            if sib_err is not None:
                                diag_out["probe_intrinsic_code"] = sib_err[0]
                        return None
                    sib_fb_em = 1.20 if fb_blk.split_role == "bottom" else 0.95
                    sib_vs_em = 0.15 if fb_blk.split_role == "top" else 0.45
                    sib_sz, sib_lines, sib_fits = fit_japanese_text_in_bbox(
                        text=sib_eval.render_ready_text,
                        bbox=fb_blk.bbox,
                        initial_font_size=sib_eval.fit_initial_font,
                        min_font_size=job_config.min_font_size_pt,
                        ja_font=ja_font_obj,
                        math_font=math_font_obj,
                        inline_math_spans=sib_eval.active_math_spans,
                        first_baseline_em=sib_fb_em,
                        vertical_slack_em=sib_vs_em,
                        symbol_font=symbol_font_obj,
                        source_font_size=sib_eval.source_ref_font_size,
                    )
                    sib_lhf = 1.32
                    if (
                        not sib_fits
                        or _has_broken_nested_math(fb_blk, sib_eval.render_ready_text, sib_lines)
                    ) and allow_large_b_rescue and fb_blk.semantic_category != "section_heading":
                        best_probe_b1: tuple[float, list[str], float] | None = None
                        for lhf in _LARGE_PARAGRAPH_COMPRESSED_LINE_HEIGHTS:
                            c_sz, c_lines, c_fits = fit_japanese_text_in_bbox(
                                text=sib_eval.render_ready_text,
                                bbox=fb_blk.bbox,
                                initial_font_size=sib_eval.fit_initial_font,
                                min_font_size=job_config.min_font_size_pt,
                                ja_font=ja_font_obj,
                                math_font=math_font_obj,
                                inline_math_spans=sib_eval.active_math_spans,
                                first_baseline_em=sib_fb_em,
                                vertical_slack_em=sib_vs_em,
                                symbol_font=symbol_font_obj,
                                source_font_size=sib_eval.source_ref_font_size,
                                line_height_factor=lhf,
                            )
                            if (
                                c_fits
                                and c_sz + 1e-6 >= sib_eval.effective_min_font
                                and not _has_broken_nested_math(
                                    fb_blk, sib_eval.render_ready_text, c_lines
                                )
                            ):
                                if best_probe_b1 is None or (c_sz, lhf) > (
                                    best_probe_b1[0],
                                    best_probe_b1[2],
                                ):
                                    best_probe_b1 = (c_sz, c_lines, lhf)
                        if best_probe_b1 is not None:
                            sib_sz, sib_lines, sib_fits, sib_lhf = (
                                best_probe_b1[0],
                                best_probe_b1[1],
                                True,
                                best_probe_b1[2],
                            )
                        else:
                            r_floor = min(
                                sib_eval.effective_min_font,
                                max(
                                    _LARGE_PARAGRAPH_RESCUE_MIN_FONT_FLOOR_PT,
                                    float(job_config.min_font_size_pt) - 1.0,
                                ),
                            )
                            if r_floor < sib_eval.effective_min_font - 1e-6:
                                best_probe_b2: tuple[float, list[str], float] | None = None
                                for lhf in (1.32, *_LARGE_PARAGRAPH_COMPRESSED_LINE_HEIGHTS):
                                    r_sz, r_lines, r_fits = fit_japanese_text_in_bbox(
                                        text=sib_eval.render_ready_text,
                                        bbox=fb_blk.bbox,
                                        initial_font_size=sib_eval.fit_initial_font,
                                        min_font_size=r_floor,
                                        ja_font=ja_font_obj,
                                        math_font=math_font_obj,
                                        inline_math_spans=sib_eval.active_math_spans,
                                        first_baseline_em=sib_fb_em,
                                        vertical_slack_em=sib_vs_em,
                                        symbol_font=symbol_font_obj,
                                        source_font_size=sib_eval.source_ref_font_size,
                                        line_height_factor=lhf,
                                    )
                                    if (
                                        r_fits
                                        and r_sz + 1e-6 >= r_floor
                                        and not _has_broken_nested_math(
                                            fb_blk, sib_eval.render_ready_text, r_lines
                                        )
                                    ):
                                        if best_probe_b2 is None or (r_sz, lhf) > (
                                            best_probe_b2[0],
                                            best_probe_b2[2],
                                        ):
                                            best_probe_b2 = (r_sz, r_lines, lhf)
                                if best_probe_b2 is not None:
                                    sib_sz, sib_lines, sib_fits, sib_lhf = (
                                        best_probe_b2[0],
                                        best_probe_b2[1],
                                        True,
                                        best_probe_b2[2],
                                    )
                    broken_math = _has_broken_nested_math(
                        fb_blk, sib_eval.render_ready_text, sib_lines
                    )
                    if not sib_fits or broken_math:
                        if diag_out is not None:
                            if not sib_fits:
                                diag_out["joint_rescue_pool_excluded_reason"] = "probe_fit_failed"
                                diag_out["probe_fitted_size_pt"] = sib_sz
                                diag_out["probe_min_font_size_pt"] = round(
                                    sib_eval.effective_min_font, 2
                                )
                            else:
                                diag_out["joint_rescue_pool_excluded_reason"] = (
                                    "probe_broken_nested_math"
                                )
                        return None
                    if sib_eval.active_math_spans and not fb_blk.inline_math_spans:
                        fb_blk.inline_math_spans = list(probe_blk.inline_math_spans)
                    return (
                        _ProvisionalTypesetItem(
                            blk=fb_blk,
                            fitted_size=sib_sz,
                            wrapped_lines=sib_lines,
                            active_math_spans=sib_eval.active_math_spans,
                            fit_bbox=list(fb_blk.bbox),
                            first_baseline_em=sib_fb_em,
                            vertical_slack_em=sib_vs_em,
                            trimmed_top=False,
                            trimmed_bot=False,
                            orig_bbox=list(fb_blk.bbox),
                            render_ready_text=sib_eval.render_ready_text,
                            fit_initial_font=sib_eval.fit_initial_font,
                            phase1_fitted_size=sib_sz,
                            effective_min_font=sib_eval.effective_min_font,
                            source_ref_font_size=sib_eval.source_ref_font_size,
                            precheck0_obstacle_boxes=[
                                list(lb) for lb in loser_bboxes_by_winner.get(fb_blk.id, [])
                            ],
                            line_height_factor=sib_lhf,
                            dropped_ctrl_records=list(sib_eval.dropped_ctrl_records),
                        ),
                        reason_tag,
                        fb_iss_id,
                    )

                for sib_bid, sib_iss_id in precheck0_sibling_fallback_info.items():
                    if sib_bid in joint_candidates_by_id:
                        continue
                    sib_blk = block_by_id_page.get(sib_bid)
                    if sib_blk is None:
                        continue
                    if (
                        not _is_large_paragraph_bbox(sib_blk.bbox)
                        or sib_blk.semantic_category == "section_heading"
                        or (sib_blk.parent_block_id is None and sib_blk.split_spec_id is None)
                    ):
                        continue
                    probed = _probe_joint_fallback_candidate(
                        sib_blk, "precheck0_sibling", sib_iss_id
                    )
                    if probed is not None:
                        joint_candidates_by_id[sib_bid] = probed

                def _joint_sort_key(
                    cand_tuple: tuple[_ProvisionalTypesetItem, str, str],
                ) -> tuple[float, float, float, float, str]:
                    bb = cand_tuple[0].blk.bbox
                    return (
                        round(float(bb[1]), 3),
                        round(float(bb[0]), 3),
                        round(float(bb[3]), 3),
                        round(float(bb[2]), 3),
                        cand_tuple[0].blk.id,
                    )

                eligible_joint_ids = sorted(
                    joint_candidates_by_id.keys(),
                    key=lambda bid: _joint_sort_key(joint_candidates_by_id[bid]),
                )
                joint_groups: list[list[str]] = []
                assigned_primary: set[str] = set()
                if len(eligible_joint_ids) >= 2:
                    n_el = len(eligible_joint_ids)
                    uf_parent = list(range(n_el))

                    def _uf_find(x: int) -> int:
                        while uf_parent[x] != x:
                            uf_parent[x] = uf_parent[uf_parent[x]]
                            x = uf_parent[x]
                        return x

                    def _uf_union(a: int, b: int) -> None:
                        ra, rb = _uf_find(a), _uf_find(b)
                        if ra != rb:
                            uf_parent[rb] = ra

                    # Primary grouping: shared non-None split_spec_id or parent_block_id
                    for ia in range(n_el):
                        ba = joint_candidates_by_id[eligible_joint_ids[ia]][0].blk
                        for ib in range(ia + 1, n_el):
                            bb = joint_candidates_by_id[eligible_joint_ids[ib]][0].blk
                            if (
                                (ba.split_spec_id is not None and ba.split_spec_id == bb.split_spec_id)
                                or (ba.parent_block_id is not None and ba.parent_block_id == bb.parent_block_id)
                            ):
                                _uf_union(ia, ib)

                    primary_comps_map: dict[int, list[str]] = {}
                    for idx_e, eid in enumerate(eligible_joint_ids):
                        primary_comps_map.setdefault(_uf_find(idx_e), []).append(eid)

                    for comp_ids in primary_comps_map.values():
                        if len(comp_ids) >= 2:
                            joint_groups.append(comp_ids)
                            assigned_primary.update(comp_ids)

                # Secondary grouping (seeded by remaining Phase 2 rejected blocks):
                # transitive closure over x-overlap >= 70% of narrower width and y-overlap > 0
                # including eligible fallback blocks (any height, with translation, including
                # TRANSLATED_BLOCK_OVERLAP_FALLBACK) and one-sided Pre-check 0 losers
                # (`one_sided_loser_ids`) whose winner(s) belong to the same joint rescue group,
                # while excluding glyph/overflow fallbacks, merged fragments, and losers whose
                # winner(s) lie outside the group.
                phase2_seed_ids = [
                    eid
                    for eid in eligible_joint_ids
                    if eid not in assigned_primary and eid in phase2_rejected_info
                ]
                pre_joint_approved_ids: set[str] = {
                    it.blk.id for it in approved_typeset_items
                }

                def _loser_winners_compatible(
                    winner_ids: set[str] | None,
                    target_group_ids: set[str],
                ) -> bool:
                    """Return True when winners mix in-group members with optional approved blocks."""
                    return bool(
                        winner_ids
                        and (winner_ids & target_group_ids)
                        and winner_ids.issubset(target_group_ids | pre_joint_approved_ids)
                    )

                def _sib_colliding_winners_for(blk_obj: Block) -> set[str]:
                    return {
                        pid
                        for pid in colliding_block_ids.get(blk_obj.id, set())
                        if pid in both_fallback_ids
                        and pid in block_by_id_page
                        and _overlap_keep_sort_key(block_by_id_page[pid])
                        < _overlap_keep_sort_key(blk_obj)
                    }

                effective_winners_by_loser: dict[str, set[str]] = {
                    lid: set(wids) for lid, wids in winners_by_loser.items()
                }
                if joint_groups or phase2_seed_ids:
                    issues_by_id_sec = {iss_cur.id: iss_cur for iss_cur in issues}
                    fallback_issue_by_block: dict[str, str] = {}
                    for iss_cur in issues:
                        if iss_cur.fallback_applied and iss_cur.block_id:
                            fallback_issue_by_block[iss_cur.block_id] = iss_cur.id

                    _sec_excluded_warnings = (
                        "TYPESETTING_OVERFLOW_FALLBACK",
                        "UNRENDERABLE_GLYPH_FALLBACK",
                        "UNRESOLVED_PLACEHOLDER_FALLBACK",
                        "AMBIGUOUS_INLINE_MATH_FALLBACK",
                        "UNREPRESENTABLE_DEEP_NESTED_MATH_FALLBACK",
                        "INLINE_MATH_HIERARCHY_FALLBACK",
                    )
                    sec_non_loser_by_id: dict[str, tuple[_ProvisionalTypesetItem, str, str]] = {}
                    eligible_loser_by_id: dict[str, tuple[_ProvisionalTypesetItem, str, str]] = {}
                    for b_cand in page_blocks:
                        if (
                            b_cand.id in assigned_primary
                            or b_cand.status != BlockStatus.FALLBACK_ORIGINAL
                            or b_cand.id not in pre_typeset_state_by_id
                            or not b_cand.effective_translation
                        ):
                            continue
                        if (
                            b_cand.id in phase1_overflow_fallback_ids
                            or b_cand.id in intrinsic_error_fallback_ids
                            or b_cand.id in expanded_collision_cancelled_ids
                            or b_cand.id in merged_member_to_rep
                            or b_cand.id in merged_plan_by_rep_id
                            or any(w in b_cand.warnings for w in _sec_excluded_warnings)
                        ):
                            continue
                        if b_cand.id in phase2_rejected_info:
                            _, r_reason, r_iss_id = phase2_rejected_info[b_cand.id]
                            if r_reason == "overbar_protected_overlap":
                                continue
                            sib_winners = _sib_colliding_winners_for(b_cand)
                            if not sib_winners:
                                if (
                                    r_reason == "no_free_y_interval"
                                    and b_cand.id not in joint_candidates_by_id
                                ):
                                    nf_probe_diag: dict[str, Any] = {}
                                    probed_nf = _probe_joint_fallback_candidate(
                                        b_cand,
                                        "secondary_fallback",
                                        r_iss_id,
                                        allow_large_b_rescue=True,
                                        diag_out=nf_probe_diag,
                                    )
                                    if probed_nf is not None:
                                        sec_non_loser_by_id[b_cand.id] = probed_nf
                                    elif nf_probe_diag:
                                        r_iss_obj = issues_by_id_sec.get(r_iss_id)
                                        if r_iss_obj is not None:
                                            r_iss_obj.details.update(nf_probe_diag)
                                continue
                            sib_probe_diag: dict[str, Any] = {}
                            probed_sib_loser = joint_candidates_by_id.get(
                                b_cand.id
                            ) or _probe_joint_fallback_candidate(
                                b_cand,
                                "precheck0_sibling_loser",
                                r_iss_id,
                                allow_large_b_rescue=True,
                                diag_out=sib_probe_diag,
                            )
                            if probed_sib_loser is not None:
                                eligible_loser_by_id[b_cand.id] = probed_sib_loser
                                effective_winners_by_loser[b_cand.id] = sib_winners
                            elif sib_probe_diag:
                                r_iss_obj = issues_by_id_sec.get(r_iss_id)
                                if r_iss_obj is not None:
                                    r_iss_obj.details.update(sib_probe_diag)
                            continue
                        if b_cand.id in joint_candidates_by_id:
                            probed_cand = joint_candidates_by_id[b_cand.id]
                        else:
                            fb_iss_id = (
                                precheck0_sibling_fallback_info.get(b_cand.id)
                                or precheck0_winner_fallback_info.get(b_cand.id)
                                or phase1_overlap_winner_fallback_info.get(b_cand.id)
                                or fallback_issue_by_block.get(b_cand.id)
                            )
                            if fb_iss_id is None:
                                continue
                            cand_probe_diag: dict[str, Any] = {}
                            probed_cand = _probe_joint_fallback_candidate(
                                b_cand,
                                "secondary_fallback",
                                fb_iss_id,
                                allow_large_b_rescue=True,
                                diag_out=cand_probe_diag,
                            )
                            if probed_cand is None:
                                if cand_probe_diag:
                                    fb_iss_obj = issues_by_id_sec.get(fb_iss_id)
                                    if fb_iss_obj is not None:
                                        fb_iss_obj.details.update(cand_probe_diag)
                                continue
                        if b_cand.id in one_sided_loser_ids:
                            eligible_loser_by_id[b_cand.id] = probed_cand
                            cur_w = effective_winners_by_loser.get(b_cand.id, set())
                            if cur_w and cur_w.issubset(pre_joint_approved_ids):
                                sib_winners = _sib_colliding_winners_for(b_cand)
                                if sib_winners:
                                    effective_winners_by_loser[b_cand.id] = cur_w | sib_winners
                        else:
                            sec_non_loser_by_id[b_cand.id] = probed_cand

                    # Allow primary joint groups to incorporate connected eligible one-sided
                    # losers whose winner(s) belong to that group (or approved external blocks).
                    if joint_groups and eligible_loser_by_id:
                        for idx_grp, comp_ids in enumerate(joint_groups):
                            comp_id_set = set(comp_ids)
                            cand_losers = [
                                lid
                                for lid in eligible_loser_by_id
                                if _loser_winners_compatible(
                                    effective_winners_by_loser.get(lid),
                                    comp_id_set,
                                )
                            ]
                            if not cand_losers:
                                continue
                            prim_pool_by_id: dict[str, tuple[_ProvisionalTypesetItem, str, str]] = {
                                cid: joint_candidates_by_id[cid] for cid in comp_ids
                            }
                            for lid in cand_losers:
                                prim_pool_by_id[lid] = eligible_loser_by_id[lid]
                            prim_nodes = sorted(
                                prim_pool_by_id.keys(),
                                key=lambda bid: _joint_sort_key(prim_pool_by_id[bid]),
                            )
                            prim_comps = _connected_components_by_joint_overlap(
                                prim_nodes,
                                {nid: prim_pool_by_id[nid][0].blk for nid in prim_nodes},
                                pre_merged_ids=comp_ids,
                            )
                            anchor_id = comp_ids[0]
                            anchor_comp = next(
                                (c for c in prim_comps if anchor_id in c),
                                list(comp_ids),
                            )
                            cand_loser_set = set(cand_losers)
                            added_losers = [
                                lid for lid in anchor_comp if lid in cand_loser_set
                            ]
                            if added_losers:
                                for lid in added_losers:
                                    joint_candidates_by_id[lid] = eligible_loser_by_id.pop(lid)
                                    assigned_primary.add(lid)
                                joint_groups[idx_grp] = anchor_comp

                phase2_seed_ids = [
                    eid for eid in phase2_seed_ids if eid not in assigned_primary
                ]
                if phase2_seed_ids:
                    phase2_seed_set = set(phase2_seed_ids)
                    sec_pool_by_id: dict[str, tuple[_ProvisionalTypesetItem, str, str]] = {
                        eid: joint_candidates_by_id[eid] for eid in phase2_seed_ids
                    }
                    sec_pool_by_id.update(sec_non_loser_by_id)
                    non_loser_pool_ids = set(sec_pool_by_id.keys())
                    active_sec_by_id: dict[str, tuple[_ProvisionalTypesetItem, str, str]] = dict(
                        sec_pool_by_id
                    )
                    for lid, l_cand in eligible_loser_by_id.items():
                        if _loser_winners_compatible(
                            effective_winners_by_loser.get(lid),
                            non_loser_pool_ids,
                        ):
                            active_sec_by_id[lid] = l_cand

                    final_sec_comps: list[list[str]] = []
                    while len(active_sec_by_id) >= 2:
                        sec_node_ids = sorted(
                            active_sec_by_id.keys(),
                            key=lambda bid: _joint_sort_key(active_sec_by_id[bid]),
                        )
                        sec_comps = _connected_components_by_joint_overlap(
                            sec_node_ids,
                            {nid: active_sec_by_id[nid][0].blk for nid in sec_node_ids},
                        )

                        valid_comps: list[list[str]] = []
                        invalid_loser_ids: set[str] = set()
                        for comp_ids in sec_comps:
                            comp_set = set(comp_ids)
                            has_seed = len(comp_ids) >= 2 and any(
                                cid in phase2_seed_set for cid in comp_ids
                            )
                            for cid in comp_ids:
                                if cid in one_sided_loser_ids or (
                                    cid in eligible_loser_by_id
                                    and cid not in phase2_seed_set
                                ):
                                    w_ids = effective_winners_by_loser.get(cid, set())
                                    if not has_seed or not _loser_winners_compatible(
                                        w_ids, comp_set
                                    ):
                                        invalid_loser_ids.add(cid)
                            if has_seed:
                                valid_comps.append(comp_ids)

                        if not invalid_loser_ids:
                            final_sec_comps = valid_comps
                            break
                        for bad_lid in invalid_loser_ids:
                            active_sec_by_id.pop(bad_lid, None)

                    for comp_ids in final_sec_comps:
                        for cid in comp_ids:
                            if cid not in joint_candidates_by_id:
                                joint_candidates_by_id[cid] = active_sec_by_id[cid]
                        joint_groups.append(comp_ids)

                if joint_groups:
                    # Sort groups deterministically by their first member's geometry/id
                    joint_groups.sort(
                        key=lambda grp: _joint_sort_key(joint_candidates_by_id[grp[0]])
                    )

                    converged_protected_entries = list(protected_entries)
                    approved_joint_member_ids: set[str] = set()
                    removed_issue_ids: set[str] = set()
                    issues_by_id_map = {iss.id: iss for iss in issues}

                    def _mark_joint_rejection(
                        target_grp_ids: Sequence[str],
                        gate_reason: str,
                        rejected_span: dict[str, Any] | None = None,
                    ) -> None:
                        grp_ids_list = list(target_grp_ids)
                        for jbid in target_grp_ids:
                            j_iss = issues_by_id_map.get(joint_candidates_by_id[jbid][2])
                            if j_iss is not None:
                                j_iss.details["joint_rescue_rejected_reason"] = gate_reason
                                j_iss.details["joint_group_block_ids"] = grp_ids_list
                                if rejected_span is not None:
                                    j_iss.details["joint_rescue_rejected_span"] = dict(
                                        rejected_span
                                    )

                    for grp_ids in joint_groups:
                        grp_id_set = set(grp_ids)
                        grp_items_orig = [joint_candidates_by_id[bid][0] for bid in grp_ids]
                        grp_eval_prot_entries = [
                            pe
                            for pe in converged_protected_entries
                            if pe.source_block_id not in grp_id_set
                        ]
                        grp_eval_prot_boxes = [pe.bbox for pe in grp_eval_prot_entries]
                        external_approved_fit_boxes = [
                            list(app_it.fit_bbox)
                            for app_it in approved_typeset_items
                            if app_it.blk.id not in grp_id_set
                        ]
                        joint_gid = f"joint-{p_idx}-{grp_ids[0]}"
                        candidate_grp_items, gate_reason, rejected_span = (
                            _evaluate_joint_rescue_group(
                                src_page=src_page,
                                joint_gid=joint_gid,
                                grp_ids=grp_ids,
                                grp_items_orig=grp_items_orig,
                                grp_eval_prot_entries=grp_eval_prot_entries,
                                external_approved_fit_boxes=external_approved_fit_boxes,
                                try_refit_fn=lambda it, cb, fb_em, vs_em, mbs: _try_phase2_refit_with_rescue(
                                    it,
                                    cb,
                                    fb_em,
                                    vs_em,
                                    mbs,
                                    allow_non_large_b_rescue=True,
                                ),
                                reconcile_rescue_details_fn=_reconcile_rescue_details_after_trim,
                            )
                        )
                        if gate_reason is not None or candidate_grp_items is None:
                            _mark_joint_rejection(
                                grp_ids,
                                gate_reason or "refit_failed",
                                rejected_span=rejected_span,
                            )
                            continue

                        # Entire group approved: restore pre-Phase-2 block metadata and stage for drawing
                        group_eval_protected_boxes_by_group[joint_gid] = grp_eval_prot_boxes
                        approved_joint_member_ids.update(grp_id_set)
                        for bid in grp_ids:
                            removed_issue_ids.add(joint_candidates_by_id[bid][2])
                            pre_state = pre_phase2_state_by_id.get(bid) or pre_typeset_state_by_id.get(bid)
                            blk_obj = joint_candidates_by_id[bid][0].blk
                            if pre_state is not None:
                                blk_obj.status = pre_state[0]
                                blk_obj.translation_provenance = pre_state[1]
                                blk_obj.warnings = [
                                    w
                                    for w in pre_state[2]
                                    if w not in TYPESETTING_ISSUE_CODES or w == "CONTROL_CHAR_DROPPED"
                                ]
                                blk_obj.fitted_font_size_pt = pre_state[3]
                        for c_item in candidate_grp_items:
                            c_item.blk.fitted_font_size_pt = c_item.fitted_size
                            if c_item.dropped_ctrl_records:
                                dropped_cps = [
                                    rec["codepoint"] for rec in c_item.dropped_ctrl_records
                                ]
                                if "CONTROL_CHAR_DROPPED" not in c_item.blk.warnings:
                                    c_item.blk.warnings.append("CONTROL_CHAR_DROPPED")
                                issues.append(
                                    ValidationIssue(
                                        id=f"iss-{uuid.uuid4().hex[:10]}",
                                        job_id=job_id,
                                        document_id=document.id,
                                        page_index=p_idx,
                                        block_id=c_item.blk.id,
                                        bbox=c_item.blk.bbox,
                                        code="CONTROL_CHAR_DROPPED",
                                        severity=IssueSeverity.WARNING,
                                        message=(
                                            f"空白に隣接する未マップ制御文字（{', '.join(dropped_cps)}）を除去して組版しました。"
                                        ),
                                        details={
                                            "dropped_codepoints": dropped_cps,
                                            "dropped_chars": c_item.dropped_ctrl_records,
                                        },
                                        fallback_applied=False,
                                    )
                                )
                        approved_typeset_items.extend(candidate_grp_items)

                    if approved_joint_member_ids:
                        protected_entries = [
                            pe
                            for pe in protected_entries
                            if pe.source_block_id not in approved_joint_member_ids
                        ]
                        issues = [iss for iss in issues if iss.id not in removed_issue_ids]

                approved_ids = {it.blk.id for it in approved_typeset_items}
                protected_boxes = [pe.bbox for pe in protected_entries]

                for item in approved_typeset_items:
                    item.blk.fitted_font_size_pt = item.fitted_size
                    if item.merged_member_blocks:
                        merged_ids = [mb.id for mb in item.merged_member_blocks]
                        union_box = list(item.merged_union_bbox or item.orig_bbox)
                        for m_blk in item.merged_member_blocks:
                            m_blk.fitted_font_size_pt = item.fitted_size
                            if "MERGED_FRAGMENT_RENDER" not in m_blk.warnings:
                                m_blk.warnings.append("MERGED_FRAGMENT_RENDER")
                            is_rep = m_blk.id == item.blk.id
                            issues.append(
                                ValidationIssue(
                                    id=f"iss-{uuid.uuid4().hex[:10]}",
                                    job_id=job_id,
                                    document_id=document.id,
                                    page_index=p_idx,
                                    block_id=m_blk.id,
                                    bbox=m_blk.bbox,
                                    code="MERGED_FRAGMENT_RENDER",
                                    severity=IssueSeverity.WARNING,
                                    message=(
                                        f"重なる翻訳断片（{merged_ids}）を統合矩形（union）で代表ブロック（{item.blk.id}）として一括描画しました。"
                                        if is_rep
                                        else f"代表ブロック（{item.blk.id}）に統合して描画済みとして処理しました（対象断片: {merged_ids}）。"
                                    ),
                                    details={
                                        "representative_block_id": item.blk.id,
                                        "merged_block_ids": merged_ids,
                                        "union_bbox": union_box,
                                        "render_bbox": list(item.fit_bbox),
                                        "role": "representative" if is_rep else "fragment",
                                        "excluded_duplicate_block_ids": list(
                                            item.merged_excluded_dup_ids
                                        ),
                                    },
                                    fallback_applied=False,
                                )
                            )
                    has_top_seam = (
                        item.seam_top_partner_id is not None
                        and item.seam_top_partner_id in approved_ids
                    )
                    has_bot_seam = (
                        item.seam_bot_partner_id is not None
                        and item.seam_bot_partner_id in approved_ids
                    )
                    if has_top_seam or has_bot_seam:
                        if "OVERLAP_SEAM_SPLIT" not in item.blk.warnings:
                            item.blk.warnings.append("OVERLAP_SEAM_SPLIT")
                        if has_top_seam and has_bot_seam:
                            seam_msg = (
                                f"重複する翻訳チェーン（上: {item.seam_top_partner_id} at y={item.seam_top_y}, "
                                f"下: {item.seam_bot_partner_id} at y={item.seam_bot_y}）を重なり帯中心で分割して組版しました。"
                            )
                            seam_details: dict[str, Any] = {
                                "partner_block_ids": [
                                    item.seam_top_partner_id,
                                    item.seam_bot_partner_id,
                                ],
                                "seam_top_y": item.seam_top_y,
                                "seam_bot_y": item.seam_bot_y,
                                "seam_role": "middle",
                                "trimmed_bbox": list(item.fit_bbox),
                            }
                        elif has_bot_seam:
                            seam_msg = (
                                f"重複する翻訳ペア（相手: {item.seam_bot_partner_id}）を重なり帯中心y={item.seam_bot_y}で"
                                "上下に分割して両方組版しました。"
                            )
                            seam_details = {
                                "partner_block_id": item.seam_bot_partner_id,
                                "seam_y": item.seam_bot_y,
                                "seam_role": "top",
                                "trimmed_bbox": list(item.fit_bbox),
                            }
                        else:
                            seam_msg = (
                                f"重複する翻訳ペア（相手: {item.seam_top_partner_id}）を重なり帯中心y={item.seam_top_y}で"
                                "上下に分割して両方組版しました。"
                            )
                            seam_details = {
                                "partner_block_id": item.seam_top_partner_id,
                                "seam_y": item.seam_top_y,
                                "seam_role": "bottom",
                                "trimmed_bbox": list(item.fit_bbox),
                            }
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job_id,
                                document_id=document.id,
                                page_index=p_idx,
                                block_id=item.blk.id,
                                bbox=item.blk.bbox,
                                code="OVERLAP_SEAM_SPLIT",
                                severity=IssueSeverity.WARNING,
                                message=seam_msg,
                                details=seam_details,
                                fallback_applied=False,
                            )
                        )
                    if item.heading_rescue_details is not None:
                        if "HEADING_OVERFLOW_RESCUED" not in item.blk.warnings:
                            item.blk.warnings.append("HEADING_OVERFLOW_RESCUED")
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job_id,
                                document_id=document.id,
                                page_index=p_idx,
                                block_id=item.blk.id,
                                bbox=item.blk.bbox,
                                code="HEADING_OVERFLOW_RESCUED",
                                severity=IssueSeverity.WARNING,
                                message=(
                                    "節見出しの枠内収容のため領域拡張または見出し専用フォント下限で組版しました。"
                                ),
                                details=dict(item.heading_rescue_details),
                                fallback_applied=False,
                            )
                        )
                    if item.paragraph_expand_details is not None:
                        if "PARAGRAPH_OVERFLOW_EXPANDED" not in item.blk.warnings:
                            item.blk.warnings.append("PARAGRAPH_OVERFLOW_EXPANDED")
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job_id,
                                document_id=document.id,
                                page_index=p_idx,
                                block_id=item.blk.id,
                                bbox=item.blk.bbox,
                                code="PARAGRAPH_OVERFLOW_EXPANDED",
                                severity=IssueSeverity.WARNING,
                                message="本文段落の枠内収容のため下方向へ領域拡張して組版しました。",
                                details=dict(item.paragraph_expand_details),
                                fallback_applied=False,
                            )
                        )
                    if item.paragraph_rescue_details is not None:
                        if "PARAGRAPH_OVERFLOW_RESCUED" not in item.blk.warnings:
                            item.blk.warnings.append("PARAGRAPH_OVERFLOW_RESCUED")
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job_id,
                                document_id=document.id,
                                page_index=p_idx,
                                block_id=item.blk.id,
                                bbox=item.blk.bbox,
                                code="PARAGRAPH_OVERFLOW_RESCUED",
                                severity=IssueSeverity.WARNING,
                                message=(
                                    "本文大段落の枠内収容のため行間圧縮または緩和フォント下限で組版しました。"
                                ),
                                details=dict(item.paragraph_rescue_details),
                                fallback_applied=False,
                            )
                        )
                    if item.was_protected_trimmed or item.joint_group_id is not None:
                        if "PROTECTED_OVERLAP_TRIMMED" not in item.blk.warnings:
                            item.blk.warnings.append("PROTECTED_OVERLAP_TRIMMED")
                        issues.append(
                            ValidationIssue(
                                id=f"iss-{uuid.uuid4().hex[:10]}",
                                job_id=job_id,
                                document_id=document.id,
                                page_index=p_idx,
                                block_id=item.blk.id,
                                bbox=item.blk.bbox,
                                code="PROTECTED_OVERLAP_TRIMMED",
                                severity=IssueSeverity.WARNING,
                                message=(
                                    "保護対象（数式・図・フォールバック領域）との重複帯をトリムして再組版しました。"
                                ),
                                details=dict(item.protected_overlap_details),
                                fallback_applied=False,
                            )
                        )

                if approved_typeset_items:
                    # Redact ONLY the approved translated text bounding boxes while preserving 100% of images & vector line art
                    for item in approved_typeset_items:
                        item_prot_boxes = (
                            group_eval_protected_boxes_by_group[item.joint_group_id]
                            if item.joint_group_id is not None
                            else protected_boxes
                        )
                        clamped_rect = _compute_clamped_redaction_rect(
                            item.fit_bbox, item_prot_boxes
                        )
                        if clamped_rect is not None:
                            rx0, ry0, rx1, ry1 = clamped_rect
                            if item.merged_member_blocks:
                                safe_rects = _subtract_protected_boxes(
                                    [rx0, ry0, rx1, ry1],
                                    item_prot_boxes,
                                    margin=1.0,
                                )
                                for sx0, sy0, sx1, sy1 in safe_rects:
                                    mpage.add_redact_annot(
                                        pymupdf.Rect(sx0, sy0, sx1, sy1),
                                        fill=(1, 1, 1),
                                    )
                            else:
                                rect = pymupdf.Rect(rx0, ry0, rx1, ry1)
                                mpage.add_redact_annot(rect, fill=(1, 1, 1))
                    mpage.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_NONE,
                        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                    )
                    _restore_elided_separation_scn(out_doc, mpage)

                    # Clear any inline radical vinculum bar from the original English position
                    # and draw trim-band whiteout rects for outside-protected-box own spans,
                    # subtracting item_prot_boxes so adjacent protected glyphs/lines are never erased.
                    for item in approved_typeset_items:
                        item_prot_boxes = (
                            group_eval_protected_boxes_by_group[item.joint_group_id]
                            if item.joint_group_id is not None
                            else protected_boxes
                        )
                        for mspan in item.active_math_spans:
                            if mspan.orig_overbar_bbox and len(mspan.orig_overbar_bbox) == 4:
                                ox0, oy0, ox1, oy1 = (
                                    float(mspan.orig_overbar_bbox[0]),
                                    float(mspan.orig_overbar_bbox[1]),
                                    float(mspan.orig_overbar_bbox[2]),
                                    float(mspan.orig_overbar_bbox[3]),
                                )
                                white_rects = _subtract_protected_boxes(
                                    [ox0 - 0.5, oy0 - 1.0, ox1 + 0.5, oy1 + 1.0],
                                    item_prot_boxes,
                                    margin=0.25,
                                )
                                for wx0, wy0, wx1, wy1 in white_rects:
                                    mpage.draw_rect(
                                        pymupdf.Rect(wx0, wy0, wx1, wy1),
                                        color=None,
                                        fill=(1, 1, 1),
                                        overlay=True,
                                    )
                        for wr in item.trim_whiteout_rects:
                            final_white_rects = _subtract_protected_boxes(
                                [float(wr[0]), float(wr[1]), float(wr[2]), float(wr[3])],
                                item_prot_boxes,
                                margin=0.25,
                            )
                            for wx0, wy0, wx1, wy1 in final_white_rects:
                                mpage.draw_rect(
                                    pymupdf.Rect(wx0, wy0, wx1, wy1),
                                    color=None,
                                    fill=(1, 1, 1),
                                    overlay=True,
                                )

                    page_line_plans: list[
                        tuple[
                            Block,
                            float,
                            list[float],
                            float,
                            float,
                            list[
                                tuple[
                                    list[tuple[str, pymupdf.Font | None, str, float, float, float]],
                                    list[tuple[float, float, float, float]],
                                ]
                            ],
                        ]
                    ] = []
                    uses_symbol_font = False
                    for item in approved_typeset_items:
                        blk_plans = []
                        for line_str in item.wrapped_lines:
                            styled_runs, overbars, _, _, _ = _build_styled_line_plan(
                                line_str=line_str,
                                font_size_pt=item.fitted_size,
                                ja_font_tag=ja_font_tag,
                                ja_font=ja_font_obj,
                                math_font_tag=math_font_tag,
                                math_font=math_font_obj,
                                inline_math_spans=item.active_math_spans,
                                symbol_font_tag=symbol_font_tag,
                                symbol_font=symbol_font_obj,
                            )
                            if symbol_font_tag and any(
                                r_tag == symbol_font_tag for r_tag, *_ in styled_runs
                            ):
                                uses_symbol_font = True
                            blk_plans.append((styled_runs, overbars))
                        page_line_plans.append(
                            (
                                item.blk,
                                item.fitted_size,
                                item.fit_bbox,
                                item.first_baseline_em,
                                item.line_height_factor,
                                blk_plans,
                            )
                        )

                    if font_path and font_path.exists():
                        mpage.insert_font(fontname=ja_font_tag, fontfile=str(font_path))
                    else:
                        mpage.insert_font(fontname=ja_font_tag, fontbuffer=None)
                    if math_font_tag and math_font_path and Path(math_font_path).exists():
                        mpage.insert_font(fontname=math_font_tag, fontfile=str(math_font_path))
                    if (
                        uses_symbol_font
                        and symbol_font_tag
                        and symbol_font_path
                        and Path(symbol_font_path).is_file()
                    ):
                        mpage.insert_font(fontname=symbol_font_tag, fontfile=str(symbol_font_path))

                    for (
                        blk,
                        fitted_size,
                        fit_bbox,
                        first_baseline_em,
                        item_lhf,
                        blk_plans,
                    ) in page_line_plans:
                        line_height = fitted_size * item_lhf
                        cursor_y = fit_bbox[1] + fitted_size * first_baseline_em
                        base_x = float(fit_bbox[0])
                        for styled_runs, overbars in blk_plans:
                            for r_tag, _r_font, r_text, x_off, y_off, r_fs in styled_runs:
                                mpage.insert_text(
                                    pymupdf.Point(base_x + x_off, cursor_y + y_off),
                                    r_text,
                                    fontsize=r_fs,
                                    fontname=r_tag,
                                    color=(0, 0, 0),
                                    overlay=True,
                                )
                            for bx0, bx1, by_off, bw in overbars:
                                mpage.draw_line(
                                    pymupdf.Point(base_x + bx0, cursor_y + by_off),
                                    pymupdf.Point(base_x + bx1, cursor_y + by_off),
                                    color=(0, 0, 0),
                                    width=bw,
                                    overlay=True,
                                )
                            cursor_y += line_height

                if progress_callback is not None:
                    progress_callback("typesetting", seq_t_idx + 1, len(target_set), p_idx)

            _fix_embedded_tounicode_smp(
                out_doc,
                target_font_tags=("F_JA", "F_MATH", "F_SYM"),
                protected_tounicode_xrefs=orig_tounicode_xrefs,
            )
            _preserve_page_transparency_groups(
                src_doc,
                out_doc,
                [(i, i) for i in range(min(len(src_doc), len(out_doc)))],
            )

            if mono_output_path:
                mono_output_path.parent.mkdir(parents=True, exist_ok=True)
                temp_mono = mono_output_path.with_suffix(".tmp.pdf")
                out_doc.save(str(temp_mono), garbage=2, deflate=True)
                temp_mono.replace(mono_output_path)

            if dual_output_path:
                # If mono_output_path was not requested, save a temporary mono to build dual
                mono_ref = mono_output_path
                temp_ref = None
                if mono_ref is None:
                    temp_ref = dual_output_path.with_suffix(".mono_tmp.pdf")
                    out_doc.save(str(temp_ref), garbage=2, deflate=True)
                    mono_ref = temp_ref
                try:
                    self._export_dual_bilingual_pdf(
                        Path(document.safe_storage_path),
                        mono_ref,
                        dual_output_path,
                        page_indices,
                        progress_callback=progress_callback,
                    )
                finally:
                    if temp_ref and temp_ref.exists():
                        temp_ref.unlink(missing_ok=True)

        finally:
            out_doc.close()
            src_doc.close()

        # Final immutability check on original PDF
        if not verify_original_unchanged(document.safe_storage_path, document.sha256_hash):
            raise RuntimeError("CRITICAL: Original PDF SHA-256 changed after typesetting!")

        return blocks, issues

    def _export_roundtrip_preserving_pdf(
        self,
        original_path: Path,
        output_path: Path,
        page_indices: list[int],
    ) -> None:
        """Non-translation roundtrip reconstruction preserving all vector/math objects."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = output_path.with_suffix(".tmp.pdf")
        src = pymupdf.open(str(original_path))
        dst = pymupdf.open()
        try:
            page_pairs: list[tuple[int, int]] = []
            for idx in page_indices:
                if 0 <= idx < len(src):
                    dst.insert_pdf(src, from_page=idx, to_page=idx)
                    page_pairs.append((idx, len(dst) - 1))
            _preserve_page_transparency_groups(src, dst, page_pairs)
            dst.save(str(temp_path), garbage=1, deflate=True)
        finally:
            dst.close()
            src.close()
        temp_path.replace(output_path)

    def _export_dual_bilingual_pdf(
        self,
        original_path: Path,
        translated_path: Path,
        dual_output_path: Path,
        page_indices: list[int],
        progress_callback: Callable[[str, int, int, int], None] | None = None,
    ) -> None:
        """Create side-by-side bilingual PDF (Original on Left, Japanese on Right)
        preserving exact page correspondence and vector quality.
        """
        dual_output_path.parent.mkdir(parents=True, exist_ok=True)
        temp_dual = dual_output_path.with_suffix(".tmp.pdf")
        orig_doc = pymupdf.open(str(original_path))
        trans_doc = pymupdf.open(str(translated_path))
        dual_doc = pymupdf.open()

        try:
            orig_group_pairs: list[tuple[int, int]] = []
            trans_group_pairs: list[tuple[int, int]] = []
            valid_pages = [i for i in page_indices if 0 <= i < len(orig_doc)]
            for out_idx, p_idx in enumerate(valid_pages):
                orig_page = orig_doc[p_idx]
                trans_page_idx = p_idx if len(trans_doc) == len(orig_doc) else out_idx
                w = float(orig_page.rect.width)
                h = float(orig_page.rect.height)

                new_page = dual_doc.new_page(width=w * 2.0, height=h)
                dual_page_idx = len(dual_doc) - 1
                left_rect = pymupdf.Rect(0, 0, w, h)
                right_rect = pymupdf.Rect(w, 0, w * 2.0, h)
                new_page.show_pdf_page(left_rect, orig_doc, p_idx)
                orig_group_pairs.append((p_idx, dual_page_idx))
                if 0 <= trans_page_idx < len(trans_doc):
                    new_page.show_pdf_page(right_rect, trans_doc, trans_page_idx)
                    trans_group_pairs.append((trans_page_idx, dual_page_idx))
                if progress_callback is not None:
                    progress_callback("exporting", out_idx + 1, len(valid_pages), p_idx)
            _preserve_page_transparency_groups(orig_doc, dual_doc, orig_group_pairs)
            _preserve_page_transparency_groups(trans_doc, dual_doc, trans_group_pairs)
            dual_doc.save(str(temp_dual), garbage=2, deflate=True)
        finally:
            dual_doc.close()
            trans_doc.close()
            orig_doc.close()

        temp_dual.replace(dual_output_path)

    # ------------------------------------------------------------------
    # Stage 11: Preservation Verification
    # ------------------------------------------------------------------
    def verify_preservation(
        self,
        document: Document,
        output_pdf_path: Path,
        blocks: list[Block],
        page_indices: list[int],
        manual_regions: list[ProtectionRegion] | None = None,
        is_roundtrip_only: bool = False,
        progress_callback: Callable[[int, int, int], None] | None = None,
    ) -> list[PageVisualComparisonReport]:
        if not verify_original_unchanged(document.safe_storage_path, document.sha256_hash):
            raise RuntimeError("Original PDF SHA-256 was altered!")

        reports: list[PageVisualComparisonReport] = []
        blocks_by_page: dict[int, list[Block]] = {}
        for b in blocks:
            blocks_by_page.setdefault(b.page_index, []).append(b)
        manual_by_page: dict[int, list[ProtectionRegion]] = {}
        for r in manual_regions or []:
            manual_by_page.setdefault(r.page_index, []).append(r)

        src_doc = pymupdf.open(str(document.safe_storage_path))
        out_doc = pymupdf.open(str(output_pdf_path))
        try:
            total_out_pages = len(out_doc)
            total_pages = len(page_indices)

            for seq_idx, p_idx in enumerate(page_indices):
                p_blocks = blocks_by_page.get(p_idx, [])
                p_manual = manual_by_page.get(p_idx, [])

                protected_list: list[tuple[str, list[float]]] = []
                translated_bboxes: list[list[float]] = [
                    b.bbox
                    for b in p_blocks
                    if not is_roundtrip_only
                    and b.status in (BlockStatus.TRANSLATED, BlockStatus.MANUALLY_EDITED)
                ]

                for b in p_blocks:
                    if is_roundtrip_only:
                        protected_list.append((b.id, b.bbox))
                    elif b.status in (BlockStatus.PROTECTED_SKIP, BlockStatus.FALLBACK_ORIGINAL) or b.kind in (
                        BlockKind.ISOLATED_FORMULA,
                        BlockKind.FIGURE,
                        BlockKind.TABLE,
                    ):
                        protected_list.append((b.id, b.bbox))

                for r in p_manual:
                    if r.mode != ProtectionMode.TRANSLATE_AS_BODY:
                        protected_list.append((r.id, r.bbox))

                out_page_idx = p_idx if total_out_pages == document.page_count else seq_idx
                rep = compare_protected_regions_visually(
                    original_pdf_path=document.safe_storage_path,
                    output_pdf_path=output_pdf_path,
                    page_index=p_idx,
                    protected_regions=protected_list,
                    translated_bboxes=[] if is_roundtrip_only else translated_bboxes,
                    output_page_index=out_page_idx,
                    orig_doc=src_doc,
                    out_doc=out_doc,
                )
                reports.append(rep)
                if progress_callback is not None:
                    progress_callback(seq_idx + 1, total_pages, p_idx)
        finally:
            out_doc.close()
            src_doc.close()

        return reports


TYPESETTING_ISSUE_CODES: frozenset[str] = frozenset(
    {
        "TRANSLATED_BLOCK_OVERLAP_FALLBACK",
        "UNRESOLVED_PLACEHOLDER_FALLBACK",
        "UNRENDERABLE_GLYPH_FALLBACK",
        "AMBIGUOUS_INLINE_MATH_FALLBACK",
        "UNREPRESENTABLE_DEEP_NESTED_MATH_FALLBACK",
        "INLINE_MATH_HIERARCHY_FALLBACK",
        "TYPESETTING_OVERFLOW_FALLBACK",
        "PROTECTED_REGION_OVERLAP_FALLBACK",
        "PROTECTED_OVERLAP_TRIMMED",
        "OVERLAP_SEAM_SPLIT",
        "MERGED_FRAGMENT_RENDER",
        "CONTROL_CHAR_DROPPED",
        "HEADING_OVERFLOW_RESCUED",
        "PARAGRAPH_OVERFLOW_EXPANDED",
        "PARAGRAPH_OVERFLOW_RESCUED",
    }
)


# ----------------------------------------------------------------------
# Helper functions for Inline Formula Masking & Kinsoku Japanese Fitting
# ----------------------------------------------------------------------
def _map_orig_chars_to_working(
    working_str: str,
    orig_text: str,
    items_list: list[tuple[ProtectedItemKind, str]],
    sentinel_base_cp: int,
) -> dict[int, int] | None:
    """Map unmasked original character offsets in `orig_text` to current indices in `working_str`."""
    orig_to_work: dict[int, int] = {}
    orig_pos = 0
    item_count = len(items_list)
    for work_pos, ch in enumerate(working_str):
        code = ord(ch) - sentinel_base_cp
        if 0 <= code < item_count:
            orig_pos += len(items_list[code][1])
        else:
            if orig_pos >= len(orig_text) or orig_text[orig_pos] != ch:
                return None
            orig_to_work[orig_pos] = work_pos
            orig_pos += 1
    if orig_pos != len(orig_text):
        return None
    return orig_to_work


def mask_inline_protected_elements_with_mapping(
    text: str,
    inline_math_spans: list[InlineMathSpan] | None = None,
    *,
    include_standalone_vars: bool = True,
) -> tuple[str, list[ProtectedItem], dict[int, int] | None]:
    """Detect inline formulas, Greek/math symbols, sub/superscripts, and URLs/DOIs,
    replacing them with `{v1}`, `{v2}`, ... while returning an optional character map
    from unmasked indices in `text` to indices in the masked string.
    """
    pending_items: list[tuple[ProtectedItemKind, str]] = []
    existing_cps = {ord(ch) for ch in text if ord(ch) >= 0xE000}
    base_cp = 0xE100
    for candidate_base in list(range(0xE100, 0xF800, 256)) + list(range(0xF0000, 0xFF000, 256)):
        if not any(candidate_base <= cp < candidate_base + 256 for cp in existing_cps):
            base_cp = candidate_base
            break
    sentinel_re = re.compile(f"[{chr(base_cp)}-{chr(base_cp + 255)}]")

    def _alloc_sentinel(kind: ProtectedItemKind, orig_text: str) -> str:
        idx = len(pending_items)
        pending_items.append((kind, orig_text))
        return chr(base_cp + idx)

    # Protect any pre-existing literal `{v1}`, `{v2}`, ... in source text first
    working = re.sub(
        r"\{v\d+\}",
        lambda m: _alloc_sentinel(ProtectedItemKind.INLINE_FORMULA, m.group(0)),
        text,
    )

    def _replace(match: re.Match, kind: ProtectedItemKind) -> str:
        raw_match = match.group(0)
        if sentinel_re.search(raw_match):
            return raw_match

        # Strip trailing sentence punctuation or unbalanced closing brackets/parens/braces
        orig = raw_match
        trailing = ""
        while orig and (
            orig[-1] in ".,;:"
            or (orig[-1] == ")" and orig.count(")") > orig.count("("))
            or (orig[-1] == "]" and orig.count("]") > orig.count("["))
            or (orig[-1] == "}" and orig.count("}") > orig.count("{"))
        ):
            trailing = orig[-1] + trailing
            orig = orig[:-1]

        orig_stripped = orig.rstrip()
        if len(orig_stripped) < len(orig):
            trailing = orig[len(orig_stripped) :] + trailing
            orig = orig_stripped

        # Skip single plain ASCII letters or numbers
        if not orig or re.match(r"^[A-Za-z0-9]+$", orig):
            return raw_match
        sentinel = _alloc_sentinel(kind, orig)
        return f"{sentinel}{trailing}"

    working = _URL_DOI_RE.sub(lambda m: _replace(m, ProtectedItemKind.URL_OR_DOI), working)
    working = _EQUATION_REFERENCE_RE.sub(
        lambda m: _replace(m, ProtectedItemKind.EQUATION_NUMBER), working
    )
    working = _INLINE_MATH_EXPR_RE.sub(
        lambda m: _replace(m, ProtectedItemKind.INLINE_FORMULA), working
    )
    if inline_math_spans:
        hat_prefixes = {
            ms.context_text[1:]
            for ms in inline_math_spans
            if ms.role == "hat" and ms.context_text.startswith("ˆ") and len(ms.context_text) > 1
        }
        compound_candidates: list[str] = []
        seen_cand: set[str] = set()
        occ_by_ctx: dict[str, set[int]] = {}
        for ms in inline_math_spans:
            if ms.role == "standalone_var":
                if not include_standalone_vars or ms.ambiguous:
                    continue
                ctx = ms.context_text.strip()
                if ctx and ms.mask_occurrence_indices:
                    occ_by_ctx.setdefault(ctx, set()).update(
                        idx for idx in ms.mask_occurrence_indices if idx >= 0
                    )
                continue
            if ms.role not in ("super", "sub") or ms.ambiguous:
                continue
            ctx = ms.context_text.strip()
            tgt = ms.target_text.strip()
            if not ctx or not tgt:
                continue
            if any(ch in tgt for ch in ",+-−*/."):
                if ctx[0] in hat_prefixes:
                    hat_ctx = f"ˆ{ctx}"
                    if hat_ctx not in seen_cand:
                        seen_cand.add(hat_ctx)
                        compound_candidates.append(hat_ctx)
                if ctx not in seen_cand:
                    seen_cand.add(ctx)
                    compound_candidates.append(ctx)
            elif ms.mask_occurrence_indices:
                occ_by_ctx.setdefault(ctx, set()).update(
                    idx for idx in ms.mask_occurrence_indices if idx >= 0
                )
        compound_candidates.sort(key=len, reverse=True)
        for cand in compound_candidates:
            if sentinel_re.search(cand):
                continue
            cand_re = _build_math_span_boundary_regex(cand)
            working = cand_re.sub(
                lambda m: _alloc_sentinel(ProtectedItemKind.INLINE_FORMULA, m.group(0)),
                working,
            )
        if occ_by_ctx:
            for cand in sorted(occ_by_ctx, key=len, reverse=True):
                if sentinel_re.search(cand):
                    continue
                occ_set = occ_by_ctx[cand]
                if not occ_set:
                    continue
                orig_to_work = _map_orig_chars_to_working(
                    working, text, pending_items, base_cp
                )
                if orig_to_work is None:
                    continue
                cand_re = _build_math_span_boundary_regex(cand)
                replacements: list[tuple[int, int, str]] = []
                for occ_idx, m in enumerate(cand_re.finditer(text)):
                    if occ_idx not in occ_set:
                        continue
                    m_start, m_end = m.start(), m.end()
                    if (
                        m_start > 0
                        and cand[0] in hat_prefixes
                        and text[m_start - 1] == "ˆ"
                        and (m_start - 1) in orig_to_work
                    ):
                        m_start -= 1
                    if not all(pos in orig_to_work for pos in range(m_start, m_end)):
                        continue
                    w_start = orig_to_work[m_start]
                    w_end = orig_to_work[m_end - 1] + 1
                    if w_end - w_start != m_end - m_start:
                        continue
                    replacements.append((w_start, w_end, text[m_start:m_end]))
                for w_start, w_end, orig_slice in reversed(replacements):
                    sentinel = _alloc_sentinel(
                        ProtectedItemKind.INLINE_FORMULA, orig_slice
                    )
                    working = working[:w_start] + sentinel + working[w_end:]

    orig_to_work = _map_orig_chars_to_working(
        working, text, pending_items, base_cp
    )
    items: list[ProtectedItem] = []
    counter = 0
    work_to_masked: dict[int, int] = {}
    out_parts: list[str] = []
    out_pos = 0

    for work_pos, ch in enumerate(working):
        code = ord(ch) - base_cp
        if 0 <= code < 256 and code < len(pending_items):
            kind, orig_text = pending_items[code]
            counter += 1
            ph = f"{{v{counter}}}"
            items.append(
                ProtectedItem(
                    placeholder=ph,
                    kind=kind,
                    original_text=orig_text,
                )
            )
            out_parts.append(ph)
            out_pos += len(ph)
        else:
            work_to_masked[work_pos] = out_pos
            out_parts.append(ch)
            out_pos += 1

    final_masked = "".join(out_parts)
    _ = sentinel_re
    orig_to_masked: dict[int, int] | None = None
    if orig_to_work is not None:
        orig_to_masked = {
            o_idx: work_to_masked[w_idx]
            for o_idx, w_idx in orig_to_work.items()
            if w_idx in work_to_masked
        }
    return final_masked, items, orig_to_masked


def mask_inline_protected_elements(
    text: str,
    inline_math_spans: list[InlineMathSpan] | None = None,
    *,
    include_standalone_vars: bool = True,
) -> tuple[str, list[ProtectedItem]]:
    """Detect inline formulas, Greek/math symbols, sub/superscripts, and URLs/DOIs,
    replacing them with `{v1}`, `{v2}`, ... while leaving `[1]` citation brackets visible
    (or protected) for validation. Also safely protects any pre-existing literal `{vN}`
    or Private Use Area (PUA) characters in the source text so they cannot collide with
    generated placeholders or internal sentinels.
    """
    final_masked, items, _ = mask_inline_protected_elements_with_mapping(
        text,
        inline_math_spans=inline_math_spans,
        include_standalone_vars=include_standalone_vars,
    )
    return final_masked, items


def unmask_inline_protected_elements(
    translated_text: str, protected_items: list[ProtectedItem]
) -> str:
    """Restore `{v1}`, `{v2}` placeholders back to their exact original math/symbol strings
    in a single simultaneous pass so literal `{vN}` values never chain-expand.
    """
    if not translated_text or not protected_items:
        return translated_text
    ph_map = {item.placeholder: item.original_text for item in protected_items}
    pattern = re.compile("|".join(re.escape(ph) for ph in sorted(ph_map, key=len, reverse=True)))
    return pattern.sub(lambda m: ph_map[m.group(0)], translated_text)


def _measure_rendered_line_width(
    line_str: str,
    font_size_pt: float,
    ja_font: pymupdf.Font | None = None,
    math_font: pymupdf.Font | None = None,
    inline_math_spans: list[InlineMathSpan] | None = None,
    *,
    symbol_font: pymupdf.Font | None = None,
    _char_cache: dict[tuple[str, float], tuple[str, pymupdf.Font | None, float]] | None = None,
) -> float:
    """Measure the exact rendered horizontal extent of a line matching `_build_styled_line_plan`."""
    if not line_str:
        return 0.0
    if inline_math_spans or ja_font is not None:
        _, _, plan_w, _, _ = _build_styled_line_plan(
            line_str=line_str,
            font_size_pt=font_size_pt,
            ja_font_tag="F_JA",
            ja_font=ja_font,
            math_font_tag="F_MATH" if math_font is not None else None,
            math_font=math_font,
            inline_math_spans=inline_math_spans,
            symbol_font_tag="F_SYM" if symbol_font is not None else None,
            symbol_font=symbol_font,
            _char_cache=_char_cache,
        )
        return plan_w
    return sum(
        font_size_pt * 0.56
        if (ord(c) < 128 or (0x1D400 <= ord(c) <= 0x1D7FF))
        else font_size_pt * 1.02
        for c in line_str
    )


def wrap_japanese_kinsoku(
    text: str,
    max_width_pt: float,
    font_size_pt: float,
    ja_font: pymupdf.Font | None = None,
    math_font: pymupdf.Font | None = None,
    inline_math_spans: list[InlineMathSpan] | None = None,
    *,
    symbol_font: pymupdf.Font | None = None,
    _char_cache: dict[tuple[str, float], tuple[str, pymupdf.Font | None, float]] | None = None,
) -> list[str]:
    """Wrap mixed Japanese/English/math text into lines respecting `max_width_pt`
    and Kinsoku Shori (prohibited line-start and line-end characters) without
    right-edge horizontal overhang.
    """
    if not text:
        return []
    norm_text = normalize_for_pdf_rendering(text)
    lines: list[str] = []
    char_cache = _char_cache if _char_cache is not None else {}

    def _measure_str(s: str) -> float:
        return _measure_rendered_line_width(
            line_str=s,
            font_size_pt=font_size_pt,
            ja_font=ja_font,
            math_font=math_font,
            inline_math_spans=inline_math_spans,
            symbol_font=symbol_font,
            _char_cache=char_cache,
        )

    math_tag = "F_MATH" if math_font is not None else None
    symbol_tag = "F_SYM" if symbol_font is not None else None

    def _measure_token_approx(tok: str) -> float:
        total = 0.0
        for ch in tok:
            key = (ch, font_size_pt)
            cached = char_cache.get(key)
            if cached is None:
                if ja_font is not None:
                    sel = _select_char_font(
                        ch,
                        "F_JA",
                        ja_font,
                        math_tag,
                        math_font,
                        symbol_tag,
                        symbol_font,
                    )
                    tag, fobj = sel if sel is not None else ("F_JA", ja_font)
                    w = float(fobj.text_length(ch, fontsize=font_size_pt))
                    cached = (tag, fobj, w)
                else:
                    w = (
                        font_size_pt * 0.56
                        if (ord(ch) < 128 or (0x1D400 <= ord(ch) <= 0x1D7FF))
                        else font_size_pt * 1.02
                    )
                    cached = ("F_JA", None, w)
                char_cache[key] = cached
            total += cached[2]
        return total

    active_math_ctxs = [
        m.context_text
        for m in (inline_math_spans or [])
        if not m.ambiguous and m.role != "standalone_var" and m.context_text and m.target_text
    ]

    # Tokenize so URLs, space-containing inline math spans (e.g. `𝑃abc i`), radical
    # expressions `√(...)`, or contiguous math sequences stay together without splitting.
    span_ctx_alts: list[str] = []
    if inline_math_spans:
        ws_ctx_set = sorted(
            {
                normalize_for_pdf_rendering(m.context_text)
                for m in inline_math_spans
                if not m.ambiguous
                and m.context_text
                and " " in normalize_for_pdf_rendering(m.context_text)
            },
            key=len,
            reverse=True,
        )
        span_ctx_alts = [re.escape(c) for c in ws_ctx_set]
    base_token_pattern = (
        r"https?://[^\s\u3000-\u303f\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff\uff00-\uffef]+"
        r"|[A-Za-z0-9\U0001d400-\U0001d7ff\u0370-\u03ff\u02c6\u02dc=+\-−∗]*√\([^()\n]+\)[.,;:]?"
        r"|[A-Za-z0-9\U0001d400-\U0001d7ff\u0370-\u03ff\u2070-\u209f\u2190-\u21ff\u2200-\u22ff\u00b7\u00d7\u00f7\u27e8\u27e9\u02c6\u02dc_^\(\)\[\]{}=<>≤≥≈≠±+\-−∗√∑∏∫*/.,:;′″']+"
        r"|\s+|."
    )
    token_pattern = "|".join(span_ctx_alts + [base_token_pattern]) if span_ctx_alts else base_token_pattern
    tokens = re.findall(token_pattern, norm_text)
    cur_tokens: list[str] = []
    cur_tok_widths: list[float] = []
    cur_width = 0.0

    for tok in tokens:
        if tok == "\n":
            cur_joined = "".join(cur_tokens).rstrip()
            if cur_joined:
                lines.append(cur_joined)
            cur_tokens = []
            cur_tok_widths = []
            cur_width = 0.0
            continue
        if not cur_tokens and tok.isspace():
            continue

        tok_w = _measure_token_approx(tok)
        approx_w = cur_width + tok_w
        if active_math_ctxs:
            cand_line = "".join(cur_tokens) + tok
            has_math_hit = any(ctx in cand_line for ctx in active_math_ctxs)
        else:
            cand_line = ""
            has_math_hit = False

        if has_math_hit or approx_w > max_width_pt - 1.0:
            if not cand_line:
                cand_line = "".join(cur_tokens) + tok
            cand_w = _measure_str(cand_line)
        else:
            cand_w = approx_w

        if cur_tokens and (cand_w > max_width_pt):
            cur_joined = "".join(cur_tokens)
            # Kinsoku line-start check (追い出し without exceeding max_width_pt):
            # Pull the trailing non-space token onto the next line with `tok`.
            if len(tok) == 1 and tok in KINSOKU_LINE_START_PROHIBITED:
                if (
                    len(cur_tokens) >= 2
                    and not cur_tokens[-1].isspace()
                    and cur_tokens[-1] not in KINSOKU_LINE_END_PROHIBITED
                    and cur_tokens[-1] not in KINSOKU_LINE_START_PROHIBITED
                ):
                    prefix = "".join(cur_tokens[:-1]).rstrip()
                    if prefix and _measure_str(prefix) <= max_width_pt + 1e-3:
                        lines.append(prefix)
                        carry_tok = cur_tokens[-1]
                        carry_w = cur_tok_widths[-1]
                        cur_tokens = [carry_tok, tok]
                        cur_tok_widths = [carry_w, tok_w]
                        cur_width = carry_w + tok_w
                        continue
            # Kinsoku line-end check: if cur_tokens ends with an opening bracket, push it to next line
            if len(cur_tokens) >= 2 and cur_tokens[-1] in KINSOKU_LINE_END_PROHIBITED:
                carry = cur_tokens[-1]
                carry_w = cur_tok_widths[-1]
                prefix = "".join(cur_tokens[:-1]).rstrip()
                if prefix:
                    lines.append(prefix)
                if tok.isspace():
                    cur_tokens = [carry]
                    cur_tok_widths = [carry_w]
                    cur_width = carry_w
                else:
                    cur_tokens = [carry, tok]
                    cur_tok_widths = [carry_w, tok_w]
                    cur_width = carry_w + tok_w
                continue

            if cur_joined.rstrip():
                lines.append(cur_joined.rstrip())
            if tok.isspace():
                cur_tokens = []
                cur_tok_widths = []
                cur_width = 0.0
            else:
                cur_tokens = [tok]
                cur_tok_widths = [tok_w]
                cur_width = tok_w
        else:
            cur_tokens.append(tok)
            cur_tok_widths.append(tok_w)
            cur_width = approx_w

    cur_joined = "".join(cur_tokens).rstrip()
    if cur_joined:
        lines.append(cur_joined)

    return lines


def fit_japanese_text_in_bbox(
    text: str,
    bbox: list[float],
    initial_font_size: float = 10.0,
    min_font_size: float = 8.0,
    ja_font: pymupdf.Font | None = None,
    math_font: pymupdf.Font | None = None,
    inline_math_spans: list[InlineMathSpan] | None = None,
    first_baseline_em: float = 0.95,
    vertical_slack_em: float = 0.45,
    *,
    symbol_font: pymupdf.Font | None = None,
    source_font_size: float | None = None,
    line_height_factor: float = 1.32,
) -> tuple[float, list[str], bool]:
    """Find the largest font size in `[effective_min_font_size, initial_font_size]` (step 0.5pt)
    such that the wrapped text (including any superscript/hat/radical top ascent,
    subscript bottom descent, and every wrapped line's horizontal extent) fits
    inside `bbox` width and height.
    Returns `(fitted_font_size, lines, fits_in_box)`.
    """
    effective_min = resolve_effective_min_font_size(min_font_size, source_font_size)
    raw_w = float(bbox[2]) - float(bbox[0])
    raw_h = float(bbox[3]) - float(bbox[1])
    if raw_w <= 0.0 or raw_h <= 0.0:
        return round(effective_min, 2), [], False
    box_w = raw_w
    box_h = raw_h
    start_sz = max(effective_min, initial_font_size)

    candidate_sizes: list[float] = []
    sz = start_sz
    while sz >= effective_min - 1e-6:
        candidate_sizes.append(max(effective_min, sz))
        sz -= 0.5
    if candidate_sizes and candidate_sizes[-1] > effective_min + 1e-6:
        candidate_sizes.append(effective_min)

    char_cache: dict[tuple[str, float], tuple[str, pymupdf.Font | None, float]] = {}
    min_size_lines: list[str] | None = None

    for sz in candidate_sizes:
        lines = wrap_japanese_kinsoku(
            text,
            box_w,
            sz,
            ja_font=ja_font,
            math_font=math_font,
            inline_math_spans=inline_math_spans,
            symbol_font=symbol_font,
            _char_cache=char_cache,
        )
        if abs(sz - effective_min) <= 1e-6:
            min_size_lines = lines
        line_h = sz * line_height_factor
        extra_bottom = 0.0
        if lines and inline_math_spans:
            _, _, _, _, last_bot_em = _build_styled_line_plan(
                line_str=lines[-1],
                font_size_pt=sz,
                ja_font_tag="F_JA",
                ja_font=ja_font,
                math_font_tag="F_MATH" if math_font is not None else None,
                math_font=math_font,
                inline_math_spans=inline_math_spans,
                symbol_font_tag="F_SYM" if symbol_font is not None else None,
                symbol_font=symbol_font,
                _char_cache=char_cache,
            )
            if last_bot_em > 0.25:
                extra_bottom = (last_bot_em - 0.22) * sz
        required_h = max(0.0, first_baseline_em - 0.95) * sz + len(lines) * line_h + extra_bottom
        vertical_fits = required_h <= box_h + sz * vertical_slack_em
        horizontal_fits = all(
            _measure_rendered_line_width(
                line_str=line,
                font_size_pt=sz,
                ja_font=ja_font,
                math_font=math_font,
                inline_math_spans=inline_math_spans,
                symbol_font=symbol_font,
                _char_cache=char_cache,
            )
            <= box_w + 1e-3
            for line in lines
        )
        if vertical_fits and horizontal_fits:
            return round(sz, 2), lines, True

    # Even at effective_min it overflows vertically or horizontally
    min_lines = (
        min_size_lines
        if min_size_lines is not None
        else wrap_japanese_kinsoku(
            text,
            box_w,
            effective_min,
            ja_font=ja_font,
            math_font=math_font,
            inline_math_spans=inline_math_spans,
            symbol_font=symbol_font,
            _char_cache=char_cache,
        )
    )
    return round(effective_min, 2), min_lines, False
