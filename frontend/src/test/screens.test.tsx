import { describe, expect, it, vi } from "vitest";
import { createEvent, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { Screen1HomePreflight } from "../components/Screen1HomePreflight";
import { Screen2ProtectionEditor } from "../components/Screen2ProtectionEditor";
import { Screen3ProgressReview } from "../components/Screen3ProgressReview";
import { Screen4GlossaryDiagnostics } from "../components/Screen4GlossaryDiagnostics";
import type {
  Block,
  BlockSplitPreviewResult,
  BlockSplitSpec,
  Document,
  ExportArtifact,
  Glossary,
  Job,
  ProtectionRegion,
  SystemDiagnostics,
  TranslationJobConfig,
  ValidationIssue,
} from "../types/api";

const SAMPLE_DOC: Document = {
  id: "doc-abc123456789",
  original_filename: "attention_math.pdf",
  safe_storage_path: "C:/runtime/uploads/doc-abc123456789.pdf",
  sha256_hash: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  file_size_bytes: 128000,
  page_count: 2,
  is_encrypted: false,
  is_corrupted: false,
  is_scanned_pdf: false,
  extractable_Sync_status: "ok",
  unsupported_reason: null,
  protection_revision: 1,
  edit_revision: 1,
  pages: [
    {
      document_id: "doc-abc123456789",
      page_index: 0,
      width_pt: 595,
      height_pt: 842,
      rotation_deg: 0,
      media_box: [0, 0, 595, 842],
      crop_box: [0, 0, 595, 842],
      has_extractable_text: true,
      is_scanned_like: false,
      cid_ratio: 0.0,
      column_count: 2,
    },
    {
      document_id: "doc-abc123456789",
      page_index: 1,
      width_pt: 595,
      height_pt: 842,
      rotation_deg: 90,
      media_box: [0, 0, 595, 842],
      crop_box: [0, 0, 595, 842],
      has_extractable_text: true,
      is_scanned_like: false,
      cid_ratio: 0.01,
      column_count: 2,
    },
  ],
  created_at: "2026-11-06T12:00:00Z",
};

const DEFAULT_CFG: TranslationJobConfig = {
  page_range_spec: null,
  source_lang: "en",
  target_lang: "ja",
  form: "plain",
  model_name: "plamo-3-translate-2b-Q4_K_M",
  quantization: "Q4_K_M",
  context_length: 8192,
  translate_captions: true,
  translate_tables: false,
  translate_references: false,
  translate_figures: false,
  min_font_size_pt: 8.0,
  glossary_id: null,
  output_mono_pdf: true,
  output_dual_pdf: true,
  only_roundtrip_preservation: false,
  pause_for_review: false,
  use_mock_translator: false,
};

const SAMPLE_BLOCKS: Block[] = [
  {
    id: "doc-abc123456789:page-1:block-1",
    page_index: 0,
    bbox: [60, 80, 530, 140],
    kind: "paragraph",
    reading_order: 0,
    column_index: 1,
    source_text: "Given E(x) = α in 100 steps [1, 2].",
    masked_source_text: "Given {v1} in 100 steps [1, 2].",
    protected_items: [
      {
        placeholder: "{v1}",
        kind: "inline_formula",
        original_text: "E(x) = α",
        bbox: null,
        font_name: null,
      },
    ],
    translation_text: "100ステップにおいて {v1} が与えられたとする [1, 2]。",
    manual_translation_text: null,
    status: "translated",
    warnings: [],
    font_size_pt: 10.0,
    fitted_font_size_pt: 9.5,
    is_uncertain_region: false,
    protection_source: "none",
    edit_revision: 0,
    manual_validation_errors: [],
    manual_validation_warnings: [],
    semantic_category: "body",
    protection_reason: "",
    protection_rule_id: "",
    protection_confidence: "high",
    user_protection_override: null,
    translation_provenance: "none",
  },
  {
    id: "doc-abc123456789:page-2:block-1",
    page_index: 1,
    bbox: [70, 100, 500, 160],
    kind: "isolated_formula",
    reading_order: 0,
    column_index: 0,
    source_text: "L(θ) = ∑_i (y_i - f(x_i; θ))^2 (1)",
    masked_source_text: "L(θ) = ∑_i (y_i - f(x_i; θ))^2 (1)",
    protected_items: [],
    translation_text: null,
    manual_translation_text: null,
    status: "protected_skip",
    warnings: [],
    font_size_pt: 10.0,
    fitted_font_size_pt: null,
    is_uncertain_region: false,
    protection_source: "auto",
    edit_revision: 0,
    manual_validation_errors: [],
    manual_validation_warnings: [],
    semantic_category: "body",
    protection_reason: "",
    protection_rule_id: "",
    protection_confidence: "high",
    user_protection_override: null,
    translation_provenance: "none",
  },
];

describe("Screen 1: Home, Preflight & Job Configuration (Section 5)", () => {
  it("displays preflight details, enforces real-by-default inference, and validates page range", () => {
    let currentCfg = { ...DEFAULT_CFG };
    const onUpdate = vi.fn((next: TranslationJobConfig) => {
      currentCfg = next;
    });

    const { rerender } = render(
      <Screen1HomePreflight
        currentDocument={SAMPLE_DOC}
        jobConfig={currentCfg}
        glossaries={[]}
        isUploading={false}
        uploadError={null}
        isStartingJob={false}
        jobStartError={null}
        onUploadFile={vi.fn()}
        onUpdateJobConfig={onUpdate}
        onOpenProtectionScreen={vi.fn()}
        onStartTranslationJob={vi.fn()}
      />
    );

    expect(screen.getByTestId("doc-page-count")).toHaveTextContent("2 ページ");
    expect(screen.getByTestId("doc-sha256")).toHaveTextContent(SAMPLE_DOC.sha256_hash);
    expect(screen.getByTestId("style-form-select")).toHaveValue("plain");
    expect(screen.getByTestId("inference-mode-select")).toHaveValue("real");
    expect(screen.getByTestId("real-inference-prerequisite-note")).toHaveTextContent(
      "別ターミナルで推論サーバ"
    );

    const notice = screen.getByTestId("plamo-model-notice-screen1");
    expect(notice).toHaveTextContent("Built with PLaMo");
    expect(notice).toHaveTextContent("PLaMo 3 Translate");
    expect(notice).toHaveTextContent("Preferred Networks（PFN）の公式製品ではありません");
    expect(notice).toHaveTextContent("AGPL-3.0-only");
    expect(notice).toHaveTextContent("同梱せず別途取得");
    expect(notice).toHaveTextContent("契約条件を確認・遵守");
    expect(notice).toHaveTextContent("2026年11月9日改定ライセンスに関してPFNから受領した回答に基づく");
    expect(notice).toHaveTextContent("書籍・論文などの独立した長文公表物に関する場合を除き");
    expect(notice).toHaveTextContent(
      "ただし書籍・論文などの独立した長文公表物の全部または実質的部分として公表する場合は、PLaMoを翻訳に利用した旨をPDF内に含めて明示する必要があります"
    );
    expect(notice).toHaveTextContent("PDF末尾の説明ページでも対応可能");
    expect(notice).toHaveTextContent("説明ページを自動追加しません");
    expect(notice).toHaveTextContent("原著作物の翻訳・配布・公表の許諾まで与えるものではありません");
    expect(screen.getByTestId("screen1-link-plamo-model")).toHaveAttribute(
      "href",
      "https://huggingface.co/pfnet/plamo-3-translate-0.8b-GGUF"
    );
    expect(screen.getByTestId("screen1-link-plamo-license-ja")).toHaveAttribute(
      "href",
      "https://plamo.preferredai.jp/info/plamo-community-license-ja"
    );
    expect(screen.getByTestId("screen1-link-plamo-license-en")).toHaveAttribute(
      "href",
      "https://plamo.preferredai.jp/info/plamo-community-license-en"
    );

    // Switch to custom range and enter reverse range "2-1" -> error shown & start button soft-gated (aria-disabled)
    fireEvent.click(screen.getByTestId("range-mode-custom"));
    const rangeInput = screen.getByTestId("page-range-input");
    fireEvent.change(rangeInput, { target: { value: "2-1" } });
    expect(screen.getByTestId("page-range-error")).toHaveTextContent("逆順のページ範囲");
    expect(screen.getByTestId("start-job-btn")).toHaveAttribute("aria-disabled", "true");

    // Reject scanned PDF without silent OCR
    const scannedDoc: Document = {
      ...SAMPLE_DOC,
      is_scanned_pdf: true,
      extractable_Sync_status: "unsupported_scanned",
      unsupported_reason: "スキャンPDFは非対応です（無断OCRは実行しません）。",
    };
    rerender(
      <Screen1HomePreflight
        currentDocument={scannedDoc}
        jobConfig={DEFAULT_CFG}
        glossaries={[]}
        isUploading={false}
        uploadError={null}
        isStartingJob={false}
        jobStartError={null}
        onUploadFile={vi.fn()}
        onUpdateJobConfig={onUpdate}
        onOpenProtectionScreen={vi.fn()}
        onStartTranslationJob={vi.fn()}
      />
    );
    expect(screen.getByTestId("unsupported-pdf-alert")).toHaveTextContent("無断OCR");
    expect(screen.getByTestId("start-job-btn")).toHaveAttribute("aria-disabled", "true");
  });
});

describe("Screen 2: PDF Viewer & SVG Protection Editor (Section 6)", () => {
  it("renders legend with icons/patterns, supports drag creation, and rejects tiny accidental clicks", async () => {
    const onAddRegion = vi.fn().mockResolvedValue(undefined);
    const onDeleteRegion = vi.fn().mockResolvedValue(undefined);
    const regions: ProtectionRegion[] = [
      {
        id: "reg-001",
        document_id: SAMPLE_DOC.id,
        page_index: 0,
        bbox: [50, 50, 200, 120],
        mode: "do_not_translate",
        source: "manual",
        note: "定理の可換図",
        created_at: "2026-11-06T12:00:00Z",
      },
    ];

    render(
      <Screen2ProtectionEditor
        document={SAMPLE_DOC}
        pdfBytes={null}
        blocks={SAMPLE_BLOCKS}
        protectionRegions={regions}
        isParsing={false}
        saveStatus="saved"
        saveMessage={null}
        onReparseBlocks={vi.fn()}
        onAddProtectionRegion={onAddRegion}
        onDeleteProtectionRegion={onDeleteRegion}
        onProceedToStartJob={vi.fn()}
      />
    );

    expect(screen.getByTestId("page-indicator")).toHaveTextContent("ページ 1 / 2");
    expect(screen.getByTestId("block-legend")).toHaveTextContent("[∑]");
    expect(screen.getByTestId("block-legend")).toHaveTextContent("[🔒手動]");

    const svg = screen.getByTestId("pdf-svg-overlay");
    vi.spyOn(svg, "getBoundingClientRect").mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      right: 595,
      bottom: 842,
      width: 595,
      height: 842,
      toJSON: () => ({}),
    });

    // 1. Tiny click (< 8px) -> skipped with notice
    fireEvent.mouseDown(svg, { clientX: 100, clientY: 100 });
    fireEvent.mouseUp(svg, { clientX: 103, clientY: 102 });
    expect(onAddRegion).not.toHaveBeenCalled();
    expect(screen.getByTestId("screen2-notice-banner")).toHaveTextContent("極小");

    // 2. Valid reverse drag (bottom-right 300,260 -> top-left 100,120) -> normalized & added
    fireEvent.mouseDown(svg, { clientX: 300, clientY: 260 });
    fireEvent.mouseMove(svg, { clientX: 100, clientY: 120 });
    fireEvent.mouseUp(svg, { clientX: 100, clientY: 120 });

    await waitFor(() => {
      expect(onAddRegion).toHaveBeenCalledWith({
        page_index: 0,
        bbox: [100, 120, 300, 260],
        mode: "do_not_translate",
        note: null,
      });
    });

    // 3. Delete existing region
    fireEvent.click(screen.getByTestId("delete-region-reg-001"));
    expect(onDeleteRegion).toHaveBeenCalledWith("reg-001");
  });

  it("supports drag-to-split preview/confirm under zoom and rotation, rejection guidance, split list delete, and immutable split formula badge", async () => {
    const splitChildBlocks: Block[] = [
      {
        ...SAMPLE_BLOCKS[0],
        id: "doc-abc123456789:page-1:block-0:f",
        split_spec_id: "split-001",
        split_role: "formula",
        kind: "isolated_formula",
        status: "protected_skip",
        protection_source: "manual",
        protection_reason: "選択範囲分割：数式原文保護",
        source_text: "Falling width = mean(a_{t0-10,t0-1}) (6)",
        bbox: [70, 200, 340, 220],
      },
      {
        ...SAMPLE_BLOCKS[0],
        id: "doc-abc123456789:page-1:block-0:b",
        reading_order: 1,
        split_spec_id: "split-001",
        split_role: "bottom",
        status: "pending",
        translation_text: null,
        needs_retranslation: true,
        source_text: "A point is identified as the falling point.",
        bbox: [70, 222, 420, 250],
      },
    ];
    const savedSplits: BlockSplitSpec[] = [
      {
        id: "split-001",
        document_id: SAMPLE_DOC.id,
        page_index: 0,
        requested_bbox: [68, 198, 345, 222],
        snapped_bbox: [70, 200, 340, 220],
        operation_mode: "split_and_protect_formula",
        parent_block_id: "doc-abc123456789:page-1:block-0",
        parent_bbox: [70, 180, 420, 250],
        parent_source_hash: "a".repeat(64),
        parent_source_preview: "Falling width ...",
        include_equation_number: true,
        applied_status: "applied",
        status_reason: null,
        note: "Eq.(6)",
        created_at: "2026-11-15T00:00:00Z",
      },
      {
        id: "split-pending",
        document_id: SAMPLE_DOC.id,
        page_index: 0,
        requested_bbox: [70, 400, 250, 420],
        snapped_bbox: [70, 400, 250, 420],
        operation_mode: "split_and_protect_formula",
        parent_block_id: "doc-abc123456789:page-1:block-9",
        parent_bbox: [70, 390, 280, 440],
        parent_source_hash: "b".repeat(64),
        parent_source_preview: "Missing parent formula ...",
        include_equation_number: true,
        applied_status: "pending_ambiguous",
        status_reason: "親ブロック候補が複数一致したため適用保留",
        note: null,
        created_at: "2026-11-15T00:01:00Z",
      },
    ];

    const rejectedPreview: BlockSplitPreviewResult = {
      valid: false,
      document_id: SAMPLE_DOC.id,
      page_index: 0,
      protection_revision: 1,
      parse_revision: 0,
      requested_bbox: [10, 10, 60, 40],
      snapped_bbox: null,
      equation_number_candidate_bbox: null,
      equation_number_text: null,
      equation_number_auto_included: false,
      parent_block_id: null,
      parent_bbox: null,
      parent_source_hash: null,
      parent_signature: null,
      parts: [],
      rejection_code: "EMPTY_SELECTION",
      rejection_reason: "選択範囲にテキストが含まれていません。",
      retry_guidance: "数式文字全体が入るようにドラッグし直してください。",
      warnings: [],
      will_invalidate_manual_edits: false,
      affected_manual_block_ids: [],
      has_active_job: false,
    };

    const validPreview: BlockSplitPreviewResult = {
      valid: true,
      document_id: SAMPLE_DOC.id,
      page_index: 0,
      protection_revision: 1,
      parse_revision: 2,
      requested_bbox: [100, 200, 300, 240],
      snapped_bbox: [102, 202, 298, 238],
      equation_number_candidate_bbox: [275, 204, 298, 222],
      equation_number_text: "(6)",
      equation_number_auto_included: true,
      parent_block_id: "doc-abc123456789:page-1:block-0",
      parent_bbox: [100, 170, 400, 280],
      parent_source_hash: "c".repeat(64),
      parent_signature: "sig-xyz-123",
      parts: [
        {
          role: "top",
          kind: "paragraph",
          will_protect: false,
          bbox: [100, 170, 400, 198],
          source_text: "Top intro sentence.",
          label_ja: "上の本文（翻訳対象）",
        },
        {
          role: "formula",
          kind: "isolated_formula",
          will_protect: true,
          bbox: [102, 202, 298, 238],
          source_text: "Falling width = mean(...) (6)",
          label_ja: "選択数式（原文保護）",
        },
        {
          role: "bottom",
          kind: "paragraph",
          will_protect: false,
          bbox: [100, 242, 400, 280],
          source_text: "A point is identified as the falling point.",
          label_ja: "下の本文（翻訳対象）",
        },
      ],
      rejection_code: null,
      rejection_reason: null,
      retry_guidance: null,
      warnings: ["式番号 (6) を自動検出しました。"],
      will_invalidate_manual_edits: true,
      affected_manual_block_ids: ["doc-abc123456789:page-1:block-0"],
      has_active_job: false,
    };

    const onAddRegion = vi.fn().mockResolvedValue(undefined);
    const onPreviewSplit = vi
      .fn()
      .mockResolvedValueOnce(rejectedPreview)
      .mockResolvedValue(validPreview);
    const onCreateSplit = vi.fn().mockResolvedValue(undefined);
    const onDeleteSplit = vi.fn().mockResolvedValue(undefined);
    const onSetOverride = vi.fn().mockResolvedValue(undefined);

    render(
      <Screen2ProtectionEditor
        document={{ ...SAMPLE_DOC, parse_revision: 2 }}
        pdfBytes={null}
        blocks={splitChildBlocks}
        protectionRegions={[]}
        blockSplits={savedSplits}
        isParsing={false}
        saveStatus="saved"
        saveMessage={null}
        onReparseBlocks={vi.fn()}
        onAddProtectionRegion={onAddRegion}
        onDeleteProtectionRegion={vi.fn()}
        onPreviewBlockSplit={onPreviewSplit}
        onCreateBlockSplit={onCreateSplit}
        onDeleteBlockSplit={onDeleteSplit}
        onProceedToStartJob={vi.fn()}
        onSetBlockOverride={onSetOverride}
      />
    );

    // 1. Split formula child hides generic translate toggle & shows immutable guidance
    expect(
      screen.queryByTestId("override-translate-doc-abc123456789:page-1:block-0:f")
    ).toBeNull();
    expect(
      screen.getByTestId("split-formula-immutable-note-doc-abc123456789:page-1:block-0:f")
    ).toHaveTextContent("「分割指定」を削除");
    expect(
      screen.getByTestId("block-needs-retranslation-doc-abc123456789:page-1:block-0:b")
    ).toHaveTextContent("要再翻訳");

    // Pending split status, job-start block & opt-in confirmation are visible; delete button works
    expect(screen.getByTestId("split-status-split-pending")).toHaveTextContent("適用保留（曖昧）");
    expect(screen.getByTestId("split-status-reason-split-pending")).toHaveTextContent(
      "親ブロック候補が複数一致"
    );
    expect(screen.getByTestId("pending-splits-job-warning")).toBeInTheDocument();
    expect(screen.getByTestId("screen2-start-job-btn")).toBeDisabled();
    fireEvent.click(screen.getByTestId("allow-pending-splits-checkbox"));
    expect(screen.getByTestId("screen2-start-job-btn")).not.toBeDisabled();
    fireEvent.click(screen.getByTestId("delete-split-split-pending"));
    expect(onDeleteSplit).toHaveBeenCalledWith("split-pending");

    // 2. Switch to drag-to-split tool mode, zoom=1.5 & userRotation=90 -> triggers preview (not AddRegion)
    fireEvent.click(screen.getByTestId("drag-tool-split-btn"));
    fireEvent.change(screen.getByTestId("zoom-select"), { target: { value: "1.5" } });
    fireEvent.change(screen.getByTestId("rotation-select"), { target: { value: "90" } });

    const svg = screen.getByTestId("pdf-svg-overlay");
    // At scale=1.5 & userRotation=90 on 595x842 page -> cssWidth=842*1.5=1263, cssHeight=595*1.5=892.5
    vi.spyOn(svg, "getBoundingClientRect").mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      right: 1263,
      bottom: 892.5,
      width: 1263,
      height: 892.5,
      toJSON: () => ({}),
    });

    // Drag 1 -> rejected preview shown cleanly
    fireEvent.mouseDown(svg, { clientX: 150, clientY: 150 });
    fireEvent.mouseUp(svg, { clientX: 210, clientY: 210 });
    await waitFor(() => {
      expect(onPreviewSplit).toHaveBeenCalledTimes(1);
    });
    expect(onAddRegion).not.toHaveBeenCalled();
    // Verify 90-degree rotated viewport -> backend pdf coord transform was non-trivial & in bounds
    const call1Args = onPreviewSplit.mock.calls[0][0];
    expect(call1Args.requested_bbox[0]).toBeGreaterThanOrEqual(0);
    expect(call1Args.requested_bbox[2]).toBeLessThanOrEqual(595);
    expect(call1Args.requested_bbox[3]).toBeLessThanOrEqual(842);
    expect(screen.getByTestId("split-rejection-box")).toHaveTextContent("EMPTY_SELECTION");
    expect(screen.getByTestId("split-rejection-box")).toHaveTextContent("対処方法");
    expect(screen.getByTestId("svg-split-preview-rejected")).toBeInTheDocument();

    // Drag 2 -> valid 3-way preview + SVG overlays + manual-edit warning + eqnum toggle + confirm
    fireEvent.mouseDown(svg, { clientX: 300, clientY: 200 });
    fireEvent.mouseUp(svg, { clientX: 500, clientY: 320 });
    await waitFor(() => {
      expect(screen.getByTestId("split-preview-valid-box")).toBeInTheDocument();
    });
    expect(screen.getByTestId("split-manual-warning")).toHaveTextContent("無効化");
    expect(screen.getByTestId("svg-split-part-top")).toBeInTheDocument();
    expect(screen.getByTestId("svg-split-part-formula")).toBeInTheDocument();
    expect(screen.getByTestId("svg-split-part-bottom")).toBeInTheDocument();
    expect(screen.getByTestId("svg-split-preview-snapped")).toBeInTheDocument();
    expect(screen.getByTestId("svg-split-preview-eqnum")).toBeInTheDocument();

    // Toggle eqnum checkbox off -> re-fetches preview with include_equation_number=false
    fireEvent.click(screen.getByTestId("split-include-eqnum-checkbox"));
    await waitFor(() => {
      expect(onPreviewSplit).toHaveBeenCalledTimes(3);
    });
    expect(onPreviewSplit.mock.calls[2][0].include_equation_number).toBe(false);

    // Confirm split -> sends expected revisions + parent signature
    fireEvent.change(screen.getByTestId("split-note-input"), { target: { value: "Eq.(6) 分離" } });
    fireEvent.click(screen.getByTestId("confirm-split-btn"));
    await waitFor(() => {
      expect(onCreateSplit).toHaveBeenCalledWith({
        page_index: 0,
        requested_bbox: [100, 200, 300, 240],
        include_equation_number: false,
        note: "Eq.(6) 分離",
        expected_protection_revision: 1,
        expected_parse_revision: 2,
        expected_parent_signature: "sig-xyz-123",
      });
    });
  });

  it("distinguishes fallback_original warnings and translate_as_body manual overrides from locked manual protection in Screen 2", () => {
    const edgeBlocks: Block[] = [
      {
        ...SAMPLE_BLOCKS[0],
        id: "doc-abc123456789:page-1:block-fallback",
        status: "fallback_original",
        protection_source: "none",
        warnings: ["AMBIGUOUS_INLINE_MATH_FALLBACK"],
        source_text: "Window starts at initial frame with a_t.",
      },
      {
        ...SAMPLE_BLOCKS[0],
        id: "doc-abc123456789:page-1:block-translate-body",
        reading_order: 1,
        status: "pending",
        protection_source: "manual",
        protection_reason: "手動領域：翻訳対象",
        source_text: "Falling width = mean(a) (6) A point is identified.",
      },
      {
        ...SAMPLE_BLOCKS[0],
        id: "doc-abc123456789:page-1:block-manual-locked",
        reading_order: 2,
        status: "protected_skip",
        protection_source: "manual",
        protection_reason: "手動領域：非翻訳対象",
        source_text: "Protected manual formula block.",
      },
    ];

    render(
      <Screen2ProtectionEditor
        document={SAMPLE_DOC}
        pdfBytes={null}
        blocks={edgeBlocks}
        protectionRegions={[]}
        isParsing={false}
        saveStatus="saved"
        saveMessage={null}
        onReparseBlocks={vi.fn()}
        onAddProtectionRegion={vi.fn()}
        onDeleteProtectionRegion={vi.fn()}
        onProceedToStartJob={vi.fn()}
      />
    );

    // Fallback block must surface fallback warning and never show plain "翻訳対象" or red error badge
    const fbBadge = screen.getByTestId(
      "block-status-badge-doc-abc123456789:page-1:block-fallback"
    );
    expect(fbBadge).toHaveClass("badge-warning");
    expect(fbBadge).not.toHaveClass("badge-error");
    expect(fbBadge).toHaveTextContent("原文のまま");
    expect(fbBadge).toHaveTextContent("AMBIGUOUS_INLINE_MATH_FALLBACK");

    // translate_as_body block (protection_source="manual", status="pending") must NOT display 🔒手動保護 / 🔒Manual
    const transBodyBadge = screen.getByTestId(
      "block-status-badge-doc-abc123456789:page-1:block-translate-body"
    );
    expect(transBodyBadge).not.toHaveTextContent("🔒手動保護");
    expect(transBodyBadge).toHaveTextContent("翻訳対象");

    // Genuine manual protected block still displays 🔒手動保護
    const lockedBadge = screen.getByTestId(
      "block-status-badge-doc-abc123456789:page-1:block-manual-locked"
    );
    expect(lockedBadge).toHaveTextContent("🔒手動保護");

    // SVG badges agree accurately
    const svg = screen.getByTestId("pdf-svg-overlay");
    expect(svg).toHaveTextContent("⚠Fallback");
    expect(svg).toHaveTextContent("翻訳(手動)");
    expect(svg).toHaveTextContent("🔒Manual");
  });
});

