"""Blender UI and operators for editing native Mine-imator model documents."""

from __future__ import annotations

import json
import math
import bpy
from bpy.props import (
    BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty,
    IntProperty, StringProperty,
)
from bpy.types import Operator, Panel, PropertyGroup
from bpy_extras.io_utils import ExportHelper, ImportHelper

from ..features.models import ModelDocument
from . import facial_rigging
from . import model_sync
from . import performance
from . import rigging


_BEND_PART_ALIASES = {"top": "upper", "bottom": "lower"}
_VALID_BEND_AXES = ("X", "Y", "Z", "XY", "XZ", "YZ", "XYZ")
_DOC_CACHE: dict[str, tuple[str, ModelDocument]] = {}


def _document(session) -> ModelDocument:
    raw = session.document_json
    if not raw:
        raise ValueError("Open a .mimodel file first")
    key = getattr(session, "model_uid", "") or "__default__"
    cached = _DOC_CACHE.get(key)
    if cached is not None and cached[0] == raw:
        return cached[1]
    doc = ModelDocument.from_data(json.loads(raw), session.filepath or None)
    _DOC_CACHE[key] = (raw, doc)
    return doc


def _store(session, document: ModelDocument) -> None:
    raw = document.to_json()
    session.document_json = raw
    session.filepath = document.source_path or session.filepath
    key = getattr(session, "model_uid", "") or "__default__"
    _DOC_CACHE[key] = (raw, document)


def _normalize_bend_axis(axis_list) -> str:
    if isinstance(axis_list, str):
        axis_list = [axis_list]
    letters = []
    for axis in ("x", "y", "z"):
        if axis in (axis_list or ()):
            letters.append(axis.upper())
    joined = "".join(letters)
    return joined if joined in _VALID_BEND_AXES else "X"


def _normalize_bend_part(value: str | None) -> str:
    if not value:
        return "upper"
    mapped = _BEND_PART_ALIASES.get(value, value)
    if mapped in ("upper", "lower", "front", "back", "left", "right"):
        return mapped
    return "upper"


def _part_items(_self, context):
    session = context.scene.mi_model_tools
    try:
        document = _document(session)
        return [(name, name, "Select model part " + name) for name in document.part_names()] or [("", "(no parts)", "")]
    except Exception:
        return [("", "(no model loaded)", "")]


