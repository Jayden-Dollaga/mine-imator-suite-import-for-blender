"""Blender integration and UI for MI Auto Rigging."""

from __future__ import annotations

import json
import math

import bpy
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from ..features.rigging import (
    RIG_TYPES,
    build_rig_spec,
    detect_hierarchy,
    detect_humanoid_parts,
    validate_rig,
)
from . import model_sync


UNIT_SCALE = model_sync.UNIT_SCALE


def _mi_to_blender_point(pt) -> tuple[float, float, float]:
    return (float(pt[0]) * UNIT_SCALE, -float(pt[1]) * UNIT_SCALE, float(pt[2]) * UNIT_SCALE)


def _parse_bone_overrides(raw: str) -> dict[str, str]:
    text = (raw or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        data = json.loads(text)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if str(v).strip()}
    overrides: dict[str, str] = {}
    for entry in text.split(","):
        if "=" in entry:
            k, v = entry.split("=", 1)
            if k.strip() and v.strip():
                overrides[k.strip()] = v.strip()
    return overrides


def _parse_parent_overrides(raw: str) -> dict[str, str | None]:
    text = (raw or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        data = json.loads(text)
        if isinstance(data, dict):
            return {
                str(k).strip(): (str(v).strip() if v is not None and str(v).strip() else None)
                for k, v in data.items()
                if str(k).strip()
            }
    overrides: dict[str, str | None] = {}
    for entry in text.split(","):
        if "=" in entry:
            k, v = entry.split("=", 1)
            part = k.strip()
            parent = v.strip() or None
            if part:
                overrides[part] = parent
    return overrides


def _format_overrides(mapping: dict[str, str | None]) -> str:
    return ", ".join(f"{k}={v or ''}" for k, v in mapping.items())


def _find_rig_object(model_uid: str):
    for obj in bpy.data.objects:
        if obj.get("mi_rig_uid") == model_uid and getattr(obj, "type", None) == "ARMATURE":
            return obj
    return None


def _bind_shapes_to_armature(model_uid: str, document, arm_obj, spec) -> int:
    bound = 0
    parsed_model = document.model
    for obj in bpy.data.objects:
        if obj.get("mi_model_uid") != model_uid or obj.get("mi_model_role") != "shape":
            continue
        part_name = obj.get("mi_part_name", "")
        shape_idx = int(obj.get("mi_shape_index", -1))
        bone_name = spec.part_to_bone.get(part_name)
        if not bone_name:
            continue
        bend_bone_name = spec.part_to_bend_bone.get(part_name)

        # Remove previous MI AutoRig modifiers so regeneration is idempotent
        for mod in list(getattr(obj, "modifiers", ())):
            if getattr(mod, "name", "").startswith("MI_AutoRig"):
                obj.modifiers.remove(mod)

        vweights = None
        parsed_part = parsed_model.part_map.get(part_name)
        if bend_bone_name and parsed_part is not None and 0 <= shape_idx < len(parsed_part.shapes):
            parsed_shape = parsed_part.shapes[shape_idx]
            polys, tex_path = model_sync._build_shape_polys(
                parsed_shape,
                parsed_part,
                document.source_path,
                rig_mode=True,
            )
            mat = obj.data.materials[0] if getattr(obj.data, "materials", None) and len(obj.data.materials) > 0 else None
            _ok, vweights = model_sync._populate_mesh_from_polys(
                obj.data, polys, mat, return_weights=True
            )

        if hasattr(obj, "vertex_groups"):
            for existing_vg in list(obj.vertex_groups):
                if getattr(existing_vg, "name", "") in (bone_name, bend_bone_name):
                    obj.vertex_groups.remove(existing_vg)
            vg_main = obj.vertex_groups.new(name=bone_name)
            n_verts = len(getattr(obj.data, "vertices", ()))
            if vweights is not None and bend_bone_name and len(vweights) == n_verts:
                vg_bend = obj.vertex_groups.new(name=bend_bone_name)
                for idx, wt in enumerate(vweights):
                    w = min(max(float(wt), 0.0), 1.0)
                    if 1.0 - w > 1e-5:
                        vg_main.add([idx], 1.0 - w, "REPLACE")
                    if w > 1e-5:
                        vg_bend.add([idx], w, "REPLACE")
            elif n_verts > 0:
                vg_main.add(list(range(n_verts)), 1.0, "REPLACE")

        if hasattr(obj, "modifiers"):
            mod = obj.modifiers.new("MI_AutoRig", "ARMATURE")
            mod.object = arm_obj
        bound += 1
    return bound


def generate_rig_in_blender(context, document, session, rig_settings):
    """Create or update an Armature for the active ModelDocument without duplicating objects."""
    model_uid = model_sync.ensure_model_uid(session)
    overrides = _parse_bone_overrides(getattr(rig_settings, "custom_bone_names", ""))
    parent_overrides = _parse_parent_overrides(getattr(rig_settings, "custom_parents", ""))
    spec = build_rig_spec(
        document,
        rig_type=getattr(rig_settings, "rig_type", "HIERARCHY"),
        preserve_pivots=bool(getattr(rig_settings, "preserve_pivots", True)),
        preserve_transforms=bool(getattr(rig_settings, "preserve_transforms", True)),
        generate_controls=bool(getattr(rig_settings, "generate_controls", True)),
        bone_name_overrides=overrides,
        custom_parents=parent_overrides,
    )
    errors = validate_rig(spec)
    if errors:
        raise ValueError("; ".join(errors))

    coll = model_sync._ensure_collection(context)
    arm_obj = _find_rig_object(model_uid)
    arm_name = f"{document.name or 'MI Model'}_Rig"

    if arm_obj is None:
        arm_data = bpy.data.armatures.new(arm_name)
        arm_data.display_type = "STICK"
        arm_obj = bpy.data.objects.new(arm_name, arm_data)
        arm_obj["mi_rig_uid"] = model_uid
    else:
        arm_obj.name = arm_name
        arm_data = arm_obj.data
        arm_data.name = arm_name

    arm_obj["mi_rig_type"] = spec.rig_type
    arm_obj.show_in_front = True
    model_sync._link_to_collection(arm_obj, coll)

    root_obj, _parts, _shapes = model_sync._find_session_objects(model_uid)
    if root_obj is not None and arm_obj.parent != root_obj:
        arm_obj.parent = root_obj

    # Populate edit_bones safely with guaranteed mode/selection restoration
    view_layer = getattr(context, "view_layer", None)
    prev_active = view_layer.objects.active if view_layer is not None else None
    prev_mode = getattr(prev_active, "mode", "OBJECT") if prev_active is not None else "OBJECT"
    prev_hidden = arm_obj.hide_viewport
    has_mode_set = hasattr(bpy, "ops") and hasattr(bpy.ops, "object") and hasattr(bpy.ops.object, "mode_set")

    try:
        arm_obj.hide_viewport = False
        if view_layer is not None:
            view_layer.objects.active = arm_obj
        if has_mode_set:
            bpy.ops.object.mode_set(mode="EDIT")

        edit_bones = arm_data.edit_bones
        for eb in list(edit_bones):
            edit_bones.remove(eb)

        created_bones = {}
        for bone in spec.bones:
            eb = edit_bones.new(bone.name)
            eb.head = _mi_to_blender_point(bone.head_mi)
            eb.tail = _mi_to_blender_point(bone.tail_mi)
            eb["mi_part_name"] = bone.part_name
            eb["mi_is_bend"] = bone.is_bend
            eb["mi_is_control"] = bone.is_control
            eb["mi_rotation_deg"] = tuple(bone.rotation_deg)
            eb["mi_scale"] = tuple(bone.scale)
            created_bones[bone.name] = eb

        for bone in spec.bones:
            if bone.parent and bone.parent in created_bones:
                created_bones[bone.name].parent = created_bones[bone.parent]
                created_bones[bone.name].use_connect = False
    finally:
        if has_mode_set:
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass
        if view_layer is not None:
            view_layer.objects.active = prev_active
        if has_mode_set and prev_active is not None and prev_mode != "OBJECT":
            try:
                bpy.ops.object.mode_set(mode=prev_mode)
            except Exception:
                pass
        arm_obj.hide_viewport = prev_hidden

    # Apply pose transforms (bend angles and part scale) when preserve_transforms is enabled
    pose = getattr(arm_obj, "pose", None)
    pose_bones = getattr(pose, "bones", None) if pose is not None else None
    if pose_bones is not None and getattr(rig_settings, "preserve_transforms", True):
        for bone in spec.bones:
            pb = pose_bones.get(bone.name) if hasattr(pose_bones, "get") else None
            if pb is None:
                continue
            if bone.is_bend and any(abs(a) > 1e-6 for a in bone.bend_angle_deg):
                pb.rotation_mode = "XYZ"
                pb.rotation_euler = (
                    math.radians(-bone.bend_angle_deg[0]),
                    math.radians(bone.bend_angle_deg[1]),
                    math.radians(-bone.bend_angle_deg[2]),
                )

    bound = _bind_shapes_to_armature(model_uid, document, arm_obj, spec)
    return arm_obj, spec, bound


def remove_rig_from_blender(model_uid: str) -> bool:
    """Remove the generated Armature and its modifiers for a model session."""
    for obj in bpy.data.objects:
        if obj.get("mi_model_uid") == model_uid and obj.get("mi_model_role") == "shape":
            for mod in list(getattr(obj, "modifiers", ())):
                if getattr(mod, "name", "").startswith("MI_AutoRig"):
                    obj.modifiers.remove(mod)

    arm_obj = _find_rig_object(model_uid)
    if arm_obj is None:
        return False
    arm_data = getattr(arm_obj, "data", None)
    bpy.data.objects.remove(arm_obj, do_unlink=True)
    if arm_data is not None and getattr(arm_data, "users", 0) == 0 and hasattr(bpy.data, "armatures"):
        bpy.data.armatures.remove(arm_data)
    return True


class MIRiggingSettings(PropertyGroup):
    rig_type: EnumProperty(
        name="Rig Type",
        description="Automatic rigging strategy for the active Mine-imator model",
        items=(
            ("HIERARCHY", "Hierarchy Rig", "Generate bones directly from the Mine-imator part hierarchy"),
            ("HUMANOID", "Humanoid Rig", "Map recognized humanoid parts to canonical bone names while keeping custom parts"),
            ("CUSTOM", "Custom Rig", "Use custom bone name overrides while preserving hierarchy"),
            ("MODELBENCH", "Modelbench-Compatible", "Preserve exact Modelbench part hierarchy and bend pivot bones"),
        ),
        default="HIERARCHY",
    )
    preserve_pivots: BoolProperty(
        name="Preserve Pivots",
        description="Place bone heads at Mine-imator part pivot positions",
        default=True,
    )
    preserve_transforms: BoolProperty(
        name="Preserve Transforms",
        description="Retain Mine-imator part rotation and scale metadata",
        default=True,
    )
    generate_controls: BoolProperty(
        name="Generate Controls",
        description="Include root control and bend pivot bones",
        default=True,
    )
    custom_bone_names: StringProperty(
        name="Bone Name Overrides",
        description="Comma-separated Part=Bone pairs or JSON dict for Custom Rig mode",
        default="",
    )
    custom_parents: StringProperty(
        name="Parent Overrides",
        description="Comma-separated Part=Parent pairs (blank parent = root) or JSON dict for Custom Rig mode",
        default="",
    )
    status: StringProperty(default="Ready to rig active model")


class MIRig_OT_generate(Operator):
    bl_idname = "mi_rig.generate"
    bl_label = "Generate / Rebuild Rig"
    bl_description = "Generate or update the Blender Armature for the active .mimodel"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        from . import model_tools
        session = context.scene.mi_model_tools
        rig_settings = context.scene.mi_rigging
        try:
            document = model_tools._document(session)
            model_sync.sync_model_to_blender(context, document, session)
            arm_obj, spec, bound = generate_rig_in_blender(context, document, session, rig_settings)
            rig_settings.status = f"{arm_obj.name}: {len(spec.bones)} bones, {bound} bound shapes"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIRig_OT_detect_hierarchy(Operator):
    bl_idname = "mi_rig.detect_hierarchy"
    bl_label = "Detect Hierarchy"
    bl_description = "Inspect the Mine-imator part hierarchy of the active model"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        from . import model_tools
        session = context.scene.mi_model_tools
        rig_settings = context.scene.mi_rigging
        try:
            document = model_tools._document(session)
            tree = detect_hierarchy(document)
            roots = sum(1 for _n, parent, _d in tree if parent is None)
            rig_settings.status = f"Hierarchy: {len(tree)} parts ({roots} root)"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIRig_OT_detect_humanoid(Operator):
    bl_idname = "mi_rig.detect_humanoid"
    bl_label = "Detect Humanoid Parts"
    bl_description = "Detect standard humanoid body parts in the active model"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        from . import model_tools
        session = context.scene.mi_model_tools
        rig_settings = context.scene.mi_rigging
        try:
            document = model_tools._document(session)
            matches = detect_humanoid_parts(document)
            if matches:
                rig_settings.status = "Detected: " + ", ".join(f"{k}->{v}" for k, v in matches.items())
            else:
                rig_settings.status = "No standard humanoid parts detected (use Hierarchy Rig)"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIRig_OT_validate(Operator):
    bl_idname = "mi_rig.validate"
    bl_label = "Validate Rig"
    bl_description = "Validate bone uniqueness, hierarchy, and non-zero lengths"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        from . import model_tools
        session = context.scene.mi_model_tools
        rig_settings = context.scene.mi_rigging
        try:
            document = model_tools._document(session)
            spec = build_rig_spec(
                document,
                rig_type=rig_settings.rig_type,
                preserve_pivots=rig_settings.preserve_pivots,
                preserve_transforms=rig_settings.preserve_transforms,
                generate_controls=rig_settings.generate_controls,
                bone_name_overrides=_parse_bone_overrides(rig_settings.custom_bone_names),
                custom_parents=_parse_parent_overrides(rig_settings.custom_parents),
            )
            errors = validate_rig(spec)
            if errors:
                rig_settings.status = "Invalid: " + "; ".join(errors)
                self.report({"WARNING"}, rig_settings.status)
            else:
                rig_settings.status = f"Valid rig ({len(spec.bones)} bones)"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIRig_OT_set_custom_bone(Operator):
    bl_idname = "mi_rig.set_custom_bone"
    bl_label = "Set Active Part Rig Mapping"
    bl_description = "Assign a custom bone name and parent (blank = independent root) for the active part"

    bone_name: StringProperty(name="Bone Name", default="")
    parent_part: StringProperty(name="Parent Part (blank = root)", default="")

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.active_part)

    def invoke(self, context, _event):
        session = context.scene.mi_model_tools
        rig_settings = context.scene.mi_rigging
        part = session.active_part
        names = _parse_bone_overrides(rig_settings.custom_bone_names)
        parents = _parse_parent_overrides(rig_settings.custom_parents)
        self.bone_name = names.get(part, "")
        self.parent_part = parents.get(part) or ""
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        session = context.scene.mi_model_tools
        rig_settings = context.scene.mi_rigging
        part = session.active_part
        names = _parse_bone_overrides(rig_settings.custom_bone_names)
        parents = _parse_parent_overrides(rig_settings.custom_parents)
        if self.bone_name.strip():
            names[part] = self.bone_name.strip()
        else:
            names.pop(part, None)
        parents[part] = self.parent_part.strip() or None
        rig_settings.custom_bone_names = _format_overrides(names)
        rig_settings.custom_parents = _format_overrides(parents)
        rig_settings.status = f"Updated custom mapping for {part}"
        return {"FINISHED"}


