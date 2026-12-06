"""Regression tests for Mine-imator timeline interpolation.

Run from the repository root with:
    python -m unittest discover -s tests -v
"""
import importlib
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_bridge_test_package"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules.setdefault(PACKAGE, package)
mi_data = importlib.import_module(PACKAGE + ".mi_data")


class TransitionNormalizationTests(unittest.TestCase):

    def test_standalone_model_wrapper_rejects_non_object_root(self):
        with self.assertRaisesRegex(ValueError, "root must be a JSON object"):
            mi_data._mimodel_as_project("broken.mimodel", [])

    def test_ui_labels_and_legacy_spellings_normalize(self):
        cases = {
            "Ease In Quad": "easeinquad",
            "ease_in_quad": "easeinquad",
            "Ease In & Out Sine": "easeinoutsine",
            "E_TRANSITION_EASE_OUT_BACK": "easeoutback",
            "Bezier": "bezier",
            None: "linear",
            "": "linear",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(mi_data.normalize_transition(source), expected)

    def test_all_named_easing_families_are_recognized(self):
        families = ("quad", "cubic", "quart", "quint", "sine", "expo",
                    "circ", "elastic", "back", "bounce")
        for family in families:
            for mode in ("in", "out", "inout"):
                name = "ease" + mode + family
                with self.subTest(name=name):
                    self.assertNotEqual(mi_data.ease(name, 0.37), 0.37)

    def test_label_and_compact_id_produce_same_easing(self):
        pairs = (
            ("Ease In Quad", "easeinquad"),
            ("Ease Out Cubic", "easeoutcubic"),
            ("Ease In & Out Sine", "easeinoutsine"),
            ("Ease Out Back", "easeoutback"),
        )
        for label, compact in pairs:
            with self.subTest(label=label):
                self.assertAlmostEqual(mi_data.ease(label, 0.37),
                                       mi_data.ease(compact, 0.37), places=12)

    def test_timeline_uses_normalized_transition(self):
        timeline = mi_data.Timeline({
            "id": "test",
            "type": "shape",
            "keyframes": {
                "0": {"POS_X": 0.0, "TRANSITION": "Ease In Quad"},
                "10": {"POS_X": 10.0, "TRANSITION": "linear"},
            },
        }, 34)
        self.assertAlmostEqual(timeline.values_at(5)["POS_X"], 2.5, places=7)

    def test_fractional_keyframe_positions_are_preserved(self):
        timeline = mi_data.Timeline({
            "id": "fractional",
            "type": "shape",
            "keyframes": {
                "0.25": {"POS_X": 1.0},
                "2.75": {"POS_X": 5.0},
            },
        }, 34)
        self.assertEqual(timeline.keyframe_positions(), [0.25, 2.75])
        self.assertAlmostEqual(timeline.values_at(1.5)["POS_X"], 3.0, places=7)

    def test_keyframes_are_sorted_numerically_not_by_json_string_order(self):
        timeline = mi_data.Timeline({
            "id": "unordered",
            "type": "shape",
            "keyframes": {
                "100": {"POS_X": 100.0, "TRANSITION": "instant"},
                "20": {"POS_X": 20.0, "TRANSITION": "instant"},
                "3": {"POS_X": 3.0, "TRANSITION": "instant"},
            },
        }, 34)
        self.assertEqual(timeline.keyframe_positions(), [3.0, 20.0, 100.0])
        self.assertEqual(timeline.values_at(10.0)["POS_X"], 3.0)
        self.assertEqual(timeline.values_at(20.0)["POS_X"], 20.0)

    def test_non_finite_keyframe_positions_are_ignored(self):
        timeline = mi_data.Timeline({
            "id": "invalid",
            "type": "shape",
            "keyframes": {
                "nan": {"POS_X": 1.0},
                "inf": {"POS_X": 2.0},
                "1.5": {"POS_X": 3.0},
            },
        }, 34)
        self.assertEqual(timeline.keyframe_positions(), [1.5])

    def test_text_and_texture_properties_switch_instead_of_interpolating(self):
        timeline = mi_data.Timeline({
            "id": "stepped",
            "type": "text",
            "keyframes": {
                "0": {"TEXT": "First", "TEXTURE_OBJ": "texture_a", "RGB_MUL": "000000"},
                "10": {"TEXT": "Second", "TEXTURE_OBJ": "texture_b", "RGB_MUL": "FFFFFF"},
            },
        }, 34)
        middle = timeline.values_at(5)
        self.assertEqual(middle["TEXT"], "First")
        self.assertEqual(middle["TEXTURE_OBJ"], "texture_a")
        self.assertAlmostEqual(middle["RGB_MUL"][0], 0.5, places=7)

    def test_shamer_style_consecutive_instant_keys_hold_until_exact_next_frame(self):
        # Mirrors the one-frame instant-movement sequence in Shamer Animation.
        timeline = mi_data.Timeline({
            "id": "shamer-instant-sequence",
            "type": "text",
            "keyframes": {
                "333": {"POS_Z": 6.14491, "TRANSITION": "instant"},
                "334": {"POS_Z": 4.91207, "TRANSITION": "instant"},
                "335": {"POS_Z": 3.66895, "TRANSITION": "instant"},
                "336": {"POS_Z": 2.45127, "TRANSITION": "instant"},
            },
        }, 34)
        self.assertAlmostEqual(timeline.values_at(333.5)["POS_Z"], 6.14491)
        self.assertAlmostEqual(timeline.values_at(333.999999)["POS_Z"], 6.14491)
        self.assertAlmostEqual(timeline.values_at(334.0)["POS_Z"], 4.91207)
        self.assertAlmostEqual(timeline.values_at(334.5)["POS_Z"], 4.91207)
        self.assertAlmostEqual(timeline.values_at(335.0)["POS_Z"], 3.66895)

    def test_bezier_endpoints(self):
        self.assertEqual(mi_data.ease_bezier(0.0, 1.0, 0.0, 0.0, 1.0), 0.0)
        self.assertEqual(mi_data.ease_bezier(1.0, 1.0, 0.0, 0.0, 1.0), 1.0)


if __name__ == "__main__":
    unittest.main()
