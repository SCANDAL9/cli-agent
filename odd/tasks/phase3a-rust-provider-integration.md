# Phase 3A: Opt-in Rust Provider Integration
Objective: Integrate Prototype B experimentally behind an explicit opt-in while preserving Python as production default.
Branch: feat/wave6-implementation. Baseline: afd4cf2. Delivery: exception-ok; local work-unit commits only, no push/PR/publication. Runner: project .venv plus nix develop ./experiments/rust_embeddings.
Forecast: approximately 2,200 authored changed lines excluding generated measurement JSON; estimate only, no artificial line cap.

## Specs

### S1 — Preserve and isolate the native component
User requirements:
> “Conserva Prototype A y los artefactos históricos como referencias experimentales.”
> “Identifica el conjunto mínimo de código de Prototype B necesario para la integración.”
> “Separa el componente reutilizable de los benchmarks, fixtures y harnesses.”
> “Mantén el núcleo Rust independiente de Python cuando sea posible.”
> “Conserva los bindings PyO3 y el dispatcher conservador.”
> “No dupliques innecesariamente el código Rust entre el experimento y la integración.”
> “Justifica la ubicación definitiva del componente nativo.”
> “Documenta las dependencias y sus versiones.”
> “No cambies el algoritmo de embeddings.”

Acceptance: Reuse B's existing Rust core, PyO3 binding, and conservative compatibility contract without importing the experiment harness into production or duplicating the algorithm. Keep A and all historical artifacts intact. Explain the chosen source/package location and pinned dependencies.

### S2 — Integrate through the existing provider contract
User requirements:
> “Python continúa siendo el proveedor predeterminado.”
> “Rust debe estar desactivado por defecto.”
> “La aplicación debe funcionar sin Rust instalado.”
> “La extensión nativa debe cargarse únicamente cuando sea necesaria.”
> “El proveedor Rust debe ser seleccionable explícitamente mediante un mecanismo de configuración coherente con el proyecto.”
> “El dispatcher debe conservar el contrato de compatibilidad validado.”
> “Las entradas fuera del dominio compatible deben utilizar Python.”
> “Los errores inesperados no deben ocultarse mediante fallback indiscriminado.”
> “El motor de búsqueda no debe depender directamente de detalles internos de PyO3.”
> “No modifiques el comportamiento de otros proveedores de embeddings.”

Acceptance: Use the existing EmbeddingProvider ABC and provider injection; add only the configuration/factory seam needed. Default behavior remains Python. Load the extension lazily only for explicit Rust/shadow selection. Dispatch unsupported inputs to Python. Recover only from classified extension availability/load failures; propagate unexpected native computation errors. Keep other providers and search/storage logic unchanged.

### S3 — Optional local packaging and verified compatibility
User requirements:
> “Conserva uv_build como mecanismo principal de empaquetado.”
> “Mantén la extensión Rust como componente opcional.”
> “Utiliza el entorno reproducible Nix existente.”
> “Investiga una instalación local reproducible de la extensión.”
> “Comprueba que la aplicación puede instalarse y ejecutarse sin el toolchain Rust.”
> “Comprueba que puede ejecutarse sin la extensión nativa.”
> “Registra la compatibilidad efectiva de Python, Unicode, ABI y plataforma.”
> “Mide el coste de compilación y tamaño de artefactos cuando sea posible.”
> “No publiques paquetes ni realices cambios globales del sistema.”
> “No declares compatibilidad con plataformas que no hayan sido verificadas.”

Acceptance: Keep root uv_build and default dependencies usable without Rust. Demonstrate a clean optional local extension build/install in the existing Nix environment, plus app operation without toolchain and extension. Record only verified Python/Unicode/ABI/platform lanes and actual build/artifact measurements; do not publish or claim untested platforms.

