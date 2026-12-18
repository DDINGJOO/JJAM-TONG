"""Contract tests for bounded trace detail used by service federation."""
import unittest

from jjamtong.platform.evidence.contracts import SnapshotRef
from .ingest import TraceIngest


class _Result:
    def __init__(self, value): self.value = value
    def fetchone(self): return self.value
    def fetchall(self): return self.value


class _Conn:
    def __init__(self, rows): self.rows, self.calls = rows, []
    def execute(self, sql, values):
        self.calls.append((sql, values))
        if "source_cursor" in sql: return _Result(None)
        if "observation" in sql: return _Result(self.rows)
        return _Result(None)
    def __enter__(self): return self
    def __exit__(self, *_): return False


class BoundedTraceQueryTest(unittest.TestCase):
    def test_limit_is_in_sql_and_links_are_not_parents(self):
        rows = [
            ("a" * 16, None, [{"traceId": "b" * 32, "spanId": "c" * 16}], "C", "one", 1, None, None, [], "x", None, None, None),
            ("d" * 16, "a" * 16, [], "C", "two", 1, None, None, [], "x", None, None, None),
            ("e" * 16, None, [], "C", "three", 1, None, None, [], "x", None, None, None),
        ]
        tool = TraceIngest.__new__(TraceIngest); connection = _Conn(rows)
        tool._validate = lambda *_: None
        tool._selected_index = lambda *_: object()
        tool._connect = lambda: connection
        result = tool.query_trace("tenant", "source", SnapshotRef("tenant", "run", "a" * 64), "b" * 32, max_spans=2)
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(["a" * 16, "d" * 16], [item["spanId"] for item in result["spans"]])
        self.assertIn("TRACE_SPAN_LIMIT", result["reasons"])
        self.assertEqual([{"relation": "observed-span-parent", "parentSpanId": "a" * 16, "childSpanId": "d" * 16, "parentState": "collected"}], result["observedParents"])
        self.assertEqual("observed-span-link", result["observedSpanLinks"][0]["relation"])
        query, values = next((call for call in connection.calls if "observation" in call[0]))
        self.assertIn("LIMIT %s", query); self.assertEqual(3, values[-1])

    def test_invalid_limit_rejects_before_query(self):
        tool = TraceIngest.__new__(TraceIngest); tool._validate = lambda *_: None
        with self.assertRaisesRegex(ValueError, "span limit"):
            tool.query_trace("tenant", "source", SnapshotRef("tenant", "run", "a" * 64), "b" * 32, max_spans=0)


if __name__ == "__main__": unittest.main()
