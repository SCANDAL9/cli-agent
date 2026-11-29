# Phase 2F: End-to-End Streaming, Reproducibility, and Integration Readiness
Objective: Determine whether experimental Prototype B can be prepared for a partial, reversible integration without changing production.
Branch: `feat/wave6-implementation`. Delivery: `exception-ok`, local work-unit commits only; no push or PR per user instruction. Runner: project `.venv` + `nix develop ./experiments/rust_embeddings`.
Forecast: approximately 1,500 authored changed lines excluding generated measurement JSON; estimate only, with no artificial line cap.

## Specs

### S1 — Reproducibility, complete checks, and clean-checkout inputs
User requirements:
> “Ejecuta la suite experimental completa y las pruebas relevantes de producción sobre el estado posterior a la corrección del semáforo.”
> “Ejecuta las pruebas Rust, Clippy, fmt y compilación release.”
> “Utiliza el entorno Nix reproducible existente.”
> “Investiga la dependencia de los archivos no versionados de scripts/performance/.”
> “Determina por qué el checkout limpio produjo 813 chunks mientras el entorno medido produjo 814.”
> “Identifica y documenta todas las entradas necesarias para reproducir los experimentos.”
> “Diseña una reproducción desde un checkout limpio sin depender de archivos locales accidentales.”
> “No incorpores modificaciones locales ajenas a esta fase.”
> “Conserva todos los resultados históricos.”

Acceptance: Run the full experimental and relevant production suites after the Phase 2E semaphore fix, along with Rust tests/fmt/Clippy/release in the existing Nix shell. Enumerate actual clean-checkout inputs and hashes. The 813/814 discrepancy is now proven to be the historically measured dirty LSP source's nested `_spawn_client` chunk; reproduce clean HEAD's own corpus separately rather than copying that unrelated production diff. Demonstrate a scratch clean-checkout reproduction without staging unrelated user files. Preserve the historical Phase 0–2E artifacts byte-for-byte.

### S2 — Audit the production-shaped indexing path read-only
User requirements:
> “Analiza de forma no destructiva el recorrido completo desde los archivos del repositorio hasta los embeddings persistidos.”
> “Lectura de archivos.”
> “Parsing mediante Tree-sitter.”
> “Generación de chunks.”
> “Materialización de listas.”
> “Retención de textos y árboles sintácticos.”
> “Conversiones Python/Rust.”
> “Generación de embeddings.”
> “Persistencia SQLite/FTS5.”
> “Transacciones.”
> “Operaciones síncronas ejecutadas en el event loop.”
> “Distingue las estructuras que necesitan conservarse de las que podrían consumirse incrementalmente.”

Acceptance: Trace the real repository pipeline with file:line evidence, distinguish observed behavior from inference, and keep this audit read-only. Identify retention boundaries, transaction boundaries, and sync work in async methods. Do not optimize or modify the production path.

### S3 — Incremental experimental pipeline with end-to-end backpressure
User requirements:
> “Implementa dentro del harness aislado un pipeline que:”
> “Produzca archivos y chunks incrementalmente.”
> “Evite cargar todos los textos de entrada.”
> “Genere microlotes de forma perezosa.”
> “Mantenga el orden original.”
> “Utilice Prototype B mediante un worker con GIL liberado.”
> “Conserve el dispatcher y fallback Python.”
> “Consuma y libere resultados progresivamente.”
> “Mantenga la ventana acotada de trabajo pendiente.”
> “Aplique backpressure desde el consumidor hasta el productor.”
> “Investiga límites tanto por número de elementos como por bytes de entrada.”
> “Contempla explícitamente el comportamiento ante un único elemento que supere el presupuesto de memoria de un lote.”
> “No cambies el algoritmo de embeddings ni la representación persistida.”

Acceptance: Add a lazy file/chunk-to-batch pipeline only within the experiment harness. Bound both item count and UTF-8 input bytes, preserve file/chunk/result order, and reuse the exact Python fallback/Prototype B dispatcher and corrected Phase 2E in-flight window. Define and test oversized-single-item behavior without silent truncation or dropping. Stream output/checksum consumption rather than retaining all embeddings. Keep the embedding algorithm, production schema, and persisted vector representation unchanged.