### S4 — Bound native work and own its lifecycle
User requirements:
> “Comienza con un worker acotado.”
> “Libera el GIL durante el trabajo exclusivamente nativo.”
> “Conserva backpressure y límites de trabajo pendiente.”
> “Define el propietario y ciclo de vida del worker.”
> “Garantiza un apagado ordenado.”
> “Conserva cancelación cooperativa.”
> “Evita crear un executor independiente por cada solicitud.”
> “Evalúa la necesidad real de microlotes y streaming en el punto de integración.”
> “No traslades automáticamente todo el harness experimental a producción.”
> “Si el streaming requiere cambios arquitectónicos amplios o afecta contratos de persistencia, presenta una propuesta separada antes de implementarlos.”

Acceptance: Start with one reusable worker and a bounded in-flight window, owned by a defined app/provider lifecycle. Release the GIL only around native-only computation. Do not terminate threads. Test cancellation and ordered shutdown. Preserve current per-file persistence/transaction contracts; use measured microbatching only if needed and keep streaming changes out of production unless separately justified.

### S5 — Explicit execution modes and local observability
User requirements:
> “Python: comportamiento predeterminado.”
> “Rust optativo: utiliza Rust cuando el contrato y entorno lo permiten.”
> “Shadow mode: ejecuta ambos proveedores sobre entradas seleccionadas y compara resultados sin utilizar la salida experimental como resultado autoritativo.”
> “El shadow mode debe estar desactivado por defecto, tener límites de recursos y utilizarse únicamente para validación controlada.”
> “Registra, sin exponer innecesariamente textos de entrada:”
> “Proveedor seleccionado.”
> “Motivos de fallback.”
> “Errores de la extensión.”
> “Tiempo de cálculo.”
> “Tiempo de espera en cola.”
> “Tamaño de microlotes.”
> “Cancelaciones.”
> “Resultados de verificaciones diferenciales.”
> “Evita introducir telemetría remota o registrar información sensible.”

Acceptance: Implement Python, opt-in Rust, and opt-in bounded shadow semantics. Python remains authoritative in shadow mode. Record local structured events without input text or remote telemetry. Use bounded sampling/resources and make mismatch/extension-error outcomes observable.

### S6 — Integration, lifecycle, and rollback proof
User requirements:
> “Comportamiento predeterminado sin Rust.”
> “Comportamiento con Rust instalado pero desactivado.”
> “Activación explícita de Rust.”
> “Extensión ausente.”
> “Extensión incompatible.”
> “Entradas fuera del contrato.”
> “Errores inesperados.”
> “Igualdad bit a bit.”
> “Serialización.”
> “Persistencia.”
> “Resultados completos de búsqueda.”
> “Cancelación.”
> “Apagado.”
> “Reinicio.”
> “Ausencia de tareas huérfanas en los escenarios probados.”
> “Compatibilidad con los proveedores existentes.”
> “Ejecuta la suite experimental completa y las pruebas relevantes de producción.”
> “Ejecuta cargo test, fmt, Clippy y compilación release.”
> “Verifica una instalación o checkout limpio.”
> “Distingue el corpus reproducible de 813 chunks del corpus histórico de 814. No mezcles sus mediciones.”

Acceptance: Add public-interface tests for all listed provider/config/lifecycle cases, exact vector/persistence/search parity, Python fallback, visible unexpected failures, and rollback with persisted data unchanged. Run experimental and relevant production suites, Rust gates, and a clean install/import check. Keep the 813 and historical 814 corpora as separately identified lanes.

### S7 — Measure application-level costs and benefits
User requirements:
> “Aplicación original con Python.”
> “Aplicación integrada con Rust desactivado.”
> “Aplicación integrada con Rust activado.”
> “Aplicación con shadow mode, como medición separada.”
> “Utiliza repositorios y almacenamiento aislados para los experimentos.”
> “Mide:”
> “Tiempo de arranque.”
> “Indexación completa.”
> “Indexación incremental.”
> “Consultas individuales.”
> “Consultas durante indexación.”
> “Capacidad de respuesta del event loop.”
> “CPU.”
> “RSS.”
> “Asignaciones Python.”
> “Throughput.”
> “Espera en cola.”
> “Coste de inicialización de la extensión.”
> “Coste de apagado.”
> “Frecuencia y motivos de fallback.”
> “Conserva los límites de seguridad de las fases anteriores.”
> “No repitas cargas de 50k si no existe margen suficiente.”
> “No atribuyas a Rust mejoras provenientes exclusivamente de cambios en el pipeline Python.”

