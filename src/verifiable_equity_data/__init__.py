"""Verifiable free-source US-listed data snapshots."""

from .models import FreeCompositeManifest
from .snapshot import FreeCompositeBuilder, verify_free_composite

SnapshotBuilder = FreeCompositeBuilder
SnapshotManifest = FreeCompositeManifest
verify_snapshot = verify_free_composite

__all__ = (
    "FreeCompositeBuilder",
    "FreeCompositeManifest",
    "SnapshotBuilder",
    "SnapshotManifest",
    "verify_free_composite",
    "verify_snapshot",
)
__version__ = "0.1.0"
