"""Live synchronization between ModelDocument (.mimodel) and Blender objects."""

from __future__ import annotations

import math
import os
import uuid
from pathlib import Path

import bpy
try:
    import numpy as np
except ImportError:
    np = None
from mathutils import Matrix, Vector

from ..core import assets as mi_assets
from ..core import math3d as gm
from ..core import model_geometry as geo
from .materials import get_or_create_material, load_image_cached
from .performance import get_performance_settings


UNIT_SCALE = 1.0 / 16.0
MODEL_COLLECTION_NAME = "MI Model Editor"


def _srgb_to_linear(c):
    def ch(v):
        v = max(0.0, min(1.0, float(v)))
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return (ch(c[0]), ch(c[1]), ch(c[2]))


def _gm_to_blender_matrix(m, unit=UNIT_SCALE):
    c_mat = Matrix.Diagonal((unit, -unit, unit, 1.0))
    c_inv = Matrix.Diagonal((1.0 / unit, -1.0 / unit, 1.0 / unit, 1.0))
    gm_mat = Matrix((
        (m[0], m[4], m[8], m[12]),
        (m[1], m[5], m[9], m[13]),
        (m[2], m[6], m[10], m[14]),
        (0.0, 0.0, 0.0, 1.0),
    ))
    return c_mat @ gm_mat @ c_inv


def _mi_local_basis(position, rotation, unit=UNIT_SCALE):
    """Convert Mine-imator (position, rotation_deg) to a Blender 4x4 basis matrix."""
    m = gm.build(
        float(position[0]), float(position[1]), float(position[2]),
        float(rotation[0]), float(rotation[1]), float(rotation[2]),
        1.0, 1.0, 1.0,
    )
    return _gm_to_blender_matrix(m, unit=unit)


def _ensure_collection(context, name=MODEL_COLLECTION_NAME):
    scene = context.scene
    coll = bpy.data.collections.get(name)
    if coll is None:
        coll = bpy.data.collections.new(name)
        scene.collection.children.link(coll)
    elif coll.name not in scene.collection.children:
        try:
            scene.collection.children.link(coll)
        except RuntimeError:
            pass
    return coll


def _link_to_collection(obj, collection):
    if obj.name not in collection.objects:
        collection.objects.link(obj)


def _resolve_texture_path(texture_name: str | None, source_path: str | None) -> str | None:
    if not texture_name:
        return None
    candidate = Path(texture_name)
    if candidate.is_file():
        return str(candidate)
    if source_path:
        base_dir = str(Path(source_path).resolve().parent)
        found = mi_assets.find_project_file(base_dir, texture_name)
        if found is None and not os.path.splitext(texture_name)[1]:
            found = mi_assets.find_project_file(base_dir, texture_name + ".png")
        if found:
            return found
    return None


def _load_image_cached(filepath: str | None):
    if not filepath:
        return None
    norm = os.path.normcase(os.path.abspath(filepath))
    for img in bpy.data.images:
        img_path = getattr(img, "filepath", "")
        if img_path and os.path.normcase(os.path.abspath(bpy.path.abspath(img_path))) == norm:
            return img
    try:
        return bpy.data.images.load(filepath, check_existing=True)
    except Exception:
        return None


def _image_alpha_sampler(img):
    if img is None or np is None:
        return None
    try:
        w, h = img.size
        if w <= 0 or h <= 0:
            return None
        px = np.asarray(img.pixels[:], dtype=np.float32).reshape(h, w, 4)
        alpha = np.flipud(px[:, :, 3]).copy()
        sampler = lambda x, y, a=alpha, iw=w, ih=h: float(a[y, x]) if (0 <= x < iw and 0 <= y < ih) else 0.0
        # gen_plane_3d expects the source image dimensions as well as its
        # pixel sampler so UV coordinates map to the correct texels.
        return (w, h, sampler)
    except Exception:
        return None


