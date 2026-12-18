-- Additive local v1 schema.  This is not a migration for existing evidence data.
CREATE SCHEMA IF NOT EXISTS jjamtong_trace_v1;
CREATE TABLE IF NOT EXISTS jjamtong_trace_v1.source_cursor (
    tenant_id text NOT NULL,
    source_id text NOT NULL,
    run_id text NOT NULL,
    index_sha256 text NOT NULL,
    device_id text NOT NULL,
    inode_id text NOT NULL,
    byte_offset bigint NOT NULL CHECK (byte_offset >= 0),
    observed_size bigint NOT NULL CHECK (observed_size >= 0),
    recovery_reasons jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, source_id, run_id, index_sha256)
);
CREATE TABLE IF NOT EXISTS jjamtong_trace_v1.ingest_batch (
    batch_id bigserial PRIMARY KEY,
    tenant_id text NOT NULL,
    source_id text NOT NULL,
    run_id text NOT NULL,
    index_sha256 text NOT NULL,
    processed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    bytes_read bigint NOT NULL CHECK (bytes_read >= 0),
    complete_lines integer NOT NULL CHECK (complete_lines >= 0),
    accepted integer NOT NULL CHECK (accepted >= 0),
    rejected integer NOT NULL CHECK (rejected >= 0),
    replayed integer NOT NULL CHECK (replayed >= 0),
    conflicts integer NOT NULL CHECK (conflicts >= 0),
    reasons jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS jjamtong_trace_v1.outcome (
    batch_id bigint NOT NULL REFERENCES jjamtong_trace_v1.ingest_batch,
    ordinal integer NOT NULL,
    trace_id text,
    span_id text,
    outcome text NOT NULL,
    reason text,
    PRIMARY KEY (batch_id, ordinal)
);
CREATE TABLE IF NOT EXISTS jjamtong_trace_v1.observation (
    tenant_id text NOT NULL,
    source_id text NOT NULL,
    run_id text NOT NULL,
    index_sha256 text NOT NULL,
    trace_id text NOT NULL,
    span_id text NOT NULL,
    fingerprint text NOT NULL,
    parent_span_id text,
    links jsonb NOT NULL,
    class_name text,
    method_name text,
    span_kind text,
    http_method text,
    http_route text,
    symbol_candidates jsonb NOT NULL,
    symbol_status text NOT NULL,
    start_time_unix_nano text,
    end_time_unix_nano text,
    error boolean NOT NULL,
    batch_id bigint NOT NULL REFERENCES jjamtong_trace_v1.ingest_batch,
    PRIMARY KEY (tenant_id, source_id, run_id, index_sha256, trace_id, span_id)
);
CREATE TABLE IF NOT EXISTS jjamtong_trace_v1.trace_state (
    tenant_id text NOT NULL,
    source_id text NOT NULL,
    run_id text NOT NULL,
    index_sha256 text NOT NULL,
    trace_id text NOT NULL,
    partial_reasons jsonb NOT NULL,
    conflicting_span_ids jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, source_id, run_id, index_sha256, trace_id)
);
CREATE INDEX IF NOT EXISTS observation_trace_lookup ON jjamtong_trace_v1.observation
    (tenant_id, run_id, index_sha256, trace_id, span_id);

-- Earlier local v1 databases keyed observations and conflict state globally.
-- Preserve those records under the source that originally wrote their batch,
-- then make future identity and conflict checks source-local.  This is
-- deliberately additive/idempotent so existing local viewer data remains
-- readable after a restart.
ALTER TABLE jjamtong_trace_v1.observation ADD COLUMN IF NOT EXISTS source_id text;
ALTER TABLE jjamtong_trace_v1.observation ADD COLUMN IF NOT EXISTS span_kind text;
ALTER TABLE jjamtong_trace_v1.observation ADD COLUMN IF NOT EXISTS http_method text;
ALTER TABLE jjamtong_trace_v1.observation ADD COLUMN IF NOT EXISTS http_route text;
UPDATE jjamtong_trace_v1.observation o
SET source_id = b.source_id
FROM jjamtong_trace_v1.ingest_batch b
WHERE o.batch_id = b.batch_id AND o.source_id IS NULL;
ALTER TABLE jjamtong_trace_v1.observation ALTER COLUMN source_id SET NOT NULL;
ALTER TABLE jjamtong_trace_v1.observation DROP CONSTRAINT IF EXISTS observation_pkey;
ALTER TABLE jjamtong_trace_v1.observation ADD PRIMARY KEY
    (tenant_id, source_id, run_id, index_sha256, trace_id, span_id);

