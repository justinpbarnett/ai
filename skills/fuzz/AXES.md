# Fuzzing Playbook and Audit Axes

Reference for Step 2 of `/fuzz`. Combine active probing with all four static audit axes.

## Active fuzzing playbook

Run against isolated local fixtures, ephemeral temp dirs, and mocked external endpoints.

### Adversarial input corpus

Feed these classes through CLI flags/args/stdin, HTTP/RPC params/headers/bodies, file parsers, config loaders, serializers, and UI inputs:

- **Boundaries & emptiness**: `""`, whitespace-only, `0`, `-0`, `-1`, `NaN`, `Infinity`, `MAX_INT`/`MIN_INT`, `2^31`, `2^53+1`, empty arrays/objects, single-element vs huge collections, missing required keys, extra unexpected keys, duplicate JSON keys.
- **Encoding & string traps**: invalid UTF-8 byte sequences, NUL (`\x00`), CRLF vs LF, BOM, RTL override / homoglyphs, emoji / surrogate pairs, overlong strings (100KB–10MB), ANSI escape sequences, leading/trailing spaces, regex catastrophic backtracking (`(a+)+$` with `aaaa...!`).
- **Injection & traversal**: `' OR 1=1 --`, `$(id)`, `` `id` ``, `; ls`, `{{7*7}}`, `${7*7}`, `<script>alert(1)</script>`, `../../../etc/passwd`, `..\\..\\windows\\win.ini`, URL-encoded `%2e%2e%2f`, symlinks escaping root, `file://`, `http://169.254.169.254/`, `http://127.0.0.1`, DNS rebinding / IPv6 `[::1]` / decimal IP SSRF forms, `__proto__` / `constructor` / `prototype` pollution keys.
- **State, timing & faults**: out-of-order lifecycle calls (use-before-init, double-close, double-submit, replay expired token), concurrent parallel mutations on the same resource, partial writes / truncated files / corrupted JSON/DB state, `SIGINT`/cancellation mid-operation, zero-byte and read-only files, simulated slow/500/timeout upstream responses, clock skew / DST / leap-year / UTC-vs-local timestamps.
- **Resource exhaustion**: deeply nested JSON/XML/YAML (1,000+ levels), billion-laughs / YAML anchors, huge Content-Length or chunked bodies, zip-slip / high compression ratio archives, unbounded pagination (`limit=999999999`, `offset=-1`).

### Automated fuzzers and scanners (run whatever fits the stack)

- **Go**: `go test -race ./...`, `go test -fuzz=. -fuzztime=30s ./...`, `go vet ./...`, `golangci-lint run`, `govulncheck ./...`, `gosec ./...`.
- **Rust**: `cargo clippy --all-targets -- -D warnings`, `cargo test`, `cargo audit`, `cargo deny check`, `cargo fuzz` / `proptest` / `miri`.
- **TypeScript / JS**: `tsc --noEmit`, `eslint` / `biome`, `npm audit` / `pnpm audit`, `fast-check` harnesses, prototype-pollution & schema-boundary probes.
- **Python**: `ruff check`, `mypy` / `pyright`, `bandit -r .`, `pip-audit`, `hypothesis` harnesses, `pytest -W error`.
- **Polyglot**: `semgrep --config auto`, `trivy fs .`, `gitleaks detect`, `shellcheck` (for `.sh`), `actionlint` (for GitHub Actions), `hadolint` (for Dockerfiles), `sqlfluff`.

If a scanner is missing, note the gap and cover its class manually in the static audit.

---

## The four adversarial audit axes

### Axis 1 — Bugs & Correctness

- Unchecked nulls/nil/None/undefined, unsafe casts/type assertions, ignored return values or swallowed errors (`catch {}`, `except Exception: pass`, `_ = err`).
- Off-by-one bounds, integer overflow/underflow, floating-point equality or currency math in float, silent truncation.
- State corruption on partial failure (non-atomic multi-step writes, missing transactions/rollbacks, stale caches).
- Concurrency hazards: shared mutable state, TOCTOU file/permission checks, missing locks or lock-order inversion, goroutine/promise/task leaks, unhandled promise rejections, fire-and-forget async errors.
- Resource leaks: unclosed files, sockets, DB connections, iterators, timers, event listeners, subprocess zombies.
- Contract mismatches: callers assuming sorted/unique/non-empty results, wrong error types/status codes, subtle mutation of caller-owned objects, encoding/timezone/case-sensitivity mismatches.

