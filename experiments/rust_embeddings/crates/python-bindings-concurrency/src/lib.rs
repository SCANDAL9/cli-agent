use std::time::Instant;

use embedding_core::EmbeddingError;
use pyo3::exceptions::{
    PyIndexError, PyMemoryError, PyTypeError, PyValueError, PyZeroDivisionError,
};
use pyo3::prelude::*;
use pyo3::types::{
    PyAny, PyDict, PyDictMethods, PyList, PyListMethods, PyModule, PyString, PyStringMethods,
};
use text_embedding_core::{embed_text as embed_core, embed_texts as embed_many_core};

fn map_error(error: EmbeddingError) -> PyErr {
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

fn checked_string<'py>(value: &'py Bound<'py, PyAny>) -> PyResult<&'py Bound<'py, PyString>> {
    if let Ok(string) = value.cast::<PyString>() {
        return Ok(string);
    }
    let type_name = value.get_type().name()?.to_string_lossy().into_owned();
    Err(PyTypeError::new_err(format!(
        "expected str, got '{type_name}'"
    )))
}

fn read_text<'py>(value: &'py Bound<'py, PyAny>) -> PyResult<&'py str> {
    checked_string(value)?.to_str()
}

fn checked_dimensions(dimensions: isize) -> PyResult<isize> {
    if !(1..=256).contains(&dimensions) {
        return Err(PyValueError::new_err(
            "experimental native dimensions must be in 1..=256",
        ));
    }
    Ok(dimensions)
}

#[pyfunction]
fn embed_text_gil_held(text: &Bound<'_, PyAny>, dimensions: isize) -> PyResult<Vec<f64>> {
    let text = read_text(text)?;
    embed_core(text, checked_dimensions(dimensions)?).map_err(map_error)
}

#[pyfunction]
fn embed_text_gil_released(
    py: Python<'_>,
    text: &Bound<'_, PyAny>,
    dimensions: isize,
) -> PyResult<Vec<f64>> {
    let text = read_text(text)?.to_owned();
    let dimensions = checked_dimensions(dimensions)?;
    py.detach(move || embed_core(&text, dimensions))
        .map_err(map_error)
}

fn collect_borrowed_texts<'py>(texts: &Bound<'py, PyAny>) -> PyResult<Vec<Bound<'py, PyString>>> {
    let mut values = Vec::new();
    for item in texts.try_iter()? {
        let item = item?;
        let type_name = item.get_type().name()?.to_string_lossy().into_owned();
        let string = item
            .cast_into::<PyString>()
            .map_err(|_| PyTypeError::new_err(format!("expected str, got '{type_name}'")))?;
        values.push(string);
    }
    Ok(values)
}

#[pyfunction]
fn embed_texts_gil_held(texts: &Bound<'_, PyAny>, dimensions: isize) -> PyResult<Vec<Vec<f64>>> {
    let strings = collect_borrowed_texts(texts)?;
    let text_refs = strings
        .iter()
        .map(|text| text.to_str())
        .collect::<PyResult<Vec<_>>>()?;
    embed_many_core(&text_refs, checked_dimensions(dimensions)?).map_err(map_error)
}

#[pyfunction]
fn embed_texts_gil_released(
    py: Python<'_>,
    texts: &Bound<'_, PyAny>,
    dimensions: isize,
) -> PyResult<Vec<Vec<f64>>> {
    let strings = collect_borrowed_texts(texts)?;
    let text_refs = strings
        .iter()
        .map(|text| text.to_str())
        .collect::<PyResult<Vec<_>>>()?;
    let owned_texts = text_refs
        .iter()
        .map(|text| (*text).to_owned())
        .collect::<Vec<_>>();
    let dimensions = checked_dimensions(dimensions)?;
    drop(text_refs);
    drop(strings);
    py.detach(move || {
        let text_refs = owned_texts.iter().map(String::as_str).collect::<Vec<_>>();
        embed_many_core(&text_refs, dimensions)
    })
    .map_err(map_error)
}

