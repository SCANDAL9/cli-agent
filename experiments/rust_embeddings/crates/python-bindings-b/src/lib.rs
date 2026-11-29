use embedding_core::EmbeddingError;
use pyo3::exceptions::{
    PyIndexError, PyMemoryError, PyOverflowError, PyTypeError, PyUnicodeEncodeError, PyValueError,
    PyZeroDivisionError,
};
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBytes, PyBytesMethods, PyDict, PyModule, PyString, PyStringMethods};
use text_embedding_core::{
    embed_codepoints as embed_codepoints_core, embed_text as embed_text_core,
    trace_codepoints as trace_codepoints_core, trace_text as trace_text_core,
};

fn extract_dimensions(value: &Bound<'_, PyAny>) -> PyResult<isize> {
    if let Ok(dimensions) = value.extract::<isize>() {
        return Ok(dimensions);
    }

    let type_name = value.get_type().name()?.to_string_lossy().into_owned();
    if type_name == "int" {
        return Err(PyOverflowError::new_err(
            "cannot fit 'int' into an index-sized integer",
        ));
    }

    if value.get_type().hasattr("__index__")? {
        let operator = value.py().import("operator")?;
        let index = operator.getattr("index")?.call1((value,))?;
        return index
            .extract::<isize>()
            .map_err(|_| PyOverflowError::new_err("cannot fit 'int' into an index-sized integer"));
    }

    Err(PyTypeError::new_err(format!(
        "can't multiply sequence by non-int of type '{type_name}'"
    )))
}

fn map_embedding_error(error: EmbeddingError) -> PyErr {
    match error {
        EmbeddingError::ZeroDimensionsWithTokens => {
            PyZeroDivisionError::new_err("integer modulo by zero")
        }
        EmbeddingError::NegativeDimensionsWithTokens => {
            PyIndexError::new_err("list index out of range")
        }
        EmbeddingError::AllocationFailed => {
            PyMemoryError::new_err("unable to allocate embedding vector")
        }
    }
}

fn checked_python_string<'py>(
    value: &'py Bound<'py, PyAny>,
) -> PyResult<&'py Bound<'py, PyString>> {
    match value.cast::<PyString>() {
        Ok(string) => Ok(string),
        Err(_) => {
            // Let CPython's own `re.sub` produce the exact bytes-like and
            // unsupported-input exception used by the reference provider.
            let re = value.py().import("re")?;
            re.getattr("sub")?
                .call1(("([a-z0-9])([A-Z])", r"\1 \2", value))?;
            let type_name = value.get_type().name()?.to_string_lossy().into_owned();
            Err(PyTypeError::new_err(format!(
                "expected string or bytes-like object, got '{type_name}'"
            )))
        }
    }
}

fn decode_surrogatepass_utf32(value: &Bound<'_, PyString>) -> PyResult<Vec<u32>> {
    let encoded = value.call_method1("encode", ("utf-32-le", "surrogatepass"))?;
    let encoded = encoded.cast::<PyBytes>().map_err(|_| {
        PyValueError::new_err("internal surrogatepass encoding did not return bytes")
    })?;
    let bytes = encoded.as_bytes();
    if bytes.len() % 4 != 0 {
        return Err(PyValueError::new_err(
            "internal surrogatepass UTF-32 length is not divisible by four",
        ));
    }

    let mut codepoints = Vec::new();
    codepoints
        .try_reserve_exact(bytes.len() / 4)
        .map_err(|_| PyMemoryError::new_err("unable to allocate Unicode codepoint buffer"))?;
    for chunk in bytes.chunks_exact(4) {
        codepoints.push(u32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]));
    }
    Ok(codepoints)
}

fn embed_python_string(value: &Bound<'_, PyAny>, dimensions: isize) -> PyResult<Vec<f64>> {
    let text = checked_python_string(value)?;
    match text.to_str() {
        Ok(text) => embed_text_core(text, dimensions).map_err(map_embedding_error),
        Err(error) if error.is_instance_of::<PyUnicodeEncodeError>(value.py()) => {
            let codepoints = decode_surrogatepass_utf32(text)?;
            embed_codepoints_core(&codepoints, dimensions).map_err(map_embedding_error)
        }
        Err(error) => Err(error),
    }
}

enum OwnedPythonText {
    Utf8(String),
    Codepoints(Vec<u32>),
}

fn owned_python_text(value: &Bound<'_, PyAny>) -> PyResult<OwnedPythonText> {
    let text = checked_python_string(value)?;
    match text.to_str() {
        Ok(text) => Ok(OwnedPythonText::Utf8(text.to_owned())),
        Err(error) if error.is_instance_of::<PyUnicodeEncodeError>(value.py()) => {
            decode_surrogatepass_utf32(text).map(OwnedPythonText::Codepoints)
        }
        Err(error) => Err(error),
    }
}

