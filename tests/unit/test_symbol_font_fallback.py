"""Unit tests for 3rd-tier symbol fallback font (F_SYM) discovery, selection, and rendering."""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

import backend.config as config_mod
from backend.config import AppConfig, _find_default_symbol_font
from backend.pdf.adapters.native_preserving_adapter import (
    NativePreservingAdapter,
    _build_styled_line_plan,
    _find_unrenderable_chars,
    _measure_rendered_line_width,
    _segment_line_into_font_runs,
    _select_char_font,
    fit_japanese_text_in_bbox,
    wrap_japanese_kinsoku,
)
from backend.domain.models import (
    Block,
    BlockKind,
    BlockStatus,
    Document,
    ProtectedItem,
    ProtectedItemKind,
    TranslationJobConfig,
)
from backend.pdf.validation.preflight import compute_sha256


class _StubFont:
    """Minimal font stub implementing PyMuPDF Font's has_glyph / text_length interface."""

    def __init__(self, glyphs: set[int], char_width_ratio: float = 0.5) -> None:
        self._glyphs = glyphs
        self._char_width_ratio = char_width_ratio

    def has_glyph(self, cp: int) -> int:
        return 1 if cp in self._glyphs else 0

    def text_length(self, text: str, fontsize: float = 10.0) -> float:
        return len(text) * fontsize * self._char_width_ratio


