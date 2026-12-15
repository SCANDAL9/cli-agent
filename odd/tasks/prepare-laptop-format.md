# Prepare cli-agent state for laptop reformat
Objective: Ensure no unique cli-agent work is lost before formatting the laptop; never delete a worktree until its state is verified on GitHub or in a durable backup.
Delivery: Inventory first, then preserve each distinct pending change using the repository's issue/branch/PR workflow when appropriate. Runner: project tests plus GitHub read-back.

## Specs

1. **S1 — Verify remote delivery.** Confirm the merged Phase 0–3A PR and current remote `main`. Reuse current evidence when still valid. Check: compare `origin/main` with GitHub `main` and read back PR #12.
2. **S2 — Preserve local state.** Inventory every registered cli-agent worktree, branch, dirty tracked file, untracked file, and unique tree difference. Do not delete, reset, clean, or overwrite any existing worktree. Check: record branch/HEAD/status and classify each local-only item as already on remote, unique pending work, generated/cache data, or unresolved.
3. **S3 — Resume delivery goal only for unique pending work.** If unique user-authored work remains, preserve it and deliver it through an approved, tested GitHub workflow; otherwise establish a verified backup before formatting. Check: verify remote commit/PR or independently read back a backup archive and its manifest.
4. **S4 — Safe-to-format conclusion.** Recommend local deletion only after all desired work is remotely present or backed up and no active worktree has unique state. Do not perform deletion. Check: re-inventory worktrees and confirm preservation evidence.

## Tasks
- T1 — S1–S2; route: inline; status: in progress; commit: pending.
- T2 — S3; route: inline; status: pending; commit: pending.
- T3 — S4; route: inline; status: pending; commit: pending.

## Log
- L1 (2026-12-15): “que sigue? ya puedo borrar el proyecto localmente para formatear mi laptop?, revisalo bien y sino retoma la meta /goal”
- L2 (2026-12-15): Remote `main` was fetched and confirmed at squash commit `ec6befa`; PR #12 is merged and issue #11 closed. Root checkout still has 19 dirty entries, and linked worktrees share the primary `.git`, so deleting the root checkout is not safe until those entries and branch trees are classified.
- L3 (2026-12-15): Recursively compared dirty/untracked local file bytes with `origin/main` and known remote feature branches: 30 relevant files inspected, 10 already identical remotely and 20 unique locally. Unique items include Wave 6–8 proposal/audit documents, local roadmap edits, LSP/main changes, and tests. Old sibling worktrees are clean but have stale trees; do not infer unique changes from ahead/behind counts after squash merges. The existing `/goal` was already `complete`; started a new preservation goal rather than attempting to reopen it.
