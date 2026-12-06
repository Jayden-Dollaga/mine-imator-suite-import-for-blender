# Mine-imator source of truth

This importer targets Mine-imator project behavior, so the official Mine-imator source repository is the primary reference for interpreting serialized timeline values, camera behavior, and rendering effects.

## Canonical upstream

- Repository: https://github.com/StuffByDavid/Mine-imator
- Default branch: `master`
- Reference revision inspected for this document: [`eda12dd0db7cb5892fc068491c60259dba0aa154`](https://github.com/StuffByDavid/Mine-imator/commit/eda12dd0db7cb5892fc068491c60259dba0aa154)
- Upstream source is **not vendored** into this add-on. It is a large application repository; keeping a pinned upstream reference avoids copying unrelated application code and makes provenance clear.

When implementing or changing importer behavior, inspect the relevant upstream implementation at the pinned revision first. If the importer intentionally follows newer upstream behavior, update the revision and this document together.

## Camera and rendering reference points

The following files were verified in the upstream repository at the reference revision:

| Concern | Mine-imator source |
|---|---|
| Camera FOV timeline action | [`action_tl_frame_cam_fov`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/action_tl_frame_cam_fov/action_tl_frame_cam_fov.gml) |
| Camera shake timeline action | [`action_tl_frame_cam_shake`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/action_tl_frame_cam_shake/action_tl_frame_cam_shake.gml) |
| Camera transform, FOV and shake evaluation | [`render_update_camera`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/render_update_camera/render_update_camera.gml) |
| Bloom implementation | [`render_high_bloom`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/render_high_bloom/render_high_bloom.gml) |
| Distortion implementation | [`render_high_distort`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/render_high_distort/render_high_distort.gml) |
| Depth-of-field implementation | [`render_high_dof`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/render_high_dof/render_high_dof.gml) |
| Film-grain implementation | [`render_high_grain`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/render_high_grain/render_high_grain.gml) |
| Vignette implementation | [`render_high_vignette`](https://github.com/StuffByDavid/Mine-imator/blob/eda12dd0db7cb5892fc068491c60259dba0aa154/GmProject/scripts/render_high_vignette/render_high_vignette.gml) |

These are starting points, not a complete feature inventory. For any effect, follow its value definition, timeline serialization, evaluation, render/update path, and shader implementation before translating it. The action scripts alone describe editor operations and are not sufficient to reproduce rendering behavior.

## Importer implementation rules

1. Treat Mine-imator's source behavior as the semantic reference; do not infer meaning from property names alone.
2. Trace each serialized property from its value identifier and default through timeline key evaluation to the final camera/render calculation.
3. Preserve source keyframe timing and interpolation when creating editable Blender F-curves.
4. Prefer native Blender camera properties and compositor nodes where they are behaviorally equivalent.
5. When Blender cannot reproduce the effect exactly, use a documented approximation and retain the original Mine-imator values as custom properties for later editing.
6. Do not silently discard unsupported effects. Include them in the import report with their source property names.
7. Keep camera cuts, per-camera effects, and global/project render effects distinct. Effects must follow the active Mine-imator camera and switch correctly at camera cuts.
8. Add regression fixtures for representative projects and compare rendered frames against Mine-imator output where possible.

## Compatibility note

The upstream repository is actively developed. A project may have been authored in an older Mine-imator version while being opened by a newer one. Record the project format/version and the upstream reference revision used during importer work. If behavior differs by project format or Mine-imator release, handle it explicitly rather than assuming the current `master` implementation applies to every legacy project.
