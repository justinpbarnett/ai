# Shrink Gates & Protocols

Reference for `shrink_engine.py` mechanical gates, comment preservation, bug separation, and plateau escape. Consult before Lane 1 edits.

## Mechanical Gates (`shrink_engine.py gate`)

Every candidate edit is judged deterministically by `shrink_engine.py gate` against the matching `baseline["target"]`. Exit `0` = `KEEP`; exit `1` = `REVERT`. Every attempt logs the target repo's `git_head` and deltas to `.shrink/results.tsv` (`.shrink/` is excluded via the target repo's `.git/info/exclude`, keeping tracked `.gitignore` untouched).

| Gate | Mechanical Rule | Purpose |
|---|---|---|
| **Scoped format** | Formats only touched, in-lane files before measuring (`gofmt -w`, `ruff --no-cache`, `dotnet format whitespace`, `prettier --write` when configured, `rustfmt`, `shfmt`; bypass with `--skip-format`). | Eliminates whitespace/line-joining golf across languages while keeping out-of-lane files untouched and cache-free. |
| **Primary shrink** | Comment-excluded `ast_nodes` strictly decreases, OR `--allow-comment-only` lowers `comment_lines` with `ast_nodes <= baseline`, OR `--allow-split` (prod lane) reduces `files_over_400` or cuts `max_file_sloc` by >=50 with `ast_nodes <= baseline * 1.02 + 50`. | Gives zero credit for comment stripping on normal passes, tracks true structural reduction, and allows clean god-file splits without rejecting file-header boilerplate. |
| **Lane isolation** | `--lane prod` keeps test files read-only; `--lane test` keeps prod files read-only, enforces exact canonical AST/source fingerprints on `LOCKED` tests, and blocks adding skips (`[tbf].Skip`, `pytest.mark.skip`/`xfail`, `unittest.skip`, `test.skip`/`xit`, `[Fact(Skip=`, `[Ignore]`, `#[ignore]`, `markTestSkipped`, outside comments/strings). | Stops test tampering during production refactors and prod hacks or subtle `LOCKED`-test weakening during test pruning. |
| **Anti-golf** | Rejects if any modified file's `avg_ast_nodes_per_line` jumps `> +12%` with `< 2%` AST drop **in that file** (or globally), or if per-file/global `max_func_cog` or `max_nesting` increases. | Blocks syntax packing, chained ternaries, and dense one-liners without penalizing small edits in large packages. Prefer explicit guard clauses. |
| **Anti-collapse** | Rejects if `max_file_sloc` grows `> +5%` above `max(baseline, 400)`, `files_over_400` increases, or distinct modules collapse into a god file (`gini_file_sloc`). | Preserves cohesive **modules** and **locality**. Merge files only when deleting a shallow pass-through. |
| **Directive guard** | Blocks deleting protected pragma, lint, legal, generated-file, or invariant directives across the scanned target (moving a function + directive to a sibling file during a split is preserved). | Prevents silently disabling compiler, linter, or security checks without blocking clean god-file splits. |
| **Verification** | Executes `--test-cmd` (UTF-8 lossy-safe) and requires exit `0`. | Enforces green build, tests, linters, and repo invariants on every step. |

## Comment Keep-List & Self-Documenting Code

Make the code carry the meaning first (clearer names, named predicates, tighter types, helper extraction), then delete the narrating comment, section banner, history note, or commented-out dead code.

**Mechanically preserved directives (keep intact):**
- Compiler & linter pragmas: `//go:`, `//raven-lint:`, `//nolint`, `//lint:`, `# noqa`, `# type: ignore`, `# pyright:`, `#pragma warning`, `[GeneratedCode]`, `ReSharper disable`, `eslint-disable`, `biome-ignore`, `prettier-ignore`, `@ts-ignore`, `@ts-expect-error`, `@phpstan-ignore`, `@psalm-suppress`, `#[allow(`, `shellcheck disable`, shebangs (`#!`), PEP 263 encodings (`coding[:=]`).
- Legal & provenance: `SPDX`, `Copyright`, `License`, `Code generated` headers.
- Safety & contract markers: `SAFETY:`, `INVARIANT:`.

