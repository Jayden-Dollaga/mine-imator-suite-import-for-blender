"""Configurable performance settings for MI Tools that preserve fidelity by default."""

from __future__ import annotations

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty
from bpy.types import Panel, PropertyGroup


_PRESET_VALUES = {
    "HIGH_FIDELITY": {
        "material_cache": True,
        "viewport_simplify_bends": False,
        "skip_hidden_on_import": False,
        "curve_opt_tolerance": 0.001,
        "deferred_depsgraph": True,
    },
    "BALANCED": {
        "material_cache": True,
        "viewport_simplify_bends": False,
        "skip_hidden_on_import": True,
        "curve_opt_tolerance": 0.002,
        "deferred_depsgraph": True,
    },
    "FAST_VIEWPORT": {
        "material_cache": True,
        "viewport_simplify_bends": True,
        "skip_hidden_on_import": True,
        "curve_opt_tolerance": 0.005,
        "deferred_depsgraph": True,
    },
}


def _on_preset_update(self, _context):
    values = _PRESET_VALUES.get(self.preset)
    if not values:
        return
    for key, val in values.items():
        if getattr(self, key) != val:
            setattr(self, key, val)


class MIPerformanceSettings(PropertyGroup):
    preset: EnumProperty(
        name="Preset",
        description="Performance vs. fidelity preset (High Fidelity is default)",
        items=(
            ("HIGH_FIDELITY", "High Fidelity", "Full Mine-imator detail, rigs, materials, and hidden objects"),
            ("BALANCED", "Balanced", "Skip hidden objects on import while keeping full geometry and materials"),
            ("FAST_VIEWPORT", "Fast Viewport", "Lower live bend subdivision in editor and skip hidden objects on import"),
        ),
        default="HIGH_FIDELITY",
        update=_on_preset_update,
    )
    material_cache: BoolProperty(
        name="Cache Materials",
        description="Reuse identical Mine-imator materials instead of creating duplicates",
        default=True,
    )
    viewport_simplify_bends: BoolProperty(
        name="Simplify Editor Bends",
        description="Use coarser bend subdivision during live .mimodel editing (saved .mimodel is unaffected)",
        default=False,
    )
    skip_hidden_on_import: BoolProperty(
        name="Skip Hidden Objects",
        description="Omit non-animated hidden timelines during project import to reduce object count",
        default=False,
    )
    curve_opt_tolerance: FloatProperty(
        name="Curve Simplify Tolerance",
        description="Error tolerance for removing redundant baked animation samples (0 = lossless)",
        default=0.001,
        min=0.0,
        max=0.1,
        precision=4,
    )
    deferred_depsgraph: BoolProperty(
        name="Defer Final Depsgraph Update",
        description="Skip the explicit final view-layer update and let Blender refresh after the operator returns",
        default=True,
    )


def get_performance_settings(scene):
    """Return the scene's MIPerformanceSettings or a safe default dict-like object."""
    perf = getattr(scene, "mi_performance", None) if scene is not None else None
    if perf is not None:
        return perf
    return type("DefaultPerf", (), {
        "preset": "HIGH_FIDELITY",
        "material_cache": True,
        "viewport_simplify_bends": False,
        "skip_hidden_on_import": False,
        "curve_opt_tolerance": 0.001,
        "deferred_depsgraph": True,
    })()


class MIPerformance_PT_panel(Panel):
    bl_label = "Performance"
    bl_idname = "MI_PERFORMANCE_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Tools"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        perf = getattr(context.scene, "mi_performance", None)
        if perf is None:
            return
        layout.prop(perf, "preset")
        col = layout.column(align=True)
        col.prop(perf, "material_cache")
        col.prop(perf, "deferred_depsgraph")
        col.prop(perf, "viewport_simplify_bends")
        col.prop(perf, "skip_hidden_on_import")
        col.prop(perf, "curve_opt_tolerance")
        if perf.viewport_simplify_bends or perf.skip_hidden_on_import:
            layout.label(text="Trade-off active; saved .mimodel data is untouched.", icon="INFO")


CLASSES = (
    MIPerformanceSettings,
    MIPerformance_PT_panel,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mi_performance = bpy.props.PointerProperty(type=MIPerformanceSettings)


def unregister():
    if hasattr(bpy.types.Scene, "mi_performance"):
        del bpy.types.Scene.mi_performance
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
