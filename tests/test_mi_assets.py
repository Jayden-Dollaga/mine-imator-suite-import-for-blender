"""Tests for resolving Mine-imator project resource files."""
import importlib
import pathlib
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_assets_test_package"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PACKAGE, package)
mi_assets = importlib.import_module(PACKAGE + ".mi_assets")


class ProjectAssetResolutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"project texture")
        return path

    def resolve(self, name):
        return mi_assets.find_project_file(str(self.root), name)

    def test_resolves_exact_relative_path(self):
        expected = self.write("Textures/Character/Face.png")
        self.assertEqual(
            pathlib.Path(self.resolve("Textures/Character/Face.png")),
            expected,
        )

    def test_relative_path_match_is_case_insensitive(self):
        expected = self.write("Textures/Character/Face.png")
        self.assertEqual(
            pathlib.Path(self.resolve("textures/character/face.PNG")),
            expected,
        )

    def test_resolves_windows_style_relative_paths(self):
        expected = self.write("Textures/Character/Face.png")
        self.assertEqual(
            pathlib.Path(self.resolve("Textures" + chr(92) + "Character" + chr(92) + "Face.png")),
            expected,
        )

    def test_unique_basename_fallback(self):
        expected = self.write("Assets/Imported/CustomNormal.png")
        self.assertEqual(
            pathlib.Path(self.resolve("CustomNormal.png")),
            expected,
        )

    def test_ambiguous_basename_is_not_guessed(self):
        self.write("Textures/Character/Shared.png")
        self.write("Textures/Props/Shared.png")
        self.assertIsNone(self.resolve("Shared.png"))

    def test_exact_relative_path_disambiguates_duplicate_basenames(self):
        expected = self.write("Textures/Character/Shared.png")
        self.write("Textures/Props/Shared.png")
        self.assertEqual(
            pathlib.Path(self.resolve("Textures/Character/Shared.png")),
            expected,
        )

    def test_missing_asset_returns_none(self):
        self.assertIsNone(self.resolve("Textures/Missing.png"))


if __name__ == "__main__":
    unittest.main()