def _sync_editor(session):
    if not session.document_json:
        return
    try:
        document = _document(session)
        names = document.part_names()
        raw_doc = document.to_data()
        session.model_scale = raw_doc.get("scale", (1.0, 1.0, 1.0))
        if session.active_part not in names:
            session.active_part = names[0] if names else ""
        if not session.active_part:
            return
        part = document.get_part(session.active_part)
        session.part_position = part.get("position", (0.0, 0.0, 0.0))
        part_rot_deg = part.get("rotation", (0.0, 0.0, 0.0))
        session.part_rotation = tuple(math.radians(float(a)) for a in part_rot_deg)
        session.part_scale = part.get("scale", (1.0, 1.0, 1.0))
        session.part_visible = part.get("visible", True) is not False

        bend = part.get("bend") or {}
        session.bend_enabled = bool(bend)
        session.bend_part = _normalize_bend_part(bend.get("part"))
        session.bend_offset = float(bend.get("offset", 0.0))
        session.bend_size_custom = bend.get("size") is not None
        session.bend_size = float(bend.get("size") or 0.0)
        session.bend_axis = _normalize_bend_axis(bend.get("axis", ["x"]))

        shapes = part.get("shapes", [])
        if shapes:
            session.active_shape = min(max(session.active_shape, 0), len(shapes) - 1)
            shape = shapes[session.active_shape]
            session.shape_type = shape.get("type", "block")
            session.shape_from = shape.get("from", (-8.0, -8.0, -8.0))
            session.shape_to = shape.get("to", (8.0, 8.0, 8.0))
            session.shape_position = shape.get("position", (0.0, 0.0, 0.0))
            shape_rot_deg = shape.get("rotation", (0.0, 0.0, 0.0))
            session.shape_rotation = tuple(math.radians(float(a)) for a in shape_rot_deg)
            session.shape_scale = shape.get("scale", (1.0, 1.0, 1.0))
            session.shape_uv = shape.get("uv", (0.0, 0.0))
            session.shape_visible = shape.get("visible", True) is not False
            session.shape_texture_mirror = bool(shape.get("texture_mirror", False))
            session.shape_invert = bool(shape.get("invert", False))
            session.shape_hide_back = bool(shape.get("hide_back", shape.get("hide_backface", False)))
            session.shape_face_camera = bool(shape.get("face_camera", False))
            session.shape_is_3d = bool(shape.get("3d", False))
            session.shape_inflate = float(shape.get("inflate", 0.0) or 0.0)
            session.shape_bend = shape.get("bend", True) is not False
            texture = shape.get("texture", "")
            _effective_texture, size = document.effective_texture(session.active_part, session.active_shape)
        else:
            session.active_shape = 0
            session.shape_type = "block"
            session.shape_from = (-8.0, -8.0, -8.0)
            session.shape_to = (8.0, 8.0, 8.0)
            session.shape_position = (0.0, 0.0, 0.0)
            session.shape_rotation = (0.0, 0.0, 0.0)
            session.shape_scale = (1.0, 1.0, 1.0)
            session.shape_uv = (0.0, 0.0)
            session.shape_visible = True
            session.shape_texture_mirror = False
            session.shape_invert = False
            session.shape_hide_back = False
            session.shape_face_camera = False
            session.shape_is_3d = False
            session.shape_inflate = 0.0
            session.shape_bend = True
            texture = part.get("texture", "")
            _effective_texture, size = document.effective_texture(session.active_part)
        session.texture_path = texture or ""
        session.texture_width = float(size[0] if size else 64)
        session.texture_height = float(size[1] if size else 64)
    except Exception as exc:
        session.status = "Editor sync: " + str(exc)


class MIModelToolsSession(PropertyGroup):
    model_uid: StringProperty(options={"HIDDEN"})
    document_json: StringProperty(options={"HIDDEN"})
    filepath: StringProperty(subtype="FILE_PATH")
    model_scale: FloatVectorProperty(name="Model scale", size=3, default=(1, 1, 1), min=0.001, max=1000)
    active_part: EnumProperty(name="Active part", items=_part_items)
    active_shape: IntProperty(name="Shape index", default=0, min=0)
    status: StringProperty(default="Open a .mimodel file to begin")

    part_name: StringProperty(name="Part name", default="New Part")
    part_parent: StringProperty(name="Parent", default="")
    part_position: FloatVectorProperty(name="Position", size=3, default=(0, 0, 0), subtype="TRANSLATION")
    part_rotation: FloatVectorProperty(name="Rotation", size=3, default=(0, 0, 0), subtype="EULER")
    part_scale: FloatVectorProperty(name="Scale", size=3, default=(1, 1, 1), min=-1000, max=1000)
    part_visible: BoolProperty(name="Visible", default=True)

    shape_type: EnumProperty(name="Shape type", items=(("block", "Block", ""), ("plane", "Plane", "")), default="block")
    shape_from: FloatVectorProperty(name="From", size=3, default=(-8, -8, -8))
    shape_to: FloatVectorProperty(name="To", size=3, default=(8, 8, 8))
    shape_position: FloatVectorProperty(name="Position", size=3, default=(0, 0, 0), subtype="TRANSLATION")
    shape_rotation: FloatVectorProperty(name="Rotation", size=3, default=(0, 0, 0), subtype="EULER")
    shape_scale: FloatVectorProperty(name="Scale", size=3, default=(1, 1, 1), min=-1000, max=1000)
    shape_uv: FloatVectorProperty(name="UV origin", size=2, default=(0, 0))
    shape_visible: BoolProperty(name="Visible", default=True)
    shape_texture_mirror: BoolProperty(name="Mirror UV", default=False)
    shape_invert: BoolProperty(name="Invert Normals", default=False)
    shape_hide_back: BoolProperty(name="Hide Backfaces", default=False)
    shape_face_camera: BoolProperty(name="Face Camera", default=False)
    shape_is_3d: BoolProperty(name="3D Plane", default=False)
    shape_inflate: FloatProperty(name="Inflate", default=0.0)
    shape_bend: BoolProperty(name="Enable Bend", default=True)

    bend_enabled: BoolProperty(name="Enable bend", default=False)
    bend_part: EnumProperty(
        name="Bend side",
        items=tuple((v, v.title(), "") for v in ("upper", "lower", "front", "back", "left", "right")),
        default="upper",
    )
    bend_offset: FloatProperty(name="Offset", default=0.0)
    bend_size_custom: BoolProperty(name="Custom size", default=False)
    bend_size: FloatProperty(name="Size", default=0.0, min=0.0)
    bend_axis: EnumProperty(name="Axis", items=tuple((v, v, "") for v in _VALID_BEND_AXES), default="X")

    texture_target: EnumProperty(
        name="Apply to",
        items=(
            ("model", "Model", "Set the model-wide texture"),
            ("part", "Part", "Set a texture override on the selected part"),
            ("shape", "Shape", "Set a texture override on the selected shape"),
        ),
        default="shape",
    )
    texture_path: StringProperty(name="Texture", subtype="FILE_PATH")
    texture_width: FloatProperty(name="Texture width", default=64, min=1)
    texture_height: FloatProperty(name="Texture height", default=64, min=1)


