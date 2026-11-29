# Phase 2D: Rust embedding compatibility and scalability

Objective: Evaluate the isolated Rust embedding prototypes for compatibility, architecture, scale, and maintenance without integrating them into production.
Branch: `feat/wave6-implementation`, baseline `c88aae8ea25435680ea85c3c95e034e87392b9ab`; preserve the pre-existing dirty worktree.
Delivery: `single-pr` planning boundary; local work-unit commits only, no remote operations. Forecast: about 1,000 authored lines excluding generated benchmark data. Runner: existing project `.venv`/CPython, pytest, and the isolated Rust workspace.

## Specs

### S1 — Resolve dimension compatibility through conservative dispatch

Authorized scope: Add an experimental Python dispatch layer outside production. Route only inputs whose observed Python behavior is compatible with the Rust extension to Rust; delegate all other cases to the frozen Python reference.

User requirements: “Analiza y resuelve experimentalmente la incompatibilidad de dimensiones duck-typed con `__index__`.” “Investiga una capa de despacho que utilice Rust para los argumentos cuyo comportamiento está validado y delegue los casos especiales a la referencia Python.” “No restrinjas silenciosamente el contrato original.” “Comprueba:” “Enteros nativos.” “Subclases de int.” “Booleanos.” “Objetos con `__index__`.” “Objetos con operadores aritméticos personalizados.” “Dimensiones inválidas.” “Enteros fuera del rango representable en Rust.” “Excepciones y comportamiento Unicode.” “Entradas vacías y casos límite.” “Conserva la igualdad bit a bit y los resultados persistidos.” “Documenta qué contratos están comprobados y cuáles no. No declares equivalencia universal basándote únicamente en una suite finita de pruebas.”

Acceptance: Preserve the frozen Python reference. Tests exercise all listed argument classes, including exceptions and persisted JSON/search fixtures. The dispatcher falls back for any unvalidated type or range; no input accepted by the Python reference is newly rejected by the wrapper. Report finite evidence and unproven behavior explicitly.

Checks: Focused differential tests against the frozen reference; bitwise f64 and serialized-vector comparison; exception class/message checks for characterized cases; bounded subprocess tests for allocation-risk dimensions.

### S2 — Make a reversible architecture selection

Authorized scope: Compare Python original, Python `hash_cache`, Prototype A, and Prototype B using measured evidence and explicit qualitative factors; recommend one candidate for continued research, not production integration.

User requirements: “Compara Python original, Python hash_cache, prototipo A y prototipo B considerando:” “Rendimiento.” “Consumo de CPU.” “Memoria Python y nativa.” “Complejidad del código.” “Dependencias.” “Compatibilidad.” “Mantenibilidad.” “Coste de compilación.” “Tamaño de los artefactos.” “Portabilidad.” “Riesgo de regresiones.” “Justifica qué implementación debería continuar hacia la siguiente fase.” “No selecciones automáticamente el menor tiempo mediano sin considerar las demás métricas.”

Acceptance: `architecture_decision.md` leads with a reversible recommendation, evidence, tradeoffs, scope boundary, and explicit criteria that could change the recommendation. No implementation is integrated.

Checks: All quantitative claims trace to preserved phase results or Phase 2D measurements; distinguish measured facts from judgments and unknowns.

### S3 — Measure reproducible, bounded scale workloads

Authorized scope: Create and execute an isolated scale harness for the 814-chunk real baseline and target sizes of 1,000, 5,000, 10,000, and 50,000 where safe. Separate real, replicated-real, and synthetic data and embedding-only from full indexing.

User requirements: “Diseña workloads reproducibles de:” “814 chunks originales.” “1.000 chunks.” “5.000 chunks.” “10.000 chunks.” “50.000 chunks, si los recursos disponibles lo permiten.” “Distingue corpus reales, replicados y sintéticos.” “Controla longitud de textos, distribución de tokens, repetición, dimensiones y diversidad Unicode.” “Mide tiempo de pared, CPU, throughput, p95, dispersión, RSS y crecimiento de memoria.” “Distingue rendimiento de embeddings aislados de indexación completa.” “Establece límites de tiempo y memoria para evitar comprometer el equipo.”

