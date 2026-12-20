"""Exact-input, local reuse for the existing Java call-analysis adapter."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .reuse import AnalysisRequest as AnalysisRequest, execute as execute

__all__ = ("AnalysisRequest", "execute")


def __getattr__(name):
    if name in __all__:
        from . import reuse

        return getattr(reuse, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