### S4 — Revalidate item and byte microbatching
User requirements:
> “32 elementos.”
> “64 elementos.”
> “128 elementos.”
> “256 elementos.”
> “512 elementos.”
> “Microlotes limitados adicionalmente por bytes.”
> “Comienza con un worker y capacidad de cola dos.”
> “Mide:”
> “Tiempo real y CPU.”
> “Throughput.”
> “RSS del proceso y consumo agregado.”
> “Pico de asignaciones Python.”
> “Bytes admitidos y retenidos.”
> “Latencia del event loop.”
> “Latencia de consultas pequeñas.”
> “Espera en cola.”
> “Tiempo de cancelación efectiva.”
> “Utiliza comparaciones intercaladas, orden reproducible y suficientes repeticiones según los recursos disponibles.”
> “No declares un tamaño óptimo si la evidencia no permite distinguirlo del ruido.”

Acceptance: Compare materialized and streaming variants using fixed seeded/interleaved order, starting at one worker and queue capacity two. Record actual repeat counts and all requested time, CPU, throughput, memory, byte-retention, heartbeat, query, queue, and cancellation metrics. Do not overstate p95 or select a winner when repetitions/noise do not support it.

### S5 — Safe scaling and incremental workload generation
User requirements:
> “Compara el harness materializado con el pipeline incremental utilizando:”
> “Corpus real de 814 chunks.”
> “1k chunks.”
> “5k chunks.”
> “10k chunks.”
> “50k chunks, únicamente si las mediciones previas y los límites de seguridad permiten continuar.”
> “Genera los workloads replicados o sintéticos de forma incremental.”
> “Evita que el propio generador de fixtures retenga todos los datos.”
> “Utiliza checksums incrementales para verificar igualdad exacta sin almacenar todos los resultados de referencia simultáneamente.”
> “Comprueba si la memoria de trabajo permanece acotada al aumentar el volumen de datos.”
> “Distingue memoria del pipeline, memoria de parsing, estructuras globales, almacenamiento y memoria del harness.”
> “No aumentes los límites de seguridad para forzar la finalización.”

Acceptance: Generate replicated/synthetic workloads incrementally, compare reference and streaming checksums in order, and retain Phase 2D/2E resource caps/checkpoints. Attempt 50k only after smaller runs demonstrate sufficient memory headroom and bounded working set; otherwise record a justified skip without raising caps. Separate process/worker, Python allocation, parser, storage, global workload, and harness memory as far as the tools allow.

### S6 — Isolated persistence and event-loop attribution
User requirements:
> “Utiliza exclusivamente almacenamiento experimental y aislado.”
> “Compara:”
> “Pipeline Python de referencia.”
> “Pipeline Python incremental.”
> “Prototype B incremental con worker y GIL liberado.”
> “Mantén equivalentes las transacciones, durabilidad, filas persistidas y comportamiento de búsqueda.”
> “Mide por separado:”
> “Lectura.”
> “Parsing.”
> “Generación de chunks.”
> “Embeddings.”
> “Persistencia.”
> “Actualización FTS5.”
> “Latencia del event loop.”
> “Investiga si la persistencia síncrona es ahora el principal bloqueo.”
> “No compartas conexiones SQLite entre hilos sin verificar su contrato de uso.”
> “No modifiques el esquema ni el almacenamiento de producción.”

Acceptance: Use only disposable SQLite/FTS5 databases. Compare Python materialized, Python incremental, and Prototype B incremental with equivalent transaction scope, durability, row/vector sets, and search outputs. Attribute stages separately where measurable. Keep SQLite connections thread-confined unless their actual contract is verified. Do not change production storage, search, or schema.

### S7 — Lifecycle, cancellation, and failure recovery
User requirements:
> “Cancelación durante lectura.”
> “Cancelación durante parsing.”
> “Cancelación durante una llamada nativa.”
> “Cancelación durante persistencia.”
> “Error del productor.”
> “Error del worker.”
> “Error del consumidor.”
> “Apagado con cola pendiente.”
> “Apagado durante procesamiento.”
> “Reinicio después de un fallo.”
> “Verifica que los permisos del semáforo se liberen correctamente y que no existan tareas huérfanas en los casos probados.”
> “Define qué trabajo puede descartarse, qué trabajo debe completarse y qué operaciones necesitan rollback.”
> “No utilices terminación insegura de hilos.”

