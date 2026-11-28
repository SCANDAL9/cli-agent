use std::fs;
use std::io::{self, BufRead, BufReader, Write};
use std::time::Instant;

use cpu_time::ProcessTime;
use text_embedding_core::{embed_text, embed_texts, expanded_token_count};

fn take_u64(bytes: &[u8], cursor: &mut usize) -> Result<u64, String> {
    let end = cursor
        .checked_add(8)
        .ok_or_else(|| "input offset overflow".to_owned())?;
    let chunk = bytes
        .get(*cursor..end)
        .ok_or_else(|| "truncated length-prefixed workload".to_owned())?;
    let value = u64::from_le_bytes([
        chunk[0], chunk[1], chunk[2], chunk[3], chunk[4], chunk[5], chunk[6], chunk[7],
    ]);
    *cursor = end;
    Ok(value)
}

fn read_workload(path: &str) -> Result<Vec<String>, String> {
    let bytes = fs::read(path).map_err(|error| error.to_string())?;
    let mut cursor = 0;
    let count = usize::try_from(take_u64(&bytes, &mut cursor)?)
        .map_err(|_| "workload count exceeds addressable memory".to_owned())?;
    let mut texts = Vec::new();
    texts
        .try_reserve_exact(count)
        .map_err(|_| "unable to reserve workload text list".to_owned())?;

    for _ in 0..count {
        let length = usize::try_from(take_u64(&bytes, &mut cursor)?)
            .map_err(|_| "text length exceeds addressable memory".to_owned())?;
        let end = cursor
            .checked_add(length)
            .ok_or_else(|| "text offset overflow".to_owned())?;
        let text = bytes
            .get(cursor..end)
            .ok_or_else(|| "truncated UTF-8 text in workload".to_owned())?;
        texts.push(
            std::str::from_utf8(text)
                .map_err(|error| error.to_string())?
                .to_owned(),
        );
        cursor = end;
    }
    if cursor != bytes.len() {
        return Err("unexpected trailing bytes in workload".to_owned());
    }
    Ok(texts)
}

fn vector_checksum(vectors: &[Vec<f64>]) -> u64 {
    let mut checksum = 0xCBF2_9CE4_8422_2325_u64;
    for vector in vectors {
        for value in vector {
            checksum = checksum.rotate_left(1) ^ value.to_bits();
        }
    }
    checksum
}

fn run_sample(
    texts: &[String],
    dimensions: isize,
    mode: &str,
    batch_size: usize,
    repetitions: usize,
) -> Result<String, String> {
    if batch_size == 0 || repetitions == 0 {
        return Err("batch size and repetition count must be positive".to_owned());
    }
    let borrowed = texts.iter().map(String::as_str).collect::<Vec<_>>();
    let mut last_vectors = Vec::new();
    let mut expanded_total = 0_usize;
    let wall_start = Instant::now();
    let cpu_start = ProcessTime::now();

    for _ in 0..repetitions {
        last_vectors.clear();
        expanded_total = 0;
        match mode {
            "single" => {
                last_vectors
                    .try_reserve(texts.len())
                    .map_err(|_| "unable to reserve vector results".to_owned())?;
                for text in &borrowed {
                    last_vectors.push(embed_text(text, dimensions).map_err(|e| e.to_string())?);
                }
            }
            "batch" => {
                last_vectors
                    .try_reserve(texts.len())
                    .map_err(|_| "unable to reserve vector results".to_owned())?;
                for batch in borrowed.chunks(batch_size) {
                    last_vectors
                        .extend(embed_texts(batch, dimensions).map_err(|error| error.to_string())?);
                }
            }
            "expand" => {
                for text in &borrowed {
                    expanded_total +=
                        expanded_token_count(text).map_err(|error| error.to_string())?;
                }
            }
            _ => return Err(format!("unknown benchmark mode {mode:?}")),
        }
        std::hint::black_box(&last_vectors);
    }

    let process_cpu_ns = cpu_start.elapsed().as_nanos();
    let wall_ns = wall_start.elapsed().as_nanos();
    let checksum = if mode == "expand" {
        format!("{expanded_total:016x}")
    } else {
        format!("{:016x}", vector_checksum(&last_vectors))
    };
    Ok(format!(
        "{{\"wall_ns\":{wall_ns},\"process_cpu_ns\":{process_cpu_ns},\
         \"items\":{},\"repetitions\":{repetitions},\"checksum\":\"{checksum}\"}}",
        texts.len() * repetitions
    ))
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut arguments = std::env::args().skip(1);
    let workload_path = arguments
        .next()
        .ok_or("usage: phase2c_native <workload.bin> <dimensions>")?;
    let dimensions = arguments
        .next()
        .ok_or("usage: phase2c_native <workload.bin> <dimensions>")?
        .parse::<isize>()?;
    if arguments.next().is_some() {
        return Err("unexpected command-line argument".into());
    }
    let texts = read_workload(&workload_path).map_err(io::Error::other)?;
    let stdin = io::stdin();
    let mut input = BufReader::new(stdin.lock());
    let mut line = String::new();

    loop {
        line.clear();
        if input.read_line(&mut line)? == 0 {
            break;
        }
        let fields = line.split_whitespace().collect::<Vec<_>>();
        if fields.len() != 3 {
            println!("ERROR\tcommand must be: <mode> <batch_size> <repetitions>");
            continue;
        }
        let result = (|| {
            let batch_size = fields[1].parse::<usize>().map_err(|e| e.to_string())?;
            let repetitions = fields[2].parse::<usize>().map_err(|e| e.to_string())?;
            run_sample(&texts, dimensions, fields[0], batch_size, repetitions)
        })();
        match result {
            Ok(output) => writeln!(io::stdout().lock(), "{output}")?,
            Err(error) => writeln!(io::stdout().lock(), "ERROR\t{error}")?,
        }
        io::stdout().flush()?;
    }
    Ok(())
}