fn embed_owned_python_text(
    text: OwnedPythonText,
    dimensions: isize,
) -> Result<Vec<f64>, EmbeddingError> {
    match text {
        OwnedPythonText::Utf8(text) => embed_text_core(&text, dimensions),
        OwnedPythonText::Codepoints(codepoints) => embed_codepoints_core(&codepoints, dimensions),
    }
}

#[pyfunction]
fn embed_text(text: &Bound<'_, PyAny>, dimensions: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    let dimensions = extract_dimensions(dimensions)?;
    embed_python_string(text, dimensions)
}

#[pyfunction]
fn embed_texts(texts: &Bound<'_, PyAny>, dimensions: &Bound<'_, PyAny>) -> PyResult<Vec<Vec<f64>>> {
    let dimensions = extract_dimensions(dimensions)?;
    let iterator = texts.try_iter()?;
    let mut embeddings = Vec::new();

    for item in iterator {
        let item = item?;
        embeddings
            .try_reserve(1)
            .map_err(|_| PyMemoryError::new_err("unable to allocate embedding batch"))?;
        embeddings.push(embed_python_string(&item, dimensions)?);
    }
    Ok(embeddings)
}

#[pyfunction]
fn embed_text_gil_released(
    py: Python<'_>,
    text: &Bound<'_, PyAny>,
    dimensions: &Bound<'_, PyAny>,
) -> PyResult<Vec<f64>> {
    let dimensions = extract_dimensions(dimensions)?;
    let text = owned_python_text(text)?;
    py.detach(move || embed_owned_python_text(text, dimensions))
        .map_err(map_embedding_error)
}

#[pyfunction]
fn embed_texts_gil_released(
    py: Python<'_>,
    texts: &Bound<'_, PyAny>,
    dimensions: &Bound<'_, PyAny>,
) -> PyResult<Vec<Vec<f64>>> {
    let dimensions = extract_dimensions(dimensions)?;
    let iterator = texts.try_iter()?;
    let mut owned_texts = Vec::new();

    for item in iterator {
        let item = item?;
        owned_texts
            .try_reserve(1)
            .map_err(|_| PyMemoryError::new_err("unable to allocate embedding batch"))?;
        owned_texts.push(owned_python_text(&item)?);
    }

    py.detach(move || {
        let mut embeddings = Vec::new();
        embeddings
            .try_reserve(owned_texts.len())
            .map_err(|_| EmbeddingError::AllocationFailed)?;
        for text in owned_texts {
            embeddings.push(embed_owned_python_text(text, dimensions)?);
        }
        Ok(embeddings)
    })
    .map_err(map_embedding_error)
}

fn digest_hex(digest: [u8; 16]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut output = String::with_capacity(32);
    for byte in digest {
        output.push(char::from(HEX[usize::from(byte >> 4)]));
        output.push(char::from(HEX[usize::from(byte & 0x0F)]));
    }
    output
}

fn trace_to_dict<'py>(
    py: Python<'py>,
    trace: text_embedding_core::EmbeddingTrace,
) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(py);
    let events = trace
        .bucket_events
        .into_iter()
        .map(|event| {
            (
                event.token,
                digest_hex(event.digest),
                event.bucket,
                event.positive,
                event.weight,
                event.contribution,
            )
        })
        .collect::<Vec<_>>();
    result.set_item("transformed_codepoints", trace.transformed_codepoints)?;
    result.set_item("raw_tokens", trace.raw_tokens)?;
    result.set_item("weighted_tokens", trace.weighted_tokens)?;
    result.set_item("bucket_events", events)?;
    result.set_item("unnormalized", trace.unnormalized)?;
    result.set_item("norm", trace.norm)?;
    result.set_item("embedding", trace.embedding)?;
    Ok(result)
}

#[pyfunction]
fn _trace_embed_text<'py>(
    py: Python<'py>,
    text: &Bound<'py, PyAny>,
    dimensions: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let dimensions = extract_dimensions(dimensions)?;
    let text = checked_python_string(text)?;
    let trace = match text.to_str() {
        Ok(text) => trace_text_core(text, dimensions).map_err(map_embedding_error)?,
        Err(error) if error.is_instance_of::<PyUnicodeEncodeError>(py) => {
            let codepoints = decode_surrogatepass_utf32(text)?;
            trace_codepoints_core(&codepoints, dimensions).map_err(map_embedding_error)?
        }
        Err(error) => return Err(error),
    };
    trace_to_dict(py, trace)
}

#[pymodule]
fn phase2c_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(embed_text, module)?)?;
    module.add_function(wrap_pyfunction!(embed_texts, module)?)?;
    module.add_function(wrap_pyfunction!(embed_text_gil_released, module)?)?;
    module.add_function(wrap_pyfunction!(embed_texts_gil_released, module)?)?;
    module.add_function(wrap_pyfunction!(_trace_embed_text, module)?)?;
    Ok(())
}
