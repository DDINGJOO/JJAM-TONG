# Local trace ingest v1

This bounded local adapter incrementally reads complete `logging-otlp`
`ResourceSpans` lines from a synthetic file and stores allowlisted method and
direct HTTP route observations in the existing local PostgreSQL evidence
database.  It is not an
OTLP receiver, collector, SDK/exporter selection, or a claim of all-span
coverage.

## Staged plan and tests

1. Verify the caller-selected immutable analysis with
   `PostgresEvidenceStore.load(SnapshotRef(...))`; no latest-analysis fallback
   exists.
2. Read only appended, newline-terminated input.  Leave an incomplete final
   line at the durable cursor so a later append (or restart) can read it.  A
   cursor records rotation/truncation recovery, never raw log bytes.
3. In one PostgreSQL transaction write accepted/rejected/replay metadata,
   allowlisted observations, conflict markers, and the new cursor.  A failure
   before commit leaves all of them unmodified.
4. Query an exact selected analysis and trace, returning source freshness,
   budgets and reasons alongside observed context and method-resolution state.

HTTP route evidence is stored only when a span declares `kind: 2` (or the
exact `SERVER`/`SPAN_KIND_SERVER` enum), `http.request.method` (or legacy
`http.method` when the modern key is absent), and `http.route`. Method and
route values are bounded and validated; routes containing a query, fragment,
control character, or full URL are not retained. The adapter never derives a
route from span names, URL/path attributes, queries, or bodies. Route lookup
uses `query_traces_for_route(tenant, source_id, ref, http_method, http_route,
limit=50, offset=0)` and returns `{traces, hasMore, offset, limit, source,
reasons, selection: {httpMethod, httpRoute}, basis: "HTTP_ROUTE_OBSERVED"}`.
`trace_matches_route(...)` applies the same exact source/build/ref scope.
Trace detail includes nullable `spanKind`, `httpMethod`, and `httpRoute` for
each stored span; existing rows remain null rather than being inferred or
backfilled.

`test_ingest.py` uses only synthetic lines.  It checks parser parity with the
existing supported reader, append/restart, incomplete input, duplicate and
conflicting replay, build/config mismatch, missing analysis, line/span caps,
rotation/truncation, query states, and rollback before commit.  PostgreSQL
tests run only when `JJAMTONG_EVIDENCE_DSN` is explicitly supplied.

## Use

The database is the existing local `jjamtong/platform/evidence` PostgreSQL 17.11
instance and existing Psycopg dependency.  Initialize this schema separately:

```sh
.local/storage-lab/venv/bin/python -m jjamtong.collectors.trace_ingest init
.local/storage-lab/venv/bin/python -m jjamtong.collectors.trace_ingest ingest \
  --tenant local-team --source-id synthetic-log --log synthetic.log \
  --run-id analysis-A --index-sha256 "$INDEX_SHA256" \
  --telemetry-config "$TELEMETRY_CONFIG_SHA256"
```

The command requires `JJAMTONG_EVIDENCE_DSN`; it never prints it.  It stores no
raw messages, baggage, TraceState, request/SQL/exception payloads, arguments,
or return values.  Analyzer configuration is retained only in the selected
analysis and is never substituted for the separate expected telemetry config.

## Receiver boundary

The existing logging file is the implemented v1 input because its ResourceSpans
format already has a tested local allowlist.  A native OTLP receiver could avoid
file rotation and polling but would introduce server/protocol/operational
choices; an SDK/exporter path would couple application startup to this tool.
Neither is selected or implemented here.

This adapter selects an already published `jjamtong.method-index.v1` analysis
through the existing evidence-store contract. It does not import legacy
artifact-index files or convert `jjamtong.service-source.v1` source-explorer
snapshots. Later consumer work can use `TraceIngest.query_trace` with this exact
supported index contract.

Source freshness is evaluated as of the last ingest, whose timestamp is
returned; it does not attest that an application or collector is currently
running. Persisted recovery or consumed-input gaps keep the source `PARTIAL`
across quiet polls. An unfinished final line or an unread byte-budget boundary
can clear after its remaining input is processed. Object-recreation tests do
not restart PostgreSQL or prove database restart resilience.
