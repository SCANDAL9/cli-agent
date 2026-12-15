use std::borrow::Cow;

use embedding_core::EmbeddingError;

#[path = "unicode_tables.rs"]
mod unicode_tables;

use unicode_tables::{CASE_IGNORABLE_RANGES, CASED_RANGES};

// Exhaustively compared with CPython 3.12.15's single-scalar str.lower().
// Rust 1.99.1 maps these Unicode-17 additions that CPython/UCD15 leaves unassigned.
const PYTHON15_PASSTHROUGH: &[(u32, u32)] = &[
    (0x1C89, 0x1C89),
    (0xA7CB, 0xA7CC),
    (0xA7CE, 0xA7CE),
    (0xA7D2, 0xA7D2),
    (0xA7D4, 0xA7D4),
    (0xA7DA, 0xA7DA),
    (0xA7DC, 0xA7DC),
    (0x10D50, 0x10D65),
    (0x16EA0, 0x16EB8),
];

#[derive(Debug, Clone, Copy)]
struct SigmaContext {
    codepoint_index: usize,
    preceded_by_cased: bool,
    final_sigma: bool,
}

fn contains(ranges: &[(u32, u32)], codepoint: u32) -> bool {
    ranges
        .binary_search_by(|&(start, end)| {
            if codepoint < start {
                std::cmp::Ordering::Greater
            } else if codepoint > end {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

fn is_cased(codepoint: u32) -> bool {
    contains(CASED_RANGES, codepoint)
}

fn is_case_ignorable(codepoint: u32) -> bool {
    contains(CASE_IGNORABLE_RANGES, codepoint)
}

fn is_python15_passthrough(codepoint: u32) -> bool {
    contains(PYTHON15_PASSTHROUGH, codepoint)
}

fn for_each_lowercase_scalar(codepoint: u32, mut emit: impl FnMut(u32)) {
    if (0xD800..=0xDFFF).contains(&codepoint) || is_python15_passthrough(codepoint) {
        emit(codepoint);
        return;
    }

    if let Some(character) = char::from_u32(codepoint) {
        for lowered in character.to_lowercase() {
            emit(lowered as u32);
        }
    } else {
        emit(codepoint);
    }
}

fn scalar_mapping_is_identity(codepoint: u32) -> bool {
    let mut seen = false;
    let mut identity = true;
    for_each_lowercase_scalar(codepoint, |lowered| {
        if seen || lowered != codepoint {
            identity = false;
        }
        seen = true;
    });
    seen && identity
}

fn append_lowercase(
    output: &mut String,
    codepoint: u32,
    final_sigma: bool,
) -> Result<(), EmbeddingError> {
    if final_sigma {
        output
            .try_reserve('\u{03C2}'.len_utf8())
            .map_err(|_| EmbeddingError::AllocationFailed)?;
        output.push('\u{03C2}');
        return Ok(());
    }

    let mut allocation_failed = false;
    for_each_lowercase_scalar(codepoint, |lowered| {
        if let Some(character) = char::from_u32(lowered) {
            if output.try_reserve(character.len_utf8()).is_err() {
                allocation_failed = true;
            } else {
                output.push(character);
            }
        }
    });
    if allocation_failed {
        Err(EmbeddingError::AllocationFailed)
    } else {
        Ok(())
    }
}

fn final_sigma_contexts_from_chars(text: &str) -> Result<Vec<SigmaContext>, EmbeddingError> {
    if !text.contains('\u{03A3}') {
        return Ok(Vec::new());
    }
    let mut contexts = Vec::new();
    let mut preceding_cased = false;
    for (index, character) in text.char_indices() {
        let codepoint = character as u32;
        if character == '\u{03A3}' {
            contexts
                .try_reserve(1)
                .map_err(|_| EmbeddingError::AllocationFailed)?;
            contexts.push(SigmaContext {
                codepoint_index: index,
                preceded_by_cased: preceding_cased,
                final_sigma: false,
            });
        }
        if !is_case_ignorable(codepoint) {
            preceding_cased = is_cased(codepoint);
        }
    }

    let mut following_cased = false;
    let mut context_index = contexts.len();
    for (index, character) in text.char_indices().rev() {
        let codepoint = character as u32;
        if character == '\u{03A3}' {
            context_index -= 1;
            let context = &mut contexts[context_index];
            debug_assert_eq!(context.codepoint_index, index);
            context.final_sigma = context.preceded_by_cased && !following_cased;
        }
        if !is_case_ignorable(codepoint) {
            following_cased = is_cased(codepoint);
        }
    }
    Ok(contexts)
}

/// Apply CPython 3.12.15 `str.lower()` semantics to a valid UTF-8 string.
pub(super) fn lowercase_python_312(text: &str) -> Result<Cow<'_, str>, EmbeddingError> {
    if text.is_ascii() {
        if text.bytes().any(|byte| byte.is_ascii_uppercase()) {
            let mut output = String::new();
            output
                .try_reserve_exact(text.len())
                .map_err(|_| EmbeddingError::AllocationFailed)?;
            output.extend(text.bytes().map(|byte| byte.to_ascii_lowercase() as char));
            return Ok(Cow::Owned(output));
        }
        return Ok(Cow::Borrowed(text));
    }

    let contexts = final_sigma_contexts_from_chars(text)?;
    let mut sigma_index = 0;
    let mut output: Option<String> = None;
    let mut copied_until = 0;

    for (byte_index, character) in text.char_indices() {
        let codepoint = character as u32;
        let final_sigma = if character == '\u{03A3}' {
            let final_sigma = contexts[sigma_index].final_sigma;
            sigma_index += 1;
            final_sigma
        } else {
            false
        };
        let changed = final_sigma || !scalar_mapping_is_identity(codepoint);
        if output.is_none() && !changed {
            continue;
        }

        if output.is_none() {
            let mut string = String::new();
            string
                .try_reserve(text.len())
                .map_err(|_| EmbeddingError::AllocationFailed)?;
            string.push_str(&text[..byte_index]);
            output = Some(string);
        }
        let Some(value) = output.as_mut() else {
            return Err(EmbeddingError::AllocationFailed);
        };
        append_lowercase(value, codepoint, final_sigma)?;
        copied_until = byte_index + character.len_utf8();
    }

    if let Some(mut string) = output {
        string
            .try_reserve(text.len() - copied_until)
            .map_err(|_| EmbeddingError::AllocationFailed)?;
        string.push_str(&text[copied_until..]);
        Ok(Cow::Owned(string))
    } else {
        Ok(Cow::Borrowed(text))
    }
}

/// Lowercase Python code points, including isolated surrogate code points.
pub(super) fn lowercase_codepoints_python_312(
    codepoints: &[u32],
) -> Result<Vec<u32>, EmbeddingError> {
    if !codepoints.contains(&0x03A3) {
        let mut lowered = Vec::new();
        lowered
            .try_reserve(codepoints.len())
            .map_err(|_| EmbeddingError::AllocationFailed)?;
        for &codepoint in codepoints {
            let mut allocation_failed = false;
            for_each_lowercase_scalar(codepoint, |value| {
                if lowered.try_reserve(1).is_err() {
                    allocation_failed = true;
                } else {
                    lowered.push(value);
                }
            });
            if allocation_failed {
                return Err(EmbeddingError::AllocationFailed);
            }
        }
        return Ok(lowered);
    }

    let mut contexts = Vec::new();
    let mut preceding_cased = false;
    for (index, &codepoint) in codepoints.iter().enumerate() {
        if codepoint == 0x03A3 {
            contexts
                .try_reserve(1)
                .map_err(|_| EmbeddingError::AllocationFailed)?;
            contexts.push(SigmaContext {
                codepoint_index: index,
                preceded_by_cased: preceding_cased,
                final_sigma: false,
            });
        }
        if !is_case_ignorable(codepoint) {
            preceding_cased = is_cased(codepoint);
        }
    }

    let mut following_cased = false;
    let mut context_index = contexts.len();
    for (index, &codepoint) in codepoints.iter().enumerate().rev() {
        if codepoint == 0x03A3 {
            context_index -= 1;
            let context = &mut contexts[context_index];
            debug_assert_eq!(context.codepoint_index, index);
            context.final_sigma = context.preceded_by_cased && !following_cased;
        }
        if !is_case_ignorable(codepoint) {
            following_cased = is_cased(codepoint);
        }
    }

    let mut lowered = Vec::new();
    lowered
        .try_reserve(codepoints.len())
        .map_err(|_| EmbeddingError::AllocationFailed)?;
    let mut sigma_index = 0;
    for &codepoint in codepoints {
        if codepoint == 0x03A3 {
            if contexts[sigma_index].final_sigma {
                lowered
                    .try_reserve(1)
                    .map_err(|_| EmbeddingError::AllocationFailed)?;
                lowered.push(0x03C2);
            } else {
                let mut allocation_failed = false;
                for_each_lowercase_scalar(codepoint, |value| {
                    if lowered.try_reserve(1).is_err() {
                        allocation_failed = true;
                    } else {
                        lowered.push(value);
                    }
                });
                if allocation_failed {
                    return Err(EmbeddingError::AllocationFailed);
                }
            }
            sigma_index += 1;
        } else {
            let mut allocation_failed = false;
            for_each_lowercase_scalar(codepoint, |value| {
                if lowered.try_reserve(1).is_err() {
                    allocation_failed = true;
                } else {
                    lowered.push(value);
                }
            });
            if allocation_failed {
                return Err(EmbeddingError::AllocationFailed);
            }
        }
    }
    Ok(lowered)
}

#[cfg(test)]
mod tests {
    use super::{
        for_each_lowercase_scalar, is_case_ignorable, is_cased, lowercase_codepoints_python_312,
        lowercase_python_312,
    };
    use md5::{Digest, Md5};

    #[test]
    fn ucd15_scalar_lowercase_mapping_fingerprint_matches_cpython312() {
        let mut digest = Md5::new();
        for codepoint in 0_u32..=0x10_FFFF {
            digest.update(codepoint.to_be_bytes());
            for_each_lowercase_scalar(codepoint, |lowered| {
                digest.update(lowered.to_be_bytes());
            });
            digest.update(0xFFFF_FFFF_u32.to_be_bytes());
        }
        let actual = digest
            .finalize()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect::<String>();
        assert_eq!(actual, "1cecd18b2af1cfb94f4f753fcab94563");
    }

    #[test]
    fn final_sigma_uses_pinned_cased_and_case_ignorable_properties() {
        let examples = [
            ("AΣ", "aς"),
            ("AΣA", "aσa"),
            ("AΣ\u{0301}", "aς\u{0301}"),
            ("AΣ\u{0897}A", "aς\u{0897}a"),
            ("AΣ\u{1C89}", "aς\u{1C89}"),
            ("ΟΣ", "ος"),
            ("ΟΣΑ", "οσα"),
        ];
        for (input, expected) in examples {
            assert_eq!(lowercase_python_312(input).unwrap(), expected, "{input:?}");
        }
        assert!(!is_case_ignorable(0x0897));
        assert!(!is_cased(0x1C89));
    }

    #[test]
    fn isolated_surrogates_survive_and_break_sigma_context() {
        let actual = lowercase_codepoints_python_312(&[0x41, 0x03A3, 0xD800, 0x41]).unwrap();
        assert_eq!(actual, [0x61, 0x03C2, 0xD800, 0x61]);
    }
}
