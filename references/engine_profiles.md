# Target Engine Profiles — NVIDIA SimReady Assets

NVIDIA SimReady Assets (`nvidia/simready-assets`) are authored in **OpenUSD** with:
- **Units:** `metersPerUnit = 1.0` (meters)
- **Up Axis:** `Z-up` (most props)
- **Materials:** `OmniPBR.mdl` + `UsdPreviewSurface` with PBR textures:
  - Albedo / Base Color (`_a`, `_alb`) — sRGB
  - Normal Map (`_n`, `_nor`) — linear tangent space
  - ORM (`_orm`) — **R = Occlusion, G = Roughness, B = Metallic** (exact match with glTF 2.0!)
- **Physics:** `UsdPhysics` (`PhysicsRigidBodyAPI`, `PhysicsCollisionAPI`, `PhysicsMassAPI`, `PhysicsMaterialAPI`)

## Engine Conversion Matrix

| Engine | Target Format | Up Axis | Pivot Grounding | Max Texture (Default) | Physics & Scene Output |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Three.js** | `.glb` (glTF 2.0 binary) | Y-up (`-90° X`) | `min_y = 0`, centered X/Z | `1024px` (web-ready) | `scene_manifest.json` + standalone `index.html` viewer (PBR, shadows, collider wireframes) |
| **Godot 4** | `.glb` + `.tscn` | Y-up (`-90° X`) | `min_y = 0`, centered X/Z | `2048px` | `scene.tscn` & per-asset `.tscn` with `RigidBody3D`/`StaticBody3D`, `CollisionShape3D`, `PhysicsMaterial` |
| **Unity** | `.glb` + C# Editor script | Y-up (`-90° X`) | `min_y = 0`, centered X/Z | `2048px` | `SimReadySceneBuilder.cs` + `*_unity.json` (`Rigidbody`, `BoxCollider`, `PhysicsMaterial`) |
| **Blender** | `.glb` (or native `.usd`) + `.py` | Z-up (glTF importer auto-converts Y→Z) | `min_z = 0`, centered X/Y | `2048px` | `build_scene_blender.py` & per-asset `import_*_blender.py` (RigidBody active/passive, mass, friction, restitution) |

## License & Attribution Compliance (CC-BY-4.0)

Every converted `.glb` and generated scene MUST preserve:
1. `asset.copyright` and `asset.extras` inside the `.glb` header (`package_id`, `content_hash`, `license`, `source_url`).
2. `ATTRIBUTIONS.md` listing all assets used in the scene with direct Hugging Face links.
3. `LICENSES/CC-BY-4.0.txt` copied directly from the asset's `.metadata/LICENSE.txt`.
