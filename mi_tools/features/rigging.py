"""Blender-independent automatic rigging analysis and specification for Mine-imator models."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from ..core import math3d as gm
from ..core import model_geometry as geo
from .models import ModelDocument


RIG_TYPES = ("HIERARCHY", "HUMANOID", "CUSTOM", "MODELBENCH")

_HUMANOID_ALIASES: dict[str, tuple[str, ...]] = {
    "Root": ("root", "base", "pelvis", "hips"),
    "Body": ("body", "torso", "chest", "spine", "upper_body"),
    "Head": ("head", "skull", "face"),
    "Arm.L": ("left_arm", "arm_left", "l_arm", "leftarm", "arm.l"),
    "Arm.R": ("right_arm", "arm_right", "r_arm", "rightarm", "arm.r"),
    "Leg.L": ("left_leg", "leg_left", "l_leg", "leftleg", "leg.l"),
    "Leg.R": ("right_leg", "leg_right", "r_leg", "rightleg", "leg.r"),
}

_BEND_DIRS: dict[str, tuple[float, float, float]] = {
    "lower": (0.0, 0.0, -1.0),
    "upper": (0.0, 0.0, 1.0),
    "bottom": (0.0, 0.0, -1.0),
    "top": (0.0, 0.0, 1.0),
    "left": (-1.0, 0.0, 0.0),
    "right": (1.0, 0.0, 0.0),
    "back": (0.0, -1.0, 0.0),
    "front": (0.0, 1.0, 0.0),
}


@dataclass(frozen=True)
class BoneSpec:
    name: str
    part_name: str
    parent: str | None
    head_mi: tuple[float, float, float]
    tail_mi: tuple[float, float, float]
    rotation_deg: tuple[float, float, float]
    scale: tuple[float, float, float]
    is_bend: bool = False
    is_control: bool = False
    humanoid_role: str | None = None


@dataclass
class RigSpec:
    model_name: str
    rig_type: str
    bones: list[BoneSpec] = field(default_factory=list)
    part_to_bone: dict[str, str] = field(default_factory=dict)
    part_to_bend_bone: dict[str, str] = field(default_factory=dict)
    humanoid_matches: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def detect_hierarchy(document: ModelDocument) -> list[tuple[str, str | None, int]]:
    """Return (part_name, parent_name, depth) in pre-order traversal."""
    result: list[tuple[str, str | None, int]] = []

    def _walk(parts: list[dict[str, Any]], parent: str | None, depth: int) -> None:
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("name"), str):
                continue
            name = part["name"]
            result.append((name, parent, depth))
            _walk(part.get("parts") or [], name, depth + 1)

    _walk(document.to_data().get("parts") or [], None, 0)
    return result


def detect_humanoid_parts(document: ModelDocument) -> dict[str, str]:
    """Match Mine-imator part names to canonical humanoid roles when present."""
    matches: dict[str, str] = {}
    used_roles: set[str] = set()
    for part_name in document.part_names():
        normalized = part_name.strip().lower().replace(" ", "_")
        for role, aliases in _HUMANOID_ALIASES.items():
            if role in used_roles:
                continue
            if normalized in aliases or any(alias in normalized for alias in aliases):
                matches[part_name] = role
                used_roles.add(role)
                break
    return matches


def _unique_bone_name(candidate: str, used: set[str]) -> str:
    base = (candidate or "Part")[:55]
    name = base
    idx = 1
    while name in used:
        name = f"{base}.{idx:03d}"
        idx += 1
    used.add(name)
    return name


def _part_direction_and_length(parsed_part: geo.ModelPart | None, raw_part: dict[str, Any]) -> tuple[tuple[float, float, float], float]:
    """Compute a reasonable MI-space bone direction and length from bend or shapes."""
    if parsed_part is not None and parsed_part.bend is not None:
        direction = _BEND_DIRS.get(parsed_part.bend.part, (0.0, 0.0, 1.0))
        ext = 0.0
        for sh in parsed_part.shapes:
            for cx in (sh.frm[0], sh.to[0]):
                for cy in (sh.frm[1], sh.to[1]):
                    for cz in (sh.frm[2], sh.to[2]):
                        ext = max(ext, cx * direction[0] + cy * direction[1] + cz * direction[2])
        return direction, max(ext, 4.0)

    if parsed_part is not None and parsed_part.shapes:
        best_ext = 0.0
        best_dir = (0.0, 0.0, 1.0)
        for cand in ((0.0, 0.0, 1.0), (0.0, 0.0, -1.0), (1.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, -1.0, 0.0)):
            ext = max(
                (
                    cx * cand[0] + cy * cand[1] + cz * cand[2]
                    for sh in parsed_part.shapes
                    for cx in (sh.frm[0], sh.to[0])
                    for cy in (sh.frm[1], sh.to[1])
                    for cz in (sh.frm[2], sh.to[2])
                ),
                default=0.0,
            )
            if ext > best_ext + 1e-5:
                best_ext = ext
                best_dir = cand
        return best_dir, max(best_ext, 4.0)

    children = raw_part.get("parts") or []
    if children:
        avg = [0.0, 0.0, 0.0]
        count = 0
        for child in children:
            if isinstance(child, dict):
                pos = child.get("position") or (0.0, 0.0, 0.0)
                if len(pos) == 3 and any(abs(float(v)) > 1e-4 for v in pos):
                    avg[0] += float(pos[0])
                    avg[1] += float(pos[2])
                    avg[2] += float(pos[1])
                    count += 1
        if count > 0:
            length = math.sqrt(sum(v * v for v in avg))
            if length > 1e-4:
                return (avg[0] / length, avg[1] / length, avg[2] / length), max(length, 4.0)

    return (0.0, 0.0, 1.0), 4.0


def build_rig_spec(
    document: ModelDocument,
    rig_type: str = "HIERARCHY",
    *,
    preserve_pivots: bool = True,
    preserve_transforms: bool = True,
    generate_controls: bool = True,
    bone_name_overrides: dict[str, str] | None = None,
    custom_parents: dict[str, str | None] | None = None,
) -> RigSpec:
    """Build a complete RigSpec from a ModelDocument without requiring Blender."""
    if rig_type not in RIG_TYPES:
        raise ValueError(f"Unsupported rig type {rig_type!r}; expected one of {RIG_TYPES}")

    parsed_model = document.model
    hierarchy = detect_hierarchy(document)
    humanoid_matches = detect_humanoid_parts(document) if rig_type == "HUMANOID" else {}
    overrides = bone_name_overrides or {}
    parent_overrides = custom_parents or {}

    spec = RigSpec(
        model_name=document.name or "MI Model",
        rig_type=rig_type,
        humanoid_matches=humanoid_matches,
    )
    if not hierarchy:
        spec.warnings.append("Model has no parts to rig")
        return spec

    used_names: set[str] = set()
    world_positions: dict[str, tuple[float, float, float]] = {}

    # Optional root control bone for Modelbench/Humanoid/Control-enabled rigs
    root_control_name: str | None = None
    if generate_controls:
        root_control_name = _unique_bone_name("MI_Root", used_names)
        spec.bones.append(
            BoneSpec(
                name=root_control_name,
                part_name="",
                parent=None,
                head_mi=(0.0, 0.0, 0.0),
                tail_mi=(0.0, 0.0, 8.0),
                rotation_deg=(0.0, 0.0, 0.0),
                scale=(1.0, 1.0, 1.0),
                is_control=True,
            )
        )

    for part_name, raw_parent, _depth in hierarchy:
        raw_part = document.get_part(part_name)
        parsed_part = parsed_model.part_map.get(part_name)

        if rig_type == "CUSTOM" and part_name in overrides and overrides[part_name].strip():
            desired = overrides[part_name].strip()
        elif rig_type == "HUMANOID" and part_name in humanoid_matches:
            desired = humanoid_matches[part_name]
        else:
            desired = part_name

        bone_name = _unique_bone_name(desired, used_names)
        spec.part_to_bone[part_name] = bone_name

        # Compute MI-space world head position preserving part pivots
        if preserve_pivots and parsed_part is not None:
            local_pos = parsed_part.position
        elif preserve_pivots:
            pos_raw = raw_part.get("position") or (0.0, 0.0, 0.0)
            local_pos = (float(pos_raw[0]), float(pos_raw[2]), float(pos_raw[1]))
        else:
            local_pos = (0.0, 0.0, 0.0)

        parent_world = world_positions.get(raw_parent, (0.0, 0.0, 0.0)) if raw_parent else (0.0, 0.0, 0.0)
        head_mi = (
            parent_world[0] + local_pos[0],
            parent_world[1] + local_pos[1],
            parent_world[2] + local_pos[2],
        )
        world_positions[part_name] = head_mi

        direction, length = _part_direction_and_length(parsed_part, raw_part)
        tail_mi = (
            head_mi[0] + direction[0] * length,
            head_mi[1] + direction[1] * length,
            head_mi[2] + direction[2] * length,
        )

        if preserve_transforms and parsed_part is not None:
            rot_deg = tuple(float(v) for v in parsed_part.rotation)
            scale = tuple(float(v) for v in parsed_part.scale)
        else:
            rot_deg = (0.0, 0.0, 0.0)
            scale = (1.0, 1.0, 1.0)

        effective_raw_parent = parent_overrides.get(part_name, raw_parent) if rig_type == "CUSTOM" else raw_parent
        if effective_raw_parent and effective_raw_parent in spec.part_to_bone:
            parent_bone = spec.part_to_bend_bone.get(effective_raw_parent) or spec.part_to_bone[effective_raw_parent]
        else:
            parent_bone = root_control_name

        spec.bones.append(
            BoneSpec(
                name=bone_name,
                part_name=part_name,
                parent=parent_bone,
                head_mi=head_mi,
                tail_mi=tail_mi,
                rotation_deg=rot_deg,
                scale=scale,
                humanoid_role=humanoid_matches.get(part_name),
            )
        )

        # Generate bend bone when part has bend config (Modelbench-compatible or controls enabled)
        has_bend = (parsed_part is not None and parsed_part.bend is not None) or bool(raw_part.get("bend"))
        if has_bend and (rig_type == "MODELBENCH" or generate_controls):
            bend_name = _unique_bone_name(f"{bone_name}_bend", used_names)
            spec.part_to_bend_bone[part_name] = bend_name
            bend_offset = parsed_part.bend.offset if (parsed_part and parsed_part.bend) else float(raw_part["bend"].get("offset", 0.0))
            bend_axis = geo.PART_AXIS.get(
                parsed_part.bend.part if (parsed_part and parsed_part.bend) else raw_part["bend"].get("part", "upper"),
                2,
            )
            bend_head = list(head_mi)
            bend_head[bend_axis] += bend_offset
            bend_tail = (
                bend_head[0] + direction[0] * max(length * 0.5, 2.0),
                bend_head[1] + direction[1] * max(length * 0.5, 2.0),
                bend_head[2] + direction[2] * max(length * 0.5, 2.0),
            )
            spec.bones.append(
                BoneSpec(
                    name=bend_name,
                    part_name=part_name,
                    parent=bone_name,
                    head_mi=(bend_head[0], bend_head[1], bend_head[2]),
                    tail_mi=bend_tail,
                    rotation_deg=(0.0, 0.0, 0.0),
                    scale=(1.0, 1.0, 1.0),
                    is_bend=True,
                )
            )

    return spec


def validate_rig(spec: RigSpec) -> tuple[str, ...]:
    """Validate bone uniqueness, parent existence, cycles, and non-zero bone lengths."""
    errors: list[str] = []
    by_name: dict[str, BoneSpec] = {}
    for bone in spec.bones:
        if bone.name in by_name:
            errors.append(f"Duplicate bone name: {bone.name}")
        by_name[bone.name] = bone
        dx = bone.tail_mi[0] - bone.head_mi[0]
        dy = bone.tail_mi[1] - bone.head_mi[1]
        dz = bone.tail_mi[2] - bone.head_mi[2]
        if (dx * dx + dy * dy + dz * dz) < 1e-8:
            errors.append(f"Zero-length bone: {bone.name}")

    for bone in spec.bones:
        if bone.parent is not None and bone.parent not in by_name:
            errors.append(f"Bone {bone.name!r} references missing parent {bone.parent!r}")

    # Cycle detection
    for bone in spec.bones:
        seen = set()
        curr = bone.name
        while curr is not None:
            if curr in seen:
                errors.append(f"Cycle detected at bone {curr!r}")
                break
            seen.add(curr)
            curr = by_name[curr].parent if curr in by_name else None

    return tuple(errors)
