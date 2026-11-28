# Phase 2C Experimental Rust Embedding Prototype B

Objective: Implement and measure an isolated Rust pipeline that accepts original text and preserves the frozen Python embedding behavior.
Branch: `feat/wave6-implementation` at `8376e6c`; preserve all pre-existing local changes and Phase 0/1B/2B artifacts.
Delivery: `single-pr` planning boundary; local work-unit commits only (no push/PR authorized). Forecast: about 2,000 authored lines, generated `results.json` excluded. Runner: project Nix devShell, existing `.venv` CPython 3.12.15, pytest, Cargo release.

## Specs

### S1 — Preserve Prototype A and isolate Prototype B

Authorized scope: Add a separate text-to-embedding path in the experimental workspace. Preserve the A APIs, crates, tests, commits, and artifacts. Do not change production or root packaging, dependencies, storage, or architecture.

User requirements: “Conserva el prototipo A funcional e independiente.” “Preserva los commits, artefactos y resultados históricos.” “No reemplaces ninguna implementación existente.” “Reutiliza el núcleo Rust validado cuando sea apropiado.” “No modifiques producción, empaquetado principal, dependencias principales ni almacenamiento.” “No integres todavía ningún prototipo.”

Acceptance: A remains independently buildable and testable. B is experimental and imported only by experimental tests/harnesses. No production source, root package configuration, main dependencies, persistence schema, or storage behavior changes.

Checks: Compare changed paths with the authorized isolated surface; rerun A exact-parity tests after any shared-core refactor.

### S2 — Implement the complete text pipeline in the Rust core and expose B APIs

Authorized scope: Implement text transformation, ASCII token extraction, identifier splitting, weighted expansion, stems, concept anchors, and the existing compatible hash/accumulation/normalization pipeline in Rust. Keep the core independent from PyO3. Expose experimental Python APIs accepting original text.

User requirements: “Traslada a Rust:” “Tokenización.” “Separación de identificadores.” “Expansión de tokens.” “Prefijos y pesos.” “Anclas de conceptos.” “Hashing MD5.” “Acumulación.” “Normalización compatible con CPython.” “Expón las APIs experimentales:” “embed_text(text, dimensions)” “embed_texts(texts, dimensions)” “Python debe enviar texto original en lugar de listas de tokens ponderados.” “Mantén el núcleo independiente de PyO3.”

Acceptance: Prototype B accepts original text and preserves A. The Rust core has no PyO3 imports. Use existing MD5, numerical accumulation, error, and CPython normalization logic rather than duplicating it where appropriate. Preserve exact emitted-token order, floating-point weights, bucket arithmetic, and invalid-dimension behavior. Do not add project-owned unsafe, Rayon, Tokio, or explicit SIMD.

Checks: Rust core unit tests; Python extension API tests; A and B release build/import; formatting and Clippy.

### S3 — Specify Unicode and regex compatibility before Rust tokenization

Authorized scope: Before implementing B tokenization, document the Python 3.12.15 reference semantics and the selected Rust implementation’s Unicode/regex behavior, including version differences and isolated surrogates. Justify any new crate dependency within the experimental workspace.

User requirements: “Antes de implementar la tokenización, documenta las diferencias entre:” “Python re y las alternativas disponibles en Rust.” “str.lower() y las conversiones Unicode de Rust.” “Versiones de las tablas Unicode.” “Clases de caracteres y límites de palabras.” “Sustitutos Unicode aislados.” “Orden de expansión y emisión de tokens.” “Justifica cualquier dependencia nueva dentro del crate experimental.” “No supongas que expresiones regulares visualmente idénticas tienen la misma semántica.”

Acceptance: Record the exact order of ASCII camel-case boundary insertion, Python-compatible Unicode lowercasing, ASCII token matching, stem emission, and anchor emission. Record the CPython Unicode database and the actual Rust mapping behavior. Explicitly test and document isolated-surrogate handling. No regex/Unicode dependency is added without a cited semantic and maintenance justification.

Checks: Review Python docs and the Rust/crate documentation; run a differential lowercasing/tokenization probe on Unicode scalar values; capture path-specific behavior for combining marks, non-Latin characters, and isolated surrogates before writing the tokenizer.

