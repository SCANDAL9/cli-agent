use std::fmt;

use md5::{Digest, Md5};

/// Failures that can occur while calculating an embedding from external input.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EmbeddingError {
    /// A non-empty token list cannot be mapped into zero dimensions.
    ZeroDimensionsWithTokens,
    /// Negative dimensions with tokens mirror Python's failed list indexing.
    NegativeDimensionsWithTokens,
    /// The vector could not reserve the requested amount of memory.
    AllocationFailed,
}

impl fmt::Display for EmbeddingError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::ZeroDimensionsWithTokens => formatter.write_str("integer modulo by zero"),
            Self::NegativeDimensionsWithTokens => formatter.write_str("list index out of range"),
            Self::AllocationFailed => formatter.write_str("unable to allocate embedding vector"),
        }
    }
}

impl std::error::Error for EmbeddingError {}

/// Details about one token's hash-bucket contribution.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EmbeddingEvent {
    pub digest: [u8; 16],
    pub bucket: usize,
    pub positive: bool,
    pub weight: f64,
    pub contribution: f64,
}

/// Ordered vector accumulator shared by expanded-token and full-text prototypes.
///
/// It allocates the result vector before token processing, matching the Python
/// provider's allocation order, and accepts borrowed token bytes so callers do
/// not need to materialize token strings.
pub struct EmbeddingAccumulator {
    dimensions: isize,
    vector: Vec<f64>,
}

impl EmbeddingAccumulator {
    pub fn new(dimensions: isize) -> Result<Self, EmbeddingError> {
        let mut vector = Vec::new();
        if dimensions > 0 {
            let dimensions = dimensions as usize;
            vector
                .try_reserve_exact(dimensions)
                .map_err(|_| EmbeddingError::AllocationFailed)?;
            vector.resize(dimensions, 0.0);
        }
        Ok(Self { dimensions, vector })
    }

    pub fn push(&mut self, token: &[u8], weight: f64) -> Result<EmbeddingEvent, EmbeddingError> {
        if self.dimensions < 0 {
            return Err(EmbeddingError::NegativeDimensionsWithTokens);
        }
        if self.dimensions == 0 {
            return Err(EmbeddingError::ZeroDimensionsWithTokens);
        }

        let digest = hash_bytes(token);
        let hash = u128::from_be_bytes(digest);
        let dimensions = self.dimensions as usize;
        let bucket = (hash % dimensions as u128) as usize;
        let positive = ((hash >> 8) & 1) == 0;
        let contribution = if positive { weight } else { weight * 0.85 };
        self.vector[bucket] += contribution;

        Ok(EmbeddingEvent {
            digest,
            bucket,
            positive,
            weight,
            contribution,
        })
    }

    pub fn into_unnormalized(self) -> Vec<f64> {
        self.vector
    }

    pub fn finish(self) -> Vec<f64> {
        let mut vector = self.vector;
        normalize_vector(&mut vector);
        vector
    }
}

/// Normalize in-place with CPython 3.12's compensated `sum()` behavior.
/// Returns the norm used to scale the vector.
pub fn normalize_vector(vector: &mut [f64]) -> f64 {
    let norm = cpython312_sum(vector.iter().map(|value| value * value)).sqrt();
    if norm > 0.0 {
        for value in vector {
            *value /= norm;
        }
    }
    norm
}

/// Calculate one embedding from tokens already expanded in Python.
///
/// `dimensions` is signed so the experimental Python binding can preserve the
/// current provider's behavior for negative values instead of silently rejecting them.
pub fn embed_expanded(
    tokens: &[(String, f64)],
    dimensions: isize,
) -> Result<Vec<f64>, EmbeddingError> {
    if dimensions < 0 {
        return if tokens.is_empty() {
            Ok(Vec::new())
        } else {
            Err(EmbeddingError::NegativeDimensionsWithTokens)
        };
    }

    let dimensions = dimensions as usize;
    let mut accumulator = EmbeddingAccumulator::new(dimensions as isize)?;
    for (token, weight) in tokens {
        accumulator.push(token.as_bytes(), *weight)?;
    }
    Ok(accumulator.finish())
}

