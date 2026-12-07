"""Blender-independent facial rig detection, planning, and animation track mapping."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..core import math3d as gm
from ..core import model_geometry as geo
from .models import ModelDocument
from .rigging import _part_direction_and_length, _unique_bone_name, detect_hierarchy


FACIAL_ROLES = (
    "eye_l",
    "eye_r",
    "pupil_l",
    "pupil_r",
    "eyelid_l",
    "eyelid_r",
    "eyebrow_l",
    "eyebrow_r",
    "mouth",
    "jaw",
)

_FACIAL_ROLE_ALIASES: dict[str, tuple[str, ...]] = {
    "eyebrow_l": ("left_eyebrow", "eyebrow_left", "eyebrow_l", "l_eyebrow", "eyebrow.l", "brow_l", "left_brow"),
    "eyebrow_r": ("right_eyebrow", "eyebrow_right", "eyebrow_r", "r_eyebrow", "eyebrow.r", "brow_r", "right_brow"),
    "eyelid_l": ("left_eyelid", "eyelid_left", "eyelid_l", "l_eyelid", "eyelid.l", "lid_l"),
    "eyelid_r": ("right_eyelid", "eyelid_right", "eyelid_r", "r_eyelid", "eyelid.r", "lid_r"),
    "pupil_l": ("left_pupil", "pupil_left", "pupil_l", "l_pupil", "pupil.l"),
    "pupil_r": ("right_pupil", "pupil_right", "pupil_r", "r_pupil", "pupil.r"),
    "eye_l": ("left_eye", "eye_left", "eye_l", "l_eye", "eye.l"),
    "eye_r": ("right_eye", "eye_right", "eye_r", "r_eye", "eye.r"),
    "jaw": ("jaw", "lower_jaw", "chin"),
    "mouth": ("mouth", "lips", "upper_lip", "lower_lip", "teeth", "tongue"),
}

_HEAD_ALIASES = ("head", "skull", "face")

# Mine-imator timeline tracks that drive facial part transforms and visibility
MI_FACIAL_TRACK_MAP: dict[str, tuple[str, int | None]] = {
    "POS_X": ("location", 0),
    "POS_Y": ("location", 2),
    "POS_Z": ("location", 1),
    "ROT_X": ("rotation_euler", 0),
    "ROT_Y": ("rotation_euler", 2),
    "ROT_Z": ("rotation_euler", 1),
    "SCA_X": ("scale", 0),
    "SCA_Y": ("scale", 2),
    "SCA_Z": ("scale", 1),
    "BEND_ANGLE_X": ("bend.rotation_euler", 0),
    "BEND_ANGLE_Y": ("bend.rotation_euler", 2),
    "BEND_ANGLE_Z": ("bend.rotation_euler", 1),
    "VISIBLE": ("hide_viewport", None),
}


@dataclass(frozen=True)
class FacialBoneSpec:
    name: str
    part_name: str
    role: str
    parent: str | None
    head_mi: tuple[float, float, float]
    tail_mi: tuple[float, float, float]
    rotation_deg: tuple[float, float, float]
    scale: tuple[float, float, float]
    world_matrix_mi: tuple[float, ...] = gm.IDENTITY
    deformable: bool = False
    is_control: bool = False
    aim_target: str | None = None


@dataclass(frozen=True)
class FacialTrackMapping:
    part_name: str
    bone_name: str
    mi_property: str
    blender_data_path: str
    array_index: int | None


@dataclass
class FacialRigSpec:
    model_name: str
    head_part: str | None = None
    bones: list[FacialBoneSpec] = field(default_factory=list)
    part_to_bone: dict[str, str] = field(default_factory=dict)
    role_to_parts: dict[str, list[str]] = field(default_factory=dict)
    deformable_parts: set[str] = field(default_factory=set)
    rigid_parts: set[str] = field(default_factory=set)
    track_mappings: list[FacialTrackMapping] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)


def detect_head_part(document: ModelDocument) -> str | None:
    for part_name in document.part_names():
        norm = part_name.strip().lower().replace(" ", "_")
        if norm in _HEAD_ALIASES or any(alias in norm for alias in _HEAD_ALIASES):
            return part_name
    return None


def detect_facial_parts(
    document: ModelDocument,
    *,
    mouth_part: str | None = None,
    custom_assignments: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return {part_name: facial_role} from Mine-imator naming and explicit overrides."""
    assignments = custom_assignments or {}
    part_names = set(document.part_names())
    detected: dict[str, str] = {}

    for part_name in document.part_names():
        if part_name in assignments:
            role = assignments[part_name].strip().lower()
            if role in FACIAL_ROLES:
                detected[part_name] = role
            continue
        norm = part_name.strip().lower().replace(" ", "_")
        matched_role = None
        for role, aliases in _FACIAL_ROLE_ALIASES.items():
            if norm in aliases:
                matched_role = role
                break
        if matched_role is None:
            for role, aliases in _FACIAL_ROLE_ALIASES.items():
                if any(alias in norm for alias in aliases):
                    matched_role = role
                    break
        if matched_role is not None:
            detected[part_name] = matched_role

    if mouth_part and mouth_part.strip() in part_names:
        detected[mouth_part.strip()] = "mouth"

    return detected