def _get_or_create_material(key: geo.MatKey, texture_abs_path: str | None, *, use_cache: bool = True):
    mat_tag = f"MI_Model_{hash((key, texture_abs_path)) & 0xffffffff:08x}"
    if use_cache:
        existing = bpy.data.materials.get(mat_tag)
        if existing is not None:
            return existing

    mat = bpy.data.materials.new(mat_tag)
    try:
        mat.use_nodes = True
    except AttributeError:
        pass

    semi = key.alpha < 0.999
    if hasattr(mat, "surface_render_method"):
        mat.surface_render_method = "BLENDED" if semi else "DITHERED"
    if hasattr(mat, "blend_method"):
        try:
            mat.blend_method = "BLEND" if semi else "HASHED"
        except TypeError:
            pass
    if hasattr(mat, "show_transparent_back"):
        mat.show_transparent_back = not key.cull
    mat.use_backface_culling = key.cull

    color = _srgb_to_linear(key.color)
    mat.diffuse_color = (color[0], color[1], color[2], key.alpha)

    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    bsdf = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    out = next((n for n in nodes if n.type == "OUTPUT_MATERIAL"), None)
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    if out is None:
        out = nodes.new("ShaderNodeOutputMaterial")
        links.new(bsdf.outputs[0], out.inputs[0])

    s_base = bsdf.inputs.get("Base Color")
    s_alpha = bsdf.inputs.get("Alpha")
    s_rough = bsdf.inputs.get("Roughness")
    s_metal = bsdf.inputs.get("Metallic")
    s_sss = bsdf.inputs.get("Subsurface Weight") or bsdf.inputs.get("Subsurface")
    s_sss_color = bsdf.inputs.get("Subsurface Color")
    s_ecol = bsdf.inputs.get("Emission Color") or bsdf.inputs.get("Emission")
    s_estr = bsdf.inputs.get("Emission Strength")
    if s_rough is not None:
        s_rough.default_value = key.roughness
    if s_metal is not None:
        s_metal.default_value = key.metallic
    if s_sss is not None:
        s_sss.default_value = key.subsurface
    if s_sss_color is not None:
        s_sss_color.default_value = (*_srgb_to_linear(key.subsurface_color), 1.0)

    img = _load_image_cached(texture_abs_path)
    color_out = None
    alpha_out = None
    if img is not None:
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = img
        tex.interpolation = "Closest"
        tex.extension = "REPEAT" if key.repeat else "EXTEND"
        tex.location = (-900, 0)
        color_out = tex.outputs["Color"]
        alpha_out = tex.outputs["Alpha"]

    # Blender 5.x exposes typed sockets on ShaderNodeMix. Keep the older
    # display names as fallbacks for mocked tests and compatible Blender builds.
    node_x = -650

    def blend_color(blend_type, source, target_color, factor=1.0):
        nonlocal node_x
        node = nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        node.blend_type = blend_type
        node.location = (node_x, 0)
        node_x += 220
        factor_socket = node.inputs.get("Factor_Float") or node.inputs.get("Factor")
        a_socket = node.inputs.get("A_Color") or node.inputs.get("A")
        b_socket = node.inputs.get("B_Color") or node.inputs.get("B")
        result_socket = node.outputs.get("Result_Color") or node.outputs.get("Result")
        if factor_socket is not None:
            factor_socket.default_value = factor
        if isinstance(source, tuple):
            a_socket.default_value = (*source, 1.0)
        else:
            links.new(source, a_socket)
        b_socket.default_value = (*target_color, 1.0)
        return result_socket

    current_color = color_out if color_out is not None else color
    if color_out is not None and color != (1.0, 1.0, 1.0):
        current_color = blend_color("MULTIPLY", current_color, color)
    if any(component > 0.0 for component in key.add):
        current_color = blend_color("ADD", current_color, _srgb_to_linear(key.add))
    if key.mix_pct > 0.0:
        current_color = blend_color("MIX", current_color, _srgb_to_linear(key.mix), key.mix_pct)

    if current_color is not color_out and color_out is not None:
        mat["mi_tinted"] = True
    if s_base is not None:
        if isinstance(current_color, tuple):
            s_base.default_value = (*current_color, 1.0)
        else:
            links.new(current_color, s_base)

    if alpha_out is not None and s_alpha is not None:
        if key.alpha < 0.999:
            math_mul = nodes.new("ShaderNodeMath")
            math_mul.operation = "MULTIPLY"
            math_mul.inputs[1].default_value = key.alpha
            links.new(alpha_out, math_mul.inputs[0])
            links.new(math_mul.outputs["Value"], s_alpha)
        else:
            links.new(alpha_out, s_alpha)
    elif s_alpha is not None:
        s_alpha.default_value = key.alpha

    if key.emissive > 0.0 and s_estr is not None:
        s_estr.default_value = key.emissive
        if s_ecol is not None:
            if isinstance(current_color, tuple):
                s_ecol.default_value = (*current_color, 1.0)
            else:
                links.new(current_color, s_ecol)

    return mat


