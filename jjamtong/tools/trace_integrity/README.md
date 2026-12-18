# Trace integrity comparison

`jjamtong.tools.trace_integrity` compares exactly two operator-selected, newline-delimited
`logging-otlp` ResourceSpans captures.  It is a read-only local comparison; it
does not ingest, repair, authenticate provenance, or prove upstream capture
completeness. `MATCHED_INPUTS` means only that the valid, nonempty supplied
inputs matched under their explicit shared scope.

Each small descriptor must contain exactly `tenant`, `sourceId`, `snapshot`
(`runId`, lowercase SHA-256 `indexSha256`), distinct `generation`, `window`
(`from`, `to`), and nonempty safe `authority`. `window.from` and `window.to`
are bounded absolute RFC3339 timestamps with an explicit timezone and must form
a nonempty interval (`from < to`). They are normalized to UTC before the shared
scope is compared, so equivalent offset representations compare equally.
Uppercase hexadecimal hashes are unsupported by this v1 contract. `authority`
is an operator declaration, not authentication. Tenant, source, snapshot, and
window must be identical; unknown or malformed provenance is never successful.

```sh
python3 -m jjamtong.tools.trace_integrity \
  --original original.jsonl --candidate reacquired.jsonl \
  --original-descriptor original-descriptor.json \
  --candidate-descriptor candidate-descriptor.json \
  --output comparison-report.json
```

The optional `--trace-id` creates a `trace-integrity-v2` report for one exact
lowercase, nonzero 32-hexadecimal Trace ID:

```sh
python3 -m jjamtong.tools.trace_integrity \
  --original original.jsonl --candidate reacquired.jsonl \
  --original-descriptor original-descriptor.json \
  --candidate-descriptor candidate-descriptor.json \
  --trace-id 0123456789abcdef0123456789abcdef \
  --output trace-comparison-report.json
```

v2 contains `selection` exactly as `{ "kind": "TRACE_ID", "traceId": "..." }`
and `selectedSpanCounts` for the unique `(traceId, spanId)` keys on each side.
Its `differences` and difference counts cover only that selected Trace; changes
to another Trace do not make the selected comparison mismatch. The complete
two captures are still read, hashed, parsed, and charged to the same budgets
before selection. Therefore malformed, duplicate, unavailable, or over-budget
unrelated data remains non-successful, and a selected Trace absent from either
side is `PARTIAL_INPUTS`, never an empty successful match. Omitting
`--trace-id` preserves the v1 report shape and whole-capture behavior.

`--output` is exclusive and never overwritten. Nonzero exit means any result
other than `MATCHED_INPUTS`. Reports contain only allowlisted provenance,
hashes, counters, safe trace/span IDs, and at most 20 samples; they do not
reflect paths, bodies, attributes, malformed text, or exception data.

Both capture and descriptor paths are checked as bounded regular files without
following symlinks before opening. Empty captures, zero-span envelopes,
duplicate JSON object keys, incomplete reads, and invalid or non-finite budgets
are non-successful and never produce `MATCHED_INPUTS`.
