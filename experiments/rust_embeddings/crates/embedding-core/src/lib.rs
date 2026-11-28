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
    let mut vector = accumulate(tokens, dimensions)?;
    let norm = cpython312_sum(vector.iter().map(|value| value * value)).sqrt();
    if norm > 0.0 {
        for value in &mut vector {
            *value /= norm;
        }
    }
    Ok(vector)
}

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

fn hash_token(token: &str) -> u128 {
    let digest = Md5::digest(token.as_bytes());
    let digest_bytes: [u8; 16] = digest.into();
    u128::from_be_bytes(digest_bytes)
}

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