Acceptance: Compare the four modes on isolated storage/repositories with interleaved reproducible measurements. Separate cold/warm startup, embedding, queue, indexing, query, heartbeat, memory, shutdown, fallback, and shadow costs where measurable. Respect existing caps; do not run 50k without preflight headroom. Report sample counts, spread, invalid/incomplete runs, and avoid causal claims unsupported by controls.

### S8 — Reversible data-safe behavior
User requirements:
> “Desactivar Rust.”
> “Volver al proveedor Python.”
> “Eliminar la extensión opcional.”
> “Continuar utilizando los datos persistidos.”
> “Restaurar el comportamiento anterior sin migraciones de almacenamiento.”
> “No modifiques el esquema de la base de datos ni el formato de embeddings.”

Acceptance: Demonstrate each rollback action against isolated test storage and verify existing JSON vectors/search remain usable. No schema, algorithm, or embedding format changes.

### S9 — Educational explanation
User requirements:
> “Arquitectura híbrida Python/Rust.”
> “Dependency Inversion.”
> “Strategy Pattern.”
> “Adapter Pattern.”
> “Feature flags.”
> “Lazy loading.”
> “ABI y FFI.”
> “Gestión del ciclo de vida de recursos.”
> “Shadow testing.”
> “Observabilidad.”
> “Graceful degradation.”
> “Rollback.”
> “Coste de mantenimiento de un componente nativo.”
> “Relaciona cada concepto con los archivos y funciones reales del proyecto.”
> “Explica cada modificación del código de aplicación y por qué resulta necesaria.”

Acceptance: Explain each implemented application change with exact file/function references, distinguish existing abstractions from new responsibilities, and connect the requested concepts to this codebase.

### S10 — Deliverables, boundaries, and unresolved issues
User requirements:
> “artifacts/performance/phase3a/report.md”
> “artifacts/performance/phase3a/results.json”
> “artifacts/performance/phase3a/learning.md”
> “artifacts/performance/phase3a/integration_decision.md”
> “Incluye una guía reproducible para activar y desactivar Rust localmente.”
> “Detente al finalizar la Fase 3A.”
> “Espera mi aprobación antes de recomendar Rust como proveedor predeterminado, iniciar paralelismo interno o migrar otro componente.”
> “No actives Rust automáticamente.”
> “No elimines el proveedor Python.”
> “No introduzcas Rayon, Tokio, SIMD explícito ni paralelismo interno.”
> “No optimices todavía el motor de búsqueda.”
> “No cambies el algoritmo de embeddings.”
> “No cambies el esquema de almacenamiento.”
> “No realices refactorizaciones ajenas a la integración.”
> “No sobrescribas los artefactos históricos.”
> “No incorpores cambios locales ajenos.”
> “No realices push, PR ni publicaciones.”
> “No ocultes resultados negativos o mediciones incompletas.”

Acceptance: Produce all four new artifacts without overwriting historical data; answer the eleven requested outcome questions with measured evidence and caveats. Keep Python default and Rust opt-in. Stop before recommending Rust default, internal parallelism, another migration, publication, push, or PR.

## Tasks
- T1 — S1–S3; route: inline; status: partial (native and pure-Python wheels built/installed/imported; full CLI smoke remains pending under RSS cap); evidence/commit: `results.json`, `56820b8938198dc260dea7b7d28f8a1ff0a05bbe`, `4119cd9e0cc14f3884e528e2ca3d60d0339e5f17`.
- T2 — S2; route: inline; status: complete and focused-tested; evidence/commit: 42 focused application/provider tests, `56820b8938198dc260dea7b7d28f8a1ff0a05bbe`.
- T3 — S4–S5; route: inline; status: corrected and independently rechecked; evidence/commit: 42 focused tests plus independent repeated-cancel probe, `56820b8938198dc260dea7b7d28f8a1ff0a05bbe`.
- T4 — S6–S8; route: inline; status: partial (fixture parity, temporary package install, and Python rollback selection tested; end-to-end mode matrix stopped at RSS cap); evidence/commit: `c3f898a936f667cc508056aff27f7887a0955440`, `4119cd9e0cc14f3884e528e2ca3d60d0339e5f17`.
- T5 — S9–S10; route: inline; status: complete (educational guide, report, JSON results, and integration decision include limits); evidence/commit: `4119cd9e0cc14f3884e528e2ca3d60d0339e5f17`.

