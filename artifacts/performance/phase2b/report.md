# Phase 2B: Rust Prototype A — resultados de rendimiento

## Resultado ejecutivo

El prototipo Rust A conserva igualdad exacta en las pruebas diferenciales, los vectores serializados, los vectores persistidos y las búsquedas completas del corpus medido. Los tiempos de esta fase son mediciones locales del harness aislado; no representan una integración de producción ni aceleraciones garantizadas en otros equipos.

- Corpus real: 44 archivos, 814 chunks, SHA-256 `f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc`.
- Workload de embeddings: 181,306 tokens ponderados; 61,297 únicos sumados por chunk; 120,009 hashes MD5 evitables en teoría mediante caché por chunk.
- Repeticiones: 30 para el pipeline/kernel; 7 para indexación; 15 para búsqueda; memoria medida en 3 procesos frescos.
- CPython: `3.12.15 (main, Oct 14 2026, 01:05:27) [Clang 23.1.3 ]`; Rust: `rustc 1.99.1 (58cf8f9c3 2026-10-13) (built from a source tarball)`.
- No se modificaron producción, empaquetado principal, dependencias principales ni almacenamiento. El índice usa SQLite temporal explícito; durante las mediciones no hubo llamadas de red ni credenciales de almacenamiento. La preparación previa descargó herramientas/crates públicos autorizados.

## Pipeline real: 814 chunks

Pared y CPU usan nanosegundos en `results.json`; las tablas muestran mediana/p95 y MAD/IQR en milisegundos. El p95 usa rango más cercano.

| Variante | Pared mediana / p95 | MAD / IQR | CPU mediana | Tokens ponderados/s | Speedup pareado |
|---|---:|---:|---:|---:|---:|
| `python_original` | 564.779 / 655.329 ms | 30.156 / 60.551 ms | 550.688 ms | 321021.0 | 1.000× |
| `python_hash_cache` | 358.915 / 453.091 ms | 13.915 / 48.051 ms | 356.485 ms | 505150.3 | 1.535× |
| `pyo3_single` | 260.315 / 327.835 ms | 8.124 / 26.192 ms | 257.947 ms | 696487.3 | 2.131× |
| `pyo3_batch` | 271.156 / 334.185 ms | 9.366 / 27.347 ms | 269.361 ms | 668640.5 | 2.023× |

`pyo3_batch` expande en Python y cruza la frontera nativa una vez por lote; `pyo3_single` cruza una vez por chunk. El pipeline incluye la expansión, el marshalling de argumentos de PyO3 y la construcción de resultados Python. La tabla no atribuye ese tiempo exclusivamente a hashing.

## Separación del trabajo

| Etapa / configuración | Pared mediana / p95 | MAD / IQR | Qué incluye |
|---|---:|---:|---|
| Expansión Python (814) | 189.296 / 273.968 ms | 8.429 / 20.749 ms | regex, pesos y anclas; sin hashing |
| `python_kernel_preexpanded` | 376.838 / 425.061 ms | 10.981 / 20.980 ms | tokens expandidos; hashing, acumulación y normalización en Python |
| `pyo3_single_preexpanded` | 90.858 / 122.737 ms | 1.337 / 2.768 ms | tokens expandidos; conversión PyO3 + core + resultado Python |
| `pyo3_batch_preexpanded` | 85.085 / 117.629 ms | 1.731 / 3.924 ms | tokens expandidos; conversión PyO3 + core + resultado Python |
| Rust core nativo precargado | 61.177 / 79.787 ms | 0.836 / 1.601 ms | Tokens en Rust; fuera están Python, I/O/TSV y compilación |

## Lectura técnica de los resultados

- Con tokens ya expandidos, la razón de medianas kernel-Python/core-Rust favorece al core en 6.16×; por PyO3 individual la razón Python/PyO3 es 4.15×. Son comparaciones locales de kernel/preexpanded, no aceleraciones del sistema completo.
- La indexación end-to-end con PyO3 individual fue 1.163× la mediana de Python original; el pipeline de embeddings aislado fue 2.170×. La diferencia ilustra Amdahl: chunking, Tree-sitter, SQLite, JSON y escrituras siguen en el camino crítico.
- Como inferencia educativa, si se aproxima la fracción embebida por 25.8% (= mediana de `embed_texts`/indexación) y se supone que el speedup local de 2.17× aplica igual dentro de indexación, Amdahl predice 1.162× para indexación completa; el cociente de medianas medido fue 1.163×. Esta predicción no es una medición adicional y la suposición no es exacta porque indexación invoca embeddings por archivo.
- El PyO3 por lote no superó al individual en este corpus: su pipeline mediano fue 1.042× el tiempo y su pico `tracemalloc` fue 11.6× mayor (24714657 frente a 2124263 bytes); el incremento RSS muestreado fue 40.9× mayor. La lista Python de tokens expandidos se conserva completa y PyO3 convierte luego el lote a estructuras Rust.
- La búsqueda completa con Rust individual no fue más rápida en esta ejecución: 230.752 ms frente a 194.463 ms en Python; el control con embedding precalculado fue 196.441 ms. La variación observada y el pequeño coste de cuatro embeddings de consulta impiden atribuir diferencias de búsqueda al kernel.


La implementación actual de PyO3 no instrumenta por separado conversión de entrada, cálculo del core y creación de listas Python. Por eso el cálculo nativo se mide en un ejecutable con tokens Rust precargados, mientras que las variantes PyO3 representan el coste agregado de conversión + core + resultado Python. Restar ambas cifras no es una medición causal exacta del marshalling.

