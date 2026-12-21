import { randomUUID } from "node:crypto";
import {
  constants as fsConstants,
  closeSync,
  fstatSync,
  fsyncSync,
  lstatSync,
  mkdirSync,
  openSync,
  readSync,
  realpathSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import path from "node:path";

export const MAX_SPEC_BYTES = 4 * 1024 * 1024;
export const MAX_TEXT_FIELD_LEN = 512 * 1024;
export const MAX_LABEL_FIELD_LEN = 4096;

export const SAFE_IDENT_RE = /^[A-Za-z0-9_-]+$/;
export const SAFE_STATE_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

export const FORBIDDEN_KEYS = new Set<string>([
  "eval",
  "exec",
  "command",
  "cmd",
  "shell",
  "script",
  "code",
  "handler",
  "onClick",
  "__proto__",
  "constructor",
  "prototype",
  "hasOwnProperty",
  "isPrototypeOf",
  "propertyIsEnumerable",
  "toLocaleString",
  "toString",
  "valueOf",
  "__defineGetter__",
  "__defineSetter__",
  "__lookupGetter__",
  "__lookupSetter__",
]);

export function isSafeIdentifier(val: unknown): val is string {
  return typeof val === "string" && SAFE_IDENT_RE.test(val) && !FORBIDDEN_KEYS.has(val);
}

export function isSafeStateName(val: unknown): val is string {
  return (
    typeof val === "string" &&
    SAFE_STATE_NAME_RE.test(val) &&
    !val.includes("..") &&
    val !== "." &&
    val !== ".."
  );
}

// OSC (ESC ] ... BEL/ST/EOL), DCS/APC/PM/SOS (ESC P/_/^/X or 8-bit C1 equivalents)
const OSC_RE = /\x1b\][^\x07\x1b\x9c\r\n]*(?:\x07|\x1b\\|\x9c|(?=[\r\n])|$)/g;
const C1_OSC_RE = /\x9d[^\x07\x1b\x9c\r\n]*(?:\x07|\x1b\\|\x9c|(?=[\r\n])|$)/g;
const STRING_ESC_RE = /(?:\x1b[P_^X]|[\x90\x9e\x9f])[\s\S]*?(?:\x07|\x1b\\|\x9c|$)/g;
// ECMA-48 parameter, intermediate and final bytes must stay disjoint.
const CSI_RE = /(?:\x1b\[|\x9b)[\x30-\x3f]*[\x20-\x2f]*[\x40-\x7e]/g;
// Remaining 2/3-byte ESC sequences and dangling ESC
const ESC_SHORT_RE = /\x1b[ -/]*[0-~]/g;
// C0 control chars except \n (0x0A) and \t (0x09), plus DEL (0x7F) and C1 (0x80-0x9F)
const CONTROL_RE = /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g;
// BiDi directional overrides, embeddings, isolates, and directional marks
const BIDI_RE = /[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

export interface SanitizeTextOptions {
  singleLine?: boolean;
  keepTabs?: boolean;
}

/**
 * Strip ANSI/OSC/CSI/DCS/APC terminal escape sequences, control characters,
 * NUL bytes, CR tricks, and Unicode BiDi override/isolate controls.
 */
export function stripTerminalEscapes(raw: string, opts: SanitizeTextOptions = {}): string {
  if (typeof raw !== "string" || raw.length === 0) return "";
  let cleaned = raw
    .replace(/\r\n/g, "\n")
    .replace(/[\r\u2028\u2029]/g, "\n")
    .replace(OSC_RE, "")
    .replace(C1_OSC_RE, "")
    .replace(STRING_ESC_RE, "")
    .replace(CSI_RE, "")
    .replace(ESC_SHORT_RE, "")
    .replace(/\x1b/g, "")
    .replace(CONTROL_RE, "")
    .replace(BIDI_RE, "");

  if (opts.singleLine) {
    cleaned = cleaned.replace(/[\n\t]+/g, " ");
  } else if (!opts.keepTabs) {
    cleaned = cleaned.replace(/\t/g, "  ");
  }
  return cleaned;
}

export function clampString(raw: string, maxLen: number): string {
  return raw.length <= maxLen ? raw : raw.slice(0, maxLen);
}

export interface BoundedFileReadResult {
  text: string;
  ino: number;
  mtimeMs: number;
  size: number;
}

function readBoundedFd(fd: number, maxBytes: number, label: string): string {
  const chunks: Buffer[] = [];
  let total = 0;
  const chunk = Buffer.allocUnsafe(65536);
  while (true) {
    let n = 0;
    try {
      n = readSync(fd, chunk, 0, chunk.length, null);
    } catch (err) {
      const code = (err as NodeJS.ErrnoException | null)?.code;
      if (code === "EINTR") continue;
      throw err;
    }
    if (n === 0) break;
    total += n;
    if (total > maxBytes) {
      throw new Error(`${label} exceeds ${maxBytes} byte limit`);
    }
    chunks.push(Buffer.from(chunk.subarray(0, n)));
  }
  const buf = Buffer.concat(chunks, total);
  return new TextDecoder("utf-8", { fatal: true }).decode(buf);
}

/**
 * Read a regular UTF-8 file safely with non-blocking open, size bound, and strict UTF-8 decoding.
 */
export function readBoundedUtf8File(
  filePath: string,
  maxBytes: number = MAX_SPEC_BYTES,
  options: { rejectSymlink?: boolean } = {}
): BoundedFileReadResult {
  const lst = lstatSync(filePath);
  if (options.rejectSymlink && lst.isSymbolicLink()) {
    throw new Error(`Refusing symlink file: ${filePath}`);
  }
  const openFlags =
    fsConstants.O_RDONLY | (typeof fsConstants.O_NONBLOCK === "number" ? fsConstants.O_NONBLOCK : 0);
  const fd = openSync(filePath, openFlags);
  try {
    const fst = fstatSync(fd);
    if (!fst.isFile()) {
      throw new Error(`Spec path must be a regular file: ${filePath}`);
    }
    if (fst.size > maxBytes) {
      throw new Error(`Spec file exceeds ${maxBytes} byte limit (${fst.size} bytes)`);
    }
    const text = readBoundedFd(fd, maxBytes, "Spec file");
    return { text, ino: Number(fst.ino), mtimeMs: fst.mtimeMs, size: fst.size };
  } finally {
    closeSync(fd);
  }
}

/**
 * Read UTF-8 stdin strictly up to `maxBytes`.
 */
export function readBoundedUtf8Stdin(maxBytes: number = MAX_SPEC_BYTES): string {
  return readBoundedFd(0, maxBytes, "Stdin spec");
}

function resolveOutputPath(filePath: string): string {
  const resolved = path.resolve(filePath);
  // macOS exposes its system temp directories through /var and /tmp.
  // Use the physical path only for those two known system aliases.
  if (process.platform === "darwin") {
    for (const alias of ["/var", "/tmp"]) {
      if (resolved.startsWith(alias + "/") && realpathSync(alias) === "/private" + alias) {
        return "/private" + resolved;
      }
    }
  }
  return resolved;
}

/**
 * Atomically write a UTF-8 file after checking byte bounds and rejecting symlinks.
 */
export function writeAtomicUtf8File(
  filePath: string,
  content: string,
  maxBytes: number = MAX_SPEC_BYTES
): void {
  const bytes = Buffer.byteLength(content, "utf8");
  if (bytes > maxBytes) {
    throw new Error(`Payload exceeds ${maxBytes} byte limit (${bytes} bytes)`);
  }
  const resolved = resolveOutputPath(filePath);
  const parent = path.dirname(resolved);
  let dir = path.parse(parent).root;
  for (const part of parent.slice(dir.length).split(path.sep)) {
    dir = path.join(dir, part);
    if (lstatSync(dir, { throwIfNoEntry: false })?.isSymbolicLink()) {
      throw new Error(`Refusing symlink output directory: ${dir}`);
    }
  }
  const lst = lstatSync(resolved, { throwIfNoEntry: false });
  if (lst) {
    if (lst.isSymbolicLink()) {
      throw new Error(`Refusing symlink output file: ${resolved}`);
    }
    if (lst.isDirectory()) {
      throw new Error(`Output path is a directory: ${resolved}`);
    }
  }
  mkdirSync(parent, { recursive: true });
  const tmpPath = path.join(parent, `.${randomUUID()}.tmp`);
  const fd = openSync(tmpPath, "wx", 0o600);
  try {
    try {
      writeFileSync(fd, content, "utf8");
      fsyncSync(fd);
    } finally {
      closeSync(fd);
    }
    renameSync(tmpPath, resolved);
  } catch (err) {
    try {
      unlinkSync(tmpPath);
    } catch {
      // Ignore temp cleanup errors
    }
    throw err;
  }
}
