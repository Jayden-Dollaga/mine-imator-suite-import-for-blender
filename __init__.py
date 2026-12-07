"""Mine-imator Suite + Import for Blender: the Suite's environment and scene tools on top of the Mine-imator Importer core."""

from __future__ import annotations

bl_info = {
    "name": "Mine-imator Suite + Import for Blender",
    "author": "Mine-imator MCprep Bridge contributors",
    "version": (0, 4, 0),
    "blender": (5, 2, 0),
    "location": "File > Import; 3D View > Sidebar > MI Bridge",
    "description": "Import Mine-imator projects, objects and models (rigs, IK, bends, animation) with the full Suite environment",
    "category": "Import-Export",
}

import os
import traceback
from pathlib import Path

import bpy
from bpy.props import (
    BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty,
    IntProperty, PointerProperty, StringProperty,
)
from bpy.types import AddonPreferences, Operator, Panel, PropertyGroup
from bpy_extras.io_utils import ImportHelper

from . import core, mi_data, render_export, suite_environment
from .blender_importer import (
    CATEGORY_NAMES, IMPORT_EXTENSIONS, ImportOptions, SceneImporter, preflight, write_report,
)


def _default_mineimator() -> str:
    found = core.find_mineimator_install()
    return str(found) if found else ""


def _default_asset_pack() -> str:
    found = core.find_mineimator_install()
    if not found:
        return ""
    try:
        version = core.read_asset_version(found)
    except core.BridgeError:
        return ""
    candidate = found / "Data" / "Minecraft" / f"{version}.zip"
    return str(candidate) if candidate.is_file() else ""


def _default_mineways() -> str:
    found = core.find_mineways()
    return str(found) if found else ""


def _tool_path_status(kind: str, value: str) -> tuple[str, str]:
    """Return a Blender-supported status label and icon for a configured tool path."""
    if not value:
        return ("Optional — not set", "RADIOBUT_OFF") if kind == "mineways" else ("Not set", "ERROR")

    path = Path(bpy.path.abspath(value)).expanduser()
    if kind == "mineimator":
        valid = path.is_dir() and (path / "Data").is_dir()
        return ("Valid", "CHECKMARK") if valid else ("Invalid folder or missing Data directory", "ERROR")
    if kind == "assets":
        valid = path.is_file() and path.suffix.lower() == ".zip"
        return ("Valid", "CHECKMARK") if valid else ("Invalid asset ZIP", "ERROR")
    if kind == "mineways":
        valid = path.is_file() and path.suffix.lower() in {".exe", ".app"}
        return ("Valid", "CHECKMARK") if valid else ("Invalid executable", "ERROR")
    return ("Unknown path type", "QUESTION")


def _draw_tool_path(layout, owner, prop_name: str, kind: str) -> None:
    row = layout.row(align=True)
    row.prop(owner, prop_name)
    status, icon = _tool_path_status(kind, getattr(owner, prop_name))
    status_row = row.row(align=True)
    status_row.alert = icon == "ERROR"
    status_row.label(text=status, icon=icon)


def _action_fcurves(action, animation_data):
    """Yield F-curves from both legacy and layered Blender Actions."""
    legacy = getattr(action, "fcurves", None)
    if legacy is not None:
        try:
            yield from legacy
        except (TypeError, RuntimeError):
            pass

    slot = getattr(animation_data, "action_slot", None)
    if slot is None:
        return
    for layer in getattr(action, "layers", ()):
        for strip in getattr(layer, "strips", ()):
            channelbag_fn = getattr(strip, "channelbag", None)
            if channelbag_fn is None:
                continue
            try:
                channelbag = channelbag_fn(slot)
            except (TypeError, RuntimeError, ReferenceError):
                continue
            if channelbag is not None:
                yield from getattr(channelbag, "fcurves", ())


def _retime_sequencer_audio(scene, origin: float, factor: float, new_fps: int) -> int:
    """Retiming imported sound strips with the scene, including trims and pitch keys."""
    editor = getattr(scene, "sequence_editor", None)
    if editor is None:
        return 0

    strips = getattr(editor, "strips_all", None)
    if strips is None:
        strips = getattr(editor, "sequences_all", None)
    if strips is None:
        strips = getattr(editor, "strips", None)
    if strips is None:
        strips = getattr(editor, "sequences", ())

    changed = 0
    for strip in list(strips):
        if getattr(strip, "type", None) != "SOUND":
            continue
        if strip.get("mine_imator_timeline_id") is None:
            continue

        # Capture retiming-key coordinates before moving the strip: Blender
        # may move those keys along with content_start, so transform the
        # original coordinates exactly once below.
        retiming_keys = list(getattr(strip, "retiming_keys", ()))
        original_key_frames = []
        for key in retiming_keys:
            try:
                original_key_frames.append((key, float(key.timeline_frame)))
            except (AttributeError, TypeError, ValueError, RuntimeError):
                continue

        # Move the source content position in timeline space. Handle offsets
        # are frame-based too, so scale them to preserve trims in seconds.
        start_attr = "content_start" if hasattr(strip, "content_start") else "frame_start"
        try:
            start = float(getattr(strip, start_attr))
            setattr(strip, start_attr, origin + (start - origin) * factor)
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass

        for modern, legacy in (
            ("left_handle_offset", "frame_offset_start"),
            ("right_handle_offset", "frame_offset_end"),
        ):
            attr = modern if hasattr(strip, modern) else legacy
            try:
                old_offset = float(getattr(strip, attr))
                if modern == "left_handle_offset":
                    seconds = float(strip.get("mine_imator_source_start_seconds", 0.0) or 0.0)
                    new_offset = seconds * new_fps
                else:
                    seconds = max(0.0, -float(strip.get("mine_imator_source_end_offset_seconds", 0.0) or 0.0))
                    new_offset = seconds * new_fps
                # Metadata gives a stable seconds-based value, avoiding
                # cumulative rounding when the user changes FPS repeatedly.
                setattr(strip, attr, new_offset if seconds else old_offset * factor)
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass

        # Pitch is represented by Sequencer retiming keys in Blender 5.x.
        # Their timeline coordinates must stretch with the strip, while the
        # source-to-timeline ratio (and therefore pitch) remains unchanged.
        for key, original_frame in original_key_frames:
            try:
                key.timeline_frame = round(origin + (original_frame - origin) * factor)
            except (AttributeError, TypeError, ValueError, RuntimeError):
                continue
        changed += 1

    return changed


def _retime_scene_animation(scene, old_fps: int, new_fps: int) -> int:
    """Stretch imported animation and audio in frame space, preserving elapsed seconds."""
    if old_fps <= 0 or new_fps <= 0 or old_fps == new_fps:
        return 0

    origin = float(scene.get("mi_source_frame_start", scene.frame_start))
    factor = float(new_fps) / float(old_fps)
    actions = {}
    for obj in scene.objects:
        owners = (obj, getattr(obj, "data", None))
        for owner in owners:
            if owner is None:
                continue
            animation_data = getattr(owner, "animation_data", None)
            action = getattr(animation_data, "action", None) if animation_data else None
            if action is not None:
                actions[action.as_pointer()] = (action, animation_data)

    changed = 0
    seen_curves = set()
    for action, animation_data in actions.values():
        for curve in _action_fcurves(action, animation_data):
            pointer = curve.as_pointer()
            if pointer in seen_curves:
                continue
            seen_curves.add(pointer)
            for point in curve.keyframe_points:
                point.co.x = origin + (point.co.x - origin) * factor
                point.handle_left.x = origin + (point.handle_left.x - origin) * factor
                point.handle_right.x = origin + (point.handle_right.x - origin) * factor
                changed += 1
            curve.update()

    for marker in scene.timeline_markers:
        marker.frame = round(origin + (marker.frame - origin) * factor)

    scene.frame_start = round(origin + (scene.frame_start - origin) * factor)
    scene.frame_end = round(origin + (scene.frame_end - origin) * factor)
    scene.frame_set(round(origin + (scene.frame_current - origin) * factor))
    audio_changed = _retime_sequencer_audio(scene, origin, factor, new_fps)
    return changed + audio_changed


