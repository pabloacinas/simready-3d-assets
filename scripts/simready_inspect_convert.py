#!/usr/bin/env python3
"""
NVIDIA SimReady Assets — OpenUSD Inspector & Multi-Engine 3D Converter.

Inspects dimensions, meshes, OmniPBR/UsdPreviewSurface materials, textures,
physics (RigidBody, Collision, Mass, PhysicsMaterial), and license metadata
directly from USD stages using Pixar OpenUSD (`pxr`), then converts assets
for Blender, Three.js, Unity, or Godot while preserving attribution.

Usage:
  python3 simready_inspect_convert.py inspect <asset_dir_or_usd> [--json]
  python3 simready_inspect_convert.py convert <asset_dir_or_usd> --target threejs|godot|unity|blender --out <out_dir> [--max-tex-size 1024]
"""

from __future__ import annotations

import argparse
import io
import json
import math
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image
import trimesh
from trimesh.visual.material import PBRMaterial
from trimesh.visual import TextureVisuals
import pygltflib
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics, UsdShade


ENGINE_PROFILES: dict[str, dict[str, Any]] = {
    "threejs": {
        "up_axis": "Y",
        "format": "glb",
        "default_max_tex": 1024,
        "ground_pivot": True,
        "handedness": "right",
    },
    "godot": {
        "up_axis": "Y",
        "format": "glb",
        "default_max_tex": 2048,
        "ground_pivot": True,
        "handedness": "right",
    },
    "unity": {
        "up_axis": "Y",
        "format": "glb",
        "default_max_tex": 2048,
        "ground_pivot": True,
        "handedness": "left_on_import",
    },
    "blender": {
        "up_axis": "Z",
        "format": "glb+usd",
        "default_max_tex": 2048,
        "ground_pivot": True,
        "handedness": "right",
    },
}


def resolve_asset_paths(path: Path) -> tuple[Path, Path]:
    """Return (asset_dir, root_usd_path)."""
    p = path.resolve()
    if p.is_file():
        # Walk up to find com.nvidia.simready.packaging.json if present
        cur = p.parent
        for _ in range(4):
            if (cur / "com.nvidia.simready.packaging.json").exists():
                return cur, p
            cur = cur.parent
        return p.parent, p

    # Directory given
    root_json = p / ".metadata" / "com.nvidia.simready.root_usds.json"
    if root_json.exists():
        entries = json.loads(root_json.read_text(encoding="utf-8")).get("entries", [])
        for rel in entries:
            cand = p / rel
            if cand.exists():
                return p, cand

    sim_dir = p / "simready_usd"
    if sim_dir.exists():
        for ext in ("*.usda", "*.usd", "*.usdc"):
            cands = sorted(sim_dir.glob(ext))
            if cands:
                return p, cands[0]

    for ext in ("*.usda", "*.usd", "*.usdc"):
        cands = sorted(p.rglob(ext))
        if cands:
            return p, cands[0]

    raise FileNotFoundError(f"No USD file found under {p}")


def load_packaging_metadata(asset_dir: Path) -> dict[str, Any]:
    pkg_file = asset_dir / "com.nvidia.simready.packaging.json"
    lic_file = asset_dir / ".metadata" / "LICENSE.txt"
    meta: dict[str, Any] = {
        "asset_id": asset_dir.name,
        "package_id": asset_dir.name,
        "license": "CC-BY-4.0",
        "content_hash": "",
        "package_hash": "",
        "license_file": str(lic_file) if lic_file.exists() else "",
        "attribution": f"NVIDIA SimReady Assets ({asset_dir.name}) — Licensed under CC-BY-4.0",
        "source_url": f"https://huggingface.co/datasets/nvidia/simready-assets/tree/main/{asset_dir.name}",
    }
    if pkg_file.exists():
        try:
            pkg = json.loads(pkg_file.read_text(encoding="utf-8"))
            meta["package_id"] = pkg.get("package_id", meta["package_id"])
            meta["license"] = pkg.get("license", meta["license"])
            meta["content_hash"] = pkg.get("content_hash", {}).get("sha256", "")
            meta["package_hash"] = pkg.get("package_hash", {}).get("sha256", "")
            meta["attribution"] = (
                f"NVIDIA SimReady Assets — {meta['package_id']} "
                f"(License: {meta['license']}, Source: {meta['source_url']})"
            )
        except Exception:
            pass
    return meta


