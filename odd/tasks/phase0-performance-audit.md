# Phase 0 Performance Audit

Objective: Produce a reproducible performance and resource audit for the active cli-agent workspace without changing production source.
Branch: feat/wave6-implementation at cec4231; preserve the dirty worktree and all pre-existing local changes.
Delivery: Local audit artifacts only; no commit, push, pull, or branch update. Runner: existing .venv Python 3.12.15 and standard library only.

## Specs

### S1 — Preserve and identify the measured state

Authorized scope: Build an isolated harness and capture measurements of the current workspace only. Preserve all existing tracked modifications and untracked files. Record the commit, relevant tracked diff fingerprint and paths, hardware, OS, available Python versions, dependency versions, and effective benchmark configuration without recording credentials.

User requirement: “Preserva todos los cambios locales existentes.”

Acceptance: Before and after audit, compare `git status --short --branch` and confirm every pre-existing path/content remains unchanged; only newly authorized audit paths may be added. Record the exact measured HEAD and a SHA-256 of the relevant tracked diff.

Checks: Read-only Git status and diff snapshots; no branch synchronization or commits.

### S2 — Reproducible corpus and isolated storage

Authorized scope: Benchmark production Python source from the current workspace and deterministic existing test fixtures where needed for correctness. Identify the corpus with a canonical SHA-256 derived from sorted relative paths and file bytes. Use a fresh temporary database and workspace outside the production tree for every mutating run.

User requirements: “Identifica el corpus mediante un hash reproducible.” “Utiliza almacenamiento de pruebas aislado.”

Acceptance: The JSON includes the corpus path policy, file count, byte count, per-file or manifest digest, aggregate hash, and isolated database backend/path policy. The harness must not use the application's default database singleton, credentials, or remote storage.

Checks: Recompute the corpus hash and verify equality; verify database files resolve under the temporary directory and disappear after cleanup.

### S3 — Measure execution and resource costs

Authorized scope: Measure real elapsed time, process CPU time, peak RSS, Python-traced allocation peaks/net blocks, files, bytes, symbols, edges, SQL queries, and commits. Report median, p95, dispersion, and repetitions. Separate uninstrumented performance runs from instrumented profiling runs, and distinguish Python, native parser/database, filesystem I/O, and storage work.

User requirements: “Mide tiempo real, tiempo de CPU, pico de RSS, asignaciones Python, cantidad de archivos, bytes, símbolos, edges, consultas y commits.” “Reporta mediana, p95, dispersión y número de repeticiones.” “Separa los benchmarks de rendimiento real de las ejecuciones instrumentadas para profiling.” “Diferencia el coste del código Python, los motores nativos, el almacenamiento y las operaciones de I/O.”

Acceptance: Every benchmark row identifies workload, backend, instrumentation state, repetitions, summary statistics, and limitations. Profiling data is never presented as raw-performance timing. Python allocation metrics are labeled as traced allocation metrics rather than total allocation events.

Checks: Validate units and statistic calculation on a deterministic sample; reconcile operation counts with persisted graph records and harness counters.

### S4 — Verify behavior and publish reproducible artifacts

Authorized scope: Save machine-readable raw/summary results as JSON and a readable Markdown report. Validate parser output and persisted symbols/edges against the existing Python path and fixtures. Document measurement limitations and sources of error.

User requirements: “Guarda los resultados en un formato JSON reproducible y genera un informe legible en Markdown.” “Documenta las limitaciones y posibles fuentes de error de las mediciones.” “Verifica la correctitud de los resultados obtenidos.”

Acceptance: JSON parses with the standard library and contains deterministic metadata/corpus hashing plus non-deterministic run measurements; Markdown is generated from the same JSON. Correctness checks cover symbol/edge values, counts, ordering where observable, and database isolation. No optimization is implemented.

Checks: JSON parse/schema self-check; regenerate Markdown from JSON and compare; verify fixture and database postconditions.

### S5 — Answer the audit questions with evidence

Authorized scope: The final report must answer these questions using measured data or explicitly label an item as unresolved/estimated:

1. “¿Dónde consume realmente tiempo y memoria nuestro software?”
2. “¿Qué porcentaje del tiempo corresponde al código Python?”
3. “¿Qué operaciones podrían optimizarse sin cambiar de lenguaje?”
4. “¿Qué componentes son candidatos reales para Rust?”
5. “¿Cuál sería la aceleración global teórica según la ley de Amdahl?”
6. “¿Qué conceptos técnicos debo estudiar para comprender cada hallazgo?”
7. “¿Qué optimización debería realizarse primero y por qué?”