def _output_fps_update(self, context) -> None:
    """Update output FPS and time-stretch imported animation to preserve real duration."""
    if not context or not context.scene:
        return
    scene = context.scene
    requested = max(1, min(1000, int(self.scene_fps or 24)))
    previous = int(scene.get("mi_output_fps", scene.render.fps or 24))
    if scene.get("mi_source_frame_start") is not None and previous != requested:
        _retime_scene_animation(scene, previous, requested)
    scene.render.fps = requested
    scene.render.fps_base = 1.0
    scene["mi_output_fps"] = requested


def _environment_update(_self, context) -> None:
    if context and context.scene:
        suite_environment.apply_environment(context.scene)


def _biome_update(_self, context) -> None:
    if context and context.scene:
        suite_environment.apply_biome_preset(context.scene)
        suite_environment.apply_environment(context.scene)


def _suite_toggle_update(self, _context) -> None:
    if self.mineimator_suite:
        self.import_environment = True


def _outer_layers_import_update(_self, context) -> None:
    if context and context.scene:
        context.scene["mi_bridge_defaults_initialized"] = True


def _bridge_preferences(context: bpy.types.Context) -> "MIBRIDGE_AddonPreferences | None":
    addon = context.preferences.addons.get(__package__) if context else None
    return addon.preferences if addon else None


def _initialize_scene_defaults(context: bpy.types.Context) -> None:
    scene = context.scene
    if not hasattr(scene, "mi_bridge"):
        return
    preferences = _bridge_preferences(context)
    if preferences:
        # Tool locations are add-on-wide preferences, not per-project settings.
        # Refresh them whenever the bridge UI or an import operation is accessed.
        scene.mi_bridge.mineimator_path = preferences.mineimator_path
        scene.mi_bridge.asset_pack_path = preferences.asset_pack_path
        scene.mi_bridge.mineways_path = preferences.mineways_path
    # One-time migration: animation import used to default off. New imports should
    # preserve the project's motion unless the user explicitly turns it off.
    if not scene.get("mi_bridge_animation_default_initialized"):
        scene.mi_bridge.animation = True
        scene["mi_bridge_animation_default_initialized"] = True
    if scene.get("mi_bridge_defaults_initialized"):
        return
    if preferences:
        scene.mi_bridge.outer_layers_3d = preferences.outer_layers_3d_default
    scene["mi_bridge_defaults_initialized"] = True


def _tool_paths_update(self, context) -> None:
    """Keep the active scene's import paths in sync with the add-on-wide preferences."""
    if not context or not context.scene or not hasattr(context.scene, "mi_bridge"):
        return
    settings = context.scene.mi_bridge
    settings.mineimator_path = self.mineimator_path
    settings.asset_pack_path = self.asset_pack_path
    settings.mineways_path = self.mineways_path


def _outer_layers_default_update(self, context) -> None:
    if context and context.scene and hasattr(context.scene, "mi_bridge"):
        context.scene.mi_bridge.outer_layers_3d = self.outer_layers_3d_default
        context.scene["mi_bridge_defaults_initialized"] = True


COLOR_DEFAULTS = {
    "sky_color": (0.471, 0.655, 1.0, 1.0),
    "sky_clouds_color": (1.0, 1.0, 1.0, 1.0),
    "sunlight_color": (1.0, 0.969, 0.894, 1.0),
    "ambient_color": (0.4, 0.439, 0.549, 1.0),
    "night_color": (0.055, 0.055, 0.094, 1.0),
    "grass_color": (0.569, 0.741, 0.349, 1.0),
    "foliage_color": (0.467, 0.671, 0.184, 1.0),
    "water_color": (0.243, 0.459, 0.882, 1.0),
    "fog_color": (0.471, 0.655, 1.0, 1.0),
}


class MIBRIDGE_AddonPreferences(AddonPreferences):
    bl_idname = __package__

    mineimator_path: StringProperty(
        name="Mine-imator",
        description="Mine-imator installation folder containing Mine-imator.exe and Data",
        subtype="DIR_PATH",
        default=_default_mineimator(),
        update=_tool_paths_update,
    )
    asset_pack_path: StringProperty(
        name="Minecraft Assets",
        description="Mine-imator Minecraft asset ZIP (usually Data/Minecraft/<version>.zip)",
        subtype="FILE_PATH",
        default=_default_asset_pack(),
        update=_tool_paths_update,
    )
    mineways_path: StringProperty(
        name="Mineways",
        description="Mineways executable used to export world scenery",
        subtype="FILE_PATH",
        default=_default_mineways(),
        update=_tool_paths_update,
    )
    outer_layers_3d_default: BoolProperty(
        name="Default 3D outer layers",
        description="Choose whether 3D player outer layers start enabled for new scenes and imports",
        default=False,
        update=_outer_layers_default_update,
    )

    def draw(self, _context):
        layout = self.layout
        tools = layout.box()
        tools.label(text="Tools and assets", icon="FILE_FOLDER")
        _draw_tool_path(tools, self, "mineimator_path", "mineimator")
        _draw_tool_path(tools, self, "asset_pack_path", "assets")
        _draw_tool_path(tools, self, "mineways_path", "mineways")
        tools.label(text="These paths are saved in Blender preferences and reused across projects.")
        layout.separator()
        layout.label(text="Mine-imator import defaults")
        layout.prop(self, "outer_layers_3d_default", icon="MOD_SOLIDIFY")