Acceptance: Probe each listed lifecycle boundary in the isolated harness, document work that completes/discards and rollback guarantees, assert permits/worker cleanup and exact recovery for tested schedules, and distinguish coroutine cancellation from actual worker stop. Do not claim universal race freedom or use forced thread termination.

### S8 — Reversible integration-readiness design (no production integration)
User requirements:
> “Diseña, sin implementar en producción:”
> “Una interfaz común para los proveedores Python y Rust.”
> “Activación mediante feature flag, desactivada por defecto.”
> “Fallback ante ausencia o incompatibilidad de la extensión.”
> “Propagación de errores inesperados.”
> “Política de compatibilidad Python, Unicode y ABI.”
> “Estrategia de empaquetado y distribución.”
> “Matriz de plataformas soportadas.”
> “Observabilidad.”
> “Estrategia de rollback.”
> “Pruebas diferenciales continuas.”
> “Objetivos medibles de latencia, throughput y memoria.”
> “No inventes requisitos de producción que todavía no estén definidos. Identifica las decisiones que requieren aprobación.”
> “Investiga también el coste de compilación limpia e incremental y el tamaño de los artefactos distribuibles cuando sea posible.”

Acceptance: Produce a reversible readiness decision only. Separate evidence, assumptions, unknowns, and user decisions. Any feature flag/interface/build/deployment proposal is design-only. Measure clean/incremental build time and distributable artifact sizes only if feasible in the existing environment; do not install tools or change root packaging/dependencies.

### S9 — Education, deliverables, and approval boundary
User requirements:
> “Explica los siguientes conceptos relacionándolos con el código experimental:”
> “Iteradores y generadores perezosos.”
> “Streaming.”
> “Microbatching.”
> “Complejidad espacial.”
> “Memoria acotada por elementos y bytes.”
> “Semáforos y permisos.”
> “Head-of-line blocking.”
> “Backpressure integral.”
> “Propagación de errores.”
> “Cancelación cooperativa.”
> “Structured concurrency.”
> “Transacciones y rollback.”
> “RAII y Drop.”
> “Reproducibilidad de builds.”
> “ABI y distribución de extensiones nativas.”
> “Genera:”
> “artifacts/performance/phase2f/report.md”
> “artifacts/performance/phase2f/results.json”
> “artifacts/performance/phase2f/learning.md”
> “artifacts/performance/phase2f/integration_readiness.md”
> “Detente al finalizar la Fase 2F y espera mi aprobación antes de comenzar la integración parcial en producción.”

Acceptance: Create the four requested files without overwriting earlier artifacts. Answer all eleven report questions with evidence, limits, invalid/incomplete runs, and a readiness classification (apt, conditional, or not ready). Include the requested learning concepts with experimental code references. Stop before any production integration or internal parallelism and await explicit approval.

## Tasks
- T1 — S1; route: inline after read-only explorer; status: complete; evidence/commit: clean HEAD is 813, dirty LSP source is 814; clean-source Phase 2F test replay passed; `e06579a`.
- T2 — S2; route: inline; status: complete; evidence/commit: audit documented production pipeline at `src/cli_agent/search.py:229–562`; `e06579a`.
- T3 — S3, S7; route: inline; status: complete; evidence/commit: bounded stream, lifecycle tests, 21 focused tests; `e06579a`.
- T4 — S4, S5, S6; route: inline; status: complete with safety-gated 50k skips; evidence/commit: 110 timed cases, exact checksums, storage comparison; no cap raised; `e06579a`.
- T5 — S8, S9; route: inline; status: complete; evidence/commit: report, results, learning, conditional readiness decision; `e06579a`.

## Log

### L1 — Original user request (verbatim)
~~~text
Apruebo el cierre experimental de la Fase 2E, incluyendo sus limitaciones y la corrección de la ventana de trabajo pendiente.

Python sigue siendo la implementación de producción. Prototype B continúa como candidato experimental.

Autorizo la Fase 2F: streaming integral, reproducibilidad y preparación para producción.

El objetivo es cerrar los problemas pendientes de las fases anteriores y determinar si Prototype B está preparado para una integración parcial, reversible y controlada.

## Etapa 0. Consolidación y reproducibilidad