Acceptance: Amdahl's-law projections name the measured fraction, assumed speedup, and scope; they are not framed as observed end-to-end results. Recommendations distinguish findings from hypotheses.

Checks: Each answer links to a measurement or states why evidence is unavailable.

### S6 — Preserve explicit non-goals and approval boundary

Authorized scope: Create only the isolated benchmarking harness and its audit outputs. Do not optimize production code, migrate to Rust, change uv_build, dependencies, architecture, or the branch. Do not install tools. If the audit requires installation or changes outside the harness, stop and request approval.

User requirements: “No implementes optimizaciones todavía.” “No migres código a Rust, no cambies el empaquetado, no actualices la rama y no modifiques el código fuente de producción.” “Si necesitas instalar herramientas o realizar cambios adicionales fuera del harness autorizado, solicita mi aprobación.”

Acceptance: Production source, package configuration, dependency lock, and branch identity remain unchanged. No Phase 1 work starts in this task.

Checks: Final source/config diff and Git status review; report every skipped or unavailable measurement.

### S7 — Stop after presenting Phase 0 evidence

Authorized scope: Deliver the results, evidence, and recommendations; do not proceed to optimizations or migration.

User requirement: “Presenta los resultados, las evidencias y las recomendaciones antes de continuar con la Fase 1.”

Acceptance: The response ends with the audit outcome and recommendation only; Phase 1 remains pending separate authorization.

## Tasks

- T1 — Freeze current workspace, runtime, configuration, and corpus manifest; S1–S2; inline; complete; commit: none (branch remains unchanged).
- T2 — Create isolated stdlib benchmarking harness and correctness self-checks; S2–S4; inline; complete; commit: none (quick smoke and self-check passed).
- T3 — Run uninstrumented measurements and separate profiling/resource attribution; S3; inline; complete; commit: none (30 repetitions/3 warmups for performance cases; 5/1 for instrumented cases).
- T4 — Validate artifacts, analyze evidence, generate JSON and Markdown report, and stop before Phase 1; S4–S7; inline; complete; commit: none (JSON and report validated; Phase 1 remains pending).

## Log

### L1 — Original user request (verbatim)

Apruebo la Fase 0 de auditoría de rendimiento.

Autorizo la creación de un harness de benchmarking aislado y la ejecución de mediciones del estado actual del proyecto.

El objetivo sigue siendo mejorar el rendimiento, la eficiencia, la estabilidad y la calidad técnica del software, utilizando Rust únicamente donde exista una justificación.

Añade los siguientes requisitos al plan:

- Preserva todos los cambios locales existentes.
- Registra commit, diff relevante, hardware, sistema operativo, versiones de Python, dependencias y configuración efectiva.
- Identifica el corpus mediante un hash reproducible.
- Utiliza almacenamiento de pruebas aislado.
- Mide tiempo real, tiempo de CPU, pico de RSS, asignaciones Python, cantidad de archivos, bytes, símbolos, edges, consultas y commits.
- Reporta mediana, p95, dispersión y número de repeticiones.
- Separa los benchmarks de rendimiento real de las ejecuciones instrumentadas para profiling.
- Diferencia el coste del código Python, los motores nativos, el almacenamiento y las operaciones de I/O.
- Guarda los resultados en un formato JSON reproducible y genera un informe legible en Markdown.
- Documenta las limitaciones y posibles fuentes de error de las mediciones.
- Verifica la correctitud de los resultados obtenidos.

Quiero que el informe final responda:

1. ¿Dónde consume realmente tiempo y memoria nuestro software?
2. ¿Qué porcentaje del tiempo corresponde al código Python?
3. ¿Qué operaciones podrían optimizarse sin cambiar de lenguaje?
4. ¿Qué componentes son candidatos reales para Rust?
5. ¿Cuál sería la aceleración global teórica según la ley de Amdahl?
6. ¿Qué conceptos técnicos debo estudiar para comprender cada hallazgo?
7. ¿Qué optimización debería realizarse primero y por qué?

No implementes optimizaciones todavía.

No migres código a Rust, no cambies el empaquetado, no actualices la rama y no modifiques el código fuente de producción.

