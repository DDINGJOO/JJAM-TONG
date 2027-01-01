"""Compare observed traces with explicitly selected static analyses.

Replay the public upgrade API from the repository root with a profiled
synthetic artifact, two standard-library analyzers and adverse inputs.
Expect one retained request, one newly explained request and one explanation
gap in the complete sample. An ambiguous publication or an uncorroborated
mapping past the cutoff leaves the affected comparisons unknown. Visible
conflicts retain their original sources when another header is incomplete.
Revocation during history reading restricts the response. The 257th row
encountered while capturing the sample returns ``batch-limit``. Later input
mutations have no effect on the captured requests or their method IDs.

    python3 -B -m unittest discover -s tests -p 'test_observation_upgrade_readiness*.py'
"""

_METHOD_SCOPE = (
    "org", "environment", "service", "repository", "commit", "build", "module",
    "method",
)
_IDENTITY = _METHOD_SCOPE + (
    "run", "index_digest", "analyzer_version", "schema_version", "config",
)
_FIELDS = _IDENTITY + ("source", "target_at", "collected_at")
_ALL_ENVIRONMENTS = object()
_ALL_SERVICES = object()
_ALL_REPOSITORIES = object()
_ALL_COMMITS = object()
_ALL_BUILDS = object()
_ALL_MODULES = object()
_ALL_METHODS = object()
_ALL_RUNS = object()
_ALL_INDEX_DIGESTS = object()
_ALL_ANALYZER_VERSIONS = object()
_ALL_SCHEMA_VERSIONS = object()
_ALL_CONFIGS = object()
_ALL_ARTIFACT_DIGESTS = object()
_ALL_TRACE_SOURCES = object()
_ALL_TRACE_SOURCE_REPOSITORIES = object()
_ALL_TRACE_SOURCE_COMMITS = object()
_ALL_TRACE_SOURCE_BUILDS = object()
_ALL_TRACE_SOURCE_ARTIFACTS = object()
_ALL_TRACE_SOURCE_MODULES = object()
_ALL_TRACE_SOURCE_METHODS = object()
_ALL_TRACE_BUILD_METHODS = object()
_ALL_TRACE_MODULE_METHODS = object()
_ALL_TRACE_BUILD_MODULES = object()
_ALL_TRACE_BUILD_ARTIFACTS = object()
_ALL_TRACE_REPOSITORY_COMMITS = object()
_ALL_TRACE_REPOSITORY_BUILDS = object()
_ALL_TRACE_REPOSITORY_MODULES = object()
_ALL_TRACE_COMMIT_BUILDS = object()
_ALL_TRACE_COMMIT_ARTIFACTS = object()
_ALL_TRACE_SOURCE_TARGETS = object()
_ALL_TRACE_SOURCE_COLLECTIONS = object()
_ALL_ANALYSIS_SOURCES = object()
_ALL_ANALYSIS_SOURCE_REPOSITORIES = object()
_ALL_ANALYSIS_SOURCE_COMMITS = object()
_ALL_ANALYSIS_SOURCE_BUILDS = object()
_ALL_ANALYSIS_SOURCE_ARTIFACTS = object()
_ALL_ANALYSIS_SOURCE_MODULES = object()
_ALL_ANALYSIS_SOURCE_METHODS = object()
_ALL_ANALYSIS_SOURCE_INDEXES = object()
_ALL_ANALYSIS_SOURCE_CONFIGS = object()
_ALL_ANALYSIS_SOURCE_ANALYZERS = object()
_ALL_ANALYSIS_SOURCE_SCHEMAS = object()
_ALL_ANALYSIS_SOURCE_TARGETS = object()
_ALL_ANALYSIS_SOURCE_COLLECTIONS = object()
_ALL_ANALYSIS_RUN_SOURCES = object()
_ALL_ANALYSIS_RUN_REPOSITORIES = object()
_ALL_ANALYSIS_RUN_COMMITS = object()
_ALL_ANALYSIS_RUN_BUILDS = object()
_ALL_ANALYSIS_RUN_ARTIFACTS = object()
_ALL_ANALYSIS_RUN_MODULES = object()
_ALL_ANALYSIS_RUN_METHODS = object()
_ALL_ANALYSIS_RUN_INDEXES = object()
_ALL_ANALYSIS_RUN_CONFIGS = object()
_ALL_ANALYSIS_RUN_ANALYZERS = object()
_ALL_ANALYSIS_RUN_SCHEMAS = object()
_ALL_ANALYSIS_RUN_TARGETS = object()
_ALL_ANALYSIS_RUN_COLLECTIONS = object()
_ALL_TRACE_TARGETS = object()
_ALL_ANALYSIS_TARGETS = object()
_ALL_TRACE_COLLECTIONS = object()
_ALL_ANALYSIS_COLLECTIONS = object()
_PREAUTHORIZED = object()


def compare_observation(trace, analysis, *, require_artifact_digest=False):
    """Compare the pinned identity and, on request, opaque artifact digest strings."""
    extra = ("artifact_digest",) if require_artifact_digest else ()
    records = {}
    missing = {}
    for side, row in (("trace", trace), ("analysis", analysis)):
        record = {}
        for key in _FIELDS + extra:
            value = row.get(key) if row is not None else None
            record[key] = value if isinstance(value, str) and value.strip() else None
        records[side] = record
        missing[side] = [key for key, value in record.items() if value is None]

    differences = [
        key for key in _IDENTITY + extra
        if records["trace"][key] is not None and records["analysis"][key] is not None
        and records["trace"][key] != records["analysis"][key]
    ]
    if differences:
        status = "mismatch"
    elif any(missing.values()):
        status = "unknown"
    else:
        status = "candidate"
    return dict(records, status=status, missing=missing, differences=differences)


