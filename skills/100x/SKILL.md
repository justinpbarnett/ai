---
name: 100x
description: Rethink a system, bottleneck, or workflow from first principles for an order-of-magnitude step change (10x-1000x faster, cheaper, simpler, or higher leverage). Use when asked to /100x, zoom out, break out of incremental polishing, or replace a slow or expensive pipeline.
---

# 100x

Replace incremental tuning with an order-of-magnitude redesign anchored to physical, mathematical, or economic limits.

## 1. Measure Baseline & Compute the Hard Floor

Profile the active workload first, identify the binding bottleneck (latency, USD, RAM, human interruptions, or LOC), and compute its hard floor from hardware SIMD/GPU/Metal throughput, memory bandwidth, raw token/commodity cost, or minimum human decisions.

| Bottleneck | Hard Floor | Inherited Tax | Gap (Nx) |
| --- | --- | --- | --- |
| `<binding constraint>` | `<physical/math/cost floor>` | `<wrapper/IO/human overhead>` | `<baseline / floor>` |

**Done when:** measured baseline, floor math, and the 4-column gap table are concrete.

## 2. Apply Step-Change Levers

Test deleting the step outright before optimizing it. Require `>=10x` leverage (skip `1.2x` polishing) and evaluate all five step-change moves against the largest `Gap (Nx)`:

1. **Clean-room native:** drop inherited wrapper or framework stacks for minimal `C99`/`C++`/`NEON`/`Metal`/`Go`/`Swift`.
2. **Offline inversion:** move expensive online LLM/API/UI work into `$0` offline trace replay, simulation, or lookup tables.
3. **Layout & state shift:** change representation (`AoS->SoA`, SQLite WAL, or prefix-cached stateless shards).
4. **Bounded human queue:** compress noisy human interfaces behind deterministic `no_change` pre-filters into a tiny decision queue.
5. **Heterogeneous tiering:** parallelize and specialize across model and hardware tiers (`$0` local, SIMD/GPU, fast build, frontier audit).

## 3. Frame & Adversarially Disprove Options

Present 1 or 2 concrete `10x-100x` architectures (mechanism, expected `Nx`, agent-hours to build, uncheatable oracle) contrasted explicitly against the incremental path. Stress-test each option against four failure modes:

- **Reward hacking:** can the fast path game the metric, drop edge cases, or skip work?
- **Silent parity drift:** where could numerical, visual, schema, or semantic behavior diverge from ground truth?
- **OPSEC & ToS limits:** does the shortcut touch restricted endpoints, leak private context, or breach platform rules?
- **Maintenance spiral:** does the new surface add more glue, flags, or failure modes than it deletes?

**Done when:** incremental contrast, 4-field option specs, and surviving failure modes are clear. Present for confirmation before large rewrites unless execution was already authorized.

## 4. Lock an Uncheatable Oracle Before Building

Build and pass the ground-truth verification harness before writing rewrite code. Require all four gates:

- **Output parity:** exact, statistical, or SSIM check against captured outputs from the prior system.
- **Benchmark delta:** reproducible before/after latency, RAM, or USD measurement on real inputs.
- **Safety & guards:** ASan/UBSan or `-race` clean under boundary/fuzz inputs, plus a class-level lint or CI guard.
- **Execution routing:** route heavy clean-room builds via `Neon` (floor, spec, oracle) -> `Astra` (`<=16K` brief, isolated worktree) with a 1-pass independent diff audit.
