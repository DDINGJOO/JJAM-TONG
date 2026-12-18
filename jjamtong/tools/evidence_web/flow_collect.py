"""Compare two explicit local inputs. Neither is a build attestation."""
from hashlib import sha256
import json
import re
from pathlib import Path

from jjamtong.tools.method_evidence.evidence import build_identity, digest, read_otlp


class _UnavailableInput(ValueError):
    """The named input is missing or is not a regular local file."""


def _read(path, limit):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise _UnavailableInput("Expected a regular evidence file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Evidence input exceeds the byte limit")
    return data


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate evidence field")
    return result


def _tick(value):
    if (type(value) not in (str, int) or not str(value).isascii()
            or not str(value).isdigit() or len(str(value)) > 20
            or not 0 < int(value) < 2**64):
        raise ValueError("Invalid span time")
    return int(value)


def _batch(line):
    # read_otlp discards payloads, but silently skips non-OTLP and invalid JSON.
    json.loads(line[line.index(b"{"):].decode("utf-8"), object_pairs_hook=_unique)
    batch = read_otlp(line)
    if batch["collectionReasons"] or not batch["spans"]:
        raise ValueError("Incomplete batch")
    identity = build_identity(batch["spans"][0]["resource"])
    rows = []
    for span in batch["spans"]:
        start = _tick(span["startTimeUnixNano"])
        end = _tick(span["endTimeUnixNano"])
        if end < start:
            raise ValueError("Reversed span times")
        rows.append(((span["traceId"], span["spanId"]), (start, end)))
    return identity, rows


def collect(source_path, requests_path):
    """Return bounded summaries of matching spans, never paths or log payloads.

    A trace's interval covers only its matching spans. It does not imply that
    the entire request or a deployment was captured.
    """
    source = _read(source_path, 64 * 1024)
    return _collect(source, _read(requests_path, 512 * 1024))


def _source_identity(source):
    try:
        manifest = json.loads(source.decode("utf-8"), object_pairs_hook=_unique)
        return build_identity(manifest["buildIdentity"])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("Invalid source build identity") from None


def _collect(source, log):
    return _summarize(source, log, _source_identity(source))


def _summarize(source, log, expected):
    rows = {}
    conflicts = set()
    mismatches = rejected = 0
    for line in log.splitlines(keepends=True):
        if not line.endswith(b"\n"):
            rejected += 1
            continue
        if b"{" not in line:
            continue
        try:
            identity, spans = _batch(line)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            rejected += 1
            continue
        if identity != expected:
            mismatches += len(spans)
            continue
        for key, interval in spans:
            if rows.setdefault(key, interval) != interval:
                conflicts.add(key)

    traces = {}
    for (trace, span), (start, end) in rows.items():
        if (trace, span) in conflicts:
            continue
        if trace not in traces and len(traces) >= 512:
            raise ValueError("Too many traces for a local summary")
        count, first, last = traces.get(trace, (0, start, end))
        traces[trace] = count + 1, min(first, start), max(last, end)
    summaries = [
        dict(traceSha256=sha256(trace.encode()).hexdigest(), spanCount=count,
             startUnixNano=str(first), endUnixNano=str(last))
        for trace, (count, first, last) in sorted(traces.items())
    ]
    if traces:
        status = "partial" if mismatches or rejected or conflicts else "matched"
    else:
        status = "mismatch" if mismatches and not (rejected or conflicts) else "unresolved"
    return dict(status=status, sourceSha256=sha256(source).hexdigest(),
                logSha256=sha256(log).hexdigest(), buildSha256=digest(expected),
                matchedSpans=len(rows) - len(conflicts), mismatchedSpans=mismatches,
                rejectedBatches=rejected, conflictingSpans=len(conflicts), traces=summaries)


