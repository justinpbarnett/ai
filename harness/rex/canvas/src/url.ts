/**
 * Strict URL validation and safe template checks for open_url actions.
 */

const TEMPLATE_TOKEN_RE = /\{\{([^{}]+)\}\}/g;
const SAFE_TEMPLATE_PATH_RE = /^(form\.[A-Za-z0-9_]+|selected\.[A-Za-z0-9_-]+\.[A-Za-z0-9_]+)$/;
const CONTROL_OR_WS_RE = /[\x00-\x20\x7f]/;
const SHELL_META_RE = /[`$;|]|&&|\$\(/;

export function hasControlOrShellMeta(raw: string): string | null {
  if (CONTROL_OR_WS_RE.test(raw)) {
    return "URL must not contain spaces or control characters";
  }
  if (SHELL_META_RE.test(raw)) {
    return "URL contains disallowed shell metacharacters";
  }
  return null;
}

/**
 * Validate a fully-resolved URL for `rex open`.
 * Permits ONLY http:// and https:// with a non-empty hostname and no shell metacharacters.
 */
export function validateOpenUrl(raw: string): { ok: true; url: string } | { ok: false; error: string } {
  if (typeof raw !== "string") {
    return { ok: false, error: "URL must be a string" };
  }
  const trimmed = raw.trim();
  if (!trimmed) {
    return { ok: false, error: "URL must not be empty" };
  }
  if (trimmed !== raw) {
    return { ok: false, error: "URL must not have leading or trailing whitespace" };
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
  return { ok: true, url: parsed.toString() };
}

/**
 * Validate an `open_url` string at schema validation time.
 * Allows `{{form.*}}` / `{{selected.*.*}}` templates while rejecting unsafe schemes and shell metacharacters.
 */
export function validateOpenUrlSpec(raw: string): { ok: true } | { ok: false; error: string } {
  if (typeof raw !== "string" || !raw.trim()) {
    return { ok: false, error: "open_url.url must be a non-empty string" };
  }
  if (CONTROL_OR_WS_RE.test(raw)) {
    return { ok: false, error: "open_url.url must not contain spaces or control characters" };
  }

  const tokens: string[] = [];
  let stripped = "";
  let lastIndex = 0;
  for (const match of raw.matchAll(TEMPLATE_TOKEN_RE)) {
    const start = match.index ?? 0;
    const path = match[1]?.trim() ?? "";
    if (!SAFE_TEMPLATE_PATH_RE.test(path)) {
      return {
        ok: false,
        error: `Invalid template reference '{{${path}}}' in open_url.url`,
      };
    }
    tokens.push(path);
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

  // If the URL has a literal scheme prefix before a template, verify it is http:// or https://.
  if (raw.includes(":") && !raw.startsWith("{{")) {
    const schemeMatch = /^([A-Za-z][A-Za-z0-9+.-]*):/.exec(raw);
    if (schemeMatch) {
      const scheme = schemeMatch[1]!.toLowerCase();
      if (scheme !== "http" && scheme !== "https") {
        return {
          ok: false,
          error: `Disallowed URL scheme '${scheme}:' (only http:// and https:// are allowed)`,
        };
      }
    }
  }

  return { ok: true };
}