def _build_shape_polys(
    shape: geo.ModelShape,
    part: geo.ModelPart,
    source_path: str | None,
    *,
    simplify_bends: bool = False,
    missing_textures: set[str] | None = None,
    rig_mode: bool = False,
):
    tex_name = shape.texture_name or part.texture_name
    tex_path = _resolve_texture_path(tex_name, source_path)
    if tex_name and tex_path is None and missing_textures is not None:
        missing_textures.add(tex_name)

    if shape.type == "block":
        sp = geo.gen_block(shape)
    elif shape.is3d:
        img = load_image_cached(tex_path)
        alpha_fn = _image_alpha_sampler(img)
        if alpha_fn is not None:
            sp = geo.gen_plane_3d(shape, alpha_fn)
        else:
            # Without readable alpha data, preserve the 3D construction rather
            # than silently flattening the model. Treat the unavailable texture
            # as fully opaque; its exact silhouette cannot be reconstructed.
            tex_w = max(1, int(math.ceil(float(shape.texture_size[0]))))
            tex_h = max(1, int(math.ceil(float(shape.texture_size[1]))))
            opaque_alpha = (tex_w, tex_h, lambda _x, _y: 1.0)
            sp = geo.gen_plane_3d(shape, opaque_alpha)
    else:
        sp = geo.gen_plane(shape)

    bend_style = "blocky" if simplify_bends else "realistic"
    if rig_mode:
        axis, cuts, fn, wfn = shape.rig_transform(bend_style)
        if simplify_bends and len(cuts) > 2:
            cuts = [cuts[0], cuts[-1]]
        sp = geo.apply_transform(sp, axis, cuts, fn, wfn)
    else:
        bend_vec = tuple(part.bend.default_angle) if part.bend is not None else (0.0, 0.0, 0.0)
        axis, cuts, fn = shape.transform(bend_vec, bend_style)
        if simplify_bends and len(cuts) > 2:
            cuts = [cuts[0], cuts[-1]]
        sp = geo.apply_transform(sp, axis, cuts, fn)

    px, py, pz = shape.position
    for poly in sp:
        poly.verts = [(v[0] + px, v[1] + py, v[2] + pz) for v in poly.verts]
    return sp, tex_path


