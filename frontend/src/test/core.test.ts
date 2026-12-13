import { describe, expect, it, vi } from "vitest";
import {
  displayPageToIndex0,
  index0ToDisplayPage,
  validateAndParsePageRange,
} from "../utils/pageRange";
import {
  backendToViewportBbox,
  getRotatedViewportDimensions,
  normalizeDragSelection,
  pdfBottomLeftToTopLeftBbox,
  viewportToBackendBbox,
  type BBox4,
} from "../utils/coordinates";
import { parseGlossaryInput } from "../utils/glossaryParser";
import { decodeTextBytes, decodeTextFile } from "../utils/fileDecoder";
import { validateManualEditClientSide } from "../utils/manualEditValidator";
import {
  ApiHttpError,
  downloadArtifactFile,
  saveArtifactWithPicker,
  setApiBaseUrl,
  setInMemorySessionTokenForTest,
} from "../api/client";
import { buildSuggestedArtifactFilename } from "../utils/artifactFilename";
import { PIPELINE_STAGES_13 } from "../types/api";

describe("Page numbering & Page Range Validator (Section 5 & 11)", () => {
  it("converts 1-indexed display page <-> 0-indexed backend page_index accurately", () => {
    expect(displayPageToIndex0(1, 5)).toBe(0);
    expect(displayPageToIndex0(5, 5)).toBe(4);
    expect(index0ToDisplayPage(0, 5)).toBe(1);
    expect(index0ToDisplayPage(4, 5)).toBe(5);

    expect(() => displayPageToIndex0(0, 5)).toThrow();
    expect(() => displayPageToIndex0(6, 5)).toThrow();
    expect(() => index0ToDisplayPage(-1, 5)).toThrow();
    expect(() => index0ToDisplayPage(5, 5)).toThrow();
  });

  it("accepts empty/all-pages and valid '1, 3-5' range specifications", () => {
    const allRes = validateAndParsePageRange("", 4);
    expect(allRes.valid).toBe(true);
    expect(allRes.displayPages).toEqual([1, 2, 3, 4]);
    expect(allRes.pageIndices0).toEqual([0, 1, 2, 3]);

    const specRes = validateAndParsePageRange("1, 3-5", 6);
    expect(specRes.valid).toBe(true);
    expect(specRes.displayPages).toEqual([1, 3, 4, 5]);
    expect(specRes.pageIndices0).toEqual([0, 2, 3, 4]);
  });

  it("rejects out-of-bounds, reverse ranges, invalid chars, empty tokens, and duplicates", () => {
    expect(validateAndParsePageRange("0", 5).valid).toBe(false);
    expect(validateAndParsePageRange("1-6", 5).valid).toBe(false);
    expect(validateAndParsePageRange("5-3", 5).valid).toBe(false);
    expect(validateAndParsePageRange("abc", 5).valid).toBe(false);
    expect(validateAndParsePageRange("1--3", 5).valid).toBe(false);
    expect(validateAndParsePageRange("1,,3", 5).valid).toBe(false);
    expect(validateAndParsePageRange("1, 1", 5).valid).toBe(false);
    expect(validateAndParsePageRange("1-3, 2", 5).valid).toBe(false);
  });
});

