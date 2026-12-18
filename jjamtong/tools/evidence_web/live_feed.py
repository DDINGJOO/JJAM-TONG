"""Incremental, read-only tail of an explicitly configured logging-OTLP file."""
import json
import os
from pathlib import Path
from threading import Lock

from jjamtong.tools.method_evidence.evidence import build_identity, MAX_BYTES, read_otlp


class LiveFeed:
    """Publish a fresh immutable span collection for each completed batch."""

    def __init__(self, path, workspace):
        if not workspace.telemetry_config or not workspace.build_keys:
            raise ValueError("Live input requires a pinned configuration and build")
        self.path = Path(path)
        if self.path.is_symlink() or not self.path.is_file():
            raise ValueError("Expected an existing append-only log")
        stat = self.path.stat()
        self.file_id = stat.st_dev, stat.st_ino
        self.offset = 0
        self.lock = Lock()
        self.status = "WATCHING"
        self.revision = self.rejected = 0
        if workspace.collection is None:
            workspace.collection = dict(spans=[], collectionReasons=[])
        self.seen = {(s["traceId"], s["spanId"]): s for s in workspace.collection["spans"]}
        self.conflicts = set()
        self.archived = {k[0] for k in self.seen}

    def refresh(self, workspace):
        with self.lock:
            try:
                self._read(workspace)
            except OSError:
                self.status = "UNAVAILABLE"
            return dict(status=self.status, revision=self.revision, rejected=self.rejected)

    def _read(self, workspace):
        if self.status == "FILE_CHANGED":
            return
        stat = self.path.stat()
        if (self.path.is_symlink() or not self.path.is_file() or stat.st_size < self.offset
                or (stat.st_dev, stat.st_ino) != self.file_id):
            self.status = "FILE_CHANGED"
            return
        if stat.st_size > MAX_BYTES:
            self.status = "LIMIT"
            return
        if stat.st_size == self.offset:
            self.status = "WATCHING"
            return
        with self.path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != self.file_id:
                self.status = "FILE_CHANGED"
                return
            stream.seek(self.offset)
            chunk = stream.read(min(stat.st_size - self.offset, 512 * 1024))
        boundary = chunk.rfind(b"\n") + 1
        if not boundary:
            self.status = "LIMIT" if len(chunk) == 512 * 1024 else "INCOMPLETE_LINE"
            return
        added = []
        conflicts = set()
        for line in chunk[:boundary].splitlines():
            if b"{" not in line:
                continue
            try:
                message = json.loads(line[line.index(b"{"):])
                if not isinstance(message, dict) or not {"scopeSpans", "resource"} <= message.keys():
                    self.rejected += 1
                    continue
                batch = read_otlp(line)
                if batch["collectionReasons"] or not batch["spans"]:
                    self.rejected += 1
                    continue
            except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
                self.rejected += 1
                continue
            for span in batch["spans"]:
                resource = span["resource"]
                try:
                    identity = tuple(sorted(build_identity(resource).items()))
                except ValueError:
                    self.rejected += 1
                    continue
                key = span["traceId"], span["spanId"]
                if (identity not in workspace.build_keys.values()
                        or resource.get("configSha256") != workspace.telemetry_config
                        or span["traceId"] in self.conflicts
                        or any(v is not None and not isinstance(v, str) for v in (span["class"], span["method"]))
                        or any(v is not None and (type(v) not in (int, str) or not str(v).isascii()
                                                  or not str(v).isdigit() or len(str(v)) > 20)
                               for v in (span["startTimeUnixNano"], span["endTimeUnixNano"]))):
                    self.rejected += 1
                    continue
                if key in self.seen:
                    if self.seen[key] != span:
                        self.rejected += 1
                        if key[0] not in self.archived:
                            conflicts.add(key[0])
                    continue
                if span["traceId"] in self.archived:
                    self.rejected += 1
                    continue
                self.seen[key] = span
                added.append(span)
        self.offset += boundary
        self.status = "WATCHING" if self.offset == stat.st_size else "CATCHING_UP"
        if added or conflicts:
            spans = workspace.collection["spans"] + added
            if conflicts:
                self.conflicts.update(conflicts)
                spans = [s for s in spans if s["traceId"] not in conflicts]
            workspace.collection = dict(spans=spans, collectionReasons=workspace.collection["collectionReasons"])
            workspace.update_counts()
            self.revision += 1
