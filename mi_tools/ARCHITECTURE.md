# MI Tools architecture

MI Tools is a modular Blender add-on for importing, editing, animating, and rendering Mine-imator content while preserving Mine-imator semantics and editable Blender data.

## Reference projects and their roles

- [MMD Tools](https://github.com/MMD-Blender/blender_mmd_tools) is the product-design and workflow reference: dedicated panels, organized model/material workflows, motion tools, and clear operator boundaries.
- [Mine-Imator Community Build](https://github.com/Swooplezzz/Mine-Imator-Community-Build) is the behavioral reference for project formats, resources, animation, scene evaluation, and rendering.
- [Modelbench Community Build](https://github.com/Swooplezzz/Modelbench-Community-Build) is the modeling reference for `.mimodel` hierarchy, parts, shapes, transforms, textures, UVs, bend settings, visibility, and save/load behavior.

These projects are references, not code to copy wholesale. Reimplement useful workflows in MI Tools' own architecture, preserve attribution and license obligations for intentionally reused code/assets, and do not copy MMD branding or assets.

## Product principles

- **MI-native behavior:** Mine-imator and Modelbench define the meaning of project/model data. Blender is the host, not a reason to reinterpret those semantics.
- **MMD-inspired usability:** borrow interaction patterns, not identity or implementation assumptions.
- **Editable first:** retain meaningful hierarchy, geometry, materials, rigs, and animation.
- **Fidelity by default:** performance options must disclose trade-offs and never silently discard editable data.
- **Blender-independent core:** parsing, data models, and evaluation remain independent of `bpy` wherever practical.
- **Incremental migration:** preserve the current importer and regression tests while replacing pieces deliberately.

## Package structure

```text
mine-imator-suite-import-for-blender/
├── __init__.py                 # Existing Blender add-on entry point
├── mi_tools/
│   ├── __init__.py
│   ├── ARCHITECTURE.md
│   ├── core/                    # MI data, parsing, geometry, evaluation, shared math
│   ├── features/                 # High-level Model, Animation, Scene, Material workflows
│   └── blender/                  # Blender integration and presentation
│       ├── operators/
│       ├── panels/
│       ├── properties/
│       ├── materials/
│       └── performance/
├── tests/                        # Existing and new regression tests
├── docs/
└── [legacy root modules]         # Kept during migration
```

The three top-level layers have distinct responsibilities:

- `core/` owns Mine-imator data and behavior. It must not import Blender or `bpy`.
- `features/` composes core capabilities into user-facing MI workflows. It should not contain Blender UI code.
- `blender/` owns Blender operators, panels, properties, material construction, and performance integration.

Keep this structure intentionally shallow. Add a module when it has a real responsibility; do not create nested feature packages pre-emptively.

## Current migration boundary

The root-level modules remain the compatibility implementation:

- `mi_data.py`: project resources, templates, timelines, keyframes, and project evaluation.
- `mi_geometry.py`: model parts/shapes, geometry generation, and Mine-imator model semantics.
- `mi_animation.py`: animation track extraction, interpolation mapping, and baked-sample simplification.
- `mi_assets.py`: asset and project-resource discovery.
- `gm_math.py`: shared math primitives.

`mi_tools.core.legacy` exposes these modules through a stable package-facing facade. This is an adapter, not a copy or relocation. New code should depend on the facade; legacy implementation files move only after behavior is covered by tests.

## Development order

1. Establish the package boundary and prove the facade resolves to the existing implementation.
2. Build a documented, testable model-document representation from verified Modelbench serialization behavior.
3. Implement model editing operations in `features/` without Blender dependencies.
4. Connect those operations to Blender through `blender/`.
5. Add animation, scene, material, and performance workflows incrementally.

Every migration must preserve existing importer behavior and pass the regression suite before the legacy implementation is retired.