def lookup_observation(trace, analyses, *, require_artifact_digest=False, known_at=None,
                       check_trace_time=False, trace_known_since=None, analysis_known_since=None,
                       run_grants=_PREAUTHORIZED, analysis_source=_ALL_ANALYSIS_SOURCES,
                       analysis_target_at=_ALL_ANALYSIS_TARGETS,
                       analysis_collected_at=_ALL_ANALYSIS_COLLECTIONS):
    """Use batch visibility rules for grants, trace time or filtered history.

    Omit grants only for preauthorized inputs. Optional analysis_source,
    analysis_target_at and analysis_collected_at require exact nonblank
    string matches on analyses alone.
    An inclusive integer known_at tick limits method history.
    An earlier integer trace_known_since requires a trace in
    (trace_known_since, known_at] and preserves older analyses.
    An earlier integer analysis_known_since limits analyses to
    (analysis_known_since, known_at] without enabling trace time checks.
    """
    if (check_trace_time or trace_known_since is not None or analysis_known_since is not None
            or run_grants is not _PREAUTHORIZED
            or analysis_source is not _ALL_ANALYSIS_SOURCES
            or analysis_target_at is not _ALL_ANALYSIS_TARGETS
            or analysis_collected_at is not _ALL_ANALYSIS_COLLECTIONS):
        return lookup_observations(
            [trace], analyses, organization=trace.get("org") if trace is not None else None,
            require_artifact_digest=require_artifact_digest, known_at=known_at,
            check_trace_time=check_trace_time, trace_known_since=trace_known_since,
            analysis_known_since=analysis_known_since,
            run_grants=run_grants, analysis_source=analysis_source,
            analysis_target_at=analysis_target_at, analysis_collected_at=analysis_collected_at,
        )[0]
    return _lookup(trace, analyses, scope=_METHOD_SCOPE if known_at is not None else (),
                   require_artifact_digest=require_artifact_digest, known_at=known_at)


def _granted(row, run, grants):
    identity = tuple(row.get(key) for key in _METHOD_SCOPE) + (run,)
    return (isinstance(grants, (set, frozenset))
            and all(isinstance(value, str) and value.strip() for value in identity)
            and identity in grants)


def _source_set(sources):
    if isinstance(sources, (set, frozenset)) and all(
            isinstance(source, str) and source.strip() for source in sources):
        return frozenset(sources)
    return frozenset()


def _string_pair_set(pairs):
    if isinstance(pairs, (set, frozenset)) and all(
            isinstance(pair, tuple) and len(pair) == 2
            and all(isinstance(value, str) and value.strip() for value in pair)
            for pair in pairs):
        return frozenset(pairs)
    return frozenset()


def _matches_analysis_source(row, source):
    return source is _ALL_ANALYSIS_SOURCES or (
        isinstance(source, str) and bool(source.strip()) and row.get("source") == source)


def _matches_analysis_target(row, target):
    return target is _ALL_ANALYSIS_TARGETS or (
        isinstance(target, str) and bool(target.strip()) and row.get("target_at") == target)


def _matches_analysis_collection(row, collected):
    return collected is _ALL_ANALYSIS_COLLECTIONS or (
        isinstance(collected, str) and bool(collected.strip()) and row.get("collected_at") == collected)


