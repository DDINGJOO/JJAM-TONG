"""Offline conversion examples for #14, BDD-AGT-004. No provider calls."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import unittest


EXAMPLE = Path(__file__).resolve().parents[1] / "specs/examples/agent-evidence-v1.json"


def grouped():
    return {
        "observations": [
            {"id": "traces/41", "rev": "1", "grant": "a-reader",
             "times": {"valid": "2026-01-01T19:05:00+09:00", "seen": "2026-01-01T19:06:00+09:00"},
             "fact": {"relation": "executed", "deployment": "release-1", "method": "Catalog.list()",
                      "durationMs": 80, "build": "build-A", "sourceRef": "catalog@rev1"}},
            {"id": "traces/52", "rev": "1", "grant": "a-reader",
             "times": {"valid": "2026-01-01T19:15:00+09:00", "seen": "2026-01-01T19:16:00+09:00"},
             "fact": {"relation": "executed", "deployment": "release-2", "method": "Catalog.list()",
                      "durationMs": 220, "build": "build-B", "sourceRef": "catalog@rev2"}},
        ],
        "cmdb": [
            {"id": "assets/3", "rev": "8", "grant": "a-reader",
             "times": {"valid": "2026-01-01T19:15:00+09:00", "seen": None},
             "fact": {"relation": "hosts", "deployment": "release-2"}},
        ],
        "siem": [
            {"id": "events/7", "rev": "2", "grant": "a-reader",
             "times": {"valid": "2026-01-01T19:17:00+09:00", "seen": "2026-01-01T19:18:00+09:00"},
             "fact": {"relation": "coincides-with", "deployment": "release-2"}},
        ],
    }


def stream():
    return [
        {"origin": {"system": "siem", "ref": "events/7", "version": "2"},
         "at": 1767262620, "received": 1767262680, "policy": {"read": "scope-a"},
         "data": {"relation": "coincides-with", "deployment": "release-2"}},
        {"origin": {"system": "cmdb", "ref": "assets/3", "version": "8"},
         "at": 1767262500, "received": None, "policy": {"read": "scope-a"},
         "data": {"relation": "hosts", "deployment": "release-2"}},
        {"origin": {"system": "observations", "ref": "traces/52", "version": "1"},
         "at": 1767262500, "received": 1767262560, "policy": {"read": "scope-a"},
         "data": {"relation": "executed", "deployment": "release-2", "method": "Catalog.list()",
                  "durationMs": 220, "build": "build-B", "sourceRef": "catalog@rev2"}},
        {"origin": {"system": "observations", "ref": "traces/41", "version": "1"},
         "at": 1767261900, "received": 1767261960, "policy": {"read": "scope-a"},
         "data": {"relation": "executed", "deployment": "release-1", "method": "Catalog.list()",
                  "durationMs": 80, "build": "build-A", "sourceRef": "catalog@rev1"}},
    ]


def utc(value, clock):
    if clock == "offset":
        if not re.fullmatch(r"[0-9]{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-](?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError
        stamp = datetime.fromisoformat(value).astimezone(timezone.utc)
    elif clock == "seconds" and type(value) is int:
        stamp = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=value)
    else:
        raise ValueError
    return stamp.isoformat().replace("+00:00", "Z")


def record(source, ref, version, valid, seen, clock, fact, access):
    relation = {"observations": "executed", "cmdb": "hosts", "siem": "coincides-with"}[source]
    fields = {"deployment", "relation"}
    if source == "observations":
        fields.update({"method", "sourceRef", "build", "durationMs"})
        if type(fact["durationMs"]) is not int or fact["durationMs"] < 0:
            raise ValueError
    if not isinstance(fact, dict) or set(fact) != fields or fact["relation"] != relation:
        raise ValueError
    strings = [ref, version, *(fact[k] for k in fields - {"durationMs"})]
    if any(not isinstance(v, str) or not v.strip() for v in strings):
        raise ValueError
    return dict(source=source, originalRef=ref, version=version, access=access,
                validAt=utc(valid, clock), collectedAt=None if seen is None else utc(seen, clock),
                coverage="partial" if seen is None else "sample",
                freshness="unknown" if seen is None else "known", **fact)


def convert(payload):
    records = []
    try:
        if isinstance(payload, dict):
            for source, rows in payload.items():
                if not isinstance(rows, list):
                    raise ValueError
                for row in rows:
                    if not isinstance(row, dict) or row.get("grant") != "a-reader":
                        raise PermissionError
                    times = row["times"]
                    records.append(record(source, row["id"], row["rev"], times["valid"],
                                          times["seen"], "offset", row["fact"], "team-a:read"))
        elif isinstance(payload, list):
            for row in payload:
                if not isinstance(row, dict) or row.get("policy") != {"read": "scope-a"}:
                    raise PermissionError
                origin = row["origin"]
                records.append(record(origin["system"], origin["ref"], origin["version"],
                                      row["at"], row["received"], "seconds", row["data"], "team-a:read"))
        else:
            raise ValueError
    except PermissionError:
        return {"status": "authorization-restricted", "records": []}
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"status": "unsupported", "records": []}
    return {"status": "partial" if any(r["coverage"] == "partial" for r in records) else "sample",
            "records": records}


class ConversionTest(unittest.TestCase):
    def test_two_shapes_match_existing_evidence_in_any_order(self):
        expected = json.loads(EXAMPLE.read_text(encoding="utf-8"))["before"]["records"]
        groups = grouped()
        groups["observations"].reverse()
        for payload in (grouped(), dict(reversed(list(groups.items()))), stream(), stream()[::-1]):
            response = convert(payload)
            self.assertEqual(response["status"], "partial")
            self.assertCountEqual(response["records"], expected)

    def test_other_reference_and_cross_day_offset(self):
        row = grouped()["cmdb"][0]
        row.update(id="nodes/99", rev="17", times={"valid": "2026-01-02T00:01:00+02:00",
                                                  "seen": "2026-01-01T22:04:00+00:00"})
        self.assertEqual(convert({"cmdb": [row]}), {"status": "sample", "records": [{
            "source": "cmdb", "originalRef": "nodes/99", "version": "17", "relation": "hosts",
            "deployment": "release-2", "access": "team-a:read", "coverage": "sample",
            "freshness": "known", "validAt": "2026-01-01T22:01:00Z", "collectedAt": "2026-01-01T22:04:00Z",
        }]})

    def test_unmapped_grant_withholds_earlier_records(self):
        a, b = grouped(), stream()
        for payload, row, key in ((a, a["siem"][0], "grant"), (b, b[-1], "policy")):
            for value in (None, "public", {"read": "scope-b"}, {"read": "scope-a", "deny": True}):
                row[key] = value
                self.assertEqual(convert(payload), {"status": "authorization-restricted", "records": []})
            del row[key]
            self.assertEqual(convert(payload), {"status": "authorization-restricted", "records": []})

    def test_unsupported_conversion_never_returns_a_successful_prefix(self):
        a, b = grouped(), stream()
        for payload, target, key, value in (
            (a, a["siem"][0]["times"], "valid", "2026-01-01T10:17:00"),
            (a, a["siem"][0]["times"], "seen", "bad"),
            (a, a["siem"][0]["fact"], "relation", "caused"),
            (b, b[-1], "received", True), (b, b[-1], "at", 10**30),
            (b, b[-1]["origin"], "ref", ""), (b, b[-1]["origin"], "version", None),
            (b, b[-1]["origin"], "system", "unknown"), (b, b[-1]["data"], "access", "public"),
        ):
            with self.subTest(key=key, value=value):
                original = target.copy()
                target[key] = value
                self.assertEqual(convert(payload), {"status": "unsupported", "records": []})
                target.clear()
                target.update(original)
