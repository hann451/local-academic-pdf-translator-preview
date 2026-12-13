/**
 * Glossary TSV / CSV / JSON Parser & Validator (Section 8 & Section 11).
 *
 * Inspects each row/entry for:
 * - Insufficient columns in TSV / CSV (`< 2` columns)
 * - Unclosed or malformed CSV quotes
 * - Empty source or target term
 * - Duplicate source terms (reporting exact line/row number of the first occurrence)
 * - Invalid JSON syntax or structure
 * Returns structured preview + row-level error list so the user can review before saving.
 */

import type { GlossaryEntry } from "../types/api";

export interface GlossaryRowError {
  rowNumber: number; // 1-indexed line or array element index
  rawText: string;
  reason: string;
}

export interface GlossaryParseReport {
  detectedFormat: "tsv" | "csv" | "json";
  headerSkipped: boolean;
  entries: GlossaryEntry[];
  rowErrors: GlossaryRowError[];
  duplicateCount: number;
  validCount: number;
}

interface DelimitedRow {
  rowNumber: number;
  rawText: string;
  cols: string[];
  errorReason?: string;
}

export function parseGlossaryInput(
  rawInput: string,
  format: "tsv" | "csv" | "json" | "auto" = "auto"
): GlossaryParseReport {
  // Strip leading UTF-8 BOM so column 1 and opening quotes are never polluted on paste.
  const cleanedInput = rawInput.startsWith("\uFEFF") ? rawInput.slice(1) : rawInput;
  const trimmed = cleanedInput.trim();
  const detectedFormat: "tsv" | "csv" | "json" =
    format !== "auto"
      ? format
      : trimmed.startsWith("[") || trimmed.startsWith("{")
      ? "json"
      : cleanedInput.includes("\t")
      ? "tsv"
      : cleanedInput.includes(",")
      ? "csv"
      : "tsv";

  if (!trimmed) {
    return {
      detectedFormat,
      headerSkipped: false,
      entries: [],
      rowErrors: [
        {
          rowNumber: 1,
          rawText: "",
          reason:
            "入力が空です。TSV（原語<TAB>訳語）、CSV（原語,訳語）、またはJSON配列を入力してください。",
        },
      ],
      duplicateCount: 0,
      validCount: 0,
    };
  }

  if (detectedFormat === "json") {
    return parseJsonGlossary(trimmed);
  }
  if (detectedFormat === "csv") {
    return processDelimitedRows(parseCsvRecords(cleanedInput), "csv");
  }
  return processDelimitedRows(parseTsvRecords(cleanedInput), "tsv");
}

function parseJsonGlossary(jsonText: string): GlossaryParseReport {
  let parsed: unknown;
  try {
    parsed = JSON.parse(jsonText);
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return {
      detectedFormat: "json",
      headerSkipped: false,
      entries: [],
      rowErrors: [
        {
          rowNumber: 1,
          rawText: jsonText.slice(0, 80),
          reason: `JSON構文エラー: ${msg}`,
        },
      ],
      duplicateCount: 0,
      validCount: 0,
    };
  }

  let rawArray: unknown[] | null = null;
  if (Array.isArray(parsed)) {
    rawArray = parsed;
  } else if (
    parsed !== null &&
    typeof parsed === "object" &&
    Array.isArray((parsed as Record<string, unknown>).entries)
  ) {
    rawArray = (parsed as { entries: unknown[] }).entries;
  }

  if (!rawArray) {
    return {
      detectedFormat: "json",
      headerSkipped: false,
      entries: [],
      rowErrors: [
        {
          rowNumber: 1,
          rawText: jsonText.slice(0, 80),
          reason: "JSONは配列 `[{source, target, notes}]` または `{entries: [...]}` 形式である必要があります。",
        },
      ],
      duplicateCount: 0,
      validCount: 0,
    };
  }

  const entries: GlossaryEntry[] = [];
  const rowErrors: GlossaryRowError[] = [];
  const seenSourceRow = new Map<string, number>();
  let duplicateCount = 0;

  rawArray.forEach((item, idx) => {
    const rowNum = idx + 1;
    if (item === null || typeof item !== "object" || Array.isArray(item)) {
      rowErrors.push({
        rowNumber: rowNum,
        rawText: JSON.stringify(item),
        reason: `要素 #${rowNum} がオブジェクトではありません。`,
      });
      return;
    }
    const obj = item as Record<string, unknown>;
    const source = typeof obj.source === "string" ? obj.source.trim() : "";
    const target = typeof obj.target === "string" ? obj.target.trim() : "";
    const notes =
      typeof obj.notes === "string" && obj.notes.trim() ? obj.notes.trim() : null;

    if (!source || !target) {
      rowErrors.push({
        rowNumber: rowNum,
        rawText: JSON.stringify(item),
        reason: `要素 #${rowNum}: source（原語）または target（訳語）が空または欠落しています。`,
      });
      return;
    }

    const firstRow = seenSourceRow.get(source);
    if (firstRow !== undefined) {
      duplicateCount += 1;
      rowErrors.push({
        rowNumber: rowNum,
        rawText: `${source} -> ${target}`,
        reason: `原語 "${source}" が要素 #${firstRow} と重複しています。`,
      });
      return;
    }

    seenSourceRow.set(source, rowNum);
    entries.push({ source, target, notes });
  });

  return {
    detectedFormat: "json",
    headerSkipped: false,
    entries,
    rowErrors,
    duplicateCount,
    validCount: entries.length,
  };
}

