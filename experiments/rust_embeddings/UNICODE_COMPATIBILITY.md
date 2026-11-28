# Contrato de compatibilidad Unicode para Prototype B

Este documento fija el contrato antes de escribir el tokenizer Rust. La referencia es el provider congelado de Phase 1B ejecutado con CPython 3.12.15; una coincidencia visual entre patrones o funciones de casing no demuestra equivalencia.

## Orden de transformación observado

La referencia aplica, en este orden:

1. Inserta un espacio entre un ASCII `[a-z0-9]` seguido inmediatamente por un ASCII `[A-Z]`, para separar camelCase/PascalCase.
2. Ejecuta `str.lower()` sobre el texto ya separado.
3. Extrae runs no vacíos que coinciden con `[a-zA-Z0-9]+`; esta clase es ASCII, no Unicode.
4. Emite cada token original en orden. Para tokens de longitud Python `>= 5`, emite inmediatamente `stem:<primeros cuatro caracteres>`.
5. Después de todos los tokens/stems, emite como máximo un ancla por clúster presente, en el orden fijo de los ocho clústeres.

Evidencia de código: `scripts/performance/phase1b_hash_embed.py:39-76`. En particular, `re.findall` no usa `\w`, `\b` ni `re.ASCII`: los rangos explícitos son los que restringen la extracción a ASCII.

## Diferencias comprobadas entre Python y Rust

| Operación | Python de referencia | Rust actual | Consecuencia |
|---|---|---|---|
| Clases regex | `re` reconoce las clases explícitas `[a-zA-Z0-9]` como rangos ASCII. Las clases `\w`/`\b` por defecto tienen semántica Unicode distinta. | El crate `regex` usa clases Unicode por defecto; permite grupos ASCII con `(?-u:...)`. | No se sustituye la expresión por `\w`. El scanner de B recorrerá bytes ASCII con predicados explícitos, sin añadir una dependencia regex innecesaria. |
| Lowercase por carácter | `str.lower()` usa las tablas Unicode de CPython y aplica casing completo. | `char::to_lowercase()` es incondicional y no resuelve sigma final por contexto. | No alcanza con `char::to_lowercase()` por carácter para emular `str.lower()`. |
| Lowercase de string | CPython aplica la regla contextual Final_Sigma. El entorno validado informa `unicodedata.unidata_version == "15.0.0"`. | `str::to_lowercase()` sí aplica Final_Sigma, pero su algoritmo consulta las propiedades `Cased` y `Case_Ignorable` de la versión Unicode incluida en el toolchain Rust. El Rust 1.99.1 fijado en Nix usa Unicode 17.0.0. | Incluso el método de string no es equivalente si la versión de propiedades cambia. |
| Tablas de casing | Python 3.12.15 deja sin modificar caracteres no asignados en Unicode 15.0. | Una comparación exhaustiva de todos los escalares Unicode encontró 55 diferencias individuales entre `str.lower()` y `char::to_lowercase()` de Rust 1.99.1. Las 55 entradas estaban sin asignar (`Cn`) para CPython/UCD 15.0 y Rust ya tenía mappings para ellas. | Un override de mappings individuales es necesario para igualdad del texto transformado, aunque las diferencias aisladas no cambiaron los tokens ASCII en esa comparación. |
| Propiedades contextuales | Final_Sigma mira la secuencia `Cased Case_Ignorable*` antes de sigma y la ausencia de `Case_Ignorable* Cased` después. | Rust consulta sus propias tablas Unicode para esas propiedades. | Las propiedades contextuales también deben fijarse a UCD 15.0; corregir solamente los 55 mappings no alcanza. |
| Surrogates aislados | Python `str` puede contener `U+D800..U+DFFF`; el regex ASCII no los captura y `lower()` los conserva. | Rust `char`/`str` solo representan Unicode scalar values y excluyen el rango surrogate. | El binding debe aceptar `PyString` sin extraerlo a `String` en el caso general de error; la ruta excepcional codifica UTF-32 LE con `surrogatepass` y el core procesa `u32`, preservando cada surrogate como delimitador/no-case. |

