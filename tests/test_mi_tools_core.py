"""Tests for the MI Tools package boundary.

Run with: python -m unittest discover -s tests -v
"""

import importlib
import pathlib
import sys
import types
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_tools_test_package"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PACKAGE, package)


class CoreFacadeTests(unittest.TestCase):
    def test_core_facade_reuses_legacy_modules(self):
        core = importlib.import_module(PACKAGE + ".mi_tools.core")
        for public_name, legacy_name in (
            ("project_data", "mi_data"),
            ("model_geometry", "mi_geometry"),
            ("animation", "mi_animation"),
            ("assets", "mi_assets"),
            ("math3d", "gm_math"),
        ):
            with self.subTest(module=public_name):
                exposed = getattr(core, public_name)
                existing = importlib.import_module(PACKAGE + "." + legacy_name)
                self.assertIs(exposed, existing)

    def test_core_facade_does_not_require_blender(self):
        core = importlib.import_module(PACKAGE + ".mi_tools.core")
        self.assertTrue(callable(core.project_data.evaluate))
        self.assertTrue(hasattr(core.model_geometry, "ModelPart"))
        self.assertTrue(hasattr(core.model_geometry, "ModelShape"))


if __name__ == "__main__":
    unittest.main()