def resolve_texture_path(asset_val: Any, stage_dir: Path, asset_dir: Path) -> Path | None:
    if asset_val is None:
        return None
    raw = ""
    if isinstance(asset_val, Sdf.AssetPath):
        raw = asset_val.resolvedPath or asset_val.path
    else:
        raw = str(asset_val)
    if not raw:
        return None
    p = Path(raw)
    if p.exists():
        return p
    # Search relative to stage_dir, payloads, simready_usd/Textures
    name = p.name
    for base in (stage_dir, asset_dir / "simready_usd" / "Textures", asset_dir / "simready_usd"):
        cand = (base / raw).resolve()
        if cand.exists():
            return cand
        cand2 = base / name
        if cand2.exists():
            return cand2
    # Last resort: rglob inside Textures
    tex_dir = asset_dir / "simready_usd" / "Textures"
    if tex_dir.exists():
        for f in tex_dir.rglob(name):
            return f
    return None


def discover_fallback_textures(asset_dir: Path) -> dict[str, Path]:
    """Fallback texture matcher from simready_usd/Textures/ naming conventions."""
    found: dict[str, Path] = {}
    tex_dir = asset_dir / "simready_usd" / "Textures"
    if not tex_dir.exists():
        return found
    for f in sorted(tex_dir.iterdir()):
        if not f.is_file() or f.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            continue
        low = f.stem.lower()
        if any(low.endswith(s) for s in ("_a", "_alb", "_albedo", "_basecolor", "_diffuse", "_d")):
            found.setdefault("albedo", f)
        elif any(low.endswith(s) for s in ("_n", "_nor", "_normal", "_nrm")):
            found.setdefault("normal", f)
        elif any(low.endswith(s) for s in ("_orm", "_arm")):
            found.setdefault("orm", f)
        elif any(low.endswith(s) for s in ("_r", "_rough", "_roughness")):
            found.setdefault("roughness", f)
        elif any(low.endswith(s) for s in ("_m", "_metal", "_metallic")):
            found.setdefault("metallic", f)
    return found