## Log

### L1 — Original user request (verbatim)
~~~text
Apruebo el cierre de la Fase 2F y su clasificación de Prototype B como apto con condiciones para un experimento optativo.

Autorizo la Fase 3A: integración experimental, optativa, reversible y controlada de Rust dentro de la aplicación.

Esta autorización no implica sustituir Python como proveedor de producción.

El objetivo es comprobar el comportamiento de Prototype B dentro de la arquitectura real del software, medir sus beneficios y costes end-to-end y establecer una integración mantenible.

## Etapa 0. Revisión previa

- Lee los informes y decisiones arquitectónicas de las fases anteriores, especialmente integration_readiness.md de Phase 2F.
- Identifica todas las condiciones pendientes para la integración.
- Inspecciona el estado actual del repositorio y preserva los cambios locales ajenos.
- Identifica las interfaces existentes de proveedores de embeddings.
- Identifica los puntos reales de creación, configuración y utilización del proveedor.
- Revisa el ciclo de vida de la aplicación, sus workers y el event loop.
- Presenta el diseño de integración y los archivos que necesitan modificarse antes de implementar.

No introduzcas abstracciones redundantes si el proyecto ya dispone de mecanismos equivalentes.

## Etapa 1. Consolidación del componente Rust

- Conserva Prototype A y los artefactos históricos como referencias experimentales.
- Identifica el conjunto mínimo de código de Prototype B necesario para la integración.
- Separa el componente reutilizable de los benchmarks, fixtures y harnesses.
- Mantén el núcleo Rust independiente de Python cuando sea posible.
- Conserva los bindings PyO3 y el dispatcher conservador.
- No dupliques innecesariamente el código Rust entre el experimento y la integración.
- Justifica la ubicación definitiva del componente nativo.
- Documenta las dependencias y sus versiones.

No cambies el algoritmo de embeddings.

## Etapa 2. Integración mediante una interfaz común

Implementa la integración utilizando las interfaces existentes del proyecto o la mínima adaptación necesaria.

Requisitos:

- Python continúa siendo el proveedor predeterminado.
- Rust debe estar desactivado por defecto.
- La aplicación debe funcionar sin Rust instalado.
- La extensión nativa debe cargarse únicamente cuando sea necesaria.
- El proveedor Rust debe ser seleccionable explícitamente mediante un mecanismo de configuración coherente con el proyecto.
- El dispatcher debe conservar el contrato de compatibilidad validado.
- Las entradas fuera del dominio compatible deben utilizar Python.
- Los errores inesperados no deben ocultarse mediante fallback indiscriminado.
- El motor de búsqueda no debe depender directamente de detalles internos de PyO3.

No modifiques el comportamiento de otros proveedores de embeddings.

## Etapa 3. Empaquetado y entorno

- Conserva uv_build como mecanismo principal de empaquetado.
- Mantén la extensión Rust como componente opcional.
- Utiliza el entorno reproducible Nix existente.
- Investiga una instalación local reproducible de la extensión.
- Comprueba que la aplicación puede instalarse y ejecutarse sin el toolchain Rust.
- Comprueba que puede ejecutarse sin la extensión nativa.
- Registra la compatibilidad efectiva de Python, Unicode, ABI y plataforma.
- Mide el coste de compilación y tamaño de artefactos cuando sea posible.

No publiques paquetes ni realices cambios globales del sistema.

No declares compatibilidad con plataformas que no hayan sido verificadas.

