# Builds the Blender scene from a Mine-imator project (geometry, rigs, IK, bends, optional animation).

import math
from bisect import bisect_left
import os
import tempfile

import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector

from . import gm_math as gm
from . import mi_data
from . import core
from . import mi_animation
from . import mi_assets
from . import mi_geometry as geo
from .mi_geometry import MatKey

_MI_SIMPLEX_PERM = (
    151, 160, 137, 91, 90, 15, 131, 13, 201, 95, 96, 53, 194, 233, 7, 225, 140, 36, 103, 30, 69, 142, 8, 99, 37, 240, 21, 10, 23, 190, 6, 148, 247, 120, 234, 75, 0, 26, 197, 62, 94, 252, 219, 203, 117, 35, 11, 32, 57, 177, 33, 88, 237, 149, 56, 87, 174, 20, 125, 136, 171, 168, 68, 175, 74, 165, 71, 134, 139, 48, 27, 166, 77, 146, 158, 231, 83, 111, 229, 122, 60, 211, 133, 230, 220, 105, 92, 41, 55, 46, 245, 40, 244, 102, 143, 54, 65, 25, 63, 161, 1, 216, 80, 73, 209, 76, 132, 187, 208, 89, 18, 169, 200, 196, 135, 130, 116, 188, 159, 86, 164, 100, 109, 198, 173, 186, 3, 64, 52, 217, 226, 250, 124, 123, 5, 202, 38, 147, 118, 126, 255, 82, 85, 212, 207, 206, 59, 227, 47, 16, 58, 17, 182, 189, 28, 42, 223, 183, 170, 213, 119, 248, 152, 2, 44, 154, 163, 70, 221, 153, 101, 155, 167, 43, 172, 9, 129, 22, 39, 253, 19, 98, 108, 110, 79, 113, 224, 232, 178, 185, 112, 104, 218, 246, 97, 228, 251, 34, 242, 193, 238, 210, 144, 12, 191, 179, 162, 241, 81, 51, 145, 235, 249, 14, 239, 107, 49, 192, 214, 31, 181, 199, 106, 157, 184, 84, 204, 176, 115, 121, 50, 45, 127, 4, 150, 254, 138, 236, 205, 93, 222, 114, 67, 29, 24, 72, 243, 141, 128, 195, 78, 66, 215, 61, 156, 180
) * 2

IMAGE_RES_TYPES = ('skin', 'downloadedskin', 'downloaded_skin', 'texture', 'itemsheet', 'item_sheet',
                   'blocksheet', 'block_sheet', 'legacyblocksheet', 'particlesheet')


class Options:
    def __init__(self, **kw):
        self.version = kw.get('version', 'AUTO')
        self.mi_dir = kw.get('mi_dir', '')
        self.frame = int(kw.get('frame', 0))
        self.animation = bool(kw.get('animation', True))
        self.anim_step = max(1, int(kw.get('anim_step', 1)))
        self.project_tempo = max(1.0, min(1000.0, float(kw.get('project_tempo', 24.0))))
        self.scene_fps = max(1, min(1000, int(kw.get('scene_fps', 24))))
        self.unit_scale = float(kw.get('unit_scale', 1.0 / 16.0))
        self.import_hidden = bool(kw.get('import_hidden', True))
        self.pack_textures = bool(kw.get('pack_textures', True))
        self.merge_vertices = bool(kw.get('merge_vertices', True))
        self.depth_masks = bool(kw.get('depth_masks', True))
        self.rig = bool(kw.get('rig', True))
        self.ik = bool(kw.get('ik', True))
        self.ik_keep_pose = bool(kw.get('ik_keep_pose', True))
        self.bend_weights = bool(kw.get('bend_weights', True))
        self.standard_view = bool(kw.get('standard_view', True))
        self.curve_opt_tolerance = max(0.0, min(0.1, float(kw.get('curve_opt_tolerance', 0.001))))
        # --- Suite integration -------------------------------------------------------------
        self.asset_zip = kw.get('asset_zip', '') or ''        # explicit Minecraft asset ZIP (optional)
        self.outer_layers_3d = bool(kw.get('outer_layers_3d', False))  # voxel hat/jacket/sleeves/pants
        self.categories = kw.get('categories')                 # None = everything, else a set of Suite categories
        self.category_collections = kw.get('category_collections') or {}  # category -> bpy Collection


# ---------------------------------------------------------------------------
# Conversion de coordenadas
# ---------------------------------------------------------------------------

def gm_to_matrix(m):
    return Matrix(((m[0], m[4], m[8], m[12]),
                   (m[1], m[5], m[9], m[13]),
                   (m[2], m[6], m[10], m[14]),
                   (0.0, 0.0, 0.0, 1.0)))


class Converter:
    """Mine-imator (Z arriba, levogiro) -> Blender (Z arriba, dextrogiro)."""

    def __init__(self, unit):
        self.unit = unit
        self.C = Matrix.Diagonal((unit, -unit, unit, 1.0))
        self.Ci = Matrix.Diagonal((1.0 / unit, -1.0 / unit, 1.0 / unit, 1.0))

    def matrix(self, m):
        return self.C @ gm_to_matrix(m) @ self.Ci

    def point(self, p):
        u = self.unit
        return (p[0] * u, -p[1] * u, p[2] * u)


def decompose(W):
    """Devuelve (Wd, residuo) con Wd = Loc*Rot*Scale y W = Wd @ residuo."""
    try:
        loc, rot, sca = W.decompose()
        for i in range(3):
            if abs(sca[i]) < 1e-8:
                sca[i] = 1e-8
        Wd = Matrix.LocRotScale(loc, rot, sca)
        res = Wd.inverted_safe() @ W
        ident = Matrix.Identity(4)
        if all(abs(res[i][j] - ident[i][j]) < 1e-5 for i in range(4) for j in range(4)):
            res = None
        return Wd, res
    except (ValueError, ZeroDivisionError):
        return Matrix.Translation(W.to_translation()), None


# ---------------------------------------------------------------------------
# Texturas y materiales
# ---------------------------------------------------------------------------

class TextureLib:
    def __init__(self, assets, cache_dir, log):
        self.assets = assets
        self.cache_dir = cache_dir
        self.log = log
        self.images = {}
        self.alphas = {}
        self.missing = set()

    def image(self, ref):
        if ref is None:
            return None
        if ref in self.images:
            return self.images[ref]
        img = None
        kind, path = ref
        try:
            if kind == 'mc':
                fpath = self.assets.extract(path, self.cache_dir) if self.assets and self.assets.ok else None
            else:
                fpath = path
            if fpath and os.path.isfile(fpath):
                img = bpy.data.images.load(fpath, check_existing=True)
                img.alpha_mode = 'STRAIGHT'
        except RuntimeError as e:
            self.log("Texture could not be loaded %s: %s" % (path, e))
            img = None
        if img is None and ref not in self.missing:
            self.missing.add(ref)
            self.log("Texture not found: %s" % path)
        self.images[ref] = img
        return img

    def size(self, ref):
        img = self.image(ref)
        if img is None:
            return None
        return img.size[0], img.size[1]

    def alpha(self, ref):
        """(ancho, alto, fn(x, y) -> alfa) con y=0 arriba."""
        if ref in self.alphas:
            return self.alphas[ref]
        img = self.image(ref)
        result = None
        if img is not None and img.size[0] > 0 and img.size[1] > 0:
            w, h = img.size[0], img.size[1]
            try:
                import numpy as np
                arr = np.empty(w * h * 4, dtype=np.float32)
                img.pixels.foreach_get(arr)
                a = arr[3::4].reshape(h, w)
            except ImportError:
                px = list(img.pixels)
                a = [[px[(r * w + c) * 4 + 3] for c in range(w)] for r in range(h)]

            def fn(x, y, a=a, w=w, h=h):
                if x < 0 or y < 0 or x >= w or y >= h:
                    return 0.0
                return float(a[h - 1 - y][x])
            result = (w, h, fn)
            self.alphas[('array', ref)] = a
        self.alphas[ref] = result
        return result

    def partial_alpha(self, ref):
        """True si la textura tiene píxeles semitransparentes (ni 0 ni 1)."""
        if not self.alpha(ref):
            return False
        key = ('partial', ref)
        if key not in self.alphas:
            arr = self.alphas[('array', ref)]
            try:
                import numpy as np
                self.alphas[key] = bool(np.any((arr > 0.004) & (arr < 0.996)))
            except ImportError:
                self.alphas[key] = any(0.004 < v < 0.996 for row in arr for v in row)
        return self.alphas[key]

    def frames(self, ref):
        s = self.size(ref)
        if not s:
            return 1
        w, h = s
        if w > 0 and h > w and h % w == 0:
            return h // w
        return 1


def srgb_to_linear(c):
    """Los colores de Mine-imator estan en sRGB; los nodos de Blender son lineales."""
    def ch(v):
        v = min(max(float(v), 0.0), 1.0)
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return (ch(c[0]), ch(c[1]), ch(c[2]))


def _find_socket(sockets, *names):
    for n in names:
        for s in sockets:
            if s.identifier == n:
                return s
    for n in names:
        if n in sockets:
            return sockets[n]
    return None


class MaterialLib:
    def __init__(self, textures, prefix):
        self.textures = textures
        self.prefix = prefix
        self.cache = {}

    def get(self, key):
        if key in self.cache:
            return self.cache[key]
        img = self.textures.image(key.tex) if key.tex else None
        normal_img = self.textures.image(key.normal_tex) if key.normal_tex else None
        material_img = self.textures.image(key.material_tex) if key.material_tex else None
        base = os.path.splitext(img.name)[0] if img else 'color'
        mat = bpy.data.materials.new('%s_%s' % (self.prefix, base))
        self._setup(mat, key, img, normal_img, material_img)
        self.cache[key] = mat
        return mat

    def _setup(self, mat, key, img, normal_img=None, material_img=None):
        try:
            mat.use_nodes = True
        except AttributeError:
            pass
        # Transparencia: "Blended" (sin grano) solo para objetos con opacidad
        # parcial (lentes, rubores, sombras). Las texturas recortadas usan
        # "Dithered", que ordena bien la profundidad en EEVEE.
        semi = key.alpha < 0.999
        if hasattr(mat, 'surface_render_method'):
            mat.surface_render_method = 'BLENDED' if semi else 'DITHERED'
        if hasattr(mat, 'blend_method'):
            try:
                mat.blend_method = 'BLEND' if semi else 'HASHED'
            except TypeError:
                pass
        if hasattr(mat, 'shadow_method'):
            try:
                mat.shadow_method = 'HASHED'
            except TypeError:
                pass
        if hasattr(mat, 'show_transparent_back'):
            mat.show_transparent_back = not key.cull
        mat.use_backface_culling = key.cull
        color = srgb_to_linear(key.color)
        add = srgb_to_linear(key.add)
        mixc = srgb_to_linear(key.mix)
        mat.diffuse_color = (color[0], color[1], color[2], key.alpha)

        nt = mat.node_tree
        nodes, links = nt.nodes, nt.links
        bsdf = None
        for n in nodes:
            if n.type == 'BSDF_PRINCIPLED':
                bsdf = n
        out = None
        for n in nodes:
            if n.type == 'OUTPUT_MATERIAL':
                out = n
        if bsdf is None:
            bsdf = nodes.new('ShaderNodeBsdfPrincipled')
        if out is None:
            out = nodes.new('ShaderNodeOutputMaterial')
            links.new(bsdf.outputs[0], out.inputs[0])
        bsdf.location = (300, 0)
        out.location = (600, 0)

        s_base = _find_socket(bsdf.inputs, 'Base Color')
        s_alpha = _find_socket(bsdf.inputs, 'Alpha')
        s_rough = _find_socket(bsdf.inputs, 'Roughness')
        s_metal = _find_socket(bsdf.inputs, 'Metallic')
        s_spec = _find_socket(bsdf.inputs, 'Specular IOR Level', 'Specular')
        s_normal = _find_socket(bsdf.inputs, 'Normal')
        s_sss = _find_socket(bsdf.inputs, 'Subsurface Weight', 'Subsurface')
        s_sss_color = _find_socket(bsdf.inputs, 'Subsurface Color')
        s_ecol = _find_socket(bsdf.inputs, 'Emission Color', 'Emission')
        s_estr = _find_socket(bsdf.inputs, 'Emission Strength')
        if s_rough:
            s_rough.default_value = key.roughness
        if s_metal:
            s_metal.default_value = key.metallic
        if s_sss:
            s_sss.default_value = key.subsurface
        if s_sss_color:
            s_sss_color.default_value = (*key.subsurface_color, 1.0)
        # Keep Blender's physically based dielectric specular default instead of
        # forcing it to zero; Mine-imator's source material has no zero-specular override.

        color_out = None
        alpha_out = None
        x = -900
        if img is not None:
            tex = nodes.new('ShaderNodeTexImage')
            tex.image = img
            tex.interpolation = 'Closest'
            tex.extension = 'REPEAT' if key.repeat else 'EXTEND'
            tex.location = (x, 0)
            tex['mi_texture_role'] = 'base'
            tex['mi_texture_ref_path'] = bpy.path.abspath(img.filepath) if img is not None else ''
            color_out = tex.outputs['Color']
            alpha_out = tex.outputs['Alpha']
            x += 250

        def mix(blend, a, b_val, fac=1.0):
            nonlocal x
            n = nodes.new('ShaderNodeMix')
            n.data_type = 'RGBA'
            n.blend_type = blend
            n.location = (x, 0)
            x += 200
            f = _find_socket(n.inputs, 'Factor_Float')
            ia = _find_socket(n.inputs, 'A_Color')
            ib = _find_socket(n.inputs, 'B_Color')
            f.default_value = fac
            if isinstance(a, tuple):
                ia.default_value = (a[0], a[1], a[2], 1.0)
            else:
                links.new(a, ia)
            ib.default_value = (b_val[0], b_val[1], b_val[2], 1.0)
            return _find_socket(n.outputs, 'Result_Color')

        cur = color_out
        if cur is None:
            cur = tuple(color)
        elif key.color != (1.0, 1.0, 1.0):
            cur = mix('MULTIPLY', cur, color)
        if any(c > 0 for c in key.add):
            cur = mix('ADD', cur, add)
        if key.mix_pct > 0:
            cur = mix('MIX', cur, mixc, key.mix_pct)
        if cur is not color_out and color_out is not None:
            # Marks a texture that is tinted by Mine-imator's color. Post-import tools that rebuild the node
            # tree (MCprep material preparation) would drop these nodes, so the Suite leaves such materials alone.
            mat['mi_tinted'] = True

        if isinstance(cur, tuple):
            s_base.default_value = (cur[0], cur[1], cur[2], 1.0)
        else:
            links.new(cur, s_base)

        if s_alpha:
            a_sock = alpha_out
            if a_sock is not None and key.alpha < 1.0:
                m = nodes.new('ShaderNodeMath')
                m.operation = 'MULTIPLY'
                m.location = (x, -250)
                links.new(a_sock, m.inputs[0])
                m.inputs[1].default_value = key.alpha
                a_sock = m.outputs[0]
            if key.cull and (a_sock is not None or key.alpha < 1.0):
                # Ocultar caras traseras tambien en Cycles (alfa * (1 - Backfacing))
                geo_n = nodes.new('ShaderNodeNewGeometry')
                geo_n.location = (x - 200, -450)
                inv = nodes.new('ShaderNodeMath')
                inv.operation = 'SUBTRACT'
                inv.location = (x, -450)
                inv.inputs[0].default_value = 1.0
                links.new(geo_n.outputs['Backfacing'], inv.inputs[1])
                m = nodes.new('ShaderNodeMath')
                m.operation = 'MULTIPLY'
                m.location = (x + 200, -350)
                if a_sock is not None:
                    links.new(a_sock, m.inputs[0])
                else:
                    m.inputs[0].default_value = key.alpha
                links.new(inv.outputs[0], m.inputs[1])
                a_sock = m.outputs[0]
            if a_sock is not None:
                links.new(a_sock, s_alpha)
            else:
                s_alpha.default_value = key.alpha

        mapped_emissive_strength = None
        if material_img is not None and key.material_format in (1, 2):
            # Mine-imator material maps: 1 = SEUS, 2 = LabPBR.
            # These channels are linear data, so isolate them in a Non-Color
            # image datablock rather than changing a shared base-color image.
            material_image = material_img.copy()
            material_image.name = material_img.name + "_MI_Material"
            try:
                material_image.colorspace_settings.name = 'Non-Color'
            except (AttributeError, TypeError):
                pass
            material_node = nodes.new('ShaderNodeTexImage')
            material_node.image = material_image
            material_node.interpolation = 'Closest'
            material_node.extension = 'REPEAT' if key.repeat else 'EXTEND'
            material_node.location = (-900, -850)
            material_node['mi_texture_role'] = 'material'
            material_node['mi_texture_ref_path'] = bpy.path.abspath(material_image.filepath) if material_image is not None else ''
            material_node['mi_material_format'] = int(key.material_format)
            separate = nodes.new('ShaderNodeSeparateColor')
            separate.mode = 'RGB'
            separate.location = (-650, -850)
            links.new(material_node.outputs['Color'], separate.inputs['Color'])

            red = separate.outputs['Red']
            green = separate.outputs['Green']
            blue = separate.outputs['Blue']
            one_minus_red = nodes.new('ShaderNodeMath')
            one_minus_red.operation = 'SUBTRACT'
            one_minus_red.inputs[0].default_value = 1.0
            links.new(red, one_minus_red.inputs[1])
            if key.material_format == 2:
                rough_map = nodes.new('ShaderNodeMath')
                rough_map.operation = 'POWER'
                links.new(one_minus_red.outputs[0], rough_map.inputs[0])
                rough_map.inputs[1].default_value = 2.0
                metal_map = nodes.new('ShaderNodeMath')
                metal_map.operation = 'GREATER_THAN'
                links.new(green, metal_map.inputs[0])
                metal_map.inputs[1].default_value = 0.898
                alpha_less_one = nodes.new('ShaderNodeMath')
                alpha_less_one.operation = 'LESS_THAN'
                links.new(material_node.outputs['Alpha'], alpha_less_one.inputs[0])
                alpha_less_one.inputs[1].default_value = 1.0
                alpha_scaled = nodes.new('ShaderNodeMath')
                alpha_scaled.operation = 'DIVIDE'
                links.new(material_node.outputs['Alpha'], alpha_scaled.inputs[0])
                alpha_scaled.inputs[1].default_value = 0.9961
                emissive_map = nodes.new('ShaderNodeMath')
                emissive_map.operation = 'MULTIPLY'
                links.new(alpha_less_one.outputs[0], emissive_map.inputs[0])
                links.new(alpha_scaled.outputs[0], emissive_map.inputs[1])
                if s_sss is not None:
                    blue_threshold = nodes.new('ShaderNodeMath')
                    blue_threshold.operation = 'GREATER_THAN'
                    links.new(blue, blue_threshold.inputs[0])
                    blue_threshold.inputs[1].default_value = 0.255
                    blue_offset = nodes.new('ShaderNodeMath')
                    blue_offset.operation = 'SUBTRACT'
                    links.new(blue, blue_offset.inputs[0])
                    blue_offset.inputs[1].default_value = 0.255
                    blue_range = nodes.new('ShaderNodeMath')
                    blue_range.operation = 'DIVIDE'
                    links.new(blue_offset.outputs[0], blue_range.inputs[0])
                    blue_range.inputs[1].default_value = 0.745
                    sss_map = nodes.new('ShaderNodeMath')
                    sss_map.operation = 'MULTIPLY'
                    links.new(blue_threshold.outputs[0], sss_map.inputs[0])
                    links.new(blue_range.outputs[0], sss_map.inputs[1])
                    sss_scaled = nodes.new('ShaderNodeMath')
                    sss_scaled.operation = 'MULTIPLY'
                    links.new(sss_map.outputs[0], sss_scaled.inputs[0])
                    sss_scaled.inputs[1].default_value = key.subsurface
                    links.new(sss_scaled.outputs[0], s_sss)
            else:
                rough_map = one_minus_red
                metal_map = green
                emissive_map = blue

            if s_rough is not None:
                links.new(rough_map.outputs[0], s_rough)
            if s_metal is not None:
                links.new(metal_map.outputs[0], s_metal)
            if s_estr is not None and key.emissive > 0:
                emissive_strength = nodes.new('ShaderNodeMath')
                emissive_strength.operation = 'MULTIPLY'
                links.new(emissive_map.outputs[0], emissive_strength.inputs[0])
                emissive_strength.inputs[1].default_value = key.emissive
                mapped_emissive_strength = emissive_strength.outputs[0]
            try:
                material_image.pack()
            except RuntimeError:
                pass

        if normal_img is not None and s_normal is not None:
            # Normal maps are data, not display color. Use a separate image
            # datablock so a texture reused as base color keeps its sRGB setting.
            normal_image = normal_img.copy()
            normal_image.name = normal_img.name + "_MI_Normal"
            try:
                normal_image.colorspace_settings.name = 'Non-Color'
            except (AttributeError, TypeError):
                pass
            normal_tex = nodes.new('ShaderNodeTexImage')
            normal_tex.image = normal_image
            normal_tex.interpolation = 'Closest'
            normal_tex.extension = 'REPEAT' if key.repeat else 'EXTEND'
            normal_tex.location = (-900, -500)
            normal_tex['mi_texture_role'] = 'normal'
            normal_tex['mi_texture_ref_path'] = bpy.path.abspath(normal_image.filepath) if normal_image is not None else ''
            normal_map = nodes.new('ShaderNodeNormalMap')
            normal_map.location = (-650, -500)
            links.new(normal_tex.outputs['Color'], normal_map.inputs['Color'])
            links.new(normal_map.outputs['Normal'], s_normal)
            try:
                normal_image.pack()
            except RuntimeError:
                pass

        if key.emissive > 0 and s_ecol and s_estr:
            if isinstance(cur, tuple):
                s_ecol.default_value = (cur[0], cur[1], cur[2], 1.0)
            else:
                links.new(cur, s_ecol)
            if mapped_emissive_strength is not None:
                links.new(mapped_emissive_strength, s_estr)
            else:
                s_estr.default_value = key.emissive


