# simready-3d-assets

Skill genérica y reutilizable (compatible con **OpenAI Codex**, **Antigravity**, **Claude Code**, **Cursor** o uso directo por CLI) para buscar, descargar sin duplicados, inspeccionar, convertir y ensamblar recursos 3D oficiales del dataset **[`nvidia/simready-assets`](https://huggingface.co/datasets/nvidia/simready-assets)** (3.285 activos OpenUSD bajo licencia `CC-BY-4.0`).

---

## Qué incluye

- **`SKILL.md`** — Definición estándar e independiente del agente (Agent Skills) con el flujo completo de trabajo.
- **`scripts/simready_catalog.py`** — Clasificación en 9 dominios e índice de búsqueda en lenguaje natural (**español / inglés**, BM25 + expansión de sinónimos).
- **`scripts/simready_fetch.py`** — Descarga inteligente y deduplicada por `asset_id` + `content_hash.sha256` (omite por defecto `source_assets/` y miniaturas duplicadas, conservando siempre `.metadata/LICENSE.txt`).
- **`scripts/simready_inspect_convert.py`** — Inspección real con **OpenUSD (`pxr`)** de dimensiones (m), mallas, UVs, materiales PBR (OmniPBR / `UsdPreviewSurface`), texturas (Albedo, Normal, ORM) y física (`UsdPhysics`), más conversión a `.glb` (glTF 2.0) con atribución `CC-BY-4.0` incrustada en la cabecera binaria.
- **`scripts/simready_scene_builder.py`** — Ensamblado automático desde un `scene_spec.json` declarativo: colocación en suelo (`y=0`) o apilada (`on_top_of`), prevención de solapamientos AABB, colisionadores, cuerpos rígidos, adaptación de materiales y generación de `ATTRIBUTIONS.md` + `LICENSES/CC-BY-4.0.txt`.
- **`data/simready_index.json`** — Índice preconstruido de los **3.285 activos**.
- **`references/`** — Taxonomía (`taxonomy.json`) y perfiles de conversión por motor (`engine_profiles.md`).
- **`examples/scene_spec.json`** — Escena de ejemplo lista para ejecutar.

---

## Instalación y uso con distintos agentes

Este repositorio no depende de ningún cliente concreto. Puedes instalarlo donde tu agente descubra skills:

- **OpenAI Codex:** copia o enlaza esta carpeta en `~/.codex/skills/simready-3d-assets` (o en `.agents/skills/simready-3d-assets` dentro de tu proyecto).
- **Antigravity:** copia o enlaza esta carpeta en `~/.gemini/config/skills/simready-3d-assets` (o en `.agents/skills/simready-3d-assets` dentro de tu proyecto).
- **Claude Code / Cursor / otros agentes compatibles con `SKILL.md`:** añádela en el directorio de skills del proyecto o referencia directamente `SKILL.md` en tu `AGENTS.md` / prompt.
- **Uso directo por CLI:** no requiere ningún agente.

### Dependencias

```bash
pip install -r requirements.txt
```

---

## Inicio rápido

```bash
# 1. Buscar recursos en lenguaje natural (ES/EN)
python3 scripts/simready_catalog.py search "caja de plastico negra" --limit 5
python3 scripts/simready_catalog.py search "tostadora cocina" --domain kitchen_and_food

# 2. Descargar sin duplicados desde un scene_spec.json
python3 scripts/simready_fetch.py --scene-spec examples/scene_spec.json --cache ./simready_cache

# 3. Construir escena completa para Three.js, Godot, Unity o Blender
python3 scripts/simready_scene_builder.py \
  --spec examples/scene_spec.json \
  --target threejs \
  --out ./out_scene \
  --cache ./simready_cache \
  --max-tex-size 512 \
  --embed-glb
```

Sustituye `--target threejs` por `godot`, `unity` o `blender`:

| Motor | Salida generada |
| :--- | :--- |
| `threejs` | `assets/*.glb` + `scene_manifest.json` + visor interactivo autónomo `index.html` |
| `godot` | `assets/*.glb` + `scene.tscn` (`RigidBody3D`/`StaticBody3D`, `CollisionShape3D`, `PhysicsMaterial`) |
| `unity` | `assets/*.glb` + `SimReadySceneBuilder.cs` (Editor script con `Rigidbody`, `BoxCollider`, `PhysicsMaterial`) |
| `blender` | `assets/*.glb` + `build_scene_blender.py` (RigidBody activo/pasivo, masa, fricción y restitución) |

Todas las salidas incluyen `ATTRIBUTIONS.md`, `LICENSES/CC-BY-4.0.txt` y los metadatos `CC-BY-4.0` incrustados dentro de cada `.glb`.

---

## Licencia

- Código y documentación de esta skill: **MIT** (`LICENSE`).
- Activos 3D descargados de [`nvidia/simready-assets`](https://huggingface.co/datasets/nvidia/simready-assets): **CC-BY-4.0** (NVIDIA).
