"""Closed profile of the local history reader. All joins use pinned source IDs."""
from __future__ import annotations

import re
from collections.abc import Mapping

from .catalog import _timestamp
from .history import ServiceHistoryReader, _copy, _id, _status

PROFILE = "jjamtong.history-public-record.v1"
_ORIGINS = ("local-collector", "local-declaration", "git-provider", "build-provider", "analysis-provider",
            "trace-provider")
_VERSION = re.compile(r"(?:[a-z][a-z0-9-]{0,24}-)?v[0-9]{1,8}(?:\.[0-9]{1,8}){0,3}|[0-9a-f]{64}")
_SHA = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")
_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
_DATES = {"observedAt": "OBSERVED_AT_UNKNOWN", "recordedAt": "RECORDED_AT_UNKNOWN",
          "knownAt": "KNOWN_AT_UNKNOWN", "effectiveFrom": "EFFECTIVE_FROM_UNKNOWN",
          "effectiveTo": "EFFECTIVE_TO_UNKNOWN"}


def _require(valid):
    if not valid:
        raise ValueError("UNSUPPORTED_HISTORY_PUBLIC_EXTENSION")


def _metadata(record, fields, *, catalog=False):
    _require(isinstance(record, Mapping))
    if not catalog:
        _require(set(record) == {"status", "provenance", *fields})
    status = _status(record["status"])
    _require(len(status["reasons"]) <= 32 and all(_CODE.fullmatch(r) for r in status["reasons"]))
    _require(status["state"] == "AVAILABLE" or status["reasons"])
    p = record["provenance"]
    _require(isinstance(p, Mapping) and set(p) == {"origin", "reasons", "version", *_DATES})
    _require(p["origin"] in _ORIGINS)
    version = p["version"]
    if catalog:
        _require(isinstance(version, Mapping) and set(version) == {"catalogRevision"})
        if version["catalogRevision"] is not None:
            _id(version["catalogRevision"])
        version = version["catalogRevision"]
    elif version is not None:
        _require(isinstance(version, str) and _VERSION.fullmatch(version))
    reasons = p["reasons"]
    _require(isinstance(reasons, tuple) and len(reasons) <= 8 and
             all(isinstance(r, str) for r in reasons) and len(reasons) == len(set(reasons)))
    required = set() if version is not None else {"VERSION_UNKNOWN"}
    times = {}
    for name, missing in _DATES.items():
        if p[name] is None:
            if name == "effectiveTo" and "EFFECTIVE_TO_OPEN" in reasons:
                missing = "EFFECTIVE_TO_OPEN"
            elif name.startswith("effective") and p["effectiveFrom"] is None and p["effectiveTo"] is None:
                for pair in ("EFFECTIVE_TIME_UNKNOWN", "EFFECTIVE_INTERVAL_UNKNOWN"):
                    if pair in reasons:
                        missing = pair
            required.add(missing)
        else:
            times[name] = _timestamp(p[name], missing, reasons)
    _require(required == set(reasons))
    if "effectiveFrom" in times and "effectiveTo" in times:
        _require(times["effectiveFrom"] <= times["effectiveTo"])


def _dto(item, *, keys=None, **relations):
    record = {k: _copy(item[k]) for k in (keys if keys is not None else item.keys())
              if k not in ("status", "provenance", "artifacts", "entries")}
    status = _copy(item["status"])
    if status["state"] == "AVAILABLE" and (item["provenance"]["version"] is None or any(
            "VERSION_UNKNOWN" in a["status"]["reasons"] for a in relations.get("artifacts", []))):
        status = {"state": "UNRESOLVED", "reasons": ["VERSION_UNKNOWN"]}
    return {"schema": PROFILE, "record": dict(record, **relations),
            "status": status, "provenance": _copy(item["provenance"])}


