# Phase 2B Experimental Rust Embedding Prototype A

Objective: Build an isolated PyO3/Maturin prototype for the current embedding kernel and measure exact compatibility and performance against Python.
Branch: feat/wave6-implementation at cec4231; preserve all pre-existing local changes and Phase 0/1B artifacts.
Task file: odd/tasks/phase2b-rust-embedding-a.md. Delivery: local experiment only; no production integration, push, PR, or merge. Strategy: single-pr. Forecast: about 1,800 authored lines; generated benchmark artifacts excluded. Runner: project-local Nix devShell, existing .venv CPython 3.12.15, pytest, Cargo release.

## Specs

### S1 — Resolve a reproducible NixOS toolchain

Authorized scope: Add an isolated Nix development shell under experiments/rust_embeddings with a pinned flake lock. Do not modify global Nix configuration or root packaging.

User requirements: “Comprueba la disponibilidad de rustc, Cargo, Rustfmt, Clippy, Maturin y Python.” “Registra sus versiones y el entorno efectivo.” “Ten en cuenta que el sistema utiliza NixOS.” “Si faltan herramientas, presenta una solución reproducible y espera aprobación antes de instalarlas o modificar el entorno.” “No modifiques la configuración global del sistema.”

Acceptance: Record the NixOS host, tool paths/versions, Python, and relevant environment. The shell provides Rust, Rustfmt, Clippy, and Maturin; use the existing CPython 3.12.15 venv. Root pyproject.toml and global configuration remain unchanged.

Checks: Enter the pinned devShell; record nix, rustc, cargo, rustfmt, clippy-driver, maturin, and Python versions; verify the Python interpreter and Cargo.lock.

### S2 — Re-run Phase 1B comparisons with controlled ordering

Authorized scope: Add a new methodology runner and results path; preserve Phase 0/1B. Compare original Python and hash_cache in randomized paired blocks. Isolate search query embedding with a shared golden-vector database and precalculated-vector control.

User requirements: “Repite las comparaciones Python original y hash_cache mediante bloques pareados, intercalados y aleatorizados.” “Registra la semilla, orden efectivo y condiciones de ejecución.” “Investiga la regresión de búsqueda utilizando una base compartida con vectores dorados y un control con embeddings precalculados.” “Conserva intactos los resultados históricos.”

Acceptance: Record seed, effective order, corpus identity, environment, available sensor/load data, raw samples, warmups, and statistics. All conditions use byte-identical seeded vectors. Historical artifacts remain unchanged.

Checks: Verify both Python variants against golden outputs; compare provider and precalculated-query search controls; confirm historical artifact hashes are unchanged.

### S3 — Implement a safe standalone Rust core

Authorized scope: Create an isolated Cargo workspace with a core crate and a separate PyO3 binding crate. Implement prototype A only: weighted tokens, MD5, big-endian u128, buckets, attenuation, ordered f64 accumulation, and CPython 3.12.15-compatible L2 normalization. Keep token expansion in Python.

User requirements: “Separa el núcleo Rust de los bindings PyO3.” “Implementa únicamente el prototipo A:” “Recepción de tokens ponderados.” “Hashing MD5.” “Interpretación big-endian mediante u128.” “Selección de buckets.” “Atenuación de pesos.” “Acumulación en f64.” “Normalización L2 compatible con CPython 3.12.15.” “Mantén la expansión de tokens en Python.” “Utiliza código seguro, idiomático, sencillo y comprensible. Evita abstracciones innecesarias, clones injustificados y panics ante entradas externas.” “No implementes todavía el prototipo B.”

Acceptance: The core has no PyO3 dependency; bindings depend on core. External failures return explicit errors, not panics. Dependencies are justified and locked. Do not add Rayon, Tokio, explicit SIMD, or project-owned unsafe code.

Checks: Unit-test digest bytes, endian interpretation, bucket/weight selection, accumulation order, compensated sum, normalization, empty input, and error behavior. Build/test debug and release.

### S4 — Expose experimental Python APIs