def build_facial_rig_spec(
    document: ModelDocument,
    *,
    head_part: str | None = None,
    mouth_part: str | None = None,
    custom_assignments: dict[str, str] | None = None,
    generate_eye_aim: bool = True,
    preserve_pivots: bool = True,
    preserve_transforms: bool = True,
) -> FacialRigSpec:
    """Build a dedicated FacialRigSpec from a Mine-imator ModelDocument."""
    parsed_model = document.model
    hierarchy = detect_hierarchy(document)
    resolved_head = head_part.strip() if head_part and head_part.strip() in document.part_names() else detect_head_part(document)
    facial_map = detect_facial_parts(document, mouth_part=mouth_part, custom_assignments=custom_assignments)

    spec = FacialRigSpec(model_name=document.name or "MI Model", head_part=resolved_head)
    if not facial_map:
        spec.limitations.append("No facial parts detected; assign facial parts manually to build facial controls")
        return spec

    # Accumulate full MI world matrices across the entire model hierarchy so facial
    # pivots inherit head/parent rotations and positions accurately.
    world_matrices: dict[str, tuple[float, ...]] = {}
    raw_parents: dict[str, str | None] = {}
    for part_name, raw_parent, _depth in hierarchy:
        raw_parents[part_name] = raw_parent
        raw_part = document.get_part(part_name)
        parsed_part = parsed_model.part_map.get(part_name)
        if preserve_pivots and parsed_part is not None:
            local_pos = parsed_part.position
        elif preserve_pivots:
            pos_raw = raw_part.get("position") or (0.0, 0.0, 0.0)
            local_pos = (float(pos_raw[0]), float(pos_raw[2]), float(pos_raw[1]))
        else:
            local_pos = (0.0, 0.0, 0.0)

        if preserve_transforms and parsed_part is not None:
            rot_deg = tuple(float(v) for v in parsed_part.rotation)
        elif preserve_transforms:
            rot_raw = raw_part.get("rotation") or (0.0, 0.0, 0.0)
            rot_deg = (float(rot_raw[0]), float(rot_raw[2]), float(rot_raw[1]))
        else:
            rot_deg = (0.0, 0.0, 0.0)

        local_mat = gm.build(local_pos[0], local_pos[1], local_pos[2], rot_deg[0], rot_deg[1], rot_deg[2], 1.0, 1.0, 1.0)
        parent_mat = world_matrices.get(raw_parent, gm.IDENTITY) if raw_parent else gm.IDENTITY
        world_mat = tuple(gm.multiply(local_mat, parent_mat))
        if parsed_part is not None and parsed_part.bend is not None and preserve_transforms:
            bend_angle = tuple(float(a) for a in parsed_part.bend.default_angle)
            world_matrices[part_name] = tuple(gm.multiply(parsed_part.bend_matrix(bend_angle), world_mat))
        else:
            world_matrices[part_name] = world_mat

    used_names: set[str] = set()
    face_root_name = _unique_bone_name("MI_Face_Root", used_names)
    head_mat = world_matrices.get(resolved_head, gm.IDENTITY) if resolved_head else gm.IDENTITY
    face_root_head = gm.position(head_mat)
    face_root_tail = gm.transform_point(head_mat, (0.0, 0.0, 6.0))
    spec.bones.append(
        FacialBoneSpec(
            name=face_root_name,
            part_name=resolved_head or "",
            role="face_root",
            parent=None,
            head_mi=face_root_head,
            tail_mi=face_root_tail,
            rotation_deg=(0.0, 0.0, 0.0),
            scale=(1.0, 1.0, 1.0),
            world_matrix_mi=head_mat,
            is_control=True,
        )
    )

    # Create independent Eye_LookAt and Eye_Target.L / Eye_Target.R controls when eyes/pupils exist
    eye_targets: dict[str, str] = {}
    has_left_eye = any(r in ("eye_l", "pupil_l") for r in facial_map.values())
    has_right_eye = any(r in ("eye_r", "pupil_r") for r in facial_map.values())
    if generate_eye_aim and (has_left_eye or has_right_eye):
        lookat_name = _unique_bone_name("Eye_LookAt", used_names)
        lookat_head = gm.transform_point(head_mat, (0.0, -12.0, 4.0))
        lookat_tail = gm.transform_point(head_mat, (0.0, -16.0, 4.0))
        spec.bones.append(
            FacialBoneSpec(
                name=lookat_name,
                part_name="",
                role="eye_lookat",
                parent=face_root_name,
                head_mi=lookat_head,
                tail_mi=lookat_tail,
                rotation_deg=(0.0, 0.0, 0.0),
                scale=(1.0, 1.0, 1.0),
                is_control=True,
            )
        )
        for side, enabled in (("L", has_left_eye), ("R", has_right_eye)):
            if not enabled:
                continue
            target_name = _unique_bone_name(f"Eye_Target.{side}", used_names)
            x_off = 2.0 if side == "L" else -2.0
            t_head = gm.transform_point(head_mat, (x_off, -12.0, 4.0))
            t_tail = gm.transform_point(head_mat, (x_off, -15.0, 4.0))
            spec.bones.append(
                FacialBoneSpec(
                    name=target_name,
                    part_name="",
                    role=f"eye_target_{side.lower()}",
                    parent=lookat_name,
                    head_mi=t_head,
                    tail_mi=t_tail,
                    rotation_deg=(0.0, 0.0, 0.0),
                    scale=(1.0, 1.0, 1.0),
                    is_control=True,
                )
            )
            eye_targets[side] = target_name

    # Create facial part bones in hierarchy order
    for part_name, raw_parent, _depth in hierarchy:
        if part_name not in facial_map:
            continue
        role = facial_map[part_name]
        raw_part = document.get_part(part_name)
        parsed_part = parsed_model.part_map.get(part_name)

        bone_name = _unique_bone_name(part_name, used_names)
        spec.part_to_bone[part_name] = bone_name
        spec.role_to_parts.setdefault(role, []).append(part_name)

        has_bend = (parsed_part is not None and parsed_part.bend is not None) or bool(raw_part.get("bend"))
        if has_bend:
            spec.deformable_parts.add(part_name)
        else:
            spec.rigid_parts.add(part_name)

        world_mat = world_matrices[part_name]
        head_mi = gm.position(world_mat)
        direction, length = _part_direction_and_length(parsed_part, raw_part)
        tail_mi = gm.transform_point(world_mat, (direction[0] * length, direction[1] * length, direction[2] * length))

        rot_deg = tuple(float(v) for v in parsed_part.rotation) if (preserve_transforms and parsed_part) else (0.0, 0.0, 0.0)
        scale = tuple(float(v) for v in parsed_part.scale) if (preserve_transforms and parsed_part) else (1.0, 1.0, 1.0)

        parent_bone = spec.part_to_bone.get(raw_parent) if raw_parent in spec.part_to_bone else face_root_name
        aim_target = None
        if role in ("eye_l", "pupil_l") and "L" in eye_targets:
            aim_target = eye_targets["L"]
        elif role in ("eye_r", "pupil_r") and "R" in eye_targets:
            aim_target = eye_targets["R"]

        spec.bones.append(
            FacialBoneSpec(
                name=bone_name,
                part_name=part_name,
                role=role,
                parent=parent_bone,
                head_mi=head_mi,
                tail_mi=tail_mi,
                rotation_deg=rot_deg,
                scale=scale,
                world_matrix_mi=world_mat,
                deformable=has_bend,
                aim_target=aim_target,
            )
        )

        # Record Mine-imator timeline property track mappings for this facial part
        for mi_prop, (bl_path, idx) in MI_FACIAL_TRACK_MAP.items():
            if mi_prop.startswith("BEND_ANGLE_") and not has_bend:
                continue
            spec.track_mappings.append(
                FacialTrackMapping(
                    part_name=part_name,
                    bone_name=bone_name,
                    mi_property=mi_prop,
                    blender_data_path=f'pose.bones["{bone_name}"].{bl_path}' if not bl_path.startswith("hide") else bl_path,
                    array_index=idx,
                )
            )

    # Add Mouth_Control / Eyebrow_Control bones when corresponding parts exist
    for ctrl_role, ctrl_name in (("mouth", "Mouth_Control"), ("eyebrow_l", "Eyebrow_Control.L"), ("eyebrow_r", "Eyebrow_Control.R")):
        parts_for_role = spec.role_to_parts.get(ctrl_role)
        if not parts_for_role:
            continue
        first_part = parts_for_role[0]
        p_mat = world_matrices[first_part]
        c_name = _unique_bone_name(ctrl_name, used_names)
        spec.bones.append(
            FacialBoneSpec(
                name=c_name,
                part_name=first_part,
                role=f"{ctrl_role}_control",
                parent=face_root_name,
                head_mi=gm.transform_point(p_mat, (0.0, -3.0, 0.0)),
                tail_mi=gm.transform_point(p_mat, (0.0, -5.0, 0.0)),
                rotation_deg=(0.0, 0.0, 0.0),
                scale=(1.0, 1.0, 1.0),
                is_control=True,
            )
        )

    if spec.rigid_parts and not spec.deformable_parts:
        spec.limitations.append(
            "Source facial parts have no Mine-imator bend definitions; facial parts use rigid part transforms (no vertex deformation)"
        )

    return spec


def validate_facial_rig(spec: FacialRigSpec) -> tuple[str, ...]:
    """Validate facial rig bone uniqueness, parents, cycles, and lengths."""
    errors: list[str] = []
    by_name: dict[str, FacialBoneSpec] = {}
    for bone in spec.bones:
        if bone.name in by_name:
            errors.append(f"Duplicate facial bone name: {bone.name}")
        by_name[bone.name] = bone
        dx = bone.tail_mi[0] - bone.head_mi[0]
        dy = bone.tail_mi[1] - bone.head_mi[1]
        dz = bone.tail_mi[2] - bone.head_mi[2]
        if (dx * dx + dy * dy + dz * dz) < 1e-8:
            errors.append(f"Zero-length facial bone: {bone.name}")

    for bone in spec.bones:
        if bone.parent is not None and bone.parent not in by_name:
            errors.append(f"Facial bone {bone.name!r} references missing parent {bone.parent!r}")

    for bone in spec.bones:
        seen = set()
        curr = bone.name
        while curr is not None:
            if curr in seen:
                errors.append(f"Cycle detected at facial bone {curr!r}")
                break
            seen.add(curr)
            curr = by_name[curr].parent if curr in by_name else None

    return tuple(errors)