#[cfg(test)]
fn accumulate(tokens: &[(String, f64)], dimensions: usize) -> Result<Vec<f64>, EmbeddingError> {
    let mut vector = Vec::new();
    vector
        .try_reserve_exact(dimensions)
        .map_err(|_| EmbeddingError::AllocationFailed)?;
    vector.resize(dimensions, 0.0);

    if tokens.is_empty() {
        return Ok(vector);
    }
    if dimensions == 0 {
        return Err(EmbeddingError::ZeroDimensionsWithTokens);
    }

    for (token, weight) in tokens {
        let (bucket, positive) = bucket_and_sign(token, dimensions);
        let contribution = if positive { *weight } else { *weight * 0.85 };
        vector[bucket] += contribution;
    }
    Ok(vector)
}

#[cfg(test)]
fn hash_token(token: &str) -> u128 {
    u128::from_be_bytes(hash_bytes(token.as_bytes()))
}

fn hash_bytes(token: &[u8]) -> [u8; 16] {
    Md5::digest(token).into()
}

#[cfg(test)]
fn bucket_and_sign(token: &str, dimensions: usize) -> (usize, bool) {
    let hash = hash_token(token);
    let bucket = (hash % dimensions as u128) as usize;
    let positive = ((hash >> 8) & 1) == 0;
    (bucket, positive)
}

/// Reproduce CPython 3.12's Neumaier-compensated `sum()` path for float items.
fn cpython312_sum(values: impl IntoIterator<Item = f64>) -> f64 {
    let mut total = 0.0;
    let mut compensation = 0.0;

    for value in values {
        let next = total + value;
        if total.abs() >= value.abs() {
            compensation += (total - next) + value;
        } else {
            compensation += (value - next) + total;
        }
        total = next;
    }

    if compensation != 0.0 && compensation.is_finite() {
        total += compensation;
    }
    total
}

#[cfg(test)]
mod tests {
    use super::{accumulate, bucket_and_sign, cpython312_sum, embed_expanded, hash_token};

    #[test]
    fn md5_bytes_are_read_as_big_endian_u128() {
        assert_eq!(hash_token("abc"), 0x9001_5098_3cd2_4fb0_d696_3f7d_28e1_7f72);
        assert_eq!(bucket_and_sign("abc", 64), (50, false));
    }

    #[test]
    fn repeated_colliding_tokens_keep_weighted_accumulation_order() {
        let cancelling = vec![
            ("a".to_owned(), 1.0e16),
            ("a".to_owned(), 1.0),
            ("a".to_owned(), -1.0e16),
        ];
        let reordered = vec![
            ("a".to_owned(), 1.0e16),
            ("a".to_owned(), -1.0e16),
            ("a".to_owned(), 1.0),
        ];

        assert_eq!(accumulate(&cancelling, 1).unwrap(), vec![0.0]);
        assert_eq!(accumulate(&reordered, 1).unwrap(), vec![1.0]);
    }

    #[test]
    fn negative_hash_sign_attenuates_each_weight() {
        let tokens = vec![("abc".to_owned(), 2.0)];
        let (bucket, positive) = bucket_and_sign("abc", 64);
        assert!(!positive);
        let vector = accumulate(&tokens, 64).unwrap();
        assert_eq!(vector[bucket], 2.0 * 0.85);
    }

    #[test]
    fn cpython_312_float_sum_uses_neumaier_compensation() {
        let samples = [1.0e16, 1.0, -1.0e16];
        assert_eq!(cpython312_sum(samples), 1.0);
        assert_eq!(cpython312_sum([1.0e16, 1.0, 1.0, -1.0e16]), 2.0);
    }

    #[test]
    fn empty_and_invalid_dimensions_preserve_reference_behavior() {
        assert_eq!(embed_expanded(&[], 3).unwrap(), vec![0.0, 0.0, 0.0]);
        assert_eq!(embed_expanded(&[], -1).unwrap(), Vec::<f64>::new());
        assert_eq!(
            embed_expanded(&[("x".to_owned(), 1.0)], 0),
            Err(super::EmbeddingError::ZeroDimensionsWithTokens)
        );
        assert_eq!(
            embed_expanded(&[("x".to_owned(), 1.0)], -1),
            Err(super::EmbeddingError::NegativeDimensionsWithTokens)
        );
    }
}