def _populate_mesh_from_polys(mesh, polys, material, *, return_weights: bool = False):
    valid_polys = [p for p in polys if len(p.verts) >= 3]
    if not valid_polys:
        mesh.clear_geometry()
        mesh.materials.clear()
        return (False, []) if return_weights else False

    co = []
    uvl = []
    wl = []
    sizes = []
    for p in valid_polys:
        co += p.verts[::-1]
        uvl += p.uvs[::-1]
        n = len(p.verts)
        wl += p.weights[::-1] if p.weights else [0.0] * n
        sizes.append(n)

    if np is not None:
        arr = np.asarray(co, dtype=np.float64) * (UNIT_SCALE, -UNIT_SCALE, UNIT_SCALE)
        w_arr = np.asarray(wl, dtype=np.float64)
        keys = np.column_stack((np.round(arr, 5), np.round(w_arr, 3)))
        _k, first, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
        inv = inv.reshape(-1).tolist()
        verts = arr[first].tolist()
        vweights = w_arr[first].tolist()
    else:
        verts = []
        vweights = []
        vert_map = {}
        inv = []
        for (vx, vy, vz), wt in zip(co, wl):
            pt = (vx * UNIT_SCALE, -vy * UNIT_SCALE, vz * UNIT_SCALE)
            key = (round(pt[0], 5), round(pt[1], 5), round(pt[2], 5), round(float(wt), 3))
            idx = vert_map.get(key)
            if idx is None:
                idx = len(verts)
                vert_map[key] = idx
                verts.append(pt)
                vweights.append(float(wt))
            inv.append(idx)

    faces = []
    keep = []
    pos = 0
    for n in sizes:
        face = inv[pos:pos + n]
        pos += n
        ok = len(set(face)) >= 3
        keep.append(ok)
        if ok:
            faces.append(face)

    if not faces:
        mesh.clear_geometry()
        mesh.materials.clear()
        return (False, []) if return_weights else False

    mesh.clear_geometry()
    mesh.from_pydata(verts, [], faces)

    if np is not None:
        uv = np.asarray(uvl, dtype=np.float32).reshape(-1, 2)
        if not all(keep):
            uv = uv[np.repeat(np.asarray(keep), sizes)]
        uv[:, 1] = 1.0 - uv[:, 1]
        uv_flat = uv.ravel()
    else:
        uv_flat = []
        pos = 0
        for ok, n in zip(keep, sizes):
            if ok:
                for u, v in uvl[pos:pos + n]:
                    uv_flat.extend((float(u), 1.0 - float(v)))
            pos += n

    uv_layer = mesh.uv_layers.get("UVMap") or mesh.uv_layers.new(name="UVMap")
    uv_layer.data.foreach_set("uv", uv_flat)

    mesh.materials.clear()
    if material is not None:
        mesh.materials.append(material)
        mesh.polygons.foreach_set("material_index", [0] * len(faces))

    mesh.update()
    return (True, vweights) if return_weights else True


def _find_session_objects(model_uid: str):
    root_obj = None
    parts = {}
    shapes = {}
    for obj in list(bpy.data.objects):
        if obj.get("mi_model_uid") != model_uid:
            continue
        role = obj.get("mi_model_role")
        if role == "root":
            root_obj = obj
        elif role == "part":
            parts[obj.get("mi_part_name", "")] = obj
        elif role == "shape":
            shapes[(obj.get("mi_part_name", ""), int(obj.get("mi_shape_index", -1)))] = obj
    return root_obj, parts, shapes


def _remove_object(obj):
    data = getattr(obj, "data", None)
    bpy.data.objects.remove(obj, do_unlink=True)
    if data is not None and getattr(data, "users", 0) == 0 and isinstance(data, bpy.types.Mesh):
        bpy.data.meshes.remove(data)


def ensure_model_uid(session) -> str:
    uid = getattr(session, "model_uid", "")
    if not uid:
        uid = uuid.uuid4().hex[:12]
        session.model_uid = uid
    return uid


def _parse_parts_with_visibility(raw_data: dict, source_path: str | None):
    """Build a ModelFile view plus raw part metadata (including hidden parts/shapes)."""
    # ModelFile skips visible=False parts/shapes, so we walk raw_data alongside
    # a temporary visible copy when needed to keep Blender hierarchy complete.
    raw_parts = {}

    def walk_raw(items, parent_name=None):
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            raw_parts[item["name"]] = (item, parent_name)
            walk_raw(item.get("parts") or [], item["name"])

    walk_raw(raw_data.get("parts") or [])
    base_dir = os.path.dirname(source_path) if source_path else None
    model_file = geo.ModelFile(raw_data, "file" if base_dir else "mc", base_dir)
    return raw_parts, model_file


