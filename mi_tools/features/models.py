"""Mine-imator Model Tools document and editing operations.

The raw JSON tree is authoritative. Parsed ModelFile instances are views only;
all edits are applied to the retained source document so unknown MI fields
survive edits and round trips.
"""

from __future__ import annotations

import copy
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from ..core import model_geometry


PART_BEND_AXES = ("upper", "lower", "front", "back", "left", "right")
PART_BEND_ALIASES = ("top", "bottom")
VALID_BEND_PARTS = PART_BEND_AXES + PART_BEND_ALIASES
SHAPE_TYPES = ("block", "plane")
_MISSING = object()


def _vector(value: Any, size: int, label: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != size:
        raise ValueError("%s must contain exactly %d numbers" % (label, size))
    result = []
    for component in value:
        if isinstance(component, bool) or not isinstance(component, (int, float)):
            raise ValueError("%s components must be numbers" % label)
        number = float(component)
        if not math.isfinite(number):
            raise ValueError("%s components must be finite" % label)
        result.append(number)
    return result


def _walk_parts(parts: list[dict[str, Any]], parent: dict[str, Any] | None = None):
    for part in parts:
        if not isinstance(part, dict):
            yield part, parent
            continue
        yield part, parent
        children = part.get("parts")
        if isinstance(children, list):
            yield from _walk_parts(children, part)


class ModelDocument:
    """Loss-preserving, editable representation of a Mine-imator .mimodel."""

    def __init__(self, data: dict[str, Any], source_path: str | os.PathLike | None = None):
        if not isinstance(data, dict):
            raise ValueError("Mine-imator model data must be a JSON object")
        if not isinstance(data.get("parts"), list):
            raise ValueError("Mine-imator model data must contain a parts array")
        self._data = copy.deepcopy(data)
        self.source_path = str(Path(source_path).expanduser().absolute()) if source_path else None
        self._validate_hierarchy()

    @classmethod
    def load(cls, path: str | os.PathLike) -> "ModelDocument":
        source = Path(path).expanduser()
        with source.open("r", encoding="utf-8-sig") as handle:
            try:
                data = json.load(handle, strict=False)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "Invalid Mine-imator model JSON in %s at line %d, column %d: %s"
                    % (source, exc.lineno, exc.colno, exc.msg)
                ) from exc
        return cls(data, source_path=source)

    @classmethod
    def from_data(cls, data: dict[str, Any], source_path: str | os.PathLike | None = None):
        return cls(data, source_path=source_path)

    @property
    def data(self) -> dict[str, Any]:
        return copy.deepcopy(self._data)

    @property
    def name(self) -> str:
        value = self._data.get("name", "")
        return value if isinstance(value, str) else ""

    @name.setter
    def name(self, value: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Model name must be a non-empty string")
        self._data["name"] = value

    @property
    def model(self) -> model_geometry.ModelFile:
        if self.source_path:
            return model_geometry.ModelFile(self._data, "file", os.path.dirname(self.source_path))
        return model_geometry.ModelFile.load_data(self._data)

    def clone(self) -> "ModelDocument":
        return type(self)(self._data, source_path=self.source_path)

    def to_data(self) -> dict[str, Any]:
        return self.data

    def to_json(self, *, indent: int = 4) -> str:
        """Serialize the complete document without dropping unknown fields."""
        return json.dumps(self._data, ensure_ascii=False, indent=indent, allow_nan=False) + "\n"

    def save(self, path: str | os.PathLike | None = None, *, indent: int = 4) -> str:
        """Atomically save the model JSON; update source_path after success."""
        selected_path = path if path is not None else self.source_path
        if selected_path is None or str(selected_path) == "":
            raise ValueError("A destination path is required to save this model")
        destination = Path(selected_path).expanduser().absolute()
        destination.parent.mkdir(parents=True, exist_ok=True)
        payload = self.to_json(indent=indent)
        fd, temporary = tempfile.mkstemp(prefix=destination.name + ".", suffix=".tmp",
                                          dir=str(destination.parent), text=True)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        self.source_path = str(destination)
        return self.source_path

    # -- hierarchy ---------------------------------------------------------

    def _find_part_entry(self, name: str):
        if not isinstance(name, str) or not name:
            raise ValueError("Part name must be a non-empty string")
        matches = [(part, parent) for part, parent in _walk_parts(self._data["parts"])
                   if part.get("name") == name]
        if not matches:
            raise KeyError("No model part named %r" % name)
        if len(matches) > 1:
            raise ValueError("Part name %r is ambiguous; Mine-imator part names must be unique" % name)
        return matches[0]

    def _validate_hierarchy(self) -> None:
        seen = set()
        for part, _parent in _walk_parts(self._data["parts"]):
            if not isinstance(part, dict) or not isinstance(part.get("name"), str):
                raise ValueError("Every model part must be an object with a string name")
            name = part["name"]
            if name in seen:
                raise ValueError("Duplicate model part name: %s" % name)
            seen.add(name)
            for key in ("parts", "shapes"):
                if key in part and not isinstance(part[key], list):
                    raise ValueError("Part %r field %r must be an array" % (name, key))

    def part_names(self) -> tuple[str, ...]:
        return tuple(part["name"] for part, _parent in _walk_parts(self._data["parts"]))

    def get_part(self, name: str) -> dict[str, Any]:
        part, _parent = self._find_part_entry(name)
        return copy.deepcopy(part)

    def add_part(self, name: str, *, parent: str | None = None,
                 properties: dict[str, Any] | None = None, index: int | None = None) -> str:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Part name must be a non-empty string")
        if name in self.part_names():
            raise ValueError("A part named %r already exists" % name)
        if properties is not None and not isinstance(properties, dict):
            raise TypeError("Part properties must be a dictionary")
        part = copy.deepcopy(properties or {})
        part["name"] = name
        part.setdefault("position", [0, 0, 0])
        part.setdefault("rotation", [0, 0, 0])
        part.setdefault("scale", [1, 1, 1])
        part.setdefault("shapes", [])
        part.setdefault("parts", [])
        if parent is None:
            target = self._data["parts"]
        else:
            parent_part, _ = self._find_part_entry(parent)
            target = parent_part.setdefault("parts", [])
        if index is None:
            target.append(part)
        else:
            if not isinstance(index, int) or index < 0 or index > len(target):
                raise IndexError("Part insertion index is out of range")
            target.insert(index, part)
        return name

    def delete_part(self, name: str, *, recursive: bool = True) -> None:
        part, parent = self._find_part_entry(name)
        siblings = self._data["parts"] if parent is None else parent["parts"]
        index = next(i for i, item in enumerate(siblings) if item is part)
        children = part.get("parts") or []
        if children and not recursive:
            siblings[index:index + 1] = children
        else:
            siblings.pop(index)

    def reparent_part(self, name: str, new_parent: str | None, *, index: int | None = None) -> None:
        part, old_parent = self._find_part_entry(name)
        if new_parent == name:
            raise ValueError("A part cannot be parented to itself")
        new_parent_part = None
        if new_parent is not None:
            new_parent_part, _ = self._find_part_entry(new_parent)
            if any(item is new_parent_part for item, _ in _walk_parts(part.get("parts", []))):
                raise ValueError("Reparenting would create a hierarchy cycle")
        old_siblings = self._data["parts"] if old_parent is None else old_parent["parts"]
        old_index = old_siblings.index(part)
        old_siblings.pop(old_index)
        new_siblings = self._data["parts"] if new_parent_part is None else new_parent_part.setdefault("parts", [])
        if index is None:
            new_siblings.append(part)
        else:
            if not isinstance(index, int) or index < 0 or index > len(new_siblings):
                old_siblings.insert(old_index, part)
                raise IndexError("Part insertion index is out of range")
            new_siblings.insert(index, part)

    def rename_part(self, old_name: str, new_name: str) -> str:
        if not isinstance(new_name, str) or not new_name.strip():
            raise ValueError("Part name must be a non-empty string")
        part, _parent = self._find_part_entry(old_name)
        if new_name == old_name:
            return new_name
        if new_name in self.part_names():
            raise ValueError("A part named %r already exists" % new_name)
        part["name"] = new_name
        return new_name

    # -- shape editing -----------------------------------------------------

    def _find_shape(self, part_name: str, shape_index: int) -> tuple[dict[str, Any], dict[str, Any]]:
        part, _ = self._find_part_entry(part_name)
        shapes = part.setdefault("shapes", [])
        if not isinstance(shape_index, int) or shape_index < 0 or shape_index >= len(shapes):
            raise IndexError("Shape index is out of range for part %r" % part_name)
        shape = shapes[shape_index]
        if not isinstance(shape, dict):
            raise ValueError("Shape data must be an object")
        return part, shape

    def add_shape(self, part_name: str, shape_type: str = "block", *,
                  properties: dict[str, Any] | None = None, index: int | None = None) -> int:
        if shape_type not in SHAPE_TYPES:
            raise ValueError("Shape type must be one of: %s" % ", ".join(SHAPE_TYPES))
        if properties is not None and not isinstance(properties, dict):
            raise TypeError("Shape properties must be a dictionary")
        shape = copy.deepcopy(properties or {})
        shape["type"] = shape_type
        shape.setdefault("from", [-8, -8, -8])
        shape.setdefault("to", [8, 8, 8] if shape_type == "block" else [-8, -8, -8])
        shape.setdefault("position", [0, 0, 0])
        shape.setdefault("rotation", [0, 0, 0])
        shape.setdefault("scale", [1, 1, 1])
        shape.setdefault("uv", [0, 0])
        part, _ = self._find_part_entry(part_name)
        shapes = part.setdefault("shapes", [])
        _vector(shape.get("from"), 3, "Shape from")
        _vector(shape.get("to"), 3, "Shape to")
        _vector(shape.get("uv", [0, 0]), 2, "Shape UV")
        if index is None:
            shapes.append(shape)
            return len(shapes) - 1
        if not isinstance(index, int) or index < 0 or index > len(shapes):
            raise IndexError("Shape insertion index is out of range")
        shapes.insert(index, shape)
        return index

    def get_shape(self, part_name: str, shape_index: int) -> dict[str, Any]:
        _part, shape = self._find_shape(part_name, shape_index)
        return copy.deepcopy(shape)

    def update_shape(self, part_name: str, shape_index: int, properties: dict[str, Any]) -> None:
        if not isinstance(properties, dict):
            raise TypeError("Shape properties must be a dictionary")
        _part, shape = self._find_shape(part_name, shape_index)
        updated = copy.deepcopy(shape)
        updated.update(copy.deepcopy(properties))
        if updated.get("type") not in SHAPE_TYPES:
            raise ValueError("Unsupported Mine-imator shape type")
        _vector(updated.get("from"), 3, "Shape from")
        _vector(updated.get("to"), 3, "Shape to")
        shape.clear()
        shape.update(updated)

    def delete_shape(self, part_name: str, shape_index: int) -> None:
        part, _shape = self._find_shape(part_name, shape_index)
        part["shapes"].pop(shape_index)

    # -- transforms, bend, texture and UV ---------------------------------

    def set_transform(self, target: str, *, position: Any = _MISSING,
                      rotation: Any = _MISSING, scale: Any = _MISSING,
                      shape_index: int | None = None) -> None:
        if shape_index is None:
            item, _parent = self._find_part_entry(target)
        else:
            _part, item = self._find_shape(target, shape_index)
        for key, value in (("position", position), ("rotation", rotation), ("scale", scale)):
            if value is _MISSING:
                continue
            vector = _vector(value, 3, key)
            if key == "scale" and any(abs(component) < 1e-12 for component in vector):
                raise ValueError("Scale components must be non-zero")
            default = [1, 1, 1] if key == "scale" else [0, 0, 0]
            if vector == default:
                item.pop(key, None)
            else:
                item[key] = vector

    def set_bend(self, part_name: str, bend: dict[str, Any] | None) -> None:
        part, _ = self._find_part_entry(part_name)
        if bend is None:
            part.pop("bend", None)
            return
        if not isinstance(bend, dict):
            raise TypeError("Bend settings must be a dictionary or None")
        result = copy.deepcopy(bend)
        axis = result.get("part")
        if axis not in VALID_BEND_PARTS:
            raise ValueError("Bend part must be one of: %s" % ", ".join(PART_BEND_AXES))
        if ("offset" not in result or isinstance(result["offset"], bool)
                or not isinstance(result["offset"], (int, float))
                or not math.isfinite(float(result["offset"]))):
            raise ValueError("Bend settings require a finite numeric offset")
        if "size" in result and result["size"] is not None and (
            isinstance(result["size"], bool) or not isinstance(result["size"], (int, float))
            or not math.isfinite(float(result["size"]))
        ):
            raise ValueError("Bend size must be numeric or None")
        axes = result.get("axis", [])
        if isinstance(axes, str):
            axes = [axes]
        if not isinstance(axes, list) or any(a not in ("x", "y", "z") for a in axes):
            raise ValueError("Bend axis must contain x, y, or z")
        result["axis"] = axes
        part["bend"] = result

    def set_texture(self, target: str, texture: str | None, *,
                    texture_size: Any = _MISSING, shape_index: int | None = None) -> None:
        if texture is not None and (not isinstance(texture, str) or not texture):
            raise ValueError("Texture must be a non-empty path or None for inheritance")
        if shape_index is None:
            item, _parent = self._find_part_entry(target)
        else:
            _part, item = self._find_shape(target, shape_index)
        if texture is None:
            item.pop("texture", None)
            item.pop("texture_size", None)
            return
        item["texture"] = texture
        if texture_size is not _MISSING:
            item["texture_size"] = _vector(texture_size, 2, "Texture size")
        # When omitted, Mine-imator inherits the parent's texture dimensions.
        # Do not write a guessed size into the document.

    def effective_texture(self, part_name: str, shape_index: int | None = None) -> tuple[str | None, tuple[float, float] | None]:
        """Resolve explicit shape/part texture overrides using MI inheritance."""
        chain = []
        part, parent = self._find_part_entry(part_name)
        chain.append(part)
        while parent is not None:
            chain.append(parent)
            _unused, parent = self._find_part_entry(parent["name"])
        texture = self._data.get("texture")
        size = self._data.get("texture_size", [64, 64])
        for node in reversed(chain):
            if isinstance(node.get("texture"), str):
                texture = node["texture"]
                size = node.get("texture_size", size)
        if shape_index is not None:
            _owner, shape = self._find_shape(part_name, shape_index)
            if isinstance(shape.get("texture"), str):
                texture = shape["texture"]
                size = shape.get("texture_size", size)
        if not isinstance(size, (list, tuple)) or len(size) != 2:
            size = (64, 64)
        return texture, (float(size[0]), float(size[1]))

    def set_uv(self, part_name: str, shape_index: int, uv: Any) -> None:
        _part, shape = self._find_shape(part_name, shape_index)
        shape["uv"] = _vector(uv, 2, "Shape UV")

    def set_model_texture(self, texture: str | None, *, texture_size: Any = _MISSING) -> None:
        if texture is None:
            self._data.pop("texture", None)
        elif isinstance(texture, str) and texture:
            self._data["texture"] = texture
        else:
            raise ValueError("Model texture must be a non-empty path or None")
        if texture_size is not _MISSING:
            self._data["texture_size"] = _vector(texture_size, 2, "Texture size")

    def set_floor_box_uvs(self, enabled: bool) -> None:
        self._data["floor_box_uvs"] = bool(enabled)

    def set_model_scale(self, scale: Any) -> None:
        vector = _vector(scale, 3, "Model scale")
        if any(abs(component) < 1e-12 for component in vector):
            raise ValueError("Scale components must be non-zero")
        if vector == [1.0, 1.0, 1.0]:
            self._data.pop("scale", None)
        else:
            self._data["scale"] = vector

    def set_visible(self, target: str, visible: bool, *, shape_index: int | None = None) -> None:
        if shape_index is None:
            item, _parent = self._find_part_entry(target)
        else:
            _part, item = self._find_shape(target, shape_index)
        if visible:
            item.pop("visible", None)
        else:
            item["visible"] = False

    def set_shape_flags(
        self,
        part_name: str,
        shape_index: int,
        *,
        texture_mirror: Any = _MISSING,
        invert: Any = _MISSING,
        hide_front: Any = _MISSING,
        hide_back: Any = _MISSING,
        face_camera: Any = _MISSING,
        is_3d: Any = _MISSING,
        inflate: Any = _MISSING,
        bend: Any = _MISSING,
        use_model_color: Any = _MISSING,
    ) -> None:
        _part, shape = self._find_shape(part_name, shape_index)
        bool_fields = (
            ("texture_mirror", texture_mirror, False),
            ("invert", invert, False),
            ("hide_front", hide_front, False),
            ("hide_back", hide_back, False),
            ("face_camera", face_camera, False),
            ("3d", is_3d, False),
            ("bend", bend, True),
            ("use_model_color", use_model_color, False),
        )
        for key, value, default in bool_fields:
            if value is _MISSING:
                continue
            flag = bool(value)
            if flag == default:
                shape.pop(key, None)
            else:
                shape[key] = flag
        if inflate is not _MISSING:
            if isinstance(inflate, bool) or not isinstance(inflate, (int, float)) or not math.isfinite(float(inflate)):
                raise ValueError("Shape inflate must be a finite number")
            val = float(inflate)
            if abs(val) < 1e-12:
                shape.pop("inflate", None)
            else:
                shape["inflate"] = val

    def effective_color(self, part_name: str, shape_index: int | None = None) -> dict[str, Any]:
        """Resolve inherited color_blend, color_alpha, color_emissive, color_mix, color_mix_percent."""
        chain = []
        part, parent = self._find_part_entry(part_name)
        chain.append(part)
        while parent is not None:
            chain.append(parent)
            _unused, parent = self._find_part_entry(parent["name"])
        nodes = list(reversed(chain))
        if shape_index is not None:
            _owner, shape = self._find_shape(part_name, shape_index)
            nodes.append(shape)

        blend = (1.0, 1.0, 1.0)
        alpha = 1.0
        emissive = 0.0
        mix = (0.0, 0.0, 0.0)
        mix_percent = 0.0
        for node in nodes:
            inherit = node.get("color_inherit", True) is not False
            node_blend = model_geometry.parse_color(node.get("color_blend"), (1.0, 1.0, 1.0))
            node_alpha = float(node.get("color_alpha", 1.0) if node.get("color_alpha") is not None else 1.0)
            node_emissive = float(node.get("color_emissive", node.get("color_brightness", 0.0)) or 0.0)
            node_mix = model_geometry.parse_color(node.get("color_mix"), (0.0, 0.0, 0.0))
            node_mix_pct = float(node.get("color_mix_percent", 0.0) or 0.0)
            if inherit:
                blend = (blend[0] * node_blend[0], blend[1] * node_blend[1], blend[2] * node_blend[2])
                alpha *= node_alpha
                emissive = min(1.0, max(0.0, emissive + node_emissive))
                mix = (min(1.0, mix[0] + node_mix[0]), min(1.0, mix[1] + node_mix[1]), min(1.0, mix[2] + node_mix[2]))
                mix_percent = min(1.0, max(0.0, mix_percent + node_mix_pct))
            else:
                blend = node_blend
                alpha = node_alpha
                emissive = min(1.0, max(0.0, node_emissive))
                mix = node_mix
                mix_percent = min(1.0, max(0.0, node_mix_pct))
        return {
            "color_blend": blend,
            "color_alpha": alpha,
            "color_emissive": emissive,
            "color_mix": mix,
            "color_mix_percent": mix_percent,
        }

    def validate(self) -> tuple[str, ...]:
        """Return structural validation errors without modifying the document."""
        errors = []
        seen = set()
        for part, _parent in _walk_parts(self._data["parts"]):
            name = part.get("name") if isinstance(part, dict) else None
            if not isinstance(name, str) or not name:
                errors.append("Every part needs a non-empty string name")
                continue
            if name in seen:
                errors.append("Duplicate part name: %s" % name)
            seen.add(name)
            for shape_index, shape in enumerate(part.get("shapes", [])):
                label = "%s shape %d" % (name, shape_index)
                if not isinstance(shape, dict):
                    errors.append("%s is not an object" % label)
                    continue
                if shape.get("type") not in SHAPE_TYPES:
                    errors.append("%s has an unsupported type" % label)
                for key in ("from", "to"):
                    try:
                        _vector(shape.get(key), 3, label + " " + key)
                    except ValueError as exc:
                        errors.append(str(exc))
                try:
                    _vector(shape.get("uv", [0, 0]), 2, label + " uv")
                except ValueError as exc:
                    errors.append(str(exc))
        return tuple(errors)
