"""Tests for authored Mine-imator animation-track extraction."""
import importlib
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = "_mi_bridge_test_package"
package = sys.modules.get(PACKAGE)
if package is None:
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(ROOT)]
    sys.modules[PACKAGE] = package

mi_animation = importlib.import_module(PACKAGE + ".mi_animation")


class FakeKeyframe:
    def __init__(self, position, values):
        self.position = position
        self.values = values


class FakeTimeline:
    id = "timeline-1"
    name = "Animated cube"
    type = "cube"

    def __init__(self):
        self.keyframes = [
            FakeKeyframe(0, {
                "POS_X": 0.0, "POS_Y": 1.0, "TRANSITION": "Ease In Quad",
                "EASE_IN_X": 0.8, "EASE_IN_Y": 0.1,
                "EASE_OUT_X": 0.2, "EASE_OUT_Y": 0.9,
            }),
            FakeKeyframe(12, {
                "POS_X": 10.0, "POS_Y": 3.0, "TRANSITION": "linear",
            }),
        ]


class FakeProject:
    order = [FakeTimeline()]


class SourceTrackTests(unittest.TestCase):
    def test_extracts_authored_positions_not_intermediate_samples(self):
        tracks = mi_animation.extract_source_tracks(FakeProject())
        x_track = next(t for t in tracks if t.property_name == "POS_X")
        self.assertEqual([k.frame for k in x_track.keys], [0, 12])
        self.assertEqual([k.value for k in x_track.keys], [0.0, 10.0])

    def test_preserves_outgoing_transition_and_bezier_handles(self):
        tracks = mi_animation.extract_source_tracks(FakeProject())
        x_track = next(t for t in tracks if t.property_name == "POS_X")
        first = x_track.keys[0]
        self.assertEqual(first.transition, "ease in quad")
        self.assertAlmostEqual(first.ease_in_x, 0.8)
        self.assertAlmostEqual(first.ease_in_y, 0.1)
        self.assertAlmostEqual(first.ease_out_x, 0.2)
        self.assertAlmostEqual(first.ease_out_y, 0.9)

    def test_source_track_keeps_fractional_keyframe_positions(self):
        timeline = FakeTimeline()
        timeline.keyframes = [
            FakeKeyframe(0.25, {"POS_X": 1.0}),
            FakeKeyframe(2.75, {"POS_X": 5.0}),
        ]
        project = type("FractionalProject", (), {"order": [timeline]})()
        track = next(t for t in mi_animation.extract_source_tracks(project)
                     if t.property_name == "POS_X")
        self.assertEqual([key.frame for key in track.keys], [0.25, 2.75])

    def test_interpolation_metadata_is_not_emitted_as_property_tracks(self):
        tracks = mi_animation.extract_source_tracks(FakeProject())
        names = {t.property_name for t in tracks}
        self.assertNotIn("TRANSITION", names)
        self.assertNotIn("EASE_IN_X", names)
        self.assertIn("POS_X", names)
        self.assertIn("POS_Y", names)

    def test_can_filter_tracks_by_timeline(self):
        tracks = mi_animation.timeline_tracks(FakeProject(), "timeline-1")
        self.assertTrue(tracks)
        self.assertTrue(all(t.timeline_id == "timeline-1" for t in tracks))
        self.assertEqual(mi_animation.timeline_tracks(FakeProject(), "missing"), ())

    def test_baked_instant_transition_is_constant(self):
        self.assertEqual(mi_animation.baked_interpolation("instant"), "CONSTANT")
        self.assertEqual(mi_animation.baked_interpolation("eTransitionInstant"), "CONSTANT")
        self.assertEqual(mi_animation.baked_interpolation("instant", authored_key=False), "LINEAR")
        self.assertEqual(mi_animation.baked_interpolation("linear"), "LINEAR")
        self.assertEqual(mi_animation.baked_interpolation("easeInOutQuad"), "LINEAR")
        self.assertEqual(mi_animation.baked_interpolation("Bezier"), "LINEAR")

    def test_transition_lookup_snaps_float_round_trip_to_authored_key(self):
        timeline = FakeTimeline()
        timeline.keyframes = [
            FakeKeyframe(0, {"POS_X": 0.0, "TRANSITION": "instant"}),
            FakeKeyframe(12, {"POS_X": 10.0, "TRANSITION": "easeOutQuad"}),
        ]
        self.assertEqual(
            mi_animation.outgoing_transition_at(timeline, 11.9999999997),
            "easeOutQuad",
        )
        self.assertEqual(
            mi_animation.outgoing_transition_at(timeline, 12.0000000002),
            "easeOutQuad",
        )
        self.assertEqual(
            mi_animation.outgoing_transition_at(timeline, 11.5),
            "instant",
        )

    def test_transition_lookup_is_chronological_even_if_input_is_not(self):
        timeline = FakeTimeline()
        timeline.keyframes = [
            FakeKeyframe(12, {"POS_X": 10.0, "TRANSITION": "easeOutQuad"}),
            FakeKeyframe(0, {"POS_X": 0.0, "TRANSITION": "instant"}),
        ]
        self.assertEqual(
            mi_animation.outgoing_transition_at(timeline, 12.0),
            "easeOutQuad",
        )
        self.assertEqual(
            mi_animation.outgoing_transition_at(timeline, 6.0),
            "instant",
        )


    def test_sample_reduction_keeps_authored_keys_and_linear_shape(self):
        samples = [(float(frame), float(frame) * 2.0) for frame in range(101)]
        kept = mi_animation.simplify_sample_indices(
            samples, tolerance=1e-4, protected_frames=(25, 75)
        )
        self.assertEqual([samples[index][0] for index in kept], [0.0, 25.0, 75.0, 100.0])

    def test_sample_reduction_retains_curvature_within_tolerance(self):
        samples = [(float(frame), float(frame * frame)) for frame in range(11)]
        kept = mi_animation.simplify_sample_indices(samples, tolerance=0.1)
        self.assertGreater(len(kept), 2)
        self.assertEqual(kept[0], 0)
        self.assertEqual(kept[-1], 10)

    def test_sample_reduction_keeps_duplicate_or_flat_values_safely(self):
        samples = [(0.0, 2.0), (1.0, 2.0), (2.0, 2.0), (3.0, 2.0)]
        self.assertEqual(
            mi_animation.simplify_sample_indices(samples, tolerance=0.0),
            (0, 3),
        )

    def test_named_transitions_map_to_native_blender_easing(self):
        cases = {
            "linear": ("LINEAR", "AUTO"),
            "instant": ("CONSTANT", "AUTO"),
            "Ease In Quad": ("QUAD", "EASE_IN"),
            "Ease Out Cubic": ("CUBIC", "EASE_OUT"),
            "Ease In & Out Sine": ("SINE", "EASE_IN_OUT"),
            "Ease In Elastic": ("ELASTIC", "EASE_IN"),
            "Ease Out Bounce": ("BOUNCE", "EASE_OUT"),
            "Bezier": ("BEZIER", "AUTO"),
            "unrecognized": ("LINEAR", "AUTO"),
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(mi_animation.blender_interpolation(source), expected)


if __name__ == "__main__":
    unittest.main()
