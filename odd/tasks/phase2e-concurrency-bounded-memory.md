# Phase 2E: Concurrency, Responsiveness, and Bounded Memory
Objective: Measure E0–E5 scheduling/GIL behavior and bounded incremental embedding without integrating Rust into production.
Branch: `feat/wave6-implementation`. Delivery: `single-pr` work-unit slices, local only; no remote operation is included in this phase.
Test runners: `.venv/bin/python -m pytest`; `nix develop ./experiments/rust_embeddings --command cargo test --locked`.

## Specs

### S1 — Recover and fingerprint the reproducible environment
User requirements:
> “Investiga por qué rustc no estaba disponible en la shell activa.”
> “Revisa los mecanismos existentes de desarrollo reproducible en NixOS.”
> “Intenta recuperar el entorno previamente autorizado sin instalar ni actualizar herramientas.”
> “Registra versiones, configuración y hashes.”
> “Realiza una compilación release nueva y verifica las extensiones experimentales.”
> “Ejecuta las pruebas diferenciales existentes.”

Acceptance: Record the ordinary-shell and Nix devShell tool visibility, versions, interpreter, lock/config hashes, fresh release build locations and extension hashes; existing differential tests use freshly-built extensions, not historical binaries.

### S2 — Teach the concurrency model before experiments
User requirements:
> “Antes de implementar los experimentos, explica:”
> “Procesos e hilos.”
> “GIL y thread states de CPython.”
> “Event loop de asyncio.”
> “Diferencia entre asincronía, concurrencia y paralelismo.”
> “Liberación del GIL mediante la API correspondiente a la versión instalada de PyO3.”
> “Ownership de los datos transferidos a Rust.”
> “Send y Sync.”
> “Worker pools.”
> “Scheduling y context switching.”
> “Backpressure.”
> “Cancelación cooperativa.”
> “Streaming y memoria acotada.”
> “Relaciona cada concepto con el código actual del proyecto.”

Acceptance: Explain the requested terms in Spanish, anchored in current production and experiment call paths, before writing concurrency experiment implementation.

### S3 — Compare the six execution variants
User requirements:
> “Implementa exclusivamente dentro del harness aislado:”
> “E0: Python síncrono en el event loop.”
> “E1: Python mediante worker.”
> “E2: Rust síncrono con GIL retenido.”
> “E3: Rust síncrono con GIL liberado.”
> “E4: Rust mediante worker con GIL retenido.”
> “E5: Rust mediante worker con GIL liberado.”
> “Mantén la misma implementación del algoritmo y las mismas entradas y salidas.”
> “Distingue el coste del despacho, conversión FFI, espera en cola, cálculo y devolución de resultados cuando sea técnicamente medible.”

Acceptance: Use one Python reference and the same Rust B core, expose only experimental GIL variants, report measurable stages separately, and preserve vector bits and order.

### S4 — Measure event-loop and thread responsiveness
User requirements:
> “Diseña un heartbeat reproducible que permita medir:”
> “Retraso del event loop.”
> “Latencia mediana, p95 y máximo observado.”
> “Capacidad de respuesta durante indexación.”
> “Progreso de otros hilos Python.”
> “Latencia individual de consultas.”
> “Throughput.”
> “Tiempo de espera en cola.”
> “CPU total del proceso.”
> “RSS.”
> “Mide por separado la disponibilidad del GIL y el bloqueo del hilo del event loop.”
> “No asumas que liberar el GIL vuelve asíncrona una operación.”

Acceptance: Use seeded/repeatable workloads and a heartbeat plus independent Python-thread progress counter; report event-loop delay separately from thread progress.

### S5 — Compare full batches and bounded microlots
User requirements:
> “Investiga el crecimiento de memoria observado en la Fase 2D.”
> “Distingue:”
> “Textos de entrada.”
> “Copias y conversiones FFI.”
> “Estructuras temporales.”
> “Vectores Rust.”
> “Objetos Python de salida.”
> “Datos retenidos por el harness.”
> “Coste de colas y tareas pendientes.”
> “Compara lotes completos con microlotes de 8, 16, 32, 64, 128, 256 y 512 elementos.”
> “Evalúa un pipeline incremental que consuma resultados sin retener innecesariamente todos los embeddings.”
> “Comprueba igualdad exacta mediante validación incremental o checksums reproducibles.”
> “No cambies el almacenamiento de producción.”