class MIModel_OT_open(Operator, ImportHelper):
    bl_idname = "mi_model.open"
    bl_label = "Open Mine-imator Model"
    bl_description = "Load a native Mine-imator .mimodel document and build it in Blender"
    filename_ext = ".mimodel"
    filter_glob: StringProperty(default="*.mimodel", options={"HIDDEN"})

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = ModelDocument.load(self.filepath)
            # Allocate a fresh model_uid so opening another .mimodel does not overwrite existing scene models
            session.model_uid = ""
            model_sync.ensure_model_uid(session)
            session.filepath = document.source_path
            _store(session, document)
            session.active_part = document.part_names()[0] if document.part_names() else ""
            session.active_shape = 0
            _sync_editor(session)
            model_sync.sync_model_to_blender(context, document, session, full_rebuild=True)
            session.status = "Loaded " + (document.name or "model")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_rebuild(Operator):
    bl_idname = "mi_model.rebuild"
    bl_label = "Rebuild Model"
    bl_description = "Rebuild Blender geometry and hierarchy from the current .mimodel document"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            model_sync.sync_model_to_blender(context, document, session, full_rebuild=True)
            session.status = "Rebuilt " + (document.name or "model")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_save(Operator):
    bl_idname = "mi_model.save"
    bl_label = "Save Model"
    bl_description = "Save changes to the current .mimodel file"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            document.save()
            _store(session, document)
            session.status = "Saved " + (document.name or "model")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_save_as(Operator, ExportHelper):
    bl_idname = "mi_model.save_as"
    bl_label = "Save Model As"
    bl_description = "Save the current model document to a new .mimodel file"
    filename_ext = ".mimodel"
    filter_glob: StringProperty(default="*.mimodel", options={"HIDDEN"})

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            document.save(self.filepath)
            _store(session, document)
            session.status = "Saved " + (document.name or "model")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_select_part(Operator):
    bl_idname = "mi_model.select_part"
    bl_label = "Select Part"
    part_name: StringProperty()

    def execute(self, context):
        session = context.scene.mi_model_tools
        session.active_part = self.part_name
        session.active_shape = 0
        _sync_editor(session)
        if getattr(session, "model_uid", ""):
            model_sync.select_part_in_blender(context, session.model_uid, self.part_name)
        return {"FINISHED"}


