/**
 * Text file decoder for Glossary Import
 * (UTF-8, UTF-8 with BOM, UTF-16LE/BE with BOM, and Shift_JIS/CP932).
 */

export type DetectedTextEncoding =
  | "utf-8"
  | "utf-8-bom"
  | "utf-16le"
  | "utf-16be"
  | "shift_jis";

export interface DecodedTextResult {
  text: string;
  encoding: DetectedTextEncoding;
}

/**
 * Decode raw file bytes into text while detecting UTF-8 BOM, UTF-16 BOM
 * (Excel "Unicode テキスト" = UTF-16LE), UTF-8, or Shift_JIS.
 */
export function decodeTextBytes(bytes: Uint8Array): DecodedTextResult {
  if (bytes.length >= 2 && bytes[0] === 0xff && bytes[1] === 0xfe) {
    const text = new TextDecoder("utf-16le").decode(bytes.subarray(2));
    return { text, encoding: "utf-16le" };
  }
  if (bytes.length >= 2 && bytes[0] === 0xfe && bytes[1] === 0xff) {
    const text = new TextDecoder("utf-16be").decode(bytes.subarray(2));
    return { text, encoding: "utf-16be" };
  }

  if (
    bytes.length >= 3 &&
    bytes[0] === 0xef &&
    bytes[1] === 0xbb &&
    bytes[2] === 0xbf
  ) {
    const withoutBom = bytes.subarray(3);
    const text = new TextDecoder("utf-8").decode(withoutBom);
    return { text, encoding: "utf-8-bom" };
  }

  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
    return { text, encoding: "utf-8" };
  } catch {
    const text = new TextDecoder("shift_jis").decode(bytes);
    return { text, encoding: "shift_jis" };
  }
}

async function readFileAsArrayBuffer(file: File): Promise<ArrayBuffer> {
  if (typeof file.arrayBuffer === "function") {
    return file.arrayBuffer();
  }
  return new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (reader.result instanceof ArrayBuffer) {
        resolve(reader.result);
      } else {
        reject(new Error("ファイルを ArrayBuffer として読み込めませんでした。"));
      }
    };
    reader.onerror = () => {
      reject(reader.error ?? new Error("ファイルの読み込みに失敗しました。"));
    };
    reader.readAsArrayBuffer(file);
  });
}

/**
 * Read a browser File as ArrayBuffer and decode its text encoding.
 */
export async function decodeTextFile(file: File): Promise<DecodedTextResult> {
  const buffer = await readFileAsArrayBuffer(file);
  return decodeTextBytes(new Uint8Array(buffer));
}
