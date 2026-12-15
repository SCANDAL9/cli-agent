# Guía de aprendizaje: extensión de embeddings en Rust

## Idea central

El prototipo A mantiene en Python la tokenización y expansión; Rust recibe la secuencia ponderada, calcula MD5, acumula buckets y normaliza. PyO3 es la frontera de conversión. Esta separación hace que el algoritmo nativo sea fácil de comparar, pero significa que el coste de una llamada PyO3 incluye copiar entradas y volver a construir objetos Python.

No se modificó el algoritmo de producción ni se implementó el prototipo B.

## Recorrido rápido reproducible

Desde la raíz del repositorio, con el `.venv` que ya contiene CPython 3.12.15:

```bash
nix develop ./experiments/rust_embeddings --command cargo test \
  --manifest-path experiments/rust_embeddings/Cargo.toml --workspace --all-targets

nix develop ./experiments/rust_embeddings --command cargo clippy \
  --manifest-path experiments/rust_embeddings/Cargo.toml --workspace --all-targets -- -D warnings

nix develop ./experiments/rust_embeddings --command bash -c \
  'export VIRTUAL_ENV="$PWD/.venv"; export PATH="$VIRTUAL_ENV/bin:$PATH"; cd experiments/rust_embeddings; maturin develop --release'
```

Luego se puede probar la API desde Python:

```python
import sys

sys.path.insert(0, "scripts/performance")
from phase1b_hash_embed import ReferenceFastLocalEmbeddingProvider
import phase2b_native

provider = ReferenceFastLocalEmbeddingProvider()
weighted = provider._expand_tokens("login HTTPServer")
vector = phase2b_native.embed_expanded(weighted, 64)
batch = phase2b_native.embed_expanded_batch([weighted, []], 64)

assert vector == batch[0]
assert batch[1] == [0.0] * 64
print(len(vector), sum(value * value for value in vector))
```

La norma calculada arriba es una comprobación conceptual; la igualdad bit a bit y la serialización se comprueban en las pruebas doradas, no con `==` como sustituto general de ellas.

## Mapa de archivos

| Archivo | Responsabilidad | Qué conviene estudiar ahí |
|---|---|---|
| `crates/embedding-core/src/lib.rs` | Núcleo independiente de Python: errores, MD5, acumulación, norma y suma compatible con CPython. | Slices, `Result`, `Vec`, tipos numéricos, borrowing e iteradores. |
| `crates/python-bindings/src/lib.rs` | Adapta listas/tuplas Python al núcleo y convierte errores Rust en excepciones Python. | PyO3, `Bound`, extracción de tipos y conversiones FFI. |
| `crates/embedding-core/examples/native_bench.rs` | Carga tokens a estructuras Rust antes del cronómetro y mide core nativo. | `Result`, `Option`, argumentos CLI, `Instant` y tiempo de CPU de proceso. |
| `Cargo.toml` | Workspace de dos crates y política de edición/versión mínima de Rust. | Workspace frente a paquete individual. |
| `crates/embedding-core/Cargo.toml` | Dependencia MD5 del core y `cpu-time` solo para el ejemplo de benchmark. | Dependencias normales frente a `dev-dependencies`. |
| `crates/python-bindings/Cargo.toml` | `cdylib` de PyO3 y dependencia por ruta al core. | Cómo un crate Rust se convierte en extensión importable. |
| `Cargo.lock` | Versiones exactas del árbol de crates. | Reproducibilidad de dependencias transitivas. |
| `pyproject.toml` experimental | Configura Maturin y el nombre del módulo sin tocar el `pyproject.toml` principal. | Backend aislado para la extensión. |
| `flake.nix`, `flake.lock` | Shell de desarrollo local con Rust, Cargo, Rustfmt, Clippy y Maturin fijados. | Entorno reproducible de Nix, sin configuración global. |

## Funciones Rust: firmas y responsabilidades

### Núcleo (`embedding-core/src/lib.rs`)

| Firma | Responsabilidad |
|---|---|
| `pub enum EmbeddingError` | Representa dimensiones cero con tokens, dimensiones negativas con tokens y fallo al reservar el vector. |
| `fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result` | Da un mensaje de texto a cada error del enum. |
| `pub fn embed_expanded(tokens: &[(String, f64)], dimensions: isize) -> Result<Vec<f64>, EmbeddingError>` | API del core: valida dimensiones, acumula y normaliza. |
| `fn accumulate(tokens: &[(String, f64)], dimensions: usize) -> Result<Vec<f64>, EmbeddingError>` | Crea un vector y suma contribuciones conservando el orden recibido. |
| `fn hash_token(token: &str) -> u128` | Calcula MD5 sobre bytes UTF-8 e interpreta los 16 bytes en big-endian. |
| `fn bucket_and_sign(token: &str, dimensions: usize) -> (usize, bool)` | Obtiene bucket y signo desde el hash. |
| `fn cpython312_sum(values: impl IntoIterator<Item = f64>) -> f64` | Reproduce la suma compensada de floats usada por `sum()` de CPython 3.12. |

