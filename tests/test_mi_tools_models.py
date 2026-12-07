"""Tests for the first MI Tools Model Tools document boundary."""

import json
import pathlib
import sys
import tempfile
import types
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_tools_models_test_package"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PACKAGE, package)

from importlib import import_module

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
                    "parts": [{"name": "Body", "shapes": []}],
                    "shapes": [],
                }
            ],
        }

    def test_from_data_preserves_unknown_fields(self):
        document = ModelDocument.from_data(self.sample)
        self.assertEqual(document.to_data(), self.sample)
        self.assertEqual(document.name, "Test Model")

    def test_parsed_view_uses_existing_model_geometry(self):
        document = ModelDocument.from_data(self.sample)
        parsed = document.model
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

    def test_document_rejects_invalid_roots(self):
        for invalid in ([], {"name": "Missing parts"}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    ModelDocument.from_data(invalid)

    def test_clone_is_independent(self):
        document = ModelDocument.from_data(self.sample)
        clone = document.clone()
        clone_data = clone.to_data()
        clone_data["name"] = "Changed"
        self.assertEqual(document.name, "Test Model")
        self.assertEqual(clone.name, "Test Model")


if __name__ == "__main__":
    unittest.main()