def extract_materials(stage: Usd.Stage, asset_dir: Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Return (material_map_by_prim_path, texture_inventory)."""
    stage_dir = Path(stage.GetRootLayer().realPath).parent
    mat_map: dict[str, dict[str, Any]] = {}
    tex_seen: dict[str, dict[str, Any]] = {}
    fallback_tex = discover_fallback_textures(asset_dir)

    for prim in stage.Traverse(Usd.TraverseInstanceProxies()):
        if not prim.IsA(UsdShade.Material):
            continue
        m_path = str(prim.GetPath())
        nonvisual_base = prim.GetAttribute("omni:simready:nonvisual:base")
        nonvisual_coat = prim.GetAttribute("omni:simready:nonvisual:coating")

        info: dict[str, Any] = {
            "prim_path": m_path,
            "name": prim.GetName(),
            "nonvisual_base": str(nonvisual_base.Get()) if nonvisual_base and nonvisual_base.HasAuthoredValue() else "",
            "nonvisual_coating": str(nonvisual_coat.Get()) if nonvisual_coat and nonvisual_coat.HasAuthoredValue() else "",
            "base_color": [0.8, 0.8, 0.8],
            "roughness": 0.5,
            "metallic": 0.0,
            "textures": {},
        }

        # Inspect child Shader prims (OmniPBR MDL and/or UsdPreviewSurface)
        for child in prim.GetAllChildren():
            if not child.IsA(UsdShade.Shader):
                continue
            shader = UsdShade.Shader(child)
            for inp in shader.GetInputs():
                iname = inp.GetBaseName()
                val = inp.Get()
                if val is None:
                    continue
                low = iname.lower()
                if low in ("diffuse_texture", "base_color_texture"):
                    tp = resolve_texture_path(val, stage_dir, asset_dir)
                    if tp:
                        info["textures"]["albedo"] = str(tp)
                elif low in ("normalmap_texture", "normal_texture"):
                    tp = resolve_texture_path(val, stage_dir, asset_dir)
                    if tp:
                        info["textures"]["normal"] = str(tp)
                elif low in ("orm_texture", "reflectionroughness_texture"):
                    tp = resolve_texture_path(val, stage_dir, asset_dir)
                    if tp:
                        info["textures"]["orm"] = str(tp)
                elif low in ("diffuse_color_constant", "diffusecolor"):
                    if hasattr(val, "__len__") and len(val) >= 3:
                        info["base_color"] = [round(float(val[0]), 4), round(float(val[1]), 4), round(float(val[2]), 4)]
                elif low in ("reflection_roughness_constant", "roughness"):
                    try:
                        info["roughness"] = round(float(val), 4)
                    except Exception:
                        pass
                elif low in ("metallic_constant", "metallic"):
                    try:
                        info["metallic"] = round(float(val), 4)
                    except Exception:
                        pass

        # Attach fallback textures if shader used relative/unresolved paths
        for k, fp in fallback_tex.items():
            if k not in info["textures"]:
                info["textures"][k] = str(fp)

        for role, tpath in info["textures"].items():
            if tpath not in tex_seen and Path(tpath).exists():
                try:
                    with Image.open(tpath) as im:
                        tex_seen[tpath] = {
                            "file": Path(tpath).name,
                            "role": role,
                            "width": im.width,
                            "height": im.height,
                            "mode": im.mode,
                            "size_bytes": Path(tpath).stat().st_size,
                        }
                except Exception:
                    tex_seen[tpath] = {"file": Path(tpath).name, "role": role}

        mat_map[m_path] = info

    return mat_map, list(tex_seen.values())


def extract_physics(stage: Usd.Stage, bbox_size_m: list[float]) -> dict[str, Any]:
    rigid_bodies: list[str] = []
    colliders: list[dict[str, Any]] = []
    physics_materials: list[dict[str, Any]] = []
    explicit_mass: float | None = None
    density: float | None = None

    for prim in stage.Traverse(Usd.TraverseInstanceProxies()):
        schemas = set(prim.GetAppliedSchemas())
        if "PhysicsRigidBodyAPI" in schemas:
            rigid_bodies.append(str(prim.GetPath()))
        if "PhysicsCollisionAPI" in schemas or "PhysicsMeshCollisionAPI" in schemas:
            approx_attr = prim.GetAttribute("physics:approximation")
            colliders.append({
                "prim": str(prim.GetPath()),
                "approximation": str(approx_attr.Get()) if approx_attr and approx_attr.HasAuthoredValue() else "convexHull",
            })
        if "PhysicsMassAPI" in schemas:
            m_attr = prim.GetAttribute("physics:mass")
            d_attr = prim.GetAttribute("physics:density")
            if m_attr and m_attr.HasAuthoredValue() and m_attr.Get() is not None:
                explicit_mass = float(m_attr.Get())
            if d_attr and d_attr.HasAuthoredValue() and d_attr.Get() is not None:
                density = float(d_attr.Get())
        if "PhysicsMaterialAPI" in schemas:
            def _getf(name: str, default: float | None = None) -> float | None:
                a = prim.GetAttribute(name)
                if a and a.HasAuthoredValue() and a.Get() is not None:
                    return round(float(a.Get()), 4)
                return default

            pm = {
                "prim": str(prim.GetPath()),
                "name": prim.GetName(),
                "density_kg_m3": _getf("physics:density"),
                "static_friction": _getf("physics:staticFriction", 0.5),
                "dynamic_friction": _getf("physics:dynamicFriction", 0.5),
                "restitution": _getf("physics:restitution", 0.1),
            }
            if pm["density_kg_m3"] is not None and density is None:
                density = pm["density_kg_m3"]
            physics_materials.append(pm)

    # Estimate mass if not explicitly authored (using density * bbox volume * hollow fill factor 0.25)
    vol_m3 = max(bbox_size_m[0] * bbox_size_m[1] * bbox_size_m[2], 1e-6)
    effective_density = density if density is not None else 600.0
    estimated_mass = round(max(0.05, effective_density * vol_m3 * 0.25), 3)
    final_mass = round(explicit_mass, 3) if explicit_mass is not None else estimated_mass

    primary_pm = physics_materials[0] if physics_materials else {
        "static_friction": 0.5,
        "dynamic_friction": 0.45,
        "restitution": 0.15,
        "density_kg_m3": effective_density,
    }

    return {
        "has_rigid_body": len(rigid_bodies) > 0,
        "rigid_body_prims": rigid_bodies,
        "colliders": colliders,
        "recommended_collider": "convexHull" if colliders else "box",
        "mass_kg": final_mass,
        "mass_source": "authored" if explicit_mass is not None else "estimated_from_density",
        "density_kg_m3": effective_density,
        "static_friction": primary_pm.get("static_friction", 0.5),
        "dynamic_friction": primary_pm.get("dynamic_friction", 0.45),
        "restitution": primary_pm.get("restitution", 0.15),
        "physics_materials": physics_materials,
    }


def extract_visual_meshes(
    stage: Usd.Stage,
    mat_map: dict[str, dict[str, Any]],
    meters_per_unit: float,
) -> list[dict[str, Any]]:
    xform_cache = UsdGeom.XformCache()
    meshes: list[dict[str, Any]] = []

    for prim in stage.Traverse(Usd.TraverseInstanceProxies()):
        if not prim.IsA(UsdGeom.Mesh):
            continue
        imageable = UsdGeom.Imageable(prim)
        purpose = imageable.ComputePurpose()
        if purpose in (UsdGeom.Tokens.guide, UsdGeom.Tokens.proxy):
            continue
        pname_low = prim.GetName().lower()
        if "collision" in pname_low or "collider" in pname_low:
            continue

        usd_mesh = UsdGeom.Mesh(prim)
        pts_attr = usd_mesh.GetPointsAttr().Get()
        counts_attr = usd_mesh.GetFaceVertexCountsAttr().Get()
        indices_attr = usd_mesh.GetFaceVertexIndicesAttr().Get()
        if not pts_attr or not counts_attr or not indices_attr:
            continue

        pts = np.asarray(pts_attr, dtype=np.float64)
        # Transform to world coordinates and scale to meters
        mtx = xform_cache.GetLocalToWorldTransform(prim)
        mat4 = np.array(mtx, dtype=np.float64)  # row-vector convention in USD
        ones = np.ones((pts.shape[0], 1), dtype=np.float64)
        pts_h = np.hstack([pts, ones])
        pts_world = (pts_h @ mat4)[:, :3] * meters_per_unit

        # Extract UVs if available
        uv_data = None
        uv_interp = None
        pv_api = UsdGeom.PrimvarsAPI(prim)
        for uv_name in ("st", "st0", "UVMap", "uv", "map1"):
            pv = pv_api.GetPrimvar(uv_name)
            if pv and pv.HasValue():
                vals = pv.ComputeFlattened()
                if vals and len(vals) > 0:
                    uv_data = np.asarray(vals, dtype=np.float64)
                    uv_interp = pv.GetInterpolation()
                    break

        # Triangulate faces (fan triangulation for quads / n-gons)
        counts = np.asarray(counts_attr, dtype=np.int64)
        indices = np.asarray(indices_attr, dtype=np.int64)

        # Resolve bound material
        mat_binding = UsdShade.MaterialBindingAPI(prim)
        bound_mat, _ = mat_binding.ComputeBoundMaterial()
        bound_path = str(bound_mat.GetPath()) if bound_mat else ""
        if bound_path not in mat_map and mat_map:
            bound_path = next(iter(mat_map.keys()))

        # Build vertex/UV arrays (unroll faceVarying UVs if needed so each triangle corner has exact UV)
        tri_verts = []
        tri_uvs = []
        cursor = 0
        if uv_data is not None and uv_interp == UsdGeom.Tokens.faceVarying and len(uv_data) == len(indices):
            for c in counts:
                if c >= 3:
                    v0, uv0 = indices[cursor], uv_data[cursor]
                    for i in range(1, c - 1):
                        tri_verts.append((v0, indices[cursor + i], indices[cursor + i + 1]))
                        tri_uvs.append((uv0, uv_data[cursor + i], uv_data[cursor + i + 1]))
                cursor += c
            if not tri_verts:
                continue
            tri_v_arr = np.asarray(tri_verts, dtype=np.int64).reshape(-1)
            new_verts = pts_world[tri_v_arr]
            new_uvs = np.asarray(tri_uvs, dtype=np.float64).reshape(-1, 2)
            new_faces = np.arange(len(new_verts), dtype=np.int64).reshape(-1, 3)
        else:
            faces = []
            for c in counts:
                if c >= 3:
                    v0 = indices[cursor]
                    for i in range(1, c - 1):
                        faces.append((v0, indices[cursor + i], indices[cursor + i + 1]))
                cursor += c
            if not faces:
                continue
            new_verts = pts_world
            new_faces = np.asarray(faces, dtype=np.int64)
            new_uvs = uv_data if (uv_data is not None and len(uv_data) == len(new_verts)) else None

        meshes.append({
            "name": prim.GetName(),
            "prim_path": str(prim.GetPath()),
            "vertices": new_verts,
            "faces": new_faces,
            "uvs": new_uvs,
            "material_path": bound_path,
        })

    return meshes


def inspect_asset(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    asset_dir, root_usd = resolve_asset_paths(path)
    stage = Usd.Stage.Open(str(root_usd))
    if stage is None:
        raise RuntimeError(f"Failed to open USD stage: {root_usd}")

    up_axis = str(UsdGeom.GetStageUpAxis(stage))
    mpu = float(UsdGeom.GetStageMetersPerUnit(stage) or 1.0)
    pkg_meta = load_packaging_metadata(asset_dir)

    # Read semantic documentation if present on default prim
    doc_str = ""
    wikidata_class: list[str] = []
    def_prim = stage.GetDefaultPrim()
    if def_prim:
        da = def_prim.GetAttribute("omni:simready:documentation")
        if da and da.HasAuthoredValue():
            doc_str = str(da.Get())
        wa = def_prim.GetAttribute("semantics:labels:wikidata_class")
        if wa and wa.HasAuthoredValue():
            wikidata_class = [str(x) for x in wa.Get()]

    mat_map, textures = extract_materials(stage, asset_dir)
    meshes = extract_visual_meshes(stage, mat_map, mpu)
    if not meshes:
        raise RuntimeError(f"No visual meshes found in {root_usd}")

    all_v = np.vstack([m["vertices"] for m in meshes])
    vmin = all_v.min(axis=0)
    vmax = all_v.max(axis=0)
    size = vmax - vmin

    # Normalize semantic dimensions: width (X), depth, height (up axis)
    if up_axis.upper() == "Z":
        dims_m = {
            "width_x": round(float(size[0]), 4),
            "depth_y": round(float(size[1]), 4),
            "height_z": round(float(size[2]), 4),
        }
        bbox_size = [float(size[0]), float(size[1]), float(size[2])]
    else:
        dims_m = {
            "width_x": round(float(size[0]), 4),
            "height_y": round(float(size[1]), 4),
            "depth_z": round(float(size[2]), 4),
        }
        bbox_size = [float(size[0]), float(size[2]), float(size[1])]

    physics = extract_physics(stage, bbox_size)

    total_verts = int(sum(len(m["vertices"]) for m in meshes))
    total_tris = int(sum(len(m["faces"]) for m in meshes))

    report = {
        "asset_id": pkg_meta["asset_id"],
        "root_usd": str(root_usd),
        "documentation": doc_str,
        "wikidata_class": wikidata_class,
        "stage": {
            "up_axis": up_axis,
            "meters_per_unit": mpu,
        },
        "dimensions_m": dims_m,
        "bbox_min_m": [round(float(x), 4) for x in vmin],
        "bbox_max_m": [round(float(x), 4) for x in vmax],
        "geometry": {
            "mesh_count": len(meshes),
            "total_vertices": total_verts,
            "total_triangles": total_tris,
            "has_uvs": any(m["uvs"] is not None for m in meshes),
        },
        "materials": list(mat_map.values()),
        "textures": textures,
        "physics": physics,
        "licensing": pkg_meta,
    }
    return report, meshes, mat_map


def resize_pil_image(im: Image.Image, max_size: int) -> Image.Image:
    """Convert PIL image to RGB/RGBA and downscale proportionally to fit max_size."""
    out = im.copy()
    if out.mode not in ("RGB", "RGBA"):
        out = out.convert("RGB")
    if max_size > 0 and max(out.size) > max_size:
        out.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
    return out


def load_pil_resized(tex_path: str | None, max_size: int) -> Image.Image | None:
    if not tex_path or not Path(tex_path).exists():
        return None
    with Image.open(tex_path) as im:
        return resize_pil_image(im, max_size)


def convert_axis_and_ground(
    meshes: list[dict[str, Any]],
    src_up: str,
    dst_up: str,
    ground_pivot: bool = True,
) -> tuple[list[dict[str, Any]], list[float]]:
    """Convert Z-up <-> Y-up (right-handed -90 deg X) and optionally center X/Z and ground min_up = 0."""
    transformed = []
    for m in meshes:
        v = m["vertices"].copy()
        if src_up.upper() == "Z" and dst_up.upper() == "Y":
            # Rotate -90 deg around X: (x, y, z) -> (x, z, -y)
            v = np.column_stack([v[:, 0], v[:, 2], -v[:, 1]])
        elif src_up.upper() == "Y" and dst_up.upper() == "Z":
            # Rotate +90 deg around X: (x, y, z) -> (x, -z, y)
            v = np.column_stack([v[:, 0], -v[:, 2], v[:, 1]])
        nm = dict(m)
        nm["vertices"] = v
        transformed.append(nm)

    all_v = np.vstack([m["vertices"] for m in transformed])
    vmin = all_v.min(axis=0)
    vmax = all_v.max(axis=0)

    if ground_pivot:
        if dst_up.upper() == "Y":
            offset = np.array([(vmin[0] + vmax[0]) * 0.5, vmin[1], (vmin[2] + vmax[2]) * 0.5])
        else:
            offset = np.array([(vmin[0] + vmax[0]) * 0.5, (vmin[1] + vmax[1]) * 0.5, vmin[2]])
        for m in transformed:
            m["vertices"] = m["vertices"] - offset
        size = (vmax - vmin).tolist()
    else:
        size = (vmax - vmin).tolist()

    return transformed, [round(float(x), 4) for x in size]


def embed_gltf_attribution(glb_path: Path, report: dict[str, Any], target: str) -> None:
    """Inject license, attribution, dimensions, and physics extras into GLB header."""
    gltf = pygltflib.GLTF2.load_binary(str(glb_path))
    lic = report["licensing"]
    gltf.asset.copyright = lic["attribution"]
    gltf.asset.generator = "simready-assets-skill (OpenUSD -> glTF 2.0)"
    gltf.asset.extras = {
        "simready_asset_id": report["asset_id"],
        "package_id": lic["package_id"],
        "license": lic["license"],
        "content_hash": lic["content_hash"],
        "source_url": lic["source_url"],
        "target_engine": target,
        "physics": {
            "mass_kg": report["physics"]["mass_kg"],
            "static_friction": report["physics"]["static_friction"],
            "dynamic_friction": report["physics"]["dynamic_friction"],
            "restitution": report["physics"]["restitution"],
            "recommended_collider": report["physics"]["recommended_collider"],
        },
    }
    gltf.save_binary(str(glb_path))


def write_godot_prefab(out_dir: Path, asset_id: str, glb_name: str, size_y_up: list[float], report: dict[str, Any]) -> Path:
    phys = report["physics"]
    sx, sy, sz = size_y_up
    tscn = f"""[gd_scene load_steps=4 format=3]

[ext_resource type="PackedScene" path="./{glb_name}" id="1_mesh"]

[sub_resource type="PhysicsMaterial" id="PhysicsMaterial_1"]
friction = {phys['dynamic_friction']}
bounce = {phys['restitution']}

[sub_resource type="BoxShape3D" id="BoxShape3D_1"]
size = Vector3({sx:.4f}, {sy:.4f}, {sz:.4f})

[node name="{asset_id}" type="RigidBody3D"]
mass = {phys['mass_kg']}
physics_material_override = SubResource("PhysicsMaterial_1")

[node name="Visual" parent="." instance=ExtResource("1_mesh")]

[node name="CollisionShape3D" type="CollisionShape3D" parent="."]
transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, {sy / 2:.4f}, 0)
shape = SubResource("BoxShape3D_1")
"""
    p = out_dir / f"{asset_id}.tscn"
    p.write_text(tscn, encoding="utf-8")
    return p


def write_blender_script(out_dir: Path, asset_id: str, glb_name: str, report: dict[str, Any]) -> Path:
    phys = report["physics"]
    py_code = f'''"""Auto-generated Blender import script for NVIDIA SimReady asset: {asset_id}