class MIBRIDGE_PG_environment(PropertyGroup):
    active: BoolProperty(default=False, options={"HIDDEN"})
    suite_id: StringProperty(options={"HIDDEN"})
    collection_name: StringProperty(options={"HIDDEN"})
    world_name: StringProperty(options={"HIDDEN"})
    source_json: StringProperty(options={"HIDDEN"})
    source_sky_time: FloatProperty(options={"HIDDEN"})

    time_hours: FloatProperty(name="Time", description="Minecraft time of day in hours", min=0.0, max=24.0, default=9.0, update=_environment_update)
    sky_rotation: FloatProperty(name="Rotation", description="Horizontal sky rotation in degrees", default=0.0, update=_environment_update)
    sunlight_angle: FloatProperty(name="Angle", description="Sun light angular size in degrees", min=0.0, default=0.526, update=_environment_update)
    sunlight_strength: FloatProperty(name="Strength", description="Sunlight strength percent", min=0.0, default=100.0, subtype="PERCENTAGE", update=_environment_update)

    sky_mode: EnumProperty(name="Sky", items=(("MINECRAFT", "Minecraft", "Use the Minecraft sky"), ("CUSTOM", "Custom", "Use a custom background image")), default="MINECRAFT", update=_environment_update)
    background_image: StringProperty(name="Background image", subtype="FILE_PATH", update=_environment_update)
    background_type: EnumProperty(name="Image type", items=(("IMAGE", "Image", "Screen-like image mapped as a sky"), ("SPHERE", "Sphere", "Spherical environment"), ("BOX", "Box", "Box environment")), default="IMAGE", update=_environment_update)
    background_stretch: BoolProperty(name="Stretch", default=True, update=_environment_update)
    background_box_mapped: BoolProperty(name="Box mapped", default=False, update=_environment_update)
    background_rotation: FloatProperty(name="Background rotation", default=0.0, update=_environment_update)
    sun_texture: StringProperty(name="Sun texture", subtype="FILE_PATH", update=_environment_update)
    sun_angle: FloatProperty(name="Sun angle", default=0.0, update=_environment_update)
    sun_size: FloatProperty(name="Sun size", min=0.0, default=100.0, subtype="PERCENTAGE", update=_environment_update)
    moon_texture: StringProperty(name="Moon texture", subtype="FILE_PATH", update=_environment_update)
    moon_phase: EnumProperty(name="Moon phase", items=tuple((str(index), label, "") for index, label in enumerate(("Full moon", "Waning gibbous", "Third quarter", "Waning crescent", "New moon", "Waxing crescent", "First quarter", "Waxing gibbous"))), default="0", update=_environment_update)
    moon_angle: FloatProperty(name="Moon angle", default=0.0, update=_environment_update)
    moon_size: FloatProperty(name="Moon size", min=0.0, default=100.0, subtype="PERCENTAGE", update=_environment_update)

    clouds_show: BoolProperty(name="Clouds", default=True, update=_environment_update)
    clouds_mode: EnumProperty(name="Appearance", items=(("NORMAL", "Normal", "Blocky Minecraft clouds"), ("FADED", "Faded", "Translucent faded clouds"), ("FLAT", "Flat", "Flat cloud layer")), default="NORMAL", update=_environment_update)
    clouds_texture: StringProperty(name="Texture", subtype="FILE_PATH", update=_environment_update)
    clouds_speed: FloatProperty(name="Speed", default=100.0, subtype="PERCENTAGE")
    clouds_offset: FloatProperty(name="Offset", default=0.0, update=_environment_update)
    clouds_height: FloatProperty(name="Height", default=1024.0, update=_environment_update)
    clouds_size: FloatProperty(name="Size", min=16.0, default=1536.0, update=_environment_update)
    clouds_thickness: FloatProperty(name="Thickness", min=0.0, default=64.0, update=_environment_update)

    ground_show: BoolProperty(name="Ground", default=True, update=_environment_update)
    ground_texture: StringProperty(name="Ground texture", subtype="FILE_PATH", update=_environment_update)
    biome: EnumProperty(name="Biome", items=suite_environment.biome_items, update=_biome_update)
    sky_color: FloatVectorProperty(name="Sky", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["sky_color"], update=_environment_update)
    sky_clouds_color: FloatVectorProperty(name="Clouds", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["sky_clouds_color"], update=_environment_update)
    sunlight_color: FloatVectorProperty(name="Sunlight", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["sunlight_color"], update=_environment_update)
    ambient_color: FloatVectorProperty(name="Ambient", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["ambient_color"], update=_environment_update)
    night_color: FloatVectorProperty(name="Night", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["night_color"], update=_environment_update)
    grass_color: FloatVectorProperty(name="Grass", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["grass_color"], update=_environment_update)
    foliage_color: FloatVectorProperty(name="Foliage", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["foliage_color"], update=_environment_update)
    water_color: FloatVectorProperty(name="Water", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["water_color"], update=_environment_update)
    leaves_oak_color: FloatVectorProperty(name="Oak leaves", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["foliage_color"], update=_environment_update)
    leaves_spruce_color: FloatVectorProperty(name="Spruce leaves", subtype="COLOR", size=4, min=0.0, max=1.0, default=(0.384, 0.659, 0.341, 1.0), update=_environment_update)
    leaves_birch_color: FloatVectorProperty(name="Birch leaves", subtype="COLOR", size=4, min=0.0, max=1.0, default=(0.384, 0.659, 0.341, 1.0), update=_environment_update)
    leaves_jungle_color: FloatVectorProperty(name="Jungle leaves", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["foliage_color"], update=_environment_update)
    leaves_acacia_color: FloatVectorProperty(name="Acacia leaves", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["foliage_color"], update=_environment_update)
    leaves_dark_oak_color: FloatVectorProperty(name="Dark oak leaves", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["foliage_color"], update=_environment_update)
    leaves_mangrove_color: FloatVectorProperty(name="Mangrove leaves", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["foliage_color"], update=_environment_update)
    twilight: BoolProperty(name="Twilight", default=True, update=_environment_update)

    fog_show: BoolProperty(name="Fog", default=True, update=_environment_update)
    fog_sky: BoolProperty(name="Sky fog", default=True, update=_environment_update)
    fog_color_custom: BoolProperty(name="Custom fog color", default=False, update=_environment_update)
    fog_color: FloatVectorProperty(name="Fog color", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["fog_color"], update=_environment_update)
    fog_object_color_custom: BoolProperty(name="Custom object color", default=False, update=_environment_update)
    fog_object_color: FloatVectorProperty(name="Object fog color", subtype="COLOR", size=4, min=0.0, max=1.0, default=COLOR_DEFAULTS["fog_color"], update=_environment_update)
    fog_distance: FloatProperty(name="Distance", min=10.0, default=10000.0, update=_environment_update)
    fog_size: FloatProperty(name="Fade size", min=10.0, default=2000.0, update=_environment_update)
    fog_height: FloatProperty(name="Height", min=10.0, default=1250.0, update=_environment_update)

    wind: BoolProperty(name="Wind", default=True)
    wind_speed: FloatProperty(name="Speed", min=0.0, default=10.0, subtype="PERCENTAGE")
    wind_strength: FloatProperty(name="Strength", min=0.0, default=0.5)
    wind_direction: FloatProperty(name="Direction", default=45.0)
    wind_directional_speed: FloatProperty(name="Directional speed", min=0.0, default=20.0, subtype="PERCENTAGE")
    wind_directional_strength: FloatProperty(name="Directional strength", min=0.0, default=1.5)
    texture_animation_speed: FloatProperty(name="Texture animation speed", min=0.0, default=0.25)


