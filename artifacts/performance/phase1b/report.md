# Phase 1B — Experimentos de optimización aislada de embeddings

## Resultado ejecutivo

Las 6 implementaciones medidas (referencia, cinco alternativas aisladas y cualquier combinación justificada por resultados) conservaron igualdad exacta en vectores y salidas de búsqueda. La decisión de incorporación queda fuera de esta fase: el código de producción permanece intacto.

Corpus: **44 archivos, 814 chunks**, SHA-256 `f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc`. Repeticiones: microbenchmarks 15; indexación 7; búsqueda 15; escalabilidad 7.

## Contrato de equivalencia

- Se congeló una copia de referencia del algoritmo original y fixtures dorados generados desde producción antes de tocar variantes.
- Las pruebas cubren Unicode, camelCase, snake_case, tokens repetidos, anclas, colisiones, entradas vacías y dimensiones 1/32/64/128; comprueban vectores exactos, dimensión, norma, JSON, comportamiento inválido y resultados de búsqueda.
- Todas las variantes también fueron comparadas con la referencia para los 814 chunks. No se cambiaron MD5, pesos, dimensiones, orden de acumulación, reglas Unicode ni formato persistido.
- La referencia conserva excepciones de dimensiones inválidas: p. ej. dimensión cero con texto tokenizable produce `ZeroDivisionError`; se probaron los tipos de excepción originales, no se normalizaron entradas inválidas en silencio.

### Algoritmo que se mantuvo fijo

1. Se separa camelCase antes de `lower()`; luego `[A-Za-z0-9]+` extrae tokens ASCII, aunque `lower()` aplica reglas Unicode. No se aplica normalización Unicode: las letras no ASCII quedan fuera del tokenizador.
2. Cada ocurrencia conserva orden y peso `1 + len(token)/10`; para longitud ≥5 se agrega `stem:` + los primeros cuatro caracteres con peso `0.5`. Aunque el comentario de producción habla de n-gramas, el código real no genera 3-gramas.
3. Después se agregan hasta ocho anclas de clúster en orden fijo, una por clúster presente, peso `2.2`.
4. MD5 se calcula sobre UTF-8; el entero big-endian produce `bucket = hash % dimensiones`. El bit 8 elige entre `weight` y `weight * 0.85`; ambos suman positivamente, no hay cancelación negativa.
5. Las contribuciones se acumulan en orden y el vector se normaliza con norma L2. Hash, bucket, atenuación, orden y aritmética se dejan sin cambios en todas las variantes.

## Workload real y oportunidad de reutilización

| Medida | Resultado |
|---|---:|
| Chunks | 814 |
| Ocurrencias de tokens originales | 121,852 |
| Tokens originales globalmente únicos | 3,288 |
| Ocurrencias originales repetidas globalmente | 118,564 |
| Ocurrencias ponderadas que solicitan MD5 | 181,306 |
| Tokens ponderados globalmente únicos | 4,434 |
| Ocurrencias ponderadas repetidas globalmente | 176,872 |
| Tokens ponderados distintos dentro de chunks | 61,297 |
| Ocurrencias ponderadas repetidas dentro de chunks | 120,009 |
| MD5 potencialmente evitables por caché local | 120,009 |

La reutilización tiene un techo determinista de **66.2% menos llamadas MD5** para este corpus. Es un conteo de operaciones evitables, no una aceleración medida: consultar un diccionario también cuesta tiempo y memoria.

## Evidencia de profiling de la Fase 0 (solo atribución)

El profiling de Fase 0 (`search-index-profile`, 5 repeticiones) atribuyó mediana de **51.75%** del self CPU instrumentado a Python de aplicación y **45.84%** a funciones C nativas. `_hash_embed` acumuló 1.114 s de self CPU instrumentado y `_expand_tokens` 0.625 s. Esto orienta qué aislar, pero no es una fracción exacta del tiempo de pared real: cProfile introduce costo, categoriza llamadas y esta atribución no debe sumarse a ni sustituir las mediciones no instrumentadas de abajo.