Acceptance: Record corpus/workload hashes, generation seeds, lengths/token/repetition/Unicode summaries, environment, repetition counts, raw samples, summary statistics, and safety limits. Keep timed samples separate from tracemalloc/profile runs. Never exceed the configured wall/RSS cap; record skipped cases with reasons. Full indexing uses disposable isolated storage.

Checks: Validate workload determinism and hashes; validate JSON schema/summary arithmetic; confirm disposable DB paths; perform bounded 814–10,000 runs and attempt 50,000 only while preflight resources and monitored child limits allow.

### S4 — Document Unicode maintenance costs

Authorized scope: Explain how experimental Unicode tables were produced, relevant runtime/table versions, compatibility detection/regeneration, Python fallbacks, and the additional maintenance surface of B versus A.

User requirements: “Documenta:” “Cómo se generaron las tablas Unicode.” “Qué versiones de Python y Unicode están soportadas.” “Cómo detectar incompatibilidades tras una actualización.” “Cómo regenerar las tablas de manera reproducible.” “Qué casos utilizan fallback Python.” “Qué costes de mantenimiento introduce B frente a A.”

Acceptance: Describe generator/source/version and regeneration/check procedure without changing production or adding dependencies. Explain that finite fixtures cannot prove all future Unicode versions equivalent.

Checks: Cross-check statements with current experimental docs/source; include exact runtime and Unicode database facts observed in the harness.

### S5 — Design but do not run concurrency experiments

Authorized scope: Produce a future experiment matrix only; do not add workers, release the GIL, parallelize, or change event-loop behavior in this phase.

User requirements: “Diseña, sin implementar todavía, la siguiente matriz experimental:” “Python síncrono.” “Python mediante worker.” “Rust síncrono con GIL retenido.” “Rust síncrono con GIL liberado.” “Rust mediante worker con GIL retenido.” “Rust mediante worker con GIL liberado.” “Explica cómo medir el heartbeat, latencia, throughput, cancelación, backpressure, saturación de workers y uso de CPU.” “No introduzcas todavía Rayon, Tokio ni paralelismo.”

Acceptance: Provide an operationally safe future plan that distinguishes the event loop, GIL, worker scheduling, cancellation, queue pressure, and CPU saturation. No concurrency experiment or code is introduced.

Checks: Structural review of the plan against all six requested variants and measured outputs.

### S6 — Preserve search findings as a separate future investigation

Authorized scope: Record existing JSON/cosine findings and propose a controlled future comparison; do not change ranking, format, schema, or search code.

User requirements: “Registra como investigación independiente los hallazgos sobre JSON y similitud coseno.” “Propón un plan futuro para comparar:” “Python original.” “Caché de vectores decodificados.” “NumPy.” “Decodificación JSON y similitud en Rust.” “Representaciones contiguas.” “Almacenamiento binario.” “Índices vectoriales.” “No implementes estas alternativas todavía.” “No cambies el formato de almacenamiento ni el algoritmo de ranking.”

Acceptance: Separate observed Phase 2C findings from future hypotheses and specify future parity/performance checks. No production search or persistence changes.

Checks: Read-only scope audit of source diffs and documentation claims.

### S7 — Deliver Phase 2D artifacts and preserve the approval boundary

Authorized scope: Create the four requested Phase 2D artifacts and finish with evidence, limitations, and a reversible recommendation.

User requirements: “Genera:” “artifacts/performance/phase2d/report.md” “artifacts/performance/phase2d/results.json” “artifacts/performance/phase2d/learning.md” “artifacts/performance/phase2d/architecture_decision.md” “Incluye una decisión arquitectónica razonada y reversible.” “Explica los conceptos técnicos que debo estudiar para comprender cada decisión.” “Solicita aprobación antes de instalar nuevas herramientas o dependencias no autorizadas.” “Detente al finalizar la Fase 2D y espera mi aprobación antes de iniciar los experimentos de concurrencia o integrar cualquier componente en producción.”

Acceptance: All requested artifacts exist, JSON parses, measured claims match raw data, no new tool/dependency is installed, no production or root packaging/storage change exists, and the final message stops before concurrency or integration.

Checks: Focused dispatcher test suite, scale harness validation, JSON/report consistency, `git diff --check`, and final modified-path comparison against the starting worktree inventory.

## Tasks

