---
name: 100x
description: Rethink a system, bottleneck, or workflow from first principles for an order-of-magnitude step change (10x-1000x faster, cheaper, simpler, or higher leverage). Use when asked to /100x, zoom out, break out of incremental polishing, or replace a slow or expensive pipeline.
---

# 100x

Anchor redesigns to physical, mathematical, or economic limits instead of incremental tuning.

## 1. Measure Baseline & Hard Floor

Profile the active workload, identify the binding bottleneck (latency, USD, RAM, human interruptions, or LOC), and compute its hard floor from SIMD/GPU/Metal throughput, memory bandwidth, raw token/commodity cost, or minimum human decisions:

| Bottleneck | Hard Floor | Inherited Tax | Gap (Nx) |
| --- | --- | --- | --- |
| `<binding constraint>` | `<physical/math/cost floor>` | `<wrapper/IO/human overhead>` | `<baseline / floor>` |

## 2. Step-Change Levers

Delete the step outright before optimizing it. Require `>=10x` leverage (skip `1.2x` tuning) against the largest `Gap (Nx)`:

1. **Clean-room native:** replace inherited wrappers/frameworks with minimal `C99`/`C++`/`NEON`/`Metal`/`Go`/`Swift`.
2. **Offline inversion:** move online LLM/API/UI work into `$0` offline trace replay, simulation, or lookup tables.
3. **Layout & state shift:** change representation (`AoS->SoA`, SQLite WAL, prefix-cached stateless shards).
4. **Bounded human queue:** gate noisy human queues behind deterministic `no_change` pre-filters.
5. **Heterogeneous tiering:** split work across model and hardware tiers (`$0` local, SIMD/GPU, fast build, frontier audit).

## 3. Frame & Disprove Options

Present 1 or 2 `10x-100x` architectures (mechanism, expected `Nx`, agent-hours, uncheatable oracle) contrasted against the incremental path, and stress-test each against four failure modes:

- **Reward hacking:** can the fast path game the metric, drop edge cases, or skip work?
- **Silent parity drift:** where could numerical, visual, schema, or semantic behavior diverge from ground truth?
- **OPSEC & ToS limits:** does it touch restricted endpoints, leak private context, or breach platform rules?
- **Maintenance spiral:** does it add more glue, flags, or failure modes than it deletes?

Present for confirmation before large rewrites unless execution was already authorized.

## 4. Lock Uncheatable Oracle First

Build and pass the ground-truth harness before writing rewrite code:

- **Output parity:** exact, statistical, or SSIM check against captured baseline outputs.
- **Benchmark delta:** reproducible before/after latency, RAM, or USD on real inputs.
- **Safety & guards:** ASan/UBSan or `-race` clean under fuzz/boundary inputs, plus a class-level lint or CI guard.
- **Isolated build:** route tightly coupled `<=4`-file rewrites to one single-context `gpt-6.3-astra` `persistent` worker (`<=16K` floor/spec/oracle brief, capped `<=60m`/`<=2` compactions) and reserve parallel worktree slices for truly independent seams; always close with a 1-pass blind cross-family (Opus/Neon) diff audit. Use `/fanout` first for security/bypass or multi-file breadth sweeps.