Distribución real de tokens ponderados por chunk: mediana **96**, p95 **821**, máximo **8944**. Longitud de chunk: mediana **554 caracteres**, p95 **5033**, máximo **56426**.

Frecuencia global (tokens únicos agrupados por frecuencia):

| Frecuencia | Tokens ponderados |
|---|---:|
| 1 | 611 |
| 2 | 687 |
| 3-5 | 724 |
| 6-10 | 599 |
| 11-50 | 1,081 |
| 51-100 | 331 |
| 101+ | 401 |

## Microbenchmarks sin instrumentación

Tiempos en milisegundos. Cada comparación usa el mismo workload, warmups y repeticiones. La tabla muestra tiempo real mediano, p95, MAD, IQR, CPU mediano y n. `embed_texts` usa el método async congelado de referencia/variant provider; su cuerpo actual no cede el event loop.

| Variante | Caso | Wall med. | p95 | MAD | IQR | CPU med. | MD5/invoc. | n | Exacto | Wall vs ref. |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| reference | expand_tokens:synthetic_small_query | 0.012 | 0.015 | 0.000 | 0.001 | 0.011 | 0 | 15 | sí | 1.000× |
| reference | hash_embed:synthetic_small_query | 0.040 | 0.043 | 0.001 | 0.001 | 0.039 | 5 | 15 | sí | 1.000× |
| reference | embed_texts:synthetic_small_query | 0.041 | 0.046 | 0.001 | 0.002 | 0.040 | 5 | 15 | sí | 1.000× |
| reference | expand_tokens:real_largest_chunk | 8.573 | 12.475 | 1.305 | 2.687 | 8.499 | 0 | 15 | sí | 1.000× |
| reference | hash_embed:real_largest_chunk | 30.898 | 35.469 | 2.525 | 4.961 | 30.610 | 8,944 | 15 | sí | 1.000× |
| reference | embed_texts:real_largest_chunk | 28.018 | 40.117 | 6.056 | 9.575 | 27.643 | 8,944 | 15 | sí | 1.000× |
| reference | expand_tokens:real_corpus_814 | 218.593 | 281.520 | 19.497 | 44.682 | 216.690 | 0 | 15 | sí | 1.000× |
| reference | hash_embed:real_corpus_814 | 614.735 | 713.717 | 36.179 | 50.503 | 600.272 | 181,306 | 15 | sí | 1.000× |
| reference | embed_texts:real_corpus_814 | 619.346 | 722.737 | 43.358 | 83.425 | 606.266 | 181,306 | 15 | sí | 1.000× |
| digest_bytes | expand_tokens:synthetic_small_query | 0.021 | 0.027 | 0.000 | 0.001 | 0.019 | 0 | 15 | sí | 1.713× |
| digest_bytes | hash_embed:synthetic_small_query | 0.056 | 0.068 | 0.002 | 0.003 | 0.053 | 5 | 15 | sí | 1.389× |
| digest_bytes | embed_texts:synthetic_small_query | 0.058 | 0.066 | 0.001 | 0.002 | 0.055 | 5 | 15 | sí | 1.416× |
| digest_bytes | expand_tokens:real_largest_chunk | 10.381 | 14.605 | 2.278 | 4.270 | 10.258 | 0 | 15 | sí | 1.211× |
| digest_bytes | hash_embed:real_largest_chunk | 30.036 | 34.538 | 2.723 | 8.172 | 29.524 | 8,944 | 15 | sí | 0.972× |
| digest_bytes | embed_texts:real_largest_chunk | 30.893 | 33.865 | 2.633 | 11.033 | 29.709 | 8,944 | 15 | sí | 1.103× |
| digest_bytes | expand_tokens:real_corpus_814 | 250.747 | 301.089 | 46.304 | 86.194 | 243.519 | 0 | 15 | sí | 1.147× |
| digest_bytes | hash_embed:real_corpus_814 | 700.582 | 752.116 | 28.883 | 70.630 | 672.171 | 181,306 | 15 | sí | 1.140× |
| digest_bytes | embed_texts:real_corpus_814 | 707.687 | 823.966 | 23.256 | 66.403 | 694.460 | 181,306 | 15 | sí | 1.143× |
| hash_cache | expand_tokens:synthetic_small_query | 0.024 | 0.036 | 0.001 | 0.003 | 0.021 | 0 | 15 | sí | 1.955× |
| hash_cache | hash_embed:synthetic_small_query | 0.065 | 0.073 | 0.001 | 0.003 | 0.062 | 5 | 15 | sí | 1.612× |
| hash_cache | embed_texts:synthetic_small_query | 0.060 | 0.069 | 0.002 | 0.003 | 0.057 | 5 | 15 | sí | 1.456× |
| hash_cache | expand_tokens:real_largest_chunk | 14.964 | 16.267 | 1.003 | 2.456 | 14.503 | 0 | 15 | sí | 1.746× |
| hash_cache | hash_embed:real_largest_chunk | 22.770 | 23.798 | 0.398 | 0.819 | 22.535 | 1,090 | 15 | sí | 0.737× |
| hash_cache | embed_texts:real_largest_chunk | 22.698 | 24.732 | 1.863 | 4.195 | 22.289 | 1,090 | 15 | sí | 0.810× |
| hash_cache | expand_tokens:real_corpus_814 | 228.977 | 294.358 | 28.903 | 60.805 | 225.564 | 0 | 15 | sí | 1.048× |
| hash_cache | hash_embed:real_corpus_814 | 418.654 | 500.521 | 36.359 | 74.854 | 410.893 | 61,297 | 15 | sí | 0.681× |
| hash_cache | embed_texts:real_corpus_814 | 448.717 | 514.279 | 34.117 | 63.252 | 411.176 | 61,297 | 15 | sí | 0.725× |
| isdisjoint | expand_tokens:synthetic_small_query | 0.012 | 0.016 | 0.000 | 0.001 | 0.011 | 0 | 15 | sí | 0.979× |
| isdisjoint | hash_embed:synthetic_small_query | 0.038 | 0.040 | 0.001 | 0.002 | 0.037 | 5 | 15 | sí | 0.954× |
| isdisjoint | embed_texts:synthetic_small_query | 0.040 | 0.058 | 0.001 | 0.003 | 0.038 | 5 | 15 | sí | 0.963× |
| isdisjoint | expand_tokens:real_largest_chunk | 12.389 | 18.269 | 2.531 | 4.883 | 11.896 | 0 | 15 | sí | 1.445× |
| isdisjoint | hash_embed:real_largest_chunk | 32.184 | 38.943 | 2.647 | 4.875 | 31.861 | 8,944 | 15 | sí | 1.042× |
| isdisjoint | embed_texts:real_largest_chunk | 36.947 | 48.580 | 4.065 | 7.993 | 35.610 | 8,944 | 15 | sí | 1.319× |
| isdisjoint | expand_tokens:real_corpus_814 | 215.840 | 299.226 | 26.694 | 64.721 | 213.321 | 0 | 15 | sí | 0.987× |
| isdisjoint | hash_embed:real_corpus_814 | 728.921 | 777.237 | 7.751 | 14.561 | 713.302 | 181,306 | 15 | sí | 1.186× |
| isdisjoint | embed_texts:real_corpus_814 | 710.768 | 785.679 | 25.678 | 53.784 | 690.622 | 181,306 | 15 | sí | 1.148× |
| inplace_normalization | expand_tokens:synthetic_small_query | 0.011 | 0.014 | 0.000 | 0.001 | 0.010 | 0 | 15 | sí | 0.878× |
| inplace_normalization | hash_embed:synthetic_small_query | 0.026 | 0.028 | 0.001 | 0.001 | 0.025 | 5 | 15 | sí | 0.653× |
| inplace_normalization | embed_texts:synthetic_small_query | 0.027 | 0.040 | 0.001 | 0.001 | 0.026 | 5 | 15 | sí | 0.647× |
| inplace_normalization | expand_tokens:real_largest_chunk | 14.589 | 17.614 | 0.640 | 1.189 | 14.402 | 0 | 15 | sí | 1.702× |
| inplace_normalization | hash_embed:real_largest_chunk | 38.067 | 40.124 | 1.327 | 1.915 | 37.794 | 8,944 | 15 | sí | 1.232× |
| inplace_normalization | embed_texts:real_largest_chunk | 38.057 | 39.632 | 1.087 | 2.306 | 37.758 | 8,944 | 15 | sí | 1.358× |
| inplace_normalization | expand_tokens:real_corpus_814 | 250.130 | 321.910 | 22.779 | 39.103 | 238.193 | 0 | 15 | sí | 1.144× |
| inplace_normalization | hash_embed:real_corpus_814 | 722.324 | 775.362 | 11.079 | 20.980 | 701.637 | 181,306 | 15 | sí | 1.175× |
| inplace_normalization | embed_texts:real_corpus_814 | 725.602 | 773.202 | 24.278 | 40.633 | 707.998 | 181,306 | 15 | sí | 1.172× |
| progressive | expand_tokens:synthetic_small_query | 0.023 | 0.049 | 0.001 | 0.004 | 0.020 | 0 | 15 | sí | 1.883× |
| progressive | hash_embed:synthetic_small_query | 0.059 | 0.067 | 0.001 | 0.003 | 0.056 | 5 | 15 | sí | 1.458× |
| progressive | embed_texts:synthetic_small_query | 0.060 | 0.087 | 0.002 | 0.004 | 0.057 | 5 | 15 | sí | 1.461× |
| progressive | expand_tokens:real_largest_chunk | 13.827 | 17.334 | 1.434 | 2.655 | 13.724 | 0 | 15 | sí | 1.613× |
| progressive | hash_embed:real_largest_chunk | 35.225 | 39.651 | 2.364 | 3.763 | 34.934 | 8,944 | 15 | sí | 1.140× |
| progressive | embed_texts:real_largest_chunk | 34.831 | 37.728 | 2.654 | 5.478 | 34.426 | 8,944 | 15 | sí | 1.243× |
| progressive | expand_tokens:real_corpus_814 | 279.999 | 312.210 | 21.088 | 44.887 | 277.413 | 0 | 15 | sí | 1.281× |
| progressive | hash_embed:real_corpus_814 | 694.721 | 729.137 | 24.545 | 61.828 | 682.386 | 181,306 | 15 | sí | 1.130× |
| progressive | embed_texts:real_corpus_814 | 637.085 | 715.610 | 57.459 | 96.689 | 629.740 | 181,306 | 15 | sí | 1.029× |