class MIModel_OT_add_part(Operator):
    bl_idname = "mi_model.add_part"
    bl_label = "Add Part"
    name: StringProperty(name="Name", default="New Part")
    parent: StringProperty(name="Parent (blank for root)", default="")

    def invoke(self, context, _event):
        self.parent = context.scene.mi_model_tools.active_part
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            document.add_part(self.name, parent=self.parent.strip() or None)
            _store(session, document)
            session.active_part = self.name
            session.active_shape = 0
            _sync_editor(session)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Added part " + self.name
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_rename_part(Operator):
    bl_idname = "mi_model.rename_part"
    bl_label = "Rename Part"
    new_name: StringProperty(name="New name", default="")

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.active_part)

    def invoke(self, context, _event):
        self.new_name = context.scene.mi_model_tools.active_part
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            old_name = session.active_part
            renamed = document.rename_part(old_name, self.new_name.strip())
            _store(session, document)
            session.active_part = renamed
            _sync_editor(session)
            model_sync.sync_model_to_blender(context, document, session, full_rebuild=True)
            session.status = f"Renamed {old_name} to {renamed}"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_delete_part(Operator):
    bl_idname = "mi_model.delete_part"
    bl_label = "Delete Part"
    bl_description = "Delete the selected part and its descendants"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.active_part)

    def invoke(self, context, _event):
        return context.window_manager.invoke_confirm(self, _event)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            old = session.active_part
            document.delete_part(old, recursive=True)
            _store(session, document)
            names = document.part_names()
            session.active_part = names[0] if names else ""
            session.active_shape = 0
            _sync_editor(session)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Deleted part " + old
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_reparent_part(Operator):
    bl_idname = "mi_model.reparent_part"
    bl_label = "Reparent Part"
    parent: StringProperty(name="New parent (blank for root)", default="")

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.active_part)

    def invoke(self, context, _event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            document.reparent_part(session.active_part, self.parent.strip() or None)
            _store(session, document)
            _sync_editor(session)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Reparented " + session.active_part
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_select_shape(Operator):
    bl_idname = "mi_model.select_shape"
    bl_label = "Select Shape"
    index: IntProperty(min=0)

    def execute(self, context):
        session = context.scene.mi_model_tools
        session.active_shape = self.index
        _sync_editor(session)
        return {"FINISHED"}


class MIModel_OT_add_shape(Operator):
    bl_idname = "mi_model.add_shape"
    bl_label = "Add Shape"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.active_part)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            index = document.add_shape(session.active_part, session.shape_type)
            _store(session, document)
            session.active_shape = index
            _sync_editor(session)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Added " + session.shape_type + " shape"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_delete_shape(Operator):
    bl_idname = "mi_model.delete_shape"
    bl_label = "Delete Shape"

    @classmethod
    def poll(cls, context):
        session = context.scene.mi_model_tools
        if not session.document_json or not session.active_part:
            return False
        try:
            return session.active_shape < len(_document(session).get_part(session.active_part).get("shapes", []))
        except Exception:
            return False

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            document.delete_shape(session.active_part, session.active_shape)
            _store(session, document)
            session.active_shape = 0
            _sync_editor(session)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Deleted shape"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_apply_model(Operator):
    bl_idname = "mi_model.apply_model"
    bl_label = "Apply Model Settings"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.mi_model_tools.document_json)

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            document.set_model_scale(session.model_scale)
            _store(session, document)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Applied model scale"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_apply_part(Operator):
    bl_idname = "mi_model.apply_part"
    bl_label = "Apply Part Properties"

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            rot_deg = tuple(math.degrees(float(a)) for a in session.part_rotation)
            document.set_transform(
                session.active_part,
                position=session.part_position,
                rotation=rot_deg,
                scale=session.part_scale,
            )
            document.set_visible(session.active_part, session.part_visible)
            _store(session, document)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Applied part transform"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_apply_shape(Operator):
    bl_idname = "mi_model.apply_shape"
    bl_label = "Apply Shape Properties"

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            document.update_shape(session.active_part, session.active_shape, {
                "type": session.shape_type,
                "from": list(session.shape_from),
                "to": list(session.shape_to),
            })
            rot_deg = tuple(math.degrees(float(a)) for a in session.shape_rotation)
            document.set_transform(
                session.active_part,
                shape_index=session.active_shape,
                position=session.shape_position,
                rotation=rot_deg,
                scale=session.shape_scale,
            )
            document.set_uv(session.active_part, session.active_shape, session.shape_uv)
            document.set_visible(session.active_part, session.shape_visible, shape_index=session.active_shape)
            document.set_shape_flags(
                session.active_part,
                session.active_shape,
                texture_mirror=session.shape_texture_mirror,
                invert=session.shape_invert,
                hide_back=session.shape_hide_back,
                face_camera=session.shape_face_camera,
                is_3d=session.shape_is_3d,
                inflate=session.shape_inflate,
                bend=session.shape_bend,
            )
            _store(session, document)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Applied shape properties"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_apply_bend(Operator):
    bl_idname = "mi_model.apply_bend"
    bl_label = "Apply Bend"

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            bend = None
            if session.bend_enabled:
                bend = {
                    "part": session.bend_part,
                    "offset": session.bend_offset,
                    "size": session.bend_size if session.bend_size_custom else None,
                    "axis": list(session.bend_axis.lower()),
                }
            document.set_bend(session.active_part, bend)
            _store(session, document)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Applied bend settings"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class MIModel_OT_apply_texture(Operator):
    bl_idname = "mi_model.apply_texture"
    bl_label = "Apply Texture"

    def execute(self, context):
        session = context.scene.mi_model_tools
        try:
            document = _document(session)
            path = session.texture_path.strip() or None
            if session.texture_target == "model":
                document.set_model_texture(path, texture_size=(session.texture_width, session.texture_height))
            elif session.texture_target == "shape":
                document.set_texture(
                    session.active_part,
                    path,
                    texture_size=(session.texture_width, session.texture_height),
                    shape_index=session.active_shape,
                )
            else:
                document.set_texture(
                    session.active_part,
                    path,
                    texture_size=(session.texture_width, session.texture_height),
                )
            _store(session, document)
            model_sync.sync_model_to_blender(context, document, session)
            session.status = "Applied texture override"
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def _draw_part_tree(layout, parts, active):
    for part in parts:
        if not isinstance(part, dict):
            continue
        row = layout.row(align=True)
        op = row.operator(
            "mi_model.select_part",
            text=part.get("name", "Unnamed"),
            icon="OUTLINER_OB_MESH",
            depress=part.get("name") == active,
        )
        op.part_name = part.get("name", "")
        children = part.get("parts", [])
        if children:
            nested = layout.column()
            nested.separator(factor=0.35)
            _draw_part_tree(nested, children, active)


