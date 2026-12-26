"""Unit & regression tests for inline mathematical formula preservation,
pre-redaction fallback safety, font selection, and structured math typesetting.
"""

from __future__ import annotations

from pathlib import Path
import re
import unicodedata

import pymupdf
import pytest
from backend.pdf.validation.preflight import compute_sha256

from backend.config import AppConfig
from backend.domain.models import (
    Block,
    BlockKind,
    BlockStatus,
    Document,
    InlineMathSpan,
    IssueSeverity,
    ProtectedItem,
    ProtectedItemKind,
    ProtectionMode,
    ProtectionRegion,
    TranslationJobConfig,
)
from backend.pdf.adapters.native_preserving_adapter import (
    ABSOLUTE_MIN_FONT_SIZE_PT,
    NativePreservingAdapter,
    _build_styled_line_plan,
    _fix_embedded_tounicode_smp,
    _join_line_spans_with_ranges,
    _normalize_lines_for_extraction,
    _phase2_trim_has_double_printing_risk,
    _sanitize_minority_control_chars,
    _span_belongs_to_source_text,
    _trim_bbox_max_free_y_interval,
    extract_inline_math_spans,
    fit_japanese_text_in_bbox,
    mask_inline_protected_elements,
    resolve_effective_min_font_size,
    unmask_inline_protected_elements,
    wrap_japanese_kinsoku,
)
from backend.translation.validation.validator import validate_translation_output

pytestmark = pytest.mark.unit


def _make_densepose_p3_block16_pdf(pdf_path: Path) -> Document:
    """Create a synthetic PDF reproducing the exact span structure of DensePose Page 3 block-16,
    plus an adjacent normal paragraph and an isolated equation below it.
    """
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)

    # Block 1: Normal prose paragraph above [318, 302, 558, 350]
    page.insert_text(
        pymupdf.Point(318, 315),
        "As shown in our experimental validation, discarding the phase",
        fontsize=9.0,
        fontname="tiro",
    )
    page.insert_text(
        pymupdf.Point(318, 327),
        "information has a negative impact on the performance of our model.",
        fontsize=9.0,
        fontname="tiro",
    )

    # Block 2 (Target block-16 reproduction): [318, 357, 560, 433]
    # Use cambria.ttc if available to write real U+1D400..U+1D7FF math spans in original PDF
    cambria_path = Path(r"C:\Windows\Fonts\cambria.ttc")
    if cambria_path.exists():
        page.insert_font(fontname="F_ORIG_MATH", fontfile=str(cambria_path))
        mfont = "F_ORIG_MATH"
    else:
        mfont = "tiit"

    page.insert_text(
        pymupdf.Point(318, 366),
        "In raw CSI samples (5 consecutive samples visualized in Fig-",
        fontsize=8.97,
        fontname="tiro",
    )
    page.insert_text(
        pymupdf.Point(318, 375),
        "ure 3(a-b)), the amplitude (𝐴) and phase (Φ) of each complex ele-",
        fontsize=8.97,
        fontname=mfont,
    )
    page.insert_text(
        pymupdf.Point(318, 387),
        "ment 𝑧= 𝑎+𝑏𝑖",
        fontsize=8.97,
        fontname=mfont,
    )
    page.insert_text(
        pymupdf.Point(373, 387),
        "are computed using the formulation ",
        fontsize=8.97,
        fontname="tiro",
    )
    page.insert_text(
        pymupdf.Point(510, 387),
        "𝐴=√",
        fontsize=8.97,
        fontname=mfont,
    )
    page.insert_text(
        pymupdf.Point(526, 387),
        "(𝑎",
        fontsize=8.97,
        fontname=mfont,
    )
    # Superscript 2 at elevated baseline (y=384.48 vs 387.07, size=7.27)
    page.insert_text(
        pymupdf.Point(534, 384.48),
        "2",
        fontsize=7.27,
        fontname="tiro",
    )
    page.insert_text(
        pymupdf.Point(539, 387),
        "+ 𝑏",
        fontsize=8.97,
        fontname=mfont,
    )
    page.insert_text(
        pymupdf.Point(551, 384.48),
        "2",
        fontsize=7.27,
        fontname="tiro",
    )
    page.insert_text(
        pymupdf.Point(555, 387),
        ")",
        fontsize=8.97,
        fontname="tiro",
    )
    # Vector vinculum (radical overbar) above (a^2 + b^2)
    page.draw_line(
        pymupdf.Point(525.43, 378.69),
        pymupdf.Point(558.20, 378.69),
        color=(0, 0, 0),
        width=0.5,
    )
    page.insert_text(
        pymupdf.Point(318, 398),
        "and Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎). Note that the range of the arctan function is",
        fontsize=8.97,
        fontname=mfont,
    )
    page.insert_text(
        pymupdf.Point(318, 409),
        "from −𝜋",
        fontsize=8.97,
        fontname=mfont,
    )
    page.insert_text(
        pymupdf.Point(351, 409),
        "to ",
        fontsize=8.97,
        fontname="tiro",
    )
    page.insert_text(
        pymupdf.Point(360, 409),
        "𝜋",
        fontsize=8.97,
        fontname=mfont,
    )
    page.insert_text(
        pymupdf.Point(369, 409),
        "and the phase values outside this range get wrapped.",
        fontsize=8.97,
        fontname="tiro",
    )

    # Block 3: Isolated equation below [371, 435, 509, 462]
    page.insert_text(
        pymupdf.Point(420, 445),
        "Δ𝜙 = Φ − Φ  (1)",
        fontsize=8.97,
        fontname=mfont,
    )

    _fix_embedded_tounicode_smp(doc, target_font_tags=("F_ORIG_MATH",))
    doc.save(str(pdf_path))
    doc.close()

    return Document(
        id="doc-repro16",
        original_filename=pdf_path.name,
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )


def test_unit_a_pre_redaction_fallback_on_unrenderable_glyph(tmp_path: Path) -> None:
    """Unit A: When a translated block contains a character with no glyph in any available
    font (e.g. Private Use Area U+E000), typeset_and_export MUST detect it BEFORE redacting,
    keep the original English text in the PDF untouched, set status=FALLBACK_ORIGINAL,
    emit UNRENDERABLE_GLYPH_FALLBACK, and still typeset other valid blocks on the same page.
    """
    pdf_path = tmp_path / "unrenderable.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    blk_ok = Block(
        id="doc-repro16:page-1:block-1",
        page_index=0,
        bbox=[318.0, 302.0, 558.0, 350.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=0,
        source_text="As shown in our experimental validation, discarding the phase information has a negative impact.",
        translation_text="実験的検証で示したように、位相情報を破棄することはモデルの性能に悪影響を及ぼす。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.0,
    )
    # Block with PUA character \uE000 that no font has a glyph for
    blk_bad = Block(
        id="doc-repro16:page-1:block-2",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text="In raw CSI samples, the amplitude and phase are computed.",
        translation_text="生のCSIサンプルにおいて、未知記号 \ue000 を含む式で計算される。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )
    blk_eq = Block(
        id="doc-repro16:page-1:block-3",
        page_index=0,
        bbox=[371.0, 435.0, 509.0, 462.0],
        kind=BlockKind.ISOLATED_FORMULA,
        reading_order=2,
        source_text="Δ𝜙 = Φ − Φ  (1)",
        status=BlockStatus.PROTECTED_SKIP,
        font_size_pt=8.97,
    )

    adapter = NativePreservingAdapter()
    mono_out = tmp_path / "out_mono.pdf"
    _, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_ok, blk_bad, blk_eq],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-test-a",
    )

    # 1. blk_bad must fall back to original with explicit warning
    assert blk_bad.status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in blk_bad.warnings
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" and iss.block_id == blk_bad.id for iss in issues)

    # 2. Original English text inside blk_bad.bbox MUST still exist in the output PDF (not redacted!)
    out_pdf = pymupdf.open(str(mono_out))
    bad_rect_text = out_pdf[0].get_text("text", clip=pymupdf.Rect(blk_bad.bbox))
    assert "raw CSI samples" in bad_rect_text
    assert "\x00" not in bad_rect_text

    # 3. Other valid block on the same page MUST still be translated into Japanese
    ok_rect_text = out_pdf[0].get_text("text", clip=pymupdf.Rect(blk_ok.bbox))
    assert "実験的検証" in ok_rect_text
    out_pdf.close()


def test_unit_a_pre_redaction_fallback_on_unresolved_placeholder(tmp_path: Path) -> None:
    """Unit A: When a block still contains an unresolved placeholder {v99} or malformed ｛v1｝
    at typesetting time, it MUST NOT output literal '{v99}' into the final PDF; instead it must
    preserve the original PDF content and emit UNRESOLVED_PLACEHOLDER_FALLBACK.
    """
    pdf_path = tmp_path / "unresolved_ph.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    blk_unresolved = Block(
        id="doc-repro16:page-1:block-2",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text="In raw CSI samples, the amplitude and phase are computed.",
        translation_text="生のCSIサンプルにおいて、振幅 {v99} と位相を計算する。",
        protected_items=[],
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )

    adapter = NativePreservingAdapter()
    mono_out = tmp_path / "out_unresolved.pdf"
    _, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_unresolved],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-test-ph",
    )

    assert blk_unresolved.status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRESOLVED_PLACEHOLDER_FALLBACK" in blk_unresolved.warnings
    assert any(iss.code == "UNRESOLVED_PLACEHOLDER_FALLBACK" for iss in issues)

    out_pdf = pymupdf.open(str(mono_out))
    rect_text = out_pdf[0].get_text("text", clip=pymupdf.Rect(blk_unresolved.bbox))
    assert "{v99}" not in rect_text
    assert "raw CSI samples" in rect_text
    out_pdf.close()


def test_unit_a_fallback_when_math_font_unavailable(tmp_path: Path) -> None:
    """Unit A: When no math or symbol fallback fonts are available (`font_math_path=None`,
    `font_symbol_path=None`) and the primary Japanese font lacks glyphs for Mathematical
    Alphanumeric Symbols (U+1D467 '𝑧'), typeset_and_export MUST NOT substitute
    ASCII+Times-Italic or emit \\x00; it must preserve the original PDF content and emit
    UNRENDERABLE_GLYPH_FALLBACK.
    """
    pdf_path = tmp_path / "no_math_font.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    blk = Block(
        id="doc-repro16:page-1:block-2",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text="In raw CSI samples, each complex element 𝑧= 𝑎+𝑏𝑖 is computed.",
        translation_text="生のCSIサンプルにおいて、各複素要素 𝑧= 𝑎+𝑏𝑖 が計算される。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )

    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    cfg.font_math_path = None  # Explicitly disable math fallback font
    cfg.font_symbol_path = None  # Explicitly disable symbol fallback font
    adapter = NativePreservingAdapter(config=cfg)
    mono_out = tmp_path / "out_no_math_font.pdf"
    _, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-test-nomath",
    )

    assert blk.status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in blk.warnings
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues)

    out_pdf = pymupdf.open(str(mono_out))
    rect_text = out_pdf[0].get_text("text", clip=pymupdf.Rect(blk.bbox))
    assert "raw CSI samples" in rect_text
    assert "\x00" not in rect_text
    out_pdf.close()



@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows Cambria Math/Regular font (cambria.ttc) for real math glyph rendering verification",
)
def test_unit_a_densepose_block16_inline_math_no_missing_glyphs(tmp_path: Path) -> None:
    """Unit A/B reproduction test: Translating DensePose block-16 containing
    𝑧 = 𝑎 + 𝑏𝑖, 𝐴 = √︁(𝑎2 + 𝑏2), Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎), −𝜋 to 𝜋 must render all math symbols
    with non-zero glyphs, zero \\x00 characters, and extractable Unicode math symbols.
    """
    pdf_path = tmp_path / "densepose_b16.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    src_text = (
        "In raw CSI samples (5 consecutive samples visualized in Fig- ure 3(a-b)), "
        "the amplitude (𝐴) and phase (Φ) of each complex ele- ment 𝑧= 𝑎+𝑏𝑖are computed "
        "using the formulation 𝐴=√︁(𝑎2 + 𝑏2) and Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎). Note that the range "
        "of the arctan function is from −𝜋to 𝜋and the phase values outside this range get wrapped."
    )
    trn_text = (
        "生のCSIサンプル（図3(a-b)に示す連続する5つのサンプル）において、各複素要素 𝑧= 𝑎+𝑏𝑖 の振幅 (𝐴) と位相 ({v1}) は、"
        "𝐴={v2}︁(𝑎2 + 𝑏2) および {v3} = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎) という式を用いて計算される。"
        "なお、アークタンジェント関数の範囲は {v4}𝜋から𝜋までであり、この範囲外の位相値はラップアラウンドされる。"
    )
    blk = Block(
        id="doc-repro16:page-1:block-2",
        page_index=0,
        bbox=[317.95, 357.07, 559.72, 433.14],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text=src_text,
        masked_source_text=src_text,
        protected_items=[
            ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.GREEK_OR_MATH_SYMBOL, original_text="Φ"),
            ProtectedItem(placeholder="{v2}", kind=ProtectedItemKind.GREEK_OR_MATH_SYMBOL, original_text="√"),
            ProtectedItem(placeholder="{v3}", kind=ProtectedItemKind.GREEK_OR_MATH_SYMBOL, original_text="Φ"),
            ProtectedItem(placeholder="{v4}", kind=ProtectedItemKind.GREEK_OR_MATH_SYMBOL, original_text="−"),
        ],
        translation_text=trn_text,
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )

    adapter = NativePreservingAdapter()
    mono_out = tmp_path / "b16_mono.pdf"
    _, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-test-b16",
    )

    assert blk.status == BlockStatus.TRANSLATED
    assert issues == []

    out_pdf = pymupdf.open(str(mono_out))
    extracted = out_pdf[0].get_text("text", clip=pymupdf.Rect(blk.bbox)).replace("\xa0", " ")
    page_fonts = [f[3] for f in out_pdf[0].get_fonts()]
    out_pdf.close()

    assert "\x00" not in extracted
    assert "\ufe01" not in extracted
    assert any("Cambria" in fn or "Segoe" in fn for fn in page_fonts)
    for expected_token in ("𝑧", "𝑎", "𝑏", "𝑖", "𝐴", "Φ", "√", "𝑎𝑟𝑐𝑡𝑎𝑛", "−", "𝜋"):
        assert expected_token in extracted, f"Missing token {expected_token!r} in extracted text: {extracted!r}"


def test_unit_b_variation_selector_scoped_handling(tmp_path: Path) -> None:
    """Section 3: Known TeX operator + variation selector pairs (√+U+FE01, ∑+U+FE01) are
    normalized for rendering, whereas unknown variation selector combinations (e.g. A+U+FE05)
    are NOT blindly stripped and instead trigger safe FALLBACK_ORIGINAL + warning.
    """
    pdf_path = tmp_path / "vs_test.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    blk_unknown_vs = Block(
        id="doc-repro16:page-1:block-2",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text="In raw CSI samples, A\ufe05 is an unsupported variation sequence.",
        translation_text="生のCSIサンプルにおいて、A\ufe05 は未対応の異体字セレクタ組み合わせである。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )

    adapter = NativePreservingAdapter()
    mono_out = tmp_path / "vs_unknown_out.pdf"
    _, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_unknown_vs],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-test-vs",
    )

    assert blk_unknown_vs.status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in blk_unknown_vs.warnings
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues)


# ==============================================================================
# Unit C: Math Masking, Prose-vs-Math Disambiguation, Collision, & Span Space Recovery
# ==============================================================================
def test_unit_c_densepose_all_14_blocks_math_masking() -> None:
    """Section 6: Verify that all inline math patterns across DensePose From WiFi
    (complex numbers z = a + bi, radicals A = sqrt(a^2 + b^2), arctan(b/a), -pi to pi,
    circumflex hats, subscripts, superscripts, scientific notation 1e-5, sets, and MSE)
    are masked intact without splitting inside operators/variation selectors.
    """
    src_b16 = (
        "In raw CSI samples (5 consecutive samples visualized in Fig- ure 3(a-b)), "
        "the amplitude (𝐴) and phase (Φ) of each complex ele- ment 𝑧= 𝑎+𝑏𝑖 are computed "
        "using the formulation 𝐴=√︁(𝑎2 + 𝑏2) and Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎). Note that the range "
        "of the arctan function is from −𝜋 to 𝜋 and the phase values outside this range "
        "get wrapped, leading to a discontinuity in phase values. Our first sanitization "
        "step is to unwrap the phase following [10]:"
    )
    masked_b16, items_b16 = mask_inline_protected_elements(src_b16)
    orig_texts = [it.original_text for it in items_b16]
    assert orig_texts == [
        "𝐴",
        "Φ",
        "𝑧= 𝑎+𝑏𝑖",
        "𝐴=√︁(𝑎2 + 𝑏2)",
        "Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎)",
        "−𝜋",
        "𝜋",
    ]
    assert unmask_inline_protected_elements(masked_b16, items_b16) == src_b16

    # Check block-18 (circumflex hat + subscript without swallowing parenthetical prose)
    src_b18 = "ˆ𝜙𝑓 is the sanitized phase values at subcarrier 𝑓 (the 𝑓th frequency)."
    masked_b18, items_b18 = mask_inline_protected_elements(src_b18)
    assert [it.original_text for it in items_b18] == ["ˆ𝜙𝑓", "𝑓", "𝑓"]
    assert unmask_inline_protected_elements(masked_b18, items_b18) == src_b18

    # Check block-13 / block-14 / block-19 / block-26 patterns
    src_misc = (
        "where 𝑀𝑆𝐸(·) uses {𝑃2, 𝑃3, 𝑃4, 𝑃5} and {𝑃∗ 2, 𝑃∗ 3, 𝑃∗ 5} with losses "
        "𝐿𝑐𝑙𝑠, 𝐿𝑏𝑜𝑥, 𝐿𝑑𝑝, 𝐿𝑘𝑝, 𝐿𝑡𝑟 and 𝜆𝑑𝑝= 0.6, learning rate 1𝑒−5 to 1𝑒−3."
    )
    masked_misc, items_misc = mask_inline_protected_elements(src_misc)
    misc_origs = [it.original_text for it in items_misc]
    for expected in (
        "𝑀𝑆𝐸(·)",
        "{𝑃2, 𝑃3, 𝑃4, 𝑃5}",
        "𝐿𝑐𝑙𝑠",
        "𝐿𝑏𝑜𝑥",
        "𝐿𝑑𝑝",
        "𝐿𝑘𝑝",
        "𝐿𝑡𝑟",
        "𝜆𝑑𝑝= 0.6",
        "1𝑒−5",
        "1𝑒−3",
    ):
        assert expected in misc_origs
    assert unmask_inline_protected_elements(masked_misc, items_misc) == src_misc


def test_unit_c_prose_parenthetical_vs_math_function_disambiguation() -> None:
    """Section 6: Ordinary English prose words followed by parenthetical glosses without spaces
    such as `subcarriers(frequencies)` or `samples(frequencies)` must NOT be masked as inline math,
    whereas true mathematical function calls (`arctan(b/a)`, `𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎)`, `sin(x)`, `f(x)`, `N''(f)`)
    are masked.
    """
    src_b20 = (
        "where 𝑖 denotes the index of the measurements in the five consecu- tive samples, "
        "and 𝑗 denotes the index of the subcarriers(frequencies) and samples(frequencies)."
    )
    masked_b20, items_b20 = mask_inline_protected_elements(src_b20)
    origs_b20 = [it.original_text for it in items_b20]
    assert origs_b20 == ["𝑖", "𝑗"]
    assert "subcarriers(frequencies)" in masked_b20
    assert "samples(frequencies)" in masked_b20

    src_funcs = "Compute arctan(b/a), sin(2πf), f(x), P(y|x), and N''(f) in(frequencies)."
    masked_funcs, items_funcs = mask_inline_protected_elements(src_funcs)
    origs_funcs = [it.original_text for it in items_funcs]
    assert "arctan(b/a)" in origs_funcs
    assert "sin(2πf)" in origs_funcs
    assert "f(x)" in origs_funcs
    assert "P(y|x)" in origs_funcs
    assert "N''(f)" in origs_funcs
    assert "in(frequencies)" in masked_funcs


def test_unit_c_preexisting_literal_placeholder_no_collision() -> None:
    """Section 6: If the source text already contains a literal `{v1}`, masking must not
    collide with it, validation must pass when placeholders are preserved, and unmasking
    must restore both the literal `{v1}` and all formulas without chain-expansion.
    """
    src = "Suppose vertex set {v1} satisfies 𝑧= 𝑎+𝑏𝑖 and 𝐴=√︁(𝑎2 + 𝑏2)."
    masked, items = mask_inline_protected_elements(src)
    assert len(items) == 3
    assert [it.placeholder for it in items] == ["{v1}", "{v2}", "{v3}"]
    assert items[0].original_text == "{v1}"
    assert items[1].original_text == "𝑧= 𝑎+𝑏𝑖"
    assert items[2].original_text == "𝐴=√︁(𝑎2 + 𝑏2)"

    # Simulate Japanese translation with reordered placeholders ({v2} and {v3} before {v1})
    ja_trans = "式 {v2} および {v3} を頂点集合 {v1} が満たすとする。"
    val = validate_translation_output(
        source_text=src,
        masked_source_text=masked,
        translated_text=ja_trans,
        protected_items=items,
    )
    assert val.is_valid, f"Validation failed unexpectedly: {val.findings}"

    unmasked = unmask_inline_protected_elements(ja_trans, items)
    assert unmasked == "式 𝑧= 𝑎+𝑏𝑖 および 𝐴=√︁(𝑎2 + 𝑏2) を頂点集合 {v1} が満たすとする。"


def test_unit_c_placeholder_reordering_and_validation_checks() -> None:
    """Section 6: Reordered placeholders in Japanese ({v2} ... {v1}) are valid, while
    missing, duplicated, altered (fullwidth/spaced), and unknown placeholders are flagged.
    """
    src = "The amplitude 𝐴=√︁(𝑎2 + 𝑏2) and phase Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎) are computed."
    masked, items = mask_inline_protected_elements(src)
    assert [it.placeholder for it in items] == ["{v1}", "{v2}"]

    # 1. Reordered placeholders in Japanese -> VALID
    res_reordered = validate_translation_output(
        source_text=src,
        masked_source_text=masked,
        translated_text="位相 {v2} と振幅 {v1} が計算される。",
        protected_items=items,
    )
    assert res_reordered.is_valid

    # 2. Missing placeholder -> PLACEHOLDER_MISSING
    res_missing = validate_translation_output(
        source_text=src,
        masked_source_text=masked,
        translated_text="振幅 {v1} が計算される。",
        protected_items=items,
    )
    assert not res_missing.is_valid
    assert "PLACEHOLDER_MISSING" in res_missing.error_codes

    # 3. Duplicated placeholder -> PLACEHOLDER_DUPLICATED
    res_dup = validate_translation_output(
        source_text=src,
        masked_source_text=masked,
        translated_text="振幅 {v1} と {v1} および位相 {v2} が計算される。",
        protected_items=items,
    )
    assert not res_dup.is_valid
    assert "PLACEHOLDER_DUPLICATED" in res_dup.error_codes

    # 4. Altered placeholder (fullwidth or spaces) -> PLACEHOLDER_ALTERED
    res_altered = validate_translation_output(
        source_text=src,
        masked_source_text=masked,
        translated_text="振幅 ｛v1｝ と位相 { v2 } が計算される。",
        protected_items=items,
    )
    assert not res_altered.is_valid
    assert "PLACEHOLDER_ALTERED" in res_altered.error_codes

    # 5. Unknown / hallucinated placeholder -> PLACEHOLDER_HALLUCINATED
    res_hallucinated = validate_translation_output(
        source_text=src,
        masked_source_text=masked,
        translated_text="振幅 {v1} と位相 {v2} および {v99} が計算される。",
        protected_items=items,
    )
    assert not res_hallucinated.is_valid
    assert "PLACEHOLDER_HALLUCINATED" in res_hallucinated.error_codes


def test_unit_c_inter_span_space_recovery() -> None:
    """Section 6: `_extract_lines_and_style` recovers missing inter-span spaces when a horizontal
    word-space gap exists between a math span and a prose span, without inserting spaces inside
    subscript/superscript attachments or scientific notation.
    """
    adapter = NativePreservingAdapter()
    raw_lines = [
        {
            "spans": [
                {"text": "ment ", "size": 8.97, "font": "LinLibertineT", "flags": 4, "bbox": [318.0, 368.0, 331.49, 379.0]},
                {"text": "𝑧= 𝑎+𝑏𝑖", "size": 8.97, "font": "LibertineMathMI", "flags": 6, "bbox": [331.49, 368.0, 370.45, 379.0]},
                {"text": "are computed using ", "size": 8.88, "font": "LinLibertineT", "flags": 4, "bbox": [372.93, 368.0, 460.0, 379.0]},
                {"text": "𝐴=√︁(", "size": 8.97, "font": "LibertineMathMI", "flags": 6, "bbox": [460.0, 368.0, 529.02, 379.0]},
                {"text": "𝑎", "size": 8.97, "font": "LibertineMathMI", "flags": 6, "bbox": [529.02, 368.0, 534.72, 379.0]},
                {"text": "2", "size": 7.27, "font": "LinLibertineT", "flags": 5, "bbox": [535.03, 365.0, 539.26, 374.0]},
                {"text": " + ", "size": 8.97, "font": "txsys", "flags": 4, "bbox": [539.26, 368.0, 548.55, 379.0]},
                {"text": "𝑏", "size": 8.97, "font": "LibertineMathMI", "flags": 6, "bbox": [548.55, 368.0, 553.67, 379.0]},
                {"text": "2", "size": 7.27, "font": "LinLibertineT", "flags": 5, "bbox": [554.21, 365.0, 558.20, 374.0]},
                {"text": ")", "size": 8.97, "font": "txsys", "flags": 4, "bbox": [558.20, 368.0, 561.0, 379.0]},
            ]
        },
        {
            "spans": [
                {"text": "from ", "size": 8.90, "font": "LinLibertineT", "flags": 4, "bbox": [318.0, 392.0, 336.0, 403.0]},
                {"text": "−𝜋", "size": 8.97, "font": "LibertineMathMI", "flags": 6, "bbox": [336.0, 392.0, 347.89, 403.0]},
                {"text": "to ", "size": 8.90, "font": "LinLibertineT", "flags": 4, "bbox": [350.97, 392.0, 360.0, 403.0]},
                {"text": "𝜋", "size": 8.97, "font": "LibertineMathMI", "flags": 6, "bbox": [360.0, 392.0, 365.70, 403.0]},
                {"text": "and rate 1", "size": 8.90, "font": "LinLibertineT", "flags": 4, "bbox": [368.78, 392.0, 410.0, 403.0]},
                {"text": "𝑒", "size": 8.97, "font": "LibertineMathMI", "flags": 6, "bbox": [410.0, 392.0, 414.0, 403.0]},
                {"text": "−", "size": 8.97, "font": "txsys", "flags": 4, "bbox": [416.78, 392.0, 421.0, 403.0]},
                {"text": "5.", "size": 8.90, "font": "LinLibertineT", "flags": 4, "bbox": [423.15, 392.0, 430.0, 403.0]},
            ]
        },
    ]
    text_lines, _, has_math, has_sub = adapter._extract_lines_and_style(raw_lines)
    assert has_math is True
    assert has_sub is True
    assert text_lines[0] == "ment 𝑧= 𝑎+𝑏𝑖 are computed using 𝐴=√︁(𝑎2 + 𝑏2)"
    assert text_lines[1] == "from −𝜋 to 𝜋 and rate 1𝑒−5."


# ==============================================================================
# Unit D: Structured Inline Math (Superscripts, Subscripts, Hats, Radical Overbar)
# ==============================================================================
@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows Cambria Math/Regular font (cambria.ttc) for real math glyph rendering verification",
)
def test_unit_d_superscript_and_radical_overbar_extraction_and_rendering(tmp_path: Path) -> None:
    """Section 5: Verify that `extract_inline_math_spans` and `typeset_and_export` preserve:
    1. Superscripts (`𝑎2`, `𝑏2`) at smaller font size (`0.78 * fitted_size`) and elevated `origin_y`.
    2. Radical vinculum overbar (`√(𝑎2 + 𝑏2)`) redrawn above the translated `(𝑎2 + 𝑏2)` span.
    """
    pdf_path = tmp_path / "unit_d_b16.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    src_text = (
        "In raw CSI samples (5 consecutive samples visualized in Fig- ure 3(a-b)), "
        "the amplitude (𝐴) and phase (Φ) of each complex ele- ment 𝑧= 𝑎+𝑏𝑖 are computed "
        "using the formulation 𝐴=√︁(𝑎2 + 𝑏2) and Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎). Note that the range "
        "of the arctan function is from −𝜋 to 𝜋 and the phase values outside this range "
        "get wrapped."
    )
    masked, items = mask_inline_protected_elements(src_text)
    blk = Block(
        id="doc-repro16:page-1:block-16",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text=src_text,
        masked_source_text=masked,
        protected_items=items,
        translation_text=(
            "生のCSIサンプル（図3(a-b)）では、各複素要素 {v3} の振幅 ({v1}) と位相 ({v2}) は、"
            "式 {v4} と {v5} を用いて計算される。arctanの範囲は {v6} から {v7} である。"
        ),
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )

    adapter = NativePreservingAdapter()
    mono_out = tmp_path / "unit_d_b16_out.pdf"
    _, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-unit-d-b16",
    )

    assert blk.status == BlockStatus.TRANSLATED
    assert not issues
    roles = {(m.role, m.context_text, m.target_text) for m in blk.inline_math_spans}
    assert ("radicand", "√(𝑎2 + 𝑏2)", "(𝑎2 + 𝑏2)") in roles
    assert ("super", "𝑎2", "2") in roles
    assert ("super", "𝑏2", "2") in roles

    out_pdf = pymupdf.open(str(mono_out))
    page = out_pdf[0]
    d = page.get_text("dict", clip=pymupdf.Rect(blk.bbox))
    all_spans = [s for b in d["blocks"] if b.get("type") == 0 for ln in b["lines"] for s in ln["spans"]]
    sup_spans = [s for s in all_spans if s["text"].strip() == "2"]
    normal_spans = [s for s in all_spans if "𝑎" in s["text"] or "𝑏" in s["text"]]
    assert len(sup_spans) >= 2
    assert normal_spans
    for ss in sup_spans:
        assert ss["size"] < blk.fitted_font_size_pt * 0.85
        # Find normal span on the same line
        same_line_norm = [
            ns for ns in normal_spans if abs(ns["origin"][1] - ss["origin"][1]) < 6.0
        ]
        assert same_line_norm
        assert ss["origin"][1] < same_line_norm[0]["origin"][1] - 1.5

    # Verify that a horizontal radical overbar line was drawn in the output PDF
    horiz_lines = [
        dr["rect"]
        for dr in page.get_drawings()
        if dr.get("rect")
        and abs(dr["rect"].y1 - dr["rect"].y0) <= 1.2
        and (dr["rect"].x1 - dr["rect"].x0) >= 15.0
    ]
    assert len(horiz_lines) >= 2  # Original (covered by white rect) + new translated radical bar
    out_pdf.close()


@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows Cambria Math/Regular font (cambria.ttc) for real math glyph rendering verification",
)
def test_unit_d_circumflex_hat_and_subscript_positioning(tmp_path: Path) -> None:
    """Section 5: Verify that circumflex hats (`ˆ𝜙𝑓`, `ˆ𝑖𝑝`, `ˆ𝑀`) are centered over the base
    character and raised vertically, and subscripts (`𝑓`, `𝑐𝑙𝑠`, `𝑑𝑝`) are rendered at smaller
    size and lowered `origin_y`.
    """
    pdf_path = tmp_path / "unit_d_hat_sub.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    src_text = "where ˆ𝜙𝑓 is the phase and 𝐿𝑐𝑙𝑠, 𝐿𝑑𝑝 are losses."
    masked, items = mask_inline_protected_elements(src_text)
    blk = Block(
        id="doc-repro16:page-1:block-18",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text=src_text,
        masked_source_text=masked,
        protected_items=items,
        inline_math_spans=[
            InlineMathSpan(context_text="ˆ𝜙", target_text="ˆ", role="hat", scale=1.0, dy_em=-0.23),
            InlineMathSpan(context_text="𝜙𝑓", target_text="𝑓", role="sub", scale=0.78, dy_em=0.18),
            InlineMathSpan(context_text="𝐿𝑐𝑙𝑠", target_text="𝑐𝑙𝑠", role="sub", scale=0.78, dy_em=0.18),
            InlineMathSpan(context_text="𝐿𝑑𝑝", target_text="𝑑𝑝", role="sub", scale=0.78, dy_em=0.18),
        ],
        translation_text="ここで {v1} は位相であり、{v2}、{v3} は損失である。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )

    adapter = NativePreservingAdapter()
    mono_out = tmp_path / "unit_d_hat_sub_out.pdf"
    _, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-unit-d-hat",
    )

    assert blk.status == BlockStatus.TRANSLATED
    assert not issues

    out_pdf = pymupdf.open(str(mono_out))
    d = out_pdf[0].get_text("dict", clip=pymupdf.Rect(blk.bbox))
    all_spans = [s for b in d["blocks"] if b.get("type") == 0 for ln in b["lines"] for s in ln["spans"]]
    out_pdf.close()

    hat_span = next(s for s in all_spans if "ˆ" in s["text"])
    phi_span = next(s for s in all_spans if "𝜙" in s["text"])
    sub_f_span = next(s for s in all_spans if "𝑓" in s["text"])
    sub_cls_span = next(s for s in all_spans if "𝑐𝑙𝑠" in s["text"])

    # Hat is raised above phi and overlaps horizontally with phi
    assert hat_span["origin"][1] < phi_span["origin"][1] - 1.2
    assert abs(hat_span["origin"][0] - phi_span["origin"][0]) < 4.0

    # Subscripts are lowered below baseline and have smaller font size
    assert sub_f_span["size"] < phi_span["size"] * 0.85
    assert sub_f_span["origin"][1] > phi_span["origin"][1] + 1.0
    assert sub_cls_span["size"] < phi_span["size"] * 0.85
    assert sub_cls_span["origin"][1] > phi_span["origin"][1] + 1.0