### Cómo leer las alternativas

- **digest_bytes**: evita formar 32 caracteres hexadecimales y volver a interpretarlos. MD5 produce los mismos 16 bytes; `int.from_bytes(..., 'big')` mantiene el entero y por lo tanto bucket y bit de atenuación. El impacto relevante es el coste de convertir, no una mejora del hash MD5 nativo.
- **hash_cache**: calcula bucket/atenuación una vez por token distinto en cada vector. Ahorra MD5 repetido, pero añade hash-table lookups, almacenamiento de pares y presión de memoria; el porcentaje de llamadas evitadas por sí solo no predice velocidad.
- **isdisjoint**: cambia `token_set & cluster` (crea un set temporal) por una pregunta booleana de intersección. Mantiene el orden fijo de clusters y no altera el conjunto resultante.
- **inplace_normalization**: reescribe los mismos floats de la lista, en lugar de construir una segunda lista. El orden de norma y división sigue siendo el mismo; reduce asignaciones, no el cálculo aritmético.
- **progressive**: genera tokens con iterator en el mismo orden, evitando la lista completa de pares ponderados. Conserva la lista/set de tokens crudos, necesarios para pesos y anclas; un generator añade coste de iteración, por lo que puede no pagar en Python.

## Índice y búsqueda completos

