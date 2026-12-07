"""Blender-independent Mine-imator data, parsing, geometry, and evaluation.

The first migration step deliberately re-exports the proven root-level
implementation. This keeps one source of truth while MI Tools grows.
"""

from .legacy import animation, assets, math3d, model_geometry, project_data

__all__ = (
    "animation",
    "assets",
    "math3d",
    "model_geometry",
    "project_data",
)