function parseTsvRecords(tsvText: string): DelimitedRow[] {
  const lines = tsvText.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  return lines.map((line, idx) => ({
    rowNumber: idx + 1,
    rawText: line,
    cols: line.split("\t"),
  }));
}

/**
 * Character-by-character RFC 4180 CSV parser supporting quoted commas/newlines,
 * `""` escaped quotes, and CRLF / LF / CR record delimiters.
 */
function parseCsvRecords(csvText: string): DelimitedRow[] {
  const rows: DelimitedRow[] = [];
  let fields: string[] = [];
  let currentField = "";
  let state: "field_start" | "unquoted" | "quoted" | "after_quote" | "row_error" =
    "field_start";
  let recordErrorReason: string | null = null;
  let currentLine = 1;
  let recordStartLine = 1;
  let recordStartIndex = 0;

  const finishRecord = (endIndex: number) => {
    const rawText = csvText.slice(recordStartIndex, endIndex);
    if (recordErrorReason) {
      rows.push({
        rowNumber: recordStartLine,
        rawText,
        cols: [],
        errorReason: recordErrorReason,
      });
    } else {
      fields.push(currentField);
      rows.push({
        rowNumber: recordStartLine,
        rawText,
        cols: fields,
      });
    }
    fields = [];
    currentField = "";
    state = "field_start";
    recordErrorReason = null;
  };

  for (let i = 0; i < csvText.length; i += 1) {
    const ch = csvText[i];

    if (state === "row_error") {
      if (ch === "\r") {
        const endIndex = i;
        if (i + 1 < csvText.length && csvText[i + 1] === "\n") {
          i += 1;
        }
        finishRecord(endIndex);
        currentLine += 1;
        recordStartLine = currentLine;
        recordStartIndex = i + 1;
      } else if (ch === "\n") {
        finishRecord(i);
        currentLine += 1;
        recordStartLine = currentLine;
        recordStartIndex = i + 1;
      }
      continue;
    }

    if (state === "quoted") {
      if (ch === '"') {
        if (i + 1 < csvText.length && csvText[i + 1] === '"') {
          currentField += '"';
          i += 1;
        } else {
          state = "after_quote";
        }
      } else if (ch === "\r") {
        if (i + 1 < csvText.length && csvText[i + 1] === "\n") {
          i += 1;
        }
        currentField += "\n";
        currentLine += 1;
      } else if (ch === "\n") {
        currentField += "\n";
        currentLine += 1;
      } else {
        currentField += ch;
      }
      continue;
    }

    if (ch === "\r") {
      const endIndex = i;
      if (i + 1 < csvText.length && csvText[i + 1] === "\n") {
        i += 1;
      }
      finishRecord(endIndex);
      currentLine += 1;
      recordStartLine = currentLine;
      recordStartIndex = i + 1;
      continue;
    }

    if (ch === "\n") {
      finishRecord(i);
      currentLine += 1;
      recordStartLine = currentLine;
      recordStartIndex = i + 1;
      continue;
    }

    if (ch === ",") {
      fields.push(currentField);
      currentField = "";
      state = "field_start";
      continue;
    }

    if (state === "field_start") {
      if (ch === '"') {
        state = "quoted";
      } else if (ch === " " || ch === "\t") {
        // Skip leading inline whitespace before quotes (e.g. `a, "b, c"`); unquoted fields are trimmed later.
      } else {
        currentField += ch;
        state = "unquoted";
      }
    } else if (state === "after_quote") {
      if (ch === " " || ch === "\t") {
        // Allow trailing spaces/tabs before a delimiter or newline.
      } else {
        state = "row_error";
        recordErrorReason = "閉じ引用符の後に不正な文字があります。";
      }
    } else {
      currentField += ch;
    }
  }

  if (state === "quoted") {
    recordErrorReason = "引用符が閉じていません。";
    finishRecord(csvText.length);
  } else if (csvText.length > recordStartIndex || fields.length > 0 || state !== "field_start") {
    finishRecord(csvText.length);
  }

  return rows;
}