Si necesitas instalar herramientas o realizar cambios adicionales fuera del harness autorizado, solicita mi aprobación.

Presenta los resultados, las evidencias y las recomendaciones antes de continuar con la Fase 1.

### L2 — Baseline and implementation boundary

Read-only inspection found the active workspace at cec4231 with pre-existing tracked and untracked changes. Earlier architecture mapping targeted a different snapshot, a49104d. Current storage APIs allow explicit custom graph/search database paths to select SQLite without using the default application database. The system Python is 3.14.8; the existing project virtual environment is Python 3.12.15. The harness must use the existing virtual environment and must not install packages.

### L3 — Current performance path evidence

In the current checkout, startup creates code graph and search indexers and indexes the workspace. Code graph parsing calls native Tree-sitter but performs AST traversal, recursive call extraction, string conversion, and symbol/edge allocation in Python. Graph persistence opens an explicit store connection, deletes prior file rows, inserts symbols and edges individually, and commits per file. Search indexing is sequential; dense search fetches and JSON-decodes all project embeddings and computes cosine scores in Python, while FTS5 executes in SQLite. These are candidates to measure, not established bottlenecks.

### L4 — Next action

The full repeated run and artifact checks are complete. Deliver the evidence and recommendations from the official JSON/Markdown artifacts; stop before Phase 1.

### L5 — Workspace and corpus snapshot

The standard-library metadata collector and deterministic-statistics self-check ran under the existing project interpreter; no package was installed. The audit snapshot is HEAD `cec42313b920a080076205cf10a395fe4baa74b7`, on `feat/wave6-implementation`. The relevant tracked source diff includes `src/cli_agent/lsp.py` and `src/cli_agent/main.py`, SHA-256 `b7d3200bb8f08ba51fd37cc157d187c8963518fdcd1ed09c4d1a4fdce8d93d9b`; the branch is still one commit behind its tracking ref. The source corpus is 44 Python files / 719,318 raw bytes, with aggregate SHA-256 `f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc`. System Python is 3.14.8; the benchmark interpreter is `.venv/bin/python` 3.12.15. Hardware is Linux x86_64, 13th Gen Intel Core i3-1305U, 6 logical/affined CPUs, about 8.02 GB RAM. T1 verified; no remote config or credential values were read. The initial metadata-only note missed `lsp.py`; the corrected manifest includes both paths and is what the harness records.

### L6 — Harness smoke validation

Added `scripts/performance/phase0_benchmark.py`, using only the standard library and existing virtualenv. It benchmarks import, graph parse/index/no-op/update/persistence, local search indexing/query, separate graph method-boundary probes, cProfile CPU attribution, SQL/commit counters, and tracemalloc. Every worker uses a fresh temporary SQLite path under its temporary root. A three-repetition/one-warmup quick smoke run passed all 15 cases; JSON parsed, Markdown regenerated identically from JSON, corpus hash and representative persisted graph/search checks passed, all temporary roots were removed, pre-existing Git status entries and tracked diffs remained intact, branch/HEAD stayed unchanged, and production source remained unmodified. The profiling classifier was corrected to accept relative and absolute `src/cli_agent` frames, and every cProfile case now requires an actual profile payload. No optimization, dependency installation, branch update, or remote call occurred.

### L7 — Full baseline and final verification

The official run completed 15 benchmark/profile cases: 30 repetitions with 3 warmups for uninstrumented performance cases and 5/1 for instrumented cases. Baseline medians include 1.337 s graph indexing, 1.982 s local search indexing, 48.1 ms graph no-op, 117.8 ms representative file update, and 72.7 ms local search query. Instrumented paired graph/search indexing attributed a median 51.72% of self CPU to application Python, yielding a workload-scoped Amdahl ceiling of 2.071x only if all attributed Python work became infinitely fast; this is not a whole-application estimate. The first reversible experiment to consider is Python-only work around `FastLocalEmbeddingProvider._hash_embed`, after a correctness-preserving prototype and uninstrumented remeasurement. Profiling runs are explicitly slower and used only for attribution. Final JSON schema/correctness checks passed; Markdown regenerated exactly from JSON; source/corpus hashes, relevant diff, pre-existing Git status paths, branch/commit identity, and isolated temporary storage all verified unchanged/correct. No production source, dependencies, packaging, or branch were changed; no remote or cloud service was measured. Phase 1 was not started.
