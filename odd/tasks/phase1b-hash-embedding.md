# Phase 1B Local Hash-Embedding Experiment

Objective: Measure isolated Python-only alternatives to FastLocalEmbeddingProvider while preserving the current algorithm's exact observable behavior.
Branch: feat/wave6-implementation at cec42313b920a080076205cf10a395fe4baa74b7; preserve all pre-existing work and Phase 0 artifacts.
Task file: odd/tasks/phase1b-hash-embedding.md. Delivery: local harness and artifacts only; no production, dependency, storage-schema, packaging, or architecture changes, and no push/PR. Strategy: single-pr (one cohesive experiment; this does not authorize publishing). Forecast: about 900 authored lines, generated result artifacts excluded. Runner: existing .venv Python 3.12.15, standard library, already-installed pytest only.

## Specs

### S1 — Freeze original contracts and golden behavior

Authorized scope: Keep an unmodified reference copy of the current `_expand_tokens` / `_hash_embed` behavior inside the isolated experiment harness. Generate exact golden vectors and cover dimension, normalization, JSON serialization, and deterministic search-result behavior.

User requirements: “Conserva una implementación de referencia sin modificaciones.” “Genera pruebas doradas de los embeddings originales.” “Comprueba igualdad exacta de vectores, dimensiones, normalización, serialización y resultados de búsqueda.” “Incluye casos Unicode, colisiones, tokens repetidos, camelCase, snake_case, entradas vacías, anclas y dimensiones alternativas.” “No cambies silenciosamente el comportamiento ante entradas inválidas.”

Acceptance: The original `src/cli_agent/search.py` is read-only. Golden data is reproducible and exact; invalid dimension/error behavior is recorded and preserved. A fresh temporary local database is used for search correctness checks.

Checks: Run the harness contract suite against both the reference and each candidate variant; verify exact vectors/serialized values and stable ranked search results. No production tests or sources are edited.

### S2 — Characterize the measured workload and establish microbenchmarks

Authorized scope: Reproduce the original 814-chunk workload. Measure raw/weighted/unique/repeated token counts, token/chunk length and frequency distributions, and potential repeated MD5 calculations. Benchmark `_expand_tokens`, `_hash_embed`, and provider `embed_texts` without cProfile/tracemalloc in the timed run.

User requirements: “Utiliza los 814 chunks del corpus original.” “Mide cantidad de tokens originales, ponderados, únicos y repetidos.” “Registra distribuciones de longitud y frecuencia.” “Determina cuántos cálculos MD5 podrían evitarse mediante reutilización.” “Establece un microbenchmark sin instrumentación para _expand_tokens, _hash_embed y embed_texts.”

Acceptance: The input corpus is captured once outside the timed regions; corpus/version/hash and input-shape metadata are recorded. Real corpus and synthetic scaling sets are clearly distinguished. Baseline repetition settings and warmup policy are fixed and reported.

Checks: Recompute the source corpus identity and chunk count; verify token totals against a deterministic reference walk; confirm benchmark output checksum matches the reference.

### S3 — Implement isolated alternatives and exact equivalence tests

Authorized scope: Add experimental-only variants for binary digest conversion, per-call token hash reuse, `isdisjoint`, in-place normalization, and progressive token processing. Evaluate each independently. Combine only variants whose measured results show an improvement without contract regressions.

User requirements: “Sustituir hexdigest e int hexadecimal por digest e int.from_bytes.” “Reutilizar hashes de tokens repetidos dentro de cada llamada.” “Evitar sets temporales mediante isdisjoint.” “Normalizar el vector sin crear una segunda lista.” “Reducir estructuras intermedias mediante procesamiento progresivo.” “Combinar únicamente las optimizaciones que demuestren beneficios.” “Mantén el orden de acumulación y los resultados numéricos originales.” “No introduzcas nuevas dependencias.”

Acceptance: Variants live only under `scripts/performance/` and never monkeypatch production behavior except within isolated child processes used for end-to-end measurements. Every included variant returns exactly the same float vectors and preserves ordering, errors, and serialization.

Checks: Establish RED for golden checks before implementing variants, then GREEN for each variant. Run variants independently before any combined candidate; do not combine a variant that does not demonstrate measured benefit.

### S4 — Measure isolated and end-to-end costs and scalability

Authorized scope: Record wall/CPU time, medians, p95, MAD, IQR, peak RSS, traced allocations in separate runs, MD5 call counts, exact-equivalence results, full indexing and search timings, and small/large workload behavior. Use deterministic real and synthetic scaling inputs.

User requirements: “Tiempo real y CPU.” “Mediana, p95, MAD e IQR.” “Pico RSS y asignaciones Python en ejecuciones separadas.” “Cantidad de hashes calculados.” “Equivalencia exacta de resultados.” “Rendimiento de indexación y búsqueda completa.” “Impacto sobre entradas pequeñas y grandes.” “Realiza pruebas de escalabilidad con workloads reales y sintéticos claramente diferenciados.”