def lookup_observations(traces, analyses, *, organization, environment=_ALL_ENVIRONMENTS,
                        service=_ALL_SERVICES, repository=_ALL_REPOSITORIES,
                        commit=_ALL_COMMITS, build=_ALL_BUILDS, module=_ALL_MODULES,
                        method=_ALL_METHODS, run=_ALL_RUNS,
                        index_digest=_ALL_INDEX_DIGESTS,
                        analyzer_version=_ALL_ANALYZER_VERSIONS,
                        schema_version=_ALL_SCHEMA_VERSIONS, config=_ALL_CONFIGS,
                        artifact_digest=_ALL_ARTIFACT_DIGESTS,
                        trace_source=_ALL_TRACE_SOURCES,
                        trace_sources=_ALL_TRACE_SOURCES,
                        trace_source_repositories=_ALL_TRACE_SOURCE_REPOSITORIES,
                        trace_source_commits=_ALL_TRACE_SOURCE_COMMITS,
                        trace_source_builds=_ALL_TRACE_SOURCE_BUILDS,
                        trace_source_artifacts=_ALL_TRACE_SOURCE_ARTIFACTS,
                        trace_source_modules=_ALL_TRACE_SOURCE_MODULES,
                        trace_source_methods=_ALL_TRACE_SOURCE_METHODS,
                        trace_build_methods=_ALL_TRACE_BUILD_METHODS,
                        trace_module_methods=_ALL_TRACE_MODULE_METHODS,
                        trace_build_modules=_ALL_TRACE_BUILD_MODULES,
                        trace_build_artifacts=_ALL_TRACE_BUILD_ARTIFACTS,
                        trace_repository_commits=_ALL_TRACE_REPOSITORY_COMMITS,
                        trace_repository_builds=_ALL_TRACE_REPOSITORY_BUILDS,
                        trace_repository_modules=_ALL_TRACE_REPOSITORY_MODULES,
                        trace_commit_builds=_ALL_TRACE_COMMIT_BUILDS,
                        trace_commit_artifacts=_ALL_TRACE_COMMIT_ARTIFACTS,
                        trace_source_targets=_ALL_TRACE_SOURCE_TARGETS,
                        trace_source_collections=_ALL_TRACE_SOURCE_COLLECTIONS,
                        analysis_source=_ALL_ANALYSIS_SOURCES,
                        analysis_sources=_ALL_ANALYSIS_SOURCES,
                        analysis_source_repositories=_ALL_ANALYSIS_SOURCE_REPOSITORIES,
                        analysis_source_commits=_ALL_ANALYSIS_SOURCE_COMMITS,
                        analysis_source_builds=_ALL_ANALYSIS_SOURCE_BUILDS,
                        analysis_source_artifacts=_ALL_ANALYSIS_SOURCE_ARTIFACTS,
                        analysis_source_modules=_ALL_ANALYSIS_SOURCE_MODULES,
                        analysis_source_methods=_ALL_ANALYSIS_SOURCE_METHODS,
                        analysis_source_indexes=_ALL_ANALYSIS_SOURCE_INDEXES,
                        analysis_source_configs=_ALL_ANALYSIS_SOURCE_CONFIGS,
                        analysis_source_analyzers=_ALL_ANALYSIS_SOURCE_ANALYZERS,
                        analysis_source_schemas=_ALL_ANALYSIS_SOURCE_SCHEMAS,
                        analysis_source_targets=_ALL_ANALYSIS_SOURCE_TARGETS,
                        analysis_source_collections=_ALL_ANALYSIS_SOURCE_COLLECTIONS,
                        analysis_run_sources=_ALL_ANALYSIS_RUN_SOURCES,
                        analysis_run_repositories=_ALL_ANALYSIS_RUN_REPOSITORIES,
                        analysis_run_commits=_ALL_ANALYSIS_RUN_COMMITS,
                        analysis_run_builds=_ALL_ANALYSIS_RUN_BUILDS,
                        analysis_run_artifacts=_ALL_ANALYSIS_RUN_ARTIFACTS,
                        analysis_run_modules=_ALL_ANALYSIS_RUN_MODULES,
                        analysis_run_methods=_ALL_ANALYSIS_RUN_METHODS,
                        analysis_run_indexes=_ALL_ANALYSIS_RUN_INDEXES,
                        analysis_run_configs=_ALL_ANALYSIS_RUN_CONFIGS,
                        analysis_run_analyzers=_ALL_ANALYSIS_RUN_ANALYZERS,
                        analysis_run_schemas=_ALL_ANALYSIS_RUN_SCHEMAS,
                        analysis_run_targets=_ALL_ANALYSIS_RUN_TARGETS,
                        analysis_run_collections=_ALL_ANALYSIS_RUN_COLLECTIONS,
                        trace_target_at=_ALL_TRACE_TARGETS,
                        analysis_target_at=_ALL_ANALYSIS_TARGETS,
                        trace_collected_at=_ALL_TRACE_COLLECTIONS,
                        analysis_collected_at=_ALL_ANALYSIS_COLLECTIONS,
                        require_artifact_digest=False, known_at=None, check_trace_time=False,
                        trace_known_since=None, analysis_known_since=None,
                        run_grants=_PREAUTHORIZED):
    """Limit analysis history and optionally traces to an inclusive known_at tick.

    Omit environment, service, repository, commit, build, module, method, run,
    index_digest, analyzer_version, schema_version, config and artifact_digest
    for organization-wide history.
    These filters must be nonblank strings and match both trace and analysis
    exactly. Optional trace_source, trace_target_at and trace_collected_at
    require exact nonblank string matches on the trace alone.
    Optional trace_sources intersects trace_source with a set or frozenset
    of exact nonblank strings. Empty or invalid sets restrict all traces.
    Optional trace_source_repositories restricts traces alone to a set or
    frozenset of exact (source, repository) pairs of nonblank strings.
    Optional trace_source_commits and trace_source_builds further restrict
    traces alone to sets or frozensets of exact (source, commit) and
    (source, build) tuples of nonblank strings, respectively.
    Optional trace_source_artifacts intersects those filters with exact
    (source, artifact_digest) pairs on traces under the same rules.
    Optional trace_source_modules intersects those filters with exact
    (source, module) pairs under the same rules.
    Optional trace_source_methods further restricts traces alone to exact
    (source, method) pairs under the same rules.
    Optional trace_build_methods intersects these trace filters with
    exact (build, method) pairs under the same rules.
    Optional trace_module_methods further restricts traces alone to
    exact (module, method) pairs under the same rules.
    Optional trace_build_modules restricts traces alone to exact
    (build, module) pairs under the same rules.
    Optional trace_build_artifacts restricts traces alone to exact
    (build, artifact_digest) pairs under the same rules.
    Optional trace_repository_commits restricts traces alone to a set or
    frozenset of exact (repository, commit) pairs of nonblank strings.
    Optional trace_repository_builds restricts traces alone to exact
    (repository, build) pairs under the same rules.
    Optional trace_repository_modules restricts traces alone to exact
    (repository, module) pairs under the same rules.
    Optional trace_commit_builds intersects these trace filters with
    exact (commit, build) pairs under the same rules.
    Optional trace_commit_artifacts selects traces by exact (commit,
    artifact_digest) pairs without requiring a build filter.
    Optional trace_source_targets further restricts traces to a set or
    frozenset of exact (source, target_at) tuples of nonblank strings.
    Optional trace_source_collections intersects those filters with exact
    (source, collected_at) pairs under the same rules.
    An empty or invalid set of pairs restricts all traces.
    Optional analysis_source, analysis_sources, analysis_target_at and
    analysis_collected_at apply the same rules only to analysis history.
    Optional analysis_source_repositories requires an exact (source, repository) pair on each analysis.
    Optional analysis_source_commits requires an exact (source, commit) pair on each analysis.
    Optional analysis_source_builds requires an exact (source, build) pair on each analysis.
    Optional analysis_source_artifacts restricts analyses to a set or frozenset
    of exact (source, artifact_digest) pairs of nonblank strings.
    Optional analysis_source_modules restricts analysis history to a set
    or frozenset of exact (source, module) tuples of nonblank strings.
    Optional analysis_source_methods further restricts analysis history to
    a set or frozenset of exact (source, method) pairs of nonblank strings.
    Optional analysis_source_indexes requires an exact (source, index_digest)
    pair on each analysis under the same rules.
    Optional analysis_source_configs further restricts each analysis to
    exact (source, config) pairs under the same rules.
    Optional analysis_source_analyzers requires an exact (source, analyzer_version)
    pair on each analysis under the same rules.
    Optional analysis_source_schemas requires an exact (source, schema_version)
    pair on the same analysis under these rules.
    Optional analysis_source_targets intersects these filters with a set
    or frozenset of exact (source, target_at) tuples of nonblank strings.
    Optional analysis_source_collections further limits analysis history
    to exact (source, collected_at) pairs under the same rules.
    Optional analysis_run_sources requires an exact (run, source) pair on the same row.
    Optional analysis_run_repositories requires an exact (run, repository) pair on each analysis.
    Optional analysis_run_commits also requires an exact (run, commit) pair on that row.
    Optional analysis_run_builds further restricts analyses to exact (run, build) pairs.
    Optional analysis_run_artifacts requires an exact (run, artifact_digest) pair on each analysis.
    Optional analysis_run_modules further restricts analyses to exact (run, module) pairs.
    Optional analysis_run_methods requires an exact (run, method) pair on the same analysis.
    Optional analysis_run_indexes requires an exact (run, index_digest) pair on each analysis.
    Optional analysis_run_configs also requires an exact (run, config) pair on the same row.
    Optional analysis_run_analyzers requires an exact (run, analyzer_version) pair on each analysis.
    Optional analysis_run_schemas also requires an exact (run, schema_version) pair on that row.
    Optional analysis_run_targets restricts analyses to exact (run, target_at) pairs.
    Optional analysis_run_collections also requires an exact match on
    (run, collected_at) from the same analysis under the same rules.
    Empty or invalid analysis filter sets select no analyses.
    require_artifact_digest independently controls digest comparison and reporting.
    By default the trace is the query. Checking trace history requires an
    integer cutoff. Supplying an earlier integer trace_known_since checks
    traces in (trace_known_since, known_at] while retaining older analyses.
    Independently, an earlier integer analysis_known_since limits analyses
    to (analysis_known_since, known_at] without enabling trace time checks.
    Neither target_at nor collected_at determines cutoff visibility.
    Supply current run_grants as in compare_analysis_runs for both traces
    and history. Omit only when all inputs are preauthorized.
    """
    def visible(row):
        return (isinstance(organization, str) and organization.strip()
                and row is not None and row.get("org") == organization
                and (environment is _ALL_ENVIRONMENTS or (
                    isinstance(environment, str) and environment.strip()
                    and row.get("environment") == environment))
                and (service is _ALL_SERVICES or (
                    isinstance(service, str) and service.strip()
                    and row.get("service") == service))
                and (repository is _ALL_REPOSITORIES or (
                    isinstance(repository, str) and repository.strip()
                    and row.get("repository") == repository))
                and (commit is _ALL_COMMITS or (
                    isinstance(commit, str) and commit.strip()
                    and row.get("commit") == commit))
                and (build is _ALL_BUILDS or (
                    isinstance(build, str) and build.strip()
                    and row.get("build") == build))
                and (module is _ALL_MODULES or (
                    isinstance(module, str) and module.strip()
                    and row.get("module") == module))
                and (method is _ALL_METHODS or (
                    isinstance(method, str) and method.strip()
                    and row.get("method") == method))
                and (run is _ALL_RUNS or (
                    isinstance(run, str) and run.strip()
                    and row.get("run") == run))
                and (index_digest is _ALL_INDEX_DIGESTS or (
                    isinstance(index_digest, str) and index_digest.strip()
                    and row.get("index_digest") == index_digest))
                and (analyzer_version is _ALL_ANALYZER_VERSIONS or (
                    isinstance(analyzer_version, str) and analyzer_version.strip()
                    and row.get("analyzer_version") == analyzer_version))
                and (schema_version is _ALL_SCHEMA_VERSIONS or (
                    isinstance(schema_version, str) and schema_version.strip()
                    and row.get("schema_version") == schema_version))
                and (config is _ALL_CONFIGS or (
                    isinstance(config, str) and config.strip()
                    and row.get("config") == config))
                and (artifact_digest is _ALL_ARTIFACT_DIGESTS or (
                    isinstance(artifact_digest, str) and artifact_digest.strip()
                    and row.get("artifact_digest") == artifact_digest))
                and (run_grants is _PREAUTHORIZED or _granted(row, row.get("run"), run_grants)))

    def read_history():
        source_repositories = analysis_source_repositories
        if source_repositories is not _ALL_ANALYSIS_SOURCE_REPOSITORIES:
            source_repositories = _string_pair_set(source_repositories)
        source_commits = analysis_source_commits
        if source_commits is not _ALL_ANALYSIS_SOURCE_COMMITS:
            source_commits = _string_pair_set(source_commits)
        source_builds = analysis_source_builds
        if source_builds is not _ALL_ANALYSIS_SOURCE_BUILDS:
            source_builds = _string_pair_set(source_builds)
        source_artifacts = analysis_source_artifacts
        if source_artifacts is not _ALL_ANALYSIS_SOURCE_ARTIFACTS:
            source_artifacts = _string_pair_set(source_artifacts)
        source_modules = analysis_source_modules
        if source_modules is not _ALL_ANALYSIS_SOURCE_MODULES:
            source_modules = _string_pair_set(source_modules)
        source_methods = analysis_source_methods
        if source_methods is not _ALL_ANALYSIS_SOURCE_METHODS:
            source_methods = _string_pair_set(source_methods)
        source_indexes = analysis_source_indexes
        if source_indexes is not _ALL_ANALYSIS_SOURCE_INDEXES:
            source_indexes = _string_pair_set(source_indexes)
        source_configs = analysis_source_configs
        if source_configs is not _ALL_ANALYSIS_SOURCE_CONFIGS:
            source_configs = _string_pair_set(source_configs)
        source_analyzers = analysis_source_analyzers
        if source_analyzers is not _ALL_ANALYSIS_SOURCE_ANALYZERS:
            source_analyzers = _string_pair_set(source_analyzers)
        source_schemas = analysis_source_schemas
        if source_schemas is not _ALL_ANALYSIS_SOURCE_SCHEMAS:
            source_schemas = _string_pair_set(source_schemas)
        pairs = analysis_source_targets
        if pairs is not _ALL_ANALYSIS_SOURCE_TARGETS:
            pairs = _string_pair_set(pairs)
        collections = analysis_source_collections
        if collections is not _ALL_ANALYSIS_SOURCE_COLLECTIONS:
            collections = _string_pair_set(collections)
        run_sources = analysis_run_sources
        if run_sources is not _ALL_ANALYSIS_RUN_SOURCES:
            run_sources = _string_pair_set(run_sources)
        run_repositories = analysis_run_repositories
        if run_repositories is not _ALL_ANALYSIS_RUN_REPOSITORIES:
            run_repositories = _string_pair_set(run_repositories)
        run_commits = analysis_run_commits
        if run_commits is not _ALL_ANALYSIS_RUN_COMMITS:
            run_commits = _string_pair_set(run_commits)
        run_builds = analysis_run_builds
        if run_builds is not _ALL_ANALYSIS_RUN_BUILDS:
            run_builds = _string_pair_set(run_builds)
        run_artifacts = analysis_run_artifacts
        if run_artifacts is not _ALL_ANALYSIS_RUN_ARTIFACTS:
            run_artifacts = _string_pair_set(run_artifacts)
        run_modules = analysis_run_modules
        if run_modules is not _ALL_ANALYSIS_RUN_MODULES:
            run_modules = _string_pair_set(run_modules)
        run_methods = analysis_run_methods
        if run_methods is not _ALL_ANALYSIS_RUN_METHODS:
            run_methods = _string_pair_set(run_methods)
        run_indexes = analysis_run_indexes
        if run_indexes is not _ALL_ANALYSIS_RUN_INDEXES:
            run_indexes = _string_pair_set(run_indexes)
        run_configs = analysis_run_configs
        if run_configs is not _ALL_ANALYSIS_RUN_CONFIGS:
            run_configs = _string_pair_set(run_configs)
        run_analyzers = analysis_run_analyzers
        if run_analyzers is not _ALL_ANALYSIS_RUN_ANALYZERS:
            run_analyzers = _string_pair_set(run_analyzers)
        run_schemas = analysis_run_schemas
        if run_schemas is not _ALL_ANALYSIS_RUN_SCHEMAS:
            run_schemas = _string_pair_set(run_schemas)
        run_targets = analysis_run_targets
        if run_targets is not _ALL_ANALYSIS_RUN_TARGETS:
            run_targets = _string_pair_set(run_targets)
        run_collections = analysis_run_collections
        if run_collections is not _ALL_ANALYSIS_RUN_COLLECTIONS:
            run_collections = _string_pair_set(run_collections)
        return [row for row in analyses if visible(row)
                and _matches_analysis_source(row, analysis_source)
                and (analysis_sources is _ALL_ANALYSIS_SOURCES or (
                    isinstance(row.get("source"), str) and row["source"] in analysis_sources))
                and (source_repositories is _ALL_ANALYSIS_SOURCE_REPOSITORIES or (
                    isinstance(row.get("source"), str) and isinstance(row.get("repository"), str)
                    and (row["source"], row["repository"]) in source_repositories))
                and (source_commits is _ALL_ANALYSIS_SOURCE_COMMITS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("commit"), str)
                    and (row["source"], row["commit"]) in source_commits))
                and (source_builds is _ALL_ANALYSIS_SOURCE_BUILDS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("build"), str)
                    and (row["source"], row["build"]) in source_builds))
                and (source_artifacts is _ALL_ANALYSIS_SOURCE_ARTIFACTS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("artifact_digest"), str)
                    and (row["source"], row["artifact_digest"]) in source_artifacts))
                and (source_modules is _ALL_ANALYSIS_SOURCE_MODULES or (
                    isinstance(row.get("source"), str) and isinstance(row.get("module"), str)
                    and (row["source"], row["module"]) in source_modules))
                and (source_methods is _ALL_ANALYSIS_SOURCE_METHODS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("method"), str)
                    and (row["source"], row["method"]) in source_methods))
                and (source_indexes is _ALL_ANALYSIS_SOURCE_INDEXES or (
                    isinstance(row.get("source"), str) and isinstance(row.get("index_digest"), str)
                    and (row["source"], row["index_digest"]) in source_indexes))
                and (source_configs is _ALL_ANALYSIS_SOURCE_CONFIGS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("config"), str)
                    and (row["source"], row["config"]) in source_configs))
                and (source_analyzers is _ALL_ANALYSIS_SOURCE_ANALYZERS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("analyzer_version"), str)
                    and (row["source"], row["analyzer_version"]) in source_analyzers))
                and (source_schemas is _ALL_ANALYSIS_SOURCE_SCHEMAS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("schema_version"), str)
                    and (row["source"], row["schema_version"]) in source_schemas))
                and _matches_analysis_target(row, analysis_target_at)
                and (pairs is _ALL_ANALYSIS_SOURCE_TARGETS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("target_at"), str)
                    and (row["source"], row["target_at"]) in pairs))
                and _matches_analysis_collection(row, analysis_collected_at)
                and (collections is _ALL_ANALYSIS_SOURCE_COLLECTIONS or (
                    isinstance(row.get("source"), str) and isinstance(row.get("collected_at"), str)
                    and (row["source"], row["collected_at"]) in collections))
                and (run_sources is _ALL_ANALYSIS_RUN_SOURCES or (
                    isinstance(row.get("run"), str) and isinstance(row.get("source"), str)
                    and (row["run"], row["source"]) in run_sources))
                and (run_repositories is _ALL_ANALYSIS_RUN_REPOSITORIES or (
                    isinstance(row.get("run"), str) and isinstance(row.get("repository"), str)
                    and (row["run"], row["repository"]) in run_repositories))
                and (run_commits is _ALL_ANALYSIS_RUN_COMMITS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("commit"), str)
                    and (row["run"], row["commit"]) in run_commits))
                and (run_builds is _ALL_ANALYSIS_RUN_BUILDS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("build"), str)
                    and (row["run"], row["build"]) in run_builds))
                and (run_artifacts is _ALL_ANALYSIS_RUN_ARTIFACTS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("artifact_digest"), str)
                    and (row["run"], row["artifact_digest"]) in run_artifacts))
                and (run_modules is _ALL_ANALYSIS_RUN_MODULES or (
                    isinstance(row.get("run"), str) and isinstance(row.get("module"), str)
                    and (row["run"], row["module"]) in run_modules))
                and (run_methods is _ALL_ANALYSIS_RUN_METHODS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("method"), str)
                    and (row["run"], row["method"]) in run_methods))
                and (run_indexes is _ALL_ANALYSIS_RUN_INDEXES or (
                    isinstance(row.get("run"), str) and isinstance(row.get("index_digest"), str)
                    and (row["run"], row["index_digest"]) in run_indexes))
                and (run_configs is _ALL_ANALYSIS_RUN_CONFIGS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("config"), str)
                    and (row["run"], row["config"]) in run_configs))
                and (run_analyzers is _ALL_ANALYSIS_RUN_ANALYZERS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("analyzer_version"), str)
                    and (row["run"], row["analyzer_version"]) in run_analyzers))
                and (run_schemas is _ALL_ANALYSIS_RUN_SCHEMAS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("schema_version"), str)
                    and (row["run"], row["schema_version"]) in run_schemas))
                and (run_targets is _ALL_ANALYSIS_RUN_TARGETS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("target_at"), str)
                    and (row["run"], row["target_at"]) in run_targets))
                and (run_collections is _ALL_ANALYSIS_RUN_COLLECTIONS or (
                    isinstance(row.get("run"), str) and isinstance(row.get("collected_at"), str)
                    and (row["run"], row["collected_at"]) in run_collections))]

    if trace_sources is not _ALL_TRACE_SOURCES:
        trace_sources = _source_set(trace_sources)
    if trace_source_repositories is not _ALL_TRACE_SOURCE_REPOSITORIES:
        trace_source_repositories = _string_pair_set(trace_source_repositories)
    if trace_source_commits is not _ALL_TRACE_SOURCE_COMMITS:
        trace_source_commits = _string_pair_set(trace_source_commits)
    if trace_source_builds is not _ALL_TRACE_SOURCE_BUILDS:
        trace_source_builds = _string_pair_set(trace_source_builds)
    if trace_source_artifacts is not _ALL_TRACE_SOURCE_ARTIFACTS:
        trace_source_artifacts = _string_pair_set(trace_source_artifacts)
    if trace_source_modules is not _ALL_TRACE_SOURCE_MODULES:
        trace_source_modules = _string_pair_set(trace_source_modules)
    if trace_source_methods is not _ALL_TRACE_SOURCE_METHODS:
        trace_source_methods = _string_pair_set(trace_source_methods)
    if trace_build_methods is not _ALL_TRACE_BUILD_METHODS:
        trace_build_methods = _string_pair_set(trace_build_methods)
    if trace_module_methods is not _ALL_TRACE_MODULE_METHODS:
        trace_module_methods = _string_pair_set(trace_module_methods)
    if trace_build_modules is not _ALL_TRACE_BUILD_MODULES:
        trace_build_modules = _string_pair_set(trace_build_modules)
    if trace_build_artifacts is not _ALL_TRACE_BUILD_ARTIFACTS:
        trace_build_artifacts = _string_pair_set(trace_build_artifacts)
    if trace_repository_commits is not _ALL_TRACE_REPOSITORY_COMMITS:
        trace_repository_commits = _string_pair_set(trace_repository_commits)
    if trace_repository_builds is not _ALL_TRACE_REPOSITORY_BUILDS:
        trace_repository_builds = _string_pair_set(trace_repository_builds)
    if trace_repository_modules is not _ALL_TRACE_REPOSITORY_MODULES:
        trace_repository_modules = _string_pair_set(trace_repository_modules)
    if trace_commit_builds is not _ALL_TRACE_COMMIT_BUILDS:
        trace_commit_builds = _string_pair_set(trace_commit_builds)
    if trace_commit_artifacts is not _ALL_TRACE_COMMIT_ARTIFACTS:
        trace_commit_artifacts = _string_pair_set(trace_commit_artifacts)
    if trace_source_targets is not _ALL_TRACE_SOURCE_TARGETS:
        trace_source_targets = _string_pair_set(trace_source_targets)
    if trace_source_collections is not _ALL_TRACE_SOURCE_COLLECTIONS:
        trace_source_collections = _string_pair_set(trace_source_collections)
    if analysis_sources is not _ALL_ANALYSIS_SOURCES:
        analysis_sources = _source_set(analysis_sources)

    history = read_history() if run_grants is _PREAUTHORIZED else None

    def lookup(trace):
        nonlocal history
        if not visible(trace):
            return {"status": "restricted"}
        if trace_source is not _ALL_TRACE_SOURCES and not (
                isinstance(trace_source, str) and trace_source.strip()
                and trace.get("source") == trace_source):
            return {"status": "restricted"}
        if trace_sources is not _ALL_TRACE_SOURCES and not (
                isinstance(trace.get("source"), str) and trace.get("source") in trace_sources):
            return {"status": "restricted"}
        if trace_source_repositories is not _ALL_TRACE_SOURCE_REPOSITORIES and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("repository"), str)
                and (trace["source"], trace["repository"]) in trace_source_repositories):
            return {"status": "restricted"}
        if trace_source_commits is not _ALL_TRACE_SOURCE_COMMITS and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("commit"), str)
                and (trace["source"], trace["commit"]) in trace_source_commits):
            return {"status": "restricted"}
        if trace_source_builds is not _ALL_TRACE_SOURCE_BUILDS and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("build"), str)
                and (trace["source"], trace["build"]) in trace_source_builds):
            return {"status": "restricted"}
        if trace_source_artifacts is not _ALL_TRACE_SOURCE_ARTIFACTS and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("artifact_digest"), str)
                and (trace["source"], trace["artifact_digest"]) in trace_source_artifacts):
            return {"status": "restricted"}
        if trace_source_modules is not _ALL_TRACE_SOURCE_MODULES and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("module"), str)
                and (trace["source"], trace["module"]) in trace_source_modules):
            return {"status": "restricted"}
        if trace_source_methods is not _ALL_TRACE_SOURCE_METHODS and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("method"), str)
                and (trace["source"], trace["method"]) in trace_source_methods):
            return {"status": "restricted"}
        if trace_build_methods is not _ALL_TRACE_BUILD_METHODS and not (
                isinstance(trace.get("build"), str) and isinstance(trace.get("method"), str)
                and (trace["build"], trace["method"]) in trace_build_methods):
            return {"status": "restricted"}
        if trace_module_methods is not _ALL_TRACE_MODULE_METHODS and not (
                isinstance(trace.get("module"), str) and isinstance(trace.get("method"), str)
                and (trace["module"], trace["method"]) in trace_module_methods):
            return {"status": "restricted"}
        if trace_build_modules is not _ALL_TRACE_BUILD_MODULES and not (
                isinstance(trace.get("build"), str) and isinstance(trace.get("module"), str)
                and (trace["build"], trace["module"]) in trace_build_modules):
            return {"status": "restricted"}
        if trace_build_artifacts is not _ALL_TRACE_BUILD_ARTIFACTS and not (
                isinstance(trace.get("build"), str) and isinstance(trace.get("artifact_digest"), str)
                and (trace["build"], trace["artifact_digest"]) in trace_build_artifacts):
            return {"status": "restricted"}
        if trace_repository_commits is not _ALL_TRACE_REPOSITORY_COMMITS and not (
                isinstance(trace.get("repository"), str) and isinstance(trace.get("commit"), str)
                and (trace["repository"], trace["commit"]) in trace_repository_commits):
            return {"status": "restricted"}
        if trace_repository_builds is not _ALL_TRACE_REPOSITORY_BUILDS and not (
                isinstance(trace.get("repository"), str) and isinstance(trace.get("build"), str)
                and (trace["repository"], trace["build"]) in trace_repository_builds):
            return {"status": "restricted"}
        if trace_repository_modules is not _ALL_TRACE_REPOSITORY_MODULES and not (
                isinstance(trace.get("repository"), str) and isinstance(trace.get("module"), str)
                and (trace["repository"], trace["module"]) in trace_repository_modules):
            return {"status": "restricted"}
        if trace_commit_builds is not _ALL_TRACE_COMMIT_BUILDS and not (
                isinstance(trace.get("commit"), str) and isinstance(trace.get("build"), str)
                and (trace["commit"], trace["build"]) in trace_commit_builds):
            return {"status": "restricted"}
        if trace_commit_artifacts is not _ALL_TRACE_COMMIT_ARTIFACTS and not (
                isinstance(trace.get("commit"), str) and isinstance(trace.get("artifact_digest"), str)
                and (trace["commit"], trace["artifact_digest"]) in trace_commit_artifacts):
            return {"status": "restricted"}
        if trace_target_at is not _ALL_TRACE_TARGETS and not (
                isinstance(trace_target_at, str) and trace_target_at.strip()
                and trace.get("target_at") == trace_target_at):
            return {"status": "restricted"}
        if trace_source_targets is not _ALL_TRACE_SOURCE_TARGETS and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("target_at"), str)
                and (trace["source"], trace["target_at"]) in trace_source_targets):
            return {"status": "restricted"}
        if trace_collected_at is not _ALL_TRACE_COLLECTIONS and not (
                isinstance(trace_collected_at, str) and trace_collected_at.strip()
                and trace.get("collected_at") == trace_collected_at):
            return {"status": "restricted"}
        if trace_source_collections is not _ALL_TRACE_SOURCE_COLLECTIONS and not (
                isinstance(trace.get("source"), str) and isinstance(trace.get("collected_at"), str)
                and (trace["source"], trace["collected_at"]) in trace_source_collections):
            return {"status": "restricted"}
        if analysis_known_since is not None and (
                type(known_at) is not int or type(analysis_known_since) is not int
                or analysis_known_since >= known_at):
            return {"status": "unknown", "reason": "invalid-cutoff"}
        if check_trace_time or trace_known_since is not None:
            if type(known_at) is not int or (trace_known_since is not None and (
                    type(trace_known_since) is not int or trace_known_since >= known_at)):
                return {"status": "unknown", "reason": "invalid-cutoff"}
            tick = trace.get("known_at")
            if type(tick) is not int:
                return {"status": "unknown", "reason": "missing-trace-time"}
            if tick > known_at or (trace_known_since is not None and tick <= trace_known_since):
                return {"status": "no-snapshot"}
        if history is None:
            history = read_history()
        return _lookup(trace, history, scope=_METHOD_SCOPE,
                       analysis_known_since=analysis_known_since,
                       require_artifact_digest=require_artifact_digest, known_at=known_at)

    return [lookup(trace) for trace in traces]