class MIBRIDGE_PG_settings(PropertyGroup):
    project_path: StringProperty(
        name="Project",
        description="A Mine-imator project directory or .miproject file",
        subtype="FILE_PATH",
    )
    mineimator_path: StringProperty(
        name="Mine-imator",
        description="Mine-imator installation directory (automatically detected when empty)",
        subtype="DIR_PATH",
        default=_default_mineimator(),
    )
    asset_pack_path: StringProperty(
        name="Minecraft Assets",
        description="Mine-imator Minecraft asset ZIP (automatically detected when empty)",
        subtype="FILE_PATH",
        default=_default_asset_pack(),
    )
    mineways_path: StringProperty(
        name="Mineways",
        description="Mineways executable used for world scenery export",
        subtype="FILE_PATH",
        default=_default_mineways(),
    )
    mineimator_suite: BoolProperty(
        name="Mine-imator Suite",
        description="Create the full editable Mine-imator sky, lighting, clouds, fog, biome, and ground environment",
        default=True,
        update=_suite_toggle_update,
    )
    import_characters: BoolProperty(name="Characters and entities", default=True)
    outer_layers_3d: BoolProperty(
        name="3D character outer layers",
        description="On the next import, turn player-skin hat, jacket, sleeve, and pants pixels into one-texel-deep 3D geometry",
        default=False,
        update=_outer_layers_import_update,
    )
    import_items: BoolProperty(name="Items", default=True)
    import_blocks: BoolProperty(name="Blocks and special blocks", default=True)
    import_models: BoolProperty(name="Custom models", default=True)
    import_scenery: BoolProperty(name="World scenery", default=True)
    import_primitives: BoolProperty(name="Primitive shapes and text", default=True)
    import_lights: BoolProperty(name="Lights", default=True)
    import_camera: BoolProperty(name="Camera", default=True)
    import_environment: BoolProperty(name="Background/environment", default=True)
    import_helpers: BoolProperty(name="Paths and helper objects", default=True)
    use_mcprep: BoolProperty(
        name="Run MCprep material preparation",
        description="Run MCprep's material preparation after geometry creation when MCprep is enabled",
        default=False,
    )
    mi_version: EnumProperty(
        name="Mine-imator version",
        description="Mine-imator version the project was created with",
        items=mi_data.VERSIONS,
        default="AUTO",
    )
    frame: IntProperty(
        name="Frame",
        description="Timeline frame whose pose is imported",
        default=0, min=0,
    )
    animation: BoolProperty(
        name="Import animation",
        description="Import authored keyframes as native Blender animation when supported; use evaluator baking for complex rigs and hierarchy features (off = static pose)",
        default=True,
    )
    anim_step: IntProperty(
        name="Fallback bake step",
        description="Output frames between evaluator-baked keys when native animation is not supported",
        default=1, min=1, max=50,
    )
    project_tempo: FloatProperty(
        name="Project tempo",
        description="Mine-imator source tempo used to interpret the project's keyframe positions; compare it with the detected file tempo notice",
        default=24.0, min=1.0, max=1000.0, precision=3,
    )
    scene_fps: IntProperty(
        name="Blender FPS",
        description="Blender output frame rate. Changing it time-stretches imported animation to preserve its duration",
        default=24, min=1, max=1000,
        update=_output_fps_update,
    )
    unit_scale: FloatProperty(
        name="Scale",
        description="Blender meters per Mine-imator unit (1/16 makes one block 1 meter)",
        default=1.0 / 16.0, min=0.0001, max=100.0, precision=4,
    )
    import_hidden: BoolProperty(
        name="Import hidden objects",
        description="Also import hidden or invisible objects (they stay hidden in Blender)",
        default=True,
    )
    pack_textures: BoolProperty(
        name="Pack textures",
        description="Store the textures inside the .blend file",
        default=True,
    )
    merge_vertices: BoolProperty(
        name="Merge vertices",
        description="Merge coincident vertices of each part",
        default=True,
    )
    rig: BoolProperty(
        name="Create armatures",
        description="One armature per model: a bone per part and another per bend joint, with weighted meshes",
        default=True,
    )
    bend_weights: BoolProperty(
        name="Weighted bends",
        description="Every bendable part gets two bones and influence weights, also static bends. "
                    "Off = static bends are baked with exact geometry",
        default=True,
    )
    ik: BoolProperty(
        name="IK constraints",
        description="Solve Mine-imator's IK on import and add matching Blender IK constraints",
        default=True,
    )
    ik_keep_pose: BoolProperty(
        name="Keep pose",
        description="Ignore the scale of IK limbs (Blender IK cannot stretch the chain) so the imported pose does not shift",
        default=True,
    )
    depth_masks: BoolProperty(
        name="Emulate depth masks",
        description="Near-invisible objects with lower 'depth' cut (Boolean) what Mine-imator draws after them, like the eye sockets of many rigs",
        default=True,
    )
    standard_view: BoolProperty(
        name="'Standard' view transform",
        description="Switch the scene to the Standard view transform so colors look like they do in Mine-imator",
        default=True,
    )
    remove_startup_cube: BoolProperty(
        name="Remove untouched Blender startup cube",
        description="Remove only Blender's pristine default Cube when its original Camera and Light are still present",
        default=True,
    )


def _options(context: bpy.types.Context, settings: MIBRIDGE_PG_settings) -> ImportOptions:
    categories = {
        key
        for key, enabled in (
            ("characters", settings.import_characters),
            ("items", settings.import_items),
            ("blocks", settings.import_blocks),
            ("models", settings.import_models),
            ("scenery", settings.import_scenery),
            ("primitives", settings.import_primitives),
            ("lights", settings.import_lights),
            ("camera", settings.import_camera),
            ("environment", settings.import_environment),
            ("helpers", settings.import_helpers),
        )
        if enabled
    }
    if settings.mineimator_suite:
        categories.add("environment")
    perf = getattr(context.scene, "mi_performance", None)
    import_hidden = settings.import_hidden and not bool(getattr(perf, "skip_hidden_on_import", False))
    return ImportOptions(
        categories=categories,
        mineimator_path=bpy.path.abspath(settings.mineimator_path) if settings.mineimator_path else "",
        asset_pack_path=bpy.path.abspath(settings.asset_pack_path) if settings.asset_pack_path else "",
        mineways_path=bpy.path.abspath(settings.mineways_path) if settings.mineways_path else "",
        use_mcprep=settings.use_mcprep,
        remove_startup_cube=settings.remove_startup_cube,
        mineimator_suite=settings.mineimator_suite,
        outer_layers_3d=settings.outer_layers_3d,
        version=settings.mi_version,
        frame=settings.frame,
        animation=settings.animation,
        anim_step=settings.anim_step,
        project_tempo=settings.project_tempo,
        scene_fps=settings.scene_fps,
        unit_scale=settings.unit_scale,
        import_hidden=import_hidden,
        pack_textures=settings.pack_textures,
        merge_vertices=settings.merge_vertices,
        depth_masks=settings.depth_masks,
        rig=settings.rig,
        ik=settings.ik,
        ik_keep_pose=settings.ik_keep_pose,
        bend_weights=settings.bend_weights,
        standard_view=settings.standard_view,
        curve_opt_tolerance=float(getattr(perf, "curve_opt_tolerance", 0.001)),
    )


def _popup(context: bpy.types.Context, title: str, lines: list[str], icon: str = "INFO") -> None:
    def draw(self, _context):
        for line in lines[:12]:
            self.layout.label(text=line[:180])
    context.window_manager.popup_menu(draw, title=title, icon=icon)


def _write_error_report(path: str, exc: BaseException) -> bpy.types.Text:
    """Persist the full import traceback in Blender's Text datablocks."""
    name = core.unique_name("Mine-imator Bridge Error", bpy.data.texts.keys())
    text = bpy.data.texts.new(name)
    details = traceback.format_exc()
    text.write(
        "Mine-imator Bridge - IMPORT ERROR\n"
        f"Bridge version: {core.ADDON_VERSION}\n"
        f"Source: {path}\n"
        f"Error: {type(exc).__name__}: {exc}\n\n"
        "Full traceback:\n"
        f"{details if details.strip() else type(exc).__name__ + ': ' + str(exc)}"
    )
    print("[Mine-imator Bridge] Import failed. Full traceback saved to Blender Text Editor: " + name)
    return text


class MIBRIDGE_OT_preflight(Operator):
    bl_idname = "mibridge.preflight"
    bl_label = "Preflight Mine-imator Project"
    bl_description = "Validate the project, assets, and optional tools without modifying the scene"

    def execute(self, context):
        _initialize_scene_defaults(context)
        settings = context.scene.mi_bridge
        try:
            report = preflight(bpy.path.abspath(settings.project_path), _options(context, settings))
            write_report(report)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            _popup(context, "Mine-imator preflight failed", [str(exc)], "ERROR")
            return {"CANCELLED"}
        summary = [
            f"Found {sum(report.imported.values())} visible root timelines",
            f"Missing/setup items: {len(report.missing)}",
            "Full details: Text Editor > Mine-imator Bridge Report",
        ]
        _popup(context, "Mine-imator preflight complete", summary, "CHECKMARK")
        self.report({"INFO"}, summary[0])
        return {"FINISHED"}


def _import_one(context: bpy.types.Context, path: str):
    _initialize_scene_defaults(context)
    settings = context.scene.mi_bridge
    return SceneImporter(context, bpy.path.abspath(path), _options(context, settings)).import_scene()


def _import_summary(settings, report) -> list[str]:
    summary = [
        f"Created: {report.collection_name}",
        f"Accounted objects: {sum(report.imported.values())}",
        f"Placeholders: {len(report.placeholders)}; missing: {len(report.missing)}",
        "Full details: Text Editor > Mine-imator Bridge Report",
    ]
    if settings.outer_layers_3d:
        summary.insert(2, f"3D outer layers: {report.created['3d_outer_layer']} parts")
    return summary


class MIBRIDGE_OT_import_scene(Operator):
    bl_idname = "mibridge.import_scene"
    bl_label = "Import Mine-imator Scene"
    bl_description = "Import the project in the Project field into a new collection"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        settings = context.scene.mi_bridge
        try:
            report = _import_one(context, settings.project_path)
        except Exception as exc:
            error_text = _write_error_report(settings.project_path, exc)
            traceback.print_exc()
            self.report({"ERROR"}, str(exc))
            _popup(context, "Mine-imator import failed", [
                str(exc),
                f"Full traceback saved in Text Editor > {error_text.name}",
            ], "ERROR")
            return {"CANCELLED"}
        summary = _import_summary(settings, report)
        _popup(context, "Mine-imator import complete", summary, "CHECKMARK")
        self.report({"INFO"}, summary[0])
        return {"FINISHED"}


