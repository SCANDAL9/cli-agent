# Phase 2C — Full-text Rust embedding prototype B

## Outcome

Prototype B is implemented in an isolated Rust core and separate PyO3 extension. The test matrix proves exact vectors, JSON serialization, persisted rows, and full search results for the tested CPython 3.12.15/UCD15 workload. **Unrestricted equivalence is not claimed**: a custom object with `__index__` is normalized to `isize` by PyO3, while the Python reference retains that object for `%`; the concrete case is recorded below and in `results.json`.

The Phase 2C benchmark files are isolated under `experiments/rust_embeddings/`; production search, root packaging, root dependencies, storage schema, and persisted data were not modified.

## Reproducibility

- Phase 0 source corpus: **44 files / 814 chunks**; SHA-256 `f67585e0f39ac34fcd7d7e991360b497bdc3f2f1769a18e23b5998c69954f1cc`.
- Runtime: `3.12.15 (main, Oct 14 2026, 01:05:27) [Clang 23.1.3 ]`; Unicode database `15.0.0`; OS `Linux-6.18.57-x86_64-with-glibc2.44`.
- CPU: `13th Gen Intel(R) Core(TM) i3-1305U`; logical CPUs: 6.
- Rust: `rustc 1.99.1 (58cf8f9c3 2026-10-13) (built from a source tarball)`; Cargo.lock SHA-256 `354d2354d30af4b4c1368b6002039e33a6cb75cf90efc4b6d171a11ebaa81768`.
- Base seed: `0x2c202611`. Actual randomized interleaving orders, raw samples, warmup counts, and per-case seeds are stored in [results.json](results.json).
- Pipeline: 15 measured paired blocks and 2 randomized warmup blocks per scenario; memory/profile runs were separate.
- Historical Phase 0, Phase 1B, and Phase 2B artifact hashes are preserved in `metadata.phase0_phase1b_phase2b_historical_file_sha256`.

## Compatibility evidence

- Phase 1B golden vectors: exact f64 bit patterns and canonical JSON match.
- Per-stage tests: transformed code points, raw tokens, weighted token order, MD5 digest/bucket/sign/contribution, unnormalized vector, L2 norm bits, and final embedding bits match for tested Unicode/camel/snake/anchor/collision/empty/surrogate cases.
- Seeded differential tests: 128 CPython-reference strings, dimensions 1/32/64/128, exact f64 bits.
- Indexing/search: all six Python/PyO3 providers persisted identical rows for the 814 chunks; full search result bundles matched and the shared database remained unchanged during search.
- Rust unit test fingerprints scalar lowercase mapping across `U+0000..U+10FFFF`; Final_Sigma uses generated CPython 3.12.15/UCD15 tables.

### Known incompatibility: duck-typed dimensions

`IndexDimension().__index__() -> 1` with text `token` raises `TypeError: unsupported operand type(s) for %: 'int' and 'IndexDimension'` in Python, but the current binding converts it to an integer and returns an embedding. This input is not declared unsupported by the reference code, so the prototype is **not fully equivalent**. Standard integer, bool, float-invalid, zero, negative, and overflow cases are separately checked; no contract is silently narrowed here.

## Pipeline timings

Wall and process CPU values below are medians/p95 across uninstrumented paired samples. MAD, IQR, raw per-sample times, input count, throughput, and paired deltas are available in JSON. Native-core timers exclude process startup, input decoding, IPC, and checksum; Python/PyO3 timers include Python calls and result conversion.

### `largest_real_chunk_1/batch_1` — 1 inputs, batch size 1

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 20.897 | 24.610 | 20.535 | 2.042 | 6.615 | 47.9 |
| `prototype_a_single` | 20.754 | 28.177 | 20.565 | 3.725 | 7.853 | 48.2 |
| `prototype_b_batch` | 9.553 | 11.794 | 9.389 | 0.769 | 1.713 | 104.7 |
| `prototype_b_single` | 9.434 | 12.648 | 9.349 | 1.671 | 2.705 | 106.0 |
| `python_hash_cache` | 20.118 | 22.789 | 19.095 | 2.348 | 4.244 | 49.7 |
| `python_original` | 34.252 | 49.750 | 34.024 | 3.423 | 9.374 | 29.2 |
| `rust_core_b_batch` | 7.905 | 10.910 | 7.202 | 1.552 | 2.634 | 126.5 |
| `rust_core_b_single` | 9.295 | 12.351 | 8.924 | 0.990 | 2.652 | 107.6 |

