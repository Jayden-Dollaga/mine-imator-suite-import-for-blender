"""Tests for MI Auto Rigging (core RigSpec planner and Blender armature sync)."""

import pathlib
import sys
import types
import unittest
from importlib import import_module


ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_tools_rigging_test_pkg"
if PACKAGE not in sys.modules:
    pkg = types.ModuleType(PACKAGE)
    pkg.__path__ = [str(ROOT)]
    sys.modules[PACKAGE] = pkg

ModelDocument = import_module(PACKAGE + ".mi_tools.features").ModelDocument
rigging = import_module(PACKAGE + ".mi_tools.features.rigging")
facial_rigging = import_module(PACKAGE + ".mi_tools.features.facial_rigging")


class RigSpecTests(unittest.TestCase):
    def setUp(self):
        self.humanoid = {
            "name": "Steve",
            "parts": [
                {
                    "name": "Root",
                    "parts": [
                        {
                            "name": "Body",
                            "position": [0, 12, 0],
                            "bend": {"part": "upper", "offset": 6, "axis": ["x"], "angle": [0]},
                            "shapes": [{"type": "block", "from": [-4, 0, -2], "to": [4, 12, 2], "uv": [16, 16]}],
                            "parts": [
                                {
                                    "name": "Head",
                                    "position": [0, 12, 0],
                                    "shapes": [{"type": "block", "from": [-4, 0, -4], "to": [4, 8, 4], "uv": [0, 0]}],
                                },
                                {
                                    "name": "Left_Arm",
                                    "position": [6, 10, 0],
                                    "bend": {"part": "lower", "offset": 6, "axis": ["x"], "angle": [0]},
                                    "shapes": [{"type": "block", "from": [-2, -10, -2], "to": [2, 2, 2], "uv": [40, 16]}],
                                },
                            ],
                        }
                    ],
                }
            ],
        }
        self.creature = {
            "name": "SpiderBot",
            "parts": [
                {
                    "name": "Chassis",
                    "shapes": [{"type": "block", "from": [-6, 0, -6], "to": [6, 4, 6], "uv": [0, 0]}],
                    "parts": [
                        {"name": "Antenna_A", "position": [2, 4, 2], "shapes": []},
                        {"name": "Antenna_B", "position": [-2, 4, 2], "shapes": []},
                    ],
                },
                {
                    "name": "FloatingDrone",
                    "position": [16, 8, 0],
                    "shapes": [{"type": "block", "from": [-2, -2, -2], "to": [2, 2, 2], "uv": [0, 0]}],
                },
            ],
        }

    def test_hierarchy_rig_handles_non_humanoid_and_multiple_roots(self):
        doc = ModelDocument.from_data(self.creature)
        spec = rigging.build_rig_spec(doc, rig_type="HIERARCHY")
        self.assertEqual(rigging.validate_rig(spec), ())
        self.assertIn("Chassis", spec.part_to_bone)
        self.assertIn("FloatingDrone", spec.part_to_bone)
        self.assertEqual(rigging.detect_humanoid_parts(doc), {})

    def test_humanoid_rig_maps_recognized_parts_and_keeps_valid_tree(self):
        doc = ModelDocument.from_data(self.humanoid)
        matches = rigging.detect_humanoid_parts(doc)
        self.assertEqual(matches["Head"], "Head")
        self.assertEqual(matches["Body"], "Body")
        self.assertEqual(matches["Left_Arm"], "Arm.L")

        spec = rigging.build_rig_spec(doc, rig_type="HUMANOID")
        self.assertEqual(rigging.validate_rig(spec), ())
        self.assertEqual(spec.part_to_bone["Head"], "Head")
        self.assertEqual(spec.part_to_bone["Left_Arm"], "Arm.L")

    def test_modelbench_rig_creates_bend_bones_and_preserves_pivots(self):
        doc = ModelDocument.from_data(self.humanoid)
        spec = rigging.build_rig_spec(doc, rig_type="MODELBENCH", preserve_pivots=True, generate_controls=True)
        self.assertEqual(rigging.validate_rig(spec), ())
        self.assertIn("Body", spec.part_to_bend_bone)
        self.assertIn("Left_Arm", spec.part_to_bend_bone)
        by_name = {b.name: b for b in spec.bones}
        head_bone = by_name[spec.part_to_bone["Head"]]
        self.assertEqual(head_bone.parent, spec.part_to_bend_bone["Body"])
        # Body is at Z=12 with bend offset=6; Head (Z=12, lock_bend=True -> local Z=6) + bend_matrix(+6) = 24.0
        self.assertAlmostEqual(head_bone.head_mi[2], 24.0)

    def test_custom_rig_applies_bone_name_overrides(self):
        doc = ModelDocument.from_data(self.creature)
        spec = rigging.build_rig_spec(
            doc,
            rig_type="CUSTOM",
            bone_name_overrides={"Chassis": "MainHull", "Antenna_A": "SensorLeft"},
        )
        self.assertEqual(rigging.validate_rig(spec), ())
        self.assertEqual(spec.part_to_bone["Chassis"], "MainHull")
        self.assertEqual(spec.part_to_bone["Antenna_A"], "SensorLeft")

    def test_accumulated_parent_rotation_transforms_child_pivot_and_tail(self):
        rotated = {
            "name": "Turret",
            "parts": [
                {
                    "name": "Base",
                    "position": [0, 0, 0],
                    "rotation": [0, 0, 90],
                    "parts": [
                        {
                            "name": "Barrel",
                            "position": [10, 0, 0],
                            "shapes": [{"type": "block", "from": [0, -1, -1], "to": [8, 1, 1], "uv": [0, 0]}],
                        }
                    ],
                    "shapes": [],
                }
            ],
        }
        doc = ModelDocument.from_data(rotated)
        spec = rigging.build_rig_spec(doc, rig_type="HIERARCHY", preserve_pivots=True, preserve_transforms=True)
        by_name = {b.name: b for b in spec.bones}
        barrel = by_name[spec.part_to_bone["Barrel"]]
        # Rotating +90 deg around MI Z (internal Y) rotates local +X (10, 0, 0) to (0, 0, +/-10), not (10, 0, 0)
        self.assertAlmostEqual(barrel.head_mi[0], 0.0, places=4)
        self.assertAlmostEqual(abs(barrel.head_mi[2]), 10.0, places=4)

        spec_no_xform = rigging.build_rig_spec(doc, rig_type="HIERARCHY", preserve_pivots=True, preserve_transforms=False)
        barrel_no_xform = {b.name: b for b in spec_no_xform.bones}[spec_no_xform.part_to_bone["Barrel"]]
        self.assertAlmostEqual(barrel_no_xform.head_mi[0], 10.0, places=4)
        self.assertAlmostEqual(barrel_no_xform.head_mi[1], 0.0, places=4)

    def test_custom_parent_reassignment_reversed_order_multiple_roots_and_validation(self):
        # Child appears before TargetParent in .mimodel order
        doc = ModelDocument.from_data({
            "name": "CustomBot",
            "parts": [
                {"name": "ChildPart", "position": [0, 5, 0], "shapes": []},
                {"name": "TargetParent", "position": [10, 0, 0], "rotation": [0, 0, 90], "shapes": []},
                {"name": "DetachedPart", "position": [0, 0, 0], "parts": [
                    {"name": "SubPart", "position": [2, 0, 0], "shapes": []},
                ]},
            ],
        })
        # Reassign ChildPart -> TargetParent (reversed order) and clear SubPart -> independent root
        spec = rigging.build_rig_spec(
            doc,
            rig_type="CUSTOM",
            generate_controls=False,
            custom_parents={"ChildPart": "TargetParent", "SubPart": None},
            bone_name_overrides={"ChildPart": "RenamedChild"},
        )
        self.assertEqual(rigging.validate_rig(spec), ())
        by_name = {b.name: b for b in spec.bones}
        self.assertEqual(by_name["RenamedChild"].parent, "TargetParent")
        self.assertIsNone(by_name["SubPart"].parent)
        self.assertIsNone(by_name["TargetParent"].parent)
        # TargetParent is at (10, 0, 0) rotated +90 deg around MI Z (internal Y); local Z=5 rotates to X=-5 -> 10 - 5 = 5.0
        self.assertAlmostEqual(by_name["RenamedChild"].head_mi[0], 5.0, places=4)

        # Reject circular hierarchy
        with self.assertRaisesRegex(ValueError, "Circular"):
            rigging.build_rig_spec(doc, rig_type="CUSTOM", custom_parents={"ChildPart": "TargetParent", "TargetParent": "ChildPart"})

        # Reject self-parenting
        with self.assertRaisesRegex(ValueError, "itself"):
            rigging.build_rig_spec(doc, rig_type="CUSTOM", custom_parents={"ChildPart": "ChildPart"})

        # Reject missing parent
        with self.assertRaisesRegex(ValueError, "does not exist"):
            rigging.build_rig_spec(doc, rig_type="CUSTOM", custom_parents={"ChildPart": "MissingBone"})

        # Reject explicit bone-name collision
        with self.assertRaisesRegex(ValueError, "Duplicate custom bone name"):
            rigging.build_rig_spec(doc, rig_type="CUSTOM", bone_name_overrides={"ChildPart": "Same", "TargetParent": "Same"})