function isGlossaryHeaderRow(cols: string[]): boolean {
  const normalized = cols.map((c) => c.trim().toLowerCase());
  while (normalized.length > 0 && normalized[normalized.length - 1] === "") {
    normalized.pop();
  }
  if (normalized.length === 2) {
    const [c0, c1] = normalized;
    return (
      (c0 === "source" && c1 === "target") ||
      (c0 === "原語" && c1 === "訳語")
    );
  }
  if (normalized.length === 3) {
    const [c0, c1, c2] = normalized;
    return (
      (c0 === "source" && c1 === "target" && (c2 === "notes" || c2 === "note")) ||
      (c0 === "原語" && c1 === "訳語" && c2 === "備考")
    );
  }
  return false;
}

function processDelimitedRows(
  rows: DelimitedRow[],
  format: "tsv" | "csv"
): GlossaryParseReport {
  const entries: GlossaryEntry[] = [];
  const rowErrors: GlossaryRowError[] = [];
  const seenSourceRow = new Map<string, number>();
  let duplicateCount = 0;
  let headerSkipped = false;
  let seenFirstNonEmptyRow = false;

  const notesJoiner = format === "csv" ? ", " : "\t";
  const insufficientColsReason =
    format === "csv"
      ? "列数が不足しています（カンマ区切りで「原語,訳語」の2列以上が必要です）。"
      : "列数が不足しています（タブ区切りで「原語<TAB>訳語」の2列以上が必要です）。";

  for (const row of rows) {
    const { rowNumber, rawText, cols, errorReason } = row;

    if (errorReason) {
      seenFirstNonEmptyRow = true;
      rowErrors.push({
        rowNumber,
        rawText,
        reason: `${rowNumber}行目: ${errorReason}`,
      });
      continue;
    }

    if (cols.every((c) => !c.trim())) {
      continue;
    }

    if (!seenFirstNonEmptyRow) {
      seenFirstNonEmptyRow = true;
      if (isGlossaryHeaderRow(cols)) {
        headerSkipped = true;
        continue;
      }
    }

    if (cols.length < 2) {
      rowErrors.push({
        rowNumber,
        rawText,
        reason: `${rowNumber}行目: ${insufficientColsReason}`,
      });
      continue;
    }

    const source = cols[0].trim();
    const target = cols[1].trim();
    const noteParts = cols
      .slice(2)
      .map((c) => c.trim())
      .filter((c) => c.length > 0);
    const notes = noteParts.length > 0 ? noteParts.join(notesJoiner) : null;

    if (!source || !target) {
      rowErrors.push({
        rowNumber,
        rawText,
        reason: `${rowNumber}行目: 原語または訳語が空欄です。`,
      });
      continue;
    }

    const firstRow = seenSourceRow.get(source);
    if (firstRow !== undefined) {
      duplicateCount += 1;
      rowErrors.push({
        rowNumber,
        rawText,
        reason: `${rowNumber}行目: 原語 "${source}" が ${firstRow}行目 と重複しています。`,
      });
      continue;
    }

    seenSourceRow.set(source, rowNumber);
    entries.push({ source, target, notes });
  }

  return {
    detectedFormat: format,
    headerSkipped,
    entries,
    rowErrors,
    duplicateCount,
    validCount: entries.length,
  };
}
