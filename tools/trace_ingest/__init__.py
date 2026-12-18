"""Bounded local logging-otlp ingestion; no collector or SDK surface."""

from .ingest import TraceIngest

__all__ = ("TraceIngest",)