class MIBRIDGE_OT_import_file(Operator, ImportHelper):
    bl_idname = "import_scene.mineimator_project"
    bl_label = "Import Mine-imator Project"
    bl_description = "Import .miproject, .miobject or .mimodel files (or paste a Mine-imator project directory path)"
    bl_options = {"REGISTER", "UNDO", "PRESET"}
    filename_ext = ".miproject"
    filter_glob: StringProperty(default="*.miproject;*.miobject;*.mimodel;*.backup*", options={"HIDDEN"})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    outer_layers_3d: BoolProperty(
        name="3D character outer layers",
        description="Turn player-skin hat, jacket, sleeve, and pants pixels into one-texel-deep 3D geometry during this import",
        default=False,
    )

    def invoke(self, context, event):
        _initialize_scene_defaults(context)
        self.outer_layers_3d = context.scene.mi_bridge.outer_layers_3d
        # Dragging files into the viewport already supplies the paths: only show the options.
        if self.directory and self.files:
            return context.window_manager.invoke_props_dialog(self, width=360)
        return super().invoke(context, event)

    def draw(self, context):
        settings = context.scene.mi_bridge
        layout = self.layout
        layout.prop(self, "outer_layers_3d", icon="MOD_SOLIDIFY")
        layout.prop(settings, "mi_version")
        layout.prop(settings, "frame")
        layout.prop(settings, "animation")
        row = layout.row()
        row.enabled = settings.animation
        row.prop(settings, "anim_step")
        layout.prop(settings, "rig")
        row = layout.row()
        row.enabled = settings.rig
        row.prop(settings, "ik")
        layout.label(text="More options: 3D View > Sidebar > MI Bridge", icon="INFO")

    def _paths(self) -> list[str]:
        paths: list[str] = []
        if self.directory and self.files:
            paths = [os.path.join(self.directory, item.name) for item in self.files if item.name]
        if not paths and self.filepath:
            paths = [self.filepath]
        return [
            path for path in paths
            if path.lower().endswith(IMPORT_EXTENSIONS) or ".backup" in path.lower() or os.path.isdir(path)
        ]

    def execute(self, context):
        settings = context.scene.mi_bridge
        settings.outer_layers_3d = self.outer_layers_3d
        paths = self._paths()
        if not paths:
            self.report({"ERROR"}, "Select a .miproject, .miobject or .mimodel file")
            return {"CANCELLED"}
        done = 0
        last = None
        for path in paths:
            settings.project_path = path
            try:
                last = _import_one(context, path)
            except Exception as exc:
                error_text = _write_error_report(path, exc)
                traceback.print_exc()
                self.report({"ERROR"}, f"{os.path.basename(path)}: {exc}")
                print(f"[Mine-imator Bridge] Open Text Editor > {error_text.name} for the full traceback.")
                continue
            done += 1
            self.report({"INFO"}, f"{os.path.basename(path)}: created {last.collection_name}")
        if not done:
            return {"CANCELLED"}
        _popup(context, "Mine-imator import complete", _import_summary(settings, last), "CHECKMARK")
        return {"FINISHED"}


class MIBRIDGE_OT_reload_environment(Operator):
    bl_idname = "mibridge.reload_environment"
    bl_label = "Reload Imported Values"
    bl_description = "Restore the active Mine-imator Suite environment to the values saved in the imported project"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        if not suite_environment.reload_environment(context.scene):
            self.report({"ERROR"}, "No active Mine-imator Suite environment")
            return {"CANCELLED"}
        self.report({"INFO"}, "Reloaded Mine-imator environment values")
        return {"FINISHED"}


class MIBRIDGE_OT_apply_environment(Operator):
    bl_idname = "mibridge.apply_environment"
    bl_label = "Apply Current Values"
    bl_description = "Force the active Mine-imator World and environment objects to refresh from the sidebar values"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        if not context.scene.mi_environment.active:
            self.report({"ERROR"}, "No active Mine-imator Suite environment")
            return {"CANCELLED"}
        suite_environment.apply_environment(context.scene)
        self.report({"INFO"}, "Applied Mine-imator environment values")
        return {"FINISHED"}


def _draw_settings(layout: bpy.types.UILayout, settings: MIBRIDGE_PG_settings, context: bpy.types.Context) -> None:
    # Panel draw callbacks must remain read-only: scene PropertyGroup writes here
    # can fail with "Writing to ID classes in this context is not allowed".
    layout.prop(settings, "project_path")
    suite = layout.box()
    suite.prop(settings, "mineimator_suite", icon="WORLD")
    if settings.mineimator_suite:
        suite.label(text="Full sky, ground and live environment controls", icon="CHECKMARK")
    tools = layout.box()
    tools.label(text="Tools and assets")
    preferences = _bridge_preferences(context)
    if preferences:
        tools.label(text="Configured in Edit > Preferences > Add-ons", icon="PREFERENCES")
        for prop in ("mineimator_path", "asset_pack_path", "mineways_path"):
            value = getattr(preferences, prop)
            valid = os.path.isdir(bpy.path.abspath(value)) if prop == "mineimator_path" and value else (
                os.path.isfile(bpy.path.abspath(value)) if value else False
            )
            row = tools.row()
            row.label(text=preferences.bl_rna.properties[prop].name)
            row.label(text="Set" if valid else "Not set", icon="CHECKMARK" if valid else "ERROR")
    else:
        tools.label(text="Set tool paths in Edit > Preferences > Add-ons", icon="INFO")
    categories = layout.box()
    categories.label(text="Include")
    for prop in (
        "import_characters", "import_items", "import_blocks", "import_models",
        "import_scenery", "import_primitives", "import_lights", "import_camera",
        "import_environment", "import_helpers",
    ):
        row = categories.row()
        row.enabled = not (prop == "import_environment" and settings.mineimator_suite)
        row.prop(settings, prop)
    outer = categories.row()
    outer.enabled = settings.import_characters
    outer.prop(settings, "outer_layers_3d", icon="MOD_SOLIDIFY")
    preferences = _bridge_preferences(context)
    if preferences:
        categories.prop(preferences, "outer_layers_3d_default", icon="PREFERENCES")
    if settings.outer_layers_3d:
        latest_name = str(context.scene.get("mi_bridge_last_import_collection", ""))
        latest = bpy.data.collections.get(latest_name)
        if latest and latest.get("mi_3d_outer_layers"):
            count = int(context.scene.get("mi_bridge_last_3d_outer_layer_count", 0))
            categories.label(text=f"Last import: {count} voxel-layer parts", icon="CHECKMARK")
        else:
            categories.label(text="Import Scene again to apply this setting", icon="INFO")
    layout.prop(settings, "use_mcprep")
    layout.prop(settings, "remove_startup_cube")
    row = layout.row(align=True)
    row.operator("mibridge.preflight", icon="CHECKMARK")
    row.operator("mibridge.import_scene", icon="IMPORT")


class MIBRIDGE_PT_panel(Panel):
    bl_label = "Project Properties"
    bl_idname = "MIBRIDGE_PT_panel"
    bl_order = 0
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        self.layout.label(text="Mine-imator project configuration", icon="SETTINGS")


class MIBRIDGE_PT_project_settings(Panel):
    bl_label = "Project Settings"
    bl_idname = "MIBRIDGE_PT_project_settings"
    bl_order = 0
    bl_parent_id = "MIBRIDGE_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"

    def draw(self, context):
        _draw_settings(self.layout, context.scene.mi_bridge, context)


