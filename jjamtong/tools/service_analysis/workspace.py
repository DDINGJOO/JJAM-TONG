"""Immutable source snapshots and conservative static comparison."""
from collections import Counter, defaultdict, deque
from functools import cached_property
from heapq import nsmallest
import json
from pathlib import Path
import re

from .catalog import _constant, _pairs
from .collect import provenance_sha256

REASON_CODES = frozenset(("SOURCE_DECLARATION", "EXTERNAL_DECLARATION", "DEFERRED_LAMBDA", "AMBIGUOUS_SOURCE_DECLARATION", "SOURCE_DECLARATION_NOT_INDEXED", "UNRESOLVED_SYMBOL", "UNSUPPORTED_RESOLUTION", "ANALYZER_EXCEPTION"))
COMPARISON_LIMITATIONS = {"MISSING_FINGERPRINT": "A required hash-only fingerprint is missing; unchanged is not proven.", "MISSING_PROVENANCE": "A required collection provenance identity is missing; unchanged is not proven.", "PARSE_FAILURE": "A source file did not parse completely; declarations and calls may be unknown.", "FIELD_OR_CONSTANT_CHANGE": "A field or constant changed outside a callable fingerprint; route impact is unknown.", "REPOSITORY_MISMATCH": "Snapshots have different repository provenance and are not comparable.", "POLICY_MISMATCH": "Snapshots have different collection policy provenance and are not comparable.", "CLASSPATH_MISMATCH": "Snapshots have different explicit classpath content identities and are not comparable."}
CALL_RESOLUTIONS = {
    "SOURCE_DECLARATION": "SOURCE_DECLARATION",
    "EXTERNAL_DECLARATION": "EXTERNAL_DECLARATION",
    "DEFERRED_LAMBDA": "DEFERRED_LAMBDA",
    "AMBIGUOUS_SOURCE_DECLARATION": "AMBIGUOUS",
}
# SourceIndex records one diagnostic for each call without a source edge.
CALL_DIAGNOSTIC_CODES = {
    "EXTERNAL_DECLARATION": "EXTERNAL_BOUNDARY",
    "DEFERRED_LAMBDA": "LAMBDA_CALL_OMITTED",
    "AMBIGUOUS_SOURCE_DECLARATION": "AMBIGUOUS_SOURCE_DECLARATION",
    "SOURCE_DECLARATION_NOT_INDEXED": "SOURCE_DECLARATION_NOT_INDEXED",
    "UNRESOLVED_SYMBOL": "UNRESOLVED_CALL",
    "UNSUPPORTED_RESOLUTION": "UNRESOLVED_CALL",
    "ANALYZER_EXCEPTION": "UNRESOLVED_CALL",
}
CALLSITE_ID = re.compile(r"([a-f0-9]{64}):call:([1-9][0-9]*):[1-9][0-9]*")


class UnsupportedSourceSchema(ValueError):
    pass


class RouteConflict(ValueError):
    pass


def _call_site(record):
    """Read the location and ordered guard evidence shared by calls and edge sites."""
    line, conditions = record["line"], record["conditions"]
    if type(line) is not int or line <= 0 or not isinstance(conditions, list):
        raise ValueError("Invalid callsite location")
    guards = []
    for guard in conditions:
        if not isinstance(guard, dict) or guard.keys() != {"kind", "expression", "branch", "line"}:
            raise ValueError("Invalid callsite guard")
        kind, expression, branch, guard_line = (guard[key] for key in ("kind", "expression", "branch", "line"))
        if (not isinstance(kind, str) or not kind or not isinstance(branch, str) or not branch
                or not isinstance(expression, str) or type(guard_line) is not int or guard_line <= 0):
            raise ValueError("Invalid callsite guard")
        guards.append((kind, expression, branch, guard_line))
    return line, tuple(guards)


def _captured_source_policy(provenance):
    capture = provenance.get("inputCapture")
    if (not isinstance(capture, dict)
            or set(capture) != {"mode", "digestAlgorithm", "entryCount", "totalBytes", "manifestSha256"}
            or capture["mode"] != "PRIVATE_STAGED_SELECTED_JAVA_V1" or capture["digestAlgorithm"] != "SHA-256"
            or not isinstance(capture["manifestSha256"], str)
            or not re.fullmatch(r"[0-9a-f]{64}", capture["manifestSha256"])
            or not all(type(capture[key]) is int and capture[key] >= 0 for key in ("entryCount", "totalBytes"))):
        return None
    # Verify the original v1 fingerprint before excluding source bytes from the policy comparison.
    identity = {key: provenance.get(key) for key in (
        "javaVersion", "parser", "typePolicy", "parsePolicy", "guardPolicy", "snapshotPolicy",
        "analyzerImplementationSha256", "launcherImplementationSha256", "launcherParsePolicy",
        "classpathContentFingerprintSha256", "sourceLayoutFingerprintSha256", "collectionBudgets", "inputCapture",
    )}
    if (any(value is None for key, value in identity.items() if key != "sourceLayoutFingerprintSha256")
            or provenance_sha256(identity) != provenance.get("comparisonProvenanceFingerprintSha256")):
        return None
    identity["inputCapture"] = {key: capture[key] for key in ("mode", "digestAlgorithm")}
    return provenance_sha256(identity)


