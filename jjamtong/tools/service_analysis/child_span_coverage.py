"""한 요청에서 관측한 직계 하위 구간의 시간을 집계한다."""

from typing import Any, Iterator, Protocol, Sequence, TypeVar, Union, cast

__all__ = ["child_span_coverage"]

_Item = TypeVar("_Item", covariant=True)
_Self = TypeVar("_Self")


class _ListInput(Protocol[_Item]):
    # Approximate a list statically while keeping the item type covariant.
    @property
    def __class__(self) -> type[list[Any]]: ...

    # Keep the setter compatible with object's __class__ descriptor.
    @__class__.setter
    def __class__(self, value: type[_Self], /) -> None: ...

    def __iter__(self) -> Iterator[_Item]: ...
    def copy(self) -> list[Any]: ...


_Interval = Union[_ListInput[int], tuple[int, int]]


def _snapshot(value: object, label: str, form: str) -> list[object]:
    if not issubclass(type(value), (list, tuple)):
        raise TypeError(f"{label} must be {form}")

    container = cast(Sequence[object], value)
    items: list[object] = []
    try:
        reported_length = len(container)
        # Normal exhaustion ends the loop after an iterator has been created.
        for item in container:
            items.append(item)
            if len(items) > reported_length:
                break
    except MemoryError:
        raise
    except Exception as error:
        raise TypeError(f"{label} must provide a valid length and iteration") from error
    if len(items) != reported_length:
        raise TypeError(f"{label} length must match the number of items yielded")
    return items


def _interval(bounds: object, label: str) -> tuple[int, int]:
    form = "a (start_ns, end_ns) list or tuple"
    pair = _snapshot(bounds, label, form)
    if len(pair) != 2:
        raise TypeError(f"{label} must be {form}")
    start, end = pair
    if type(start) is not int or type(end) is not int:
        raise TypeError(f"{label} bounds must be integers in nanoseconds")
    if start > end:
        raise ValueError(f"{label} start must be at or before its end")
    return start, end


def child_span_coverage(
    request: _Interval,
    child_spans: Union[_ListInput[_Interval], tuple[_Interval, ...]],
) -> dict[str, int]:
    """요청 안에서 하나 이상 관측한 시간, 중첩 시간, 미관측 시간을 반환한다.

    요청과 각 하위 구간은 같은 시간 기준의 정수 나노초 두 개를 담은 리스트
    또는 튜플이다. ``[start, end)``는 시작을 포함하고 끝을 제외한다. 경계 값은
    파이썬의 기본 정수형 ``int``여야 한다. 하위 구간 목록도 리스트 또는 튜플로
    전달한다. 하위 구간의 순서는 자유롭고 각 구간은 요청 범위에 포함되어야 한다.
    길이가 0인 구간은 허용하며 시간 합계에 기여하지 않는다. 잘못된 형식은
    ``TypeError``, 역전되거나 요청 범위를 벗어난 구간은 ``ValueError``를 낸다.

    리스트의 타입 힌트는 원소 타입과 컨테이너의 구조를 검사한다. 실행 중에는
    요청, 각 하위 구간, 하위 구간 목록에 실제 리스트, 튜플과 그 하위 클래스를
    허용한다. 각 컨테이너에서 한 번 반복해 얻은 항목으로 길이와 값을 확인한다.
    ``len()``이 보고한 길이와 항목 수가 다르면 해당 입력 위치의 ``TypeError``를
    낸다. 길이 조회, 반복자 생성, 항목 읽기에서 입력 처리 오류가 발생하면
    입력 위치를 담은 ``TypeError``를 내고 원래 예외를 원인으로 보존한다.

    호출자는 출처와 접근 권한을 확인하고 같은 요청과 버전에 속하는 직계 하위
    구간을 전달한다. ``observed_ns``는 하위 구간의 합집합 길이다. 그중 두 개 이상이
    겹친 시간을 ``overlap_ns``로 반환하며, 세 개 이상이 겹쳐도 한 번만 센다.
    ``unobserved_ns``는 제공된 구간이 덮지 않는 시간이다. 처리 지연과 수집
    완전성은 별도의 근거로 판단한다. 빈 목록은 관측한 하위 구간이 없다는 입력이다.
    하위 구간 자료가 누락되었거나 수집 여부를 모를 때는 호출자가 그 상태를 보존한다.

    >>> child_span_coverage((0, 120), [(40, 100), (10, 60)])
    {'observed_ns': 90, 'overlap_ns': 20, 'unobserved_ns': 30}
    """
    request_start, request_end = _interval(request, "request")
    children = _snapshot(child_spans, "child_spans", "a list or tuple of intervals")

    changes: dict[int, int] = {}
    for index, bounds in enumerate(children):
        label = f"child_spans[{index}]"
        start, end = _interval(bounds, label)
        if start < request_start or end > request_end:
            raise ValueError(f"{label} must be within the request interval")
        changes[start] = changes.get(start, 0) + 1
        changes[end] = changes.get(end, 0) - 1

    observed = overlap = active = 0
    previous = request_start
    for timestamp, change in sorted(changes.items()):
        elapsed = timestamp - previous
        if active >= 1:
            observed += elapsed
        if active >= 2:
            overlap += elapsed
        active += change
        previous = timestamp

    return {
        "observed_ns": observed,
        "overlap_ns": overlap,
        "unobserved_ns": request_end - request_start - observed,
    }
