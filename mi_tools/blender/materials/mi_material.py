"""Mine-imator-to-Blender material translation helpers."""

from __future__ import annotations

import hashlib
import os

import bpy


def srgb_to_linear(color):
    """Convert an sRGB 3-tuple to Blender linear RGB."""
    def _ch(v):
        v = min(max(float(v), 0.0), 1.0)
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return (_ch(color[0]), _ch(color[1]), _ch(color[2]))


def find_socket(sockets, *names):
    """Find a Blender node socket by identifier first, then by name."""
    for name in names:
        for sock in sockets:
            if getattr(sock, "identifier", None) == name:
                return sock
    for name in names:
        if isinstance(sockets, dict):
            if name in sockets:
                return sockets[name]
        else:
            for sock in sockets:
                if getattr(sock, "name", None) == name:
                    return sock
    return None


def material_cache_name(key, texture_abs_path: str | None, prefix: str = "MI_Model") -> str:
    """Return a deterministic, Blender-safe material name for a MatKey + texture path."""
    payload = f"{key!r}|{texture_abs_path or ''}".encode("utf-8")
    digest = hashlib.sha1(payload).hexdigest()[:10]
    base = os.path.splitext(os.path.basename(texture_abs_path))[0] if texture_abs_path else "color"
    return f"{prefix}_{base[:32]}_{digest}"


def load_image_cached(filepath: str | None):
    """Load an image once and set STRAIGHT alpha to match Mine-imator."""
    if not filepath:
        return None
    norm = os.path.normcase(os.path.abspath(filepath))
    for img in bpy.data.images:
        img_path = getattr(img, "filepath", "")
        if img_path and os.path.normcase(os.path.abspath(bpy.path.abspath(img_path))) == norm:
            if hasattr(img, "alpha_mode"):
                img.alpha_mode = "STRAIGHT"
            return img
    try:
        img = bpy.data.images.load(filepath, check_existing=True)
        if img is not None and hasattr(img, "alpha_mode"):
            img.alpha_mode = "STRAIGHT"
        return img
    except Exception:
        return None


def get_or_create_material(key, texture_abs_path: str | None, *, use_cache: bool = True, prefix: str = "MI_Model"):
    """Build or reuse a Principled BSDF material matching Mine-imator shading."""
    mat_name = material_cache_name(key, texture_abs_path, prefix=prefix)
    if use_cache:
        existing = bpy.data.materials.get(mat_name)
        if existing is not None:
            return existing

    mat = bpy.data.materials.new(mat_name)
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

    color = srgb_to_linear(key.color)
    add = srgb_to_linear(key.add)
    mixc = srgb_to_linear(key.mix)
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

    s_base = find_socket(bsdf.inputs, "Base Color")
    s_alpha = find_socket(bsdf.inputs, "Alpha")
    s_rough = find_socket(bsdf.inputs, "Roughness")
    s_ecol = find_socket(bsdf.inputs, "Emission Color", "Emission")
    s_estr = find_socket(bsdf.inputs, "Emission Strength")
    if s_rough is not None:
        s_rough.default_value = getattr(key, "roughness", 1.0)

    img = load_image_cached(texture_abs_path)
    color_out = None
    alpha_out = None
    x = -900
    if img is not None:
        tex = nodes.new("ShaderNodeTexImage")
        tex.image = img
        tex.interpolation = "Closest"
        tex.extension = "REPEAT" if key.repeat else "EXTEND"
        tex.location = (x, 0)
        color_out = tex.outputs["Color"]
        alpha_out = tex.outputs["Alpha"]
        x += 250

    def _mix(blend_type, a_val, b_val, fac=1.0):
        nonlocal x
        node = nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        node.blend_type = blend_type
        node.location = (x, 0)
        x += 200
        f_sock = find_socket(node.inputs, "Factor_Float", "Factor")
        a_sock = find_socket(node.inputs, "A_Color", "A")
        b_sock = find_socket(node.inputs, "B_Color", "B")
        res_sock = find_socket(node.outputs, "Result_Color", "Result")
        if f_sock is not None:
            f_sock.default_value = fac
        if a_sock is not None:
            if isinstance(a_val, tuple):
                a_sock.default_value = (a_val[0], a_val[1], a_val[2], 1.0)
            else:
                links.new(a_val, a_sock)
        if b_sock is not None:
            b_sock.default_value = (b_val[0], b_val[1], b_val[2], 1.0)
        return res_sock

    cur = color_out
    if cur is None:
        cur = tuple(color)
    elif key.color != (1.0, 1.0, 1.0):
        cur = _mix("MULTIPLY", cur, color)
    if any(c > 0.0 for c in key.add):
        cur = _mix("ADD", cur, add)
    if key.mix_pct > 0.0:
        cur = _mix("MIX", cur, mixc, key.mix_pct)

    if s_base is not None:
        if isinstance(cur, tuple):
            s_base.default_value = (cur[0], cur[1], cur[2], 1.0)
        else:
            links.new(cur, s_base)

    if s_alpha is not None:
        a_sock = alpha_out
        if a_sock is not None and key.alpha < 0.999:
            math_mul = nodes.new("ShaderNodeMath")
            math_mul.operation = "MULTIPLY"
            math_mul.inputs[1].default_value = key.alpha
            links.new(a_sock, math_mul.inputs[0])
            a_sock = math_mul.outputs[0]
        if key.cull and (a_sock is not None or key.alpha < 0.999):
            geo_n = nodes.new("ShaderNodeNewGeometry")
            inv = nodes.new("ShaderNodeMath")
            inv.operation = "SUBTRACT"
            inv.inputs[0].default_value = 1.0
            links.new(geo_n.outputs["Backfacing"], inv.inputs[1])
            mul_cull = nodes.new("ShaderNodeMath")
            mul_cull.operation = "MULTIPLY"
            if a_sock is not None:
                links.new(a_sock, mul_cull.inputs[0])
            else:
                mul_cull.inputs[0].default_value = key.alpha
            links.new(inv.outputs[0], mul_cull.inputs[1])
            a_sock = mul_cull.outputs[0]
        if a_sock is not None:
            links.new(a_sock, s_alpha)
        else:
            s_alpha.default_value = key.alpha

    if key.emissive > 0.0 and s_estr is not None:
        s_estr.default_value = key.emissive
        if s_ecol is not None:
            if isinstance(cur, tuple):
                s_ecol.default_value = (cur[0], cur[1], cur[2], 1.0)
            else:
                links.new(cur, s_ecol)

    return mat
