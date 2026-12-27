---
name: simready-3d-assets
description: Manage, search, download (deduplicated), inspect, convert, and assemble 3D assets from the official NVIDIA SimReady Assets dataset (nvidia/simready-assets on Hugging Face) for Blender, Three.js, Unity, or Godot with physics, collisions, PBR materials, and CC-BY-4.0 attribution.
---

# NVIDIA SimReady 3D Assets Manager

Portable, agent-agnostic skill (works with **OpenAI Codex**, **Antigravity**, **Claude Code**, **Cursor**, or standalone CLI) for discovering, fetching, validating, converting, and assembling simulation-ready 3D assets from [`nvidia/simready-assets`](https://huggingface.co/datasets/nvidia/simready-assets) (3,285 OpenUSD assets, licensed under `CC-BY-4.0`).

## Prerequisites

Ensure Python 3.10+ and the 3D toolchain are installed:

```bash
pip install -r <SKILL_DIR>/requirements.txt
# or: pip install --user usd-core trimesh pygltflib numpy scipy pillow
```

Scripts live under `scripts/` inside this skill directory (resolve `<SKILL_DIR>` to the directory containing this `SKILL.md`).

---

## Workflow

### 1. Build or Query the Bilingual Search Index

Build/refresh the 3,285-asset taxonomy & search index (`data/simready_index.json` and `references/taxonomy.json`):

```bash
python3 <SKILL_DIR>/scripts/simready_catalog.py build
```

Search using natural language in **Spanish or English** with optional `--domain`, `--category`, or `--material` filters:

```bash
python3 <SKILL_DIR>/scripts/simready_catalog.py search "caja de plastico negra" --limit 5
python3 <SKILL_DIR>/scripts/simready_catalog.py search "tostadora cocina" --domain kitchen_and_food --limit 5
python3 <SKILL_DIR>/scripts/simready_catalog.py stats
```

Available domains: `kitchen_and_food`, `warehouse_and_logistics`, `tools_and_workshop`, `automotive_and_mechanical`, `furniture_and_decor`, `office_and_electronics`, `medical_and_lab`, `safety_and_cleaning`, `general_and_primitives`.

### 2. Deduplicated Smart Download

Download only required runtime USD, payloads, `Textures/`, and `.metadata/LICENSE.txt` (skipping duplicated `source_assets/` and thumbnails by default, saving >50% bandwidth). Deduplication is enforced via `<cache>/registry.json` using `asset_id` + NVIDIA `content_hash.sha256` + per-file size checks.

```bash
# By explicit asset IDs
python3 <SKILL_DIR>/scripts/simready_fetch.py \
  --assets storage_crate_plasticBlack_a01 appliance_toaster_a01 \
  --cache ./simready_cache

# By natural language query
python3 <SKILL_DIR>/scripts/simready_fetch.py \
  --query "palet madera almacen" --limit 2 --cache ./simready_cache

# Automatically from a project scene_spec.json
python3 <SKILL_DIR>/scripts/simready_fetch.py \
  --scene-spec scene_spec.json --cache ./simready_cache
```

Pass `--offline-cache` to skip remote hash checks when working offline with an already populated cache, or `--full` if simulator runnables/thumbnails are needed.

### 3. Inspect & Convert for Target Engine

Inspect exact OpenUSD dimensions (meters), `upAxis`, mesh counts, UVs, OmniPBR/UsdPreviewSurface materials, textures, physics (`RigidBodyAPI`, `CollisionAPI`, `MassAPI`, `PhysicsMaterialAPI`), and licensing:

```bash
python3 <SKILL_DIR>/scripts/simready_inspect_convert.py inspect \
  ./simready_cache/assets/storage_crate_plasticBlack_a01
```

Convert to **Three.js**, **Godot**, **Unity**, or **Blender** (see `references/engine_profiles.md` for axis/PBR details):

```bash
python3 <SKILL_DIR>/scripts/simready_inspect_convert.py convert \
  ./simready_cache/assets/storage_crate_plasticBlack_a01 \
  --target threejs \
  --out ./converted_assets \
  --max-tex-size 1024
```

Every converted `.glb` preserves ORM PBR textures (`R=Occlusion, G=Roughness, B=Metallic`), normal maps, albedo, grounded pivot (`min_y = 0`), and embeds `CC-BY-4.0` attribution inside the glTF `asset.copyright` & `asset.extras` headers.

### 4. Assemble Complete 3D Scene (Placement, Collisions, Materials, Attribution)

Author a declarative `scene_spec.json` using explicit `asset_id` or natural-language `query`:

```json
{
  "scene_name": "Warehouse_Staging_Demo",
  "objects": [
    {
      "name": "Pallet_Base",
      "query": "palet madera almacen",
      "body_type": "static",
      "placement": { "mode": "floor_static", "x": 0.0, "z": 0.0 }
    },
    {
      "name": "Crate_Top",
      "query": "caja de plastico negra",
      "body_type": "dynamic",
      "rotation_y_deg": 12,
      "placement": { "on_top_of": "Pallet_Base", "offset_x": 0.0, "offset_z": 0.0 }
    },
    {
      "name": "Toaster_Prop",
      "query": "tostadora cocina",
      "body_type": "dynamic",
      "rotation_y_deg": -25,
      "placement": { "mode": "floor", "x": 0.95, "z": 0.2 },
      "material_override": { "roughness_scale": 0.9 }
    }
  ]
}
```

Run the scene builder:

```bash
python3 <SKILL_DIR>/scripts/simready_scene_builder.py \
  --spec scene_spec.json \
  --target threejs \
  --out ./out_scene \
  --cache ./simready_cache \
  --max-tex-size 512 \
  --embed-glb
```

Generated deliverables in `--out`:
- `scene_manifest.json` — full transforms, AABB colliders, rigidbody physics, and provenance.
- `assets/*.glb` & `assets/*_report.json` — converted PBR models + inspection reports.
- `ATTRIBUTIONS.md` & `LICENSES/CC-BY-4.0.txt` — complete license & attribution records.
- Engine output: `index.html` (`threejs`), `scene.tscn` (`godot`), `SimReadySceneBuilder.cs` (`unity`), or `build_scene_blender.py` (`blender`).

---

## Verification Checklist

Before delivering any generated 3D scene:
1. Confirm zero duplicate downloads on a second run (`status == "cached_hit"`).
2. Confirm every placed object has positive non-zero dimensions, valid physics (`mass_kg > 0`, friction/restitution), and grounded/stacked `y` coordinates without sibling AABB overlap.
3. Confirm `ATTRIBUTIONS.md`, `LICENSES/CC-BY-4.0.txt`, and `.glb` `asset.copyright` all preserve `CC-BY-4.0` and the exact `package_id`.