Acceptance: Uninstrumented performance results are separate from cProfile/tracemalloc. Each variant is compared on the identical workload/configuration. Synthetic inputs are labeled and never represented as production workload. RSS/allocation measurements are not combined with raw timing claims.

Checks: Validate per-run counters, search output equivalence, isolated database cleanup, and deterministic statistics. Preserve Phase 0 JSON/report unchanged.

### S5 — Explain architecture and deliver Phase 1B evidence

Authorized scope: Investigate event-loop blocking, the prospective Python/Rust boundary cost, embedding version metadata absence, and remaining Rust candidate boundaries. Produce `artifacts/performance/phase1b/report.md` and `results.json` without changing the Phase 0 baseline.

User requirements: “Investiga, sin modificar la arquitectura:” “El bloqueo del event loop causado por embed_query y embed_texts.” “El coste potencial de la frontera Python/Rust.” “La ausencia de versionado de embeddings persistidos.” “Qué parte del pipeline seguiría siendo candidata para Rust después de optimizar Python.” “Genera report.md y results.json dentro de artifacts/performance/phase1b, sin sobrescribir el baseline.” “Explica los resultados desde una perspectiva educativa, incluyendo por qué cada optimización funcionó o no funcionó.” “Presenta las evidencias y espera mi aprobación antes de incorporar cualquier optimización al código de producción o iniciar la migración a Rust.”

Acceptance: Report answers each requested area with measured evidence or clearly labeled unknowns; it does not claim unmeasured speedups. Production code, dependencies, packaging, storage schema, and architecture remain untouched. Phase 1C/Rust and production changes remain pending separate user approval.

Checks: JSON schema/correctness self-check; regenerate Markdown from JSON and compare; verify baseline artifacts, source hashes, branch, HEAD, and pre-existing worktree state remain preserved.

## Tasks

- T1 — Freeze reference semantics, golden vectors, serialization/search contracts; S1; inline; complete; commit: none; GREEN: `.venv/bin/pytest -q --no-cov scripts/performance/test_phase1b_hash_embed.py` (44 passed; includes exact serialization, search, invalid dimensions, and variants).
- T2 — Reconstruct the 814-chunk workload and establish uninstrumented microbenchmarks; S2; inline; complete; commit: none; 44 files/814 chunks, 181,306 weighted occurrences, 120,009 per-call duplicate hashes; reference `embed_texts` corpus median 619.346 ms wall / 606.266 ms CPU, 15 reps, 3 warmups.
- T3 — Implement and verify five independent exact-equivalence candidates; S3; inline; complete; commit: none; RED: matrix contract failed before variants existed. GREEN: five variants plus the tested combined helper match all golden vectors and invalid-dimension behavior; focused suite 44 passed. A full-index/search smoke indexed all 814 chunks and returned identical results for reference and each variant.
- T4 — Run microbenchmark, resource, end-to-end, and scaling comparisons; S4; inline; complete; commit: none; 15 timing reps (3 warmups), 7 index reps, 15 search reps, 7 scaling reps; 3 isolated RSS and 3 tracemalloc processes per variant. `hash_cache` lowered real-corpus embed median 27.5% and full indexing 12.5%, but small query rose 45.6% and complete search median rose 24.0%; no combined candidate was justified.
- T5 — Analyze boundary/versioning implications, generate and validate report/results, stop before production/Rust; S5; inline; complete; commit: none; report/results generated and Markdown regeneration matched JSON; Phase 0 hashes and production `search.py` hash unchanged; RDD/Rust/production changes not started.

## Log

### L1 — Original user request (verbatim)

Apruebo la Fase 1A.

Autorizo la Fase 1B: experimentación y optimización aislada del algoritmo de embeddings locales en Python.

El objetivo es determinar cuánto rendimiento podemos ganar antes de introducir Rust, preservando exactamente el comportamiento actual.

### Etapa 1: establecer contratos

- Conserva una implementación de referencia sin modificaciones.
- Genera pruebas doradas de los embeddings originales.
- Comprueba igualdad exacta de vectores, dimensiones, normalización, serialización y resultados de búsqueda.
- Incluye casos Unicode, colisiones, tokens repetidos, camelCase, snake_case, entradas vacías, anclas y dimensiones alternativas.
- No cambies silenciosamente el comportamiento ante entradas inválidas.

### Etapa 2: caracterizar el workload

- Utiliza los 814 chunks del corpus original.
- Mide cantidad de tokens originales, ponderados, únicos y repetidos.
- Registra distribuciones de longitud y frecuencia.
- Determina cuántos cálculos MD5 podrían evitarse mediante reutilización.
- Establece un microbenchmark sin instrumentación para _expand_tokens, _hash_embed y embed_texts.

### Etapa 3: experimentos independientes

Evalúa las siguientes alternativas de forma aislada:

