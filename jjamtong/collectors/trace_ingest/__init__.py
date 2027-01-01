"""Local request capture and optional PostgreSQL trace ingestion."""

__all__ = ("TraceIngest",)


def __getattr__(name):
    if name == "TraceIngest":
        from .ingest import TraceIngest
        return TraceIngest
    raise AttributeError(name)
