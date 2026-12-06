# MI Tools architecture

MI Tools is being developed as a modular Blender add-on for Mine-imator projects and models.

## Design rules

- Mine-imator behavior and source data are the compatibility reference.
- Parsing and evaluation should remain independent of Blender wherever practical.
- Blender integration lives in a separate layer: operators, panels, properties, materials, and performance controls.
- Fidelity is the default. Performance options must be explicit and must not silently discard editable geometry, rigs, or animation.
- Existing importer behavior and regression tests remain protected during migration.

## Package layout

- `core/`: project/model parsing, geometry, animation evaluation, assets, and shared math.
- `blender/`: Blender API integration and scene construction.
- `blender/operators/`: import, conversion, editing, and utility operators.
- `blender/panels/`: dedicated MI Tools UI.
- `blender/properties/`: add-on settings and scene/object metadata.
- `blender/materials/`: material and shader translation.
- `blender/performance/`: opt-in import, viewport, playback, and render optimizations.
- `features/`: user-facing model, animation, scene, and workflow features.

## Migration strategy

The current root-level modules remain in place initially. They are the proven compatibility implementation. Code will move into this package in small, tested steps, with import paths and Blender registration updated deliberately rather than through a risky bulk move.