- T1 — Add conservative experimental dimension dispatcher and differential coverage; S1; inline; complete; commit: `9dfab69`.
- T2 — Add deterministic scale workload/harness, safety gates, and run bounded measurements; S3; inline; complete with resource-limited cases documented; commits: `115ee08`, `70b75cd`, `5e1b990`, `5e2f541`.
- T3 — Write architecture, Unicode, concurrency, search, and learning analyses; S2,S4-S6; inline; complete; commit: `9170cdb`.
- T4 — Generate Phase 2D report/results and validate evidence/scope; S1-S7; inline; complete; commit: `91a08c6`.

## Log

### L1 — Original user request (verbatim)

Apruebo los resultados de la Fase 2C como evidencia experimental, pero no autorizo todavía la integración en producción.

Selecciono provisionalmente el prototipo B como principal candidato para continuar la investigación.

Iniciemos la Fase 2D: compatibilidad, selección arquitectónica, escalabilidad y mantenibilidad.

## 1. Preservación

- Conserva los prototipos A y B independientes.
- Preserva todos los resultados, commits y artefactos históricos.
- No modifiques producción, empaquetado principal, almacenamiento ni dependencias principales.
- No elimines las implementaciones de referencia.

## 2. Compatibilidad

Analiza y resuelve experimentalmente la incompatibilidad de dimensiones duck-typed con __index__.

Investiga una capa de despacho que utilice Rust para los argumentos cuyo comportamiento está validado y delegue los casos especiales a la referencia Python.

No restrinjas silenciosamente el contrato original.

Comprueba:

- Enteros nativos.
- Subclases de int.
- Booleanos.
- Objetos con __index__.
- Objetos con operadores aritméticos personalizados.
- Dimensiones inválidas.
- Enteros fuera del rango representable en Rust.
- Excepciones y comportamiento Unicode.
- Entradas vacías y casos límite.

Conserva la igualdad bit a bit y los resultados persistidos.

Documenta qué contratos están comprobados y cuáles no. No declares equivalencia universal basándote únicamente en una suite finita de pruebas.

## 3. Selección arquitectónica

Compara Python original, Python hash_cache, prototipo A y prototipo B considerando:

- Rendimiento.
- Consumo de CPU.
- Memoria Python y nativa.
- Complejidad del código.
- Dependencias.
- Compatibilidad.
- Mantenibilidad.
- Coste de compilación.
- Tamaño de los artefactos.
- Portabilidad.
- Riesgo de regresiones.

Justifica qué implementación debería continuar hacia la siguiente fase.

No selecciones automáticamente el menor tiempo mediano sin considerar las demás métricas.

## 4. Escalabilidad

Diseña workloads reproducibles de:

- 814 chunks originales.
- 1.000 chunks.
- 5.000 chunks.
- 10.000 chunks.
- 50.000 chunks, si los recursos disponibles lo permiten.

Distingue corpus reales, replicados y sintéticos.

Controla longitud de textos, distribución de tokens, repetición, dimensiones y diversidad Unicode.

Mide tiempo de pared, CPU, throughput, p95, dispersión, RSS y crecimiento de memoria.

Distingue rendimiento de embeddings aislados de indexación completa.

Establece límites de tiempo y memoria para evitar comprometer el equipo.

## 5. Mantenibilidad de Unicode

Documenta:

- Cómo se generaron las tablas Unicode.
- Qué versiones de Python y Unicode están soportadas.
- Cómo detectar incompatibilidades tras una actualización.
- Cómo regenerar las tablas de manera reproducible.
- Qué casos utilizan fallback Python.
- Qué costes de mantenimiento introduce B frente a A.

## 6. Preparación de concurrencia

Diseña, sin implementar todavía, la siguiente matriz experimental:

- Python síncrono.
- Python mediante worker.
- Rust síncrono con GIL retenido.
- Rust síncrono con GIL liberado.
- Rust mediante worker con GIL retenido.
- Rust mediante worker con GIL liberado.

Explica cómo medir el heartbeat, latencia, throughput, cancelación, backpressure, saturación de workers y uso de CPU.

No introduzcas todavía Rayon, Tokio ni paralelismo.

## 7. Futuro motor de búsqueda

Registra como investigación independiente los hallazgos sobre JSON y similitud coseno.

Propón un plan futuro para comparar:

- Python original.
- Caché de vectores decodificados.
- NumPy.
- Decodificación JSON y similitud en Rust.
- Representaciones contiguas.
- Almacenamiento binario.
- Índices vectoriales.

