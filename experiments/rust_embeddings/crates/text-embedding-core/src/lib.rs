use std::borrow::Cow;

use embedding_core::{EmbeddingAccumulator, EmbeddingError, EmbeddingEvent, normalize_vector};

mod unicode_compat;

use unicode_compat::{lowercase_codepoints_python_312, lowercase_python_312};

const CONCEPT_CLUSTERS: [&[&str]; 8] = [
    &[
        "auth",
        "authenticate",
        "authentication",
        "login",
        "credential",
        "credentials",
        "jwt",
        "token",
        "oauth",
        "password",
        "secret",
        "identity",
    ],
    &[
        "billing",
        "payment",
        "pay",
        "card",
        "credit",
        "invoice",
        "transaction",
        "charge",
        "stripe",
    ],
    &[
        "db", "database", "sql", "sqlite", "postgres", "query", "table", "cursor", "schema",
        "persist", "store",
    ],
    &[
        "error",
        "exception",
        "fail",
        "failure",
        "bug",
        "crash",
        "traceback",
        "repair",
        "fix",
    ],
    &[
        "async",
        "await",
        "concurrent",
        "parallel",
        "coroutine",
        "future",
        "task",
        "thread",
        "spawn",
    ],
    &[
        "test",
        "pytest",
        "assert",
        "verify",
        "validation",
        "validate",
        "qa",
        "regression",
        "tdd",
    ],
    &[
        "http", "request", "response", "client", "endpoint", "api", "rest", "webhook", "fetch",
    ],
    &[
        "file",
        "path",
        "directory",
        "folder",
        "read",
        "write",
        "disk",
        "fs",
    ],
];

