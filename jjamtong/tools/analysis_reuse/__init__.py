"""Local reuse and approved path comparison for Java call analysis."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .call_path_delta import compare_call_paths as compare_call_paths
    from .reuse import AnalysisRequest as AnalysisRequest, execute as execute

__all__ = ("AnalysisRequest", "execute", "compare_call_paths")


def __getattr__(name):
    if name == "compare_call_paths":
        from .call_path_delta import compare_call_paths

        return compare_call_paths
    if name in ("AnalysisRequest", "execute"):
        from . import reuse

        return getattr(reuse, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