| Variante | Index wall med./p95 | Index CPU med. | Search wall med./p95 | Search CPU med. | Equivalencia |
|---|---:|---:|---:|---:|---|
| reference | 2322.800 ms / p95 2398.844 ms | 1560.885 ms | 212.229 ms / p95 235.012 ms | 208.613 ms | 814 chunks y resultados exactos: sí |
| digest_bytes | 2491.532 ms / p95 2912.197 ms | 1577.860 ms | 271.558 ms / p95 292.035 ms | 268.904 ms | 814 chunks y resultados exactos: sí |
| hash_cache | 2033.100 ms / p95 2137.335 ms | 1328.257 ms | 263.144 ms / p95 290.082 ms | 232.676 ms | 814 chunks y resultados exactos: sí |
| isdisjoint | 2278.124 ms / p95 2351.942 ms | 1528.558 ms | 240.059 ms / p95 291.525 ms | 225.320 ms | 814 chunks y resultados exactos: sí |
| inplace_normalization | 2299.738 ms / p95 2721.789 ms | 1541.666 ms | 280.329 ms / p95 339.889 ms | 272.719 ms | 814 chunks y resultados exactos: sí |
| progressive | 2631.887 ms / p95 3105.285 ms | 1582.965 ms | 248.449 ms / p95 280.821 ms | 237.475 ms | 814 chunks y resultados exactos: sí |

