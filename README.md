# simready-3d-assets

Skill genérica y reutilizable (compatible con **OpenAI Codex**, **Antigravity**, **Claude Code**, **Cursor** o uso directo por CLI) para buscar, descargar sin duplicados, inspeccionar, convertir y ensamblar recursos 3D oficiales del dataset **[`nvidia/simready-assets`](https://huggingface.co/datasets/nvidia/simready-assets)** (3.285 activos OpenUSD bajo licencia `CC-BY-4.0`).

---

## Qué incluye

- **`SKILL.md`** — Definición estándar e independiente del agente (Agent Skills) con el flujo completo de trabajo.
- **`scripts/simready_catalog.py`** — Clasificación en 9 dominios e índice de búsqueda en lenguaje natural (**español / inglés**, BM25 + expansión de sinónimos).
- **`scripts/simready_fetch.py`** — Descarga inteligente y deduplicada por `asset_id` + `content_hash.sha256` (omite por defecto `source_assets/` y miniaturas duplicadas, conservando siempre `.metadata/LICENSE.txt`).
- **`scripts/simready_inspect_convert.py`** — Inspección real con **OpenUSD (`pxr`)** de dimensiones (m), mallas, UVs, materiales PBR (OmniPBR / `UsdPreviewSurface`), texturas (Albedo, Normal, ORM) y física (`UsdPhysics`), más conversión a `.glb` (glTF 2.0) con atribución `CC-BY-4.0` incrustada en la cabecera binaria y etapa opcional `--optimize`.
- **`scripts/simready_optimize.py`** — Etapa opcional de optimización no destructiva de modelos `.glb` basada en **Meshoptimizer (`gltfpack`)** para videojuegos 3D en Three.js (como Deadfall): reducción porcentual configurable de triángulos conservando silueta, UVs, materiales y normales suaves; límite de resolución máxima de texturas reutilizando `resize_pil_image` y deduplicación de imágenes incrustadas; métricas antes/después en JSON y visor comparador visual interactivo en Three.js (`compare.html`).
- **`scripts/simready_scene_builder.py`** — Ensamblado automático desde un `scene_spec.json` declarativo: colocación en suelo (`y=0`) o apilada (`on_top_of`), prevención de solapamientos AABB, colisionadores, cuerpos rígidos, adaptación de materiales, optimización opcional (`--optimize`) y generación de `ATTRIBUTIONS.md` + `LICENSES/CC-BY-4.0.txt`.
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

Para la etapa opcional de optimización (`scripts/simready_optimize.py` o `--optimize`), se utiliza **Meshoptimizer (`gltfpack`)**, gratis y automatizable:
- Si el binario nativo `gltfpack` está en el `PATH`, se ejecuta directamente.
- En caso contrario, se invoca automáticamente vía `npx --yes gltfpack` (requiere Node.js/npm, habitual en cualquier proyecto Three.js, sin dependencias Python adicionales).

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

# 4. (Opcional) Convertir y optimizar un modelo para Three.js sin modificar el original
python3 scripts/simready_inspect_convert.py convert \
  ./simready_cache/assets/drum_steel_a01 \
  --target threejs \
  --out ./converted_assets \
  --max-tex-size 512 \
  --optimize \
  --reduce-percent 75 \
  --compare-html

# 5. (Opcional) Optimizar o comparar archivos GLB ya exportados
python3 scripts/simready_optimize.py optimize \
  ./converted_assets \
  --out ./optimized_assets \
  --reduce-percent 70 \
  --max-tex-size 512 \
  --compare-html ./optimized_assets/compare.html
```

También puedes añadir `--optimize --reduce-percent 70` directamente a `simready_scene_builder.py`: mantiene intactos los `assets/*.glb` originales, genera `assets/*_optimized.glb`, actualiza `scene_manifest.json` y crea `compare_optimization.html` para inspeccionar el antes y el después en Three.js.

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