### S4 — Prove every requested differential stage and persisted compatibility

Authorized scope: Add isolated B fixtures/tests comparing the frozen Python reference to Rust after each observable pipeline stage; preserve Phase 1B fixtures and Phase 2B tests.

User requirements: “Compara por etapas:” “Texto transformado.” “Tokens originales.” “Tokens expandidos.” “Pesos y orden de emisión.” “Buckets MD5.” “Vectores sin normalizar.” “Norma L2.” “Embeddings finales.” “Incluye casos Unicode, caracteres combinados, alfabetos no latinos, identificadores, entradas vacías, colisiones, anclas y entradas inválidas.” “Utiliza fixtures dorados y pruebas generativas reproducibles.” “Exige igualdad bit a bit de los vectores y compatibilidad de resultados persistidos y búsquedas.” “Si existen incompatibilidades, documenta los casos y no declares el prototipo equivalente.”

Acceptance: Golden plus seeded differential tests pin intermediate stage outputs and final f64 bits. Persisted-vector JSON and complete search output match the Python reference. Any unresolved mismatch is reported explicitly and prevents an equivalence claim and performance recommendation.

Checks: Reuse `scripts/performance/fixtures/phase1b_golden_vectors.json`; seeded Unicode/camel/snake/anchor/collision/empty inputs; isolated SQLite persistence/search fixture; compare stage traces and final result serialization.

### S5 — Measure A/B and Python variants under randomized interleaving

Authorized scope: Extend the isolated Phase 2B benchmark methodology to compare Python original, Python `hash_cache`, A single/batch, B single/batch, and native B core. Include full corpus, synthetic workloads, B expansion, full indexing, and batch sizes.

User requirements: “Compara mediante bloques intercalados:” “Python original.” “Python hash_cache.” “Prototipo A individual.” “Prototipo A por lote.” “Prototipo B individual.” “Prototipo B por lote.” “Núcleo Rust B sin bindings.” “Mide pared, CPU, p95, MAD, IQR, throughput, RSS, asignaciones Python e indexación completa.” “Incluye mediciones de expansión Rust aislada.” “Investiga microlotes de 8, 16, 32 y 64 entradas, además del procesamiento individual y el lote completo.” “Determina si el menor número de conversiones compensa el coste de implementar todo el pipeline en Rust.”

Acceptance: Use release builds, identical hash-identified corpus and inputs, seeded randomized paired/interleaved order, explicit warmups and raw samples. Separate timed runs from profiling/allocation runs. Report median, p95, MAD, IQR, wall time, process CPU, throughput, RSS, Python allocations, expansion-only, pipeline and full indexing. Include single, microbatch 8/16/32/64, and full-corpus batch for the batch API. Distinguish process-wide CPU and RSS limitations from Python attribution. No benchmark result is presented as a causal claim without controls.

Checks: Harness validation tests; record environment, seed, orders and corpus hash; compare all variants against expected vectors before timing; retain prior Phase 2B results unchanged.

### S6 — Analyze memory and audit the search path without optimization

Authorized scope: Measure and explain temporary allocations/conversions for A/B batch sizes. Audit the current production search path read-only, separating SQLite, JSON, cosine similarity, ranking, and result construction; do not change or optimize that path.

User requirements: “Analiza:” “Propiedad y tiempo de vida de los textos.” “Strings temporales.” “Materialización de tokens.” “Capacidad y crecimiento de Vec.” “Copias Python/Rust.” “Posibilidades de borrowing.” “Procesamiento progresivo.” “Consumo de memoria según el tamaño del lote.” “No introduzcas clones o cachés injustificados.” “Realiza una auditoría aislada y de solo lectura del camino crítico de búsqueda.” “Distingue el coste de SQLite, JSON, similitud coseno, ranking y construcción de resultados.” “No optimices ni migres estas operaciones todavía.”

Acceptance: Report ownership and lifetimes, copied/borrowed data, temporary buffers, Vec growth/capacity, and measured memory by batch shape. Search audit preserves current behavior and attributes each phase only where measured; otherwise explicitly records attribution limits. No production files are changed.

Checks: Use external temporary storage and isolated benchmark databases; inspect production search read-only; verify a clean source diff outside experiment/approved task artifacts.