def _lookup(trace, analyses, *, scope, require_artifact_digest, known_at=None,
            analysis_known_since=None):
    request = compare_observation(trace, None, require_artifact_digest=require_artifact_digest)
    checks = []
    by_run = {}
    candidates = []
    uncertain = known_at is not None and type(known_at) is not int
    if uncertain:
        analyses = ()
    for analysis in analyses:
        tick = analysis.get("known_at") if known_at is not None and analysis is not None else None
        if type(tick) is int and (tick > known_at or (
                analysis_known_since is not None and tick <= analysis_known_since)):
            continue
        check = compare_observation(trace, analysis, require_artifact_digest=require_artifact_digest)
        row = check["analysis"]
        if known_at is not None:
            if any(row[key] is not None and row[key] != request["trace"][key]
                   for key in scope):
                continue
            if type(tick) is not int:
                if row["run"] in (None, request["trace"]["run"]):
                    uncertain = True
                continue
            check["known_at"] = tick
        checks.append(check)
        # Other builds remain visible as mismatches but cannot conflict with this run.
        if row["run"] is not None and all(
            row[key] is not None and row[key] == request["trace"][key] for key in scope
        ):
            by_run.setdefault(row["run"], set()).add(tuple(row.values()))
        if check["status"] == "candidate":
            candidates.append(row)

    conflicts = sorted(run for run, records in by_run.items() if len(records) > 1)
    if uncertain or request["missing"]["trace"]:
        status = "unknown"
        candidates = []
    elif not checks:
        status = "no-snapshot"
    elif request["trace"]["run"] in conflicts:
        status = "conflict"
    elif candidates:
        status = "candidate"
    elif any(check["status"] == "unknown" for check in checks):
        status = "unknown"
    else:
        status = "mismatch"
    result = dict(status=status, trace=request["trace"], missing_trace=request["missing"]["trace"],
                  checks=checks, candidates=candidates, conflicts=conflicts)
    if uncertain:
        result["reason"] = "invalid-cutoff" if type(known_at) is not int else "missing-analysis-time"
    return result


