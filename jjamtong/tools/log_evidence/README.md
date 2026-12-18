# OTLP Log Evidence (local bounded adapter)

`jjamtong.tools.log_evidence` normalizes one OTLP/HTTP JSON `ExportLogsServiceRequest`
(`resourceLogs -> scopeLogs -> logRecords`) into body-free application-log
metadata. It is distinct from span output produced by `logging-otlp`.

The adapter retains only source-or-observed timestamp, severity number, valid
trace/span context, and the existing JJAM-TONG build resource keys plus
`service.name`. It deliberately discards body, record attributes, exception,
request, SQL, personal, secret, free-form `severityText`, scope payloads, and
unknown extension values. Absence is preserved: an untraced log can be
normalized; a valid trace without a span is `trace_only`; a span without a
valid trace is `span_unresolved` and cannot link to a trace. Equal normalized
records remain separate list entries; this adapter makes neither durable IDs
nor content-hash deduplication.

```sh
python3 -m jjamtong.tools.log_evidence ./logs-export.json
python3 -m jjamtong.tools.log_evidence ./logs-export.json --tenant tenant-a --source source-a
python3 -m jjamtong.tools.log_evidence ./logs-export.json --tenant tenant-a --source source-a \
  --selection ./explicit-selection.json
```

The file boundary reads at most 1 MiB plus one byte before UTF-8 decoding; records
are capped at 1,000 by default. A cap or malformed known shape returns an
`ERROR` or `PARTIAL` status with generic reasons and no discarded raw record.
`normalize_export(object)` is an already-materialized-object helper: its byte
limit is necessarily measured after compact JSON serialization. `read_export`
and the CLI are the bounded file-input boundary.

`collection_scope={"tenant": ..., "source": ...}` is optional provenance
assigned by the caller of normalization, outside the untrusted OTLP resource
data. It is retained on normalized records only when supplied; no default or
fabricated identifiers are used. `correlate(records, selection)` is a consumer
helper, not an authorization layer. It requires exact tenant/source provenance,
an exact `buildIdentity`, and telemetry-config SHA-256; unscoped or foreign
records remain unresolved. An optional trace filter selects matching `valid`
and `trace_only` context, while an explicit span filter requires that exact
valid span. Service name, time, and trace ID alone never substitute for the
collection provenance, build, configuration, or requested span. It does not
infer method execution, causes, tenant authority, or latest source.

When `--selection` is supplied, the CLI reads a separate caller-provided JSON
object capped at 16 KiB and returns `{normalization, correlation}`. The
normalization result is preserved independently from the correlation result:
an invalid, oversized, unscoped, mismatched, or otherwise unresolved selector
returns `correlation.status: "UNRESOLVED"` with a generic reason instead of
printing selector contents. Duplicate JSON keys and non-finite JSON values are
invalid selector input. A valid selector has the same `tenant`, `source`,
`buildIdentity`, and `telemetryConfigSha256` fields consumed by `correlate`,
plus optional `traceId` and `spanId`; it must be paired with explicitly supplied
`--tenant` and `--source` to obtain a match. The CLI never obtains collection
scope from OTLP fields, and service name, timestamp, or trace ID cannot replace
the required scope, build, or configuration.

This local file/object adapter has no OTLP receiver, backend, database, cursor,
or real-time UI. Its input references are the official
[OTLP JSON encoding](https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding)
and [Logs Data Model](https://opentelemetry.io/docs/specs/otel/logs/data-model/).
The research snapshot also checked the upstream
[OTLP 1.11.1 logs schema](https://github.com/open-telemetry/opentelemetry-proto/blob/v1.11.1/opentelemetry/proto/logs/v1/logs.proto).
