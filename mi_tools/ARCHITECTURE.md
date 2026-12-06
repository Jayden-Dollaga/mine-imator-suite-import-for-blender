# MI Tools architecture

MI Tools is a modular Blender add-on for importing, editing, animating, and rendering Mine-imator content while preserving Mine-imator semantics and editable Blender data.

## Reference projects and their roles

- [MMD Tools](https://github.com/MMD-Blender/blender_mmd_tools) is the product-design and workflow reference: a focused add-on experience with dedicated panels, model/material workflows, motion tools, and well-separated operations.
- [Mine-Imator Community Build](https://github.com/Swooplezzz/Mine-Imator-Community-Build) is a behavioral reference for Mine-imator projects, animation, scene evaluation, resources, and rendering behavior.
- [Modelbench Community Build](https://github.com/Swooplezzz/Modelbench-Community-Build) is the reference for the model-authoring workflow and `.mimodel` structure: hierarchical parts, shapes, textures, UVs, transforms, bend settings, visibility, and model saving/loading.

These projects are references, not code to copy wholesale. Reimplement the useful workflows in MI Tools' own architecture, preserve attribution and license obligations for any code or assets that are intentionally reused, and do not copy MMD branding or assets.

## Product principles

- **MI-native behavior:** Mine-imator and Modelbench define what project/model data means. Blender is the host and rendering/editing environment, not a reason to reinterpret those semantics.
- **MMD-inspired usability:** borrow high-level interaction patterns such as dedicated panels, organized model controls, material tools, and animation workflows. Build an original MI-focused interface.
- **Editable first:** retain meaningful object hierarchy, geometry, materials, rigs, and animation wherever possible.
- **Fidelity by default:** performance modes are explicit and must not silently discard editable geometry, rigs, or animation.
- **Blender-independent core:** parsing, data models, and evaluation should remain independent of bpy wherever practical.
- **Incremental migration:** protect existing importer behavior and regression tests while moving code into the package in small steps.

## Feature areas

- **Model Tools:** import and edit `.mimodel` files; create/manage parts and shapes; preserve parent hierarchy, transforms, bend data, texture inheritance, UVs, and model metadata.
- **Animation Tools:** import and edit `.miproject` animation; preserve keyframes, interpolation, transitions, parenting, and MI-specific motion behavior.
- **Materials & Rendering:** translate MI texture, color, alpha/blend, emissive, lighting, camera, and render properties as faithfully as Blender allows.
- **Scene Tools:** manage imported project resources, cameras, lights, collections, and scene organization.
- **Performance Tools:** optional optimizations for import, viewport, playback, and rendering, with clear fidelity trade-offs.
- **Interchange:** investigate export and round-trip workflows only after the data model and loss boundaries are understood.

## Package layout

- `core/`: project/model parsing, geometry, animation evaluation, assets, and shared math.
- `features/models/`: model editing and Modelbench-compatible workflows.
- `features/animation/`: MI animation and timeline workflows.
- `features/scenes/`: project/scene organization.
- `features/materials/`: MI material semantics and conversion.
- `blender/`: Blender API integration and scene construction.
- `blender/operators/`: import, conversion, editing, and utility operators.
- `blender/panels/`: dedicated MI Tools UI.
- `blender/properties/`: add-on settings and scene/object metadata.
- `blender/performance/`: opt-in performance controls.

## Migration strategy

The current root-level modules remain in place initially. They are the proven compatibility implementation. Code will move into this package in small, tested steps, with import paths and Blender registration updated deliberately rather than through a risky bulk move. New model-editing features should be based on a documented MI model data structure rather than hard-coded assumptions in Blender operators.