def compare_analysis_runs(scope, analyses, *, organization, before, after,
                          require_artifact_digest=False, known_at=None,
                          before_known_at=None, after_known_at=None,
                          before_known_since=None, after_known_since=None,
                          run_grants=_PREAUTHORIZED, analysis_source=_ALL_ANALYSIS_SOURCES,
                          before_source=_ALL_ANALYSIS_SOURCES,
                          after_source=_ALL_ANALYSIS_SOURCES,
                          before_target_at=_ALL_ANALYSIS_TARGETS,
                          after_target_at=_ALL_ANALYSIS_TARGETS,
                          before_collected_at=_ALL_ANALYSIS_COLLECTIONS,
                          after_collected_at=_ALL_ANALYSIS_COLLECTIONS,
                          before_index_digest=_ALL_INDEX_DIGESTS,
                          after_index_digest=_ALL_INDEX_DIGESTS,
                          before_analyzer_version=_ALL_ANALYZER_VERSIONS,
                          after_analyzer_version=_ALL_ANALYZER_VERSIONS,
                          before_schema_version=_ALL_SCHEMA_VERSIONS,
                          after_schema_version=_ALL_SCHEMA_VERSIONS,
                          before_config=_ALL_CONFIGS, after_config=_ALL_CONFIGS):
    """Compare named runs, optionally through an inclusive integer known_at tick.

    Each run uses the earlier of known_at and its own inclusive integer
    before_known_at or after_known_at. None supplies no additional limit.
    Each optional before_known_since or after_known_since excludes ticks
    through that integer and requires a later effective cutoff for its run.
    The tick controls visibility only. Repeated collection of an identical
    record does not create a conflict. Optional analysis_source requires
    an exact nonblank string match on both runs. Optional before_source
    and after_source further restrict their respective runs by the same rule.
    Optional before_target_at and after_target_at match target_at, while
    before_collected_at and after_collected_at match collected_at.
    Each side's optional index_digest, analyzer_version, schema_version and config
    filters must match the same record before conflict and time checks. Each filter
    requires an exact nonblank string independently of the visibility cutoffs.
    Comparing a run to itself requires two distinct explicit configurations.

    Omit run_grants only for preauthorized inputs. Supply a current set or
    frozenset of (org, environment, service, repository, commit, build, module,
    method, run) tuples on every read. Both runs must be granted.
    """
    if not (isinstance(organization, str) and organization.strip()
            and scope and scope.get("org") == organization):
        return {"status": "restricted"}
    requested = compare_observation(scope, None)["trace"]
    missing = [key for key in _METHOD_SCOPE if requested[key] is None]
    missing.extend(key for key, run in (("before", before), ("after", after))
                   if not isinstance(run, str) or not run.strip())
    if run_grants is not _PREAUTHORIZED:
        if any(not _granted(requested, run, run_grants) for run in (before, after)):
            return {"status": "restricted"}
    if missing or (before == after and (
            not all(isinstance(value, str) and value.strip()
                    for value in (before_config, after_config))
            or before_config == after_config)):
        return {"status": "unknown", "missing": missing, "changes": {}}

    windows = {}
    for side, limit, since in (("before", before_known_at, before_known_since),
                               ("after", after_known_at, after_known_since)):
        bounds = [tick for tick in (known_at, limit) if tick is not None]
        if any(type(tick) is not int for tick in bounds):
            return {"status": "unknown", "reason": "invalid-cutoff", "changes": {}}
        cutoff = min(bounds, default=None)
        if since is not None and (type(since) is not int or cutoff is None or since >= cutoff):
            return {"status": "unknown", "reason": "invalid-cutoff", "changes": {}}
        windows[side] = since, cutoff

    runs = {"before": [], "after": []}
    undated = set()
    for row in analyses:
        if row and row.get("org") == organization and row.get("run") in (before, after):
            if run_grants is not _PREAUTHORIZED and any(
                row.get(key) != requested[key] for key in _METHOD_SCOPE
            ):
                continue
            is_before = row["run"] == before and (
                before != after or row.get("config") == before_config)
            side = "before" if is_before else "after"
            config = before_config if is_before else after_config
            if config is not _ALL_CONFIGS and not (
                    isinstance(config, str) and config.strip() and row.get("config") == config):
                continue
            source = before_source if is_before else after_source
            target = before_target_at if is_before else after_target_at
            collected = before_collected_at if is_before else after_collected_at
            digest = before_index_digest if is_before else after_index_digest
            version = before_analyzer_version if is_before else after_analyzer_version
            schema = before_schema_version if is_before else after_schema_version
            if not ((digest is _ALL_INDEX_DIGESTS or (
                        isinstance(digest, str) and digest.strip()
                        and row.get("index_digest") == digest))
                    and (version is _ALL_ANALYZER_VERSIONS or (
                        isinstance(version, str) and version.strip()
                        and row.get("analyzer_version") == version))
                    and (schema is _ALL_SCHEMA_VERSIONS or (
                        isinstance(schema, str) and schema.strip()
                        and row.get("schema_version") == schema))
                    and _matches_analysis_source(row, analysis_source)
                    and _matches_analysis_source(row, source)
                    and _matches_analysis_target(row, target)
                    and _matches_analysis_collection(row, collected)):
                continue
            since, cutoff = windows[side]
            tick = row.get("known_at") if cutoff is not None else None
            if type(tick) is int and (tick > cutoff or (since is not None and tick <= since)):
                continue
            check = compare_observation(scope, row, require_artifact_digest=require_artifact_digest)
            record = check["analysis"]
            if cutoff is not None and type(tick) is not int:
                if all(record[key] in (None, requested[key]) for key in _METHOD_SCOPE):
                    undated.add(side)
                continue
            runs[side].append(record)

    def select(side, run):
        matches = {}
        status = "no-snapshot"
        for row in runs[side]:
            if any(row[key] is None for key in _METHOD_SCOPE):
                status = "unknown"
            elif all(row[key] == requested[key] for key in _METHOD_SCOPE):
                matches[tuple(row.values())] = row
            elif status == "no-snapshot":
                status = "mismatch"
        if len(matches) > 1:
            return {"run": run, "status": "conflict", "records": list(matches.values())}
        if side in undated:
            return {"run": run, "status": "unknown", "reason": "missing-analysis-time"}
        if not matches:
            return {"run": run, "status": status}
        record = next(iter(matches.values()))
        missing = [key for key, value in record.items() if value is None]
        return dict(run=run, status="unknown" if missing else "candidate",
                    record=record, missing=missing)

    left, right = select("before", before), select("after", after)
    result = dict(before=left, after=right, changes={})
    if undated:
        result["reason"] = "missing-analysis-time"
    for status in ("conflict", "unknown", "mismatch", "no-snapshot"):
        if status in (left["status"], right["status"]):
            return dict(result, status=status)
    if require_artifact_digest and left["record"]["artifact_digest"] != right["record"]["artifact_digest"]:
        return dict(result, status="mismatch", differences=["artifact_digest"])
    for key in ("index_digest", "analyzer_version", "schema_version", "config"):
        old, new = left["record"][key], right["record"][key]
        if old != new:
            result["changes"][key] = {"before": old, "after": new}
    return dict(result, status="compared")


