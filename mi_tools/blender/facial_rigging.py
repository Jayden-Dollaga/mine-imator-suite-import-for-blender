"""Blender integration and UI for Mine-imator Facial Rigging (separate from MI_FaceCamera)."""

from __future__ import annotations

import json

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy.types import Operator, Panel, PropertyGroup

from ..features.facial_rigging import (
    build_facial_rig_spec,
    detect_facial_parts,
    validate_facial_rig,
)
from . import model_sync


UNIT_SCALE = model_sync.UNIT_SCALE


def _mi_to_blender_point(pt) -> tuple[float, float, float]:
    return (float(pt[0]) * UNIT_SCALE, -float(pt[1]) * UNIT_SCALE, float(pt[2]) * UNIT_SCALE)


def _parse_facial_assignments(raw: str) -> dict[str, str]:
    text = (raw or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        data = json.loads(text)
        if isinstance(data, dict):
            return {str(k).strip(): str(v).strip().lower() for k, v in data.items() if str(k).strip() and str(v).strip()}
    out: dict[str, str] = {}
    for entry in text.split(","):
        if "=" in entry:
            k, v = entry.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip().lower()
    return out


def _find_facial_rig_object(model_uid: str):
    for obj in bpy.data.objects:
        if obj.get("mi_face_rig_uid") == model_uid and getattr(obj, "type", None) == "ARMATURE":
            return obj
    return None


def _bind_facial_shapes(model_uid: str, arm_obj, spec) -> int:
    bound = 0
    for obj in bpy.data.objects:
        if obj.get("mi_model_uid") != model_uid or obj.get("mi_model_role") != "shape":
            continue
        part_name = obj.get("mi_part_name", "")
        bone_name = spec.part_to_bone.get(part_name)
        if not bone_name:
            continue

        for mod in list(getattr(obj, "modifiers", ())):
            if getattr(mod, "name", "").startswith("MI_FaceRig"):
                obj.modifiers.remove(mod)

        if hasattr(obj, "vertex_groups"):
            vg = obj.vertex_groups.get(bone_name) or obj.vertex_groups.new(name=bone_name)
            n_verts = len(getattr(obj.data, "vertices", ()))
            if n_verts > 0:
                vg.add(list(range(n_verts)), 1.0, "REPLACE")

        if hasattr(obj, "modifiers"):
            mod = obj.modifiers.new("MI_FaceRig", "ARMATURE")
            mod.object = arm_obj
        bound += 1
    return bound


def generate_facial_rig_in_blender(context, document, session, facial_settings):
    """Create or update a dedicated Facial Rig Armature for the active ModelDocument."""
    model_uid = model_sync.ensure_model_uid(session)
    assignments = _parse_facial_assignments(getattr(facial_settings, "custom_assignments", ""))
    spec = build_facial_rig_spec(
        document,
        head_part=getattr(facial_settings, "head_part", ""),
        mouth_part=getattr(facial_settings, "mouth_part", ""),
        custom_assignments=assignments,
        generate_eye_aim=bool(getattr(facial_settings, "generate_eye_aim", True)),
        preserve_pivots=bool(getattr(facial_settings, "preserve_pivots", True)),
        preserve_transforms=bool(getattr(facial_settings, "preserve_transforms", True)),
    )
    if not spec.bones:
        raise ValueError(spec.limitations[0] if spec.limitations else "No facial parts found to rig")
    errors = validate_facial_rig(spec)
    if errors:
        raise ValueError("; ".join(errors))

    coll = model_sync._ensure_collection(context)
    arm_obj = _find_facial_rig_object(model_uid)
    arm_name = f"{document.name or 'MI Model'}_FaceRig"

    if arm_obj is None:
        arm_data = bpy.data.armatures.new(arm_name)
        arm_data.display_type = "STICK"
        arm_obj = bpy.data.objects.new(arm_name, arm_data)
        arm_obj["mi_face_rig_uid"] = model_uid
    else:
        arm_obj.name = arm_name
        arm_data = arm_obj.data
        arm_data.name = arm_name

    arm_obj.show_in_front = True
    model_sync._link_to_collection(arm_obj, coll)

    root_obj, _parts, _shapes = model_sync._find_session_objects(model_uid)
    if root_obj is not None and arm_obj.parent != root_obj:
        arm_obj.parent = root_obj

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
            eb["mi_facial_role"] = bone.role
            eb["mi_is_control"] = bone.is_control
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

    # Wire independent left/right eye-aim constraints in Pose Mode
    pose = getattr(arm_obj, "pose", None)
    pose_bones = getattr(pose, "bones", None) if pose is not None else None
    if pose_bones is not None:
        for bone in spec.bones:
            if not bone.aim_target:
                continue
            pb = pose_bones.get(bone.name) if hasattr(pose_bones, "get") else None
            if pb is None or not hasattr(pb, "constraints"):
                continue
            for c in list(pb.constraints):
                if getattr(c, "name", "").startswith("MI_EyeAim"):
                    pb.constraints.remove(c)
            c = pb.constraints.new("DAMPED_TRACK")
            c.name = "MI_EyeAim"
            c.target = arm_obj
            c.subtarget = bone.aim_target
            c.track_axis = "TRACK_Y"

    bound = _bind_facial_shapes(model_uid, arm_obj, spec)
    return arm_obj, spec, bound


def remove_facial_rig_from_blender(model_uid: str) -> bool:
    """Remove the generated Facial Rig Armature and MI_FaceRig modifiers without touching MI_FaceCamera."""
    for obj in bpy.data.objects:
        if obj.get("mi_model_uid") == model_uid and obj.get("mi_model_role") == "shape":
            for mod in list(getattr(obj, "modifiers", ())):
                if getattr(mod, "name", "").startswith("MI_FaceRig"):
                    obj.modifiers.remove(mod)

    arm_obj = _find_facial_rig_object(model_uid)
    if arm_obj is None:
        return False
    arm_data = getattr(arm_obj, "data", None)
    bpy.data.objects.remove(arm_obj, do_unlink=True)
    if arm_data is not None and getattr(arm_data, "users", 0) == 0 and hasattr(bpy.data, "armatures"):
        bpy.data.armatures.remove(arm_data)
    return True


class MIFacialRigSettings(PropertyGroup):
    head_part: StringProperty(
        name="Head Part",
        description="Optional head part name to anchor the facial rig (auto-detected if blank)",
        default="",
    )
    mouth_part: StringProperty(
        name="Mouth Part",
        description="Optional part name to assign as the mouth control target",
        default="",
    )
    custom_assignments: StringProperty(
        name="Facial Part Assignments",
        description="Comma-separated Part=role pairs (roles: eye_l, eye_r, pupil_l, pupil_r, eyelid_l, eyelid_r, eyebrow_l, eyebrow_r, mouth, jaw)",
        default="",
    )
    generate_eye_aim: BoolProperty(
        name="Eye Aim Controls",
        description="Create independent Eye_Target.L / Eye_Target.R and Eye_LookAt bones",
        default=True,
    )
    preserve_pivots: BoolProperty(name="Preserve Pivots", default=True)
    preserve_transforms: BoolProperty(name="Preserve Transforms", default=True)
    status: StringProperty(default="Ready for facial rigging")


class MIFacial_OT_detect(Operator):
    bl_idname = "mi_facial.detect"
    bl_label = "Detect Facial Parts"
    bl_description = "Detect eye, pupil, eyelid, eyebrow, and mouth parts in the active .mimodel"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        from . import model_tools
        session = context.scene.mi_model_tools
        fs = context.scene.mi_facial_rigging
        try:
            document = model_tools._document(session)
            matches = detect_facial_parts(
                document,
                mouth_part=fs.mouth_part,
                custom_assignments=_parse_facial_assignments(fs.custom_assignments),
            )
            if matches:
                fs.status = "Facial: " + ", ".join(f"{k}({v})" for k, v in matches.items())
            else:
                fs.status = "No facial parts detected; add Facial Part Assignments"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIFacial_OT_generate(Operator):
    bl_idname = "mi_facial.generate"
    bl_label = "Generate / Rebuild Facial Rig"
    bl_description = "Create or update the dedicated Facial Rig Armature for the active .mimodel"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        from . import model_tools
        session = context.scene.mi_model_tools
        fs = context.scene.mi_facial_rigging
        try:
            document = model_tools._document(session)
            model_sync.sync_model_to_blender(context, document, session)
            arm_obj, spec, bound = generate_facial_rig_in_blender(context, document, session, fs)
            fs.status = f"{arm_obj.name}: {len(spec.bones)} bones, {bound} bound shapes"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIFacial_OT_validate(Operator):
    bl_idname = "mi_facial.validate"
    bl_label = "Validate Facial Rig"
    bl_description = "Validate the facial rig bone hierarchy and controls"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        from . import model_tools
        session = context.scene.mi_model_tools
        fs = context.scene.mi_facial_rigging
        try:
            document = model_tools._document(session)
            spec = build_facial_rig_spec(
                document,
                head_part=fs.head_part,
                mouth_part=fs.mouth_part,
                custom_assignments=_parse_facial_assignments(fs.custom_assignments),
                generate_eye_aim=fs.generate_eye_aim,
                preserve_pivots=fs.preserve_pivots,
                preserve_transforms=fs.preserve_transforms,
            )
            errors = validate_facial_rig(spec)
            if errors:
                fs.status = "Invalid: " + "; ".join(errors)
                self.report({"WARNING"}, fs.status)
            else:
                fs.status = f"Valid facial rig ({len(spec.bones)} bones)"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIFacial_OT_remove(Operator):
    bl_idname = "mi_facial.remove"
    bl_label = "Remove Facial Rig"
    bl_description = "Remove the generated Facial Rig Armature without touching body rig or MI_FaceCamera"

    @classmethod
    def poll(cls, context):
        return bool(getattr(context.scene.mi_model_tools, "model_uid", ""))

    def execute(self, context):
        session = context.scene.mi_model_tools
        fs = context.scene.mi_facial_rigging
        removed = remove_facial_rig_from_blender(session.model_uid)
        fs.status = "Removed facial rig" if removed else "No facial rig found"
        return {"FINISHED"}


class MIFacialRig_PT_panel(Panel):
    bl_label = "Facial Rigging"
    bl_idname = "MI_FACIAL_RIG_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Tools"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        fs = getattr(context.scene, "mi_facial_rigging", None)
        if fs is None:
            return
        layout.label(text=fs.status, icon="USER")
        layout.prop(fs, "head_part")
        layout.prop(fs, "mouth_part")
        layout.prop(fs, "custom_assignments")
        col = layout.column(align=True)
        col.prop(fs, "generate_eye_aim")
        col.prop(fs, "preserve_pivots")
        col.prop(fs, "preserve_transforms")
        layout.operator("mi_facial.detect", icon="VIEWZOOM")
        layout.operator("mi_facial.generate", text="Generate / Rebuild Facial Rig", icon="ARMATURE_DATA")
        row = layout.row(align=True)
        row.operator("mi_facial.validate", icon="CHECKMARK")
        row.operator("mi_facial.remove", icon="TRASH")


CLASSES = (
    MIFacialRigSettings,
    MIFacial_OT_detect,
    MIFacial_OT_generate,
    MIFacial_OT_validate,
    MIFacial_OT_remove,
    MIFacialRig_PT_panel,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mi_facial_rigging = bpy.props.PointerProperty(type=MIFacialRigSettings)


def unregister():
    if hasattr(bpy.types.Scene, "mi_facial_rigging"):
        del bpy.types.Scene.mi_facial_rigging
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