def test_unit_d_non_radical_lines_and_plain_text_not_misclassified() -> None:
    """Section 5: Horizontal rules that do not start at `√` or do not end at an expression
    boundary must NOT be classified as radical overbars, and normal-baseline alphanumeric
    tokens (`𝐸1`, `1𝑒−5`) must NOT be guessed as subscripts/superscripts.
    """
    raw_lines = [
        {
            "bbox": [50.0, 200.0, 300.0, 210.0],
            "spans": [
                {"text": "For instance, ", "size": 9.0, "origin": [50.0, 208.0], "bbox": [50.0, 200.0, 110.0, 210.0]},
                {"text": "𝐸", "size": 9.0, "origin": [110.0, 208.0], "bbox": [110.0, 200.0, 116.0, 210.0]},
                {"text": "1", "size": 9.0, "origin": [116.5, 208.0], "bbox": [116.5, 200.0, 121.0, 210.0]},
                {"text": " and rate 1𝑒−5 with √", "size": 9.0, "origin": [121.0, 208.0], "bbox": [121.0, 200.0, 210.0, 210.0]},
                {"text": "(x + y) in text", "size": 9.0, "origin": [210.0, 208.0], "bbox": [210.0, 200.0, 290.0, 210.0]},
            ],
        }
    ]
    # A full-width table/underline rule from x=50 to x=300 (does not start at √ x1=210)
    unrelated_drawings = [
        {"rect": pymupdf.Rect(50.0, 200.5, 300.0, 200.5), "width": 0.5},
        {"rect": pymupdf.Rect(210.0, 200.5, 350.0, 200.5), "width": 0.5},
    ]
    spans = extract_inline_math_spans(raw_lines, unrelated_drawings)
    assert spans == []


# ==============================================================================
# Unit E: Compatibility with Saved Jobs (`retypeset`), Manual Edits, and New Jobs
# ==============================================================================
@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows Cambria Math/Regular font (cambria.ttc) for real math glyph rendering verification",
)
def test_unit_e_saved_job_retypeset_and_manual_edit_compatibility(tmp_path: Path) -> None:
    """Section 7 (Path ②): Verify that an already-saved job block from the database
    (which has legacy 4-item `protected_items`, empty `inline_math_spans=[]`, and either
    `translation_text` or `manual_translation_text` with `user_protection_override`)
    can be retypeset cleanly without re-running LLM inference or breaking block IDs,
    recovering missing SMP glyphs, superscripts, and radical overbar from the original PDF.
    """
    pdf_path = tmp_path / "unit_e_saved.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    # Synthetic legacy saved state (4 protected items, empty inline_math_spans)
    legacy_blk = Block(
        id="doc-sample000001:page-3:block-16",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=15,
        source_text=(
            "In raw CSI samples (5 consecutive samples visualized in Fig- ure 3(a-b)), "
            "the amplitude (𝐴) and phase (Φ) of each complex ele- ment 𝑧= 𝑎+𝑏𝑖are computed "
            "using the formulation 𝐴=√︁(𝑎2 + 𝑏2) and Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎). Note that the range "
            "of the arctan function is from −𝜋to 𝜋and the phase values outside this range "
            "get wrapped."
        ),
        masked_source_text=(
            "In raw CSI samples (5 consecutive samples visualized in Fig- ure 3(a-b)), "
            "the amplitude (𝐴) and phase ({v1}) of each complex ele- ment 𝑧= 𝑎+𝑏𝑖are computed "
            "using the formulation 𝐴={v2}︁(𝑎2 + 𝑏2) and {v3} = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎). Note that the range "
            "of the arctan function is from {v4}𝜋to 𝜋and the phase values outside this range "
            "get wrapped."
        ),
        protected_items=[
            ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="Φ"),
            ProtectedItem(placeholder="{v2}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="√"),
            ProtectedItem(placeholder="{v3}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="Φ"),
            ProtectedItem(placeholder="{v4}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="−"),
        ],
        inline_math_spans=[],
        translation_text=(
            "生のCSIサンプルでは、各複素要素 𝑧= 𝑎+𝑏𝑖 の振幅 (𝐴) と位相 ({v1}) は、"
            "式 𝐴={v2}︁(𝑎2 + 𝑏2) と {v3} = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎) で計算され、範囲は {v4}𝜋 から 𝜋 である。"
        ),
        manual_translation_text=(
            "【手動修正】各複素要素 𝑧= 𝑎+𝑏𝑖 の振幅 (𝐴) と位相 ({v1}) は、"
            "式 𝐴={v2}︁(𝑎2 + 𝑏2) および {v3} = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎)（範囲 {v4}𝜋〜𝜋）で算出される。"
        ),
        status=BlockStatus.MANUALLY_EDITED,
        user_protection_override="force_translate",
        font_size_pt=8.97,
    )

    adapter = NativePreservingAdapter()
    mono_out = tmp_path / "unit_e_saved_mono.pdf"
    dual_out = tmp_path / "unit_e_saved_dual.pdf"
    updated_blocks, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[legacy_blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-sample000001",
    )

    assert not issues
    assert updated_blocks[0].id == "doc-sample000001:page-3:block-16"
    assert updated_blocks[0].status == BlockStatus.MANUALLY_EDITED
    assert updated_blocks[0].user_protection_override == "force_translate"
    assert len(updated_blocks[0].inline_math_spans) >= 3

    out_pdf = pymupdf.open(str(mono_out))
    txt = out_pdf[0].get_text("text", clip=pymupdf.Rect(legacy_blk.bbox))
    out_pdf.close()

    assert "【手動修正】" in txt
    for token in ("𝑧", "𝑎", "𝑏", "𝑖", "𝐴", "Φ", "√", "𝑎𝑟𝑐𝑡𝑎𝑛", "−", "𝜋"):
        assert token in txt


@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows Cambria Math/Regular font (cambria.ttc) for real math glyph rendering verification",
)
def test_unit_e_new_job_parse_and_typeset_end_to_end(tmp_path: Path) -> None:
    """Section 7 (Path ①): Verify that extracting blocks from a new PDF populates
    recovered inter-span spaces, full inline math masking (`{v1}..{v7}`), and
    structured `inline_math_spans` right at `parse_and_extract_blocks` time.
    """
    pdf_path = tmp_path / "unit_e_new.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    adapter = NativePreservingAdapter()
    blocks = adapter.parse_and_extract_blocks(
        document=doc_model,
        page_indices=[0],
        job_config=TranslationJobConfig(),
    )
    b16 = next(b for b in blocks if "amplitude" in b.source_text)
    assert "𝑧= 𝑎+𝑏𝑖 are" in b16.source_text
    assert "−𝜋 to 𝜋 and" in b16.source_text
    origs = [it.original_text for it in b16.protected_items]
    assert "𝑧= 𝑎+𝑏𝑖" in origs
    assert "𝐴=√(𝑎2 + 𝑏2)" in origs
    assert "Φ = 𝑎𝑟𝑐𝑡𝑎𝑛(𝑏/𝑎)" in origs
    assert "−𝜋" in origs
    assert "𝜋" in origs
    roles = {(m.role, m.context_text, m.target_text) for m in b16.inline_math_spans}
    assert ("radicand", "√(𝑎2 + 𝑏2)", "(𝑎2 + 𝑏2)") in roles
    assert ("super", "𝑎2", "2") in roles
    assert ("super", "𝑏2", "2") in roles


def test_item4_tounicode_smp_minimal_repro_and_idempotence(tmp_path: Path) -> None:
    """Item 4: Demonstrate minimal reproduction of MuPDF's 5-digit hex `<1xxxx>`
    ToUnicode bug before `_fix_embedded_tounicode_smp`, verify that the fix restores exact
    SMP characters (`𝑃` U+1D443, `𝜙` U+1D719) alongside BMP characters (`A`), and
    verify idempotence when applied twice.
    """
    from backend.pdf.adapters.native_preserving_adapter import (
        _fix_embedded_tounicode_smp,
    )

    math_fp = AppConfig(runtime_dir=tmp_path / "rt_cfg").font_math_path
    assert math_fp is not None and math_fp.exists()

    # 1. Minimal failing reproduction BEFORE fix
    raw_doc = pymupdf.open()
    p0 = raw_doc.new_page(width=300, height=120)
    p0.insert_font(fontname="F_MATH", fontfile=str(math_fp))
    p0.insert_text(pymupdf.Point(20, 50), "A 𝑃 𝜙", fontsize=12.0, fontname="F_MATH")
    unfixed_pdf = tmp_path / "unfixed_smp.pdf"
    raw_doc.save(str(unfixed_pdf), garbage=2, deflate=True)
    raw_doc.close()

    reopened_unfixed = pymupdf.open(str(unfixed_pdf))
    unfixed_text = reopened_unfixed[0].get_text("text")
    reopened_unfixed.close()
    # Before fix, MuPDF writes <1d443> in /ToUnicode and reads back a corrupted BMP char instead of U+1D443 ('𝑃')
    assert "𝑃" not in unfixed_text
    assert "𝜙" not in unfixed_text

    # 2. Apply scoped `_fix_embedded_tounicode_smp` once and then a second time (idempotence)
    fix_doc = pymupdf.open(str(unfixed_pdf))
    updated_first = _fix_embedded_tounicode_smp(fix_doc, target_font_tags=("F_JA", "F_MATH"))
    assert updated_first == 1
    updated_second = _fix_embedded_tounicode_smp(fix_doc, target_font_tags=("F_JA", "F_MATH"))
    assert updated_second == 0

    fixed_pdf = tmp_path / "fixed_smp.pdf"
    fix_doc.save(str(fixed_pdf), garbage=2, deflate=True)
    fix_doc.close()

    reopened_fixed = pymupdf.open(str(fixed_pdf))
    fixed_text = reopened_fixed[0].get_text("text")
    reopened_fixed.close()
    assert "A" in fixed_text
    assert "𝑃" in fixed_text
    assert "𝜙" in fixed_text


def test_item4_tounicode_cmap_formats_and_original_font_protection(tmp_path: Path) -> None:
    """Item 4: Verify `_rewrite_tounicode_cmap_smp_bytes` on valid surrogate pairs, mixed
    BMP+SMP lines, `beginbfrange`, and unsupported CMap sections (`begincidchar`), and
    verify that original PDF font `/ToUnicode` streams are never modified.
    """
    from backend.pdf.adapters.native_preserving_adapter import (
        _collect_document_tounicode_xrefs,
        _fix_embedded_tounicode_smp,
        _rewrite_tounicode_cmap_smp_bytes,
    )

    sample_cmap = (
        b"/CIDInit /ProcSet findresource begin\n"
        b"4 beginbfchar\n"
        b"<0001> <0041> <0002> <1d443>\n"
        b"<0003> <D835DC43>\n"
        b"<0004> <00660069>\n"
        b"endbfchar\n"
        b"2 beginbfrange\n"
        b"<0010> <0010> <1d719>\n"
        b"<0020> <0021> [<0042> <1d44e>]\n"
        b"endbfrange\n"
        b"1 begincidchar\n"
        b"<0030> <1d443>\n"
        b"endcidchar\n"
    )
    rewritten = _rewrite_tounicode_cmap_smp_bytes(sample_cmap)
    # BMP <0041>, valid surrogate <D835DC43>, ligature <00660069>, and begincidchar <1d443> untouched
    assert b"<0001> <0041> <0002> <D835DC43>" in rewritten
    assert b"<0003> <D835DC43>" in rewritten
    assert b"<0004> <00660069>" in rewritten
    # bfrange SMP entries converted to UTF-16BE surrogate pairs
    assert b"<0010> <0010> <D835DF19>" in rewritten
    assert b"<0020> <0021> [<0042> <D835DC4E>]" in rewritten
    # Unsupported begincidchar section left untouched
    assert b"1 begincidchar\n<0030> <1d443>\nendcidchar" in rewritten
    # Idempotent on second application
    assert _rewrite_tounicode_cmap_smp_bytes(rewritten) == rewritten

    # Verify original PDF font CMap is never modified when protected or not named F_JA / F_MATH
    math_fp = AppConfig(runtime_dir=tmp_path / "rt_cfg").font_math_path
    assert math_fp is not None
    orig_doc = pymupdf.open()
    page = orig_doc.new_page(width=200, height=100)
    page.insert_font(fontname="F_ORIG_FONT", fontfile=str(math_fp))
    page.insert_text(pymupdf.Point(10, 40), "𝑃", fontsize=11.0, fontname="F_ORIG_FONT")
    orig_pdf = tmp_path / "orig_font.pdf"
    orig_doc.save(str(orig_pdf), garbage=2, deflate=True)
    orig_doc.close()

    check_doc = pymupdf.open(str(orig_pdf))
    orig_tu_xrefs = _collect_document_tounicode_xrefs(check_doc)
    assert len(orig_tu_xrefs) == 1
    tu_xref = next(iter(orig_tu_xrefs))
    before_bytes = check_doc.xref_stream(tu_xref)
    assert b"<1d411>" in before_bytes.lower()

    updated = _fix_embedded_tounicode_smp(
        check_doc,
        target_font_tags=("F_JA", "F_MATH"),
        protected_tounicode_xrefs=orig_tu_xrefs,
    )
    assert updated == 0
    assert check_doc.xref_stream(tu_xref) == before_bytes
    check_doc.close()


def test_item5_overlapping_translated_blocks_fallback_to_original(tmp_path: Path) -> None:
    """Item 5 (merged fragment render on colliding non-sibling pair): When two non-sibling
    translatable blocks on the same page overlap vertically and fit in their union bbox
    without straddling protected regions or leaving exposed spans, they merge into a
    single representative rendering with `MERGED_FRAGMENT_RENDER` (`fallback_applied=False`).
    """
    pdf_path = tmp_path / "overlap_blocks.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(pymupdf.Point(318, 450), "Upper split paragraph line with {P*_2, ..., P*_14}", fontsize=9.0)
    page.insert_text(pymupdf.Point(318, 482), "Lower split paragraph continuation line in original PDF", fontsize=9.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-overlap-test",
        original_filename="overlap_blocks.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    b1 = Block(
        id="doc-overlap-test:page-0:block-13",
        page_index=0,
        reading_order=0,
        bbox=[317.62, 435.59, 559.71, 468.49],
        kind=BlockKind.PARAGRAPH,
        source_text="Upper split paragraph line with {P*_2, ..., P*_14}",
        masked_source_text="Upper split paragraph line with {v1}",
        translation_text="上側の分割段落の日本語訳であり、下側ブロックと大きく重複しています。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.0,
    )
    b2 = Block(
        id="doc-overlap-test:page-0:block-14",
        page_index=0,
        reading_order=1,
        bbox=[317.95, 457.01, 558.20, 485.00],
        kind=BlockKind.PARAGRAPH,
        source_text="Lower split paragraph continuation line in original PDF",
        masked_source_text="Lower split paragraph continuation line in original PDF",
        translation_text="下側の分割段落の日本語訳です。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.0,
    )

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "overlap_mono.pdf"
    updated_blocks, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[b1, b2],
        page_indices=[0],
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-overlap",
        job_config=TranslationJobConfig(),
    )

    assert updated_blocks[0].status == BlockStatus.TRANSLATED
    assert "MERGED_FRAGMENT_RENDER" in updated_blocks[0].warnings
    assert updated_blocks[1].status == BlockStatus.TRANSLATED
    assert "MERGED_FRAGMENT_RENDER" in updated_blocks[1].warnings
    merged_issues = [iss for iss in issues if iss.code == "MERGED_FRAGMENT_RENDER"]
    assert len(merged_issues) == 2
    assert all(iss.fallback_applied is False for iss in merged_issues)
    assert all(iss.severity.value == "warning" for iss in merged_issues)

    out_doc = pymupdf.open(str(mono_out))
    out_txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "上側の分割段落の日本語訳" in out_txt
    assert "下側の分割段落の日本語訳です" in out_txt
    assert "Upper split paragraph line" not in out_txt
    assert "Lower split paragraph continuation line" not in out_txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_out,
        blocks=updated_blocks,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_item6_case1_placeholder_missing_dup_unknown_altered(tmp_path: Path) -> None:
    """Item 6 (Case 1): Verify missing, duplicated, unknown (`{v99}`), and altered
    (`[v1]`, `{v1_mod}`, `｛v1｝`, `{ v1 }`) placeholders are caught by validation and
    trigger safe `FALLBACK_ORIGINAL` before redaction.
    """
    from backend.pdf.adapters.native_preserving_adapter import (
        _find_unresolved_placeholders,
    )

    p_items = [
        ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="𝛼 = 1"),
    ]
    # 1. Missing placeholder
    res_missing = validate_translation_output(
        source_text="Where 𝛼 = 1 holds.",
        masked_source_text="Where {v1} holds.",
        translated_text="ここで成り立つ。",
        protected_items=p_items,
        finish_reason="stop",
    )
    assert not res_missing.is_valid
    assert any(f.code == "PLACEHOLDER_MISSING" for f in res_missing.findings)

    # 2. Duplicated placeholder
    res_dup = validate_translation_output(
        source_text="Where 𝛼 = 1 holds.",
        masked_source_text="Where {v1} holds.",
        translated_text="{v1} と {v1} が成り立つ。",
        protected_items=p_items,
        finish_reason="stop",
    )
    assert not res_dup.is_valid
    assert any(f.code == "PLACEHOLDER_DUPLICATED" for f in res_dup.findings)

    # 3. Unknown placeholder {v99}
    res_unk = validate_translation_output(
        source_text="Where 𝛼 = 1 holds.",
        masked_source_text="Where {v1} holds.",
        translated_text="{v1} と {v99} が成り立つ。",
        protected_items=p_items,
        finish_reason="stop",
    )
    assert not res_unk.is_valid
    assert any(f.code == "PLACEHOLDER_HALLUCINATED" for f in res_unk.findings)

    # 4. Altered placeholders ([v1], {v1_mod}, ｛v1｝, { v1 }) caught both by validator and typeset pre-check
    for altered in ("[v1] が成り立つ。", "{v1} と {v1_mod} が成り立つ。", "｛v1｝ が成り立つ。", "{ v1 } が成り立つ。"):
        res_alt = validate_translation_output(
            source_text="Where 𝛼 = 1 holds.",
            masked_source_text="Where {v1} holds.",
            translated_text=altered,
            protected_items=p_items,
            finish_reason="stop",
        )
        assert not res_alt.is_valid
        assert any(f.code in ("PLACEHOLDER_ALTERED", "PLACEHOLDER_MISSING") for f in res_alt.findings)
        unresolved = _find_unresolved_placeholders(
            unmask_inline_protected_elements(altered, p_items),
            "Where 𝛼 = 1 holds.",
        )
        assert len(unresolved) >= 1, f"Expected altered placeholder in {altered!r} to be detected"


def test_item6_case2_and_3_literal_placeholder_and_pua_collision() -> None:
    """Item 6 (Cases 2 & 3): Verify that pre-existing literal `{v1}` AND pre-existing
    literal Private Use Area characters (`\\uE100`, `\\uE101`) in `source_text` never
    collide with generated sentinels or chain-expand during unmasking.
    """
    src = "Literal {v1} and PUA \ue100 \ue101 with math 𝛼 = 𝛽 + 1 in text."
    masked, items = mask_inline_protected_elements(src)
    # Literal PUA characters must still be intact in masked text
    assert "\ue100" in masked
    assert "\ue101" in masked
    # Both literal {v1} and math 𝛼 = 𝛽 + 1 are protected as distinct placeholders
    assert len(items) == 2
    assert items[0].original_text == "{v1}"
    assert items[1].original_text == "𝛼 = 𝛽 + 1"

    restored = unmask_inline_protected_elements(masked, items)
    assert restored == src


def test_item6_case4_repeated_identical_math_string_with_conflicting_roles() -> None:
    """Item 6 (Case 4): When the exact same string (e.g. `𝑥2` or `𝑎1`) appears multiple
    times within the same block with different sub/superscript structures (e.g. `x^2` and
    `x_2`, or `a_1` and baseline `a1`), `extract_inline_math_spans` must detect the
    conflict and exclude the ambiguous span so neither occurrence gets mis-styled.
    """
    raw_lines = [
        {
            "bbox": [10.0, 10.0, 220.0, 22.0],
            "spans": [
                # First occurrence: x^2 (superscript 2, origin y=15.0 < baseline 18.0)
                {"text": "𝑥", "size": 10.0, "origin": [10.0, 18.0], "bbox": [10.0, 10.0, 16.0, 20.0]},
                {"text": "2", "size": 7.0, "origin": [16.2, 15.0], "bbox": [16.2, 9.0, 20.0, 16.0]},
                {"text": " and ", "size": 10.0, "origin": [21.0, 18.0], "bbox": [21.0, 10.0, 42.0, 20.0]},
                # Second occurrence: x_2 (subscript 2, origin y=20.5 > baseline 18.0)
                {"text": "𝑥", "size": 10.0, "origin": [43.0, 18.0], "bbox": [43.0, 10.0, 49.0, 20.0]},
                {"text": "2", "size": 7.0, "origin": [49.2, 20.5], "bbox": [49.2, 14.0, 53.0, 22.0]},
                {"text": " plus ", "size": 10.0, "origin": [54.0, 18.0], "bbox": [54.0, 10.0, 80.0, 20.0]},
                # Third occurrence: a_1 (subscript 1) followed by baseline normal "𝑎1"
                {"text": "𝑎", "size": 10.0, "origin": [81.0, 18.0], "bbox": [81.0, 10.0, 87.0, 20.0]},
                {"text": "1", "size": 7.0, "origin": [87.2, 20.5], "bbox": [87.2, 14.0, 91.0, 22.0]},
                {"text": " vs 𝑎1", "size": 10.0, "origin": [92.0, 18.0], "bbox": [92.0, 10.0, 125.0, 20.0]},
                # Fourth occurrence: split-target collision b1^2 vs b_{12} (same context "𝑏12", different targets)
                {"text": " 𝑏1", "size": 10.0, "origin": [126.0, 18.0], "bbox": [126.0, 10.0, 138.0, 20.0]},
                {"text": "2", "size": 7.0, "origin": [138.2, 15.0], "bbox": [138.2, 9.0, 142.0, 16.0]},
                {"text": " 𝑏", "size": 10.0, "origin": [143.0, 18.0], "bbox": [143.0, 10.0, 149.0, 20.0]},
                {"text": "12", "size": 7.0, "origin": [149.2, 20.5], "bbox": [149.2, 14.0, 157.0, 22.0]},
                # Unambiguous control: y^3 (only appears as superscript)
                {"text": " 𝑦", "size": 10.0, "origin": [158.0, 18.0], "bbox": [158.0, 10.0, 166.0, 20.0]},
                {"text": "3", "size": 7.0, "origin": [166.2, 15.0], "bbox": [166.2, 9.0, 170.0, 16.0]},
            ],
        }
    ]
    spans = extract_inline_math_spans(raw_lines)
    non_ambiguous_spans = [s for s in spans if not s.ambiguous]
    ambiguous_spans = [s for s in spans if s.ambiguous]
    ctx_set = {(s.context_text, s.target_text, s.role) for s in non_ambiguous_spans}
    # Conflicting "𝑥2" (super vs sub), "𝑎1" (sub vs normal), and "𝑏12" (different targets)
    # must not be kept as unambiguous, and must instead be propagated with ambiguous=True.
    assert not any(s.context_text == "𝑥2" for s in non_ambiguous_spans)
    assert not any(s.context_text == "𝑎1" for s in non_ambiguous_spans)
    assert not any(s.context_text == "𝑏12" for s in non_ambiguous_spans)
    assert any(s.context_text == "𝑥2" and s.ambiguous for s in ambiguous_spans)
    assert any(s.context_text == "𝑎1" and s.ambiguous for s in ambiguous_spans)
    assert any(s.context_text == "𝑏12" and s.ambiguous for s in ambiguous_spans)
    # Unambiguous "𝑦3" (super) is preserved
    assert ("𝑦3", "3", "super") in ctx_set


def test_item6_case5_and_6_manual_edit_reordering_and_no_false_span_application(tmp_path: Path) -> None:
    """Item 6 (Cases 5 & 6): Verify that manual edits can reorder/duplicate `{vN}`
    placeholders while retaining their math spans, and that deleting `{vN}` and typing
    plain text (e.g. `x2` or `Modelx2`) never falsely triggers source `inline_math_spans`.
    """
    pdf_path = tmp_path / "manual_edit_case56.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=200)
    page.insert_text(pymupdf.Point(20, 40), "Values x2 and y3 are used.", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-man-56",
        original_filename="manual_edit_case56.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    # Case 5: Reordered {v2} before {v1}, and {v1} used while {v2} is kept
    # Case 6: If {v1} ("x2") is omitted by user and user writes plain "x2", x2 is NOT styled as subscript
    blk = Block(
        id="doc-man-56:page-0:block-1",
        page_index=0,
        reading_order=0,
        bbox=[20.0, 25.0, 360.0, 80.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Values x2 and y3 are used.",
        masked_source_text="Values {v1} and {v2} are used.",
        protected_items=[
            ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="x2"),
            ProtectedItem(placeholder="{v2}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="y3"),
        ],
        inline_math_spans=[
            InlineMathSpan(context_text="x2", target_text="2", role="sub", scale=0.78, dy_em=0.18),
            InlineMathSpan(context_text="y3", target_text="3", role="super", scale=0.78, dy_em=-0.29),
        ],
        translation_text="値 {v1} と {v2} を使用する。",
        # User removed {v1} and typed plain identifier "x2" manually, while keeping {v2} twice
        manual_translation_text="手動で {v2}（もう一度 {v2}）および普通の文字列 x2 を記述した。",
        status=BlockStatus.MANUALLY_EDITED,
        font_size_pt=10.0,
    )

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "manual_56_mono.pdf"
    updated_blocks, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-man-56",
        job_config=TranslationJobConfig(),
    )
    assert not issues
    assert updated_blocks[0].status == BlockStatus.MANUALLY_EDITED

    out_doc = pymupdf.open(str(mono_out))
    raw_dict = out_doc[0].get_text("dict")
    out_doc.close()
    spans = [
        s
        for b in raw_dict["blocks"]
        if b.get("type", 0) == 0
        for ln in b["lines"]
        for s in ln["spans"]
    ]
    # "3" in {v2} ("y3") was rendered at superscript scale (< 9.0pt), whereas "x2" was rendered as normal baseline text
    three_spans = [s for s in spans if "3" in s["text"]]
    x2_spans = [s for s in spans if "x2" in s["text"] or s["text"].strip() == "2"]
    assert three_spans and all(float(s["size"]) < 9.0 for s in three_spans)
    assert x2_spans and all(float(s["size"]) >= 9.5 for s in x2_spans)


def test_item6_case7_missing_math_font_triggers_safe_fallback(tmp_path: Path) -> None:
    """Item 6 (Case 7): When `font_math_path` and `font_symbol_path` are unavailable (`None`),
    a block containing SMP mathematical symbols (`𝑃` U+1D443) that `NotoSerifJP` lacks must
    safely fall back to `FALLBACK_ORIGINAL` with `UNRENDERABLE_GLYPH_FALLBACK` before redaction.
    """
    pdf_path = tmp_path / "no_math_font.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=150)
    page.insert_text(pymupdf.Point(20, 50), "Original English with math P.", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-nomath",
        original_filename="no_math_font.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk = Block(
        id="doc-nomath:page-0:block-1",
        page_index=0,
        reading_order=0,
        bbox=[20.0, 35.0, 300.0, 75.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Original English with math 𝑃.",
        masked_source_text="Original English with math {v1}.",
        protected_items=[
            ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="𝑃"),
        ],
        translation_text="数式 {v1} を含む翻訳。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )

    cfg = AppConfig(runtime_dir=tmp_path / "rt", font_math_path=None, font_symbol_path=None)
    adapter = NativePreservingAdapter(config=cfg)
    mono_out = tmp_path / "nomath_mono.pdf"
    updated_blocks, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-nomath",
        job_config=TranslationJobConfig(),
    )
    assert updated_blocks[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in updated_blocks[0].warnings
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues)

    out_doc = pymupdf.open(str(mono_out))
    out_txt = out_doc[0].get_text("text")
    out_doc.close()
    assert "Original English with math P." in out_txt


def test_item6_case8_adjacent_fallback_and_protected_skip_not_erased_by_redaction(tmp_path: Path) -> None:
    """Item 6 (Case 8): When a `TRANSLATED` block's bbox is flush against an adjacent
    `FALLBACK_ORIGINAL` block above/below or a `PROTECTED_SKIP` block on the left/right,
    redacting the `TRANSLATED` block must never erase glyphs in the adjacent blocks.
    """
    pdf_path = tmp_path / "adj_redaction.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=500, height=300)
    page.insert_text(pymupdf.Point(30, 48), "TOP FALLBACK ORIGINAL LINE", fontsize=10.0)
    page.insert_text(pymupdf.Point(30, 68), "MIDDLE TRANSLATED LINE TO REPLACE", fontsize=10.0)
    page.insert_text(pymupdf.Point(30, 92), "BOTTOM PROTECTED SKIP FORMULA E=mc2", fontsize=10.0)
    page.insert_text(pymupdf.Point(280, 68), "RIGHT SIDE PROTECTED TEXT", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-adj",
        original_filename="adj_redaction.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    b_top = Block(
        id="doc-adj:page-0:block-1",
        page_index=0,
        reading_order=0,
        bbox=[28.0, 36.0, 260.0, 53.0],
        kind=BlockKind.PARAGRAPH,
        source_text="TOP FALLBACK ORIGINAL LINE",
        status=BlockStatus.FALLBACK_ORIGINAL,
        font_size_pt=10.0,
    )
    b_mid = Block(
        id="doc-adj:page-0:block-2",
        page_index=0,
        reading_order=1,
        # Flush within 0.2pt of b_top, b_bot, and b_right
        bbox=[28.0, 52.8, 278.2, 79.2],
        kind=BlockKind.PARAGRAPH,
        source_text="MIDDLE TRANSLATED LINE TO REPLACE",
        masked_source_text="MIDDLE TRANSLATED LINE TO REPLACE",
        translation_text="中央の翻訳済みテキスト",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    b_bot = Block(
        id="doc-adj:page-0:block-3",
        page_index=0,
        reading_order=2,
        bbox=[28.0, 79.0, 260.0, 98.0],
        kind=BlockKind.ISOLATED_FORMULA,
        source_text="BOTTOM PROTECTED SKIP FORMULA E=mc2",
        status=BlockStatus.PROTECTED_SKIP,
        font_size_pt=10.0,
    )
    b_right = Block(
        id="doc-adj:page-0:block-4",
        page_index=0,
        reading_order=3,
        bbox=[278.0, 54.0, 460.0, 78.0],
        kind=BlockKind.PARAGRAPH,
        source_text="RIGHT SIDE PROTECTED TEXT",
        status=BlockStatus.FALLBACK_ORIGINAL,
        font_size_pt=10.0,
    )

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "adj_mono.pdf"
    updated_blocks, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[b_top, b_mid, b_bot, b_right],
        page_indices=[0],
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-adj",
        job_config=TranslationJobConfig(),
    )
    assert not issues
    assert updated_blocks[1].status == BlockStatus.TRANSLATED

    out_doc = pymupdf.open(str(mono_out))
    out_txt = out_doc[0].get_text("text")
    out_doc.close()
    assert "TOP FALLBACK ORIGINAL LINE" in out_txt
    assert "BOTTOM PROTECTED SKIP FORMULA E=mc2" in out_txt
    assert "RIGHT SIDE PROTECTED TEXT" in out_txt
    assert "中央の翻訳済みテキスト" in out_txt
    assert "MIDDLE TRANSLATED LINE TO REPLACE" not in out_txt


@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\YuGothR.ttc").exists()
    or not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows YuGothR.ttc and cambria.ttc fonts",
)
def test_yugothr_fallback_prefers_math_font_for_minus_and_hat(tmp_path: Path) -> None:
    """When NotoSerifJP is absent and Japanese rendering falls back to YuGothR.ttc,
    math operators (U+2212) and accents (U+02C6) must route to F_MATH (Cambria) so
    YuGothR's shared-GID ToUnicode collisions (U+FF0D / U+0302) do not corrupt extraction.
    """
    pdf_path = tmp_path / "yugothr_math.pdf"
    doc_model = _make_densepose_p3_block16_pdf(pdf_path)

    src_text = "where ˆ𝜙𝑓 is the phase in −𝜋 to 𝜋."
    masked, items = mask_inline_protected_elements(src_text)
    blk = Block(
        id="doc-yugothr:page-1:block-1",
        page_index=0,
        bbox=[318.0, 357.0, 560.0, 433.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text=src_text,
        masked_source_text=masked,
        protected_items=items,
        inline_math_spans=[
            InlineMathSpan(context_text="ˆ𝜙", target_text="ˆ", role="hat", scale=1.0, dy_em=-0.23),
            InlineMathSpan(context_text="𝜙𝑓", target_text="𝑓", role="sub", scale=0.78, dy_em=0.18),
        ],
        translation_text="ここで位相 {v1} の範囲は {v2} から {v3} までである。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=8.97,
    )

    cfg = AppConfig(
        runtime_dir=tmp_path / "rt",
        font_serif_path=Path(r"C:\Windows\Fonts\YuGothR.ttc"),
        font_sans_path=Path(r"C:\Windows\Fonts\YuGothR.ttc"),
        font_math_path=Path(r"C:\Windows\Fonts\cambria.ttc"),
    )
    adapter = NativePreservingAdapter(config=cfg)
    mono_out = tmp_path / "yugothr_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-yugothr",
    )

    assert not issues
    assert updated[0].status == BlockStatus.TRANSLATED

    out_pdf = pymupdf.open(str(mono_out))
    extracted = out_pdf[0].get_text("text", clip=pymupdf.Rect(blk.bbox)).replace("\xa0", " ")
    out_pdf.close()

    assert "−" in extracted
    assert "－" not in extracted
    assert "ˆ" in extracted
    assert "𝜋" in extracted