class MIBRIDGE_PT_import_options(Panel):
    bl_label = "Pose, Rigging and Animation"
    bl_idname = "MIBRIDGE_PT_import_options"
    bl_parent_id = "MIBRIDGE_PT_project_settings"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        settings = context.scene.mi_bridge
        scene = context.scene
        layout = self.layout
        layout.prop(settings, "mi_version")
        layout.prop(settings, "frame")
        layout.prop(settings, "animation")
        row = layout.row()
        row.enabled = settings.animation
        row.prop(settings, "anim_step")

        layout.separator()
        layout.prop(settings, "rig")
        column = layout.column()
        column.enabled = settings.rig
        column.prop(settings, "bend_weights")
        row = column.row()
        row.prop(settings, "ik")
        sub = row.row()
        sub.enabled = settings.ik
        sub.prop(settings, "ik_keep_pose")
        layout.separator()
        layout.prop(settings, "unit_scale")
        layout.prop(settings, "import_hidden")
        layout.prop(settings, "pack_textures")
        layout.prop(settings, "merge_vertices")
        layout.prop(settings, "depth_masks")
        layout.prop(settings, "standard_view")


class MIBRIDGE_PT_environment(Panel):
    bl_label = "Environment"
    bl_idname = "MIBRIDGE_PT_environment"
    bl_order = 3
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_parent_id = "MIBRIDGE_PT_panel"

    @classmethod
    def poll(cls, context):
        return hasattr(context.scene, "mi_environment") and context.scene.mi_environment.active

    def draw(self, context):
        env = context.scene.mi_environment
        layout = self.layout
        layout.label(text=f"Active: {env.suite_id}", icon="WORLD")
        row = layout.row(align=True)
        row.prop(env, "time_hours", text="Time of day", slider=True)
        row.prop(env, "sky_rotation", text="Sky rotation")
        controls = layout.row(align=True)
        controls.operator("mibridge.apply_environment", icon="CHECKMARK")
        controls.operator("mibridge.reload_environment", icon="FILE_REFRESH", text="Reload Imported")


class MIBRIDGE_PT_environment_sunlight(Panel):
    bl_label = "Sunlight"
    bl_parent_id = "MIBRIDGE_PT_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        env = context.scene.mi_environment
        self.layout.label(text="Position: Time of day + Sky rotation above", icon="INFO")
        self.layout.prop(env, "sunlight_angle", text="Shadow softness")
        self.layout.prop(env, "sunlight_strength", text="Directional strength")
        self.layout.prop(env, "sunlight_color")


class MIBRIDGE_PT_environment_sky(Panel):
    bl_label = "Sky background"
    bl_parent_id = "MIBRIDGE_PT_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"

    def draw(self, context):
        env = context.scene.mi_environment
        layout = self.layout
        layout.prop(env, "sky_mode", expand=True)
        if env.sky_mode == "CUSTOM":
            layout.prop(env, "background_image")
            layout.prop(env, "background_type")
            layout.prop(env, "background_stretch")
            layout.prop(env, "background_rotation")
            if env.background_type == "BOX":
                layout.prop(env, "background_box_mapped")
        layout.separator()
        layout.prop(env, "sun_texture")
        row = layout.row(align=True)
        row.prop(env, "sun_angle", text="Texture rotation")
        row.prop(env, "sun_size")
        layout.prop(env, "moon_texture")
        layout.prop(env, "moon_phase")
        row = layout.row(align=True)
        row.prop(env, "moon_angle")
        row.prop(env, "moon_size")


class MIBRIDGE_PT_environment_clouds(Panel):
    bl_label = "Clouds"
    bl_parent_id = "MIBRIDGE_PT_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw_header(self, context):
        self.layout.prop(context.scene.mi_environment, "clouds_show", text="")

    def draw(self, context):
        env = context.scene.mi_environment
        layout = self.layout
        layout.enabled = env.clouds_show
        layout.prop(env, "clouds_mode", expand=True)
        layout.prop(env, "clouds_texture")
        layout.prop(env, "clouds_speed")
        layout.label(text="Speed is preserved; environment remains static", icon="INFO")
        for prop in ("clouds_offset", "clouds_height", "clouds_size", "clouds_thickness"):
            layout.prop(env, prop)


class MIBRIDGE_PT_environment_ground(Panel):
    bl_label = "Ground and biome"
    bl_parent_id = "MIBRIDGE_PT_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"

    def draw_header(self, context):
        self.layout.prop(context.scene.mi_environment, "ground_show", text="")

    def draw(self, context):
        env = context.scene.mi_environment
        layout = self.layout
        layout.prop(env, "ground_texture")
        layout.prop(env, "biome")
        if env.biome == "custom":
            box = layout.box()
            box.label(text="Biome colors")
            for prop in ("grass_color", "foliage_color", "water_color"):
                box.prop(env, prop)
            leaves = layout.box()
            leaves.label(text="Leaf colors")
            for prop in ("leaves_oak_color", "leaves_spruce_color", "leaves_birch_color", "leaves_jungle_color", "leaves_acacia_color", "leaves_dark_oak_color", "leaves_mangrove_color"):
                leaves.prop(env, prop)


class MIBRIDGE_PT_environment_colors(Panel):
    bl_label = "Scene colors"
    bl_parent_id = "MIBRIDGE_PT_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        env = context.scene.mi_environment
        for prop in ("sky_color", "sky_clouds_color", "sunlight_color", "ambient_color", "night_color"):
            self.layout.prop(env, prop)
        self.layout.prop(env, "twilight")


class MIBRIDGE_PT_environment_fog(Panel):
    bl_label = "Fog"
    bl_parent_id = "MIBRIDGE_PT_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw_header(self, context):
        self.layout.prop(context.scene.mi_environment, "fog_show", text="")

    def draw(self, context):
        env = context.scene.mi_environment
        layout = self.layout
        layout.enabled = env.fog_show
        layout.prop(env, "fog_sky")
        layout.prop(env, "fog_color_custom")
        if env.fog_color_custom:
            layout.prop(env, "fog_color")
        layout.prop(env, "fog_object_color_custom")
        if env.fog_object_color_custom:
            layout.prop(env, "fog_object_color")
        for prop in ("fog_distance", "fog_size", "fog_height"):
            layout.prop(env, prop)


class MIBRIDGE_PT_environment_wind(Panel):
    bl_label = "Wind and texture motion"
    bl_parent_id = "MIBRIDGE_PT_environment"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw_header(self, context):
        self.layout.prop(context.scene.mi_environment, "wind", text="")

    def draw(self, context):
        env = context.scene.mi_environment
        layout = self.layout
        layout.label(text="Stored static values — no animation", icon="INFO")
        column = layout.column()
        column.enabled = env.wind
        for prop in ("wind_speed", "wind_strength", "wind_direction", "wind_directional_speed", "wind_directional_strength"):
            column.prop(env, prop)
        layout.prop(env, "texture_animation_speed")



class MIBRIDGE_PT_project_timing(Panel):
    bl_label = "Project timing"
    bl_idname = "MIBRIDGE_PT_project_timing"
    bl_parent_id = "MIBRIDGE_PT_project_settings"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        scene = context.scene
        layout = self.layout
        source_tempo = scene.get("mi_project_tempo")
        if source_tempo is None:
            layout.label(text="Import a Mine-imator project to detect its tempo.", icon="INFO")
        else:
            detected = float(scene.get("mi_project_file_tempo", source_tempo))
            layout.label(text=f"Detected project tempo: {detected:g} FPS", icon="TIME")
            selected = float(scene.mi_bridge.project_tempo)
            if abs(selected - detected) > 0.001:
                notice = layout.box()
                notice.label(text=f"Project uses {detected:g} FPS; setting is {selected:g} FPS.", icon="INFO")
                notice.label(text="Adjust Project tempo manually before importing again.")
        layout.prop(scene.mi_bridge, "project_tempo", text="Project tempo")
        layout.label(text="Default is 24 FPS. The detected project tempo is shown above.")



