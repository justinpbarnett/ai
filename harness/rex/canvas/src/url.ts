/**
 * Strict URL validation and safe template checks for open_url actions.
 */

import { FORBIDDEN_KEYS } from "./sanitize.ts";

export const MAX_URL_LENGTH = 4096;

const TEMPLATE_TOKEN_RE = /\{\{([^{}]+)\}\}/g;
const SAFE_TEMPLATE_PATH_RE = /^(form\.[A-Za-z0-9_-]+|selected\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)$/;
const CONTROL_OR_WS_RE = /[\x00-\x20\x7f-\x9f\s\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/;
const SHELL_META_RE = /[`$;|]|&&|\$\(/;

export function hasControlOrShellMeta(raw: string): string | null {
  if (CONTROL_OR_WS_RE.test(raw)) {
    return "URL must not contain spaces, control characters, or BiDi overrides";
  }
  if (SHELL_META_RE.test(raw)) {
    return "URL contains disallowed shell metacharacters";
  }
  return null;
}

function isSafeTemplatePath(pathSpec: string): boolean {
  if (!SAFE_TEMPLATE_PATH_RE.test(pathSpec)) return false;
  return !pathSpec.split(".").some((part) => FORBIDDEN_KEYS.has(part));
}

/**
 * Validate a fully-resolved URL for `rex open`.
 * Permits ONLY http:// and https:// with a non-empty hostname and no shell/flag smuggling.
 */
export function validateOpenUrl(raw: string): { ok: true; url: string } | { ok: false; error: string } {
  if (typeof raw !== "string") {
    return { ok: false, error: "URL must be a string" };
  }
  if (raw.length > MAX_URL_LENGTH) {
    return { ok: false, error: `URL exceeds ${MAX_URL_LENGTH} character limit` };
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: false, error: "URL must not be empty" };
  }
  if (trimmed !== raw) {
    return { ok: false, error: "URL must not have leading or trailing whitespace" };
  }
  if (trimmed.startsWith("-")) {
    return { ok: false, error: "URL must not start with '-'" };
  }
  const metaErr = hasControlOrShellMeta(trimmed);
  if (metaErr) {
    return { ok: false, error: metaErr };
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return { ok: false, error: `Invalid URL '${trimmed}'` };
  }

  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return {
      ok: false,
      error: `Disallowed URL scheme '${parsed.protocol}' (only http:// and https:// are allowed)`,
    };
  }
  if (!parsed.hostname) {
    return { ok: false, error: "URL must include a non-empty hostname" };
  }
  if (parsed.username !== "" || parsed.password !== "") {
    return { ok: false, error: "URL must not include embedded credentials" };
  }

  const normalized = parsed.toString();
  const postErr = hasControlOrShellMeta(normalized);
  if (postErr) {
    return { ok: false, error: postErr };
  }
  return { ok: true, url: normalized };
}

/**
 * Validate an `open_url` string at schema validation time.
 * Allows `{{form.*}}` / `{{selected.*.*}}` templates while rejecting unsafe schemes,
 * leading-hyphen flag smuggling, and shell metacharacters.
 */
export function validateOpenUrlSpec(raw: string): { ok: true } | { ok: false; error: string } {
  if (typeof raw !== "string" || !raw.trim()) {
    return { ok: false, error: "open_url.url must be a non-empty string" };
  }
  if (raw.length > MAX_URL_LENGTH) {
    return { ok: false, error: `open_url.url exceeds ${MAX_URL_LENGTH} character limit` };
  }
  if (raw.startsWith("-")) {
    return { ok: false, error: "open_url.url must not start with '-'" };
  }
  if (CONTROL_OR_WS_RE.test(raw)) {
    return {
      ok: false,
      error: "open_url.url must not contain spaces, control characters, or BiDi overrides",
    };
  }

  const tokens: string[] = [];
  let stripped = "";
  let lastIndex = 0;
  for (const match of raw.matchAll(TEMPLATE_TOKEN_RE)) {
    const start = match.index ?? 0;
    const refPath = match[1]?.trim() ?? "";
    if (!isSafeTemplatePath(refPath)) {
      return {
        ok: false,
        error: `Invalid template reference '{{${refPath}}}' in open_url.url`,
      };
    }
    tokens.push(refPath);
    stripped += raw.slice(lastIndex, start);
    lastIndex = start + match[0].length;
  }
  stripped += raw.slice(lastIndex);

  if (SHELL_META_RE.test(stripped)) {
    return { ok: false, error: "open_url.url contains disallowed shell metacharacters" };
  }

  if (tokens.length === 0) {
    const res = validateOpenUrl(raw);
    return res.ok ? { ok: true } : { ok: false, error: res.error };
  }

  // Literal prefix before any template must begin with http:// or https://
  if (!raw.startsWith("{{") && !/^https?:\/\//i.test(raw)) {
    return {
      ok: false,
      error: "open_url.url must use http:// or https:// (or start with a safe template)",
    };
  }

  return { ok: true };
}