- Ejecuta la suite experimental completa y las pruebas relevantes de producción sobre el estado posterior a la corrección del semáforo.
- Ejecuta las pruebas Rust, Clippy, fmt y compilación release.
- Utiliza el entorno Nix reproducible existente.
- Investiga la dependencia de los archivos no versionados de scripts/performance/.
- Determina por qué el checkout limpio produjo 813 chunks mientras el entorno medido produjo 814.
- Identifica y documenta todas las entradas necesarias para reproducir los experimentos.
- Diseña una reproducción desde un checkout limpio sin depender de archivos locales accidentales.
- No incorpores modificaciones locales ajenas a esta fase.
- Conserva todos los resultados históricos.

## Etapa 1. Auditoría del pipeline real

Analiza de forma no destructiva el recorrido completo desde los archivos del repositorio hasta los embeddings persistidos.

Identifica:

- Lectura de archivos.
- Parsing mediante Tree-sitter.
- Generación de chunks.
- Materialización de listas.
- Retención de textos y árboles sintácticos.
- Conversiones Python/Rust.
- Generación de embeddings.
- Persistencia SQLite/FTS5.
- Transacciones.
- Operaciones síncronas ejecutadas en el event loop.

Distingue las estructuras que necesitan conservarse de las que podrían consumirse incrementalmente.

## Etapa 2. Streaming integral experimental

Implementa dentro del harness aislado un pipeline que:

- Produzca archivos y chunks incrementalmente.
- Evite cargar todos los textos de entrada.
- Genere microlotes de forma perezosa.
- Mantenga el orden original.
- Utilice Prototype B mediante un worker con GIL liberado.
- Conserve el dispatcher y fallback Python.
- Consuma y libere resultados progresivamente.
- Mantenga la ventana acotada de trabajo pendiente.
- Aplique backpressure desde el consumidor hasta el productor.

Investiga límites tanto por número de elementos como por bytes de entrada.

Contempla explícitamente el comportamiento ante un único elemento que supere el presupuesto de memoria de un lote.

No cambies el algoritmo de embeddings ni la representación persistida.

## Etapa 3. Revalidación de microlotes

Utiliza el harness corregido para comparar:

- 32 elementos.
- 64 elementos.
- 128 elementos.
- 256 elementos.
- 512 elementos.
- Microlotes limitados adicionalmente por bytes.

Comienza con un worker y capacidad de cola dos.

Mide:

- Tiempo real y CPU.
- Throughput.
- RSS del proceso y consumo agregado.
- Pico de asignaciones Python.
- Bytes admitidos y retenidos.
- Latencia del event loop.
- Latencia de consultas pequeñas.
- Espera en cola.
- Tiempo de cancelación efectiva.

Utiliza comparaciones intercaladas, orden reproducible y suficientes repeticiones según los recursos disponibles.

No declares un tamaño óptimo si la evidencia no permite distinguirlo del ruido.

## Etapa 4. Escalabilidad con memoria acotada

Compara el harness materializado con el pipeline incremental utilizando:

- Corpus real de 814 chunks.
- 1k chunks.
- 5k chunks.
- 10k chunks.
- 50k chunks, únicamente si las mediciones previas y los límites de seguridad permiten continuar.

Genera los workloads replicados o sintéticos de forma incremental.

Evita que el propio generador de fixtures retenga todos los datos.

Utiliza checksums incrementales para verificar igualdad exacta sin almacenar todos los resultados de referencia simultáneamente.

Comprueba si la memoria de trabajo permanece acotada al aumentar el volumen de datos.

Distingue memoria del pipeline, memoria de parsing, estructuras globales, almacenamiento y memoria del harness.

No aumentes los límites de seguridad para forzar la finalización.

## Etapa 5. Persistencia y capacidad de respuesta

Utiliza exclusivamente almacenamiento experimental y aislado.

Compara:

1. Pipeline Python de referencia.
2. Pipeline Python incremental.
3. Prototype B incremental con worker y GIL liberado.

Mantén equivalentes las transacciones, durabilidad, filas persistidas y comportamiento de búsqueda.

Mide por separado:

- Lectura.
- Parsing.
- Generación de chunks.
- Embeddings.
- Persistencia.
- Actualización FTS5.
- Latencia del event loop.

Investiga si la persistencia síncrona es ahora el principal bloqueo.

No compartas conexiones SQLite entre hilos sin verificar su contrato de uso.

No modifiques el esquema ni el almacenamiento de producción.

## Etapa 6. Ciclo de vida y recuperación

Diseña y prueba escenarios de:

- Cancelación durante lectura.
- Cancelación durante parsing.
- Cancelación durante una llamada nativa.
- Cancelación durante persistencia.
- Error del productor.
- Error del worker.
- Error del consumidor.
- Apagado con cola pendiente.
- Apagado durante procesamiento.
- Reinicio después de un fallo.

Verifica que los permisos del semáforo se liberen correctamente y que no existan tareas huérfanas en los casos probados.

Define qué trabajo puede descartarse, qué trabajo debe completarse y qué operaciones necesitan rollback.

No utilices terminación insegura de hilos.

## Etapa 7. Preparación de una futura integración

Diseña, sin implementar en producción:

- Una interfaz común para los proveedores Python y Rust.
- Activación mediante feature flag, desactivada por defecto.
- Fallback ante ausencia o incompatibilidad de la extensión.
- Propagación de errores inesperados.
- Política de compatibilidad Python, Unicode y ABI.
- Estrategia de empaquetado y distribución.
- Matriz de plataformas soportadas.
- Observabilidad.
- Estrategia de rollback.
- Pruebas diferenciales continuas.
- Objetivos medibles de latencia, throughput y memoria.

No inventes requisitos de producción que todavía no estén definidos. Identifica las decisiones que requieren aprobación.

Investiga también el coste de compilación limpia e incremental y el tamaño de los artefactos distribuibles cuando sea posible.

## Etapa 8. Aprendizaje

Explica los siguientes conceptos relacionándolos con el código experimental:

- Iteradores y generadores perezosos.
- Streaming.
- Microbatching.
- Complejidad espacial.
- Memoria acotada por elementos y bytes.
- Semáforos y permisos.
- Head-of-line blocking.
- Backpressure integral.
- Propagación de errores.
- Cancelación cooperativa.
- Structured concurrency.
- Transacciones y rollback.
- RAII y Drop.
- Reproducibilidad de builds.
- ABI y distribución de extensiones nativas.

## Etapa 9. Entregables

Genera:

- artifacts/performance/phase2f/report.md
- artifacts/performance/phase2f/results.json
- artifacts/performance/phase2f/learning.md
- artifacts/performance/phase2f/integration_readiness.md

El informe final debe responder:

1. ¿Puede reproducirse el experimento desde un checkout limpio?
2. ¿Pasó la suite completa posterior a la corrección?
3. ¿El streaming limita efectivamente la memoria de entrada y salida?
4. ¿Qué tamaños de microlote son adecuados según el workload?
5. ¿Se completaron los escenarios de 50k dentro de los límites?
6. ¿Qué etapas siguen bloqueando el event loop?
7. ¿La cancelación y recuperación son correctas en los escenarios probados?
8. ¿Cuánto beneficio aporta el streaming en Python sin Rust?
9. ¿Cuánto beneficio adicional aporta Prototype B?
10. ¿Está Prototype B preparado para una integración parcial?
11. ¿Qué riesgos y decisiones siguen pendientes?

Clasifica la preparación como apta, apta con condiciones o no apta, justificando cada criterio mediante evidencia.

## Restricciones

- No integres Rust en producción.
- No introduzcas Rayon, Tokio ni paralelismo interno.
- No cambies el algoritmo de embeddings.
- No modifiques el motor de búsqueda ni el esquema de almacenamiento.
- No cambies el empaquetado principal.
- Preserva los cambios locales preexistentes.
- No realices push ni abras PR.
- No sobrescribas los artefactos históricos.
- Conserva los límites de seguridad y checkpoints.
- Documenta las interrupciones, mediciones incompletas y resultados inválidos.

Detente al finalizar la Fase 2F y espera mi aprobación antes de comenzar la integración parcial en producción.
~~~

### L2 — Read-only pipeline map

The Phase 2E explorer mapped production `CodeChunker`, per-file indexing, sequential directory walking, sync SQLite/FTS5 work in async methods, Phase 2E queue/window behavior, clean-checkout imports, and cancellation gaps. It made no edits, builds, or benchmarks. At that point the 813/814 cause remained unproved.

### L3 — Verified corpus discrepancy and early Phase 2F checks