class MIBRIDGE_PT_render_settings(Panel):
    bl_label = "Render Settings"
    bl_idname = "MIBRIDGE_PT_render_settings"
    bl_order = 1
    bl_parent_id = "MIBRIDGE_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"

    def draw(self, context):
        scene = context.scene
        render = scene.render
        layout = self.layout
        layout.label(text="Output dimensions", icon="IMAGE")
        row = layout.row(align=True)
        row.prop(render, "resolution_x", text="Width")
        row.prop(render, "resolution_y", text="Height")
        layout.prop(render, "resolution_percentage", text="Scale")
        layout.label(text=f"Effective: {round(render.resolution_x * render.resolution_percentage / 100)} × {round(render.resolution_y * render.resolution_percentage / 100)} px")
        layout.separator()
        layout.label(text="Blender output", icon="RENDER_STILL")
        layout.prop(scene.mi_bridge, "scene_fps", text="Blender FPS")
        layout.label(text=f"Render output: {render.fps / max(render.fps_base, 0.001):g} FPS")
        layout.prop(render.image_settings, "file_format", text="Format")
        layout.prop(render, "film_transparent", text="Transparent background")
        if scene.render.engine == "CYCLES" and hasattr(scene, "cycles"):
            layout.prop(scene.cycles, "samples", text="Render samples")


class MIBRIDGE_PT_library(Panel):
    bl_label = "Library"
    bl_idname = "MIBRIDGE_PT_library"
    bl_order = 2
    bl_parent_id = "MIBRIDGE_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        layout.label(text="Imported project collections", icon="OUTLINER_COLLECTION")
        collections = [c for c in bpy.data.collections if c.get("mi_bridge_category") or c.name.startswith("MI ")]
        if not collections:
            layout.label(text="Import a Mine-imator project to populate the library.", icon="INFO")
            return
        for collection in sorted(collections, key=lambda item: item.name.lower()):
            row = layout.row(align=True)
            row.label(text=collection.name, icon="OUTLINER_COLLECTION")
            row.label(text=str(len(collection.all_objects)))


class MIBRIDGE_PT_resources(Panel):
    bl_label = "Resource"
    bl_idname = "MIBRIDGE_PT_resources"
    bl_order = 4
    bl_parent_id = "MIBRIDGE_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"

    def draw(self, context):
        layout = self.layout
        prefs = context.preferences.addons.get(__package__)
        if prefs:
            addon = prefs.preferences
            layout.label(text="Mine-imator and Minecraft resource locations", icon="FILE_FOLDER")
            layout.prop(addon, "mineimator_path")
            layout.prop(addon, "asset_pack_path")
            layout.prop(addon, "mineways_path")
        else:
            layout.label(text="Add-on resource paths are unavailable.", icon="INFO")
        scene = context.scene
        version = scene.get("mi_minecraft_resources_version")
        if version:
            layout.label(text=f"Imported Minecraft resources: {version}", icon="PACKAGE")
        else:
            layout.label(text="Minecraft resource version appears after import.", icon="INFO")


CAMERA_PROPERTY_GROUPS = (
    ("Camera size", None, (
        "CAM_SIZE_USE_PROJECT", "CAM_WIDTH", "CAM_HEIGHT", "CAM_SIZE_KEEP_ASPECT_RATIO",
    )),
    ("Field of view", None, ("CAM_FOV",)),
    ("Aperture settings", None, ("CAM_BLADE_AMOUNT", "CAM_BLADE_ANGLE")),
    ("Light management", "CAM_LIGHT_MANAGEMENT", (
        "CAM_TONEMAPPER", "CAM_EXPOSURE", "CAM_GAMMA",
    )),
    ("Rotate around point", "CAM_ROTATE", (
        "CAM_ROTATE_ANGLE_XY", "CAM_ROTATE_ANGLE_Z", "CAM_ROTATE_DISTANCE",
    )),
    ("Camera shake", "CAM_SHAKE", (
        "CAM_SHAKE_MODE", "CAM_SHAKE_STRENGTH_X", "CAM_SHAKE_STRENGTH_Y",
        "CAM_SHAKE_STRENGTH_Z", "CAM_SHAKE_SPEED_X", "CAM_SHAKE_SPEED_Y",
        "CAM_SHAKE_SPEED_Z",
    )),
    ("Depth of field", "CAM_DOF", (
        "CAM_DOF_DEPTH", "CAM_DOF_RANGE", "CAM_DOF_FADE_SIZE", "CAM_DOF_BLUR_SIZE",
        "CAM_DOF_BLUR_RATIO", "CAM_DOF_BIAS", "CAM_DOF_THRESHOLD", "CAM_DOF_GAIN",
        "CAM_DOF_FRINGE", "CAM_DOF_FRINGE_ANGLE_RED", "CAM_DOF_FRINGE_ANGLE_GREEN",
        "CAM_DOF_FRINGE_ANGLE_BLUE", "CAM_DOF_FRINGE_RED", "CAM_DOF_FRINGE_GREEN",
        "CAM_DOF_FRINGE_BLUE",
    )),
    ("Bloom", "CAM_BLOOM", (
        "CAM_BLOOM_THRESHOLD", "CAM_BLOOM_INTENSITY", "CAM_BLOOM_RADIUS",
        "CAM_BLOOM_RATIO", "CAM_BLOOM_BLEND",
    )),
    ("Lens dirt", "CAM_LENS_DIRT", (
        "CAM_LENS_DIRT_BLOOM", "CAM_LENS_DIRT_GLOW", "CAM_LENS_DIRT_RADIUS",
        "CAM_LENS_DIRT_INTENSITY", "CAM_LENS_DIRT_POWER",
    )),
    ("Color correction", "CAM_COLOR_CORRECTION", (
        "CAM_CONTRAST", "CAM_BRIGHTNESS", "CAM_SATURATION", "CAM_VIBRANCE",
        "CAM_COLOR_BURN",
    )),
    ("Film grain", "CAM_GRAIN", (
        "CAM_GRAIN_STRENGTH", "CAM_GRAIN_SATURATION", "CAM_GRAIN_SIZE",
    )),
    ("Vignette", "CAM_VIGNETTE", (
        "CAM_VIGNETTE_RADIUS", "CAM_VIGNETTE_SOFTNESS", "CAM_VIGNETTE_STRENGTH",
        "CAM_VIGNETTE_COLOR",
    )),
    ("Chromatic aberration", "CAM_CA", (
        "CAM_CA_BLUR_AMOUNT", "CAM_CA_DISTORT_CHANNELS", "CAM_CA_RED_OFFSET",
        "CAM_CA_GREEN_OFFSET", "CAM_CA_BLUE_OFFSET",
    )),
    ("Distort", "CAM_DISTORT", (
        "CAM_DISTORT_REPEAT", "CAM_DISTORT_ZOOM_AMOUNT", "CAM_DISTORT_AMOUNT",
    )),
)