ALTER TABLE jjamtong_trace_v1.trace_state ADD COLUMN IF NOT EXISTS source_id text;
UPDATE jjamtong_trace_v1.trace_state s
SET source_id = source.source_id
FROM (
    SELECT DISTINCT ON (tenant_id, run_id, index_sha256, trace_id)
           tenant_id, run_id, index_sha256, trace_id, source_id
    FROM (
        SELECT s.tenant_id, s.run_id, s.index_sha256, s.trace_id, b.source_id
        FROM jjamtong_trace_v1.trace_state s
        JOIN jjamtong_trace_v1.outcome outcome
          ON outcome.trace_id = s.trace_id AND outcome.outcome = 'CONFLICT'
        JOIN jjamtong_trace_v1.ingest_batch b ON b.batch_id = outcome.batch_id
        WHERE b.tenant_id = s.tenant_id AND b.run_id = s.run_id AND b.index_sha256 = s.index_sha256
        UNION
        SELECT s.tenant_id, s.run_id, s.index_sha256, s.trace_id, o.source_id
        FROM jjamtong_trace_v1.trace_state s
        JOIN jjamtong_trace_v1.observation o
          USING (tenant_id, run_id, index_sha256, trace_id)
        WHERE NOT EXISTS (
            SELECT 1 FROM jjamtong_trace_v1.outcome outcome
            JOIN jjamtong_trace_v1.ingest_batch b ON b.batch_id = outcome.batch_id
            WHERE outcome.trace_id = s.trace_id AND outcome.outcome = 'CONFLICT'
              AND b.tenant_id = s.tenant_id AND b.run_id = s.run_id AND b.index_sha256 = s.index_sha256
        )
    ) candidates
    ORDER BY tenant_id, run_id, index_sha256, trace_id, source_id
) source
WHERE s.tenant_id = source.tenant_id AND s.run_id = source.run_id
  AND s.index_sha256 = source.index_sha256 AND s.trace_id = source.trace_id
  AND s.source_id IS NULL;
ALTER TABLE jjamtong_trace_v1.trace_state DROP CONSTRAINT IF EXISTS trace_state_pkey;
INSERT INTO jjamtong_trace_v1.trace_state
    (tenant_id, source_id, run_id, index_sha256, trace_id, partial_reasons, conflicting_span_ids, updated_at)
SELECT s.tenant_id, o.source_id, s.run_id, s.index_sha256, s.trace_id,
       s.partial_reasons, s.conflicting_span_ids, s.updated_at
FROM jjamtong_trace_v1.trace_state s
JOIN (
    SELECT s.tenant_id, s.run_id, s.index_sha256, s.trace_id, b.source_id
    FROM jjamtong_trace_v1.trace_state s
    JOIN jjamtong_trace_v1.outcome outcome
      ON outcome.trace_id = s.trace_id AND outcome.outcome = 'CONFLICT'
    JOIN jjamtong_trace_v1.ingest_batch b ON b.batch_id = outcome.batch_id
    WHERE b.tenant_id = s.tenant_id AND b.run_id = s.run_id AND b.index_sha256 = s.index_sha256
    UNION
    SELECT s.tenant_id, s.run_id, s.index_sha256, s.trace_id, o.source_id
    FROM jjamtong_trace_v1.trace_state s
    JOIN jjamtong_trace_v1.observation o
      USING (tenant_id, run_id, index_sha256, trace_id)
    WHERE NOT EXISTS (
        SELECT 1 FROM jjamtong_trace_v1.outcome outcome
        JOIN jjamtong_trace_v1.ingest_batch b ON b.batch_id = outcome.batch_id
        WHERE outcome.trace_id = s.trace_id AND outcome.outcome = 'CONFLICT'
          AND b.tenant_id = s.tenant_id AND b.run_id = s.run_id AND b.index_sha256 = s.index_sha256
    )
) o USING (tenant_id, run_id, index_sha256, trace_id)
WHERE o.source_id <> s.source_id
  AND NOT EXISTS (
      SELECT 1
      FROM jjamtong_trace_v1.trace_state existing
      WHERE existing.tenant_id = s.tenant_id
        AND existing.source_id = o.source_id
        AND existing.run_id = s.run_id
        AND existing.index_sha256 = s.index_sha256
        AND existing.trace_id = s.trace_id
  );
ALTER TABLE jjamtong_trace_v1.trace_state ALTER COLUMN source_id SET NOT NULL;
ALTER TABLE jjamtong_trace_v1.trace_state ADD PRIMARY KEY
    (tenant_id, source_id, run_id, index_sha256, trace_id);
CREATE INDEX IF NOT EXISTS observation_source_trace_lookup ON jjamtong_trace_v1.observation
    (tenant_id, source_id, run_id, index_sha256, trace_id, span_id);
CREATE INDEX IF NOT EXISTS observation_route_lookup ON jjamtong_trace_v1.observation
    (tenant_id, source_id, run_id, index_sha256, http_method, http_route, trace_id)
    WHERE span_kind = 'SERVER' AND http_method IS NOT NULL AND http_route IS NOT NULL;
