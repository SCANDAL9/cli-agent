use std::error::Error;
use std::fs;
use std::path::Path;
use std::time::Instant;

use cpu_time::ProcessTime;
use embedding_core::embed_expanded;

type WeightedTokens = Vec<(String, f64)>;

fn required_arg<T>(args: &[String], index: usize, name: &str) -> Result<T, Box<dyn Error>>
where
    T: std::str::FromStr,
    T::Err: Error + 'static,
{
    let argument = args.get(index).ok_or_else(|| {
        std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            format!("missing {name} argument"),
        )
    })?;
    argument
        .parse::<T>()
        .map_err(|error| Box::new(error) as Box<dyn Error>)
}

fn read_workload(path: &Path) -> Result<Vec<WeightedTokens>, Box<dyn Error>> {
    let source = fs::read_to_string(path)?;
    let mut lines = source.lines();
    let document_count: usize = lines.next().ok_or("missing document count")?.parse()?;
    let mut documents = Vec::new();
    documents.try_reserve_exact(document_count)?;

    for document_index in 0..document_count {
        let token_count: usize = lines
            .next()
            .ok_or_else(|| format!("missing token count for document {document_index}"))?
            .parse()?;
        let mut tokens = Vec::new();
        tokens.try_reserve_exact(token_count)?;
        for token_index in 0..token_count {
            let record = lines.next().ok_or_else(|| {
                format!("missing token {token_index} in document {document_index}")
            })?;
            let (token, weight) = record
                .rsplit_once('\t')
                .ok_or_else(|| format!("invalid token record {record:?}"))?;
            tokens.push((token.to_owned(), weight.parse()?));
        }
        documents.push(tokens);
    }

    if lines.next().is_some() {
        return Err("unexpected records after declared document count".into());
    }
    Ok(documents)
}

fn embed_pass(documents: &[WeightedTokens], dimensions: isize) -> Result<u64, Box<dyn Error>> {
    let mut checksum = 0xcbf2_9ce4_8422_2325_u64;
    for tokens in documents {
        let vector = embed_expanded(tokens, dimensions)?;
        for value in vector {
            checksum = checksum.rotate_left(1) ^ value.to_bits();
        }
    }
    Ok(checksum)
}

fn peak_rss_bytes() -> Option<u64> {
    let status = fs::read_to_string("/proc/self/status").ok()?;
    let high_water_kib = status
        .lines()
        .find_map(|line| line.strip_prefix("VmHWM:"))?
        .split_whitespace()
        .next()?
        .parse::<u64>()
        .ok()?;
    Some(high_water_kib * 1024)
}

fn main() -> Result<(), Box<dyn Error>> {
    let args: Vec<String> = std::env::args().collect();
    let input_path = args
        .get(1)
        .ok_or("usage: native_bench INPUT DIMENSIONS WARMUPS REPETITIONS")?;
    let dimensions = required_arg::<isize>(&args, 2, "dimensions")?;
    let warmups = required_arg::<usize>(&args, 3, "warmups")?;
    let repetitions = required_arg::<usize>(&args, 4, "repetitions")?;
    if repetitions == 0 {
        return Err("repetitions must be positive".into());
    }

    let documents = read_workload(Path::new(input_path))?;
    let mut expected_checksum = None;
    for _ in 0..warmups {
        let checksum = embed_pass(&documents, dimensions)?;
        if expected_checksum.is_some_and(|expected| expected != checksum) {
            return Err("checksum changed across warmup passes".into());
        }
        expected_checksum = Some(checksum);
    }

    let mut samples = Vec::with_capacity(repetitions);
    for sample_index in 0..repetitions {
        let cpu_start = ProcessTime::try_now()?;
        let wall_start = Instant::now();
        let checksum = embed_pass(&documents, dimensions)?;
        let wall_ns = wall_start.elapsed().as_nanos();
        let cpu_ns = cpu_start.try_elapsed()?.as_nanos();
        if expected_checksum.is_some_and(|expected| expected != checksum) {
            return Err("checksum changed across measured passes".into());
        }
        expected_checksum = Some(checksum);
        samples.push((sample_index, wall_ns, cpu_ns, checksum));
    }

    println!(
        "META\tdocuments={}\tdimensions={}\tchecksum={:016x}\tpeak_rss_bytes={}",
        documents.len(),
        dimensions,
        expected_checksum.unwrap_or(0),
        peak_rss_bytes().map_or_else(|| "unavailable".to_owned(), |bytes| bytes.to_string())
    );
    for (sample_index, wall_ns, cpu_ns, checksum) in samples {
        println!("SAMPLE\t{sample_index}\t{wall_ns}\t{cpu_ns}\t{checksum:016x}");
    }
    Ok(())
}
