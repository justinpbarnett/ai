# Permanent Prevention Hierarchy

Reference for Step 4 of `/fuzz`. Fixing one instance treats the symptom; installing a class-level guard eliminates the category permanently.

Climb as high up the four tiers as the language and repo allow. Pair behavioral bug fixes with Tier 4 tests in addition to Tier 1–3 guards.

---

## Tier 1 — Make the bug class unrepresentable (Architecture & Types)

Strongest defense: the compiler or module seam refuses the bug before a linter even runs.

| Bug class | Architectural / type guard |
|---|---|
| Unvalidated external input / primitive obsession | **Parse at the boundary** (Zod, Pydantic, Valibot, serde, Go constructors) into branded/newtype domain types; internal functions accept only parsed types. |
| Impossible state combinations | Replace loose booleans/optionals with **discriminated unions / tagged enums** and exhaustive `switch`/`match` checks. |
| Path traversal / symlink escape | Route all filesystem access through one **deep safe-path module** that resolves `realpath`, verifies root prefix containment, and rejects traversal before returning a handle. |
| SQL / command / HTML injection | Ban raw string queries/commands/HTML at the seam; expose only parameterized query builders, arg-array exec wrappers (`execFile`/list-form `subprocess.run`), or auto-escaping template types. |
| Missing authz / tenant scoping (IDOR) | Make tenant/actor context a **required parameter** of the repository/query layer (or enforce RLS / scoped DB wrapper) so unscoped queries do not compile. |
| Missing timeouts / cancellation | Require `context.Context` / `AbortSignal` / configured HTTP client wrapper with mandatory default timeouts; ban bare global `fetch`/`http.DefaultClient`/`requests.get`. |
| Duplicated business rules | Deepen into a **single source of truth** module/schema and derive types, validators, and UI/API contracts from it. |
| Non-atomic file writes | Centralize writes in one atomic-write helper (same-dir temp file → write → fsync → rename). |
| Shallow indirection / tangled seams | Inline shallow pass-through layers (deletion test) and enforce unidirectional module boundaries. |

---

## Tier 2 — Block the class statically (Linters, Type Rules & AST Checks)

When the type system cannot forbid a pattern directly, enforce it statically so violations fail fast locally and in CI.

### Tighten built-in tool configs first

- **TypeScript / JS**:
  - `tsconfig.json`: `strict: true`, `noUncheckedIndexedAccess: true`, `exactOptionalPropertyTypes: true`, `noImplicitOverride: true`, `noFallthroughCasesInSwitch: true`.
  - ESLint / Biome: `@typescript-eslint/no-floating-promises`, `no-misused-promises`, `switch-exhaustiveness-check`, `no-explicit-any`, `no-restricted-syntax` / `no-restricted-imports` / `no-restricted-properties` (e.g., ban `eval`, `innerHTML`, `dangerouslySetInnerHTML`, raw `fetch`, `child_process.exec`, `Math.random` in auth/crypto paths, cross-layer imports).
  - Security plugins: `eslint-plugin-security`, `eslint-plugin-no-unsanitized`.
- **Python**:
  - `ruff`: enable `B` (bugbear), `S` (bandit security), `E`/`F`/`W`, `UP`, `SIM`, `RET`, `DTZ` (timezone-aware datetimes), `PTH` (pathlib), `TRY`/`BLE` (no blind except), `ASYNC`, `RUF`, plus `flake8-tidy-imports.banned-api` to force safe wrappers.
  - `mypy --strict` or `pyright` strict mode.
- **Go**:
  - `golangci-lint`: enable `errcheck`, `govet` (with `shadow`), `staticcheck`, `gosec`, `bodyclose`, `sqlclosecheck`, `rowserrcheck`, `noctx`, `exhaustive`, `forbidigo` (ban raw `http.DefaultClient`, `os/exec` with `sh -c`, `math/rand` in crypto), `depguard` (enforce module boundaries).
- **Rust**:
  - `Cargo.toml` `[lints]`: deny `unwrap_used`, `expect_used` (outside tests), `panic`, `indexing_slicing`, `cast_possible_truncation`, `await_holding_lock`; add `cargo-deny` for advisories/licenses.
- **Shell / CI / Infra**:
  - `shellcheck -S warning`, `actionlint` (blocks GitHub Actions expression injection & bad permissions), `hadolint`.

### Write custom class-level rules when built-ins miss the seam

When a bug class is repo-specific (e.g., "never query `users` without `tenant_id`", "never call raw `subprocess` outside `safe_exec.py`", "never import `internal/*` across domains"), add a **small, fast, deterministic repo-local check**:

- **Semgrep rule** (`.semgrep/*.yml`) — works across almost every language for tainted flows, banned APIs, and structural patterns.
- **ESLint `no-restricted-syntax` / `no-restricted-imports`** (JS/TS) or custom AST plugin.
- **Python AST check script** (`scripts/lint_arch.py` using stdlib `ast` — zero extra dependencies!) checking imports, banned calls, missing `timeout=`, bare `except`, or architectural layer boundaries.
- **Go `depguard` / `forbidigo` / custom `go/analysis` check** or structural test using `go/parser`.
- **Architecture boundary test** (e.g., `import-linter`, `dependency-cruiser`, `archunit`, or a 30-line AST import-graph test) enforcing acyclic, unidirectional seams.

**Rule quality bar:**
- Fast (sub-second to a few seconds), zero false positives on clean code, clear remediation message naming the safe wrapper or invariant.
- Verified with a negative test (temporarily trigger or unit-test the rule on a bad snippet to prove it actually catches the bug class).

---

## Tier 3 — Enforce continuously in local gate and CI

A rule nobody runs rots immediately:

1. Wire every new linter, custom AST/Semgrep rule, type check, dependency audit, and fuzz/property test into the repo's **single local check entrypoint** (`package.json` `check`/`lint`, `justfile`, `Makefile`, `pyproject.toml`, etc.).
2. Wire the same checks into existing CI workflows (`.github/workflows/`, `.gitlab-ci.yml`, etc.) if the repo has CI, keeping local and CI commands identical so local runs predict CI.
3. Document any non-obvious architectural seam rule briefly where developers look (e.g., the custom lint error message itself, or a single line in `AGENTS.md` / `CONTRIBUTING.md` if the repo already maintains one).

---

## Tier 4 — Lock behavioral invariants with fuzz / property / boundary tests

For runtime bugs and security edge cases that static analysis alone cannot prove:

- Prefer **property-based or fuzz tests** (`hypothesis`, `fast-check`, `proptest`, `go test -fuzz`) over single hardcoded examples—test the invariant across the whole input space (round-trip preservation, monotonic bounds, authz denial for arbitrary cross-tenant IDs, parser never panics on arbitrary bytes).
- Keep regression tests focused on **observable contracts and invariants** so legitimate refactors stay cheap.
- Seed fuzz corpora with the exact minimized **red** inputs discovered in Step 3 so they run deterministically on every test run.
