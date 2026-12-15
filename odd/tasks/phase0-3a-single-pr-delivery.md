# Deliver performance phases 0–3A in one PR
Branch: `feat/phase0-3a-performance-rust` · Delivery: one PR to `main`, squash merge after required checks pass · Runner: repository CI and documented phase test commands.

## Specs

1. **S1 — Scope and preservation.** User request: “bueno, entonces haz la issue, rama, PR y squash merge ya, que voy a formatear mi maquina, investigaaaa”. Deliver the unmerged performance work through Phase 3A; Waves 6–8 are already merged and must not be duplicated. Preserve unrelated dirty changes and historical artifacts; do not delete worktrees or repository data. Check: compare isolated branch diff with `origin/main` and verify unrelated root-worktree changes remain untouched.
2. **S2 — One-PR delivery.** User instruction: “nada de PR encadenado, un solo PR, autorizo”. Use exactly one PR, not a chain. User authorized a size exception for this PR after the exact clean diff is established. Link PR to issue #11; use squash merge only after required checks pass. Check: confirm issue linkage, exact PR count, required CI/check status, and post-merge `main` state.
3. **S3 — Functional scope.** Include the performance audit and experimental Rust embedding work through opt-in Phase 3A, keeping Python as default and preserving existing storage/search contracts. Do not include unrelated local modifications or already-merged Wave6–8 work. Check: run relevant Python tests, Rust tests/fmt/Clippy/release build, and validate PR diff paths.

## Tasks
- T1 — S1–S3; route: inline; status: in progress; commit: pending.

## Log
- L1 (2026-12-15): “bueno, entonces haz la issue, rama, PR y squash merge ya, que voy a formatear mi maquina, investigaaaa”
- L2 (2026-12-15): “nada de PR encadenado, un solo PR, autorizo”
- L3 (2026-12-15): User authorized a one-time size exception for this exact PR after we reported that the unisolated branch diff was 445,953 insertions dominated by benchmark JSON.
- L4 (2026-12-15): Issue #11 was created and then verified with `status:approved`; Waves 6–8 already exist on main. Root worktree has unrelated dirty files, which must remain unstaged.
- L5 (2026-12-15): Rebuilt the isolated branch by cherry-picking the phase-specific commits after the already-merged wave history; those commits applied cleanly to current `origin/main`. Added the previously untracked Phase 0/1B artifacts, scripts, and task docs. The scoped tracked diff currently totals 438,154 additions and 7 deletions.
- L6 (2026-12-15): Rust workspace tests (13 tests), fmt check, Clippy, and release compilation passed in Nix dev shell (Rust 1.99.1, Python 3.14.8). Python integration tests remain blocked: global pytest is unavailable and offline uv lacks cached `numpy==2.5.5`; no dependencies were downloaded. RDD is clone-locally off.
