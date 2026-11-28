use embedding_core::{EmbeddingError, embed_expanded as embed_core};
use pyo3::exceptions::{
    PyIndexError, PyMemoryError, PyOverflowError, PyTypeError, PyZeroDivisionError,
};
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyModule};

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

/// Embed tokens already expanded by the Python reference tokenizer.
#[pyfunction]
fn embed_expanded(tokens: Vec<(String, f64)>, dimensions: &Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    let dimensions = extract_dimensions(dimensions)?;
    embed_core(&tokens, dimensions).map_err(map_embedding_error)
}

/// Embed multiple Python-expanded token lists through one PyO3 call.
#[pyfunction]
fn embed_expanded_batch(
    batch: Vec<Vec<(String, f64)>>,
    dimensions: &Bound<'_, PyAny>,
) -> PyResult<Vec<Vec<f64>>> {
    let dimensions = extract_dimensions(dimensions)?;
    let mut vectors = Vec::new();
    vectors
        .try_reserve_exact(batch.len())
        .map_err(|_| PyMemoryError::new_err("unable to allocate embedding batch"))?;

    for tokens in &batch {
        let vector = embed_core(tokens, dimensions).map_err(map_embedding_error)?;
        vectors.push(vector);
    }
    Ok(vectors)
}

#[pymodule]
fn phase2b_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(embed_expanded, module)?)?;
    module.add_function(wrap_pyfunction!(embed_expanded_batch, module)?)?;
    Ok(())
}