describe("Bidirectional Coordinate Transformation & Drag Normalization (Section 6 & 11)", () => {
  const scales = [0.5, 1.0, 1.25, 2.5];
  const rotations: Array<0 | 90 | 180 | 270> = [0, 90, 180, 270];

  it("round-trips backend pt <-> viewport px across scales 0.5..2.5 and rotations 0/90/180/270", () => {
    const origBbox: BBox4 = [72.25, 108.5, 295.75, 412.0];
    const pageW = 595.0;
    const pageH = 842.0;

    for (const scale of scales) {
      for (const pageRot of rotations) {
        for (const viewRot of rotations) {
          const vpBox = backendToViewportBbox(
            origBbox,
            pageW,
            pageH,
            scale,
            pageRot,
            viewRot
          );
          const restored = viewportToBackendBbox(
            vpBox,
            pageW,
            pageH,
            scale,
            pageRot,
            viewRot
          );
          expect(restored[0]).toBeCloseTo(origBbox[0], 2);
          expect(restored[1]).toBeCloseTo(origBbox[1], 2);
          expect(restored[2]).toBeCloseTo(origBbox[2], 2);
          expect(restored[3]).toBeCloseTo(origBbox[3], 2);
        }
      }
    }
  });

  it("handles CropBox offset and devicePixelRatio dimensions", () => {
    const topLeft = pdfBottomLeftToTopLeftBbox(
      [50, 100, 250, 300],
      [20, 40, 560, 760] // width=540, height=720
    );
    expect(topLeft).toEqual([30, 460, 230, 660]);

    const dims = getRotatedViewportDimensions(540, 720, 1.5, 90, 0, 2.0);
    // 90 deg swaps 540x720 -> 720x540; * 1.5 -> 1080x810 CSS px; * 2.0 DPR -> 2160x1620 canvas px
    expect(dims.cssWidthPx).toBe(1080);
    expect(dims.cssHeightPx).toBe(810);
    expect(dims.canvasWidthPx).toBe(2160);
    expect(dims.canvasHeightPx).toBe(1620);
  });

  it("normalizes reverse drag, clamps out-of-bounds drag, and rejects tiny accidental clicks", () => {
    // Reverse drag (bottom-right to top-left)
    const rev = normalizeDragSelection(300, 250, 100, 80, 600, 800, 8);
    expect(rev.valid).toBe(true);
    expect(rev.viewportBboxPx).toEqual([100, 80, 300, 250]);

    // Out-of-bounds drag clamped to page viewport
    const clamped = normalizeDragSelection(-25, 50, 640, 200, 600, 800, 8);
    expect(clamped.valid).toBe(true);
    expect(clamped.clampedOutOfBounds).toBe(true);
    expect(clamped.viewportBboxPx).toEqual([0, 50, 600, 200]);

    // Tiny accidental click rejected
    const tiny = normalizeDragSelection(100, 100, 104, 103, 600, 800, 8);
    expect(tiny.valid).toBe(false);
    expect(tiny.rejectedReason).toBe("too_small");
  });
});