La indexación usa Tree-sitter/CodeChunker, embedding local y escritura JSON/SQLite FTS5 en un archivo temporal por ejecución. El backend queda explícitamente aislado en SQLite: no se emplea la configuración por defecto ni Turso Cloud. La búsqueda usa índice precargado, consulta FTS5, lectura/deserialización JSON de embeddings, similitud coseno y fusión; sus tiempos son de caché caliente.

## Memoria y escalabilidad

Pico RSS muestreado y `tracemalloc` se midieron en procesos separados de las corridas de tiempo:

| Variante | RSS extra med. / p95 / MAD MiB | Pico Python trazado med. / p95 / MAD MiB | Repeticiones independientes |
|---|---:|---:|---:|
| reference | 0.76 / 0.77 / 0.00 | 2.03 / 2.03 / 0.00 | 3 RSS + 3 Python |
| digest_bytes | 0.76 / 0.76 / 0.00 | 2.03 / 2.03 / 0.00 | 3 RSS + 3 Python |
| hash_cache | 0.77 / 0.77 / 0.00 | 2.03 / 2.03 / 0.00 | 3 RSS + 3 Python |
| isdisjoint | 0.76 / 0.76 / 0.00 | 2.03 / 2.03 / 0.00 | 3 RSS + 3 Python |
| inplace_normalization | 0.76 / 0.77 / 0.00 | 2.03 / 2.03 / 0.00 | 3 RSS + 3 Python |
| progressive | 0.76 / 0.76 / 0.00 | 1.74 / 1.74 / 0.00 | 3 RSS + 3 Python |

Escalabilidad por cantidad de textos, diferenciando corpus real estratificado de datos sintéticos repetidos y sintéticos con tokens variables:

| Workload | N | Tokens ponderados | Referencia median/p95 | Variante seleccionada median/p95 | Exacto |
|---|---:|---:|---:|---:|---|
| real_stratified | 1 | 137 | 0.573 ms / p95 0.601 ms | 0.461 ms / p95 0.496 ms | sí |
| real_stratified | 16 | 2,188 | 5.961 ms / p95 8.684 ms | 6.298 ms / p95 8.152 ms | sí |
| real_stratified | 64 | 10,619 | 45.472 ms / p95 49.125 ms | 26.915 ms / p95 34.379 ms | sí |
| real_stratified | 256 | 55,502 | 223.627 ms / p95 235.390 ms | 131.230 ms / p95 160.495 ms | sí |
| real_stratified | 814 | 181,306 | 666.206 ms / p95 852.088 ms | 481.278 ms / p95 512.632 ms | sí |
| synthetic_repeated | 1 | 69 | 0.318 ms / p95 0.339 ms | 0.194 ms / p95 0.204 ms | sí |
| synthetic_repeated | 16 | 1,104 | 2.306 ms / p95 2.530 ms | 1.544 ms / p95 2.238 ms | sí |
| synthetic_repeated | 64 | 4,416 | 18.111 ms / p95 19.390 ms | 10.288 ms / p95 11.113 ms | sí |
| synthetic_repeated | 256 | 17,664 | 54.220 ms / p95 62.396 ms | 35.276 ms / p95 58.607 ms | sí |
| synthetic_repeated | 814 | 56,166 | 171.422 ms / p95 172.847 ms | 89.785 ms / p95 116.413 ms | sí |
| synthetic_distinct | 1 | 18 | 0.087 ms / p95 0.106 ms | 0.072 ms / p95 0.081 ms | sí |
| synthetic_distinct | 16 | 288 | 1.372 ms / p95 1.402 ms | 1.152 ms / p95 1.269 ms | sí |
| synthetic_distinct | 64 | 1,152 | 3.963 ms / p95 5.470 ms | 4.748 ms / p95 4.998 ms | sí |
| synthetic_distinct | 256 | 4,608 | 20.622 ms / p95 25.539 ms | 23.880 ms / p95 24.400 ms | sí |
| synthetic_distinct | 814 | 14,652 | 68.740 ms / p95 84.845 ms | 76.060 ms / p95 77.779 ms | sí |