class PublicHistoryReader(ServiceHistoryReader):
    """Select one exact catalog link per change, even in a shared repository."""
    public_profile = PROFILE

    def __init__(self, catalog, history, analysis):
        super().__init__(catalog, history, analysis)
        for source in (catalog, history, analysis):
            reasons = source.status["reasons"]
            _require(len(reasons) <= 32 and all(_CODE.fullmatch(r) for r in reasons))
        for records in (catalog.services, catalog.links, catalog.repositories):
            for item in records.values():
                _metadata(item, (), catalog=True)
        for change in history.changes.values():
            fields = {"changeId", "kind", "repositoryId", "serviceRepositoryLinkId", "commitSha"}
            if change["kind"] == "PR":
                fields.add("integration")
                link = change["integration"]
                if link is None:
                    _require(change["status"]["state"] in ("UNRESOLVED", "AUTHORIZATION_RESTRICTED"))
                else:
                    _require(isinstance(link, Mapping) and set(link) == {"strategy", "headSha", "baseSha", "resultSha"})
                    _require(link["strategy"] in ("MERGE", "SQUASH", "REBASE") and
                             all(_SHA.fullmatch(link[k]) for k in ("headSha", "baseSha", "resultSha")))
                    _require(link["resultSha"] == change["commitSha"])
            else:
                _require(change["kind"] == "COMMIT")
            _metadata(change, fields)
            _require(_SHA.fullmatch(change["commitSha"]))
            link = catalog.links[change["serviceRepositoryLinkId"]]
            _require(change["repositoryId"] == link["repositoryId"])
        for build in history.builds.values():
            _metadata(build, {"buildId", "repositoryId", "changeId", "artifacts"})
            artifacts = set()
            for artifact in build["artifacts"]:
                _metadata(artifact, {"artifactId", "sha256", "moduleId"})
                _id(artifact["moduleId"])
                _require(artifact["artifactId"] not in artifacts)
                artifacts.add(artifact["artifactId"])
        for trace in history.traces.values():
            _metadata(trace, {"traceRef", "buildId", "analysisRunId", "indexSha256", "traceLogRef"})
            if trace["traceLogRef"] is not None:
                _id(trace["traceLogRef"])
        for run in analysis.analyses.values():
            refs = ("buildGraphRef", "buildSbomRef", "buildLogRef")
            _metadata(run, {"analysisRunId", "buildId", "indexSha256", "entries", *refs})
            for key in refs:
                if run[key] is not None:
                    _id(run[key])
            modules = {a["moduleId"] for a in history.builds[run["buildId"]]["artifacts"]}
            _require(isinstance(run["entries"], tuple))
            entries = set()
            for entry in run["entries"]:
                _metadata(entry, {"entryId", "moduleId", "apiId", "methodId"})
                _require(entry["moduleId"] in modules)
                _require(_id(entry["entryId"]) not in entries)
                entries.add(entry["entryId"])
                _id(entry["methodId"])
                if entry["apiId"] is not None:
                    _id(entry["apiId"])

    def _parents(self, change):
        link = self.catalog.links[change["serviceRepositoryLinkId"]]
        return [self.catalog.status, self.history.status, self.catalog.services[link["serviceId"]],
                link, self.catalog.repositories[link["repositoryId"]], change]

    def _guard(self, rows):
        if self._restricted(*rows):
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        for row in rows:
            state = row.get("status", row)
            if state["state"] != "AVAILABLE":
                return self._response([], state["state"], list(state["reasons"]))
            if row.get("trust") in ("UNKNOWN", "CONFLICTING"):
                return self._response([], "UNRESOLVED", ["LINK_NOT_VERIFIED"])
            p = row.get("provenance")
            if p and (p["version"] is None or isinstance(p["version"], Mapping)
                      and p["version"].get("catalogRevision") is None):
                return self._response([], "UNRESOLVED", ["VERSION_UNKNOWN"])
        return None

    def services(self):
        items = [self.catalog.services[k] for k in sorted(self.catalog.services)]
        return self._guard([self.catalog.status, *items]) or self._response(
            [_dto(i, keys=("serviceId",)) for i in items], "AVAILABLE", [])

    def changes_for_service(self, service_id):
        service = self.catalog.services.get(service_id)
        if service is None:
            return self._guard([self.catalog.status]) or self._response([], "MISSING", ["SERVICE_NOT_FOUND"])
        links = {k: l for k, l in self.catalog.links.items() if l["serviceId"] == service_id}
        items = [c for c in self.history.changes.values() if c["serviceRepositoryLinkId"] in links]
        parents = [self.catalog.status, self.history.status, service, *links.values(),
                   *(self.catalog.repositories[l["repositoryId"]] for l in links.values())]
        if self._restricted(*items):
            return self._response([], "AUTHORIZATION_RESTRICTED", [])
        failure = self._guard(parents)
        if failure:
            return failure
        if not links:
            return self._response([], "MISSING", ["NO_EXPLICIT_REPOSITORY_LINK"])
        return self._response([
            _dto(c, link=_dto(links[c["serviceRepositoryLinkId"]],
                              keys=("serviceRepositoryLinkId", "serviceId", "repositoryId", "trust")))
            for c in sorted(items, key=lambda c: c["changeId"])], "AVAILABLE", [])

    def builds_for_change(self, change_id):
        result = super().builds_for_change(change_id)
        if result["status"]["state"] == "AUTHORIZATION_RESTRICTED" or change_id not in self.history.changes:
            result["items"] = []
            return result
        failure = self._guard(self._parents(self.history.changes[change_id]))
        if failure:
            return failure
        result["items"] = [_dto(b, artifacts=[_dto(a) for a in b["artifacts"]]) for b in result["items"]]
        return result

    def _build_scope(self, build):
        change = self.history.changes[build["changeId"]]
        return [*self._parents(change), self.analysis.status, build, *build["artifacts"]]

    def analyses_for_build(self, build_id):
        result = super().analyses_for_build(build_id)
        build = self.history.builds.get(build_id)
        if not build or result["status"]["state"] == "AUTHORIZATION_RESTRICTED":
            return result
        failure = self._guard(self._build_scope(build))
        if failure:
            return failure
        result["items"] = [_dto(a) for a in result["items"]]
        return result

    def entries_for_analysis(self, run_id):
        run = self.analysis.analyses.get(run_id)
        if not run:
            return self._guard([self.catalog.status, self.history.status, self.analysis.status]) or self._response(
                [], "MISSING", ["ANALYSIS_NOT_FOUND"])
        build = self.history.builds[run["buildId"]]
        failure = self._guard([*self._build_scope(build), run, *run["entries"]])
        if failure:
            return failure
        return self._response([_dto(e, analysisRunId=run_id, indexSha256=run["indexSha256"], buildId=run["buildId"])
                               for e in sorted(run["entries"], key=lambda e: e["entryId"])], "AVAILABLE", [])

    def trace(self, trace_ref):
        result = super().trace(trace_ref)
        item = self.history.traces.get(trace_ref)
        if item is None or result["status"]["state"] == "AUTHORIZATION_RESTRICTED":
            return result
        build = self.history.builds.get(item["buildId"])
        run = self.analysis.analyses.get(item["analysisRunId"])
        related = []
        if build:
            related.extend(self._build_scope(build))
        if run:
            related.extend([*self._build_scope(self.history.builds[run["buildId"]]), run])
        failure = self._guard([*related, item])
        if failure:
            return failure
        result["items"] = [_dto(row) for row in result["items"]]
        return result