**Human-judgment keep-list (preserve unless the contract itself is removed):**
- Public **interface** doc comments consumed by doc generators, CLI `--help`, doctests, or wire/HTTP schemas.
- Concise **why** comments explaining constraints code cannot express: lock/ordering invariants, protocol quirks, workarounds, security guards cleanup might strip, or spec/CVE links.

## 2-Step Macro-Move Transactions

Strict single-step ratchets reject deepenings that temporarily add lines (extracting a shared **module** or deepening an **interface**) before deleting duplicate call sites.

1. Keep the scope bounded to one coherent hypothesis (one shared abstraction + its callers).
2. Perform Step 1 (extract/deepen) and Step 2 (migrate callers & delete duplicates) in the working tree before running `gate`.
3. Run `shrink_engine.py gate` once at transaction end against the pre-transaction `.shrink/baseline.json`.
4. On `KEEP`, commit both steps atomically and refresh `.shrink/baseline.json`. On `REVERT`, reset the entire working tree and remove any new untracked files from the transaction.

## Bug-Separation Protocol (`.shrink/bugs.md`)

Shrink commits stay strictly behavior-preserving so structural diffs remain auditable and revertible.

- **Test fails after a shrink edit:** revert immediately. Diagnose whether the edit broke behavior before retrying, keeping all test files untouched in Lane 1.
- **Latent bug or suspicious unreachable/error path uncovered:** preserve current observable behavior (leave the suspicious path intact rather than silently fixing or deleting it) and append a row to `.shrink/bugs.md`:
  ```markdown
  - `path/to/file.ext:123` — **Symptom:** <what is wrong> | **Why buggy:** <violated invariant or silent failure> | **Suggested repro:** <minimal input/test>
  ```
- **Under-tested hot module:** if critical logic lacks behavioral tests, lock current observable outputs with characterization tests in a separate prep commit before shrinking, or skip the risky module and note it in the report.

## Plateau Escape & Context Reset

Long sessions with large ledgers bias models toward timid micro-edits or style oscillation.

- **Stop triggers:** 2 consecutive passes with zero kept commits OR `< 2%` AST-node reduction **on the focused package** (never measure a 2% threshold against an entire `>10k`-SLOC repo — shard package-by-package via `scan`'s `packages` output), empty candidate queue, or `--max-iters` reached.
- **Context reset (every ~10 iterations on large targets):** launch a fresh sub-session given only:
  1. Current clean `git HEAD` and target scope.
  2. Fresh `shrink_engine.py scan <target> --top 25` output.
  3. A compact 1-line-per-attempt list of previously reverted hypotheses from `.shrink/results.tsv` so dead ends are not retried.

## CLI Reference (`scripts/shrink_engine.py`)

```bash
# 1. Baseline snapshot (adds .shrink/ to target repo's .git/info/exclude; persists lock_mode for gate)
shrink_engine.py baseline <target> [--out .shrink/baseline.json] [--lock-mode standard|minimal]

# 2. Scan metrics, package shards, ranked candidates, LOCKED tests (--deep reports unavailable_deep_tools)
shrink_engine.py scan <target> [--json] [--top N] [--deep] [--lock-mode standard|minimal]

# 3. Lane 0 deterministic modernizers & formatting (skips LOCKED tests, ruff --no-cache)
shrink_engine.py auto-fix <target> [--dry-run] [--json] [--lock-mode standard|minimal]

# 4. Deterministic keep/revert gate (exit 0=KEEP, 1=REVERT)
shrink_engine.py gate <target> --lane prod|test --baseline <json> \
  --test-cmd "<cmd>" [--allow-comment-only] [--allow-split] \
  [--hypothesis "<text>"] [--ledger .shrink/results.tsv] [--skip-format]

# 5. Summary report & plateau status from initial baseline + ledger
shrink_engine.py report <target> --baseline .shrink/initial.json \
  [--ledger .shrink/results.tsv] [--json]

# 6. Descartes extreme mutation check (exit 0=KILLED, 1=SURVIVED, 2=ERROR)
shrink_engine.py mutate-check <file> --func <name> --test-cmd "<cmd>" \
  [--timeout 120] [--json]
```