## Event loop y frontera Python/Rust

En el probe con heartbeat concurrente, `embed_query` bloqueó el loop aproximadamente 35.34 ms y `embed_texts` 662.10 ms. Aunque ambas funciones están declaradas `async`, no contienen un punto de suspensión durante el cálculo; `await` no vuelve no-bloqueante a una función síncrona. El heartbeat mide espera en el mismo loop, no latencia de un servidor bajo carga.

PyO3 no elimina el coste de la frontera: aceptar `Vec<String>` suele convertir elementos de `list[str]` y retornar `Vec<f64>` crea objetos Python; aceptar listas Python nativas reduce conversión inicial pero deja interacción con objetos Python. Una llamada por batch puede amortizar el coste mejor que una llamada por token/chunk. Si el core usa solo Rust-owned data, `Python::detach` permite que otras tareas/threads Python progresen mientras corre Rust, pero no crea threads ni vuelve paralelo el algoritmo por sí mismo. Aún no se midió esa frontera porque esta fase no introduce Rust.

Las embeddings persistidas siguen siendo JSON sin versión de proveedor/algoritmo. Este experimento no migra esquema ni cambia formato; por eso la equivalencia exacta es requisito. Una futura optimización/migración deberá decidir una estrategia de versión compatible antes de cambiar cualquier dimensión, regla o hash.

### Qué conservaría como candidato para Rust

- El candidato medible después de Python es el bucle por token de `_hash_embed`: llamadas/objetos de `hashlib`, conversión del digest, actualización serial de buckets y normalización. MD5 en sí ya ejecuta el digest en código nativo de `hashlib`/su proveedor criptográfico; Rust solo conviene si reduce el coste Python alrededor y el beneficio supera conversiones PyO3.
- Tokenizar con `re`, lowercasing, crear strings/pesos y construir el conjunto de anclas siguen siendo buen candidato si las mediciones muestran que la expansión continúa caliente tras optimizar el hashing.
- Tree-sitter parsea en un motor nativo, SQLite FTS5 y operaciones SQLite ya son nativas; reescribirlos en Rust sin perfil que atribuya su coste no tiene justificación de rendimiento. La persistencia y la orquestación pueden seguir Python.
- Una API Rust debería recibir un batch de textos y devolver un batch de vectores, no cruzar la frontera por token. Eso amortiza conversiones, aunque `list[str]`→`Vec<String>` y `Vec<f64>`→listas Python siguen teniendo coste; el número real debe medirse con una extensión compilada, fuera de esta fase.

### Conceptos para estudiar