describe("Glossary TSV / JSON Parser & 1,200 Entries Scaling (Section 8 & 11)", () => {
  it("parses valid TSV and JSON glossaries and reports row-level errors", () => {
    const tsv = [
      "source\ttarget\tnotes",
      "stochastic gradient descent\t確率的勾配降下法\t最適化",
      "missing_second_column_only",
      "empirical risk\t\t訳語空エラー",
      "stochastic gradient descent\t重複用語\t重複エラー",
    ].join("\n");

    const rep = parseGlossaryInput(tsv, "tsv");
    expect(rep.validCount).toBe(1);
    expect(rep.duplicateCount).toBe(1);
    expect(rep.rowErrors.length).toBe(3);
    expect(rep.rowErrors[0].rowNumber).toBe(3); // missing column
    expect(rep.rowErrors[1].rowNumber).toBe(4); // empty target
    expect(rep.rowErrors[2].rowNumber).toBe(5); // duplicate of row 2

    const badJson = parseGlossaryInput("{broken json", "json");
    expect(badJson.validCount).toBe(0);
    expect(badJson.rowErrors[0].reason).toContain("JSON構文エラー");
  });

  it("handles 1,200 glossary entries cleanly", () => {
    const lines = Array.from(
      { length: 1200 },
      (_, i) => `domain_term_${i}\t専門訳語_${i}\tnote_${i}`
    ).join("\n");
    const rep = parseGlossaryInput(lines, "tsv");
    expect(rep.validCount).toBe(1200);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.headerSkipped).toBe(false);
  });

  it("parses CSV 2-column and 3-column rows and sets detectedFormat to csv", () => {
    const csv = [
      "attention mechanism,注意機構",
      "gradient clipping,勾配クリッピング,学習安定化",
    ].join("\n");

    const rep = parseGlossaryInput(csv);
    expect(rep.detectedFormat).toBe("csv");
    expect(rep.headerSkipped).toBe(false);
    expect(rep.validCount).toBe(2);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "attention mechanism", target: "注意機構", notes: null },
      { source: "gradient clipping", target: "勾配クリッピング", notes: "学習安定化" },
    ]);
  });

  it("handles RFC 4180 quoted fields (commas, escaped double quotes, embedded newlines)", () => {
    const csv = [
      '"hello, world",こんにちは,"挨拶, 基本"',
      '"say ""hi""",「やあ」と言う,引用符エスケープ',
      '"line1\nline2",複数行原語,"注1\n注2"',
    ].join("\n");

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.detectedFormat).toBe("csv");
    expect(rep.validCount).toBe(3);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "hello, world", target: "こんにちは", notes: "挨拶, 基本" },
      { source: 'say "hi"', target: "「やあ」と言う", notes: "引用符エスケープ" },
      { source: "line1\nline2", target: "複数行原語", notes: "注1\n注2" },
    ]);
  });

  it("parses CRLF-delimited CSV and strips leading UTF-8 BOM without polluting column 1", () => {
    const csvWithBomAndCrlf =
      '\uFEFF"channel state information",チャネル状態情報,通信\r\n"beamforming, hybrid",ハイブリッドビームフォーミング\r\n';

    const rep = parseGlossaryInput(csvWithBomAndCrlf);
    expect(rep.detectedFormat).toBe("csv");
    expect(rep.validCount).toBe(2);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "channel state information", target: "チャネル状態情報", notes: "通信" },
      { source: "beamforming, hybrid", target: "ハイブリッドビームフォーミング", notes: null },
    ]);
  });

  it("skips known English/Japanese headers and keeps normal data like source,情報源", () => {
    const enHeaderCsv = "source,target,notes\nneural network,ニューラルネットワーク,深層学習";
    const enRep = parseGlossaryInput(enHeaderCsv);
    expect(enRep.headerSkipped).toBe(true);
    expect(enRep.validCount).toBe(1);
    expect(enRep.entries[0].source).toBe("neural network");

    const jaHeaderCsv = "原語,訳語,備考\nbackpropagation,誤差逆伝播法,勾配計算";
    const jaRep = parseGlossaryInput(jaHeaderCsv);
    expect(jaRep.headerSkipped).toBe(true);
    expect(jaRep.validCount).toBe(1);
    expect(jaRep.entries[0].source).toBe("backpropagation");

    const normalDataCsv = "source,情報源\ntarget,標的";
    const dataRep = parseGlossaryInput(normalDataCsv);
    expect(dataRep.headerSkipped).toBe(false);
    expect(dataRep.validCount).toBe(2);
    expect(dataRep.entries[0]).toEqual({ source: "source", target: "情報源", notes: null });
  });

  it("joins unquoted 4th+ columns into notes in CSV and preserves quoted commas in source", () => {
    const csv = [
      "apple,りんご,赤い,甘い",
      '"A, B, and C",A・B・C,列挙',
    ].join("\n");

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.validCount).toBe(2);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "apple", target: "りんご", notes: "赤い, 甘い" },
      { source: "A, B, and C", target: "A・B・C", notes: "列挙" },
    ]);
  });

  it("detects duplicates and row-level errors in CSV consistently with TSV", () => {
    const csv = [
      "source,target,notes",
      "transformer,変換器,構造",
      "single_column_only",
      "dropout,,訳語空",
      "transformer,重複変換器,重複",
    ].join("\n");

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.headerSkipped).toBe(true);
    expect(rep.validCount).toBe(1);
    expect(rep.duplicateCount).toBe(1);
    expect(rep.rowErrors).toHaveLength(3);
    expect(rep.rowErrors[0].rowNumber).toBe(3);
    expect(rep.rowErrors[0].reason).toContain("列数が不足しています");
    expect(rep.rowErrors[1].rowNumber).toBe(4);
    expect(rep.rowErrors[2].rowNumber).toBe(5);
    expect(rep.rowErrors[2].reason).toContain("2行目");
  });

  it("skips blank lines and trailing newlines in CSV without creating empty entries", () => {
    const csv = "encoder,符号化器\n\n   \ndecoder,復号器\n\n";
    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.validCount).toBe(2);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "encoder", target: "符号化器", notes: null },
      { source: "decoder", target: "復号器", notes: null },
    ]);
  });

  it("auto-detects TSV, CSV, and JSON properly and respects explicit format='csv'", () => {
    const tsvWithCommaNotes = "attention\t注意機構\tquery, key, value";
    const tsvRep = parseGlossaryInput(tsvWithCommaNotes, "auto");
    expect(tsvRep.detectedFormat).toBe("tsv");
    expect(tsvRep.entries[0]).toEqual({
      source: "attention",
      target: "注意機構",
      notes: "query, key, value",
    });

    const csvRep = parseGlossaryInput("attention,注意機構", "auto");
    expect(csvRep.detectedFormat).toBe("csv");

    const jsonWithTabsAndCommas = '[{"source":"a\tb","target":"c, d"}]';
    const jsonRep = parseGlossaryInput(jsonWithTabsAndCommas, "auto");
    expect(jsonRep.detectedFormat).toBe("json");
    expect(jsonRep.headerSkipped).toBe(false);

    const tabContainingCsv = "col1\tpart,訳語,備考";
    const explicitCsvRep = parseGlossaryInput(tabContainingCsv, "csv");
    expect(explicitCsvRep.detectedFormat).toBe("csv");
    expect(explicitCsvRep.entries[0]).toEqual({
      source: "col1\tpart",
      target: "訳語",
      notes: "備考",
    });
  });

  it("joins 4th+ columns into notes with tabs in TSV", () => {
    const tsv = "apple\tりんご\t赤い\t甘い";
    const rep = parseGlossaryInput(tsv, "tsv");
    expect(rep.detectedFormat).toBe("tsv");
    expect(rep.validCount).toBe(1);
    expect(rep.entries[0]).toEqual({
      source: "apple",
      target: "りんご",
      notes: "赤い\t甘い",
    });
  });

  it("handles over 1,000 CSV entries cleanly", () => {
    const lines = [
      "source,target,notes",
      ...Array.from(
        { length: 1200 },
        (_, i) => `"domain, term ${i}",専門訳語_${i},note_${i}`
      ),
    ].join("\r\n");

    const rep = parseGlossaryInput(lines, "auto");
    expect(rep.detectedFormat).toBe("csv");
    expect(rep.headerSkipped).toBe(true);
    expect(rep.validCount).toBe(1200);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries[0]).toEqual({
      source: "domain, term 0",
      target: "専門訳語_0",
      notes: "note_0",
    });
  });

  it("reports a row error on the record start line and discards the record when a CSV quote is unclosed", () => {
    const csv = [
      "valid_term,有効な訳語",
      '"unclosed,残りすべて',
      "following,吸い込まれる行",
    ].join("\n");

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.validCount).toBe(1);
    expect(rep.entries).toEqual([
      { source: "valid_term", target: "有効な訳語", notes: null },
    ]);
    expect(rep.rowErrors).toHaveLength(1);
    expect(rep.rowErrors[0].rowNumber).toBe(2);
    expect(rep.rowErrors[0].reason).toContain("引用符が閉じていません");

    const firstLineUnclosed = parseGlossaryInput('"only_opening,foo', "csv");
    expect(firstLineUnclosed.validCount).toBe(0);
    expect(firstLineUnclosed.rowErrors).toHaveLength(1);
    expect(firstLineUnclosed.rowErrors[0].rowNumber).toBe(1);
    expect(firstLineUnclosed.rowErrors[0].reason).toContain("引用符が閉じていません");
  });

  it("rejects non-whitespace characters after a closing quote as a row error", () => {
    const csv = [
      '"quoted" term,訳1',
      '"quoted"term,訳2',
      '"quoted" ,訳3',
    ].join("\n");

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.validCount).toBe(1);
    expect(rep.entries).toEqual([
      { source: "quoted", target: "訳3", notes: null },
    ]);
    expect(rep.rowErrors).toHaveLength(2);
    expect(rep.rowErrors[0].rowNumber).toBe(1);
    expect(rep.rowErrors[0].reason).toContain("閉じ引用符の後");
    expect(rep.rowErrors[1].rowNumber).toBe(2);
    expect(rep.rowErrors[1].reason).toContain("閉じ引用符の後");
  });

  it("skips leading whitespace before an opening quote after a comma", () => {
    const csv = [
      'neural net, "ニューラル, ネット"',
      '  "channel, state" , "チャネル, 状態" , メモ',
    ].join("\n");

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.validCount).toBe(2);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "neural net", target: "ニューラル, ネット", notes: null },
      { source: "channel, state", target: "チャネル, 状態", notes: "メモ" },
    ]);
  });

  it("normalizes CR-only newlines inside quoted CSV fields to LF", () => {
    const csv = '"line1\rline2",複数行原語\r"line3\r\nline4",混在改行';

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.validCount).toBe(2);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "line1\nline2", target: "複数行原語", notes: null },
      { source: "line3\nline4", target: "混在改行", notes: null },
    ]);
  });

  it('handles "" empty quoted fields properly for source/target errors and empty notes', () => {
    const csv = [
      '"",訳語のみ',
      '原語のみ,"",備考',
      'valid,有効,""',
    ].join("\n");

    const rep = parseGlossaryInput(csv, "csv");
    expect(rep.validCount).toBe(1);
    expect(rep.entries).toEqual([
      { source: "valid", target: "有効", notes: null },
    ]);
    expect(rep.rowErrors).toHaveLength(2);
    expect(rep.rowErrors[0].rowNumber).toBe(1);
    expect(rep.rowErrors[1].rowNumber).toBe(2);
  });

  it("skips headers that have trailing empty columns in both CSV and TSV", () => {
    const csvTwoCols = "source,target,\nattention,注意機構";
    const repCsv2 = parseGlossaryInput(csvTwoCols, "csv");
    expect(repCsv2.headerSkipped).toBe(true);
    expect(repCsv2.validCount).toBe(1);
    expect(repCsv2.entries[0].source).toBe("attention");

    const csvThreeCols = "source,target,notes,,\nattention,注意機構,メモ";
    const repCsv3 = parseGlossaryInput(csvThreeCols, "csv");
    expect(repCsv3.headerSkipped).toBe(true);
    expect(repCsv3.validCount).toBe(1);

    const tsvTrailingTab = "source\ttarget\t\nattention\t注意機構";
    const repTsv = parseGlossaryInput(tsvTrailingTab, "tsv");
    expect(repTsv.headerSkipped).toBe(true);
    expect(repTsv.validCount).toBe(1);
    expect(repTsv.entries[0].source).toBe("attention");

    const tsvJaTrailingTab = "原語\t訳語\t備考\t\nattention\t注意機構\tメモ";
    const repTsvJa = parseGlossaryInput(tsvJaTrailingTab, "tsv");
    expect(repTsvJa.headerSkipped).toBe(true);
    expect(repTsvJa.validCount).toBe(1);
  });

  it("detects and skips header on the first non-empty record after leading blank lines", () => {
    const csvWithLeadingBlanks = "\n   \n,,\nsource,target,notes\nattention,注意機構,基本";
    const rep = parseGlossaryInput(csvWithLeadingBlanks, "csv");
    expect(rep.headerSkipped).toBe(true);
    expect(rep.validCount).toBe(1);
    expect(rep.rowErrors).toHaveLength(0);
    expect(rep.entries).toEqual([
      { source: "attention", target: "注意機構", notes: "基本" },
    ]);

    const nonHeaderFirst = "\nfoo,bar\nsource,target";
    const repNonHeader = parseGlossaryInput(nonHeaderFirst, "csv");
    expect(repNonHeader.headerSkipped).toBe(false);
    expect(repNonHeader.validCount).toBe(2);
  });

  it("skips all-empty-column rows in both CSV and TSV without reporting errors", () => {
    const csv = "a,b\n,,\n  ,  \nc,d";
    const repCsv = parseGlossaryInput(csv, "csv");
    expect(repCsv.validCount).toBe(2);
    expect(repCsv.rowErrors).toHaveLength(0);
    expect(repCsv.entries).toEqual([
      { source: "a", target: "b", notes: null },
      { source: "c", target: "d", notes: null },
    ]);

    const tsv = "a\tb\n\t\t\n  \t  \nc\td";
    const repTsv = parseGlossaryInput(tsv, "tsv");
    expect(repTsv.validCount).toBe(2);
    expect(repTsv.rowErrors).toHaveLength(0);
    expect(repTsv.entries).toEqual([
      { source: "a", target: "b", notes: null },
      { source: "c", target: "d", notes: null },
    ]);

    const noteOnlyCsv = ",,note_only";
    const repNoteOnly = parseGlossaryInput(noteOnlyCsv, "csv");
    expect(repNoteOnly.validCount).toBe(0);
    expect(repNoteOnly.rowErrors).toHaveLength(1);
  });
});

