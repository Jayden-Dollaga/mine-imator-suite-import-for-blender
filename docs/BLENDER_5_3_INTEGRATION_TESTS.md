# Blender 5.3 Integration Verification

This procedure verifies MI Tools inside the actual Blender 5.3 runtime.
The Python CI suite uses mocked `bpy` and `mathutils`; passing it does not replace
these runtime and visual checks.

## Test environment record

Record Blender version (must be 5.3.x), OS/GPU, MI Tools branch and commit SHA,
Mine-imator source version, source filenames, and whether referenced textures
are present or intentionally missing.

## 1. Add-on loading and standalone model

1. Install the repository as a Blender add-on and enable it.
2. Confirm there are no registration errors in the system console.
3. Open a representative `.mimodel` through **MI Tools → MI Model Tools**.
4. Confirm the root Empty, nested part Empties, and shape Mesh objects appear.
5. Confirm the Outliner hierarchy matches the source model.
6. Run Rebuild/Refresh and confirm it does not duplicate objects.

## 2. Geometry and transforms

Test a block, flat plane, 3D plane, and bendable part.

- Compare dimensions and orientation against Mine-imator.
- Change part position and rotation; verify children follow the hierarchy.
- Change shape dimensions, position, rotation, and UV; verify the mesh updates.
- Add, rename, reparent, and delete parts and shapes.
- Test part and shape visibility.
- Confirm deleted objects and orphan meshes are cleaned up.

## 3. Materials

Use source models that exercise:

- Untinted texture and color multiply/tint.
- Non-zero additive color and color-mix percentage.
- Partial material alpha and texture alpha.
- Emission and backface hiding/culling.
- Roughness, metallic, and subsurface values where present.

Inspect Material Preview and a rendered frame. Compare with Mine-imator using
the same textures and equivalent lighting. Record mismatches; do not modify
source values merely to hide them.

## 4. Missing-texture 3D plane

1. Copy a 3D-plane model and temporarily move its texture outside the asset path.
2. Open the copied model.
3. Confirm the shape remains a 3D shell rather than flattening.
4. Note the expected limitation: without alpha data, the fallback treats the
   texture as fully opaque, so the original transparent silhouette is unknown.
5. Restore the texture and confirm the alpha-derived silhouette returns.

## 5. Performance controls

Run the same representative project under High Fidelity, Balanced, and Fast
Viewport. Verify the documented trade-offs: hidden content may be skipped in
Balanced/Fast Viewport, and editor bend subdivision is simplified in Fast
Viewport. Test material caching and deferred dependency-graph behavior
individually. Confirm performance presets do not change saved `.mimodel` JSON.

Compare curve tolerance 0.0 against the selected preset tolerance. Verify
authored keyframes remain pinned and the motion path remains within tolerance.

## 6. Save/reopen round trip

1. Save edits to a new `.mimodel`.
2. Clear or close the editing session and reopen the saved file.
3. Compare hierarchy, transforms, shapes, bends, texture overrides, and UVs.
4. Confirm unknown source JSON fields remain present.

## 7. Project integration

Import a `.miproject` that references a custom `.mimodel`, then import that
same `.mimodel` standalone. Compare geometry, materials, and transforms.
Investigate differences before treating both import paths as equivalent.

## Results

For every check, record **Pass**, **Fail**, or **Not tested**, with screenshots
or console tracebacks for failures. Object creation and passing unit tests alone
do not establish visual fidelity.
