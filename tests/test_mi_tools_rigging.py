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
        # Body is at Z=12 with bend offset=6; Head (Z=12, lock_bend=True) sits at Z=12 + (12 - 6) = 18.0
        self.assertAlmostEqual(head_bone.head_mi[2], 18.0)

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


if __name__ == "__main__":
    unittest.main()