Authorized scope: Expose embed_expanded(tokens, dimensions) and embed_expanded_batch(batch, dimensions) from the isolated extension. Keep production imports and provider selection unchanged.

User requirements: “Expón las APIs:” “embed_expanded(tokens, dimensions)” “embed_expanded_batch(batch, dimensions)” “No integres la extensión en producción.”

Acceptance: Build and import using the isolated environment and existing venv. Python expansion remains the source of weighted tokens. Single/batch results preserve order and Python-facing errors.

Checks: Build/import smoke test and differential tests against the frozen reference, including heterogeneous batch lengths.

### S5 — Prove compatibility before performance

Authorized scope: Reuse the Phase 1B golden fixture; test bitwise f64 equality, JSON serialization, full-search output, invalid dimensions, and reproducible generated inputs.

User requirements: “Reutiliza los fixtures dorados.” “Comprueba igualdad bit a bit de los valores f64.” “Reproduce y prueba la suma compensada de CPython 3.12.15.” “Comprueba dimensiones alternativas, Unicode, colisiones, tokens repetidos, entradas vacías y comportamiento inválido.” “Comprueba serialización JSON desde Python y resultados completos de búsqueda.” “Añade pruebas diferenciales con entradas generadas mediante semillas reproducibles.” “Si alguna etapa no conserva igualdad exacta, detente y explica la incompatibilidad.” “No relajes los contratos para conseguir mejores benchmarks.”

Acceptance: Every float matches by bits, serialization and search rankings match, and invalid behavior is not normalized silently. Any exact mismatch stops performance conclusions and further integration.

Checks: Golden suite; seeded differential inputs; dimensions 1/32/64/128; Unicode passed through Python expansion; collision/repetition; JSON and isolated full-search results.

### S6 — Establish release-mode performance evidence

Authorized scope: Compare Python original, Python hash_cache, native Rust core, PyO3 per-entry, and PyO3 batch. Measure expansion, native kernel, conversions, calls, pipeline, memory, event loop, indexing, and search separately.

User requirements: “Python original.” “Python hash_cache.” “Núcleo Rust con datos nativos precargados.” “Rust mediante PyO3 por entrada.” “Rust mediante PyO3 por lote.” “Utiliza compilación release.” “Mide por separado expansión Python, cálculo nativo, llamadas PyO3 y pipeline completo.” “Incluye tiempos de pared, CPU, mediana, p95, MAD, IQR, RSS, throughput, indexación y búsqueda.” “Mide la memoria nativa y Python teniendo en cuenta las limitaciones de cada herramienta.” “Registra el comportamiento del event loop, pero deja el rediseño concurrente para una fase posterior.”

Acceptance: Keep raw uninstrumented samples; separate profiling/allocation runs. Explain tracemalloc as Python-only and RSS as process-level. All variants use identical corpus/query inputs. Do not state estimates as measurements.

Checks: 814 original chunks plus short/large inputs and repeated/distinct synthetic inputs; isolated storage; exact outputs; release build; report CPU/wall distributions, memory method, throughput, index/search, and event-loop heartbeat.

### S7 — Validate and document locally

Authorized scope: Run Cargo, formatting, Clippy, release, Maturin/import, equivalence, and relevant project tests. Generate Phase 2B report, results, and learning docs.

User requirements: “cargo test” “cargo fmt --check” “cargo clippy” “Compilación release.” “Construcción e importación de la extensión experimental.” “Pruebas de equivalencia Python/Rust.” “Pruebas relevantes del proyecto original.” “artifacts/performance/phase2b/report.md” “artifacts/performance/phase2b/results.json” “artifacts/performance/phase2b/learning.md” “Cada archivo Rust creado.” “Cada función y su firma.” “Los tipos utilizados y su representación.” “Ownership y borrowing.” “Asignaciones, copias y conversiones.” “Gestión de errores.” “Funcionamiento de Cargo, PyO3 y Maturin.” “Diferencias relevantes respecto a Python.” “Qué decisiones favorecen el rendimiento y cuáles todavía requieren evidencia.” “Incluye ejemplos pequeños que pueda reproducir personalmente para comprender los conceptos.”