fn output_dict<'py>(
    py: Python<'py>,
    embedding: Vec<f64>,
    timings: [u128; 3],
) -> PyResult<Bound<'py, PyDict>> {
    let output_start = Instant::now();
    let vector = PyList::new(py, embedding)?;
    let output_materialization_ns = output_start.elapsed().as_nanos();
    let result = PyDict::new(py);
    result.set_item("embedding", vector)?;
    result.set_item("input_conversion_ns", timings[0])?;
    result.set_item("owned_copy_ns", timings[1])?;
    result.set_item("native_call_ns", timings[2])?;
    result.set_item("output_materialization_ns", output_materialization_ns)?;
    Ok(result)
}

#[pyfunction]
fn _trace_embed_text<'py>(
    py: Python<'py>,
    text: &Bound<'py, PyAny>,
    dimensions: isize,
    release_gil: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let input_start = Instant::now();
    let text = read_text(text)?;
    let input_conversion_ns = input_start.elapsed().as_nanos();
    let dimensions = checked_dimensions(dimensions)?;
    let copy_start = Instant::now();
    let owned_text = release_gil.then(|| text.to_owned());
    let owned_copy_ns = if release_gil {
        copy_start.elapsed().as_nanos()
    } else {
        0
    };
    let core_start = Instant::now();
    let embedding = match owned_text {
        Some(owned_text) => py.detach(move || embed_core(&owned_text, dimensions)),
        None => embed_core(text, dimensions),
    }
    .map_err(map_error)?;
    let native_call_ns = core_start.elapsed().as_nanos();
    output_dict(
        py,
        embedding,
        [input_conversion_ns, owned_copy_ns, native_call_ns],
    )
}

fn output_batch_dict<'py>(
    py: Python<'py>,
    embeddings: Vec<Vec<f64>>,
    timings: [u128; 3],
) -> PyResult<Bound<'py, PyDict>> {
    let output_start = Instant::now();
    let vectors = PyList::empty(py);
    for embedding in embeddings {
        vectors.append(PyList::new(py, embedding)?)?;
    }
    let output_materialization_ns = output_start.elapsed().as_nanos();
    let result = PyDict::new(py);
    result.set_item("embeddings", vectors)?;
    result.set_item("input_conversion_ns", timings[0])?;
    result.set_item("owned_copy_ns", timings[1])?;
    result.set_item("native_call_ns", timings[2])?;
    result.set_item("output_materialization_ns", output_materialization_ns)?;
    Ok(result)
}

#[pyfunction]
fn _trace_embed_texts<'py>(
    py: Python<'py>,
    texts: &Bound<'py, PyAny>,
    dimensions: isize,
    release_gil: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let input_start = Instant::now();
    let strings = collect_borrowed_texts(texts)?;
    let text_refs = strings
        .iter()
        .map(|text| text.to_str())
        .collect::<PyResult<Vec<_>>>()?;
    let input_conversion_ns = input_start.elapsed().as_nanos();
    let dimensions = checked_dimensions(dimensions)?;
    let copy_start = Instant::now();
    let (embeddings, owned_copy_ns, native_call_ns) = if release_gil {
        let owned_texts = text_refs
            .iter()
            .map(|text| (*text).to_owned())
            .collect::<Vec<_>>();
        let owned_copy_ns = copy_start.elapsed().as_nanos();
        drop(text_refs);
        drop(strings);
        let core_start = Instant::now();
        let embeddings = py.detach(move || {
            let text_refs = owned_texts.iter().map(String::as_str).collect::<Vec<_>>();
            embed_many_core(&text_refs, dimensions)
        });
        (embeddings, owned_copy_ns, core_start.elapsed().as_nanos())
    } else {
        let core_start = Instant::now();
        let embeddings = embed_many_core(&text_refs, dimensions);
        (embeddings, 0, core_start.elapsed().as_nanos())
    };
    let embeddings = embeddings.map_err(map_error)?;
    output_batch_dict(
        py,
        embeddings,
        [input_conversion_ns, owned_copy_ns, native_call_ns],
    )
}

#[pymodule]
fn phase2e_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(embed_text_gil_held, module)?)?;
    module.add_function(wrap_pyfunction!(embed_text_gil_released, module)?)?;
    module.add_function(wrap_pyfunction!(embed_texts_gil_held, module)?)?;
    module.add_function(wrap_pyfunction!(embed_texts_gil_released, module)?)?;
    module.add_function(wrap_pyfunction!(_trace_embed_text, module)?)?;
    module.add_function(wrap_pyfunction!(_trace_embed_texts, module)?)?;
    Ok(())
}
