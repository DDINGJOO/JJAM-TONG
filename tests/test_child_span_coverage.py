"""Exercise the public interval API with synthetic cases and optional recorded input."""

# A deliberately invalid call should still need its argument-type ignore.
# pyright: reportUnnecessaryTypeIgnoreComment=true

import json
import os
import unittest
from collections import UserList
from pathlib import Path
from typing import Any, Generic, Iterator, Literal, Optional, Sequence, TypeVar, Union, cast
from unittest.mock import MagicMock

from jjamtong.tools.service_analysis.child_span_coverage import child_span_coverage


EXAMPLE_REQUEST = (0, 120)
_ExampleChildBound = Literal[10, 40, 60, 100]
_ExampleChildTuple = tuple[_ExampleChildBound, _ExampleChildBound]
EXAMPLE_CHILDREN: list[_ExampleChildTuple] = [(40, 100), (10, 60)]
EXAMPLE_COVERAGE = {"observed_ns": 90, "overlap_ns": 20, "unobserved_ns": 30}
_Value = TypeVar("_Value")


class _CopyableIterable(Generic[_Value]):
    def __init__(self, values: tuple[_Value, ...]) -> None:
        self._values = values

    def __iter__(self) -> Iterator[_Value]:
        return iter(self._values)

    def copy(self) -> list[_Value]:
        return list(self._values)


class _ContainerView:
    reported_length: int
    iterated_items: tuple[object, ...]
    iterations = 0

    def __len__(self) -> int:
        return self.reported_length

    def __iter__(self) -> Iterator[object]:
        self.iterations += 1
        return iter(self.iterated_items)


class _ListView(_ContainerView, list[object]):
    pass


class _TupleView(_ContainerView, tuple[object, ...]):
    pass


class _IndexedIteration:
    iterator_failure: Optional[type[Exception]] = None

    def __len__(self) -> int:
        return 2

    def __iter__(self) -> Iterator[object]:
        if self.iterator_failure is not None:
            raise self.iterator_failure()
        indexed = cast(Sequence[object], self)
        return (indexed[index] for index in range(len(self)))


class _IndexedList(_IndexedIteration, list[object]):
    pass


class _IndexedTuple(_IndexedIteration, tuple[object, ...]):
    pass


def _container_view(
    container_type: Union[type[_ListView], type[_TupleView]],
    indexed_items: tuple[object, ...],
    iterated_items: tuple[object, ...],
    reported_length: int,
) -> _ContainerView:
    container = container_type(indexed_items)
    container.iterated_items = iterated_items
    container.reported_length = reported_length
    return container


