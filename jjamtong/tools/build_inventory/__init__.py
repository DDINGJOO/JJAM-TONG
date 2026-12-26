"""Portable declared build inventory contracts.

This package deliberately does not evaluate Maven or Gradle builds.
"""

from .inventory import (
    SafeReader,
    Snapshot,
    canonical_json,
    canonical_path,
    capture,
    link_analysis,
    load_manifest,
    load_snapshot,
    save_snapshot,
)
from .maven_archive import discover_maven_archive

__all__ = [
    "SafeReader", "Snapshot", "canonical_json", "canonical_path", "capture",
    "discover_maven_archive", "link_analysis", "load_manifest", "load_snapshot", "save_snapshot",
]
