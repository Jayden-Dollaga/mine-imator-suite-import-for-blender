"""Regression tests for custom Mine-imator model loading.

Run from the repository root with:
    python -m unittest discover -s tests -v
"""
import importlib
import pathlib
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_bridge_geometry_test_package"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PACKAGE, package)
mi_geometry = importlib.import_module(PACKAGE + ".mi_geometry")


class ModelFileLoadingTests(unittest.TestCase):
    def _write(self, text):
        temp = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".mimodel", delete=False
        )
        self.addCleanup(pathlib.Path(temp.name).unlink, missing_ok=True)
        with temp:
            temp.write(text)
        return temp.name

    def test_loads_mimodel_text_with_literal_control_characters(self):
        path = self._write(
            '{"name":"Example","parts":[{"name":"Body","description":"line one\nline two"}]}'
        )
        model = mi_geometry.ModelFile.load_file(path)
        self.assertEqual(model.name, "Example")
        self.assertEqual(len(model.parts), 1)
        self.assertEqual(model.parts[0].description, "line one\nline two")

    def test_rejects_non_object_root_with_clear_error(self):
        path = self._write('[]')
        with self.assertRaisesRegex(ValueError, "root must be a JSON object"):
            mi_geometry.ModelFile.load_file(path)

    def test_rejects_missing_parts_array_with_clear_error(self):
        path = self._write('{"name":"No parts"}')
        with self.assertRaisesRegex(ValueError, "no parts array"):
            mi_geometry.ModelFile.load_file(path)


    def test_preserves_non_square_root_texture_dimensions(self):
        model = mi_geometry.ModelFile({
            "name": "Wide",
            "texture_size": [128, 64],
            "parts": [{"name": "Body", "shapes": [{
                "type": "block", "from": [0, 0, 0], "to": [16, 16, 16]
            }]}],
        }, "file", None)
        self.assertEqual(model.texture_size, (128.0, 64.0))
        self.assertEqual(model.parts[0].texture_size, (128.0, 64.0))
        self.assertEqual(model.parts[0].shapes[0].texture_size, (128.0, 64.0))

    def test_preserves_part_and_shape_texture_size_overrides(self):
        model = mi_geometry.ModelFile({
            "name": "Mixed",
            "texture_size": [128, 64],
            "parts": [{
                "name": "Body",
                "texture": "body.png",
                "texture_size": [32, 16],
                "shapes": [{
                    "type": "block", "from": [0, 0, 0], "to": [8, 8, 8],
                    "texture": "detail.png", "texture_size": [16, 8]
                }]
            }],
        }, "file", None)
        part = model.parts[0]
        self.assertEqual(part.texture_size, (32.0, 16.0))
        self.assertEqual(part.shapes[0].texture_size, (16.0, 8.0))

    def test_invalid_texture_dimensions_fall_back_to_inherited_size(self):
        model = mi_geometry.ModelFile({
            "name": "Fallback",
            "texture_size": [128, 64],
            "parts": [{
                "name": "Body",
                "texture_size": [0, float("nan")],
                "shapes": [{
                    "type": "block", "from": [0, 0, 0], "to": [8, 8, 8],
                    "texture_size": [-1, 0]
                }]
            }],
        }, "file", None)
        self.assertEqual(model.parts[0].texture_size, (128.0, 64.0))
        self.assertEqual(model.parts[0].shapes[0].texture_size, (128.0, 64.0))

    def test_skips_malformed_part_entries_without_aborting_model(self):
        path = self._write(
            '{"name":"Example","parts":[null,17,{"name":"Body"}]}'
        )
        model = mi_geometry.ModelFile.load_file(path)
        self.assertEqual([part.name for part in model.parts], ["Body"])


if __name__ == "__main__":
    unittest.main()