def test_review_item1_conflicting_math_roles_e2e_fallback_and_warning(tmp_path: Path) -> None:
    """PR review #1: A block containing x^2 (super), x_2 (sub), and normal x2 must NOT
    silently drop InlineMathSpans and flatten everything to plain 'x2'. It must either
    preserve each role unambiguously or safely fall back to original + warning before redaction.
    """
    pdf_path = tmp_path / "item1_ambiguous_math.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=400)
    # Build one paragraph block [40, 40, 420, 80] with x^2, x_2, and baseline x2
    page.insert_text(pymupdf.Point(40, 60), "Consider x", fontsize=10.0)
    page.insert_text(pymupdf.Point(89, 55), "2", fontsize=6.5)  # superscript
    page.insert_text(pymupdf.Point(94, 60), ", x", fontsize=10.0)
    page.insert_text(pymupdf.Point(108, 63), "2", fontsize=6.5)  # subscript
    page.insert_text(pymupdf.Point(114, 60), ", and model x2 here.", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-rev-item1",
        original_filename="item1_ambiguous_math.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    blocks = adapter.parse_and_extract_blocks(
        document=doc_model,
        page_indices=[0],
        job_config=TranslationJobConfig(),
    )
    assert len(blocks) == 1
    blk = blocks[0]
    blk.translation_text = "x2 と x2 と通常モデル x2 を考える。"
    blk.status = BlockStatus.TRANSLATED

    mono_out = tmp_path / "item1_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-rev-item1",
    )

    assert updated[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert "AMBIGUOUS_INLINE_MATH_FALLBACK" in updated[0].warnings
    assert any(iss.code == "AMBIGUOUS_INLINE_MATH_FALLBACK" for iss in issues)

    out_pdf = pymupdf.open(str(mono_out))
    d = out_pdf[0].get_text("dict")
    spans = [s for b in d["blocks"] if b.get("type") == 0 for ln in b["lines"] for s in ln["spans"]]
    out_txt = out_pdf[0].get_text("text")
    out_pdf.close()

    # Original PDF math roles (super 2 raised, sub 2 lowered, normal x2 retained) must survive intact
    assert "Consider x" in out_txt
    assert "考える" not in out_txt
    assert any(s["text"].strip() == "2" and s["size"] < 8.0 and s["origin"][1] < 58.0 for s in spans)
    assert any(s["text"].strip() == "2" and s["size"] < 8.0 and s["origin"][1] > 61.5 for s in spans)


def test_review_item2_fit_checks_horizontal_width_including_long_tokens_and_kinsoku(tmp_path: Path) -> None:
    """PR review #2: fit_japanese_text_in_bbox and wrap_japanese_kinsoku must verify
    horizontal extent of every rendered line against bbox width: long formulas, long URLs/words,
    mixed Japanese+math, and kinsoku line-end punctuation must never overflow horizontally.
    """
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    ja_font = pymupdf.Font(fontfile=str(cfg.font_serif_path)) if cfg.font_serif_path and cfg.font_serif_path.exists() else pymupdf.Font("japan-s")
    math_font = pymupdf.Font(fontfile=str(cfg.font_math_path)) if cfg.font_math_path and cfg.font_math_path.exists() else None
    math_tag = "F_MATH" if math_font is not None else None

    narrow_bbox = [20.0, 20.0, 110.0, 220.0]  # 90pt wide, very tall (200pt)
    box_w = narrow_bbox[2] - narrow_bbox[0]

    # 1. Long unbreakable inline formula wider than 90pt even at 8.0pt
    long_formula = "𝑎_1+𝑎_2+𝑎_3+𝑎_4+𝑎_5+𝑎_6+𝑎_7+𝑎_8=∑_𝑖^𝑁 𝑏_𝑖"
    _, _, fits_formula = fit_japanese_text_in_bbox(
        long_formula,
        narrow_bbox,
        initial_font_size=10.0,
        min_font_size=8.0,
        ja_font=ja_font,
        math_font=math_font,
    )
    assert fits_formula is False

    # 2. Long English word & long URL wider than 90pt even at 8.0pt
    for long_tok in (
        "https://example.org/very/long/academic/supplement/appendix/dataset_v2.json",
        "Pneumonoultramicroscopicsilicovolcanoconiosis",
    ):
        _, _, fits_tok = fit_japanese_text_in_bbox(
            long_tok,
            narrow_bbox,
            initial_font_size=10.0,
            min_font_size=8.0,
            ja_font=ja_font,
            math_font=math_font,
        )
        assert fits_tok is False

    # 3. Japanese before & after math that fits only if wrapped cleanly, never overflowing bbox width
    mixed_text = "この解析では 𝑎+𝑏+𝑐=𝑑 を用いて結果を計算する。"
    fitted_sz, wrapped, fits_mixed = fit_japanese_text_in_bbox(
        mixed_text,
        narrow_bbox,
        initial_font_size=10.0,
        min_font_size=8.0,
        ja_font=ja_font,
        math_font=math_font,
    )
    assert fits_mixed is True
    for ln in wrapped:
        _, _, line_w, _, _ = _build_styled_line_plan(
            line_str=ln,
            font_size_pt=fitted_sz,
            ja_font_tag="F_JA",
            ja_font=ja_font,
            math_font_tag=math_tag,
            math_font=math_font,
        )
        assert line_w <= box_w + 1e-3

    # 4. Kinsoku overhang check: punctuation near right edge must neither start next line nor overflow box_w
    kinsoku_text = "日本語の文章を狭い枠へ配置するテストです。"
    k_sz, k_lines, k_fits = fit_japanese_text_in_bbox(
        kinsoku_text,
        [20.0, 20.0, 120.0, 220.0],  # 100pt wide (close to 10 chars at 10pt)
        initial_font_size=10.0,
        min_font_size=8.0,
        ja_font=ja_font,
        math_font=math_font,
    )
    assert k_fits is True
    for ln in k_lines:
        assert not ln.startswith(("。", "、", "）", "」"))
        _, _, lw, _, _ = _build_styled_line_plan(
            line_str=ln,
            font_size_pt=k_sz,
            ja_font_tag="F_JA",
            ja_font=ja_font,
            math_font_tag=math_tag,
            math_font=math_font,
        )
        assert lw <= 100.0 + 1e-3

    # Fractional initial font size stepping (e.g. 8.97 -> 8.47 -> 8.0) must still test min_font_size=8.0
    frac_sz, frac_lines, frac_fits = fit_japanese_text_in_bbox(
        "本手法の総損失は、次のように計算される。",
        [317.69, 538.49, 486.13, 547.46],
        initial_font_size=8.97,
        min_font_size=8.0,
        ja_font=ja_font,
        math_font=math_font,
    )
    assert frac_fits is True
    assert frac_sz == 8.0
    assert len(frac_lines) == 1

    # Space-containing stacked math context & Unicode operator formulas must never be split across wrap lines
    stacked_spans = [
        InlineMathSpan(context_text="𝑃abc", target_text="abc", role="super", scale=0.78, dy_em=-0.29),
        InlineMathSpan(context_text="𝑃abc i", target_text="i", role="sub", scale=0.78, dy_em=0.18),
    ]
    stk_wrapped = wrap_japanese_kinsoku(
        "ここでは係数 𝑃abc i および 𝐴×𝐵=𝐶∈ℝ を使う。",
        max_width_pt=105.0,
        font_size_pt=10.0,
        ja_font=ja_font,
        math_font=math_font,
        inline_math_spans=stacked_spans,
    )
    assert any("𝑃abc i" in ln for ln in stk_wrapped)
    assert any("𝐴×𝐵=𝐶∈ℝ" in ln for ln in stk_wrapped)

    # Also verify end-to-end typeset triggers TYPESETTING_OVERFLOW_FALLBACK on long URL
    pdf_path = tmp_path / "item2_overflow.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=300)
    page.insert_text(pymupdf.Point(20, 40), "Short src.", fontsize=9.0)
    doc.save(str(pdf_path))
    doc.close()
    doc_model = Document(
        id="doc-rev-item2",
        original_filename="item2_overflow.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk = Block(
        id="doc-rev-item2:page-1:block-1",
        page_index=0,
        bbox=[20.0, 25.0, 110.0, 225.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Short src.",
        translation_text="https://example.org/very/long/academic/supplement/appendix/dataset_v2.json",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.0,
    )
    mono_out = tmp_path / "item2_mono.pdf"
    updated, issues = NativePreservingAdapter(config=cfg).typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-rev-item2",
    )
    assert updated[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TYPESETTING_OVERFLOW_FALLBACK" in updated[0].warnings
    assert any(iss.code == "TYPESETTING_OVERFLOW_FALLBACK" for iss in issues)


def test_review_item3_stacked_multi_char_super_and_sub_coordinates(tmp_path: Path) -> None:
    """PR review #3: Multi-char stacked super/subscripts (P^{abc}_{i}, P^{*}_{index}, P^{ab}_{cd})
    followed by '+ Q' or Japanese must align subscript start x0 with superscript GROUP start x0,
    keep subscript characters contiguous, and start following text at max(sup_x1, sub_x1).
    """
    pdf_path = tmp_path / "item3_stacked.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=400)
    page.insert_text(pymupdf.Point(40, 60), "Base text to replace", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-rev-item3",
        original_filename="item3_stacked.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    spans_list = [
        # Case 1: P^{abc}_{i} + Q  (super 'abc' wider than sub 'i')
        InlineMathSpan(context_text="𝑃abc", target_text="abc", role="super", scale=0.78, dy_em=-0.29),
        InlineMathSpan(context_text="𝑃abc i", target_text="i", role="sub", scale=0.78, dy_em=0.18),
        # Case 2: P^{*}_{index} は (sub 'index' wider than super '∗')
        InlineMathSpan(context_text="𝑃∗", target_text="∗", role="super", scale=0.78, dy_em=-0.29),
        InlineMathSpan(context_text="𝑃∗ index", target_text="index", role="sub", scale=0.78, dy_em=0.18),
        # Case 3: P^{ab}_{cd} + Q
        InlineMathSpan(context_text="𝑃ab", target_text="ab", role="super", scale=0.78, dy_em=-0.29),
        InlineMathSpan(context_text="𝑃ab cd", target_text="cd", role="sub", scale=0.78, dy_em=0.18),
    ]
    trn = "式 𝑃abc i + 𝑄、𝑃∗ index は係数、𝑃ab cd + 𝑄 である。"
    blk = Block(
        id="doc-rev-item3:page-1:block-1",
        page_index=0,
        bbox=[40.0, 40.0, 560.0, 120.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Base text to replace",
        inline_math_spans=spans_list,
        translation_text=trn,
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )

    mono_out = tmp_path / "item3_mono.pdf"
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-rev-item3",
    )
    assert not issues
    assert updated[0].status == BlockStatus.TRANSLATED

    out_pdf = pymupdf.open(str(mono_out))
    d = out_pdf[0].get_text("dict")
    pdf_spans = [s for b in d["blocks"] if b.get("type") == 0 for ln in b["lines"] for s in ln["spans"]]
    out_pdf.close()

    # Check P^{abc}_{i} + Q (with space and without space)
    spans_list_nospace = [
        InlineMathSpan(context_text="𝑃abc", target_text="abc", role="super", scale=0.78, dy_em=-0.29),
        InlineMathSpan(context_text="𝑃abci", target_text="i", role="sub", scale=0.78, dy_em=0.18),
    ]
    _, _, w_nospace, _, _ = _build_styled_line_plan(
        "𝑃abci + 𝑄",
        font_size_pt=10.0,
        ja_font_tag="F_JA",
        ja_font=None,
        inline_math_spans=spans_list_nospace,
    )
    assert w_nospace > 0

    s_abc = next(s for s in pdf_spans if "abc" in s["text"])
    s_i = next(s for s in pdf_spans if s["text"].strip() == "i" and s["size"] < 8.5)
    assert abs(s_i["bbox"][0] - s_abc["bbox"][0]) < 1.0, f"sub 'i' x0={s_i['bbox'][0]} != super 'abc' x0={s_abc['bbox'][0]}"
    # Trailing '+' (ja_font) and '𝑄' (math_font) are rendered in adjacent spans after max(sup, sub)
    after_abc_plus = [s for s in pdf_spans if s["bbox"][0] > s_abc["bbox"][0] and abs(s["origin"][1] - (s_abc["origin"][1] + 2.9)) < 10.0 and s["text"].strip() == "+"]
    after_abc_q = [s for s in pdf_spans if s["bbox"][0] > s_abc["bbox"][0] and "𝑄" in s["text"]]
    assert after_abc_plus and after_abc_plus[0]["bbox"][0] >= s_abc["bbox"][2] - 0.5
    assert after_abc_q and after_abc_q[0]["bbox"][0] > after_abc_plus[0]["bbox"][2] - 0.5

    # Check P^{*}_{index} followed by Japanese 'は係数'
    s_star = next(s for s in pdf_spans if "∗" in s["text"])
    s_index = next(s for s in pdf_spans if "index" in s["text"])
    assert abs(s_index["bbox"][0] - s_star["bbox"][0]) < 1.0, f"sub 'index' x0={s_index['bbox'][0]} != super '*' x0={s_star['bbox'][0]}"
    after_index = next(s for s in pdf_spans if "は係数" in s["text"])
    assert after_index["bbox"][0] >= s_index["bbox"][2] - 0.5, f"'は係数' x0={after_index['bbox'][0]} overlaps 'index' x1={s_index['bbox'][2]}"

    # Check P^{ab}_{cd} + Q
    s_ab = next(s for s in pdf_spans if s["text"].strip() == "ab" and s["size"] < 8.5)
    s_cd = next(s for s in pdf_spans if s["text"].strip() == "cd" and s["size"] < 8.5)
    assert abs(s_cd["bbox"][0] - s_ab["bbox"][0]) < 1.0
    after_cd_plus = [s for s in pdf_spans if s["bbox"][0] > s_ab["bbox"][0] and abs(s["origin"][1] - (s_ab["origin"][1] + 2.9)) < 10.0 and s["text"].strip() == "+"]
    assert after_cd_plus and after_cd_plus[0]["bbox"][0] >= max(s_ab["bbox"][2], s_cd["bbox"][2]) - 0.5

    # Also verify extraction handles multi-char stacked super/sub spans (P^{abc}_{i}, P^{*}_{index}, P^{ab}_{cd})
    extracted_stacked = extract_inline_math_spans(
        [
            {
                "spans": [
                    {"text": "𝑃", "size": 10.0, "origin": [40.0, 60.0], "bbox": [40.0, 50.0, 46.0, 62.0]},
                    {"text": "abc", "size": 7.0, "origin": [46.0, 56.0], "bbox": [46.0, 49.0, 58.0, 57.0]},
                    {"text": "i", "size": 7.0, "origin": [46.2, 63.0], "bbox": [46.2, 57.0, 49.0, 64.0]},
                    {"text": " and 𝑃", "size": 10.0, "origin": [60.0, 60.0], "bbox": [60.0, 50.0, 82.0, 62.0]},
                    {"text": "ab", "size": 7.0, "origin": [82.0, 56.0], "bbox": [82.0, 49.0, 90.0, 57.0]},
                    {"text": "cd", "size": 7.0, "origin": [82.2, 63.0], "bbox": [82.2, 57.0, 90.2, 64.0]},
                ]
            }
        ]
    )
    ex_pairs = {(s.context_text, s.target_text, s.role) for s in extracted_stacked if not s.ambiguous}
    assert ("𝑃abc", "abc", "super") in ex_pairs
    assert ("𝑃abci", "i", "sub") in ex_pairs
    assert ("𝑃ab", "ab", "super") in ex_pairs
    assert ("𝑃abcd", "cd", "sub") in ex_pairs


def test_review_item4_order_independent_protection_convergence(tmp_path: Path) -> None:
    """PR review #4: Reordering blocks on a page must produce identical protection status,
    warnings, and visual PDF output even when a later block triggers fallback after
    overlapping an earlier candidate block.
    """
    pdf_path = tmp_path / "item4_order.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text(pymupdf.Point(40, 60), "FIRST BLOCK CONTENT HERE", fontsize=10.0)
    page.insert_text(pymupdf.Point(40, 74), "SECOND OVERFLOW BLOCK CONTENT", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-rev-item4",
        original_filename="item4_order.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    def _make_pair() -> tuple[Block, Block]:
        # Mild overlap: A=[40, 48, 240, 78] (h=30, area=6000), B=[40, 72, 240, 88] (h=16, area=3200)
        # Overlap height=6, x=200 => area=1200 => ir(B)=0.375? Keep 0.05 < ir < 0.20 so Pre-check 0 does NOT fire:
        # A=[40, 45, 240, 75] (area=6000), B=[40, 72, 240, 102] (area=6000): overlap y=3.0 < 4.5 (Pre-check 0 y_ov>=4.5 skips),
        # area=600 => ir=0.10 > 0.05 (Phase 2 PROTECTED_REGION_OVERLAP_FALLBACK DOES fire!)
        blk_a = Block(
            id="doc-rev-item4:page-1:block-1",
            page_index=0,
            bbox=[40.0, 45.0, 240.0, 75.0],
            kind=BlockKind.PARAGRAPH,
            reading_order=1,
            source_text="FIRST BLOCK CONTENT HERE",
            translation_text="最初のブロックの翻訳文です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        blk_b = Block(
            id="doc-rev-item4:page-1:block-2",
            page_index=0,
            bbox=[40.0, 72.0, 240.0, 102.0],
            kind=BlockKind.PARAGRAPH,
            reading_order=2,
            source_text="SECOND OVERFLOW BLOCK CONTENT",
            # Deliberately overflows blk_b bbox -> TYPESETTING_OVERFLOW_FALLBACK
            translation_text="とても長い日本語訳文を狭い枠へ詰め込もうとして最小フォントサイズでも必ず溢れるテスト文です。" * 4,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        return blk_a, blk_b

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    a1, b1 = _make_pair()
    out_ab = tmp_path / "item4_ab.pdf"
    res_ab, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=[a1, b1],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=out_ab,
        dual_output_path=None,
        job_id="job-item4-ab",
    )

    a2, b2 = _make_pair()
    out_ba = tmp_path / "item4_ba.pdf"
    res_ba, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=[b2, a2],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=out_ba,
        dual_output_path=None,
        job_id="job-item4-ba",
    )

    by_id_ab = {b.id: (b.status, tuple(b.warnings)) for b in res_ab}
    by_id_ba = {b.id: (b.status, tuple(b.warnings)) for b in res_ba}
    assert by_id_ab == by_id_ba
    assert by_id_ab["doc-rev-item4:page-1:block-1"][0] == BlockStatus.TRANSLATED
    assert "PROTECTED_OVERLAP_TRIMMED" in by_id_ab["doc-rev-item4:page-1:block-1"][1]
    assert by_id_ab["doc-rev-item4:page-1:block-2"][0] == BlockStatus.FALLBACK_ORIGINAL
    assert "TYPESETTING_OVERFLOW_FALLBACK" in by_id_ab["doc-rev-item4:page-1:block-2"][1]

    d1, d2 = pymupdf.open(str(out_ab)), pymupdf.open(str(out_ba))
    pix1 = d1[0].get_pixmap(dpi=100).tobytes("png")
    pix2 = d2[0].get_pixmap(dpi=100).tobytes("png")
    txt1 = d1[0].get_text("text")
    txt2 = d2[0].get_text("text")
    d1.close()
    d2.close()
    assert txt1 == txt2
    assert pix1 == pix2


def test_review_item5_overbar_whiteout_preserves_adjacent_protected_objects(tmp_path: Path) -> None:
    """PR review #5: Clearing an approved block's `orig_overbar_bbox` with white rect must
    respect `protected_boxes` (PROTECTED_SKIP / FALLBACK_ORIGINAL / manual ProtectionRegion)
    and never paint white over adjacent protected text or vector lines.
    """
    pdf_path = tmp_path / "item5_overbar_prot.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=220)
    # Translatable block bbox=[40, 60, 220, 100] with radical overbar at [120, 61.0, 160, 61.5]
    page.insert_text(pymupdf.Point(40, 74), "Formula A=√(a2+b2) ends.", fontsize=9.0)
    page.draw_line(pymupdf.Point(120, 61.2), pymupdf.Point(160, 61.2), color=(0, 0, 0), width=0.8)
    # Adjacent PROTECTED_SKIP block directly above overbar padding ([115, 48, 220, 60.4]):
    # Note expanded whiteout rect `oy0 - 1.0 = 60.0` reaches 0.4pt INTO protected bbox [48..60.4]!
    page.insert_text(pymupdf.Point(122, 59.0), "PROTECTED KEEP", fontsize=9.0, color=(0, 0, 0))
    page.draw_line(pymupdf.Point(120, 60.2), pymupdf.Point(160, 60.2), color=(0, 0, 0), width=1.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-rev-item5",
        original_filename="item5_overbar_prot.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    blk_trans = Block(
        id="doc-rev-item5:page-1:block-1",
        page_index=0,
        bbox=[40.0, 60.6, 220.0, 100.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text="Formula 𝐴=√(𝑎2+𝑏2) ends.",
        inline_math_spans=[
            InlineMathSpan(
                context_text="√(𝑎2+𝑏2)",
                target_text="(𝑎2+𝑏2)",
                role="radicand",
                scale=1.0,
                dy_em=0.0,
                overbar=True,
                orig_overbar_bbox=[120.0, 61.0, 160.0, 61.5],
            )
        ],
        translation_text="式 𝐴=√(𝑎2+𝑏2) である。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.0,
    )
    blk_prot = Block(
        id="doc-rev-item5:page-1:block-2",
        page_index=0,
        bbox=[115.0, 48.0, 220.0, 60.4],
        kind=BlockKind.ISOLATED_FORMULA,
        reading_order=2,
        source_text="PROTECTED KEEP",
        status=BlockStatus.PROTECTED_SKIP,
        font_size_pt=9.0,
    )
    manual_reg = ProtectionRegion(
        id="reg-item5",
        document_id=doc_model.id,
        page_index=0,
        bbox=[115.0, 48.0, 220.0, 60.4],
        mode=ProtectionMode.PROTECT_AS_FORMULA,
    )

    mono_out = tmp_path / "item5_mono.pdf"
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_trans, blk_prot],
        page_indices=[0],
        manual_regions=[manual_reg],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-rev-item5",
    )
    assert not issues
    assert updated[0].status == BlockStatus.TRANSLATED

    out_pdf = pymupdf.open(str(mono_out))
    # Verify protected line at y=60.2 (inside [60.15..60.35] inside protected bbox) is NOT painted white
    prot_pix = out_pdf[0].get_pixmap(clip=pymupdf.Rect(125, 60.15, 155, 60.35), dpi=288)
    samples = prot_pix.samples
    n_comp = prot_pix.n
    has_dark_pixel = any(
        samples[i] < 200 or samples[i + 1] < 200 or samples[i + 2] < 200
        for i in range(0, len(samples), n_comp)
    )
    prot_txt = out_pdf[0].get_text("text", clip=pymupdf.Rect(115.0, 48.0, 220.0, 60.5))
    out_pdf.close()

    assert "PROTECTED KEEP" in prot_txt
    assert has_dark_pixel, "Overbar whiteout painted white over protected graphic inside protected bbox"


@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows Cambria Math/Regular font (cambria.ttc) for real math glyph rendering verification",
)
def test_fix_a_japanese_following_subscript_and_superscript_not_suppressed(tmp_path: Path) -> None:
    """Issue A: Directly following Japanese particles/words must NOT suppress inline math
    subscripts, superscripts, or hats, while partial matches before ASCII/math/Greek
    alphanumerics remain suppressed, and manual-edit/ambiguous fallback remain intact.
    """
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    ja_font = pymupdf.Font(fontfile=str(cfg.font_serif_path)) if cfg.font_serif_path else None
    math_font = pymupdf.Font(fontfile=str(cfg.font_math_path)) if cfg.font_math_path else None

    def _plan_roles(line_str: str, spans: list[InlineMathSpan], font_size: float = 10.0):
        runs, _, _, _, _ = _build_styled_line_plan(
            line_str,
            font_size,
            "F_JA",
            ja_font,
            "F_MATH",
            math_font,
            spans,
        )
        return [(text, round(run_sz, 3), round(dy_pt, 3)) for _, _, text, _, dy_pt, run_sz in runs]

    # 1. Exact 5 DensePose subscript cases + superscript + Japanese + punctuation/space/newline
    p5_p7_spans = [
        InlineMathSpan(context_text="𝐿𝑡𝑟", target_text="𝑡𝑟", role="sub", scale=0.78, dy_em=0.18),
        InlineMathSpan(context_text="𝐿𝑐𝑙𝑠", target_text="𝑐𝑙𝑠", role="sub", scale=0.78, dy_em=0.18),
        InlineMathSpan(context_text="𝐿𝑏𝑜𝑥", target_text="𝑏𝑜𝑥", role="sub", scale=0.78, dy_em=0.18),
        InlineMathSpan(context_text="𝑃𝑗", target_text="𝑗", role="sub", scale=0.78, dy_em=0.18),
        InlineMathSpan(context_text="𝑖𝑝", target_text="𝑝", role="sub", scale=0.78, dy_em=0.18),
        InlineMathSpan(context_text="ˆ𝑖", target_text="ˆ", role="hat", scale=1.0, dy_em=-0.23),
        InlineMathSpan(context_text="𝑎2", target_text="2", role="super", scale=0.78, dy_em=-0.30),
        InlineMathSpan(context_text="𝑥𝑛", target_text="𝑛", role="super", scale=0.78, dy_em=-0.30),
    ]

    for line, expected_sub in [
        ("𝐿𝑡𝑟は小さい", "𝑡𝑟"),
        ("分類損失𝐿𝑐𝑙𝑠および重み", "𝑐𝑙𝑠"),
        ("𝑃𝑗は座標を表す", "𝑗"),
        ("𝑖𝑝および点対", "𝑝"),
        ("𝐿𝑐𝑙𝑠、次項", "𝑐𝑙𝑠"),
        ("𝑃𝑗 次の値", "𝑗"),
        ("𝐿𝑏𝑜𝑥\n改行後", "𝑏𝑜𝑥"),
    ]:
        runs = _plan_roles(line, p5_p7_spans)
        sub_runs = [r for r in runs if r[0] == expected_sub and r[1] == 7.8 and r[2] == 1.8]
        assert sub_runs, f"Expected subscript run {expected_sub!r} in {line!r}, got {runs}"

    hat_sub_runs = _plan_roles("ˆ𝑖𝑝は指数", p5_p7_spans)
    assert ("ˆ", 10.0, -2.3) in hat_sub_runs, f"Expected raised hat in {hat_sub_runs}"
    assert ("𝑝", 7.8, 1.8) in hat_sub_runs, f"Expected lowered subscript '𝑝' in {hat_sub_runs}"

    for line, expected_sup in [("𝑎2は正", "2"), ("𝑥𝑛である", "𝑛")]:
        runs = _plan_roles(line, p5_p7_spans)
        assert (expected_sup, 7.8, -3.0) in runs, f"Expected superscript {expected_sup!r} in {runs}"

    # 2. Partial-match rejection before ASCII, math alphanumerics, and Greek continuation
    partial_cases = [
        ("𝑎20 は正", [InlineMathSpan(context_text="𝑎2", target_text="2", role="super", scale=0.78, dy_em=-0.30)], 7.8),
        ("𝑥abc は変数", [InlineMathSpan(context_text="𝑥ab", target_text="ab", role="sub", scale=0.78, dy_em=0.18)], 7.8),
        ("𝐿𝑐𝑙𝑠 は損失", [InlineMathSpan(context_text="𝐿𝑐", target_text="𝑐", role="sub", scale=0.78, dy_em=0.18)], 7.8),
        ("Φαβは角度", [InlineMathSpan(context_text="Φα", target_text="α", role="sub", scale=0.78, dy_em=0.18)], 7.8),
    ]
    for line, spans, forbidden_sz in partial_cases:
        runs = _plan_roles(line, spans)
        assert all(r[1] != forbidden_sz and r[2] == 0.0 for r in runs), (
            f"False partial math styling triggered for {line!r}: {runs}"
        )

    # 3. Repeated identical formula in one string with differing trailing characters
    repeated_spans = [
        InlineMathSpan(context_text="𝐿𝑐𝑙𝑠", target_text="𝑐𝑙𝑠", role="sub", scale=0.78, dy_em=0.18),
    ]
    repeated_line = "損失 𝐿𝑐𝑙𝑠は重要で、𝐿𝑐𝑙𝑠および次の𝐿𝑐𝑙𝑠。ただし 𝐿𝑐𝑙𝑠abc は部分一致しない。"
    rep_runs = _plan_roles(repeated_line, repeated_spans)
    styled_cls = [r for r in rep_runs if r[0] == "𝑐𝑙𝑠" and r[1] == 7.8 and r[2] == 1.8]
    normal_cls_runs = [r for r in rep_runs if "𝑐𝑙𝑠" in r[0] and r[1] == 10.0 and r[2] == 0.0]
    assert len(styled_cls) == 3, f"Expected 3 styled 𝑐𝑙𝑠 runs (は/および/。), got {rep_runs}"
    assert len(normal_cls_runs) == 1, f"Expected 4th 𝑐𝑙𝑠 before abc to remain unstyled, got {rep_runs}"

    # 4. End-to-end PDF span size and baseline verification across Mono and Dual outputs
    # Includes TRANSLATED block, MANUALLY_EDITED block, and AMBIGUOUS_INLINE_MATH_FALLBACK block
    pdf_path = tmp_path / "fix_a_e2e.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=520, height=340)
    page.insert_text(
        pymupdf.Point(40, 72),
        "Loss L_tr and L_cls, P_j, i_p, hat i_p, a^2, x^n.",
        fontsize=9.0,
    )
    page.insert_text(pymupdf.Point(40, 172), "Manual check P_j here.", fontsize=9.0)
    page.insert_text(pymupdf.Point(40, 222), "Ambiguous x^2 and x_2 term.", fontsize=9.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-fix-a",
        original_filename="fix_a_e2e.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk_trans = Block(
        id="doc-fix-a:page-1:block-1",
        page_index=0,
        bbox=[38.0, 58.0, 480.0, 145.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text="Loss L_tr and L_cls, P_j, i_p, hat i_p, a^2, x^n.",
        inline_math_spans=p5_p7_spans,
        translation_text="損失𝐿𝑡𝑟は小さく、分類損失𝐿𝑐𝑙𝑠および𝑃𝑗は安定し、𝑖𝑝およびˆ𝑖𝑝は項𝑎2は正、𝑥𝑛である。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.0,
    )
    blk_manual = Block(
        id="doc-fix-a:page-1:block-2",
        page_index=0,
        bbox=[38.0, 158.0, 400.0, 195.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=2,
        source_text="Manual check 𝑃𝑗 here.",
        inline_math_spans=[
            InlineMathSpan(context_text="𝑃𝑗", target_text="𝑗", role="sub", scale=0.78, dy_em=0.18),
        ],
        translation_text="自動訳𝑃𝑗。",
        manual_translation_text="手動確認：𝑃𝑗は維持する。",
        status=BlockStatus.MANUALLY_EDITED,
        font_size_pt=9.0,
    )
    blk_ambig = Block(
        id="doc-fix-a:page-1:block-3",
        page_index=0,
        bbox=[38.0, 208.0, 400.0, 245.0],
        kind=BlockKind.PARAGRAPH,
        reading_order=3,
        source_text="Ambiguous x^2 and x_2 term.",
        inline_math_spans=[
            InlineMathSpan(context_text="x2", target_text="2", role="super", scale=0.78, dy_em=-0.30, ambiguous=True),
            InlineMathSpan(context_text="x2", target_text="2", role="sub", scale=0.78, dy_em=0.18, ambiguous=True),
        ],
        translation_text="曖昧な x2 と x2 の項。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.0,
    )

    mono_out = tmp_path / "fix_a_mono.pdf"
    dual_out = tmp_path / "fix_a_dual.pdf"
    adapter = NativePreservingAdapter(config=cfg)
    updated, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_trans, blk_manual, blk_ambig],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-fix-a",
    )
    by_id = {b.id: b for b in updated}
    assert by_id["doc-fix-a:page-1:block-1"].status == BlockStatus.TRANSLATED
    assert by_id["doc-fix-a:page-1:block-2"].status == BlockStatus.MANUALLY_EDITED
    assert by_id["doc-fix-a:page-1:block-3"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "AMBIGUOUS_INLINE_MATH_FALLBACK" in by_id["doc-fix-a:page-1:block-3"].warnings

    for out_path, x_off in [(mono_out, 0.0), (dual_out, 520.0)]:
        out_doc = pymupdf.open(str(out_path))
        trans_clip = pymupdf.Rect(
            blk_trans.bbox[0] + x_off,
            blk_trans.bbox[1],
            blk_trans.bbox[2] + x_off,
            blk_trans.bbox[3],
        )
        manual_clip = pymupdf.Rect(
            blk_manual.bbox[0] + x_off,
            blk_manual.bbox[1],
            blk_manual.bbox[2] + x_off,
            blk_manual.bbox[3],
        )
        page_dict = out_doc[0].get_text("dict", clip=trans_clip)
        manual_dict = out_doc[0].get_text("dict", clip=manual_clip)
        out_doc.close()

        spans = [
            sp
            for blk in page_dict["blocks"]
            for ln in blk.get("lines", [])
            for sp in ln.get("spans", [])
            if sp["text"].strip()
        ]
        base_spans = [sp for sp in spans if "小さく" in sp["text"] or "損失" in sp["text"]]
        assert base_spans, f"Missing base Japanese span in {out_path.name}: {spans}"
        base_sz = base_spans[0]["size"]
        base_y = base_spans[0]["origin"][1]

        for expected_sub in ["𝑡𝑟", "𝑐𝑙𝑠", "𝑗"]:
            hits = [sp for sp in spans if sp["text"] == expected_sub]
            assert hits, f"Expected dedicated subscript span {expected_sub!r} in {out_path.name}: {spans}"
            assert hits[0]["size"] < base_sz * 0.85
            assert hits[0]["origin"][1] > base_y + base_sz * 0.10

        p_hits = [sp for sp in spans if sp["text"] == "𝑝"]
        assert len(p_hits) >= 2, f"Expected two subscript '𝑝' spans (𝑖𝑝および + ˆ𝑖𝑝は) in {out_path.name}: {spans}"
        for ph in p_hits[:2]:
            assert ph["size"] < base_sz * 0.85
            assert ph["origin"][1] > base_y + base_sz * 0.10

        hat_hits = [sp for sp in spans if sp["text"] == "ˆ"]
        assert hat_hits, f"Expected dedicated hat span in {out_path.name}: {spans}"
        assert hat_hits[0]["origin"][1] < base_y - base_sz * 0.12

        for expected_sup in ["2", "𝑛"]:
            sup_hits = [sp for sp in spans if sp["text"] == expected_sup]
            assert sup_hits, f"Expected dedicated superscript span {expected_sup!r} in {out_path.name}: {spans}"
            assert sup_hits[0]["size"] < base_sz * 0.85
            assert sup_hits[0]["origin"][1] < base_y - base_sz * 0.15

        manual_spans = [
            sp
            for blk in manual_dict["blocks"]
            for ln in blk.get("lines", [])
            for sp in ln.get("spans", [])
            if sp["text"].strip()
        ]
        manual_base = [sp for sp in manual_spans if "手動" in sp["text"]][0]
        manual_j = [sp for sp in manual_spans if sp["text"] == "𝑗"]
        assert manual_j and manual_j[0]["size"] < manual_base["size"] * 0.85
        assert manual_j[0]["origin"][1] > manual_base["origin"][1] + manual_base["size"] * 0.10


def test_fix_b_narrow_bbox_subcaptions_fallback_without_overhang(tmp_path: Path) -> None:
    """Issue B: Narrow bboxes (width < 10pt or height < 8pt, e.g. DensePose p.10 '(a)'-'d')
    must be judged against their actual bbox width/height rather than a 10pt x 8pt floor,
    triggering TYPESETTING_OVERFLOW_FALLBACK and keeping original text inside the box.
    """
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    ja_font = pymupdf.Font(fontfile=str(cfg.font_serif_path)) if cfg.font_serif_path else None
    math_font = pymupdf.Font(fontfile=str(cfg.font_math_path)) if cfg.font_math_path else None
    assert ja_font is not None

    # 1. Font-independent sub-10pt overflow test: '(i)' at 8pt is ~8.2-8.3pt (< 10pt, > 7.5pt)
    # In unmodified code max(10.0, 7.5) inflated width to 10.0pt and wrongly returned fits=True!
    narrow_w = ja_font.text_length("(i)", 8.0) - 0.8
    assert narrow_w < 10.0
    sz_sub10, _, fits_sub10 = fit_japanese_text_in_bbox(
        "(i)",
        [10.0, 20.0, 10.0 + narrow_w, 34.0],
        initial_font_size=7.0,
        min_font_size=8.0,
        ja_font=ja_font,
        math_font=math_font,
    )
    assert fits_sub10 is False
    assert sz_sub10 == 8.0

    # 2. Exact DensePose p.10 (a)-(d) bounding boxes MUST all fail fit (no 10pt width floor)
    p10_boxes = [
        ("(a)", [113.60, 230.79, 121.44, 237.76]),
        ("(b)", [242.66, 230.79, 250.92, 237.76]),
        ("(c)", [372.33, 230.79, 379.79, 237.76]),
        ("(d)", [501.20, 230.79, 509.39, 237.76]),
    ]
    for label, box in p10_boxes:
        fitted_sz, _, fits = fit_japanese_text_in_bbox(
            label,
            box,
            initial_font_size=6.97,
            min_font_size=8.0,
            ja_font=ja_font,
            math_font=math_font,
        )
        assert fits is False, f"{label} unexpectedly reported fits=True for width={box[2]-box[0]:.2f}"
        assert fitted_sz == 8.0

    # 3. Degenerate zero/negative dimension bboxes return fits=False cleanly; tiny valid bbox fits
    for degen in ([10.0, 20.0, 10.0, 30.0], [10.0, 20.0, 5.0, 30.0], [10.0, 20.0, 50.0, 20.0]):
        _, degen_lines, degen_fits = fit_japanese_text_in_bbox(
            "a", degen, initial_font_size=8.0, min_font_size=8.0, ja_font=ja_font, math_font=math_font
        )
        assert degen_fits is False
        assert degen_lines == []

    tiny_w = ja_font.text_length("i", 8.0) + 1.0
    assert tiny_w < 10.0
    _, tiny_lines, tiny_fits = fit_japanese_text_in_bbox(
        "i",
        [10.0, 20.0, 10.0 + tiny_w, 34.0],
        initial_font_size=8.0,
        min_font_size=8.0,
        ja_font=ja_font,
        math_font=math_font,
    )
    assert tiny_fits is True
    assert tiny_lines == ["i"]

    # 4. End-to-end PDF typesetting reproduction of DensePose p.10 (a)-(d)
    pdf_path = tmp_path / "fix_b_p10.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    for label, box in p10_boxes:
        page.insert_text(pymupdf.Point(box[0], box[3] - 1.2), label, fontsize=6.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-fix-b",
        original_filename="fix_b_p10.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blocks = [
        Block(
            id=f"doc-fix-b:page-1:block-{idx}",
            page_index=0,
            bbox=box,
            kind=BlockKind.PARAGRAPH,
            reading_order=idx,
            source_text=label,
            translation_text=label,
            status=BlockStatus.TRANSLATED,
            font_size_pt=6.97,
        )
        for idx, (label, box) in enumerate(p10_boxes, start=1)
    ]

    mono_out = tmp_path / "fix_b_mono.pdf"
    dual_out = tmp_path / "fix_b_dual.pdf"
    adapter = NativePreservingAdapter(config=cfg)
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-fix-b",
    )
    assert len(updated) == 4
    for blk in updated:
        assert blk.status == BlockStatus.FALLBACK_ORIGINAL
        assert "TYPESETTING_OVERFLOW_FALLBACK" in blk.warnings
    assert len([iss for iss in issues if iss.code == "TYPESETTING_OVERFLOW_FALLBACK"]) == 4

    for out_path, x_off in [(mono_out, 0.0), (dual_out, 612.0)]:
        out_pdf = pymupdf.open(str(out_path))
        for label, box in p10_boxes:
            clip = pymupdf.Rect(
                box[0] + x_off - 1.0,
                box[1] - 2.0,
                box[2] + x_off + 5.0,
                box[3] + 3.0,
            )
            spans = [
                sp
                for b in out_pdf[0].get_text("dict", clip=clip)["blocks"]
                for ln in b.get("lines", [])
                for sp in ln.get("spans", [])
                if sp["text"].strip()
            ]
            assert spans, f"Missing preserved original text {label!r} in {out_path.name}"
            for sp in spans:
                assert sp["bbox"][2] <= box[2] + x_off + 0.5, (
                    f"{label} span overflows original right edge in {out_path.name}: "
                    f"span_x1={sp['bbox'][2]:.2f} > box_x1={box[2] + x_off:.2f}"
                )
        out_pdf.close()