const CONCEPT_ANCHORS: [&[u8]; 8] = [
    b"concept_cluster_0",
    b"concept_cluster_1",
    b"concept_cluster_2",
    b"concept_cluster_3",
    b"concept_cluster_4",
    b"concept_cluster_5",
    b"concept_cluster_6",
    b"concept_cluster_7",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum TokenKind {
    Raw,
    Stem,
    Anchor,
}

#[derive(Debug, Clone, PartialEq)]
pub struct BucketTrace {
    pub token: String,
    pub digest: [u8; 16],
    pub bucket: usize,
    pub positive: bool,
    pub weight: f64,
    pub contribution: f64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct EmbeddingTrace {
    pub transformed_codepoints: Vec<u32>,
    pub raw_tokens: Vec<String>,
    pub weighted_tokens: Vec<(String, f64)>,
    pub bucket_events: Vec<BucketTrace>,
    pub unnormalized: Vec<f64>,
    pub norm: f64,
    pub embedding: Vec<f64>,
}

struct TraceTokens {
    transformed_codepoints: Vec<u32>,
    raw_tokens: Vec<String>,
    weighted_tokens: Vec<(String, f64)>,
    bucket_events: Vec<BucketTrace>,
}

impl TraceTokens {
    fn new(transformed_codepoints: Vec<u32>) -> Self {
        Self {
            transformed_codepoints,
            raw_tokens: Vec::new(),
            weighted_tokens: Vec::new(),
            bucket_events: Vec::new(),
        }
    }

    fn record(&mut self, token: &[u8], weight: f64, kind: TokenKind, event: EmbeddingEvent) {
        let token = token
            .iter()
            .map(|byte| char::from(*byte))
            .collect::<String>();
        if kind == TokenKind::Raw {
            self.raw_tokens.push(token.clone());
        }
        self.weighted_tokens.push((token.clone(), weight));
        self.bucket_events.push(BucketTrace {
            token,
            digest: event.digest,
            bucket: event.bucket,
            positive: event.positive,
            weight: event.weight,
            contribution: event.contribution,
        });
    }

    fn finish(self, unnormalized: Vec<f64>, embedding: Vec<f64>, norm: f64) -> EmbeddingTrace {
        EmbeddingTrace {
            transformed_codepoints: self.transformed_codepoints,
            raw_tokens: self.raw_tokens,
            weighted_tokens: self.weighted_tokens,
            bucket_events: self.bucket_events,
            unnormalized,
            norm,
            embedding,
        }
    }
}

struct RunOutput {
    embedding: Vec<f64>,
    trace: Option<EmbeddingTrace>,
}

fn is_ascii_alphanumeric(byte: u8) -> bool {
    byte.is_ascii_lowercase() || byte.is_ascii_uppercase() || byte.is_ascii_digit()
}

fn is_ascii_lower_or_digit(codepoint: u32) -> bool {
    (u32::from(b'a')..=u32::from(b'z')).contains(&codepoint)
        || (u32::from(b'0')..=u32::from(b'9')).contains(&codepoint)
}

fn is_ascii_upper(codepoint: u32) -> bool {
    (u32::from(b'A')..=u32::from(b'Z')).contains(&codepoint)
}

fn split_camel(text: &str) -> Result<Cow<'_, str>, EmbeddingError> {
    let mut output: Option<String> = None;
    let mut copied_until = 0;
    let mut previous = None;

    for (index, character) in text.char_indices() {
        if let Some(previous) = previous {
            if is_ascii_lower_or_digit(previous as u32) && is_ascii_upper(character as u32) {
                if output.is_none() {
                    let mut string = String::new();
                    string
                        .try_reserve(text.len())
                        .map_err(|_| EmbeddingError::AllocationFailed)?;
                    output = Some(string);
                }
                let Some(string) = output.as_mut() else {
                    return Err(EmbeddingError::AllocationFailed);
                };
                string.push_str(&text[copied_until..index]);
                string
                    .try_reserve(1)
                    .map_err(|_| EmbeddingError::AllocationFailed)?;
                string.push(' ');
                copied_until = index;
            }
        }
        previous = Some(character);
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

fn split_camel_codepoints(codepoints: &[u32]) -> Result<Vec<u32>, EmbeddingError> {
    let mut output = Vec::new();
    output
        .try_reserve(codepoints.len())
        .map_err(|_| EmbeddingError::AllocationFailed)?;
    let mut previous = None;
    for &codepoint in codepoints {
        if previous
            .is_some_and(|previous| is_ascii_lower_or_digit(previous) && is_ascii_upper(codepoint))
        {
            output
                .try_reserve(1)
                .map_err(|_| EmbeddingError::AllocationFailed)?;
            output.push(u32::from(b' '));
        }
        output
            .try_reserve(1)
            .map_err(|_| EmbeddingError::AllocationFailed)?;
        output.push(codepoint);
        previous = Some(codepoint);
    }
    Ok(output)
}

fn emit_expanded(
    token: &[u8],
    cluster_presence: &mut [bool; 8],
    visitor: &mut impl FnMut(&[u8], f64, TokenKind) -> Result<(), EmbeddingError>,
) -> Result<(), EmbeddingError> {
    let weight = 1.0 + (token.len() as f64 / 10.0);
    visitor(token, weight, TokenKind::Raw)?;

    if token.len() >= 5 {
        let mut stem = [0_u8; 9];
        stem[..5].copy_from_slice(b"stem:");
        stem[5..].copy_from_slice(&token[..4]);
        visitor(&stem, 0.5, TokenKind::Stem)?;
    }

    for (index, cluster) in CONCEPT_CLUSTERS.iter().enumerate() {
        if !cluster_presence[index] && cluster.iter().any(|anchor| token == anchor.as_bytes()) {
            cluster_presence[index] = true;
        }
    }
    Ok(())
}

fn walk_expanded(
    text: &str,
    mut visitor: impl FnMut(&[u8], f64, TokenKind) -> Result<(), EmbeddingError>,
) -> Result<usize, EmbeddingError> {
    let mut cluster_presence = [false; 8];
    let mut token_start = None;
    let mut count = 0;

    for (index, byte) in text.bytes().enumerate() {
        if is_ascii_alphanumeric(byte) {
            token_start.get_or_insert(index);
        } else if let Some(start) = token_start.take() {
            let token = &text.as_bytes()[start..index];
            emit_expanded(token, &mut cluster_presence, &mut visitor)?;
            count += 1 + usize::from(token.len() >= 5);
        }
    }
    if let Some(start) = token_start {
        let token = &text.as_bytes()[start..];
        emit_expanded(token, &mut cluster_presence, &mut visitor)?;
        count += 1 + usize::from(token.len() >= 5);
    }

    for (index, present) in cluster_presence.into_iter().enumerate() {
        if present {
            visitor(CONCEPT_ANCHORS[index], 2.2, TokenKind::Anchor)?;
            count += 1;
        }
    }
    Ok(count)
}

fn emit_codepoint_token(
    token: &[u32],
    bytes: &mut Vec<u8>,
    cluster_presence: &mut [bool; 8],
    visitor: &mut impl FnMut(&[u8], f64, TokenKind) -> Result<(), EmbeddingError>,
) -> Result<usize, EmbeddingError> {
    bytes.clear();
    bytes
        .try_reserve(token.len())
        .map_err(|_| EmbeddingError::AllocationFailed)?;
    bytes.extend(token.iter().map(|codepoint| *codepoint as u8));
    emit_expanded(bytes, cluster_presence, visitor)?;
    Ok(1 + usize::from(token.len() >= 5))
}

fn walk_expanded_codepoints(
    codepoints: &[u32],
    mut visitor: impl FnMut(&[u8], f64, TokenKind) -> Result<(), EmbeddingError>,
) -> Result<usize, EmbeddingError> {
    let mut cluster_presence = [false; 8];
    let mut token_start = None;
    let mut token_bytes = Vec::new();
    let mut count = 0;

    for (index, &codepoint) in codepoints.iter().enumerate() {
        if codepoint <= u32::from(u8::MAX) && is_ascii_alphanumeric(codepoint as u8) {
            token_start.get_or_insert(index);
        } else if let Some(start) = token_start.take() {
            count += emit_codepoint_token(
                &codepoints[start..index],
                &mut token_bytes,
                &mut cluster_presence,
                &mut visitor,
            )?;
        }
    }
    if let Some(start) = token_start {
        count += emit_codepoint_token(
            &codepoints[start..],
            &mut token_bytes,
            &mut cluster_presence,
            &mut visitor,
        )?;
    }

    for (index, present) in cluster_presence.into_iter().enumerate() {
        if present {
            visitor(CONCEPT_ANCHORS[index], 2.2, TokenKind::Anchor)?;
            count += 1;
        }
    }
    Ok(count)
}

fn finish_run(accumulator: EmbeddingAccumulator, trace_tokens: Option<TraceTokens>) -> RunOutput {
    match trace_tokens {
        Some(trace_tokens) => {
            let unnormalized = accumulator.into_unnormalized();
            let mut embedding = unnormalized.clone();
            let norm = normalize_vector(&mut embedding);
            let trace = trace_tokens.finish(unnormalized, embedding.clone(), norm);
            RunOutput {
                embedding,
                trace: Some(trace),
            }
        }
        None => RunOutput {
            embedding: accumulator.finish(),
            trace: None,
        },
    }
}

fn run_text(text: &str, dimensions: isize, want_trace: bool) -> Result<RunOutput, EmbeddingError> {
    let mut accumulator = EmbeddingAccumulator::new(dimensions)?;
    let split = split_camel(text)?;
    let lowered = lowercase_python_312(&split)?;
    let transformed_codepoints = want_trace.then(|| lowered.chars().map(u32::from).collect());
    let mut trace_tokens = transformed_codepoints.map(TraceTokens::new);

    walk_expanded(&lowered, |token, weight, kind| {
        let event = accumulator.push(token, weight)?;
        if let Some(trace) = trace_tokens.as_mut() {
            trace.record(token, weight, kind, event);
        }
        Ok(())
    })?;

    Ok(finish_run(accumulator, trace_tokens))
}

fn run_codepoints(
    codepoints: &[u32],
    dimensions: isize,
    want_trace: bool,
) -> Result<RunOutput, EmbeddingError> {
    let mut accumulator = EmbeddingAccumulator::new(dimensions)?;
    let split = split_camel_codepoints(codepoints)?;
    let lowered = lowercase_codepoints_python_312(&split)?;
    let mut trace_tokens = want_trace.then(|| TraceTokens::new(lowered.clone()));

    walk_expanded_codepoints(&lowered, |token, weight, kind| {
        let event = accumulator.push(token, weight)?;
        if let Some(trace) = trace_tokens.as_mut() {
            trace.record(token, weight, kind, event);
        }
        Ok(())
    })?;

    Ok(finish_run(accumulator, trace_tokens))
}

pub fn embed_text(text: &str, dimensions: isize) -> Result<Vec<f64>, EmbeddingError> {
    Ok(run_text(text, dimensions, false)?.embedding)
}

pub fn embed_texts(texts: &[&str], dimensions: isize) -> Result<Vec<Vec<f64>>, EmbeddingError> {
    let mut embeddings = Vec::new();
    embeddings
        .try_reserve_exact(texts.len())
        .map_err(|_| EmbeddingError::AllocationFailed)?;
    for text in texts {
        embeddings.push(embed_text(text, dimensions)?);
    }
    Ok(embeddings)
}

pub fn embed_codepoints(codepoints: &[u32], dimensions: isize) -> Result<Vec<f64>, EmbeddingError> {
    Ok(run_codepoints(codepoints, dimensions, false)?.embedding)
}

pub fn trace_text(text: &str, dimensions: isize) -> Result<EmbeddingTrace, EmbeddingError> {
    run_text(text, dimensions, true)?
        .trace
        .ok_or(EmbeddingError::AllocationFailed)
}

pub fn trace_codepoints(
    codepoints: &[u32],
    dimensions: isize,
) -> Result<EmbeddingTrace, EmbeddingError> {
    run_codepoints(codepoints, dimensions, true)?
        .trace
        .ok_or(EmbeddingError::AllocationFailed)
}

pub fn expanded_token_count(text: &str) -> Result<usize, EmbeddingError> {
    let split = split_camel(text)?;
    let lowered = lowercase_python_312(&split)?;
    walk_expanded(&lowered, |_, _, _| Ok(()))
}

pub fn expanded_codepoint_token_count(codepoints: &[u32]) -> Result<usize, EmbeddingError> {
    let split = split_camel_codepoints(codepoints)?;
    let lowered = lowercase_codepoints_python_312(&split)?;
    walk_expanded_codepoints(&lowered, |_, _, _| Ok(()))
}

#[cfg(test)]
mod tests {
    use super::{
        CONCEPT_CLUSTERS, embed_codepoints, embed_text, embed_texts, expanded_token_count,
        trace_codepoints, trace_text,
    };
    use embedding_core::EmbeddingError;
    use std::collections::HashSet;

    #[test]
    fn camel_split_and_token_expansion_keep_reference_order() {
        let trace = trace_text("myFtpServer loginToken", 64).unwrap();
        assert_eq!(trace.raw_tokens, ["my", "ftp", "server", "login", "token"]);
        let tokens = trace
            .weighted_tokens
            .iter()
            .map(|(token, _)| token.as_str())
            .collect::<Vec<_>>();
        assert_eq!(
            tokens,
            [
                "my",
                "ftp",
                "server",
                "stem:serv",
                "login",
                "stem:logi",
                "token",
                "stem:toke",
                "concept_cluster_0",
            ]
        );
        assert_eq!(expanded_token_count("myFtpServer loginToken").unwrap(), 9);
    }

    #[test]
    fn all_eight_anchor_clusters_are_emitted_after_tokens_in_cluster_order() {
        let text = CONCEPT_CLUSTERS
            .iter()
            .map(|cluster| cluster[0])
            .collect::<Vec<_>>()
            .join(" ");
        let trace = trace_text(&text, 64).unwrap();
        let tail = trace
            .weighted_tokens
            .iter()
            .rev()
            .take(8)
            .map(|(token, _)| token.as_str())
            .collect::<Vec<_>>();
        assert_eq!(
            tail.into_iter().rev().collect::<Vec<_>>(),
            (0..8)
                .map(|index| format!("concept_cluster_{index}"))
                .collect::<Vec<_>>()
        );
    }

    #[test]
    fn exact_collisions_accumulate_in_order_and_dimensions_are_compatible() {
        let trace = trace_text("a a", 1).unwrap();
        assert_eq!(
            trace.unnormalized[0],
            trace.bucket_events[0].contribution * 2.0
        );
        assert_eq!(trace.embedding, [1.0]);
        assert_eq!(embed_text("", 0).unwrap(), Vec::<f64>::new());
        assert_eq!(embed_text("", -1).unwrap(), Vec::<f64>::new());
        assert_eq!(
            embed_text("x", 0),
            Err(EmbeddingError::ZeroDimensionsWithTokens)
        );
        assert_eq!(
            embed_text("x", -1),
            Err(EmbeddingError::NegativeDimensionsWithTokens)
        );
        assert_eq!(embed_texts(&[], 64).unwrap(), Vec::<Vec<f64>>::new());
    }

    #[test]
    fn surrogate_codepoints_are_preserved_and_do_not_join_ascii_tokens() {
        let trace = trace_codepoints(&[0x61, 0xD800, 0x41, 0x75, 0x74, 0x68], 64).unwrap();
        assert_eq!(
            trace.transformed_codepoints,
            [0x61, 0xD800, 0x61, 0x75, 0x74, 0x68]
        );
        assert_eq!(trace.raw_tokens, ["a", "auth"]);
        assert_eq!(embed_codepoints(&[0xD800], 64).unwrap(), vec![0.0; 64]);
    }

    #[test]
    fn randomized_ascii_and_unicode_have_stable_digest_buckets() {
        let mut state = 0x2C0B_u64;
        let alphabet = [
            'a', 'Z', '0', '_', '-', 'İ', 'ß', 'Σ', 'ς', '\u{0897}', '\u{1C89}', '\u{0301}',
            '\u{200D}', 'é', '東', 'Ж', 'क',
        ];
        let mut seen = HashSet::new();
        for _ in 0..96 {
            let length = (next_random(&mut state) % 48) as usize;
            let mut text = String::new();
            for _ in 0..length {
                text.push(alphabet[(next_random(&mut state) as usize) % alphabet.len()]);
            }
            let first = trace_text(&text, 32).unwrap();
            let second = trace_text(&text, 32).unwrap();
            assert_eq!(first, second, "{text:?}");
            seen.insert(first.bucket_events.len());
        }
        assert!(seen.len() > 1);
    }

    fn next_random(state: &mut u64) -> u64 {
        *state = state.wrapping_mul(6364136223846793005).wrapping_add(1);
        *state
    }
}