Fuentes primarias: [Python `re` 3.12](https://docs.python.org/3.12/library/re.html), [Python `str.lower`](https://docs.python.org/3.12/library/stdtypes.html#str.lower), [Rust `char::to_lowercase`](https://doc.rust-lang.org/std/primitive.char.html#method.to_lowercase), [Rust `str::to_lowercase`](https://doc.rust-lang.org/std/primitive.str.html#method.to_lowercase), [Rust `regex` Unicode semantics](https://docs.rs/regex/latest/regex/#unicode), [CPython 3.12.15 Unicode implementation](https://github.com/python/cpython/blob/v3.12.15/Objects/unicodeobject.c), [Unicode 15.0 `DerivedCoreProperties.txt`](https://www.unicode.org/Public/15.0.0/ucd/DerivedCoreProperties.txt), and [Rust 1.99.1 generated Unicode tables](https://github.com/rust-lang/rust/blob/1.99.1/library/core/src/unicode/unicode_data.rs).

## Diferencial adversarial: Final_Sigma

La regla `Final_Sigma` depende de propiedades Unicode, no solo del mapping de `Σ`. La prueba `AΣ<U+0897>A` devuelve `aς<U+0897>a` en CPython 3.12.15/UCD 15: U+0897 estaba sin asignar y corta la búsqueda contextual. En Rust 1.99.1/UCD 17, U+0897 es `Case_Ignorable`, así que la búsqueda sigue hasta la `A` final y produce `aσ<U+0897>a`. Un segundo caso, `AΣ<U+1C89>`, muestra que una clasificación `Cased` nueva también cambia el contexto y el mapping.

Ambos casos se observaron con el intérprete Python del proyecto y la semántica se corroboró contra los datos Unicode versionados. No se declarará equivalencia hasta que las pruebas stage-by-stage fijen estos ejemplos y la ruta completa.

## Decisión previa a la implementación

- No agregar un crate regex o Unicode en esta primera implementación. El token grammar real es pequeño y ASCII explícito; un scanner manual evita heredar accidentalmente clases Unicode diferentes.
- Implementar el mapping Unicode 15.0 de CPython en el core experimental: mappings escalares de Rust solo donde coinciden con CPython, passthrough explícito para los 55 caracteres que CPython 3.12 deja sin asignar, y Final_Sigma evaluado contra tablas congeladas UCD 15.0 (`Cased`/`Case_Ignorable`).
- Generar las tablas compactas desde las propiedades de CPython 3.12.15/UCD 15.0 y guardarlas como datos versionados del crate, sin llamadas Python en el core durante el embedding. El generador debe rechazar otra versión de CPython/UCD.
- Mantener el fast path normal como `&str`; el fallback de isolated-surrogate solo se usa cuando PyO3 no puede exponer UTF-8 válido. Ese fallback conserva code points como `u32`, incluidos surrogates, y no usa `unsafe`.
- Hacer split camel antes de lowercase. Una prueba registra el texto transformado como code points para poder comparar también la salida con surrogates, que no puede representarse como Rust `String`.

La decisión mantiene el contrato fijado de CPython 3.12.15, no la semántica móvil del Rust toolchain. Si se cambia el baseline de Python, se debe regenerar/revisar la tabla y repetir el diferencial completo; hasta entonces, la afirmación de compatibilidad queda limitada a CPython 3.12.15/UCD 15.0.

## No afirmado todavía

Esta decisión es un diseño medible, no una prueba de corrección. Los mappings, tabla contextual, split de identificadores, expansión, pesos, orden, MD5, acumulación y resultado final siguen sujetos a fixtures dorados y diferenciales reproducibles antes de cualquier benchmark. Una discrepancia pendiente cancela la afirmación de equivalencia y la recomendación de rendimiento.
