# LLM Usage Ledger

[Русская инструкция](README.ru.md) · Python 3.10+ · standard library · MIT

Estimate token spend from saved OpenAI-compatible Chat Completions responses. Find duplicate exports, split cached input from regular input and locate rows with missing rates. Run locally from a checkout, even on a machine without network access.

## Try it on synthetic data

```sh
python3 ledger.py --prices examples/prices.json examples/usage.jsonl
```

Three lines represent **two requests**. The second line repeats the first response ID and usage. The ledger counts it once.

| Model | Regular input | Cached input | Output | USD |
| --- | ---: | ---: | ---: | ---: |
| demo-chat | 600 | 400 | 100 | 0.0022 |
| demo-mini | 2,000 | unknown, flat rate | 500 | 0.0004 |
| Total | | | | **0.0026** |

The first model uses `(600 × 2 + 400 × 0.50 + 100 × 8) / 1,000,000`. The 400 cached tokens are already part of the 1,000 prompt tokens. Counting them again would overstate cost.

Try an incomplete export via standard input. This command deliberately exits with **1**.

```sh
python3 ledger.py --prices examples/prices.json < examples/partial.jsonl
```

Only one request can be priced. The report includes this excerpt.

```json
{
  "complete": false,
  "sample_lines": {"missing_cache_detail": [1], "unknown_model": [3]},
  "subtotal_usd": "0.0004",
  "total_usd": null
}
```

## Bring your own records

1. Save a UTF-8 JSON object per line. Use the final response or a single final usage chunk per request. Do not feed raw server-sent events. The ledger reads only billing fields, so discard prompts, choices, headers and credentials before saving.
2. Create `local/rates.json` with the exact model IDs found in the responses. Use one rate period and one provider per run. Split logs if a rate or account changes.
3. Run `python3 ledger.py --prices local/rates.json local/usage.jsonl > local/report.json`. Check the exit code **and** coverage before using the result.

A minimal record with explicit zero cache hits looks like this.

```json
{"id":"a","model":"demo-chat","usage":{"prompt_tokens":25,"completion_tokens":6,"prompt_tokens_details":{"cached_tokens":0}}}
```

The rate file maps trusted model IDs to decimal strings in **USD per million tokens**. All included rates are fictional. Use rates applicable to your own account and export period.

```json
{
  "demo-chat": {"input":"2", "cached_input":"0.50", "output":"8"},
  "demo-mini": {"input":"0.10", "output":"0.40"}
}
```

- Omit `cached_input` only for a flat input rate. A missing cache count makes a request unpriced when the cache rate differs and the prompt is nonempty.
- Rates accept up to 12 integer and 18 fractional digits, without signs or exponents. Extra fields and duplicate JSON keys are rejected. Rate IDs start with an ASCII letter or digit and can contain letters, digits, periods, underscores, slashes, colons, @, + and hyphens, up to 200 characters.
- Usage counts must be integers from 0 through 10¹⁵. If present, `total_tokens` must equal input plus output. Cached tokens cannot exceed the prompt count.

## Reading the report

| Exit | Meaning | Action |
| --- | --- | --- |
| 0 | Complete estimate for this export under the supplied rates | Review duplicate and missing ID counts |
| 1 | Partial or empty input | Inspect `sample_lines`, fix the underlying data and rerun |
| 2 | Arguments, file access or price schema error | Check the paths and rate file |

- `counts` contains nonblank rows and observed diagnostics. `sample_lines` shows the first ten physical line numbers per diagnostic, starting at one. A row can trigger multiple diagnostics.
- `models` and `totals` include valid token counts even when prices are missing. Unknown model names share `[unpriced]`. Compare `priced_requests` with `requests`. Money fields are decimal strings for priced requests only. Always treat `subtotal_usd` as partial if `total_usd` is null.
- `input_usd` covers uncached tokens and input with unknown cache detail at a flat rate. `cached_input_usd` covers known cached tokens. `prompt_tokens_without_cache_detail` measures how much input lacks that breakdown.
- The first valid record wins per ID. Later matches on model and usage are duplicates. A different model, count or cache breakdown is a conflict and makes the total unavailable. Missing or null IDs count independently and increment `without_id`. Repeated requests with distinct IDs remain billable in this estimate.

## Boundaries and privacy

Only configured model labels and numeric diagnostics appear in the report. The program never prints unknown model names, response IDs or prompt bodies. Keep raw logs and rates private. The ignored `local/` directory is a convenience, not access control.

The reader streams input, retaining digests and usage per unique ID. Memory grows with distinct IDs. The price file and each input line are capped at 4 MiB including line endings. Oversized rows are skipped and flagged.

This is a flat token-rate estimate. It cannot recover missing requests, provider rounding, tiered rates, per-tool fees, separately priced audio, cache writes, taxes or negotiated adjustments. Reconcile the final amount with the provider's statement.

## Development

```sh
python3 -B -m unittest discover -s tests -v
```

From Python, use `ledger.prices(raw_bytes)` and `ledger.summarize(binary_stream, rates)`. The tests run offline against synthetic fixtures. Contributions with new billing cases should include a small anonymized fixture and a hand-calculated expected result.
