---
name: garden
description: Inventory bloated agent-facing prose (AGENTS.md, CLAUDE.md, SKILL.md, cursor rules, voice/taste docs), classify every rule into RESTATES_CODE / MECHANICALLY_ENFORCEABLE / IRREDUCIBLE_JUDGMENT via /fanout, mechanize enforceable rules into lints/types/proof receipts, and prove pruned instructions equal or beat full ones via blinded cross-family ablation with SHA-256 receipts.
argument-hint: "<inventory|classify|ablate|verify-receipt> <target> [options]"
---

# Garden

Eliminate prose bloat so code, types, linters, and verifiable receipts enforce every mechanical invariant while only irreducible judgment stays in Markdown. Drive every step with `python3 <skill-dir>/scripts/garden.py`.

## 1. Inventory Prose Bloat

Find all agent-facing prose (`AGENTS.md`, `CLAUDE.md`, `SKILL.md`, `.cursor/rules/*`, `references/*.md`, `context/voice*`, `context/taste/*`) and flag files exceeding `150` lines or `4,096` bytes:

```bash
python3 <skill-dir>/scripts/garden.py inventory <repo> --max-lines 150 --max-bytes 4096
```

**Done when:** bloated files and exact byte/line counts are recorded.

## 2. Classify Rules & Reframe Seams

Fan out across `--panel diverse-3` with Stage-2 cross-family disproving (`--disprove-model auto`) to sort every prose rule into three buckets (`--reframe` adds seam/domain-naming flags):

- **`RESTATES_CODE`** -> delete immediately.
- **`MECHANICALLY_ENFORCEABLE`** -> convert into a type, schema guard, AST lint, CI check, or forced-proof receipt, then delete the prose.
- **`IRREDUCIBLE_JUDGMENT`** -> keep only if concise and validated by ablation.

```bash
python3 <skill-dir>/scripts/garden.py classify <repo> --panel diverse-3 --reframe --budget-usd 0.10 --out tmp/garden_classify.json
```

**Done when:** confirmed `RESTATES_CODE` lines are deleted and every confirmed `MECHANICALLY_ENFORCEABLE` rule is backed by executable code and tests.

## 3. Blinded Ablation & SHA-256 Proof Receipt

Prove that pruned instructions perform within `--prune-margin` (default `0.2` on `0..10`) of full instructions with equal-or-higher deterministic check pass rates across `R` replicates and a cross-family blind judge:

```bash
python3 <skill-dir>/scripts/garden.py ablate \
  --full tmp/full_dir --pruned tmp/pruned_dir --tasks tmp/ablation_tasks.json \
  --replicates 3 --prune-margin 0.2 --budget-usd 0.12 --receipt-out tmp/garden_receipt.json

python3 <skill-dir>/scripts/garden.py verify-receipt tmp/garden_receipt.json --root tmp/pruned_dir
```

`ablate` exits `0` only on `KEEP_PRUNED` (unless `--allow-keep-full` is passed) and stamps `pruned_files_sha256` + `receipt_sha256`.

**Done when:** `verify-receipt` exits `0`, byte count dropped, and all deterministic tests/linters pass.
