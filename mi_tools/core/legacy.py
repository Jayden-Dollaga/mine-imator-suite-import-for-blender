"""Compatibility facade for the existing Mine-imator implementation.

Do not duplicate these modules here. Their behavior is covered by the existing
regression suite and will be migrated only in small, tested steps.
"""

from ... import gm_math as math3d
from ... import mi_animation as animation
from ... import mi_assets as assets
from ... import mi_data as project_data
from ... import mi_geometry as model_geometry

__all__ = (
    "animation",
    "assets",
    "math3d",
    "model_geometry",
    "project_data",
)