The dedicated source audit proved Phase 0's `lsp.py` digest matches the dirty local file; the local nested async `_spawn_client` is visited as a Tree-sitter function node and yields the extra chunk. Clean `HEAD` yields 813; current locally measured source matches the Phase 0 corpus hash and yields 814. The Phase 2F implementation is isolated under `experiments/rust_embeddings/bench/` plus its experimental tests: it emits lazy per-file AST chunks, applies count/UTF-8-byte microbatch caps, accounts logical queued bytes plus worker-input/output estimates, and does not retain all embeddings. Two regression tests first failed on missing wall-time separation and retention metrics; after fixes the focused Phase 2F suite passed 17 tests. Ruff, format, and py_compile pass. Full test/build/benchmark evidence is pending; no production source was changed.
### L4 — Phase 2F results and closure

- Clean source archive at the baseline commit has 813 chunks; historical 814 requires dirty `src/cli_agent/lsp.py` (manifest SHA `f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc`). The extra nested function yields one extra Tree-sitter chunk.
- Full legacy experimental tests need eight untracked Phase 0/1B helpers and artifacts. Phase 2F test suite passed from clean source without these.
- Experimental suite: 153 passed; relevant production search: 7 passed; Rust tests: 13 passed; fmt, Clippy, and release build passed.
- Corrected benchmark completed 110 timed cases and exact persisted/search digests; 50k was skipped because the conservative materialized estimate exceeded the existing 384 MiB RSS cap.
- Prototype B improved measured event-loop heartbeat for embedding work, but persistence-inclusive throughput did not beat Python. Synchronous parsing, JSON, SQLite/FTS5 and search remain.
- Readiness is conditional for a later opt-in experiment only; Python remains production and Rust is not integrated.

### L5 — Final verification and approval boundary

- Added `artifacts/performance/phase2f/report.md`, `learning.md`, and `integration_readiness.md`; the corrected benchmark JSON and checkpoint are byte-identical, with invalid initial results retained separately.
- Checks observed: 153 experimental tests, 7 relevant production tests, 19 Phase 2F clean-source tests, 13 Rust tests, fmt, Clippy, and release build all passed.
- No production source, primary packaging, schema, search implementation, or dependencies were changed. Stop before production integration and wait for explicit approval.

### L6 — Final methodology correction

- Final evidence supersedes the preliminary counts and invalid run conclusions above: 155 experimental tests, 7 relevant production tests, 21 clean-source Phase 2F tests, and 13 Rust tests passed; fmt, Clippy, and release build passed.
- The corrected final run uses the production WAL/foreign-key/busy-timeout configuration and production `Path.rglob` traversal order. Earlier attempts remain preserved and explicitly excluded; final `results.json` and checkpoint are byte-identical (SHA-256 `d3634cae8d0a73f8179026101b8a9a4fb5b6b580f4021a4828647cc526eef616`).
- A clean-source archive replay passed 21 tests and yields 813 chunks; the historical 814 corpus requires the unversioned dirty LSP source snapshot. The 50k runs remain skipped by the unchanged RSS gate.
- The final storage audit found WAL/config and traversal-order mismatches in an earlier run; the harness was corrected and regression-tested before the final benchmark. Production files and unrelated worktree changes were not modified by those fixes.

### L7 — Final verification and commit closure

- Independent verification ran the focused 21-test suite in a clean scratch candidate and passed the native checksum/window/no-orphan and transaction rollback/survival probes. It found two documentation blockers: Cargo examples lacked an explicit workspace manifest, and the first preserved-run digest was malformed. One bounded correction batch fixed both; the corrected `cargo metadata` and `cargo fmt` commands passed from scratch repository root, and the preserved digest now matches its JSON and checkpoint.
- Parent spot-check reran the documented Cargo metadata command successfully. All three results/checkpoint pairs are byte-identical; final result/checkpoint SHA-256 is `d3634cae8d0a73f8179026101b8a9a4fb5b6b580f4021a4828647cc526eef616`.
- Final artifacts, test counts, and the conditional readiness decision were read back. Readiness remains conditional for a future opt-in experiment only; Prototype B is not integrated or production-ready by default.
- Risk: item 4 (worker/queue cancellation, bounded in-flight concurrency, and shutdown behavior).
- Work-unit commit `e06579a` (`feat(perf): add bounded phase2f streaming audit`) contains the harness, regressions, and requested artifacts. This stays local; no push or PR was performed.

### L8 — Task evidence recorded

- Recorded `e06579a` against T1–T5 after verifying the commit and staged scope. The documentation-only task tracker update is the closure record; unrelated dirty files remain unstaged and unchanged.