## Etapa 4. Integración del procesamiento concurrente

Integra únicamente los mecanismos necesarios y previamente validados para mantener receptiva la aplicación.

- Comienza con un worker acotado.
- Libera el GIL durante el trabajo exclusivamente nativo.
- Conserva backpressure y límites de trabajo pendiente.
- Define el propietario y ciclo de vida del worker.
- Garantiza un apagado ordenado.
- Conserva cancelación cooperativa.
- Evita crear un executor independiente por cada solicitud.
- Evalúa la necesidad real de microlotes y streaming en el punto de integración.

No traslades automáticamente todo el harness experimental a producción.

Si el streaming requiere cambios arquitectónicos amplios o afecta contratos de persistencia, presenta una propuesta separada antes de implementarlos.

## Etapa 5. Modos de ejecución y observabilidad

Define mecanismos experimentales equivalentes a:

- Python: comportamiento predeterminado.
- Rust optativo: utiliza Rust cuando el contrato y entorno lo permiten.
- Shadow mode: ejecuta ambos proveedores sobre entradas seleccionadas y compara resultados sin utilizar la salida experimental como resultado autoritativo.

El shadow mode debe estar desactivado por defecto, tener límites de recursos y utilizarse únicamente para validación controlada.

Registra, sin exponer innecesariamente textos de entrada:

- Proveedor seleccionado.
- Motivos de fallback.
- Errores de la extensión.
- Tiempo de cálculo.
- Tiempo de espera en cola.
- Tamaño de microlotes.
- Cancelaciones.
- Resultados de verificaciones diferenciales.

Evita introducir telemetría remota o registrar información sensible.

## Etapa 6. Pruebas de integración

Comprueba:

- Comportamiento predeterminado sin Rust.
- Comportamiento con Rust instalado pero desactivado.
- Activación explícita de Rust.
- Extensión ausente.
- Extensión incompatible.
- Entradas fuera del contrato.
- Errores inesperados.
- Igualdad bit a bit.
- Serialización.
- Persistencia.
- Resultados completos de búsqueda.
- Cancelación.
- Apagado.
- Reinicio.
- Ausencia de tareas huérfanas en los escenarios probados.
- Compatibilidad con los proveedores existentes.

Ejecuta la suite experimental completa y las pruebas relevantes de producción.

Ejecuta cargo test, fmt, Clippy y compilación release.

Verifica una instalación o checkout limpio.

Distingue el corpus reproducible de 813 chunks del corpus histórico de 814. No mezcles sus mediciones.

## Etapa 7. Benchmarks dentro de la aplicación real

Compara, cuando sea técnicamente posible:

1. Aplicación original con Python.
2. Aplicación integrada con Rust desactivado.
3. Aplicación integrada con Rust activado.
4. Aplicación con shadow mode, como medición separada.

Utiliza repositorios y almacenamiento aislados para los experimentos.

Mide:

- Tiempo de arranque.
- Indexación completa.
- Indexación incremental.
- Consultas individuales.
- Consultas durante indexación.
- Capacidad de respuesta del event loop.
- CPU.
- RSS.
- Asignaciones Python.
- Throughput.
- Espera en cola.
- Coste de inicialización de la extensión.
- Coste de apagado.
- Frecuencia y motivos de fallback.

Conserva los límites de seguridad de las fases anteriores.

No repitas cargas de 50k si no existe margen suficiente.

No atribuyas a Rust mejoras provenientes exclusivamente de cambios en el pipeline Python.

## Etapa 8. Estrategia de rollback

Demuestra que es posible:

- Desactivar Rust.
- Volver al proveedor Python.
- Eliminar la extensión opcional.
- Continuar utilizando los datos persistidos.
- Restaurar el comportamiento anterior sin migraciones de almacenamiento.

No modifiques el esquema de la base de datos ni el formato de embeddings.

## Etapa 9. Documentación educativa

Explica:

- Arquitectura híbrida Python/Rust.
- Dependency Inversion.
- Strategy Pattern.
- Adapter Pattern.
- Feature flags.
- Lazy loading.
- ABI y FFI.
- Gestión del ciclo de vida de recursos.
- Shadow testing.
- Observabilidad.
- Graceful degradation.
- Rollback.
- Coste de mantenimiento de un componente nativo.

Relaciona cada concepto con los archivos y funciones reales del proyecto.

Explica cada modificación del código de aplicación y por qué resulta necesaria.

## Etapa 10. Entregables

Genera:

- artifacts/performance/phase3a/report.md
- artifacts/performance/phase3a/results.json
- artifacts/performance/phase3a/learning.md
- artifacts/performance/phase3a/integration_decision.md

Incluye una guía reproducible para activar y desactivar Rust localmente.

El informe debe responder:

1. ¿La aplicación funciona exactamente como antes con Rust desactivado?
2. ¿Puede funcionar sin la extensión instalada?
3. ¿Qué componentes de producción necesitaron modificarse?
4. ¿Cuánto cuesta mantener la integración?
5. ¿Existe una mejora end-to-end medible?
6. ¿Mejora la capacidad de respuesta durante indexación real?
7. ¿Se conserva la compatibilidad de datos y búsquedas?
8. ¿Qué errores y condiciones provocan fallback?
9. ¿Funciona correctamente el rollback?
10. ¿Conviene conservar esta integración experimental?
11. ¿Qué problemas siguen pendientes?

## Restricciones

- Python debe permanecer como proveedor predeterminado.
- No actives Rust automáticamente.
- No elimines el proveedor Python.
- No introduzcas Rayon, Tokio, SIMD explícito ni paralelismo interno.
- No optimices todavía el motor de búsqueda.
- No cambies el algoritmo de embeddings.
- No cambies el esquema de almacenamiento.
- No realices refactorizaciones ajenas a la integración.
- No sobrescribas los artefactos históricos.
- No incorpores cambios locales ajenos.
- No realices push, PR ni publicaciones.
- No ocultes resultados negativos o mediciones incompletas.

Detente al finalizar la Fase 3A.

Espera mi aprobación antes de recomendar Rust como proveedor predeterminado, iniciar paralelismo interno o migrar otro componente.
~~~

### L2 — Approved Phase 3A Stage 0 design
User response (verbatim): “apruebo”
The approved design reuses the existing EmbeddingProvider and provider injection, adds an explicit default-Python mode, isolates PyO3 in a lazy adapter, gives one bounded worker a defined owner/close path, keeps existing persistence unchanged, and treats packaging, shadow comparison, fallback, and performance as opt-in and measurable. Implementation is authorized under S1–S10 only; no production-default switch is authorized.

### L3 — Baseline and preservation
Baseline is commit afd4cf2 on feat/wave6-implementation. Pre-existing dirty files were listed before planning; they are outside scope and must remain unchanged. Phase 2F readiness is conditional: only CPython 3.12/Linux x86_64 was built; clean HEAD has 813 chunks while the historical 814 snapshot is dirty/unversioned; no 50k measurements were completed; B improved responsiveness but not persistence-inclusive throughput conclusively. Use separate labeled corpus lanes.

### L4 — Implementation log
Implementation proceeded inline after the approved Stage 0 design. RED was observed for the new provider configuration/integration tests before implementation; the initial provider suite exposed cancellation returning before active native work finished, corrected by awaiting an already-running concurrent future. Added default-off provider configuration, lazy provider factory wiring, one-worker bounded Rust adapter, shadow mode, structured local events, ordered engine shutdown, and owned-input GIL-release binding methods. Added isolated persistence/search equality coverage without changing schema or vectors. Focused app/provider tests passed 41/41; the full experimental Python suite passed 155/155; Rust tests passed 13/13; fmt, Clippy, release build, CPython 3.12 wheel build and temporary-target install/import passed.