class Snapshot:
    def __init__(self, filename, version):
        path = Path(filename)
        if path.stat().st_size > 256 * 1024 * 1024: raise ValueError("Source snapshot exceeds local input budget")
        self._initialize(json.loads(path.read_text(encoding="utf-8")), version)

    @classmethod
    def from_bytes(cls, payload, version, *, validate_routes=True):
        """Build a snapshot from a caller-captured, bounded immutable payload."""
        if type(payload) is not bytes or len(payload) > 256 * 1024 * 1024:
            raise ValueError("Source snapshot exceeds local input budget")
        snapshot = cls.__new__(cls)
        snapshot._initialize(json.loads(payload, object_pairs_hook=_pairs, parse_constant=_constant), version,
                             validate_routes=validate_routes)
        return snapshot

    def _initialize(self, data, version, *, validate_routes=True):
        self.data = data
        if not isinstance(self.data, dict) or self.data.get("schema") != "jjamtong.service-source.v1": raise UnsupportedSourceSchema("Unsupported source snapshot schema")
        methods, edges = data["methods"], data["edges"]
        calls = data.get("calls", [])  # Older publications did not include callsites.
        if not all(isinstance(records, list) for records in (methods, calls, edges)):
            raise ValueError("Invalid source graph inventory")
        self.version = version; self.index = {m["id"]: dict(m) for m in methods}
        if len(self.index) != len(methods): raise ValueError("Duplicate source method identity")
        self.keys = {mid: self.method_key(m) for mid, m in self.index.items()}
        if len(set(self.keys.values())) != len(self.keys): raise ValueError("Duplicate semantic method identity")
        self.by_key = {key: mid for mid, key in self.keys.items()}; self.outgoing = defaultdict(list); self.incoming = defaultdict(set); self.calls = defaultdict(list)
        self.fields = {field.get("key"): field.get("fingerprintSha256") for field in self.data.get("fields", [])}
        for call in calls:
            if call["source"] not in self.index: raise ValueError("Dangling callsite source")
            self.calls[call["source"]].append(call)
        incoming_occurrences = Counter()
        for edge in edges:
            if edge["source"] not in self.index or edge["target"] not in self.index: raise ValueError("Dangling source edge")
            self.outgoing[edge["source"]].append(edge); self.incoming[edge["target"]].add(edge["source"])
            incoming_occurrences[edge["target"]] += 1
        endpoints = self.data.get("endpoints")
        if not isinstance(endpoints, list):
            endpoints = []
        self.handlers = {route["handlerId"] for route in endpoints
                         if isinstance(route, dict) and isinstance(route.get("handlerId"), str)
                         and route["handlerId"] in self.index}
        self.method_edge_counts_match = True
        for mid, method in self.index.items():
            # The collector counts every occurrence, including repeat calls from the same method.
            incoming, outgoing = method.get("incoming"), method.get("outgoing")
            outgoing_count = len(self.outgoing[mid])
            if (type(incoming) is not int or incoming != incoming_occurrences[mid]
                    or type(outgoing) is not int or outgoing != outgoing_count):
                self.method_edge_counts_match = False
            method["incoming"], method["outgoing"] = len(self.incoming[mid]), outgoing_count
            reasons = list(method.get("noiseReasons", []))
            if method["kind"] == "constructor" and "constructor" not in reasons: reasons.append("constructor")
            if not method["incoming"] and not method["outgoing"] and mid not in self.handlers: reasons.append("isolated-non-route")
            method["noiseReasons"] = reasons
        self.methods = sorted(self.index.values(), key=lambda m: (m["className"],m["name"],m["signature"],m["id"]))
        if validate_routes:
            _ = self.routes  # Preserve eager validation for route workspace consumers.

    @cached_property
    def classes(self):
        # This inventory describes classes with collected methods, not every Java type.
        classes = {}
        for method in self.methods:
            key = (method.get("module", ""), method["className"])
            item = classes.setdefault(key, {"module": key[0], "className": key[1],
                                            "methodCount": 0, "privateMethodCount": 0, "endpointCount": 0})
            item["methodCount"] += 1
            item["privateMethodCount"] += method.get("visibility") == "private"
        for route in self.routes:
            key = (route["module"], route.get("controller", ""))
            if key in classes:
                classes[key]["endpointCount"] += 1
        return [classes[key] for key in sorted(classes)]

    def _group_routes(self, *, for_static_links=False):
        endpoints = self.data.get("endpoints")
        if not isinstance(endpoints, list):
            if for_static_links:
                return {}, {"ROUTE_EVIDENCE_INVALID"}
            raise ValueError("Invalid source route inventory")
        groups = defaultdict(dict)
        gaps = set()
        literal_handlers = {}
        for route in endpoints:
            if (not isinstance(route, dict)
                    or not all(isinstance(route.get(field), str) and route[field]
                               for field in ("id", "module", "path", "httpMethod"))
                    or not isinstance(route.get("controller", ""), str)
                    or (route.get("handlerId") is not None and not isinstance(route["handlerId"], str))):
                if for_static_links:
                    gaps.add("ROUTE_EVIDENCE_INVALID")
                    continue
                raise ValueError("Invalid source route identity")
            handler_id = route.get("handlerId")
            key = self.route_key(route)
            if for_static_links:
                handler = self.index.get(handler_id)
                if (route.get("resolution") not in ("literal", "unresolved")
                        or handler is None or handler.get("module") != route["module"]):
                    gaps.add("ROUTE_EVIDENCE_INVALID")
                    continue
                if route["resolution"] == "unresolved":
                    gaps.add("UNRESOLVED_ROUTE")
                elif literal_handlers.setdefault(key, handler_id) != handler_id:
                    gaps.add("ROUTE_CONFLICT_UNRESOLVED")
            declarations = groups[key]
            # Normalized aliases for one declaration can produce identical rows.
            if declarations.setdefault(handler_id, route) != route:
                gaps.add("ROUTE_CONFLICT_UNRESOLVED")
        return groups, gaps

    @cached_property
    def routes(self):
        groups, gaps = self._group_routes()
        if gaps or any(len(declarations) > 1 for declarations in groups.values()):
            raise RouteConflict("Duplicate semantic route identity")
        return sorted((route for declarations in groups.values() for route in declarations.values()),
                      key=lambda r: (r["module"], r["path"], r["httpMethod"], r.get("controller", ""), r["id"]))

    @cached_property
    def raw_route_counts_match(self):
        """Compare producer counts with raw records, including normalized aliases."""
        endpoints = self.data.get("endpoints")
        metrics = self.data.get("metrics")
        modules = self.data.get("modules")
        if not isinstance(metrics, dict) or not isinstance(modules, list):
            return False
        published_count = metrics.get("routeCount")
        if (not isinstance(endpoints, list) or type(published_count) is not int
                or published_count != len(endpoints)):
            return False
        observed = Counter()
        for route in endpoints:
            if not isinstance(route, dict) or not isinstance(route.get("module"), str):
                return False
            observed[route["module"]] += 1
        declared = set()
        for row in modules:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str):
                return False
            module, count = row["id"], row.get("routes")
            if module in declared or type(count) is not int or count != observed[module]:
                return False
            declared.add(module)
        return observed.keys() <= declared

    def static_route_gaps(self):
        _, gaps = self._group_routes(for_static_links=True)
        if not self.raw_route_counts_match:
            gaps.add("ROUTE_EVIDENCE_INVALID")
        return gaps

    @staticmethod
    def method_key(m): return tuple(str(m.get(k,"")) for k in ("module","className","name","signature","path"))
    @staticmethod
    def route_key(r): return tuple(str(r.get(k,"")) for k in ("module","httpMethod","path","controller"))
    def edge_keys(self): return {(self.keys[e["source"]],self.keys[e["target"]]) for e in self.data["edges"]}
    def identity(self):
        service=self.data.get("service",{}); return {k:service.get(k) for k in ("name","revision","sourceSha256","capturedAt","scope")}