describe("Glossary File Decoder (UTF-8 / UTF-8 BOM / Shift_JIS)", () => {
  it("decodes UTF-8 bytes without BOM and reports encoding 'utf-8'", async () => {
    const utf8Bytes = new TextEncoder().encode("entropy,エントロピー,熱力学\n");
    const decoded = decodeTextBytes(utf8Bytes);
    expect(decoded).toEqual({
      text: "entropy,エントロピー,熱力学\n",
      encoding: "utf-8",
    });

    const file = new File([utf8Bytes], "glossary_utf8.csv", { type: "text/csv" });
    await expect(decodeTextFile(file)).resolves.toEqual({
      text: "entropy,エントロピー,熱力学\n",
      encoding: "utf-8",
    });
  });

  it("strips UTF-8 BOM (EF BB BF) and reports encoding 'utf-8-bom'", async () => {
    const body = new TextEncoder().encode("source,target\nattention,注意機構");
    const bomBytes = new Uint8Array(3 + body.length);
    bomBytes.set([0xef, 0xbb, 0xbf], 0);
    bomBytes.set(body, 3);

    const decoded = decodeTextBytes(bomBytes);
    expect(decoded.encoding).toBe("utf-8-bom");
    expect(decoded.text).toBe("source,target\nattention,注意機構");
    expect(decoded.text.startsWith("\uFEFF")).toBe(false);

    const file = new File([bomBytes], "glossary_bom.csv", { type: "text/csv" });
    await expect(decodeTextFile(file)).resolves.toEqual({
      text: "source,target\nattention,注意機構",
      encoding: "utf-8-bom",
    });
  });

  it("decodes Shift_JIS (CP932) bytes without mojibake (e.g. '湿度' = 0x8E 0xBC 0x93 0x78)", async () => {
    const asciiPrefix = new TextEncoder().encode("humidity,");
    const shisudoSjis = new Uint8Array([0x8e, 0xbc, 0x93, 0x78]); // 「湿度」
    const sjisBytes = new Uint8Array(asciiPrefix.length + shisudoSjis.length);
    sjisBytes.set(asciiPrefix, 0);
    sjisBytes.set(shisudoSjis, asciiPrefix.length);

    const decoded = decodeTextBytes(sjisBytes);
    expect(decoded).toEqual({
      text: "humidity,湿度",
      encoding: "shift_jis",
    });

    const file = new File([sjisBytes], "glossary_sjis.csv", { type: "text/csv" });
    await expect(decodeTextFile(file)).resolves.toEqual({
      text: "humidity,湿度",
      encoding: "shift_jis",
    });
  });

  it("treats 0-byte empty input as empty string with encoding 'utf-8'", async () => {
    const emptyBytes = new Uint8Array(0);
    expect(decodeTextBytes(emptyBytes)).toEqual({
      text: "",
      encoding: "utf-8",
    });

    const emptyFile = new File([], "empty.csv", { type: "text/csv" });
    await expect(decodeTextFile(emptyFile)).resolves.toEqual({
      text: "",
      encoding: "utf-8",
    });
  });
});