describe("Screen 3: 13-Stage Progress, Cancel Distinction, Manual Edit & Retypeset (Section 7)", () => {
  const sampleJob: Job = {
    id: "job-xyz987654321",
    document_id: SAMPLE_DOC.id,
    state: "translating",
    current_stage: "Stage 8: PLaMo PFML3 段落翻訳中",
    config: DEFAULT_CFG,
    total_pages: 2,
    processed_pages: 1,
    total_blocks: 2,
    processed_blocks: 1,
    retry_count: 0,
    warning_count: 1,
    error_message: null,
    original_sha256: SAMPLE_DOC.sha256_hash,
    original_hash_verified: true,
    is_mock_run: false,
    cancel_requested: true,
    glossary_version_used: null,
    retypeset_revision: 0,
    based_on_edit_revision: 0,
    based_on_protection_revision: 1,
    applied_block_revisions: {},
    execution_provenance: {},
    created_at: "2026-11-06T12:00:00Z",
    updated_at: "2026-11-06T12:01:00Z",
    completed_at: null,
  };

  const sampleIssues: ValidationIssue[] = [
    {
      id: "iss-page2",
      job_id: sampleJob.id,
      document_id: SAMPLE_DOC.id,
      page_index: 1,
      block_id: "doc-abc123456789:page-2:block-1",
      bbox: [70, 100, 500, 160],
      code: "TYPESETTING_OVERFLOW_FALLBACK",
      severity: "warning",
      message: "最小フォントサイズ超過のため原文保持",
      details: {},
      fallback_applied: true,
      created_at: "2026-11-06T12:01:00Z",
    },
  ];

  const sampleArtifacts: ExportArtifact[] = [
    {
      id: "art-mono",
      job_id: sampleJob.id,
      document_id: SAMPLE_DOC.id,
      artifact_type: "mono_ja_pdf",
      file_path: "C:/runtime/outputs/doc.ja.pdf",
      sha256_hash: "11223344556677889900aabbccddeeff11223344556677889900aabbccddeeff",
      file_size_bytes: 135000,
      is_finalized: true,
      is_mock_translation: false,
      created_at: "2026-11-06T12:01:00Z",
    },
  ];

  it("distinguishes cancel_requested vs canceled, validates manual edits live, warns on unsaved switch, and triggers zero-LLM retypeset", async () => {
    const onSaveManual = vi.fn().mockImplementation(async (_id, txt) => ({
      ...SAMPLE_BLOCKS[0],
      manual_translation_text: txt,
      status: "manually_edited",
      edit_revision: 1,
    }));
    const onRetypeset = vi.fn().mockResolvedValue(undefined);

    const { rerender } = render(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={sampleJob}
        blocks={SAMPLE_BLOCKS}
        issues={sampleIssues}
        artifacts={sampleArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={onSaveManual}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={onRetypeset}
        onDownloadArtifact={vi.fn()}
      />
    );

    // 1. Verify "停止要求中" badge is shown while translating with cancel_requested=true
    expect(screen.getByTestId("cancel-requested-badge")).toHaveTextContent("停止要求中");

    // 2. Transition job to "canceled" -> verify "停止完了" badge and Resume button appear
    rerender(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{ ...sampleJob, state: "canceled" }}
        blocks={SAMPLE_BLOCKS}
        issues={sampleIssues}
        artifacts={sampleArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={onSaveManual}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={onRetypeset}
        onDownloadArtifact={vi.fn()}
      />
    );
    expect(screen.getByTestId("cancel-completed-badge")).toHaveTextContent("停止完了");
    expect(screen.getByTestId("resume-job-btn")).toBeInTheDocument();

    // 3. Edit manual translation removing {v1} -> live pre-save error shown, while model translation remains untouched
    const textarea = screen.getByTestId("manual-translation-textarea");
    fireEvent.change(textarea, {
      target: { value: "プレースホルダを消した未保存の手動訳文" },
    });
    expect(screen.getByTestId("inspector-model-translation")).toHaveTextContent(
      "100ステップにおいて {v1} が与えられたとする [1, 2]。"
    );
    const validationErrors = screen.getByTestId("manual-validation-errors");
    expect(validationErrors).toHaveTextContent(
      "数式・保護プレースホルダ {v1} が欠落しています。"
    );
    expect(validationErrors).not.toHaveTextContent("PLACEHOLDER_MISSING");
    expect(
      validationErrors.querySelector('li[data-code="PLACEHOLDER_MISSING"]')
    ).toBeInTheDocument();

    const validationWarnings = screen.getByTestId("manual-validation-warnings");
    expect(validationWarnings).toHaveTextContent(
      "引用番号 [1, 2] が訳文に見当たりません。"
    );
    expect(validationWarnings).not.toHaveTextContent("CITATION_REF_MISSING");
    expect(
      validationWarnings.querySelector('li[data-code="CITATION_REF_MISSING"]')
    ).toBeInTheDocument();

    // 4. Attempt to jump to issue on Page 2 while dirty -> unsaved warning appears
    fireEvent.click(screen.getByTestId("jump-to-issue-iss-page2"));
    expect(screen.getByTestId("unsaved-leave-warning")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("cancel-switch-btn"));

    // 5. Fix manual translation and save, then trigger zero-LLM retypeset
    fireEvent.change(textarea, {
      target: { value: "100ステップにおいて {v1} が与えられた場合の修正訳 [1, 2]。" },
    });
    expect(screen.queryByTestId("manual-validation-errors")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("save-manual-edit-btn"));
    await waitFor(() => {
      expect(onSaveManual).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(screen.getByTestId("retypeset-btn"));
    expect(onRetypeset).toHaveBeenCalledWith(true);

    // 6. Transition job to "interrupted" with connection error -> verify job-error-banner and guidance
    rerender(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          state: "interrupted",
          current_stage: "推論サーバー切断により一時停止",
          error_message: "推論サーバー接続中断（再開可能）: Connection refused",
        }}
        blocks={SAMPLE_BLOCKS}
        issues={sampleIssues}
        artifacts={sampleArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={onSaveManual}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={onRetypeset}
        onDownloadArtifact={vi.fn()}
      />
    );
    const errBanner = screen.getByTestId("job-error-banner");
    expect(errBanner).toHaveTextContent("推論サーバ接続中断（再開可能）:");
    expect(errBanner).toHaveTextContent("推論サーバー接続中断（再開可能）: Connection refused");
    expect(errBanner).toHaveTextContent("llama-server");
    expect(errBanner).toHaveTextContent("翻訳リクエストは送信しません");
    expect(errBanner).toHaveTextContent("中断箇所からジョブを再開 (Resume)");

    // 7. Non-connection failure (e.g. failed state with sensitive token / prompt / path) ->
    // does not treat as server connection error, does not recommend server start as cure-all,
    // does not recommend Resume on non-resumable state, and sanitizes sensitive strings.
    rerender(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          state: "failed",
          current_stage: "エラー発生: RuntimeError",
          error_message:
            'RuntimeError at C:\\Users\\secret_alice\\doc.pdf X-PaperBridge-Token: super_secret_token_999 {"source_text":"Confidential input paragraph"} <|plamo:op|>dataset translation text secret',
        }}
        blocks={SAMPLE_BLOCKS}
        issues={sampleIssues}
        artifacts={sampleArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={onSaveManual}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={onRetypeset}
        onDownloadArtifact={vi.fn()}
      />
    );
    const failedBanner = screen.getByTestId("job-error-banner");
    expect(failedBanner).toHaveTextContent("ジョブエラー:");
    expect(failedBanner).toHaveTextContent("推論サーバ未接続によるものではありません");
    expect(failedBanner).not.toHaveTextContent("別ターミナルで PLaMo モデルを指定して");
    expect(failedBanner).not.toHaveTextContent("super_secret_token_999");
    expect(failedBanner).not.toHaveTextContent("secret_alice");
    expect(failedBanner).not.toHaveTextContent("Confidential input paragraph");
    expect(failedBanner).not.toHaveTextContent("dataset translation text secret");
    expect(failedBanner).toHaveTextContent("X-PaperBridge-Token=[REDACTED]");
    expect(failedBanner).toHaveTextContent("C:\\Users\\[USER]");

    // 8. Non-resumable state with error_message -> does not recommend Resume
    rerender(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          state: "translating",
          cancel_requested: false,
          current_stage: "translating",
          error_message: "推論サーバー接続中断（再開可能）: Connection refused",
        }}
        blocks={SAMPLE_BLOCKS}
        issues={sampleIssues}
        artifacts={sampleArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={onSaveManual}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={onRetypeset}
        onDownloadArtifact={vi.fn()}
      />
    );
    expect(screen.queryByTestId("resume-job-btn")).not.toBeInTheDocument();
    expect(screen.getByTestId("job-error-recovery-guide")).not.toHaveTextContent(
      "中断箇所からジョブを再開 (Resume)"
    );
  });

  it("displays outputs_stale banner, needs_retranslation badge, and disables retranslate on split formula blocks", () => {
    const splitBlocks: Block[] = [
      {
        ...SAMPLE_BLOCKS[0],
        id: "doc-abc123456789:page-1:block-0:f",
        split_spec_id: "split-001",
        split_role: "formula",
        kind: "isolated_formula",
        status: "protected_skip",
        translation_text: null,
      },
      {
        ...SAMPLE_BLOCKS[0],
        id: "doc-abc123456789:page-1:block-0:b",
        split_spec_id: "split-001",
        split_role: "bottom",
        reading_order: 1,
        needs_retranslation: true,
        status: "pending",
        translation_text: null,
      },
    ];
    render(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          state: "completed",
          cancel_requested: false,
          outputs_stale: true,
          outputs_stale_reason: "ブロック分割が確定されたため最新構成と未同期です。",
        }}
        blocks={splitBlocks}
        issues={[]}
        artifacts={sampleArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={vi.fn()}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={vi.fn()}
        onDownloadArtifact={vi.fn()}
      />
    );

    expect(screen.getByTestId("outputs-stale-banner")).toHaveTextContent(
      "ブロック分割が確定されたため最新構成と未同期"
    );
    expect(screen.getByTestId("job-stale-badge")).toHaveTextContent("成果物未同期");
    expect(screen.getByTestId("unprotected-pending-notice")).toHaveTextContent("1件");
    expect(
      screen.getByTestId("review-needs-retranslation-doc-abc123456789:page-1:block-0:b")
    ).toHaveTextContent("要再翻訳");
    expect(screen.getByTestId("retranslate-block-btn")).toBeDisabled();
  });

  it("allows choosing artifact save location, shows native saved path / cancel feedback / error banner, and supports quick download", async () => {
    const onDownloadArtifact = vi
      .fn()
      .mockResolvedValueOnce({
        canceled: false,
        filename: "attention_math.ja.pdf",
        savedPath: "D:\\Research\\attention_math.ja.pdf",
        byteSize: 135000,
        method: "native_dialog",
        revokedUrl: false,
      })
      .mockResolvedValueOnce({
        canceled: true,
        filename: "attention_math.ja.pdf",
        savedPath: null,
        byteSize: 0,
        method: "file_picker",
        revokedUrl: false,
      })
      .mockRejectedValueOnce(new Error("保存先への書き込みに失敗しました"))
      .mockResolvedValueOnce({
        canceled: false,
        filename: "attention_math.ja.pdf",
        savedPath: null,
        byteSize: 135000,
        method: "blob_download",
        revokedUrl: true,
      });

    render(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{ ...sampleJob, state: "completed", cancel_requested: false }}
        blocks={SAMPLE_BLOCKS}
        issues={[]}
        artifacts={sampleArtifacts}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={vi.fn()}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={vi.fn()}
        onDownloadArtifact={onDownloadArtifact}
      />
    );

    const saveAsBtn = screen.getByTestId("download-artifact-mono_ja_pdf");
    const quickBtn = screen.getByTestId("quick-download-artifact-mono_ja_pdf");
    expect(saveAsBtn).toHaveTextContent("保存先を選んで保存");
    expect(quickBtn).toHaveTextContent("既定フォルダへダウンロード");

    // 1. Save with chosen location (native_dialog)
    fireEvent.click(saveAsBtn);
    await waitFor(() => {
      expect(screen.getByTestId("download-feedback-banner")).toHaveTextContent(
        "D:\\Research\\attention_math.ja.pdf に保存しました"
      );
    });
    expect(onDownloadArtifact).toHaveBeenNthCalledWith(
      1,
      "mono_ja_pdf",
      "attention_math.ja.pdf",
      { chooseLocation: true }
    );

    // 2. Canceled save
    fireEvent.click(saveAsBtn);
    await waitFor(() => {
      expect(screen.getByTestId("download-feedback-banner")).toHaveTextContent(
        "キャンセルしました"
      );
    });

    // 3. Error banner
    fireEvent.click(saveAsBtn);
    await waitFor(() => {
      expect(screen.getByTestId("download-error-banner")).toHaveTextContent(
        "保存先への書き込みに失敗しました"
      );
    });

    // 4. Quick download to default browser folder
    fireEvent.click(quickBtn);
    await waitFor(() => {
      expect(screen.getByTestId("download-feedback-banner")).toHaveTextContent(
        "既定ダウンロードフォルダへ保存しました"
      );
    });
    expect(onDownloadArtifact).toHaveBeenNthCalledWith(
      4,
      "mono_ja_pdf",
      "attention_math.ja.pdf",
      { chooseLocation: false }
    );
  });

  it("hides live validation errors on unedited empty blocks and shows message without code when cleared after editing", () => {
    const emptyBlock: Block = {
      ...SAMPLE_BLOCKS[0],
      id: "doc-abc123456789:page-1:block-empty",
      translation_text: null,
      manual_translation_text: null,
      status: "pending",
    };

    render(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{ ...sampleJob, state: "completed", cancel_requested: false }}
        blocks={[emptyBlock]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={vi.fn()}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={vi.fn()}
        onDownloadArtifact={vi.fn()}
      />
    );

    expect(screen.queryByTestId("manual-validation-errors")).not.toBeInTheDocument();
    expect(screen.queryByTestId("manual-validation-warnings")).not.toBeInTheDocument();
    expect(screen.getByTestId("save-manual-edit-btn")).toBeDisabled();

    const textarea = screen.getByTestId("manual-translation-textarea");
    fireEvent.change(textarea, { target: { value: "仮の手動訳文" } });
    fireEvent.change(textarea, { target: { value: "" } });

    const errorsBox = screen.getByTestId("manual-validation-errors");
    expect(errorsBox).toHaveTextContent("訳文が空です");
    expect(errorsBox).not.toHaveTextContent("EMPTY_TRANSLATION");
    expect(
      errorsBox.querySelector('li[data-code="EMPTY_TRANSLATION"]')
    ).toBeInTheDocument();
  });

  it("renders completed_with_warnings tiers (plain/note/attention), avoids red badges for fallback/issues, and updates detail drawer labels", () => {
    const fallbackBlock: Block = {
      ...SAMPLE_BLOCKS[0],
      id: "doc-abc123456789:page-1:block-fb",
      status: "fallback_original",
    };
    const mixedIssues: ValidationIssue[] = [
      {
        ...sampleIssues[0],
        id: "iss-err",
        page_index: 0,
        severity: "error",
        message: "フォントサイズ警告",
      },
      {
        ...sampleIssues[0],
        id: "iss-warn",
        page_index: 0,
        severity: "warning",
        message: "余白の軽微な調整",
      },
      {
        ...sampleIssues[0],
        id: "iss-info",
        page_index: 0,
        severity: "info",
        message: "参考情報",
      },
    ];

    // Tier A (plain): completed_with_warnings with <= 3 fallbacks -> badge-success "状態: 完了", no chip
    const { rerender } = render(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          state: "completed_with_warnings",
          cancel_requested: false,
          total_blocks: 10,
          warning_count: 2,
          execution_provenance: {
            total_blocks: 10,
            fallback_original_blocks: 2,
            protected_skip_blocks: 0,
          },
        }}
        blocks={[fallbackBlock]}
        issues={mixedIssues}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={vi.fn()}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={vi.fn()}
        onDownloadArtifact={vi.fn()}
      />
    );

    const stateBadge = screen.getByTestId("job-state-badge");
    expect(stateBadge).toHaveClass("badge-success");
    expect(stateBadge).not.toHaveClass("badge-warning");
    expect(stateBadge).toHaveTextContent("状態: 完了");
    expect(screen.queryByTestId("completion-fallback-chip")).toBeNull();
    expect(screen.getByTestId("job-activity-summary")).toHaveTextContent(
      "全 2 ページの翻訳とPDF作成が完了しました。"
    );

    // Detail drawer labels
    expect(screen.getByTestId("job-progress-counts")).toHaveTextContent("要確認: 2件");
    expect(screen.getByTestId("job-progress-counts")).not.toHaveTextContent("警告:");
    expect(screen.getByTestId("job-execution-provenance")).toHaveTextContent("原文のまま 2");
    expect(screen.getByTestId("job-execution-provenance")).not.toHaveTextContent("原文維持");

    // Validation issues table severity badges (no red, no uppercase ERROR)
    const errRowBadge = screen
      .getByTestId("issue-row-iss-err")
      .querySelector(".badge");
    const warnRowBadge = screen
      .getByTestId("issue-row-iss-warn")
      .querySelector(".badge");
    const infoRowBadge = screen
      .getByTestId("issue-row-iss-info")
      .querySelector(".badge");
    expect(errRowBadge).toHaveClass("badge-warning");
    expect(errRowBadge).not.toHaveClass("badge-error");
    expect(errRowBadge).toHaveTextContent("要確認");
    expect(warnRowBadge).toHaveClass("badge-warning");
    expect(warnRowBadge).toHaveTextContent("要確認");
    expect(infoRowBadge).toHaveClass("badge-info");
    expect(infoRowBadge).toHaveTextContent("情報");

    // Block list fallback_original badge uses badge-warning "原文のまま"
    const blockItem = screen.getByTestId("review-block-item-doc-abc123456789:page-1:block-fb");
    const fbBadge = blockItem.querySelector(".badge-warning");
    expect(fbBadge).toBeInTheDocument();
    expect(fbBadge).toHaveTextContent("原文のまま");
    expect(blockItem.querySelector(".badge-error")).toBeNull();

    // Tier B (note): 5% <= ratio < 20% -> badge-neutral "原文のまま Nか所"
    rerender(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          state: "completed_with_warnings",
          cancel_requested: false,
          total_blocks: 100,
          warning_count: 10,
          execution_provenance: {
            total_blocks: 100,
            fallback_original_blocks: 10,
            protected_skip_blocks: 0,
          },
        }}
        blocks={[fallbackBlock]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={vi.fn()}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={vi.fn()}
        onDownloadArtifact={vi.fn()}
      />
    );

    const noteChip = screen.getByTestId("completion-fallback-chip");
    expect(noteChip).toHaveClass("badge-neutral");
    expect(noteChip).toHaveTextContent("原文のまま 10か所");
    expect(noteChip).toHaveAttribute("aria-label", "原文のまま 10か所");
    expect(screen.getByTestId("job-activity-summary")).toHaveTextContent(
      "全 2 ページの翻訳とPDF作成が完了しました（10か所は原文のままです）。"
    );

    // Tier C (attention): ratio >= 20% -> badge-warning "原文のまま Nか所（P%）"
    rerender(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          state: "completed_with_warnings",
          cancel_requested: false,
          total_blocks: 120,
          warning_count: 25,
          execution_provenance: {
            total_blocks: 120,
            fallback_original_blocks: 25,
            protected_skip_blocks: 20,
          },
        }}
        blocks={[fallbackBlock]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={vi.fn()}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={vi.fn()}
        onDownloadArtifact={vi.fn()}
      />
    );

    const attnChip = screen.getByTestId("completion-fallback-chip");
    expect(attnChip).toHaveClass("badge-warning");
    expect(attnChip).toHaveTextContent("原文のまま 25か所（25%）");
    expect(attnChip).toHaveAttribute("aria-label", "原文のまま 25か所（25%）");

    rerender(
      <Screen3ProgressReview
        document={SAMPLE_DOC}
        originalPdfBytes={null}
        translatedPdfBytes={null}
        job={{
          ...sampleJob,
          id: "job-completed-breakdown",
          document_id: "doc-warn-3",
          state: "completed_with_warnings",
          current_stage: "completed",
          total_pages: 8,
          processed_pages: 8,
          total_blocks: 100,
          processed_blocks: 100,
          retry_count: 0,
          warning_count: 5,
          cancel_requested: false,
          execution_provenance: {
            total_blocks: 100,
            fallback_original_blocks: 5,
            protected_skip_blocks: 10,
            fallback_breakdown: {
              total_fallback_blocks: 5,
              large_paragraph: 1,
              heading_or_fragment: 1,
              harmless: 2,
              other_small: 1,
              actionable_fallback_blocks: 3,
              visual_review_recommended_blocks: 1,
            },
            layout_summary: {
              total_pages_evaluated: 8,
              flagged_page_count: 2,
              flagged_pages: [4, 7],
              formula_count_mismatch_pages: [],
              min_numeric_preservation_ratio: 0.99,
              total_column_order_inversions: 0,
              total_protected_misaligned: 0,
              total_protected_overlaps: 0,
              total_protected_order_inversions: 0,
              total_protected_abnormal_gaps: 0,
            },
          },
        }}
        blocks={[fallbackBlock]}
        issues={[]}
        artifacts={[]}
        isCanceling={false}
        isResuming={false}
        isRetypesetting={false}
        isRetranslatingBlock={false}
        retypesetMessage={null}
        retypesetError={null}
        onCancelJob={vi.fn()}
        onResumeJob={vi.fn()}
        onSaveManualEdit={vi.fn()}
        onRetranslateBlock={vi.fn()}
        onRetypesetJob={vi.fn()}
        onDownloadArtifact={vi.fn()}
      />
    );

    expect(screen.getByTestId("job-fallback-breakdown")).toHaveTextContent(
      "本文大段落 1 / 見出し・断片 1 / 無害(数値等) 2 / その他小ブロック 1"
    );
    expect(screen.getByTestId("job-layout-summary")).toHaveTextContent(
      "目視確認推奨ページ数: 2ページ（P.4, P.7）"
    );
  });
});

