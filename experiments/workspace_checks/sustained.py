"""Time-bounded, closed-loop reads of the same pinned evidence as the burst check."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Barrier, Lock
from time import perf_counter

from . import load


WINDOW_SECONDS = 5
MAX_SECONDS = 3600


def _percentile(histogram, fraction):
    rank = ceil(sum(histogram.values()) * fraction)
    for ms in sorted(histogram):
        rank -= histogram[ms]
        if rank <= 0:
            return ms
    return None


def run(lab, seconds=30, clients=12):
    """Stop issuing reads at the deadline, drain pending requests, then recheck all cases."""
    if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError(f"Expected 1 to {MAX_SECONDS} seconds")
    if type(clients) is not int or not 1 <= clients <= 24:
        raise ValueError("Expected 1 to 24 clients")
    references = [(route, params, load._reference(lab, route, params, expected))
                  for route, params, expected in load._cases(lab)]
    windows = [Counter() for _ in range(ceil(seconds / WINDOW_SECONDS))]
    # Attribute successes to a minute by request start. Bound long-run storage
    # by millisecond buckets and retain microsecond precision on short checks.
    precision = 0 if seconds > 60 else 3
    minute_latencies = [Counter() for _ in range(ceil(seconds / 60))]
    successes = set()
    lock = Lock()
    start = None

    def begin():
        nonlocal start
        start = perf_counter()

    ready = Barrier(clients, action=begin, timeout=10)

    def read(worker):
        ready.wait()
        index = worker % len(references)
        while True:
            elapsed = perf_counter() - start
            if elapsed >= seconds:
                return
            result, ms = load._read(lab, references[index], detailed=True)
            # Attribute in-flight requests to the window where they started.
            with lock:
                windows[int(elapsed / WINDOW_SECONDS)][result] += 1
                if result == "success":
                    minute_latencies[int(elapsed / 60)][round(ms, precision)] += 1
                    successes.add(index)
            index = (index + 1) % len(references)

    with ThreadPoolExecutor(max_workers=clients) as pool:
        list(pool.map(read, range(clients)))
    elapsed_ms = round((perf_counter() - start) * 1000, 1)
    restored = sum(load._read(lab, case)[0] == "success" for case in references)
    latencies = Counter()
    minutes = []
    per_minute = 60 // WINDOW_SECONDS
    for minute, histogram in enumerate(minute_latencies):
        latencies.update(histogram)
        interval = windows[minute * per_minute:(minute + 1) * per_minute]
        minutes.append({**load._counts(sum(interval, Counter())), "startSeconds": 60 * minute,
                        "seconds": min(60, seconds - 60 * minute), "p95Ms": _percentile(histogram, .95)})
    counts = load._counts(sum(windows, Counter()))
    summary = {**counts, "seconds": seconds, "elapsedMs": elapsed_ms, "clients": clients,
               "capacity": lab.capacity, "windowSeconds": WINDOW_SECONDS,
               "windows": [{**load._counts(window), "startSeconds": offset,
                            "seconds": min(WINDOW_SECONDS, seconds - offset)}
                           for offset, window in zip(range(0, seconds, WINDOW_SECONDS), windows)],
               "minutes": minutes, "latencyResolutionMs": 10 ** -precision,
               "referenceCases": len(references), "successfulCases": len(successes),
               "postLoadMatches": restored, "p50Ms": _percentile(latencies, .5),
               "p95Ms": _percentile(latencies, .95)}
    if (restored != len(references) or len(successes) != len(references)
            or any(not window["success"] for window in windows)
            or (clients <= lab.capacity and counts["overload503"])
            or counts["success"] + counts["overload503"] != counts["requests"]):
        raise load.LoadFailure(summary)
    return summary