### S7 — Deliver measured report, machine-readable results, and learning guide

Authorized scope: Create the requested Phase 2C artifacts without overwriting historical phase outputs.

User requirements: “artifacts/performance/phase2c/report.md” “artifacts/performance/phase2c/results.json” “artifacts/performance/phase2c/learning.md” “Explica especialmente:” “String frente a &str.” “UTF-8 y Unicode.” “Expresiones regulares.” “Iteradores y slices.” “Lifetimes.” “Asignaciones y copias.” “Localidad de caché.” “Procesamiento individual, por lotes y microlotes.” “Diferencias de diseño entre los prototipos A y B.”

Acceptance: Report includes evidence, exact equivalence status, reproducibility metadata, all measured variants, search-cost attribution and limitations. Results JSON preserves raw samples and environment/corpus identity. Learning guide explains all requested concepts with examples tied to the implemented files.

Checks: Parse JSON; verify report tables against JSON; inspect Markdown structure/links; run documented learning example.

### S8 — Preserve scope, user state, and final approval boundary

Authorized scope: Preserve pre-existing local work and historical results; do not perform integration or post-Phase-2C work.

User requirements: “No modifiques producción, empaquetado principal, dependencias principales ni almacenamiento.” “No integres todavía ningún prototipo.” “No introduzcas Rayon, Tokio, SIMD explícito ni unsafe propio.” “No cambies el algoritmo para obtener mejores resultados artificialmente.” “Preserva los cambios locales preexistentes.” “Presenta los resultados y espera mi aprobación antes de iniciar experimentos de concurrencia o integración en producción.”

Acceptance: No production/provider/root packaging/schema changes, no remote operations, no concurrency experiments, and no Prototype B integration. Finish with measured results, limitations, and recommendations; then wait for explicit approval.

Checks: Audit commit paths and final status against the initial dirty-worktree inventory; record all failed/skipped checks honestly.

## Tasks

- T1 — Freeze Unicode/text-stage contract and document Python/Rust behavior before tokenizer code; S1,S3-S4; inline; complete; commit: b29aa12.
- T2 — Implement B core tokenizer/streaming expansion and keep A stable; S2-S3; inline; complete; commit: 158624c.
- T3 — Add PyO3 text APIs and stage/persistence/search differential tests; S2,S4; inline; complete; commit: 158624c.
- T4 — Build interleaved A/B benchmark matrix, microbatch, and memory measurements; S5-S6; inline; complete; commit: a1be4b7.
- T5 — Perform read-only search critical-path audit and report artifact; S6-S7; inline; complete; commit: a1be4b7.
- T6 — Finish report/results/learning docs and final validation/scope audit; S7-S8; inline; complete; commit: 3783a46.

## Log

### L1 — Original user request (verbatim)

Apruebo los resultados de la Fase 2B y establezco el prototipo A como nuestro primer baseline funcional de Rust.

Autorizo la Fase 2C: implementación experimental del prototipo B, correspondiente al pipeline completo de embeddings en Rust.

El objetivo es determinar si podemos reducir la sobrecarga de Python, las estructuras intermedias y las conversiones FFI, conservando exactamente el comportamiento original.

## 1. Preservación del baseline

- Conserva el prototipo A funcional e independiente.
- Preserva los commits, artefactos y resultados históricos.
- No reemplaces ninguna implementación existente.
- Reutiliza el núcleo Rust validado cuando sea apropiado.

## 2. Implementación del prototipo B

Traslada a Rust:

- Tokenización.
- Separación de identificadores.
- Expansión de tokens.
- Prefijos y pesos.
- Anclas de conceptos.
- Hashing MD5.
- Acumulación.
- Normalización compatible con CPython.

Expón las APIs experimentales:

- embed_text(text, dimensions)
- embed_texts(texts, dimensions)

Python debe enviar texto original en lugar de listas de tokens ponderados.

Mantén el núcleo independiente de PyO3.

## 3. Compatibilidad Unicode

Antes de implementar la tokenización, documenta las diferencias entre:

- Python re y las alternativas disponibles en Rust.
- str.lower() y las conversiones Unicode de Rust.
- Versiones de las tablas Unicode.
- Clases de caracteres y límites de palabras.
- Sustitutos Unicode aislados.
- Orden de expansión y emisión de tokens.