1. Sustituir hexdigest e int hexadecimal por digest e int.from_bytes.
2. Reutilizar hashes de tokens repetidos dentro de cada llamada.
3. Evitar sets temporales mediante isdisjoint.
4. Normalizar el vector sin crear una segunda lista.
5. Reducir estructuras intermedias mediante procesamiento progresivo.
6. Combinar únicamente las optimizaciones que demuestren beneficios.

Mantén el orden de acumulación y los resultados numéricos originales.

No introduzcas nuevas dependencias.

### Etapa 4: mediciones

Para cada variante registra:

- Tiempo real y CPU.
- Mediana, p95, MAD e IQR.
- Pico RSS y asignaciones Python en ejecuciones separadas.
- Cantidad de hashes calculados.
- Equivalencia exacta de resultados.
- Rendimiento de indexación y búsqueda completa.
- Impacto sobre entradas pequeñas y grandes.

Realiza pruebas de escalabilidad con workloads reales y sintéticos claramente diferenciados.

### Etapa 5: análisis arquitectónico

Investiga, sin modificar la arquitectura:

- El bloqueo del event loop causado por embed_query y embed_texts.
- El coste potencial de la frontera Python/Rust.
- La ausencia de versionado de embeddings persistidos.
- Qué parte del pipeline seguiría siendo candidata para Rust después de optimizar Python.

### Restricciones

No migres código a Rust todavía.

No cambies el algoritmo MD5, dimensiones, pesos, reglas Unicode ni formato de almacenamiento.

No modifiques código de producción, dependencias, empaquetado ni esquema de base de datos. Implementa las variantes dentro del harness experimental aislado.

Preserva los cambios locales y los artefactos de la Fase 0.

Genera report.md y results.json dentro de artifacts/performance/phase1b, sin sobrescribir el baseline.

Explica los resultados desde una perspectiva educativa, incluyendo por qué cada optimización funcionó o no funcionó.

Presenta las evidencias y espera mi aprobación antes de incorporar cualquier optimización al código de producción o iniciar la migración a Rust.

### L3 — Isolated variants preserve all reference semantics

Implemented experimental-only variants for digest byte conversion, per-call hash reuse, `isdisjoint`, in-place normalization, and progressive weighted-token iteration. The first progressive draft accidentally reused the in-place normalizer, which would have confounded the isolated alternative; it was corrected to the reference list-normalization path before timing. The combined helper is tested across all golden vectors and invalid dimensions, but production remains unchanged. Focused suite: 44 passed. A smoke run of isolated SQLite full-index/search paths confirmed 814 chunks and identical search results across all variants.

### L2 — Phase 0 baseline and golden contract setup

Confirmed current HEAD and corpus hash match the approved Phase 0 baseline. Captured ten exact vector fixtures and three isolated SQLite search-result fixtures from the unchanged production provider, including Unicode, token collisions, duplicates, camel/snake identifiers, concept anchors, empty input, and dimensions 1/32/64/128. The harness now contains a frozen reference copy plus production-parity tests; invalid dimension behavior is captured by exception type/result. Initial tests exposed harness-fixture issues only; after path normalization and test correction, 28 checks pass with the repository's coverage plugin disabled for this focused suite. No production source or Phase 0 artifact changed, and no dependency was installed.

### L4 — Phase 1B measurements and outcome

Measured on the verified 814-chunk corpus with CPython 3.12.15: 121,852 raw token occurrences (3,288 globally unique), 181,306 weighted tokens / baseline MD5 operations, 61,297 distinct weighted tokens within calls, and 120,009 repeated per-call hashes theoretically avoidable (66.2%). Timed uninstrumented runs were 15 repetitions with 3 warmups; indexing 7, search 15, scaling 7. `hash_cache` measured 448.717 ms vs 619.346 ms for `embed_texts` (27.5% lower median wall), and full indexing 2,033.1 ms vs 2,322.8 ms (12.5% lower), but full search median was 263.1 ms vs 212.2 ms (24.0% higher) and the small query case was 45.6% slower. Thus it is a batch-indexing candidate, not a universal provider replacement. Digest-byte, `isdisjoint`, in-place normalization, and progressive alternatives did not justify combination; progressive lowered traced peak from 2.03 MiB to 1.74 MiB but was not faster. RSS delta was approximately 0.76 MiB for reference and 0.77 MiB for hash cache, within the sampling resolution. Phase 0 cProfile remains attribution only: median app-Python self CPU share 51.75%, native C 45.84%; `_hash_embed` 1.114 s and `_expand_tokens` 0.625 s self CPU across five instrumented samples. The asyncio heartbeat was delayed 35 ms by `embed_query` on the largest chunk and 662 ms by `embed_texts` on all 814. `.venv/bin/ruff check ...` passed and the Phase 1B focused suite passed 44 tests. Outputs: `artifacts/performance/phase1b/report.md` and `results.json`. Exact regeneration from results JSON passed; SHA-256s of Phase 0 JSON/report and production `search.py` match the pre-run values.