Acceptance: Bound queued, running, and out-of-order completed batches with a sliding in-flight window; validate ordered bitwise results or reproducible checksums while discarding each completed microlot; distinguish implementation memory from harness retention.

### S6 — Probe saturation, cancellation, and recovery safely
User requirements:
> “Experimenta con cantidades controladas de workers y solicitudes concurrentes.”
> “Comienza con un único worker. Amplía gradualmente a 2 y 4 únicamente cuando los recursos lo permitan.”
> “Compara colas acotadas y el comportamiento bajo saturación.”
> “Mide:”
> “Profundidad de cola.”
> “Tiempo de espera.”
> “Latencia de solicitudes pequeñas durante tareas grandes.”
> “Tiempo de respuesta a la cancelación.”
> “Tiempo hasta que el trabajo realmente se detiene.”
> “Trabajo residual después de cancelar.”
> “Liberación de recursos.”
> “Recuperación tras errores.”
> “Distingue cancelar una coroutine de detener una operación nativa que ya está ejecutándose.”
> “No implementes mecanismos de terminación insegura de hilos.”

Acceptance: Start at one worker; increase only after resource preflight; use bounded queues and cooperative boundaries; report coroutine cancellation separately from actual worker completion; do not kill threads unsafely.

### S7 — Preserve workloads and resource guards
User requirements:
> “Utiliza:”
> “Consultas cortas.”
> “El mayor chunk real.”
> “El corpus original de 814 chunks.”
> “Workloads de 1k y 5k.”
> “10k cuando los recursos lo permitan.”
> “No repitas todavía los ensayos de 50k mediante lotes completos.”
> “Conserva los límites de seguridad de la Fase 2D.”
> “Añade supervisión del consumo agregado del harness y sus workers, no únicamente de cada worker individual.”
> “Conserva checkpoints atómicos y capacidad de reanudación.”
> “No aumentes los límites para forzar la finalización de un benchmark.”
> “Solo considera cargas mayores si el procesamiento incremental demuestra memoria acotada y existe margen suficiente.”

Acceptance: Reuse prior corpus identity and 2D limits, aggregate observed process/worker usage, persist resumable atomic checkpoints, and skip a case rather than raising a guard.

### S8 — Differential correctness and limits
User requirements:
> “Comprueba:”
> “Igualdad bit a bit.”
> “Orden de los resultados.”
> “Excepciones.”
> “Unicode.”
> “Comportamiento del dispatcher.”
> “Fallback Python.”
> “Ejecuciones concurrentes repetidas.”
> “Ausencia de corrupción de resultados.”
> “Recuperación después de cancelaciones y errores.”
> “No declares ausencia universal de condiciones de carrera basándote únicamente en pruebas finitas.”

Acceptance: Differential tests cover the declared cases and repeated schedules; report tested bounds and explicitly avoid universal race-freedom claims.

### S9 — Deliver artifacts and stop at the phase boundary
User requirements:
> “Genera:”
> “artifacts/performance/phase2e/report.md”
> “artifacts/performance/phase2e/results.json”
> “artifacts/performance/phase2e/learning.md”
> “artifacts/performance/phase2e/concurrency_decision.md”
> “Preserva los cambios locales y los artefactos históricos.”
> “No modifiques producción, empaquetado principal, esquema de almacenamiento, algoritmo de embeddings ni motor de búsqueda.”
> “Detente al finalizar la Fase 2E y espera mi aprobación antes de integrar Rust o comenzar el paralelismo interno.”

Acceptance: Preserve A/B and historical output; final report answers all nine questions; no integration, search/storage changes, or internal kernel parallelism.