def compare_request_changes(before, after, *, organization, run_grants):
    """Compare two bounded batches of observed traces for one route template.

    Each batch must already be selected for one build and analysis identity.
    Use an opaque route (including the verb), never a raw request URL. Absence
    from a batch does not establish code deletion or complete trace coverage.
    """
    if not all(isinstance(batch, (tuple, list)) and batch for batch in (before, after)):
        return {"status": "unknown", "reason": "missing-observations"}
    if any(len(batch) > 256 for batch in (before, after)):
        return {"status": "partial", "reason": "batch-limit"}
    if not isinstance(organization, str) or not organization.strip():
        return {"status": "restricted"}

    scope = ("org", "environment", "service", "repository", "route")
    version = ("commit", "build", "run", "index_digest", "analyzer_version",
               "schema_version", "config")
    snapshots = []
    for batch in (before, after):
        methods = {}
        identity = None
        for row in batch:
            if not isinstance(row, dict) or row.get("org") != organization or not _granted(
                    row, row.get("run"), run_grants):
                return {"status": "restricted"}
            if not all(isinstance(row.get(key), str) and 0 < len(row[key]) <= 256
                       and row[key].strip() for key in _FIELDS + ("route",)):
                return {"status": "unknown", "reason": "incomplete-trace"}
            current = {key: row[key] for key in scope + version}
            if identity is not None and current != identity:
                return {"status": "mismatch", "reason": "mixed-batch"}
            identity = current
            methods.setdefault((row["module"], row["method"]), set()).add(row["source"])
        snapshots.append((identity, methods))

    (left, old), (right, new) = snapshots
    if any(left[key] != right[key] for key in scope):
        return {"status": "mismatch", "reason": "different-scope"}
    if left["build"] == right["build"]:
        return {"status": "mismatch", "reason": "same-build"}

    def observations(methods, other):
        return [{"module": module, "method": method, "sources": sorted(methods[module, method])}
                for module, method in sorted(methods.keys() - other.keys())]

    return {"status": "compared", "before": left, "after": right,
            "newlyObserved": observations(new, old),
            "noLongerObserved": observations(old, new)}


def compare_observation_upgrade(requests, analyses, *, scope, before, after, known_at,
                                request_grants, run_grants):
    """Compare one authorized runtime sample against two pinned analysis publications.

    Resolve a request's method checks by observed_method_id in the corresponding
    run's method_evidence. See observation_upgrade for the full comparison contract.
    """
    from .observation_upgrade import compare_upgrade

    return compare_upgrade(requests, analyses, scope=scope, before=before, after=after,
                           known_at=known_at, request_grants=request_grants, run_grants=run_grants)