class ChildSpanCoverageTest(unittest.TestCase):
    def test_one_request_union_overlap_and_gap(self):
        self.assertEqual(child_span_coverage(EXAMPLE_REQUEST, EXAMPLE_CHILDREN), EXAMPLE_COVERAGE)

    def test_list_and_tuple_work_at_each_input_level(self):
        list_request: list[Literal[0, 120]] = [0, 120]
        list_bounds: list[list[_ExampleChildBound]] = [[40, 100], [10, 60]]
        mixed_bounds: list[Union[list[_ExampleChildBound], _ExampleChildTuple]] = [
            list_bounds[0], EXAMPLE_CHILDREN[1],
        ]
        for request in (EXAMPLE_REQUEST, list_request):
            with self.subTest(request_type=type(request).__name__):
                self.assertEqual(child_span_coverage(request, EXAMPLE_CHILDREN), EXAMPLE_COVERAGE)
                self.assertEqual(child_span_coverage(request, tuple(EXAMPLE_CHILDREN)), EXAMPLE_COVERAGE)
                self.assertEqual(child_span_coverage(request, list_bounds), EXAMPLE_COVERAGE)
                self.assertEqual(child_span_coverage(request, tuple(list_bounds)), EXAMPLE_COVERAGE)
                self.assertEqual(child_span_coverage(request, mixed_bounds), EXAMPLE_COVERAGE)
                self.assertEqual(child_span_coverage(request, tuple(mixed_bounds)), EXAMPLE_COVERAGE)

    def test_independently_typed_child_lists_across_collection_types(self):
        list_request: list[Literal[0, 6]] = [0, 6]
        left: list[Literal[0, 4]] = [0, 4]
        right: list[Literal[2, 6]] = [2, 6]
        touching: list[Literal[4, 6]] = [4, 6]
        overlapping: list[Union[list[Literal[0, 4]], list[Literal[2, 6]]]] = [left, right]
        adjacent: list[Union[list[Literal[0, 4]], list[Literal[4, 6]]]] = [left, touching]
        with_overlap = {"observed_ns": 6, "overlap_ns": 2, "unobserved_ns": 0}
        without_overlap = {"observed_ns": 6, "overlap_ns": 0, "unobserved_ns": 0}
        for request in ((0, 6), list_request):
            with self.subTest(request_type=type(request).__name__):
                self.assertEqual(child_span_coverage(request, overlapping), with_overlap)
                self.assertEqual(child_span_coverage(request, (left, right)), with_overlap)
                self.assertEqual(child_span_coverage(request, adjacent), without_overlap)
                self.assertEqual(child_span_coverage(request, (left, touching)), without_overlap)

    def test_alternative_typed_lists_for_requests_and_children(self):
        wide: list[Literal[0, 6]] = [0, 6]
        narrow: list[Literal[1, 6]] = [1, 6]
        left: list[list[Literal[0, 4]]] = [[0, 4]]
        right: list[list[Literal[2, 6]]] = [[2, 6]]

        def check_coverage(
            request: Union[list[Literal[0, 6]], list[Literal[1, 6]]],
            children: Union[list[list[Literal[0, 4]]], list[list[Literal[2, 6]]]],
            request_gap: int,
        ) -> None:
            with self.subTest(request=request, children=children):
                self.assertEqual(
                    child_span_coverage(request, [(2, 4)]),
                    {"observed_ns": 2, "overlap_ns": 0, "unobserved_ns": request_gap},
                )
                self.assertEqual(
                    child_span_coverage((0, 6), children),
                    {"observed_ns": 4, "overlap_ns": 0, "unobserved_ns": 2},
                )

        for request, gap in ((wide, 4), (narrow, 3)):
            for children in (left, right):
                check_coverage(request, children, gap)

    def test_triple_overlap_counts_elapsed_time_once(self):
        self.assertEqual(
            child_span_coverage((0, 100), [(15, 70), (5, 45), (30, 55)]),
            {"observed_ns": 65, "overlap_ns": 40, "unobserved_ns": 35},
        )

    def test_touching_intervals_and_empty_spans(self):
        # The covered parts are [-3, 2) and [5, 9). The endpoints contribute no time.
        children = ([0, 2], [-3, 0], [5, 9], [2, 2], [9, 9])
        self.assertEqual(
            child_span_coverage([-3, 9], children),
            {"observed_ns": 9, "overlap_ns": 0, "unobserved_ns": 3},
        )
        self.assertEqual(
            child_span_coverage(EXAMPLE_REQUEST, []),
            {"observed_ns": 0, "overlap_ns": 0, "unobserved_ns": 120},
        )
        self.assertEqual(
            child_span_coverage((9, 9), [(9, 9)]),
            {"observed_ns": 0, "overlap_ns": 0, "unobserved_ns": 0},
        )

    def test_large_nanosecond_offsets_and_child_order(self):
        offset = 2**60 + 17
        request = (offset, offset + 11)
        children = [(offset + 1, offset + 4), (offset + 3, offset + 6)]
        expected = {"observed_ns": 5, "overlap_ns": 1, "unobserved_ns": 6}
        self.assertEqual(child_span_coverage(request, children), expected)
        self.assertEqual(child_span_coverage(request, children[::-1]), expected)

    def test_rejects_reversed_or_outside_intervals(self):
        with self.assertRaisesRegex(ValueError, "request start"):
            child_span_coverage((120, 0), [])
        with self.assertRaisesRegex(ValueError, r"child_spans\[1\] start"):
            child_span_coverage(EXAMPLE_REQUEST, [(0, 1), (21, 20)])
        for child in ((-1, 10), (110, 121), (121, 121)):
            with self.subTest(child=child):
                with self.assertRaisesRegex(ValueError, r"child_spans\[0\].*within"):
                    child_span_coverage(EXAMPLE_REQUEST, [child])

    def test_rejects_malformed_bounds_and_child_collections(self):
        # The casts model untyped callers and leave the runtime validation in place.
        malformed_bounds = (
            None, (), (0,), (0, 10, 20), (False, 10), (0, 10.0), ("0", 10),
            [False, 10], [0, 10.0], ["0", 10],
        )
        for bounds in malformed_bounds:
            with self.subTest(bounds=bounds):
                with self.assertRaisesRegex(TypeError, "request"):
                    child_span_coverage(cast(Any, bounds), [])
            for children in ([bounds], (bounds,)):
                with self.subTest(bounds=bounds, collection_type=type(children).__name__):
                    with self.assertRaisesRegex(TypeError, r"child_spans\[0\]"):
                        child_span_coverage(EXAMPLE_REQUEST, cast(Any, children))
        for children in (None, {}, "", b""):
            with self.subTest(children=children):
                with self.assertRaisesRegex(TypeError, "child_spans must be"):
                    child_span_coverage(EXAMPLE_REQUEST, cast(Any, children))

    def test_rejects_typed_string_bounds_at_each_input_level(self):
        strings: list[str] = ["0", "4"]
        with self.assertRaisesRegex(TypeError, "request bounds must be integers"):
            child_span_coverage(strings, [])  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, r"child_spans\[0\] bounds must be integers"):
            child_span_coverage((0, 6), [strings])  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, r"child_spans\[0\] bounds must be integers"):
            child_span_coverage((0, 6), (strings,))  # pyright: ignore[reportArgumentType]

    def test_rejects_range_and_user_list_at_each_input_level(self):
        range_bounds = range(2)
        user_list_bounds = UserList([0, 1])
        with self.assertRaisesRegex(TypeError, "request must be"):
            child_span_coverage(range_bounds, [])  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, "request must be"):
            child_span_coverage(user_list_bounds, [])  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, r"child_spans\[0\] must be"):
            child_span_coverage((0, 1), [range_bounds])  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, r"child_spans\[0\] must be"):
            child_span_coverage((0, 1), (range_bounds,))  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, r"child_spans\[0\] must be"):
            child_span_coverage((0, 1), [user_list_bounds])  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, r"child_spans\[0\] must be"):
            child_span_coverage((0, 1), (user_list_bounds,))  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, "child_spans must be"):
            child_span_coverage((0, 1), range(0))  # pyright: ignore[reportArgumentType]
        with self.assertRaisesRegex(TypeError, "child_spans must be"):
            child_span_coverage((0, 1), UserList([(0, 1)]))  # pyright: ignore[reportArgumentType]

    def test_rejects_copyable_iterables_at_each_input_level(self):
        request = (0, 6)
        child = (1, 5)
        children = (child,)
        copyable_request = _CopyableIterable(request)
        copyable_child = _CopyableIterable(child)
        copyable_children = _CopyableIterable(children)
        expected = {"observed_ns": 4, "overlap_ns": 0, "unobserved_ns": 2}

        for collection in (list(children), children):
            with self.subTest(collection_type=type(collection).__name__):
                self.assertEqual(child_span_coverage(request, collection), expected)
                with self.assertRaisesRegex(TypeError, "request must be"):
                    child_span_coverage(copyable_request, collection)  # pyright: ignore[reportArgumentType]

        for parent in (list(request), request):
            with self.subTest(request_type=type(parent).__name__):
                self.assertEqual(child_span_coverage(parent, [list(child)]), expected)
                self.assertEqual(child_span_coverage(parent, (list(child),)), expected)
                with self.assertRaisesRegex(TypeError, r"child_spans\[0\] must be"):
                    child_span_coverage(parent, [copyable_child])  # pyright: ignore[reportArgumentType]
                with self.assertRaisesRegex(TypeError, r"child_spans\[0\] must be"):
                    child_span_coverage(parent, (copyable_child,))  # pyright: ignore[reportArgumentType]
                with self.assertRaisesRegex(TypeError, "child_spans must be"):
                    child_span_coverage(parent, copyable_children)  # pyright: ignore[reportArgumentType]

    def test_rejects_spoofed_container_classes_at_each_input_level(self):
        def spoof_container(values: Sequence[object]) -> MagicMock:
            mock = MagicMock(spec=type(values))
            mock.__len__.return_value = len(values)
            mock.__iter__.return_value = values
            return mock

        expected = {"observed_ns": 4, "overlap_ns": 0, "unobserved_ns": 2}
        for request, child in (([0, 6], [1, 5]), ((0, 6), (1, 5))):
            fake_request = spoof_container(request)
            fake_child = spoof_container(child)
            for children, fake_nested in (([child], [fake_child]), ((child,), (fake_child,))):
                with self.subTest(bounds=type(request).__name__, collection=type(children).__name__):
                    self.assertEqual(child_span_coverage(request, children), expected)
                    for parent, spans, label in (
                        (fake_request, children, "request"),
                        (request, fake_nested, r"child_spans\[0\]"),
                        (request, spoof_container(children), "child_spans"),
                    ):
                        with self.subTest(position=label):
                            with self.assertRaisesRegex(TypeError, f"^{label} must be"):
                                child_span_coverage(parent, spans)

    def test_distinguishes_empty_collections_from_empty_mocks(self):
        for children in ([], ()):
            with self.subTest(collection=type(children).__name__):
                self.assertEqual(
                    child_span_coverage((0, 6), children),
                    {"observed_ns": 0, "overlap_ns": 0, "unobserved_ns": 6},
                )
                with self.assertRaisesRegex(TypeError, "^child_spans must be"):
                    child_span_coverage((0, 6), MagicMock(spec=type(children)))

    def test_rejects_inconsistent_subclass_lengths_at_each_input_level(self):
        request = (0, 6)
        first, second = (0, 1), (1, 5)
        length_mismatch = "length must match"
        cases = (
            (2, True, length_mismatch),
            (0, False, length_mismatch),
            (3, False, length_mismatch),
            (1, False, length_mismatch),
            (-1, False, "must provide a valid length and iteration"),
        )
        for container_type in (_ListView, _TupleView):
            for reported_length, empty_iteration, detail in cases:
                parent = _container_view(
                    container_type, request, () if empty_iteration else request, reported_length,
                )
                child = _container_view(
                    container_type, second, () if empty_iteration else second, reported_length,
                )
                children = _container_view(
                    container_type, (first, second),
                    () if empty_iteration else (first, second), reported_length,
                )
                for bounds, spans, label in (
                    (parent, [first, second], "request"),
                    (request, [first, child], r"child_spans\[1\]"),
                    (request, (first, child), r"child_spans\[1\]"),
                    (request, children, "child_spans"),
                ):
                    with self.subTest(
                        container=container_type.__name__, reported_length=reported_length,
                        empty_iteration=empty_iteration, position=label,
                        outer_type=type(spans).__name__,
                    ):
                        with self.assertRaisesRegex(TypeError, f"^{label} {detail}"):
                            child_span_coverage(cast(Any, bounds), cast(Any, spans))

    def test_reports_subclass_iteration_failures_at_each_input_level(self):
        request = (0, 6)
        first, second = (0, 2), (1, 5)
        expected = {"observed_ns": 5, "overlap_ns": 1, "unobserved_ns": 1}
        cases = (
            (2, None, None),
            (1, None, IndexError),
            (2, StopIteration, StopIteration),
            (1, StopIteration, StopIteration),
            (2, RuntimeError, RuntimeError),
        )
        for container_type in (_IndexedList, _IndexedTuple):
            for stored_count, iterator_failure, cause in cases:
                parent = container_type(request[:stored_count])
                child = container_type(second[:stored_count])
                children = container_type((first, second)[:stored_count])
                for container in (parent, child, children):
                    container.iterator_failure = iterator_failure
                for bounds, spans, label in (
                    (parent, [first, second], "request"),
                    (request, [first, child], r"child_spans\[1\]"),
                    (request, (first, child), r"child_spans\[1\]"),
                    (request, children, "child_spans"),
                ):
                    with self.subTest(
                        container=container_type.__name__, stored_count=stored_count,
                        iterator_failure=iterator_failure, position=label,
                        outer_type=type(spans).__name__,
                    ):
                        if cause is None:
                            self.assertEqual(
                                child_span_coverage(cast(Any, bounds), cast(Any, spans)), expected,
                            )
                        else:
                            with self.assertRaisesRegex(
                                TypeError, f"^{label} must provide a valid length and iteration",
                            ) as raised:
                                child_span_coverage(cast(Any, bounds), cast(Any, spans))
                            self.assertIs(type(raised.exception.__cause__), cause)

    def test_preserves_memory_errors_from_subclass_iteration(self):
        spans = _IndexedList([(0, 2), (1, 5)])
        spans.iterator_failure = MemoryError
        with self.assertRaises(MemoryError):
            child_span_coverage((0, 6), cast(Any, spans))

    def test_uses_subclass_iteration_consistently_at_each_input_level(self):
        request = (0, 6)
        children = ((1, 5), (4, 6))
        expected = {"observed_ns": 5, "overlap_ns": 1, "unobserved_ns": 1}
        self.assertEqual(child_span_coverage(request, children), expected)

        for container_type in (_ListView, _TupleView):
            for divergent_indexing in (False, True):
                with self.subTest(
                    container=container_type.__name__, divergent_indexing=divergent_indexing,
                ):
                    parent = _container_view(
                        container_type, (0, 4) if divergent_indexing else request, request, 2,
                    )
                    child = _container_view(
                        container_type, (1, 3) if divergent_indexing else children[0], children[0], 2,
                    )
                    spans = _container_view(
                        container_type, ((1, 2), (2, 3)) if divergent_indexing else (child, children[1]),
                        (child, children[1]), 2,
                    )
                    self.assertEqual(child_span_coverage(cast(Any, parent), cast(Any, spans)), expected)
                    self.assertEqual((parent.iterations, child.iterations, spans.iterations), (1, 1, 1))

    def test_validates_iterated_subclass_values_with_their_input_location(self):
        request = (0, 6)
        children = ((0, 1), (1, 5))
        for container_type in (_ListView, _TupleView):
            for bounds, error, detail in (
                ((1,), TypeError, "must be"),
                ((False, 5), TypeError, "bounds must be integers"),
                ((5, 1), ValueError, "start must be"),
                ((1, 7), ValueError, "must be within"),
            ):
                with self.subTest(container=container_type.__name__, bounds=bounds):
                    child = _container_view(container_type, children[1], bounds, len(bounds))
                    spans = _container_view(container_type, children, (children[0], child), 2)
                    with self.assertRaisesRegex(error, rf"^child_spans\[1\] {detail}"):
                        child_span_coverage(request, cast(Any, spans))

    def test_with_previous_evidence(self):
        input_path = os.environ.get("FLOW_PROOF_INPUT")
        if input_path is None:
            self.skipTest("No recorded evidence supplied")
        try:
            flow = json.loads(Path(input_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.fail("Could not read the supplied evidence as JSON")

        self.assertTrue(flow.get("schema") == "jjamtong.flow.v1", "Unexpected evidence schema")
        joined = flow["evidence"]["join"]
        self.assertTrue(joined.get("schema") == flow["schema"] and joined.get("stage") == "join")
        self.assertTrue(joined["evidence"].get("origin") == "recorded")
        stored = joined["evidence"]["stored"]
        self.assertTrue(stored.get("status") == "matched" and bool(stored["traces"]))
        trace = stored["traces"][0]
        self.assertTrue(
            trace.keys() == {"traceSha256", "spanCount", "startUnixNano", "endUnixNano"},
            "Expected a trace summary with aggregate timing only",
        )
        envelope = (int(trace["startUnixNano"]), int(trace["endUnixNano"]))
        self.assertGreater(trace["spanCount"], 0)

        # Recorded trace bounds are available, but there is no direct-child timing.
        # Exercise the API without substituting an empty list for the missing data.
        with self.assertRaisesRegex(TypeError, r"child_spans\[0\]"):
            child_span_coverage(envelope, [cast(Any, trace)])
        with self.assertRaisesRegex(TypeError, "child_spans must be"):
            child_span_coverage(envelope, cast(Any, None))

        synthetic = child_span_coverage(EXAMPLE_REQUEST, EXAMPLE_CHILDREN)
        self.assertEqual(synthetic, EXAMPLE_COVERAGE)
        proof = {
            "recorded": {"status": "unsupported", "reason": "missing-direct-child-intervals"},
            "synthetic": synthetic,
        }
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