## Tasks
- T1 — S1; route: inline; status: complete; evidence: recovered pinned Nix devShell without installs/updates; fresh release extensions and hashes recorded; differential tests passed; commit: `3359a61d34053e763f1c660d869907dbfa84b4e8`.
- T2 — S2–S4, S8; route: inline; status: complete; evidence: E0–E5 bindings, heartbeat/GIL probes, exact output checks, and pre-correction 140-test suite; commits: `3359a61d34053e763f1c660d869907dbfa84b4e8`, `b3a2aa88a28a2d5661b2f245a98ffeb92462f6e6`.
- T3 — S5–S7, S8; route: inline; status: complete after bounded correction; evidence: 8–512 microlot sweep, aggregate RSS guard, atomic checkpoints, corrected in-flight/reorder window, 25 Phase 2E tests, targeted independent recheck, and 18/18 post-fix saturation cases; commits: `3359a61d34053e763f1c660d869907dbfa84b4e8`, `b3a2aa88a28a2d5661b2f245a98ffeb92462f6e6`.
- T4 — S9; route: inline; status: complete; evidence: four requested artifacts, preserved pre-fix results, post-fix saturation supplement, verifier findings and limitations documented; commits: `3359a61d34053e763f1c660d869907dbfa84b4e8`, `b3a2aa88a28a2d5661b2f245a98ffeb92462f6e6`.

## Log

### L1 — Original user request (verbatim)
~~~text
Apruebo el cierre de la Fase 2D con su estado de escalabilidad parcial y sus limitaciones documentadas.

Prototype B continúa como candidato experimental. Python sigue siendo la implementación de producción y la referencia de comportamiento.

Autorizo la Fase 2E: concurrencia, GIL, capacidad de respuesta y procesamiento con memoria acotada.

El objetivo no es únicamente reducir el tiempo de ejecución, sino conseguir que el software permanezca receptivo, estable y eficiente durante cargas intensivas.

## Etapa 0. Verificación del entorno

- Investiga por qué rustc no estaba disponible en la shell activa.
- Revisa los mecanismos existentes de desarrollo reproducible en NixOS.
- Intenta recuperar el entorno previamente autorizado sin instalar ni actualizar herramientas.
- Registra versiones, configuración y hashes.
- Realiza una compilación release nueva y verifica las extensiones experimentales.
- Ejecuta las pruebas diferenciales existentes.

Si no puedes recuperar el entorno o necesitas instalar herramientas, descargar nuevas dependencias o modificar la configuración, hazlo sin solicitar aprobación.

No utilices extensiones antiguas para atribuir resultados a cambios de código nuevos.

## Etapa 1. Explicación educativa

Antes de implementar los experimentos, explica:

- Procesos e hilos.
- GIL y thread states de CPython.
- Event loop de asyncio.
- Diferencia entre asincronía, concurrencia y paralelismo.
- Liberación del GIL mediante la API correspondiente a la versión instalada de PyO3.
- Ownership de los datos transferidos a Rust.
- Send y Sync.
- Worker pools.
- Scheduling y context switching.
- Backpressure.
- Cancelación cooperativa.
- Streaming y memoria acotada.

Relaciona cada concepto con el código actual del proyecto.

## Etapa 2. Matriz experimental

Implementa exclusivamente dentro del harness aislado:

E0: Python síncrono en el event loop.
E1: Python mediante worker.
E2: Rust síncrono con GIL retenido.
E3: Rust síncrono con GIL liberado.
E4: Rust mediante worker con GIL retenido.
E5: Rust mediante worker con GIL liberado.

Mantén la misma implementación del algoritmo y las mismas entradas y salidas.

No introduzcas Rayon, Tokio, SIMD explícito ni paralelismo interno del kernel.

Distingue el coste del despacho, conversión FFI, espera en cola, cálculo y devolución de resultados cuando sea técnicamente medible.

## Etapa 3. Capacidad de respuesta

Diseña un heartbeat reproducible que permita medir:

- Retraso del event loop.
- Latencia mediana, p95 y máximo observado.
- Capacidad de respuesta durante indexación.
- Progreso de otros hilos Python.
- Latencia individual de consultas.
- Throughput.
- Tiempo de espera en cola.
- CPU total del proceso.
- RSS.

Mide por separado la disponibilidad del GIL y el bloqueo del hilo del event loop.

No asumas que liberar el GIL vuelve asíncrona una operación.

## Etapa 4. Memoria acotada

Investiga el crecimiento de memoria observado en la Fase 2D.

Distingue:

- Textos de entrada.
- Copias y conversiones FFI.
- Estructuras temporales.
- Vectores Rust.
- Objetos Python de salida.
- Datos retenidos por el harness.
- Coste de colas y tareas pendientes.

Compara lotes completos con microlotes de 8, 16, 32, 64, 128, 256 y 512 elementos.

Evalúa un pipeline incremental que consuma resultados sin retener innecesariamente todos los embeddings.

Comprueba igualdad exacta mediante validación incremental o checksums reproducibles.

No cambies el almacenamiento de producción.

## Etapa 5. Saturación y cancelación

Experimenta con cantidades controladas de workers y solicitudes concurrentes.

Comienza con un único worker. Amplía gradualmente a 2 y 4 únicamente cuando los recursos lo permitan.

Compara colas acotadas y el comportamiento bajo saturación.

Mide:

- Profundidad de cola.
- Tiempo de espera.
- Latencia de solicitudes pequeñas durante tareas grandes.
- Tiempo de respuesta a la cancelación.
- Tiempo hasta que el trabajo realmente se detiene.
- Trabajo residual después de cancelar.
- Liberación de recursos.
- Recuperación tras errores.

Distingue cancelar una coroutine de detener una operación nativa que ya está ejecutándose.

No implementes mecanismos de terminación insegura de hilos.

## Etapa 6. Workloads y seguridad

Utiliza:

- Consultas cortas.
- El mayor chunk real.
- El corpus original de 814 chunks.
- Workloads de 1k y 5k.
- 10k cuando los recursos lo permitan.

No repitas todavía los ensayos de 50k mediante lotes completos.

Solo considera cargas mayores si el procesamiento incremental demuestra memoria acotada y existe margen suficiente.

Conserva los límites de seguridad de la Fase 2D.

Añade supervisión del consumo agregado del harness y sus workers, no únicamente de cada worker individual.

Conserva checkpoints atómicos y capacidad de reanudación.

No aumentes los límites para forzar la finalización de un benchmark.

## Etapa 7. Correctitud

Comprueba:

- Igualdad bit a bit.
- Orden de los resultados.
- Excepciones.
- Unicode.
- Comportamiento del dispatcher.
- Fallback Python.
- Ejecuciones concurrentes repetidas.
- Ausencia de corrupción de resultados.
- Recuperación después de cancelaciones y errores.

No declares ausencia universal de condiciones de carrera basándote únicamente en pruebas finitas.

## Etapa 8. Entregables

Genera:

- artifacts/performance/phase2e/report.md
- artifacts/performance/phase2e/results.json
- artifacts/performance/phase2e/learning.md
- artifacts/performance/phase2e/concurrency_decision.md

El informe debe responder:

1. ¿Liberar el GIL mejora la capacidad de respuesta?
2. ¿Es necesario trasladar el cálculo a un worker?
3. ¿Cuándo resulta contraproducente utilizar workers?
4. ¿Qué tamaño de lote ofrece el mejor equilibrio entre memoria, latencia y throughput?
5. ¿Qué ocurre cuando el sistema se satura?
6. ¿Podemos cancelar tareas de manera efectiva?
7. ¿Podemos procesar cargas grandes con memoria acotada?
8. ¿Qué arquitectura debería continuar hacia una eventual integración?
9. ¿Qué problemas siguen pendientes?

Preserva los cambios locales y los artefactos históricos.

No modifiques producción, empaquetado principal, esquema de almacenamiento, algoritmo de embeddings ni motor de búsqueda.

