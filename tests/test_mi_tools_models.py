"""Tests for MI Tools model editing and .mimodel round-trip behavior."""

import json
import pathlib
import sys
import tempfile
import types
import unittest
from importlib import import_module


ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_tools_models_test_package"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PACKAGE, package)

ModelDocument = import_module(PACKAGE + ".mi_tools.features").ModelDocument


class ModelDocumentTests(unittest.TestCase):
    def setUp(self):
        self.sample = {
            "name": "Test Model",
            "texture": "skin.png",
            "texture_size": [64, 32],
            "custom_future_field": {"preserve": True},
            "parts": [
                {
                    "name": "Root",
                    "parts": [
                        {
                            "name": "Body",
                            "position": [0, 4, 0],
                            "shapes": [
                                {
                                    "type": "block",
                                    "from": [-4, -8, -2],
                                    "to": [4, 8, 2],
                                    "uv": [8, 16],
                                }
                            ],
                        }
                    ],
                    "shapes": [],
                }
            ],
        }

    def test_from_data_preserves_unknown_fields(self):
        document = ModelDocument.from_data(self.sample)
        self.assertEqual(document.to_data(), self.sample)
        self.assertEqual(document.name, "Test Model")

    def test_parsed_view_uses_existing_model_geometry(self):
        parsed = ModelDocument.from_data(self.sample).model
        self.assertEqual(parsed.name, "Test Model")
        self.assertEqual(parsed.texture_size, (64.0, 32.0))
        self.assertEqual(parsed.parts[0].name, "Root")
        self.assertEqual(parsed.parts[0].parts[0].name, "Body")

    def test_load_retains_source_path_and_unrecognized_data(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "sample.mimodel"
            path.write_text(json.dumps(self.sample), encoding="utf-8")
            document = ModelDocument.load(path)
            self.assertEqual(pathlib.Path(document.source_path), path)
            self.assertEqual(document.to_data()["custom_future_field"], {"preserve": True})
            self.assertEqual(document.model.source, "file")

    def test_document_rejects_invalid_roots_and_duplicate_names(self):
        for invalid in ([], {"name": "Missing parts"}, {"parts": [None]}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    ModelDocument.from_data(invalid)
        duplicate = {"parts": [{"name": "Same"}, {"name": "Same"}]}
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            ModelDocument.from_data(duplicate)

    def test_clone_is_independent(self):
        document = ModelDocument.from_data(self.sample)
        clone = document.clone()
        clone.name = "Changed"
        self.assertEqual(document.name, "Test Model")
        self.assertEqual(clone.name, "Changed")

    def test_part_create_reparent_and_delete(self):
        document = ModelDocument.from_data(self.sample)
        document.add_part("Head", parent="Root")
        document.add_part("Hat", parent="Head")
        document.reparent_part("Hat", "Body")
        self.assertEqual(document.get_part("Body")["parts"][0]["name"], "Hat")
        with self.assertRaisesRegex(ValueError, "cycle"):
            document.reparent_part("Body", "Hat")
        document.delete_part("Head")
        self.assertNotIn("Head", document.part_names())
        self.assertIn("Hat", document.part_names())

    def test_non_recursive_delete_promotes_children(self):
        document = ModelDocument.from_data(self.sample)
        document.delete_part("Root", recursive=False)
        self.assertEqual(document.part_names(), ("Body",))

    def test_part_names_must_be_unique(self):
        document = ModelDocument.from_data(self.sample)
        with self.assertRaisesRegex(ValueError, "already exists"):
            document.add_part("Body")

    def test_shape_create_update_delete_and_uv(self):
        document = ModelDocument.from_data(self.sample)
        index = document.add_shape("Body", "plane", properties={"3d": True})
        document.set_uv("Body", index, [12, 20])
        document.update_shape("Body", index, {"description": "front detail"})
        shape = document.get_shape("Body", index)
        self.assertEqual(shape["type"], "plane")
        self.assertEqual(shape["uv"], [12.0, 20.0])
        self.assertEqual(shape["description"], "front detail")
        document.delete_shape("Body", index)
        self.assertEqual(len(document.get_part("Body")["shapes"]), 1)

    def test_transform_and_bend_properties(self):
        document = ModelDocument.from_data(self.sample)
        document.set_transform("Body", position=[1, 2, 3], rotation=[0, 90, 0], scale=[1, 2, 1])
        body = document.get_part("Body")
        self.assertEqual(body["position"], [1.0, 2.0, 3.0])
        document.set_transform("Body", position=[0, 0, 0])
        self.assertNotIn("position", document.get_part("Body"))
        document.set_transform("Body", shape_index=0, rotation=[0, 45, 0])
        document.set_bend("Body", {
            "part": "top", "offset": 4, "axis": ["x", "z"], "angle": [30, 0]
        })
        self.assertEqual(document.get_part("Body")["bend"]["part"], "top")
        document.set_bend("Body", None)
        self.assertNotIn("bend", document.get_part("Body"))

    def test_texture_inheritance_and_override(self):
        document = ModelDocument.from_data(self.sample)
        self.assertEqual(document.effective_texture("Body"), ("skin.png", (64.0, 32.0)))
        document.set_texture("Body", "body.png", texture_size=[128, 64])
        self.assertEqual(document.effective_texture("Body"), ("body.png", (128.0, 64.0)))
        document.set_texture("Body", None)
        self.assertEqual(document.effective_texture("Body"), ("skin.png", (64.0, 32.0)))
        document.set_texture("Body", "shape.png", shape_index=0)
        self.assertEqual(document.effective_texture("Body", 0)[0], "shape.png")

    def test_save_and_reload_round_trip_preserves_unknown_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "roundtrip.mimodel"
            document = ModelDocument.from_data(self.sample)
            document.add_part("Tail", parent="Root")
            document.save(path)
            reloaded = ModelDocument.load(path)
            self.assertEqual(reloaded.to_data(), document.to_data())
            self.assertEqual(reloaded.get_part("Tail")["name"], "Tail")
            self.assertEqual(reloaded.to_data()["custom_future_field"], {"preserve": True})

    def test_save_requires_destination(self):
        with self.assertRaisesRegex(ValueError, "destination"):
            ModelDocument.from_data(self.sample).save()


if __name__ == "__main__":
    unittest.main()