class SourceWorkspace:
    def __init__(self, filename, baseline=None):
        self._initialize(Snapshot(filename,"current"), Snapshot(baseline,"baseline") if baseline else None)

    @classmethod
    def from_bytes(cls, current_payload, baseline_payload=None, *, validate_routes=True):
        """Initialize the normal workspace state from captured snapshot bytes only.

        Method-graph callers can load the graph independently of route validation.
        Subclasses that use the base workspace state may call this constructor;
        subclasses with additional initialization must initialize that state themselves.
        """
        workspace = cls.__new__(cls)
        current = Snapshot.from_bytes(current_payload, "current", validate_routes=validate_routes)
        baseline = None
        if baseline_payload is not None:
            baseline = Snapshot.from_bytes(baseline_payload, "baseline", validate_routes=validate_routes)
        workspace._initialize(current, baseline)
        return workspace

    def _initialize(self, current, baseline):
        self.current, self.baseline = current, baseline
        self.data,self.index=self.current.data,self.current.index; self._comparison=self._build_comparison(); self._statuses=None

    def _call_diagnostic_counts(self):
        diagnostics = self.current.data.get("diagnostics")
        if not isinstance(diagnostics, dict):
            raise ValueError("Missing or invalid call diagnostics")
        counts = {}
        for method, entries in diagnostics.items():
            if method not in self.current.index or not isinstance(entries, list):
                raise ValueError("Invalid method call diagnostics")
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ValueError("Invalid call diagnostic")
                code, count = entry.get("code"), entry.get("count")
                if (not isinstance(code, str) or type(count) is not int or count <= 0
                        or (method, code) in counts):
                    raise ValueError("Invalid call diagnostic count")
                counts[method, code] = count
        return counts

    def static_service_links(self, service, module_services, module_roots, limit):
        """Project direct, source-resolved method edges through an authorized module mapping."""
        if not self.current.method_edge_counts_match:
            raise ValueError("Published method counts disagree with source edges")
        for method_id, method in self.current.index.items():
            roots = module_roots[method["module"]]
            path = method["path"]
            if (not re.fullmatch(r"[a-f0-9]{64}", method_id)
                    or "\\" in path or "\x00" in path or not path.endswith(".java")
                    or any(part in ("", ".", "..", ".git") for part in path.split("/"))
                    or not any(path.startswith(root + "/") for root in roots)):
                raise ValueError("Method outside explicit source layout")

        reasons = Counter()
        site_balance = Counter()
        expected_diagnostics = Counter()
        method_call_ids = set()
        unresolved = 0
        for call in self.current.data["calls"]:
            source = call["source"]
            site = _call_site(call)
            call_id, expression = call["id"], call["expression"]
            position = CALLSITE_ID.fullmatch(call_id)
            if (position is None or position.groups() != (source, str(site[0]))
                    or call["path"] != self.current.index[source]["path"]
                    or not isinstance(expression, str) or not expression):
                raise ValueError("Invalid callsite identity")
            # Method calls use the name token. Scoped creations can share both
            # their start token and display text, so validate their counts below.
            if not expression.startswith("new "):
                if call_id in method_call_ids:
                    raise ValueError("Duplicate method callsite identity")
                method_call_ids.add(call_id)

            reason = call["resolutionReason"]
            resolution = CALL_RESOLUTIONS.get(reason, "UNRESOLVED")
            if reason not in REASON_CODES or call["resolution"] != resolution:
                raise ValueError("Invalid source resolution")
            reasons[reason] += 1
            # The collector includes ambiguity in this total and tracks deferred calls separately.
            unresolved += resolution in ("UNRESOLVED", "AMBIGUOUS")
            if reason == "SOURCE_DECLARATION":
                site_balance[source, call["target"], site] += 1
            else:
                if "target" in call:
                    raise ValueError("Unresolved call has a target")
                expected_diagnostics[source, CALL_DIAGNOSTIC_CODES[reason]] += 1
        metrics = self.current.data["metrics"]
        counts = metrics["resolutionReasonCounts"]
        expected_counts = {"callSiteCount": sum(reasons.values()), "unresolvedCallCount": unresolved,
                           "externalCallCount": reasons["EXTERNAL_DECLARATION"]}
        if (not isinstance(counts, dict) or any(type(count) is not int for count in counts.values())
                or dict(reasons) != counts or any(type(metrics.get(key)) is not int or metrics[key] != expected
                                                  for key, expected in expected_counts.items())):
            raise ValueError("Inconsistent callsite coverage")
        if self._call_diagnostic_counts() != expected_diagnostics:
            raise ValueError("Method diagnostics disagree with callsites")

        edges = set()
        published_edges = self.current.data["edges"]
        for edge in published_edges:
            sites = edge["sites"]
            if edge["kind"] != "source-resolved" or not isinstance(sites, list) or len(sites) != 1:
                raise ValueError("Invalid source edge site")
            source, target = edge["source"], edge["target"]
            # Several calls can share a line and guard context, so counts must balance.
            site_balance[source, target, _call_site(sites[0])] -= 1
            edges.add((source, target))
        if (any(site_balance.values()) or type(metrics["edgeCount"]) is not int
                or metrics["edgeCount"] != len(published_edges)):
            raise ValueError("Edges disagree with resolved callsites")

        def candidates():
            for source, target in edges:
                source_module = self.current.index[source]["module"]
                target_module = self.current.index[target]["module"]
                source_service, target_service = module_services[source_module], module_services[target_module]
                if source_service != target_service and service in (source_service, target_service):
                    yield source_service, target_service, source_module, target_module, source, target

        visible = nsmallest(limit + 1, candidates())
        fields = ("sourceServiceId", "targetServiceId", "sourceModuleId", "targetModuleId",
                  "sourceMethodId", "targetMethodId")
        gaps = set(reasons) - {"SOURCE_DECLARATION", "EXTERNAL_DECLARATION"}
        gaps.update(self.current.static_route_gaps())
        return ([dict(zip(fields, row), kind="STATIC_CANDIDATE") for row in visible[:limit]],
                gaps, len(visible) > limit)

    @staticmethod
    def _params(params, allowed):
        if set(params)-set(allowed): raise ValueError("Unsupported query field")
        if any(not isinstance(v,str) or len(v)>1500 for v in params.values()): raise ValueError("Invalid query string")
    @staticmethod
    def _number(params,name,default,low,high):
        value=params.get(name,str(default))
        if not value.isascii() or not value.isdigit() or not low<=int(value)<=high: raise ValueError("Invalid bounded integer")
        return int(value)
    def _build_comparison(self):
        counts={k:0 for k in ("added","modified","removed","impacted","unchanged","unknown")}
        if not self.baseline: return {"availability":"NOT_CONFIGURED","baseline":None,"current":self.current.identity(),"counts":counts,"limitations":[]}
        c,b=self.current,self.baseline; cp,bp=c.data.get("provenance",{}),b.data.get("provenance",{}); limits=[]
        if not cp.get("repositoryFingerprintSha256") or cp.get("repositoryFingerprintSha256")!=bp.get("repositoryFingerprintSha256"): limits.append(COMPARISON_LIMITATIONS["REPOSITORY_MISMATCH"])
        if not cp.get("collectionPolicyFingerprintSha256") or cp.get("collectionPolicyFingerprintSha256")!=bp.get("collectionPolicyFingerprintSha256"): limits.append(COMPARISON_LIMITATIONS["POLICY_MISMATCH"])
        classpath_c, classpath_b = cp.get("classpathContentFingerprintSha256"), bp.get("classpathContentFingerprintSha256")
        if not classpath_c or not classpath_b:
            limits.append(COMPARISON_LIMITATIONS["MISSING_PROVENANCE"])
        elif classpath_c != classpath_b:
            limits.append(COMPARISON_LIMITATIONS["CLASSPATH_MISMATCH"])
        provenance_c, provenance_b = cp.get("comparisonProvenanceFingerprintSha256"), bp.get("comparisonProvenanceFingerprintSha256")
        if not provenance_c or not provenance_b:
            limits.append(COMPARISON_LIMITATIONS["MISSING_PROVENANCE"])
        elif "inputCapture" in cp or "inputCapture" in bp:
            capture_policy = _captured_source_policy(cp)
            if capture_policy is None or capture_policy != _captured_source_policy(bp):
                limits.append(COMPARISON_LIMITATIONS["POLICY_MISMATCH"])
        elif provenance_c != provenance_b:
            limits.append(COMPARISON_LIMITATIONS["POLICY_MISMATCH"])
        if limits: return {"availability":"INCOMPATIBLE","baseline":b.identity(),"current":c.identity(),"counts":counts,"limitations":limits}
        common=set(c.by_key)&set(b.by_key); missing=any(not c.index[c.by_key[k]].get("fingerprintSha256") or not b.index[b.by_key[k]].get("fingerprintSha256") for k in common)
        field_collection_missing = "fields" not in c.data or "fields" not in b.data
        field_delta = c.fields != b.fields
        partial=missing or field_collection_missing or field_delta or bool(c.data.get("metrics",{}).get("failedFiles")) or bool(b.data.get("metrics",{}).get("failedFiles"))
        if missing or field_collection_missing: limits.append(COMPARISON_LIMITATIONS["MISSING_FINGERPRINT"])
        if field_delta: limits.append(COMPARISON_LIMITATIONS["FIELD_OR_CONSTANT_CHANGE"])
        if c.data.get("metrics",{}).get("failedFiles") or b.data.get("metrics",{}).get("failedFiles"): limits.append(COMPARISON_LIMITATIONS["PARSE_FAILURE"])
        modified={k for k in common if c.index[c.by_key[k]].get("fingerprintSha256") and b.index[b.by_key[k]].get("fingerprintSha256") and c.index[c.by_key[k]]["fingerprintSha256"]!=b.index[b.by_key[k]]["fingerprintSha256"]}
        delta=c.edge_keys()^b.edge_keys(); seeds={"current":set(),"baseline":set()}
        for version,snapshot in (("current",c),("baseline",b)):
            for key in modified| (set(snapshot.by_key)-set((b if version=="current" else c).by_key)):
                if key in snapshot.by_key: seeds[version].add(snapshot.by_key[key])
        for source,_target in delta:
            for version,snapshot in (("current",c),("baseline",b)):
                if source in snapshot.by_key: seeds[version].add(snapshot.by_key[source])
        return {"availability":"PARTIAL" if partial else "AVAILABLE","baseline":b.identity(),"current":c.identity(),"counts":counts,"limitations":limits,"modified":modified,"seeds":seeds}
    def _public_comparison(self):
        self._route_statuses()
        return {k:v for k,v in self._comparison.items() if k not in ("modified","seeds")}
    def comparison(self,params): self._params(params,()); return self._public_comparison()
    def summary(self,params):
        self._params(params, ())
        result = {key: self.data[key] for key in ("schema", "service", "limitations")}
        raw_route_counts_match = self.current.raw_route_counts_match
        metrics = dict(self.data["metrics"], methodBearingClassCount=len(self.current.classes))
        modules = self.data["modules"]
        if raw_route_counts_match:
            metrics["routeCount"] = len(self.current.routes)
            routes_by_module = Counter(route["module"] for route in self.current.routes)
            modules = [dict(module, routes=routes_by_module[module["id"]]) for module in modules]
        else:
            result["routeCountEvidence"] = {"availability": "INVALID", "reason": "ROUTE_EVIDENCE_INVALID"}
        result["metrics"] = metrics
        result["modules"] = modules
        result["provenance"] = self.data.get("provenance", {})
        diagnostics = self.data.get("fileDiagnostics", [])
        result["fileDiagnostics"] = diagnostics[:100]
        result["fileDiagnosticCount"] = len(diagnostics)
        result["resolutionReasonSummary"] = self._reason_summary(self.current, self.current.data.get("calls", []),
                                                                 "WHOLE_ANALYSIS_CALLSITES")
        result["comparison"] = self._public_comparison()
        return result
    def _snapshot(self,params,allowed):
        self._params(params,set(allowed)|{"version"}); version=params.get("version","current")
        if version=="current": return self.current
        if version=="baseline" and self.baseline: return self.baseline
        raise ValueError("Baseline snapshot is not configured")
    def _reason_summary(self,snapshot,calls,scope):
        metrics=snapshot.data.get("metrics",{})
        if "resolutionReasonCounts" not in metrics: return {"scope":scope,"countUnit":"CALLSITE","availability":"NOT_COLLECTED"}
        allcalls=snapshot.data.get("calls",[]); counts=metrics["resolutionReasonCounts"]
        if not isinstance(counts,dict) or any(k not in REASON_CODES or type(v) is not int or v<0 for k,v in counts.items()) or sum(counts.values())!=len(allcalls): return {"scope":scope,"countUnit":"CALLSITE","availability":"INVALID"}
        observed=defaultdict(int)
        for call in allcalls:
            reason=call.get("resolutionReason")
            if reason not in REASON_CODES: return {"scope":scope,"countUnit":"CALLSITE","availability":"INVALID"}
            observed[reason]+=1
        if dict(sorted(observed.items())) != dict(sorted(counts.items())):
            return {"scope":scope,"countUnit":"CALLSITE","availability":"INVALID"}
        reasons=[x.get("resolutionReason") for x in calls]
        if any(x is not None and x not in REASON_CODES for x in reasons): return {"scope":scope,"countUnit":"CALLSITE","availability":"INVALID"}
        scoped=defaultdict(int)
        for reason in reasons:
            if reason: scoped[reason]+=1
        result={"scope":scope,"countUnit":"CALLSITE","availability":"PARTIAL" if any(x is None for x in reasons) else "COLLECTED","counts":dict(sorted(scoped.items())),"callsiteCount":len(calls)}
        if any(x is None for x in reasons): result["missingReasonCallsiteCount"]=sum(x is None for x in reasons)
        return result

    @staticmethod
    def _method_search_snapshot(selected):
        """Describe parsing across the captured snapshot, regardless of the query module."""
        snapshot = {k: selected.data.get(k) for k in ("schema", "service", "metrics", "limitations")}
        snapshot["provenance"] = selected.data.get("provenance", {})
        failures = selected.data.get("fileDiagnostics", [])
        snapshot["fileDiagnosticCount"] = len(failures)
        module_ids = [module["id"] for module in selected.data.get("modules", [])]
        snapshot["moduleIds"] = module_ids[:100]
        snapshot["moduleCount"] = len(module_ids)

        failed_files = (snapshot["metrics"] or {}).get("failedFiles")
        known_count = type(failed_files) is int and failed_files >= 0
        if (known_count and failed_files > 0) or any(
            item.get("code") == "PARSE_FAILURE"
            for records in (failures, snapshot["limitations"] or [])
            for item in records
        ):
            snapshot["parseStatus"] = "PARTIAL"
        elif known_count:
            snapshot["parseStatus"] = "NO_RECORDED_FAILURES"
        else:
            snapshot["parseStatus"] = "UNKNOWN"
        return snapshot

    @staticmethod
    def _reverse(snapshot,seeds):
        """Visit the complete reverse graph in O(V+E); witness rendering is bounded separately."""
        found={}; queue=deque(sorted(seeds)); next_hop={seed:None for seed in seeds}
        while queue:
            node=queue.popleft()
            if node in snapshot.handlers: found[node]=next_hop
            for parent in sorted(snapshot.incoming[node]):
                if parent not in next_hop:
                    next_hop[parent]=node
                    queue.append(parent)
        return found
    @staticmethod
    def _witness(root,next_hop):
        path=[root]
        while next_hop[path[-1]] is not None and len(path)<64:
            path.append(next_hop[path[-1]])
        result={"methodIds":path}
        if next_hop[path[-1]] is not None: result["witnessTruncated"]=True
        return result
    def _route_statuses(self):
        if self._statuses is not None:return self._statuses
        self._statuses={}
        if not self.baseline: return self._statuses
        c,b=self.current,self.baseline; cr={Snapshot.route_key(x):x for x in c.routes}; br={Snapshot.route_key(x):x for x in b.routes}
        if self._comparison["availability"] in ("PARTIAL", "INCOMPATIBLE"):
            for key in set(cr)|set(br):
                if key in cr: self._statuses[("current",key)] = ("UNKNOWN",[])
                if key in br: self._statuses[("baseline",key)] = ("UNKNOWN",[])
            self._set_counts()
            return self._statuses
        witnesses={"current":self._reverse(c,self._comparison["seeds"]["current"]),"baseline":self._reverse(b,self._comparison["seeds"]["baseline"])}
        for key in set(cr)|set(br):
            current,baseline=cr.get(key),br.get(key)
            if not current:self._statuses[("baseline",key)]=( "REMOVED",[]);continue
            if not baseline:self._statuses[("current",key)]=( "ADDED",[]);continue
            cm,bm=c.keys.get(current.get("handlerId")),b.keys.get(baseline.get("handlerId")); changed=cm!=bm or (current.get("fingerprintSha256") and baseline.get("fingerprintSha256") and current["fingerprintSha256"]!=baseline["fingerprintSha256"])
            evidence=[]
            for version,route in (("current",current),("baseline",baseline)):
                next_hop=witnesses[version].get(route.get("handlerId"))
                if next_hop:evidence.append({"reason":"STATIC_REVERSE_REACHABILITY","snapshotVersion":version}|self._witness(route["handlerId"],next_hop))
            status="MODIFIED" if changed else "IMPACTED" if evidence else "UNKNOWN" if self._comparison["availability"]=="PARTIAL" else "UNCHANGED"
            self._statuses[("current",key)]=self._statuses[("baseline",key)]=(status,evidence[:3])
        self._set_counts(); return self._statuses
    def _set_counts(self):
        counts={k:0 for k in ("added","modified","removed","impacted","unchanged","unknown")}
        current_keys={key for version,key in self._statuses if version=="current"}
        for (version,key),(status,_) in self._statuses.items():
            if version=="current" or key not in current_keys:counts[status.lower()]+=1
        self._comparison["counts"]=counts
    def _page(self,params,methods):
        allowed=("module","q","offset","limit","focus","include_private","class_name") if methods else ("module","q","offset","limit","impact")
        snapshot=self._snapshot(params,allowed); offset=self._number(params,"offset",0,0,1000000); limit=self._number(params,"limit",80,1,200); module=params.get("module",""); query=params.get("q","").casefold().strip()
        if module and module not in {m["id"] for m in snapshot.data["modules"]}:raise ValueError("Unknown module")
        items=list(snapshot.methods if methods else snapshot.routes); fields=("className","name","signature","path") if methods else ("path","httpMethod","controller","module")
        if not methods and self.baseline and snapshot is self.current:
            present={Snapshot.route_key(x) for x in items};items += [x for x in self.baseline.routes if Snapshot.route_key(x) not in present]
        items=[x for x in items if (not module or x["module"]==module) and (not query or query in " ".join(str(x.get(k,"")) for k in fields).casefold())]; hidden=0
        if methods:
            if params.get("class_name"):
                items = [x for x in items if x["className"] == params["class_name"]]
            focus,private=params.get("focus","connected"),params.get("include_private","true")
            if focus not in ("connected","all") or private not in ("true","false"):raise ValueError("Unknown method filter")
            before=len(items);items=[x for x in items if (private=="true" or x.get("visibility")!="private") and (focus=="all" or x["id"] in snapshot.handlers or not x.get("noiseReasons"))];hidden=before-len(items)
        else:
            impact=params.get("impact","all")
            if impact not in ("all","changed"):raise ValueError("Unknown impact filter")
            statuses=self._route_statuses();out=[]
            for route in items:
                version="baseline" if route not in snapshot.routes else snapshot.version; status,evidence=statuses.get((version,Snapshot.route_key(route)),("UNKNOWN" if self._comparison["availability"]=="INCOMPATIBLE" else "UNCHANGED",[])); value=dict(route,changeStatus=status,snapshotVersion=version,impactEvidence=evidence)
                if impact=="all" or status!="UNCHANGED":out.append(value)
            items=out
        page = {"items":items[offset:offset+limit],"total":len(items),"hiddenCount":hidden,"offset":offset,"limit":limit,"hasMore":offset+limit<len(items),"snapshotVersion":snapshot.version}
        if methods:
            status = ("MATCHES" if page["items"] else "OUT_OF_RANGE" if items
                      else "FILTERED_OUT" if hidden else "NO_COLLECTED_MATCH")
            filters = {"module": module or None, "q": query, "focus": focus, "include_private": private == "true"}
            if params.get("class_name"):
                filters["class_name"] = params["class_name"]
            page.update(filters=filters, matchStatus=status, snapshot=self._method_search_snapshot(snapshot))
        return page
    def endpoints(self,params):return self._page(params,False)
    def methods(self,params):return self._page(params,True)
    def applications(self, params):
        """Return source bootstrap evidence without inferring registered or running apps."""
        snapshot = self._snapshot(params, ("module", "offset", "limit"))
        offset = self._number(params, "offset", 0, 0, 1000000)
        limit = self._number(params, "limit", 25, 1, 100)
        module_ids = {item["id"] for item in snapshot.data["modules"]}
        module = params.get("module", "")
        if module and module not in module_ids:
            raise ValueError("Unknown module")
        result = {"items": [], "total": None, "offset": offset, "limit": limit,
                  "hasMore": False, "snapshotVersion": snapshot.version,
                  "sourceIdentity": snapshot.identity()}
        if "applicationDiscovery" not in snapshot.data:
            return {**result, "availability": "NOT_COLLECTED", "limitations": [{
                "code": "BOOTSTRAP_NOT_COLLECTED",
                "message": "Bootstrap evidence was not collected; application absence is unknown."}]}
        discovery = snapshot.data["applicationDiscovery"]
        fields = ("id", "module", "className", "ownerMethodId", "path", "line", "column",
                  "kind", "status", "typeEvidence", "reasonCodes")
        try:
            if (not isinstance(discovery, dict)
                    or discovery.get("schema") != "jjamtong.source-applications.v1"
                    or discovery.get("policy") not in ("spring-static-run.v1", "spring-static-run.v2")
                    or discovery.get("status") not in ("CANDIDATES_ONLY", "PARTIAL")
                    or not isinstance(discovery.get("records"), list)
                    or not isinstance(discovery.get("limitations"), list)
                    or not discovery["limitations"]):
                raise ValueError("Invalid bootstrap collection")
            items, identities = [], set()
            for entry in discovery["records"]:
                if not isinstance(entry, dict) or any(field not in entry for field in fields):
                    raise ValueError("Incomplete bootstrap record")
                record = {field: entry[field] for field in fields}
                if (any(not isinstance(record[key], str) or not record[key]
                        for key in ("id", "module", "className", "path", "typeEvidence"))
                        or record["id"] in identities or record["module"] not in module_ids
                        or record["kind"] != "SPRING_APPLICATION_STATIC_RUN"
                        or record["status"] not in ("CANDIDATE", "UNRESOLVED", "UNSUPPORTED")
                        or any(type(record[key]) is not int or record[key] < 1 for key in ("line", "column"))
                        or record["path"].startswith("/") or "\\" in record["path"]
                        or any(part in ("", ".", "..") for part in record["path"].split("/"))
                        or not isinstance(record["reasonCodes"], list)
                        or any(not isinstance(code, str) for code in record["reasonCodes"])):
                    raise ValueError("Invalid bootstrap record")
                positive_evidence = {"FULLY_QUALIFIED", "EXPLICIT_IMPORT", "STATIC_IMPORT"}
                allowed_reasons = positive_evidence | {"AMBIGUOUS_OR_SHADOWED", "UNSUPPORTED_SIGNATURE", "NO_CALLABLE_OWNER"}
                if (record["typeEvidence"] not in positive_evidence | {"AMBIGUOUS_OR_SHADOWED"}
                        or not record["reasonCodes"]
                        or any(code not in allowed_reasons for code in record["reasonCodes"])):
                    raise ValueError("Unknown bootstrap evidence or reason")
                if record["status"] == "CANDIDATE":
                    if (record["typeEvidence"] not in positive_evidence
                            or record["reasonCodes"] != [record["typeEvidence"]]
                            or record["ownerMethodId"] is None):
                        raise ValueError("Contradictory positive bootstrap evidence")
                elif record["status"] == "UNRESOLVED":
                    if (record["reasonCodes"] not in (["AMBIGUOUS_OR_SHADOWED"], ["UNSUPPORTED_SIGNATURE"])
                            or record["reasonCodes"] == ["AMBIGUOUS_OR_SHADOWED"]
                            and record["typeEvidence"] != "AMBIGUOUS_OR_SHADOWED"):
                        raise ValueError("Contradictory unresolved bootstrap evidence")
                elif record["reasonCodes"] != ["NO_CALLABLE_OWNER"] or record["ownerMethodId"] is not None:
                    raise ValueError("Contradictory unsupported bootstrap evidence")
                owner = record["ownerMethodId"]
                if owner is not None:
                    if not isinstance(owner, str) or owner not in snapshot.index:
                        raise ValueError("Missing bootstrap owner")
                    if any(record[key] != snapshot.index[owner][key]
                           for key in ("module", "className", "path")):
                        raise ValueError("Bootstrap owner identity mismatch")
                identities.add(record["id"])
                items.append(record)
            limitations = [{"code": item["code"], "message": item["message"]}
                           for item in discovery["limitations"]]
            if any(not isinstance(value, str) for item in limitations for value in item.values()):
                raise ValueError("Invalid bootstrap limitations")
        except (KeyError, TypeError, ValueError):
            return {**result, "availability": "INVALID", "limitations": [{
                "code": "INVALID_BOOTSTRAP_COLLECTION",
                "message": "Invalid bootstrap evidence cannot establish application presence or absence."}]}
        partial = (discovery["status"] == "PARTIAL" or snapshot.data["metrics"].get("failedFiles", 0)
                   or any(item["status"] != "CANDIDATE" for item in items))
        items = sorted((item for item in items if not module or item["module"] == module),
                       key=lambda item: (item["module"], item["path"], item["line"], item["column"], item["id"]))
        counts = {status: sum(item["status"] == status for item in items)
                  for status in ("CANDIDATE", "UNRESOLVED", "UNSUPPORTED")}
        return {**result, "schema": discovery["schema"], "policy": discovery["policy"],
                "availability": "PARTIAL" if partial else "CANDIDATES_ONLY",
                "items": items[offset:offset + limit], "total": len(items),
                "hasMore": offset + limit < len(items), "statusCounts": counts,
                "limitations": limitations}
    def classes(self, params):
        snapshot = self._snapshot(params, ("module", "q", "offset", "limit"))
        module, query = params.get("module", ""), params.get("q", "").casefold().strip()
        if module and module not in {item["id"] for item in snapshot.data["modules"]}:
            raise ValueError("Unknown module")
        offset = self._number(params, "offset", 0, 0, 1000000)
        limit = self._number(params, "limit", 80, 1, 200)
        items = [item for item in snapshot.classes
                 if (not module or item["module"] == module)
                 and (not query or query in (item["module"] + " " + item["className"]).casefold())]
        return {"items": items[offset:offset + limit], "total": len(items),
                "hasMore": offset + limit < len(items), "offset": offset, "limit": limit,
                "snapshotVersion": snapshot.version, "coverage": "METHOD_BEARING_CLASSES"}
    def method(self,params):
        snapshot=self._snapshot(params,("id",));method=snapshot.index[params["id"]];calls=snapshot.calls[method["id"]];return {"method":method,"diagnostics":snapshot.data.get("diagnostics",{}).get(method["id"],[]),"calls":calls[:200],"callCount":len(calls),"callsTruncated":len(calls)>200,"snapshotVersion":snapshot.version,"resolutionReasonSummary":self._reason_summary(snapshot,calls,"SELECTED_METHOD_CALLSITES")}
    def graph(self,params):
        snapshot=self._snapshot(params,("method_id","depth","nodes","edges"));root=params["method_id"]
        if root not in snapshot.index:raise KeyError(root)
        depth=self._number(params,"depth",4,0,12);nodes=self._number(params,"nodes",80,1,200);edges_limit=self._number(params,"edges",200,1,600);visited,queue,edges,truncated={root},deque([(root,0)]),[],False
        while queue:
            mid,level=queue.popleft()
            if level>=depth:truncated|=bool(snapshot.outgoing[mid]);continue
            for edge in snapshot.outgoing[mid]:
                target=edge["target"]
                if len(edges)>=edges_limit or (target not in visited and len(visited)>=nodes):truncated=True;continue
                edges.append(edge)
                if target not in visited:visited.add(target);queue.append((target,level+1))
        boundaries=[call for mid in sorted(visited) for call in snapshot.calls[mid] if call["resolution"]!="SOURCE_DECLARATION"];reasons=[{"code":"DISPLAY_LIMIT","message":"깊이·노드·연결 표시 상한으로 일부 후보를 생략했습니다."}] if truncated else []
        diagnostics=defaultdict(int)
        for mid in visited:
            for diagnostic in snapshot.data.get("diagnostics",{}).get(mid,[]):
                diagnostics[(diagnostic["code"],diagnostic["message"])]+=diagnostic.get("count",1)
        graph_diagnostics=[{"code":code,"count":count,"message":message} for (code,message),count in sorted(diagnostics.items())]
        if len(boundaries)>200: reasons.append({"code":"CALLSITE_LIMIT","message":"미해결·외부 호출 위치는 처음 200개를 표시합니다."})
        return {"rootId":root,"methods":[snapshot.index[x] for x in sorted(visited)],"edges":edges,"status":"PARTIAL" if truncated or graph_diagnostics or snapshot.data["metrics"].get("failedFiles") else "STATIC_CANDIDATES","reasons":reasons,"counts":{"nodes":len(visited),"edges":len(edges)},"diagnostics":graph_diagnostics,"boundaries":boundaries[:200],"boundaryCount":len(boundaries),"snapshotVersion":snapshot.version,"snapshotIdentity":snapshot.identity(),"resolutionReasonSummary":self._reason_summary(snapshot,[call for mid in sorted(visited) for call in snapshot.calls[mid]],"SELECTED_GRAPH_CALLSITES")}