describe("Screen 4: Glossary CRUD, TSV Import Preview & Dynamic Diagnostics (Section 8 & 9)", () => {
  const sampleDiag: SystemDiagnostics = {
    os_name: "Windows",
    os_version: "10.0.26200",
    cpu_name: "AMD Ryzen 7",
    cpu_cores: 8,
    cpu_threads: 16,
    ram_total_mb: 32768,
    gpu_name: "AMD Radeon RX 7600",
    gpu_vram_mb: 8192,
    gpu_driver_version: "32.0.12033",
    python_version: "3.13.13",
    pdf_engine_primary: "native_preserving_pymupdf",
    babeldoc_installed: false,
    babeldoc_version: null,
    babeldoc_assets_cached: false,
    japanese_font_available: true,
    japanese_font_path: "assets/fonts/NotoSerifJP-VF.ttf",
    llama_server_url: "http://127.0.0.1:8089/v1",
    llama_connection_status: "connected",
    loaded_model_name: "plamo-3-translate",
    loopback_only_enforced: true,
  };

  it("previews TSV import with row errors and displays dynamic diagnostics accurately", () => {
    const sampleGlossary: Glossary = {
      id: "gls-001",
      name: "ML Glossary",
      source_lang: "en",
      target_lang: "ja",
      version: 1,
      entries: [{ source: "gradient", target: "勾配", notes: null }],
      updated_at: "2026-11-06T12:00:00Z",
    };

    render(
      <Screen4GlossaryDiagnostics
        glossaries={[sampleGlossary]}
        diagnostics={sampleDiag}
        hasProbedLlama={true}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("C:/runtime/working")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );

    // Verify dynamic diagnostics come strictly from props
    expect(screen.getByTestId("diag-gpu")).toHaveTextContent("AMD Radeon RX 7600");
    expect(screen.getByTestId("diag-llama-status")).toHaveTextContent(
      "実機接続正常 (connected — モデル: plamo-3-translate)"
    );
    expect(screen.queryByTestId("diag-llama-disconnected-guide")).not.toBeInTheDocument();

    // Verify PLaMo model & license guidance panel and static links
    const licensePanel = screen.getByTestId("plamo-model-license-panel");
    expect(licensePanel).toHaveTextContent("PLaMo 3 Translate");
    expect(licensePanel).toHaveTextContent("Built with PLaMo");
    expect(licensePanel).toHaveTextContent("Preferred Networks（PFN）の公式製品ではありません");
    expect(licensePanel).toHaveTextContent("AGPL-3.0-only");
    expect(licensePanel).toHaveTextContent("同梱しておらず、利用者が別途取得");
    expect(licensePanel).toHaveTextContent("PLaMo 3 Translate の適用条件（2026年11月9日改定に関するPFN回答に基づく案内）");
    expect(licensePanel).toHaveTextContent("契約条件を確認・遵守");
    expect(licensePanel).toHaveTextContent("書籍・論文などの独立した長文公表物に関する場合を除き");
    expect(licensePanel).toHaveTextContent(
      "ただし書籍・論文などの独立した長文公表物の全部または実質的部分として公表する場合は、PLaMoを翻訳に利用した旨をPDF内に含めて明示する必要があります"
    );
    expect(licensePanel).toHaveTextContent("PDF末尾の説明ページでも対応可能");
    expect(licensePanel).toHaveTextContent("説明ページを自動追加しません");
    expect(licensePanel).toHaveTextContent("原著作物の翻訳・配布・公表の許諾まで与えるものではありません");
    expect(screen.getByTestId("link-plamo-model-repo")).toHaveAttribute(
      "href",
      "https://huggingface.co/pfnet/plamo-3-translate-0.8b-GGUF"
    );
    expect(screen.getByTestId("link-plamo-license-ja")).toHaveAttribute(
      "href",
      "https://plamo.preferredai.jp/info/plamo-community-license-ja"
    );
    expect(screen.getByTestId("link-plamo-license-en")).toHaveAttribute(
      "href",
      "https://plamo.preferredai.jp/info/plamo-community-license-en"
    );

    // Enter TSV with 1 valid row and 1 invalid row -> preview shows both
    fireEvent.change(screen.getByTestId("glossary-import-textarea"), {
      target: {
        value: "variational inference\t変分推論\nmalformed_single_column_row",
      },
    });
    fireEvent.click(screen.getByTestId("preview-import-btn"));

    expect(screen.getByTestId("import-valid-count")).toHaveTextContent("1件");
    expect(screen.getByTestId("import-error-count")).toHaveTextContent("1件");
    expect(screen.getByTestId("import-row-errors")).toHaveTextContent("2行目: 列数が不足");
  });

  it("shows model-disconnected guidance when llama_connection_status is not connected", () => {
    render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={{
          ...sampleDiag,
          llama_connection_status: "server_unreachable",
          loaded_model_name: null,
        }}
        hasProbedLlama={true}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("C:/runtime/working")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );

    expect(screen.getByTestId("diag-llama-status")).toHaveTextContent(
      "接続できない (server_unreachable)"
    );
    const guide = screen.getByTestId("diag-llama-disconnected-guide");
    expect(guide).toHaveTextContent("接続できません");
    expect(guide).toHaveTextContent("llama-server");
    expect(guide).toHaveTextContent("翻訳リクエストは送信しません");
    expect(guide).toHaveTextContent("モックは決定論的な疑似翻訳であり実翻訳ではありません");
  });

  it("shows 未確認 for not_probed diagnostics without probing", () => {
    render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={{
          ...sampleDiag,
          llama_connection_status: "not_probed",
          loaded_model_name: null,
          model_server_match_status: "not_probed",
          model_server_match_message: null,
        }}
        hasProbedLlama={false}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("C:/runtime/working")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );

    expect(screen.getByTestId("diag-llama-status")).toHaveTextContent("未確認 (not_probed");
    expect(screen.getByTestId("diag-model-server-match")).toHaveTextContent("未確認 (not_probed)");
  });

  it("imports Shift_JIS CSV via file input and dropzone, rejects >5MB files, and notes multi-file drop", async () => {
    render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={sampleDiag}
        hasProbedLlama={true}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("C:/runtime/working")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );

    // 1. File input with Shift_JIS CSV ("humidity,湿度")
    const prefix = new TextEncoder().encode("humidity,");
    const sjisBytes = new Uint8Array(prefix.length + 4);
    sjisBytes.set(prefix, 0);
    sjisBytes.set([0x8e, 0xbc, 0x93, 0x78], prefix.length);
    const sjisFile = new File([sjisBytes], "glossary_sjis.csv", { type: "text/csv" });

    fireEvent.change(screen.getByTestId("glossary-import-file-input"), {
      target: { files: [sjisFile] },
    });

    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-textarea")).toHaveValue("humidity,湿度");
    });
    expect(screen.getByTestId("glossary-import-file-notice")).toHaveTextContent(
      "glossary_sjis.csv を Shift_JIS として読み込みました"
    );
    // Does not auto-apply without preview
    expect(screen.getByTestId("glossary-entries-count")).toHaveTextContent("総登録語数: 0語");

    // Existing preview flow works on decoded text
    fireEvent.click(screen.getByTestId("preview-import-btn"));
    expect(screen.getByTestId("import-detected-format")).toHaveTextContent("CSV");
    expect(screen.getByTestId("import-valid-count")).toHaveTextContent("1件");

    // 2. Drag & drop with multiple files processes only the first and notifies user
    const dropzone = screen.getByTestId("glossary-import-dropzone");
    fireEvent.dragEnter(dropzone, { dataTransfer: { types: ["Files"] } });
    expect(dropzone).toHaveClass("is-dragging");

    const firstFile = new File(["gradient,勾配\n"], "first.csv", { type: "text/csv" });
    const secondFile = new File(["entropy,エントロピー\n"], "second.csv", { type: "text/csv" });
    fireEvent.drop(dropzone, {
      dataTransfer: { files: [firstFile, secondFile] },
    });
    expect(dropzone).not.toHaveClass("is-dragging");

    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-textarea")).toHaveValue("gradient,勾配\n");
    });
    expect(screen.getByTestId("glossary-import-file-notice")).toHaveTextContent("2件のファイル");
    expect(screen.getByTestId("glossary-import-file-notice")).toHaveTextContent("first.csv");
    expect(screen.getByTestId("glossary-import-file-notice")).toHaveTextContent("UTF-8");

    // 3. Reject > 5MB file without overwriting textarea
    const oversizedFile = new File([new Uint8Array(5 * 1024 * 1024 + 1)], "huge.csv", {
      type: "text/csv",
    });
    fireEvent.drop(dropzone, {
      dataTransfer: { files: [oversizedFile] },
    });

    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-file-error")).toHaveTextContent("5MB");
    });
    expect(screen.getByTestId("glossary-import-textarea")).toHaveValue("gradient,勾配\n");
  });

  const renderGlossaryScreen = () =>
    render(
      <Screen4GlossaryDiagnostics
        glossaries={[]}
        diagnostics={sampleDiag}
        hasProbedLlama={true}
        isLoadingDiagnostics={false}
        diagnosticsError={null}
        onRefreshDiagnostics={vi.fn()}
        onCreateGlossary={vi.fn()}
        onUpdateGlossary={vi.fn()}
        onDeleteGlossary={vi.fn()}
        onPurgeTempData={vi.fn().mockResolvedValue("C:/runtime/working")}
        onRotateToken={vi.fn().mockResolvedValue(undefined)}
      />
    );

  it("imports Excel 'Unicode テキスト' (UTF-16LE with BOM) without mojibake", async () => {
    renderGlossaryScreen();
    const body = "humidity\t湿度";
    const bytes = new Uint8Array(2 + body.length * 2);
    bytes.set([0xff, 0xfe], 0);
    for (let i = 0; i < body.length; i++) {
      const code = body.charCodeAt(i);
      bytes[2 + i * 2] = code & 0xff;
      bytes[2 + i * 2 + 1] = code >> 8;
    }
    fireEvent.change(screen.getByTestId("glossary-import-file-input"), {
      target: { files: [new File([bytes], "unicode.txt", { type: "text/plain" })] },
    });
    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-textarea")).toHaveValue(body);
    });
    expect(screen.getByTestId("glossary-import-file-notice")).toHaveTextContent("UTF-16 LE");
  });

  it("rejects non-text extensions (with Excel guidance), empty files and binary content without overwriting textarea", async () => {
    renderGlossaryScreen();
    const textarea = screen.getByTestId("glossary-import-textarea");
    fireEvent.change(textarea, { target: { value: "keep,保持" } });
    const dropzone = screen.getByTestId("glossary-import-dropzone");

    fireEvent.drop(dropzone, {
      dataTransfer: { types: ["Files"], files: [new File(["PK\u0003\u0004"], "terms.XLSX")] },
    });
    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-file-error")).toHaveTextContent("CSV");
    });
    expect(screen.getByTestId("glossary-import-file-error")).toHaveTextContent("保存し直して");
    expect(textarea).toHaveValue("keep,保持");

    fireEvent.drop(dropzone, {
      dataTransfer: { types: ["Files"], files: [new File(["%PDF-1.7"], "paper.pdf")] },
    });
    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-file-error")).toHaveTextContent("対応していないファイル形式");
    });
    expect(textarea).toHaveValue("keep,保持");

    // Uppercase whitelisted extension is accepted, but an empty (BOM-only) file is rejected
    fireEvent.drop(dropzone, {
      dataTransfer: {
        types: ["Files"],
        files: [new File([new Uint8Array([0xef, 0xbb, 0xbf])], "empty.CSV")],
      },
    });
    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-file-error")).toHaveTextContent("空のファイルです");
    });
    expect(textarea).toHaveValue("keep,保持");

    // NUL bytes => binary error
    fireEvent.drop(dropzone, {
      dataTransfer: {
        types: ["Files"],
        files: [new File([new Uint8Array([0x61, 0x00, 0x62])], "bin.txt")],
      },
    });
    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-file-error")).toHaveTextContent("バイナリ");
    });
    expect(textarea).toHaveValue("keep,保持");

    // Manual edit clears the error
    fireEvent.change(textarea, { target: { value: "keep,保持2" } });
    expect(screen.queryByTestId("glossary-import-file-error")).not.toBeInTheDocument();
  });

  it("does not highlight or intercept plain-text drags, and clears notice on manual edit", async () => {
    renderGlossaryScreen();
    const dropzone = screen.getByTestId("glossary-import-dropzone");
    const textarea = screen.getByTestId("glossary-import-textarea");

    fireEvent.dragEnter(dropzone, { dataTransfer: { types: ["text/plain"] } });
    expect(dropzone).not.toHaveClass("is-dragging");
    const overEvent = createEvent.dragOver(dropzone, { dataTransfer: { types: ["text/plain"] } });
    fireEvent(dropzone, overEvent);
    expect(overEvent.defaultPrevented).toBe(false);
    const dropEvent = createEvent.drop(dropzone, {
      dataTransfer: { types: ["text/plain"], files: [] },
    });
    fireEvent(dropzone, dropEvent);
    expect(dropEvent.defaultPrevented).toBe(false);
    expect(screen.queryByTestId("glossary-import-file-notice")).not.toBeInTheDocument();

    // Counter-based highlight: nested enter/leave keeps highlight until the outermost leave
    fireEvent.dragEnter(dropzone, { dataTransfer: { types: ["Files"] } });
    fireEvent.dragEnter(textarea, { dataTransfer: { types: ["Files"] } });
    fireEvent.dragLeave(dropzone, { dataTransfer: { types: ["Files"] } });
    expect(dropzone).toHaveClass("is-dragging");
    fireEvent.dragLeave(dropzone, { dataTransfer: { types: ["Files"] } });
    expect(dropzone).not.toHaveClass("is-dragging");

    // Window-level file drag/drop is prevented (no navigation); text drags are not
    const winFileOver = createEvent.dragOver(window, { dataTransfer: { types: ["Files"] } });
    fireEvent(window, winFileOver);
    expect(winFileOver.defaultPrevented).toBe(true);
    const winTextDrop = createEvent.drop(window, { dataTransfer: { types: ["text/plain"] } });
    fireEvent(window, winTextDrop);
    expect(winTextDrop.defaultPrevented).toBe(false);

    // Notice is cleared on manual edit
    fireEvent.change(screen.getByTestId("glossary-import-file-input"), {
      target: { files: [new File(["a,b\n"], "ok.tsv")] },
    });
    await waitFor(() => {
      expect(screen.getByTestId("glossary-import-file-notice")).toBeInTheDocument();
    });
    fireEvent.change(textarea, { target: { value: "edited" } });
    expect(screen.queryByTestId("glossary-import-file-notice")).not.toBeInTheDocument();
  });
});
