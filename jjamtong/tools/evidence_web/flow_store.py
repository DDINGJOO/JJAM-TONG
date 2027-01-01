"""One immutable local file per collection. Keep trusted digests separately."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory, mkstemp

from .flow_collect import _read, _tick, _unique

_LIMIT = 512 * 1024
_ALL_AUTHORIZED = object()
_SCHEMA = "jjamtong.flow.v1"
_OUTBOX = "jjamtong.audit-outbox.v1"
_PAIR = "jjamtong.audit-outbox-pair.v1"
_RETIREMENTS = "jjamtong.audit-retirement-manifest.v1"
_RETIREMENTS_V2 = "jjamtong.audit-retirement-manifest.v2"
_HASH = re.compile(r"[0-9a-f]{64}")
_AUDIT_REF = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_SOURCES = ("sourceSha256", "logSha256", "buildSha256")
_COUNTS = ("matchedSpans", "mismatchedSpans", "rejectedBatches", "conflictingSpans")


def _retirement_bytes(org, entries):
    return json.dumps(dict(schema=_RETIREMENTS, organization=org, entries=entries),
                      sort_keys=True, separators=(",", ":")).encode()


def _indexed_retirements(org, entries):
    legacy = sha256(_retirement_bytes(org, entries)).hexdigest()
    return json.dumps(dict(schema=_RETIREMENTS_V2, organization=org, entries=entries,
                           legacyDigest=legacy), sort_keys=True, separators=(",", ":")).encode()


def _require(condition):
    if not condition:
        raise ValueError("Invalid or inconsistent flow evidence")


def _validate_source_items(items, count):
    _require(isinstance(items, list) and len(items) == count)
    for i, row in enumerate(items, 1):
        _require(isinstance(row, dict) and set(row) == {
            "approvedPosition", "sourceDigest", "sourcePosition"})
        _require(type(row["approvedPosition"]) is int and row["approvedPosition"] == i
                 and type(row["sourcePosition"]) is int and 1 <= row["sourcePosition"] <= len(items)
                 and isinstance(row["sourceDigest"], str) and _HASH.fullmatch(row["sourceDigest"]))


def _valid_audit_refs(refs, *, allow_empty=False):
    return (isinstance(refs, list) and (allow_empty or len(refs) > 0) and len(refs) <= 512
            and all(isinstance(ref, str) and _AUDIT_REF.fullmatch(ref) for ref in refs)
            and len(set(refs)) == len(refs))


def reconcile_recovery_audit(audits, targets, received, *, allowed_refs=None):
    """Compare selected attempts with a complete receipt snapshot supplied by the caller.

    None means no receipt snapshot. An empty list confirms no receipts.
    The caller supplies current access independently of the original decisions.
    Only missing references should be resent. Resolve conflicting copies first.
    """
    if not _valid_audit_refs(allowed_refs):
        return dict(status="restricted")
    if not _valid_audit_refs(targets):
        return dict(status="unknown")
    if not set(targets).issubset(allowed_refs):
        return dict(status="restricted")

    def selected(rows):
        _require(isinstance(rows, list) and len(rows) <= 512)
        by_ref = {ref: [] for ref in targets}
        for row in rows:
            _require(isinstance(row, dict) and isinstance(row.get("auditRef"), str)
                     and _AUDIT_REF.fullmatch(row["auditRef"]))
            if row["auditRef"] not in by_ref:
                continue
            _require(set(row) == {"auditRef", "atUnix", "revisionSha256", "decision"})
            _require(type(row["atUnix"]) is int and 0 <= row["atUnix"] <= 253402300799)
            _require(row["decision"] in ("released", "restricted", "unavailable"))
            revision = row["revisionSha256"]
            _require((revision is None and row["decision"] == "restricted") or
                     (isinstance(revision, str) and _HASH.fullmatch(revision)))
            by_ref[row["auditRef"]].append(row)
        return by_ref

    try:
        expected, copies = selected(audits), selected(received)
    except ValueError:
        return dict(status="unknown")
    if any(len(rows) != 1 for rows in expected.values()):
        return dict(status="unknown")
    missing = [ref for ref in targets if not copies[ref]]
    duplicate = [ref for ref in targets if len(copies[ref]) > 1]
    conflict = [ref for ref in targets if any(row != expected[ref][0] for row in copies[ref])]
    return dict(status="partial" if missing or duplicate or conflict else "matched",
                missing=missing, duplicate=duplicate, conflict=conflict)


def prepare_audit_redelivery(previous, audits, received, *, allowed_refs=None):
    """Prepare copies for the previous omissions only. Never transmit or acknowledge.

    The caller supplies a verified reconciliation, authoritative originals and
    a fresh complete receipt snapshot. References alone cannot prove content.
    A matched result covers only the previously missing attempts.
    """
    if not _valid_audit_refs(allowed_refs) or previous == {"status": "restricted"}:
        return dict(status="restricted")
    groups = ("missing", "duplicate", "conflict")
    if (not isinstance(previous, dict) or set(previous) != {"status", *groups}
            or not all(_valid_audit_refs(previous[k], allow_empty=True) for k in groups)):
        return dict(status="unknown")
    targets = previous["missing"]
    disputed = set(previous["duplicate"]) | set(previous["conflict"])
    if (previous["status"] != ("partial" if targets or disputed else "matched")
            or disputed.intersection(targets) or len(targets) + len(disputed) > 512):
        return dict(status="unknown")
    if not targets:
        return dict(status="no_targets", records=[])

    current = reconcile_recovery_audit(audits, targets, received, allowed_refs=allowed_refs)
    if "missing" not in current:
        return current
    originals = {row["auditRef"]: row for row in audits}
    records = [originals[ref].copy() for ref in current["missing"]]
    status = "partial" if current["duplicate"] or current["conflict"] else (
        "ready" if records else "matched")
    return dict(status=status, records=records,
                duplicate=current["duplicate"], conflict=current["conflict"])


def _audit_batch_bytes(ready):
    return json.dumps(dict(schema=_OUTBOX, batch=ready), sort_keys=True,
                      separators=(",", ":")).encode()


def _audit_pair_bytes(pin):
    return json.dumps(dict(schema=_PAIR, primary=pin, replica=pin),
                      sort_keys=True, separators=(",", ":")).encode()


def _outbox_selection(ready):
    _require(isinstance(ready, dict) and ready.get("status") == "ready")
    rows = ready.get("records")
    _require(isinstance(rows, list) and 0 < len(rows) <= 512 and
             all(isinstance(row, dict) for row in rows))
    refs = [row.get("auditRef") for row in rows]
    _require(_valid_audit_refs(refs))
    selection = dict(status="partial", missing=refs, duplicate=[], conflict=[])
    _require(prepare_audit_redelivery(selection, rows, [], allowed_refs=refs) == ready)
    return selection


def _validate(evidence):
    _require(isinstance(evidence, dict) and
             set(evidence) == {*_SOURCES, *_COUNTS, "status", "traces"})
    for key in _SOURCES:
        _require(isinstance(evidence[key], str) and _HASH.fullmatch(evidence[key]))
    for key in _COUNTS:
        _require(type(evidence[key]) is int and 0 <= evidence[key] <= _LIMIT)

    traces = evidence["traces"]
    _require(isinstance(traces, list) and len(traces) <= 512)
    seen = set()
    total = 0
    for row in traces:
        _require(isinstance(row, dict) and set(row) == {
            "traceSha256", "spanCount", "startUnixNano", "endUnixNano"})
        trace = row["traceSha256"]
        _require(isinstance(trace, str) and _HASH.fullmatch(trace) and trace not in seen)
        seen.add(trace)
        _require(type(row["spanCount"]) is int and row["spanCount"] > 0)
        total += row["spanCount"]
        start, end = row["startUnixNano"], row["endUnixNano"]
        _require(isinstance(start, str) and isinstance(end, str) and _tick(start) <= _tick(end))
    _require(total == evidence["matchedSpans"])
    incomplete = evidence["rejectedBatches"] or evidence["conflictingSpans"]
    mismatch = evidence["mismatchedSpans"]
    if traces:
        expected = "partial" if incomplete or mismatch else "matched"
    else:
        expected = "mismatch" if mismatch and not incomplete else "unresolved"
    _require(evidence["status"] == expected)


def _decode(raw, expected, stage, previous):
    _require(sha256(raw).hexdigest() == expected)
    try:
        record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError:
        raise ValueError("Excessive flow nesting") from None
    _require(isinstance(record, dict) and
             set(record) == {"schema", "stage", "previous", "evidence"} and
             record["schema"] == _SCHEMA and record["stage"] == stage and
             record["previous"] == previous)
    if stage != "improve":
        _validate(record["evidence"])
    return record["evidence"]


def _history(refresh, analysis):
    """Identify the observed summaries independently of processing and input order."""
    _require(isinstance(analysis, str) and _HASH.fullmatch(analysis))
    _require(isinstance(refresh, dict) and set(refresh) == {
        "collection", "comparison", "missing", "status", "previousBuildSha256",
        "previousCount", "currentCount", "delta"})
    current = refresh["collection"]
    _validate(current)
    build = refresh["previousBuildSha256"]
    before, after = refresh["previousCount"], refresh["currentCount"]
    _require(isinstance(build, str) and _HASH.fullmatch(build))
    _require(type(before) is int and 1 <= before <= 512 and type(after) is int
             and after == len(current["traces"]) and refresh["comparison"] == "unknown"
             and refresh["missing"] == ["deployment", "beforeAfterSamples"])
    status, delta = refresh["status"], refresh["delta"]
    if build != current["buildSha256"]:
        _require(status == "different-build" and delta is None)
    elif current["status"] != "matched":
        _require(status == current["status"] and delta is None)
    else:
        _require(status in ("reused", "recollected") and isinstance(delta, dict)
                 and set(delta) == {"added", "removed", "changed"})
        for refs in delta.values():
            _require(isinstance(refs, list) and
                     all(isinstance(r, str) and _HASH.fullmatch(r) for r in refs)
                     and refs == sorted(set(refs)))
        observed = {r["traceSha256"] for r in current["traces"]}
        added, removed, changed = (set(delta[k]) for k in ("added", "removed", "changed"))
        _require(added <= observed and changed <= observed - added and not removed & observed
                 and after == before + len(added) - len(removed))
        _require(status != "reused" or not any(delta.values()))

    rows = sorted(current["traces"], key=lambda row: row["traceSha256"])
    sample = json.dumps([current["buildSha256"], rows], sort_keys=True,
                        separators=(",", ":")).encode()
    return dict(analysisSha256=analysis, refresh=refresh,
                sampleSha256=sha256(sample).hexdigest() if rows else None)


def _canonical(stage, previous, evidence):
    record = dict(schema=_SCHEMA, stage=stage, previous=previous, evidence=evidence)
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode()


def _collection_recovery_bytes(collection_pin, store_pin):
    return json.dumps(dict(schema="jjamtong.collection-recovery.v1",
                           collectionSha256=collection_pin, storeSha256=store_pin),
                      sort_keys=True, separators=(",", ":")).encode()


class FlowStore:
    """Use a caller-owned directory and a fresh filename for each version."""

    def __init__(self, path):
        self.path = Path(path)

    def save(self, collection, collection_sha256):
        """Return the store digest. An identical retry leaves the file untouched."""
        evidence = _decode(_read(collection, _LIMIT), collection_sha256, "collect", None)
        return self._write("store", collection_sha256, evidence)

    def recover_collection(self, collection, receipt, collection_sha256, store_sha256, *,
                           allowed_recoveries=None):
        """Resume in caller-owned private directories using two independently retained pins.

        A current grant binds the collection, store and receipt Paths in order
        followed by their collection and store pins. Retry with the same grant
        after an uncertain write. A receipt is a checkpoint, not authorization.
        """
        return self._collection_recovery(collection, receipt, collection_sha256, store_sha256,
                                         allowed_recoveries, publish=True)

    def read_collection_recovery(self, collection, receipt, collection_sha256, store_sha256, *,
                                 allowed_recoveries=None):
        """Check all three files without completing any missing publication."""
        return self._collection_recovery(collection, receipt, collection_sha256, store_sha256,
                                         allowed_recoveries, publish=False)

    def _collection_recovery(self, collection, receipt, collection_pin, store_pin, grants, *, publish):
        try:
            source, marker = FlowStore(collection), FlowStore(receipt)
            grant = (source.path, self.path, marker.path, collection_pin, store_pin)
            if not isinstance(grants, (set, frozenset)) or grant not in grants:
                return dict(status="restricted")
        except TypeError:
            return dict(status="restricted")
        if len(set(grant[:3])) != 3:
            return dict(status="path-conflict")
        try:
            evidence = _decode(source._private_bytes(), collection_pin, "collect", None)
        except FileNotFoundError:
            return dict(status="collection-missing")
        except OSError:
            return dict(status="collection-unavailable")
        except ValueError:
            return dict(status="collection-mismatch")
        if evidence["status"] != "matched":
            return dict(status="incomplete", coverage=evidence["status"])
        if sha256(_canonical("store", collection_pin, evidence)).hexdigest() != store_pin:
            return dict(status="store-mismatch")
        try:
            if publish:
                self._write("store", collection_pin, evidence)
            _require(self.load(store_pin, collection_pin) == evidence)
        except FileNotFoundError:
            return dict(status="store-retry" if publish else "store-missing")
        except OSError:
            return dict(status="store-retry")
        except ValueError:
            return dict(status="store-conflict")

        pins = dict(collectionSha256=collection_pin, storeSha256=store_pin)
        raw = _collection_recovery_bytes(collection_pin, store_pin)
        try:
            if publish and not os.path.lexists(marker.path):
                marker._publish(raw)
            _require(marker._private_bytes() == raw)
        except FileNotFoundError:
            return dict(status="receipt-retry" if publish else "receipt-missing")
        except OSError:
            return dict(status="receipt-retry")
        except ValueError:
            return dict(status="receipt-conflict")
        return dict(status="complete", receiptSha256=sha256(raw).hexdigest(), **pins)

    def restore_collection(self, receipt, destination, collection_sha256, store_sha256,
                           receipt_sha256, *, original, access=None, destination_grant=None):
        """Restore the pinned collection from this store and a completed recovery receipt.

        Supply the original canonical path and all three independently retained pins.
        The destination basename must differ from the original under case folding and
        Unicode normalization, regardless of directory. Both basenames must use ASCII
        letters, digits, dots, underscores or hyphens, with no trailing dot.
        Equal or equivalent names give ``path-conflict``. Other spellings give ``unsupported``.
        Supply current exact path and digest grants in ``CollectionRestoreAccess``.
        Publication also requires a live ``CollectionRestoreDestinationGrant`` from
        ``collection_restore``, bound by the caller to an open, owned 0700 directory
        and the exact destination basename. Path-only publication is ``unsupported``.
        The supplied pathname must reach the granted directory before publication.
        The exclusive rename commits to the granted directory object and basename.
        A directory move or loss of ancestor search access can still allow commit
        in that object. After rename, changed ancestor identities, an inaccessible
        path, or a failed byte readback return ``retry-required`` and leave any
        committed file in place. Every matching readback rechecks each ancestor's
        identity, mode, owner and group, including the root and direct parent.
        The final full-path lstat must resolve to the file read with matching
        metadata. Ancestors are sampled separately and access can change after
        the final lstat.
        A retry with the same pins and current grants verifies the file once the
        pathname is usable. Use the shared access object's ``revoke()`` to order
        explicit revocation with publication.
        The process temp directory must be trusted, writable, on the same
        filesystem and outside the destination directory tree.
        """
        from .collection_restore import restore_collection

        return restore_collection(self.path, receipt, destination, collection_sha256,
                                  store_sha256, receipt_sha256, original=original, access=access,
                                  destination_grant=destination_grant)

    def read_collection_restore(self, receipt, destination, collection_sha256, store_sha256,
                                receipt_sha256, *, original, access=None, destination_grant=None):
        """Verify existing bytes and recheck the pathname, with optional FD binding."""
        from .collection_restore import restore_collection

        return restore_collection(self.path, receipt, destination, collection_sha256,
                                  store_sha256, receipt_sha256, original=original, access=access,
                                  destination_grant=destination_grant, publish=False)

    def save_collection_candidate(self, store_sha256, collection_sha256, candidate,
                                  candidate_sha256, destination):
        """Publish only a strict extension of the pinned request summaries.

        Retry an uncertain write with the same pins and destination. A successful
        result verifies the separate snapshot, without promoting it to primary.
        """
        try:
            prior = self.load(store_sha256, collection_sha256)
            current = _decode(_read(candidate, _LIMIT), candidate_sha256, "collect", None)
            target = FlowStore(destination)
        except (OSError, TypeError, ValueError):
            return dict(status="invalid-input")
        comparison = self._compare_collection_candidate(prior, current)
        if comparison["status"] != "extension":
            return comparison
        try:
            digest = target._write("store", candidate_sha256, current)
            _require(target.load(digest, candidate_sha256) == current)
        except OSError:
            return dict(status="retry-required")
        except ValueError:
            return dict(status="conflict")
        return dict(status="saved", storeSha256=digest, collectionSha256=candidate_sha256,
                    added=comparison["added"])

    @staticmethod
    def _compare_collection_candidate(prior, current):
        if prior["status"] != "matched" or current["status"] != "matched":
            return dict(status="incomplete")
        if prior["buildSha256"] != current["buildSha256"]:
            return dict(status="different-build")
        before = {row["traceSha256"]: row for row in prior["traces"]}
        after = {row["traceSha256"]: row for row in current["traces"]}
        if any(after.get(key) != row for key, row in before.items()):
            return dict(status="review-required")
        added = len(after) - len(before)
        if not added:
            return dict(status="unchanged" if current == prior else "same-sample", added=0)
        if prior["logSha256"] == current["logSha256"]:
            return dict(status="inconsistent-log")
        return dict(status="extension", added=added)

    @staticmethod
    def _activation_bytes(original, candidate, selected):
        return json.dumps(dict(schema="jjamtong.collection-activation.v1",
                               original=original[1:], candidate=candidate[1:], selected=selected),
                          sort_keys=True, separators=(",", ":")).encode()

    def _collection_selection(self, original, candidate, selected, allowed_stores, *, rebuild=None):
        # A deliberate rollback uses only the original. Never read or fall back
        # to a damaged candidate when the operator explicitly chose the original.
        try:
            for entry in (original, candidate):
                _require(isinstance(entry, (tuple, list)) and len(entry) == 3 and
                         all(isinstance(v, str) and _HASH.fullmatch(v) for v in entry[1:]))
            _require(original[1] != candidate[1] and original[2] != candidate[2] and
                     selected in (original[1], candidate[1]))
            use_candidate = selected == candidate[1]
            required = [original, candidate] if use_candidate else [original]
            if not isinstance(allowed_stores, (set, frozenset)) or any(
                    row[1] not in allowed_stores for row in required):
                return dict(status="restricted")
            if len({self.path.resolve(), Path(original[0]).resolve(), Path(candidate[0]).resolve()}) != 3:
                return dict(status="conflict")
            if rebuild is not None:
                source, target = rebuild
                paths = [self.path, Path(original[0]), Path(candidate[0]), Path(source), target.path]
                if len({path.resolve() for path in paths}) != len(paths) or target.path.is_symlink():
                    return dict(status="conflict")
                collection_pin = required[-1][2]
                rebuilt = _decode(_read(source, _LIMIT), collection_pin, "collect", None)
                raw = _canonical("store", collection_pin, rebuilt)
                _require(len(raw) <= _LIMIT and sha256(raw).hexdigest() == selected)
            prior = (rebuilt if rebuild is not None and not use_candidate
                     else FlowStore(original[0]).load(*original[1:]))
            if prior["status"] != "matched":
                return dict(status="incomplete")
            if use_candidate:
                current = rebuilt if rebuild is not None else FlowStore(candidate[0]).load(*candidate[1:])
                comparison = self._compare_collection_candidate(prior, current)
                if comparison["status"] != "extension":
                    return comparison
        except (TypeError, ValueError, OSError, RuntimeError):
            return dict(status="invalid-store")
        if rebuild is not None:
            try:
                if not os.path.lexists(target.path):
                    target._publish(raw)
                if target.path.lstat().st_nlink != 1 or target._private_bytes() != raw:
                    return dict(status="conflict")
            except ValueError:
                return dict(status="conflict")
            except OSError:
                return dict(status="retry-required")
        return dict(status="active", storeSha256=selected, collectionSha256=required[-1][2])

    def activate_collection(self, original, candidate, selected_sha256, *, allowed_stores=None):
        """Pin an explicit selection in a fresh private file. Retry with identical inputs.

        Each source is a caller-supplied (path, trusted store digest, collection digest).
        Keep the returned activation digest separately. Never replace an older selection.
        """
        choice = self._collection_selection(original, candidate, selected_sha256, allowed_stores)
        if choice["status"] != "active":
            return choice
        raw = self._activation_bytes(original, candidate, selected_sha256)
        try:
            if not os.path.lexists(self.path):
                self._publish(raw)
            if self._private_bytes() != raw:
                return dict(status="conflict")
        except ValueError:
            return dict(status="conflict")
        except OSError:
            return dict(status="retry-required")
        return dict(choice, status="selected", activationSha256=sha256(raw).hexdigest())

    def _read_activation(self, activation_sha256, original, candidate):
        raw = self._private_bytes()
        _require(sha256(raw).hexdigest() == activation_sha256)
        record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        _require(isinstance(record, dict) and "selected" in record)
        selected = record["selected"]
        _require(isinstance(selected, str) and _HASH.fullmatch(selected))
        _require(raw == self._activation_bytes(original, candidate, selected))
        return selected

    def resume_collection_activation(self, activation_sha256, original, candidate, *, allowed_stores=None):
        """Return only the selected pins after rechecking current grants and snapshots."""
        try:
            selected = self._read_activation(activation_sha256, original, candidate)
        except (ValueError, OSError, TypeError, RecursionError):
            return dict(status="invalid-record")
        return self._collection_selection(original, candidate, selected, allowed_stores)

    def reconstruct_collection_activation(self, activation_sha256, original, candidate,
                                          collection, destination, *, allowed_stores=None):
        """Restore exactly the selected snapshot from its pinned collection.

        Supply the same independent triples as for activation. Only the selected
        path changes on reopen. Retry a lost reply with the same destination.
        """
        try:
            selected = self._read_activation(activation_sha256, original, candidate)
            target = FlowStore(destination)
        except (ValueError, OSError, TypeError, RecursionError):
            return dict(status="invalid-record")
        result = self._collection_selection(original, candidate, selected, allowed_stores,
                                            rebuild=(collection, target))
        if result["status"] != "active":
            return result

        def relocated(entry):
            return (target.path, *entry[1:]) if entry[1] == selected else entry

        return FlowStore(self.path).resume_collection_activation(
            activation_sha256, relocated(original), relocated(candidate), allowed_stores=allowed_stores)

    def save_audit_outbox(self, ready, *, allowed_refs=None):
        """Pin a ready batch in a fresh private file. Keep the digest separately."""
        selection = _outbox_selection(ready)
        _require(_valid_audit_refs(allowed_refs) and set(selection["missing"]) <= set(allowed_refs))
        raw = _audit_batch_bytes(ready)
        _require(len(raw) <= _LIMIT)
        if os.path.lexists(self.path) or not self._publish(raw):
            _require(self._private_bytes() == raw)
        return sha256(raw).hexdigest()

    def _read_audit_outbox(self, digest, allowed_refs):
        try:
            raw = self._private_bytes()
            _require(sha256(raw).hexdigest() == digest)
            doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            _require(isinstance(doc, dict) and set(doc) == {"schema", "batch"})
            if doc["schema"] != _OUTBOX:
                return dict(status="unsupported")
            selection = _outbox_selection(doc["batch"])
        except (OSError, ValueError, RecursionError):
            return dict(status="unknown")
        if not set(selection["missing"]).issubset(allowed_refs):
            return dict(status="restricted")
        return doc["batch"]

    def resume_audit_outbox(self, digest, audits, received, *, allowed_refs=None):
        """Recheck every original, even if a receipt arrived during the interruption."""
        if not _valid_audit_refs(allowed_refs):
            return dict(status="restricted")
        batch = self._read_audit_outbox(digest, allowed_refs)
        if batch["status"] != "ready":
            return batch
        selection = dict(status="partial", missing=[row["auditRef"] for row in batch["records"]],
                         duplicate=[], conflict=[])
        current = prepare_audit_redelivery(selection, audits, [], allowed_refs=allowed_refs)
        if current["status"] != "ready":
            return current
        if current != batch:
            return dict(status="unknown")
        return prepare_audit_redelivery(selection, current["records"], received,
                                       allowed_refs=allowed_refs)

    @staticmethod
    def merge_audit_outboxes(pins, audits, received, *, allowed_refs=None):
        """Reconcile caller-owned (path, digest) pairs without writing or sending.

        Keep first-seen order. Any disagreement with another saved copy or the
        authoritative original excludes the reference, even after receipt.
        """
        if not _valid_audit_refs(allowed_refs):
            return dict(status="restricted")
        if not isinstance(pins, list) or not 1 <= len(pins) <= 512:
            return dict(status="unknown")
        saved, disputed = {}, set()
        for pin in pins:
            if (not isinstance(pin, (tuple, list)) or len(pin) != 2
                    or not isinstance(pin[0], (str, Path))):
                return dict(status="unknown")
            batch = FlowStore(pin[0])._read_audit_outbox(pin[1], allowed_refs)
            if batch["status"] != "ready":
                return batch
            for row in batch["records"]:
                ref = row["auditRef"]
                if saved.setdefault(ref, row) != row:
                    disputed.add(ref)

        current = reconcile_recovery_audit(audits, list(saved), received, allowed_refs=allowed_refs)
        if "missing" not in current:
            return current
        originals = {row["auditRef"]: row for row in audits}
        disputed.update(current["conflict"])
        conflicts = [ref for ref in saved if ref in disputed or originals[ref] != saved[ref]]
        records = [originals[ref].copy() for ref in current["missing"] if ref not in conflicts]
        status = "partial" if conflicts or current["duplicate"] else ("ready" if records else "matched")
        return dict(status=status, records=records, duplicate=current["duplicate"], conflict=conflicts)

    def checkpoint_merged_audit_outbox(self, pins, audits, received, *, allowed_refs=None):
        """Reconcile again at publication time. Never persist a partial subset.

        Keep the returned digest outside this file. After restart, use
        resume_audit_outbox with fresh originals, receipts and permissions
        for the outstanding records. Saving does not acknowledge delivery.
        """
        batch = self.merge_audit_outboxes(pins, audits, received, allowed_refs=allowed_refs)
        if batch["status"] != "ready":
            return dict(status=batch["status"])
        if os.path.lexists(self.path):
            _require(all(not self.path.samefile(path) for path, _ in pins))
        digest = self.save_audit_outbox(batch, allowed_refs=allowed_refs)
        return dict(status="saved", digest=digest)

    def recover_audit_outbox(self, replica_path, destination_path, digest, audits, received,
                             *, allowed_refs=None):
        """Recover only outstanding records from an independently pinned copy.

        Both copies must have been saved with the same digest. Use fresh names
        in caller-owned directories. Reopen the returned checkpoint with
        resume_audit_outbox before use. No delivery is attempted.
        """
        if not _valid_audit_refs(allowed_refs):
            return dict(status="restricted")
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            return dict(status="unknown")
        replica, destination = FlowStore(replica_path), FlowStore(destination_path)
        try:
            paths = (self.path, replica.path, destination.path)
            if len({p.resolve() for p in paths}) != len(paths):
                return dict(status="unavailable", reason="alias")
            if os.path.lexists(destination.path):
                return dict(status="unavailable", reason="occupied")
            if (os.path.lexists(self.path) and os.path.lexists(replica.path)
                    and os.path.samestat(self.path.lstat(), replica.path.lstat())):
                return dict(status="unavailable", reason="alias")
        except (OSError, RuntimeError, ValueError):
            return dict(status="unavailable", reason="invalid_path")
        try:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                return dict(status="unavailable", reason="inaccessible_primary")
            primary = None if info.st_size > _LIMIT else self._private_bytes()
        except FileNotFoundError:
            failure = "missing"
        except (PermissionError, ValueError):
            return dict(status="unavailable", reason="inaccessible_primary")
        except OSError:
            return dict(status="unavailable", reason="read_error")
        else:
            if primary is not None and sha256(primary).hexdigest() == digest:
                batch = self._read_audit_outbox(digest, allowed_refs)
                if batch["status"] != "ready":
                    return batch
                return dict(status="unavailable", reason="primary_verified")
            failure = "oversized" if primary is None else "digest_mismatch"

        copy = replica._read_audit_outbox(digest, allowed_refs)
        if copy["status"] == "unknown":
            return dict(status="unavailable", reason="unverified_replica", primaryFailure=failure)
        if copy["status"] != "ready":
            return copy
        try:
            result = destination.checkpoint_merged_audit_outbox(
                [(replica.path, digest)], audits, received, allowed_refs=allowed_refs)
        except OSError:
            return dict(status="unavailable", reason="write_error")
        except ValueError:
            return dict(status="unavailable", reason="publication_conflict")
        if result["status"] == "saved":
            return dict(status="recovered", digest=result["digest"], primaryFailure=failure)
        return result

    def reprotect_audit_outbox(self, primary_path, replica_path, digest, audits, received,
                               *, allowed_refs=None):
        """Reconcile a recovered checkpoint and verify two independent private files.

        Keep the source until both pins are returned. A failed second write can
        leave the first file in place. Retry with the same names for identical
        contents or choose fresh names if the receipt snapshot changed.
        """
        batch = self.merge_audit_outboxes([(self.path, digest)], audits, received,
                                          allowed_refs=allowed_refs)
        if batch["status"] != "ready":
            return dict(status=batch["status"])
        try:
            primary, replica = FlowStore(primary_path), FlowStore(replica_path)
            paths = (self.path, primary.path, replica.path)
            existing = [p.lstat() for p in paths if os.path.lexists(p)]
            if (len({p.resolve() for p in paths}) != len(paths)
                    or len({(s.st_dev, s.st_ino) for s in existing}) != len(existing)):
                return dict(status="unavailable", reason="alias")
        except (OSError, RuntimeError, TypeError, ValueError):
            return dict(status="unavailable", reason="invalid_path")
        try:
            pin = primary.save_audit_outbox(batch, allowed_refs=allowed_refs)
            backup = replica.save_audit_outbox(batch, allowed_refs=allowed_refs)
            if (pin != backup or primary.path.samefile(replica.path)
                    or primary._read_audit_outbox(pin, allowed_refs) != batch
                    or replica._read_audit_outbox(backup, allowed_refs) != batch):
                return dict(status="unavailable", reason="unverified_pair")
        except OSError:
            return dict(status="unavailable", reason="write_error")
        except ValueError:
            return dict(status="unavailable", reason="publication_conflict")
        return dict(status="protected", digest=pin, replicaDigest=backup)

    def save_audit_pair_manifest(self, primary_path, replica_path, pair, *, allowed_refs=None):
        """Publish a pin for two verified copies. Logical slots never contain paths."""
        if not _valid_audit_refs(allowed_refs):
            return dict(status="restricted")
        pin = pair.get("digest") if isinstance(pair, dict) else None
        if (not isinstance(pin, str) or not _HASH.fullmatch(pin) or
                pair != dict(status="protected", digest=pin, replicaDigest=pin)):
            return dict(status="unknown")
        primary, replica = FlowStore(primary_path), FlowStore(replica_path)
        for store in (primary, replica):
            batch = store._read_audit_outbox(pin, allowed_refs)
            if batch["status"] != "ready":
                return dict(status=batch["status"])
        raw = _audit_pair_bytes(pin)
        try:
            if primary.path.samefile(replica.path):
                return dict(status="unavailable", reason="alias")
            if os.path.lexists(self.path) or not self._publish(raw):
                _require(self._private_bytes() == raw)
        except OSError:
            return dict(status="unavailable", reason="write_error")
        except ValueError:
            return dict(status="unavailable", reason="publication_conflict")
        return dict(status="saved", digest=sha256(raw).hexdigest())

    def resume_audit_pair(self, digest, primary_path, replica_path, audits, received,
                          *, allowed_refs=None):
        """Reopen caller-selected files with an independent manifest pin and fresh receipts."""
        if not _valid_audit_refs(allowed_refs):
            return dict(status="restricted")
        try:
            raw = self._private_bytes()
            _require(sha256(raw).hexdigest() == digest)
            doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            _require(isinstance(doc, dict) and set(doc) == {"schema", "primary", "replica"})
            if doc["schema"] != _PAIR:
                return dict(status="unsupported")
            pin = doc["primary"]
            _require(isinstance(pin, str) and _HASH.fullmatch(pin) and pin == doc["replica"])
        except (OSError, ValueError, RecursionError):
            return dict(status="unknown", reason="invalid_manifest")
        healthy = {}
        for name, path in (("primary", primary_path), ("replica", replica_path)):
            store = FlowStore(path)
            batch = store._read_audit_outbox(pin, allowed_refs)
            if batch["status"] == "ready":
                healthy[name] = store
            elif batch["status"] != "unknown":
                return dict(status=batch["status"])
        if not healthy:
            return dict(status="unavailable", reason="no_verified_copy")
        if len(healthy) == 2:
            try:
                if healthy["primary"].path.samefile(healthy["replica"].path):
                    return dict(status="unavailable", reason="alias")
            except OSError:
                return dict(status="unavailable", reason="read_error")
        name = next(iter(healthy))
        result = healthy[name].resume_audit_outbox(pin, audits, received, allowed_refs=allowed_refs)
        if result["status"] not in ("ready", "matched"):
            return dict(status=result["status"])
        return dict(status=result["status"], selected=name, verifiedCopies=len(healthy), batch=result)

    def audit_checkpoint_completion(self, digest, primary_path, replica_path, audits, received, *,
                                    completion_path, allowed_refs=None, publish=False):
        """Verify or publish a local completion marker for exactly one manifest.

        The caller supplies fresh, independently obtained batch receipts. This
        neither sends records nor certifies the authority of the receipt source.
        """
        pair = self.resume_audit_pair(digest, primary_path, replica_path, audits, [],
                                      allowed_refs=allowed_refs)
        if pair["status"] != "ready":
            return pair
        if pair["verifiedCopies"] != 2:
            return dict(status="unavailable", reason="incomplete_pair")
        rows = pair["batch"]["records"]
        refs = [row["auditRef"] for row in rows]
        check = reconcile_recovery_audit(rows, refs, received, allowed_refs=allowed_refs)
        if check["status"] != "matched":
            return dict(status=check["status"])
        if len(received) != len(rows):
            return dict(status="unknown", reason="different_batch")

        receipts = sorted(received, key=lambda row: row["auditRef"])
        pin = sha256(json.dumps(receipts, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        raw = json.dumps(dict(schema="jjamtong.audit-completion.v1", manifestSha256=digest,
                              receiptsSha256=pin), sort_keys=True, separators=(",", ":")).encode()
        marker = FlowStore(completion_path)
        if publish is True:
            try:
                if not marker._publish(raw):
                    return dict(status="unavailable", reason="occupied")
            except OSError:
                return dict(status="unavailable", reason="write_error")
        try:
            if marker._private_bytes() != raw:
                return dict(status="unknown", reason="completion_mismatch")
        except (OSError, ValueError):
            return dict(status="unknown", reason="invalid_completion")
        return dict(status="complete", manifestSha256=digest, receiptsSha256=pin,
                    completionSha256=sha256(raw).hexdigest(), redeliveryRequired=False)

    def audit_completion_successor(self, digest, primary_path, replica_path, audits, received, *,
                                   completion_path, additions, next_primary, next_replica,
                                   next_manifest, allowed_refs=None):
        """Carry only outstanding additions into a separate pair after completion.

        Supply the exact completed originals and a fresh receipt snapshot covering
        both sets. A repeated reference must agree with its original in full.
        """
        if not _valid_audit_refs(allowed_refs):
            return dict(status="restricted")
        if not all(isinstance(rows, list) and len(rows) <= 512
                   for rows in (audits, additions, received)):
            return dict(status="unknown")
        refs = [row.get("auditRef") if isinstance(row, dict) else None for row in audits]
        extra = [row.get("auditRef") if isinstance(row, dict) else None for row in additions]
        if not _valid_audit_refs(refs) or not _valid_audit_refs(extra, allow_empty=True):
            return dict(status="unknown")
        if not set(refs + extra).issubset(allowed_refs):
            return dict(status="restricted")
        old = set(refs)
        receipts = [row for row in received if isinstance(row, dict) and row.get("auditRef") in refs]
        completed = self.audit_checkpoint_completion(
            digest, primary_path, replica_path, audits, receipts,
            completion_path=completion_path, allowed_refs=allowed_refs)
        if completed["status"] != "complete":
            return completed
        if len(receipts) != len(refs):
            return dict(status="unknown", reason="different_batch")
        repeated = [ref for ref in extra if ref in old]
        if repeated:
            check = reconcile_recovery_audit(audits, repeated, additions, allowed_refs=allowed_refs)
            if check["status"] != "matched":
                return dict(status=check["status"], reason="repeated_reference")
        targets = sorted(old.union(extra))
        originals = audits + [row for row in additions if row["auditRef"] not in old]
        selection = dict(status="partial", missing=targets, duplicate=[], conflict=[])
        batch = prepare_audit_redelivery(selection, originals, received, allowed_refs=allowed_refs)
        if batch["status"] != "ready":
            return dict(status=batch["status"])
        return self._checkpoint_audit_pair(
            batch, (self.path, primary_path, replica_path, completion_path),
            next_primary, next_replica, next_manifest, allowed_refs)

    def audit_successor_link(self, completion_path, completion_sha256, next_manifest,
                             next_digest, next_primary, next_replica, audits, received, *,
                             confirmed_receipts_sha256=None, allowed_completions=None,
                             allowed_refs=None, publish=False, link_sha256=None):
        """Bind a trusted completion and successor selection in a separate immutable file.

        The caller checks the completed batch's current authorization and supplies
        its independently confirmed receipt digest. Recheck pending rows separately.
        Keep the returned link pin outside the store for every subsequent read.
        """
        if (not isinstance(allowed_completions, list) or completion_sha256 not in allowed_completions
                or not _valid_audit_refs(allowed_refs)):
            return dict(status="restricted")
        try:
            marker = FlowStore(completion_path)._private_bytes()
            _require(sha256(marker).hexdigest() == completion_sha256)
            doc = json.loads(marker.decode("utf-8"), object_pairs_hook=_unique)
            _require(isinstance(doc, dict) and set(doc) == {
                "schema", "manifestSha256", "receiptsSha256"})
            if doc["schema"] != "jjamtong.audit-completion.v1":
                return dict(status="unsupported")
            for pin in (doc["manifestSha256"], doc["receiptsSha256"], next_digest):
                _require(isinstance(pin, str) and _HASH.fullmatch(pin))
        except (OSError, ValueError, RecursionError):
            return dict(status="unknown", reason="invalid_completion")
        if confirmed_receipts_sha256 != doc["receiptsSha256"]:
            return dict(status="unknown", reason="unconfirmed_receipts")
        if next_digest == doc["manifestSha256"]:
            return dict(status="unknown", reason="same_generation")

        raw = json.dumps(dict(schema="jjamtong.audit-successor-link.v1",
                              completionSha256=completion_sha256, successorSha256=next_digest),
                         sort_keys=True, separators=(",", ":")).encode()
        pin = sha256(raw).hexdigest()
        if publish is not True and link_sha256 != pin:
            return dict(status="unknown", reason="link_mismatch")
        resumed = FlowStore(next_manifest).resume_audit_pair(
            next_digest, next_primary, next_replica, audits, received, allowed_refs=allowed_refs)
        if resumed["status"] not in ("ready", "matched"):
            return resumed
        if publish is True:
            if resumed["verifiedCopies"] != 2:
                return dict(status="unavailable", reason="incomplete_pair")
            try:
                if not self._publish(raw) and self._private_bytes() != raw:
                    return dict(status="unavailable", reason="occupied")
            except (OSError, ValueError):
                return dict(status="unavailable", reason="write_error")
        try:
            _require(self._private_bytes() == raw)
        except (OSError, ValueError):
            return dict(status="unknown", reason="invalid_link")
        return dict(resumed, linkSha256=pin, completionSha256=completion_sha256,
                    successorSha256=next_digest)

    def merge_audit_successors(self, branches, audits, received, *, completion_path,
                               completion_sha256, confirmed_receipts_sha256=None,
                               allowed_completions=None, allowed_refs=None):
        """Save the outstanding union of two independently pinned successors.

        Both links must validate against the same completion, authoritative
        originals and fresh receipt snapshot, even for already received rows.
        Keep the returned digest separately for resume_audit_outbox.
        """
        keys = {"link_path", "link_sha256", "next_manifest", "next_digest",
                "next_primary", "next_replica"}
        if (not isinstance(branches, list) or len(branches) != 2
                or any(not isinstance(b, dict) or set(b) != keys for b in branches)
                or branches[0]["next_digest"] == branches[1]["next_digest"]):
            return dict(status="unknown", reason="invalid_branches")
        pending = {}
        for branch in branches:
            args = branch.copy()
            try:
                link = FlowStore(args.pop("link_path"))
                result = link.audit_successor_link(
                    completion_path, completion_sha256, audits=audits, received=received,
                    confirmed_receipts_sha256=confirmed_receipts_sha256,
                    allowed_completions=allowed_completions, allowed_refs=allowed_refs, **args)
            except (TypeError, ValueError):
                return dict(status="unknown", reason="invalid_branch")
            if result["status"] not in ("ready", "matched"):
                return result
            for row in result["batch"]["records"]:
                pending[row["auditRef"]] = row
        if not pending:
            return dict(status="matched")
        batch = dict(status="ready", records=[pending[k] for k in sorted(pending)],
                     duplicate=[], conflict=[])
        raw = _audit_batch_bytes(batch)
        if len(raw) > _LIMIT:
            return dict(status="unavailable", reason="oversized")
        try:
            if not self._publish(raw):
                return dict(status="unavailable", reason="occupied")
        except OSError:
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", digest=sha256(raw).hexdigest(), count=len(pending))

    def audit_org_recovery(self, org, merged_digest, assignments, *, allowed_orgs=None,
                           allowed_refs=None, merged=None, digest=None, audits=None, received=None):
        """Publish one partition or reopen it without other organizations' files.

        The caller supplies trusted (auditRef, organization) pairs and current
        grants separately. Keep the merge and partition pins independently.
        Reopening requires fresh originals and receipts for this partition.
        """
        restricted = dict(status="restricted")
        if (not isinstance(org, str) or not org.strip() or not isinstance(allowed_orgs, list)
                or org not in allowed_orgs or not _valid_audit_refs(allowed_refs)):
            return restricted
        if (not isinstance(assignments, list) or not 0 < len(assignments) <= 512
                or not all(isinstance(pair, (list, tuple)) and len(pair) == 2
                           and isinstance(pair[1], str) and pair[1].strip()
                           and len(pair[1]) <= 128 for pair in assignments)
                or not _valid_audit_refs([pair[0] for pair in assignments])):
            return restricted
        owners = dict(assignments)
        refs = sorted(ref for ref, owner in owners.items() if owner == org)
        if not refs or not set(refs).issubset(allowed_refs):
            return restricted
        if not isinstance(merged_digest, str) or not _HASH.fullmatch(merged_digest):
            return dict(status="unknown")
        ownership = json.dumps(owners, sort_keys=True, separators=(",", ":")).encode()
        header = dict(schema="jjamtong.audit-org.v1", organization=org,
                      mergedSha256=merged_digest, ownershipSha256=sha256(ownership).hexdigest())
        if merged is not None:
            try:
                selection = _outbox_selection(merged)
                _require(digest is None and set(selection["missing"]) == set(owners))
                _require(sha256(_audit_batch_bytes(merged)).hexdigest() == merged_digest)
            except ValueError:
                return dict(status="unknown")
            records = sorted((r for r in merged["records"] if owners[r["auditRef"]] == org),
                             key=lambda r: r["auditRef"])
            raw = json.dumps(dict(header, records=records), sort_keys=True,
                             separators=(",", ":")).encode()
            if len(raw) > _LIMIT:
                return dict(status="unavailable", reason="oversized")
            try:
                if not self._publish(raw) and self._private_bytes() != raw:
                    return dict(status="unavailable", reason="occupied")
            except (OSError, ValueError):
                return dict(status="unavailable", reason="write_error")
            return dict(status="saved", digest=sha256(raw).hexdigest(), count=len(records))

        selection = dict(status="partial", missing=refs, duplicate=[], conflict=[])
        try:
            raw = self._private_bytes()
            _require(sha256(raw).hexdigest() == digest)
        except (OSError, ValueError):
            return dict(status="unknown")
        original = prepare_audit_redelivery(selection, audits, [], allowed_refs=allowed_refs)
        if original["status"] != "ready":
            return original
        expected = json.dumps(dict(header, records=original["records"]), sort_keys=True,
                              separators=(",", ":")).encode()
        if raw != expected:
            return dict(status="unknown")
        return prepare_audit_redelivery(selection, original["records"], received,
                                       allowed_refs=allowed_refs)

    def audit_org_checkpoint(self, org, partition_digest, batch, *, allowed_orgs=None,
                             allowed_refs=None, received=None, checkpoint_digest=None, version=1):
        """Save a complete receipt snapshot or resume a pinned one in a fresh process.

        The caller supplies the trusted partition pin and its verified recovery
        batch together. Keep the latest checkpoint pin independently and use
        a new file per snapshot. This does not verify delivery with a receiver.
        """
        if (not isinstance(org, str) or not org.strip() or len(org) > 128
                or not isinstance(allowed_orgs, list) or org not in allowed_orgs
                or not _valid_audit_refs(allowed_refs)):
            return dict(status="restricted")
        try:
            if type(version) is not int or version not in (1, 2):
                return dict(status="unknown", reason="unsupported_version")
            selection = _outbox_selection(batch)
            refs = selection["missing"]
            if not set(refs).issubset(allowed_refs):
                return dict(status="restricted")
            _require(isinstance(partition_digest, str) and _HASH.fullmatch(partition_digest))
            rows = batch["records"]
            if checkpoint_digest is not None:
                _require(received is None)
                raw = self._private_bytes()
                _require(sha256(raw).hexdigest() == checkpoint_digest)
                doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
                _require(isinstance(doc, dict))
                if doc.get("schema") != f"jjamtong.audit-org-checkpoint.v{version}":
                    return dict(status="unknown", reason="unsupported_version")
                confirmed = doc.get("received")
                _require(_valid_audit_refs(confirmed, allow_empty=True))
                received = [row for row in rows if row["auditRef"] in confirmed]
            result = prepare_audit_redelivery(selection, rows, received, allowed_refs=allowed_refs)
            _require(result["status"] in ("ready", "matched"))
            _require(all(row["auditRef"] in refs for row in received))
            snapshot = dict(schema=f"jjamtong.audit-org-checkpoint.v{version}", organization=org,
                            partitionSha256=partition_digest,
                            batchSha256=sha256(_audit_batch_bytes(batch)).hexdigest(),
                            received=sorted(row["auditRef"] for row in received))
            if version == 2:
                snapshot["pending"] = [row["auditRef"] for row in result["records"]]
            expected = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
            if checkpoint_digest is not None:
                _require(raw == expected)
                return result
        except (ValueError, OSError, RecursionError):
            return dict(status="unknown")
        try:
            if not self._publish(expected) and self._private_bytes() != expected:
                return dict(status="unavailable", reason="occupied")
        except (ValueError, OSError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", digest=sha256(expected).hexdigest(),
                    received=len(received), remaining=len(result["records"]))

    def audit_org_cutover(self, candidates, org, partition_digest, batch, *,
                          allowed_orgs=None, allowed_refs=None, activate=None, marker_digest=None):
        """Publish one immutable selection or resume from the caller's last trusted pin.

        Candidate paths come from the caller, never from the marker. Keep the old
        pin until publication succeeds. This cannot detect replay of an old pin.
        """
        if (not isinstance(allowed_orgs, list) or org not in allowed_orgs
                or not _valid_audit_refs(allowed_refs)):
            return dict(status="restricted")
        try:
            if not set(_outbox_selection(batch)["missing"]).issubset(allowed_refs):
                return dict(status="restricted")
            _require((activate is None) != (marker_digest is None))
            if marker_digest is not None:
                raw = self._private_bytes()
                _require(sha256(raw).hexdigest() == marker_digest)
                activate = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            _require(isinstance(activate, dict))
            pin, version = activate.get("checkpointSha256"), activate.get("version")
            _require(isinstance(pin, str) and _HASH.fullmatch(pin))
            _require(type(version) is int and version in (1, 2))
            _require(isinstance(candidates, dict) and pin in candidates)
            marker = dict(schema="jjamtong.audit-org-cutover.v1", checkpointSha256=pin, version=version)
            expected = json.dumps(marker, sort_keys=True, separators=(",", ":")).encode()
            if marker_digest is not None:
                _require(raw == expected)
            else:
                _require(set(activate) == {"checkpointSha256", "version"})
            pending = FlowStore(candidates[pin]).audit_org_checkpoint(
                org, partition_digest, batch, allowed_orgs=allowed_orgs, allowed_refs=allowed_refs,
                checkpoint_digest=pin, version=version)
            if marker_digest is not None or pending["status"] not in ("ready", "matched"):
                return pending
        except (ValueError, TypeError, OSError, RecursionError):
            return dict(status="unknown")
        try:
            if not self._publish(expected) and self._private_bytes() != expected:
                return dict(status="unavailable", reason="occupied")
        except (ValueError, OSError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", digest=sha256(expected).hexdigest(), version=version,
                    checkpointSha256=pin)

    @staticmethod
    def _anchor_history(org, partition_digest, batch, sequence, digest, pending):
        _require(isinstance(org, str) and org.strip() and len(org) <= 128)
        _require(isinstance(partition_digest, str) and _HASH.fullmatch(partition_digest))
        _require(type(sequence) is int and 1 <= sequence <= 64)
        _require(isinstance(digest, str) and _HASH.fullmatch(digest))
        _require(_valid_audit_refs(pending, allow_empty=True))
        rows = [row.copy() for row in batch["records"] if row["auditRef"] in pending]
        _require([row["auditRef"] for row in rows] == pending)
        history = dict(schema="jjamtong.audit-org-anchor.v1", organization=org,
                       partitionSha256=partition_digest, batchSha256=sha256(_audit_batch_bytes(batch)).hexdigest(),
                       previousSequence=sequence, previousSha256=digest, pending=pending, entries=[])
        return history, dict(status="ready" if rows else "matched", records=rows,
                             duplicate=[], conflict=[])

    def audit_org_anchor(self, destination, markers, candidates, org, partition_digest, batch, *,
                         sequence, digest, allowed_orgs=None, allowed_refs=None):
        """Roll a verified nonempty history into a new, independently pinned sequence zero."""
        result = self.audit_org_activation(
            markers, candidates, org, partition_digest, batch, sequence=sequence, digest=digest,
            allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if result["status"] not in ("ready", "matched"):
            return result
        try:
            history, _ = self._anchor_history(org, partition_digest, batch, sequence, digest,
                                              [row["auditRef"] for row in result["records"]])
            raw = json.dumps(history, sort_keys=True, separators=(",", ":")).encode()
            target = FlowStore(destination)
            _require(target.path.resolve() != self.path.resolve() and len(raw) <= _LIMIT)
        except (ValueError, OSError, TypeError, RuntimeError):
            return dict(status="unknown")
        try:
            if not target._publish(raw) and target._private_bytes() != raw:
                return dict(status="unavailable", reason="occupied")
        except (ValueError, OSError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", sequence=0, digest=sha256(raw).hexdigest(),
                    previousSequence=sequence, previousSha256=digest, remaining=len(result["records"]))

    def audit_anchor_receipt(self, destination, org, partition_digest, batch, *,
                             anchor_digest, receipt, allowed_orgs=None, allowed_refs=None):
        """Apply the first authenticated receipt after rotation to a fresh checkpoint.

        The caller authenticates the receipt and pins the current anchor independently.
        Retry with the same destination until saved, then keep the checkpoint pin
        and use advance_audit_org_checkpoint for subsequent deliveries.
        """
        scope = dict(org=org, partition_digest=partition_digest, batch=batch,
                     allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        pending = self.audit_org_activation({}, {}, **scope, sequence=0, digest=anchor_digest)
        if pending["status"] not in ("ready", "matched"):
            return pending
        try:
            target = FlowStore(destination)
            _require(target.path.resolve() != self.path.resolve())
            _require(isinstance(receipt, dict) and set(receipt) == {
                "organization", "partitionSha256", "anchorSha256", "record"})
            _require(receipt["organization"] == org and receipt["partitionSha256"] == partition_digest
                     and receipt["anchorSha256"] == anchor_digest)
            row = receipt["record"]
            _require(isinstance(row, dict) and type(row.get("atUnix")) is int
                     and row in pending["records"])
            remaining = {r["auditRef"] for r in pending["records"] if r != row}
            received = [r for r in batch["records"] if r["auditRef"] not in remaining]
        except (TypeError, ValueError, OSError, RuntimeError):
            return dict(status="unknown")
        return target.audit_org_checkpoint(**scope, received=received)

    def audit_anchor_retire(self, marker_path, org, partition_digest, batch, *,
                            checkpoint_digest, allowed_orgs=None, allowed_refs=None,
                            publish=False, marker_digest=None):
        """Retire a fully received v1 batch or guard a restored checkpoint.

        Publish once from the final checkpoint. Keep the marker and its trusted
        pin outside the backup and use this guard before replay. A failed guard
        never authorizes redelivery. No records are deleted or transmitted.
        """
        if not isinstance(checkpoint_digest, str) or not _HASH.fullmatch(checkpoint_digest):
            return dict(status="unknown")
        pending = self.audit_org_checkpoint(org, partition_digest, batch,
                                            checkpoint_digest=checkpoint_digest,
                                            allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if pending["status"] not in ("ready", "matched"):
            return pending
        marker = FlowStore(marker_path)
        raw = json.dumps(dict(schema="jjamtong.audit-retirement.v1", organization=org,
                              partitionSha256=partition_digest,
                              batchSha256=sha256(_audit_batch_bytes(batch)).hexdigest()),
                         sort_keys=True, separators=(",", ":")).encode()
        digest = sha256(raw).hexdigest()
        if publish is False:
            try:
                if marker_digest == digest and marker._private_bytes() == raw:
                    return dict(status="retired", records=[])
            except (ValueError, OSError):
                pass
            return dict(status="unknown")
        if publish is not True or marker_digest is not None:
            return dict(status="unknown")
        if pending["status"] != "matched":
            return dict(status="unavailable", reason="pending_receipts")
        try:
            if not marker._publish(raw) and marker._private_bytes() != raw:
                return dict(status="unavailable", reason="occupied")
        except (ValueError, OSError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", digest=digest)

    @staticmethod
    def audit_retirement_inventory(org, trusted, restored, *, allowed_orgs=None, allowed_refs=None):
        """Check each entry in an independent, complete list of expected retirements.

        The caller supplies local checkpoint/marker paths keyed by marker digest,
        separately from the trusted list and current grants. Results use list
        positions only. No result authorizes redelivery or deletion.
        """
        restricted = dict(status="restricted")
        unknown = dict(status="unknown")
        if (not isinstance(org, str) or not org.strip() or not isinstance(allowed_orgs, list)
                or org not in allowed_orgs or not _valid_audit_refs(allowed_refs)):
            return restricted
        if (not isinstance(trusted, list) or not 1 <= len(trusted) <= 64
                or not isinstance(restored, dict)):
            return unknown
        seen, references = set(), set()
        try:
            for entry in trusted:
                _require(isinstance(entry, dict) and set(entry) == {
                    "org", "partition_digest", "batch", "checkpoint_digest", "marker_digest"})
                if entry["org"] != org:
                    return restricted
                refs = set(_outbox_selection(entry["batch"])["missing"])
                if not refs.issubset(allowed_refs):
                    return restricted
                for field in ("partition_digest", "checkpoint_digest", "marker_digest"):
                    _require(isinstance(entry[field], str) and _HASH.fullmatch(entry[field]))
                if entry["marker_digest"] in seen or references.intersection(refs):
                    return dict(status="conflict")
                seen.add(entry["marker_digest"])
                references.update(refs)
            _require(set(restored).issubset(seen))
            statuses = []
            for entry in trusted:
                paths = restored.get(entry["marker_digest"])
                status = "unknown"
                if paths is not None:
                    _require(isinstance(paths, (tuple, list)) and len(paths) == 2)
                    decision = FlowStore(paths[0]).audit_anchor_retire(
                        paths[1], **entry, allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
                    if decision["status"] == "restricted":
                        return restricted
                    if decision["status"] == "retired":
                        status = "retired"
                statuses.append(status)
        except (KeyError, TypeError, ValueError, OSError):
            return unknown
        remaining = statuses.count("unknown")
        return dict(status="partial" if remaining else "complete", batches=statuses,
                    unresolved=remaining, records=[])

    def save_retirement_manifest(self, org, trusted, *, allowed_orgs=None, allowed_refs=None,
                                 indexed=False):
        """Pin an authoritative inventory once. Keep the returned digest separately."""
        check = self.audit_retirement_inventory(org, trusted, {}, allowed_orgs=allowed_orgs,
                                                allowed_refs=allowed_refs)
        if check["status"] != "partial":  # No checkpoint paths supplied at publication.
            return check
        raw = _indexed_retirements(org, trusted) if indexed else _retirement_bytes(org, trusted)
        if len(raw) > _LIMIT:
            return dict(status="unknown")
        try:
            if not self._publish(raw) and self._private_bytes() != raw:
                return dict(status="unavailable", reason="occupied")
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", digest=sha256(raw).hexdigest())

    def rebuild_retirement_manifest(self, org, entries, restored, *, latest_digest=None,
                                    allowed_orgs=None, allowed_refs=None):
        """Reconstruct a lost manifest from ordered entries and verified local markers.

        The single writer must supply the latest committed digest independently.
        Check the new file again with current grants before resuming.
        """
        check = self.audit_retirement_inventory(org, entries, restored, allowed_orgs=allowed_orgs,
                                                allowed_refs=allowed_refs)
        if check["status"] != "complete":
            return check
        if not isinstance(latest_digest, str) or not _HASH.fullmatch(latest_digest):
            return dict(status="unknown", reason="missing_latest")
        raw = _retirement_bytes(org, entries)
        if len(raw) > _LIMIT or sha256(raw).hexdigest() != latest_digest:
            return dict(status="unknown", reason="digest_mismatch")
        try:
            if not self._publish(raw):
                return dict(status="unavailable", reason="occupied")
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="rebuilt", digest=latest_digest)

    def _read_retirement_manifest(self, org, digest, allowed_orgs, allowed_refs):
        if (not isinstance(org, str) or not org.strip() or not isinstance(allowed_orgs, list)
                or org not in allowed_orgs or not _valid_audit_refs(allowed_refs)):
            return None, None, dict(status="restricted")
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            return None, None, dict(status="unknown")
        try:
            raw = self._private_bytes()
            if sha256(raw).hexdigest() != digest:
                return None, None, dict(status="unknown", reason="digest_mismatch")
            doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            _require(isinstance(doc, dict) and {"schema", "organization", "entries"} <= set(doc))
            if doc["organization"] != org:
                return None, None, dict(status="restricted")
            if doc["schema"] == _RETIREMENTS:
                _require(len(doc) == 3)
            elif doc["schema"] == _RETIREMENTS_V2 and "legacyDigest" in doc:
                _require(raw == _indexed_retirements(org, doc["entries"]))
            else:
                return None, None, dict(status="unsupported")
            return raw, doc["entries"], None
        except (OSError, ValueError, RecursionError):
            return None, None, dict(status="unknown")

    def transition_retirement_manifest(self, org, restored, destination, *, latest_digest=None,
                                       rollback=False, allowed_orgs=None, allowed_refs=None):
        """Publish a fresh v2 file or verify the previous v1 file before reactivation.

        A single writer supplies the independent latest pin and switches it only
        after success. A rollback target must match the entire current inventory.
        """
        raw, entries, error = self._read_retirement_manifest(
            org, latest_digest, allowed_orgs, allowed_refs)
        if error:
            return error
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        check = self.audit_retirement_inventory(org, entries, restored, **grants)
        if check["status"] != "complete":
            return check
        if type(rollback) is not bool or (json.loads(raw)["schema"] == _RETIREMENTS_V2) != rollback:
            return dict(status="unsupported")
        try:
            target = FlowStore(destination)
            if rollback:
                legacy = _retirement_bytes(org, entries)
                if target._private_bytes() != legacy:
                    return dict(status="unknown", reason="stale_generation")
                return dict(status="rolled_back", digest=sha256(legacy).hexdigest())
            upgraded = _indexed_retirements(org, entries)
            if len(upgraded) > _LIMIT:
                return dict(status="unknown")
            if not target._publish(upgraded):
                return dict(status="unavailable", reason="occupied")
            return dict(status="upgraded", digest=sha256(upgraded).hexdigest())
        except (OSError, TypeError, ValueError):
            return dict(status="unavailable", reason="read_error" if rollback else "write_error")

    def export_legacy_retirement_manifest(self, org, restored, destination, *, latest_digest=None,
                                          allowed_orgs=None, allowed_refs=None):
        """Prepare a fresh v1 copy from a separately pinned v2 inventory.

        Keep the single writer's current pin until transition_retirement_manifest
        verifies the new copy with rollback=True and fresh permissions.
        """
        raw, entries, error = self._read_retirement_manifest(
            org, latest_digest, allowed_orgs, allowed_refs)
        if error:
            return error
        document = json.loads(raw)
        if document["schema"] != _RETIREMENTS_V2:
            return dict(status="unsupported")
        try:
            target = FlowStore(destination)
        except (TypeError, ValueError):
            return dict(status="unavailable", reason="invalid_path")
        # The canonical v2 reader validated legacyDigest against all ordered entries.
        result = target.rebuild_retirement_manifest(
            org, entries, restored, latest_digest=document["legacyDigest"],
            allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if result["status"] != "rebuilt":
            return result
        return dict(status="exported", digest=result["digest"])

    def append_retirement_manifest(self, org, entry, restored, destination, *,
                                   previous_digest=None, latest_digest=None,
                                   allowed_orgs=None, allowed_refs=None):
        """Extend a pinned inventory in a single-writer, caller-owned directory.

        The caller tracks the latest committed digest outside the backup and
        advances it after publication. No outcome authorizes redelivery.
        """
        raw, entries, error = self._read_retirement_manifest(
            org, previous_digest, allowed_orgs, allowed_refs)
        if error:
            return error
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        for group in (entries, [entry]):
            check = self.audit_retirement_inventory(org, group, {}, **grants)
            if check["status"] != "partial":
                return check
        if not isinstance(latest_digest, str) or not _HASH.fullmatch(latest_digest):
            return dict(status="unknown", reason="missing_latest")
        if previous_digest != latest_digest:
            return dict(status="unknown", reason="stale_generation")
        duplicate = entry in entries
        expanded = entries if duplicate else entries + [entry]
        check = self.audit_retirement_inventory(org, expanded, restored, **grants)
        if check["status"] != "complete":
            return check
        if duplicate:
            return dict(status="duplicate", digest=previous_digest)
        try:
            target = FlowStore(destination)
            existed = os.path.lexists(target.path)
        except (OSError, TypeError, ValueError):
            return dict(status="unavailable", reason="invalid_path")
        indexed = json.loads(raw)["schema"] == _RETIREMENTS_V2
        result = target.save_retirement_manifest(org, expanded, indexed=indexed, **grants)
        if existed and result["status"] == "saved":
            result["status"] = "duplicate"
        return result

    def merge_retirement_manifests(self, org, left, right, restored, *, left_latest=None,
                                   right_latest=None, allowed_orgs=None, allowed_refs=None):
        """Publish a fresh v2 union in left-first order under a single writer.

        Supply the current pin for each partition independently of the files.
        Recheck the merged inventory with current grants before resuming.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        merged = {}
        for path, pin in ((left, left_latest), (right, right_latest)):
            try:
                source = FlowStore(path)
            except (TypeError, ValueError):
                return dict(status="unknown")
            _, entries, error = source._read_retirement_manifest(org, pin, allowed_orgs, allowed_refs)
            if error:
                return error
            # Validate each list before deduplication so malformed repeats cannot disappear.
            check = self.audit_retirement_inventory(org, entries, {}, **grants)
            if check["status"] != "partial":
                return check
            for entry in entries:
                previous = merged.setdefault(entry["marker_digest"], entry)
                if previous != entry:
                    return dict(status="conflict")
        union = list(merged.values())
        check = self.audit_retirement_inventory(org, union, restored, **grants)
        if check["status"] != "complete":
            return check
        raw = _indexed_retirements(org, union)
        if len(raw) > _LIMIT:
            return dict(status="unknown")
        try:
            if not self._publish(raw):
                return dict(status="unavailable", reason="occupied")
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="merged", digest=sha256(raw).hexdigest())

    @staticmethod
    def _backup_pairs(directory, entries):
        return {entry["marker_digest"]: (directory / f"{i}.checkpoint", directory / f"{i}.marker")
                for i, entry in enumerate(entries, 1)}

    def check_retirement_backup(self, org, *, latest_digest=None, allowed_orgs=None,
                                allowed_refs=None):
        """Reopen a bundle directory using only the independent pin and current grants."""
        _, entries, error = FlowStore(self.path / "manifest")._read_retirement_manifest(
            org, latest_digest, allowed_orgs, allowed_refs)
        if error:
            return error
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        check = self.audit_retirement_inventory(org, entries, {}, **grants)
        if check["status"] != "partial":
            return check
        return self.audit_retirement_inventory(org, entries, self._backup_pairs(self.path, entries),
                                               **grants)

    def backup_retirement_manifest(self, org, restored, destination, *, latest_digest=None,
                                   allowed_orgs=None, allowed_refs=None):
        """Publish a verified directory at an unused name in a single-writer parent.

        Copy file contents, never links to the sources. A crash can leave a private
        staging directory. The caller retains the latest pin outside the bundle.
        """
        raw, entries, error = self._read_retirement_manifest(
            org, latest_digest, allowed_orgs, allowed_refs)
        if error:
            return error
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        check = self.audit_retirement_inventory(org, entries, restored, **grants)
        if check["status"] != "complete":
            return check
        try:
            target = Path(destination)
            if os.path.lexists(target):
                return dict(status="unavailable", reason="occupied")
            with TemporaryDirectory(dir=target.parent, prefix=".retirement-") as temp:
                stage = Path(temp) / "bundle"
                stage.mkdir(mode=0o700)
                for key, pair in self._backup_pairs(stage, entries).items():
                    for source, copy in zip(restored[key], pair):
                        if not FlowStore(copy)._publish(FlowStore(source)._private_bytes()):
                            raise OSError("occupied staging file")
                if not FlowStore(stage / "manifest")._publish(raw):
                    raise OSError("occupied staging manifest")
                verified = FlowStore(stage).check_retirement_backup(
                    org, latest_digest=latest_digest, **grants)
                if verified["status"] != "complete":
                    return verified
                stage.rename(target)
        except (OSError, TypeError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="backed_up", digest=latest_digest)

    def refresh_retirement_backup(self, org, additions, pairs, destination, *,
                                  latest_digest=None, allowed_orgs=None, allowed_refs=None):
        """Publish a standalone successor from a pinned bundle and new pairs only.

        A single writer supplies the latest independent pin and keeps the old
        directory intact until it has retained the new pin separately.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        raw, entries, error = FlowStore(self.path / "manifest")._read_retirement_manifest(
            org, latest_digest, **grants)
        if error:
            return error
        for group in (entries, additions):
            check = self.audit_retirement_inventory(org, group, {}, **grants)
            if check["status"] != "partial":
                return check
        if not isinstance(pairs, dict) or not set(pairs) <= {e["marker_digest"] for e in additions}:
            return dict(status="unknown")
        expanded = entries + additions
        restored = self._backup_pairs(self.path, entries)
        restored.update(pairs)
        check = self.audit_retirement_inventory(org, expanded, restored, **grants)
        if check["status"] != "complete":
            return check
        try:
            target = Path(destination)
            if self.path.resolve() in target.resolve().parents:
                return dict(status="unavailable", reason="inside_source")
            if os.path.lexists(target):
                return dict(status="unavailable", reason="occupied")
            with TemporaryDirectory(dir=target.parent) as folder:
                index = FlowStore(Path(folder) / "index")
                saved = index.save_retirement_manifest(
                    org, expanded, indexed=json.loads(raw)["schema"] == _RETIREMENTS_V2, **grants)
                if saved["status"] != "saved":
                    return saved
                return index.backup_retirement_manifest(
                    org, restored, target, latest_digest=saved["digest"], **grants)
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unavailable", reason="write_error")

    def export_retirement_delta(self, org, base_count, destination, *, base_digest, latest_digest,
                                allowed_orgs=None, allowed_refs=None):
        """Copy only the suffix of an append-only, same-format backup as a smaller bundle."""
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        raw, entries, error = FlowStore(self.path / "manifest")._read_retirement_manifest(
            org, latest_digest, **grants)
        if error:
            return error
        check = self.audit_retirement_inventory(org, entries, {}, **grants)
        if check["status"] != "partial":
            return check
        indexed = json.loads(raw)["schema"] == _RETIREMENTS_V2
        encode = _indexed_retirements if indexed else _retirement_bytes
        if (type(base_count) is not int or not 0 < base_count < len(entries)
                or sha256(encode(org, entries[:base_count])).hexdigest() != base_digest):
            return dict(status="unknown", reason="base_mismatch")
        additions = entries[base_count:]
        pairs = self._backup_pairs(self.path, entries)
        selected = {e["marker_digest"]: pairs[e["marker_digest"]] for e in additions}
        try:
            target = Path(destination)
            if self.path.resolve() in target.resolve().parents:
                return dict(status="unavailable", reason="inside_source")
            with TemporaryDirectory(dir=target.parent) as folder:
                index = FlowStore(Path(folder) / "index")
                saved = index.save_retirement_manifest(org, additions, indexed=indexed, **grants)
                if saved["status"] != "saved":
                    return saved
                return index.backup_retirement_manifest(
                    org, selected, target, latest_digest=saved["digest"], **grants)
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unavailable", reason="write_error")

    def apply_retirement_delta(self, org, delta, destination, *, base_digest, delta_digest,
                               latest_digest, allowed_orgs=None, allowed_refs=None):
        """Require an independent pin for the entire successor before publishing it."""
        return self.apply_retirement_delta_chain(
            org, [(delta, delta_digest, latest_digest)], destination, base_digest=base_digest,
            latest_digest=latest_digest, allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)

    def apply_retirement_delta_chain(self, org, chain, destination, *, base_digest, latest_digest,
                                     allowed_orgs=None, allowed_refs=None):
        """Verify ordered (bundle, delta pin, resulting inventory pin) steps in memory.

        The independent latest pin also detects a missing tail. Only the final
        inventory is published, using the same single-writer contract as refresh.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        raw, entries, error = FlowStore(self.path / "manifest")._read_retirement_manifest(
            org, base_digest, **grants)
        if error:
            return error
        check = self.audit_retirement_inventory(org, entries, {}, **grants)
        if check["status"] != "partial":
            return check
        if not isinstance(chain, (tuple, list)) or not 1 <= len(chain) <= 64 - len(entries):
            return dict(status="unknown")
        encode = _indexed_retirements if json.loads(raw)["schema"] == _RETIREMENTS_V2 else _retirement_bytes
        additions, pairs = [], {}
        for step in chain:
            if not isinstance(step, (tuple, list)) or len(step) != 3:
                return dict(status="unknown")
            delta, digest, successor = step
            try:
                source = Path(delta)
                if source.resolve() in Path(destination).resolve().parents:
                    return dict(status="unavailable", reason="inside_source")
            except (OSError, TypeError, ValueError, RuntimeError):
                return dict(status="unavailable", reason="invalid_path")
            _, group, error = FlowStore(source / "manifest")._read_retirement_manifest(
                org, digest, **grants)
            if error:
                return error
            check = self.audit_retirement_inventory(org, group, {}, **grants)
            if check["status"] != "partial":
                return check
            additions.extend(group)
            if len(entries) + len(additions) > 64:
                return dict(status="unknown")
            if sha256(encode(org, entries + additions)).hexdigest() != successor:
                return dict(status="unknown", reason="digest_mismatch")
            pairs.update(self._backup_pairs(source, group))
        if successor != latest_digest:
            return dict(status="unknown", reason="digest_mismatch")
        return self.refresh_retirement_backup(
            org, additions, pairs, destination, latest_digest=base_digest, **grants)

    def repair_retirement_delta_chain(self, org, trusted, chain, destination, *, base_digest,
                                      latest_digest, allowed_orgs=None, allowed_refs=None):
        """Locate broken bundles before publishing, with a separately retained inventory.

        Each step is (path, entry count, delta pin, cumulative pin). Retry with
        only the missing or damaged paths replaced. Later intact bundles are
        reusable, but their application remains deferred until the gap closes.
        The base format is also the required delta format for this operation.
        """
        return self._publish_retirement_chain(
            org, trusted, chain, destination, base_digest, latest_digest, allowed_orgs, allowed_refs,
            compact=False)

    def compact_retirement_delta_chain(self, org, trusted, chain, destination, *, base_digest,
                                       latest_digest, allowed_orgs=None, allowed_refs=None):
        """Publish only the verified additions, using the repair chain's four-field steps.

        Retain the returned delta pin separately. Applying it still requires
        the original base and independent final inventory pins.
        """
        return self._publish_retirement_chain(
            org, trusted, chain, destination, base_digest, latest_digest, allowed_orgs, allowed_refs,
            compact=True)

    def reconcile_retirement_branches(self, org, right, *, base_count, base_digest,
                                      left_digest, right_digest, destination=None,
                                      approved_digest=None, allowed_orgs=None, allowed_refs=None):
        """Compare two pinned v2 bundles. Publish a left-first union only with a separate pin.

        Positions start at one in each source. A single writer controls both
        sources and the target parent throughout the operation.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if type(base_count) is not int or base_count < 1:
            return dict(status="unknown", reason="invalid_base")
        try:
            roots = self.path.resolve(), Path(right).resolve()
            if roots[0] == roots[1]:
                return dict(status="unknown", reason="alias")
            if destination is not None and any(
                    root in Path(destination).resolve().parents for root in roots):
                return dict(status="unavailable", reason="inside_source")
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unavailable", reason="invalid_path")
        branches, pairs = [], {}
        for root, pin in zip(roots, (left_digest, right_digest)):
            manifest = FlowStore(root / "manifest")
            raw, entries, error = manifest._read_retirement_manifest(org, pin, **grants)
            if error:
                if error["status"] == "unknown" and not manifest.path.exists():
                    return dict(status="partial", reason="missing_branch")
                return error
            if json.loads(raw)["schema"] != _RETIREMENTS_V2:
                return dict(status="unsupported")
            check = FlowStore(root).check_retirement_backup(org, latest_digest=pin, **grants)
            if check["status"] != "complete":
                return dict(status="partial", reason="damaged_branch") if check["status"] == "partial" else check
            if (len(entries) < base_count or
                    sha256(_indexed_retirements(org, entries[:base_count])).hexdigest() != base_digest):
                return dict(status="conflict", reason="different_base")
            branches.append(entries)
            pairs.update(self._backup_pairs(root, entries))
        left, right = branches
        prefix = 0
        for a, b in zip(left, right):
            if a != b:
                break
            prefix += 1
        left_only = [i for i, row in enumerate(left, 1) if row not in right]
        right_only = [i for i, row in enumerate(right, 1) if row not in left]
        union = left + [right[i - 1] for i in right_only]
        check = self.audit_retirement_inventory(org, union, pairs, **grants)
        if check["status"] == "conflict":
            return dict(status="conflict", reason="overlapping_reference")
        if check["status"] != "complete":
            return check
        digest = sha256(_indexed_retirements(org, union)).hexdigest()
        report = dict(commonPrefix=prefix, leftOnly=left_only, rightOnly=right_only, digest=digest)
        if destination is None:
            return dict(status="compared", **report)
        if digest != approved_digest:
            return dict(status="unknown", reason="approval_mismatch")
        try:
            with TemporaryDirectory(dir=Path(destination).parent) as folder:
                index = FlowStore(Path(folder) / "index")
                saved = index.save_retirement_manifest(org, union, indexed=True, **grants)
                if saved["status"] != "saved":
                    return saved
                result = index.backup_retirement_manifest(
                    org, pairs, destination, latest_digest=digest, **grants)
                if result["status"] == "backed_up":
                    result.update(report)
                return result
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")

    def sync_retirement_branch(self, org, trusted, donor, destination, *, current_digest,
                               donor_digest, approved_digest, allowed_orgs=None, allowed_refs=None):
        """Restore an independently approved v2 union from two single-writer locations.

        Read both manifests, but fetch checkpoint and marker bytes from the donor
        only for entries absent locally. A damaged local pair requires repair.
        """
        result = self.sync_retirement_sources(
            org, trusted, [(donor, donor_digest)], destination, current_digest=current_digest,
            approved_digest=approved_digest, allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        result.pop("missingPositions", None)
        return result

    def sync_retirement_sources(self, org, trusted, donors, destination, *, current_digest,
                                approved_digest, allowed_orgs=None, allowed_refs=None,
                                record_sources=False):
        """Fill an approved inventory from ordered (directory, v2 pin) donors.

        The first occurrence supplies each pair. Never mask damage with a later
        duplicate. Missing positions are one-based in the authorized inventory.
        With record_sources, keep the returned receiptDigest independently
        of the new bundle. A current inventory transfers nothing and produces
        no new receipt. A single writer controls the target parent.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        check = self.audit_retirement_inventory(org, trusted, {}, **grants)
        if check["status"] != "partial":
            return check
        if sha256(_indexed_retirements(org, trusted)).hexdigest() != approved_digest:
            return dict(status="unknown", reason="approval_mismatch")
        try:
            if (not isinstance(donors, (list, tuple)) or not 1 <= len(donors) <= 64
                    or any(not isinstance(d, (tuple, list)) or len(d) != 2 for d in donors)):
                return dict(status="unknown", reason="invalid_sources")
            sources = [(self.path.resolve(), current_digest)]
            sources.extend((Path(path).resolve(), pin) for path, pin in donors)
            roots = {root for root, _ in sources}
            target = Path(destination).resolve()
            if len(roots) != len(sources):
                return dict(status="unknown", reason="alias")
            if any(root in target.parents for root in roots):
                return dict(status="unavailable", reason="inside_source")
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unavailable", reason="invalid_path")

        pairs, origins = {}, {}
        for root, pin in sources:
            raw, rows, error = FlowStore(root / "manifest")._read_retirement_manifest(org, pin, **grants)
            if error:
                return error
            if json.loads(raw)["schema"] != _RETIREMENTS_V2:
                return dict(status="unsupported")
            check = self.audit_retirement_inventory(org, rows, {}, **grants)
            if check["status"] != "partial":
                return check
            if any(row not in trusted for row in rows):
                return dict(status="conflict", reason="outside_approval")
            for position, (key, pair) in enumerate(self._backup_pairs(root, rows).items(), 1):
                if key not in pairs:
                    pairs[key] = pair
                    origins[key] = dict(sourceDigest=pin, sourcePosition=position)
            if root == sources[0][0]:
                local_count = len(rows)
                if rows == trusted:
                    verified = self.audit_retirement_inventory(org, trusted, pairs, **grants)
                    if verified["status"] != "complete":
                        return verified
                    return dict(status="current", digest=approved_digest, transferred=0)
        if len(pairs) != len(trusted):
            missing = [i for i, row in enumerate(trusted, 1) if row["marker_digest"] not in pairs]
            return dict(status="partial", reason="missing_entries", missingPositions=missing)
        try:
            with TemporaryDirectory(dir=target.parent) as folder:
                index = FlowStore(Path(folder) / "index")
                saved = index.save_retirement_manifest(org, trusted, indexed=True, **grants)
                if saved["status"] != "saved":
                    return saved
                bundle = Path(folder) / "received" if record_sources else destination
                result = index.backup_retirement_manifest(
                    org, pairs, bundle, latest_digest=approved_digest, **grants)
                if record_sources and result["status"] == "backed_up":
                    items = [dict(approvedPosition=i, **origins[row["marker_digest"]])
                             for i, row in enumerate(trusted, 1)]
                    raw = json.dumps(dict(approvedDigest=approved_digest, items=items),
                                     sort_keys=True, separators=(",", ":")).encode()
                    receipt = FlowStore(bundle / "sources")
                    if len(raw) > _LIMIT or not receipt._publish(raw) or receipt._private_bytes() != raw:
                        raise OSError("receipt publication failed")
                    if os.path.lexists(destination):
                        return dict(status="unavailable", reason="occupied")
                    bundle.rename(destination)
                    result["receiptDigest"] = sha256(raw).hexdigest()
                if result["status"] == "backed_up":
                    result["transferred"] = len(trusted) - local_count
                return result
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")

    def retirement_source_receipt(self, org, *, approved_digest, receipt_digest,
                                  allowed_orgs=None, allowed_refs=None):
        """Recheck the restored inventory and separately pinned receipt under current grants."""
        check = self.check_retirement_backup(org, latest_digest=approved_digest,
                                             allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if check["status"] != "complete":
            return dict(status=check["status"])
        try:
            raw = FlowStore(self.path / "sources")._private_bytes()
            _require(sha256(raw).hexdigest() == receipt_digest)
            doc = json.loads(raw, object_pairs_hook=_unique)
            _require(isinstance(doc, dict) and set(doc) == {"approvedDigest", "items"}
                     and doc["approvedDigest"] == approved_digest)
            items = doc["items"]
            _validate_source_items(items, len(check["batches"]))
            return dict(status="verified", items=items)
        except (OSError, ValueError, RecursionError):
            return dict(status="unknown", reason="unverified_receipt")

    def retirement_source_quarantine(self, org, record_path, *, source_digest, approved_digest,
                                     receipt_digest, allowed_orgs=None, allowed_refs=None, save=False):
        """Save once or reopen a review list for one withdrawn supplier digest.

        Keep the approval, receipt and withdrawal pins independently. An unused
        digest means only that no approved pair came from it, never clearance.
        """
        receipt = self.retirement_source_receipt(
            org, approved_digest=approved_digest, receipt_digest=receipt_digest,
            allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if receipt["status"] != "verified":
            return receipt
        if not isinstance(source_digest, str) or not _HASH.fullmatch(source_digest):
            return dict(status="unknown", reason="invalid_source")
        positions = [row["approvedPosition"] for row in receipt["items"]
                     if row["sourceDigest"] == source_digest]
        raw = json.dumps(dict(schema="jjamtong.retirement-quarantine.v1", approvedDigest=approved_digest,
                              receiptDigest=receipt_digest, sourceDigest=source_digest, positions=positions),
                         sort_keys=True, separators=(",", ":")).encode()
        try:
            record = FlowStore(record_path)
            if self.path.resolve() in record.path.resolve().parents:
                return dict(status="unavailable", reason="inside_source")
            if save is True and not record._publish(raw):
                return dict(status="unavailable", reason="occupied")
            _require(record._private_bytes() == raw)
        except OSError:
            if save is True:
                return dict(status="unavailable", reason="write_error")
            return dict(status="unknown", reason="unverified_quarantine")
        except (TypeError, ValueError, RuntimeError):
            return dict(status="unknown", reason="unverified_quarantine")
        return dict(status="review_required" if positions else "unused", positions=positions)

    def replace_retirement_source(self, org, record_path, donor, destination, *, source_digest,
                                  approved_digest, receipt_digest, donor_digest,
                                  allowed_orgs=None, allowed_refs=None):
        """Replace only quarantined pairs, publishing a new bundle and pinned receipt.

        A single writer owns the parent. The caller independently approves the
        donor and retains the new receipt pin for retirement_source_receipt.
        Distinct files cannot establish independent administrative control.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        pins = dict(approved_digest=approved_digest, receipt_digest=receipt_digest)
        review = self.retirement_source_quarantine(
            org, record_path, source_digest=source_digest, **pins, **grants)
        if review["status"] != "review_required":
            return review
        if donor_digest in (source_digest, approved_digest):
            return dict(status="unknown", reason="non_independent_source")
        try:
            root, supply = self.path.resolve(), Path(donor).resolve()
            target = Path(destination)
            if root == supply or root in supply.parents or supply in root.parents:
                return dict(status="unknown", reason="alias")
            if any(p in target.resolve().parents for p in (root, supply)):
                return dict(status="unavailable", reason="inside_source")
            if os.path.lexists(target):
                return dict(status="unavailable", reason="occupied")
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unavailable", reason="invalid_path")

        receipt = self.retirement_source_receipt(org, **pins, **grants)
        if receipt["status"] != "verified":
            return receipt
        check = FlowStore(supply).check_retirement_backup(org, latest_digest=donor_digest, **grants)
        if check["status"] != "complete":
            return dict(status=check["status"])
        manifest = FlowStore(root / "manifest")
        _, approved, error = manifest._read_retirement_manifest(org, approved_digest, **grants)
        if error:
            return error
        _, supplied, error = FlowStore(supply / "manifest")._read_retirement_manifest(
            org, donor_digest, **grants)
        if error:
            return error
        if any(row not in approved for row in supplied):
            return dict(status="conflict", reason="outside_approval")
        pairs = self._backup_pairs(root, approved)
        replacements = self._backup_pairs(supply, supplied)
        items = receipt["items"]
        try:
            for position in review["positions"]:
                row = approved[position - 1]
                if row not in supplied:
                    return dict(status="partial", reason="missing_replacement")
                key = row["marker_digest"]
                if any(a.samefile(b) for a, b in zip(pairs[key], replacements[key])):
                    return dict(status="unknown", reason="alias")
                pairs[key] = replacements[key]
                items[position - 1] = dict(approvedPosition=position, sourceDigest=donor_digest,
                                           sourcePosition=supplied.index(row) + 1)
            raw = json.dumps(dict(approvedDigest=approved_digest, items=items),
                             sort_keys=True, separators=(",", ":")).encode()
            pin = sha256(raw).hexdigest()
            with TemporaryDirectory(dir=target.parent) as folder:
                stage = Path(folder) / "replacement"
                result = manifest.backup_retirement_manifest(
                    org, pairs, stage, latest_digest=approved_digest, **grants)
                if result["status"] != "backed_up":
                    return dict(status=result["status"])
                if not FlowStore(stage / "sources")._publish(raw):
                    raise OSError("occupied receipt")
                reopened = FlowStore(stage).retirement_source_receipt(
                    org, approved_digest=approved_digest, receipt_digest=pin, **grants)
                if reopened != dict(status="verified", items=items):
                    return dict(status="unknown", reason="unverified_receipt")
                stage.rename(target)
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="replaced", positions=review["positions"], digest=approved_digest,
                    receiptDigest=pin)

    def retirement_replacement_history(self, org, trusted, *, approved_digest, withdrawn_digest,
                                       donor_digest, before_digest, after_digest,
                                       allowed_orgs=None, allowed_refs=None, receipts=None):
        """Archive two independently pinned source lists, or reopen without the old backup.

        The caller retains the approved inventory, withdrawal, donor and receipt
        pins separately. This establishes source changes, not physical recovery.
        """
        check = self.audit_retirement_inventory(org, trusted, {}, allowed_orgs=allowed_orgs,
                                                allowed_refs=allowed_refs)
        if check["status"] != "partial":
            return dict(status=check["status"])
        saving = receipts is not None
        try:
            pins = (approved_digest, withdrawn_digest, donor_digest, before_digest, after_digest)
            _require(all(isinstance(p, str) and _HASH.fullmatch(p) for p in pins))
            _require(len(set(pins)) == len(pins))
            _require(sha256(_indexed_retirements(org, trusted)).hexdigest() == approved_digest)
            if not saving:
                raw = self._private_bytes()
                receipts = json.loads(raw, object_pairs_hook=_unique)["receipts"]
            _require(isinstance(receipts, dict) and set(receipts) == {"before", "after"})
            before, after = receipts["before"], receipts["after"]
            for items, pin in ((before, before_digest), (after, after_digest)):
                _validate_source_items(items, len(trusted))
                encoded = json.dumps(dict(approvedDigest=approved_digest, items=items),
                                     sort_keys=True, separators=(",", ":")).encode()
                _require(sha256(encoded).hexdigest() == pin)
                _require(len({(i["sourceDigest"], i["sourcePosition"]) for i in items}) == len(items))
            changes = []
            for old, new in zip(before, after):
                if old["sourceDigest"] != withdrawn_digest:
                    _require(old == new)
                    continue
                _require(new["sourceDigest"] == donor_digest)
                changes.append(dict(approvedPosition=old["approvedPosition"],
                                    previousPosition=old["sourcePosition"],
                                    replacementPosition=new["sourcePosition"]))
            _require(changes)
            report = dict(reason="source_withdrawn", approvedDigest=approved_digest,
                          withdrawnDigest=withdrawn_digest, donorDigest=donor_digest, changes=changes)
            record = dict(schema="jjamtong.retirement-history.v1", receipts=receipts, **report)
            expected = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
            _require(len(expected) <= _LIMIT)
            if saving:
                if not self._publish(expected):
                    return dict(status="unavailable", reason="occupied")
                raw = self._private_bytes()
            _require(raw == expected)
            return dict(status="saved" if saving else "verified", **report)
        except OSError:
            if saving:
                return dict(status="unavailable", reason="write_error")
        except (ValueError, TypeError, KeyError, RecursionError):
            pass
        return dict(status="unknown", reason="unverified_history")

    def retirement_donor_withdrawal(self, org, trusted, destination, *, approved_digest,
                                    withdrawn_digest, donor_digest, before_digest, after_digest,
                                    allowed_orgs=None, allowed_refs=None, source=None):
        """Copy unaffected pairs at their original positions, or reopen without the source.

        This store is the separately retained history. The caller identifies the
        newly withdrawn donor and supplies independent pins and current grants.
        The destination is a partial recovery, never a replacement approval.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        history = self.retirement_replacement_history(
            org, trusted, approved_digest=approved_digest, withdrawn_digest=withdrawn_digest,
            donor_digest=donor_digest, before_digest=before_digest, after_digest=after_digest, **grants)
        if history["status"] != "verified":
            return history
        unknown = dict(status="unknown", reason="unverified_recovery")
        try:
            target = Path(destination)
            # The donor may already have supplied other entries before the replacement.
            items = json.loads(self._private_bytes(), object_pairs_hook=_unique)["receipts"]["after"]
            _validate_source_items(items, len(trusted))
            receipt = json.dumps(dict(approvedDigest=approved_digest, items=items),
                                 sort_keys=True, separators=(",", ":")).encode()
            _require(sha256(receipt).hexdigest() == after_digest)
            held = [r["approvedPosition"] for r in items if r["sourceDigest"] == donor_digest]
            restored = [i for i in range(1, len(trusted) + 1) if i not in held]
            selected = [trusted[i-1] for i in restored]
            report = dict(held=held, restored=restored, approvedDigest=approved_digest,
                          donorDigest=donor_digest, receiptDigest=after_digest)
            raw = json.dumps(dict(schema="jjamtong.retirement-withdrawal.v1", **report),
                             sort_keys=True, separators=(",", ":")).encode()

            def pairs(folder):
                paths = self._backup_pairs(folder, trusted)
                return {r["marker_digest"]: paths[r["marker_digest"]] for r in selected}

            def verify(folder):
                paths = pairs(folder)
                expected = {p for pair in paths.values() for p in pair}
                expected.add(folder / "withdrawal")
                _require(not folder.is_symlink() and set(folder.iterdir()) == expected)
                _require(FlowStore(folder / "withdrawal")._private_bytes() == raw)
                if selected:
                    check = self.audit_retirement_inventory(org, selected, paths, **grants)
                    _require(check["status"] == "complete")

            if source is None:
                verify(target)
            else:
                original = FlowStore(source)
                _require(original.path.resolve() not in target.resolve().parents)
                if os.path.lexists(target):
                    return dict(status="unavailable", reason="occupied")
                check = original.retirement_source_receipt(
                    org, approved_digest=approved_digest, receipt_digest=after_digest, **grants)
                _require(check == dict(status="verified", items=items))
                try:
                    with TemporaryDirectory(dir=target.parent) as folder:
                        stage = Path(folder) / "partial"
                        stage.mkdir(mode=0o700)
                        originals = pairs(original.path)
                        for key, pair in pairs(stage).items():
                            for src, dst in zip(originals[key], pair):
                                _require(FlowStore(dst)._publish(FlowStore(src)._private_bytes()))
                        _require(FlowStore(stage / "withdrawal")._publish(raw))
                        verify(stage)
                        stage.rename(target)
                except OSError:
                    return dict(status="unavailable", reason="write_error")
            return dict(status="partial" if restored else "all_held", **report)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError):
            return unknown

    def replenish_retirement_held(self, org, trusted, partial, supply, destination, *,
                                  supply_digest, approved_digest, withdrawn_digest,
                                  donor_digest, before_digest, after_digest,
                                  allowed_orgs=None, allowed_refs=None, verify_only=False):
        """Complete a withdrawal in a fresh directory under a single writer.

        Supply approval and current grants come from the caller. Keep the returned
        receipt pin separately for retirement_source_receipt. Distinct indexed
        inventories do not prove independent physical storage.

        After a lost response, verify_only re-derives the expected receipt from
        those same approvals without writing. A missing destination is not proof
        that publication never occurred. Retry separately in a fresh directory.
        """
        if type(verify_only) is not bool:
            return dict(status="unknown", reason="invalid_mode")
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        recovery = self.retirement_donor_withdrawal(
            org, trusted, partial, approved_digest=approved_digest, withdrawn_digest=withdrawn_digest,
            donor_digest=donor_digest, before_digest=before_digest, after_digest=after_digest, **grants)
        if recovery["status"] not in ("partial", "all_held"):
            return recovery
        if supply_digest in (approved_digest, withdrawn_digest, donor_digest):
            return dict(status="unknown", reason="non_independent_source")
        try:
            root, fresh, target = Path(partial).resolve(), Path(supply).resolve(), Path(destination)
            if root == fresh or root in fresh.parents or fresh in root.parents:
                return dict(status="unknown", reason="alias")
            if target.resolve() in (root, fresh) or any(p in target.resolve().parents for p in (root, fresh)):
                return dict(status="unavailable", reason="inside_source")
            if not verify_only and os.path.lexists(target):
                return dict(status="unavailable", reason="occupied")
            items = json.loads(self._private_bytes(), object_pairs_hook=_unique)["receipts"]["after"]
            receipt = dict(approvedDigest=approved_digest, items=items)
            original = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
            _require(sha256(original).hexdigest() == after_digest)
        except (OSError, TypeError, KeyError, ValueError, RuntimeError):
            return dict(status="unknown", reason="unverified_input")
        check = FlowStore(fresh).check_retirement_backup(org, latest_digest=supply_digest, **grants)
        if check["status"] != "complete":
            return dict(status=check["status"])
        _, supplied, error = FlowStore(fresh / "manifest")._read_retirement_manifest(
            org, supply_digest, **grants)
        if error:
            return error
        if (sha256(_indexed_retirements(org, supplied)).hexdigest() != supply_digest
                or any(row not in trusted for row in supplied)):
            return dict(status="conflict", reason="outside_approval")
        pairs = self._backup_pairs(root, trusted)
        replacements = self._backup_pairs(fresh, supplied)
        for position in recovery["held"]:
            row = trusted[position - 1]
            if row not in supplied:
                return dict(status="partial", reason="missing_replacement")
            key = row["marker_digest"]
            pairs[key] = replacements[key]
            items[position - 1] = dict(approvedPosition=position, sourceDigest=supply_digest,
                                       sourcePosition=supplied.index(row) + 1)
        raw = json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
        pin = sha256(raw).hexdigest()
        if verify_only:
            try:
                if not stat.S_ISDIR(target.lstat().st_mode):
                    return dict(status="unknown", reason="invalid_destination")
            except FileNotFoundError:
                return dict(status="unknown", reason="missing_destination")
            except OSError:
                return dict(status="unavailable", reason="read_error")
            existing = FlowStore(target).retirement_source_receipt(
                org, approved_digest=approved_digest, receipt_digest=pin, **grants)
            if existing["status"] != "verified":
                return existing
            if existing["items"] != items:
                return dict(status="unknown", reason="unverified_receipt")
            return dict(status="verified", positions=recovery["held"], digest=approved_digest,
                        supplyDigest=supply_digest, receiptDigest=pin)
        try:
            with TemporaryDirectory(dir=target.parent) as folder:
                stage = Path(folder) / "complete"
                manifest = FlowStore(Path(folder) / "index")
                if not manifest._publish(_indexed_retirements(org, trusted)):
                    raise OSError("occupied manifest")
                result = manifest.backup_retirement_manifest(
                    org, pairs, stage, latest_digest=approved_digest, **grants)
                if result["status"] != "backed_up":
                    return result
                if not FlowStore(stage / "sources")._publish(raw):
                    raise OSError("occupied receipt")
                verified = FlowStore(stage).retirement_source_receipt(
                    org, approved_digest=approved_digest, receipt_digest=pin, **grants)
                if verified != dict(status="verified", items=items):
                    return dict(status="unknown", reason="unverified_receipt")
                stage.rename(target)
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="replenished", positions=recovery["held"], digest=approved_digest,
                    supplyDigest=supply_digest, receiptDigest=pin)

    def export_retirement_replenishment(self, org, destination, *, approved_digest,
                                         receipt_digest, expected_items,
                                         allowed_orgs=None, allowed_refs=None):
        """Archive a verified source receipt outside a single-writer bundle.

        The caller keeps both pins and selects the storage failure domain.
        """
        verified = self.retirement_source_receipt(
            org, approved_digest=approved_digest, receipt_digest=receipt_digest,
            allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if verified["status"] != "verified":
            return verified
        try:
            _validate_source_items(expected_items, len(verified["items"]))
            _require(expected_items == verified["items"])
            raw = FlowStore(self.path / "sources")._private_bytes()
            expected = dict(approvedDigest=approved_digest, items=expected_items)
            _require(sha256(raw).hexdigest() == receipt_digest and
                     raw == json.dumps(expected, sort_keys=True, separators=(",", ":")).encode())
        except (OSError, ValueError, TypeError):
            return dict(status="unknown", reason="unverified_receipt")
        try:
            target = FlowStore(destination)
            parent = target.path.parent.resolve(strict=True)
            if any(self.path.samefile(p) for p in (parent, *parent.parents)):
                return dict(status="unavailable", reason="inside_source")
            if os.path.lexists(target.path) or not target._publish(raw):
                return dict(status="unavailable", reason="occupied")
            if target._private_bytes() != raw:
                raise OSError("receipt readback failed")
        except (OSError, ValueError, TypeError, RuntimeError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="exported", digest=approved_digest, receiptDigest=receipt_digest)

    def repair_retirement_replenishment(self, org, saved_receipt, destination, *,
                                         approved_digest, receipt_digest, expected_items,
                                         allowed_orgs=None, allowed_refs=None):
        """Copy an intact replenishment missing only its source receipt.

        A single writer supplies independently approved inventory and receipt pins
        and the expected provenance per position. Never infer it from data files.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        manifest = FlowStore(self.path / "manifest")
        _, entries, error = manifest._read_retirement_manifest(org, approved_digest, **grants)
        if error:
            return error
        check = self.check_retirement_backup(org, latest_digest=approved_digest, **grants)
        if check["status"] != "complete":
            return dict(status=check["status"])
        pairs = self._backup_pairs(self.path, entries)
        try:
            source = self.path.resolve()
            target = Path(destination)
            copy = Path(saved_receipt)
            if source in target.resolve().parents or source in copy.resolve().parents:
                return dict(status="unavailable", reason="inside_source")
            if os.path.lexists(target) or os.path.lexists(self.path / "sources"):
                return dict(status="unavailable", reason="occupied")
            _require(stat.S_ISDIR(self.path.lstat().st_mode))
            raw = FlowStore(copy)._private_bytes()
            _require(sha256(raw).hexdigest() == receipt_digest)
            _validate_source_items(expected_items, len(entries))
            expected = dict(approvedDigest=approved_digest, items=expected_items)
            _require(raw == json.dumps(expected, sort_keys=True, separators=(",", ":")).encode())
        except (OSError, ValueError, TypeError, RuntimeError):
            return dict(status="unknown", reason="unverified_receipt")
        try:
            with TemporaryDirectory(dir=target.parent) as folder:
                stage = Path(folder) / "repaired"
                result = manifest.backup_retirement_manifest(
                    org, pairs, stage, latest_digest=approved_digest, **grants)
                if result["status"] != "backed_up":
                    return result
                if not FlowStore(stage / "sources")._publish(raw):
                    raise OSError("occupied receipt")
                verified = FlowStore(stage).retirement_source_receipt(
                    org, approved_digest=approved_digest, receipt_digest=receipt_digest, **grants)
                if verified != dict(status="verified", items=expected_items):
                    return dict(status="unknown", reason="unverified_receipt")
                stage.rename(target)
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="repaired", digest=approved_digest, receiptDigest=receipt_digest)

    def salvage_retirement_replenishment(self, org, replica, saved_receipt, destination, *,
                                           approved_digest, receipt_digest, expected_items,
                                           allowed_orgs=None, allowed_refs=None, saved_manifest=None,
                                           donor=None, record_provenance=False):
        """Recover complementary losses with local manifests or a separate pinned index.

        Supplying saved_manifest explicitly selects total metadata loss. Both
        copies must lack their index and receipt, with neither inferred from data.
        Only this mode accepts a separate donor pinned to the same inventory.
        Set record_provenance in this mode to retain fragment choices. Keep the
        returned provenanceDigest independently alongside the two original pins.

        Single writer only. Reconstruct privately so no receipt-less bundle becomes
        visible at the destination. Surviving source receipts must match the pin.
        """
        if record_provenance and saved_manifest is None:
            return dict(status="unsupported")
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        try:
            roots = (self.path, Path(replica))
            target, copy = Path(destination), Path(saved_receipt)
            if donor is not None:
                if saved_manifest is None:
                    return dict(status="unsupported")
                donor = Path(donor)
                try:
                    if not stat.S_ISDIR(donor.lstat().st_mode):
                        return dict(status="unknown", reason="invalid_source")
                except FileNotFoundError:
                    return dict(status="partial", reason="missing_donor")
                if any(donor.resolve() in p.resolve().parents for p in (target, copy, Path(saved_manifest))):
                    return dict(status="unavailable", reason="inside_source")
            if os.path.lexists(target):
                return dict(status="unavailable", reason="occupied")
            for root in roots:
                if not stat.S_ISDIR(root.lstat().st_mode):
                    return dict(status="unknown", reason="invalid_source")
                if any(root.resolve() in p.resolve().parents for p in (target, copy)):
                    return dict(status="unavailable", reason="inside_source")
            with TemporaryDirectory(dir=target.parent) as folder:
                stage = Path(folder) / "combined"
                if saved_manifest is None:
                    result = self.salvage_retirement_backup(
                        org, replica, stage, latest_digest=approved_digest, **grants)
                else:
                    index = Path(saved_manifest)
                    if roots[0].samefile(roots[1]):
                        return dict(status="unavailable", reason="alias")
                    for root in roots:
                        if root.resolve() in index.resolve().parents:
                            return dict(status="unavailable", reason="inside_source")
                    result = FlowStore(index).reindex_retirement_backup(
                        org, *roots, stage, latest_digest=approved_digest, donor=donor,
                        include_fragments=record_provenance, **grants)
                if result["status"] != "backed_up":
                    return result
                for root in roots:
                    receipt = root / "sources"
                    if os.path.lexists(receipt):
                        if saved_manifest is not None:
                            return dict(status="unknown", reason="receipt_present")
                        raw = FlowStore(receipt)._private_bytes()
                        if sha256(raw).hexdigest() != receipt_digest:
                            return dict(status="unknown", reason="unverified_receipt")
                pins = dict(approved_digest=approved_digest, receipt_digest=receipt_digest, **grants)
                output = Path(folder) / "audited" if record_provenance else target
                repaired = FlowStore(stage).repair_retirement_replenishment(
                    org, copy, output, expected_items=expected_items, **pins)
                if not record_provenance or repaired["status"] != "repaired":
                    return repaired
                audit = dict(schema="jjamtong.retirement-fragments.v1", approvedDigest=approved_digest,
                             receiptDigest=receipt_digest, fragments=result["fragments"])
                raw = json.dumps(audit, sort_keys=True, separators=(",", ":")).encode()
                pin = sha256(raw).hexdigest()
                if not FlowStore(output / "fragments")._publish(raw):
                    raise OSError("occupied fragment record")
                verified = FlowStore(output).retirement_fragment_provenance(
                    org, provenance_digest=pin, **pins)
                if verified != dict(status="verified", fragments=result["fragments"]):
                    return dict(status="unknown", reason="unverified_provenance")
                output.rename(target)
                return dict(repaired, provenanceDigest=pin)
        except (OSError, ValueError, TypeError, RuntimeError):
            return dict(status="unavailable", reason="write_error")

    def retirement_fragment_provenance(self, org, *, approved_digest, receipt_digest,
                                        provenance_digest, allowed_orgs=None, allowed_refs=None):
        """Check current grants, the original receipt and each restored fragment before disclosure."""
        receipt = self.retirement_source_receipt(
            org, approved_digest=approved_digest, receipt_digest=receipt_digest,
            allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if receipt["status"] != "verified":
            return receipt
        return self._fragment_record("fragments", len(receipt["items"]), approved_digest,
                                     receipt_digest, provenance_digest)

    def _fragment_record(self, filename, count, approved_digest, receipt_digest, provenance_digest):
        try:
            raw = FlowStore(self.path / filename)._private_bytes()
            _require(sha256(raw).hexdigest() == provenance_digest)
            doc = json.loads(raw, object_pairs_hook=_unique)
            _require(isinstance(doc, dict) and set(doc) == {
                "schema", "approvedDigest", "receiptDigest", "fragments"})
            _require(doc["schema"] == "jjamtong.retirement-fragments.v1" and
                     doc["approvedDigest"] == approved_digest and doc["receiptDigest"] == receipt_digest)
            rows = doc["fragments"]
            _require(isinstance(rows, list) and len(rows) == 2 * count)
            for i, row in enumerate(rows):
                position, kind = i // 2 + 1, ("checkpoint", "marker")[i % 2]
                _require(isinstance(row, dict) and set(row) == {"position", "kind", "role", "sha256"})
                _require(type(row["position"]) is int and row["position"] == position and
                         row["kind"] == kind and row["role"] in ("primary", "replica", "donor"))
                fragment = FlowStore(self.path / f"{position}.{kind}")._private_bytes()
                _require(sha256(fragment).hexdigest() == row["sha256"])
            return dict(status="verified", fragments=rows)
        except (OSError, ValueError, RecursionError):
            return dict(status="unknown", reason="unverified_provenance")

    def retirement_fragment_history(self, org, *, approved_digest, receipt_digest,
                                    previous_digest, provenance_digest,
                                    allowed_orgs=None, allowed_refs=None):
        """Recheck both independently pinned audits against one receipt and the published bytes."""
        current = self.retirement_fragment_provenance(
            org, approved_digest=approved_digest, receipt_digest=receipt_digest,
            provenance_digest=provenance_digest, allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if current["status"] != "verified":
            return current
        after = current["fragments"]
        prior = self._fragment_record("previous-fragments", len(after) // 2, approved_digest,
                                      receipt_digest, previous_digest)
        if prior["status"] != "verified":
            return prior
        before = prior["fragments"]
        if (not any(row["role"] == "donor" for row in before) or
                after != self._replace_donor_roles(before)):
            return dict(status="unknown", reason="unverified_replacement")
        return dict(status="verified", before=before, after=after)

    @staticmethod
    def _replace_donor_roles(rows):
        return [dict(row, role="replica") if row["role"] == "donor" else row for row in rows]

    def replace_retirement_fragments(self, org, replica, destination, *, approved_digest,
                                     receipt_digest, provenance_digest, replica_digest,
                                     allowed_orgs=None, allowed_refs=None):
        """Replace all withdrawn donor fragments, retaining the original receipt and audit.

        A single writer supplies a separately approved replica of the same inventory,
        and retains both audit pins. Different files do not prove separate administration.
        Unneeded replica fragments are neither read nor required.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        pins = dict(approved_digest=approved_digest, receipt_digest=receipt_digest, **grants)
        prior = self.retirement_fragment_provenance(org, provenance_digest=provenance_digest, **pins)
        if prior["status"] != "verified":
            return prior
        before = prior["fragments"]
        if not any(row["role"] == "donor" for row in before):
            return dict(status="unchanged", reason="no_donor_fragments")
        if replica_digest != approved_digest:
            return dict(status="conflict", reason="different_approval")
        try:
            supply, target = Path(replica), Path(destination)
            roots = (self.path.resolve(), supply.resolve())
            if any(root in target.resolve().parents for root in roots):
                return dict(status="unavailable", reason="inside_source")
            if os.path.lexists(target):
                return dict(status="unavailable", reason="occupied")
            if (not stat.S_ISDIR(supply.lstat().st_mode) or roots[0] == roots[1]
                    or roots[0] in roots[1].parents or roots[1] in roots[0].parents):
                return dict(status="unknown", reason="invalid_replica")
            manifest = FlowStore(supply / "manifest")._private_bytes()
            if sha256(manifest).hexdigest() != replica_digest:
                return dict(status="conflict", reason="different_approval")
        except FileNotFoundError:
            return dict(status="partial", reason="missing_replica")
        except (OSError, ValueError, RuntimeError, TypeError):
            return dict(status="unknown", reason="invalid_replica")

        after = self._replace_donor_roles(before)
        doc = dict(schema="jjamtong.retirement-fragments.v1", approvedDigest=approved_digest,
                   receiptDigest=receipt_digest, fragments=after)
        raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        new_digest = sha256(raw).hexdigest()
        try:
            with TemporaryDirectory(dir=target.parent) as folder:
                stage = Path(folder) / "bundle"
                stage.mkdir(mode=0o700)
                for row in before:
                    name = f"{row['position']}.{row['kind']}"
                    if row["role"] == "donor":
                        try:
                            if (supply / name).samefile(self.path / name):
                                return dict(status="unknown", reason="invalid_replica")
                            fragment = FlowStore(supply / name)._private_bytes()
                            _require(sha256(fragment).hexdigest() == row["sha256"])
                        except FileNotFoundError:
                            return dict(status="partial", reason="missing_fragment")
                        except (OSError, ValueError):
                            return dict(status="unknown", reason="invalid_fragment")
                    else:
                        fragment = FlowStore(self.path / name)._private_bytes()
                    if not FlowStore(stage / name)._publish(fragment):
                        raise OSError("occupied stage")
                for name, data in (("manifest", manifest), ("fragments", raw),
                                   ("sources", FlowStore(self.path / "sources")._private_bytes()),
                                   ("previous-fragments", FlowStore(self.path / "fragments")._private_bytes())):
                    if not FlowStore(stage / name)._publish(data):
                        raise OSError("occupied metadata")
                verified = FlowStore(stage).retirement_fragment_history(
                    org, previous_digest=provenance_digest, provenance_digest=new_digest, **pins)
                if verified != dict(status="verified", before=before, after=after):
                    return dict(status="unknown", reason="unverified_replacement")
                stage.rename(target)
        except (OSError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="replaced", digest=approved_digest, receiptDigest=receipt_digest,
                    previousDigest=provenance_digest, provenanceDigest=new_digest)

    def resume_retirement_delta(self, org, trusted, delta, destination, *, base_digest,
                                current_digest, delta_digest, latest_digest,
                                allowed_orgs=None, allowed_refs=None):
        """Resume a compact bundle from a separately pinned prefix of the same inventory.

        Both bundles must use the same manifest version. A single writer retains
        independent pins for the original base, current copy, delta and final list.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        check = self.audit_retirement_inventory(org, trusted, {}, **grants)
        if check["status"] != "partial":
            return check
        try:
            source = Path(delta)
            if source.resolve() in Path(destination).resolve().parents:
                return dict(status="unavailable", reason="inside_source")
            (source / "manifest").stat()
        except FileNotFoundError:
            return dict(status="partial", reason="missing_delta")
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unavailable", reason="invalid_path")
        raw, current, error = FlowStore(self.path / "manifest")._read_retirement_manifest(
            org, current_digest, **grants)
        if error:
            return error
        _, group, error = FlowStore(source / "manifest")._read_retirement_manifest(
            org, delta_digest, **grants)
        if error:
            return error
        for bundle, pin, reason in ((self, current_digest, "damaged_current"),
                                    (FlowStore(source), delta_digest, "damaged_delta")):
            result = bundle.check_retirement_backup(org, latest_digest=pin, **grants)
            if result["status"] != "complete":
                return dict(status="partial", reason=reason) if result["status"] == "partial" else result
        encode = _indexed_retirements if json.loads(raw)["schema"] == _RETIREMENTS_V2 else _retirement_bytes
        base = len(trusted) - len(group)
        offset = len(current)
        if (base < 1 or sha256(encode(org, trusted)).hexdigest() != latest_digest
                or sha256(encode(org, trusted[:base])).hexdigest() != base_digest
                or sha256(encode(org, trusted[base:])).hexdigest() != delta_digest):
            return dict(status="unknown", reason="digest_mismatch")
        if offset > len(trusted) or sha256(encode(org, trusted[:offset])).hexdigest() != current_digest:
            return dict(status="conflict", reason="diverged")
        if offset < base:
            return dict(status="partial", reason="missing_prefix")
        if offset == len(trusted):
            return dict(status="current", digest=latest_digest, applied=0)
        pairs = self._backup_pairs(source, group)
        remaining = trusted[offset:]
        needed = {e["marker_digest"]: pairs[e["marker_digest"]] for e in remaining}
        result = self.refresh_retirement_backup(
            org, remaining, needed, destination, latest_digest=current_digest, **grants)
        if result["status"] == "backed_up":
            result.update(applied=len(remaining), skipped=offset - base)
        return result

    def _publish_retirement_chain(self, org, trusted, chain, destination, base_digest, latest_digest,
                                  allowed_orgs, allowed_refs, *, compact):
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        # Check grants for the entire trusted sequence even when a file is absent.
        check = self.audit_retirement_inventory(org, trusted, {}, **grants)
        if check["status"] != "partial":
            return check
        raw, base, error = FlowStore(self.path / "manifest")._read_retirement_manifest(
            org, base_digest, **grants)
        if error:
            return error
        check = self.check_retirement_backup(org, latest_digest=base_digest, **grants)
        if check["status"] != "complete":
            return dict(status="unknown", reason="invalid_base") if check["status"] == "partial" else check
        encode = _indexed_retirements if json.loads(raw)["schema"] == _RETIREMENTS_V2 else _retirement_bytes
        mismatch = dict(status="unknown", reason="digest_mismatch")
        offset = len(base)
        if (not isinstance(chain, (list, tuple)) or not 1 <= len(chain) <= len(trusted) - offset
                or sha256(encode(org, trusted[:offset])).hexdigest() != base_digest):
            return mismatch
        steps = []
        for step in chain:
            if not isinstance(step, (tuple, list)) or len(step) != 4:
                return dict(status="unknown")
            path, count, digest, successor = step
            if (type(count) is not int or not 1 <= count <= len(trusted) - offset
                    or sha256(encode(org, trusted[offset:offset + count])).hexdigest() != digest
                    or sha256(encode(org, trusted[:offset + count])).hexdigest() != successor):
                return mismatch
            offset += count
            steps.append((path, digest, successor))
        if offset != len(trusted) or steps[-1][2] != latest_digest:
            return mismatch

        states = []
        blocked = False
        for path, digest, _ in steps:
            try:
                bundle = FlowStore(path)
                (bundle.path / "manifest").stat()
            except FileNotFoundError:
                state = "missing"
            except (TypeError, OSError, ValueError):
                return dict(status="unavailable", reason="invalid_path")
            else:
                result = bundle.check_retirement_backup(org, latest_digest=digest, **grants)
                if result["status"] == "restricted":
                    return result
                if result["status"] == "complete":
                    state = "deferred" if blocked else "verified"
                else:
                    state = "damaged" if (result["status"] == "partial"
                                          or result.get("reason") == "digest_mismatch") else "unknown"
            states.append(state)
            blocked = blocked or state != "verified"
        if blocked:
            return dict(status="partial", steps=states)
        if compact:
            try:
                target = Path(destination)
                parents = target.resolve().parents
                if self.path.resolve() in parents or any(Path(p).resolve() in parents for p, _, _ in steps):
                    return dict(status="unavailable", reason="inside_source")
                pairs = {}
                offset = len(base)
                for path, count, _, _ in chain:
                    pairs.update(self._backup_pairs(Path(path), trusted[offset:offset + count]))
                    offset += count
                with TemporaryDirectory(dir=target.parent) as folder:
                    index = FlowStore(Path(folder) / "index")
                    saved = index.save_retirement_manifest(
                        org, trusted[len(base):], indexed=encode is _indexed_retirements, **grants)
                    if saved["status"] != "saved":
                        return saved
                    return index.backup_retirement_manifest(
                        org, pairs, target, latest_digest=saved["digest"], **grants)
            except (OSError, TypeError, ValueError, RuntimeError):
                return dict(status="unavailable", reason="write_error")
        return self.apply_retirement_delta_chain(
            org, steps, destination, base_digest=base_digest, latest_digest=latest_digest, **grants)

    def salvage_retirement_backup(self, org, replica, destination, *, latest_digest=None,
                                  allowed_orgs=None, allowed_refs=None):
        """Combine intact files from two bundles with independently pinned manifests.

        Both manifests must survive. Use a single writer and a new destination
        outside both sources. Publication rechecks every reconstructed pair.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        manifest = FlowStore(self.path / "manifest")
        _, entries, error = manifest._read_retirement_manifest(org, latest_digest, **grants)
        if error:
            return error
        check = self.audit_retirement_inventory(org, entries, {}, **grants)
        if check["status"] != "partial":
            return check
        try:
            roots = (self.path, Path(replica))
            target = Path(destination)
            if any(root.resolve() in target.resolve().parents for root in roots):
                return dict(status="unavailable", reason="inside_source")
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unknown")
        _, _, error = FlowStore(roots[1] / "manifest")._read_retirement_manifest(
            org, latest_digest, **grants)
        if error:
            return error
        return manifest._combine_backup_pairs(org, roots, target, entries, latest_digest, grants)

    def reindex_retirement_backup(self, org, left, right, destination, *, latest_digest=None,
                                   allowed_orgs=None, allowed_refs=None, donor=None,
                                   include_fragments=False):
        """Recover two unindexed directories using this separately retained manifest.

        The single writer supplies an independent latest digest. Never infer a
        generation from surviving files or override a surviving local manifest.
        """
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        _, entries, error = self._read_retirement_manifest(org, latest_digest, **grants)
        if error:
            return error
        check = self.audit_retirement_inventory(org, entries, {}, **grants)
        if check["status"] != "partial":
            return check
        try:
            roots = (Path(left), Path(right))
            target = Path(destination)
            for root in roots:
                if root.resolve() in target.resolve().parents:
                    return dict(status="unavailable", reason="inside_source")
                try:
                    (root / "manifest").lstat()
                except FileNotFoundError:
                    continue
                return dict(status="unknown", reason="manifest_present")
            if donor is not None:
                donor = Path(donor)
                if not stat.S_ISDIR(donor.lstat().st_mode):
                    return dict(status="unknown", reason="invalid_source")
                if any(donor.resolve() in p.resolve().parents for p in (*roots, target, self.path)) or any(
                        root.resolve() in donor.resolve().parents or root.samefile(donor) for root in roots):
                    return dict(status="unavailable", reason="inside_source")
                _, _, error = FlowStore(donor / "manifest")._read_retirement_manifest(
                    org, latest_digest, **grants)
                if error:
                    return error
                roots += (donor,)
        except (OSError, TypeError, ValueError, RuntimeError):
            return dict(status="unknown")
        return self._combine_backup_pairs(org, roots, target, entries, latest_digest, grants,
                                          include_fragments=include_fragments)

    def _combine_backup_pairs(self, org, roots, target, entries, latest_digest, grants, *,
                              include_fragments=False):
        # Ordered fallback reads a donor fragment only when both copies fail.
        copies = [self._backup_pairs(root, entries) for root in roots]
        restored = {}
        fragments = []
        for position, entry in enumerate(entries, 1):
            key = entry["marker_digest"]
            pair = []
            for index, pin in enumerate((entry["checkpoint_digest"], key)):
                for role, bundle in zip(("primary", "replica", "donor"), copies):
                    source = bundle[key][index]
                    try:
                        if sha256(FlowStore(source)._private_bytes()).hexdigest() == pin:
                            pair.append(source)
                            if include_fragments:
                                fragments.append(dict(position=position, kind=("checkpoint", "marker")[index],
                                                      role=role, sha256=pin))
                            break
                    except (OSError, ValueError):
                        continue
            if len(pair) == 2:
                restored[key] = pair
        result = self.backup_retirement_manifest(
            org, restored, target, latest_digest=latest_digest, **grants)
        if include_fragments and result["status"] == "backed_up":
            result["fragments"] = fragments
        return result

    def repair_retirement_manifest(self, org, restored, *, latest_digest=None,
                                   position=None, replica=None, allowed_orgs=None, allowed_refs=None):
        """List unresolved one-based positions or restore one marker in a single-writer directory.

        The caller pins the latest list independently and supplies checkpoint/marker
        pairs even for absent files. An unresolved position never permits replay.
        """
        _, entries, error = self._read_retirement_manifest(
            org, latest_digest, allowed_orgs, allowed_refs)
        if error:
            return error
        grants = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)

        def inspect():
            result = self.audit_retirement_inventory(org, entries, restored, **grants)
            if "batches" in result:
                result["positions"] = [i for i, status in enumerate(result["batches"], 1)
                                       if status != "retired"]
            return result

        current = inspect()
        if "positions" not in current or (position is None and replica is None):
            return current
        unknown = dict(status="unknown")
        if type(position) is not int or position not in current["positions"] or replica is None:
            return unknown
        entry = entries[position - 1]
        try:
            checkpoint, destination = restored[entry["marker_digest"]]
            target = FlowStore(destination)
            if sum(Path(path).resolve() == target.path.resolve()
                   for pair in restored.values() for path in pair) != 1:
                return dict(status="unavailable", reason="alias")
            guard = FlowStore(checkpoint).audit_anchor_retire(replica, **entry, **grants)
            if guard["status"] != "retired":
                return unknown
            raw = FlowStore(replica)._private_bytes()
            if sha256(raw).hexdigest() != entry["marker_digest"]:
                return unknown
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            return unknown
        try:
            if not target._publish(raw):
                return dict(status="unavailable", reason="occupied")
        except OSError:
            return dict(status="unavailable", reason="write_error")
        return inspect()

    def check_retirement_manifest(self, org, restored, *, digest=None, destination=None,
                                  allowed_orgs=None, allowed_refs=None):
        """Check all entries or recover a verified copy into a fresh destination.

        A recovered manifest still needs a fresh inventory check before use.
        No result permits replay. The pin must be independent of the candidate.
        """
        raw, entries, error = self._read_retirement_manifest(org, digest, allowed_orgs, allowed_refs)
        if error:
            return error
        result = self.audit_retirement_inventory(org, entries, restored,
                                                 allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if destination is None or result["status"] not in ("complete", "partial"):
            return result
        try:
            if not FlowStore(destination)._publish(raw):
                return dict(status="unavailable", reason="occupied")
        except (OSError, TypeError, ValueError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="recovered", digest=digest)

    def failover_retirement_manifest(self, org, candidates, restored, *, latest_digest=None,
                                     allowed_orgs=None, allowed_refs=None):
        """Publish a complete pinned backup to this fresh path under a single writer.

        The caller supplies approved paths and the latest committed pin separately.
        Repeated matches denote identical content, not independent failure domains.
        Recheck the inventory with fresh grants on restart before resuming.
        """
        if (not isinstance(org, str) or not org.strip() or not isinstance(allowed_orgs, list)
                or org not in allowed_orgs or not _valid_audit_refs(allowed_refs)):
            return dict(status="restricted")
        if not isinstance(latest_digest, str) or not _HASH.fullmatch(latest_digest):
            return dict(status="unknown", reason="missing_latest")
        if not isinstance(candidates, (list, tuple)) or len(candidates) > 64:
            return dict(status="unknown", reason="invalid_candidates")
        matches = 0
        try:
            target = self.path.resolve()
            for candidate in candidates:
                source = FlowStore(candidate)
                if source.path.resolve() == target:
                    return dict(status="unavailable", reason="alias")
                raw, entries, error = source._read_retirement_manifest(
                    org, latest_digest, allowed_orgs, allowed_refs)
                if error:
                    if error["status"] == "unknown":
                        continue
                    return error
                if not matches:
                    check = self.audit_retirement_inventory(
                        org, entries, restored, allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
                    if check["status"] != "complete":
                        return check
                    verified = raw
                matches += 1
        except (OSError, RuntimeError, TypeError, ValueError):
            return dict(status="unavailable", reason="invalid_path")
        if not matches:
            return dict(status="unknown", reason="no_verified_copy")
        try:
            if not self._publish(verified):
                return dict(status="unavailable", reason="occupied")
        except OSError:
            return dict(status="unavailable", reason="write_error")
        return dict(status="recovered", digest=latest_digest, duplicateMatches=matches - 1)

    def restore_audit_retirement(self, primary, replica, destination, org, partition_digest,
                                 batch, *, checkpoint_digest=None, marker_digest=None,
                                 allowed_orgs=None, allowed_refs=None):
        """Restore a pinned retirement marker for this backup into a new file.

        Both pins come from the caller, independently of the candidate files.
        Only the retirement guard on the restored file decides replay status.
        """
        guard = dict(org=org, partition_digest=partition_digest, batch=batch,
                     checkpoint_digest=checkpoint_digest, marker_digest=marker_digest,
                     allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if not isinstance(marker_digest, str) or not _HASH.fullmatch(marker_digest):
            return dict(status="unknown")
        target = FlowStore(destination)
        for source, path in (("primary", primary), ("replica", replica)):
            decision = self.audit_anchor_retire(path, **guard)
            if decision["status"] == "restricted":
                return decision
            if decision["status"] != "retired":
                continue
            try:
                raw = FlowStore(path)._private_bytes()
                if sha256(raw).hexdigest() != marker_digest:
                    continue
            except (OSError, ValueError):
                continue
            try:
                if target.path.resolve() in (Path(primary).resolve(), Path(replica).resolve()):
                    return dict(status="unavailable", reason="alias")
                if not target._publish(raw):
                    return dict(status="unavailable", reason="occupied")
            except (OSError, ValueError, RuntimeError):
                return dict(status="unavailable", reason="write_error")
            return dict(status="recovered", source=source, digest=marker_digest)
        return dict(status="unknown")

    def audit_org_activation(self, markers, candidates, org, partition_digest, batch, *,
                             sequence, digest, allowed_orgs=None, allowed_refs=None,
                             append_marker=None, destination=None):
        """Resume a pinned history or append one cutover to a fresh history file.

        The caller independently tracks the latest sequence and history digest
        per partition. Only an explicit (0, None) starts a new history. Keep all
        referenced markers and checkpoints available for replay (up to 64).
        A pinned anchor restarts numbering without needing pre-anchor files.
        """
        if (not isinstance(allowed_orgs, list) or org not in allowed_orgs
                or not _valid_audit_refs(allowed_refs)):
            return dict(status="restricted")
        try:
            pending = set(_outbox_selection(batch)["missing"])
            if not pending.issubset(allowed_refs):
                return dict(status="restricted")
            _require(type(sequence) is int and 0 <= sequence <= 64)
            _require((append_marker is None) == (destination is None))
            _require(isinstance(markers, dict))
            pins = []
            history = dict(schema="jjamtong.audit-org-activation.v1", organization=org,
                           partitionSha256=partition_digest, entries=[])
            if sequence or digest is not None:
                raw = self._private_bytes()
                _require(sha256(raw).hexdigest() == digest)
                doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
                _require(isinstance(doc, dict) and isinstance(doc.get("entries"), list))
                _require(len(doc["entries"]) == sequence)
                if doc.get("schema") == "jjamtong.audit-org-anchor.v1":
                    history, result = self._anchor_history(
                        org, partition_digest, batch, doc["previousSequence"], doc["previousSha256"],
                        doc["pending"])
                    pending = set(history["pending"])
                    if not sequence:
                        _require(raw == json.dumps(history, sort_keys=True, separators=(",", ":")).encode())
                else:
                    _require(sequence > 0)
                pins = [entry["markerSha256"] for entry in doc["entries"]]
            else:
                _require(digest is None and destination is not None)
            if destination is not None:
                _require(sequence < 64 and append_marker not in pins)
                pins.append(append_marker)
            previous = None
            for number, pin in enumerate(pins, 1):
                _require(isinstance(pin, str) and _HASH.fullmatch(pin) and pin in markers)
                result = FlowStore(markers[pin]).audit_org_cutover(
                    candidates, org, partition_digest, batch, marker_digest=pin,
                    allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
                if result["status"] not in ("ready", "matched"):
                    return result
                remaining = {row["auditRef"] for row in result["records"]}
                _require(remaining <= pending and pin not in pins[:number-1])
                pending = remaining
                history["entries"].append(dict(sequence=number, markerSha256=pin,
                                               previousMarkerSha256=previous))
                previous = pin
                if number == sequence or number == len(pins):
                    expected = json.dumps(history, sort_keys=True, separators=(",", ":")).encode()
                    if number == sequence:
                        _require(raw == expected)
            if destination is None:
                return result
            target = FlowStore(destination)
        except (ValueError, TypeError, KeyError, OSError, RecursionError):
            return dict(status="unknown")
        try:
            if not target._publish(expected) and target._private_bytes() != expected:
                return dict(status="unavailable", reason="occupied")
        except (ValueError, OSError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", sequence=len(pins), digest=sha256(expected).hexdigest())

    def convert_audit_org_checkpoint(self, destination, org, partition_digest, batch, *,
                                     checkpoint_digest, source_version, target_version,
                                     allowed_orgs=None, allowed_refs=None):
        """Re-encode a pinned snapshot in a fresh file. Keep the latest pin externally."""
        scope = dict(org=org, partition_digest=partition_digest, batch=batch,
                     allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if checkpoint_digest is None or source_version == target_version:
            return dict(status="unknown")
        pending = self.audit_org_checkpoint(**scope, checkpoint_digest=checkpoint_digest,
                                            version=source_version)
        if pending["status"] not in ("ready", "matched"):
            return pending
        target = FlowStore(destination)
        if os.path.lexists(target.path):
            return dict(status="unavailable", reason="occupied")
        remaining = {row["auditRef"] for row in pending["records"]}
        received = [row for row in batch["records"] if row["auditRef"] not in remaining]
        return target.audit_org_checkpoint(**scope, received=received, version=target_version)

    def advance_audit_org_checkpoint(self, destination, org, partition_digest, batch, *,
                                     checkpoint_digest, receipts, allowed_orgs=None, allowed_refs=None,
                                     version=1):
        """Merge scoped receipt copies into a separate immutable checkpoint.

        The caller authenticates each receipt and supplies the current trusted
        checkpoint pin. Repeating an identical receipt has no further effect.
        """
        scope = dict(org=org, partition_digest=partition_digest, batch=batch,
                     allowed_orgs=allowed_orgs, allowed_refs=allowed_refs, version=version)
        pending = self.audit_org_checkpoint(**scope, checkpoint_digest=checkpoint_digest)
        if pending["status"] not in ("ready", "matched"):
            return pending
        try:
            target = Path(destination)
            _require(target.resolve() != self.path.resolve())
            if target.exists():
                _require(not target.samefile(self.path))
            _require(isinstance(receipts, list) and 0 < len(receipts) <= 512)
            originals = {row["auditRef"]: row for row in batch["records"]}
            remaining = {row["auditRef"] for row in pending["records"]}
            for receipt in receipts:
                _require(isinstance(receipt, dict)
                         and set(receipt) == {"organization", "partitionSha256", "record"}
                         and receipt["organization"] == org
                         and receipt["partitionSha256"] == partition_digest)
                row = receipt["record"]
                _require(isinstance(row, dict) and type(row.get("atUnix")) is int)
                ref = row.get("auditRef")
                _require(isinstance(ref, str) and originals.get(ref) == row)
                remaining.discard(ref)
        except (TypeError, ValueError, OSError, RuntimeError):
            return dict(status="unknown")
        received = [row for ref, row in originals.items() if ref not in remaining]
        return FlowStore(target).audit_org_checkpoint(**scope, received=received)

    def reconcile_audit_org_checkpoints(self, peer_path, destination, org, partition_digest, batch, *,
                                        checkpoint_digest, peer_digest, allowed_orgs=None, allowed_refs=None):
        """Join two independently pinned receipt snapshots from the same recovery batch.

        Only records pending on both branches still need redelivery. The caller
        authenticates both pins and supplies current permissions after restart.
        """
        scope = dict(org=org, partition_digest=partition_digest, batch=batch,
                     allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        try:
            peer, target = FlowStore(peer_path), FlowStore(destination)
            pending = []
            for source, pin in ((self, checkpoint_digest), (peer, peer_digest)):
                _require(isinstance(pin, str) and _HASH.fullmatch(pin))
                result = source.audit_org_checkpoint(**scope, checkpoint_digest=pin)
                if result["status"] not in ("ready", "matched"):
                    return result
                pending.append({row["auditRef"] for row in result["records"]})
                _require(target.path.resolve() != source.path.resolve())
                if target.path.exists():
                    _require(not target.path.samefile(source.path))
        except (TypeError, ValueError, OSError, RuntimeError):
            return dict(status="unknown")
        remaining = pending[0] & pending[1]
        received = [row for row in batch["records"] if row["auditRef"] not in remaining]
        return target.audit_org_checkpoint(**scope, received=received)

    def migrate_audit_org_checkpoint(self, destination, org, partition_digest, batch, *,
                                     checkpoint_digest, next_partition_digest, next_batch,
                                     trusted_link, allowed_orgs=None, allowed_refs=None):
        """Carry verified receipts across a caller-authenticated partition transition.

        The caller supplies the latest checkpoint pin and an independent link binding
        both partition pins and the successor batch to one organization. A received
        row may retire, but an outstanding row must remain in the successor.
        """
        access = dict(allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        pending = self.audit_org_checkpoint(org, partition_digest, batch,
                                            checkpoint_digest=checkpoint_digest, **access)
        if pending["status"] not in ("ready", "matched"):
            return pending
        try:
            refs = _outbox_selection(next_batch)["missing"]
            if not set(refs).issubset(allowed_refs):
                return dict(status="restricted")
            _require(next_partition_digest != partition_digest)
            _require(trusted_link == dict(organization=org, previous=partition_digest,
                                          successor=next_partition_digest,
                                          batchSha256=sha256(_audit_batch_bytes(next_batch)).hexdigest()))
            target = FlowStore(destination)
            _require(target.path.resolve() != self.path.resolve())
            if target.path.exists():
                _require(not target.path.samefile(self.path))
            originals = {row["auditRef"]: row for row in batch["records"]}
            remaining = {row["auditRef"] for row in pending["records"]}
            _require(remaining.issubset(refs))
            received = []
            for row in next_batch["records"]:
                ref = row["auditRef"]
                if ref in originals:
                    _require(originals[ref] == row)
                    if ref not in remaining:
                        received.append(row)
        except (TypeError, ValueError, OSError, RuntimeError):
            return dict(status="unknown")
        return target.audit_org_checkpoint(org, next_partition_digest, next_batch,
                                           received=received, **access)

    def backup_audit_org_checkpoint(self, destination, org, partition_digest, batch, *,
                                    checkpoint_digest, allowed_orgs=None, allowed_refs=None):
        """Publish a fresh independent copy of the caller's latest pinned progress.

        The caller keeps the pin separately. A second file need not be on a
        separate disk and does not establish delivery to a receiver.
        """
        scope = dict(org=org, partition_digest=partition_digest, batch=batch,
                     allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        if not isinstance(checkpoint_digest, str) or not _HASH.fullmatch(checkpoint_digest):
            return dict(status="unknown", reason="missing_pin")
        pending = self.audit_org_checkpoint(**scope, checkpoint_digest=checkpoint_digest)
        if pending["status"] == "restricted":
            return pending
        try:
            raw = self._private_bytes()
            snapshot = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
            _require(isinstance(snapshot, dict) and snapshot.get("schema") == "jjamtong.audit-org-checkpoint.v1")
        except FileNotFoundError:
            return dict(status="unavailable", reason="missing")
        except OSError:
            return dict(status="unavailable", reason="read_error")
        except (ValueError, RecursionError):
            return dict(status="unknown", reason="corrupt")
        if sha256(raw).hexdigest() != checkpoint_digest:
            return dict(status="unknown", reason="digest_mismatch")
        if pending["status"] not in ("ready", "matched"):
            return dict(status="unknown", reason="scope_mismatch")
        try:
            target = FlowStore(destination)
            if target.path.resolve() == self.path.resolve() or self.path.lstat().st_nlink != 1:
                return dict(status="unavailable", reason="alias")
            if not target._publish(raw):
                return dict(status="unavailable", reason="occupied")
        except (ValueError, TypeError, RuntimeError, OSError):
            return dict(status="unavailable", reason="write_error")
        return dict(status="saved", digest=checkpoint_digest, received=len(snapshot["received"]),
                    remaining=len(pending["records"]))

    def failover_audit_org_checkpoint(self, first, second, org, partition_digest, batch, *,
                                      checkpoint_digest, allowed_orgs=None, allowed_refs=None):
        """Recover into this fresh path from the first copy matching the independent latest pin.

        The one-based copy number reflects caller order. Never infer freshness from
        file times or receipt counts. Permission and I/O failures stop selection.
        """
        if (not isinstance(org, str) or not org.strip() or len(org) > 128
                or not isinstance(allowed_orgs, list) or org not in allowed_orgs
                or not _valid_audit_refs(allowed_refs)):
            return dict(status="restricted")
        if not isinstance(checkpoint_digest, str) or not _HASH.fullmatch(checkpoint_digest):
            return dict(status="unknown", reason="missing_pin")
        try:
            if not set(_outbox_selection(batch)["missing"]).issubset(allowed_refs):
                return dict(status="restricted")
            copies = (Path(first), Path(second))
            if len({p.resolve() for p in (*copies, self.path)}) != 3:
                return dict(status="unavailable", reason="alias")
            skipped = []
            for index, path in enumerate(copies, 1):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    skipped.append("missing")
                    continue
                if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                    return dict(status="restricted")
                if info.st_nlink != 1:
                    return dict(status="unavailable", reason="alias")
                result = FlowStore(path).backup_audit_org_checkpoint(
                    self.path, org, partition_digest, batch, checkpoint_digest=checkpoint_digest,
                    allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
                if result["status"] == "saved":
                    return dict(result, copyNumber=index, skipped=skipped)
                if result.get("reason") not in ("missing", "corrupt", "digest_mismatch"):
                    return result
                skipped.append(result["reason"])
            return dict(status="unavailable", reason="no_current_copy", skipped=skipped)
        except PermissionError:
            return dict(status="restricted")
        except (TypeError, ValueError, RuntimeError, OSError):
            return dict(status="unknown")

    def restore_audit_org_checkpoint(self, replica_path, destination, org, partition_digest, batch, *,
                                     checkpoint_digest, allowed_orgs=None, allowed_refs=None):
        """Recover a lost or damaged receipt snapshot without replacing either copy.

        The caller independently retains the latest pin, verified batch and
        partition for this organization. No receiver is contacted.
        """
        scope = dict(org=org, partition_digest=partition_digest, batch=batch,
                     allowed_orgs=allowed_orgs, allowed_refs=allowed_refs)
        try:
            _require(isinstance(checkpoint_digest, str) and _HASH.fullmatch(checkpoint_digest))
            replica, target = FlowStore(replica_path), FlowStore(destination)
            pending = replica.audit_org_checkpoint(**scope, checkpoint_digest=checkpoint_digest)
            if pending["status"] not in ("ready", "matched"):
                return pending
            paths = (self.path, replica.path, target.path)
            _require(len({path.resolve() for path in paths}) == len(paths))
            _require(replica.path.lstat().st_nlink == 1)
            try:
                original = self.path.lstat()
            except FileNotFoundError:
                original = None
            if original is not None:
                _require(stat.S_ISREG(original.st_mode))
                if self.audit_org_checkpoint(**scope, checkpoint_digest=checkpoint_digest)["status"] in (
                        "ready", "matched"):
                    return dict(status="unavailable", reason="original_available")
            if target.path.exists():
                _require(target.path.lstat().st_nlink == 1)
                if original is not None:
                    _require(not target.path.samefile(self.path))
        except (TypeError, ValueError, OSError, RuntimeError):
            return dict(status="unknown")
        remaining = {row["auditRef"] for row in pending["records"]}
        received = [row for row in batch["records"] if row["auditRef"] not in remaining]
        return target.audit_org_checkpoint(**scope, received=received)

    def resume_audit_generation(self, digest, primary_path, replica_path, audits, received, *,
                                previous_manifest, previous_digest, previous_primary,
                                previous_replica, rotation_receipts, allowed_refs=None):
        """Read the latest pair first. Only absent files justify generation fallback.

        The caller retains independent manifest pins, receipts at rotation and a
        complete current receipt snapshot. Replay rotation to prove lineage before
        offering older records. This neither repairs files nor confirms delivery.
        """
        if not _valid_audit_refs(allowed_refs):
            return dict(status="restricted")
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            return dict(status="unknown", reason="invalid_manifest")
        current = self.resume_audit_pair(digest, primary_path, replica_path, audits, received,
                                         allowed_refs=allowed_refs)
        if current["status"] in ("ready", "matched"):
            return dict(current, generation="latest")
        reason = current.get("reason")
        if reason not in ("invalid_manifest", "no_verified_copy"):
            return current
        try:
            copies = (Path(primary_path), Path(replica_path))
            missing = (self.path,) if reason == "invalid_manifest" else copies
            for path in missing:
                try:
                    path.lstat()
                    return current
                except FileNotFoundError:
                    pass
            paths = (self.path, *copies, Path(previous_manifest), Path(previous_primary),
                     Path(previous_replica))
            if len({path.resolve() for path in paths}) != len(paths):
                return dict(status="unavailable", reason="alias")
        except (OSError, RuntimeError, TypeError, ValueError):
            return dict(status="unavailable", reason="invalid_path")

        previous = FlowStore(previous_manifest)
        def reopen(receipts):
            return previous.resume_audit_pair(previous_digest, previous_primary, previous_replica,
                                              audits, receipts, allowed_refs=allowed_refs)

        rotated = reopen(rotation_receipts)
        if rotated["status"] == "matched":
            return dict(status="unknown", reason="no_rotation")
        if rotated["status"] != "ready":
            return rotated
        pin = sha256(_audit_batch_bytes(rotated["batch"])).hexdigest()
        if sha256(_audit_pair_bytes(pin)).hexdigest() != digest:
            return dict(status="unknown", reason="generation_mismatch")
        result = reopen(received)
        if result["status"] not in ("ready", "matched"):
            return result
        pending = {row["auditRef"] for row in rotated["batch"]["records"]}
        if any(row["auditRef"] not in pending for row in result["batch"]["records"]):
            return dict(status="unknown", reason="receipt_regression")
        return dict(result, generation="previous", latestFailure=reason, repaired=False)

    def checkpoint_audit_fallback(self, digest, primary_path, replica_path, audits, received, *,
                                  previous_manifest, previous_digest, previous_primary,
                                  previous_replica, rotation_receipts, next_primary,
                                  next_replica, next_manifest, allowed_refs=None):
        """Revalidate a lost generation and checkpoint only still outstanding audits.

        Preserve both generations, including absent slots. A healthy latest
        generation should instead be rotated directly by its caller.
        """
        current = self.resume_audit_generation(
            digest, primary_path, replica_path, audits, received,
            previous_manifest=previous_manifest, previous_digest=previous_digest,
            previous_primary=previous_primary, previous_replica=previous_replica,
            rotation_receipts=rotation_receipts, allowed_refs=allowed_refs)
        if current["status"] != "ready":
            return {k: current[k] for k in ("status", "reason") if k in current}
        if current["generation"] != "previous":
            return dict(status="unavailable", reason="latest_available")
        sources = (self.path, primary_path, replica_path, previous_manifest,
                   previous_primary, previous_replica)
        return self._checkpoint_audit_pair(current["batch"], sources, next_primary,
                                           next_replica, next_manifest, allowed_refs)

    def rotate_audit_pair(self, digest, primary_path, replica_path, audits, received, *,
                          next_primary, next_replica, next_manifest, allowed_refs=None):
        """Checkpoint outstanding attempts in caller-owned, separate generation files.

        Only the final manifest pin commits the handoff. Retain the old generation
        and retry an interrupted write with identical inputs or fresh filenames.
        """
        current = self.resume_audit_pair(digest, primary_path, replica_path, audits, received,
                                         allowed_refs=allowed_refs)
        if current["status"] != "ready":
            return {k: current[k] for k in ("status", "reason") if k in current}
        return self._checkpoint_audit_pair(current["batch"], (self.path, primary_path, replica_path),
                                           next_primary, next_replica, next_manifest, allowed_refs)

    @staticmethod
    def _checkpoint_audit_pair(batch, sources, next_primary, next_replica, next_manifest, allowed_refs):
        try:
            paths = [Path(p) for p in (*sources, next_primary, next_replica, next_manifest)]
            existing = [p.lstat() for p in paths if os.path.lexists(p)]
            if (len({p.resolve() for p in paths}) != len(paths)
                    or len({(s.st_dev, s.st_ino) for s in existing}) != len(existing)):
                return dict(status="unavailable", reason="alias")
        except (OSError, RuntimeError, TypeError, ValueError):
            return dict(status="unavailable", reason="invalid_path")

        pair = dict(status="protected")
        for key, path in (("digest", next_primary), ("replicaDigest", next_replica)):
            try:
                pair[key] = FlowStore(path).save_audit_outbox(batch, allowed_refs=allowed_refs)
            except OSError:
                return dict(status="unavailable", reason="write_error", stage="copy")
            except ValueError:
                return dict(status="unavailable", reason="publication_conflict", stage="copy")
        saved = FlowStore(next_manifest).save_audit_pair_manifest(
            next_primary, next_replica, pair, allowed_refs=allowed_refs)
        if saved["status"] != "saved":
            return dict(saved, stage="manifest")
        return dict(status="rotated", pair=pair, saved=saved)

    def save_history(self, path, refresh_sha256, analysis_sha256):
        """Pin the refresh and its parent using independently retained digests."""
        refresh = _decode(_read(path, _LIMIT), refresh_sha256, "improve", analysis_sha256)
        return self._write("improve", refresh_sha256, _history(refresh, analysis_sha256))

    def save_reused_history(self, path, refresh_sha256, analysis_sha256, *, prior_sample_sha256=None):
        """Accept only reuse verified against a sample pin retained outside the refresh."""
        refresh = _decode(_read(path, _LIMIT), refresh_sha256, "improve", analysis_sha256)
        history = _history(refresh, analysis_sha256)
        _require(refresh["status"] == "reused" and isinstance(prior_sample_sha256, str)
                 and history["sampleSha256"] == prior_sample_sha256)
        return self._write("improve", refresh_sha256, history)

    def load_history(self, store_sha256, refresh_sha256, analysis_sha256):
        evidence = self._load(store_sha256, refresh_sha256, "improve")
        _require(isinstance(evidence, dict) and "refresh" in evidence)
        _require(evidence == _history(evidence["refresh"], analysis_sha256))
        return evidence

    def load_canonical_history(self, store_sha256, refresh_sha256, analysis_sha256):
        """Require the original compact, sorted refresh digest from outside the store.

        Use load_history with a trusted store digest for other JSON encodings.
        """
        history = self.load_history(store_sha256, refresh_sha256, analysis_sha256)
        raw = _canonical("improve", analysis_sha256, history["refresh"])
        _require(sha256(raw).hexdigest() == refresh_sha256)
        return history

    def _write(self, stage, previous, evidence):
        raw = _canonical(stage, previous, evidence)
        _require(len(raw) <= _LIMIT)
        digest = sha256(raw).hexdigest()
        if os.path.lexists(self.path):
            self._load(digest, previous, stage)
            return digest
        if not self._publish(raw):
            self._load(digest, previous, stage)
        return digest

    def _publish(self, raw):
        # A hard link publishes a completed file without replacing another writer.
        # Abrupt exit may leave a private temp file. No power-loss guarantee.
        fd, pending = mkstemp(dir=self.path.parent, prefix=".flow-")
        try:
            try:
                if os.write(fd, raw) != len(raw):
                    raise OSError("Incomplete flow write")
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.link(pending, self.path)
            except FileExistsError:
                return False
        finally:
            os.unlink(pending)
        return True

    def create_replica(self, replica_path, store_sha256, collection_sha256):
        """Copy the verified bytes to another caller-approved private location.

        Existing independent copies are reusable. Never replace a different
        version or count a second name for the primary as a backup.
        """
        for pin in (store_sha256, collection_sha256):
            _require(isinstance(pin, str) and _HASH.fullmatch(pin))
        replica = FlowStore(replica_path)
        _require(replica.path != self.path)
        info = self.path.lstat()
        _require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600)
        raw = _read(self.path, _LIMIT)
        _decode(raw, store_sha256, "store", collection_sha256)
        if not os.path.lexists(replica.path) and replica._publish(raw):
            return dict(status="created", storeSha256=store_sha256)
        if os.path.samestat(info, replica.path.lstat()):
            raise ValueError("Replica must be independent of the primary")
        _, failure = self._restore_copy(replica.path, store_sha256, collection_sha256)
        if failure:
            return dict(status="conflict", reason=failure)
        return dict(status="reused", storeSha256=store_sha256)

    def load(self, store_sha256, collection_sha256):
        """Reject unverified files, including a valid file from a different run."""
        return self._load(store_sha256, collection_sha256, "store")

    def load_with_replica(self, replica_path, store_sha256, collection_sha256):
        """Read two caller-approved locations in order, without repairing files.

        A malformed record matching the trusted digest cannot be repaired by
        looking for identical bytes elsewhere. Access failures also stop lookup.
        """
        for pin in (store_sha256, collection_sha256):
            _require(isinstance(pin, str) and _HASH.fullmatch(pin))
        replica = Path(replica_path)
        _require(replica != self.path)
        evidence, failure = self._restore_copy(self.path, store_sha256, collection_sha256)
        if evidence is not None:
            return dict(status="restored", source="primary", primaryFailure=None,
                        evidence=evidence)
        replica_failure = "not_attempted"
        if failure in ("missing", "digest_mismatch", "oversized"):
            evidence, replica_failure = self._restore_copy(replica, store_sha256, collection_sha256)
            if evidence is not None:
                return dict(status="restored", source="replica", primaryFailure=failure,
                            evidence=evidence)
        return dict(status="unavailable", source=None, primaryFailure=failure,
                    replicaFailure=replica_failure)

    def load_generation(self, store_sha256, collection_sha256, build_sha256, *,
                        previous_path, previous_store_sha256, previous_collection_sha256):
        """Read a caller-selected earlier generation only after a recoverable failure.

        The caller independently retains the build, generation order and both
        digest pairs. Never infer chronology from filenames or modification times.
        """
        for pin in (store_sha256, collection_sha256, build_sha256,
                    previous_store_sha256, previous_collection_sha256):
            _require(isinstance(pin, str) and _HASH.fullmatch(pin))
        current, failure = self._restore_copy(self.path, store_sha256, collection_sha256,
                                              audit=True, generation_build=build_sha256)
        if not failure:
            if current["buildSha256"] != build_sha256:
                return dict(status="unavailable", reason="different_build")
            return dict(status="current", storeSha256=store_sha256,
                        collectionSha256=collection_sha256, evidence=current)
        if failure not in ("corrupt", "unsupported_schema"):
            return dict(status="unavailable", reason=failure)
        if previous_store_sha256 == store_sha256 or previous_collection_sha256 == collection_sha256:
            return dict(status="unavailable", reason="same_generation")
        previous, error = self._restore_copy(
            Path(previous_path), previous_store_sha256, previous_collection_sha256,
            independent_of=self.path)
        if error:
            return dict(status="unavailable", reason=error, currentFailure=failure)
        if previous["buildSha256"] != build_sha256:
            return dict(status="unavailable", reason="different_build")
        if previous["status"] != "matched":
            return dict(status="unavailable", reason="incomplete_generation")
        return dict(status="rolled_back", currentFailure=failure,
                    storeSha256=previous_store_sha256, collectionSha256=previous_collection_sha256,
                    missingRequestRange="unknown", evidence=previous)

    def compare_recovery_gap(self, store_sha256, collection_sha256, build_sha256, *,
                             previous_path, previous_store_sha256, previous_collection_sha256):
        """Compare two caller-ordered snapshots, not the duration of an outage.

        Only trace counts and matching span bounds are available for comparison.
        An empty difference cannot establish that every request was captured.
        """
        for pin in (store_sha256, collection_sha256, build_sha256,
                    previous_store_sha256, previous_collection_sha256):
            _require(isinstance(pin, str) and _HASH.fullmatch(pin))

        def unavailable(reason):
            return dict(status="unavailable", reason=reason, missingRequestRange="unknown")

        if previous_store_sha256 == store_sha256 or previous_collection_sha256 == collection_sha256:
            return unavailable("same_generation")
        snapshots = []
        for path, store, collection, other in (
                (self.path, store_sha256, collection_sha256, None),
                (Path(previous_path), previous_store_sha256, previous_collection_sha256, self.path)):
            evidence, error = self._restore_copy(path, store, collection, independent_of=other)
            if error:
                return unavailable(error)
            if evidence["buildSha256"] != build_sha256:
                return unavailable("different_build")
            if evidence["status"] != "matched":
                return unavailable("incomplete_generation")
            snapshots.append({row["traceSha256"]: dict(
                spanCount=row["spanCount"], startUnixNano=str(_tick(row["startUnixNano"])),
                endUnixNano=str(_tick(row["endUnixNano"]))) for row in evidence["traces"]})

        current, previous = snapshots
        added = [dict(traceSha256=key, **current[key]) for key in sorted(current.keys() - previous)]
        changed = [dict(traceSha256=key, before=previous[key], after=current[key])
                   for key in sorted(current.keys() & previous) if previous[key] != current[key]]
        bounds = None
        if added:
            bounds = dict(startUnixNano=min((row["startUnixNano"] for row in added), key=int),
                          endUnixNano=max((row["endUnixNano"] for row in added), key=int))
        return dict(status="compared", buildSha256=build_sha256, storeSha256=store_sha256,
                    collectionSha256=collection_sha256, previousStoreSha256=previous_store_sha256,
                    previousCollectionSha256=previous_collection_sha256, recoveredOnly=added,
                    changed=changed, missingRequestRange=bounds)

    def release_recovery(self, store_sha256, collection_sha256, build_sha256, *,
                         current_revision=None, policy=None, requested_traces=_ALL_AUTHORIZED):
        """Select restored summaries using a fresh, separately supplied policy.

        The caller establishes the current revision and trusted snapshot pins.
        Deletion overrides a grant. Never derive either list from the backup.
        Omit requested_traces for all authorized rows. An explicit selection
        must contain 1 to 512 distinct trace digests, within the snapshot bound.
        Missing and unauthorized requests both contribute no rows.
        """
        restricted = dict(status="restricted")
        pins = dict(storeSha256=store_sha256, collectionSha256=collection_sha256,
                    buildSha256=build_sha256)
        if (not isinstance(current_revision, str) or not current_revision.strip()
                or not isinstance(policy, dict)
                or set(policy) != {*pins, "revision", "allowed", "deleted"}
                or policy["revision"] != current_revision
                or any(not isinstance(pin, str) or not _HASH.fullmatch(pin) or policy[k] != pin
                       for k, pin in pins.items())):
            return restricted
        allowed, deleted = policy["allowed"], policy["deleted"]
        for keys in (allowed, deleted):
            if not isinstance(keys, list) or not all(
                    isinstance(key, str) and _HASH.fullmatch(key) for key in keys):
                return restricted
        visible = set(allowed).difference(deleted)
        if requested_traces is not _ALL_AUTHORIZED:
            if (not isinstance(requested_traces, list) or not 1 <= len(requested_traces) <= 512
                    or not all(isinstance(key, str) and _HASH.fullmatch(key) for key in requested_traces)
                    or len(set(requested_traces)) != len(requested_traces)):
                return restricted
            visible.intersection_update(requested_traces)
        evidence, error = self._restore_copy(self.path, store_sha256, collection_sha256)
        if error:
            return dict(status="unavailable", reason=error)
        if evidence["buildSha256"] != build_sha256:
            return dict(status="unavailable", reason="different_build")
        if evidence["status"] != "matched":
            return dict(status="unavailable", reason="incomplete_generation")
        return dict(status="released", traces=[row for row in evidence["traces"]
                                               if row["traceSha256"] in visible])

    def audit_recovery(self, store_sha256, collection_sha256, build_sha256, *,
                       audit_ref, at_unix, current_revision=None, policy=None):
        """Return one exportable decision for a fresh recovery read.

        The caller supplies an independent UUIDv4 per attempt and a Unix time
        in seconds. The revision fingerprint identifies the requested policy,
        even when that policy cannot be verified. A permitted empty read has
        the same decision as any other permitted read. No log is persisted.
        """
        _require(isinstance(audit_ref, str) and _AUDIT_REF.fullmatch(audit_ref))
        _require(type(at_unix) is int and 0 <= at_unix <= 253402300799)
        revision = None
        if isinstance(current_revision, str) and current_revision.strip():
            revision = sha256(current_revision.encode("utf-8")).hexdigest()
        result = self.release_recovery(store_sha256, collection_sha256, build_sha256,
                                       current_revision=current_revision, policy=policy)
        return dict(auditRef=audit_ref, atUnix=at_unix, revisionSha256=revision,
                    decision=result["status"])

    def audit_replica(self, replica_path, store_sha256, collection_sha256):
        """Rehearse recovery from each approved file without returning its contents.

        A distinct inode does not establish a separate storage failure domain.
        """
        for pin in (store_sha256, collection_sha256):
            _require(isinstance(pin, str) and _HASH.fullmatch(pin))
        replica = Path(replica_path)
        _, primary = self._restore_copy(self.path, store_sha256, collection_sha256, audit=True)
        if primary in ("restricted", "read_error", "invalid_record"):
            backup = "not_attempted"
        elif replica == self.path:
            backup = "alias"
        else:
            _, backup = self._restore_copy(
                replica, store_sha256, collection_sha256, audit=True,
                independent_of=None if primary == "missing" else self.path)

        if not primary and not backup:
            status, action = "ready", "none"
        elif not backup:
            status, action = "degraded", "restore_primary"
        elif not primary:
            status, action = "degraded", "prepare_replica"
        else:
            status, action = "unavailable", "check_inputs"
        if "restricted" in (primary, backup):
            action = "check_access"
        return dict(status=status, primary=primary or "verified",
                    replica=backup or "verified", action=action)

    def recover_primary(self, replica_path, destination_path, store_sha256, collection_sha256):
        """Recover a lost primary into a fresh file in a caller-owned directory."""
        for pin in (store_sha256, collection_sha256):
            _require(isinstance(pin, str) and _HASH.fullmatch(pin))
        _, failure = self._restore_copy(self.path, store_sha256, collection_sha256)
        if failure not in ("missing", "digest_mismatch", "oversized"):
            return dict(status="unavailable", reason=failure or "primary_verified")
        replica = Path(replica_path)
        destination = FlowStore(destination_path)
        try:
            paths = (self.path, replica, destination.path)
            if len({p.resolve() for p in paths}) != len(paths):
                return dict(status="unavailable", reason="alias")
            if os.path.lexists(destination.path):
                return dict(status="unavailable", reason="occupied")
        except (OSError, ValueError, RuntimeError):
            return dict(status="unavailable", reason="invalid_path")
        raw, failure = self._restore_copy(replica, store_sha256, collection_sha256,
                                          audit=True, as_bytes=True,
                                          independent_of=None if failure == "missing" else self.path)
        if failure:
            return dict(status="unavailable", reason=failure)
        try:
            if not destination._publish(raw):
                return dict(status="unavailable", reason="occupied")
        except OSError:
            return dict(status="unavailable", reason="write_error")
        return dict(status="recovered", storeSha256=store_sha256)

    @staticmethod
    def _restore_copy(path, store_sha256, collection_sha256, *, audit=False, independent_of=None,
                      as_bytes=False, generation_build=None):
        try:
            info = path.lstat()
            if independent_of is not None and os.path.samestat(info, independent_of.lstat()):
                return None, "alias"
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                return None, "restricted"
            if info.st_size > _LIMIT:
                return None, "oversized"
            raw = _read(path, _LIMIT)
            digest = sha256(raw).hexdigest()
            if digest != store_sha256:
                if audit:
                    # Classify untrusted bytes only. A valid shape cannot prove origin.
                    try:
                        record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
                        _require(isinstance(record, dict))
                        if generation_build is not None:
                            if record.get("schema") != _SCHEMA or record.get("stage") != "store":
                                return None, "digest_mismatch"
                            if record.get("previous") != collection_sha256:
                                return None, "different_collection"
                            data = record.get("evidence")
                            if isinstance(data, dict) and data.get("buildSha256") != generation_build:
                                return None, "different_build"
                        previous = record.get("previous")
                        _require(isinstance(previous, str) and _HASH.fullmatch(previous))
                        _decode(raw, digest, "store", previous)
                    except (ValueError, RecursionError):
                        return None, "corrupt"
                    if previous != collection_sha256:
                        return None, "different_collection"
                return None, "digest_mismatch"
            if generation_build is not None:
                # Only a pinned envelope with the same provenance and visible
                # build can establish an unsupported generation.
                try:
                    record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
                except RecursionError:
                    return None, "invalid_record"
                if (isinstance(record, dict) and record.get("stage") == "store"
                        and record.get("previous") == collection_sha256
                        and isinstance(record.get("schema"), str)
                        and re.fullmatch(r"jjamtong\.flow\.v(?:[2-9]|[1-9][0-9]+)", record["schema"])
                        and isinstance(record.get("evidence"), dict)):
                    if record["evidence"].get("buildSha256") != generation_build:
                        return None, "different_build"
                    return None, "unsupported_schema"
            evidence = _decode(raw, store_sha256, "store", collection_sha256)
            return (raw if as_bytes else evidence), None
        except FileNotFoundError:
            return None, "missing"
        except PermissionError:
            return None, "restricted"
        except OSError:
            return None, "read_error"
        except ValueError:
            return None, "invalid_record"

    def _private_bytes(self):
        info = self.path.lstat()
        _require(stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600)
        return _read(self.path, _LIMIT)

    def _load(self, store_sha256, previous, stage):
        _require(isinstance(previous, str) and _HASH.fullmatch(previous))
        return _decode(self._private_bytes(), store_sha256, stage, previous)