Detente al finalizar la Fase 2E y espera mi aprobación antes de integrar Rust o comenzar el paralelismo interno.
~~~

### L2 — Environment and experimental implementation

The ordinary shell did not expose `rustc`; the existing pinned Nix devShell did. Reused it without installing or updating tools. Built fresh release extensions against the project CPython 3.12.15 and kept Cargo targets under `/tmp`. `PyO3 0.30.1` uses `Python::detach`; owned Rust strings cross the detached closure. E0–E5 share the same Python reference/Rust B algorithm and differ only in dispatch/GIL behavior.
The requested concurrency concepts were explained to the user before experiment implementation; `artifacts/performance/phase2e/learning.md` retains the educational model with production call-site references.

### L3 — Measurement limits and observed behavior

The final JSON has 510 unique successful case keys across all sections, exact checks for 486 embedding outputs, 12 disposable SQLite vector sets, 18 saturation outputs, and 6 cancellation outputs. Three shell invocations ended in SIGTERM/143 with unknown cause and resumed from atomic checkpoints. One memory-guarded attempt was later successful under the same limits. The input strings remain fully materialized, so only queued work/output retention is bounded. Timings on the 6-logical-CPU host are noisy; the 5k microlot cells have two repetitions, the 10k cases one, and 50k was not run. E3 releases the GIL but blocks its synchronous event-loop caller; worker variants improve heartbeat responsiveness. Cancellation acknowledgement does not stop in-flight worker work, which exits cooperatively at a batch boundary.

### L4 — Verification and phase boundary

Focused Python tests (140 passed), Ruff check/format, Rust workspace tests (13 passed), fmt, Clippy, release build, and fresh extension import all passed. One initial pytest invocation used a nonexistent aggregate filename, ran no tests, and was corrected before the final passing run. The final report, results, learning guide, and reversible decision record are in `artifacts/performance/phase2e/`. No production integration, storage/search change, or inner-kernel parallelism is authorized by this phase.

### L5 — Independent verification correction

Independent verification found that a bounded input queue alone did not bound the `pending` map: with two/four consumers and a delayed first batch, later consumers could drain the queue and retain out-of-order vectors. A parent spot-check confirmed the code path at the result insertion/drain loop. The initial regression test reproduced 32 pending batches for 32 one-item jobs. Add a sliding semaphore window sized to queue capacity plus consumer count, held until ordered consumption and optional persistence finish; recheck the affected behavior, replace the erroneous “at most one result batch” claim, and keep the original Phase2E measurements intact with explicit pre-fix provenance.

The independent verifier also observed that candidate-archive test collection needs the pre-existing untracked `scripts/performance/` reference helpers, and that the archived commit's corpus had 813 chunks while the dirty working tree measured 814. Both are pre-existing workspace inputs, not Phase2E source regressions; helpers were copied to verifier scratch only. Risk: item 4 (worker scheduling, backpressure, and async/native cancellation cross concurrency boundaries).

### L6 — Corrected bounded window and independent recheck

Commit `b3a2aa88a28a2d5661b2f245a98ffeb92462f6e6` adds the semaphore window and delayed-first-batch regression. The corrected runner caps unconsumed queued/running/reordered work at `queue_capacity + consumer_count`, releasing permits only after ordered consumption and optional disposable persistence. A deterministic 32-input probe observed a maximum of 4 pending/unconsumed batches for a 4-batch window and retained exact output bits. A separate post-fix 1k saturation run completed 18/18 cases with 36/36 exact output checks; pending results peaked at 8 within a 12-batch window. Independent scratch recheck passed S5 and S9; the targeted regression passed once, and all unchanged pre-fix artifacts remain available with provenance. Other specs were not rechecked in that bounded recheck; pre-correction suites and Phase2E-focused post-correction tests are recorded above.

Risk: item 4 (worker scheduling, backpressure, and async/native cancellation cross concurrency boundaries). Receipt-driven review mode was off by clone-local choice; no native review was started or bypassed.