### Axis 2 — Security & Trust Boundaries

- **Authn & Authz**: missing auth middleware on routes/RPCs, broken object-level authorization (IDOR—missing tenant/owner scoping on queries), privilege escalation, client-trusted roles/IDs, weak session/JWT validation (`alg: none`, missing `iss`/`aud`/`exp`, non-constant-time secret compare).
- **Injection**: SQL/NoSQL string formatting, shell/exec calls with interpolated input (`shell=True`, `exec`, `sh -c`), unsafe template rendering, XSS (`innerHTML`, `dangerouslySetInnerHTML`, unescaped HTML/SVG), path traversal (`path.join` without canonical prefix check, symlink escape), SSRF (unvalidated outbound URLs/redirects), unsafe deserialization (`pickle`, `yaml.load`, `eval`, `Function`).
- **Data & Secrets**: hardcoded secrets/tokens/keys, secrets or PII written to logs/traces/error responses/URLs, stack traces or internal details leaked to callers, overly broad CORS (`*` with credentials), missing CSRF/SameSite/security headers.
- **Crypto & Randomness**: `Math.random()` / non-CSPRNG for tokens/IDs/nonces, ECB mode, reused IVs/nonces, weak hashes (MD5/SHA1 for passwords/signatures), unverified TLS (`rejectUnauthorized: false`, `verify=False`, `InsecureSkipVerify`).
- **Supply Chain & CI**: pinned-missing GitHub Actions / script injection via `${{ github.event.* }}`, excessive CI token permissions, vulnerable dependencies, unsafe `postinstall` or dynamic imports.

### Axis 3 — Reliability & Performance

- Missing timeouts, retries without jitter/backoff/caps, missing idempotency keys on retried writes, missing cancellation propagation (`AbortSignal`/`context.Context`).
- Unbounded memory/CPU/IO: reading entire streams/files/tables into memory, missing pagination limits, N+1 DB/API queries, missing DB indexes on hot lookup/join keys, synchronous I/O blocking an event loop.
- Non-atomic file writes (write-direct instead of temp-file + fsync + rename), crash-unsafe state files, missing graceful shutdown / drain.
- Fragile config & startup: silent fallback to insecure defaults when env vars are missing, vague panic/crash messages instead of fail-fast schema validation at boot.

### Axis 4 — Architecture, Deepening & Refactors

- **Shallow modules (deletion test)**: wrappers, helpers, or layers whose removal deletes only indirection rather than scattering real complexity.
- **Split sources of truth**: the same business rule, schema, constant, or validation duplicated across modules, frontend/backend, configs, or tests.
- **Primitive obsession & unvalidated boundaries**: raw strings/dicts/IDs passed deep through the call stack instead of parsing once at the trust boundary into validated domain types (**parse, don't validate**).
- **Illegal states representable**: boolean flags or nullable triplets that allow impossible combinations instead of discriminated unions / tagged enums / state machines.
- **Leaked seams & coupling**: circular dependencies, cross-module reach-ins to private state, god modules mixing I/O with domain logic, shotgun surgery (one conceptual change forces edits across many unrelated files).
- **Dead weight**: unreachable branches, unused exports/flags/dependencies, stale compatibility shims, misleading comments restating code.

---

## Parallel subagent brief template

When fanning out Step 2 across read-only subagents, assign each worker one axis (or one subsystem) with:

- Target repo root, scope, and baseline map from Step 1.
- Its exact section from this file.
- Prompt: *"Hunt relentlessly for real, concrete issues in your assigned axis across the target scope. Verify every suspect by reading callers and implementations—zero speculation. Return a compact list with `file:line`, `severity`, `bug_class`, `evidence` (quoted code or command output), `exploit_or_trigger` (concrete input/scenario), and `class_level_guard` (the strongest architectural, type, lint, or CI mechanism to ban this entire class). Report any files or surfaces you could not inspect."*