class MIRig_OT_clear_custom_overrides(Operator):
    bl_idname = "mi_rig.clear_custom_overrides"
    bl_label = "Clear Custom Overrides"
    bl_description = "Clear all custom bone name and parent overrides"

    def execute(self, context):
        rig_settings = context.scene.mi_rigging
        rig_settings.custom_bone_names = ""
        rig_settings.custom_parents = ""
        rig_settings.status = "Cleared custom rig overrides"
        return {"FINISHED"}


class MIRig_OT_remove(Operator):
    bl_idname = "mi_rig.remove"
    bl_label = "Remove Generated Rig"
    bl_description = "Remove the generated Armature without deleting model geometry"

    @classmethod
    def poll(cls, context):
        return bool(getattr(context.scene.mi_model_tools, "model_uid", ""))

    def execute(self, context):
        session = context.scene.mi_model_tools
        rig_settings = context.scene.mi_rigging
        removed = remove_rig_from_blender(session.model_uid)
        rig_settings.status = "Removed generated rig" if removed else "No generated rig found"
        return {"FINISHED"}


class MIRigging_PT_panel(Panel):
    bl_label = "Rigging"
    bl_idname = "MI_RIGGING_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Tools"

    def draw(self, context):
        layout = self.layout
        rig_settings = getattr(context.scene, "mi_rigging", None)
        if rig_settings is None:
            return
        layout.label(text=rig_settings.status, icon="ARMATURE_DATA")
        layout.prop(rig_settings, "rig_type")
        col = layout.column(align=True)
        col.prop(rig_settings, "preserve_pivots")
        col.prop(rig_settings, "preserve_transforms")
        col.prop(rig_settings, "generate_controls")
        if rig_settings.rig_type == "CUSTOM":
            layout.prop(rig_settings, "custom_bone_names")
            layout.prop(rig_settings, "custom_parents")
            row = layout.row(align=True)
            row.operator("mi_rig.set_custom_bone", icon="BONE_DATA")
            row.operator("mi_rig.clear_custom_overrides", icon="X")

        row = layout.row(align=True)
        row.operator("mi_rig.detect_hierarchy", icon="OUTLINER")
        row.operator("mi_rig.detect_humanoid", icon="OUTLINER_OB_ARMATURE")

        layout.operator("mi_rig.generate", text="Generate / Rebuild Rig", icon="ARMATURE_DATA")
        row = layout.row(align=True)
        row.operator("mi_rig.validate", icon="CHECKMARK")
        row.operator("mi_rig.remove", icon="TRASH")


CLASSES = (
    MIRiggingSettings,
    MIRig_OT_generate,
    MIRig_OT_detect_hierarchy,
    MIRig_OT_detect_humanoid,
    MIRig_OT_validate,
    MIRig_OT_set_custom_bone,
    MIRig_OT_clear_custom_overrides,
    MIRig_OT_remove,
    MIRigging_PT_panel,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mi_rigging = bpy.props.PointerProperty(type=MIRiggingSettings)


def unregister():
    if hasattr(bpy.types.Scene, "mi_rigging"):
        del bpy.types.Scene.mi_rigging
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
