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

## Optional Mesh Optimization for Real-Time Games (Three.js / Deadfall)

NVIDIA SimReady props are simulation-grade meshes (often 10k–500k+ triangles, unwelded face-varying corners, 2K–4K textures). The optional **Meshoptimizer (`gltfpack`)** stage (`scripts/simready_optimize.py`, or `--optimize` in `convert` / `scene_builder`) prepares lightweight, high-fidelity `.glb` assets without modifying originals:

| Parameter | Recommended (Three.js / Deadfall) | Effect |
| :--- | :--- | :--- |
| `--reduce-percent` | `65` – `85` (default `70`) | Target polygon reduction while preserving silhouette |
| `--simplify-error` | `0.01` (1% geometric deviation) | Stops collapsing before complex props degrade visually |
| `--max-tex-size` / `--opt-max-tex-size` | `512` (props) – `1024` (hero props) | Caps texture resolution (reusing `resize_pil_image`) + deduplicates identical ORM/shared PNGs |
| `--crease-angle` | `60` degrees | Generates smooth vertex normals when absent so curved props avoid faceted low-poly shading |
| Default extensions | None (`-noq`, core glTF 2.0) | Loads out-of-the-box in stock Three.js `GLTFLoader`, Godot, Unity, and Blender |
| `--quantize` | Optional (`KHR_mesh_quantization`) | Smaller vertex buffers; natively supported in Three.js r112+ with zero extra decoder |
| `--meshopt-compress` | Optional (`EXT_meshopt_compression`) | Highest geometry compression; requires `loader.setMeshoptDecoder(MeshoptDecoder)` in Three.js |

## License & Attribution Compliance (CC-BY-4.0)

Every converted or optimized `.glb` and generated scene MUST preserve:
1. `asset.copyright` and `asset.extras` inside the `.glb` header (`package_id`, `content_hash`, `license`, `source_url`, plus `optimization` metadata when optimized).
2. `ATTRIBUTIONS.md` listing all assets used in the scene with direct Hugging Face links.
3. `LICENSES/CC-BY-4.0.txt` copied directly from the asset's `.metadata/LICENSE.txt`.