def _apply_face_camera_constraint(context, shape_obj, enabled: bool) -> None:
    constraints = getattr(shape_obj, "constraints", None)
    if enabled:
        shape_obj["mi_face_camera"] = True
        if constraints is not None:
            existing = next((c for c in constraints if getattr(c, "name", "") == "MI_FaceCamera"), None)
            cam = getattr(getattr(context, "scene", None), "camera", None)
            if existing is None:
                existing = constraints.new("TRACK_TO")
                existing.name = "MI_FaceCamera"
                existing.track_axis = "TRACK_NEGATIVE_Y"
                existing.up_axis = "UP_Z"
            if cam is not None:
                existing.target = cam
    else:
        if "mi_face_camera" in shape_obj:
            del shape_obj["mi_face_camera"]
        if constraints is not None:
            for c in list(constraints):
                if getattr(c, "name", "") == "MI_FaceCamera":
                    constraints.remove(c)


def sync_model_to_blender(context, document, session, *, full_rebuild: bool = False):
    """Synchronize a ModelDocument into live, editable Blender objects in place."""
    perf = get_performance_settings(getattr(context, "scene", None))
    model_uid = ensure_model_uid(session)
    coll = _ensure_collection(context)

    if full_rebuild:
        clear_model_from_blender(model_uid)

    root_obj, existing_parts, existing_shapes = _find_session_objects(model_uid)
    raw_data = document.to_data()
    raw_parts, model_file = _parse_parts_with_visibility(raw_data, document.source_path)

    root_name = document.name or "MI Model"
    if root_obj is None:
        root_obj = bpy.data.objects.new(root_name, None)
        root_obj.empty_display_type = "PLAIN_AXES"
        root_obj.empty_display_size = 0.5
        root_obj["mi_model_uid"] = model_uid
        root_obj["mi_model_role"] = "root"
    else:
        root_obj.name = root_name
    _link_to_collection(root_obj, coll)
    root_obj["mi_model_filepath"] = document.source_path or ""

    kept_parts = set()
    kept_shapes = set()
    missing_textures: set[str] = set()

    # Create or update every part in hierarchy order (parents appear before children in raw_parts)
    part_objects = {}
    for part_name, (raw_part, parent_name) in raw_parts.items():
        kept_parts.add(part_name)
        part_obj = existing_parts.get(part_name)
        if part_obj is None:
            part_obj = bpy.data.objects.new(part_name, None)
            part_obj.empty_display_type = "PLAIN_AXES"
            part_obj.empty_display_size = 0.25
            part_obj["mi_model_uid"] = model_uid
            part_obj["mi_model_role"] = "part"
            part_obj["mi_part_name"] = part_name
        else:
            part_obj.name = part_name
        _link_to_collection(part_obj, coll)
        part_objects[part_name] = part_obj

        parent_obj = part_objects.get(parent_name) if parent_name else root_obj
        if part_obj.parent != parent_obj:
            part_obj.parent = parent_obj
            part_obj.matrix_parent_inverse = Matrix.Identity(4)

        parsed_part = model_file.part_map.get(part_name)
        parsed_parent = model_file.part_map.get(parent_name) if parent_name else None
        if parsed_part is not None:
            local_m = gm.create(parsed_part.position, parsed_part.rotation, (1.0, 1.0, 1.0))
            if parsed_parent is not None and parsed_parent.bend is not None and parsed_part.lock_bend:
                local_m = gm.multiply(local_m, parsed_parent.bend_matrix(parsed_parent.bend.default_angle))
            part_obj.matrix_basis = _gm_to_blender_matrix(local_m)
        else:
            pos = geo.point3d(raw_part.get("position"), (0.0, 0.0, 0.0))
            rot = geo.point3d(raw_part.get("rotation"), (0.0, 0.0, 0.0))
            part_obj.matrix_basis = _mi_local_basis(pos, rot)

        visible = raw_part.get("visible", True) is not False
        part_obj.hide_viewport = not visible
        part_obj.hide_render = not visible

        # Sync shapes for this part
        raw_shapes = raw_part.get("shapes") or []
        parsed_shape_iter = iter(parsed_part.shapes) if parsed_part is not None else iter(())
        for shape_idx, raw_shape in enumerate(raw_shapes):
            if not isinstance(raw_shape, dict):
                continue
            shape_visible = raw_shape.get("visible", True) is not False
            parsed_shape = None
            if parsed_part is not None and shape_visible and raw_shape.get("type") in ("block", "plane"):
                parsed_shape = next(parsed_shape_iter, None)

            key = (part_name, shape_idx)
            kept_shapes.add(key)
            shape_name = f"{part_name}_shape_{shape_idx}"
            shape_obj = existing_shapes.get(key)
            if shape_obj is None:
                mesh = bpy.data.meshes.new(shape_name)
                shape_obj = bpy.data.objects.new(shape_name, mesh)
                shape_obj["mi_model_uid"] = model_uid
                shape_obj["mi_model_role"] = "shape"
                shape_obj["mi_part_name"] = part_name
                shape_obj["mi_shape_index"] = shape_idx
            else:
                shape_obj.name = shape_name
            _link_to_collection(shape_obj, coll)

            if shape_obj.parent != part_obj:
                shape_obj.parent = part_obj
                shape_obj.matrix_parent_inverse = Matrix.Identity(4)
            shape_obj.matrix_basis = Matrix.Identity(4)

            shape_obj.hide_viewport = not (visible and shape_visible)
            shape_obj.hide_render = not (visible and shape_visible)

            if parsed_shape is not None and parsed_part is not None:
                polys, tex_path = _build_shape_polys(
                    parsed_shape,
                    parsed_part,
                    document.source_path,
                    simplify_bends=bool(perf.viewport_simplify_bends),
                    missing_textures=missing_textures,
                )
                mat_key = geo.MatKey(
                    tex_path,
                    parsed_shape.color_blend,
                    parsed_shape.color_alpha,
                    parsed_shape.color_emissive,
                    parsed_shape.color_mix,
                    parsed_shape.color_mix_percent,
                    (0.0, 0.0, 0.0),
                    False,
                    cull=parsed_shape.hide_back,
                )
                mat = get_or_create_material(
                    mat_key,
                    tex_path,
                    use_cache=bool(perf.material_cache),
                )
                _populate_mesh_from_polys(shape_obj.data, polys, mat)
                _apply_face_camera_constraint(context, shape_obj, parsed_shape.face_camera)
            else:
                shape_obj.data.clear_geometry()
                _apply_face_camera_constraint(context, shape_obj, False)

    # Clean up deleted shapes and parts
    for key, obj in existing_shapes.items():
        if key not in kept_shapes:
            _remove_object(obj)
    for part_name, obj in existing_parts.items():
        if part_name not in kept_parts:
            _remove_object(obj)

    # When deferred, Blender evaluates the completed batch after the operator
    # returns. When disabled, force a synchronous refresh before returning.
    if not getattr(perf, "deferred_depsgraph", True) and hasattr(context, "view_layer"):
        context.view_layer.update()

    if missing_textures and hasattr(session, "status"):
        session.status = "Warning: missing texture(s): " + ", ".join(sorted(missing_textures))

    return root_obj


def clear_model_from_blender(model_uid: str) -> int:
    """Remove all Blender objects belonging to a model editing session."""
    root_obj, parts, shapes = _find_session_objects(model_uid)
    removed = 0
    for obj in list(shapes.values()) + list(parts.values()):
        _remove_object(obj)
        removed += 1
    if root_obj is not None:
        _remove_object(root_obj)
        removed += 1
    return removed


def select_part_in_blender(context, model_uid: str, part_name: str) -> None:
    """Highlight the active part object in Blender's viewport/outliner."""
    _root, parts, _shapes = _find_session_objects(model_uid)
    target = parts.get(part_name)
    if target is None:
        return
    view_layer = getattr(context, "view_layer", None)
    for obj in bpy.data.objects:
        if obj.get("mi_model_uid") == model_uid:
            obj.select_set(obj == target)
    if view_layer is not None and hasattr(view_layer, "objects"):
        view_layer.objects.active = target