def test_select_char_font_uses_symbol_as_third_tier_and_preserves_priority() -> None:
    ja_font = _StubFont({ord("推"), ord("定"), ord("a"), ord("π")})
    math_font = _StubFont({ord("−"), ord("π"), ord("𝑥"), ord("b")})
    symbol_font = _StubFont({ord("\u02c6"), ord("\u02dc"), ord("★"), ord("推"), ord("a"), ord("−"), ord("π"), ord("b")})

    # 1. Missing in both ja and math (U+02C6 'ˆ', U+02DC '˜', non-math '★') -> selects F_SYM
    assert _select_char_font("\u02c6", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_SYM",
        symbol_font,
    )
    assert _select_char_font("\u02dc", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_SYM",
        symbol_font,
    )
    assert _select_char_font("★", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_SYM",
        symbol_font,
    )

    # 2. Existing ja/math priority is strictly unchanged when symbol_font also has the glyph
    # Math-preferred codepoint in math_font -> F_MATH (even if ja and symbol also have it)
    assert _select_char_font("π", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_MATH",
        math_font,
    )
    assert _select_char_font("−", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_MATH",
        math_font,
    )
    # Non-math codepoint in ja_font -> F_JA (even if symbol also has it)
    assert _select_char_font("推", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_JA",
        ja_font,
    )
    assert _select_char_font("a", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_JA",
        ja_font,
    )
    # Non-math codepoint missing in ja_font, present in math_font and symbol_font -> F_MATH
    assert _select_char_font("b", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) == (  # type: ignore[arg-type]
        "F_MATH",
        math_font,
    )

    # 3. Without symbol_font, missing glyph returns None (identical to legacy behavior)
    assert _select_char_font("\u02c6", "F_JA", ja_font, "F_MATH", math_font) is None  # type: ignore[arg-type]
    assert _select_char_font("\u02c6", "F_JA", ja_font, "F_MATH", math_font, None, None) is None  # type: ignore[arg-type]

    # 4. Missing in all three fonts -> None
    assert _select_char_font("\ue000", "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font) is None  # type: ignore[arg-type]

    # 5. Control characters, C1 controls, variation selectors (all ranges), specials,
    #    PUA, and format characters (Cf) are never accepted via symbol_font
    disallowed_all = _StubFont(
        {
            0x02,
            0x7F,
            0x80,
            0x85,  # NEL (C1 control with str.isspace() == True)
            0x9F,
            0x180B,
            0x180D,
            0x180F,
            0xFE00,
            0xFE05,
            0xFE0F,
            0xE0100,
            0xE01EF,
            0xFFF9,
            0xFFFC,
            0xFFFD,
            0xE000,
            0xF8FF,
            0xF0000,
            0x10FFFF,
            0x200B,
            0x200D,
            0x200F,
            0x202A,
            0x202E,
            0x2060,
            0x2064,
            0xFEFF,
        }
    )
    # Variation selectors, C1 controls, Specials, and PUA must return None even when
    # ja_font, math_font, or symbol_font claim glyphs for them.
    for cp in (
        0x02,
        0x7F,
        0x80,
        0x85,
        0x9F,
        0x180B,
        0x180D,
        0x180F,
        0xFE00,
        0xFE05,
        0xFE0F,
        0xE0100,
        0xE01EF,
        0xFFF9,
        0xFFFC,
        0xFFFD,
        0xE000,
        0xF8FF,
        0xF0000,
        0x10FFFF,
    ):
        assert (
            _select_char_font(
                chr(cp),
                "F_JA",
                disallowed_all,  # type: ignore[arg-type]
                "F_MATH",
                disallowed_all,  # type: ignore[arg-type]
                "F_SYM",
                disallowed_all,  # type: ignore[arg-type]
            )
            is None
        ), f"Expected None for U+{cp:04X}"

    # Format characters (Cf) must be rejected via symbol_font even if symbol_font has a glyph,
    # while existing ja_font/math_font real-glyph behavior (e.g. U+00AD in ja_font) is preserved.
    for cp in (0x200B, 0x200D, 0x200F, 0x202A, 0x202E, 0x2060, 0x2064, 0xFEFF):
        assert (
            _select_char_font(chr(cp), "F_JA", ja_font, "F_MATH", math_font, "F_SYM", disallowed_all)  # type: ignore[arg-type]
            is None
        ), f"Expected None for Cf U+{cp:04X} via symbol_font"

    ja_with_shy = _StubFont({0x00AD})
    assert _select_char_font("\u00ad", "F_JA", ja_with_shy, "F_MATH", math_font, "F_SYM", disallowed_all) == (  # type: ignore[arg-type]
        "F_JA",
        ja_with_shy,
    )


def test_find_unrenderable_chars_and_segment_runs_with_symbol_font() -> None:
    ja_font = _StubFont({ord("推"), ord("定")})
    math_font = _StubFont({ord("𝑥"), ord("𝑦")})
    symbol_font = _StubFont({ord("\u02c6"), ord("\u02dc")})

    sample = "推定\u02c6𝑥\u02dc𝑦"

    # Without symbol_font, U+02C6 and U+02DC are reported as unrenderable
    assert _find_unrenderable_chars(sample, "F_JA", ja_font, "F_MATH", math_font) == [  # type: ignore[arg-type]
        "\u02c6(U+02C6)",
        "\u02dc(U+02DC)",
    ]

    # With symbol_font, U+02C6 and U+02DC are renderable (empty missing list)
    assert (
        _find_unrenderable_chars(sample, "F_JA", ja_font, "F_MATH", math_font, "F_SYM", symbol_font)  # type: ignore[arg-type]
        == []
    )
    # Characters missing from all three fonts are still caught
    assert _find_unrenderable_chars(
        sample + "\ue000",
        "F_JA",
        ja_font,  # type: ignore[arg-type]
        "F_MATH",
        math_font,  # type: ignore[arg-type]
        "F_SYM",
        symbol_font,  # type: ignore[arg-type]
    ) == ["\ue000(U+E000)"]

    runs = _segment_line_into_font_runs(
        sample,
        "F_JA",
        ja_font,  # type: ignore[arg-type]
        "F_MATH",
        math_font,  # type: ignore[arg-type]
        "F_SYM",
        symbol_font,  # type: ignore[arg-type]
    )
    assert [(tag, txt) for tag, _, txt in runs] == [
        ("F_JA", "推定"),
        ("F_SYM", "\u02c6"),
        ("F_MATH", "𝑥"),
        ("F_SYM", "\u02dc"),
        ("F_MATH", "𝑦"),
    ]


def test_width_measurement_and_line_wrapping_route_symbol_font() -> None:
    ja_font = _StubFont({ord("推")}, char_width_ratio=1.0)
    math_font = _StubFont({ord("𝑥")}, char_width_ratio=0.5)
    symbol_font = _StubFont({ord("\u02c6")}, char_width_ratio=0.75)

    line = "推\u02c6𝑥"
    runs, _, width, _, _ = _build_styled_line_plan(
        line_str=line,
        font_size_pt=10.0,
        ja_font_tag="F_JA",
        ja_font=ja_font,  # type: ignore[arg-type]
        math_font_tag="F_MATH",
        math_font=math_font,  # type: ignore[arg-type]
        symbol_font_tag="F_SYM",
        symbol_font=symbol_font,  # type: ignore[arg-type]
    )
    assert [(r[0], r[2]) for r in runs] == [("F_JA", "推"), ("F_SYM", "\u02c6"), ("F_MATH", "𝑥")]
    # 10.0 * (1.0 + 0.75 + 0.5) = 22.5
    assert width == pytest.approx(22.5)
    assert _measure_rendered_line_width(
        line,
        10.0,
        ja_font=ja_font,  # type: ignore[arg-type]
        math_font=math_font,  # type: ignore[arg-type]
        symbol_font=symbol_font,  # type: ignore[arg-type]
    ) == pytest.approx(22.5)

    # Without symbol_font, 'ˆ' falls back to ja_font width (1.0 -> total 25.0)
    assert _measure_rendered_line_width(
        line,
        10.0,
        ja_font=ja_font,  # type: ignore[arg-type]
        math_font=math_font,  # type: ignore[arg-type]
    ) == pytest.approx(25.0)

    wrapped = wrap_japanese_kinsoku(
        line,
        max_width_pt=23.0,
        font_size_pt=10.0,
        ja_font=ja_font,  # type: ignore[arg-type]
        math_font=math_font,  # type: ignore[arg-type]
        symbol_font=symbol_font,  # type: ignore[arg-type]
    )
    assert wrapped == [line]

    fitted_sz, fitted_lines, fits = fit_japanese_text_in_bbox(
        line,
        bbox=[0.0, 0.0, 23.0, 20.0],
        initial_font_size=10.0,
        min_font_size=8.0,
        ja_font=ja_font,  # type: ignore[arg-type]
        math_font=math_font,  # type: ignore[arg-type]
        symbol_font=symbol_font,  # type: ignore[arg-type]
    )
    assert fits is True
    assert fitted_sz == 10.0
    assert fitted_lines == [line]


def test_find_default_symbol_font_prefers_env_var_and_falls_back_to_candidates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom_font = tmp_path / "CustomSymbol.ttf"
    custom_font.write_bytes(b"dummy-font")
    search_font = tmp_path / "DejaVuSans.ttf"
    search_font.write_bytes(b"search-font")

    monkeypatch.setattr(config_mod, "_font_search_dirs", lambda: [tmp_path])

    # 1. Existing PAPERBRIDGE_SYMBOL_FONT_PATH takes priority over candidate search
    monkeypatch.setenv("PAPERBRIDGE_SYMBOL_FONT_PATH", str(custom_font))
    assert _find_default_symbol_font() == custom_font.resolve()
    assert AppConfig(runtime_dir=tmp_path / "rt1").font_symbol_path == custom_font.resolve()

    # 2. Missing or directory PAPERBRIDGE_SYMBOL_FONT_PATH falls back to _search_font candidates
    monkeypatch.setenv("PAPERBRIDGE_SYMBOL_FONT_PATH", str(tmp_path / "does_not_exist.ttf"))
    assert _find_default_symbol_font() == search_font
    monkeypatch.setenv("PAPERBRIDGE_SYMBOL_FONT_PATH", str(tmp_path))
    assert _find_default_symbol_font() == search_font

    # 3. Unset PAPERBRIDGE_SYMBOL_FONT_PATH searches candidates in priority order
    monkeypatch.delenv("PAPERBRIDGE_SYMBOL_FONT_PATH", raising=False)
    dejavu_serif = tmp_path / "DejaVuSerif.ttf"
    dejavu_serif.write_bytes(b"serif-font")
    assert _find_default_symbol_font() == dejavu_serif


def test_typeset_and_export_renders_hat_and_tilde_via_f_sym_on_linux_fonts(
    tmp_path: Path,
) -> None:
    cfg_probe = AppConfig(runtime_dir=tmp_path / "rt_probe")
    if not (cfg_probe.font_serif_path and cfg_probe.font_math_path and cfg_probe.font_symbol_path):
        pytest.skip("Requires system serif, math, and symbol fonts")

    ja_f = pymupdf.Font(fontfile=str(cfg_probe.font_serif_path))
    math_f = pymupdf.Font(fontfile=str(cfg_probe.font_math_path))
    sym_f = pymupdf.Font(fontfile=str(cfg_probe.font_symbol_path))
    if (
        ja_f.has_glyph(0x02C6) != 0
        or math_f.has_glyph(0x02C6) != 0
        or sym_f.has_glyph(0x02C6) == 0
        or sym_f.has_glyph(0x02DC) == 0
    ):
        pytest.skip("Requires environment where U+02C6/U+02DC are covered only by font_symbol_path")

    pdf_path = tmp_path / "hat_tilde.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=160)
    page.insert_text(pymupdf.Point(20, 50), "Original estimator x-hat and y-tilde.", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-sym",
        original_filename="hat_tilde.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    def _make_block() -> Block:
        return Block(
            id="doc-sym:page-0:block-1",
            page_index=0,
            reading_order=0,
            bbox=[20.0, 35.0, 380.0, 80.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Original estimator \u02c6𝑥 and \u02dc𝑦.",
            masked_source_text="Original estimator {v1} and {v2}.",
            protected_items=[
                ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="\u02c6𝑥"),
                ProtectedItem(placeholder="{v2}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="\u02dc𝑦"),
            ],
            translation_text="推定量 {v1} と {v2} を計算する。",
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )

    # With font_symbol_path enabled: block renders as TRANSLATED and embeds F_SYM
    blk_ok = _make_block()
    mono_ok = tmp_path / "mono_with_sym.pdf"
    adapter_ok = NativePreservingAdapter(config=cfg_probe)
    updated_ok, issues_ok = adapter_ok.typeset_and_export(
        document=doc_model,
        blocks=[blk_ok],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_ok,
        dual_output_path=None,
        job_id="job-sym-ok",
    )
    assert updated_ok[0].status == BlockStatus.TRANSLATED
    assert not issues_ok

    out_ok = pymupdf.open(str(mono_ok))
    page_font_names = {f[4] for f in out_ok.get_page_fonts(0) if len(f) >= 5}
    extracted = out_ok[0].get_text("text", clip=pymupdf.Rect(blk_ok.bbox))
    dict_spans = [
        sp
        for b in out_ok[0].get_text("dict", clip=pymupdf.Rect(blk_ok.bbox)).get("blocks", [])
        for ln in b.get("lines", [])
        for sp in ln.get("spans", [])
    ]
    out_ok.close()
    assert "F_SYM" in page_font_names
    assert "\u02c6" in extracted
    assert "\u02dc" in extracted
    assert "\x00" not in extracted
    assert dict_spans
    assert all("\x00" not in sp.get("text", "") for sp in dict_spans)

    hat_spans = [sp for sp in dict_spans if "\u02c6" in sp.get("text", "")]
    tilde_spans = [sp for sp in dict_spans if "\u02dc" in sp.get("text", "")]
    math_spans = [sp for sp in dict_spans if "𝑥" in sp.get("text", "") or "𝑦" in sp.get("text", "")]
    ja_spans = [sp for sp in dict_spans if "推定" in sp.get("text", "") or "計算" in sp.get("text", "")]
    assert hat_spans and tilde_spans and math_spans and ja_spans
    if "DejaVuSerif" in cfg_probe.font_symbol_path.name:
        assert all("DejaVuSerif" in sp.get("font", "") for sp in hat_spans + tilde_spans)
    if "NotoSansMath" in cfg_probe.font_math_path.name:
        assert all("NotoSansMath" in sp.get("font", "") for sp in math_spans)
    if "NotoSerifCJK" in cfg_probe.font_serif_path.name:
        assert all("NotoSerifCJK" in sp.get("font", "") for sp in ja_spans)

    # With font_symbol_path=None: falls back cleanly with UNRENDERABLE_GLYPH_FALLBACK (legacy behavior)
    cfg_no_sym = AppConfig(runtime_dir=tmp_path / "rt_nosym", font_symbol_path=None)
    blk_fb = _make_block()
    mono_fb = tmp_path / "mono_no_sym.pdf"
    adapter_fb = NativePreservingAdapter(config=cfg_no_sym)
    updated_fb, issues_fb = adapter_fb.typeset_and_export(
        document=doc_model,
        blocks=[blk_fb],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_fb,
        dual_output_path=None,
        job_id="job-sym-fb",
    )
    assert updated_fb[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert "UNRENDERABLE_GLYPH_FALLBACK" in updated_fb[0].warnings
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues_fb)


def test_typeset_and_export_smp_via_f_sym_roundtrip_on_save_and_reload(tmp_path: Path) -> None:
    cfg_probe = AppConfig(runtime_dir=tmp_path / "rt_probe")
    if not (cfg_probe.font_serif_path and cfg_probe.font_symbol_path):
        pytest.skip("Requires system serif and symbol fonts")
    ja_f = pymupdf.Font(fontfile=str(cfg_probe.font_serif_path))
    sym_f = pymupdf.Font(fontfile=str(cfg_probe.font_symbol_path))
    if ja_f.has_glyph(0x1D443) != 0 or sym_f.has_glyph(0x1D443) == 0:
        pytest.skip("Requires environment where U+1D443 is missing in ja_font and present in symbol_font")

    pdf_path = tmp_path / "smp_sym.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=160)
    page.insert_text(pymupdf.Point(20, 50), "Original matrix P.", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-smp-sym",
        original_filename="smp_sym.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )
    blk = Block(
        id="doc-smp-sym:page-0:block-1",
        page_index=0,
        reading_order=0,
        bbox=[20.0, 35.0, 380.0, 80.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Original matrix \U0001d443.",
        masked_source_text="Original matrix {v1}.",
        protected_items=[
            ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="\U0001d443"),
        ],
        translation_text="行列 {v1} の定義。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )

    cfg = AppConfig(
        runtime_dir=tmp_path / "rt_smp",
        font_math_path=None,
        font_symbol_path=cfg_probe.font_symbol_path,
    )
    mono_out = tmp_path / "mono_smp_sym.pdf"
    updated, issues = NativePreservingAdapter(config=cfg).typeset_and_export(
        document=doc_model,
        blocks=[blk],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-smp-sym",
    )
    assert updated[0].status == BlockStatus.TRANSLATED
    assert not issues

    reloaded = pymupdf.open(str(mono_out))
    page_fonts = {f[4] for f in reloaded.get_page_fonts(0) if len(f) >= 5}
    extracted = reloaded[0].get_text("text", clip=pymupdf.Rect(blk.bbox))
    reloaded.close()

    assert "F_SYM" in page_fonts
    assert "F_MATH" not in page_fonts
    assert "\U0001d443" in extracted
    assert "\x00" not in extracted
    assert "\ufffd" not in extracted


def test_f_sym_not_embedded_when_unused_or_duplicate_font_path(tmp_path: Path) -> None:
    cfg_probe = AppConfig(runtime_dir=tmp_path / "rt_probe")
    if not (cfg_probe.font_serif_path and cfg_probe.font_math_path and cfg_probe.font_symbol_path):
        pytest.skip("Requires system serif, math, and symbol fonts")

    sym_f = pymupdf.Font(fontfile=str(cfg_probe.font_symbol_path))
    ja_f = pymupdf.Font(fontfile=str(cfg_probe.font_serif_path))
    math_f = pymupdf.Font(fontfile=str(cfg_probe.font_math_path))
    if ja_f.has_glyph(0x02C6) != 0 or math_f.has_glyph(0x02C6) != 0 or sym_f.has_glyph(0x02C6) == 0:
        pytest.skip("Requires environment where U+02C6 is covered only by font_symbol_path")

    # 2-page PDF: page 0 uses only F_JA/F_MATH (no F_SYM run), page 1 uses F_SYM ('ˆ')
    pdf_path = tmp_path / "two_pages.pdf"
    doc = pymupdf.open()
    p0 = doc.new_page(width=420, height=160)
    p0.insert_text(pymupdf.Point(20, 50), "Page zero plain sentence.", fontsize=10.0)
    p1 = doc.new_page(width=420, height=160)
    p1.insert_text(pymupdf.Point(20, 50), "Page one hat estimator.", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()

    doc_model = Document(
        id="doc-2p",
        original_filename="two_pages.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=2,
    )
    blk_p0 = Block(
        id="doc-2p:page-0:block-1",
        page_index=0,
        reading_order=0,
        bbox=[20.0, 35.0, 380.0, 80.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Page zero plain sentence.",
        translation_text="0ページ目の通常文です。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )
    blk_p1 = Block(
        id="doc-2p:page-1:block-1",
        page_index=1,
        reading_order=0,
        bbox=[20.0, 35.0, 380.0, 80.0],
        kind=BlockKind.PARAGRAPH,
        source_text="Page one \u02c6𝑥.",
        masked_source_text="Page one {v1}.",
        protected_items=[
            ProtectedItem(placeholder="{v1}", kind=ProtectedItemKind.INLINE_FORMULA, original_text="\u02c6𝑥"),
        ],
        translation_text="推定量 {v1} を用いる。",
        status=BlockStatus.TRANSLATED,
        font_size_pt=10.0,
    )

    mono_out = tmp_path / "two_pages_mono.pdf"
    updated, issues = NativePreservingAdapter(config=cfg_probe).typeset_and_export(
        document=doc_model,
        blocks=[blk_p0, blk_p1],
        page_indices=[0, 1],
        job_config=TranslationJobConfig(),
        mono_output_path=mono_out,
        dual_output_path=None,
        job_id="job-2p",
    )
    assert all(b.status == BlockStatus.TRANSLATED for b in updated)
    assert not issues

    out_doc = pymupdf.open(str(mono_out))
    p0_fonts = {f[4] for f in out_doc.get_page_fonts(0) if len(f) >= 5}
    p1_fonts = {f[4] for f in out_doc.get_page_fonts(1) if len(f) >= 5}
    out_doc.close()

    assert "F_JA" in p0_fonts
    assert "F_SYM" not in p0_fonts
    assert "F_SYM" in p1_fonts

    # (a) Duplicate font_symbol_path == font_math_path disables F_SYM completely
    cfg_dup = AppConfig(
        runtime_dir=tmp_path / "rt_dup",
        font_math_path=cfg_probe.font_symbol_path,
        font_symbol_path=cfg_probe.font_symbol_path,
    )
    dup_out = tmp_path / "dup_mono.pdf"
    blk_dup = blk_p1.model_copy(deep=True)
    blk_dup.page_index = 0
    doc_1p = Document(
        id="doc-1p",
        original_filename="two_pages.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=2,
    )
    updated_dup, _ = NativePreservingAdapter(config=cfg_dup).typeset_and_export(
        document=doc_1p,
        blocks=[blk_dup],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=dup_out,
        dual_output_path=None,
        job_id="job-dup",
    )
    assert updated_dup[0].status == BlockStatus.TRANSLATED
    dup_doc = pymupdf.open(str(dup_out))
    dup_fonts = {f[4] for f in dup_doc.get_page_fonts(0) if len(f) >= 5}
    dup_doc.close()
    assert "F_MATH" in dup_fonts
    assert "F_SYM" not in dup_fonts

    # Duplicate font_symbol_path == font_serif_path also disables F_SYM
    cfg_dup_ja = AppConfig(
        runtime_dir=tmp_path / "rt_dup_ja",
        font_serif_path=cfg_probe.font_serif_path,
        font_math_path=cfg_probe.font_math_path,
        font_symbol_path=cfg_probe.font_serif_path,
    )
    blk_dup_ja = blk_p1.model_copy(deep=True)
    blk_dup_ja.page_index = 0
    updated_dup_ja, issues_dup_ja = NativePreservingAdapter(config=cfg_dup_ja).typeset_and_export(
        document=doc_1p,
        blocks=[blk_dup_ja],
        page_indices=[0],
        job_config=TranslationJobConfig(),
        mono_output_path=tmp_path / "dup_ja_mono.pdf",
        dual_output_path=None,
        job_id="job-dup-ja",
    )
    assert updated_dup_ja[0].status == BlockStatus.FALLBACK_ORIGINAL
    assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues_dup_ja)


def test_disallowed_chars_trigger_fallback_even_with_dejavu_symbol_font(tmp_path: Path) -> None:
    cfg_probe = AppConfig(runtime_dir=tmp_path / "rt_probe")
    if not (cfg_probe.font_serif_path and cfg_probe.font_symbol_path):
        pytest.skip("Requires system serif and symbol fonts")

    pdf_path = tmp_path / "disallowed.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=160)
    page.insert_text(pymupdf.Point(20, 50), "Original sentence.", fontsize=10.0)
    doc.save(str(pdf_path))
    doc.close()
    doc_model = Document(
        id="doc-disallowed",
        original_filename="disallowed.pdf",
        safe_storage_path=str(pdf_path),
        sha256_hash=compute_sha256(pdf_path),
        file_size_bytes=pdf_path.stat().st_size,
        page_count=1,
    )

    for label, bad_text in [
        ("fffd", "破損文字 \ufffd を含む。"),
        # Cf (e.g. U+200B) is only rejected via the symbol tier (unit-tested
        # above); a JA font with a real glyph for it (Windows YuGoth) renders
        # it as before, so it is not a fallback case here.
        ("pua", "外字 \ue000 を含む。"),
        ("vs", "異体字 A\ufe05 を含む。"),
    ]:
        blk = Block(
            id=f"doc-disallowed:page-0:{label}",
            page_index=0,
            reading_order=0,
            bbox=[20.0, 35.0, 380.0, 80.0],
            kind=BlockKind.PARAGRAPH,
            source_text="Original sentence.",
            translation_text=bad_text,
            status=BlockStatus.TRANSLATED,
            font_size_pt=10.0,
        )
        out_pdf = tmp_path / f"disallowed_{label}.pdf"
        updated, issues = NativePreservingAdapter(config=cfg_probe).typeset_and_export(
            document=doc_model,
            blocks=[blk],
            page_indices=[0],
            job_config=TranslationJobConfig(),
            mono_output_path=out_pdf,
            dual_output_path=None,
            job_id=f"job-{label}",
        )
        assert updated[0].status == BlockStatus.FALLBACK_ORIGINAL, label
        assert "UNRENDERABLE_GLYPH_FALLBACK" in updated[0].warnings, label
        assert any(iss.code == "UNRENDERABLE_GLYPH_FALLBACK" for iss in issues), label


def test_wrap_keeps_tilde_math_token_intact_and_cli_font_check_includes_symbol(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json
    import scripts.paperbridge_cli as cli

    ja_font = _StubFont({ord("推"), ord("定")}, char_width_ratio=1.0)
    math_font = _StubFont({ord("𝑦")}, char_width_ratio=0.5)
    symbol_font = _StubFont({ord("\u02dc")}, char_width_ratio=0.5)

    # '推定' = 20pt, '\u02dc' = 5pt, '𝑦' = 5pt -> max_width_pt=27pt (threshold 26pt):
    # if '\u02dc' were split from '𝑦', '推定\u02dc' (25pt) would stay on line 1;
    # with '\u02dc' in base_token_pattern, '\u02dc𝑦' stays intact and wraps together to line 2.
    wrapped = wrap_japanese_kinsoku(
        "推定\u02dc𝑦",
        max_width_pt=27.0,
        font_size_pt=10.0,
        ja_font=ja_font,  # type: ignore[arg-type]
        math_font=math_font,  # type: ignore[arg-type]
        symbol_font=symbol_font,  # type: ignore[arg-type]
    )
    assert wrapped == ["推定", "\u02dc𝑦"]

    custom_sym = tmp_path / "SymTest.ttf"
    custom_sym.write_bytes(b"sym")
    monkeypatch.setenv("PAPERBRIDGE_SYMBOL_FONT_PATH", str(custom_sym))
    rc = cli.main(["font-check"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert "symbol" in payload
    assert payload["symbol"] == str(custom_sym.resolve())