# ---------------------------------------------------------------------------
# Importador
# ---------------------------------------------------------------------------

class Importer:
    def __init__(self, filepath, options, report=None, extras=None):
        self.filepath = filepath
        self.extras = extras      # optional Suite hooks (cameras, lights, scenery, paths...)
        self.local_fix = {}       # tl.id -> matrix applied to the right of the object's world matrix
        self.unit_scale_ids = set()  # tl.id of objects whose world scale is dropped (cameras, lights)
        self.stats = {}
        self.animation_baked = False
        self.animation_mode = 'none'
        self.opt = options
        self.messages = []
        self._report = report
        self.project = mi_data.Project(filepath, options.version)
        mi_dir = mi_assets.find_mineimator_dir(filepath, options.mi_dir, options.version)
        self.assets = mi_assets.MinecraftAssets(mi_dir, options.asset_zip)
        if not self.assets.ok:
            self.log("Warning: the Minecraft resources (Data/Minecraft) were not found. "
                     "Minecraft characters, blocks and items cannot be converted. "
                     "Set the Mine-imator folder in the options.")
        cache = os.path.join(tempfile.gettempdir(), 'mineimator_to_blender_cache')
        self.textures = TextureLib(self.assets, cache, self.log)
        self.materials = MaterialLib(self.textures, 'MI')
        self.conv = Converter(options.unit_scale)
        self.models = {}
        self.model_info = {}
        self.obj_alpha = {}
        self.objects = {}
        self.base_world = {}
        self.skipped = {}
        self.rigs = {}
        self.bone_of = {}
        self.rig_meshes = set()
        self.links = {}
        self.base_pf = {}
        self.base_residual = {}
        self.shear_warnings = set()
        self.frame_states = None
        self.skipped_category = {}
        self._missing_part_warnings = set()

    def log(self, msg):
        self.messages.append(msg)
        print('[Mine-imator] ' + msg)

    # -- modelos -----------------------------------------------------------

    def template_model(self, temp):
        if temp is None:
            return None, None
        key = temp.id
        if key in self.models:
            return self.models[key], self.model_info.get(key)
        model, info = None, None
        try:
            if temp.type == 'model':
                res = self.project.resource(temp.model_res)
                if res is not None:
                    path = mi_assets.find_project_file(self.project.folder, res.filename)
                    if path and path.lower().endswith(('.mimodel', '.json')):
                        model = geo.ModelFile.load_file(path)
                        if not model.parts:
                            model = None
                    if model is None:
                        self.log("Model could not be loaded '%s'" % res.filename)
            elif temp.type in ('char', 'spblock', 'bodypart') and self.assets.ok and temp.model_name:
                info = self.assets.resolve_character(temp.model_name, temp.model_state, special=(temp.type == 'spblock'))
                if info is None and temp.type == 'bodypart':
                    info = self.assets.resolve_character(temp.model_name, temp.model_state, special=True)
                if info:
                    data = self.assets.read_json(info['path'])
                    if isinstance(data, dict):
                        model = geo.ModelFile.load_data(data)
                if model is None:
                    self.log("Minecraft model not found: %s" % temp.model_name)
        except (OSError, ValueError, KeyError, TypeError) as e:
            self.log("Error loading the model of template '%s': %s" % (temp.name or temp.id, e))
            model = None
        self.models[key] = model
        self.model_info[key] = info
        return model, info

    def part_owner(self, tl):
        """Find the character/model timeline that owns a bodypart."""
        candidates = []
        if tl.part_of:
            candidates.append(tl.part_of)
        if tl.parent and tl.parent not in candidates:
            candidates.append(tl.parent)

        seen = set()
        for candidate in candidates:
            current = self.project.timelines.get(candidate)
            while current is not None and current.id not in seen:
                seen.add(current.id)
                if current.type in ('char', 'spblock', 'model'):
                    return current
                current = self.project.timelines.get(current.parent) if current.parent else None
        return None

    def part_lookup(self, tl):
        """Resolve a bodypart against its own template, then its owning model.

        Some project generations store the model reference on the character/model
        timeline rather than repeating it on every bodypart template.  Looking only
        at the bodypart template silently drops those meshes and excludes them from
        their armature.
        """
        if tl.type != 'bodypart':
            return None

        templates = []
        own_template = self.project.templates.get(tl.temp)
        if own_template is not None:
            templates.append(own_template)

        # Prefer the explicit part_of owner, then walk the hierarchy for older
        # projects where part_of is absent or points at an intermediate folder.
        owner_ids = []
        if tl.part_of:
            owner_ids.append(tl.part_of)
        parent_id = tl.parent
        while parent_id and parent_id not in owner_ids:
            owner_ids.append(parent_id)
            parent = self.project.timelines.get(parent_id)
            parent_id = parent.parent if parent is not None else None

        owner_templates = []
        for owner_id in owner_ids:
            owner = self.project.timelines.get(owner_id)
            if owner is None:
                continue
            if owner.type in ('char', 'spblock', 'model'):
                owner_template = self.project.templates.get(owner.temp)
                if owner_template is not None and owner_template not in templates:
                    owner_templates.append(owner_template)
        templates.extend(owner_templates)

        names = []
        for value in (
            tl.model_part_name,
            getattr(own_template, 'model_part_name', '') if own_template else '',
            getattr(owner_templates[0], 'model_part_name', '') if owner_templates else '',
            tl.name,
        ):
            value = str(value or '').strip()
            if value and value not in names:
                names.append(value)

        for template in templates:
            model, _info = self.template_model(template)
            if model is None or not model.part_map:
                continue
            for name in names:
                part = model.part_map.get(name)
                if part is not None:
                    return part
            # Be tolerant of case/whitespace differences in imported custom models.
            normalized = {str(key).strip().casefold(): part
                          for key, part in model.part_map.items()}
            for name in names:
                part = normalized.get(name.casefold())
                if part is not None:
                    return part

        warning_key = (tl.id, tl.temp, tuple(names))
        if warning_key not in self._missing_part_warnings:
            self._missing_part_warnings.add(warning_key)
            self.log(
                "Bodypart geometry unresolved for '%s' (timeline %s, template %s; "
                "tried part names: %s). Check the owning model/template and model_part_name."
                % (tl.name or tl.id, tl.id, tl.temp or 'none',
                   ', '.join(names) if names else 'none')
            )
        return None

    # -- texturas ----------------------------------------------------------

    def tex_override(self, st):
        """Textura del timeline: (hay_valor, texref). 'none' = sin textura explícita."""
        rid = st.inherit.get('TEXTURE_OBJ')
        if rid is None:
            return False, None
        if str(rid).lower() == 'none':
            return True, None
        ref = self.res_texref(rid)
        return (ref is not None), ref

    def normal_texref(self, st):
        """Resolve the inherited tangent-space normal-map resource, if present."""
        rid = st.inherit.get('TEXTURE_NORMAL_OBJ')
        return self.res_texref(rid) if rid is not None and str(rid).lower() != 'none' else None

    def material_tex_info(self, st):
        """Return the inherited material-map image reference and its Mine-imator format."""
        rid = st.inherit.get('TEXTURE_MATERIAL_OBJ')
        if rid is None or str(rid).lower() == 'none':
            return None, 0
        resource = self.project.resource(rid)
        if resource is None:
            return None, 0
        try:
            material_format = int(resource.data.get('material_format', 0) or 0)
        except (TypeError, ValueError):
            material_format = 0
        return self.res_texref(rid), material_format

    def res_texref(self, rid):
        res = self.project.resource(rid)
        if res is None:
            return None
        if res.type not in IMAGE_RES_TYPES and not res.filename.lower().endswith(('.png', '.jpg', '.jpeg', '.tga', '.bmp')):
            return None
        path = mi_assets.find_project_file(self.project.folder, res.filename)
        if not path:
            self.log("Resource not found: %s" % res.filename)
            return None
        return ('file', path)

    def model_texref(self, model, name):
        if not name:
            return None
        if model.source == 'file':
            p = mi_assets.find_project_file(model.base, name)
            if p is None and not os.path.splitext(name)[1]:
                p = mi_assets.find_project_file(model.base, name + '.png')
            if p is None:
                p = mi_assets.find_project_file(self.project.folder, name)
            if p is not None:
                return ('file', p)
        p = self.assets.texture_path(name) if self.assets.ok else None
        return ('mc', p) if p else None

    # -- geometria por timeline ----------------------------------------------

    def color_params(self, st):
        vi = st.inherit
        mul = vi.get('RGB_MUL') or mi_data.WHITE
        add = vi.get('RGB_ADD') or mi_data.BLACK
        roughness = min(1.0, max(0.0, float(vi.get('ROUGHNESS', 1.0) if vi.get('ROUGHNESS') is not None else 1.0)))
        metallic = min(1.0, max(0.0, float(vi.get('METALLIC', 0.0) or 0.0)))
        subsurface = min(1.0, max(0.0, float(vi.get('SUBSURFACE', 0.0) or 0.0)))
        subsurface_color = vi.get('SUBSURFACE_COLOR') or mi_data.WHITE
        return mul, add, float(vi.get('ALPHA', 1.0) or 0.0), float(vi.get('EMISSIVE', 0.0) or 0.0), \
            vi.get('MIX_COLOR') or mi_data.BLACK, float(vi.get('MIX_PERCENT', 0.0) or 0.0), \
            roughness, metallic, subsurface, subsurface_color

    def geometry(self, tl, st, rig=False):
        t = tl.type
        temp = self.project.templates.get(tl.temp)
        if t == 'bodypart':
            return self.geo_bodypart(tl, st, temp, rig)
        if t in mi_data.SHAPE_TYPES and temp is not None:
            return self.geo_shape(tl, st, temp)
        if t == 'item' and temp is not None:
            return self.geo_item(tl, st, temp)
        if t == 'block' and temp is not None:
            return self.geo_block(tl, st, temp)
        return None

    def geo_bodypart(self, tl, st, temp, rig=False):
        model, info = self.template_model(temp)
        part = self.part_lookup(tl)
        if part is None or not part.shapes:
            return None
        mul, add, alpha, emis, mixc, mixp, roughness, metallic, subsurface, subsurface_color = self.color_params(st)
        normal_tex = self.normal_texref(st)
        material_tex, material_format = self.material_tex_info(st)
        has_ov, override = self.tex_override(st)
        if not has_ov and temp is not None and temp.model_tex:
            override = self.res_texref(temp.model_tex)
        shape_tex = (info or {}).get('shape_texture') or {}
        shape_hide = set((info or {}).get('shape_hide') or [])
        shape_color = (info or {}).get('shape_color') or {}
        state_tex = (info or {}).get('texture')
        bend = mi_data._vec_bend(st.inherit)

        polys = []
        for shape in part.shapes:
            if shape.description and shape.description in shape_hide:
                continue
            if shape.color_alpha * alpha <= 0.001:
                continue
            # Textura
            texref = override
            if texref is None:
                name = shape.texture_name or part.texture_name
                if shape.description in shape_tex:
                    name = shape_tex[shape.description]
                elif state_tex and name == model.texture_name:
                    name = state_tex
                texref = self.model_texref(model, name)
            # Geometria
            if shape.type == 'block':
                sp = geo.gen_block(shape)
                if (self.opt.outer_layers_3d and model is not None and model.player_skin
                        and not shape.invert and max(shape.inflate) > 0.0):
                    # 3D outer layers: hat, jacket, sleeves and pants become one-texel-deep voxel shells
                    a = self.textures.alpha(texref) if texref else None
                    if a:
                        sp = geo.voxelize_block(sp, a, shape.texture_size, 1.0)
                        self.stats['3d_outer_layer'] = self.stats.get('3d_outer_layer', 0) + 1
                        self.stats['3d_outer_polys'] = self.stats.get('3d_outer_polys', 0) + len(sp)
                    else:
                        self.log("Warning: 3D outer layer '%s' needs a readable skin texture; kept the flat layer"
                                 % (shape.description or part.name))
            elif shape.is3d:
                a = self.textures.alpha(texref) if texref else None
                sp = geo.gen_plane_3d(shape, a) if a else geo.gen_plane(shape)
            else:
                sp = geo.gen_plane(shape)
            if rig:
                # Con esqueleto: malla sin doblar; el doblado lo hacen los huesos
                axis, cuts, fn, wfn = shape.rig_transform(self.project.bend_style)
                sp = geo.apply_transform(sp, axis, cuts, fn, wfn)
            else:
                axis, cuts, fn = shape.transform(bend, self.project.bend_style)
                sp = geo.apply_transform(sp, axis, cuts, fn)
            # Color
            color = shape.color_blend
            if shape.description in shape_color:
                color = geo._color_mul(color, mi_data.parse_color(shape_color[shape.description]))
            if shape.use_model_color and temp is not None and temp.model_use_blend_color:
                color = geo._color_mul(color, temp.model_blend_color)
            color = geo._color_mul(color, mul)
            mix_c, mix_p = (mixc, mixp) if mixp > 0 else (shape.color_mix, shape.color_mix_percent)
            key = MatKey(texref, color, shape.color_alpha * alpha, shape.color_emissive + emis, mix_c, mix_p, add, False, roughness=roughness, metallic=metallic, normal_tex=normal_tex, material_tex=material_tex, material_format=material_format, subsurface=subsurface, subsurface_color=subsurface_color)
            px, py, pz = shape.position
            for p in sp:
                p.verts = [(v[0] + px, v[1] + py, v[2] + pz) for v in p.verts]
                p.mat = key
            polys.extend(sp)
        return polys

    def geo_shape(self, tl, st, temp):
        polys = geo.gen_primitive(temp)
        mul, add, alpha, emis, mixc, mixp, roughness, metallic, subsurface, subsurface_color = self.color_params(st)
        normal_tex = self.normal_texref(st)
        material_tex, material_format = self.material_tex_info(st)
        has_ov, texref = self.tex_override(st)
        if not has_ov and temp.shape_tex:
            texref = self.res_texref(temp.shape_tex)
        key = MatKey(texref, mul, alpha, emis, mixc, mixp, add, True, roughness=roughness, metallic=metallic, normal_tex=normal_tex, material_tex=material_tex, material_format=material_format, subsurface=subsurface, subsurface_color=subsurface_color)
        for p in polys:
            p.mat = key
        return polys

    def geo_item(self, tl, st, temp):
        mul, add, alpha, emis, mixc, mixp, roughness, metallic, subsurface, subsurface_color = self.color_params(st)
        normal_tex = self.normal_texref(st)
        material_tex, material_format = self.material_tex_info(st)
        sheet = None
        texref = None
        slot = temp.item_slot
        if temp.item_name and self.assets.ok:
            slot = self.assets.item_slot(temp.item_name)
        if as_bool_num(st.values.get('CUSTOM_ITEM_SLOT')):
            slot = int(st.values.get('ITEM_SLOT', slot) or 0)
        # La textura del timeline (TEXTURE_OBJ) sustituye a la de la plantilla
        rid = st.inherit.get('TEXTURE_OBJ')
        res = self.project.resource(rid) if rid else None
        if res is None:
            res = self.project.resource(temp.item_tex)
        if res is not None:
            texref = self.res_texref(res.id)
            if res.type in ('itemsheet', 'item_sheet'):
                sheet = res.item_sheet_size
        if texref is None and self.assets.ok:
            name = temp.item_name or self.assets.item_texture_name(slot)
            p = self.assets.texture_path(name) if name else None
            if p:
                texref = ('mc', p)
            sheet = None
        if texref is None:
            return None
        a = self.textures.alpha(texref)
        if a is None:
            return None
        w, h, fn = a
        polys = geo.gen_item(w, h, fn, temp.item_3d, sheet, slot)
        key = MatKey(texref, mul, alpha, emis, mixc, mixp, add, False, roughness=roughness, metallic=metallic, normal_tex=normal_tex, material_tex=material_tex, material_format=material_format, subsurface=subsurface, subsurface_color=subsurface_color)
        for p in polys:
            p.mat = key
        return polys

    def geo_block(self, tl, st, temp):
        if not self.assets.ok or not temp.block_name:
            return None
        bs_path, state = self.assets.resolve_block(temp.block_name, temp.block_state)
        if not bs_path:
            self.log("Block not found: %s" % temp.block_name)
            return None
        mul, add, alpha, emis, mixc, mixp, roughness, metallic, subsurface, subsurface_color = self.color_params(st)
        normal_tex = self.normal_texref(st)
        material_tex, material_format = self.material_tex_info(st)
        bg = self.project.background
        grass = mi_data.parse_color(bg.get('grass_color'), (0.57, 0.74, 0.35))
        foliage = mi_data.parse_color(bg.get('foliage_color'), (0.47, 0.67, 0.19))
        water = mi_data.parse_color(bg.get('water_color'), (0.25, 0.46, 0.89))
        _has, override = self.tex_override(st)

        def tex_cb(name):
            p = self.assets.texture_path(name)
            return self.textures.frames(('mc', p)) if p else 1

        def tint_cb(name, idx):
            n = temp.block_name
            if 'water' in n:
                return water
            if 'leaves' in n or 'vine' in n:
                return foliage
            return grass

        faces = geo.gen_block_mc(self.assets, bs_path, state, tex_cb, tint_cb)
        polys = []
        rep = temp.block_repeat if temp.block_repeat_enable else (1, 1, 1)
        rx, ry, rz = (max(1, int(r)) for r in rep)
        for poly, texname, tint in faces:
            texref = override
            if texref is None:
                p = self.assets.texture_path(texname)
                texref = ('mc', p) if p else None
            color = geo._color_mul(mul, tint) if tint else mul
            key = MatKey(texref, color, alpha, emis, mixc, mixp, add, False, roughness=roughness, metallic=metallic, normal_tex=normal_tex, material_tex=material_tex, material_format=material_format, subsurface=subsurface, subsurface_color=subsurface_color)
            for ix in range(rx):
                for iy in range(ry):
                    for iz in range(rz):
                        verts = [(v[0] + 16 * ix, v[1] + 16 * iy, v[2] + 16 * iz) for v in poly.verts]
                        polys.append(geo.Poly(verts, poly.uvs, key))
        return polys

    # -- creacion de objetos ---------------------------------------------------

    def make_mesh(self, name, polys, residual, groups=None):
        polys = [p for p in polys if len(p.verts) >= 3]
        if not polys:
            return None
        # Todos los vértices de una vez (orden invertido: Mine-imator gira al revés)
        co = []
        uvl = []
        wl = []
        sizes = []
        for p in polys:
            co += p.verts[::-1]
            uvl += p.uvs[::-1]
            n = len(p.verts)
            wl += p.weights[::-1] if p.weights else [0.0] * n
            sizes.append(n)
        u = self.conv.unit
        arr = np.asarray(co, dtype=np.float64) * (u, -u, u)
        if residual is not None:
            R = np.array(residual, dtype=np.float64)
            arr = arr @ R[:3, :3].T + R[:3, 3]
        w = np.asarray(wl, dtype=np.float64)
        # Planos de dos caras: anverso y reverso coinciden exactamente. Con el culling de caras
        # traseras, Cycles puede golpear primero la cara de atrás (transparente) y perder también
        # la de delante. Se separa cada cara una distancia mínima a lo largo de su propia normal.
        starts = np.concatenate(([0], np.cumsum(sizes)))
        seen = {}
        for pi, n in enumerate(sizes):
            if n < 3:
                continue
            key = tuple(sorted(map(tuple, np.round(arr[starts[pi]:starts[pi] + n], 4).tolist())))
            seen.setdefault(key, []).append(pi)
        eps = 2e-4
        for pis in seen.values():
            if len(pis) < 2:
                continue
            for pi in pis:
                s, n = starts[pi], sizes[pi]
                P = arr[s:s + n]
                nrm = np.cross(P, np.roll(P, -1, axis=0)).sum(axis=0)
                ln = np.linalg.norm(nrm)
                if ln > 1e-12:
                    arr[s:s + n] = P + (nrm / ln) * eps
        if self.opt.merge_vertices:
            # Une vértices coincidentes (mismo sitio y mismo peso de doblado)
            keys = np.column_stack((np.round(arr, 5), np.round(w, 3)))
            _k, first, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
            inv = inv.reshape(-1)
            verts, vweights = arr[first], w[first]
        else:
            inv = np.arange(len(arr))
            verts, vweights = arr, w
        inv = inv.tolist()

        faces = []
        keep = []
        mats = []
        smooth = []
        matlist = []
        matidx = {}
        pos = 0
        for p, n in zip(polys, sizes):
            face = inv[pos:pos + n]
            pos += n
            ok = len(set(face)) >= 3
            keep.append(ok)
            if not ok:
                continue
            faces.append(face)
            mk = p.mat if p.mat is not None else MatKey()
            i = matidx.get(mk)
            if i is None:
                i = matidx[mk] = len(matlist)
                matlist.append(mk)
            mats.append(i)
            smooth.append(bool(p.smooth))
        if not faces:
            return None
        me = bpy.data.meshes.new(name)
        me.from_pydata(verts.tolist(), [], faces)
        vweights = vweights.tolist()
        uv = np.asarray(uvl, dtype=np.float32).reshape(-1, 2)
        if not all(keep):
            uv = uv[np.repeat(np.asarray(keep), sizes)]
        uv[:, 1] = 1.0 - uv[:, 1]
        me.uv_layers.new(name='UVMap').data.foreach_set('uv', uv.ravel())
        for mk in matlist:
            me.materials.append(self.materials.get(mk))
        me.polygons.foreach_set('material_index', mats)
        me.polygons.foreach_set('use_smooth', smooth)
        # Sin validate(): borra los polígonos duplicados, y el anverso y el reverso de cada
        # plano de Mine-imator comparten vértices; se perdería una de las dos caras.
        me.update()
        self._pending_groups = None
        if groups:
            self._pending_groups = (groups, vweights)
        return me

    def assign_groups(self, obj):
        """Crea los grupos de vértices (hueso de la parte / hueso de doblado)."""
        if not getattr(self, '_pending_groups', None):
            return
        (bone, bend_bone), weights = self._pending_groups
        self._pending_groups = None
        n = len(obj.data.vertices)
        weights = weights[:n]
        g_main = obj.vertex_groups.new(name=bone)
        if bend_bone is None:
            g_main.add(list(range(n)), 1.0, 'REPLACE')
            return
        g_bend = obj.vertex_groups.new(name=bend_bone)
        buckets = {}
        for i, w in enumerate(weights):
            buckets.setdefault(round(w, 3), []).append(i)
        for w, idx in buckets.items():
            if w < 1.0:
                g_main.add(idx, 1.0 - w, 'REPLACE')
            if w > 0.0:
                g_bend.add(idx, w, 'REPLACE')

    def object_name(self, tl):
        temp = self.project.templates.get(tl.temp)
        if tl.name:
            return tl.name
        if tl.type == 'bodypart':
            # Modelbench muestra "New part" en las partes sin nombre
            return tl.model_part_name if tl.model_part_name.strip() else 'New part'
        if temp is not None:
            if temp.name:
                return temp.name
            if temp.model_name:
                return temp.model_name
            if temp.type == 'model':
                res = self.project.resource(temp.model_res)
                if res:
                    return os.path.splitext(os.path.basename(res.filename))[0]
            if temp.type == 'item' and temp.item_name:
                return temp.item_name.split('/')[-1]
            if temp.type == 'block' and temp.block_name:
                return temp.block_name
        return tl.type.capitalize() if tl.type else 'Object'

    # -- Suite integration helpers --------------------------------------------

    TYPE_CATEGORY = {
        'char': 'characters', 'entity': 'characters', 'spblock': 'blocks', 'block': 'blocks', 'model': 'models',
        'item': 'items', 'scenery': 'scenery', 'text': 'primitives',
        'pointlight': 'lights', 'spotlight': 'lights', 'camera': 'camera',
        'path': 'helpers', 'pathpoint': 'helpers', 'particles': 'helpers', 'folder': 'helpers',
    }

    def wants_type(self, tl):
        if tl.type in ('char', 'spblock', 'model', 'bodypart', 'item', 'block', 'text') or tl.type in mi_data.SHAPE_TYPES:
            return True
        return self.extras is not None and self.extras.handles(tl.type)

    def category_of(self, tl):
        """Suite category (characters, items, blocks, models, scenery, primitives, lights, camera, helpers)."""
        if tl.type == 'bodypart':
            root = self.project.timelines.get(tl.part_of) if tl.part_of else None
            return self.category_of(root) if root is not None else 'characters'
        if tl.type in mi_data.SHAPE_TYPES:
            return 'primitives'
        return self.TYPE_CATEGORY.get(tl.type, 'helpers')

    def basis_for(self, tl, Wd):
        """matrix_basis of an object from its decomposed world matrix (drops scale for cameras/lights)."""
        if tl.id in self.unit_scale_ids:
            loc, rot, _sca = Wd.decompose()
            Wd = Matrix.LocRotScale(loc, rot, (1.0, 1.0, 1.0))
        fix = self.local_fix.get(tl.id)
        return Wd @ fix if fix is not None else Wd

    def distribute_collections(self):
        """Move every created object into its Suite category collection (Characters, Items, ...)."""
        cc = self.opt.category_collections
        if not cc:
            return
        for tid, obj in self.objects.items():
            tl = self.project.timelines.get(tid)
            if tl is None:
                continue
            target = cc.get(self.category_of(tl))
            if target is None or target in obj.users_collection[:]:
                continue
            for current in obj.users_collection[:]:
                current.objects.unlink(obj)
            target.objects.link(obj)

    def import_audio(self, scene):
        """Rebuild Mine-imator audio tracks as editable Blender VSE sound strips.

        Mine-imator audio timelines are tracks. Each keyframe on an audio
        timeline is a sound-event/clip, not a separate Blender track. Keep
        every event from one source timeline on the same Sequencer channel.
        """
        audio_timelines = [tl for tl in self.project.order if tl.type == "audio"]
        if not audio_timelines:
            return 0

        editor = scene.sequence_editor_create()
        strips = getattr(editor, "strips", None)
        if strips is None:
            strips = getattr(editor, "sequences", None)
        if strips is None:
            self.log("Warning: this Blender version does not expose a Video Sequencer strip collection; audio was not imported")
            return 0

        created = 0
        max_end = int(scene.frame_end)
        fps = float(scene.render.fps) / max(float(scene.render.fps_base), 1e-8)
        track_count = len(audio_timelines)
        if track_count > 128:
            self.log("Warning: %d Mine-imator audio tracks exceed Blender's 128-channel limit; later tracks will share channel 128" % track_count)

        for track_index, timeline in enumerate(audio_timelines):
            # One Mine-imator audio timeline maps to one Blender VSE channel.
            # Its keyframes are separate sound events placed along that track.
            channel = min(track_index + 1, 128)
            if not timeline.keyframes:
                self.log("Audio track '%s' contains no sound events" % (timeline.name or timeline.id))
                continue

            for event_index, key in enumerate(timeline.keyframes):
                values = key.values
                resource_id = values.get("SOUND_OBJ")
                resource = self.project.resource(resource_id)
                if resource is None or not resource.filename:
                    self.log("Warning: audio event %d on '%s' has no sound resource" %
                             (event_index + 1, timeline.name or timeline.id))
                    continue

                filepath = mi_assets.find_project_file(self.project.folder, resource.filename)
                if not filepath or not os.path.isfile(filepath):
                    self.log("Warning: audio file not found for '%s': %s" %
                             (timeline.name or timeline.id, resource.filename))
                    continue

                event_frame = int(round(self._output_frame(key.position)))
                event_name = timeline.name or os.path.basename(filepath)
                if len(timeline.keyframes) > 1:
                    event_name = "%s [%02d]" % (event_name, event_index + 1)

                try:
                    strip = strips.new_sound(event_name, filepath, channel, event_frame)
                except (AttributeError, RuntimeError, TypeError) as exc:
                    self.log("Warning: could not create audio event '%s': %s" %
                             (resource.filename, exc))
                    continue

                volume = max(0.0, float(values.get("SOUND_VOLUME", 1.0) or 0.0))
                pitch = float(values.get("SOUND_PITCH", 1.0) or 1.0)
                source_start = max(0.0, float(values.get("SOUND_START", 0.0) or 0.0))
                source_end = float(values.get("SOUND_END", 0.0) or 0.0)
                strip.volume = volume

                # Mine-imator stores source trims in seconds. The old Blender
                # frame_offset properties remain available as compatibility
                # aliases in Blender 5.x; use them when exposed.
                if source_start:
                    try:
                        strip.frame_offset_start = int(round(source_start * fps))
                    except (AttributeError, RuntimeError, TypeError, ValueError):
                        self.log("Warning: could not apply start trim to audio '%s'" % event_name)
                if source_end < 0.0:
                    try:
                        strip.frame_offset_end = int(round(-source_end * fps))
                    except (AttributeError, RuntimeError, TypeError, ValueError):
                        self.log("Warning: could not apply end trim to audio '%s'" % event_name)

                if pitch > 0.0 and abs(pitch - 1.0) > 1e-6:
                    applied_pitch = False
                    if hasattr(strip, "pitch"):
                        try:
                            strip.pitch = pitch
                            applied_pitch = True
                        except (AttributeError, RuntimeError, TypeError, ValueError):
                            pass
                    if not applied_pitch and hasattr(strip, "speed_factor"):
                        try:
                            strip.speed_factor = pitch
                            applied_pitch = True
                        except (AttributeError, RuntimeError, TypeError, ValueError):
                            pass
                    if not applied_pitch and hasattr(strip, "retiming_keys"):
                        try:
                            keys = strip.retiming_keys
                            start_frame = int(getattr(strip, "frame_final_start", event_frame))
                            duration = max(1, int(getattr(strip, "frame_final_duration", 1)))
                            if len(keys) < 2 and hasattr(keys, "add"):
                                if len(keys) == 0:
                                    keys.add(timeline_frame=start_frame)
                                keys.add(timeline_frame=start_frame + duration)
                            if len(keys) >= 2:
                                first_frame = int(keys[0].timeline_frame)
                                last_key = keys[-1]
                                source_duration = max(1, int(last_key.timeline_frame) - first_frame)
                                last_key.timeline_frame = first_frame + max(1, int(round(source_duration / pitch)))
                                if hasattr(strip, "pitch_correction"):
                                    strip.pitch_correction = False
                                applied_pitch = True
                        except (AttributeError, RuntimeError, TypeError, ValueError):
                            applied_pitch = False
                    if not applied_pitch:
                        self.log("Warning: could not apply pitch %.3f to audio '%s' in this Blender version" %
                                 (pitch, event_name))
                elif pitch <= 0.0:
                    self.log("Warning: audio '%s' has non-positive pitch %.3f; strip was muted" %
                             (event_name, pitch))
                    try:
                        strip.mute = True
                    except (AttributeError, RuntimeError, TypeError):
                        pass

                # Preserve the source event data on each editable strip. This
                # also lets the FPS retimer recalculate trims from seconds.
                strip["mine_imator_source_start_seconds"] = source_start
                strip["mine_imator_source_end_offset_seconds"] = source_end
                strip["mine_imator_pitch"] = pitch
                strip["mine_imator_volume"] = volume
                strip["mine_imator_timeline_id"] = timeline.id
                strip["mine_imator_timeline_name"] = timeline.name or ("Audio %d" % (track_index + 1))
                strip["mine_imator_track_index"] = track_index
                strip["mine_imator_event_index"] = event_index
                strip["mine_imator_keyframe"] = int(key.position)
                strip["mine_imator_source"] = resource.filename
                strip["mine_imator_loop_end_seconds"] = source_end if source_end > 0.0 else 0.0

                try:
                    right = getattr(strip, "frame_final_end", None)
                    if right is None:
                        right = event_frame + max(1, int(getattr(strip, "frame_final_duration", 1)))
                    max_end = max(max_end, int(right))
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pass
                created += 1

        self.stats["audio_strip"] = created
        if created:
            scene.frame_end = max(int(scene.frame_end), max_end)
        self.log("Audio imported: %d sound events across %d Mine-imator audio tracks" %
                 (created, track_count))
        return created

    def _prepare_animated_materials(self):
        """Give animated timelines private material datablocks to prevent cross-object keying."""
        animated_properties = (
            'RGB_MUL', 'ALPHA', 'ROUGHNESS', 'METALLIC', 'SUBSURFACE', 'EMISSIVE',
            'TEXTURE_OBJ', 'TEXTURE_MATERIAL_OBJ', 'TEXTURE_NORMAL_OBJ',
        )
        self.material_animation_targets = {}
        for tid, obj in self.objects.items():
            timeline = self.project.timelines.get(tid)
            if timeline is None or getattr(obj, 'type', None) != 'MESH':
                continue
            # Material state is inherited, so a parent model/folder can animate
            # the surface of child meshes without the child owning any keyframes.
            chain = []
            current = timeline
            visited = set()
            while current is not None and current.id not in visited:
                visited.add(current.id)
                chain.append(current)
                current = self.project.timelines.get(current.parent) if current.parent else None
            has_material_animation = any(
                len({repr(key.values.get(prop)) for key in source.keyframes}) > 1
                for source in chain if len(source.keyframes) > 1
                for prop in animated_properties
            )
            if not has_material_animation:
                continue
            private_materials = []
            for slot_index, material in enumerate(obj.data.materials):
                if material is None:
                    continue
                private = material.copy()
                private.name = "%s_MI_Animated_%s" % (material.name, str(tid))
                private["mi_animated_timeline_id"] = str(tid)
                obj.data.materials[slot_index] = private
                private_materials.append(private)
            if private_materials:
                self.material_animation_targets[tid] = private_materials

    def _animate_materials(self, scene):
        """Bake supported animated PBR values into per-object editable material node curves."""
        targets = getattr(self, 'material_animation_targets', {})
        if not targets:
            return

        current_frame = scene.frame_current
        current_subframe = scene.frame_subframe
        start, end = self.project.frame_range()
        source_samples = {
            float(frame) for frame in range(math.floor(start), math.ceil(end) + 1)
            if start <= frame <= end
        }
        source_samples.update((float(start), float(end)))
        for timeline in self.project.order:
            source_samples.update(float(key.position) for key in timeline.keyframes)
        source_samples = sorted(source_samples)

        initial_states = self.frame_states or {}
        initial_multipliers = {}
        initial_alphas = {}
        node_targets = {}
        for tid, materials in targets.items():
            state = initial_states.get(tid)
            inherit = state.inherit if state is not None else {}
            initial_multipliers[tid] = srgb_to_linear(inherit.get('RGB_MUL') or mi_data.WHITE)
            initial_alphas[tid] = float(inherit.get('ALPHA', 1.0) if inherit.get('ALPHA') is not None else 1.0)
            for material in materials:
                tree = getattr(material, 'node_tree', None)
                if tree is None:
                    continue
                bsdf = next((node for node in tree.nodes if node.type == 'BSDF_PRINCIPLED'), None)
                if bsdf is None:
                    continue
                sockets = {}
                for name in ('Base Color', 'Alpha', 'Roughness', 'Metallic',
                             'Subsurface Weight', 'Subsurface', 'Emission Color',
                             'Emission', 'Emission Strength'):
                    socket = _find_socket(bsdf.inputs, name)
                    if socket is not None and not socket.is_linked:
                        sockets[name] = {
                            'socket': socket,
                            'base': tuple(socket.default_value) if hasattr(socket.default_value, '__len__')
                                    else float(socket.default_value),
                            'path': socket.path_from_id('default_value'),
                        }
                node_targets.setdefault(tid, []).append((tree, sockets, tuple(material.diffuse_color)))

        state_cache = {}
        for source_frame in source_samples:
            states = mi_data.evaluate(
                self.project, source_frame, self.part_lookup, ik=self.opt.ik,
                no_scale=getattr(self, 'no_scale', ()),
            )
            state_cache[source_frame] = states

        for tid, material_targets in node_targets.items():
            timeline = self.project.timelines.get(tid)
            if timeline is None:
                continue
            base_mul = initial_multipliers.get(tid, srgb_to_linear(mi_data.WHITE))
            base_alpha = initial_alphas.get(tid, 1.0)
            for source_frame in source_samples:
                state = state_cache[source_frame].get(tid)
                if state is None:
                    continue
                values = state.inherit
                current_mul = srgb_to_linear(values.get('RGB_MUL') or mi_data.WHITE)
                current_alpha = float(values.get('ALPHA', 1.0) if values.get('ALPHA') is not None else 1.0)
                ratio = tuple(
                    current_mul[index] / base_mul[index] if abs(base_mul[index]) > 1e-6 else 1.0
                    for index in range(3)
                )
                alpha_ratio = current_alpha / base_alpha if abs(base_alpha) > 1e-6 else 1.0
                frame = self._output_frame(source_frame)
                for tree, sockets, diffuse_color in material_targets:
                    assignments = {
                        'Base Color': lambda base: (
                            base[0] * ratio[0], base[1] * ratio[1], base[2] * ratio[2], base[3]
                        ),
                        'Alpha': lambda base: max(0.0, min(1.0, base * alpha_ratio)),
                        'Roughness': lambda _base: max(0.0, min(1.0, float(values.get('ROUGHNESS', 1.0) or 0.0))),
                        'Metallic': lambda _base: max(0.0, min(1.0, float(values.get('METALLIC', 0.0) or 0.0))),
                        'Subsurface Weight': lambda _base: max(0.0, min(1.0, float(values.get('SUBSURFACE', 0.0) or 0.0))),
                        'Subsurface': lambda _base: max(0.0, min(1.0, float(values.get('SUBSURFACE', 0.0) or 0.0))),
                        'Emission Color': lambda _base: (
                            diffuse_color[0] * ratio[0], diffuse_color[1] * ratio[1],
                            diffuse_color[2] * ratio[2], diffuse_color[3]
                        ),
                        'Emission': lambda _base: (
                            diffuse_color[0] * ratio[0], diffuse_color[1] * ratio[1],
                            diffuse_color[2] * ratio[2], diffuse_color[3]
                        ),
                        'Emission Strength': lambda _base: max(0.0, float(values.get('EMISSIVE', 0.0) or 0.0)),
                    }
                    for name, target in sockets.items():
                        socket = target['socket']
                        socket.default_value = assignments[name](target['base'])
                        tree.keyframe_insert(data_path=target['path'], frame=frame)

            for tree, _sockets, _diffuse in material_targets:
                self._set_baked_interpolation(tree, timeline)

        scene.frame_set(current_frame, subframe=current_subframe)
        self.log("Animated PBR materials: %d object timelines, %d private material datablocks" %
                 (len(node_targets), sum(len(items) for items in node_targets.values())))

    def _animate_texture_maps(self, scene):
        """Switch project-owned base, material and normal images on authored keyframes."""
        targets = getattr(self, 'material_animation_targets', {})
        if not targets:
            return

        start, end = self.project.frame_range()
        source_samples = {
            float(frame) for frame in range(math.floor(start), math.ceil(end) + 1)
            if start <= frame <= end
        }
        source_samples.update((float(start), float(end)))
        for source_timeline in self.project.order:
            source_samples.update(float(key.position) for key in source_timeline.keyframes)
        source_samples = sorted(source_samples)

        state_cache = {}
        for source_frame in source_samples:
            state_cache[source_frame] = mi_data.evaluate(
                self.project, source_frame, self.part_lookup, ik=self.opt.ik,
                no_scale=getattr(self, 'no_scale', ()),
            )

        property_for_role = {
            'base': 'TEXTURE_OBJ',
            'material': 'TEXTURE_MATERIAL_OBJ',
            'normal': 'TEXTURE_NORMAL_OBJ',
        }
        resolved_refs = {}
        animated_count = 0
        texture_factor_paths = set()
        current_frame = scene.frame_current
        current_subframe = scene.frame_subframe

        def resolve_path(resource_id):
            if not resource_id or str(resource_id).lower() == 'none':
                return None
            key = str(resource_id)
            if key not in resolved_refs:
                ref = self.res_texref(key)
                resolved_refs[key] = ref[1] if ref else None
            return resolved_refs[key]

        for timeline_id, materials in targets.items():
            timeline = self.project.timelines.get(timeline_id)
            if timeline is None:
                continue
            for material in materials:
                tree = getattr(material, 'node_tree', None)
                if tree is None:
                    continue
                for role, property_name in property_for_role.items():
                    image_node = next((
                        node for node in tree.nodes
                        if node.type == 'TEX_IMAGE' and node.get('mi_texture_role') == role
                        and node.image is not None
                    ), None)
                    if image_node is None:
                        continue

                    initial_path = image_node.get('mi_texture_ref_path') or image_node.image.filepath
                    if not initial_path:
                        continue
                    initial_path = os.path.abspath(bpy.path.abspath(initial_path))
                    frame_paths = {}
                    candidate_paths = [initial_path]
                    for source_frame in source_samples:
                        state = state_cache[source_frame].get(timeline_id)
                        if state is None:
                            continue
                        resource_id = state.inherit.get(property_name)
                        selected_path = resolve_path(resource_id) or initial_path
                        if role == 'material' and resource_id and str(resource_id).lower() != 'none':
                            resource = self.project.resource(resource_id)
                            try:
                                selected_format = int(resource.data.get('material_format', 0) or 0) if resource else 0
                            except (TypeError, ValueError):
                                selected_format = 0
                            initial_format = int(image_node.get('mi_material_format', 0) or 0)
                            if selected_format and initial_format and selected_format != initial_format:
                                warning_key = (str(resource_id), selected_format, initial_format)
                                warned = getattr(self, '_material_format_warnings', set())
                                if warning_key not in warned:
                                    warned.add(warning_key)
                                    self._material_format_warnings = warned
                                    self.log(
                                        "Warning: animated material map '%s' uses format %d, but the imported "
                                        "shader graph is format %d; keeping the original map for this segment"
                                        % (resource.filename if resource else resource_id,
                                           selected_format, initial_format)
                                    )
                                selected_path = initial_path
                        if not os.path.isfile(selected_path):
                            selected_path = initial_path
                        selected_path = os.path.abspath(selected_path)
                        frame_paths[source_frame] = selected_path
                        if selected_path not in candidate_paths:
                            candidate_paths.append(selected_path)

                    if len(candidate_paths) <= 1:
                        continue

                    # Keep the original node as candidate zero. Additional images
                    # are real project files, not generated or substituted textures.
                    image_nodes = [image_node]
                    for candidate_path in candidate_paths[1:]:
                        image = self.textures.image(('file', candidate_path))
                        if image is None:
                            image_nodes.append(None)
                            continue
                        if role in ('material', 'normal'):
                            image = image.copy()
                            image.name = image.name + ('_MI_MaterialAnimated' if role == 'material'
                                                       else '_MI_NormalAnimated')
                            try:
                                image.colorspace_settings.name = 'Non-Color'
                            except (AttributeError, TypeError):
                                pass
                            if getattr(self.opt, 'pack_textures', False):
                                try:
                                    image.pack()
                                except RuntimeError:
                                    pass
                        node = tree.nodes.new('ShaderNodeTexImage')
                        node.image = image
                        node.interpolation = image_node.interpolation
                        node.extension = image_node.extension
                        node.location = (
                            image_node.location.x,
                            image_node.location.y - 260 * len(image_nodes),
                        )
                        node['mi_texture_role'] = role
                        node['mi_texture_ref_path'] = candidate_path
                        image_nodes.append(node)

                    def build_selector(output_name, data_type, input_suffix, result_suffix):
                        original_output = image_node.outputs.get(output_name)
                        if original_output is None or not original_output.is_linked:
                            return
                        destinations = [link.to_socket for link in list(original_output.links)]
                        current_output = original_output
                        factors = []
                        for candidate_index, candidate_node in enumerate(image_nodes[1:], 1):
                            if candidate_node is None:
                                continue
                            mix_node = tree.nodes.new('ShaderNodeMix')
                            mix_node.data_type = data_type
                            mix_node.blend_type = 'MIX'
                            mix_node.location = (
                                image_node.location.x + 240 * candidate_index,
                                image_node.location.y - 220 * candidate_index,
                            )
                            factor = _find_socket(mix_node.inputs, 'Factor_Float')
                            socket_a = _find_socket(mix_node.inputs, 'A_' + input_suffix)
                            socket_b = _find_socket(mix_node.inputs, 'B_' + input_suffix)
                            result = _find_socket(mix_node.outputs, 'Result_' + result_suffix)
                            if factor is None or socket_a is None or socket_b is None or result is None:
                                tree.nodes.remove(mix_node)
                                continue
                            tree.links.new(current_output, socket_a)
                            tree.links.new(candidate_node.outputs[output_name], socket_b)
                            current_output = result
                            factors.append((candidate_index, factor))
                        if not factors:
                            return
                        for destination in destinations:
                            for link in list(destination.links):
                                if link.from_socket == original_output:
                                    tree.links.remove(link)
                            tree.links.new(current_output, destination)
                        for source_frame, selected_path in frame_paths.items():
                            selected_index = candidate_paths.index(selected_path)
                            output_frame = self._output_frame(source_frame)
                            for candidate_index, factor in factors:
                                factor.default_value = 1.0 if selected_index == candidate_index else 0.0
                                factor_path = factor.path_from_id('default_value')
                                texture_factor_paths.add(factor_path)
                                tree.keyframe_insert(
                                    data_path=factor_path,
                                    frame=output_frame,
                                )

                    if role == 'base':
                        build_selector('Color', 'RGBA', 'Color', 'Color')
                        build_selector('Alpha', 'FLOAT', 'Float', 'Float')
                    else:
                        build_selector('Color', 'RGBA', 'Color', 'Color')
                    animated_count += 1

                for curve in Importer._action_fcurves(tree):
                    if curve.data_path in texture_factor_paths:
                        for point in curve.keyframe_points:
                            point.interpolation = 'CONSTANT'
                        curve.update()

        scene.frame_set(current_frame, subframe=current_subframe)
        if animated_count:
            self.log("Animated project textures: %d material texture channels switched at source keyframes" %
                     animated_count)

    def _text_font(self, resource_id):
        """Load a Mine-imator font resource once and return its Blender font datablock."""
        if not resource_id or str(resource_id).lower() == 'none':
            return None
        cache = getattr(self, '_project_font_cache', None)
        if cache is None:
            cache = self._project_font_cache = {}
        if resource_id in cache:
            return cache[resource_id]

        resource = self.project.resource(resource_id)
        if resource is None or resource.type != 'font':
            self.log("Warning: text font resource not found: %s" % resource_id)
            cache[resource_id] = None
            return None
        filepath = mi_assets.find_project_file(self.project.folder, resource.filename)
        if not filepath:
            self.log("Warning: text font file not found: %s" % resource.filename)
            cache[resource_id] = None
            return None
        try:
            font = bpy.data.fonts.load(filepath, check_existing=True)
        except (RuntimeError, OSError, TypeError) as exc:
            self.log("Warning: could not load text font '%s': %s" % (resource.filename, exc))
            font = None
        cache[resource_id] = font
        return font

    def _build_text_variants(self, timeline, primary, collection):
        """Represent stepped Mine-imator text and font changes with editable objects."""
        if timeline.type != 'text':
            return 0

        start, _end = self.project.frame_range()
        initial_values = timeline.values_at(start)
        fallback_body = str(timeline.text or timeline.name or '')
        initial_body = str(initial_values.get('TEXT') or fallback_body)
        initial_font_id = initial_values.get('TEXT_FONT')
        variants = []
        seen = set()

        def add_variant(values):
            body = str(values.get('TEXT') or fallback_body)
            font_id = values.get('TEXT_FONT')
            key = (body, str(font_id) if font_id else None)
            if key not in seen:
                seen.add(key)
                variants.append((body, font_id))
        add_variant(initial_values)
        for keyframe in timeline.keyframes:
            add_variant(keyframe.values)

        if len(variants) <= 1:
            primary.data.body = initial_body
            font = self._text_font(initial_font_id)
            if font is not None:
                primary.data.font = font
            return 0

        # The original object remains the animated transform/parent anchor. Each
        # text/font combination is a child because Blender cannot keyframe the
        # curve body or font datablock pointer as ordinary animated properties.
        primary.data.body = ''
        variant_objects = {}
        for index, (body, font_id) in enumerate(variants):
            curve = bpy.data.curves.new("%s_Text_%02d" % (primary.name, index), 'FONT')
            curve.body = body
            curve.size = primary.data.size
            curve.align_x = primary.data.align_x
            curve.align_y = primary.data.align_y
            curve.extrude = primary.data.extrude
            curve.bevel_depth = primary.data.bevel_depth
            curve.bevel_resolution = primary.data.bevel_resolution
            curve.resolution_u = primary.data.resolution_u
            font = self._text_font(font_id)
            if font is not None:
                curve.font = font
            variant = bpy.data.objects.new("%s_Text_%02d" % (primary.name, index), curve)
            collection.objects.link(variant)
            variant.parent = primary
            variant.matrix_parent_inverse = Matrix.Identity(4)
            variant.matrix_basis = Matrix.Identity(4)
            variant['mineimator_id'] = str(timeline.id)
            variant['mineimator_type'] = 'text_variant'
            variant['mi_text_variant'] = True
            variant_objects[(body, str(font_id) if font_id else None)] = variant

        switch_frames = {float(start)}
        switch_frames.update(
            float(key.position) for key in timeline.keyframes
            if 'TEXT' in key.values or 'TEXT_FONT' in key.values
        )
        # Visibility inherited from any ancestor must also update child text
        # objects: Blender does not automatically hide children with their parent.
        parent_id = timeline.parent
        visited = set()
        while parent_id and parent_id not in visited:
            visited.add(parent_id)
            parent = self.project.timelines.get(parent_id)
            if parent is None:
                break
            if any('VISIBLE' in key.values for key in parent.keyframes):
                switch_frames.update(float(key.position) for key in parent.keyframes)
            parent_id = parent.parent

        for source_frame in sorted(switch_frames):
            evaluated = mi_data.evaluate(
                self.project, source_frame, self.part_lookup, ik=self.opt.ik,
                no_scale=getattr(self, 'no_scale', ()),
            )
            state = evaluated.get(timeline.id)
            values = state.values if state is not None else timeline.values_at(source_frame)
            active_body = str(values.get('TEXT') or fallback_body)
            active_font_id = values.get('TEXT_FONT')
            active_key = (active_body, str(active_font_id) if active_font_id else None)
            visible = (
                not timeline.hide
                and state is not None
                and (state.inherit.get('VISIBLE', 1) or 0) > 0
            )
            output_frame = self._output_frame(source_frame)
            for key, variant in variant_objects.items():
                hidden = (key != active_key) or not visible
                variant.hide_viewport = hidden
                variant.hide_render = hidden
                variant.keyframe_insert(data_path='hide_viewport', frame=output_frame)
                variant.keyframe_insert(data_path='hide_render', frame=output_frame)
                for curve in Importer._action_fcurves(variant):
                    if curve.data_path in {'hide_viewport', 'hide_render'}:
                        for point in curve.keyframe_points:
                            point.interpolation = 'CONSTANT'
                        curve.update()
        return len(variant_objects)

    def run(self, context, collection=None):
        proj = self.project
        opt = self.opt
        self.log("Project: %s | %s | format %d%s" % (
            proj.name, proj.version_label, proj.file_format,
            '' if opt.version == 'AUTO' else ' (rules of %s)' % dict((v[0], v[1]) for v in mi_data.VERSIONS)[opt.version]))
        if self.assets.ok:
            self.log("Minecraft resources: %s" % self.assets.version)

        scene = context.scene
        # Mine-imator tempo is source time; Blender FPS is output sampling.
        file_tempo = max(1.0, float(proj.tempo or 24.0))
        source_tempo = max(1.0, float(opt.project_tempo or file_tempo))
        output_fps = max(1, min(1000, int(self.opt.scene_fps or round(source_tempo))))
        scene.render.fps = output_fps
        scene.render.fps_base = 1.0
        scene["mi_project_tempo"] = source_tempo
        scene["mi_project_file_tempo"] = file_tempo
        scene["mi_output_fps"] = output_fps
        if hasattr(scene, "mi_bridge"):
            scene.mi_bridge.scene_fps = output_fps
        self.source_tempo = source_tempo
        self.output_fps = output_fps
        self.source_frame_start, self.source_frame_end = proj.frame_range()
        self.scene_frame_start = self.source_frame_start
        self.frame_scale = float(output_fps) / source_tempo
        self._output_frame = lambda source_frame: self.scene_frame_start + (float(source_frame) - self.source_frame_start) * self.frame_scale
        self._source_frame = lambda output_frame: self.source_frame_start + (float(output_frame) - self.scene_frame_start) / self.frame_scale
        scene["mi_source_frame_start"] = self.source_frame_start
        scene["mi_source_frame_end"] = self.source_frame_end
        if collection is not None:
            coll = collection   # the Suite creates the (uniquely named) import collection itself
        else:
            coll = bpy.data.collections.new(proj.name)
            scene.collection.children.link(coll)

        states = mi_data.evaluate(proj, opt.frame, self.part_lookup, ik=opt.ik)

        # Que timelines se crean (geometria o necesarios para la jerarquia)
        needed = {}

        cats = opt.categories

        def visit(tl):
            if tl.type == 'folder':
                keep = cats is None or 'helpers' in cats   # folders are structure: also kept for their children
            else:
                keep = self.wants_type(tl) and (cats is None or self.category_of(tl) in cats)
                if not keep and self.wants_type(tl):
                    self.skipped_category[self.category_of(tl)] = self.skipped_category.get(self.category_of(tl), 0) + 1
            for c in tl.children:
                if visit(c):
                    keep = True
            needed[tl.id] = keep
            return keep
        for r in proj.roots():
            visit(r)

        # Recorrido en árbol: los padres siempre se crean antes que sus hijos
        tree = []
        stack = list(reversed(proj.roots()))
        while stack:
            t = stack.pop()
            tree.append(t)
            stack.extend(reversed(t.children))

        # A timeline can start hidden and become visible later. Do not discard it
        # just because its visibility at the import frame is false: the animation
        # importer needs an object to key. Ancestor visibility also affects children,
        # so retain descendants of folders/objects with animated VISIBLE channels.
        visibility_animation_cache = {}

        def has_animated_visibility(tl):
            cached = visibility_animation_cache.get(tl.id)
            if cached is not None:
                return cached
            result = any('VISIBLE' in key.values for key in tl.keyframes)
            visibility_animation_cache[tl.id] = result
            return result

        def visibility_driven_by_animation(tl):
            current = tl
            visited = set()
            while current is not None and current.id not in visited:
                visited.add(current.id)
                if has_animated_visibility(current):
                    return True
                current = proj.timelines.get(current.parent) if current.parent else None
            return False

        # Esqueletos: una armadura por modelo (personaje o bloque especial). Los .mimodel
        # sueltos no llevan armadura: el bend se calcula con la geometría exacta de
        # Mine-imator (igual que la exportación de Modelbench), no con skinning.
        rig_roots = {}
        is_mimodel = os.path.splitext(proj.path)[1].lower() == '.mimodel'
        if is_mimodel and opt.rig:
            self.log(".mimodel: imported without an armature (exact Mine-imator bend)")
        if opt.rig and not is_mimodel:
            for tl in proj.order:
                if tl.type == 'bodypart' and needed.get(tl.id) and self.part_lookup(tl) is not None:
                    root = self.part_owner(tl)
                    if root is not None:
                        rig_roots.setdefault(root.id, []).append(tl)
            # Carpetas y primitivas que cuelgan de las partes del modelo (o de otras carpetas
            # del rig) también pasan a ser huesos de la misma armadura.
            owner = {t.id: rid for rid, ts in rig_roots.items() for t in ts}
            for tl in tree:
                if not tl.parent or not needed.get(tl.id):
                    continue
                if not (tl.type in ('folder', 'item', 'block') or tl.type in mi_data.SHAPE_TYPES):
                    continue
                rid = owner.get(tl.parent)
                if rid is not None:
                    owner[tl.id] = rid
                    rig_roots[rid].append(tl)
        # La escala de los miembros con IK (brazos con SCA 1,25...) no se aplica: el IK de Blender
        # no puede estirar la cadena y la pose se desplazaría; sin escala el IK reproduce la pose.
        self.no_scale = set()
        if rig_roots and opt.ik and opt.ik_keep_pose:
            for ts in rig_roots.values():
                for tl in ts:
                    if tl.type != 'bodypart' or not mi_data.supports_ik(self.part_lookup(tl)):
                        continue
                    if tl.value_default.get('IK_TARGET') or any(kf.values.get('IK_TARGET') for kf in tl.keyframes):
                        self.no_scale.add(tl.id)
            if self.no_scale:
                states = mi_data.evaluate(proj, opt.frame, self.part_lookup, ik=opt.ik, no_scale=self.no_scale)
                self.log("Scale ignored on %d IK limbs (Blender IK cannot stretch the chain)"
                         % len(self.no_scale))
        rest_states = mi_data.evaluate(proj, opt.frame, self.part_lookup, rest_parts=True) if rig_roots else None
        self.coll = coll
        self.frame_states = states

        created = 0
        for tl in tree:
            if not needed.get(tl.id):
                self.skipped[tl.type] = self.skipped.get(tl.type, 0) + 1
                continue
            st = states[tl.id]
            visible = (not tl.hide) and (st.inherit.get('VISIBLE', 1) or 0) > 0
            if not visible and not opt.import_hidden and not visibility_driven_by_animation(tl):
                continue
            W = self.conv.matrix(st.matrix_render)
            Wd, residual = decompose(W)
            self.base_residual[tl.id] = residual.copy() if residual is not None else Matrix.Identity(4)
            name = self.object_name(tl)

            rig_part = tl.id in self.bone_of
            data = None
            if tl.id in rig_roots:
                data = bpy.data.armatures.new(name)
                data.display_type = 'STICK'  # bastones
            elif rig_part:
                rig = self.rigs[self.bone_of[tl.id]]
                bone, bend_bone = rig['bones'][tl.id][:2]
                try:
                    # Con "doblado con pesos" toda parte con bend lleva los dos huesos y sus pesos
                    # (editables). Si no, el bend que no cambia en todo el proyecto se hornea con la
                    # geometría exacta de Mine-imator (el skinning lineal pierde volumen en doblados fuertes)
                    polys = self.geometry(tl, st, rig=self.opt.bend_weights or not self.static_bend(tl))
                except Exception as e:
                    self.log("Error generating '%s' (%s): %s" % (name, tl.type, e))
                    polys = None
                if polys:
                    for p in polys:
                        p.mat = (p.mat or MatKey()).with_cull(not tl.backfaces)
                    data = self.make_mesh(name, polys, rig['rest_rel'][tl.id], groups=(bone, bend_bone))
                    if data is not None:
                        self.obj_alpha[tl.id] = max((p.mat.alpha if p.mat is not None else 1.0) for p in polys)
                if data is None:
                    continue  # la parte solo existe como hueso
                obj = bpy.data.objects.new(name, data)
                coll.objects.link(obj)
                self.assign_groups(obj)
                obj.parent = rig['obj']
                mod = obj.modifiers.new('Armature', 'ARMATURE')
                mod.object = rig['obj']
                obj['mineimator_id'] = tl.id
                obj['mineimator_type'] = tl.type
                self.apply_visibility(obj, tl, visible)
                self.objects[tl.id] = obj
                self.rig_meshes.add(tl.id)
                created += 1
                continue
            elif self.extras is not None and self.extras.handles(tl.type):
                try:
                    data = self.extras.make_data(self, tl, st, name)
                except Exception as e:  # a broken camera/light/scenery must not stop the whole import
                    self.log("Error creating '%s' (%s): %s" % (name, tl.type, e))
                    data = None
            elif tl.type == 'text':
                data = bpy.data.curves.new(name, 'FONT')
                data.body = str(st.values.get('TEXT') or tl.text or name)
                data.size = 8 * opt.unit_scale
                data.align_x = 'CENTER'
                data.extrude = 0.5 * opt.unit_scale
            else:
                try:
                    polys = self.geometry(tl, st)
                except Exception as e:  # una pieza rota no debe parar la conversion
                    self.log("Error generating '%s' (%s): %s" % (name, tl.type, e))
                    polys = None
                if polys:
                    # Mine-imator oculta las caras traseras salvo que el timeline active "backfaces"
                    cull = not tl.backfaces
                    for p in polys:
                        p.mat = (p.mat or MatKey()).with_cull(cull)
                    data = self.make_mesh(name, polys, residual)
                    if data is not None:
                        self.obj_alpha[tl.id] = max((p.mat.alpha if p.mat is not None else 1.0) for p in polys)
                elif tl.type == 'scenery':
                    self.skipped['scenery'] = self.skipped.get('scenery', 0) + 1

            obj = bpy.data.objects.new(name, data)
            if data is None:
                obj.empty_display_type = 'PLAIN_AXES'
                obj.empty_display_size = 4 * opt.unit_scale
            coll.objects.link(obj)

            # Padre: otro objeto o un hueso de una armadura
            link = self.parent_link_for(tl)
            if link is not None:
                pf = self.parent_frame(link, self.cur_worlds(), self.cur_poses())
                if link[0] == 'obj':
                    obj.parent = self.objects[link[1]]
                else:
                    obj.parent = self.rigs[link[1]]['obj']
                    obj.parent_type = 'BONE'
                    obj.parent_bone = link[2]
                obj.matrix_parent_inverse = pf.inverted_safe()
                self.links[tl.id] = link
                self.base_pf[tl.id] = pf
            if tl.type == 'text':
                self.local_fix[tl.id] = Matrix.Rotation(math.radians(90), 4, 'X')
            elif self.extras is not None and self.extras.handles(tl.type):
                fix, drop_scale = self.extras.fix_for(self, tl)
                if fix is not None:
                    self.local_fix[tl.id] = fix
                if drop_scale:
                    self.unit_scale_ids.add(tl.id)
            obj.matrix_basis = self.basis_for(tl, Wd)
            obj['mineimator_id'] = tl.id
            obj['mineimator_type'] = tl.type
            self.apply_visibility(obj, tl, visible)
            self.objects[tl.id] = obj
            if tl.type == 'text':
                text_variants = self._build_text_variants(tl, obj, coll)
                if text_variants:
                    self.log("Text animation: %d stepped text variants imported for '%s'" %
                             (text_variants, tl.name or tl.id))
            self.base_world[tl.id] = Wd
            created += 1
            self.stats[tl.type] = self.stats.get(tl.type, 0) + 1
            if self.extras is not None and self.extras.handles(tl.type):
                try:
                    self.extras.finish(self, tl, st, obj)
                except Exception as e:
                    self.log("Error finishing '%s' (%s): %s" % (name, tl.type, e))

            if tl.id in rig_roots:
                self.build_rig(tl, obj, rig_roots[tl.id], rest_states)

        if self.rigs:
            self.pose_rigs(states)
            if opt.ik:
                self.add_ik(states)

        if opt.depth_masks:
            self.apply_depth_masks()

        if self.extras is not None:
            self.extras.finalize(self)
        self.distribute_collections()
        if opt.animation:
            self._prepare_animated_materials()

        # The Sequencer Scene is workspace-specific in Blender 5.x. Always
        # point the workspace used for this import at the scene we populated,
        # even when its current screen does not yet contain a Sequencer editor.
        # Also update any other workspaces that already contain a Sequencer.
        audio_count = self.import_audio(scene)
        if audio_count:
            linked_workspaces = 0
            current_workspace = getattr(context, "workspace", None)
            if current_workspace is not None:
                try:
                    current_workspace.sequencer_scene = scene
                    linked_workspaces += 1
                except (AttributeError, TypeError, ValueError) as exc:
                    self.log("Warning: could not link active workspace to imported audio: %s" % exc)

            for workspace in bpy.data.workspaces:
                if workspace == current_workspace:
                    continue
                has_sequencer = any(
                    area.type == 'SEQUENCE_EDITOR'
                    for screen in workspace.screens
                    for area in screen.areas
                )
                if not has_sequencer:
                    continue
                try:
                    workspace.sequencer_scene = scene
                    linked_workspaces += 1
                except (AttributeError, TypeError, ValueError) as exc:
                    self.log("Warning: could not link workspace '%s' to imported audio: %s" %
                             (workspace.name, exc))

            self.log("Audio Sequencer: %d events linked to '%s' (%d workspace(s)); each Mine-imator track maps to one VSE channel" %
                     (audio_count, scene.name, linked_workspaces))

        if opt.animation:
            if self._can_import_native_animation():
                self.import_native_animation(scene)
            else:
                if not self.messages or not any("Using evaluator bake:" in message for message in self.messages):
                    self.log("Using evaluator bake for rig, IK, or unsupported hierarchy features")
                self.bake_animation(scene)
            self._animate_materials(scene)
            self._animate_texture_maps(scene)

        if opt.pack_textures:
            for img in self.textures.images.values():
                if img is not None and not img.packed_file:
                    try:
                        img.pack()
                    except RuntimeError:
                        pass

        if opt.standard_view:
            try:
                scene.view_settings.view_transform = 'Standard'  # colores como en Mine-imator
            except TypeError:
                pass
        self.log("Objects created: %d" % created)
        if self.skipped:
            self.log("Not converted (no 3D geometry or unsupported): " +
                     ', '.join('%s x%d' % (k or '?', v) for k, v in sorted(self.skipped.items())))
        self.assets.close()
        return coll

    def apply_depth_masks(self):
        """Emula el truco de profundidad de Mine-imator.

        Mine-imator dibuja los objetos por orden de "depth" con test de
        profundidad. Un objeto casi invisible (alfa <= 0.05) dibujado antes que
        otro escribe en el buffer de profundidad y hace un "agujero" en los
        objetos que se dibujan después (p. ej. cuencas de los ojos que recortan
        la cara para que se vean los ojos). En Blender se reproduce con un
        modificador Boolean de diferencia.
        """
        proj = self.project
        masks = [tid for tid, a in self.obj_alpha.items()
                 if 0.001 < a <= 0.05 and tid in self.objects and self.objects[tid].type == 'MESH'
                 and not self.objects[tid].hide_viewport and not proj.timelines[tid].hq_hiding]
        if not masks:
            return

        def world_bbox(obj):
            pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
            return (Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))),
                    Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))))

        bpy.context.view_layer.update()
        boxes = {tid: world_bbox(o) for tid, o in self.objects.items() if o.type == 'MESH'}
        count = 0
        for mid in masks:
            mobj = self.objects[mid]
            mdepth = proj.timelines[mid].depth
            mn, mx = boxes[mid]
            used = False
            for tid, obj in self.objects.items():
                if tid == mid or obj.type != 'MESH' or tid in masks:
                    continue
                if proj.timelines[tid].depth <= mdepth:
                    continue
                if self.obj_alpha.get(tid, 1.0) <= 0.05:
                    continue
                bmn, bmx = boxes[tid]
                if any(bmx[i] < mn[i] or bmn[i] > mx[i] for i in range(3)):
                    continue
                mod = obj.modifiers.new('Máscara ' + mobj.name, 'BOOLEAN')
                mod.operation = 'DIFFERENCE'
                mod.object = mobj
                if hasattr(mod, 'solver'):
                    try:
                        mod.solver = 'EXACT'
                    except TypeError:
                        pass
                used = True
                count += 1
            if used:
                mobj.display_type = 'WIRE'
                mobj.hide_render = True
                mobj['mineimator_depth_mask'] = True
        if count:
            self.log("Depth masks emulated: %d cut-outs" % count)

    # -- visibilidad y jerarquia ------------------------------------------------

    def apply_visibility(self, obj, tl, visible):
        if not visible:
            obj.hide_viewport = True
            obj.hide_render = True
        if tl.hq_hiding:
            obj.hide_render = True  # oculto en el render de alta calidad de Mine-imator
        if tl.lq_hiding:
            obj.hide_viewport = True  # oculto en la vista previa de Mine-imator
        if self.obj_alpha.get(tl.id, 1.0) <= 0.001:
            obj.hide_render = True  # alfa 0: Mine-imator no lo dibuja
            obj.display_type = 'WIRE'
        # Las superficies interiores (formas invertidas, como el fondo de las cuencas de los ojos) y
        # las máscaras casi invisibles no proyectan sombra: si no, tapan la luz a lo que hay dentro
        # (los ojos se veían negros en Cycles).
        no_shadow = self.obj_alpha.get(tl.id, 1.0) <= 0.05
        if not no_shadow and tl.type == 'bodypart':
            part = self.part_lookup(tl)
            no_shadow = part is not None and any(getattr(s, 'invert', False) for s in part.shapes)
        if not no_shadow and tl.type in mi_data.SHAPE_TYPES:
            temp = self.project.templates.get(tl.temp)
            no_shadow = temp is not None and temp.shape_invert
        if no_shadow:
            obj.visible_shadow = False

    def parent_link_for(self, tl):
        p = tl.parent
        if not p:
            return None
        if p in self.bone_of:
            root = self.bone_of[p]
            bone, bend = self.rigs[root]['bones'][p][:2]
            return ('bone', root, bend if (bend and tl.lock_bend) else bone)
        if p in self.objects and p not in self.rig_meshes:
            return ('obj', p)
        return None

    def cur_worlds(self):
        return self.base_world

    def cur_poses(self):
        return {(r, n): m for r, rig in self.rigs.items() for n, m in rig['pose'].items()}

    def parent_frame(self, link, worlds, poses):
        if link[0] == 'obj':
            return self.basis_for(self.project.timelines[link[1]], worlds[link[1]])
        root, bone = link[1], link[2]
        L = self.rigs[root]['length'][bone]
        return worlds[root] @ poses[(root, bone)] @ Matrix.Translation((0.0, L, 0.0))

    # -- esqueleto ---------------------------------------------------------

    def static_bend(self, tl):
        """¿El doblado de la parte vale lo mismo en todos los fotogramas y no lo mueve un IK?"""
        if tl.type != 'bodypart':
            return False
        part = self.part_lookup(tl)
        if part is None or part.bend is None:
            return False
        proj = self.project
        chain = []
        cur = tl
        while cur is not None:
            chain.append(cur)
            if not cur.inherit_bend or not cur.parent:
                break
            cur = proj.timelines.get(cur.parent)
        frames = {0}
        for t in chain:
            frames.update(t.keyframe_positions())
            for kf in t.keyframes:
                if kf.values.get('IK_TARGET'):
                    return False
            if t.value_default.get('IK_TARGET'):
                return False
        seen = set()
        for f in frames:
            bx = by = bz = 0.0
            for t in chain:
                v = t.values_at(f)
                bx += v.get('BEND_ANGLE_X', 0.0) or 0.0
                by += v.get('BEND_ANGLE_Y', 0.0) or 0.0
                bz += v.get('BEND_ANGLE_Z', 0.0) or 0.0
            seen.add((round(bx, 3), round(by, 3), round(bz, 3)))
            if len(seen) > 1:
                return False
        return True

    def _bone_shape(self, part):
        """Dirección (MI) y longitudes (unidades MI) de los huesos de una parte."""
        dirs = {'lower': (0, 0, -1), 'upper': (0, 0, 1),
                'bottom': (0, 0, -1), 'top': (0, 0, 1),
                'left': (-1, 0, 0), 'right': (1, 0, 0),
                'back': (0, -1, 0), 'front': (0, 1, 0)}
        corners = []
        for sh in part.shapes:
            rotm = gm.rotation(*sh.rotation)
            for cx in (sh.frm[0], sh.to[0]):
                for cy in (sh.frm[1], sh.to[1]):
                    for cz in (sh.frm[2], sh.to[2]):
                        p = gm.transform_point(rotm, (cx, cy, cz))
                        corners.append((p[0] + sh.position[0], p[1] + sh.position[1], p[2] + sh.position[2]))
        if part.bend is not None:
            d = dirs[part.bend.part]
        else:
            d = None
            kids = [c.position for c in part.parts if any(abs(v) > 1e-4 for v in c.position)]
            if kids:
                avg = [sum(k[i] for k in kids) / len(kids) for i in range(3)]
                n = math.sqrt(sum(a * a for a in avg))
                if n > 1e-4:
                    d = tuple(a / n for a in avg)
            if d is None:
                best, d = -1.0, (0, 0, 1)
                for cand in dirs.values():
                    ext = max((sum(c[i] * cand[i] for i in range(3)) for c in corners), default=0.0)
                    if ext > best + 1e-6:
                        best, d = ext, cand
        ext = max((sum(c[i] * d[i] for i in range(3)) for c in corners), default=0.0)
        if part.bend is not None:
            piv = [0.0, 0.0, 0.0]
            piv[geo.PART_AXIS[part.bend.part]] = part.bend.offset
            dist = sum(piv[i] * d[i] for i in range(3))
            lower = ext - dist
            if mi_data.supports_ik(part):
                # Mine-imator resuelve el IK con el extremo a end_offset del pivote
                lower = part.bend.end_offset
            return d, max(dist, 0.5), max(lower, 0.5), piv
        return d, max(ext, 1.0), None, None

    def build_rig(self, root, arm_obj, parts, rest_states):
        u = self.conv.unit
        A_rest, _r = decompose(self.conv.matrix(rest_states[root.id].matrix_render))
        A_inv = A_rest.inverted_safe()
        rig = {'obj': arm_obj, 'bones': {}, 'rest_rel': {}, 'length': {}, 'rest': {}, 'parent': {},
               'order': [], 'pose': {}}
        self.rigs[root.id] = rig
        used = set()

        def uniq(n):
            n = (n or 'parte')[:55]
            base, i = n, 1
            while n in used:
                n = '%s.%03d' % (base, i)
                i += 1
            used.add(n)
            return n

        spec = []
        for b in parts:
            # Partes de modelo (con forma y bend) o elementos del rig (carpetas, primitivas...)
            part = self.part_lookup(b) if b.type == 'bodypart' else None
            R = A_inv @ self.conv.matrix(rest_states[b.id].matrix_render)
            loc, rot, _s = R.decompose()
            Fr = Matrix.LocRotScale(loc, rot, Vector((1, 1, 1)))
            if part is not None:
                d, L1, L2, piv = self._bone_shape(part)
                db = Vector((d[0], -d[1], d[2])).normalized()
                raxis = Vector((0, 1, 0)).rotation_difference(db).to_matrix().to_4x4()

            else:
                L1, L2, piv = 4.0, None, None
                raxis = Matrix.Identity(4)
            name = uniq(self.object_name(b))
            bend_name = uniq(name + '_bend') if (part is not None and part.bend is not None) else None
            Tp = Matrix.Translation((piv[0] * u, -piv[1] * u, piv[2] * u)) if piv else None
            rig['bones'][b.id] = (name, bend_name, raxis, Tp, part)
            rig['length'][name] = L1 * u
            if bend_name:
                rig['length'][bend_name] = L2 * u
            spec.append((b, name, bend_name, Fr @ raxis, (Fr @ Tp @ raxis) if Tp else None))
            self.bone_of[b.id] = root.id

        ids = {b.id for b in parts}
        for b, name, bend_name, _m, _mb in spec:
            pname = None
            if b.parent in ids:
                pbone, pbend = rig['bones'][b.parent][:2]
                pname = pbend if (pbend and b.lock_bend) else pbone
            rig['parent'][name] = pname
            if bend_name:
                rig['parent'][bend_name] = name

        # Huesos en modo edición
        view_layer = bpy.context.view_layer
        hidden = arm_obj.hide_viewport
        arm_obj.hide_viewport = False
        prev_active = view_layer.objects.active
        view_layer.objects.active = arm_obj
        bpy.ops.object.mode_set(mode='EDIT')
        ebs = arm_obj.data.edit_bones
        for b, name, bend_name, m, mb in spec:
            for n, mat in ((name, m), (bend_name, mb)):
                if n is None:
                    continue
                eb = ebs.new(n)
                eb.head = (0, 0, 0)
                eb.tail = (0, 1, 0)
                eb.matrix = mat
                eb.length = max(rig['length'][n], 1e-3)
        for n, pn in rig['parent'].items():
            if pn:
                ebs[n].parent = ebs[pn]
                ebs[n].use_connect = False
        bpy.ops.object.mode_set(mode='OBJECT')
        view_layer.objects.active = prev_active
        arm_obj.hide_viewport = hidden

        for bone in arm_obj.data.bones:
            rig['rest'][bone.name] = bone.matrix_local.copy()
            rig['length'][bone.name] = bone.length
        # orden padres -> hijos
        order, seen = [], set()

        def visit(n):
            if n in seen:
                return
            p = rig['parent'].get(n)
            if p:
                visit(p)
            seen.add(n)
            order.append(n)
        for n in rig['parent']:
            visit(n)
        rig['order'] = order
        rig['pose'] = self.rig_poses(root.id, self.frame_states, self.base_world[root.id])
        # Malla en espacio de reposo: la que, deformada por la pose del fotograma importado,
        # queda exactamente donde la pone Mine-imator (escala y cizallamiento incluidos).
        # Se usa la pose que cada hueso alcanza de verdad (con escala en la cadena, p. ej. el IK
        # de los brazos, difiere de la objetivo): así la pieza queda exacta en el fotograma importado.
        self.rig_bases(rig, rig['pose'])
        reached = rig['reached']
        A_inv_f = self.base_world[root.id].inverted_safe()
        for b in parts:
            name = rig['bones'][b.id][0]
            K = reached[name] @ rig['rest'][name].inverted_safe()
            rig['rest_rel'][b.id] = K.inverted_safe() @ A_inv_f @ self.conv.matrix(self.frame_states[b.id].matrix_render)
        arm_obj['mineimator_rig'] = True
        arm_obj.show_in_front = True  # huesos visibles a través de la malla

    def rig_poses(self, root_id, states, A):
        """Matrices de pose (espacio de la armadura) de cada hueso."""
        rig = self.rigs[root_id]
        A_inv = A.inverted_safe()
        F = Matrix.Diagonal((1.0, -1.0, 1.0, 1.0))
        poses = {}
        for tid, (bone, bend, raxis, Tp, part) in rig['bones'].items():
            # Keep the complete evaluator matrix here.  rig_bases() deliberately
            # solves the resulting parent-space transform against Blender's TRS-only
            # bone basis; decomposing this matrix first discards its shear residual
            # before that solver can account for it, which causes animated child
            # bones to drift relative to Mine-imator under non-uniform parent scale.
            M = A_inv @ self.conv.matrix(states[tid].matrix_render)
            poses[bone] = M @ raxis
            if bend:
                bv = part._limit_bend(mi_data._vec_bend(states[tid].inherit))
                Rb = F @ gm_to_matrix(gm.build(0, 0, 0, bv[0], bv[1], bv[2], 1, 1, 1)) @ F
                poses[bend] = M @ Tp @ Rb @ raxis
        return poses

    def rig_bases(self, rig, poses):
        """matrix_basis de cada hueso para que alcance su matriz de pose.

        Blender reduce cada matrix_basis a posición/rotación/escala. Bajo un padre con escala
        no uniforme, un hijo girado necesitaría cizallamiento, que un hueso no admite; esos
        huesos se marcan (la primera vez) para no heredar escala (inherit_scale NONE), con lo
        que vuelven a ser exactos. Cada hijo se calcula respecto a la matriz que su padre
        alcanza de verdad, para que el error no se acumule.
        """
        noscale = rig.setdefault('noscale', {})
        out = {}
        got = {}
        for n in rig['order']:
            W = poses[n]
            rest = rig['rest'][n]
            p = rig['parent'].get(n)
            if p is None:
                loc, rot, sca = (rest.inverted_safe() @ W).decompose()
                out[n] = Matrix.LocRotScale(loc, rot, sca)
                got[n] = rest @ out[n]
                continue
            M = got[p] @ rig['rest'][p].inverted_safe() @ rest

            def full():
                loc, rot, sca = (M.inverted_safe() @ W).decompose()
                b = Matrix.LocRotScale(loc, rot, sca)
                return b, M @ b

            def none():
                # inherit_scale NONE: pose = T(M · loc) · (norm(padre) · offset3 · basis3)
                q3 = got[p].normalized().to_3x3() @ (rig['rest'][p].inverted_safe() @ rest).to_3x3()
                loc = M.inverted_safe() @ W.to_translation()
                _l, rot, sca = (q3.inverted_safe() @ W.to_3x3()).to_4x4().decompose()
                b = Matrix.LocRotScale(loc, rot, sca)
                return b, Matrix.Translation(M @ loc) @ (q3 @ b.to_3x3()).to_4x4()

            def err(G):
                return max(abs(G[i][j] - W[i][j]) for i in range(3) for j in range(4))

            if n in noscale:
                out[n], got[n] = none() if noscale[n] else full()
                continue
            bf, gf = full()
            if err(gf) < 1e-4:
                noscale[n] = False
                out[n], got[n] = bf, gf
                continue
            bn, gn = none()
            noscale[n] = err(gn) < err(gf)
            out[n], got[n] = (bn, gn) if noscale[n] else (bf, gf)
        rig['reached'] = got
        return out

    def pose_rigs(self, states):
        for root_id, rig in self.rigs.items():
            arm = rig['obj']
            bases = self.rig_bases(rig, rig['pose'])
            for n, flag in rig['noscale'].items():
                if flag:
                    arm.data.bones[n].inherit_scale = 'NONE'
            for n, basis in bases.items():
                pb = arm.pose.bones[n]
                pb.rotation_mode = 'QUATERNION'
                pb.matrix_basis = basis

    def add_ik(self, states):
        """Restricciones IK en las extremidades que lo usan en Mine-imator.

        La pose importada ya es la que resolvió Mine-imator y se mantiene. Para cada cadena
        se busca una configuración del IK de Blender (con polo, o sin polo y con una flexión
        previa mínima) que (1) no cambie esa pose y (2) pliegue hacia el lado del polo
        cuando el objetivo se acerca. Si no existe, la restricción se deja silenciada."""
        view_layer = bpy.context.view_layer
        made = muted = pose_muted = 0
        # sin mallas visibles la búsqueda del IK evalúa solo huesos (mucho más rápido)
        hidden = [(o, o.hide_viewport) for o in bpy.data.objects if o.type == 'MESH']
        for o, _h in hidden:
            o.hide_viewport = True
        for root_id, rig in self.rigs.items():
            arm = rig['obj']
            A_inv = self.base_world[root_id].inverted_safe()
            for tid, (bone, bend, raxis, Tp, part) in rig['bones'].items():
                if not bend or not mi_data.supports_ik(part):
                    continue
                v = states[tid].values
                target = v.get('IK_TARGET')
                if not target or target not in self.objects or target in self.rig_meshes:
                    continue
                pole = v.get('IK_TARGET_ANGLE')
                pole_obj = self.objects[pole] if (pole and pole in self.objects and pole not in self.rig_meshes) else None
                pole_loc = (A_inv @ self.base_world[pole]).to_translation() if pole_obj is not None else None
                c = arm.pose.bones[bend].constraints.new('IK')
                c.target = self._ik_goal(arm, rig, bend, self.objects[target])
                c.chain_count = 2
                made += 1
                pbb = arm.pose.bones[bend]
                base_basis = pbb.matrix_basis.copy()
                if not self._configure_ik(arm, rig, bone, bend, c, pole_obj, pole_loc, view_layer):
                    c.mute = True
                    muted += 1
                    view_layer.update()
                elif self.opt.ik_keep_pose:
                    # Con escala en la cadena (brazos) el IK de Blender no mantiene la pose: la mano
                    # se desplaza y se abre un hueco con el antebrazo. Se prioriza la pose exacta.
                    L = rig['length'][bend]
                    ref, now = rig['reached'][bend], pbb.matrix
                    disp = max((now @ Vector(p) - ref @ Vector(p)).length for p in ((0, 0, 0), (0, L, 0)))
                    chain = rig['length'][bone] + L
                    if disp / max(chain, 1e-6) > 0.02:
                        pbb.matrix_basis = base_basis
                        c.mute = True
                        pose_muted += 1
                        view_layer.update()
        for o, h in hidden:
            o.hide_viewport = h
        view_layer.update()
        if made:
            self.log("IK constraints created: %d" % made)
        if muted:
            self.log("IK disabled on %d limbs (no stable configuration was found)" % muted)
        if pose_muted:
            self.log("IK muted on %d limbs because it altered the imported pose (scaled chain); "
                     "enable it on the _bend bone or turn off 'Keep pose'" % pose_muted)

    def _ik_goal(self, arm, rig, bend, cube):
        """Objetivo del IK: un empty hijo del cubo colocado en la punta de la pose importada.

        En Mine-imator la punta no coincide con el centro del cubo; si el IK de Blender apuntara
        al cubo, tiraría de la mano al importar. Con el empty la pose de partida no cambia y el
        objetivo sigue al cubo igualmente."""
        bpy.context.view_layer.update()  # matrix_world al día antes de calcular la inversa del padre
        tip = arm.matrix_world @ (rig['reached'][bend] @ Vector((0.0, rig['length'][bend], 0.0)))
        goal = bpy.data.objects.new(cube.name + ' (IK)', None)
        goal.empty_display_type = 'SPHERE'
        goal.empty_display_size = max(cube.dimensions) * 0.15 if max(cube.dimensions) > 0 else 0.1
        colls = cube.users_collection
        (colls[0] if colls else bpy.context.scene.collection).objects.link(goal)
        goal.matrix_world = Matrix.Translation(tip)
        goal.parent = cube
        goal.matrix_parent_inverse = cube.matrix_world.inverted_safe()
        goal.hide_render = True
        bpy.context.view_layer.update()
        return goal

    def _ik_deviation(self, arm, rig, bone, bend):
        """Cuánto se aleja la cadena de la pose importada (relativo a la longitud del hueso)."""
        worst = 0.0
        for n in (bone, bend):
            G, W = arm.pose.bones[n].matrix, rig['reached'][n]
            L = max(rig['length'][n], 1e-6)
            for p in ((0, 0, 0), (0, L, 0), (L, 0, 0), (0, 0, L)):
                worst = max(worst, (G @ Vector(p) - W @ Vector(p)).length / L)
        return worst

    def _ik_folds_to_pole(self, arm, rig, bone, bend, c, pole_loc, view_layer):
        """¿Al acercar el objetivo, la articulación se desplaza hacia el lado del polo?"""
        pu, pb = arm.pose.bones[bone], arm.pose.bones[bend]
        cube = c.target
        saved = cube.matrix_world.copy()
        hip = pu.matrix.translation.copy()
        tgt = arm.matrix_world.inverted() @ saved.translation
        try:
            m = saved.copy()
            m.translation = arm.matrix_world @ (hip + (tgt - hip) * 0.6)
            cube.matrix_world = m
            view_layer.update()
            knee = pb.matrix.translation
            tip = pb.matrix @ Vector((0, rig['length'][bend], 0))
            a = tip - hip
            if a.length < 1e-6:
                return False
            a.normalize()
            off = (knee - hip) - a * (knee - hip).dot(a)
            pd = pole_loc - hip
            pd -= a * pd.dot(a)
            return off.length > 1e-6 and pd.length > 1e-6 and off.dot(pd) > 0
        finally:
            cube.matrix_world = saved
            view_layer.update()
    def _configure_ik(self, arm, rig, bone, bend, c, pole_obj, pole_loc, view_layer):
        """Busca la configuración del IK de Blender que conserva la pose importada y pliega
        hacia el polo al acercar el objetivo.

        Una cadena perfectamente recta no se pliega en Blender, así que se parte de una
        flexión previa mínima (probada hacia los dos lados); para cada una se barre el
        ángulo del polo (grueso y luego fino) y se elige el que menos altera la pose."""
        pu, pb = arm.pose.bones[bone], arm.pose.bones[bend]
        # La pose que el hueso alcanza de verdad (con escala IK en la cadena difiere de la objetivo
        # por el cizallamiento): es la referencia y a ella se vuelve, no a la matriz objetivo.
        base_basis = pb.matrix_basis.copy()
        imported = rig['reached'][bend].copy()
        # Con escala en la cadena el IK de Blender no reproduce la pose exactamente: se admite una
        # desviación pequeña (se prima que el polo y el IK funcionen). Si no hay una configuración
        # tan cercana, se descarta el polo o se silencia la restricción.
        tol_exact, tol_loose = 0.06, 0.3
        view_layer.update()

        def set_prebend(sign):
            pb.matrix_basis = base_basis
            view_layer.update()
            if pole_loc is None:
                return
            hip, knee = pu.matrix.translation.copy(), pb.matrix.translation.copy()
            tip = pb.matrix @ Vector((0, rig['length'][bend], 0))
            a = tip - hip
            if a.length < 1e-6 or (knee - hip).length < 1e-6 or (tip - knee).length < 1e-6:
                return
            a.normalize()
            if (knee - hip).angle(tip - knee, 0.0) > math.radians(3.0):
                return  # ya está doblada
            p = pole_loc - hip
            p -= a * a.dot(p)
            if p.length < 1e-6:
                return
            T = Matrix.Translation(knee)
            pb.matrix = T @ Matrix.Rotation(sign * math.radians(1.5), 4, a.cross(p.normalized())) @ T.inverted() @ imported
            view_layer.update()

        def dev_at(ang, sign):
            # el solver conserva memoria entre evaluaciones: se parte siempre del mismo estado
            set_prebend(sign)
            c.pole_angle = math.atan2(math.sin(ang), math.cos(ang))
            view_layer.update()
            return self._ik_deviation(arm, rig, bone, bend)

        if pole_obj is not None:
            c.pole_target = pole_obj
            found = []
            for sign in (1.0, -1.0):
                coarse = sorted((dev_at(-math.pi + k * math.pi / 12, sign), -math.pi + k * math.pi / 12)
                                for k in range(24))
                for d0, a0 in coarse[:2]:
                    if d0 > tol_loose:
                        continue
                    for j in range(-6, 7):
                        a = a0 + j * math.radians(2.5)
                        found.append((dev_at(a, sign) if j else d0, a, sign))
            found.sort()
            for d, a, sign in found[:8]:
                if d > tol_loose:
                    break
                dev_at(a, sign)
                set_prebend(sign)
                c.pole_angle = math.atan2(math.sin(a), math.cos(a))
                view_layer.update()
                if self._ik_folds_to_pole(arm, rig, bone, bend, c, pole_loc, view_layer):
                    set_prebend(sign)
                    c.pole_angle = math.atan2(math.sin(a), math.cos(a))
                    view_layer.update()
                    return True
            c.pole_target = None
        # sin polo: la flexión previa decide el plano; basta con no alterar la pose
        for sign in (1.0, -1.0):
            set_prebend(sign)
            if self._ik_deviation(arm, rig, bone, bend) <= tol_exact:
                return True
        pb.matrix_basis = base_basis
        view_layer.update()
        return False
    # -- animacion -----------------------------------------------------------

    @staticmethod
    def _transition_at(timeline, frame):
        """Return the outgoing transition, snapping near-authored frames safely."""
        return mi_animation.outgoing_transition_at(timeline, frame, tolerance=1e-5)

    def _optimize_baked_curves(self, owner, timeline=None, bone_timelines=None, tolerance=1e-3):
        """Remove redundant evaluator samples without moving authored keyframes."""
        protected_by_timeline = {}

        def authored_output_frames(source_timeline):
            if source_timeline is None:
                return set()
            cache_key = str(source_timeline.id)
            if cache_key in protected_by_timeline:
                return protected_by_timeline[cache_key]
            frames = set()
            current = source_timeline
            visited = set()
            while current is not None and current.id not in visited:
                visited.add(current.id)
                frames.update(self._output_frame(key.position) for key in current.keyframes)
                current = self.project.timelines.get(current.parent) if current.parent else None
            protected_by_timeline[cache_key] = frames
            return frames

        removed = 0
        for curve in Importer._action_fcurves(owner):
            leaf_path = curve.data_path.rsplit(".", 1)[-1]
            if leaf_path not in {"location", "rotation_euler", "rotation_quaternion", "scale"}:
                continue
            curve.update()
            points = sorted(curve.keyframe_points, key=lambda point: float(point.co.x))
            if len(points) <= 2:
                continue

            curve_timeline = timeline
            if curve_timeline is None and bone_timelines and curve.data_path.startswith('pose.bones["'):
                bone_name = curve.data_path.split('pose.bones["', 1)[1].split('"', 1)[0]
                curve_timeline = bone_timelines.get(bone_name)
            protected = authored_output_frames(curve_timeline)
            samples = [(float(point.co.x), float(point.co.y)) for point in points]
            keep = set(mi_animation.simplify_sample_indices(
                samples, tolerance=tolerance, protected_frames=protected
            ))
            for index in reversed(range(len(points))):
                if index in keep:
                    continue
                try:
                    curve.keyframe_points.remove(points[index], fast=True)
                except TypeError:
                    curve.keyframe_points.remove(points[index])
                removed += 1
            curve.update()
        return removed

    def _set_baked_interpolation(self, owner, timeline=None, bone_timelines=None):
        """Keep evaluator-baked samples linear, but preserve instant holds.

        Mine-imator easing has already been evaluated at sample time. Reapplying
        Blender easing would distort that path. The exception is 'instant':
        its outgoing segment must hold the left value until the next source key.
        """
        anim_data = getattr(owner, "animation_data", None)
        action = getattr(anim_data, "action", None)
        if action is None:
            return
        if timeline is None:
            try:
                source_timeline_id = owner.get("mi_source_timeline_id")
                timeline = self.project.timelines.get(str(source_timeline_id)) if source_timeline_id else None
            except (AttributeError, TypeError, ReferenceError):
                timeline = None

        curves = Importer._action_fcurves(owner)
        for curve in curves:
            curve.update()
            points = sorted(curve.keyframe_points, key=lambda point: float(point.co.x))
            if curve.data_path in {"hide_viewport", "hide_render", "dof.use_dof", '["mi_dof_fringe"]'}:
                for point in points:
                    point.interpolation = "CONSTANT"
                curve.update()
                continue

            curve_timeline = timeline
            if curve_timeline is None and bone_timelines and curve.data_path.startswith('pose.bones["'):
                bone_name = curve.data_path.split('pose.bones["', 1)[1].split('"', 1)[0]
                curve_timeline = bone_timelines.get(bone_name)

            for point in points:
                source_frame = self._source_frame(point.co.x)

                # A transition is active over the whole segment after its
                # authored key, not only at the key's exact frame. Resolve the
                # outgoing transition on every animated timeline in this
                # transform's parent chain. A parent can contribute an instant
                # hold while a child is also moving; only use CONSTANT when
                # every active transform track is instant, otherwise retain
                # the evaluator-baked linear samples so the child's motion is
                # not frozen by its parent's transition.
                active_transitions = []
                transition_timeline = curve_timeline
                visited = set()
                while transition_timeline is not None and transition_timeline.id not in visited:
                    visited.add(transition_timeline.id)
                    keyframes = getattr(transition_timeline, "keyframes", ())
                    if keyframes and float(source_frame) >= min(
                        float(key.position) for key in keyframes
                    ):
                        active_transitions.append(mi_data.normalize_transition(
                            mi_animation.outgoing_transition_at(
                                transition_timeline, source_frame, tolerance=1e-5
                            )
                        ))
                    parent_id = getattr(transition_timeline, "parent", None)
                    transition_timeline = (
                        self.project.timelines.get(parent_id) if parent_id else None
                    )

                all_instant = bool(active_transitions) and all(
                    transition == "instant" for transition in active_transitions
                )
                point.interpolation = mi_animation.baked_interpolation(
                    "instant" if all_instant else "linear",
                    authored_key=all_instant,
                )
            curve.update()

    def _can_import_native_animation(self):
        """Check whether Blender parenting and rotation channels can represent the scene."""
        self.camera_shake_bake = any(
            timeline.type == "camera"
            and any(bool(key.values.get("CAM_SHAKE", False)) for key in timeline.keyframes)
            for timeline in self.project.order
        )
        if self.camera_shake_bake:
            self.log("Using evaluator bake: Mine-imator camera shake is evaluated per frame")
            return False
        # Quaternion/native sparse curves encode orientation but discard winding:
        # 0, 360 and 720 degrees can be the same orientation. Route such tracks
        # through the frame-by-frame evaluator bake, where Euler continuity can
        # retain the turns. This includes camera timelines in self.objects.
        for timeline in self.project.order:
            previous = None
            for key in timeline.keyframes:
                values = key.values
                rotation = tuple(float(values.get(name, 0.0) or 0.0)
                                 for name in ("ROT_X", "ROT_Y", "ROT_Z"))
                if previous is not None and any(
                    abs(rotation[i] - previous[i]) > 180.0 for i in range(3)
                ):
                    self.rotation_winding_bake = True
                    self.log(
                        "Using evaluator bake: multi-turn rotation on timeline %s requires continuous Euler sampling"
                        % (timeline.name or timeline.id)
                    )
                    return False
                previous = rotation
        self.rotation_winding_bake = False
        if self.rigs or self.rig_meshes:
            return False
        for tid, link in self.links.items():
            if link[0] != "obj":
                return False
            timeline = self.project.timelines.get(tid)
            if timeline is None:
                return False
            # Blender's ordinary parent transform represents the common MI case.
            # Non-standard inheritance and pivot modes need the evaluator fallback.
            if not (timeline.inherit_position and timeline.inherit_rotation and timeline.inherit_scale):
                return False
            if timeline.inherit_rot_point or timeline.scale_resize or timeline.rot_point_custom:
                return False

        # A parent/child matrix can acquire shear even when each source transform
        # is TRS. Blender object channels cannot store that local residual. Check
        # authored times and interval midpoints before selecting the native path.
        frames = sorted({
            float(frame)
            for timeline in self.project.order
            for frame in timeline.keyframe_positions()
        })
        check_frames = set(frames)
        check_frames.update((a + b) / 2.0 for a, b in zip(frames, frames[1:]) if b > a + 1)
        for frame in sorted(check_frames):
            states = mi_data.evaluate(
                self.project, frame, self.part_lookup, ik=self.opt.ik,
                no_scale=getattr(self, "no_scale", ()),
            )
            worlds = {}
            for tid in self.objects:
                if tid not in states or tid in self.rig_meshes:
                    continue
                world_matrix = self.conv.matrix(states[tid].matrix_render)
                world_decomposed, world_residual = decompose(world_matrix)
                worlds[tid] = world_decomposed
                current_residual = world_residual if world_residual is not None else Matrix.Identity(4)
                base_residual = self.base_residual.get(tid, Matrix.Identity(4))
                residual_delta = max(
                    abs(current_residual[i][j] - base_residual[i][j])
                    for i in range(4) for j in range(4)
                )
                if residual_delta > 1e-4:
                    self.log(
                        "Using evaluator bake: animated world-space shear on timeline %s cannot be represented by native TRS curves"
                        % tid
                    )
                    return False

            for tid, link in self.links.items():
                parent_world = self.parent_frame(link, worlds, {})
                basis = self.base_pf[tid] @ parent_world.inverted_safe() @ worlds[tid]
                _decomposed, residual = decompose(basis)
                if residual is not None:
                    self.log(
                        "Using evaluator bake: parent-space shear on timeline %s cannot be represented by native TRS curves"
                        % tid
                    )
                    return False
        return True

    @staticmethod
    def _simplex_noise_1d(x):
        """Mine-imator's bundled SimplexNoise1234 1D noise."""
        i0 = math.floor(x)
        i1 = i0 + 1
        x0 = x - i0
        x1 = x0 - 1.0

        def contribution(index, offset):
            h = _MI_SIMPLEX_PERM[index & 0xff] & 15
            gradient = 1.0 + (h & 7)
            if h & 8:
                gradient = -gradient
            attenuation = 1.0 - offset * offset
            return attenuation ** 4 * gradient * offset

        return 0.25 * (contribution(i0, x0) + contribution(i1, x1))

    @staticmethod
    def _simplex_noise_2d(x, y):
        """Mine-imator's bundled SimplexNoise1234 2D noise."""
        f2 = 0.366025403
        g2 = 0.211324865
        skew = (x + y) * f2
        i = math.floor(x + skew)
        j = math.floor(y + skew)
        unskew = (i + j) * g2
        x0 = x - (i - unskew)
        y0 = y - (j - unskew)
        i1, j1 = (1, 0) if x0 > y0 else (0, 1)
        x1 = x0 - i1 + g2
        y1 = y0 - j1 + g2
        x2 = x0 - 1.0 + 2.0 * g2
        y2 = y0 - 1.0 + 2.0 * g2
        ii = i & 0xff
        jj = j & 0xff

        def contribution(hash_value, dx, dy):
            attenuation = 0.5 - dx * dx - dy * dy
            if attenuation < 0.0:
                return 0.0
            h = hash_value & 7
            u = dx if h < 4 else dy
            v = dy if h < 4 else dx
            gradient = (-u if h & 1 else u) + (-2.0 * v if h & 2 else 2.0 * v)
            return attenuation ** 4 * gradient

        p = _MI_SIMPLEX_PERM
        n0 = contribution(p[ii + p[jj]], x0, y0)
        n1 = contribution(p[ii + i1 + p[jj + j1]], x1, y1)
        n2 = contribution(p[ii + 1 + p[jj + 1]], x2, y2)
        return 40.0 * (n0 + n1 + n2)

    @classmethod
    def _camera_shake_matrix(cls, frame, tempo, values):
        """Recreate Mine-imator's deterministic per-axis simplex camera shake."""
        time = float(frame) / max(1.0, float(tempo or 24.0))
        shake = Vector((
            cls._simplex_noise_1d(time * float(values.get("CAM_SHAKE_SPEED_X", 1.0) or 0.0))
            * float(values.get("CAM_SHAKE_STRENGTH_X", 1.0) or 0.0),
            cls._simplex_noise_2d(
                time * float(values.get("CAM_SHAKE_SPEED_Y", 1.0) or 0.0), 1000.0
            ) * float(values.get("CAM_SHAKE_STRENGTH_Y", 1.0) or 0.0),
            cls._simplex_noise_2d(
                time * float(values.get("CAM_SHAKE_SPEED_Z", 1.0) or 0.0), 2000.0
            ) * float(values.get("CAM_SHAKE_STRENGTH_Z", 1.0) or 0.0),
        ))
        if bool(values.get("CAM_SHAKE_MODE", False)):
            return Matrix.Translation(shake)
        return Euler(tuple(math.radians(component) for component in shake), "XYZ").to_matrix().to_4x4()

    @staticmethod
    def _apply_camera_dof(camera_data, values, frame=None):
        """Transfer MI focus/aperture values without introducing Blender's default heavy blur."""
        dof = camera_data.dof
        # Mine-imator DOF is a depth-buffer circle-of-confusion shader with independent
        # near/far ranges and fade distances. Blender's optical f-stop model is not an
        # equivalent; enabling it here produced visibly excessive, incorrect blur.
        # Keep the source controls editable and avoid changing the imported image until
        # the Mine-imator CoC compositor pass is implemented.
        dof.use_dof = False
        depth = max(0.01, float(values.get("CAM_DOF_DEPTH", 0.0) or 0.0) / core.MI_UNITS_PER_BLOCK)
        dof.focus_distance = depth
        blur_size = max(0.0, float(values.get("CAM_DOF_BLUR_SIZE", 0.01) or 0.0))
        dof.aperture_fstop = 128.0
        camera_data["mi_dof_native_approximation_enabled"] = False
        blade_amount = int(max(0, min(16, values.get("CAM_BLADE_AMOUNT", 0) or 0)))
        if blade_amount >= 3:
            dof.aperture_blades = blade_amount
        dof.aperture_rotation = math.radians(float(values.get("CAM_BLADE_ANGLE", 0.0) or 0.0))

        # Blender's DOF model differs from Mine-imator's CoC shader. Keep source controls
        # on the camera so they remain inspectable and available to future compositor work.
        source_values = {
            "mi_dof_depth": depth,
            "mi_dof_range": float(values.get("CAM_DOF_RANGE", 200.0) or 0.0) / core.MI_UNITS_PER_BLOCK,
            "mi_dof_fade_size": float(values.get("CAM_DOF_FADE_SIZE", 100.0) or 0.0) / core.MI_UNITS_PER_BLOCK,
            "mi_dof_blur_size": blur_size,
            "mi_dof_blur_ratio": float(values.get("CAM_DOF_BLUR_RATIO", 0.0) or 0.0),
            "mi_dof_bias": float(values.get("CAM_DOF_BIAS", 0.0) or 0.0),
            "mi_dof_threshold": float(values.get("CAM_DOF_THRESHOLD", 0.0) or 0.0),
            "mi_dof_gain": float(values.get("CAM_DOF_GAIN", 0.0) or 0.0),
            "mi_dof_fringe": bool(values.get("CAM_DOF_FRINGE", False)),
            "mi_dof_aperture_fstop": float(dof.aperture_fstop),
        }
        for key, value in source_values.items():
            camera_data[key] = value
            if frame is not None:
                camera_data.keyframe_insert(data_path='["%s"]' % key, frame=frame)
        if frame is not None:
            camera_data.keyframe_insert(data_path="dof.use_dof", frame=frame)
            camera_data.keyframe_insert(data_path="dof.focus_distance", frame=frame)
            camera_data.keyframe_insert(data_path="dof.aperture_fstop", frame=frame)
            camera_data.keyframe_insert(data_path="dof.aperture_rotation", frame=frame)

    @staticmethod
    def _store_camera_source_values(camera_data, values, frame=None, force=False):
        """Preserve Mine-imator's complete CAM_* timeline state as editable, keyframed camera properties."""
        for source_key, raw_value in values.items():
            if not source_key.startswith("CAM_") or raw_value is None:
                continue
            if isinstance(raw_value, bool):
                value = bool(raw_value)
            elif isinstance(raw_value, (int, float)):
                value = float(raw_value)
                if not math.isfinite(value):
                    continue
                if source_key in {"CAM_BLADE_AMOUNT", "CAM_WIDTH", "CAM_HEIGHT"}:
                    value = int(value)
            elif isinstance(raw_value, (tuple, list)) and len(raw_value) in (3, 4):
                try:
                    value = tuple(float(component) for component in raw_value)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not all(math.isfinite(component) for component in value):
                    continue
            elif isinstance(raw_value, str):
                value = raw_value
            else:
                continue

            property_name = "mi_cam_" + source_key
            previous = camera_data.get(property_name)
            changed = previous is None or previous != value
            if changed:
                camera_data[property_name] = value
                try:
                    ui = camera_data.id_properties_ui(property_name)
                    if isinstance(value, bool):
                        ui.update(default=value, description="Mine-imator " + source_key)
                    elif isinstance(value, (int, float)):
                        ui.update(default=value, description="Mine-imator " + source_key)
                    elif isinstance(value, tuple) and len(value) in (3, 4):
                        ui.update(default=value, subtype="COLOR", min=0.0, max=1.0,
                                  description="Mine-imator " + source_key)
                except (AttributeError, TypeError, ValueError):
                    pass

            if frame is not None and (changed or force):
                camera_data.keyframe_insert(
                    data_path='["%s"]' % property_name, frame=frame
                )

    @staticmethod
    def _camera_lens_from_fov(camera_data, fov):
        """Convert Mine-imator's vertical field of view (degrees) to Blender lens."""
        fov = math.radians(float(fov if fov is not None else 45.0))
        fov = max(0.001, min(fov, math.radians(170.0)))
        camera_data.sensor_fit = "VERTICAL"
        return camera_data.sensor_height / (2.0 * math.tan(fov / 2.0))

    def _set_camera_cut_markers(self, scene):
        """Translate Mine-imator camera visibility hand-offs into Blender camera markers."""
        cameras = [
            (self.project.timelines[tid], obj)
            for tid, obj in self.objects.items()
            if tid in self.project.timelines
            and self.project.timelines[tid].type == "camera"
            and getattr(obj, "type", None) == "CAMERA"
        ]
        if not cameras:
            return

        frames = set()
        for timeline, _obj in cameras:
            frames.update(timeline.keyframe_positions())
            parent_id = timeline.parent
            while parent_id:
                parent = self.project.timelines.get(parent_id)
                if parent is None:
                    break
                frames.update(parent.keyframe_positions())
                parent_id = parent.parent
        if not frames:
            frames.add(scene.frame_start)

        for marker in list(scene.timeline_markers):
            if marker.name.startswith("MI Camera Cut: "):
                scene.timeline_markers.remove(marker)

        active = None
        initial_camera = None
        marker_camera = None
        for frame in sorted(frames):
            states = mi_data.evaluate(
                self.project, frame, self.part_lookup, ik=self.opt.ik,
                no_scale=getattr(self, "no_scale", ()),
            )
            visible = []
            for timeline, obj in cameras:
                state = states.get(timeline.id)
                if state is None:
                    continue
                is_visible = (not timeline.hide) and (state.inherit.get("VISIBLE", 1) or 0) > 0
                if is_visible:
                    visible.append((timeline, obj))

            # Keep the current shot during overlaps. When it becomes hidden,
            # hand off to the first visible camera in Mine-imator project order.
            if active is None or not any(obj is active for _tl, obj in visible):
                active = visible[0][1] if visible else active

            if active is not None and active is not marker_camera:
                timeline = next(tl for tl, obj in cameras if obj is active)
                name = timeline.name or active.name
                marker = scene.timeline_markers.new(
                    "MI Camera Cut: %s" % name, frame=int(round(self._output_frame(frame)))
                )
                marker.camera = active
                marker_camera = active
                if initial_camera is None:
                    initial_camera = active

        if initial_camera is not None:
            scene.camera = initial_camera
        elif scene.camera is None:
            scene.camera = cameras[0][1]

    @staticmethod
    def _action_fcurves(owner):
        anim_data = getattr(owner, "animation_data", None)
        action = getattr(anim_data, "action", None)
        if action is None:
            return []
        curves = list(getattr(action, "fcurves", ()) or ())
        if curves:
            return curves
        slot = getattr(anim_data, "action_slot", None)
        if slot is not None:
            for layer in getattr(action, "layers", ()):
                for strip in getattr(layer, "strips", ()):
                    channelbag_fn = getattr(strip, "channelbag", None)
                    if channelbag_fn is None:
                        continue
                    try:
                        channelbag = channelbag_fn(slot)
                    except (TypeError, RuntimeError):
                        channelbag = None
                    if channelbag is not None:
                        curves.extend(list(getattr(channelbag, "fcurves", ())))
        return curves

    def _set_native_interpolation(self, owner, timeline):
        """Apply each authored Mine-imator transition to the matching Blender segment."""
        for curve in Importer._action_fcurves(owner):
            # Blender may defer F-curve point ordering until update(). Bezier
            # handle pairing and transition assignment must use chronological order.
            curve.update()
            points = sorted(curve.keyframe_points, key=lambda point: float(point.co.x))
            if curve.data_path in {"hide_viewport", "hide_render", "dof.use_dof", '["mi_dof_fringe"]'}:
                for point in points:
                    point.interpolation = "CONSTANT"
                curve.update()
                continue
            if curve.data_path not in {
                "location", "rotation_quaternion", "scale", "lens", "dof.focus_distance",
                '["mi_dof_range"]', '["mi_dof_fade_size"]', '["mi_dof_blur_size"]',
                '["mi_dof_blur_ratio"]', '["mi_dof_bias"]', '["mi_dof_threshold"]',
                '["mi_dof_gain"]',
            }:
                continue

            for index, point in enumerate(points):
                point_frame = float(point.co.x)
                source_frame = self._source_frame(point_frame)
                source_key = mi_animation.keyframe_at(timeline, source_frame, tolerance=1e-5)
                if source_key is None:
                    continue
                values = source_key.values
                interpolation, easing = mi_animation.blender_interpolation(
                    values.get("TRANSITION", "linear")
                )
                point.interpolation = interpolation
                try:
                    point.easing = easing
                except (AttributeError, TypeError, ValueError):
                    pass

                if interpolation != "BEZIER" or index + 1 >= len(points):
                    continue
                next_point = points[index + 1]
                next_frame = float(next_point.co.x)
                if next_frame <= point_frame:
                    continue
                duration = next_frame - point_frame
                delta = float(next_point.co.y - point.co.y)
                in_x = float(values.get("EASE_IN_X", 1.0) if values.get("EASE_IN_X") is not None else 1.0)
                in_y = float(values.get("EASE_IN_Y", 0.0) if values.get("EASE_IN_Y") is not None else 0.0)
                out_x = float(values.get("EASE_OUT_X", 0.0) if values.get("EASE_OUT_X") is not None else 0.0)
                out_y = float(values.get("EASE_OUT_Y", 1.0) if values.get("EASE_OUT_Y") is not None else 1.0)
                point.handle_right_type = "FREE"
                next_point.handle_left_type = "FREE"
                point.handle_right = (point_frame + in_x * duration, point.co.y + in_y * delta)
                next_point.handle_left = (point_frame + out_x * duration, point.co.y + out_y * delta)
            curve.update()

    def import_native_animation(self, scene):
        """Create sparse, editable Blender Actions from authored source keyframes."""
        proj = self.project
        start, end = proj.frame_range()
        if end <= start:
            self.animation_mode = "none"
            self.log("The project has no animation (only one keyframe).")
            return

        animated = []
        for tid, obj in self.objects.items():
            timeline = proj.timelines.get(tid)
            if timeline is None:
                continue
            own_frames = set(timeline.keyframe_positions())
            inherited_frames = set()
            parent_id = timeline.parent
            while parent_id:
                parent = proj.timelines.get(parent_id)
                if parent is None:
                    break
                inherited_frames.update(parent.keyframe_positions())
                parent_id = parent.parent
            if len(own_frames) > 1 or inherited_frames:
                animated.append((timeline, obj, own_frames, inherited_frames))

        if not animated:
            self.animation_mode = "none"
            self.log("No animated object timelines were found.")
            return

        scene.frame_start = int(round(self._output_frame(start)))
        scene.frame_end = int(round(self._output_frame(end)))
        all_frames = set()
        for timeline, _obj, own_frames, inherited_frames in animated:
            all_frames.update(own_frames)
            all_frames.update(inherited_frames)
        frame_states = {
            frame: mi_data.evaluate(
                proj, frame, self.part_lookup, ik=self.opt.ik,
                no_scale=getattr(self, "no_scale", ()),
            )
            for frame in sorted(all_frames)
        }

        worlds_by_frame = {}
        inserted = 0
        for timeline, obj, own_frames, inherited_frames in animated:
            obj.rotation_mode = "QUATERNION"
            previous_rotation = None
            for frame in sorted(own_frames):
                states = frame_states[frame]
                worlds = worlds_by_frame.get(frame)
                if worlds is None:
                    worlds = {
                        tid: decompose(self.conv.matrix(states[tid].matrix_render))[0]
                        for tid in self.objects
                        if tid in states and tid not in self.rig_meshes
                    }
                    worlds_by_frame[frame] = worlds
                world = worlds.get(timeline.id)
                if world is None:
                    continue
                link = self.links.get(timeline.id)
                if link is not None:
                    parent_world = self.parent_frame(link, worlds, {})
                    basis = self.base_pf[timeline.id] @ parent_world.inverted_safe() @ world
                else:
                    basis = self.basis_for(timeline, world)

                location, rotation, scale = basis.decompose()
                if previous_rotation is not None:
                    rotation.make_compatible(previous_rotation)
                previous_rotation = rotation.copy()
                obj.location = location
                obj.rotation_quaternion = rotation
                obj.scale = scale
                out_frame = self._output_frame(frame)
                obj.keyframe_insert("location", frame=out_frame)
                obj.keyframe_insert("rotation_quaternion", frame=out_frame)
                obj.keyframe_insert("scale", frame=out_frame)

            # A child inherits visibility from its ancestors. Key those discrete
            # channels at ancestor key positions without adding transform samples.
            visibility_frames = own_frames | inherited_frames
            for frame in sorted(visibility_frames):
                state = frame_states[frame][timeline.id]
                visible = (not timeline.hide) and (state.inherit.get("VISIBLE", 1) or 0) > 0
                obj.hide_viewport = (not visible) or timeline.lq_hiding
                obj.hide_render = (not visible) or timeline.hq_hiding
                out_frame = self._output_frame(frame)
                obj.keyframe_insert("hide_viewport", frame=out_frame)
                obj.keyframe_insert("hide_render", frame=out_frame)
                inserted += 1

            self._set_native_interpolation(obj, timeline)
            if timeline.type == "camera" and getattr(obj, "type", None) == "CAMERA":
                camera_data = obj.data
                camera_data["mi_source_timeline_id"] = str(timeline.id)
                camera_data["mi_source_timeline_name"] = str(timeline.name or "Camera")
                for frame in sorted(own_frames):
                    self._store_camera_source_values(
                        camera_data, frame_states[frame][timeline.id].values,
                        frame=self._output_frame(frame), force=True
                    )
                for frame in sorted(own_frames):
                    values = frame_states[frame][timeline.id].values
                    camera_data.lens = self._camera_lens_from_fov(
                        camera_data, values.get("CAM_FOV", 45.0)
                    )
                    camera_data.keyframe_insert(data_path="lens", frame=self._output_frame(frame))
                for frame in sorted(own_frames):
                    self._apply_camera_dof(
                        camera_data, frame_states[frame][timeline.id].values, frame=self._output_frame(frame)
                    )
                self._set_native_interpolation(camera_data, timeline)

        self._set_camera_cut_markers(scene)
        output_frame = self._output_frame(self.opt.frame if start <= self.opt.frame <= end else start)
        whole_frame = math.floor(output_frame)
        scene.frame_set(whole_frame, subframe=output_frame - whole_frame)
        self.animation_mode = "native"
        self.animation_baked = False
        self.log(
            "Native animation imported: %d authored transform keys across %d object timelines"
            % (sum(len(frames) for _tl, _obj, frames, _inherited in animated), len(animated))
        )

    def _evaluated_engine_matrix(self, tid, state):
        """Convert one evaluator matrix, falling back safely for malformed timeline data."""
        raw = getattr(state, "matrix_render", None)
        try:
            values = tuple(float(value) for value in raw)
            if len(values) == 16 and all(math.isfinite(value) for value in values):
                # Keep the evaluator's native 16-value, column-major representation.
                # Callers pass this result to Converter.matrix(), which performs the
                # one and only conversion into Blender coordinates.
                return values
        except (TypeError, ValueError, OverflowError):
            pass

        if not hasattr(self, "_invalid_matrix_timelines"):
            self._invalid_matrix_timelines = set()
        if tid not in self._invalid_matrix_timelines:
            self._invalid_matrix_timelines.add(tid)
            timeline = self.project.timelines.get(tid)
            label = (timeline.name or timeline.type) if timeline else str(tid)
            self.log(
                "Warning: '%s' (timeline %s) returned an invalid Mine-imator transform matrix; "
                "kept its imported base pose while continuing to bake the rest of the animation"
                % (label, tid)
            )
        obj = self.objects.get(tid)
        if obj is not None:
            # Reverse Converter.matrix() so callers can still apply source-space
            # camera shake before converting the result into Blender coordinates.
            engine_matrix = self.conv.Ci @ obj.matrix_world.copy() @ self.conv.C
            # gm_to_matrix() consumes a column-major 16-value sequence and ignores
            # the three perspective slots. Rebuild that exact layout for fallback.
            return (
                engine_matrix[0][0], engine_matrix[1][0], engine_matrix[2][0], 0.0,
                engine_matrix[0][1], engine_matrix[1][1], engine_matrix[2][1], 0.0,
                engine_matrix[0][2], engine_matrix[1][2], engine_matrix[2][2], 0.0,
                engine_matrix[0][3], engine_matrix[1][3], engine_matrix[2][3], 1.0,
            )
        return Matrix.Identity(4)

    def bake_animation(self, scene):
        proj = self.project
        start, end = proj.frame_range()
        if end <= start:
            self.log("The project has no animation (only one keyframe).")
            return
        scene.frame_start = int(round(self._output_frame(start)))
        scene.frame_end = int(round(self._output_frame(end)))
        # Winding must be sampled densely enough that Euler compatibility can
        # follow each revolution instead of collapsing equivalent orientations.
        step = 1 if (
            getattr(self, "rotation_winding_bake", False)
            or getattr(self, "camera_shake_bake", False)
        ) else self.opt.anim_step
        output_start = int(round(self._output_frame(start)))
        output_end = int(round(self._output_frame(end)))
        frames = set(float(frame) for frame in range(output_start, output_end + 1, max(1, step)))
        frames.add(float(output_end))
        # Preserve every authored source key exactly, including keys that land
        # between integer Blender frames when the FPS ratio is non-integral.
        for timeline in proj.order:
            frames.update(self._output_frame(key.position) for key in timeline.keyframes)
        frames = sorted(frames)
        last_transform = {}
        last_visibility = {}
        last_bone = {}
        last_camera_lens = {}
        last_camera_dof = {}
        movable = [tid for tid in self.objects if tid not in self.rig_meshes]

        # Cache authored source-key positions once. The evaluator bake may visit
        # thousands of samples; rebuilding keyframe lists and linearly scanning
        # them inside every timeline/sample iteration made this path needlessly
        # expensive on long projects.
        authored_key_frames = {
            tid: tuple(sorted(float(position) for position in timeline.keyframe_positions()))
            for tid, timeline in proj.timelines.items()
        }
        # Keep the exact source coordinates alongside their Blender-frame
        # counterparts. Inverting the FPS mapping can otherwise yield a value
        # infinitesimally before an authored key, sampling the previous pose.
        source_key_positions = sorted({
            float(position)
            for timeline in proj.order
            for position in timeline.keyframe_positions()
        })
        output_key_positions = [self._output_frame(position) for position in source_key_positions]

        def source_frame_at_output(output_frame):
            index = bisect_left(output_key_positions, float(output_frame))
            candidates = []
            if index < len(output_key_positions):
                candidates.append(index)
            if index > 0:
                candidates.append(index - 1)
            if candidates:
                nearest = min(candidates, key=lambda item: abs(output_key_positions[item] - output_frame))
                if abs(output_key_positions[nearest] - output_frame) <= 1e-5:
                    return source_key_positions[nearest]
            return self._source_frame(output_frame)

        def is_authored_key(tid, source_frame):
            positions = authored_key_frames.get(tid, ())
            index = bisect_left(positions, source_frame)
            return (
                (index < len(positions) and abs(positions[index] - source_frame) < 1e-5)
                or (index > 0 and abs(positions[index - 1] - source_frame) < 1e-5)
            )

        # Resolve each rig bone's source timeline once instead of scanning every
        # rig timeline for every bone at every sampled frame.
        bone_source_timelines = {}
        for root_id, rig in self.rigs.items():
            by_bone = {}
            for tid, spec in rig["bones"].items():
                source_timeline = proj.timelines.get(tid)
                if source_timeline is None:
                    continue
                by_bone[spec[0]] = source_timeline
                if spec[1]:
                    by_bone[spec[1]] = source_timeline
            bone_source_timelines[root_id] = by_bone

        for f in frames:
            source_frame = source_frame_at_output(f)
            states = mi_data.evaluate(proj, source_frame, self.part_lookup, ik=self.opt.ik, no_scale=getattr(self, 'no_scale', ()))
            # Blender object/bone TRS channels cannot encode time-varying shear.
            # The initial mesh residual is baked into geometry, so detect when
            # hierarchy evaluation produces a different residual later instead
            # of silently presenting the resulting drift as a successful bake.
            evaluated_worlds = {}
            for tid, state in states.items():
                if tid not in self.base_residual:
                    continue  # timeline was excluded from this import
                decomposed, residual = decompose(self.conv.matrix(self._evaluated_engine_matrix(tid, state)))
                evaluated_worlds[tid] = decomposed
                current_residual = residual if residual is not None else Matrix.Identity(4)
                base_residual = self.base_residual.get(tid, Matrix.Identity(4))
                if tid not in self.shear_warnings and max(
                    abs(current_residual[i][j] - base_residual[i][j])
                    for i in range(4) for j in range(4)
                ) > 1e-4:
                    self.shear_warnings.add(tid)
            worlds = {}
            for tid in movable:
                state = states[tid]
                timeline = proj.timelines[tid]
                if timeline.type == "camera" and bool(state.values.get("CAM_SHAKE", False)):
                    engine_matrix = self._camera_shake_matrix(
                        source_frame, proj.tempo, state.values
                    ) @ self._evaluated_engine_matrix(tid, state)
                    worlds[tid], _r = decompose(self.conv.matrix(engine_matrix))
                else:
                    # Shear validation already decomposed this same evaluated matrix.
                    worlds[tid] = evaluated_worlds.get(tid)
                    if worlds[tid] is None:
                        engine_matrix = self._evaluated_engine_matrix(tid, state)
                        worlds[tid], _r = decompose(self.conv.matrix(engine_matrix))
            poses = {}
            for root_id, rig in self.rigs.items():
                rp = self.rig_poses(root_id, states, worlds[root_id])
                rig['frame_pose'] = rp
                for n, m in rp.items():
                    poses[(root_id, n)] = m
            for tid in movable:
                obj = self.objects[tid]
                tl = proj.timelines[tid]
                Wd = self.basis_for(tl, worlds[tid])
                link = self.links.get(tid)
                if link is not None:
                    basis = self.base_pf[tid] @ self.parent_frame(link, worlds, poses).inverted_safe() @ Wd
                else:
                    basis = Wd
                loc, rot, sca = basis.decompose()
                prev = last_transform.get(tid)
                if obj.rotation_mode != 'XYZ':
                    obj.rotation_mode = 'XYZ'
                euler = rot.to_euler('XYZ', prev[1] if prev is not None else None)
                obj.location = loc
                obj.rotation_euler = euler
                obj.scale = sca
                if tl.type == "camera" and getattr(obj, "type", None) == "CAMERA":
                    camera_data = obj.data
                    camera_data["mi_source_timeline_id"] = str(tl.id)
                    camera_data["mi_source_timeline_name"] = str(tl.name or "Camera")
                    camera_authored_key = is_authored_key(tid, source_frame)
                    self._store_camera_source_values(
                        camera_data, states[tid].values, frame=f,
                        force=camera_authored_key or f == frames[-1]
                    )
                    lens = self._camera_lens_from_fov(
                        camera_data, states[tid].values.get("CAM_FOV", 45.0)
                    )
                    previous_lens = last_camera_lens.get(tid)
                    if previous_lens is None or abs(lens - previous_lens) > 1e-6 or f == frames[-1]:
                        camera_data.lens = lens
                        camera_data.keyframe_insert(data_path="lens", frame=f)
                        last_camera_lens[tid] = lens
                    dof_values = states[tid].values
                    dof_signature = (
                        bool(dof_values.get("CAM_DOF", False)),
                        float(dof_values.get("CAM_DOF_DEPTH", 0.0) or 0.0),
                        float(dof_values.get("CAM_DOF_RANGE", 200.0) or 0.0),
                        float(dof_values.get("CAM_DOF_FADE_SIZE", 100.0) or 0.0),
                        float(dof_values.get("CAM_DOF_BLUR_SIZE", 0.01) or 0.0),
                        float(dof_values.get("CAM_DOF_BLUR_RATIO", 0.0) or 0.0),
                        float(dof_values.get("CAM_DOF_BIAS", 0.0) or 0.0),
                        float(dof_values.get("CAM_DOF_THRESHOLD", 0.0) or 0.0),
                        float(dof_values.get("CAM_DOF_GAIN", 0.0) or 0.0),
                        bool(dof_values.get("CAM_DOF_FRINGE", False)),
                    )
                    if last_camera_dof.get(tid) != dof_signature or f == frames[-1]:
                        self._apply_camera_dof(camera_data, dof_values, frame=f)
                        last_camera_dof[tid] = dof_signature
                vis = (not tl.hide) and (states[tid].inherit.get('VISIBLE', 1) or 0) > 0
                hide_viewport = (not vis) or tl.lq_hiding
                hide_render = (not vis) or tl.hq_hiding

                # Compare against the last *inserted* key, not the previous
                # evaluated frame. Comparing adjacent samples can suppress every
                # key in a slow/eased motion when each per-frame delta is tiny.
                authored_key = is_authored_key(tid, source_frame)
                changed = prev is None or authored_key or (loc - prev[0]).length > 1e-6 or \
                    sum((euler[i] - prev[1][i]) ** 2 for i in range(3)) > 1e-10 or \
                    (sca - prev[2]).length > 1e-6 or f == frames[-1]
                if changed:
                    obj.keyframe_insert('location', frame=f)
                    obj.keyframe_insert('rotation_euler', frame=f)
                    obj.keyframe_insert('scale', frame=f)
                    last_transform[tid] = (loc.copy(), euler.copy(), sca.copy())

                prev_vis = last_visibility.get(tid)
                if prev_vis is None or prev_vis != (hide_viewport, hide_render):
                    obj.hide_viewport = hide_viewport
                    obj.hide_render = hide_render
                    obj.keyframe_insert('hide_viewport', frame=f)
                    obj.keyframe_insert('hide_render', frame=f)
                    last_visibility[tid] = (hide_viewport, hide_render)
            # Huesos
            for root_id, rig in self.rigs.items():
                arm = rig['obj']
                for n, basis in self.rig_bases(rig, rig['frame_pose']).items():
                    pb = arm.pose.bones[n]
                    loc, rot, sca = basis.decompose()
                    prev = last_bone.get((root_id, n))
                    pb.rotation_mode = 'XYZ'
                    euler = rot.to_euler('XYZ', prev[1] if prev is not None else None)
                    source_timeline = bone_source_timelines.get(root_id, {}).get(n)
                    authored_key = source_timeline is not None and is_authored_key(source_timeline.id, source_frame)
                    changed = prev is None or authored_key or (loc - prev[0]).length > 1e-6 or \
                        sum((euler[i] - prev[1][i]) ** 2 for i in range(3)) > 1e-10 or \
                        (sca - prev[2]).length > 1e-6 or f == frames[-1]
                    if changed:
                        pb.location = loc
                        pb.rotation_euler = euler
                        pb.scale = sca
                        pb.keyframe_insert('location', frame=f)
                        pb.keyframe_insert('rotation_euler', frame=f)
                        pb.keyframe_insert('scale', frame=f)
                        last_bone[(root_id, n)] = (loc.copy(), euler.copy(), sca.copy())
            # Partes de modelo: solo visibilidad
            for tid in self.rig_meshes:
                obj = self.objects[tid]
                tl = proj.timelines[tid]
                vis = (not tl.hide) and (states[tid].inherit.get('VISIBLE', 1) or 0) > 0
                hide_viewport = (not vis) or tl.lq_hiding
                hide_render = (not vis) or tl.hq_hiding
                prev = last_visibility.get(tid)
                if prev is None or prev != (hide_viewport, hide_render):
                    obj.hide_viewport = hide_viewport
                    obj.hide_render = hide_render
                    obj.keyframe_insert('hide_viewport', frame=f)
                    obj.keyframe_insert('hide_render', frame=f)
                    last_visibility[tid] = (hide_viewport, hide_render)
        # Reduce dense evaluator samples with a bounded error while keeping
        # every authored key (including inherited parent keys) pinned in place.
        # This leaves smooth curves editable without retaining one key per frame.
        optimized = 0
        for tid, obj in self.objects.items():
            optimized += self._optimize_baked_curves(
                obj, proj.timelines.get(tid), tolerance=self.opt.curve_opt_tolerance
            )
        for root_id, rig in self.rigs.items():
            bone_timelines = {}
            for tid, spec in rig["bones"].items():
                source_timeline = proj.timelines.get(tid)
                if source_timeline is not None:
                    bone_timelines[spec[0]] = source_timeline
                    if spec[1]:
                        bone_timelines[spec[1]] = source_timeline
            optimized += self._optimize_baked_curves(
                rig["obj"], bone_timelines=bone_timelines,
                tolerance=self.opt.curve_opt_tolerance,
            )

        # The project evaluator already applied Mine-imator easing at every
        # sampled frame. Preserve instant holds and the evaluated path.
        for tid, obj in self.objects.items():
            self._set_baked_interpolation(obj, proj.timelines.get(tid))
        for tid, obj in self.objects.items():
            if getattr(obj, "type", None) == "CAMERA":
                self._set_baked_interpolation(obj.data)
        for rig in self.rigs.values():
            bone_timelines = {}
            for tid, spec in rig["bones"].items():
                timeline = proj.timelines.get(tid)
                if timeline is not None:
                    bone_timelines[spec[0]] = timeline
                    if spec[1]:
                        bone_timelines[spec[1]] = timeline
            self._set_baked_interpolation(rig["obj"], bone_timelines=bone_timelines)
        self._set_camera_cut_markers(scene)
        output_frame = self._output_frame(self.opt.frame if start <= self.opt.frame <= end else start)
        whole_frame = math.floor(output_frame)
        scene.frame_set(whole_frame, subframe=output_frame - whole_frame)
        self.animation_baked = True
        self.animation_mode = 'baked'
        self.log(
            "Animation bake completed: %d sample times, %d object timelines, %d bone channels, "
            "%d visibility timelines; removed %d redundant transform keys; "
            "source frames %d-%d mapped to Blender frames %d-%d at %d FPS"
            % (
                len(frames), len(last_transform), len(last_bone), len(last_visibility), optimized,
                start, end, scene.frame_start, scene.frame_end, self.output_fps,
            )
        )
        if self.shear_warnings:
            names = []
            for tid in sorted(self.shear_warnings):
                timeline = proj.timelines.get(tid)
                names.append((timeline.name or timeline.type) if timeline else str(tid))
            preview = ", ".join(names[:12])
            if len(names) > 12:
                preview += ", and %d more" % (len(names) - 12)
            self.log(
                "Animated hierarchy shear detected on %d timelines (%s). "
                "The evaluator bake preserves the evaluated world-space motion, "
                "but Blender's editable TRS channels cannot encode the residual shear."
                % (len(names), preview)
            )


def as_bool_num(v):
    if v is None:
        return False
    if isinstance(v, str):
        return v.lower() in ('true', '1')
    return bool(v)


def import_project(context, filepath, options):
    imp = Importer(filepath, options)
    imp.run(context)
    return imp