- **Mediana, p95, MAD e IQR**: tendencia central y dispersión robusta; una diferencia menor que el ruido observado no demuestra una mejora.
- **Amdahl y costo fijo**: acelerar el loop del embedding no puede acelerar la parte de parseo, persistencia o consulta FTS; el límite depende de fracción observada del camino completo.
- **Asignación y localidad**: crear tuples/listas/dicts aumenta presión del allocator y carga del GC; `isdisjoint` y normalización in-place intercambian menos objetos por operaciones alternativas.
- **Memoización local**: el `dict` evita trabajo repetido, pero su lookup/hashing/memoria pueden costar más que volver a llamar a MD5 cuando hay pocos duplicados.
- **Amortización de frontera FFI**: una llamada grande a Rust puede amortizar conversiones; una llamada por token puede hacer que el binding domine al cálculo.
- **Event loop**: `async` describe una coroutine, no CPU asíncrona; solo ceder o ejecutar fuera del loop evita bloquear tareas vecinas.

## Limitaciones y fuentes de error

- Las corridas de tiempo de Fase 1B no usaron cProfile, tracemalloc, muestreo RSS ni contadores instrumentados; `tracemalloc` y RSS se midieron en procesos aparte. El cProfile citado pertenece únicamente al baseline de Fase 0. `tracemalloc` mide memoria Python trazada, no cantidad total de eventos de asignación, memoria nativa ni RSS. RSS se muestreó cada 2 ms y puede omitir picos más cortos.
- Las llamadas benchmark se corrieron en un proceso caliente tras warmups; no representan cold start, cache de disco fría, carga concurrente, red ni Turso remoto.
- p95 con pocas repeticiones es un extremo poco estable. Los resultados son específicos de este host, CPython, versión de dependencias y estado térmico/planificador; mirá `results.json` para muestras y dispersión (MAD/IQR).
- Solo se ensaya una combinación si al menos dos alternativas independientes en `embed_texts` sobre 814 chunks mejoran la mediana más que la suma de sus MAD y la MAD de la referencia. Este es un filtro reproducible basado en dispersión observada, no una prueba formal de significancia ni un umbral porcentual de aceptación.
- La indexación completa mezcla parseo, embeddings y SQLite. El microbenchmark separa expansión/hashing/batch, pero no descompone por dentro la indexación con instrumentation porque alteraría el tiempo cronometrado.
- Los workloads sintéticos son explícitos y no sustituyen a los 814 chunks reales. El escalado real usa muestras estratificadas deterministas por orden, y el tamaño 814 es el corpus completo.

## Recomendación

La variante `hash_cache` tiene la menor mediana de `embed_texts` del corpus real y su diferencia frente a la referencia supera la suma de MAD observadas. Es evidencia de un candidato para prueba adicional, no una garantía de mejora en todos los workloads ni una autorización de cambio de producción. Revisar también los casos pequeños, RSS y la indexación/búsqueda completa antes de decidir.

Trade-off observado para `hash_cache`: frente a referencia, `embed_texts` sobre 814 chunks redujo mediana de pared +27.5%; indexación completa cambió +12.5%; búsqueda completa cambió -24.0%; el query sintético corto cambió -45.6%. Estos porcentajes describen solo medianas de esta ejecución. La búsqueda/consulta pequeña puede ir peor aun cuando indexar lotes mejore; eso es coherente con costo fijo del diccionario, pero no demuestra causalidad aislada en el pipeline de búsqueda. Por eso el candidato vale una prueba dirigida a indexación por lote, no un reemplazo universal del provider.

La siguiente decisión corresponde a quien mantiene el proyecto: aprobar o rechazar la incorporación de una optimización aislada. Esta fase no autoriza modificar producción ni empezar la migración a Rust.

## Procedencia técnica

- [PyO3: mapping Rust/Python types and conversion costs](https://pyo3.rs/main/conversions/tables)
- [PyO3: Python::detach and performance](https://pyo3.rs/main/performance.html)
- [PyO3: Python token / detach semantics](https://pyo3.rs/main/doc/pyo3/marker/struct.python)
- [Python 3.12: hashlib and native hash implementation availability](https://docs.python.org/3.12/library/hashlib.html)
- [Python 3.12: CPU-bound work blocks the asyncio event loop](https://docs.python.org/3.12/library/asyncio-dev.html#running-blocking-code)
- [Python 3.12: regular-expression compilation and reuse](https://docs.python.org/3.12/library/re.html#re.compile)