No implementes estas alternativas todavía.

No cambies el formato de almacenamiento ni el algoritmo de ranking.

## 8. Entregables

Genera:

- artifacts/performance/phase2d/report.md
- artifacts/performance/phase2d/results.json
- artifacts/performance/phase2d/learning.md
- artifacts/performance/phase2d/architecture_decision.md

Incluye una decisión arquitectónica razonada y reversible.

Explica los conceptos técnicos que debo estudiar para comprender cada decisión.

Solicita aprobación antes de instalar nuevas herramientas o dependencias no autorizadas.

Detente al finalizar la Fase 2D y espera mi aprobación antes de iniciar los experimentos de concurrencia o integrar cualquier componente en producción.

### L2 — Starting state and route

2026-11-28: Starting HEAD is `c88aae8ea25435680ea85c3c95e034e87392b9ab` on `feat/wave6-implementation`. Pre-existing changes include roadmap, production LSP/main, unit tests, `.atl/`, prior performance artifacts, wave docs, task documents, and performance scripts; all are outside this task's write surface and must remain unchanged. Phase 2A–2C prototype source and evidence are committed and preserved. Chosen route: inline, because the codebase map and target experimental surfaces are already established and no independent parallel writer unit is needed.

### L3 — T1 compatibility dispatcher and differential coverage

2026-11-28: Added `experiments/rust_embeddings/bench/phase2d_compat_dispatch.py` and `experiments/rust_embeddings/tests/test_phase2d_compat_dispatch.py`. The Rust fast path requires exact built-in `str`, exact built-in `int`, and dimensions 1–256; all other single inputs use the frozen Python reference, and batch inputs use Rust only for exact list/tuple containers of exact strings within that dimension range. Initial RED was the expected missing-module import failure. Final focused verification: 31 tests passed, including bitwise parity over every dimension 1–256 and representative ASCII/Unicode/surrogate inputs; custom `__index__`, arithmetic hooks and exceptions, subclasses, bools, invalid and out-of-range dimensions, non-string inputs, batch routing, SQLite JSON persistence, and ranked results. Ruff check/format passed. Large representable dimensions are route-tested with a sentinel reference without allocating a huge vector; their result semantics remain intentionally unclaimed. Risk: none; only isolated experimental dispatch/test files changed. Work-unit commit: `9dfab69` (`feat(experiments): add conservative embedding dispatch`).

### L4 — T2 deterministic workloads and guarded scale harness

2026-11-28: Added `experiments/rust_embeddings/bench/phase2d_scalability.py` and `experiments/rust_embeddings/tests/test_phase2d_scalability.py`. Workloads are hash-framed and seeded; real, cyclic replicated-real, repeated synthetic, distinct synthetic, and synthetic Python-index corpora are labeled separately. Fresh child processes measure wall/CPU, while a parent samples RSS and enforces 384 MiB per-child, 600-second per-case, 1,800-second total, scratch, disk, and available-memory guards (at least 512 MiB must be available before a case). Timed data excludes imports/input loading and embedding warmup; full indexing uses disposable SQLite. Initial RED was the expected missing-module import failure; deterministic generator/resource/chunk-count tests pass (7 tests). A child-worker smoke run matched all five embedding variants bitwise and Python/Rust/dispatcher persisted full-index rows. The complete experimental suite passed 103 tests before final safety/optional-tool adjustments; focused scalability suite passes 7 tests. Work-unit commits: `115ee08`, `70b75cd`, and `5e1b990`. The harness is a single coherent unit whose process watchdog, workloads, embedding variants, indexing boundary, and result schema are coupled; it was not split only to meet a line-count heuristic. Risk: none; isolated bench/test files only. RDD mode was observed off at clone-local scope, so ordinary verification applies.

### L5 — Handle missing Rust toolchain in the active shell without installing

2026-11-28: The first benchmark launch stopped before measurements because `.venv` runs outside the Nix development shell and `rustc` is not on `PATH`; the already-built PyO3 extensions remain importable. Added an optional command probe that records `rust_toolchain_in_current_shell: unavailable` instead of aborting. RED was the failing missing-tool test; after the fix the focused suite passes 7 tests and Ruff passes. No Nix shell, install, or environment modification was attempted. Follow-up commit: `70b75cd` (`fix(experiments): tolerate absent Rust shell tools`). The Phase 2D measurement run is still pending.