Justifica cualquier dependencia nueva dentro del crate experimental.

No supongas que expresiones regulares visualmente idénticas tienen la misma semántica.

## 4. Pruebas diferenciales

Compara por etapas:

1. Texto transformado.
2. Tokens originales.
3. Tokens expandidos.
4. Pesos y orden de emisión.
5. Buckets MD5.
6. Vectores sin normalizar.
7. Norma L2.
8. Embeddings finales.

Incluye casos Unicode, caracteres combinados, alfabetos no latinos, identificadores, entradas vacías, colisiones, anclas y entradas inválidas.

Utiliza fixtures dorados y pruebas generativas reproducibles.

Exige igualdad bit a bit de los vectores y compatibilidad de resultados persistidos y búsquedas.

Si existen incompatibilidades, documenta los casos y no declares el prototipo equivalente.

## 5. Rendimiento

Compara mediante bloques intercalados:

- Python original.
- Python hash_cache.
- Prototipo A individual.
- Prototipo A por lote.
- Prototipo B individual.
- Prototipo B por lote.
- Núcleo Rust B sin bindings.

Mide pared, CPU, p95, MAD, IQR, throughput, RSS, asignaciones Python e indexación completa.

Incluye mediciones de expansión Rust aislada.

Investiga microlotes de 8, 16, 32 y 64 entradas, además del procesamiento individual y el lote completo.

Determina si el menor número de conversiones compensa el coste de implementar todo el pipeline en Rust.

## 6. Investigación de memoria

Analiza:

- Propiedad y tiempo de vida de los textos.
- Strings temporales.
- Materialización de tokens.
- Capacidad y crecimiento de Vec.
- Copias Python/Rust.
- Posibilidades de borrowing.
- Procesamiento progresivo.
- Consumo de memoria según el tamaño del lote.

No introduzcas clones o cachés injustificados.

## 7. Investigación adicional de búsqueda

Realiza una auditoría aislada y de solo lectura del camino crítico de búsqueda.

Distingue el coste de SQLite, JSON, similitud coseno, ranking y construcción de resultados.

No optimices ni migres estas operaciones todavía.

## 8. Documentación educativa

Genera:

- artifacts/performance/phase2c/report.md
- artifacts/performance/phase2c/results.json
- artifacts/performance/phase2c/learning.md

Explica especialmente:

- String frente a &str.
- UTF-8 y Unicode.
- Expresiones regulares.
- Iteradores y slices.
- Lifetimes.
- Asignaciones y copias.
- Localidad de caché.
- Procesamiento individual, por lotes y microlotes.
- Diferencias de diseño entre los prototipos A y B.

## Restricciones

No modifiques producción, empaquetado principal, dependencias principales ni almacenamiento.

No integres todavía ningún prototipo.

No introduzcas Rayon, Tokio, SIMD explícito ni unsafe propio.

No cambies el algoritmo para obtener mejores resultados artificialmente.

Preserva los cambios locales preexistentes.

Presenta los resultados y espera mi aprobación antes de iniciar experimentos de concurrencia o integración en producción.

### L2 — Unicode compatibility investigation before tokenizer implementation

2026-11-28: Read-only mapping confirmed Python expansion order in `scripts/performance/phase1b_hash_embed.py:53-76`: ASCII camel boundary insertion, whole-string Unicode lower, ASCII-only alphanumeric extraction, raw token then adjacent stem, anchors last in cluster order. The venv reports CPython 3.12.15/UCD 15.0.0. An exhaustive scalar comparison against Rust 1.99.1 found 55 `char::to_lowercase()` mappings for characters unassigned in UCD15; those scalar mismatches alone did not change ASCII tokens. An independent source challenge disproved the premise that `str::to_lowercase()` plus 55 scalar overrides is enough: its Final_Sigma context uses Unicode 17 `Cased`/`Case_Ignorable` tables. `AΣ<U+0897>A` yields `aς<U+0897>a` in Python 3.12.15 but `aσ<U+0897>a` in Rust 1.99.1; U+0897 is newly Case_Ignorable in Unicode 17. U+1C89 similarly demonstrates newly Cased behavior. The current design records a no-dependency compatibility layer with frozen UCD15 contextual property data, scalar passthrough exceptions, ASCII scanning, and a separate surrogate-safe fallback; it is documented before tokenizer code in `experiments/rust_embeddings/UNICODE_COMPATIBILITY.md`. Sources: Python re/lower docs; Rust char/str lowercase docs; CPython v3.12.15 `unicodeobject.c`; official Unicode15/17 `DerivedCoreProperties.txt`; Rust 1.99.1 generated Unicode tables. No tokenizer/core code has been implemented yet.

