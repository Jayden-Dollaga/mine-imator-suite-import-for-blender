"""Native animation data extraction for Mine-imator projects.

This module deliberately does not depend on bpy. It preserves authored source
keyframes and outgoing interpolation metadata so the Blender adapter can build
editable Actions without first sampling every frame.
"""

from dataclasses import dataclass
from typing import Any


INTERPOLATION_FIELDS = {
    "TRANSITION", "EASE_IN_X", "EASE_IN_Y", "EASE_OUT_X", "EASE_OUT_Y",
}


@dataclass(frozen=True)
class SourceKey:
    """One authored Mine-imator keyframe value and its outgoing interpolation."""
    frame: float
    value: Any
    transition: str
    ease_in_x: float = 1.0
    ease_in_y: float = 0.0
    ease_out_x: float = 0.0
    ease_out_y: float = 1.0


@dataclass(frozen=True)
class SourceTrack:
    """A single Mine-imator property track belonging to one timeline."""
    timeline_id: str
    timeline_name: str
    property_name: str
    keys: tuple[SourceKey, ...]


def _number(values, name, default):
    value = values.get(name, default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def extract_source_tracks(project):
    """Return authored property tracks without evaluating intermediate frames.

    Every keyframe stores a full value dictionary, so this function emits a
    property value at each authored key position. Transition metadata belongs
    to the segment leaving that key, matching Mine-imator's evaluator.
    """
    tracks = []
    for timeline in project.order:
        keyframes = getattr(timeline, "keyframes", ())
        if not keyframes:
            continue

        property_names = set()
        for keyframe in keyframes:
            property_names.update(keyframe.values.keys())
        property_names.difference_update(INTERPOLATION_FIELDS)

        for property_name in sorted(property_names):
            keys = []
            for keyframe in keyframes:
                values = keyframe.values
                keys.append(SourceKey(
                    frame=float(keyframe.position),
                    value=values.get(property_name),
                    transition=str(values.get("TRANSITION", "linear") or "linear").lower(),
                    ease_in_x=_number(values, "EASE_IN_X", 1.0),
                    ease_in_y=_number(values, "EASE_IN_Y", 0.0),
                    ease_out_x=_number(values, "EASE_OUT_X", 0.0),
                    ease_out_y=_number(values, "EASE_OUT_Y", 1.0),
                ))
            tracks.append(SourceTrack(
                timeline_id=str(timeline.id),
                timeline_name=str(timeline.name or timeline.type),
                property_name=property_name,
                keys=tuple(keys),
            ))
    return tuple(tracks)



def keyframe_at(timeline, frame, tolerance=1e-5):
    """Find an authored key at a frame, tolerating frame-rate round-trip noise.

    Blender frame coordinates can be fractional. Converting an authored output
    frame back to source time may produce e.g. 333.9999999997 instead of 334.
    Treat a sufficiently close coordinate as the authored key itself rather
    than accidentally selecting the preceding key.
    """
    from bisect import bisect_left

    keyframes = getattr(timeline, "keyframes", ()) if timeline is not None else ()
    ordered = sorted(keyframes, key=lambda key: float(key.position))
    positions = [float(key.position) for key in ordered]
    target = float(frame)
    index = bisect_left(positions, target)
    candidates = []
    if index < len(ordered):
        candidates.append(index)
    if index > 0:
        candidates.append(index - 1)
    if not candidates:
        return None
    nearest = min(candidates, key=lambda item: abs(positions[item] - target))
    return ordered[nearest] if abs(positions[nearest] - target) <= tolerance else None


def outgoing_transition_at(timeline, frame, tolerance=1e-5):
    """Return the transition leaving the authored key at or before frame.

    Snap to a nearby authored key first so floating-point frame conversion
    cannot make a key inherit the transition from its predecessor.
    """
    from bisect import bisect_right

    keyframes = getattr(timeline, "keyframes", ()) if timeline is not None else ()
    if not keyframes:
        return "linear"
    ordered = sorted(keyframes, key=lambda key: float(key.position))
    exact = keyframe_at(timeline, frame, tolerance=tolerance)
    if exact is not None:
        return exact.values.get("TRANSITION", "linear")
    positions = [float(key.position) for key in ordered]
    index = bisect_right(positions, float(frame)) - 1
    if index < 0:
        return "linear"
    return ordered[index].values.get("TRANSITION", "linear")



def simplify_sample_indices(samples, tolerance=1e-3, protected_frames=(), frame_tolerance=1e-5):
    """Return sample indices for a value-preserving piecewise-linear reduction.

    Samples are ordered (frame, value) pairs. Endpoints and protected authored
    frames are always retained. RDP reduction removes samples only when their
    deviation from the replacement linear segment is within tolerance.
    """
    samples = tuple((float(frame), float(value)) for frame, value in samples)
    count = len(samples)
    if count <= 2:
        return tuple(range(count))

    protected = tuple(float(frame) for frame in protected_frames)
    anchors = {0, count - 1}
    for index, (frame, _value) in enumerate(samples):
        if any(abs(frame - target) <= frame_tolerance for target in protected):
            anchors.add(index)

    ordered_anchors = sorted(anchors)
    keep = set(ordered_anchors)

    stack = [(left, right) for left, right in zip(ordered_anchors, ordered_anchors[1:])]
    while stack:
        left, right = stack.pop()
        if right <= left + 1:
            continue
        x0, y0 = samples[left]
        x1, y1 = samples[right]
        span = x1 - x0
        if span <= 0.0:
            continue
        worst_index = None
        worst_error = float(tolerance)
        for index in range(left + 1, right):
            x, y = samples[index]
            expected = y0 + (y1 - y0) * ((x - x0) / span)
            error = abs(y - expected)
            if error > worst_error:
                worst_error = error
                worst_index = index
        if worst_index is not None:
            keep.add(worst_index)
            stack.append((left, worst_index))
            stack.append((worst_index, right))

    return tuple(sorted(keep))


def timeline_tracks(project, timeline_id):
    """Return all authored property tracks for one timeline."""
    target = str(timeline_id)
    return tuple(track for track in extract_source_tracks(project)
                 if track.timeline_id == target)


# Blender's F-curve interpolation modes. The easing direction is stored
# separately on each keyframe point by Blender.
_EASING_FAMILIES = {
    "quad": "QUAD", "cubic": "CUBIC", "quart": "QUART",
    "quint": "QUINT", "sine": "SINE", "expo": "EXPO",
    "circ": "CIRC", "elastic": "ELASTIC", "back": "BACK",
    "bounce": "BOUNCE",
}


def blender_interpolation(transition):
    """Translate one Mine-imator outgoing transition to Blender F-curve settings.

    Returns (interpolation, easing). Unknown transitions safely fall back to
    linear. Custom Bezier is handled separately because it needs free handles.
    """
    from .mi_data import normalize_transition

    name = normalize_transition(transition)
    if name == "instant":
        return "CONSTANT", "AUTO"
    if name == "linear":
        return "LINEAR", "AUTO"
    if name == "bezier":
        return "BEZIER", "AUTO"
    for prefix, easing in (
        ("easeinout", "EASE_IN_OUT"),
        ("easein", "EASE_IN"),
        ("easeout", "EASE_OUT"),
    ):
        if name.startswith(prefix):
            family = name[len(prefix):]
            if family in _EASING_FAMILIES:
                return _EASING_FAMILIES[family], easing
    return "LINEAR", "AUTO"


def baked_interpolation(transition, authored_key=True):
    """Choose interpolation for an evaluator-baked sample.

    Only an authored key owns its outgoing transition. Intermediate evaluator
    samples already contain the evaluated source motion and must remain linear;
    applying CONSTANT to every sample in an instant segment turns inherited or
    otherwise changing motion into a frame-by-frame staircase.
    """
    from .mi_data import normalize_transition
    return (
        "CONSTANT"
        if authored_key and normalize_transition(transition) == "instant"
        else "LINEAR"
    )