### `real_corpus_814/batch_1` — 814 inputs, batch size 1

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 317.905 | 448.717 | 305.979 | 33.890 | 85.868 | 2,560.5 |
| `prototype_a_single` | 369.062 | 401.628 | 331.376 | 32.566 | 84.972 | 2,205.6 |
| `prototype_b_batch` | 103.241 | 139.622 | 98.814 | 10.262 | 27.548 | 7,884.5 |
| `prototype_b_single` | 99.842 | 135.365 | 97.751 | 6.253 | 33.729 | 8,152.9 |
| `python_hash_cache` | 436.774 | 541.302 | 414.673 | 52.829 | 89.738 | 1,863.7 |
| `python_original` | 656.835 | 750.210 | 636.868 | 72.307 | 130.196 | 1,239.3 |
| `rust_core_b_batch` | 116.617 | 161.487 | 108.860 | 8.931 | 24.738 | 6,980.1 |
| `rust_core_b_single` | 110.619 | 139.397 | 108.390 | 15.555 | 30.205 | 7,358.6 |

### `real_corpus_814/batch_16` — 814 inputs, batch size 16

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 384.416 | 433.848 | 368.204 | 32.693 | 59.535 | 2,117.5 |
| `prototype_a_single` | 327.280 | 397.519 | 317.981 | 44.807 | 84.273 | 2,487.2 |
| `prototype_b_batch` | 98.526 | 137.508 | 97.027 | 2.821 | 21.745 | 8,261.8 |
| `prototype_b_single` | 97.367 | 132.675 | 96.274 | 3.133 | 19.365 | 8,360.1 |
| `python_hash_cache` | 400.962 | 504.744 | 387.346 | 29.482 | 64.973 | 2,030.1 |
| `python_original` | 638.480 | 744.398 | 609.773 | 62.337 | 108.856 | 1,274.9 |
| `rust_core_b_batch` | 121.619 | 132.549 | 109.135 | 8.239 | 29.949 | 6,693.0 |
| `rust_core_b_single` | 121.964 | 136.694 | 115.271 | 3.934 | 21.628 | 6,674.1 |

### `real_corpus_814/batch_32` — 814 inputs, batch size 32

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 389.569 | 449.076 | 366.357 | 59.507 | 134.230 | 2,089.5 |
| `prototype_a_single` | 308.272 | 402.108 | 296.607 | 34.699 | 83.139 | 2,640.5 |
| `prototype_b_batch` | 98.455 | 147.322 | 97.602 | 6.510 | 29.847 | 8,267.7 |
| `prototype_b_single` | 113.921 | 132.261 | 103.371 | 16.853 | 25.519 | 7,145.3 |
| `python_hash_cache` | 454.913 | 525.990 | 433.921 | 48.729 | 98.465 | 1,789.4 |
| `python_original` | 632.379 | 748.036 | 620.386 | 54.243 | 99.238 | 1,287.2 |
| `rust_core_b_batch` | 110.824 | 127.061 | 106.664 | 8.685 | 16.763 | 7,345.0 |
| `rust_core_b_single` | 94.710 | 134.116 | 94.004 | 6.326 | 25.567 | 8,594.6 |

### `real_corpus_814/batch_64` — 814 inputs, batch size 64

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 305.380 | 443.556 | 302.515 | 18.885 | 68.849 | 2,665.5 |
| `prototype_a_single` | 291.908 | 411.320 | 281.589 | 25.046 | 90.464 | 2,788.5 |
| `prototype_b_batch` | 99.787 | 133.419 | 97.009 | 5.369 | 15.428 | 8,157.4 |
| `prototype_b_single` | 98.983 | 136.863 | 98.154 | 6.309 | 28.487 | 8,223.6 |
| `python_hash_cache` | 393.122 | 515.610 | 383.663 | 24.257 | 59.812 | 2,070.6 |
| `python_original` | 602.544 | 721.001 | 598.030 | 30.318 | 93.889 | 1,350.9 |
| `rust_core_b_batch` | 99.667 | 143.265 | 98.105 | 7.896 | 22.806 | 8,167.2 |
| `rust_core_b_single` | 99.786 | 126.591 | 95.753 | 9.187 | 26.986 | 8,157.5 |