Attribution: {report["licensing"]["attribution"]}
Run with: blender --python import_{asset_id}_blender.py
"""
import bpy
from pathlib import Path

HERE = Path(__file__).resolve().parent
GLB_PATH = HERE / "{glb_name}"

bpy.ops.import_scene.gltf(filepath=str(GLB_PATH))
for obj in bpy.context.selected_objects:
    if obj.type == "MESH":
        bpy.context.view_layer.objects.active = obj
        bpy.ops.rigidbody.object_add()
        obj.rigid_body.type = "ACTIVE"
        obj.rigid_body.mass = {phys["mass_kg"]}
        obj.rigid_body.friction = {phys["dynamic_friction"]}
        obj.rigid_body.restitution = {phys["restitution"]}
        obj.rigid_body.collision_shape = "CONVEX_HULL"
print("Imported {asset_id} with SimReady physics & PBR materials.")
'''
    p = out_dir / f"import_{asset_id}_blender.py"
    p.write_text(py_code, encoding="utf-8")
    return p


def write_unity_descriptor(out_dir: Path, asset_id: str, glb_name: str, size_y_up: list[float], report: dict[str, Any]) -> Path:
    phys = report["physics"]
    desc = {
        "asset_id": asset_id,
        "glb_file": glb_name,
        "unity_scale": [1.0, 1.0, 1.0],
        "collider": {
            "type": "BoxCollider",
            "center": [0.0, round(size_y_up[1] / 2.0, 4), 0.0],
            "size": size_y_up,
        },
        "rigidbody": {
            "mass": phys["mass_kg"],
            "useGravity": True,
            "isKinematic": False,
        },
        "physic_material": {
            "staticFriction": phys["static_friction"],
            "dynamicFriction": phys["dynamic_friction"],
            "bounciness": phys["restitution"],
        },
        "licensing": report["licensing"],
    }
    p = out_dir / f"{asset_id}_unity.json"
    p.write_text(json.dumps(desc, indent=2, ensure_ascii=False), encoding="utf-8")
    return p


def convert_asset(
    path: Path,
    target: str,
    out_dir: Path,
    max_tex_size: int | None = None,
    *,
    optimize: bool = False,
    reduce_percent: float = 70.0,
    simplify_error: float = 0.01,
    opt_max_tex_size: int | None = None,
    crease_angle: float = 60.0,
    lock_borders: bool = False,
    quantize: bool = False,
    meshopt_compress: bool = False,
    compare_html: bool = False,
    embed_glb: bool = False,
    gltfpack_cmd: str | None = None,
) -> dict[str, Any]:
    if target not in ENGINE_PROFILES:
        raise ValueError(f"Unsupported target engine: {target}. Choose from {list(ENGINE_PROFILES)}")

    profile = ENGINE_PROFILES[target]
    tex_limit = max_tex_size if max_tex_size is not None else profile["default_max_tex"]

    report, meshes, mat_map = inspect_asset(path)
    src_up = report["stage"]["up_axis"]
    dst_up = profile["up_axis"]

    # Note: glTF 2.0 spec is ALWAYS Y-up; Blender's glTF importer automatically converts Y-up -> Z-up!
    # So we export the GLB in Y-up, while reporting native Z-up dimensions for Blender USD workflows.
    conv_meshes, size_y_up = convert_axis_and_ground(meshes, src_up=src_up, dst_up="Y", ground_pivot=profile["ground_pivot"])

    scene = trimesh.Scene()
    for idx, m in enumerate(conv_meshes):
        mat_info = mat_map.get(m["material_path"], {})
        textures = mat_info.get("textures", {})
        albedo_im = load_pil_resized(textures.get("albedo"), tex_limit)
        normal_im = load_pil_resized(textures.get("normal"), tex_limit)
        orm_im = load_pil_resized(textures.get("orm"), tex_limit)

        bc = mat_info.get("base_color", [0.8, 0.8, 0.8])
        base_color_factor = [float(bc[0]), float(bc[1]), float(bc[2]), 1.0] if albedo_im is None else [1.0, 1.0, 1.0, 1.0]
        # When ORM texture is present, glTF multiplies roughnessFactor * G and metallicFactor * B, so set factors to 1.0!
        rough_f = 1.0 if orm_im is not None else float(mat_info.get("roughness", 0.5))
        metal_f = 1.0 if orm_im is not None else float(mat_info.get("metallic", 0.0))

        pbr = PBRMaterial(
            name=mat_info.get("name", f"mat_{idx}"),
            baseColorFactor=base_color_factor,
            baseColorTexture=albedo_im,
            metallicRoughnessTexture=orm_im,
            occlusionTexture=orm_im,
            normalTexture=normal_im,
            roughnessFactor=rough_f,
            metallicFactor=metal_f,
        )

        uvs = m["uvs"]
        if uvs is not None:
            # trimesh GLB exporter handles UV orientation cleanly; ensure float32 (N,2)
            uvs_arr = np.asarray(uvs, dtype=np.float32)
            visual = TextureVisuals(uv=uvs_arr, material=pbr)
        else:
            visual = TextureVisuals(material=pbr)

        tm = trimesh.Trimesh(
            vertices=m["vertices"],
            faces=m["faces"],
            visual=visual,
            process=False,
        )
        scene.add_geometry(tm, node_name=f"{m['name']}_{idx}", geom_name=f"{m['name']}_{idx}")

    out_dir.mkdir(parents=True, exist_ok=True)
    asset_id = report["asset_id"]
    glb_name = f"{asset_id}.glb"
    glb_path = out_dir / glb_name
    scene.export(str(glb_path))
    embed_gltf_attribution(glb_path, report, target)

    # Preserve license file alongside converted output
    lic_src = Path(report["licensing"]["license_file"]) if report["licensing"]["license_file"] else None
    lic_dst = out_dir / "LICENSE_CC-BY-4.0.txt"
    if lic_src and lic_src.exists() and not lic_dst.exists():
        shutil.copy2(lic_src, lic_dst)

    extra_files: list[str] = []
    if target == "godot":
        extra_files.append(str(write_godot_prefab(out_dir, asset_id, glb_name, size_y_up, report)))
    elif target == "blender":
        extra_files.append(str(write_blender_script(out_dir, asset_id, glb_name, report)))
    elif target == "unity":
        extra_files.append(str(write_unity_descriptor(out_dir, asset_id, glb_name, size_y_up, report)))

    report["conversion"] = {
        "target_engine": target,
        "glb_path": str(glb_path),
        "glb_size_bytes": glb_path.stat().st_size,
        "converted_size_y_up_m": {
            "width_x": size_y_up[0],
            "height_y": size_y_up[1],
            "depth_z": size_y_up[2],
        },
        "max_texture_size": tex_limit,
        "extra_files": extra_files,
        "license_copied": str(lic_dst) if lic_dst.exists() else "",
    }

    if optimize:
        script_dir = Path(__file__).resolve().parent
        if str(script_dir) not in sys.path:
            sys.path.insert(0, str(script_dir))
        import simready_optimize as opt  # noqa: E402

        opt_glb_path = out_dir / f"{asset_id}_optimized.glb"
        opt_report = opt.optimize_glb(
            glb_path,
            opt_glb_path,
            reduce_percent=reduce_percent,
            simplify_error=simplify_error,
            max_tex_size=opt_max_tex_size,
            crease_angle=crease_angle,
            lock_borders=lock_borders,
            quantize=quantize,
            meshopt_compress=meshopt_compress,
            gltfpack_cmd=gltfpack_cmd,
            write_report=True,
        )
        if compare_html:
            cmp_html = opt.write_comparison_html(
                [opt_report],
                out_dir / f"compare_{asset_id}.html",
                embed_glb=embed_glb,
                title=f"SimReady Comparador — {asset_id}",
            )
            opt_report["compare_html"] = str(cmp_html)
        report["optimization"] = opt_report

    report_path = out_dir / f"{asset_id}_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="NVIDIA SimReady OpenUSD Inspector & Converter")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_insp = sub.add_parser("inspect", help="Inspect USD dimensions, materials, textures, physics, and license")
    p_insp.add_argument("path", type=Path)
    p_insp.add_argument("--json", action="store_true", dest="as_json")

    p_conv = sub.add_parser("convert", help="Convert USD asset for Three.js, Godot, Unity, or Blender")
    p_conv.add_argument("path", type=Path)
    p_conv.add_argument("--target", choices=list(ENGINE_PROFILES.keys()), default="threejs")
    p_conv.add_argument("--out", type=Path, required=True)
    p_conv.add_argument("--max-tex-size", type=int, default=None)
    p_conv.add_argument("--optimize", action="store_true", help="Also export a non-destructive optimized GLB via Meshoptimizer (gltfpack)")
    p_conv.add_argument("--reduce-percent", type=float, default=70.0, help="Target polygon reduction percentage [0-99] when --optimize is enabled (default: 70)")
    p_conv.add_argument("--simplify-error", type=float, default=0.01, help="Max simplification error ratio (0-1, default: 0.01)")
    p_conv.add_argument("--opt-max-tex-size", type=int, default=None, help="Optional separate max texture size for optimized GLB only")
    p_conv.add_argument("--crease-angle", type=float, default=60.0, help="Smooth normal crease angle in degrees (default: 60)")
    p_conv.add_argument("--lock-borders", action="store_true", help="Lock open mesh border vertices during simplification")
    p_conv.add_argument("--quantize", action="store_true", help="Enable KHR_mesh_quantization in optimized GLB")
    p_conv.add_argument("--meshopt-compress", action="store_true", help="Enable EXT_meshopt_compression (requires MeshoptDecoder in Three.js)")
    p_conv.add_argument("--compare-html", action="store_true", help="Generate side-by-side Three.js comparison HTML when --optimize is enabled")
    p_conv.add_argument("--embed-glb", action="store_true", help="Embed GLBs as base64 in generated comparison HTML")
    p_conv.add_argument("--gltfpack-cmd", type=str, default=None, help="Override gltfpack command")
    p_conv.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args()
    if args.cmd == "inspect":
        report, _, _ = inspect_asset(args.path)
        if args.as_json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"Asset:      {report['asset_id']}")
            print(f"Doc:        {report['documentation'] or '-'}")
            print(f"Stage:      upAxis={report['stage']['up_axis']}, metersPerUnit={report['stage']['meters_per_unit']}")
            print(f"Dimensions: {report['dimensions_m']} (m)")
            print(f"Geometry:   {report['geometry']['mesh_count']} meshes, {report['geometry']['total_vertices']} verts, {report['geometry']['total_triangles']} tris, UVs={report['geometry']['has_uvs']}")
            print(f"Materials:  {len(report['materials'])} | Textures: {len(report['textures'])}")
            p = report["physics"]
            print(f"Physics:    rigidBody={p['has_rigid_body']} mass={p['mass_kg']}kg ({p['mass_source']}) friction={p['static_friction']}/{p['dynamic_friction']} restitution={p['restitution']}")
            print(f"License:    {report['licensing']['license']} ({report['licensing']['package_id']})")
        return 0

    if args.cmd == "convert":
        report = convert_asset(
            args.path,
            args.target,
            args.out,
            max_tex_size=args.max_tex_size,
            optimize=args.optimize,
            reduce_percent=args.reduce_percent,
            simplify_error=args.simplify_error,
            opt_max_tex_size=args.opt_max_tex_size,
            crease_angle=args.crease_angle,
            lock_borders=args.lock_borders,
            quantize=args.quantize,
            meshopt_compress=args.meshopt_compress,
            compare_html=args.compare_html,
            embed_glb=args.embed_glb,
            gltfpack_cmd=args.gltfpack_cmd,
        )
        if args.as_json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            c = report["conversion"]
            mb = c["glb_size_bytes"] / (1024 * 1024)
            print(f"Converted {report['asset_id']} -> {c['glb_path']} ({mb:.2f} MB) for {c['target_engine']}")
            print(f"  Y-up Size (m): {c['converted_size_y_up_m']}")
            if c["extra_files"]:
                print(f"  Engine files:  {c['extra_files']}")
            if "optimization" in report:
                o = report["optimization"]
                print(
                    f"  Optimized GLB: {o['optimized']['path']} "
                    f"({o['optimized']['file_size_mb']:.2f} MB, -{o['delta']['size_reduction_pct']:.1f}% size | "
                    f"{o['original']['triangles']:,} -> {o['optimized']['triangles']:,} tris, "
                    f"-{o['delta']['triangle_reduction_pct']:.1f}%)"
                )
                if o.get("compare_html"):
                    print(f"  Compare HTML:  {o['compare_html']}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