### L3 — T1 Unicode specification work-unit commit

2026-11-28: Added `experiments/rust_embeddings/UNICODE_COMPATIBILITY.md` and froze the discovered Python 3.12.15/UCD15 versus Rust 1.99.1/UCD17 differences before tokenizer implementation. The note documents ASCII regex semantics, the 55 scalar mapping differences, the Final_Sigma property-version counterexample, isolated surrogates, and the proposed no-new-crate compatibility boundary. `git diff --cached --check` passed. Work-unit commit: b29aa12 (`docs(experiments): specify Unicode compatibility for embeddings`). Risk: none; docs/plan only.

### L4 — T2/T3 Prototype B implementation and differential evidence

2026-11-28: Added the independent full-text Rust core and PyO3 APIs, reusing the Phase 2B accumulator; generated UCD15 contextual-property ranges and pinned lowercase compatibility; added stage-by-stage, seeded, surrogate, invalid-input, persisted-row, and full-search tests. Prototype A remains independently buildable. Rust workspace tests/fmt/Clippy/release examples passed; the CPython 3.12.15 reference and Phase 2B differential suites are included in the final validation. Known custom `__index__` dimensions behavior is explicitly pinned as a mismatch, so no unrestricted equivalence is claimed. Work-unit commit: 158624c (`feat(experiments): add full-text Rust embedding prototype B`). Risk: item 3 (experimental PyO3 API and shared accumulator behavior); isolated scope and differential tests cover the requested compatibility contract.

### L5 — T4/T5 randomized benchmark, memory probes, and read-only search audit

2026-11-28: Added the release-mode paired/interleaved A/B/Python/native-core matrix, individual/microbatch/full-batch cases, expansion-only probes, full indexing/search checks, and read-only SQLite/JSON/cosine/ranking/result-construction attribution. The initial Python `ru_maxrss` deltas were invalid because imports had already set the high-water mark; their exact outputs were archived under `artifacts/performance/phase2c/probes/initial_ru_maxrss/`, and only memory probes were rerun using parent-sampled post-import RSS baselines. T5 retains the search audit as diagnostics, not an optimization. Harness tests passed. Work-unit commit: a1be4b7 (`test(experiments): benchmark Phase 2C pipeline and search`). Risk: none; SQLite writes are confined to disposable temporary fixture databases, and the production search path was read-only.

### L6 — T6 measured report, learning guide, and close-out checks

2026-11-28: Generated `artifacts/performance/phase2c/{report.md,results.json,learning.md}` and preserved the superseded first-attempt artifacts under `probes/initial_ru_maxrss/`. On the 814-chunk corpus, B PyO3 batch median was 102.003 ms vs Python 623.708 ms and A batch 301.047 ms; end-to-end B indexing was 1861.1 ms vs Python 2456.4 ms; search bundles remained near 286–293 ms across providers. Full-batch Python-traced peak was 23.56 MiB for A vs 1.78 MiB for B. Search audit attributed the largest per-query stages to JSON decode (~36 ms) and cosine (~25–37 ms), while query embedding/ranking/result dictionaries were small. Overall equivalence remains false because `IndexDimension().__index__` behavior differs; no integration/concurrency work followed. Final validation: Rust workspace tests (5 accumulator + 8 B core) pass, fmt/clippy/release examples pass, Phase 2B/2C and relevant search/storage tests report 108 passed/1 skipped, Ruff check/format pass, documented learning example imports and matches individual/batch output, JSON parses and regenerates the report exactly, historical Phase 0/1B/2B hashes match, archived initial attempt hash matches, and production search/main packaging/storage schema have no new diff. Work-unit commit: 3783a46 (`docs(performance): report Phase 2C Rust embedding results`). Risk: none; only requested experimental/report artifacts changed.