### `real_corpus_814/batch_8` — 814 inputs, batch size 8

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 294.671 | 405.120 | 290.867 | 14.097 | 93.568 | 2,762.4 |
| `prototype_a_single` | 320.445 | 385.677 | 313.087 | 40.382 | 79.812 | 2,540.2 |
| `prototype_b_batch` | 100.210 | 129.139 | 98.491 | 6.164 | 22.909 | 8,122.9 |
| `prototype_b_single` | 98.572 | 135.375 | 97.762 | 2.994 | 12.289 | 8,257.9 |
| `python_hash_cache` | 401.824 | 512.177 | 391.483 | 24.478 | 96.025 | 2,025.8 |
| `python_original` | 650.644 | 799.950 | 634.083 | 61.810 | 115.523 | 1,251.1 |
| `rust_core_b_batch` | 97.396 | 126.276 | 95.277 | 7.142 | 30.723 | 8,357.7 |
| `rust_core_b_single` | 92.309 | 140.050 | 91.481 | 1.967 | 21.442 | 8,818.2 |

### `real_corpus_814/batch_814` — 814 inputs, batch size 814

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 301.047 | 435.665 | 295.157 | 15.889 | 53.879 | 2,703.9 |
| `prototype_a_single` | 277.589 | 414.941 | 275.517 | 18.809 | 111.737 | 2,932.4 |
| `prototype_b_batch` | 102.003 | 137.865 | 96.192 | 9.671 | 22.353 | 7,980.2 |
| `prototype_b_single` | 97.228 | 143.720 | 96.443 | 5.200 | 24.542 | 8,372.1 |
| `python_hash_cache` | 388.002 | 509.699 | 383.896 | 16.790 | 26.587 | 2,097.9 |
| `python_original` | 623.708 | 771.375 | 611.982 | 49.013 | 127.704 | 1,305.1 |
| `rust_core_b_batch` | 105.310 | 147.873 | 95.074 | 11.877 | 28.519 | 7,729.6 |
| `rust_core_b_single` | 101.358 | 117.496 | 95.013 | 9.341 | 18.189 | 8,030.9 |

### `small_queries_4/batch_1` — 4 inputs, batch size 1

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 0.126 | 1.002 | 0.122 | 0.011 | 0.021 | 31,671.4 |
| `prototype_a_single` | 0.127 | 0.332 | 0.122 | 0.008 | 0.019 | 31,434.9 |
| `prototype_b_batch` | 0.052 | 0.160 | 0.047 | 0.007 | 0.011 | 77,367.9 |
| `prototype_b_single` | 0.046 | 0.066 | 0.044 | 0.008 | 0.014 | 86,495.8 |
| `python_hash_cache` | 0.274 | 0.439 | 0.271 | 0.043 | 0.070 | 14,608.5 |
| `python_original` | 0.245 | 0.295 | 0.241 | 0.024 | 0.050 | 16,298.9 |
| `rust_core_b_batch` | 0.029 | 0.033 | 0.026 | 0.002 | 0.003 | 138,542.5 |
| `rust_core_b_single` | 0.028 | 0.085 | 0.026 | 0.002 | 0.003 | 143,528.7 |

### `small_queries_4/batch_4` — 4 inputs, batch size 4

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 0.128 | 0.183 | 0.125 | 0.018 | 0.034 | 31,266.4 |
| `prototype_a_single` | 0.126 | 0.173 | 0.117 | 0.019 | 0.033 | 31,803.1 |
| `prototype_b_batch` | 0.047 | 0.082 | 0.044 | 0.003 | 0.008 | 84,546.9 |
| `prototype_b_single` | 0.045 | 0.067 | 0.042 | 0.008 | 0.012 | 89,415.4 |
| `python_hash_cache` | 0.282 | 0.389 | 0.269 | 0.031 | 0.063 | 14,187.9 |
| `python_original` | 0.251 | 0.287 | 0.247 | 0.019 | 0.039 | 15,953.1 |
| `rust_core_b_batch` | 0.029 | 0.037 | 0.027 | 0.002 | 0.005 | 139,889.5 |
| `rust_core_b_single` | 0.029 | 0.041 | 0.027 | 0.002 | 0.004 | 136,444.3 |

