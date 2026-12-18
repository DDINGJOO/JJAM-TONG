# Bounded local SBOM evidence importer

This standard-library-only tool imports a narrow JSON subset of **CycloneDX 1.6**
and **SPDX 2.3** into a local evidence record. It preserves document identity,
CycloneDX document revision (including whether `version: 1` was explicitly
supplied or is the schema default), producer/creation claims, component/package
claims, raw license claims, dependency relationship states, SPDX
`documentDescribes` relationships, and the exact input SHA-256/byte count.

The supported inputs follow [CycloneDX JSON 1.6](https://cyclonedx.org/docs/1.6/json/)
and [SPDX 2.3](https://spdx.github.io/spdx-spec/v2.3/).

It is not full-schema validation or inventory completion. Missing producer or
creation metadata, duplicate, ambiguous, dangling, opaque, and unsupported facts
remain explicit and make the import `PARTIAL`. CycloneDX `metadata.component`,
`services`, `compositions`, dependency `provides`, and nested component
hierarchies are retained under `source.unimplementedClaims` with field provenance
and a reason; they are not normalized and therefore remain `PARTIAL`. An omitted
dependency object is opaque, while an explicit empty `dependsOn` records only the
producer's direct empty dependency claim. Empty/whitespace and malformed
relationship endpoints are rejected before deduplication.
SPDX packages that reuse the [document identifier](https://spdx.github.io/spdx-spec/v2.3.1/document-creation-information/#63-spdx-identifier-field)
are marked `duplicate-reference`. Relationships involving that identifier,
including `DESCRIBES`, remain `ambiguous-reference`.
The identity check also covers SPDX `files` and `snippets`, and CycloneDX root
and nested components, services, compositions, and the component/service
inventory in `metadata.tools`. Those definitions can make a reference ambiguous
when their identifier collides. Unique identifiers outside the normalized
inventory do not resolve graph endpoints. The importer looks at the listed
inventory fields and does not perform whole-document identifier validation.

The importer normalizes only direct graph meanings: CycloneDX `dependsOn` is
`DEPENDS_ON`, and SPDX `documentDescribes` is `DESCRIBES`. It does not infer
runtime execution, package type, completeness, or additional relationship facts.
`metadata.tools` / SPDX `creationInfo.creators` and creation timestamps are
retained as producer claims; if they are absent, the corresponding source field
is `UNKNOWN` and the result is `PARTIAL`.
The importer does not generate SBOMs, select scanners/backends, classify CVEs,
or infer runtime execution, reachability, exploitability, package truth, or
trusted provenance.

```sh
python3 -m jjamtong.tools.sbom_evidence --input /absolute/bom.json --output /absolute/evidence.json
python3 -m jjamtong.tools.sbom_evidence --input /absolute/bom.json \
  --binding-json '{"artifactSha256":"<64 lowercase hex>"}' \
  --artifact-file /absolute/app.jar
```

The importer records the SHA-256 of the exact input document bytes in
`provenance.inputSha256`. With `--artifact-file`, it compares the SHA-256 of the
supplied local artifact bytes with the caller's `artifactSha256` declaration.
`artifactByteVerification` reports `VERIFIED`, `MISMATCH`, or `UNKNOWN` for that
comparison. The document, artifact declaration, and local byte comparison each
have their own provenance.
The CLI rejects duplicate JSON object keys in `--binding-json`.

`artifactLink` is `DECLARED` for one nonblank caller-declared subject and
`UNKNOWN` when no such subject is available. `javaV1Compatibility` is `DECLARED`
when the caller supplies a `javaV1` object and `NOT_EVALUATED` otherwise. These
statuses record caller input. The Java-v1 binding is optional across the SBOM contract. The document's `ACCEPTED` or `PARTIAL` status
reflects normalization and remains independent of the binding. Trusted origin
and artifact contents beyond the supplied byte comparison require other evidence.

A single subject containing only whitespace stays in `artifactBinding.declared`
exactly as supplied. Its `artifactLink` status is `UNKNOWN` even when
`artifactByteVerification` is `VERIFIED` for the supplied file. The record
reports these statuses independently. See [#152](https://github.com/DDINGJOO/JJAM-TONG/issues/152).

The input cap is 10 MiB and the combined normalized component/relationship cap
is 50,000 records. Accepted local artifact-byte checks stream files up to 2 GiB.
Output replacement is atomic after a successful import, so a failed import does
not replace an existing output file.

## Select imported evidence by exact bytes

The public pure helper `jjamtong.tools.sbom_evidence.select_evidence(record,
document_sha256=..., artifact_sha256=...)` consumes one caller-provided normalized
importer record. It requires both the exact imported document digest and a unique
declared artifact subject whose local-byte verification is `VERIFIED` against
the selected artifact digest. It never substitutes a package name, image tag,
document identity, or optional Java-v1 metadata for either digest.

A complete, consistent selection returns `MATCHED`; known incomplete facts remain
`PARTIAL` with their component/relationship states and reasons. A malformed,
ambiguous, unverified, declared-only, or mismatched selection returns `UNRESOLVED`.
Unknown generator or creation metadata stays `PARTIAL` with the producer's
reasons. An `ACCEPTED` record that contradicts either unknown source claim, or
provides malformed source claims, returns `UNRESOLVED`.
The selector treats the v1 importer's two standard notices, about license claims
and what inventory evidence establishes, as informational. Document-specific
import limitations remain `PARTIAL` with their reasons. If an `ACCEPTED` record
carries those limitations, the selector returns `UNRESOLVED`.
This helper validates the supplied record's consistency. It does not reread the
artifact or attest that a stored record has not been edited, authorize a caller,
serve a CLI/API/UI query, persist records, or prove package truth, vulnerabilities,
runtime execution, reachability, or exploitability. Those remain separate
requirements. Implementation and independent review are tracked in
[#149](https://github.com/DDINGJOO/JJAM-TONG/issues/149).