class FacialRigSpecTests(unittest.TestCase):
    def setUp(self):
        self.character = {
            "name": "FaceChar",
            "parts": [
                {
                    "name": "Head",
                    "position": [0, 24, 0],
                    "parts": [
                        {"name": "Left_Eye", "position": [2, 4, -4], "shapes": [{"type": "block", "from": [-1, -1, -1], "to": [1, 1, 1], "uv": [0, 0]}]},
                        {"name": "Right_Eye", "position": [-2, 4, -4], "shapes": [{"type": "block", "from": [-1, -1, -1], "to": [1, 1, 1], "uv": [0, 0]}]},
                        {"name": "Left_Eyebrow", "position": [2, 6, -4], "shapes": []},
                        {"name": "Right_Eyebrow", "position": [-2, 6, -4], "shapes": []},
                        {
                            "name": "Mouth",
                            "position": [0, 2, -4],
                            "bend": {"part": "lower", "offset": 1, "axis": ["x"], "angle": [0]},
                            "shapes": [{"type": "block", "from": [-2, -1, -1], "to": [2, 1, 1], "uv": [0, 0]}],
                        },
                    ],
                    "shapes": [],
                }
            ],
        }

    def test_detects_facial_parts_controls_and_track_mappings(self):
        doc = ModelDocument.from_data(self.character)
        detected = facial_rigging.detect_facial_parts(doc)
        self.assertEqual(detected["Left_Eye"], "eye_l")
        self.assertEqual(detected["Right_Eye"], "eye_r")
        self.assertEqual(detected["Left_Eyebrow"], "eyebrow_l")
        self.assertEqual(detected["Right_Eyebrow"], "eyebrow_r")
        self.assertEqual(detected["Mouth"], "mouth")

        spec = facial_rigging.build_facial_rig_spec(doc, generate_eye_aim=True)
        self.assertEqual(facial_rigging.validate_facial_rig(spec), ())
        self.assertEqual(spec.head_part, "Head")
        self.assertIn("Mouth", spec.deformable_parts)
        self.assertIn("Left_Eye", spec.rigid_parts)

        bone_names = {b.name for b in spec.bones}
        self.assertIn("Eye_LookAt", bone_names)
        self.assertIn("Eye_Target.L", bone_names)
        self.assertIn("Eye_Target.R", bone_names)
        self.assertIn("Mouth_Control", bone_names)
        self.assertIn("Eyebrow_Control.L", bone_names)
        self.assertIn("Eyebrow_Control.R", bone_names)

        by_name = {b.name: b for b in spec.bones}
        self.assertEqual(by_name[spec.part_to_bone["Left_Eye"]].aim_target, "Eye_Target.L")
        self.assertEqual(by_name[spec.part_to_bone["Right_Eye"]].aim_target, "Eye_Target.R")

        # Verify Mine-imator timeline tracks map to facial bone channels
        mouth_tracks = [m for m in spec.track_mappings if m.part_name == "Mouth"]
        mi_props = {m.mi_property for m in mouth_tracks}
        self.assertIn("POS_X", mi_props)
        self.assertIn("ROT_X", mi_props)
        self.assertIn("BEND_ANGLE_X", mi_props)
        self.assertIn("VISIBLE", mi_props)


if __name__ == "__main__":
    unittest.main()