describe("Glossary File Decoder (UTF-16 BOM, Excel Unicode text)", () => {
  it("decodes UTF-16LE with BOM (FF FE) and reports 'utf-16le'", async () => {
    const body = "source\ttarget\n湿度\thumidity";
    const bytes = new Uint8Array(2 + body.length * 2);
    bytes.set([0xff, 0xfe], 0);
    for (let i = 0; i < body.length; i++) {
      const code = body.charCodeAt(i);
      bytes[2 + i * 2] = code & 0xff;
      bytes[2 + i * 2 + 1] = code >> 8;
    }
    expect(decodeTextBytes(bytes)).toEqual({ text: body, encoding: "utf-16le" });
    const file = new File([bytes], "excel_unicode.txt", { type: "text/plain" });
    await expect(decodeTextFile(file)).resolves.toEqual({ text: body, encoding: "utf-16le" });
  });

  it("decodes UTF-16BE with BOM (FE FF) and reports 'utf-16be'", () => {
    const body = "entropy,エントロピー";
    const bytes = new Uint8Array(2 + body.length * 2);
    bytes.set([0xfe, 0xff], 0);
    for (let i = 0; i < body.length; i++) {
      const code = body.charCodeAt(i);
      bytes[2 + i * 2] = code >> 8;
      bytes[2 + i * 2 + 1] = code & 0xff;
    }
    expect(decodeTextBytes(bytes)).toEqual({ text: body, encoding: "utf-16be" });
  });

  it("returns empty text for BOM-only input", () => {
    expect(decodeTextBytes(new Uint8Array([0xef, 0xbb, 0xbf])).text).toBe("");
    expect(decodeTextBytes(new Uint8Array([0xff, 0xfe])).text).toBe("");
  });
});