def test_prose_stopword_and_decimal_subscript_no_false_ambiguity(tmp_path: Path) -> None:
    """Ensure:
    - Upright lowercase prose stopwords ('at' in normal English prose) do not collide
      with subscript math 'a_t' -> no bogus AMBIGUOUS_INLINE_MATH_FALLBACK.
    - Decimal subscripts spanned across 't', '1', '.', '5', 's' do not emit '.5' pseudo-math spans.
    - MANUALLY_EDITED blocks never inspect stale `translation_text` or get downgraded to FALLBACK_ORIGINAL
      by heuristic script ambiguity when manual text renders cleanly.
    """
    from backend.pdf.adapters.native_preserving_adapter import extract_inline_math_spans

    lines_prose_at = [
        {
            "spans": [
                {"text": "The window starts ", "size": 10.0, "font": "CMR10", "origin": [72.0, 120.0], "bbox": [72.0, 110.0, 145.0, 122.0]},
                {"text": "at", "size": 10.0, "font": "CMR10", "origin": [146.0, 120.0], "bbox": [146.0, 110.0, 155.0, 122.0]},
                {"text": " the initial frame and outputs ", "size": 10.0, "font": "CMR10", "origin": [156.0, 120.0], "bbox": [156.0, 110.0, 280.0, 122.0]},
                {"text": "a", "size": 10.0, "font": "CMMI10", "origin": [281.0, 120.0], "bbox": [281.0, 110.0, 286.0, 122.0]},
                {"text": "t", "size": 7.0, "font": "CMMI7", "origin": [286.5, 121.8], "bbox": [286.5, 115.0, 290.0, 123.5]},
                {"text": ".", "size": 10.0, "font": "CMR10", "origin": [290.2, 120.0], "bbox": [290.2, 110.0, 293.0, 122.0]},
            ]
        }
    ]
    spans_at = extract_inline_math_spans(lines_prose_at, [])
    assert any(s.context_text == "at" and s.role == "sub" and s.ambiguous is False for s in spans_at)

    lines_t15s = [
        {
            "spans": [
                {"text": "between t", "size": 10.0, "font": "CMMI10", "origin": [72.0, 150.0], "bbox": [72.0, 140.0, 112.0, 152.0]},
                {"text": "1", "size": 7.0, "font": "CMR7", "origin": [112.2, 151.6], "bbox": [112.2, 145.0, 116.0, 153.2]},
                {"text": ".", "size": 7.0, "font": "CMMI7", "origin": [116.1, 151.6], "bbox": [116.1, 145.0, 118.5, 153.2]},
                {"text": "5", "size": 7.0, "font": "CMR7", "origin": [118.6, 151.6], "bbox": [118.6, 145.0, 122.5, 153.2]},
                {"text": "s", "size": 7.0, "font": "CMMI7", "origin": [122.6, 151.6], "bbox": [122.6, 145.0, 126.5, 153.2]},
                {"text": " and 1.5 s.", "size": 10.0, "font": "CMR10", "origin": [127.0, 150.0], "bbox": [127.0, 140.0, 175.0, 152.0]},
            ]
        }
    ]
    spans_t15 = extract_inline_math_spans(lines_t15s, [])
    assert not any(s.context_text == ".5" for s in spans_t15)

    # End-to-end typeset test: block 1 has false-stopword scenario translated cleanly without "at";
    # block 2 is MANUALLY_EDITED despite stale .5 inside old translation_text + ambiguous inline_math_spans.
    pdf_path = tmp_path / "issue_a_typeset.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    b1_box = [72.0, 100.0, 500.0, 140.0]
    b2_box = [72.0, 160.0, 500.0, 200.0]
    page.insert_textbox(pymupdf.Rect(b1_box), "The window starts at initial frame and yields at.", fontsize=10)
    page.insert_textbox(pymupdf.Rect(b2_box), "Measured at t1.5s across 1.5 s interval.", fontsize=10)
    doc.save(str(pdf_path))
    doc.close()

    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    doc_model = Document(
        id="doc-issue-a",
        original_filename="issue_a_typeset.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    b1 = Block(
        id="doc-issue-a:page-1:block-1",
        page_index=0,
        bbox=b1_box,
        kind=BlockKind.PARAGRAPH,
        reading_order=0,
        source_text="The window starts at initial frame and yields at.",
        translation_text="ウィンドウは初期フレームから開始し、時刻 t の値を出力する。",
        status=BlockStatus.TRANSLATED,
        warnings=["AMBIGUOUS_INLINE_MATH_FALLBACK"],  # stale warning should be cleared!
        inline_math_spans=spans_at,
        font_size_pt=10.0,
    )
    b2 = Block(
        id="doc-issue-a:page-1:block-2",
        page_index=0,
        bbox=b2_box,
        kind=BlockKind.PARAGRAPH,
        reading_order=1,
        source_text="Measured at t1.5s across 1.5 s interval.",
        translation_text="古い訳文では .5 が含まれていた。",  # stale AI output must be ignored!
        manual_translation_text="間隔1.5秒において時刻t1.5sで計測された。",
        status=BlockStatus.MANUALLY_EDITED,
        warnings=["AMBIGUOUS_INLINE_MATH_FALLBACK"],
        inline_math_spans=[
            InlineMathSpan(context_text=".5", target_text="5", role="sub", ambiguous=True),
        ],
        font_size_pt=10.0,
    )

    mono_out = tmp_path / "mono.pdf"
    dual_out = tmp_path / "dual.pdf"
    adapter = NativePreservingAdapter(config=cfg)
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[b1, b2],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-issue-a",
    )
    by_id = {b.id: b for b in updated}
    assert by_id[b1.id].status == BlockStatus.TRANSLATED
    assert "AMBIGUOUS_INLINE_MATH_FALLBACK" not in by_id[b1.id].warnings
    assert by_id[b2.id].status == BlockStatus.MANUALLY_EDITED
    assert "AMBIGUOUS_INLINE_MATH_FALLBACK" not in by_id[b2.id].warnings
    assert not any(i.code == "AMBIGUOUS_INLINE_MATH_FALLBACK" for i in issues)

    with pymupdf.open(str(mono_out)) as out_pdf:
        full_txt = out_pdf[0].get_text()
        assert "開始し" in full_txt
        assert "計測された" in full_txt


def test_figure_adjacent_small_unit_labels_auto_protected(tmp_path: Path) -> None:
    """Dimension labels (e.g. '1.6m', '2m' at ~6.9pt) sitting 1.2-2.7pt outside a vector
    diagram box must be classified under RULE_FIGURE_INTERNAL_TEXT while normal ~10pt body
    text remains translatable.
    """
    pdf_path = tmp_path / "fig_adjacent_labels.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    # Place 1 Introduction heading above so body blocks sit in body zone (not page-1 frontmatter)
    page.insert_text((72.0, 72.0), "1 Introduction", fontsize=12)
    # Vector diagram box: [366, 283, 496, 368]
    page.draw_rect(pymupdf.Rect(366.0, 283.0, 496.0, 368.0), color=(0, 0, 0), width=1.0)
    page.draw_line((366.0, 283.0), (496.0, 368.0), color=(0, 0, 0), width=1.0)
    # Dimension labels placed 1.5-2.7pt outside right/bottom edges at 6.9pt font
    page.insert_text((497.5, 329.0), "1.6m", fontsize=6.9)
    page.insert_text((425.0, 377.8), "2m", fontsize=6.9)
    # Caption below (should remain caption / translatable, not figure internal)
    page.insert_text((366.0, 395.0), "Fig. 1 Diagram layout", fontsize=9.96)
    # Normal body paragraph nearby
    page.insert_textbox(
        pymupdf.Rect(72.0, 283.0, 340.0, 420.0),
        "This paragraph describes the experimental setup using Wi-Fi sensing across multiple environments.",
        fontsize=9.96,
    )
    doc.save(str(pdf_path))
    doc.close()

    cfg = AppConfig(runtime_dir=tmp_path / "rt_fig")
    adapter = NativePreservingAdapter(config=cfg)
    doc_model = Document(
        id="doc-fig-lbl",
        original_filename="fig_adjacent_labels.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blocks = adapter.parse_and_extract_blocks(
        document=doc_model,
        page_indices=[0],
        manual_regions=[],
        job_config=TranslationJobConfig(use_mock_translator=True),
    )
    by_text = {b.source_text.strip(): b for b in blocks}
    assert by_text["1.6m"].protection_rule_id == "RULE_FIGURE_INTERNAL_TEXT"
    assert by_text["1.6m"].status == BlockStatus.PROTECTED_SKIP
    assert by_text["2m"].protection_rule_id == "RULE_FIGURE_INTERNAL_TEXT"
    assert by_text["2m"].status == BlockStatus.PROTECTED_SKIP
    body_blk = next(b for b in blocks if "experimental setup" in b.source_text)
    assert body_blk.status == BlockStatus.PENDING


def test_compound_subscript_grouping_masking_and_rendering(tmp_path: Path) -> None:
    """Issue B: Multi-span compound subscripts (including nested sub-subscripts such as
    `a_{t_0-10,t_0-1}`, `a_{t_0,t_0+9}`, and `t_{1.5s}`) must:
    1) Group into complete `InlineMathSpan` entries without emitting partial `at`/`t0` fragments.
    2) Never be torn mid-identifier into `{v1}`/`{v2}` (`at0{v1},t0{v2}` or `width = mean(at0−10`).
    3) Protect compound subscript tokens cleanly as single `{vN}` units during block masking.
    4) Render the entire compound subscript tail at lowered subscript size and baseline in PDFs.
    """
    raw_lines = [
        {
            "spans": [
                {"text": "First ", "size": 9.96, "origin": [50.0, 100.0], "bbox": [50.0, 92.0, 74.0, 102.0]},
                {"text": "a", "size": 9.96, "origin": [74.0, 100.0], "bbox": [74.0, 92.0, 80.0, 102.0]},
                {"text": "t", "size": 6.97, "origin": [80.0, 101.5], "bbox": [80.0, 96.0, 83.0, 103.0]},
                {"text": "0", "size": 4.98, "origin": [83.0, 102.5], "bbox": [83.0, 98.5, 86.2, 103.5]},
                {"text": "−", "size": 6.97, "origin": [86.7, 101.5], "bbox": [86.7, 96.0, 92.7, 103.0]},
                {"text": "10", "size": 6.97, "origin": [92.7, 101.5], "bbox": [92.7, 96.0, 100.5, 103.0]},
                {"text": ",t", "size": 6.97, "origin": [100.5, 101.5], "bbox": [100.5, 96.0, 106.0, 103.0]},
                {"text": "0", "size": 4.98, "origin": [106.0, 102.5], "bbox": [106.0, 98.5, 109.2, 103.5]},
                {"text": "−", "size": 6.97, "origin": [109.7, 101.5], "bbox": [109.7, 96.0, 115.7, 103.0]},
                {"text": "1", "size": 6.97, "origin": [115.7, 101.5], "bbox": [115.7, 96.0, 119.7, 103.0]},
                {"text": " and ", "size": 9.96, "origin": [120.2, 100.0], "bbox": [120.2, 92.0, 140.0, 102.0]},
                {"text": "a", "size": 9.96, "origin": [140.0, 100.0], "bbox": [140.0, 92.0, 146.0, 102.0]},
                {"text": "t", "size": 6.97, "origin": [146.0, 101.5], "bbox": [146.0, 96.0, 149.0, 103.0]},
                {"text": "0", "size": 4.98, "origin": [149.0, 102.5], "bbox": [149.0, 98.5, 152.2, 103.5]},
                {"text": ",t", "size": 6.97, "origin": [152.7, 101.5], "bbox": [152.7, 96.0, 158.0, 103.0]},
                {"text": "0", "size": 4.98, "origin": [158.0, 102.5], "bbox": [158.0, 98.5, 161.2, 103.5]},
                {"text": "+9", "size": 6.97, "origin": [161.7, 101.5], "bbox": [161.7, 96.0, 171.7, 103.0]},
                {"text": " at t", "size": 9.96, "origin": [172.2, 100.0], "bbox": [172.2, 92.0, 189.0, 102.0]},
                {"text": "0", "size": 6.97, "origin": [189.0, 101.5], "bbox": [189.0, 96.0, 193.0, 103.0]},
                {"text": " and t", "size": 9.96, "origin": [193.5, 100.0], "bbox": [193.5, 92.0, 215.0, 102.0]},
                {"text": "1", "size": 6.97, "origin": [215.0, 101.5], "bbox": [215.0, 96.0, 219.0, 103.0]},
                {"text": ".", "size": 6.97, "origin": [219.0, 101.5], "bbox": [219.0, 96.0, 221.3, 103.0]},
                {"text": "5", "size": 6.97, "origin": [221.3, 101.5], "bbox": [221.3, 96.0, 225.3, 103.0]},
                {"text": "s", "size": 6.97, "origin": [225.3, 101.5], "bbox": [225.3, 96.0, 229.0, 103.0]},
                {"text": ".", "size": 9.96, "origin": [229.5, 100.0], "bbox": [229.5, 92.0, 232.0, 102.0]},
            ]
        }
    ]
    extracted = extract_inline_math_spans(raw_lines)
    tuples = {(m.role, m.context_text, m.target_text, m.ambiguous) for m in extracted}
    assert ("sub", "at0−10,t0−1", "t0−10,t0−1", False) in tuples
    assert ("sub", "at0,t0+9", "t0,t0+9", False) in tuples
    assert ("sub", "t1.5s", "1.5s", False) in tuples
    assert ("sub", "t0", "0", False) in tuples
    assert not any(m.context_text == "at" for m in extracted)

    at_9 = next(m for m in extracted if m.context_text == "at0,t0+9")
    assert [(sr.start, sr.end, sr.level) for sr in at_9.sub_runs] == [
        (0, 1, 1),
        (1, 2, 2),
        (2, 4, 1),
        (4, 5, 2),
        (5, 7, 1),
    ]
    assert all(sr.scale < 0.78 * 0.85 and sr.dy_em > 0.18 + 0.05 for sr in at_9.sub_runs if sr.level == 2)
    at_10 = next(m for m in extracted if m.context_text == "at0−10,t0−1")
    assert any(sr.level == 2 for sr in at_10.sub_runs)

    # Standalone masking (without inline_math_spans) must not rip `-10` / `-1` out of `at0−10,t0−1`
    raw_para = "between 10 samples at0−10,t0−1 and 10 samples at0,t0+9 at t0 and t1.5s."
    raw_masked, raw_items = mask_inline_protected_elements(raw_para)
    assert "at0{" not in raw_masked
    assert "t0{" not in raw_masked
    assert unmask_inline_protected_elements(raw_masked, raw_items) == raw_para

    # Equation masking with mean(...) must keep balanced equation without tearing `at0−10`
    eq_src = "Falling width = mean(at0−10,t0−1) − mean(at0,t0+9)(6) A point is identified."
    eq_masked, eq_items = mask_inline_protected_elements(eq_src)
    assert [it.original_text for it in eq_items] == ["width = mean(at0−10,t0−1) − mean(at0,t0+9)"]
    assert unmask_inline_protected_elements(eq_masked, eq_items) == eq_src

    # With PDF inline_math_spans, compound subscripts AND standalone `t0` mask cleanly as `{vN}` placeholders
    masked, items = mask_inline_protected_elements(raw_para, inline_math_spans=extracted)
    origs = [it.original_text for it in items]
    assert origs == ["at0−10,t0−1", "at0,t0+9", "t0", "t1.5s"]
    assert "at0{" not in masked
    assert unmask_inline_protected_elements(masked, items) == raw_para

    # End-to-end typesetting to mono & dual PDFs renders full L0 > L1 > L2 hierarchy
    pdf_path = tmp_path / "compound_sub_src.pdf"
    pdf_doc = pymupdf.open()
    pg = pdf_doc.new_page(width=595, height=842)
    pg.insert_textbox(pymupdf.Rect(50.0, 90.0, 290.0, 175.0), raw_para, fontsize=9.96)
    pdf_doc.save(str(pdf_path))
    pdf_doc.close()

    doc_model = Document(
        id="doc-comp-sub",
        original_filename="compound_sub_src.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk = Block(
        id="doc-comp-sub:page-1:block-1",
        page_index=0,
        bbox=[50.0, 90.0, 290.0, 175.0],
        kind=BlockKind.PARAGRAPH,
        source_text=raw_para,
        masked_source_text=masked,
        protected_items=items,
        inline_math_spans=extracted,
        translation_text="時刻 {v3} と {v4} において、前半 {v1} と後半 {v2} の平均値を比較する。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.96,
    )
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt_comp"))
    mono_out = tmp_path / "compound_sub_mono.pdf"
    dual_out = tmp_path / "compound_sub_dual.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(output_mono_pdf=True, output_dual_pdf=True),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-comp-sub",
    )
    assert not issues
    assert updated[0].status == BlockStatus.TRANSLATED
    fitted = updated[0].fitted_font_size_pt or 9.0

    for out_file, is_dual in [(mono_out, False), (dual_out, True)]:
        d_out = pymupdf.open(str(out_file))
        clip = (
            pymupdf.Rect(50.0 + 595.0, 90.0, 290.0 + 595.0, 175.0)
            if is_dual and d_out[0].rect.width > 700
            else pymupdf.Rect(50.0, 90.0, 290.0, 175.0)
        )
        pd = d_out[0].get_text("dict", clip=clip)
        d_out.close()
        rendered_spans = [
            s
            for b_item in pd["blocks"]
            if b_item.get("type") == 0
            for ln in b_item["lines"]
            for s in ln["spans"]
        ]
        full_text = "".join(s["text"] for s in rendered_spans).replace("\xa0", " ")
        assert "{v" not in full_text
        assert "at0−10,t0−1" in full_text
        assert "at0,t0+9" in full_text
        assert "t1.5s" in full_text

        sub_l1_spans = [
            s
            for s in rendered_spans
            if s["text"] in (",t", "+9", "1.5s", "10,t") and s["size"] < fitted * 0.85
        ]
        assert len(sub_l1_spans) >= 3
        sub_l2_zeros = [
            s
            for s in rendered_spans
            if s["text"] == "0" and s["size"] < fitted * 0.68
        ]
        assert len(sub_l2_zeros) == 4  # 2 inside at0-10,t0-1 and 2 inside at0,t0+9
        for l2 in sub_l2_zeros:
            same_line_l1 = [
                ls
                for ls in rendered_spans
                if 0.70 * fitted <= ls["size"] < 0.85 * fitted
                and abs(ls["origin"][1] - l2["origin"][1]) < 4.0
            ]
            assert same_line_l1
            l1 = same_line_l1[0]
            assert l2["size"] < l1["size"] * 0.85
            assert l2["origin"][1] > l1["origin"][1] + 0.5
            same_line_normals = [
                ns
                for ns in rendered_spans
                if ns["size"] >= fitted * 0.90 and abs(ns["origin"][1] - l1["origin"][1]) < 6.0
            ]
            assert same_line_normals
            assert l1["origin"][1] > same_line_normals[0]["origin"][1] + 1.0


@pytest.mark.skipif(
    not Path(r"C:\Windows\Fonts\cambria.ttc").exists(),
    reason="Requires Windows Cambria Math/Regular font (cambria.ttc) for real math glyph rendering verification",
)
def test_stopword_colliding_subscript_variables_masked_by_occurrence_and_rendered(
    tmp_path: Path,
) -> None:
    """Geometry-confirmed script variables whose spelling collides with English stopwords
    (e.g. subscript `a_t` vs prose `'starts at the'`, or `i_n` vs `'in this'`) must be:
      1) Annotated with exact `mask_occurrence_indices` rather than `ambiguous=True`,
      2) Masked to `{vN}` ONLY at the script occurrences (never corrupting prose prepositions),
      3) Rejected by `validate_translation_output` if dropped by the translator,
      4) Rendered as proper subscripts in final mono & dual PDFs.
    """
    raw_lines = [
        {
            "spans": [
                {"text": "the window ", "size": 9.96, "font": "CMR10", "origin": [50.0, 110.0], "bbox": [50.0, 100.0, 100.0, 112.0]},
                {"text": "starts at the", "size": 9.96, "font": "CMR10", "origin": [101.0, 110.0], "bbox": [101.0, 100.0, 155.0, 112.0]},
                {"text": " initial frame with ", "size": 9.96, "font": "CMR10", "origin": [156.0, 110.0], "bbox": [156.0, 100.0, 240.0, 112.0]},
            ]
        },
        {
            "spans": [
                {"text": "ˆ", "size": 9.96, "font": "CMR10", "origin": [51.5, 119.5], "bbox": [51.5, 112.0, 56.5, 121.0]},
                {"text": "H", "size": 9.96, "font": "CMMI10", "origin": [50.0, 122.0], "bbox": [50.0, 112.0, 58.0, 124.0]},
                {"text": "m,n,k,t", "size": 6.97, "font": "CMMI7", "origin": [58.2, 123.5], "bbox": [58.2, 117.0, 82.0, 125.0]},
                {"text": " per window, we define the value ", "size": 9.96, "font": "CMR10", "origin": [83.0, 122.0], "bbox": [83.0, 112.0, 232.0, 124.0]},
                {"text": "a", "size": 9.96, "font": "CMMI10", "origin": [233.0, 122.0], "bbox": [233.0, 112.0, 238.5, 124.0]},
                {"text": "t", "size": 6.97, "font": "CMMI7", "origin": [238.6, 123.5], "bbox": [238.6, 117.0, 242.0, 125.0]},
                {"text": " of", "size": 9.96, "font": "CMR10", "origin": [243.0, 122.0], "bbox": [243.0, 112.0, 256.0, 124.0]},
            ]
        },
    ]

    extracted = extract_inline_math_spans(raw_lines, [])
    at_span = next(s for s in extracted if s.context_text == "at")
    assert at_span.role == "sub"
    assert at_span.target_text == "t"
    assert at_span.ambiguous is False
    assert at_span.mask_occurrence_indices == [1]

    source_text = (
        "the window starts at the initial frame with "
        "ˆHm,n,k,t per window, we define the value at of"
    )
    masked, items = mask_inline_protected_elements(source_text, inline_math_spans=extracted)
    assert "starts at the" in masked
    assert masked.endswith("define the value {v2} of")
    assert [(it.placeholder, it.original_text) for it in items] == [
        ("{v1}", "ˆHm,n,k,t"),
        ("{v2}", "at"),
    ]
    assert unmask_inline_protected_elements(masked, items) == source_text

    # Translator dropping `{v2}` (omitting `a_t`) must be rejected by validator
    bad_val = validate_translation_output(
        source_text,
        masked,
        "{v1}の分散を用いて、の値を定義する。",
        items,
    )
    assert bad_val.is_valid is False
    assert "PLACEHOLDER_MISSING" in bad_val.error_codes

    ok_tr = "ウィンドウは初期フレームから始まり、{v1}の分散を用いて、{v2}の値を定義する。"
    ok_val = validate_translation_output(source_text, masked, ok_tr, items)
    assert ok_val.is_valid is True

    # Generalized stopword check (`in` -> `i_n` alongside prose `"in this"` and `"at"` prose + 2x `a_t`)
    multi_lines = [
        {
            "spans": [
                {"text": "In prose, we stay ", "size": 10.0, "font": "CMR10", "origin": [50.0, 100.0], "bbox": [50.0, 90.0, 130.0, 102.0]},
                {"text": "in", "size": 10.0, "font": "CMR10", "origin": [132.0, 100.0], "bbox": [132.0, 90.0, 141.0, 102.0]},
                {"text": " the loop at first, then ", "size": 10.0, "font": "CMR10", "origin": [143.0, 100.0], "bbox": [143.0, 90.0, 240.0, 102.0]},
                {"text": "i", "size": 10.0, "font": "CMMI10", "origin": [242.0, 100.0], "bbox": [242.0, 90.0, 246.0, 102.0]},
                {"text": "n", "size": 7.0, "font": "CMMI7", "origin": [246.1, 101.8], "bbox": [246.1, 95.0, 250.0, 103.5]},
                {"text": " updates ", "size": 10.0, "font": "CMR10", "origin": [252.0, 100.0], "bbox": [252.0, 90.0, 290.0, 102.0]},
                {"text": "a", "size": 10.0, "font": "CMMI10", "origin": [291.0, 100.0], "bbox": [291.0, 90.0, 296.0, 102.0]},
                {"text": "t", "size": 7.0, "font": "CMMI7", "origin": [296.1, 101.8], "bbox": [296.1, 95.0, 299.5, 103.5]},
                {"text": " and ", "size": 10.0, "font": "CMR10", "origin": [301.0, 100.0], "bbox": [301.0, 90.0, 322.0, 102.0]},
                {"text": "a", "size": 10.0, "font": "CMMI10", "origin": [323.0, 100.0], "bbox": [323.0, 90.0, 328.0, 102.0]},
                {"text": "t", "size": 7.0, "font": "CMMI7", "origin": [328.1, 101.8], "bbox": [328.1, 95.0, 331.5, 103.5]},
                {"text": ".", "size": 10.0, "font": "CMR10", "origin": [332.0, 100.0], "bbox": [332.0, 90.0, 335.0, 102.0]},
            ]
        }
    ]
    multi_spans = extract_inline_math_spans(multi_lines, [])
    multi_src = "In prose, we stay in the loop at first, then in updates at and at."
    multi_masked, multi_items = mask_inline_protected_elements(multi_src, inline_math_spans=multi_spans)
    assert multi_masked == "In prose, we stay in the loop at first, then {v1} updates {v2} and {v3}."
    assert [(it.placeholder, it.original_text) for it in multi_items] == [
        ("{v1}", "in"),
        ("{v2}", "at"),
        ("{v3}", "at"),
    ]
    assert unmask_inline_protected_elements(multi_masked, multi_items) == multi_src

    # End-to-end PDF typesetting confirms subscript `t` rendering in Japanese prose
    pdf_path = tmp_path / "at_sub_src.pdf"
    pdf_doc = pymupdf.open()
    pg = pdf_doc.new_page(width=595, height=842)
    pg.insert_textbox(pymupdf.Rect(50.0, 95.0, 290.0, 165.0), source_text, fontsize=9.96)
    pdf_doc.save(str(pdf_path))
    pdf_doc.close()

    doc_model = Document(
        id="doc-at-sub",
        original_filename="at_sub_src.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk = Block(
        id="doc-at-sub:page-1:block-1",
        page_index=0,
        bbox=[50.0, 95.0, 290.0, 165.0],
        kind=BlockKind.PARAGRAPH,
        source_text=source_text,
        masked_source_text=masked,
        protected_items=items,
        inline_math_spans=extracted,
        translation_text=ok_tr,
        status=BlockStatus.TRANSLATED,
        font_size_pt=9.96,
    )
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt_at"))
    mono_out = tmp_path / "at_sub_mono.pdf"
    dual_out = tmp_path / "at_sub_dual.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(output_mono_pdf=True, output_dual_pdf=True),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-at-sub",
    )
    assert not issues
    assert updated[0].status == BlockStatus.TRANSLATED
    fitted = updated[0].fitted_font_size_pt or 9.0

    for out_file, is_dual in [(mono_out, False), (dual_out, True)]:
        d_out = pymupdf.open(str(out_file))
        clip = (
            pymupdf.Rect(50.0 + 595.0, 95.0, 290.0 + 595.0, 165.0)
            if is_dual and d_out[0].rect.width > 700
            else pymupdf.Rect(50.0, 95.0, 290.0, 165.0)
        )
        pd = d_out[0].get_text("dict", clip=clip)
        d_out.close()
        rendered_spans = [
            s
            for b_item in pd["blocks"]
            if b_item.get("type") == 0
            for ln in b_item["lines"]
            for s in ln["spans"]
        ]
        full_text = "".join(s["text"] for s in rendered_spans).replace("\xa0", " ")
        assert "{v" not in full_text
        assert "atの値を定義する" in full_text

        sub_t_spans = [s for s in rendered_spans if s["text"] == "t" and s["size"] < fitted * 0.85]
        assert sub_t_spans
        for ss in sub_t_spans:
            same_line_normals = [
                ns
                for ns in rendered_spans
                if ns["size"] >= fitted * 0.90 and abs(ns["origin"][1] - ss["origin"][1]) < 6.0
            ]
            assert same_line_normals
            assert ss["origin"][1] > same_line_normals[0]["origin"][1] + 1.0