CAMERA_PROPERTY_LABELS = {
    "CAM_SIZE_USE_PROJECT": "Use project settings",
    "CAM_SIZE_KEEP_ASPECT_RATIO": "Keep aspect ratio",
    "CAM_WIDTH": "Width",
    "CAM_HEIGHT": "Height",
    "CAM_FOV": "Field of view",
    "CAM_BLADE_AMOUNT": "Blade amount",
    "CAM_BLADE_ANGLE": "Blade angle",
    "CAM_TONEMAPPER": "Tonemapper",
    "CAM_EXPOSURE": "Exposure",
    "CAM_GAMMA": "Gamma",
    "CAM_ROTATE_ANGLE_XY": "XY angle",
    "CAM_ROTATE_ANGLE_Z": "Z angle",
    "CAM_ROTATE_DISTANCE": "Distance",
    "CAM_SHAKE_MODE": "Mode (0 rotational / 1 positional)",
    "CAM_SHAKE_STRENGTH_X": "Strength X",
    "CAM_SHAKE_STRENGTH_Y": "Strength Y",
    "CAM_SHAKE_STRENGTH_Z": "Strength Z",
    "CAM_SHAKE_SPEED_X": "Speed X",
    "CAM_SHAKE_SPEED_Y": "Speed Y",
    "CAM_SHAKE_SPEED_Z": "Speed Z",
    "CAM_DOF_DEPTH": "Depth",
    "CAM_DOF_RANGE": "Range",
    "CAM_DOF_FADE_SIZE": "Fade size",
    "CAM_DOF_BLUR_SIZE": "Blur size",
    "CAM_DOF_BLUR_RATIO": "Blur ratio",
    "CAM_DOF_BIAS": "Bias",
    "CAM_DOF_THRESHOLD": "Threshold",
    "CAM_DOF_GAIN": "Gain",
    "CAM_DOF_FRINGE": "Fringe",
    "CAM_DOF_FRINGE_ANGLE_RED": "Red angle",
    "CAM_DOF_FRINGE_ANGLE_GREEN": "Green angle",
    "CAM_DOF_FRINGE_ANGLE_BLUE": "Blue angle",
    "CAM_DOF_FRINGE_RED": "Red offset",
    "CAM_DOF_FRINGE_GREEN": "Green offset",
    "CAM_DOF_FRINGE_BLUE": "Blue offset",
    "CAM_BLOOM_THRESHOLD": "Threshold",
    "CAM_BLOOM_INTENSITY": "Intensity",
    "CAM_BLOOM_RADIUS": "Radius",
    "CAM_BLOOM_RATIO": "Ratio",
    "CAM_BLOOM_BLEND": "Blend color",
    "CAM_LENS_DIRT_BLOOM": "Affected by bloom",
    "CAM_LENS_DIRT_GLOW": "Affected by glow",
    "CAM_LENS_DIRT_RADIUS": "Radius",
    "CAM_LENS_DIRT_INTENSITY": "Intensity",
    "CAM_LENS_DIRT_POWER": "Power",
    "CAM_CONTRAST": "Contrast",
    "CAM_BRIGHTNESS": "Brightness",
    "CAM_SATURATION": "Saturation",
    "CAM_VIBRANCE": "Vibrance",
    "CAM_COLOR_BURN": "Color burn",
    "CAM_GRAIN_STRENGTH": "Strength",
    "CAM_GRAIN_SATURATION": "Saturation",
    "CAM_GRAIN_SIZE": "Size",
    "CAM_VIGNETTE_RADIUS": "Radius",
    "CAM_VIGNETTE_SOFTNESS": "Softness",
    "CAM_VIGNETTE_STRENGTH": "Strength",
    "CAM_VIGNETTE_COLOR": "Color",
    "CAM_CA_BLUR_AMOUNT": "Blur amount",
    "CAM_CA_DISTORT_CHANNELS": "Distort channels",
    "CAM_CA_RED_OFFSET": "Red offset",
    "CAM_CA_GREEN_OFFSET": "Green offset",
    "CAM_CA_BLUE_OFFSET": "Blue offset",
    "CAM_DISTORT_REPEAT": "Repeat",
    "CAM_DISTORT_ZOOM_AMOUNT": "Zoom amount",
    "CAM_DISTORT_AMOUNT": "Amount",
}


class MIBRIDGE_PT_camera(Panel):
    bl_label = "Camera Properties"
    bl_idname = "MIBRIDGE_PT_camera"
    bl_order = 1
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Bridge"

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and obj.type == "CAMERA"

    def draw(self, context):
        camera = context.active_object.data
        layout = self.layout
        layout.label(text=camera.name, icon="CAMERA_DATA")
        if not camera.get("mi_source_timeline_id"):
            layout.label(text="Select a camera imported from a Mine-imator project.", icon="INFO")
            return

        layout.label(text="Mine-imator camera properties", icon="CAMERA_DATA")
        layout.label(text=str(camera.get("mi_source_timeline_name", "Camera")))
        for title, enabled_key, property_keys in CAMERA_PROPERTY_GROUPS:
            box = layout.box()
            row = box.row(align=True)
            row.label(text=title)
            enabled_property = "mi_cam_" + enabled_key if enabled_key else None
            if enabled_property and enabled_property in camera:
                row.prop(camera, f'["{enabled_property}"]', text="")
                expanded = bool(camera.get(enabled_property, False))
            else:
                expanded = True

            if not expanded:
                continue
            for source_key in property_keys:
                property_name = "mi_cam_" + source_key
                if property_name not in camera:
                    continue
                label = CAMERA_PROPERTY_LABELS.get(
                    source_key, source_key.removeprefix("CAM_").replace("_", " ").title()
                )
                box.prop(camera, f'["{property_name}"]', text=label)

        if "mi_cam_CAM_LENS_DIRT" in camera and camera.get("mi_cam_CAM_LENS_DIRT"):
            layout.label(text="Lens dirt texture reference is retained in the source timeline; texture relinking is not yet exposed.", icon="INFO")
        layout.separator()
        layout.label(text="Source values are stored on this camera and keyframed on import.", icon="KEYFRAME")
        if camera.get("mi_cam_CAM_DOF", False):
            layout.label(text="Mine-imator DOF is preserved; Blender DOF is disabled to prevent incorrect heavy blur.", icon="INFO")
        layout.label(text="Post-processing remains a Blender approximation, not pixel-identical shader parity.", icon="INFO")


def _menu_import(self, _context):
    self.layout.operator(MIBRIDGE_OT_import_file.bl_idname, text="Mine-imator (.miproject/.miobject/.mimodel)")


CLASSES = (
    MIBRIDGE_AddonPreferences,
    MIBRIDGE_PG_environment,
    MIBRIDGE_PG_settings,
    MIBRIDGE_OT_preflight,
    MIBRIDGE_OT_import_scene,
    MIBRIDGE_OT_import_file,
    MIBRIDGE_OT_reload_environment,
    MIBRIDGE_OT_apply_environment,
    MIBRIDGE_PT_panel,
    MIBRIDGE_PT_project_settings,
    MIBRIDGE_PT_import_options,
    MIBRIDGE_PT_project_timing,
    MIBRIDGE_PT_environment,
    MIBRIDGE_PT_environment_sunlight,
    MIBRIDGE_PT_environment_sky,
    MIBRIDGE_PT_environment_clouds,
    MIBRIDGE_PT_environment_ground,
    MIBRIDGE_PT_environment_colors,
    MIBRIDGE_PT_environment_fog,
    MIBRIDGE_PT_environment_wind,
    MIBRIDGE_PT_render_settings,
    MIBRIDGE_PT_library,
    MIBRIDGE_PT_resources,
    MIBRIDGE_PT_camera,
)


# Drag and drop of Mine-imator files into the 3D viewport or Outliner (Blender 4.1+)
if hasattr(bpy.types, "FileHandler"):
    class MIBRIDGE_FH_import(bpy.types.FileHandler):
        bl_idname = "MIBRIDGE_FH_import"
        bl_label = "Mine-imator"
        bl_import_operator = "import_scene.mineimator_project"
        bl_file_extensions = ";".join(IMPORT_EXTENSIONS)

        @classmethod
        def poll_drop(cls, context):
            return context.area is not None and context.area.type in ("VIEW_3D", "OUTLINER")

    CLASSES = CLASSES + (MIBRIDGE_FH_import,)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mi_bridge = PointerProperty(type=MIBRIDGE_PG_settings)
    bpy.types.Scene.mi_environment = PointerProperty(type=MIBRIDGE_PG_environment)
    bpy.types.TOPBAR_MT_file_import.append(_menu_import)
    render_export.register()
    from .mi_tools.blender import model_tools
    model_tools.register()


def unregister():
    from .mi_tools.blender import model_tools
    model_tools.unregister()
    render_export.unregister()
    bpy.types.TOPBAR_MT_file_import.remove(_menu_import)
    del bpy.types.Scene.mi_bridge
    del bpy.types.Scene.mi_environment
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