Acceptance: Artifacts do not overwrite historical results and contain measured evidence and limitations. Main packaging, dependencies, production source, storage, and provider stay unchanged.

Checks: cargo test; cargo fmt --check; cargo clippy; release build; Maturin build/import; targeted parity; relevant original tests; validate JSON/report consistency and inspect changed paths.

## Tasks

- T1 — Isolated NixOS toolchain and paired Python/hash_cache methodology; S1-S2; inline; complete; commit: 0abe03ce7dd9.
- T2 — Rust core with CPython-compatible numerical behavior and golden tests; S3,S5; inline; complete; commit: 1615ebc6e2b8.
- T3 — PyO3 single/batch APIs and isolated build/import; S4; inline; complete; commit: 9609a5ab074a.
- T4 — Differential, JSON, search, performance, memory, and event-loop experiments; S2,S5-S6; inline; complete; commit: 4809c8a.
- T5 — Final validation and report/results/learning artifacts; S7; inline; complete; commit: b04a6f4.

## Log

### L1 — Original user request (verbatim)

Apruebo la Fase 2A.

Autorizo la Fase 2B: implementación del prototipo A en Rust, completamente aislado del código de producción.

El objetivo es construir nuestra primera extensión nativa funcional, aprender su arquitectura y comprobar su compatibilidad y rendimiento frente a Python.

## Etapa 1 — Entorno y herramientas

- Comprueba la disponibilidad de rustc, Cargo, Rustfmt, Clippy, Maturin y Python.
- Registra sus versiones y el entorno efectivo.
- Ten en cuenta que el sistema utiliza NixOS.
- Si faltan herramientas, presenta una solución reproducible y espera aprobación antes de instalarlas o modificar el entorno.
- No modifiques la configuración global del sistema.

## Etapa 2 — Validación metodológica

- Repite las comparaciones Python original y hash_cache mediante bloques pareados, intercalados y aleatorizados.
- Registra la semilla, orden efectivo y condiciones de ejecución.
- Investiga la regresión de búsqueda utilizando una base compartida con vectores dorados y un control con embeddings precalculados.
- Conserva intactos los resultados históricos.

## Etapa 3 — Implementación Rust V1

Crea un workspace experimental bajo experiments/rust_embeddings/.

Separa el núcleo Rust de los bindings PyO3.

Implementa únicamente el prototipo A:

- Recepción de tokens ponderados.
- Hashing MD5.
- Interpretación big-endian mediante u128.
- Selección de buckets.
- Atenuación de pesos.
- Acumulación en f64.
- Normalización L2 compatible con CPython 3.12.15.

Expón las APIs:

- embed_expanded(tokens, dimensions)
- embed_expanded_batch(batch, dimensions)

Mantén la expansión de tokens en Python.

Utiliza código seguro, idiomático, sencillo y comprensible. Evita abstracciones innecesarias, clones injustificados y panics ante entradas externas.

Justifica las dependencias y fija sus versiones mediante Cargo.lock.

No implementes todavía el prototipo B.

## Etapa 4 — Compatibilidad

- Reutiliza los fixtures dorados.
- Comprueba igualdad bit a bit de los valores f64.
- Reproduce y prueba la suma compensada de CPython 3.12.15.
- Comprueba dimensiones alternativas, Unicode, colisiones, tokens repetidos, entradas vacías y comportamiento inválido.
- Comprueba serialización JSON desde Python y resultados completos de búsqueda.
- Añade pruebas diferenciales con entradas generadas mediante semillas reproducibles.
- Si alguna etapa no conserva igualdad exacta, detente y explica la incompatibilidad.

No relajes los contratos para conseguir mejores benchmarks.

## Etapa 5 — Rendimiento

Compara:

1. Python original.
2. Python hash_cache.
3. Núcleo Rust con datos nativos precargados.
4. Rust mediante PyO3 por entrada.
5. Rust mediante PyO3 por lote.