def test_nested_superscript_and_mixed_l1_l2_structures(tmp_path: Path) -> None:
    """General L1/L2 script hierarchies across superscripts and subscripts must preserve
    per-tier font scales and vertical offsets in both mono and dual output PDFs:
      - e^{j h_{m,n,k,t}} (even when L2 drops toward baseline)
      - x^{a^2} (L2 super inside L1 super)
      - x^{a_0} (L2 sub inside L1 super)
      - a_{i^2} (L2 super inside L1 sub)
      - P^{*}_{a_0} (stacked L1 super + L1/L2 sub on same base)
    """
    raw_lines = [
        {
            "spans": [
                {"text": "Compute ", "size": 10.0, "font": "CMR10", "origin": [40.0, 100.0], "bbox": [40.0, 91.0, 82.0, 102.0]},
                {"text": "e", "size": 10.0, "font": "CMMI10", "origin": [83.0, 100.0], "bbox": [83.0, 92.0, 88.0, 102.0]},
                {"text": "jh", "size": 7.0, "font": "CMMI7", "origin": [88.2, 96.5], "bbox": [88.2, 90.0, 96.0, 98.0]},
                {"text": "m,n,k,t", "size": 5.0, "font": "CMMI5", "origin": [96.2, 99.1], "bbox": [96.2, 94.5, 113.0, 100.5]},
                {"text": " with ", "size": 10.0, "font": "CMR10", "origin": [114.0, 100.0], "bbox": [114.0, 91.0, 136.0, 102.0]},
                {"text": "x", "size": 10.0, "font": "CMMI10", "origin": [137.0, 100.0], "bbox": [137.0, 92.0, 143.0, 102.0]},
                {"text": "a", "size": 7.0, "font": "CMMI7", "origin": [143.2, 96.5], "bbox": [143.2, 90.0, 147.0, 98.0]},
                {"text": "2", "size": 5.0, "font": "CMR5", "origin": [147.2, 94.5], "bbox": [147.2, 90.0, 150.2, 95.5]},
                {"text": ", ", "size": 10.0, "font": "CMR10", "origin": [151.0, 100.0], "bbox": [151.0, 92.0, 155.0, 102.0]},
                {"text": "y", "size": 10.0, "font": "CMMI10", "origin": [156.0, 100.0], "bbox": [156.0, 92.0, 162.0, 102.0]},
                {"text": "b", "size": 7.0, "font": "CMMI7", "origin": [162.2, 96.5], "bbox": [162.2, 90.0, 166.0, 98.0]},
                {"text": "0", "size": 5.0, "font": "CMR5", "origin": [166.2, 98.2], "bbox": [166.2, 93.5, 169.2, 99.0]},
            ]
        },
        {
            "spans": [
                {"text": "and ", "size": 10.0, "font": "CMR10", "origin": [40.0, 120.0], "bbox": [40.0, 111.0, 58.0, 122.0]},
                {"text": "w", "size": 10.0, "font": "CMMI10", "origin": [59.0, 120.0], "bbox": [59.0, 112.0, 66.0, 122.0]},
                {"text": "i", "size": 7.0, "font": "CMMI7", "origin": [66.2, 121.6], "bbox": [66.2, 115.0, 69.0, 123.0]},
                {"text": "2", "size": 5.0, "font": "CMR5", "origin": [69.2, 119.9], "bbox": [69.2, 115.0, 72.2, 120.8]},
                {"text": " plus ", "size": 10.0, "font": "CMR10", "origin": [73.0, 120.0], "bbox": [73.0, 111.0, 98.0, 122.0]},
                {"text": "P", "size": 10.0, "font": "CMMI10", "origin": [99.0, 120.0], "bbox": [99.0, 112.0, 106.0, 122.0]},
                {"text": "∗", "size": 7.0, "font": "CMSY7", "origin": [106.2, 116.5], "bbox": [106.2, 110.0, 110.2, 118.0]},
                {"text": "c", "size": 7.0, "font": "CMMI7", "origin": [106.2, 122.0], "bbox": [106.2, 116.0, 110.0, 123.5]},
                {"text": "3", "size": 5.0, "font": "CMR5", "origin": [110.2, 123.0], "bbox": [110.2, 118.5, 113.2, 124.0]},
                {"text": ".", "size": 10.0, "font": "CMR10", "origin": [114.0, 120.0], "bbox": [114.0, 112.0, 117.0, 122.0]},
            ]
        },
    ]
    extracted = extract_inline_math_spans(raw_lines)
    by_ctx = {m.context_text: m for m in extracted}
    assert "ejhm,n,k,t" in by_ctx
    assert [(sr.start, sr.end, sr.level, sr.role) for sr in by_ctx["ejhm,n,k,t"].sub_runs] == [
        (0, 2, 1, "super"),
        (2, 9, 2, "sub"),
    ]
    assert [(sr.start, sr.end, sr.level, sr.role) for sr in by_ctx["xa2"].sub_runs] == [
        (0, 1, 1, "super"),
        (1, 2, 2, "super"),
    ]
    assert [(sr.start, sr.end, sr.level, sr.role) for sr in by_ctx["yb0"].sub_runs] == [
        (0, 1, 1, "super"),
        (1, 2, 2, "sub"),
    ]
    assert [(sr.start, sr.end, sr.level, sr.role) for sr in by_ctx["wi2"].sub_runs] == [
        (0, 1, 1, "sub"),
        (1, 2, 2, "super"),
    ]
    assert [(sr.start, sr.end, sr.level, sr.role) for sr in by_ctx["P∗c3"].sub_runs] == [
        (0, 1, 1, "sub"),
        (1, 2, 2, "sub"),
    ]

    pdf_path = tmp_path / "nested_mixed_src.pdf"
    pdf_doc = pymupdf.open()
    pg = pdf_doc.new_page(width=595, height=842)
    pg.insert_textbox(pymupdf.Rect(40.0, 88.0, 290.0, 175.0), "dummy source", fontsize=10.0)
    pdf_doc.save(str(pdf_path))
    pdf_doc.close()

    doc_model = Document(
        id="doc-nested-mixed",
        original_filename="nested_mixed_src.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk = Block(
        id="doc-nested-mixed:page-1:block-1",
        page_index=0,
        bbox=[40.0, 88.0, 290.0, 175.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Compute ejhm,n,k,t with xa2, yb0 and wi2 plus P∗c3.",
        translation_text="式 ejhm,n,k,t と xa2 と yb0 と wi2 と P∗c3 を評価する。",
        inline_math_spans=extracted,
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt_nested"))
    mono_out = tmp_path / "nested_mixed_mono.pdf"
    dual_out = tmp_path / "nested_mixed_dual.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(output_mono_pdf=True, output_dual_pdf=True),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-nested-mixed",
    )
    assert not issues
    assert updated[0].status == BlockStatus.TRANSLATED
    fitted = updated[0].fitted_font_size_pt or 9.0

    for out_file, is_dual in [(mono_out, False), (dual_out, True)]:
        d_out = pymupdf.open(str(out_file))
        clip = (
            pymupdf.Rect(40.0 + 595.0, 88.0, 290.0 + 595.0, 175.0)
            if is_dual and d_out[0].rect.width > 700
            else pymupdf.Rect(40.0, 88.0, 290.0, 175.0)
        )
        pd = d_out[0].get_text("dict", clip=clip)
        d_out.close()
        spans_out = [
            s
            for b_item in pd["blocks"]
            if b_item.get("type") == 0
            for ln in b_item["lines"]
            for s in ln["spans"]
        ]
        s_jh = next(s for s in spans_out if "jh" in s["text"])
        s_mnkt = next(s for s in spans_out if "m,n,k,t" in s["text"])
        assert s_mnkt["size"] < s_jh["size"] * 0.85
        assert s_mnkt["origin"][1] > s_jh["origin"][1] + 0.5

        s_a = next(s for s in spans_out if s["text"] == "a")
        s_a2 = next(s for s in spans_out if s["text"] == "2" and abs(s["origin"][1] - s_a["origin"][1]) < 4.0)
        assert s_a2["size"] < s_a["size"] * 0.85
        assert s_a2["origin"][1] < s_a["origin"][1] - 0.5

        s_b = next(s for s in spans_out if s["text"] == "b")
        s_b0 = next(s for s in spans_out if s["text"] == "0" and abs(s["origin"][1] - s_b["origin"][1]) < 4.0)
        assert s_b0["size"] < s_b["size"] * 0.85
        assert s_b0["origin"][1] > s_b["origin"][1] + 0.4

        s_i = next(s for s in spans_out if s["text"] == "i")
        s_i2 = next(s for s in spans_out if s["text"] == "2" and abs(s["origin"][1] - s_i["origin"][1]) < 4.0)
        assert s_i2["size"] < s_i["size"] * 0.85
        assert s_i2["origin"][1] < s_i["origin"][1] - 0.4

        s_c = next(s for s in spans_out if s["text"] == "c")
        s_c3 = next(s for s in spans_out if s["text"] == "3" and abs(s["origin"][1] - s_c["origin"][1]) < 4.0)
        assert s_c3["size"] < s_c["size"] * 0.85
        assert s_c3["origin"][1] > s_c["origin"][1] + 0.4
        assert s_c["size"] < fitted * 0.85


def test_page3_script_masking_norm_hat_and_negative_controls() -> None:
    """Confirm masking on Page-3 patterns (`∥ht∥`, standalone `ht`, `ˆH(m, n, k, t)`, `tN`, `t0`, `t1`, `t2`)
    while ensuring `tw` is never faked as subscript and ordinals/footnotes/prose stopwords are untouched.
    """
    raw_lines = [
        {
            "spans": [
                {"text": "Let ", "size": 9.96, "font": "CMR10", "origin": [40.0, 100.0], "bbox": [40.0, 92.0, 56.0, 102.0]},
                {"text": "tw", "size": 9.96, "font": "CMMI10", "origin": [57.0, 100.0], "bbox": [57.0, 92.0, 68.0, 102.0]},
                {"text": " be window, ", "size": 9.96, "font": "CMR10", "origin": [69.0, 100.0], "bbox": [69.0, 92.0, 118.0, 102.0]},
                {"text": "ˆ", "size": 9.96, "font": "CMR10", "origin": [120.5, 97.5], "bbox": [120.5, 90.0, 125.0, 98.5]},
                {"text": "H", "size": 9.96, "font": "CMMI10", "origin": [119.0, 100.0], "bbox": [119.0, 92.0, 127.0, 102.0]},
                {"text": "(m, n, k, t) has ∥", "size": 9.96, "font": "CMR10", "origin": [128.0, 100.0], "bbox": [128.0, 92.0, 185.0, 102.0]},
                {"text": "h", "size": 9.96, "font": "CMMI10", "origin": [185.5, 100.0], "bbox": [185.5, 92.0, 191.0, 102.0]},
                {"text": "t", "size": 6.97, "font": "CMMI7", "origin": [191.2, 101.5], "bbox": [191.2, 95.5, 194.2, 102.5]},
                {"text": "∥ and components ", "size": 9.96, "font": "CMR10", "origin": [194.5, 100.0], "bbox": [194.5, 92.0, 260.0, 102.0]},
                {"text": "h", "size": 9.96, "font": "CMMI10", "origin": [261.0, 100.0], "bbox": [261.0, 92.0, 266.5, 102.0]},
                {"text": "t", "size": 6.97, "font": "CMMI7", "origin": [266.7, 101.5], "bbox": [266.7, 95.5, 269.7, 102.5]},
            ]
        },
        {
            "spans": [
                {"text": "starts at 1", "size": 9.96, "font": "CMR10", "origin": [40.0, 120.0], "bbox": [40.0, 112.0, 85.0, 122.0]},
                {"text": "st", "size": 6.97, "font": "CMR7", "origin": [85.2, 116.5], "bbox": [85.2, 110.0, 92.0, 118.0]},
                {"text": " using method", "size": 9.96, "font": "CMR10", "origin": [92.5, 120.0], "bbox": [92.5, 112.0, 150.0, 122.0]},
                {"text": "1", "size": 6.97, "font": "CMR7", "origin": [150.2, 116.5], "bbox": [150.2, 110.0, 154.0, 118.0]},
                {"text": " in 2020", "size": 9.96, "font": "CMR10", "origin": [154.5, 120.0], "bbox": [154.5, 112.0, 190.0, 122.0]},
                {"text": "2", "size": 6.97, "font": "CMR7", "origin": [190.2, 116.5], "bbox": [190.2, 110.0, 194.0, 118.0]},
                {"text": " from t", "size": 9.96, "font": "CMMI10", "origin": [194.5, 120.0], "bbox": [194.5, 112.0, 224.0, 122.0]},
                {"text": "1", "size": 6.97, "font": "CMR7", "origin": [224.2, 121.5], "bbox": [224.2, 115.5, 228.0, 122.5]},
                {"text": " to t", "size": 9.96, "font": "CMMI10", "origin": [228.5, 120.0], "bbox": [228.5, 112.0, 245.0, 122.0]},
                {"text": "2", "size": 6.97, "font": "CMR7", "origin": [245.2, 121.5], "bbox": [245.2, 115.5, 249.0, 122.5]},
                {"text": " at t", "size": 9.96, "font": "CMMI10", "origin": [249.5, 120.0], "bbox": [249.5, 112.0, 265.0, 122.0]},
                {"text": "N", "size": 6.97, "font": "CMMI7", "origin": [265.2, 121.5], "bbox": [265.2, 115.5, 270.0, 122.5]},
            ]
        },
    ]
    extracted = extract_inline_math_spans(raw_lines)
    assert not any(m.context_text == "tw" for m in extracted)

    source_text = (
        "Let tw be window, ˆH(m, n, k, t) has ∥ht∥ and components ht "
        "starts at 1st using method1 in 20202 from t1 to t2 at tN"
    )
    masked, items = mask_inline_protected_elements(source_text, inline_math_spans=extracted)
    origs = [it.original_text for it in items]
    assert origs == ["ˆH(m, n, k, t)", "∥ht∥", "ht", "t1", "t2", "tN"]
    assert "∥" not in masked
    assert "tw" in masked
    assert "starts at 1st using method1 in 20202" in masked
    assert unmask_inline_protected_elements(masked, items) == source_text


def test_conflicting_nested_vs_flat_and_depth3_never_silently_flattened(tmp_path: Path) -> None:
    """Conflicting nested vs flat structure (`x_{a_0}` vs `x_{a0}`), depth >= 3 nesting,
    and line-wrap-split nested tokens must trigger explicit fallback + warning before redaction.
    """
    # 1. Conflict between nested `x_{a_0}` and flat `x_{a0}` in the same block
    conflict_lines = [
        {
            "spans": [
                {"text": "Compare x", "size": 10.0, "font": "CMMI10", "origin": [40.0, 100.0], "bbox": [40.0, 92.0, 86.0, 102.0]},
                {"text": "a", "size": 7.0, "font": "CMMI7", "origin": [86.2, 101.5], "bbox": [86.2, 95.5, 90.0, 102.5]},
                {"text": "0", "size": 5.0, "font": "CMR5", "origin": [90.2, 102.5], "bbox": [90.2, 98.0, 93.2, 103.5]},
                {"text": " with x", "size": 10.0, "font": "CMR10", "origin": [94.0, 100.0], "bbox": [94.0, 92.0, 122.0, 102.0]},
                {"text": "a0", "size": 7.0, "font": "CMR7", "origin": [122.2, 101.5], "bbox": [122.2, 95.5, 130.0, 102.5]},
            ]
        }
    ]
    conflict_spans = extract_inline_math_spans(conflict_lines)
    xa0 = next(m for m in conflict_spans if m.context_text == "xa0")
    assert xa0.ambiguous is True

    # 2. Depth >= 3 nesting sets `unrepresentable_reason`
    deep_lines = [
        {
            "spans": [
                {"text": "Evaluate x", "size": 10.0, "font": "CMMI10", "origin": [40.0, 100.0], "bbox": [40.0, 92.0, 88.0, 102.0]},
                {"text": "a", "size": 7.0, "font": "CMMI7", "origin": [88.2, 96.5], "bbox": [88.2, 90.0, 92.0, 98.0]},
                {"text": "2", "size": 5.0, "font": "CMR5", "origin": [92.2, 94.5], "bbox": [92.2, 89.5, 95.2, 95.5]},
                {"text": "k", "size": 3.5, "font": "CMMI5", "origin": [95.4, 93.2], "bbox": [95.4, 88.5, 98.0, 94.2]},
            ]
        }
    ]
    deep_spans = extract_inline_math_spans(deep_lines)
    xa2k = next(m for m in deep_spans if m.context_text == "xa2k")
    assert xa2k.unrepresentable_reason == "UNREPRESENTABLE_DEEP_NESTED_MATH"

    # Build source PDF with 3 blocks covering conflict, depth>=3, and wrap-split fallback
    pdf_path = tmp_path / "fallback_guards_src.pdf"
    d_src = pymupdf.open()
    pg = d_src.new_page(width=595, height=842)
    pg.insert_textbox(pymupdf.Rect(40.0, 60.0, 290.0, 120.0), "ORIGINAL_CONFLICT", fontsize=10.0)
    pg.insert_textbox(pymupdf.Rect(40.0, 140.0, 290.0, 200.0), "ORIGINAL_DEEP3", fontsize=10.0)
    pg.insert_textbox(pymupdf.Rect(40.0, 220.0, 290.0, 280.0), "ORIGINAL_WRAPSPLIT", fontsize=10.0)
    d_src.save(str(pdf_path))
    d_src.close()

    doc_model = Document(
        id="doc-guards",
        original_filename="fallback_guards_src.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    split_nested_span = InlineMathSpan(
        context_text="at0,t0+9",
        target_text="t0,t0+9",
        role="sub",
        scale=0.78,
        dy_em=0.18,
    )
    from backend.domain.models import InlineMathSubRun

    split_nested_span = split_nested_span.model_copy(
        update={
            "sub_runs": [
                InlineMathSubRun(start=0, end=1, role="sub", level=1, scale=0.78, dy_em=0.18),
                InlineMathSubRun(start=1, end=2, role="sub", level=2, scale=0.557, dy_em=0.28),
                InlineMathSubRun(start=2, end=4, role="sub", level=1, scale=0.78, dy_em=0.18),
                InlineMathSubRun(start=4, end=5, role="sub", level=2, scale=0.557, dy_em=0.28),
                InlineMathSubRun(start=5, end=7, role="sub", level=1, scale=0.78, dy_em=0.18),
            ]
        }
    )
    blocks = [
        Block(
            id="b-conflict",
            page_index=0,
            bbox=[40.0, 60.0, 290.0, 120.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Compare xa0 with xa0",
            translation_text="xa0 と xa0 を比較する。",
            inline_math_spans=conflict_spans,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="b-deep3",
            page_index=0,
            bbox=[40.0, 140.0, 290.0, 200.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Evaluate xa2k",
            translation_text="xa2k を評価する。",
            inline_math_spans=deep_spans,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="b-wrapsplit",
            page_index=0,
            bbox=[40.0, 220.0, 290.0, 280.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Use at0,t0+9",
            translation_text="値 at0,t0\n+9 を用いる。",
            inline_math_spans=[split_nested_span],
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt_guards"))
    mono_out = tmp_path / "guards_mono.pdf"
    dual_out = tmp_path / "guards_dual.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(output_mono_pdf=True, output_dual_pdf=True),
        mono_output_path=mono_out,
        dual_output_path=dual_out,
        job_id="job-guards",
    )
    assert all(b.status == BlockStatus.FALLBACK_ORIGINAL for b in updated)
    issue_by_block = {iss.block_id: iss.code for iss in issues}
    assert issue_by_block["b-conflict"] == "AMBIGUOUS_INLINE_MATH_FALLBACK"
    assert issue_by_block["b-deep3"] == "UNREPRESENTABLE_DEEP_NESTED_MATH_FALLBACK"
    assert issue_by_block["b-wrapsplit"] == "INLINE_MATH_HIERARCHY_FALLBACK"

    d_mono = pymupdf.open(str(mono_out))
    mono_txt = d_mono[0].get_text()
    d_mono.close()
    assert "ORIGINAL_CONFLICT" in mono_txt
    assert "ORIGINAL_DEEP3" in mono_txt
    assert "ORIGINAL_WRAPSPLIT" in mono_txt


def test_control_char_tex_mapping_and_minority_sanitization(tmp_path: Path) -> None:
    """Requirement 1: Control characters from TeX OML/OT1/OMS fonts are mapped to
    Greek/math Unicode during extraction; unmapped minority control chars (e.g. U+0002/U+0003)
    are stripped rather than dropping an entire paragraph, while majority-garbled blocks
    still trigger UNRENDERABLE_GLYPH_FALLBACK.
    """
    # 1. Extraction-level TeX OML/OMS mapping
    raw_lines = [
        {
            "bbox": [40.0, 50.0, 260.0, 65.0],
            "spans": [
                {"text": "Phase ", "font": "Times-Roman", "size": 10.0, "bbox": [40.0, 50.0, 70.0, 62.0]},
                {"text": "\x08", "font": "ABCDEF+TXMI", "size": 10.0, "bbox": [70.0, 50.0, 78.0, 62.0]},
                {"text": " and ", "font": "Times-Roman", "size": 10.0, "bbox": [78.0, 50.0, 98.0, 62.0]},
                {"text": "\x03", "font": "CMMI10", "size": 10.0, "bbox": [98.0, 50.0, 106.0, 62.0]},
                {"text": " ", "font": "Times-Roman", "size": 10.0, "bbox": [106.0, 50.0, 109.0, 62.0]},
                {"text": "\x02", "font": "CMSY10", "size": 10.0, "bbox": [109.0, 50.0, 117.0, 62.0]},
                {"text": " ", "font": "Times-Roman", "size": 10.0, "bbox": [117.0, 50.0, 120.0, 62.0]},
                {"text": "\x02", "font": "RTXMI", "size": 10.0, "bbox": [120.0, 50.0, 128.0, 62.0]},
            ],
        }
    ]
    norm_lines = _normalize_lines_for_extraction(raw_lines)
    joined, _ = _join_line_spans_with_ranges(norm_lines[0]["spans"])
    assert joined == "Phase Φ and Λ × Θ"

    # Unmapped minority control char in unknown font is stripped cleanly ONLY when isolated & whitespace-adjacent
    unmapped_lines = [
        {
            "bbox": [40.0, 70.0, 260.0, 85.0],
            "spans": [
                {"text": "We compute ", "font": "UnknownFont", "size": 10.0, "bbox": [40.0, 70.0, 95.0, 82.0]},
                {"text": "\x02", "font": "UnknownFont", "size": 10.0, "bbox": [95.0, 70.0, 102.0, 82.0]},
                {"text": " across all subcarriers.", "font": "UnknownFont", "size": 10.0, "bbox": [102.0, 70.0, 210.0, 82.0]},
            ],
        }
    ]
    norm_unmapped = _normalize_lines_for_extraction(unmapped_lines)
    joined_unmapped, _ = _join_line_spans_with_ranges(norm_unmapped[0]["spans"])
    assert "\x02" not in joined_unmapped
    assert "We compute across all subcarriers." == joined_unmapped

    # Math-internal control char (sandwiched or attached to non-whitespace across spans) MUST NOT be stripped
    math_internal_lines = [
        {
            "bbox": [40.0, 90.0, 260.0, 105.0],
            "spans": [
                {"text": "For value x", "font": "UnknownFont", "size": 10.0, "bbox": [40.0, 90.0, 95.0, 102.0]},
                {"text": "\x02", "font": "UnknownFont", "size": 10.0, "bbox": [95.0, 90.0, 100.0, 102.0]},
                {"text": "y across all subcarriers.", "font": "UnknownFont", "size": 10.0, "bbox": [100.0, 90.0, 210.0, 102.0]},
            ],
        }
    ]
    norm_math_internal = _normalize_lines_for_extraction(math_internal_lines)
    joined_math_internal, _ = _join_line_spans_with_ranges(norm_math_internal[0]["spans"])
    assert "x\x02y" in joined_math_internal

    # 2. Typesetting pre-redaction behavior: isolated minority control chars drop with CONTROL_CHAR_DROPPED;
    # math-internal (non-whitespace-sandwiched) and majority-garbled blocks trigger UNRENDERABLE_GLYPH_FALLBACK.
    pdf_path = tmp_path / "ctrl_sanitize.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=500, height=400)
    page.insert_text(pymupdf.Point(40, 60), "ORIGINAL_MINORITY_PARAGRAPH", fontsize=10.0)
    page.insert_text(pymupdf.Point(40, 160), "ORIGINAL_MAJORITY_GARBLED", fontsize=10.0)
    page.insert_text(pymupdf.Point(40, 260), "ORIGINAL_MATH_INTERNAL_CTRL", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-ctrl-test",
        original_filename="ctrl_sanitize.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    b_minority = Block(
        id="doc-ctrl-test:page-0:block-1",
        page_index=0,
        bbox=[40.0, 45.0, 420.0, 100.0],
        kind=BlockKind.PARAGRAPH,
        source_text="ORIGINAL_MINORITY_PARAGRAPH",
        masked_source_text="ORIGINAL_MINORITY_PARAGRAPH {v1} {v2}",
        protected_items=[
            ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="\x02"),
            ProtectedItem(placeholder="{v2}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="\x03"),
        ],
        translation_text="位相 {v1} および振幅 {v2} は全サブキャリアにわたって高精度に推定される。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    b_majority = Block(
        id="doc-ctrl-test:page-0:block-2",
        page_index=0,
        bbox=[40.0, 145.0, 420.0, 200.0],
        kind=BlockKind.PARAGRAPH,
        source_text="ORIGINAL_MAJORITY_GARBLED",
        translation_text="\x02\x03\x04\x05\x06ab",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    b_math_internal = Block(
        id="doc-ctrl-test:page-0:block-3",
        page_index=0,
        bbox=[40.0, 245.0, 420.0, 300.0],
        kind=BlockKind.PARAGRAPH,
        source_text="ORIGINAL_MATH_INTERNAL_CTRL",
        translation_text="数式 x\x02y はこの実験全体で一定の値を保つ。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "ctrl_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[b_minority, b_majority, b_math_internal],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-ctrl",
    )

    assert updated[0].status == BlockStatus.TRANSLATED
    assert "UNRENDERABLE_GLYPH_FALLBACK" not in updated[0].warnings
    assert "CONTROL_CHAR_DROPPED" in updated[0].warnings
    ctrl_issues = [iss for iss in issues if iss.code == "CONTROL_CHAR_DROPPED"]
    assert len(ctrl_issues) == 1
    assert ctrl_issues[0].fallback_applied is False
    assert ctrl_issues[0].details["dropped_codepoints"] == ["U+0002", "U+0003"]

    assert updated[1].status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in updated[1].warnings
    assert updated[2].status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in updated[2].warnings
    assert "CONTROL_CHAR_DROPPED" not in updated[2].warnings
    assert sum(1 for iss in issues if iss.code == "UNRENDERABLE_GLYPH_FALLBACK") == 2

    out_doc = pymupdf.open(str(mono_out))
    out_txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "全サブキャリアにわたって高精度に推定される" in out_txt
    assert "ORIGINAL_MAJORITY_GARBLED" in out_txt
    assert "ORIGINAL_MATH_INTERNAL_CTRL" in out_txt
    assert "\x02" not in out_txt and "\x03" not in out_txt


def test_min_font_size_follows_source_down_to_absolute_floor(tmp_path: Path) -> None:
    """Requirement 2: `fit_japanese_text_in_bbox` / `typeset_and_export` lowers the minimum
    font size to the block's original font size (floored at ABSOLUTE_MIN_FONT_SIZE_PT=6.5pt)
    so <8pt figure axis labels fit, while body paragraphs (>=8pt) keep the 8.0pt floor.
    """
    assert ABSOLUTE_MIN_FONT_SIZE_PT == 6.5
    assert resolve_effective_min_font_size(8.0, 10.0) == 8.0
    assert resolve_effective_min_font_size(8.0, 7.0) == 7.0
    assert resolve_effective_min_font_size(8.0, 5.5) == 6.5

    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    ja_font = pymupdf.Font(fontfile=str(cfg.font_serif_path)) if cfg.font_serif_path else None
    assert ja_font is not None

    label_text = "時間 (秒)"
    w_at_7 = ja_font.text_length(label_text, 7.0)
    w_at_8 = ja_font.text_length(label_text, 8.0)
    # Choose a bbox width strictly between 7.0pt width and 8.0pt width
    target_w = (w_at_7 + w_at_8) / 2.0
    assert w_at_7 < target_w < w_at_8
    label_bbox = [50.0, 50.0, 50.0 + target_w, 60.0]

    # Without source_font_size (legacy 8.0pt floor): overflows
    sz_8, _, fits_8 = fit_japanese_text_in_bbox(
        label_text,
        label_bbox,
        initial_font_size=7.0,
        min_font_size=8.0,
        ja_font=ja_font,
    )
    assert fits_8 is False
    assert sz_8 == 8.0

    # With source_font_size=7.0: fits cleanly at 7.0pt
    sz_7, lines_7, fits_7 = fit_japanese_text_in_bbox(
        label_text,
        label_bbox,
        initial_font_size=7.0,
        min_font_size=8.0,
        ja_font=ja_font,
        source_font_size=7.0,
    )
    assert fits_7 is True
    assert sz_7 == 7.0
    assert lines_7 == [label_text]

    # End-to-end: 7.0pt axis label renders, while 10.0pt body paragraph still respects 8.0pt floor
    pdf_path = tmp_path / "axis_label_fit.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=300)
    page.insert_text(pymupdf.Point(label_bbox[0], label_bbox[3] - 1.5), "Time (s)", fontsize=7.0)
    page.insert_text(pymupdf.Point(50, 150), "ORIGINAL_BODY_OVERFLOW", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-axis-fit",
        original_filename="axis_label_fit.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk_label = Block(
        id="doc-axis-fit:page-0:block-1",
        page_index=0,
        bbox=label_bbox,
        kind=BlockKind.PARAGRAPH,
        source_text="Time (s)",
        translation_text=label_text,
        status=BlockStatus.TRANSLATED,
        font_size_pt=7.0,
    )
    # Body paragraph that fits at 7.0pt but NOT at 8.0pt -> must stay >= 8.0pt and fall back!
    body_text = "これは10ptの本文段落であり8ptでは収まらないテスト文です。"
    body_w_at_7 = ja_font.text_length(body_text, 7.0)
    body_w_at_8 = ja_font.text_length(body_text, 8.0)
    body_box_w = (body_w_at_7 + body_w_at_8) / 2.0
    blk_body = Block(
        id="doc-axis-fit:page-0:block-2",
        page_index=0,
        bbox=[50.0, 138.0, 50.0 + body_box_w, 152.0],
        kind=BlockKind.PARAGRAPH,
        source_text="ORIGINAL_BODY_OVERFLOW",
        translation_text=body_text,
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )

    adapter = NativePreservingAdapter(config=cfg)
    mono_out = tmp_path / "axis_fit_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_label, blk_body],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-axis-fit",
    )
    assert updated[0].status == BlockStatus.TRANSLATED
    assert updated[0].fitted_font_size_pt == 7.0
    assert updated[1].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TYPESETTING_OVERFLOW_FALLBACK" in updated[1].warnings
    of_issues = [iss for iss in issues if iss.code == "TYPESETTING_OVERFLOW_FALLBACK"]
    assert len(of_issues) == 1
    assert of_issues[0].details["min_font_size_pt"] == 8.0
    assert "8.0pt" in of_issues[0].message

    # Also verify overflowing 7.0pt label reports eff_min=7.0 in both message and details
    blk_label_overflow = Block(
        id="doc-axis-fit:page-0:block-3",
        page_index=0,
        bbox=[label_bbox[0], label_bbox[1], label_bbox[0] + w_at_7 * 0.6, label_bbox[3]],
        kind=BlockKind.PARAGRAPH,
        source_text="Time (s)",
        translation_text=label_text,
        status=BlockStatus.TRANSLATED,
        font_size_pt=7.0,
    )
    updated_lo, issues_lo = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_label_overflow],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=tmp_path / "axis_label_of.pdf",
        dual_output_path=None,
        job_id="job-axis-of",
    )
    assert updated_lo[0].status == BlockStatus.FALLBACK_ORIGINAL
    lo_iss = [iss for iss in issues_lo if iss.code == "TYPESETTING_OVERFLOW_FALLBACK"]
    assert len(lo_iss) == 1
    assert lo_iss[0].details["min_font_size_pt"] == 7.0
    assert "7.0pt" in lo_iss[0].message


def test_subscript_heavy_10pt_body_never_shrinks_below_8pt(tmp_path: Path) -> None:
    """Audit #6: A 10pt body paragraph containing many small subscript spans must NOT
    drop its overflow floor below 8.0pt even if span-averaged `blk.font_size_pt` < 8.0pt.
    """
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    ja_font = pymupdf.Font(fontfile=str(cfg.font_serif_path)) if cfg.font_serif_path else None
    assert ja_font is not None

    pdf_path = tmp_path / "subscript_heavy_10pt.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=550, height=300)
    # Build a 10pt prose paragraph with many 5.5pt subscript spans so span-average < 8.0pt
    page.insert_text(
        pymupdf.Point(50.0, 65.0),
        "We analyze the convergence behavior of the iterative estimator across terms:",
        fontsize=10.0,
    )
    for line_idx, y_base in enumerate((80.0, 95.0)):
        x = 50.0
        start_i = line_idx * 10 + 1
        for idx in range(start_i, start_i + 10):
            txt = "x" if idx == start_i else ", x"
            page.insert_text(pymupdf.Point(x, y_base), txt, fontsize=10.0)
            x += pymupdf.get_text_length(txt, fontsize=10.0)
            sub = str(idx)
            page.insert_text(pymupdf.Point(x, y_base + 2.0), sub, fontsize=5.5)
            x += pymupdf.get_text_length(sub, fontsize=5.5)
    page.insert_text(
        pymupdf.Point(50.0, 110.0),
        "where all sequence values remain bounded throughout training.",
        fontsize=10.0,
    )
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-sub-10pt",
        original_filename="subscript_heavy_10pt.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    adapter = NativePreservingAdapter(config=cfg)
    extracted = adapter.parse_and_extract_blocks(
        doc_model, [0], job_config=TranslationJobConfig()
    )
    assert len(extracted) >= 1
    body_blk = max(extracted, key=lambda b: len(b.source_text))
    # Confirm span-averaged blk.font_size_pt actually dropped below 8.0pt due to subscripts
    assert body_blk.font_size_pt < 8.0

    # Pick a translation string that fits cleanly at 7.0pt in a tight single-line box,
    # but overflows at 8.0pt. Even with blk.font_size_pt < 8.0, overflow floor stays 8.0pt!
    ja_text = "この式はすべての添字項について収束する。"
    w7 = ja_font.text_length(ja_text, 7.0)
    w8 = ja_font.text_length(ja_text, 8.0)
    tight_box_w = (w7 + w8) / 2.0
    test_bbox = [
        float(body_blk.bbox[0]),
        float(body_blk.bbox[1]),
        float(body_blk.bbox[0]) + tight_box_w,
        float(body_blk.bbox[1]) + 14.0,
    ]
    blk_test = body_blk.model_copy(
        update={
            "bbox": test_bbox,
            "translation_text": ja_text,
            "status": BlockStatus.TRANSLATED,
        }
    )

    mono_out = tmp_path / "sub_10pt_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[blk_test],
        page_indices=[0],
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-sub-10pt",
    )
    assert updated[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TYPESETTING_OVERFLOW_FALLBACK" in updated[0].warnings
    of_iss = [iss for iss in issues if iss.code == "TYPESETTING_OVERFLOW_FALLBACK"]
    assert len(of_iss) == 1
    assert of_iss[0].details["min_font_size_pt"] == 8.0
    assert "8.0pt" in of_iss[0].message


def test_overlap_three_block_deterministic_chain_and_protected_priority(tmp_path: Path) -> None:
    """Requirement 3: 3+ colliding blocks resolve deterministically regardless of input
    list order (keeping non-overlapping larger blocks and falling back only smaller
    colliders), while PROTECTED_REGION_OVERLAP continues to prioritize protected regions.
    """
    pdf_path = tmp_path / "overlap_3way.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(pymupdf.Point(50, 70), "ORIGINAL_A", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 125), "ORIGINAL_B", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 175), "ORIGINAL_C", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 260), "PROTECTED_FORMULA", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 280), "ORIGINAL_NEAR_PROT", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 360), "PROTECTED_FORMULA_HEAVY", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 395), "ORIGINAL_HEAVY_OVERLAP", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-3way",
        original_filename="overlap_3way.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    def _make_blocks() -> list[Block]:
        # Chain A-B and B-C (A and C do NOT overlap):
        # A (area=200*60=12000) > C (area=200*50=10000) > B (area=200*30=6000)
        # Expected: A kept, C kept, ONLY B falls back!
        blk_a = Block(
            id="b-A",
            page_index=0,
            bbox=[50.0, 50.0, 250.0, 110.0],
            kind=BlockKind.PARAGRAPH,
            source_text="ORIGINAL_A",
            translation_text="大きい段落Aの翻訳テキストです。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        blk_b = Block(
            id="b-B",
            page_index=0,
            bbox=[50.0, 100.0, 250.0, 130.0],
            kind=BlockKind.PARAGRAPH,
            source_text="ORIGINAL_B",
            translation_text="中間の小さい段落Bは継ぎ目分割の狭い帯や統合矩形にも収まらないため従来の一側フォールバックへ戻る長いテスト文です。" * 8,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        blk_c = Block(
            id="b-C",
            page_index=0,
            bbox=[50.0, 120.0, 250.0, 170.0],
            kind=BlockKind.PARAGRAPH,
            source_text="ORIGINAL_C",
            translation_text="大きい段落Cの翻訳テキストです。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        # Protected formula + overlapping translated block -> protected region still wins!
        blk_prot = Block(
            id="b-prot",
            page_index=0,
            bbox=[50.0, 240.0, 250.0, 270.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="PROTECTED_FORMULA",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        )
        blk_near = Block(
            id="b-near",
            page_index=0,
            bbox=[50.0, 262.0, 250.0, 310.0],
            kind=BlockKind.PARAGRAPH,
            source_text="ORIGINAL_NEAR_PROT",
            translation_text="保護領域に重複する本文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        # Heavy overlap (>40% height loss after avoiding formula) -> protected region wins!
        blk_prot_heavy = Block(
            id="b-prot-heavy",
            page_index=0,
            bbox=[50.0, 340.0, 250.0, 390.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="PROTECTED_FORMULA_HEAVY",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        )
        blk_near_heavy = Block(
            id="b-near-heavy",
            page_index=0,
            bbox=[50.0, 345.0, 250.0, 405.0],
            kind=BlockKind.PARAGRAPH,
            source_text="ORIGINAL_HEAVY_OVERLAP",
            translation_text="大幅重複の本文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        return [blk_a, blk_b, blk_c, blk_prot, blk_near, blk_prot_heavy, blk_near_heavy]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    blocks_fwd = _make_blocks()
    out_fwd = tmp_path / "3way_fwd.pdf"
    res_fwd, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks_fwd,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=out_fwd,
        dual_output_path=None,
        job_id="job-3way-fwd",
    )

    blocks_rev = list(reversed(_make_blocks()))
    out_rev = tmp_path / "3way_rev.pdf"
    res_rev, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks_rev,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=out_rev,
        dual_output_path=None,
        job_id="job-3way-rev",
    )

    map_fwd = {b.id: (b.status, tuple(b.warnings)) for b in res_fwd}
    map_rev = {b.id: (b.status, tuple(b.warnings)) for b in res_rev}
    assert map_fwd == map_rev
    assert map_fwd["b-A"] == (BlockStatus.TRANSLATED, ())
    assert map_fwd["b-B"] == (BlockStatus.FALLBACK_ORIGINAL, ("TRANSLATED_BLOCK_OVERLAP_FALLBACK",))
    assert map_fwd["b-C"] == (BlockStatus.TRANSLATED, ())
    assert map_fwd["b-prot"][0] == BlockStatus.PROTECTED_SKIP
    assert map_fwd["b-near"] == (BlockStatus.TRANSLATED, ("PROTECTED_OVERLAP_TRIMMED",))
    assert map_fwd["b-prot-heavy"][0] == BlockStatus.PROTECTED_SKIP
    assert map_fwd["b-near-heavy"] == (
        BlockStatus.FALLBACK_ORIGINAL,
        ("PROTECTED_REGION_OVERLAP_FALLBACK",),
    )

    d_fwd, d_rev = pymupdf.open(str(out_fwd)), pymupdf.open(str(out_rev))
    assert d_fwd[0].get_text("text") == d_rev[0].get_text("text")
    txt = unicodedata.normalize("NFKC", d_fwd[0].get_text("text"))
    d_fwd.close()
    d_rev.close()
    assert "大きい段落Aの翻訳テキストです" in txt
    assert "大きい段落Cの翻訳テキストです" in txt
    assert "中間の小さい段落Bは継ぎ目分割の狭い帯や統合矩形にも収まらない" not in txt
    assert "ORIGINAL_A" not in txt
    assert "ORIGINAL_B" in txt
    assert "ORIGINAL_C" not in txt
    assert "PROTECTED_FORMULA" in txt
    assert "保護領域に重複する本文" in txt
    assert "ORIGINAL_NEAR_PROT" not in txt
    assert "PROTECTED_FORMULA_HEAVY" in txt
    assert "ORIGINAL_HEAVY_OVERLAP" in txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=out_fwd,
        blocks=res_fwd,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_split_role_siblings_always_fallback_both_on_overlap(tmp_path: Path) -> None:
    """Audit #3: Colliding sibling fragments of the same split paragraph (`split_role` on both)
    must NEVER be resolved one-sidedly; both fall back to original so we never produce
    a mixed Japanese/English paragraph.
    """
    pdf_path = tmp_path / "split_siblings_overlap.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(pymupdf.Point(50, 100), "SIBLING_TOP_ORIGINAL", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 130), "SIBLING_BOTTOM_ORIGINAL", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-sib",
        original_filename="split_siblings_overlap.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    b_top = Block(
        id="doc-sib:page-0:block-1",
        page_index=0,
        bbox=[50.0, 85.0, 300.0, 135.0],
        kind=BlockKind.PARAGRAPH,
        source_text="SIBLING_TOP_ORIGINAL",
        translation_text="分割された上側の段落テキストです。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
        split_spec_id="sp-1",
        split_role="top",
        parent_block_id="doc-sib:page-0:block-0",
    )
    b_bot = Block(
        id="doc-sib:page-0:block-2",
        page_index=0,
        bbox=[50.0, 120.0, 300.0, 145.0],
        kind=BlockKind.PARAGRAPH,
        source_text="SIBLING_BOTTOM_ORIGINAL",
        translation_text="下側の続きです。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
        split_spec_id="sp-1",
        split_role="bottom",
        parent_block_id="doc-sib:page-0:block-0",
    )

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "sib_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=[b_top, b_bot],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-sib",
    )

    assert updated[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert updated[1].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in updated[0].warnings
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in updated[1].warnings
    assert sum(1 for iss in issues if iss.code == "TRANSLATED_BLOCK_OVERLAP_FALLBACK") == 2

    d = pymupdf.open(str(mono_out))
    txt = d[0].get_text("text")
    d.close()
    assert "SIBLING_TOP_ORIGINAL" in txt
    assert "SIBLING_BOTTOM_ORIGINAL" in txt
    assert "分割された上側" not in txt
    assert "下側の続き" not in txt


def test_one_sided_overlap_trims_winner_preserves_loser_glyphs_and_falls_back_both_if_unfit(
    tmp_path: Path,
) -> None:
    """Audit #1 verification:
    - When winner fits in its y-trimmed region excluding the loser's band, winner stays
      TRANSLATED (never secondarily rejected by Phase 2 PROTECTED_REGION_OVERLAP_FALLBACK),
      and redaction NEVER erases the loser's original glyphs even inside the overlap band.
    - When winner cannot fit in the trimmed region, BOTH fall back to original.
    """
    pdf_path = tmp_path / "overlap_trim_verify.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Case 1 (y=50..125): loser's glyphs sit directly inside the overlap band [95..115]
    page.insert_text(pymupdf.Point(50, 70), "WINNER_CASE1_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 108), "LOSER_GLYPHS_IN_BAND", fontsize=10.0)
    # Case 2 (y=200..250): winner trimmed box too short to fit -> both fall back
    page.insert_text(pymupdf.Point(50, 212), "WINNER_CASE2_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 232), "LOSER_CASE2_ORIG", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-trim-ver",
        original_filename="overlap_trim_verify.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    blocks = [
        # Case 1: W=[50, 50, 320, 115] (area=270*65=17550), L=[50, 95, 320, 125] (area=270*30=8100)
        # Trimmed W=[50, 50, 320, 94] (height=44pt) easily fits short Japanese translation
        Block(
            id="w-1",
            page_index=0,
            bbox=[50.0, 50.0, 320.0, 115.0],
            kind=BlockKind.PARAGRAPH,
            source_text="WINNER_CASE1_ORIG",
            translation_text="勝者ブロック1の日本語訳です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="l-1",
            page_index=0,
            bbox=[50.0, 95.0, 320.0, 125.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LOSER_GLYPHS_IN_BAND",
            # Does not fit in [105..125] seam-split bottom half or union [50..125] -> triggers one-sided fallback
            translation_text="敗者側ブロック1の訳文は継ぎ目分割後の下側高さ20pt枠にも統合矩形にも収まらないため片側化ロジックへフォールバックして原文の配列要素を保持する必要があります。" * 3,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Case 2: W=[50, 200, 200, 240] (area=150*40=6000), L=[50, 212, 200, 242] (area=150*30=4500)
        # Trimmed W=[50, 200, 200, 211] (height=11pt) CANNOT fit 2-line translation -> both fall back
        Block(
            id="w-2",
            page_index=0,
            bbox=[50.0, 200.0, 200.0, 240.0],
            kind=BlockKind.PARAGRAPH,
            source_text="WINNER_CASE2_ORIG",
            translation_text="これはトリム後の高さ11pt枠には到底収まらない長い日本語翻訳文です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="l-2",
            page_index=0,
            bbox=[50.0, 212.0, 200.0, 242.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LOSER_CASE2_ORIG",
            # Does not fit in [226..242] seam-split bottom half -> triggers one-sided fallback
            translation_text="敗者側ブロック2の訳文も継ぎ目分割後の下側高さ16pt枠には到底収まらないため片側化ロジックへ移行します。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "trim_verify_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-trim-ver",
    )

    by_id = {b.id: b for b in updated}
    # Case 1: W kept (no secondary PROTECTED_REGION_OVERLAP_FALLBACK), L fallen back
    assert by_id["w-1"].status == BlockStatus.TRANSLATED
    assert by_id["w-1"].warnings == []
    assert by_id["l-1"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_id["l-1"].warnings

    # Case 2: Both fell back cleanly because trimmed bbox didn't fit
    assert by_id["w-2"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_id["w-2"].warnings
    assert by_id["l-2"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_id["l-2"].warnings

    out_doc = pymupdf.open(str(mono_out))
    txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "勝者ブロック1の日本語訳です" in txt
    assert "LOSER_GLYPHS_IN_BAND" in txt
    assert "WINNER_CASE2_ORIG" in txt
    assert "LOSER_CASE2_ORIG" in txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_out,
        blocks=updated,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_trimmed_band_containing_winner_span_falls_back_both_without_duplication(
    tmp_path: Path,
) -> None:
    """Pass-3 A: If the band removed by y-trimming contains any non-whitespace source
    span belonging to the winner outside the loser bbox (span center y inside the removed
    band), do NOT trim; both winner and loser must fall back so winner's English lines
    never remain visible alongside its Japanese translation.
    """
    pdf_path = tmp_path / "trim_band_winner_line.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Case 1: W=[50, 50, 320, 120] has a 2nd line at x=[50..165], y~[97..110] outside
    # L=[180, 95, 320, 130]. Trimming W to [50, 50, 320, 94] would leave WINNER_EXPOSED_LINE
    # unredacted in [94..120].
    page.insert_text(pymupdf.Point(50, 70), "WINNER_TOP_LINE", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 108), "WINNER_EXPOSED_LINE", fontsize=10.0)
    page.insert_text(pymupdf.Point(185, 108), "LOSER_RIGHT_LINE", fontsize=10.0)

    # Case 2: Middle loser L=[50, 232, 320, 260] inside W=[50, 200, 320, 290].
    # Trimming W to [50, 200, 320, 231] cuts off WINNER_BELOW_LOSER at y=275.
    page.insert_text(pymupdf.Point(50, 215), "WINNER_ABOVE_LOSER", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 248), "LOSER_MIDDLE_LINE", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 275), "WINNER_BELOW_LOSER", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-trim-exposed",
        original_filename="trim_band_winner_line.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blocks = [
        Block(
            id="w-side",
            page_index=0,
            bbox=[50.0, 50.0, 320.0, 120.0],
            kind=BlockKind.PARAGRAPH,
            source_text="WINNER_TOP_LINE WINNER_EXPOSED_LINE",
            translation_text="側方重複の勝者訳文です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="l-side",
            page_index=0,
            bbox=[180.0, 95.0, 320.0, 130.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LOSER_RIGHT_LINE",
            translation_text="敗者側の長い検証文で統合矩形にも継ぎ目分割にも収まらないため片側化フォールバックへ進むテキストです。" * 8,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="w-mid",
            page_index=0,
            bbox=[50.0, 200.0, 320.0, 290.0],
            kind=BlockKind.PARAGRAPH,
            source_text="WINNER_ABOVE_LOSER WINNER_BELOW_LOSER",
            translation_text="中央重複の勝者訳文です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="l-mid",
            page_index=0,
            bbox=[50.0, 232.0, 320.0, 260.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LOSER_MIDDLE_LINE",
            translation_text="中央敗者の長い検証文で統合矩形にも継ぎ目分割にも収まらないため片側化フォールバックへ進むテキストです。" * 8,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "trim_exposed_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-trim-exposed",
    )

    by_id = {b.id: b for b in updated}
    for bid in ("w-side", "l-side", "w-mid", "l-mid"):
        assert by_id[bid].status == BlockStatus.FALLBACK_ORIGINAL
        assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_id[bid].warnings
    assert sum(1 for iss in issues if iss.code == "TRANSLATED_BLOCK_OVERLAP_FALLBACK") == 4

    out_doc = pymupdf.open(str(mono_out))
    txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "側方重複の勝者訳文です" not in txt
    assert "中央重複の勝者訳文です" not in txt
    for orig in (
        "WINNER_TOP_LINE",
        "WINNER_EXPOSED_LINE",
        "LOSER_RIGHT_LINE",
        "WINNER_ABOVE_LOSER",
        "LOSER_MIDDLE_LINE",
        "WINNER_BELOW_LOSER",
    ):
        assert orig in txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_out,
        blocks=updated,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_tex_oms_relation_mapping_oml_epsilon_and_math_font_ctrl_preservation(
    tmp_path: Path, caplog
) -> None:
    """Pass-3 B & OML 0x0F:
    - OMS 0x16/0x17/0x1E/0x1F map to ⪯/⪰/≺/≻; OML 0x0F maps to ϵ (U+03F5).
    - TeX math font spans (OML/OMS, msam/msbm) never drop unmapped control chars during
      extraction (and remaining unmapped math-font control chars fall back via glyph check).
    - Non-math font extraction-stage control-char drops are recorded in block warnings & log.
    """
    import logging

    # 1. OMS relation slots + OML 0x0F lunate epsilon (U+03F5)
    mapped_lines = [
        {
            "bbox": [40.0, 50.0, 320.0, 65.0],
            "spans": [
                {"text": "a ", "font": "CMMI10", "size": 10.0, "bbox": [40.0, 50.0, 50.0, 62.0]},
                {"text": "\x16", "font": "CMSY10", "size": 10.0, "bbox": [50.0, 50.0, 58.0, 62.0]},
                {"text": " b ", "font": "CMMI10", "size": 10.0, "bbox": [58.0, 50.0, 70.0, 62.0]},
                {"text": "\x17", "font": "CMSY10", "size": 10.0, "bbox": [70.0, 50.0, 78.0, 62.0]},
                {"text": " c ", "font": "CMMI10", "size": 10.0, "bbox": [78.0, 50.0, 90.0, 62.0]},
                {"text": "\x1e", "font": "CMSY10", "size": 10.0, "bbox": [90.0, 50.0, 98.0, 62.0]},
                {"text": " d ", "font": "CMMI10", "size": 10.0, "bbox": [98.0, 50.0, 110.0, 62.0]},
                {"text": "\x1f", "font": "CMSY10", "size": 10.0, "bbox": [110.0, 50.0, 118.0, 62.0]},
                {"text": " ", "font": "CMR10", "size": 10.0, "bbox": [118.0, 50.0, 121.0, 62.0]},
                {"text": "\x0f", "font": "CMMI10", "size": 10.0, "bbox": [121.0, 50.0, 128.0, 62.0]},
            ],
        }
    ]
    norm_mapped = _normalize_lines_for_extraction(mapped_lines)
    joined_mapped, _ = _join_line_spans_with_ranges(norm_mapped[0]["spans"])
    assert joined_mapped == "a ⪯ b ⪰ c ≺ d ≻ ϵ"
    assert "\u03f5" in joined_mapped
    assert "\u03b5" not in joined_mapped

    # 2. TeX math font spans (msam/msbm/OML/OMS) MUST NOT drop unmapped control chars at extraction
    tex_math_unmapped = [
        {
            "bbox": [40.0, 70.0, 320.0, 85.0],
            "spans": [
                {"text": "We show a ", "font": "CMR10", "size": 10.0, "bbox": [40.0, 70.0, 90.0, 82.0]},
                {"text": "\x01", "font": "ABCDEF+MSAM10", "size": 10.0, "bbox": [90.0, 70.0, 98.0, 82.0]},
                {"text": " b and c ", "font": "CMR10", "size": 10.0, "bbox": [98.0, 70.0, 138.0, 82.0]},
                {"text": "\x7f", "font": "CMSY10", "size": 10.0, "bbox": [138.0, 70.0, 146.0, 82.0]},
                {"text": " d holds in ", "font": "CMR10", "size": 10.0, "bbox": [146.0, 70.0, 196.0, 82.0]},
                {"text": "\x03", "font": "MSBM10", "size": 10.0, "bbox": [196.0, 70.0, 204.0, 82.0]},
                {"text": " space.", "font": "CMR10", "size": 10.0, "bbox": [204.0, 70.0, 240.0, 82.0]},
            ],
        }
    ]
    norm_tex = _normalize_lines_for_extraction(tex_math_unmapped)
    joined_tex, _ = _join_line_spans_with_ranges(norm_tex[0]["spans"])
    assert "\x01" in joined_tex
    assert "\x7f" in joined_tex
    assert "\x03" in joined_tex

    # 3. Extraction recording on Block for non-math-font isolated control char removal
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    non_math_lines = [
        {
            "bbox": [40.0, 100.0, 300.0, 115.0],
            "spans": [
                {"text": "We measure ", "font": "Times-Roman", "size": 10.0, "bbox": [40.0, 100.0, 98.0, 112.0]},
                {"text": "\x02", "font": "UnknownFont", "size": 10.0, "bbox": [98.0, 100.0, 104.0, 112.0]},
                {"text": " across all frames in this experiment.", "font": "Times-Roman", "size": 10.0, "bbox": [104.0, 100.0, 290.0, 112.0]},
            ],
        }
    ]
    with caplog.at_level(logging.WARNING):
        blk_rec, _ = adapter._build_text_block_from_lines(
            block_id="doc-rec:page-0:block-1",
            page_index=0,
            bbox=[40.0, 100.0, 300.0, 115.0],
            lines=non_math_lines,
            drawings=[],
            page_w=612.0,
            page_h=792.0,
            body_font_size=10.0,
            frontmatter_end_y=0.0,
            drawing_boxes=[],
            in_references_section=False,
            page_manual=[],
            cfg=TranslationJobConfig(),
        )
    assert blk_rec is not None
    assert "\x02" not in blk_rec.source_text
    assert "EXTRACTION_CONTROL_CHAR_DROPPED" in blk_rec.warnings
    assert any("U+0002@UnknownFont" in rec.message for rec in caplog.records)

    # 4. End-to-end: unmapped isolated control char preserved from a TeX math font (MSAM10)
    # must NOT be stripped at typesetting either; it triggers UNRENDERABLE_GLYPH_FALLBACK.
    pdf_path = tmp_path / "msam_fallback.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=500, height=200)
    page.insert_text(pymupdf.Point(40, 60), "ORIGINAL_MSAM_EQUATION_PROSE", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-msam",
        original_filename="msam_fallback.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk_msam = Block(
        id="doc-msam:page-0:block-1",
        page_index=0,
        bbox=[35.0, 45.0, 350.0, 80.0],
        kind=BlockKind.PARAGRAPH,
        source_text="We show a \x01 b holds.",
        translation_text="我々は a \x01 b が成り立つことを示す。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    # Verify _sanitize_minority_control_chars respects preserved_chars directly
    kept_txt, kept_drops = _sanitize_minority_control_chars(
        "我々は a \x01 b が成り立つことを示す。",
        preserved_chars={"\x01"},
    )
    assert "\x01" in kept_txt
    assert kept_drops == []

    # Simulate src_page returning an MSAM10 span containing '\x01' inside blk_msam.bbox
    from unittest.mock import patch

    mono_out = tmp_path / "msam_mono.pdf"
    with patch.object(
        pymupdf.Page,
        "get_text",
        autospec=True,
        side_effect=lambda self_pg, opt="text", *ga, **gk: (
            {
                "blocks": [
                    {
                        "type": 0,
                        "lines": [
                            {
                                "bbox": [40.0, 50.0, 200.0, 62.0],
                                "spans": [
                                    {"text": "We show a ", "font": "CMR10", "size": 10.0, "bbox": [40.0, 50.0, 90.0, 62.0]},
                                    {"text": "\x01", "font": "MSAM10", "size": 10.0, "bbox": [90.0, 50.0, 98.0, 62.0]},
                                    {"text": " b holds.", "font": "CMR10", "size": 10.0, "bbox": [98.0, 50.0, 145.0, 62.0]},
                                ],
                            }
                        ],
                    }
                ]
            }
            if opt == "dict" and gk.get("clip") is not None and self_pg.parent.name == str(pdf_path)
            else pymupdf.utils.getText(self_pg, opt, *ga, **gk)
        ),
    ):
        updated_msam, issues_msam = adapter.typeset_and_export(
            document=doc_model,
            blocks=[blk_msam],
            page_indices=[0],
            job_config=TranslationJobConfig(),
            mono_output_path=mono_out,
            dual_output_path=None,
            job_id="job-msam",
        )
    assert updated_msam[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in updated_msam[0].warnings
    assert "CONTROL_CHAR_DROPPED" not in updated_msam[0].warnings
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues_msam)


def test_mathtime_rmtmib_mapping_and_mtex_msbm_stmary_preservation(
    tmp_path: Path, caplog
) -> None:
    """Pass-4 WiFree real fonts:
    - RMTMI/RMTMIB/MTMI/MTMIB map 0x02 -> Φ and 0x03 -> Λ without speculative mapping
      of other slots; unmapped slots in MathTime italic remain protected.
    - MTEX, MSBM10, and stmary8 are neither mapped nor stripped during extraction or
      typesetting (treated as protected math/delimiter fonts like CMEX).
    """
    import logging

    # 1. RMTMI/RMTMIB/MTMI mapping: 0x02 -> Φ, 0x03 -> Λ; unverified slots preserved as-is
    rmtmib_lines = [
        {
            "bbox": [40.0, 50.0, 380.0, 65.0],
            "spans": [
                {"text": "where ", "font": "Times-Roman", "size": 10.0, "bbox": [40.0, 50.0, 68.0, 62.0]},
                {"text": "\x03", "font": "ABCDEF+RMTMIB", "size": 10.0, "bbox": [68.0, 50.0, 76.0, 62.0]},
                {"text": " = diag{λ1} and K_T ", "font": "Times-Roman", "size": 10.0, "bbox": [76.0, 50.0, 155.0, 62.0]},
                {"text": "\x02", "font": "RMTMIB", "size": 10.0, "bbox": [155.0, 50.0, 163.0, 62.0]},
                {"text": "T = ", "font": "Times-Roman", "size": 10.0, "bbox": [163.0, 50.0, 180.0, 62.0]},
                {"text": "\x02", "font": "RMTMI", "size": 10.0, "bbox": [180.0, 50.0, 188.0, 62.0]},
                {"text": "T ", "font": "Times-Roman", "size": 10.0, "bbox": [188.0, 50.0, 198.0, 62.0]},
                {"text": "\x03", "font": "MTMI", "size": 10.0, "bbox": [198.0, 50.0, 206.0, 62.0]},
                {"text": "T, while unverified ", "font": "Times-Roman", "size": 10.0, "bbox": [206.0, 50.0, 280.0, 62.0]},
                {"text": "\x08", "font": "RMTMIB", "size": 10.0, "bbox": [280.0, 50.0, 288.0, 62.0]},
                {"text": " stays raw.", "font": "Times-Roman", "size": 10.0, "bbox": [288.0, 50.0, 340.0, 62.0]},
            ],
        }
    ]
    norm_rmtmib = _normalize_lines_for_extraction(rmtmib_lines)
    joined_rmtmib, _ = _join_line_spans_with_ranges(norm_rmtmib[0]["spans"])
    assert "where Λ = diag{λ1} and K_T ΦT = ΦT ΛT, while unverified \x08 stays raw." == joined_rmtmib

    # 2. MTEX, MSBM10, stmary8 are neither mapped nor isolated-dropped at extraction
    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    delim_and_symbol_lines = [
        {
            "bbox": [40.0, 90.0, 380.0, 105.0],
            "spans": [
                {"text": "In ", "font": "Times-Roman", "size": 10.0, "bbox": [40.0, 90.0, 52.0, 102.0]},
                {"text": "\x02", "font": "MSBM10", "size": 10.0, "bbox": [52.0, 90.0, 60.0, 102.0]},
                {"text": " we bracket ", "font": "Times-Roman", "size": 10.0, "bbox": [60.0, 90.0, 110.0, 102.0]},
                {"text": "\x02\x0b\x0c\x0e\x0f", "font": "ABCDEF+MTEX", "size": 10.0, "bbox": [110.0, 90.0, 140.0, 102.0]},
                {"text": " with ", "font": "Times-Roman", "size": 10.0, "bbox": [140.0, 90.0, 165.0, 102.0]},
                {"text": "\x02", "font": "stmary8", "size": 10.0, "bbox": [165.0, 90.0, 173.0, 102.0]},
                {"text": " across frames.", "font": "Times-Roman", "size": 10.0, "bbox": [173.0, 90.0, 240.0, 102.0]},
            ],
        }
    ]
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        blk_protected, _ = adapter._build_text_block_from_lines(
            block_id="doc-wifree:page-0:block-1",
            page_index=0,
            bbox=[40.0, 90.0, 380.0, 105.0],
            lines=delim_and_symbol_lines,
            drawings=[],
            page_w=612.0,
            page_h=792.0,
            body_font_size=10.0,
            frontmatter_end_y=0.0,
            drawing_boxes=[],
            in_references_section=False,
            page_manual=[],
            cfg=TranslationJobConfig(),
        )
    assert blk_protected is not None
    assert "EXTRACTION_CONTROL_CHAR_DROPPED" not in blk_protected.warnings
    assert not any("MTEX" in rec.message or "MSBM10" in rec.message or "stmary8" in rec.message for rec in caplog.records)
    assert "\x02" in blk_protected.source_text
    assert "\x0b\x0c\x0e\x0f" in blk_protected.source_text

    # Pure MTEX delimiter block is recognized just like CMEX10
    assert adapter._is_pure_math_delimiter_block(
        [
            {
                "bbox": [40.0, 120.0, 52.0, 134.0],
                "spans": [{"text": "\x02\x0f", "font": "MTEX", "size": 10.0, "bbox": [40.0, 120.0, 52.0, 134.0]}],
            }
        ]
    ) is True

    # 3. Typesetting preserves MTEX isolated control chars (no CONTROL_CHAR_DROPPED -> UNRENDERABLE_GLYPH_FALLBACK)
    pdf_path = tmp_path / "mtex_fallback.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=500, height=200)
    page.insert_text(pymupdf.Point(40, 60), "ORIGINAL_MTEX_EQUATION", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-mtex",
        original_filename="mtex_fallback.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk_mtex = Block(
        id="doc-mtex:page-0:block-1",
        page_index=0,
        bbox=[35.0, 45.0, 350.0, 80.0],
        kind=BlockKind.PARAGRAPH,
        source_text="We bracket \x02 here.",
        translation_text="ここで \x02 を括弧で囲む。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )

    from unittest.mock import patch

    mono_out = tmp_path / "mtex_mono.pdf"
    with patch.object(
        pymupdf.Page,
        "get_text",
        autospec=True,
        side_effect=lambda self_pg, opt="text", *ga, **gk: (
            {
                "blocks": [
                    {
                        "type": 0,
                        "lines": [
                            {
                                "bbox": [40.0, 50.0, 200.0, 62.0],
                                "spans": [
                                    {"text": "We bracket ", "font": "Times-Roman", "size": 10.0, "bbox": [40.0, 50.0, 90.0, 62.0]},
                                    {"text": "\x02", "font": "MTEX", "size": 10.0, "bbox": [90.0, 50.0, 98.0, 62.0]},
                                    {"text": " here.", "font": "Times-Roman", "size": 10.0, "bbox": [98.0, 50.0, 145.0, 62.0]},
                                ],
                            }
                        ],
                    }
                ]
            }
            if opt == "dict" and gk.get("clip") is not None and self_pg.parent.name == str(pdf_path)
            else pymupdf.utils.getText(self_pg, opt, *ga, **gk)
        ),
    ):
        updated_mtex, issues_mtex = adapter.typeset_and_export(
            document=doc_model,
            blocks=[blk_mtex],
            page_indices=[0],
            job_config=TranslationJobConfig(),
            mono_output_path=mono_out,
            dual_output_path=None,
            job_id="job-mtex",
        )
    assert updated_mtex[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in updated_mtex[0].warnings
    assert "CONTROL_CHAR_DROPPED" not in updated_mtex[0].warnings
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues_mtex)


def test_trim_bbox_max_free_y_interval_monotonicity_and_order_independence() -> None:
    """Round 2: `_trim_bbox_max_free_y_interval` must be strictly order-independent,
    monotonic under obstacle set expansion, and tie-break toward the topmost interval.
    """
    import itertools

    orig = [50.0, 100.0, 300.0, 200.0]

    # 1. Tie-breaking: obstacle centered at y=[145, 155] with margin=1 -> blocked [144, 156].
    # Free intervals: [100, 144] (h=44) and [156, 200] (h=44) -> topmost [100, 144] wins!
    tie_box, tie_top, tie_bot = _trim_bbox_max_free_y_interval(
        orig, [[50.0, 145.0, 300.0, 155.0]], margin=1.0
    )
    assert tie_box == [50.0, 100.0, 300.0, 144.0]
    assert tie_top is False
    assert tie_bot is True

    # 2. Order-independence & monotonicity across all permutations and subsets
    obstacles = [
        [50.0, 100.0, 300.0, 112.0],   # blocks [100, 113]
        [50.0, 182.0, 300.0, 200.0],   # blocks [181, 200]
        [50.0, 140.0, 180.0, 148.0],   # partial-x overlap: blocks [139, 149]
        [350.0, 120.0, 450.0, 170.0],  # horizontally disjoint -> ignored
    ]
    baseline_res = _trim_bbox_max_free_y_interval(orig, obstacles, margin=1.0)
    for perm in itertools.permutations(obstacles):
        assert _trim_bbox_max_free_y_interval(orig, list(perm), margin=1.0) == baseline_res

    def _height(res: tuple[list[float] | None, bool, bool]) -> float:
        bx = res[0]
        return 0.0 if bx is None else float(bx[3]) - float(bx[1])

    # Every superset S2 of S1 has height(S2) <= height(S1)
    for r1 in range(len(obstacles) + 1):
        for s1 in itertools.combinations(obstacles, r1):
            h1 = _height(_trim_bbox_max_free_y_interval(orig, list(s1), margin=1.0))
            for extra in obstacles:
                if extra in s1:
                    continue
                h2 = _height(_trim_bbox_max_free_y_interval(orig, list(s1) + [extra], margin=1.0))
                assert h2 <= h1 + 1e-9

    # 3. Middle survival sets both trimmed_top and trimmed_bot
    mid_box, mid_top, mid_bot = _trim_bbox_max_free_y_interval(
        orig,
        [[50.0, 100.0, 300.0, 112.0], [50.0, 182.0, 300.0, 200.0]],
        margin=1.0,
    )
    assert mid_box == [50.0, 113.0, 300.0, 181.0]
    assert mid_top is True
    assert mid_bot is True

    # 4. Fully covered returns None
    full_box, _, _ = _trim_bbox_max_free_y_interval(
        orig, [[50.0, 95.0, 300.0, 205.0]], margin=1.0
    )
    assert full_box is None


def test_phase2_rescue_approval_and_rejections(tmp_path: Path) -> None:
    """Round 2 Phase 2 rescue checks:
    - Approval: `PROTECTED_OVERLAP_TRIMMED` (`fallback_applied=False, severity=WARNING`),
      formula-origin protected box covering formula span allows rescue, and Pre-check 0
      trimmed winner recomputes from original bbox against loser+protected union.
    - Rejections: height loss > 40% (original bbox basis), double-printing risk when
      `fallback_text` covers own source span, overbar overlapping protected box, and
      font size drop > 1.0pt below phase 1 fitted size.
    """
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    adapter = NativePreservingAdapter(config=cfg)
    ja_font = pymupdf.Font(fontfile=str(cfg.font_serif_path)) if cfg.font_serif_path else None
    assert ja_font is not None

    # --- Case 1: Approval vs Double-printing rejection vs Height-loss rejection vs Overbar rejection ---
    pdf_path = tmp_path / "phase2_cases.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # 1a. Formula overlap (approved: formula span in [45..58], prose in [70..105])
    page.insert_text(pymupdf.Point(50, 54), "E = mc^2", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 82), "Prose below formula", fontsize=10.0)
    # 1b. Fallback-text overlap covering own span center (rejected: double printing!)
    page.insert_text(pymupdf.Point(50, 150), "Shared first line", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 180), "Second line retained", fontsize=10.0)
    # 1c. Height loss > 40% (rejected)
    page.insert_text(pymupdf.Point(50, 260), "Tall formula block", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 285), "Small prose edge", fontsize=10.0)
    # 1d. Overbar overlapping protected box (rejected without trim attempt)
    page.insert_text(pymupdf.Point(50, 355), "x + 1", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 380), "Radical sqrt(a) prose", fontsize=10.0)
    # 1e. Pre-check 0 winner also overlapping a formula at top (recomputed from orig bbox)
    page.insert_text(pymupdf.Point(50, 445), "TOP_FORMULA", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 480), "PRE0_WINNER_BODY", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 515), "PRE0_LOSER_TEXT_UNFIT", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-p2-cases",
        original_filename="phase2_cases.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    blocks = [
        # 1a: formula=[50, 40, 260, 62], prose=[50, 50, 260, 110] -> trimmed to [50, 63, 260, 110] (loss=13/60=21.7%<=40%)
        Block(
            id="p2-formula-ok",
            page_index=0,
            bbox=[50.0, 40.0, 260.0, 62.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="E = mc^2",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="p2-prose-ok",
            page_index=0,
            bbox=[50.0, 50.0, 260.0, 110.0],
            kind=BlockKind.PARAGRAPH,
            source_text="E = mc^2 Prose below formula",
            translation_text="数式の下に続く本文の翻訳です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # 1b: fallback_text=[50, 138, 260, 160], prose=[50, 140, 260, 200] -> span "Shared first line"
        # has center inside [140..161] and belongs to prose.source_text -> REJECTED!
        Block(
            id="p2-fb-text",
            page_index=0,
            bbox=[50.0, 138.0, 260.0, 160.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Shared first line",
            status=BlockStatus.FALLBACK_ORIGINAL,
            font_size_pt=10.0,
        ),
        Block(
            id="p2-prose-dbl",
            page_index=0,
            bbox=[50.0, 140.0, 260.0, 200.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Shared first line Second line retained",
            translation_text="共有行を含むため二重印字を防止してフォールバックします。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # 1c: height loss > 40% (orig=[50, 240, 260, 300] h=60; prot=[50, 240, 260, 275] -> rem h=24, loss=60% > 40%)
        Block(
            id="p2-prot-tall",
            page_index=0,
            bbox=[50.0, 240.0, 260.0, 275.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="Tall formula block",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="p2-prose-loss",
            page_index=0,
            bbox=[50.0, 240.0, 260.0, 300.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Small prose edge",
            translation_text="高さ損失超過。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # 1d: overbar overlaps protected box [50, 342, 260, 360] -> immediate fallback without trimming
        Block(
            id="p2-prot-overbar",
            page_index=0,
            bbox=[50.0, 342.0, 260.0, 360.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="x + 1",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="p2-prose-overbar",
            page_index=0,
            bbox=[50.0, 362.0, 260.0, 405.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Radical √a prose",
            masked_source_text="Radical {v1} prose",
            protected_items=[
                ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="√a"),
            ],
            inline_math_spans=[
                InlineMathSpan(
                    context_text="√a",
                    target_text="a",
                    role="radicand",
                    overbar=True,
                    orig_overbar_bbox=[60.0, 348.0, 120.0, 354.0],
                )
            ],
            translation_text="根号 {v1} の本文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # 1e: Pre-check 0 winner [50, 440, 260, 520] (h=80), loser [50, 505, 260, 535] (unfit seam),
        # and top formula [50, 440, 260, 452]. Union obstacle leaves [453, 504] (h=51, loss=36.25%<=40%).
        Block(
            id="p2-top-formula",
            page_index=0,
            bbox=[50.0, 440.0, 260.0, 452.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="TOP_FORMULA",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="p2-pre0-winner",
            page_index=0,
            bbox=[50.0, 440.0, 260.0, 520.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PRE0_WINNER_BODY",
            translation_text="事前トリム勝者の救済本文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="p2-pre0-loser",
            page_index=0,
            bbox=[50.0, 505.0, 260.0, 535.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PRE0_LOSER_TEXT_UNFIT",
            translation_text="この敗者テキストは継ぎ目分割後の狭い領域や統合矩形にも到底収まらない非常に長い翻訳文であり三行以上になるため必ず片側化ロジックに落ちます。" * 5,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    mono_out = tmp_path / "phase2_cases_mono.pdf"
    updated, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-p2-cases",
    )
    by_id = {b.id: b for b in updated}

    assert by_id["p2-prose-ok"].status == BlockStatus.TRANSLATED
    assert "PROTECTED_OVERLAP_TRIMMED" in by_id["p2-prose-ok"].warnings
    ok_issues = [iss for iss in issues if iss.block_id == "p2-prose-ok" and iss.code == "PROTECTED_OVERLAP_TRIMMED"]
    assert len(ok_issues) == 1
    assert ok_issues[0].fallback_applied is False
    assert ok_issues[0].severity == IssueSeverity.WARNING

    assert by_id["p2-prose-dbl"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "PROTECTED_REGION_OVERLAP_FALLBACK" in by_id["p2-prose-dbl"].warnings
    dbl_issues = [
        iss for iss in issues
        if iss.block_id == "p2-prose-dbl" and iss.code == "PROTECTED_REGION_OVERLAP_FALLBACK"
    ]
    assert len(dbl_issues) == 1
    assert dbl_issues[0].details.get("reason") == "double_printing_risk"

    assert by_id["p2-prose-loss"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "PROTECTED_REGION_OVERLAP_FALLBACK" in by_id["p2-prose-loss"].warnings
    loss_issues = [
        iss for iss in issues
        if iss.block_id == "p2-prose-loss" and iss.code == "PROTECTED_REGION_OVERLAP_FALLBACK"
    ]
    assert len(loss_issues) == 1
    assert loss_issues[0].details.get("reason") == "height_loss_exceeded"

    assert by_id["p2-prose-overbar"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "PROTECTED_REGION_OVERLAP_FALLBACK" in by_id["p2-prose-overbar"].warnings
    overbar_issues = [
        iss for iss in issues
        if iss.block_id == "p2-prose-overbar" and iss.code == "PROTECTED_REGION_OVERLAP_FALLBACK"
    ]
    assert len(overbar_issues) == 1
    assert overbar_issues[0].details.get("reason") == "overbar_protected_overlap"

    assert by_id["p2-pre0-loser"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_id["p2-pre0-loser"].warnings
    assert by_id["p2-pre0-winner"].status == BlockStatus.TRANSLATED
    assert "PROTECTED_OVERLAP_TRIMMED" in by_id["p2-pre0-winner"].warnings

    # --- Case 2: Font size drop > 1.0pt below phase 1 fitted size triggers rejection ---
    pdf_fs = tmp_path / "phase2_fs_drop.pdf"
    doc2 = pymupdf.open()
    pg2 = doc2.new_page(width=400, height=200)
    pg2.insert_text(pymupdf.Point(40, 60), "PROTECTED_PART", fontsize=10.0)
    pg2.insert_text(pymupdf.Point(40, 90), "BODY_PART", fontsize=10.0)
    doc2.save(str(pdf_fs))
    doc2.close()

    doc_fs = Document(
        id="doc-p2-fs",
        original_filename="phase2_fs_drop.pdf",
        safe_storage_path=str(pdf_fs),
        sha256_hash=compute_sha256(pdf_fs),
        file_size_bytes=pdf_fs.stat().st_size,
        page_count=1,
    )
    # Full height = 50pt (y=50..100) fits at 10.0pt; trimmed height = 30pt (40.0% loss <= 40%)
    # only fits at 8.0pt, which violates the phase1 - 1.0pt (9.0pt) lower bound.
    fs_text3 = "これは十ポイントで三行になるが八ポイントなら二行で収まるように幅を調整した検証用の文章です。"
    w3_10 = ja_font.text_length(fs_text3, 10.0)
    box_w3 = max(140.0, w3_10 * 0.42)
    b_fs_prot = Block(
        id="fs-prot",
        page_index=0,
        bbox=[40.0, 50.0, 40.0 + box_w3, 69.0],
        kind=BlockKind.ISOLATED_FORMULA,
        source_text="PROTECTED_PART",
        status=BlockStatus.PROTECTED_SKIP,
        font_size_pt=10.0,
    )
    b_fs_body = Block(
        id="fs-body",
        page_index=0,
        bbox=[40.0, 50.0, 40.0 + box_w3, 100.0],
        kind=BlockKind.PARAGRAPH,
        source_text="BODY_PART",
        translation_text=fs_text3,
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    res_fs, iss_fs = adapter.typeset_and_export(
        document=doc_fs,
        blocks=[b_fs_prot, b_fs_body],
        page_indices=[0],
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
        mono_output_path=tmp_path / "phase2_fs_mono.pdf",
        dual_output_path=None,
        job_id="job-p2-fs",
    )
    by_fs = {b.id: b for b in res_fs}
    assert by_fs["fs-body"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "PROTECTED_REGION_OVERLAP_FALLBACK" in by_fs["fs-body"].warnings
    fs_issues = [
        iss for iss in iss_fs
        if iss.block_id == "fs-body" and iss.code == "PROTECTED_REGION_OVERLAP_FALLBACK"
    ]
    assert len(fs_issues) == 1
    assert fs_issues[0].details.get("reason") == "refit_failed"
    assert fs_issues[0].details.get("new_fits") is True
    assert fs_issues[0].details.get("phase1_fitted_size") == 10.0
    assert fs_issues[0].details.get("min_allowed_size") == 9.0
    assert fs_issues[0].details.get("new_fitted_size") < fs_issues[0].details.get("min_allowed_size")


def test_overlap_seam_split_pair_rendering_and_fallbacks(tmp_path: Path) -> None:
    """Round 2 Requirement B:
    - Non-sibling colliding pair where both fit at seam midpoint y -> both `TRANSLATED`
      with `OVERLAP_SEAM_SPLIT` (`fallback_applied=False, severity=WARNING`), order-independent.
    - Non-sibling colliding pair where one side does not fit after seam split -> falls back
      to traditional one-sided logic (`TRANSLATED_BLOCK_OVERLAP_FALLBACK`).
    - 3+ block colliding component -> uses traditional one-sided logic (no `OVERLAP_SEAM_SPLIT`).
    """
    pdf_path = tmp_path / "seam_split_all.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Pair 1: both fit after seam split (staggered with corner protected boxes blocking merge)
    page.insert_text(pymupdf.Point(50, 62), "PAIR1_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(105, 102), "PAIR1_BOT_ORIG", fontsize=10.0)
    # Pair 2: bottom side overflows union and seam-split bottom half -> falls back to one-sided
    page.insert_text(pymupdf.Point(50, 172), "PAIR2_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 212), "PAIR2_BOT_ORIG", fontsize=10.0)
    # 3-block chain: staggered with corner protected boxes blocking merge -> OVERLAP_SEAM_SPLIT
    page.insert_text(pymupdf.Point(50, 320), "CHAIN_A_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(85, 365), "CHAIN_B_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(115, 412), "CHAIN_C_ORIG", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-seam",
        original_filename="seam_split_all.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    def _make_blocks() -> list[Block]:
        return [
            Block(
                id="p1-prot-tr",
                page_index=0,
                bbox=[225.0, 45.0, 300.0, 70.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="p1-prot-bl",
                page_index=0,
                bbox=[50.0, 90.0, 95.0, 118.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="p1-top",
                page_index=0,
                bbox=[50.0, 45.0, 220.0, 88.0],
                kind=BlockKind.PARAGRAPH,
                source_text="PAIR1_TOP_ORIG",
                translation_text="ペア1の上側ブロック訳文です。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p1-bot",
                page_index=0,
                bbox=[100.0, 72.0, 300.0, 118.0],
                kind=BlockKind.PARAGRAPH,
                source_text="PAIR1_BOT_ORIG",
                translation_text="ペア1の下側ブロック訳文です。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p2-top",
                page_index=0,
                bbox=[50.0, 155.0, 300.0, 205.0],
                kind=BlockKind.PARAGRAPH,
                source_text="PAIR2_TOP_ORIG",
                translation_text="ペア2の上側勝者訳文です。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="p2-bot",
                page_index=0,
                bbox=[50.0, 195.0, 300.0, 223.0],
                kind=BlockKind.PARAGRAPH,
                source_text="PAIR2_BOT_ORIG",
                translation_text="ペア2の下側ブロックは継ぎ目分割後の残り高さ23pt枠にも統合矩形にも到底収まらない三行以上にわたる非常に長い日本語の検証用翻訳テキストです。" * 3,
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="ch-prot-tr",
                page_index=0,
                bbox=[215.0, 300.0, 270.0, 338.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="ch-prot-bl",
                page_index=0,
                bbox=[50.0, 387.0, 105.0, 425.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="ch-a",
                page_index=0,
                bbox=[50.0, 300.0, 210.0, 355.0],
                kind=BlockKind.PARAGRAPH,
                source_text="CHAIN_A_ORIG",
                translation_text="連鎖Aの訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="ch-b",
                page_index=0,
                bbox=[80.0, 340.0, 240.0, 385.0],
                kind=BlockKind.PARAGRAPH,
                source_text="CHAIN_B_ORIG",
                translation_text="連鎖Bの訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="ch-c",
                page_index=0,
                bbox=[110.0, 370.0, 270.0, 425.0],
                kind=BlockKind.PARAGRAPH,
                source_text="CHAIN_C_ORIG",
                translation_text="連鎖Cの訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
        ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_fwd = tmp_path / "seam_fwd.pdf"
    res_fwd, iss_fwd = adapter.typeset_and_export(
        document=doc_model,
        blocks=_make_blocks(),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_fwd,
        dual_output_path=None,
        job_id="job-seam-fwd",
    )
    res_rev, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=list(reversed(_make_blocks())),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=tmp_path / "seam_rev.pdf",
        dual_output_path=None,
        job_id="job-seam-rev",
    )

    map_fwd = {b.id: (b.status, tuple(b.warnings)) for b in res_fwd}
    map_rev = {b.id: (b.status, tuple(b.warnings)) for b in res_rev}
    assert map_fwd == map_rev

    # Pair 1: both translated with OVERLAP_SEAM_SPLIT
    assert map_fwd["p1-top"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))
    assert map_fwd["p1-bot"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))

    # Pair 2: fallback to one-sided logic
    assert map_fwd["p2-top"] == (BlockStatus.TRANSLATED, ())
    assert map_fwd["p2-bot"] == (
        BlockStatus.FALLBACK_ORIGINAL,
        ("TRANSLATED_BLOCK_OVERLAP_FALLBACK",),
    )

    # 3-block chain: generalized seam split renders all 3 with OVERLAP_SEAM_SPLIT
    assert map_fwd["ch-a"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))
    assert map_fwd["ch-b"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))
    assert map_fwd["ch-c"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))

    seam_iss = [iss for iss in iss_fwd if iss.code == "OVERLAP_SEAM_SPLIT"]
    assert {iss.block_id for iss in seam_iss} == {"p1-top", "p1-bot", "ch-a", "ch-b", "ch-c"}
    assert all(iss.fallback_applied is False and iss.severity == IssueSeverity.WARNING for iss in seam_iss)

    out_doc = pymupdf.open(str(mono_fwd))
    txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "ペア1の上側ブロック訳文です" in txt
    assert "ペア1の下側ブロック訳文です" in txt
    assert "ペア2の上側勝者訳文です" in txt
    assert "連鎖Aの訳文" in txt
    assert "連鎖Bの訳文" in txt
    assert "連鎖Cの訳文" in txt
    assert "PAIR1_TOP_ORIG" not in txt
    assert "PAIR1_BOT_ORIG" not in txt
    assert "PAIR2_TOP_ORIG" not in txt
    assert "PAIR2_BOT_ORIG" in txt
    assert "CHAIN_A_ORIG" not in txt
    assert "CHAIN_B_ORIG" not in txt
    assert "CHAIN_C_ORIG" not in txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_fwd,
        blocks=res_fwd,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_seam_split_height_loss_and_font_drop_fallback_to_one_sided(tmp_path: Path) -> None:
    """Seam-split pairs must enforce <=40% height loss (original bbox basis) and the
    `max(effective_min_font, phase1_fitted - 1.0)` font floor on both sides, falling
    back to one-sided resolution if either constraint is violated.
    """
    cfg = AppConfig(runtime_dir=tmp_path / "rt")
    adapter = NativePreservingAdapter(config=cfg)
    ja_font = pymupdf.Font(fontfile=str(cfg.font_serif_path)) if cfg.font_serif_path else None
    assert ja_font is not None

    fs_text3 = "これは十ポイントで三行になるが八ポイントなら二行で収まるように幅を調整した検証用の文章です。"
    w3_10 = ja_font.text_length(fs_text3, 10.0)
    box_w3 = max(140.0, w3_10 * 0.42)

    sfs_shift = round(box_w3 * 0.50, 2)
    pdf_path = tmp_path / "seam_guard_cases.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Pair A: heavy overlap (>40% height loss on smaller bottom block) -> one-sided
    page.insert_text(pymupdf.Point(50, 55), "SEAM_LOSS_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(105, 98), "SEAM_LOSS_BOT_ORIG", fontsize=10.0)
    # Pair B: bottom block fits at 10pt in orig 50pt box, but after seam trim to 30pt (40% loss)
    # only fits at 8.0pt (< 9.0pt lower bound) -> falls back to one-sided
    page.insert_text(pymupdf.Point(50, 210), "SEAM_FS_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50 + sfs_shift + 5.0, 290), "SEAM_FS_BOT_ORIG", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-seam-guards",
        original_filename="seam_guard_cases.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    blocks = [
        # Pair A: staggered with unused corner protected box blocking merge -> tests seam loss guard
        Block(
            id="sl-prot-tr",
            page_index=0,
            bbox=[205.0, 30.0, 280.0, 73.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="sl-top",
            page_index=0,
            bbox=[50.0, 30.0, 200.0, 100.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SEAM_LOSS_TOP_ORIG",
            translation_text="上側の大きい訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="sl-bot",
            page_index=0,
            bbox=[100.0, 75.0, 280.0, 105.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SEAM_LOSS_BOT_ORIG",
            translation_text="下側の小さい訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Pair B: staggered with unused corner protected box blocking merge -> tests seam font-drop guard
        Block(
            id="sfs-prot-tr",
            page_index=0,
            bbox=[50.0 + box_w3 + 3.0, 190.0, 50.0 + sfs_shift + box_w3, 248.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="sfs-top",
            page_index=0,
            bbox=[50.0, 190.0, 50.0 + box_w3, 290.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SEAM_FS_TOP_ORIG",
            translation_text="フォント下限テストの上側勝者訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="sfs-bot",
            page_index=0,
            bbox=[50.0 + sfs_shift, 250.0, 50.0 + sfs_shift + box_w3, 300.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SEAM_FS_BOT_ORIG",
            translation_text=fs_text3,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    mono_out = tmp_path / "seam_guards_mono.pdf"
    res, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(min_font_size_pt=8.0),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-seam-guards",
    )
    by_id = {b.id: b for b in res}
    assert not any(iss.code == "OVERLAP_SEAM_SPLIT" for iss in issues)

    assert by_id["sl-top"].status == BlockStatus.TRANSLATED
    assert by_id["sl-bot"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_id["sl-bot"].warnings

    assert by_id["sfs-top"].status == BlockStatus.TRANSLATED
    assert by_id["sfs-bot"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" in by_id["sfs-bot"].warnings

    out_doc = pymupdf.open(str(mono_out))
    out_txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "上側の大きい訳文" in out_txt
    assert "SEAM_LOSS_TOP_ORIG" not in out_txt
    assert "SEAM_LOSS_BOT_ORIG" in out_txt
    assert "フォント下限テストの上側勝者訳文" in out_txt
    assert "SEAM_FS_TOP_ORIG" not in out_txt
    assert "SEAM_FS_BOT_ORIG" in out_txt


def test_seam_split_partner_rejected_in_phase2_reevaluates_survivor(tmp_path: Path) -> None:
    """When one side of a seam-split pair is rejected in Phase 2, the surviving partner
    must be re-trimmed and re-evaluated against the rejected partner's fallback bbox,
    and must NOT emit `OVERLAP_SEAM_SPLIT`.
    """
    pdf_path = tmp_path / "seam_partner_reject.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Case A: top rejected in Phase 2 (formula heavy overlap), bot survives re-trim without OVERLAP_SEAM_SPLIT
    page.insert_text(pymupdf.Point(50, 58), "CASEA_FORMULA", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 82), "CASEA_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 145), "CASEA_BOT_ORIG", fontsize=10.0)
    # Case B: top rejected in Phase 2 (formula heavy overlap), bot has span covered by top's fallback bbox -> double-printing risk rejects bot too
    page.insert_text(pymupdf.Point(50, 258), "CASEB_FORMULA", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 285), "CASEB_SHARED_SPAN", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 325), "CASEB_BOT_END", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-seam-partner-reject",
        original_filename="seam_partner_reject.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    def _make_blocks() -> list[Block]:
        return [
            # Case A:
            # formula=[50, 45, 260, 75], top=[50, 45, 260, 95] (h=50), bot=[50, 90, 260, 170] (h=80).
            # Seam overlap=[90, 95], seam_y=92.5 -> top_trimmed=[45..92.5], bot_trimmed=[92.5..170].
            # Note: top vs bot_trimmed overlap is only 2.5pt out of 77.5pt (ratio 0.032 <= 0.05),
            # so only `seam_partner_lost` triggers mandatory re-trim of bot!
            # In Phase 2 Pass 0: top vs formula -> trimmed [76..95] (loss=62% > 40%) -> REJECTED!
            # In Phase 2 Pass 1: bot re-trims against top's [45..95] -> [96..170] (h=74, loss=7.5% <= 40%), survives with PROTECTED_OVERLAP_TRIMMED and NO OVERLAP_SEAM_SPLIT!
            Block(
                id="ca-formula",
                page_index=0,
                bbox=[50.0, 45.0, 260.0, 75.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="CASEA_FORMULA",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="ca-top",
                page_index=0,
                bbox=[50.0, 45.0, 260.0, 95.0],
                kind=BlockKind.PARAGRAPH,
                source_text="CASEA_TOP_ORIG",
                translation_text="A上側。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="ca-bot",
                page_index=0,
                bbox=[50.0, 90.0, 260.0, 170.0],
                kind=BlockKind.PARAGRAPH,
                source_text="CASEA_BOT_ORIG",
                translation_text="A下側の生存訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            # Case B:
            # formula=[50, 245, 260, 275], top=[50, 245, 260, 295] (h=50), bot=[50, 280, 260, 340] (h=60).
            # Seam overlap=[280, 295], seam_y=287.5 -> top=[245..287.5], bot=[287.5..340].
            # In Phase 2 Pass 0: top vs formula -> height loss > 40% -> REJECTED (`fallback_text` [245..295]).
            # In Phase 2 Pass 1: bot re-trims against top -> [296..340], trimmed band [280..296] contains "CASEB_SHARED_SPAN" belonging to bot.source_text -> REJECTED (`double_printing_risk`)!
            Block(
                id="cb-formula",
                page_index=0,
                bbox=[50.0, 245.0, 260.0, 275.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="CASEB_FORMULA",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="cb-top",
                page_index=0,
                bbox=[50.0, 245.0, 260.0, 295.0],
                kind=BlockKind.PARAGRAPH,
                source_text="CASEB_SHARED_SPAN",
                translation_text="B上側。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="cb-bot",
                page_index=0,
                bbox=[50.0, 280.0, 260.0, 340.0],
                kind=BlockKind.PARAGRAPH,
                source_text="CASEB_SHARED_SPAN CASEB_BOT_END",
                translation_text="B下側。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
        ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_fwd = tmp_path / "partner_rej_fwd.pdf"
    res_fwd, iss_fwd = adapter.typeset_and_export(
        document=doc_model,
        blocks=_make_blocks(),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_fwd,
        dual_output_path=None,
        job_id="job-pr-fwd",
    )
    res_rev, iss_rev = adapter.typeset_and_export(
        document=doc_model,
        blocks=list(reversed(_make_blocks())),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=tmp_path / "partner_rej_rev.pdf",
        dual_output_path=None,
        job_id="job-pr-rev",
    )

    map_fwd = {b.id: (b.status, tuple(b.warnings)) for b in res_fwd}
    map_rev = {b.id: (b.status, tuple(b.warnings)) for b in res_rev}
    assert map_fwd == map_rev

    assert not any(iss.code == "OVERLAP_SEAM_SPLIT" for iss in iss_fwd)
    assert not any(iss.code == "OVERLAP_SEAM_SPLIT" for iss in iss_rev)

    assert map_fwd["ca-top"] == (
        BlockStatus.FALLBACK_ORIGINAL,
        ("PROTECTED_REGION_OVERLAP_FALLBACK",),
    )
    assert map_fwd["ca-bot"] == (
        BlockStatus.TRANSLATED,
        ("PROTECTED_OVERLAP_TRIMMED",),
    )
    ca_bot_trim_iss = [
        iss for iss in iss_fwd
        if iss.block_id == "ca-bot" and iss.code == "PROTECTED_OVERLAP_TRIMMED"
    ]
    assert len(ca_bot_trim_iss) == 1
    assert ca_bot_trim_iss[0].details["trimmed_bbox"][1] >= 96.0

    assert map_fwd["cb-top"] == (
        BlockStatus.FALLBACK_ORIGINAL,
        ("PROTECTED_REGION_OVERLAP_FALLBACK",),
    )
    assert map_fwd["cb-bot"] == (
        BlockStatus.FALLBACK_ORIGINAL,
        ("PROTECTED_REGION_OVERLAP_FALLBACK",),
    )
    cb_bot_iss = [
        iss for iss in iss_fwd
        if iss.block_id == "cb-bot" and iss.code == "PROTECTED_REGION_OVERLAP_FALLBACK"
    ]
    assert len(cb_bot_iss) == 1
    assert cb_bot_iss[0].details.get("reason") == "double_printing_risk"

    out_doc = pymupdf.open(str(mono_fwd))
    out_txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "CASEA_FORMULA" in out_txt
    assert "CASEA_TOP_ORIG" in out_txt
    assert "A下側の生存訳文" in out_txt
    assert "CASEA_BOT_ORIG" not in out_txt
    assert "CASEB_SHARED_SPAN" in out_txt
    assert "CASEB_BOT_END" in out_txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_fwd,
        blocks=res_fwd,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_phase2_double_printing_risk_exception_and_dehyphenated_source_match() -> None:
    """`_phase2_trim_has_double_printing_risk` fails closed (`True`) on PyMuPDF extraction
    errors, and `_span_belongs_to_source_text` matches line-end hyphenated spans with
    NFKC and soft/unicode hyphen normalization.
    """
    class _FailingPage:
        def get_text(self, *_args: object, **_kwargs: object) -> object:
            raise RuntimeError("boom")

    assert (
        _phase2_trim_has_double_printing_risk(
            src_page=_FailingPage(),  # type: ignore[arg-type]
            source_text="Some text",
            orig_bbox=[0.0, 0.0, 100.0, 100.0],
            trimmed_bbox=[0.0, 20.0, 100.0, 100.0],
            trimmed_top=True,
            trimmed_bottom=False,
            overlapping_prot_entries=[],
        )
        is True
    )

    assert _span_belongs_to_source_text(
        "algo-",
        "This is an algo-",
        "This is an algo-\nrithmic method.",
    )
    assert _span_belongs_to_source_text(
        "algo\u2010",
        "This is an algo\u2010",
        "This is an algorithmic method.",
    )
    assert _span_belongs_to_source_text(
        "ﬁlter\u00ad-",
        "A ﬁlter\u00ad-",
        "A filter-\ning pipeline.",
    )
    assert not _span_belongs_to_source_text(
        "E = mc^2",
        "E = mc^2",
        "This is an algorithmic method.",
    )


def test_seam_split_three_block_chain_all_render_and_fallbacks(tmp_path: Path) -> None:
    """Round 2 Pass 3 Requirement 1:
    - 3-block chain where all members satisfy <=40% height loss, font-floor, and no exposed spans
      renders all 3 with `OVERLAP_SEAM_SPLIT` (order-independent, no original fragments left).
    - 3-block chain where one member violates height loss (>40%) or refit/exposed-span constraints
      falls back the entire component to traditional one-sided logic (no `OVERLAP_SEAM_SPLIT`).
    - 3-block chain where top member is rejected in Phase 2 re-trims the middle member against
      top's fallback bbox while preserving the seam with the bottom member.
    """
    pdf_path = tmp_path / "chain3_seam.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Component 1: 3-block chain all pass (staggered with corner protected boxes blocking merge)
    page.insert_text(pymupdf.Point(50, 58), "C1_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(85, 100), "C1_MID_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(115, 145), "C1_BOT_ORIG", fontsize=10.0)
    # Component 2: 3-block chain where middle loses >40% height -> entire component falls back to one-sided
    page.insert_text(pymupdf.Point(50, 225), "C2_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(95, 275), "C2_MID_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(125, 325), "C2_BOT_ORIG", fontsize=10.0)
    # Component 3: 3-block chain where top is rejected in Phase 2 due to protected formula -> mid re-trims & stays seam-split with bot
    page.insert_text(pymupdf.Point(50, 415), "C3_FORMULA", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 442), "C3_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 488), "C3_MID_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 540), "C3_BOT_ORIG", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-chain3-seam",
        original_filename="chain3_seam.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    def _make_blocks() -> list[Block]:
        return [
            # Component 1: C1_TOP [40..90] (h=50), C1_MID [80..120] (h=40), C1_BOT [110..160] (h=50).
            # Seams: y=85.0 and y=115.0 -> trimmed [40..85] (loss 10%), [85..115] (loss 25%), [115..160] (loss 10%).
            Block(
                id="c1-prot-tr",
                page_index=0,
                bbox=[215.0, 40.0, 270.0, 78.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="c1-prot-bl",
                page_index=0,
                bbox=[50.0, 122.0, 105.0, 160.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="c1-top",
                page_index=0,
                bbox=[50.0, 40.0, 210.0, 90.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C1_TOP_ORIG",
                translation_text="連鎖1の上段翻訳。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="c1-mid",
                page_index=0,
                bbox=[80.0, 80.0, 240.0, 120.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C1_MID_ORIG",
                translation_text="連鎖1の中段翻訳。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="c1-bot",
                page_index=0,
                bbox=[110.0, 110.0, 270.0, 160.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C1_BOT_ORIG",
                translation_text="連鎖1の下段翻訳。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            # Component 2: C2_TOP [200..270] (h=70), C2_MID [250..290] (h=40), C2_BOT [270..340] (h=70).
            # Seams: y=260.0 and y=280.0 -> C2_MID [260..280] (h=20, loss=50% > 40%!) -> one-sided!
            Block(
                id="c2-prot-tr",
                page_index=0,
                bbox=[215.0, 200.0, 280.0, 248.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="c2-prot-bl",
                page_index=0,
                bbox=[50.0, 292.0, 115.0, 340.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="c2-top",
                page_index=0,
                bbox=[50.0, 200.0, 210.0, 270.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C2_TOP_ORIG",
                translation_text="連鎖2の上段勝者訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="c2-mid",
                page_index=0,
                bbox=[90.0, 250.0, 250.0, 290.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C2_MID_ORIG",
                translation_text="連鎖2の中段訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="c2-bot",
                page_index=0,
                bbox=[120.0, 270.0, 280.0, 340.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C2_BOT_ORIG",
                translation_text="連鎖2の下段勝者訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            # Component 3: C3_FORMULA [400..430], C3_TOP [400..455] (h=55), C3_MID [448..508] (h=60), C3_BOT [498..555] (h=57).
            # Phase 1 seams: y=451.5 and y=503.0.
            # Phase 2 Pass 0: C3_TOP vs C3_FORMULA -> [431..451.5] (h=20.5, loss=62.7% > 40%) -> REJECTED!
            # Phase 2 Pass 1: C3_MID re-trims against C3_TOP [400..455] and bottom seam y=503 -> [456..503] (h=47, loss=21.7% <= 40%), survives with PROTECTED_OVERLAP_TRIMMED + OVERLAP_SEAM_SPLIT (bottom partner C3_BOT).
            Block(
                id="c3-formula",
                page_index=0,
                bbox=[50.0, 400.0, 260.0, 430.0],
                kind=BlockKind.ISOLATED_FORMULA,
                source_text="C3_FORMULA",
                status=BlockStatus.PROTECTED_SKIP,
                font_size_pt=10.0,
            ),
            Block(
                id="c3-top",
                page_index=0,
                bbox=[50.0, 400.0, 260.0, 455.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C3_TOP_ORIG",
                translation_text="連鎖3上段。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="c3-mid",
                page_index=0,
                bbox=[50.0, 448.0, 260.0, 508.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C3_MID_ORIG",
                translation_text="連鎖3中段の生存訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="c3-bot",
                page_index=0,
                bbox=[50.0, 498.0, 260.0, 555.0],
                kind=BlockKind.PARAGRAPH,
                source_text="C3_BOT_ORIG",
                translation_text="連鎖3下段の生存訳文。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
        ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_fwd = tmp_path / "chain3_fwd.pdf"
    res_fwd, iss_fwd = adapter.typeset_and_export(
        document=doc_model,
        blocks=_make_blocks(),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_fwd,
        dual_output_path=None,
        job_id="job-chain3-fwd",
    )
    res_rev, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=list(reversed(_make_blocks())),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=tmp_path / "chain3_rev.pdf",
        dual_output_path=None,
        job_id="job-chain3-rev",
    )

    map_fwd = {b.id: (b.status, tuple(b.warnings)) for b in res_fwd}
    map_rev = {b.id: (b.status, tuple(b.warnings)) for b in res_rev}
    assert map_fwd == map_rev

    # Component 1: all 3 rendered with OVERLAP_SEAM_SPLIT
    assert map_fwd["c1-top"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))
    assert map_fwd["c1-mid"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))
    assert map_fwd["c1-bot"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))
    c1_mid_iss = [iss for iss in iss_fwd if iss.block_id == "c1-mid" and iss.code == "OVERLAP_SEAM_SPLIT"]
    assert len(c1_mid_iss) == 1
    assert c1_mid_iss[0].details.get("seam_role") == "middle"
    assert c1_mid_iss[0].details.get("partner_block_ids") == ["c1-top", "c1-bot"]

    # Component 2: height loss > 40% on c2-mid -> entire component fell back to one-sided
    assert map_fwd["c2-top"] == (BlockStatus.TRANSLATED, ())
    assert map_fwd["c2-mid"] == (
        BlockStatus.FALLBACK_ORIGINAL,
        ("TRANSLATED_BLOCK_OVERLAP_FALLBACK",),
    )
    assert map_fwd["c2-bot"] == (BlockStatus.TRANSLATED, ())
    assert not any(
        iss.block_id in {"c2-top", "c2-mid", "c2-bot"} and iss.code == "OVERLAP_SEAM_SPLIT"
        for iss in iss_fwd
    )

    # Component 3: c3-top rejected in Phase 2, c3-mid re-trimmed & kept seam with c3-bot
    assert map_fwd["c3-top"] == (
        BlockStatus.FALLBACK_ORIGINAL,
        ("PROTECTED_REGION_OVERLAP_FALLBACK",),
    )
    assert map_fwd["c3-mid"][0] == BlockStatus.TRANSLATED
    assert "OVERLAP_SEAM_SPLIT" in map_fwd["c3-mid"][1]
    assert "PROTECTED_OVERLAP_TRIMMED" in map_fwd["c3-mid"][1]
    assert map_fwd["c3-bot"] == (BlockStatus.TRANSLATED, ("OVERLAP_SEAM_SPLIT",))

    out_doc = pymupdf.open(str(mono_fwd))
    out_txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "連鎖1の上段翻訳" in out_txt
    assert "連鎖1の中段翻訳" in out_txt
    assert "連鎖1の下段翻訳" in out_txt
    assert "C1_TOP_ORIG" not in out_txt
    assert "C1_MID_ORIG" not in out_txt
    assert "C1_BOT_ORIG" not in out_txt

    assert "連鎖2の上段勝者訳文" in out_txt
    assert "連鎖2の下段勝者訳文" in out_txt
    assert "C2_TOP_ORIG" not in out_txt
    assert "C2_MID_ORIG" in out_txt
    assert "C2_BOT_ORIG" not in out_txt

    assert "C3_FORMULA" in out_txt
    assert "C3_TOP_ORIG" in out_txt
    assert "連鎖3中段の生存訳文" in out_txt
    assert "連鎖3下段の生存訳文" in out_txt
    assert "C3_MID_ORIG" not in out_txt
    assert "C3_BOT_ORIG" not in out_txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_fwd,
        blocks=res_fwd,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_phase2_double_printing_whiteout_approval_and_50pct_rejection(tmp_path: Path) -> None:
    """Round 2 Pass 3 Requirement 2:
    - Own span in trimmed band outside protected boxes (0% or <=50% covered) is approved with
      `PROTECTED_OVERLAP_TRIMMED`, and its exterior is whiteout-erased after redaction without
      erasing adjacent protected glyphs (`_subtract_protected_boxes(..., margin=0.25)`).
    - Own span in trimmed band with >50% of its area inside protected boxes is rejected with
      `PROTECTED_REGION_OVERLAP_FALLBACK` (`reason="double_printing_risk"`).
    """
    pdf_path = tmp_path / "whiteout_guard.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Case A: narrow protected formula on right, own prose span completely on left (0% inside prot)
    page.insert_text(pymupdf.Point(50, 58), "LEFT_PROSE_SPAN", fontsize=10.0)
    page.insert_text(pymupdf.Point(200, 58), "RIGHT_FORMULA", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 88), "BODY_KEEP_LINE", fontsize=10.0)
    # Case B: partial overlap (<=50% inside protected box) -> approved + exterior whiteout
    page.insert_text(pymupdf.Point(50, 160), "PARTIAL_SPAN", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 190), "PARTIAL_BODY", fontsize=10.0)
    # Case C: heavy overlap (>50% inside protected box) -> rejected with double_printing_risk
    page.insert_text(pymupdf.Point(50, 260), "HEAVY_SPAN_TEXT", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 290), "HEAVY_BODY_TEXT", fontsize=10.0)

    spans_all = [
        sp
        for b in page.get_text("dict")["blocks"]
        for ln in b.get("lines", [])
        for sp in ln.get("spans", [])
    ]
    left_span_bbox = next(s["bbox"] for s in spans_all if "LEFT_PROSE_SPAN" in s["text"])
    right_span_bbox = next(s["bbox"] for s in spans_all if "RIGHT_FORMULA" in s["text"])
    partial_span_bbox = next(s["bbox"] for s in spans_all if "PARTIAL_SPAN" in s["text"])
    heavy_span_bbox = next(s["bbox"] for s in spans_all if "HEAVY_SPAN_TEXT" in s["text"])

    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-whiteout-guard",
        original_filename="whiteout_guard.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    p_sx0, p_sy0, p_sx1, p_sy1 = partial_span_bbox
    p_sw = p_sx1 - p_sx0
    partial_prot_x0 = round(p_sx0 + 0.65 * p_sw, 2)  # 35% of PARTIAL_SPAN inside prot (<= 50%)

    h_sx0, h_sy0, h_sx1, h_sy1 = heavy_span_bbox
    h_sw = h_sx1 - h_sx0
    heavy_prot_x0 = round(h_sx0 + 0.30 * h_sw, 2)  # 70% of HEAVY_SPAN_TEXT inside prot (> 50%)

    blocks = [
        # Case A
        Block(
            id="wo-prot-a",
            page_index=0,
            bbox=[195.0, 45.0, 290.0, 62.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="RIGHT_FORMULA",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="wo-prose-a",
            page_index=0,
            bbox=[50.0, 45.0, 290.0, 105.0],
            kind=BlockKind.PARAGRAPH,
            source_text="LEFT_PROSE_SPAN BODY_KEEP_LINE",
            translation_text="左側の原文を白塗り消去して承認される本文です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Case B
        Block(
            id="wo-prot-b",
            page_index=0,
            bbox=[partial_prot_x0, 148.0, 280.0, 164.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="PARTIAL_PROT",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="wo-prose-b",
            page_index=0,
            bbox=[50.0, 148.0, 280.0, 210.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PARTIAL_SPAN PARTIAL_BODY",
            translation_text="部分重複で白塗り承認される本文です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Case C
        Block(
            id="wo-prot-c",
            page_index=0,
            bbox=[heavy_prot_x0, 248.0, 280.0, 264.0],
            kind=BlockKind.PARAGRAPH,
            source_text="HEAVY_SPAN_TEXT",
            status=BlockStatus.FALLBACK_ORIGINAL,
            font_size_pt=10.0,
        ),
        Block(
            id="wo-prose-c",
            page_index=0,
            bbox=[50.0, 248.0, 280.0, 310.0],
            kind=BlockKind.PARAGRAPH,
            source_text="HEAVY_SPAN_TEXT HEAVY_BODY_TEXT",
            translation_text="過半数重複のため棄却される本文です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "whiteout_guard_mono.pdf"
    res, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-wo-guard",
    )
    by_id = {b.id: b for b in res}

    assert by_id["wo-prose-a"].status == BlockStatus.TRANSLATED
    assert "PROTECTED_OVERLAP_TRIMMED" in by_id["wo-prose-a"].warnings
    assert by_id["wo-prose-b"].status == BlockStatus.TRANSLATED
    assert "PROTECTED_OVERLAP_TRIMMED" in by_id["wo-prose-b"].warnings

    assert by_id["wo-prose-c"].status == BlockStatus.FALLBACK_ORIGINAL
    assert "PROTECTED_REGION_OVERLAP_FALLBACK" in by_id["wo-prose-c"].warnings
    c_issues = [
        iss for iss in issues
        if iss.block_id == "wo-prose-c" and iss.code == "PROTECTED_REGION_OVERLAP_FALLBACK"
    ]
    assert len(c_issues) == 1
    assert c_issues[0].details.get("reason") == "double_printing_risk"

    out_doc = pymupdf.open(str(mono_out))
    out_page = out_doc[0]
    out_txt = unicodedata.normalize("NFKC", out_page.get_text("text"))

    assert "左側の原文を白塗り消去して承認される本文です" in out_txt
    assert "BODY_KEEP_LINE" not in out_txt
    assert "RIGHT_FORMULA" in out_txt
    assert "部分重複で白塗り承認される本文です" in out_txt
    assert "PARTIAL_BODY" not in out_txt
    assert "HEAVY_SPAN_TEXT" in out_txt
    assert "HEAVY_BODY_TEXT" in out_txt

    def _count_dark_pixels(clip_rect: pymupdf.Rect) -> int:
        pix = out_page.get_pixmap(clip=clip_rect, dpi=200)
        samples = pix.samples
        n_comp = pix.n
        return sum(
            1
            for idx in range(0, len(samples), n_comp)
            if samples[idx] < 245 or samples[idx + 1] < 245 or samples[idx + 2] < 245
        )

    # Case A: LEFT_PROSE_SPAN visually erased (0 dark pixels), RIGHT_FORMULA preserved
    assert _count_dark_pixels(pymupdf.Rect(left_span_bbox)) == 0
    assert _count_dark_pixels(pymupdf.Rect(right_span_bbox)) > 0

    # Case B: exterior of PARTIAL_SPAN visually erased, protected interior preserved
    assert _count_dark_pixels(
        pymupdf.Rect(p_sx0, p_sy0, partial_prot_x0 - 0.5, p_sy1)
    ) == 0
    assert _count_dark_pixels(
        pymupdf.Rect(partial_prot_x0 + 0.5, p_sy0, p_sx1, p_sy1)
    ) > 0
    out_doc.close()

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_out,
        blocks=res,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_merged_fragment_render_three_block_chain_and_duplicate_dedup(
    tmp_path: Path,
) -> None:
    """Round 2 Pass 4:
    - 3-fragment overlapping chain (even where middle fragment would lose >40% height in
      seam split) merges into 1 representative rendering in union bbox with
      `MERGED_FRAGMENT_RENDER` (`fallback_applied=False`), order-independent, leaving zero
      original fragments in output PDF.
    - Contained-source fragments (`inner.source_text` contained in `outer.source_text`) are
      deduplicated so their translation is not concatenated twice.
    """
    pdf_path = tmp_path / "pass4_chain_dedup.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Group 1: 3-fragment chain
    page.insert_text(pymupdf.Point(50, 58), "FRAG_CHAIN_ONE", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 108), "FRAG_CHAIN_TWO", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 152), "FRAG_CHAIN_THREE", fontsize=10.0)
    # Group 2: Contained duplicate fragment + tail fragment
    page.insert_text(pymupdf.Point(50, 260), "We study stochastic gradient descent convergence.", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 285), "stochastic gradient descent", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 315), "TAIL_SENTENCE_END", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-pass4-chain",
        original_filename="pass4_chain_dedup.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    def _make_blocks() -> list[Block]:
        return [
            # Group 1: middle [85..125] (h=40) would lose 50% in seam split [95..115],
            # so seam split failed; Pass 4 merges all 3 into [40..170]!
            Block(
                id="m3-top",
                page_index=0,
                bbox=[50.0, 40.0, 280.0, 105.0],
                kind=BlockKind.PARAGRAPH,
                source_text="FRAG_CHAIN_ONE",
                translation_text="第一断片の文章です。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="m3-mid",
                page_index=0,
                bbox=[50.0, 85.0, 280.0, 125.0],
                kind=BlockKind.PARAGRAPH,
                source_text="FRAG_CHAIN_TWO",
                translation_text="第二断片の文章です。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="m3-bot",
                page_index=0,
                bbox=[50.0, 105.0, 280.0, 170.0],
                kind=BlockKind.PARAGRAPH,
                source_text="FRAG_CHAIN_THREE",
                translation_text="第三断片の文章です。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            # Group 2: dup-inner's source_text is strictly contained in dup-outer's source_text
            Block(
                id="dup-outer",
                page_index=0,
                bbox=[50.0, 240.0, 320.0, 295.0],
                kind=BlockKind.PARAGRAPH,
                source_text="We study stochastic gradient descent convergence.",
                translation_text="確率的勾配降下法の収束性を解析する。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="dup-inner",
                page_index=0,
                bbox=[50.0, 270.0, 260.0, 295.0],
                kind=BlockKind.PARAGRAPH,
                source_text="stochastic gradient descent",
                translation_text="重複抽出の確率的勾配降下法。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
            Block(
                id="dup-tail",
                page_index=0,
                bbox=[50.0, 285.0, 320.0, 330.0],
                kind=BlockKind.PARAGRAPH,
                source_text="TAIL_SENTENCE_END",
                translation_text="末尾断片の文章です。",
                status=BlockStatus.TRANSLATED,
                font_size_pt=10.0,
            ),
        ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_fwd = tmp_path / "pass4_fwd.pdf"
    res_fwd, iss_fwd = adapter.typeset_and_export(
        document=doc_model,
        blocks=_make_blocks(),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_fwd,
        dual_output_path=None,
        job_id="job-p4-fwd",
    )
    res_rev, _ = adapter.typeset_and_export(
        document=doc_model,
        blocks=list(reversed(_make_blocks())),
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=tmp_path / "pass4_rev.pdf",
        dual_output_path=None,
        job_id="job-p4-rev",
    )

    map_fwd = {b.id: (b.status, tuple(b.warnings)) for b in res_fwd}
    map_rev = {b.id: (b.status, tuple(b.warnings)) for b in res_rev}
    assert map_fwd == map_rev

    for bid in ("m3-top", "m3-mid", "m3-bot", "dup-outer", "dup-inner", "dup-tail"):
        assert map_fwd[bid] == (BlockStatus.TRANSLATED, ("MERGED_FRAGMENT_RENDER",))

    merged_iss = [iss for iss in iss_fwd if iss.code == "MERGED_FRAGMENT_RENDER"]
    assert len(merged_iss) == 6
    assert all(iss.fallback_applied is False and iss.severity == IssueSeverity.WARNING for iss in merged_iss)
    assert not any(iss.code == "OVERLAP_SEAM_SPLIT" for iss in iss_fwd)

    dup_outer_iss = [iss for iss in merged_iss if iss.block_id == "dup-outer"][0]
    assert dup_outer_iss.details.get("excluded_duplicate_block_ids") == ["dup-inner"]

    out_doc = pymupdf.open(str(mono_fwd))
    out_txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    out_nowhitespace = re.sub(r"\s+", "", out_txt)
    assert "第一断片の文章です。第二断片の文章です。第三断片の文章です。" in out_nowhitespace
    assert "第一断片の文章です。 第二断片の文章です。" in re.sub(r"\n+", "", out_txt)
    assert "FRAG_CHAIN_ONE" not in out_txt
    assert "FRAG_CHAIN_TWO" not in out_txt
    assert "FRAG_CHAIN_THREE" not in out_txt

    assert out_nowhitespace.count("確率的勾配降下法の収束性を解析する。") == 1
    assert "重複抽出の確率的勾配降下法" not in out_nowhitespace
    assert "末尾断片の文章です。" in out_nowhitespace
    assert "We study stochastic gradient descent convergence." not in out_txt
    assert "TAIL_SENTENCE_END" not in out_txt

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_fwd,
        blocks=res_fwd,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_merged_fragment_blocks_display_math_and_allows_shallow_edge_phase2_trim(
    tmp_path: Path,
) -> None:
    """Round 2 Pass 4 Safety Conditions:
    - Union spanning an interior display formula (`ISOLATED_FORMULA`) MUST NOT merge.
    - Shallow top-edge protected formula (<15% union occupancy, not strictly interior)
      allows merging AND runs Phase 2 trim rescue (`PROTECTED_OVERLAP_TRIMMED`), preserving
      100% of protected glyphs.
    - Own source span protruding outside `union_bbox` blocks merging.
    """
    pdf_path = tmp_path / "pass4_safety.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Case A: Display formula sandwiched inside union
    page.insert_text(pymupdf.Point(50, 62), "CASEA_TOP_PROSE", fontsize=10.0)
    page.insert_text(pymupdf.Point(90, 128), "E_disp = sum_i x_i^2", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 190), "CASEA_BOT_PROSE", fontsize=10.0)
    # Case B: Shallow top-edge formula + merged prose below
    page.insert_text(pymupdf.Point(50, 302), "SHALLOW_TOP_EQ", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 330), "CASEB_UPPER_LINE", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 385), "CASEB_LOWER_LINE", fontsize=10.0)
    # Case C: Protruding span outside union_bbox
    page.insert_text(pymupdf.Point(50, 500), "PROTRUDING_SPAN_TEXT_OUTSIDE_UNION", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 530), "CASEC_LOWER_LINE", fontsize=10.0)

    spans_all = [
        sp
        for b in page.get_text("dict")["blocks"]
        for ln in b.get("lines", [])
        for sp in ln.get("spans", [])
    ]
    disp_bbox = next(s["bbox"] for s in spans_all if "E_disp" in s["text"])
    shallow_eq_bbox = next(s["bbox"] for s in spans_all if "SHALLOW_TOP_EQ" in s["text"])
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-pass4-safety",
        original_filename="pass4_safety.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    blocks = [
        # Case A: display formula [80, 114, 270, 136] sandwiched inside [50, 45, 300, 210]
        Block(
            id="ca-disp-eq",
            page_index=0,
            bbox=[80.0, 114.0, 270.0, 136.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="E_disp = sum_i x_i^2",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="ca-top",
            page_index=0,
            bbox=[50.0, 45.0, 300.0, 140.0],
            kind=BlockKind.PARAGRAPH,
            source_text="CASEA_TOP_PROSE",
            translation_text="数式の上側段落。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="ca-bot",
            page_index=0,
            bbox=[50.0, 120.0, 300.0, 210.0],
            kind=BlockKind.PARAGRAPH,
            source_text="CASEA_BOT_PROSE",
            translation_text="数式の下側段落。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Case B: shallow edge overlap with formula [50, 290, 300, 308] (8pt of 120pt = 6.7% < 15%)
        Block(
            id="cb-edge-eq",
            page_index=0,
            bbox=[50.0, 290.0, 300.0, 308.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="SHALLOW_TOP_EQ",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="cb-top",
            page_index=0,
            bbox=[50.0, 300.0, 300.0, 360.0],
            kind=BlockKind.PARAGRAPH,
            source_text="CASEB_UPPER_LINE",
            translation_text="浅い重なりの上側断片です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="cb-bot",
            page_index=0,
            bbox=[50.0, 345.0, 300.0, 420.0],
            kind=BlockKind.PARAGRAPH,
            source_text="CASEB_LOWER_LINE",
            translation_text="浅い重なりの下側断片です。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Case C: first block's bbox [50..160] leaves "OUTSIDE_UNION" protruding past x1=160
        Block(
            id="cc-top",
            page_index=0,
            bbox=[50.0, 480.0, 160.0, 520.0],
            kind=BlockKind.PARAGRAPH,
            source_text="PROTRUDING_SPAN_TEXT_OUTSIDE_UNION",
            translation_text="露出スパンありの上側。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="cc-bot",
            page_index=0,
            bbox=[50.0, 510.0, 160.0, 550.0],
            kind=BlockKind.PARAGRAPH,
            source_text="CASEC_LOWER_LINE",
            translation_text="露出スパンありの下側。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "pass4_safety_mono.pdf"
    res, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-p4-safety",
    )
    by_id = {b.id: b for b in res}

    # Case A: MUST NOT merge across interior display formula
    assert "MERGED_FRAGMENT_RENDER" not in by_id["ca-top"].warnings
    assert "MERGED_FRAGMENT_RENDER" not in by_id["ca-bot"].warnings

    # Case B: shallow edge overlap merges AND undergoes Phase 2 trim rescue
    assert by_id["cb-top"].status == BlockStatus.TRANSLATED
    assert by_id["cb-bot"].status == BlockStatus.TRANSLATED
    assert "MERGED_FRAGMENT_RENDER" in by_id["cb-top"].warnings
    assert "MERGED_FRAGMENT_RENDER" in by_id["cb-bot"].warnings
    assert "PROTECTED_OVERLAP_TRIMMED" in by_id["cb-top"].warnings
    cb_trim_iss = [
        iss for iss in issues
        if iss.block_id == "cb-top" and iss.code == "PROTECTED_OVERLAP_TRIMMED"
    ]
    assert len(cb_trim_iss) == 1
    assert cb_trim_iss[0].details["trimmed_bbox"][1] >= 309.0

    # Case C: protruding span outside union blocks merge
    assert "MERGED_FRAGMENT_RENDER" not in by_id["cc-top"].warnings
    assert "MERGED_FRAGMENT_RENDER" not in by_id["cc-bot"].warnings

    out_doc = pymupdf.open(str(mono_out))
    out_page = out_doc[0]
    out_txt = unicodedata.normalize("NFKC", out_page.get_text("text"))
    out_nowhitespace = re.sub(r"\s+", "", out_txt)

    assert "E_disp = sum_i x_i^2" in out_txt
    assert "SHALLOW_TOP_EQ" in out_txt
    assert "浅い重なりの上側断片です。浅い重なりの下側断片です。" in out_nowhitespace
    assert "CASEB_UPPER_LINE" not in out_txt
    assert "CASEB_LOWER_LINE" not in out_txt

    def _has_dark_pixels(clip_rect: pymupdf.Rect) -> bool:
        pix = out_page.get_pixmap(clip=clip_rect, dpi=200)
        samples = pix.samples
        n_comp = pix.n
        return any(
            samples[idx] < 245 or samples[idx + 1] < 245 or samples[idx + 2] < 245
            for idx in range(0, len(samples), n_comp)
        )

    assert _has_dark_pixels(pymupdf.Rect(disp_bbox))
    assert _has_dark_pixels(pymupdf.Rect(shallow_eq_bbox))
    out_doc.close()

    pres_reports = adapter.verify_preservation(
        document=doc_model,
        output_pdf_path=mono_out,
        blocks=res,
        page_indices=[0],
    )
    assert len(pres_reports) == 1
    assert pres_reports[0].all_protected_regions_preserved is True


def test_merged_fragment_relaxed_threshold_and_no_new_fallback_regression(
    tmp_path: Path,
) -> None:
    """Round 2 Pass 4 Requirement 3:
    - Relaxed overlap pair (`x_ov > 5.0, y_ov >= 4.5, iou=0.077 < 0.08, ir=0.143 < 0.20`)
      merges cleanly with `MERGED_FRAGMENT_RENDER` (`fallback_applied=False`).
    - When merge is disallowed (split siblings or blocked by protected interior/corner),
      relaxed-only pairs fall through without newly triggering `TRANSLATED_BLOCK_OVERLAP_FALLBACK`.
    """
    pdf_path = tmp_path / "pass4_relaxed.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    # Pair A: iou ~ 0.077 (h=70, overlap=10 -> ir=0.143, iou=0.0769) -> merges!
    page.insert_text(pymupdf.Point(50, 75), "RELAXED_TOP_ORIG", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 155), "RELAXED_BOT_ORIG", fontsize=10.0)
    # Pair B: split siblings with iou ~ 0.077 -> excluded from merge AND no new sibling fallback!
    page.insert_text(pymupdf.Point(50, 245), "SIB_RELAX_TOP", fontsize=10.0)
    page.insert_text(pymupdf.Point(50, 325), "SIB_RELAX_BOT", fontsize=10.0)
    # Pair C: relaxed non-sibling pair (iou ~ 0.050, ir=0.112) where corner protected box blocks merge
    # -> both still render as TRANSLATED without entering strict one-sided fallback!
    page.insert_text(pymupdf.Point(50, 415), "BLOCKED_RELAX_TOP", fontsize=10.0)
    page.insert_text(pymupdf.Point(95, 495), "BLOCKED_RELAX_BOT", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-pass4-relaxed",
        original_filename="pass4_relaxed.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    blocks = [
        # Pair A: [50, 50, 300, 120] & [50, 110, 300, 180] -> ir=0.143, iou=0.0769
        Block(
            id="rx-top",
            page_index=0,
            bbox=[50.0, 50.0, 300.0, 120.0],
            kind=BlockKind.PARAGRAPH,
            source_text="RELAXED_TOP_ORIG",
            translation_text="緩和閾値ペアの上側断片。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="rx-bot",
            page_index=0,
            bbox=[50.0, 110.0, 300.0, 180.0],
            kind=BlockKind.PARAGRAPH,
            source_text="RELAXED_BOT_ORIG",
            translation_text="緩和閾値ペアの下側断片。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        # Pair B: split siblings at iou=0.0769 -> both stay TRANSLATED
        Block(
            id="sib-rx-top",
            page_index=0,
            bbox=[50.0, 220.0, 300.0, 290.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SIB_RELAX_TOP",
            translation_text="兄弟上側の訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            split_spec_id="sp-rx",
            split_role="top",
            parent_block_id="parent-rx",
        ),
        Block(
            id="sib-rx-bot",
            page_index=0,
            bbox=[50.0, 280.0, 300.0, 350.0],
            kind=BlockKind.PARAGRAPH,
            source_text="SIB_RELAX_BOT",
            translation_text="兄弟下側の訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
            split_spec_id="sp-rx",
            split_role="bottom",
            parent_block_id="parent-rx",
        ),
        # Pair C: relaxed pair [50, 390, 210, 460] & [85, 450, 300, 520]
        # (x_ov=125, y_ov=10, ir1=0.112, ir2=0.083, iou=0.050) with corner protected [215, 390, 300, 448] (15.2%)
        Block(
            id="blk-rx-prot",
            page_index=0,
            bbox=[215.0, 390.0, 300.0, 448.0],
            kind=BlockKind.ISOLATED_FORMULA,
            source_text="",
            status=BlockStatus.PROTECTED_SKIP,
            font_size_pt=10.0,
        ),
        Block(
            id="blk-rx-top",
            page_index=0,
            bbox=[50.0, 390.0, 210.0, 460.0],
            kind=BlockKind.PARAGRAPH,
            source_text="BLOCKED_RELAX_TOP",
            translation_text="非統合上側の独立訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
        Block(
            id="blk-rx-bot",
            page_index=0,
            bbox=[85.0, 450.0, 300.0, 520.0],
            kind=BlockKind.PARAGRAPH,
            source_text="BLOCKED_RELAX_BOT",
            translation_text="非統合下側の独立訳文。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        ),
    ]

    adapter = NativePreservingAdapter(config=AppConfig(runtime_dir=tmp_path / "rt"))
    mono_out = tmp_path / "pass4_relaxed_mono.pdf"
    res, issues = adapter.typeset_and_export(
        document=doc_model,
        blocks=blocks,
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-p4-relaxed",
    )
    by_id = {b.id: b for b in res}

    assert by_id["rx-top"].status == BlockStatus.TRANSLATED
    assert by_id["rx-bot"].status == BlockStatus.TRANSLATED
    assert "MERGED_FRAGMENT_RENDER" in by_id["rx-top"].warnings
    assert "MERGED_FRAGMENT_RENDER" in by_id["rx-bot"].warnings

    for bid in ("sib-rx-top", "sib-rx-bot", "blk-rx-top", "blk-rx-bot"):
        assert by_id[bid].status == BlockStatus.TRANSLATED
        assert "TRANSLATED_BLOCK_OVERLAP_FALLBACK" not in by_id[bid].warnings
        assert "MERGED_FRAGMENT_RENDER" not in by_id[bid].warnings

    assert not any(iss.code == "TRANSLATED_BLOCK_OVERLAP_FALLBACK" for iss in issues)

    out_doc = pymupdf.open(str(mono_out))
    out_txt = unicodedata.normalize("NFKC", out_doc[0].get_text("text"))
    out_doc.close()
    assert "緩和閾値ペアの上側断片" in out_txt
    assert "緩和閾値ペアの下側断片" in out_txt
    assert "RELAXED_TOP_ORIG" not in out_txt
    assert "RELAXED_BOT_ORIG" not in out_txt
    assert "兄弟上側の訳文" in out_txt
    assert "兄弟下側の訳文" in out_txt
    assert "非統合上側の独立訳文" in out_txt
    assert "非統合下側の独立訳文" in out_txt