def diagnose_collection_retry(collection_path, collection_pin, source_path, requests_path):
    """Check a new pair against a pinned collect document without writing files.

    Report the first input to repair. A candidate preserves all previous trace
    summaries and adds observations. It cannot establish span-level identity
    or authorize replacing the original file.
    """
    # Reuse the store's decoder without importing the store during module setup.
    from .flow_store import _decode

    field = "baseline"
    try:
        prior = _decode(_read(collection_path, 512 * 1024), collection_pin, "collect", None)
        if prior["status"] != "matched":
            return dict(status="incomplete-baseline", input=field)
        field = "source"
        source = _read(source_path, 64 * 1024)
        identity = _source_identity(source)
        if digest(identity) != prior["buildSha256"]:
            return dict(status="different-build", input=field)
        field = "requests"
        log = _read(requests_path, 512 * 1024)
        log.decode("utf-8")
        current = _summarize(source, log, identity)
    except (OSError, _UnavailableInput):
        return dict(status="read-error", input=field)
    except (TypeError, ValueError, RecursionError):
        return dict(status="invalid-input", input=field)

    if current["status"] != "matched":
        status = current["status"]
        if status == "unresolved":
            status = "invalid-input" if log.strip() else "empty"
        return dict(status=status, input="requests")

    before = {row["traceSha256"]: row for row in prior["traces"]}
    after = {row["traceSha256"]: row for row in current["traces"]}
    same = all(prior[key] == current[key] for key in ("sourceSha256", "logSha256"))
    if same and before != after:
        return dict(status="inconsistent-baseline", input="baseline")
    missing = len(before.keys() - after.keys())
    changed = sum(before[key] != after[key] for key in before.keys() & after.keys())
    if missing or changed:
        return dict(status="review-required", input="requests", missing=missing, changed=changed)
    added = len(after) - len(before)
    status = "unchanged" if same else "candidate" if added else "same-sample"
    return dict(status=status, added=added, buildSha256=current["buildSha256"],
                sourceSha256=current["sourceSha256"], logSha256=current["logSha256"])