Utiliza compilación release.

Mide por separado expansión Python, cálculo nativo, llamadas PyO3 y pipeline completo.

Incluye tiempos de pared, CPU, mediana, p95, MAD, IQR, RSS, throughput, indexación y búsqueda.

Mide la memoria nativa y Python teniendo en cuenta las limitaciones de cada herramienta.

No introduzcas todavía Rayon, Tokio, SIMD explícito ni unsafe propio.

Registra el comportamiento del event loop, pero deja el rediseño concurrente para una fase posterior.

## Etapa 6 — Validación técnica

Ejecuta:

- cargo test
- cargo fmt --check
- cargo clippy
- Compilación release.
- Construcción e importación de la extensión experimental.
- Pruebas de equivalencia Python/Rust.
- Pruebas relevantes del proyecto original.

## Etapa 7 — Documentación educativa

Genera:

- artifacts/performance/phase2b/report.md
- artifacts/performance/phase2b/results.json
- artifacts/performance/phase2b/learning.md

En learning.md explica:

- Cada archivo Rust creado.
- Cada función y su firma.
- Los tipos utilizados y su representación.
- Ownership y borrowing.
- Asignaciones, copias y conversiones.
- Gestión de errores.
- Funcionamiento de Cargo, PyO3 y Maturin.
- Diferencias relevantes respecto a Python.
- Qué decisiones favorecen el rendimiento y cuáles todavía requieren evidencia.

Incluye ejemplos pequeños que pueda reproducir personalmente para comprender los conceptos.

## Restricciones

No modifiques código de producción, uv_build, pyproject.toml principal, dependencias principales, esquema de almacenamiento ni arquitectura.

Preserva los cambios locales existentes y los artefactos históricos.

No incorpores optimizaciones avanzadas antes de establecer el baseline Rust V1.

No integres la extensión en producción.

Presenta los resultados, limitaciones, problemas encontrados y recomendaciones. Espera mi aprobación antes de iniciar el prototipo B o una optimización adicional.

### L2 — Toolchain authorization

2026-11-28: The user explicitly authorized a project-local isolated Nix devShell and nix develop to download missing tools to the Nix store, without modifying global Nix configuration.

### L3 — T1 implementation and methodology evidence

2026-11-28: Added a pinned project-local Nix devShell and entered it successfully. Toolchain: NixOS 26.11.20261020.02c087f; rustc 1.99.1; Cargo 1.99.0; Rustfmt 1.10.0; Clippy 0.1.99; Maturin 1.15.0; existing venv CPython 3.12.15. Added a seeded interleaved benchmark runner and ran 30 paired blocks after 3 warmups on the exact 44-file/814-chunk Phase 0 corpus (SHA256 f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc). Original Python median was 636.086 ms; hash_cache was 392.674 ms; paired median candidate-minus-reference was -219.528 ms. The unchanged _expand_tokens schedule control had a paired median delta of -0.730 ms and MAD 31.156 ms, supporting order/load noise rather than an algorithm difference. Full-search on one shared 814-golden-vector SQLite DB produced identical results for reference, hash_cache query embedding, and precomputed query embeddings. Paired median hash_cache-minus-reference was +6.733 ms (MAD 18.141 ms); the historical 50.9 ms regression was not reproduced and is not attributable to hash_cache from this control. Search DB logical content and both historical Phase 1B artifact hashes were unchanged. The host reported powersave governor, ~1.6 GHz sampled frequency, and load averages around 5.7-7.3; sensors are coarse snapshots. Methodology unit tests: RED for the missing runner, then GREEN (4 passed). Cargo registry access has not been used; Cargo dependencies/build remain pending explicit authorization for crates.io access.

### L4 — T1 work-unit commit

T1 implementation and methodology results are committed as 0abe03ce7dd9 (feat(experiments): add Phase 2B benchmark methodology). This commit contains only the isolated Nix environment, methodology harness/test, its Phase 2B evidence JSON, and this feature task document.

### L5 — Cargo registry authorization