## Indexación y búsqueda completas

| Indexación fresca de 44 archivos / 814 chunks | Pared mediana / p95 | MAD / IQR | CPU mediana | Chunks/s |
|---|---:|---:|---:|---:|
| `python_original` | 2188.077 / 2348.235 ms | 92.459 / 143.649 ms | 1434.316 ms | 372.0 |
| `python_hash_cache` | 1971.196 / 2275.337 ms | 40.707 / 81.694 ms | 1239.797 ms | 412.9 |
| `pyo3_single` | 1881.110 / 1912.230 ms | 10.052 / 34.984 ms | 1131.412 ms | 432.7 |
| `pyo3_batch` | 1932.805 / 2009.071 ms | 58.450 / 81.377 ms | 1192.440 ms | 421.1 |

La indexación incluye inicialización de SQLite, parseo/chunking con Tree-sitter, embeddings, JSON y escrituras. Las filas persistidas de cada proveedor se compararon contra Python; el hash lógico por variante está en `results.json`.

| Búsqueda de cuatro consultas en una base compartida | Pared mediana / p95 | MAD / IQR | CPU mediana | Consultas/s |
|---|---:|---:|---:|---:|
| `precomputed_query_control` | 196.441 / 266.193 ms | 10.541 / 32.751 ms | 194.625 ms | 20.4 |
| `pyo3_batch` | 221.697 / 293.777 ms | 20.723 / 43.656 ms | 219.277 ms | 18.0 |
| `pyo3_single` | 230.752 / 290.794 ms | 30.512 / 61.310 ms | 226.626 ms | 17.3 |
| `python_hash_cache` | 207.344 / 282.861 ms | 15.591 / 40.653 ms | 204.068 ms | 19.3 |
| `python_original` | 194.463 / 254.158 ms | 12.419 / 42.351 ms | 192.927 ms | 20.6 |

Todas las variantes consultaron la misma DB inmutable. El control `precomputed_query_control` elimina únicamente la generación del embedding de consulta; no elimina SQLite, JSON, cosine scoring ni ranking.

## Memoria (procesos separados de los benchmarks de tiempo)

| Variante | Pico Python trazado (bytes) | RSS high-water (bytes) | RSS incremento muestreado (bytes) |
|---|---:|---:|---:|
| `python_original` | 2124815 | 148213760 | 847872 |
| `python_hash_cache` | 2124815 | 148213760 | 847872 |
| `pyo3_single` | 2124263 | 148213760 | 847872 |
| `pyo3_batch` | 24714657 | 148213760 | 34635776 |
| `rust_core_native` | n/a (sin Python) | 15884288 | n/a |

El RSS high-water incluye intérprete y datos de entrada; la columna Python es el pico de bytes rastreados por `tracemalloc`, no el heap total ni el número de eventos de asignación.

## Bloqueo del event loop

Mediana del retraso del heartbeat competidor; cada proveedor se invocó de forma síncrona dentro del hilo del event loop.

| Caso | Python original | hash_cache | PyO3 individual | PyO3 lote |
|---|---:|---:|---:|---:|
| `large_synthetic_query` | 16.612 ms | 11.467 ms | 8.943 ms | 8.375 ms |
| `real_corpus_814_texts` | 548.408 ms | 364.468 ms | 261.946 ms | 292.822 ms |
| `small_query` | 0.129 ms | 0.132 ms | 0.081 ms | 0.089 ms |

El retraso combina el trabajo síncrono y el pequeño coste de scheduling del heartbeat; las tablas de llamada separadas en `results.json` permiten inspeccionar ambos valores.

## Workloads sintéticos

- `results.json` también contiene cuatro consultas cortas, un texto repetitivo de 2.048 tokens y otro de 2.048 tokens distintos. Cada resultado se verifica contra el SHA-256 de Python antes de interpretarlo.
- El ejecutable Rust mide datos ya convertidos a `Vec<(String, f64)>` en Rust; sus tiempos excluyen parseo TSV y resultados devueltos a Python.
- `pyo3_batch` reduce viajes a la frontera Python/Rust durante indexación. La búsqueda por consulta no tiene una API de lotes dentro de su contrato; la variante lote usa internamente un lote de un elemento para esa llamada.

## Reproducibilidad, límites y decisión

Las variantes se intercalan en bloques con orden aleatorio determinista; los relojes son `perf_counter_ns` y `process_time_ns` y el hashing de salidas ocurre fuera de los intervalos. La compilación es `release`. El entorno, versiones, semillas, órdenes, muestras crudas, medianas, p95, MAD e IQR están en el JSON.

Las mediciones son de un único host NixOS. El governor, frecuencia, carga de fondo, temperatura y scheduling pueden cambiar durante el lote; se capturan muestras antes/después, no controlan el hardware. El tiempo CPU es de proceso completo: no atribuye porcentaje Python frente a Rust; no se ejecutó cProfile dentro de muestras temporizadas. El ejecutable nativo excluye conversión Python y almacenamiento. La latencia de una búsqueda completa no debe atribuirse al embedding aislado.

**Recomendación:** decidir la siguiente fase usando el coste completo observado de indexación/búsqueda y la latencia por llamada, no el tiempo del core en aislamiento. Mantener el Rust como prototipo hasta revisar estas cifras; el event loop sigue bloqueado y el API actual no libera el GIL.