### L6 — Preserve no-run preflight evidence and lower safe RSS ceiling

2026-11-28: The first complete harness invocation exited before launching workers because host `MemAvailable` was 606,494,720 bytes, below the initially set 640 MiB minimum. It recorded zero measured scenarios and 20 preflight skips; the exact JSON was archived at `artifacts/performance/phase2d/probes/initial_preflight_no_measurements.json` (SHA-256 `e8c173b950513968d000b6f4913c158c7d6046a8a8b4e609bd2cc7e5661e0763`). Reduced the child RSS cap to 384 MiB and preflight floor to 512 MiB, leaving at least 128 MiB beyond the maximum child RSS at the floor; tests pass. No worker was started in the no-measurement run. Follow-up commit: `5e1b990` (`fix(experiments): adapt scale caps to measured memory`). Re-run pending.

### L7 — Segment, checkpoint, and complete bounded scale measurements

2026-11-28: A monolithic scale attempt was observed to terminate after approximately four minutes with exit 143; its cause is unknown and no checkpointed sample was available. Reworked the harness to accept `--section`, `--sizes`, `--cases`, and `--resume`, writing atomic checkpoints after every scenario. A simulated interruption test proves the first completed scenario survives and the subsequent invocation skips it. The scale run then completed 16 short segments and recorded all 15 embedding scenarios and five full-index scenarios in `artifacts/performance/phase2d/results.json`. The result remains `partial`: 10k Prototype A exceeded the 384 MiB worker cap before timing; 50k repeated/distinct embedding variants exceeded the cap before timing; 50k replicated-real Prototype A exceeded it during timing; and 50k full-index Prototype B exceeded it during timing. At 50k replicated-real, Python, hash_cache, dispatch, and Prototype B each completed one sample, with B exact to the Python output. Available scopes: embedding 814/1k/5k; full indexing 814/1k/5k/10k. No failed run cause beyond the recorded RSS limits is inferred. Phase2D test suite: 109 passed; Ruff and `git diff --check` pass. Current shell lacks rustc; no toolchain or dependency was installed. Risk: none; only isolated experimental harness/test paths changed. Work-unit commit: `5e2f541` (`fix(experiments): checkpoint phase2d scale segments`).

### L8 — Select B provisionally and document maintenance/future experiments

2026-11-28: Wrote `artifacts/performance/phase2d/architecture_decision.md` and `learning.md`. Decision: keep production Python as-is and continue Prototype B only as an isolated research candidate behind the strict fallback dispatcher. The decision considers performance, CPU, RSS/Python allocations, code/Unicode complexity, dependencies, compatibility, compile cost, artifact size, portability, and regression risk. It explicitly records cold build time and portable wheel size as unmeasured. Unicode table regeneration reproduced its expected unformatted SHA (`0488c342...`); parsed table ranges exactly match the cargo-formatted checked-in source despite different byte layout. The docs define the six concurrency variants and a future JSON/cosine/vector-index comparison plan without implementation. Structural artifact checks and `git diff --cached --check` pass; runtime command: N/A (documentation-only). Risk: none; only isolated Phase 2D documentation changed. Work-unit commit: `9170cdb` (`docs(experiments): decide phase2d architecture`).

### L9 — Deliver the Phase 2D evidence and stop at the approval boundary

2026-11-28: Generated `artifacts/performance/phase2d/report.md` and the expanded `results.json`, preserving all raw timings and workload hashes plus compatibility, Unicode, concurrency, and search follow-up metadata. Archived the earlier no-measurement preflight and unknown-cause exit-143 run event without inventing a cause. JSON parsing and schema/scenario/checksum assertions pass. Scale status remains `partial` because the 384 MiB safety guard prevented timing in specified 10k/50k variants; successful comparison cases remain exact. The full experimental suite passed 109 tests, the dispatch suite passed 31, and Ruff, format check, `git diff --check`, Unicode generator output/hash plus semantic range comparison passed. No production, packaging, storage, dependency, toolchain, concurrency, or search code changes were made. Risk: none; isolated Phase 2D report/results/probe artifacts only. Work-unit commit: `91a08c6` (`docs(experiments): report phase2d findings and evidence`). Phase 2D is complete; next work awaits explicit user approval.
