"""Headless Python unit tests for MI Tools Blender sync, editor sync, and bend parity."""

import json
import math
import pathlib
import sys
import types
import unittest
from importlib import import_module


def _install_fake_blender():
    """Create a minimal in-memory bpy + mathutils mock for headless unit tests."""

    class _FakeMatrix:
        def __init__(self, rows=None):
            if rows is None:
                self.rows = [
                    [1.0, 0.0, 0.0, 0.0],
                    [0.0, 1.0, 0.0, 0.0],
                    [0.0, 0.0, 1.0, 0.0],
                    [0.0, 0.0, 0.0, 1.0],
                ]
            else:
                self.rows = [list(r) for r in rows]

        @classmethod
        def Identity(cls, size=4):
            return cls()

        @classmethod
        def Diagonal(cls, diag):
            m = [[0.0] * 4 for _ in range(4)]
            for i, v in enumerate(diag):
                m[i][i] = float(v)
            return cls(m)

        def __matmul__(self, other):
            out = [[0.0] * 4 for _ in range(4)]
            for i in range(4):
                for j in range(4):
                    out[i][j] = sum(self.rows[i][k] * other.rows[k][j] for k in range(4))
            return _FakeMatrix(out)

        def __getitem__(self, idx):
            return self.rows[idx]

        def copy(self):
            return _FakeMatrix(self.rows)

    class _FakeVector:
        def __init__(self, v):
            self.v = tuple(v)

    class _FakeCollectionList(list):
        def get(self, name):
            for item in self:
                if getattr(item, "name", None) == name:
                    return item
            return None

        def new(self, name, *args):
            raise NotImplementedError

        def link(self, obj):
            if obj not in self:
                self.append(obj)

        def remove(self, obj, do_unlink=False):
            if obj in self:
                list.remove(self, obj)

    class _FakeModifier:
        def __init__(self, name, mtype):
            self.name = name
            self.type = mtype
            self.object = None

    class _FakeModifiers(list):
        def new(self, name, mtype):
            mod = _FakeModifier(name, mtype)
            self.append(mod)
            return mod

        def remove(self, mod):
            if mod in self:
                list.remove(self, mod)

    class _FakeVertexGroup:
        def __init__(self, name):
            self.name = name
            self.weights = {}

        def add(self, indices, weight, mode="REPLACE"):
            for idx in indices:
                self.weights[idx] = weight

    class _FakeVertexGroups(_FakeCollectionList):
        def new(self, name):
            vg = _FakeVertexGroup(name)
            self.append(vg)
            return vg

    class _FakeEditBone(dict):
        def __init__(self, name):
            super().__init__()
            self.name = name
            self.head = (0.0, 0.0, 0.0)
            self.tail = (0.0, 1.0, 0.0)
            self.parent = None
            self.use_connect = False

    class _FakeEditBones(_FakeCollectionList):
        def new(self, name):
            eb = _FakeEditBone(name)
            self.append(eb)
            return eb

    class _FakeArmature:
        def __init__(self, name):
            self.name = name
            self.users = 0
            self.display_type = "STICK"
            self.edit_bones = _FakeEditBones()

    class _FakeArmatures(_FakeCollectionList):
        def new(self, name):
            arm = _FakeArmature(name)
            self.append(arm)
            return arm

    class _FakeConstraint:
        def __init__(self, ctype):
            self.type = ctype
            self.name = ""
            self.target = None
            self.track_axis = "TRACK_NEGATIVE_Y"
            self.up_axis = "UP_Z"
            self.subtarget = ""

    class _FakeConstraints(list):
        def new(self, ctype):
            c = _FakeConstraint(ctype)
            self.append(c)
            return c

        def remove(self, c):
            if c in self:
                list.remove(self, c)

    class _FakePoseBone:
        def __init__(self, name):
            self.name = name
            self.rotation_mode = "QUATERNION"
            self.rotation_euler = (0.0, 0.0, 0.0)
            self.constraints = _FakeConstraints()

    class _FakePose:
        def __init__(self, arm_data):
            self._arm_data = arm_data
            self._bones = {}

        @property
        def bones(self):
            for eb in self._arm_data.edit_bones:
                if eb.name not in self._bones:
                    self._bones[eb.name] = _FakePoseBone(eb.name)
            return self._bones

    class _FakeObject(dict):
        def __init__(self, name, data=None):
            super().__init__()
            self.name = name
            self.data = data
            if isinstance(data, _FakeArmature):
                self.type = "ARMATURE"
            elif isinstance(data, _FakeMesh):
                self.type = "MESH"
            else:
                self.type = "EMPTY"
            self.parent = None
            self.matrix_parent_inverse = _FakeMatrix.Identity(4)
            self.matrix_basis = _FakeMatrix.Identity(4)
            self.hide_viewport = False
            self.hide_render = False
            self.show_in_front = False
            self.empty_display_type = "PLAIN_AXES"
            self.empty_display_size = 1.0
            self.selected = False
            self.modifiers = _FakeModifiers()
            self.vertex_groups = _FakeVertexGroups()
            self.constraints = _FakeConstraints()
            self.mode = "OBJECT"
            self.pose = _FakePose(data) if isinstance(data, _FakeArmature) else None
            if data is not None and hasattr(data, "users"):
                data.users += 1

        def select_set(self, val):
            self.selected = bool(val)

        @property
        def matrix_world(self):
            if self.parent is None:
                return self.matrix_basis
            return self.parent.matrix_world @ self.matrix_basis

    class _FakeUVLoopData(list):
        def foreach_set(self, attr, seq):
            self[:] = list(seq)

    class _FakeUVLayer:
        def __init__(self, name):
            self.name = name
            self.data = _FakeUVLoopData()

    class _FakeUVLayers(list):
        def get(self, name):
            for item in self:
                if item.name == name:
                    return item
            return None

        def new(self, name="UVMap"):
            layer = _FakeUVLayer(name)
            self.append(layer)
            return layer

    class _FakePolygons(list):
        def foreach_set(self, attr, seq):
            pass

    class _FakeMesh:
        def __init__(self, name):
            self.name = name
            self.users = 0
            self.verts = []
            self.faces = []
            self.uv_layers = _FakeUVLayers()
            self.materials = _FakeCollectionList()
            self.polygons = _FakePolygons()

        @property
        def vertices(self):
            return self.verts

        def clear_geometry(self):
            self.verts = []
            self.faces = []

        def from_pydata(self, verts, edges, faces):
            self.verts = list(verts)
            self.faces = list(faces)

        def update(self):
            pass

    class _FakeNodeInput:
        def __init__(self, name):
            self.name = name
            self.default_value = None

    class _FakeNodeOutput:
        def __init__(self, name):
            self.name = name

    class _FakeNode:
        def __init__(self, ntype):
            self.type = ntype
            self.location = (0, 0)
            self.data_type = "RGBA"
            self.blend_type = "MIX"
            self.operation = "MULTIPLY"
            self.image = None
            self.interpolation = "Linear"
            self.extension = "REPEAT"
            self.inputs = {
                "Base Color": _FakeNodeInput("Base Color"),
                "Alpha": _FakeNodeInput("Alpha"),
                "Roughness": _FakeNodeInput("Roughness"),
                "Metallic": _FakeNodeInput("Metallic"),
                "Subsurface Weight": _FakeNodeInput("Subsurface Weight"),
                "Subsurface Color": _FakeNodeInput("Subsurface Color"),
                "Emission Color": _FakeNodeInput("Emission Color"),
                "Emission Strength": _FakeNodeInput("Emission Strength"),
                "Factor": _FakeNodeInput("Factor"),
                "Factor_Float": _FakeNodeInput("Factor_Float"),
                "A": _FakeNodeInput("A"),
                "A_Color": _FakeNodeInput("A_Color"),
                "B": _FakeNodeInput("B"),
                "B_Color": _FakeNodeInput("B_Color"),
                0: _FakeNodeInput("0"),
                1: _FakeNodeInput("1"),
            }
            self.outputs = {
                "Color": _FakeNodeOutput("Color"),
                "Alpha": _FakeNodeOutput("Alpha"),
                "Result": _FakeNodeOutput("Result"),
                "Result_Color": _FakeNodeOutput("Result_Color"),
                "Value": _FakeNodeOutput("Value"),
                0: _FakeNodeOutput("0"),
            }

    class _FakeNodeTree:
        def __init__(self):
            self.nodes = _FakeNodeList()
            self.links = _FakeLinkList()

    class _FakeNodeList(list):
        def new(self, ntype):
            node_type = {
                "ShaderNodeBsdfPrincipled": "BSDF_PRINCIPLED",
                "ShaderNodeOutputMaterial": "OUTPUT_MATERIAL",
            }.get(ntype, ntype)
            node = _FakeNode(node_type)
            self.append(node)
            return node

    class _FakeLinkList(list):
        def new(self, src, dst):
            self.append((src, dst))

    class _FakeMaterial:
        def __init__(self, name):
            self.name = name
            self.use_nodes = True
            self.surface_render_method = "DITHERED"
            self.blend_method = "HASHED"
            self.show_transparent_back = True
            self.use_backface_culling = False
            self.diffuse_color = (1, 1, 1, 1)
            self.node_tree = _FakeNodeTree()

    class _FakeCollection:
        def __init__(self, name):
            self.name = name
            self.objects = _FakeCollectionList()
            self.children = _FakeCollectionList()

    class _FakeObjects(_FakeCollectionList):
        def new(self, name, data):
            obj = _FakeObject(name, data)
            self.append(obj)
            return obj

        def remove(self, obj, do_unlink=False):
            if getattr(obj, "data", None) is not None and hasattr(obj.data, "users"):
                obj.data.users = max(0, obj.data.users - 1)
            super().remove(obj, do_unlink=do_unlink)

    class _FakeMeshes(_FakeCollectionList):
        def new(self, name):
            mesh = _FakeMesh(name)
            self.append(mesh)
            return mesh

    class _FakeMaterials(_FakeCollectionList):
        def new(self, name):
            mat = _FakeMaterial(name)
            self.append(mat)
            return mat

    class _FakeCollections(_FakeCollectionList):
        def new(self, name):
            coll = _FakeCollection(name)
            self.append(coll)
            return coll

    class _FakeImages(_FakeCollectionList):
        def load(self, filepath, check_existing=True):
            return None

    fake_bpy = types.ModuleType("bpy")
    fake_bpy.data = types.SimpleNamespace(
        objects=_FakeObjects(),
        meshes=_FakeMeshes(),
        materials=_FakeMaterials(),
        collections=_FakeCollections(),
        images=_FakeImages(),
        armatures=_FakeArmatures(),
    )
    fake_bpy.types = types.SimpleNamespace(
        Mesh=_FakeMesh,
        Object=_FakeObject,
        Material=_FakeMaterial,
        Collection=_FakeCollection,
        Operator=type("Operator", (), {}),
        Panel=type("Panel", (), {}),
        PropertyGroup=type("PropertyGroup", (), {}),
        Scene=type("Scene", (), {}),
    )
    fake_bpy.props = types.SimpleNamespace(
        BoolProperty=lambda **kw: None,
        EnumProperty=lambda **kw: None,
        FloatProperty=lambda **kw: None,
        FloatVectorProperty=lambda **kw: None,
        IntProperty=lambda **kw: None,
        PointerProperty=lambda **kw: None,
        StringProperty=lambda **kw: None,
    )
    fake_bpy.path = types.SimpleNamespace(abspath=lambda p: p)
    fake_bpy.utils = types.SimpleNamespace(register_class=lambda c: None, unregister_class=lambda c: None)

    fake_bpy_extras = types.ModuleType("bpy_extras")
    fake_io_utils = types.ModuleType("bpy_extras.io_utils")
    fake_io_utils.ExportHelper = type("ExportHelper", (), {})
    fake_io_utils.ImportHelper = type("ImportHelper", (), {})
    fake_bpy_extras.io_utils = fake_io_utils

    fake_mathutils = types.ModuleType("mathutils")
    fake_mathutils.Matrix = _FakeMatrix
    fake_mathutils.Vector = _FakeVector
    fake_mathutils.Euler = lambda *a, **kw: None

    return fake_bpy, fake_bpy_extras, fake_io_utils, fake_mathutils


class BlenderSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_modules = {
            name: sys.modules.get(name)
            for name in ("bpy", "bpy.props", "bpy.types", "bpy_extras", "bpy_extras.io_utils", "mathutils")
        }
        fake_bpy, fake_bpy_extras, fake_io_utils, fake_mathutils = _install_fake_blender()
        sys.modules["bpy"] = fake_bpy
        sys.modules["bpy.props"] = fake_bpy.props
        sys.modules["bpy.types"] = fake_bpy.types
        sys.modules["bpy_extras"] = fake_bpy_extras
        sys.modules["bpy_extras.io_utils"] = fake_io_utils
        sys.modules["mathutils"] = fake_mathutils

        root = pathlib.Path(__file__).resolve().parents[1]
        pkg_name = "_mi_tools_sync_test_pkg"
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(root)]
        sys.modules[pkg_name] = pkg

        cls.bpy = fake_bpy
        cls.ModelDocument = import_module(pkg_name + ".mi_tools.features").ModelDocument
        cls.model_sync = import_module(pkg_name + ".mi_tools.blender.model_sync")
        cls.model_tools = import_module(pkg_name + ".mi_tools.blender.model_tools")
        cls.mi_geometry = import_module(pkg_name + ".mi_geometry")
        cls.mi_material = import_module(pkg_name + ".mi_tools.blender.materials")
        cls.blender_rigging = import_module(pkg_name + ".mi_tools.blender.rigging")
        cls.blender_facial_rigging = import_module(pkg_name + ".mi_tools.blender.facial_rigging")
        cls.mi_data = import_module(pkg_name + ".mi_data")
        cls.gm_math = import_module(pkg_name + ".gm_math")

    @classmethod
    def tearDownClass(cls):
        for name, orig in cls._saved_modules.items():
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig

    def setUp(self):
        self.bpy.data.objects.clear()
        self.bpy.data.meshes.clear()
        self.bpy.data.materials.clear()
        self.bpy.data.collections.clear()
        self.bpy.data.armatures.clear()
        scene_coll = self.bpy.data.collections.new("Scene Collection")
        self.update_calls = []
        self.context = types.SimpleNamespace(
            scene=types.SimpleNamespace(collection=scene_coll),
            view_layer=types.SimpleNamespace(
                objects=types.SimpleNamespace(active=None),
                update=lambda: self.update_calls.append("update"),
            ),
        )
        self.session = types.SimpleNamespace(model_uid="testuid1", filepath="", document_json="")
        self.sample = {
            "name": "Hero",
            "texture_size": [64, 32],
            "parts": [
                {
                    "name": "Root",
                    "parts": [
                        {
                            "name": "Arm",
                            "position": [4, 2, 0],
                            "rotation": [0, 90, 0],
                            "bend": {"part": "lower", "offset": 4, "axis": ["x"], "angle": [30]},
                            "shapes": [
                                {
                                    "type": "block",
                                    "from": [-2, -2, -6],
                                    "to": [2, 2, 6],
                                    "uv": [0, 16],
                                }
                            ],
                        }
                    ],
                    "shapes": [],
                }
            ],
        }

    def test_deferred_depsgraph_setting_controls_explicit_final_update(self):
        doc = self.ModelDocument.from_data(self.sample)
        self.context.scene.mi_performance = types.SimpleNamespace(
            material_cache=True,
            viewport_simplify_bends=False,
            deferred_depsgraph=True,
        )
        self.model_sync.sync_model_to_blender(self.context, doc, self.session)
        self.assertEqual(self.update_calls, [])

        self.context.scene.mi_performance.deferred_depsgraph = False
        self.model_sync.sync_model_to_blender(self.context, doc, self.session)
        self.assertEqual(self.update_calls, ["update"])

    def test_sync_builds_hierarchy_and_updates_in_place(self):
        doc = self.ModelDocument.from_data(self.sample)
        root_obj = self.model_sync.sync_model_to_blender(self.context, doc, self.session)
        self.assertEqual(root_obj.name, "Hero")
        # Root empty + Root part + Arm part + Arm shape 0 = 4 objects
        self.assertEqual(len(self.bpy.data.objects), 4)

        arm_obj = next(o for o in self.bpy.data.objects if o.get("mi_part_name") == "Arm" and o.get("mi_model_role") == "part")
        shape_obj = next(o for o in self.bpy.data.objects if o.get("mi_model_role") == "shape")
        self.assertEqual(arm_obj.parent.name, "Root")
        self.assertEqual(shape_obj.parent, arm_obj)
        self.assertGreater(len(shape_obj.data.verts), 0)
        self.assertGreater(len(shape_obj.data.faces), 0)
        self.assertIsNotNone(shape_obj.data.uv_layers.get("UVMap"))

        # Update transform & shape in place -> object identities must be preserved (no duplication)
        doc.set_transform("Arm", position=[8, 0, 0])
        doc.update_shape("Arm", 0, {"to": [4, 4, 8]})
        self.model_sync.sync_model_to_blender(self.context, doc, self.session)
        self.assertEqual(len(self.bpy.data.objects), 4)
        arm_after = next(o for o in self.bpy.data.objects if o.get("mi_part_name") == "Arm" and o.get("mi_model_role") == "part")
        self.assertIs(arm_after, arm_obj)

        # Delete part -> removes Arm and its shape
        doc.delete_part("Arm", recursive=True)
        self.model_sync.sync_model_to_blender(self.context, doc, self.session)
        self.assertEqual(len(self.bpy.data.objects), 2)

        # Clear model -> removes remaining objects
        removed = self.model_sync.clear_model_from_blender(self.session.model_uid)
        self.assertEqual(removed, 2)
        self.assertEqual(len(self.bpy.data.objects), 0)

    def test_missing_texture_keeps_3d_plane_geometry(self):
        data = {
            "name": "NoTexture3D",
            "texture_size": [64, 32],
            "parts": [{
                "name": "Root",
                "shapes": [{
                    "type": "plane",
                    "3d": True,
                    "from": [0, 0, 0],
                    "to": [8, 8, 0],
                    "uv": [0, 0],
                }],
            }],
        }
        doc = self.ModelDocument.from_data(data)
        part = doc.model.parts[0]
        shape = part.shapes[0]
        self.assertTrue(shape.is3d, "fixture must parse as a Mine-imator 3D plane")
        self.assertEqual(shape.type, "plane")
        self.assertEqual(shape.from_noscale, (0.0, 0.0, 0.0))
        self.assertEqual(shape.to_noscale, (8.0, 1.0, 8.0))
        self.assertEqual(shape.texture_size, (64.0, 32.0))
        opaque_alpha = (64, 32, lambda _x, _y: 1.0)
        direct_polys = self.mi_geometry.gen_plane_3d(shape, opaque_alpha)
        self.assertGreater(len(direct_polys), 2, "geometry generator fixture: %r" % (shape.__dict__,))
        polys, texture_path = self.model_sync._build_shape_polys(shape, part, None)
        self.assertIsNone(texture_path)
        self.assertGreater(len(polys), 2)
        ys = [vertex[1] for poly in polys for vertex in poly.verts]
        self.assertGreater(max(ys) - min(ys), 0.0)

    def test_image_alpha_sampler_returns_dimensions_for_3d_geometry(self):
        if self.model_sync.np is None:
            self.skipTest("NumPy is unavailable")
        pixels = [1.0, 1.0, 1.0, 0.25] * 4
        image = types.SimpleNamespace(size=(2, 2), pixels=pixels)
        alpha_data = self.model_sync._image_alpha_sampler(image)
        self.assertEqual(alpha_data[:2], (2, 2))
        self.assertTrue(callable(alpha_data[2]))
        self.assertAlmostEqual(alpha_data[2](0, 0), 0.25)

    def test_model_material_applies_mix_add_and_principled_properties(self):
        key = self.mi_geometry.MatKey(
            None,
            color=(0.8, 0.7, 0.6),
            alpha=0.65,
            emissive=0.4,
            mix=(0.1, 0.2, 0.3),
            mix_pct=0.35,
            add=(0.05, 0.0, 0.0),
            roughness=0.3,
            metallic=0.6,
            subsurface=0.2,
            subsurface_color=(0.9, 0.8, 0.7),
        )
        mat = self.model_sync._get_or_create_material(key, None, use_cache=False)
        nodes = list(mat.node_tree.nodes)
        mix_nodes = [node for node in nodes if node.type == "ShaderNodeMix"]
        self.assertGreaterEqual(len(mix_nodes), 2)
        bsdf = next(node for node in nodes if node.type == "BSDF_PRINCIPLED")
        self.assertAlmostEqual(bsdf.inputs["Roughness"].default_value, 0.3)
        self.assertAlmostEqual(bsdf.inputs["Metallic"].default_value, 0.6)
        self.assertAlmostEqual(bsdf.inputs["Subsurface Weight"].default_value, 0.2)
        self.assertAlmostEqual(bsdf.inputs["Alpha"].default_value, 0.65)
        self.assertAlmostEqual(bsdf.inputs["Emission Strength"].default_value, 0.4)
        self.assertAlmostEqual(mix_nodes[-1].inputs["Factor_Float"].default_value, 0.35)

    def test_editor_sync_converts_degrees_to_radians_and_normalizes_bend(self):
        doc = self.ModelDocument.from_data(self.sample)
        session = types.SimpleNamespace(
            model_uid="testuid2",
            filepath="",
            document_json=doc.to_json(),
            active_part="Arm",
            active_shape=0,
            status="",
        )
        self.model_tools._sync_editor(session)
        self.assertAlmostEqual(session.part_rotation[1], math.radians(90.0), places=5)
        self.assertEqual(session.bend_part, "lower")
        self.assertEqual(session.bend_axis, "X")
        self.assertEqual(self.model_tools._normalize_bend_axis(["z", "x"]), "XZ")
        self.model_tools._normalize_bend_part("top")
        self.assertEqual(self.model_tools._normalize_bend_part("top"), "upper")
        self.assertEqual(self.model_tools._normalize_bend_part("bottom"), "lower")

    def test_geometry_handles_upper_lower_and_top_bottom_aliases(self):
        for bend_part in ("upper", "lower", "top", "bottom"):
            data = {
                "name": "AliasTest",
                "parts": [
                    {
                        "name": "Limb",
                        "bend": {"part": bend_part, "offset": 4, "axis": ["x"], "angle": [30]},
                        "shapes": [{"type": "block", "from": [-2, 0, -2], "to": [2, 12, 2], "uv": [0, 0]}],
                    }
                ],
            }
            mf = self.mi_geometry.ModelFile.load_data(data)
            self.assertIsNotNone(mf.parts[0].bend)
            polys = self.mi_geometry.gen_block(mf.parts[0].shapes[0])
            axis, cuts, fn = mf.parts[0].shapes[0].transform((30.0, 0.0, 0.0), "realistic")
            bent = self.mi_geometry.apply_transform(polys, axis, cuts, fn)
            self.assertGreater(len(bent), 6)

    def test_material_socket_lookup_prefers_color_identifiers_and_warns_on_missing_texture(self):
        float_a = types.SimpleNamespace(identifier="A_Float", name="A")
        color_a = types.SimpleNamespace(identifier="A_Color", name="A")
        found = self.mi_material.find_socket([float_a, color_a], "A_Color", "A")
        self.assertIs(found, color_a)

        sample_with_missing_tex = dict(self.sample, texture="missing_skin.png")
        doc = self.ModelDocument.from_data(sample_with_missing_tex)
        session = types.SimpleNamespace(model_uid="texwarn1", filepath="", document_json="", status="")
        self.model_sync.sync_model_to_blender(self.context, doc, session)
        self.assertIn("missing_skin.png", session.status)

    def test_auto_rig_is_repeatable_binds_shapes_and_removes_cleanly(self):
        doc = self.ModelDocument.from_data(self.sample)
        self.model_sync.sync_model_to_blender(self.context, doc, self.session)
        rig_settings = types.SimpleNamespace(
            rig_type="MODELBENCH",
            preserve_pivots=True,
            preserve_transforms=True,
            generate_controls=True,
            custom_bone_names="",
        )
        arm1, spec1, bound1 = self.blender_rigging.generate_rig_in_blender(
            self.context, doc, self.session, rig_settings
        )
        self.assertEqual(bound1, 1)
        self.assertEqual(len(self.bpy.data.armatures), 1)
        self.assertGreaterEqual(len(arm1.data.edit_bones), 3)

        # Regenerating must reuse the same armature without duplicating it
        arm2, _spec2, bound2 = self.blender_rigging.generate_rig_in_blender(
            self.context, doc, self.session, rig_settings
        )
        self.assertIs(arm2, arm1)
        self.assertEqual(bound2, 1)
        self.assertEqual(len(self.bpy.data.armatures), 1)

        removed = self.blender_rigging.remove_rig_from_blender(self.session.model_uid)
        self.assertTrue(removed)
        self.assertEqual(len(self.bpy.data.armatures), 0)

    def test_auto_rig_assigns_bend_weights_and_restores_mode_safely(self):
        doc = self.ModelDocument.from_data(self.sample)
        self.model_sync.sync_model_to_blender(self.context, doc, self.session)
        rig_settings = types.SimpleNamespace(
            rig_type="MODELBENCH",
            preserve_pivots=True,
            preserve_transforms=True,
            generate_controls=True,
            custom_bone_names="",
        )
        arm, spec, _bound = self.blender_rigging.generate_rig_in_blender(
            self.context, doc, self.session, rig_settings
        )
        shape_obj = next(o for o in self.bpy.data.objects if o.get("mi_model_role") == "shape")
        vg_main = shape_obj.vertex_groups.get(spec.part_to_bone["Arm"])
        vg_bend = shape_obj.vertex_groups.get(spec.part_to_bend_bone["Arm"])
        self.assertIsNotNone(vg_main)
        self.assertIsNotNone(vg_bend)
        self.assertGreater(len(vg_bend.weights), 0)

        # Verify mode & active object are restored even when mode_set fails
        prev_obj = self.bpy.data.objects.new("PrevActive", None)
        self.context.view_layer.objects.active = prev_obj
        modes_called = []

        def _failing_mode_set(mode="OBJECT"):
            modes_called.append(mode)
            if mode == "EDIT":
                raise RuntimeError("Simulated Edit Mode failure")

        self.bpy.ops = types.SimpleNamespace(object=types.SimpleNamespace(mode_set=_failing_mode_set))
        try:
            with self.assertRaisesRegex(RuntimeError, "Simulated Edit Mode failure"):
                self.blender_rigging.generate_rig_in_blender(
                    self.context, doc, self.session, rig_settings
                )
            self.assertIs(self.context.view_layer.objects.active, prev_obj)
            self.assertIn("OBJECT", modes_called)
        finally:
            if hasattr(self.bpy, "ops"):
                delattr(self.bpy, "ops")

    def test_multiple_models_and_face_camera_flag_sync_independently(self):
        doc_a = self.ModelDocument.from_data(self.sample)
        doc_b = self.ModelDocument.from_data({
            "name": "Villager",
            "parts": [{"name": "Head", "shapes": [{"type": "plane", "from": [-4, 0, -4], "to": [4, 0, 4], "face_camera": True, "uv": [0, 0]}]}],
        })
        sess_a = types.SimpleNamespace(model_uid="model_a", filepath="", document_json="", status="")
        sess_b = types.SimpleNamespace(model_uid="model_b", filepath="", document_json="", status="")

        self.model_sync.sync_model_to_blender(self.context, doc_a, sess_a)
        self.model_sync.sync_model_to_blender(self.context, doc_b, sess_b)

        a_objs = [o for o in self.bpy.data.objects if o.get("mi_model_uid") == "model_a"]
        b_objs = [o for o in self.bpy.data.objects if o.get("mi_model_uid") == "model_b"]
        self.assertEqual(len(a_objs), 4)
        self.assertEqual(len(b_objs), 3)

        b_shape = next(o for o in b_objs if o.get("mi_model_role") == "shape")
        self.assertTrue(b_shape.get("mi_face_camera"))
        self.assertTrue(any(c.name == "MI_FaceCamera" for c in b_shape.constraints))

        # Clearing model_a must not touch model_b
        self.model_sync.clear_model_from_blender("model_a")
        self.assertEqual(len([o for o in self.bpy.data.objects if o.get("mi_model_uid") == "model_a"]), 0)
        self.assertEqual(len([o for o in self.bpy.data.objects if o.get("mi_model_uid") == "model_b"]), 3)

    def test_custom_rig_parent_overrides_and_facial_rig_keep_face_camera_separate(self):
        char_doc = self.ModelDocument.from_data({
            "name": "HeroFace",
            "parts": [
                {
                    "name": "Head",
                    "position": [0, 24, 0],
                    "parts": [
                        {"name": "Left_Eye", "position": [2, 4, -4], "shapes": [{"type": "block", "from": [-1, -1, -1], "to": [1, 1, 1], "uv": [0, 0]}]},
                        {"name": "Right_Eye", "position": [-2, 4, -4], "shapes": [{"type": "block", "from": [-1, -1, -1], "to": [1, 1, 1], "uv": [0, 0]}]},
                        {"name": "Mouth", "position": [0, 2, -4], "shapes": [{"type": "plane", "from": [-2, 0, -1], "to": [2, 0, 1], "face_camera": True, "uv": [0, 0]}]},
                    ],
                    "shapes": [],
                }
            ],
        })
        sess = types.SimpleNamespace(model_uid="faceuid1", filepath="", document_json="", status="")
        self.model_sync.sync_model_to_blender(self.context, char_doc, sess)

        # Custom rig with parent override (Mouth= as independent root)
        custom_settings = types.SimpleNamespace(
            rig_type="CUSTOM",
            preserve_pivots=True,
            preserve_transforms=True,
            generate_controls=False,
            custom_bone_names="Mouth=CustomMouth",
            custom_parents="Mouth=",
        )
        body_arm, body_spec, _ = self.blender_rigging.generate_rig_in_blender(self.context, char_doc, sess, custom_settings)
        mouth_eb = next(eb for eb in body_arm.data.edit_bones if eb.name == "CustomMouth")
        self.assertIsNone(mouth_eb.parent)

        # Facial rig builds separate Armature with independent eye-aim constraints
        facial_settings = types.SimpleNamespace(
            head_part="",
            mouth_part="",
            custom_assignments="",
            generate_eye_aim=True,
            preserve_pivots=True,
            preserve_transforms=True,
        )
        face_arm, face_spec, bound = self.blender_facial_rigging.generate_facial_rig_in_blender(
            self.context, char_doc, sess, facial_settings
        )
        self.assertEqual(bound, 3)
        self.assertIsNot(face_arm, body_arm)
        left_eye_pb = face_arm.pose.bones[face_spec.part_to_bone["Left_Eye"]]
        self.assertTrue(any(c.name == "MI_EyeAim" and c.subtarget == "Eye_Target.L" for c in left_eye_pb.constraints))

        # Removing facial rig must leave MI_FaceCamera and body rig intact
        self.assertTrue(self.blender_facial_rigging.remove_facial_rig_from_blender("faceuid1"))
        mouth_shape = next(o for o in self.bpy.data.objects if o.get("mi_part_name") == "Mouth" and o.get("mi_model_role") == "shape")
        self.assertTrue(any(c.name == "MI_FaceCamera" for c in mouth_shape.constraints))
        self.assertFalse(any(m.name == "MI_FaceRig" for m in mouth_shape.modifiers))
        self.assertTrue(any(m.name == "MI_AutoRig" for m in mouth_shape.modifiers))

    def test_modelbench_humanoid_positioning_matches_mineimator_evaluator(self):
        humanoid = {
            "name": "Steve",
            "scale": [1.5, 1.5, 1.5],
            "parts": [
                {
                    "name": "Root",
                    "position": [0, 0, 0],
                    "parts": [
                        {
                            "name": "Body",
                            "position": [0, 12, 0],
                            "rotation": [0, 15, 0],
                            "bend": {"part": "upper", "offset": 6, "axis": ["x"], "angle": [20]},
                            "shapes": [{"type": "block", "from": [-4, 0, -2], "to": [4, 12, 2], "uv": [16, 16]}],
                            "parts": [
                                {
                                    "name": "Head",
                                    "position": [0, 12, 0],
                                    "shapes": [{"type": "block", "from": [-4, 0, -4], "to": [4, 8, 4], "uv": [0, 0]}],
                                    "parts": [
                                        {
                                            "name": "Hat",
                                            "position": [0, 8, 0],
                                            "rotation": [10, 0, 0],
                                            "shapes": [{"type": "block", "from": [-4, 0, -4], "to": [4, 2, 4], "position": [0, 1, 0], "uv": [32, 0]}],
                                        }
                                    ],
                                },
                                {
                                    "name": "Left_Arm",
                                    "position": [6, 10, 0],
                                    "scale": [1, 1.2, 1],
                                    "shapes": [{"type": "block", "from": [-2, -10, -2], "to": [2, 2, 2], "uv": [40, 16]}],
                                },
                                {
                                    "name": "Backpack",
                                    "position": [0, 6, 2],
                                    "lock_bend": False,
                                    "shapes": [{"type": "block", "from": [-3, -4, 0], "to": [3, 4, 2], "uv": [0, 0]}],
                                },
                            ],
                        },
                        {
                            "name": "Left_Leg",
                            "position": [2, 12, 0],
                            "bend": {"part": "lower", "offset": -6, "axis": ["x"], "angle": [0]},
                            "shapes": [{"type": "block", "from": [-2, -12, -2], "to": [2, 0, 2], "uv": [0, 16]}],
                            "parts": [
                                {
                                    "name": "Left_Shoe",
                                    "position": [0, -12, 0],
                                    "shapes": [{"type": "block", "from": [-2, 0, -3], "to": [2, 2, 2], "uv": [0, 0]}],
                                }
                            ],
                        },
                    ],
                }
            ],
        }
        doc = self.ModelDocument.from_data(humanoid)
        sess = types.SimpleNamespace(model_uid="steve1", filepath="", document_json="", status="")
        self.model_sync.sync_model_to_blender(self.context, doc, sess)

        # Evaluate the same .mimodel using Mine-imator's reference mi_data.Project + evaluate()
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            model_path = pathlib.Path(folder) / "steve.mimodel"
            model_path.write_text(json.dumps(humanoid), encoding="utf-8")
            proj = self.mi_data.Project(str(model_path))
        parsed_model = doc.model
        part_lookup = lambda tl: parsed_model.part_map.get(tl.model_part_name)
        states = self.mi_data.evaluate(proj, 0, part_lookup, ik=False)

        tl_by_part = {tl.model_part_name: tl.id for tl in proj.order if tl.type == "bodypart"}
        part_objs = {
            o.get("mi_part_name"): o
            for o in self.bpy.data.objects
            if o.get("mi_model_uid") == "steve1" and o.get("mi_model_role") == "part"
        }

        for part_name, tl_id in tl_by_part.items():
            expected_bl = self.model_sync._gm_to_blender_matrix(states[tl_id].matrix_render)
            actual_bl = part_objs[part_name].matrix_world
            for r in range(4):
                for c in range(4):
                    self.assertAlmostEqual(
                        actual_bl[r][c],
                        expected_bl[r][c],
                        places=4,
                        msg=f"Part {part_name!r} matrix_world[{r}][{c}] mismatch",
                    )

        # 1. Verify every generated shape vertex's world-space position against mi_data.evaluate() + mi_geometry
        hat_shape_obj = next(
            o for o in self.bpy.data.objects
            if o.get("mi_model_uid") == "steve1" and o.get("mi_part_name") == "Hat" and o.get("mi_model_role") == "shape"
        )
        hat_part = parsed_model.part_map["Hat"]
        hat_shape = hat_part.shapes[0]
        hat_polys = self.mi_geometry.gen_block(hat_shape)
        ax, cuts, fn = hat_shape.transform((0.0, 0.0, 0.0), "realistic")
        hat_polys = self.mi_geometry.apply_transform(hat_polys, ax, cuts, fn)
        px, py, pz = hat_shape.position
        hat_mi_mat = states[tl_by_part["Hat"]].matrix_render
        expected_hat_verts = set()
        for poly in hat_polys:
            for vx, vy, vz in poly.verts:
                wx, wy, wz = self.gm_math.transform_point(hat_mi_mat, (vx + px, vy + py, vz + pz))
                bx, by, bz = wx / 16.0, -wy / 16.0, wz / 16.0
                expected_hat_verts.add((round(bx, 4), round(by, 4), round(bz, 4)))

        mw = hat_shape_obj.matrix_world
        actual_hat_verts = []
        for vx, vy, vz in hat_shape_obj.data.verts:
            wx = mw[0][0] * vx + mw[0][1] * vy + mw[0][2] * vz + mw[0][3]
            wy = mw[1][0] * vx + mw[1][1] * vy + mw[1][2] * vz + mw[1][3]
            wz = mw[2][0] * vx + mw[2][1] * vy + mw[2][2] * vz + mw[2][3]
            actual_hat_verts.append((wx, wy, wz))
        self.assertGreater(len(actual_hat_verts), 0)
        for av in actual_hat_verts:
            self.assertIn((round(av[0], 4), round(av[1], 4), round(av[2], 4)), expected_hat_verts)

        # 2. Repeated synchronization must not accumulate transforms or drift
        before_hat = [list(row) for row in hat_shape_obj.matrix_world.rows]
        self.model_sync.sync_model_to_blender(self.context, doc, sess)
        self.model_sync.sync_model_to_blender(self.context, doc, sess)
        after_hat = [list(row) for row in hat_shape_obj.matrix_world.rows]
        for r in range(4):
            for c in range(4):
                self.assertAlmostEqual(before_hat[r][c], after_hat[r][c], places=6)

    def test_hidden_parts_nested_bends_and_visibility_toggle_sync(self):
        model_data = {
            "name": "NestedBendChar",
            "parts": [
                {
                    "name": "Torso",
                    "position": [0, 12, 0],
                    "bend": {"part": "upper", "offset": 6, "axis": ["x"], "angle": [15]},
                    "shapes": [{"type": "block", "from": [-4, 0, -2], "to": [4, 12, 2], "uv": [0, 0]}],
                    "parts": [
                        {
                            "name": "UpperArm",
                            "position": [6, 10, 0],
                            "bend": {"part": "lower", "offset": -4, "axis": ["x"], "angle": [25]},
                            "shapes": [{"type": "block", "from": [-2, -8, -2], "to": [2, 2, 2], "uv": [0, 0]}],
                            "parts": [
                                {
                                    "name": "Hand",
                                    "position": [0, -8, 0],
                                    "lock_bend": True,
                                    "shapes": [{"type": "block", "from": [-1, -2, -1], "to": [1, 0, 1], "uv": [0, 0]}],
                                },
                                {
                                    "name": "HiddenLocked",
                                    "visible": False,
                                    "lock_bend": True,
                                    "position": [0, 2, 5],
                                    "rotation": [10, 0, 0],
                                    "shapes": [{"type": "block", "from": [-3, -6, 0], "to": [3, 0, 1], "uv": [0, 0]}],
                                },
                                {
                                    "name": "HiddenUnlocked",
                                    "visible": False,
                                    "lock_bend": False,
                                    "position": [0, -2, 3],
                                    "rotation": [0, 20, 0],
                                    "shapes": [],
                                },
                            ],
                        }
                    ],
                }
            ],
        }
        doc = self.ModelDocument.from_data(model_data)
        sess = types.SimpleNamespace(model_uid="nested1", filepath="", document_json="", status="")
        self.model_sync.sync_model_to_blender(self.context, doc, sess)

        # Verify Hand and both hidden parts (lock_bend=True and lock_bend=False) against mi_data.evaluate()
        # using a visible copy for reference evaluation.
        visible_ref = json.loads(json.dumps(model_data))
        for p in visible_ref["parts"][0]["parts"][0]["parts"]:
            p["visible"] = True
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            ref_path = pathlib.Path(folder) / "nested.mimodel"
            ref_path.write_text(json.dumps(visible_ref), encoding="utf-8")
            ref_proj = self.mi_data.Project(str(ref_path))
        ref_model = self.ModelDocument.from_data(visible_ref).model
        ref_states = self.mi_data.evaluate(ref_proj, 0, lambda tl: ref_model.part_map.get(tl.model_part_name), ik=False)
        ref_tls = {tl.model_part_name: tl.id for tl in ref_proj.order if tl.type == "bodypart"}

        for pname in ("Torso", "UpperArm", "Hand"):
            p_obj = next(
                o for o in self.bpy.data.objects
                if o.get("mi_model_uid") == "nested1" and o.get("mi_part_name") == pname and o.get("mi_model_role") == "part"
            )
            exp_m = self.model_sync._gm_to_blender_matrix(ref_states[ref_tls[pname]].matrix_render)
            for r in range(4):
                for c in range(4):
                    self.assertAlmostEqual(p_obj.matrix_world[r][c], exp_m[r][c], places=4, msg=f"{pname}[{r}][{c}]")

        cape_obj = next(
            o for o in self.bpy.data.objects
            if o.get("mi_model_uid") == "nested1" and o.get("mi_part_name") == "HiddenLocked" and o.get("mi_model_role") == "part"
        )
        self.assertTrue(cape_obj.hide_viewport)
        # HiddenLocked position [0, 2, 5] in MI (x, y_up, z) -> Blender local (0, -5/16, 2/16)
        self.assertAlmostEqual(cape_obj.matrix_basis[1][3], -5.0 / 16.0, places=5)
        self.assertAlmostEqual(cape_obj.matrix_basis[2][3], 2.0 / 16.0, places=5)

        # Make HiddenLocked visible and re-sync -> complete 4x4 matrix_world must match reference evaluator
        doc.set_visible("HiddenLocked", True)
        doc.set_visible("HiddenUnlocked", True)
        self.model_sync.sync_model_to_blender(self.context, doc, sess)
        self.assertFalse(cape_obj.hide_viewport)
        for pname in ("HiddenLocked", "HiddenUnlocked"):
            p_obj = next(
                o for o in self.bpy.data.objects
                if o.get("mi_model_uid") == "nested1" and o.get("mi_part_name") == pname and o.get("mi_model_role") == "part"
            )
            exp_m = self.model_sync._gm_to_blender_matrix(ref_states[ref_tls[pname]].matrix_render)
            for r in range(4):
                for c in range(4):
                    self.assertAlmostEqual(p_obj.matrix_world[r][c], exp_m[r][c], places=4, msg=f"{pname}[{r}][{c}]")


if __name__ == "__main__":
    unittest.main()
