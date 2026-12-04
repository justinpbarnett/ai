# Business-Rule Test Pruning Rubric

Reference for Lane 2 (runs **LAST**, after production code is finalized and verified green, with production files **READ-ONLY**).

**Core rule:** A test earns its keep by protecting an observable business rule, contract, invariant, security property, or bug regression while resisting internal refactoring (`Value = RegressionProtection × RefactorResistance`). Prune tests whose value is zero on either axis.

## 1. Hard `LOCKED` Allowlist (Never Prune)

The scanner matches against **full relative paths**, test names, and test bodies/comments, tagging matches `LOCKED` with exact canonical AST/source fingerprints. `shrink_engine.py gate --lane test` auto-reverts any diff that deletes, skips (`[tbf].Skip(f|Now)?`, `skip`/`xfail`), or weakens a `LOCKED` test:

- **Invariants & architectural lints:** `invariantlint`, `*invariant*` (`*_invariant_test.go`, `test_invariants.py`), policy/fitness/compliance suites.
- **Fuzz & property-based tests:** `*_fuzz_test.go`, Go `Fuzz*` (`*testing.F`), `testdata/fuzz/`, `@given` (Hypothesis), `fc.assert` (fast-check), `rapid.Check`, `testing/quick`, `FsCheck` / `Prop.ForAll` (C#), `proptest!` / `quickcheck!` (Rust).
- **Security, hardening & CVE regressions:** full paths, test names, or inline comments matching `security|auth|authz|authn|rbac|acl|csrf|xss|sqli|ssrf|injection|crypto|cve|ghsa|bypass|tamper|exploit|bounty|regression|hardening|sanitiz` or citing `CVE-` / `GHSA-` / issue IDs.
- **Contracts, migrations & concurrency:** wire/OpenAPI/proto compatibility tests, DB migration tests, and `concurrent|concurrency|race` stress tests.
- **Explicit opt-in & security-repo calibration (`--lock-mode minimal`):** Any test annotated with `// shrink:lock` or `# shrink:lock` is always `LOCKED`. On security/auth/compliance repos where domain words (`auth`, `sanitiz`, `scope`, `bounty`, etc.) falsely lock >40% of normal unit tests, pass `--lock-mode minimal` at `baseline`/`scan` so only fuzz, invariant, property-based, `CVE-`/`GHSA-`, and `shrink:lock` tests stay locked while non-trivial domain tests remain guarded by the 3-question gate + `mutate-check`.

## 2. Deterministic Candidate Flags (`shrink_engine.py scan`)

Start from the scanner's deterministic flags on test files rather than guessing:

- `LOCKED` — protected suite; leave untouched.
- **Zero/weak assertions** — test has `0` assertions/failures, or only `err == nil` with no observable state/output check.
- **Mock-heavy interaction** — `>= 2` mocks with `0` state assertions, mock setup `> 50%` of test lines, or call-order/count assertions (`EXPECT()`, `assert_called_*`, `toHaveBeenCalledWith`) without state checks.
- **Private-coupling / white-box mirror** — same-package unexported-only calls (`package foo`), Python `_private` calls, or reflection probes (`reflect.`, `getattr`, `setattr`).
- **Trivial target** — target function has cyclomatic complexity `== 1` and `<= 3` statements (getters, setters, 1-line pass-through wrappers, DTO constructors).
- **Sibling clones (`CONSOLIDATE`)** — normalized AST/token similarity `> 0.75` across sibling tests hitting the same **interface**. Route to `CONSOLIDATE`, not `DELETE`.

## 3. Three-Way Triage (`KEEP` / `CONSOLIDATE` / `DELETE`)

| Disposition | Criteria |
|---|---|
| **`KEEP`** | Asserts an observable public **interface**, domain rule, state transition, boundary, or error mode on non-trivial logic (CC `>= 2`); survives internal refactor with zero test edits; guards a real bug regression or critical integration flow; or uniquely kills a non-arid mutant. Interaction assertions stay **only** when the side effect itself is the requirement (e.g., charge once, notify once). |
| **`CONSOLIDATE`** | Copy-pasted sibling tests exercising the same **interface** with varying inputs. Merge into table-driven tests (`[]struct` + `t.Run` in Go, `@pytest.mark.parametrize` in Python, `[Theory]` + `[InlineData]` / `[TestCase]` in C#, `test.each` in TS/JS), preserving every distinct input/output vector and edge case. |
| **`DELETE`** | (1) Change-detector / interaction-mock tests asserting internal wiring; (2) tautological or formula-mirror tests; (3) trivial accessor / pass-through tests; (4) redundant white-box / private mirrors already covered through the public **interface** (keep only if complex unexported logic is unreachable publicly); (5) assertion-free coverage padders or brittle internal log/prose assertions; (6) strict semantic duplicates killing 0 unique mutants; (7) orphan tests for dead code deleted in Lane 1. |

## 4. Mandatory 3-Question Gate (Before Every `DELETE`)

Answer all three explicitly before deleting any non-orphan test:

1. **Named failure mode:** What realistic business, data-integrity, or security bug can ship if this test is deleted? (If only "an internal helper was renamed or inlined," it is a change-detector.)
2. **2-place refactor test:** Would inlining, splitting, or renaming internal helpers without changing observable behavior break this test? (If yes, delete when publicly covered—or replace with a public **interface** behavioral test first.)
3. **Subsumption proof:** For duplicates or white-box mirrors, cite the exact surviving `file:TestName` protecting that contract and boundary.

## 5. Descartes Extreme Mutation Check (`mutate-check`)

Raw line coverage penalizes deleting trivial getter tests while missing lost fault detection on real logic. Use stratified protection instead:

- **Trivial code (CC == 1 accessors/wrappers):** line-coverage drops are expected and allowed.
- **Non-trivial code (CC >= 2, domain rules, parsers, validators, state machines):** before committing any test deletion that hits a non-trivial function, run:
  ```bash
  python3 <skill-dir>/scripts/shrink_engine.py mutate-check <prod-file> \
    --func <func-name> --test-cmd "<cmd>" [--timeout 120] --json
  ```
  `mutate-check` temporarily replaces the function body with a zero/default return, validates syntax/compilation, runs `--test-cmd` with a timeout (default `120`s), and always restores the file via `SIGTERM`-safe `try/finally`.
  - **Exit `0` (`status: "KILLED"`, `pseudo_tested: false`):** surviving tests still detect faults in that function -> deletion is safe to gate.
  - **Exit `1` (`status: "SURVIVED"`, `pseudo_tested: true`):** the deleted test was the sole behavioral guard -> **REVERT** immediately (keep the test, or replace it with a public-interface behavioral test and re-verify).
  - **Exit `2` (`status: "ERROR"`):** compile error, syntax error, timeout, or harness failure -> **never treat as `KILLED`**; inspect stderr and fix the invocation or test command before pruning.
- **Optional diff-mutation enrichment:** when installed (`gremlins`, `mutmut`, `stryker`), confirm surviving non-arid mutants on touched non-trivial files do not increase.

## 6. Atomic Gating & Audit Ledger

Prune or consolidate **one logical cluster per step** and validate with:

```bash
python3 <skill-dir>/scripts/shrink_engine.py gate <target> --lane test \
  --baseline .shrink/baseline.json --test-cmd "<cmd>" --hypothesis "<cluster>"
```

Record every kept cluster in the final report's test-pruning ledger:

```markdown
| Test / Cluster | Action | Category | Subsuming Test / Trivial Target | `mutate-check` |
```