### `synthetic_distinct_2048_tokens_1/batch_1` — 1 inputs, batch size 1

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 6.608 | 10.660 | 6.526 | 0.698 | 1.388 | 151.3 |
| `prototype_a_single` | 6.183 | 13.194 | 6.099 | 1.055 | 2.409 | 161.7 |
| `prototype_b_batch` | 1.748 | 4.666 | 1.736 | 0.061 | 0.110 | 572.1 |
| `prototype_b_single` | 1.751 | 2.713 | 1.723 | 0.132 | 0.644 | 571.1 |
| `python_hash_cache` | 10.008 | 17.117 | 9.913 | 1.400 | 3.027 | 99.9 |
| `python_original` | 13.019 | 16.917 | 12.879 | 2.096 | 4.508 | 76.8 |
| `rust_core_b_batch` | 1.687 | 4.825 | 1.674 | 0.057 | 0.109 | 592.9 |
| `rust_core_b_single` | 1.698 | 2.514 | 1.680 | 0.106 | 0.383 | 588.8 |

### `synthetic_repeated_2048_tokens_1/batch_1` — 1 inputs, batch size 1

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) | Inputs/s |
|---|---:|---:|---:|---:|---:|---:|
| `prototype_a_batch` | 6.576 | 10.702 | 6.498 | 0.583 | 1.461 | 152.1 |
| `prototype_a_single` | 6.667 | 10.830 | 5.914 | 0.694 | 0.986 | 150.0 |
| `prototype_b_batch` | 1.755 | 2.414 | 1.732 | 0.090 | 0.334 | 569.9 |
| `prototype_b_single` | 1.781 | 4.475 | 1.763 | 0.164 | 0.216 | 561.6 |
| `python_hash_cache` | 5.262 | 12.802 | 5.217 | 0.762 | 1.531 | 190.0 |
| `python_original` | 14.879 | 21.379 | 14.589 | 3.534 | 7.473 | 67.2 |
| `rust_core_b_batch` | 1.767 | 2.491 | 1.727 | 0.118 | 0.592 | 565.9 |
| `rust_core_b_single` | 1.806 | 3.979 | 1.785 | 0.107 | 0.571 | 553.8 |

### Full-corpus paired comparison

This compares the full 814-input batch scenario against `python_original`; the ratios are measured medians, not projected gains.

| Variant | Baseline / candidate wall ratio median | Paired wall delta median (ms) | Paired wall delta p95 (ms) |
|---|---:|---:|---:|
| `prototype_a_batch` | 2.072x | -330.609 | -191.288 |
| `prototype_a_single` | 2.217x | -327.270 | -212.770 |
| `prototype_b_batch` | 6.103x | -517.174 | -455.389 |
| `prototype_b_single` | 6.090x | -530.457 | -442.283 |
| `python_hash_cache` | 1.656x | -235.637 | -37.067 |
| `rust_core_b_batch` | 5.799x | -517.175 | -452.461 |
| `rust_core_b_single` | 6.506x | -526.804 | -432.507 |

## Expansion-only measurements

### `largest_real_chunk_1` — 1 inputs / 8944 expanded weighted tokens

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|---:|
| `python_expand_tokens` | 14.627 | 20.071 | 14.050 | 1.265 | 3.243 |
| `rust_core_expand_only` | 5.021 | 7.918 | 4.914 | 0.603 | 1.120 |

### `real_corpus_814` — 814 inputs / 181306 expanded weighted tokens

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|---:|
| `python_expand_tokens` | 236.504 | 260.578 | 229.019 | 12.245 | 21.146 |
| `rust_core_expand_only` | 37.748 | 44.073 | 36.739 | 1.228 | 2.012 |

### `small_queries_4` — 4 inputs / 25 expanded weighted tokens

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|---:|
| `python_expand_tokens` | 0.068 | 0.090 | 0.064 | 0.006 | 0.011 |
| `rust_core_expand_only` | 0.006 | 0.007 | 0.005 | 0.000 | 0.001 |

### `synthetic_distinct_2048_tokens_1` — 1 inputs / 4096 expanded weighted tokens

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|---:|
| `python_expand_tokens` | 5.731 | 6.723 | 5.647 | 0.268 | 0.929 |
| `rust_core_expand_only` | 0.295 | 0.355 | 0.292 | 0.021 | 0.041 |

### `synthetic_repeated_2048_tokens_1` — 1 inputs / 4097 expanded weighted tokens