def _fingerprint(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Invalid evidence fingerprint")
    return value


def reconstruct_collection(source_path, requests_path, destination, collection_pin,
                           source_pin, log_pin, build_pin, *, allowed_inputs=None):
    """Recreate only a canonical, complete collect document in a private directory.

    The caller supplies independent pins and current (path, digest) grants.
    Reuse the same destination after a lost acknowledgement. No overwrite or
    promotion to the active store is performed.
    """
    from .flow_store import FlowStore, _canonical

    try:
        if (not isinstance(allowed_inputs, (set, frozenset))
                or (source_path, source_pin) not in allowed_inputs
                or (requests_path, log_pin) not in allowed_inputs):
            return dict(status="restricted")
        for pin in (collection_pin, source_pin, log_pin, build_pin):
            _fingerprint(pin)
        target = FlowStore(destination)
        paths = (Path(source_path), Path(requests_path), target.path)
        if len({path.resolve() for path in paths}) != 3 or target.path.is_symlink():
            return dict(status="conflict")
        source = _read(source_path, 64 * 1024)
        if sha256(source).hexdigest() != source_pin:
            return dict(status="source-mismatch")
        identity = _source_identity(source)
        if digest(identity) != build_pin:
            return dict(status="different-build")
        log = _read(requests_path, 512 * 1024)
        if sha256(log).hexdigest() != log_pin:
            return dict(status="log-mismatch")
        evidence = _summarize(source, log, identity)
        if evidence["status"] != "matched":
            return dict(status="incomplete", coverage=evidence["status"])
        raw = _canonical("collect", None, evidence)
        if sha256(raw).hexdigest() != collection_pin:
            return dict(status="collection-mismatch")
    except (OSError, _UnavailableInput):
        return dict(status="read-error")
    except (ValueError, TypeError, RuntimeError):
        return dict(status="invalid-input")

    try:
        if not target.path.exists():
            target._publish(raw)
        if target.path.lstat().st_nlink != 1 or target._private_bytes() != raw:
            return dict(status="conflict")
    except ValueError:
        return dict(status="conflict")
    except OSError:
        return dict(status="retry-required")
    return dict(status="restored", collectionSha256=collection_pin)


def _baseline(raw, pin, refresh_pin):
    """Recover only a complete collection from a trusted recorded analysis."""
    if sha256(raw).hexdigest() != pin:
        raise ValueError("Analysis digest mismatch")
    doc = json.loads(raw.decode(), object_pairs_hook=_unique)
    data = doc["evidence"]
    if "verifiedRefreshSha256" in data or refresh_pin is not None:
        if (doc["stage"] != "improve"
                or _fingerprint(data["verifiedRefreshSha256"]) != refresh_pin):
            raise ValueError("Refresh digest mismatch")
    _fingerprint(doc["previous"])
    _fingerprint(data["joinSha256"])
    requests = data["requests"]
    if (doc["schema"] != "jjamtong.flow.v1" or doc["stage"] not in ("analysis", "improve")
            or data["source"] != "recorded" or data["collection"] != "matched"
            or data["status"] != "partial" or data["comparison"] != "unknown"
            or not isinstance(requests, list) or not 1 <= len(requests) <= 512):
        raise ValueError("Expected recorded analysis with matched inputs")
    traces = []
    seen = set()
    for number, row in enumerate(requests, 1):
        ref = _fingerprint(row["ref"])
        start = _tick(row["startUnixNano"])
        window, count = row["spanWindowNs"], row["spans"]
        if (ref in seen or row["kind"] != "observed" or type(row["number"]) is not int
                or row["number"] != number or type(window) is not int or window < 0
                or type(count) is not int or not 1 <= count <= 512 * 1024):
            raise ValueError("Invalid observed request")
        seen.add(ref)
        traces.append(dict(traceSha256=ref, spanCount=count, startUnixNano=str(start),
                           endUnixNano=str(_tick(start + window))))
    build = _fingerprint(data["buildSha256"])
    if doc["stage"] == "improve":
        rows = sorted(traces, key=lambda t: t["traceSha256"])
        added, status = data["addedRequests"], data["refresh"]
        if (digest([build, rows]) != data["sampleSha256"]
                or status not in ("reused", "recollected")
                or type(added) is not int or not 0 <= added <= len(rows)
                or (status == "reused" and added != 0)):
            raise ValueError("Inconsistent analysis history")
    elif any(key in data for key in ("sampleSha256", "refresh", "addedRequests")):
        raise ValueError("Unexpected history in initial analysis")
    baseline = dict(status="matched", buildSha256=build,
                sourceSha256=_fingerprint(data["inputs"]["sourceSha256"]),
                logSha256=_fingerprint(data["inputs"]["logSha256"]),
                matchedSpans=sum(t["spanCount"] for t in traces), mismatchedSpans=0,
                rejectedBatches=0, conflictingSpans=0, traces=traces)
    return baseline, doc["stage"] == "improve"


def refresh(analysis_path, analysis_pin, source_path, requests_path, *, refresh_pin=None):
    """Compare snapshots, never accumulate retries or infer deployment times.

    Added and removed refer only to membership in the two observed sets.
    A changed trace means its span count or observed interval changed.
    Pass the independently recorded refresh digest for a verified analysis.
    Only initial analyses retain the digest-only fast path.
    """
    try:
        prior, history = _baseline(_read(analysis_path, 512 * 1024), analysis_pin, refresh_pin)
    except (KeyError, TypeError, RecursionError, ValueError):
        raise ValueError("Invalid analysis baseline") from None
    source = _read(source_path, 64 * 1024)
    log = _read(requests_path, 512 * 1024)
    same = (sha256(source).hexdigest() == prior["sourceSha256"]
            and sha256(log).hexdigest() == prior["logSha256"])
    current = prior if same and not history else _collect(source, log)
    before = {t["traceSha256"]: t for t in prior["traces"]}
    after = {t["traceSha256"]: t for t in current["traces"]}
    if same and history and (current["status"] != "matched"
                             or prior["buildSha256"] != current["buildSha256"]
                             or before != after):
        raise ValueError("Analysis sample differs from recorded inputs")
    delta = None
    if prior["buildSha256"] != current["buildSha256"]:
        status = "different-build"
    elif current["status"] != "matched":
        status = current["status"]
    else:
        status = "reused" if same else "recollected"
        delta = dict(added=sorted(after.keys() - before.keys()),
                     removed=sorted(before.keys() - after.keys()),
                     changed=sorted(k for k in before.keys() & after.keys()
                                    if before[k] != after[k]))
    return dict(status=status, previousCount=len(before), currentCount=len(after),
                previousBuildSha256=prior["buildSha256"], collection=current,
                delta=delta, comparison="unknown", missing=["deployment", "beforeAfterSamples"])


def compare_request_windows(collections, deployment, *, grants=()):
    """Compare scoped collect() results on either side of a recorded deployment.

    Caller supplies the trusted scope and grants for each build. Count each
    trace once, only if its entire observed interval fits a half-open window.
    Counts describe samples, never traffic volume or deployment causality.
    """
    if not collections or not deployment:
        return dict(status="unknown", reason="missing-input")
    try:
        if not isinstance(collections, list) or len(collections) > 16:
            raise ValueError

        def scope(record):
            values = tuple(record[key] for key in ("organization", "environment", "service"))
            if any(not isinstance(v, str) or not v.strip() or len(v) > 96 for v in values):
                raise ValueError
            return values

        target = scope(deployment)
        start, at, stop = (_tick(deployment[key]) for key in ("from", "at", "until"))
        if not start < at < stop:
            raise ValueError
        builds = [_fingerprint(deployment[key]) for key in ("beforeBuild", "afterBuild")]
        if any((*target, build) not in grants for build in builds):
            return dict(status="restricted")
        source = _fingerprint(deployment["sourceSha256"])
        samples = {}
        logs = set()
        for record in collections:
            build = _fingerprint(record["buildSha256"])
            if scope(record) != target or build not in builds:
                return dict(status="mismatch", reason="scope-or-build")
            counters = [record[k] for k in ("conflictingSpans", "mismatchedSpans", "rejectedBatches")]
            if any(type(n) is not int or n < 0 for n in counters):
                raise ValueError
            if record["status"] != "matched" or any(counters):
                return dict(status="partial", reason="collection")
            logs.add(_fingerprint(record["logSha256"]))
            traces = record["traces"]
            if not isinstance(traces, list) or not 1 <= len(traces) <= 512:
                raise ValueError
            spans = 0
            for row in traces:
                trace = _fingerprint(row["traceSha256"])
                first, last = _tick(row["startUnixNano"]), _tick(row["endUnixNano"])
                count = row["spanCount"]
                if last < first or type(count) is not int or count < 1:
                    raise ValueError
                spans += count
                sample = build, first, last, count
                previous, repeats = samples.get(trace, (sample, 0))
                if previous != sample:
                    return dict(status="partial", reason="conflicting-trace")
                samples[trace] = sample, repeats + 1
            if type(record["matchedSpans"]) is not int or record["matchedSpans"] != spans:
                raise ValueError
    except (KeyError, TypeError, ValueError):
        return dict(status="unknown", reason="invalid-input")

    windows = [[], []]
    excluded = 0
    for (build, first, last, _), copies in samples.values():
        if first < start or last >= stop or first < at <= last:
            excluded += 1
            continue
        side = int(first >= at)
        if build != builds[side]:
            return dict(status="mismatch", reason="deployment-build")
        windows[side].append((first, last, copies - 1))

    def summary(rows, build):
        return dict(buildSha256=build, requests=len(rows),
                    duplicates=sum(row[2] for row in rows),
                    firstUnixNano=str(min(row[0] for row in rows)) if rows else None,
                    lastUnixNano=str(max(row[1] for row in rows)) if rows else None)

    return dict(status="compared" if all(windows) else "partial",
                deploymentSha256=source, logSha256=sorted(logs), excluded=excluded,
                fromUnixNano=str(start), atUnixNano=str(at), untilUnixNano=str(stop),
                before=summary(windows[0], builds[0]), after=summary(windows[1], builds[1]))


def request_sample_gaps(record, query, *, grants=()):
    """Count fully contained trace samples in up to 64 half-open intervals.

    The caller supplies a scoped collect() result. Optional coverage entries
    attest collection for [from, until) in that same log, independently of
    trace presence. Neither coverage nor a sample count measures traffic.
    """
    if not record or not query:
        return dict(status="unknown", reason="missing-input")
    try:
        keys = ("organization", "environment", "service", "buildSha256")
        target = tuple(query[k] for k in keys)
        if any(not isinstance(v, str) or not v.strip() or len(v) > 96 for v in target):
            raise ValueError
        _fingerprint(target[-1])
        if target not in grants:
            return dict(status="restricted")
        if tuple(record[k] for k in keys) != target:
            return dict(status="mismatch", reason="scope-or-build")
        log = _fingerprint(record["logSha256"])
        start, stop, width = (_tick(query[k]) for k in ("from", "until", "width"))
        if not start < stop <= start + width * 64:
            raise ValueError
        traces = record["traces"]
        coverage = record.get("coverage", [])
        if (not isinstance(traces, list) or len(traces) > 512
                or not isinstance(coverage, list) or len(coverage) > 64):
            raise ValueError
        counters = [record[k] for k in ("conflictingSpans", "mismatchedSpans", "rejectedBatches")]
        if any(type(n) is not int or n < 0 for n in counters):
            raise ValueError
        if any(counters) or record["status"] != ("matched" if traces else "unresolved"):
            return dict(status="partial", reason="collection")

        intervals = []
        for left, right in sorted((_tick(c["from"]), _tick(c["until"])) for c in coverage):
            if left >= right:
                raise ValueError
            if intervals and left <= intervals[-1][1]:
                intervals[-1][1] = max(right, intervals[-1][1])
            else:
                intervals.append([left, right])

        samples = {}
        spans = 0
        for row in traces:
            ref = _fingerprint(row["traceSha256"])
            first, last = _tick(row["startUnixNano"]), _tick(row["endUnixNano"])
            count = row["spanCount"]
            if last < first or type(count) is not int or count < 1:
                raise ValueError
            spans += count
            sample = first, last, count
            if samples.setdefault(ref, sample) != sample:
                return dict(status="partial", reason="conflicting-trace")
        if type(record["matchedSpans"]) is not int or spans != record["matchedSpans"]:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return dict(status="unknown", reason="invalid-input")

    windows = []
    for lower in range(start, stop, width):
        upper = min(stop, lower + width)
        covered = any(a <= lower and upper <= b for a, b in intervals)
        overlap = any(a < upper and lower < b for a, b in intervals)
        windows.append(dict(fromUnixNano=str(lower), untilUnixNano=str(upper), requests=0,
                            coverage="covered" if covered else "partial" if overlap else "unknown"))
    excluded = 0
    for first, last, _ in samples.values():
        index = (first - start) // width
        if first < start or last >= stop or (last - start) // width != index:
            excluded += 1
        else:
            windows[index]["requests"] += 1
    complete = all(w["coverage"] == "covered" and w["requests"] for w in windows)
    return dict(status="sampled" if complete and not excluded else "partial",
                buildSha256=target[-1], logSha256=log, windows=windows,
                duplicates=len(traces) - len(samples), excluded=excluded)


def sample_recovery(result, query, *, grants=()):
    """Plan follow-up on a trusted request_sample_gaps result without collecting.

    That summary retains only build and log identity. The caller must grant
    that exact pair within its authorized scope and supply the original grid.
    """
    if not query or not result:
        return dict(status="unknown", reason="missing-input")
    try:
        keys = ("buildSha256", "logSha256")
        target = tuple(_fingerprint(query[k]) for k in keys)
        if target not in grants or result["status"] == "restricted":
            return dict(status="restricted")
        if result["status"] == "mismatch":
            return dict(status="mismatch", reason="scope-or-build")
        if tuple(_fingerprint(result[k]) for k in keys) != target:
            return dict(status="mismatch", reason="build-or-log")
        start, stop, width = (_tick(query[k]) for k in ("from", "until", "width"))
        windows = result["windows"]
        if (not start < stop <= start + width * 64 or not isinstance(windows, list)
                or len(windows) != len(range(start, stop, width))):
            raise ValueError
        duplicates, excluded = result["duplicates"], result["excluded"]
        if any(type(n) is not int or n < 0 for n in (duplicates, excluded)):
            raise ValueError
        total = duplicates + excluded
        recollect, verify = [], []
        for lower, row in zip(range(start, stop, width), windows):
            upper = min(lower + width, stop)
            count, coverage = row["requests"], row["coverage"]
            if (row["fromUnixNano"] != str(lower) or row["untilUnixNano"] != str(upper)
                    or type(count) is not int or count < 0
                    or coverage not in ("covered", "partial", "unknown")):
                raise ValueError
            total += count
            if coverage == "covered" and count:
                continue
            actions = recollect if coverage == "covered" else verify
            if actions and actions[-1]["untilUnixNano"] == str(lower):
                actions[-1]["untilUnixNano"] = str(upper)
            else:
                actions.append(dict(fromUnixNano=str(lower), untilUnixNano=str(upper)))
        expected = "partial" if excluded or recollect or verify else "sampled"
        if total > 512 or (duplicates and total == duplicates) or result["status"] != expected:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return dict(status="unknown", reason="invalid-input")
    return dict(status=expected, buildSha256=target[0], logSha256=target[1],
                excluded=excluded, recollect=recollect, verifyCoverage=verify)