Las cinco pruebas unitarias son `md5_bytes_are_read_as_big_endian_u128()`, `repeated_colliding_tokens_keep_weighted_accumulation_order()`, `negative_hash_sign_attenuates_each_weight()`, `cpython_312_float_sum_uses_neumaier_compensation()` y `empty_and_invalid_dimensions_preserve_reference_behavior()`. Todas tienen firma `fn nombre()`, y cada una verifica una propiedad numérica o contractual del core.

### Binding (`python-bindings/src/lib.rs`)

| Firma | Responsabilidad |
|---|---|
| `fn extract_dimensions(value: &Bound<'_, PyAny>) -> PyResult<isize>` | Convierte un argumento Python a dimensión indexable, conservando errores/overflow compatibles. |
| `fn map_embedding_error(error: EmbeddingError) -> PyErr` | Mapea errores del dominio a `ZeroDivisionError`, `IndexError` o `MemoryError`. |
| `fn embed_expanded(tokens: Vec<(String, f64)>, dimensions: &Bound<'_, PyAny>) -> PyResult<Vec<f64>>` | API individual `phase2b_native.embed_expanded`. |
| `fn embed_expanded_batch(batch: Vec<Vec<(String, f64)>>, dimensions: &Bound<'_, PyAny>) -> PyResult<Vec<Vec<f64>>>` | API por lote; reserva salida y calcula un vector por secuencia. |
| `fn phase2b_native(module: &Bound<'_, PyModule>) -> PyResult<()>` | Registra ambas funciones en el módulo importable. |

Las macros `#[pyfunction]` y `#[pymodule]` generan el pegamento de PyO3; no reemplazan el algoritmo del core.

### Benchmark nativo (`examples/native_bench.rs`)

| Firma | Responsabilidad |
|---|---|
| `type WeightedTokens = Vec<(String, f64)>` | Alias legible para una lista de tokens/pesos ya cargada en Rust. |
| `fn required_arg<T>(args: &[String], index: usize, name: &str) -> Result<T, Box<dyn Error>> where T: FromStr, T::Err: Error + 'static` | Extrae y parsea un argumento CLI sin `unwrap()` ante entrada inválida. |
| `fn read_workload(path: &Path) -> Result<Vec<WeightedTokens>, Box<dyn Error>>` | Lee TSV y reserva los buffers antes del cronómetro. |
| `fn embed_pass(documents: &[WeightedTokens], dimensions: isize) -> Result<u64, Box<dyn Error>>` | Calcula embeddings y produce checksum de bits para verificar estabilidad. |
| `fn peak_rss_bytes() -> Option<u64>` | Lee `VmHWM` en Linux; devuelve `None` si el kernel no lo expone. |
| `fn main() -> Result<(), Box<dyn Error>>` | Valida argumentos, precarga datos, calienta, mide pared/CPU y emite muestras. |

`Box<dyn Error>` sirve aquí porque el ejemplo combina errores de archivo, parseo, argumento y core. No es una abstracción necesaria para el algoritmo de producción.

## Tipos, memoria y ownership

- `String` posee bytes UTF-8; `&str` solo presta una vista durante una vida limitada. `hash_token(&str)` no clona el token.
- `Vec<T>` posee un buffer contiguo que puede crecer. El core reserva el vector f64 con `try_reserve_exact`, lo inicializa y luego lo normaliza **in place**, evitando una segunda lista de dimensión `d`.
- `&[(String, f64)]` es un slice prestado: el núcleo lee tokens/pesos, no toma ni clona la lista que le pasó el caller.
- `u128` representa los 128 bits del digest MD5. `from_be_bytes` fija explícitamente la interpretación big-endian, por lo que el bucket y bit de signo coinciden con la conversión hexadecimal de Python.
- `f64` es IEEE-754 binary64, equivalente al `float` usual de CPython en esta plataforma. Mantener el mismo tipo no alcanza para igualdad exacta: orden de suma, `sum()`, raíz y división también importan.
- `isize` conserva el caso negativo de dimensiones; `usize` se usa luego para tamaños e índices no negativos. La conversión ocurre después de tratar los valores negativos.
- `Result<T, E>` obliga a considerar errores; `Option<T>` expresa una medición que puede no existir, como `/proc/self/status` fuera de Linux.
- `Bound<'_, PyAny>` es un handle de PyO3 ligado a la vida del intérprete Python. No es un `&str` Rust ni un objeto que se pueda usar sin el GIL.

### Dónde se asigna o copia