| Variant | Wall median (ms) | Wall p95 (ms) | CPU median (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|---:|
| `python_expand_tokens` | 5.988 | 45.342 | 5.872 | 0.313 | 0.619 |
| `rust_core_expand_only` | 0.341 | 0.423 | 0.339 | 0.023 | 0.036 |

## Full indexing and search

Indexing starts from a fresh isolated SQLite database and includes file I/O, Tree-sitter chunking, JSON serialization, SQLite writes, and embedding calls. It is end-to-end, not a pure embedding measurement.

| Provider | Index wall median (ms) | Index wall p95 (ms) | CPU median (ms) |
|---|---:|---:|---:|
| `prototype_a_batch` | 2239.008 | 2585.534 | 1325.317 |
| `prototype_a_single` | 2202.984 | 2489.882 | 1262.391 |
| `prototype_b_batch` | 1861.147 | 2000.076 | 989.186 |
| `prototype_b_single` | 2020.556 | 2091.584 | 990.436 |
| `python_hash_cache` | 2314.416 | 2651.190 | 1359.607 |
| `python_original` | 2456.450 | 3040.282 | 1551.903 |

Persisted rows match exactly across providers: **True**. Search returns exact-equal bundles across providers: **True**. The shared search database was unchanged: **True**.

End-to-end search timings are in `measurements.full_index_and_search.full_search.benchmark`. The following isolated read-only phase timings are instrumented diagnostics and should not be added together or confused with end-to-end results.

## Search critical-path attribution (read-only audit)

The audit uses a temporary SQLite database opened with `mode=ro` for phase reads. It separately times query embedding, FTS5 SQL+fetch, dense row fetch, JSON decoding, cosine similarity, sort/RRF, top-result SQL fetch, and Python result-dict construction.

### Query: `authentication token` (814 rows scanned)

| Stage | Median (ms) | p95 (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|
| `cosine_similarity_all_chunks` | 25.178 | 35.600 | 1.332 | 2.399 |
| `json_decode_all_embeddings` | 36.310 | 60.942 | 0.962 | 1.930 |
| `query_embedding_python` | 0.114 | 0.125 | 0.006 | 0.010 |
| `query_sanitization` | 0.038 | 0.057 | 0.003 | 0.004 |
| `result_dict_construction` | 0.041 | 0.044 | 0.001 | 0.002 |
| `sqlite_dense_select_fetch` | 5.031 | 7.785 | 0.176 | 1.874 |
| `sqlite_detail_queries` | 0.185 | 0.309 | 0.013 | 0.023 |
| `sqlite_fts5_execute_fetch` | 0.830 | 1.795 | 0.026 | 0.056 |
| `vector_sort_and_rrf` | 0.561 | 0.825 | 0.026 | 0.052 |

### Query: `SQLite database query` (814 rows scanned)

| Stage | Median (ms) | p95 (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|
| `cosine_similarity_all_chunks` | 26.070 | 29.778 | 0.877 | 1.807 |
| `json_decode_all_embeddings` | 36.688 | 41.193 | 0.773 | 1.265 |
| `query_embedding_python` | 0.122 | 0.369 | 0.005 | 0.009 |
| `query_sanitization` | 0.040 | 0.058 | 0.001 | 0.002 |
| `result_dict_construction` | 0.040 | 0.047 | 0.002 | 0.004 |
| `sqlite_dense_select_fetch` | 5.123 | 8.054 | 0.193 | 0.456 |
| `sqlite_detail_queries` | 0.170 | 0.212 | 0.011 | 0.020 |
| `sqlite_fts5_execute_fetch` | 0.938 | 1.440 | 0.052 | 0.127 |
| `vector_sort_and_rrf` | 0.566 | 1.056 | 0.035 | 0.070 |

### Query: `async coroutine task` (814 rows scanned)

| Stage | Median (ms) | p95 (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|
| `cosine_similarity_all_chunks` | 26.350 | 28.443 | 1.031 | 1.894 |
| `json_decode_all_embeddings` | 37.461 | 39.815 | 0.778 | 1.523 |
| `query_embedding_python` | 0.113 | 0.175 | 0.005 | 0.010 |
| `query_sanitization` | 0.039 | 0.064 | 0.003 | 0.006 |
| `result_dict_construction` | 0.039 | 0.059 | 0.002 | 0.005 |
| `sqlite_dense_select_fetch` | 5.174 | 8.099 | 0.420 | 1.330 |
| `sqlite_detail_queries` | 0.194 | 0.331 | 0.020 | 0.037 |
| `sqlite_fts5_execute_fetch` | 1.259 | 2.346 | 0.068 | 0.111 |
| `vector_sort_and_rrf` | 0.553 | 0.737 | 0.030 | 0.047 |

### Query: `pytest assertion regression` (814 rows scanned)

| Stage | Median (ms) | p95 (ms) | MAD (ms) | IQR (ms) |
|---|---:|---:|---:|---:|
| `cosine_similarity_all_chunks` | 25.358 | 27.629 | 0.673 | 1.181 |
| `json_decode_all_embeddings` | 36.550 | 71.105 | 0.816 | 1.353 |
| `query_embedding_python` | 0.122 | 0.151 | 0.005 | 0.012 |
| `query_sanitization` | 0.040 | 0.063 | 0.002 | 0.003 |
| `result_dict_construction` | 0.040 | 0.056 | 0.001 | 0.003 |
| `sqlite_dense_select_fetch` | 4.980 | 7.266 | 0.261 | 0.413 |
| `sqlite_detail_queries` | 0.200 | 0.440 | 0.005 | 0.020 |
| `sqlite_fts5_execute_fetch` | 0.653 | 1.472 | 0.027 | 0.055 |
| `vector_sort_and_rrf` | 0.544 | 0.683 | 0.020 | 0.033 |

## Memory and allocations

RSS and tracemalloc runs are separate from timing runs. Python peak RSS is sampled by the parent after each fresh worker reports its post-import current RSS baseline; startup-inclusive ru_maxrss is retained separately and is not used as the operation delta. Rust-core RSS is the fresh native child's ru_maxrss. Python tracemalloc covers Python-traced allocations only; it cannot see Rust's allocator or total allocation events.

| Variant / kind / batch | RSS peak (MiB) | Increase over post-import baseline / native high-water (MiB) | Python tracemalloc peak (MiB) |
|---|---:|---:|---:|
| `python_original` / `rss` / 814 | 56.465 | 0.082 | — |
| `python_original` / `python_allocations` / 814 | — | — | 2.015 |
| `python_hash_cache` / `rss` / 814 | 56.352 | 0.070 | — |
| `python_hash_cache` / `python_allocations` / 814 | — | — | 2.015 |
| `prototype_a_single` / `rss` / 814 | 56.398 | 0.070 | — |
| `prototype_a_single` / `python_allocations` / 814 | — | — | 2.014 |
| `prototype_a_batch` / `rss` / 814 | 87.641 | 31.168 | — |
| `prototype_a_batch` / `python_allocations` / 814 | — | — | 23.564 |
| `prototype_b_single` / `rss` / 814 | 56.406 | 0.082 | — |
| `prototype_b_single` / `python_allocations` / 814 | — | — | 1.778 |
| `prototype_b_batch` / `rss` / 814 | 56.559 | 0.133 | — |
| `prototype_b_batch` / `python_allocations` / 814 | — | — | 1.784 |
| `rust_core_b_single` / `rss` / 814 | 57.668 | 57.668 | — |
| `rust_core_b_batch` / `rss` / 814 | 58.375 | 58.375 | — |
| `prototype_a_batch` / `rss` / 1 | 56.375 | 0.082 | — |
| `prototype_a_batch` / `rss` / 8 | 56.293 | 0.070 | — |
| `prototype_a_batch` / `rss` / 16 | 56.391 | 0.070 | — |
| `prototype_a_batch` / `rss` / 32 | 56.520 | 0.117 | — |
| `prototype_a_batch` / `rss` / 64 | 56.449 | 0.215 | — |
| `prototype_b_batch` / `rss` / 1 | 56.391 | 0.082 | — |
| `prototype_b_batch` / `python_allocations` / 1 | — | — | 1.782 |
| `prototype_b_batch` / `rss` / 8 | 56.211 | 0.086 | — |
| `prototype_b_batch` / `python_allocations` / 8 | — | — | 1.778 |
| `prototype_b_batch` / `rss` / 16 | 56.562 | 0.133 | — |
| `prototype_b_batch` / `python_allocations` / 16 | — | — | 1.778 |
| `prototype_b_batch` / `rss` / 32 | 56.402 | 0.082 | — |
| `prototype_b_batch` / `python_allocations` / 32 | — | — | 1.778 |
| `prototype_b_batch` / `rss` / 64 | 56.324 | 0.078 | — |
| `prototype_b_batch` / `python_allocations` / 64 | — | — | 1.779 |
| `rust_core_b_batch` / `rss` / 1 | 58.098 | 58.098 | — |
| `rust_core_b_batch` / `rss` / 8 | 58.082 | 58.082 | — |
| `rust_core_b_batch` / `rss` / 16 | 57.949 | 57.949 | — |
| `rust_core_b_batch` / `rss` / 32 | 57.844 | 57.844 | — |
| `rust_core_b_batch` / `rss` / 64 | 58.145 | 58.145 | — |

The table deliberately reports separate RSS and Python-allocation probes. The per-batch records also include Rust A/B/native-core runs for batch sizes 1, 8, 16, 32, 64, and the full corpus; raw bytes are preserved in `results.json`.
On the full batch, Python-traced peak was 23.56 MiB for A versus 1.78 MiB for B (13.2x less traced peak for B). Parent-sampled incremental RSS was 31.168 MiB for A and 0.133 MiB for B. Tracemalloc and RSS answer different questions: allocations can reuse already-resident Python allocator pages, so a small RSS delta does not negate a large traced-allocation difference.
The first timing run's ru_maxrss-only Python deltas were invalid because imports had already raised each worker's process high-water mark. Those original files are preserved under `probes/initial_ru_maxrss/`; only memory probes were rerun with post-import baselines and parent sampling. The final values are in results.json and are not mixed into timing runs.

## Interpretation and recommendation

For the full 814-chunk corpus, Prototype B via PyO3 in one batch measured 102.003 ms median versus 623.708 ms for Python original (6.11x ratio) and 301.047 ms for Prototype A batch (2.95x ratio). The pure Rust B core measured 105.310 ms, so the PyO3 batch/core ratio was 0.97x; inspect paired spread before treating that gap as meaningful. B single-to-batch ratio was 0.95x, so this run does not establish a batch-size throughput win. End-to-end indexing measured 1861.1 ms for B batch versus 2456.4 ms for Python original (1.32x ratio), showing that embedding acceleration is diluted by parsing, filesystem, and SQLite work. These are measured ratios for this host and corpus only, not guaranteed gains or causal decomposition.
Read paired deltas, p95, MAD, and IQR alongside each median. The microbatch sweep does not show a stable throughput crossover in this run; do not infer one from repeated/distinct synthetic text or a single microbatch median.
The read-only search audit found `json_decode_all_embeddings` as the largest median stage for its first query: 36.310 ms. In this run the JSON decoding and cosine stages are the largest CPU-side pieces, while query embedding, ranking, and result-dict construction are much smaller. Search bundles over persisted Python vectors were near one another across providers; changing the embedding implementation does not optimize the search work over already stored vectors.

Prototype B's implementation cost is materially higher than A: Unicode version pinning, scalar override data, a surrogate fallback, and a separate text-processing core were required for the complete pipeline. Because the custom `__index__` dimension case remains incompatible, the strict next step is to decide whether the public dimension contract is limited to built-in integers; no production integration is recommended until that contract is explicit and the benchmark evidence is reviewed.

## Limitations

- Rust-core timings use an already-running native process and exclude process startup, workload parsing, pipe transport, and checksum work; PyO3 timings include calls and Python result conversion.
- Python tracemalloc cannot observe native Rust allocations; process RSS is a high-water metric and includes interpreter/loader/runtime costs.
- The selected native core benchmark corpus contains valid UTF-8; isolated-surrogate behavior is covered by Python/PyO3 differential tests, not the native binary protocol.
- Indexing includes Tree-sitter parsing/chunking, filesystem reads, SQLite writes, JSON serialization, and embeddings; the full-index timing is end-to-end and does not attribute these sub-stages.
- Search phase timers are instrumented diagnostics and not additive to end-to-end performance runs; repeated SQL reads use warm OS/SQLite caches.
- No GIL release, event-loop offload, parallel execution, SIMD, or production integration was attempted in Phase 2C.
- Python RSS sampling polls /proc/<pid>/status every 2 ms; shorter peaks may be missed. It also reports resident-page growth, which can be small when Python allocators reuse pages already resident at the post-import baseline.

See [results.json](results.json) for raw measurements, environment snapshots, exact execution orders, hashes, and limitations. See [learning.md](learning.md) for the code walkthrough and runnable examples.