describe("Manual Edit Pre-save Validator & Security Helpers (Section 4 & 7)", () => {
  it("separates placeholder/control-token Errors from citation/number Warnings", () => {
    const mockBlock = {
      source_text: "Given E(x) = α in 100 steps [1, 2].",
      masked_source_text: "Given {v1} in 100 steps [1, 2].",
      protected_items: [
        {
          placeholder: "{v1}",
          kind: "inline_formula" as const,
          original_text: "E(x) = α",
          bbox: null,
          font_name: null,
        },
      ],
    };

    // Missing {v1}, undefined {v99}, missing [1, 2] and 100
    const bad = validateManualEditClientSide(
      mockBlock,
      "未定義 {v99} と制御 <|plamo:tag|> を含む不正な手動訳文。"
    );
    const errorCodes = bad.errors.map((e) => e.code);
    const warnCodes = bad.warnings.map((w) => w.code);
    expect(errorCodes).toContain("CONTROL_TOKEN_RESIDUE");
    expect(errorCodes).toContain("PLACEHOLDER_MISSING");
    expect(errorCodes).toContain("PLACEHOLDER_UNDEFINED");
    expect(warnCodes).toContain("CITATION_REF_MISSING");
    expect(warnCodes).toContain("NUMERIC_VALUE_MISMATCH");

    // Valid edit
    const good = validateManualEditClientSide(
      mockBlock,
      "100ステップにおいて {v1} が与えられたとする [1, 2]。"
    );
    expect(good.errors).toHaveLength(0);
    expect(good.warnings).toHaveLength(0);
  });

  it("detects fullwidth and malformed placeholder variants via token-level NFKC without altering math text", () => {
    const mockBlock = {
      source_text: "Given 𝑎² = β and literal [v2] in 100 steps.",
      masked_source_text: "Given {v1} and literal [v2] in 100 steps.",
      protected_items: [
        {
          placeholder: "{v1}",
          kind: "inline_formula" as const,
          original_text: "𝑎² = β",
          bbox: null,
          font_name: null,
        },
      ],
    };

    const alteredCases = ["｛ｖ１｝", "｛v１｝", "{ｖ1}", "［ｖ１］", "｛　Ｖ　１　｝", "{ V 1 }"];
    for (const variant of alteredCases) {
      const rep = validateManualEditClientSide(
        mockBlock,
        `100ステップで ${variant} および literal [v2] を確認した。`
      );
      const codes = rep.errors.map((e) => e.code);
      expect(codes).toContain("PLACEHOLDER_ALTERED");
      expect(codes).toContain("PLACEHOLDER_MISSING");
    }

    // Valid placeholder + untouched Unicode math & literal [v2] from source passes cleanly
    const clean = validateManualEditClientSide(
      mockBlock,
      "100ステップで {v1}（図１、𝑎²）および [v2] を確認した。"
    );
    expect(clean.errors).toHaveLength(0);
  });

  it("enforces loopback API base URL and revokes Blob URLs after artifact download", async () => {
    expect(() => setApiBaseUrl("https://evil.example.com")).toThrow();
    expect(() => setApiBaseUrl("http://127.0.0.1:8080")).not.toThrow();
    setApiBaseUrl("");

    setInMemorySessionTokenForTest("unit-test-token");
    const createObjSpy = vi
      .spyOn(URL, "createObjectURL")
      .mockReturnValue("blob:http://127.0.0.1:5173/mock-blob-id");
    const revokeObjSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(new Uint8Array([0x25, 0x50, 0x44, 0x46]), {
        status: 200,
        headers: {
          "Content-Type": "application/pdf",
          "Content-Disposition": "attachment; filename*=UTF-8''paper.ja.pdf",
        },
      })
    );

    const res = await downloadArtifactFile("job-123", "mono_ja_pdf", "fallback.pdf");
    expect(res.filename).toBe("paper.ja.pdf");
    expect(res.revokedUrl).toBe(true);
    expect(createObjSpy).toHaveBeenCalledTimes(1);
    expect(revokeObjSpy).toHaveBeenCalledWith("blob:http://127.0.0.1:5173/mock-blob-id");

    fetchSpy.mockRestore();
    createObjSpy.mockRestore();
    revokeObjSpy.mockRestore();
    expect(PIPELINE_STAGES_13).toHaveLength(13);
  });

  it("builds sanitized suggested artifact filenames cleanly", () => {
    expect(
      buildSuggestedArtifactFilename("paper_v1.pdf", "doc-1", "mono_ja_pdf")
    ).toBe("paper_v1.ja.pdf");
    expect(
      buildSuggestedArtifactFilename("C:\\Users\\alice\\bad:name?.pdf", "doc-1", "dual_bilingual_pdf")
    ).toBe("bad_name_.dual.pdf");
    expect(
      buildSuggestedArtifactFilename(null, "doc-fallback", "validation_report_json")
    ).toBe("doc-fallback.report.json");
  });

  it("saves artifacts via showSaveFilePicker, aborts cleanly on cancel, and falls back to native dialog or blob download", async () => {
    setApiBaseUrl("");
    setInMemorySessionTokenForTest("unit-test-token");
    const winObj = window as unknown as { showSaveFilePicker?: unknown };

    try {
      // 1. Tier 1: File System Access API success (verifies WebIDL `this === window` binding)
      const writtenChunks: unknown[] = [];
      let closed = false;
      const pickerSpy = vi.fn(async function (this: unknown, _options?: unknown) {
        if (this !== window) {
          throw new TypeError("Illegal invocation");
        }
        return {
          name: "custom_output.ja.pdf",
          createWritable: async () => ({
            write: async (data: unknown) => {
              writtenChunks.push(data);
            },
            close: async () => {
              closed = true;
            },
          }),
        };
      });
      winObj.showSaveFilePicker = pickerSpy;

      const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
        new Response(new Uint8Array([0x25, 0x50, 0x44, 0x46]), {
          status: 200,
          headers: {
            "Content-Type": "application/pdf",
            "Content-Disposition": "attachment; filename*=UTF-8''paper.ja.pdf",
          },
        })
      );

      const t1 = await saveArtifactWithPicker("job-1", "mono_ja_pdf", "paper.ja.pdf");
      expect(pickerSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          id: "paperbridge-artifact-save",
          suggestedName: "paper.ja.pdf",
          startIn: "downloads",
        })
      );
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/jobs/job-1/artifacts/mono_ja_pdf/download",
        expect.objectContaining({
          method: "GET",
          headers: { "X-PaperBridge-Token": "unit-test-token" },
        })
      );
      expect(writtenChunks).toHaveLength(1);
      expect(closed).toBe(true);
      expect(t1).toEqual({
        canceled: false,
        filename: "custom_output.ja.pdf",
        savedPath: null,
        byteSize: 4,
        method: "file_picker",
        revokedUrl: false,
      });

      // 2. Tier 1: AbortError stops immediately without calling fetch or native dialog
      fetchSpy.mockClear();
      winObj.showSaveFilePicker = vi
        .fn()
        .mockRejectedValue(new DOMException("User aborted", "AbortError"));
      const t1Cancel = await saveArtifactWithPicker("job-1", "mono_ja_pdf", "paper.ja.pdf");
      expect(t1Cancel.canceled).toBe(true);
      expect(t1Cancel.method).toBe("file_picker");
      expect(fetchSpy).not.toHaveBeenCalled();

      // 3. Tier 1 SecurityError falls back to Tier 2 native dialog
      winObj.showSaveFilePicker = vi
        .fn()
        .mockRejectedValue(new DOMException("Blocked by policy", "SecurityError"));
      fetchSpy.mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            canceled: false,
            saved_path: "D:\\Papers\\paper.ja.pdf",
            filename: "paper.ja.pdf",
            byte_size: 4096,
            sha256_hash: "abc",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
      const t2FromSec = await saveArtifactWithPicker("job-1", "mono_ja_pdf", "paper.ja.pdf");
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/jobs/job-1/artifacts/mono_ja_pdf/save-as",
        expect.objectContaining({ method: "POST" })
      );
      expect(t2FromSec).toEqual({
        canceled: false,
        filename: "paper.ja.pdf",
        savedPath: "D:\\Papers\\paper.ja.pdf",
        byteSize: 4096,
        method: "native_dialog",
        revokedUrl: false,
      });

      // 4. Tier 2 native dialog cancel when showSaveFilePicker is absent
      delete winObj.showSaveFilePicker;
      fetchSpy.mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            canceled: true,
            saved_path: null,
            filename: null,
            byte_size: 0,
            sha256_hash: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        )
      );
      const t2Cancel = await saveArtifactWithPicker("job-1", "mono_ja_pdf", "paper.ja.pdf");
      expect(t2Cancel.canceled).toBe(true);
      expect(t2Cancel.method).toBe("native_dialog");

      // 5. Tier 2 HTTP 501 falls back to Tier 3 Blob download
      const createObjSpy = vi
        .spyOn(URL, "createObjectURL")
        .mockReturnValue("blob:http://127.0.0.1:5173/fallback-blob");
      const revokeObjSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
      fetchSpy
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ detail: "Not implemented" }), {
            status: 501,
            headers: { "Content-Type": "application/json" },
          })
        )
        .mockResolvedValueOnce(
          new Response(new Uint8Array([0x25, 0x50, 0x44, 0x46]), {
            status: 200,
            headers: {
              "Content-Type": "application/pdf",
              "Content-Disposition": "attachment; filename*=UTF-8''paper.ja.pdf",
            },
          })
        );
      const t3 = await saveArtifactWithPicker("job-1", "mono_ja_pdf", "paper.ja.pdf");
      expect(t3).toEqual({
        canceled: false,
        filename: "paper.ja.pdf",
        savedPath: null,
        byteSize: 4,
        method: "blob_download",
        revokedUrl: true,
      });
      expect(revokeObjSpy).toHaveBeenCalledWith("blob:http://127.0.0.1:5173/fallback-blob");
      expect(ApiHttpError).toBeDefined();

      createObjSpy.mockRestore();
      revokeObjSpy.mockRestore();
      fetchSpy.mockRestore();
    } finally {
      delete winObj.showSaveFilePicker;
    }
  });
});