1. La expansión y las tuplas ponderadas se crean en Python.
2. PyO3 extrae `Vec<(String, f64)>`: los strings pasan a ownership Rust y se copian al heap nativo; los `f64` son valores escalares.
3. El core presta las cadenas; MD5 las consume como bytes sin clonarlas.
4. El core asigna un `Vec<f64>` de salida. Al retornar, PyO3 construye una lista Python de floats: son objetos Python nuevos.
5. El API por lote mantiene todas las listas de entrada expandidas en Python mientras PyO3 crea el batch Rust. Eso reduce cruces, pero aumenta memoria transitoria; la medición del corpus mostró un pico `tracemalloc` mucho mayor que la ruta individual.

`tracemalloc` no observa las asignaciones del heap Rust. RSS sí observa el proceso completo, pero mezcla intérprete, imports, corpus, estructuras Python y buffers nativos.

## Contrato numérico y errores

El flujo mantiene MD5 de bytes UTF-8, `u128` big-endian, bucket `hash % dimensions`, bit de signo `(hash >> 8) & 1`, atenuación `0.85`, orden de acumulación, precisión `f64` y normalización L2. Para la norma se reproduce la compensación Neumaier de `sum()` en CPython 3.12.15; una suma secuencial simple en Rust no es intercambiable. La ruta de `builtin_sum` se puede revisar en [CPython 3.12.15, `Python/bltinmodule.c`](https://github.com/python/cpython/blob/v3.12.15/Python/bltinmodule.c#L2464-L2495).

El binding conserva dimensiones cero/negativas y conversiones por `__index__` de Python; no convierte todos los errores en un `ValueError` genérico. Los datos externos nunca llegan a un `unwrap()` del core. Los fallos de capacidad se devuelven como `Result` y se traducen a excepción Python.

La igualdad bit a bit está demostrada para los fixtures, 128 entradas reproducibles con dimensiones alternativas, los vectores del corpus real, el JSON persistido y resultados completos de búsqueda. Eso prueba los casos medidos, no certifica todas las plataformas, compiladores o valores IEEE-754 posibles.

## Cargo, PyO3 y Maturin

- **Cargo** resuelve y compila crates. El workspace contiene `embedding-core` (lógica reusable) y `phase2b-python-bindings` (frontera Python). `Cargo.lock` fija también dependencias transitivas.
- **PyO3** convierte tipos Python/Rust y registra funciones. La extensión no libera el GIL: las llamadas actuales son síncronas.
- **Maturin** usa `experiments/rust_embeddings/pyproject.toml` para construir e instalar el módulo `phase2b_native` en el `.venv`. El `pyproject.toml` principal conserva `uv_build` y no conoce esta extensión.
- **Nix** fija el entorno de desarrollo por `flake.lock`; no instala herramientas globalmente.
- **Debug** conserva comprobaciones y facilita investigar errores; **release** activa optimizaciones del compilador y es la única configuración usada para afirmar tiempos competitivos.
- `md-5 = 0.11.0` implementa el digest; `pyo3 = 0.30.1` crea el binding; `cpu-time = 1.0.0` es solo dependencia de desarrollo para medir CPU del proceso en el ejemplo nativo. No se añadieron dependencias al proyecto Python.

## Qué enseña la medición

En este host, 814 embeddings Python originales tuvieron mediana de 564.8 ms; Python `hash_cache`, 358.9 ms; Rust individual por PyO3, 260.3 ms; el core nativo con datos ya cargados, 61.2 ms. En la indexación completa, Tree-sitter, JSON y SQLite reducen el efecto global: la mediana fue 2.188 s en Python y 1.881 s con PyO3 individual. La búsqueda completa no mejoró en estas muestras.

El lote no fue una victoria automática: su pipeline mediano fue 271.2 ms frente a 260.3 ms del binding individual; la indexación completa fue 1.933 s frente a 1.881 s. Su pico Python trazado fue 24.7 MB frente a 2.1 MB de la variante individual. Los resultados favorecen medir el tamaño real del lote y el coste total de serialización antes de elegir una API.

El benchmark de event loop confirma otro concepto: **liberar el GIL no equivale a liberar el event loop**. Si una función nativa síncrona ocupa el hilo que ejecuta `asyncio`, otra coroutine sigue esperando aunque Python pudiera ejecutar otra thread. Ejecutar trabajo fuera del hilo del event loop y liberar el GIL son experimentos distintos; ninguno se implementó aquí.

## Ejercicio sugerido

1. Cambiá temporalmente `dimensions` de 64 a 1 en el ejemplo Python: vas a forzar colisiones y observar que el orden de acumulación importa.
2. Leé `bucket_and_sign()` y calculá a mano el bucket de `"abc"`; la prueba unitaria fija el resultado.
3. Compará la salida bit a bit de `embed_expanded()` con `_hash_embed()` del provider de referencia.
4. Ejecutá el mismo benchmark con `--release` y sin él solo para observar el efecto del modo de compilación; no mezcles el resultado debug con la tabla del informe.

Los archivos de benchmark son experimentales: no se importan desde el paquete de producción y no deben tratarse como una recomendación para integrar el crate sin aprobación y una decisión posterior sobre event loop, memoria y API.