2026-11-28: The user explicitly authorized Cargo to access crates.io and download the public dependencies selected for this isolated prototype into a local Cargo cache, without credentials or publishing. The cache is isolated at /tmp/cli-agent-phase2b-cargo-home.

### L6 — T2 Rust core implementation and verification

2026-11-28: Implemented the standalone embedding-core crate, exact MD5 big-endian u128 hashing, ordered f64 bucket accumulation, attenuation, signed dimension edge cases, fallible vector reservation, and CPython 3.12-compatible Neumaier compensation for normalization. The version-pinned dependency is md-5 0.11.0 with Cargo.lock tracking its digest support crates. The algorithm was checked against CPython 3.12.15's own builtin_sum source (v3.12.15/Python/bltinmodule.c, float loop and final compensation) and the runtime result sum([1e16, 1.0, -1e16]) == 1.0. RED was the expected unresolved-core API failure; GREEN: 5 core tests passed in debug and release; cargo fmt --check and clippy -D warnings passed. No project-owned unsafe code or production edits.

### L7 — Seeded parity fixture correction

2026-11-28: After the user authorized a test-only correction, updated the seeded differential test to instantiate the frozen Python reference with the same randomly selected dimensions as the Rust API. No Rust implementation changed. The full extension parity gate then passed (7 tests): all 10 golden vectors bitwise and serialized exactly, single/batch equality, 128 seeded differential strings across dimensions 1/32/64/128, and all four invalid-dimension fixtures.

### L8 — T3 work-unit commit

T3 PyO3 bindings, isolated Maturin configuration, and exact-parity tests are committed as 9609a5ab074a (feat(experiments): add PyO3 embedding APIs). Maturin release build/import, workspace cargo test, formatting, and Clippy all passed.

### L9 — T4 exact parity and performance results

2026-11-28: Added a release-mode comparison harness, native preloaded-token benchmark example, and full persisted-vector/search parity test. The mandatory pre-performance gate passed 8 extension tests, and the combined focused suite later passed 19 tests. On the hash-verified Phase 0 corpus (44 files/814 chunks; SHA-256 f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc), 30 paired timing repetitions measured median complete embedding at 564.8 ms Python original, 358.9 ms hash_cache, 260.3 ms PyO3 individual, and 271.2 ms PyO3 batch. Full fresh SQLite indexing medians were 2.188 s Python and 1.881 s PyO3 individual; full search on a shared golden-vector DB was 194.5 ms Python, 230.8 ms PyO3 individual, and 196.4 ms with precomputed query embeddings, so no search speedup was demonstrated. PyO3 batch showed 24.7 MB Python-traced peak versus 2.1 MB for individual and was slower in these real-corpus pipeline/index medians. All persisted provider rows and search results matched exactly; Phase 0, Phase 1B, and methodology artifact hashes remained unchanged. CPU numbers are process-wide, no cProfile attribution was run, and PyO3 conversion/core/result costs are not separately instrumented. A standalone isolated pytest invocation without --no-cov exited nonzero because the repository-wide 85% coverage threshold applies; the requested focused tests pass with --no-cov. Work-unit commit: 4809c8a (feat(experiments): benchmark Rust embedding performance).

### L10 — T5 final validation and learning guide

2026-11-28: Completed `artifacts/performance/phase2b/learning.md` with file/function maps, Rust types and ownership, conversions and allocations, error mapping, Cargo/PyO3/Maturin, compatibility constraints, measurement interpretation, and reproducible examples. The example ran successfully. Final focused Python/search suite passed (`19 passed in 2.00s`), `results.json` parsed successfully, and the learning guide passed `git diff --check`; the Rust workspace format, tests, Clippy, release build, Maturin import, Ruff, and extension parity validations had already passed. Learning guide work-unit commit: b04a6f4 (docs(experiments): add Rust embeddings learning guide). All Phase 2B deliverables are complete; production source, root packaging, dependencies, storage, and architecture were not changed. Risk: none; this closure only records the already authorized isolated experiment and its documentation.