class MIModel_PT_tools(Panel):
    bl_label = "MI Model Tools"
    bl_idname = "MI_MODEL_PT_tools"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "MI Tools"

    def draw(self, context):
        layout = self.layout
        session = context.scene.mi_model_tools
        row = layout.row(align=True)
        row.operator("mi_model.open", text="Open", icon="FILE_FOLDER")
        row.operator("mi_model.save", text="Save", icon="FILE_TICK")
        row.operator("mi_model.save_as", text="Save As", icon="FILE_TICK")
        row.operator("mi_model.rebuild", text="", icon="FILE_REFRESH")
        layout.label(text=session.status, icon="INFO")
        if not session.document_json:
            layout.label(text="Open a .mimodel file to edit its native hierarchy.", icon="OUTLINER")
            return
        try:
            document = _document(session)
        except Exception as exc:
            layout.label(text="Invalid session: " + str(exc), icon="ERROR")
            return
        layout.label(text=document.name or "Untitled model", icon="OBJECT_DATA")
        model_box = layout.box()
        model_box.prop(session, "model_scale")
        model_box.operator("mi_model.apply_model", icon="CHECKMARK")
        hierarchy = layout.box()
        hierarchy.label(text="Model hierarchy", icon="OUTLINER")
        _draw_part_tree(hierarchy, document.to_data().get("parts", []), session.active_part)
        row = hierarchy.row(align=True)
        row.operator("mi_model.add_part", text="Add Part", icon="ADD")
        row.operator("mi_model.rename_part", text="Rename", icon="GREASEPENCIL")
        row.operator("mi_model.delete_part", text="Delete", icon="REMOVE")
        hierarchy.operator("mi_model.reparent_part", text="Reparent Selected", icon="CONSTRAINT")

        if not session.active_part:
            return
        part = document.get_part(session.active_part)
        box = layout.box()
        box.label(text="Part: " + session.active_part, icon="EMPTY_AXIS")
        box.prop(session, "part_visible")
        box.prop(session, "part_position")
        box.prop(session, "part_rotation")
        box.prop(session, "part_scale")
        box.operator("mi_model.apply_part", icon="CHECKMARK")

        bend = layout.box()
        bend.label(text="Bend properties", icon="MOD_SIMPLEDEFORM")
        bend.prop(session, "bend_enabled")
        if session.bend_enabled:
            bend.prop(session, "bend_part")
            bend.prop(session, "bend_offset")
            bend.prop(session, "bend_size_custom")
            if session.bend_size_custom:
                bend.prop(session, "bend_size")
            bend.prop(session, "bend_axis")
        bend.operator("mi_model.apply_bend", icon="CHECKMARK")

        shapes = layout.box()
        shapes.label(text="Shapes (" + str(len(part.get("shapes", []))) + ")", icon="MESH_CUBE")
        row = shapes.row(align=True)
        row.prop(session, "shape_type", text="")
        row.operator("mi_model.add_shape", text="Add", icon="ADD")
        shape_list = part.get("shapes", [])
        if shape_list:
            for index, shape in enumerate(shape_list):
                row = shapes.row(align=True)
                op = row.operator(
                    "mi_model.select_shape",
                    text="Shape %d - %s" % (index, shape.get("type", "unknown")),
                    icon="MESH_CUBE",
                    depress=index == session.active_shape,
                )
                op.index = index
            shapes.prop(session, "shape_visible")
            shapes.prop(session, "shape_from")
            shapes.prop(session, "shape_to")
            shapes.prop(session, "shape_position")
            shapes.prop(session, "shape_rotation")
            shapes.prop(session, "shape_scale")
            shapes.prop(session, "shape_uv")
            flags = shapes.grid_flow(columns=2, align=True)
            flags.prop(session, "shape_texture_mirror")
            flags.prop(session, "shape_invert")
            flags.prop(session, "shape_hide_back")
            flags.prop(session, "shape_face_camera")
            flags.prop(session, "shape_bend")
            if session.shape_type == "plane":
                flags.prop(session, "shape_is_3d")
            shapes.prop(session, "shape_inflate")
            shapes.operator("mi_model.apply_shape", icon="CHECKMARK")
            shapes.operator("mi_model.delete_shape", icon="REMOVE")

        texture = layout.box()
        texture.label(text="Texture and UV", icon="TEXTURE")
        texture.prop(session, "texture_target")
        texture.prop(session, "texture_path")
        row = texture.row(align=True)
        row.prop(session, "texture_width")
        row.prop(session, "texture_height")
        texture.operator("mi_model.apply_texture", icon="CHECKMARK")
        texture.label(text="Blank texture path removes this override and inherits the parent texture.")


CLASSES = (
    MIModelToolsSession,
    MIModel_OT_open,
    MIModel_OT_rebuild,
    MIModel_OT_save,
    MIModel_OT_save_as,
    MIModel_OT_select_part,
    MIModel_OT_add_part,
    MIModel_OT_rename_part,
    MIModel_OT_delete_part,
    MIModel_OT_reparent_part,
    MIModel_OT_add_shape,
    MIModel_OT_select_shape,
    MIModel_OT_delete_shape,
    MIModel_OT_apply_model,
    MIModel_OT_apply_part,
    MIModel_OT_apply_shape,
    MIModel_OT_apply_bend,
    MIModel_OT_apply_texture,
    MIModel_PT_tools,
)


def register():
    performance.register()
    rigging.register()
    facial_rigging.register()
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.mi_model_tools = bpy.props.PointerProperty(type=MIModelToolsSession)


def unregister():
    _DOC_CACHE.clear()
    if hasattr(bpy.types.Scene, "mi_model_tools"):
        del bpy.types.Scene.mi_model_tools
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
    facial_rigging.unregister()
    rigging.unregister()
    performance.unregister()