The independent concurrency verifier found blocker B1: a second `Task.cancel()` during the active native-call drain was swallowed by `suppress(BaseException)`, allowing the coroutine to finish and release the tracked future/permit while native work still ran. Corrected the drain to keep shielding the same future through repeated cancellations, log native errors observed during draining, and added a repeated-cancel regression test. The targeted cancellation/queue/error suite passed 6/6; after correction the full focused application/provider suite passed 42/42, and the independent single/repeated-cancel recheck passed 2/2. The verifier's fresh Rust scratch build reached 393,420 KiB against the unchanged 393,216 KiB cap and was stopped; no retry or cap increase occurred.

Clean tracked `HEAD` (`afd4cf2`) reproduced 813 chunks across 44 Python files. One exploratory Python-default application pilot on that corpus recorded a 776,696 KiB process high-water RSS against the unchanged 393,216 KiB (384 MiB) cap; the value was already present at the pre-index sample. The pilot is invalid for performance comparison and no further mode/repetition was run. The benchmark harness now monitors child RSS and preflights before workload work; that post-incident guard was not re-exercised. The historical dirty 814 corpus remains separate.

The optional CPython 3.12 native wheel was built and installed into a temporary `--target` directory without modifying the root package; exact direct probes and stored JSON/search fixture parity passed. A clean root-package build/install was not attempted because `uv_build` is unavailable in the existing venv and Nix shell; obtaining the build dependency requires the user's explicit approval. No 50k workload, root `pyproject.toml` change, schema change, package dependency change, push, PR, or publication occurred. Independent verification for the item-4 concurrency surface, local work-unit commits, final artifact review, and task/memory mirror update remain pending.

### L5 — User approved isolated root packaging proof
The user approved the requested isolated build-backend use. Inside `nix develop ./experiments/rust_embeddings`, `uv build --wheel` from the current dirty working tree (not a clean checkout) produced `cli_agent-0.1.0-py3-none-any.whl` (197,638 bytes, SHA-256 `2ab0777bd69ff8bdeee202de2cf0016d4bc596d19efb81236b8f180aefe56d4e`). Installed with `uv pip --target --no-deps`, the wheel imported from the temporary target under CPython 3.12.15 with `PATH=/usr/bin:/bin`: config default was `python`, `rustc` was absent, and `phase2c_native` was not loaded. The full CLI was not launched because the earlier application pilot exceeded the preserved 384 MiB RSS cap before indexing. This closes build/install/import evidence but not a clean-checkout build, full CLI execution, or the end-to-end matrix. Artifacts were updated accordingly; no root packaging/dependency files changed.

### L6 — Phase 3A verification and work-unit closure
The opt-in provider implementation and tests were committed as `56820b8938198dc260dea7b7d28f8a1ff0a05bbe`; the isolated application benchmark harness was committed as `c3f898a936f667cc508056aff27f7887a0955440`; the four requested Phase 3A artifacts were committed as `4119cd9e0cc14f3884e528e2ca3d60d0339e5f17`. No push, PR, or publication occurred. The staging audit kept unrelated LSP/doctor changes in `main.py` and all other pre-existing dirties unstaged.

Post-correction focused application/provider tests passed 42/42; Ruff checks passed; the experimental Python suite passed 155/155; the earlier Rust suite passed 13/13 with fmt, Clippy, and release build; the CPython 3.12 native wheel was built/imported and exact parity probes passed. A fresh independent offline Cargo build stopped at 393,420 KiB against the unchanged 393,216 KiB cap and remains a resource-limited proof gap. The pure-Python root wheel built from the dirty working tree in Nix's isolated build environment, installed into a temporary target, and imported with `rustc` absent; its default config was Python and the extension was not loaded. Full CLI execution and the end-to-end application mode matrix remain unrun because the only app pilot had already exceeded the cap before indexing. Results explicitly distinguish the 813 clean-HEAD corpus and historical 814 corpus; no production schema, algorithm, root dependencies, or root packaging configuration changed.

All requested artifacts were read back and `results.json` parsed successfully. Phase 3A closes with **partial evidence**: the opt-in path is implemented and reversible, but no end-to-end performance advantage or full CLI execution is established. Python remains the default; no later phase was started.

Risk: item 4 (async worker, queue, and cancellation lifecycle can leave work or permits outstanding if incorrect).
