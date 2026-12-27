#!/usr/bin/env python3
"""
NVIDIA SimReady Assets — Automated 3D Scene Assembler, Collision/Material Configurator & Attribution Generator.

Takes a declarative `scene_spec.json`, resolves natural-language queries or explicit IDs,
fetches assets without duplicates, inspects & converts them for the target engine
(threejs | godot | unity | blender), computes grounded non-overlapping placement,
configures collision bodies and material adaptations, generates ATTRIBUTIONS.md +
LICENSES/CC-BY-4.0.txt, and outputs a ready-to-run 3D scene.

Usage:
  python3 simready_scene_builder.py --spec scene_spec.json --target threejs --out ./out_scene --cache ./simready_cache [--embed-glb]
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import simready_catalog as catalog  # noqa: E402
import simready_fetch as fetcher  # noqa: E402
import simready_inspect_convert as conv  # noqa: E402
import simready_optimize as opt  # noqa: E402


def compute_rotated_xz(width: float, depth: float, yaw_deg: float) -> tuple[float, float]:
    rad = math.radians(yaw_deg)
    c, s = abs(math.cos(rad)), abs(math.sin(rad))
    return width * c + depth * s, width * s + depth * c


def aabb_overlap_2d(a: dict[str, Any], b: dict[str, Any], margin: float = 0.02) -> bool:
    ax, az = a["position"][0], a["position"][2]
    bx, bz = b["position"][0], b["position"][2]
    aw, ad = a["footprint_xz"]
    bw, bd = b["footprint_xz"]
    return (
        abs(ax - bx) < (aw + bw) * 0.5 + margin
        and abs(az - bz) < (ad + bd) * 0.5 + margin
    )


def resolve_scene_placements(
    spec_objects: list[dict[str, Any]],
    asset_reports: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    placed: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}

    for idx, obj in enumerate(spec_objects):
        aid = obj["resolved_asset_id"]
        rep = asset_reports[aid]
        sz = rep["conversion"]["converted_size_y_up_m"]
        scale = float(obj.get("scale", 1.0))
        w = round(sz["width_x"] * scale, 4)
        h = round(sz["height_y"] * scale, 4)
        d = round(sz["depth_z"] * scale, 4)
        yaw_deg = float(obj.get("rotation_y_deg", 0.0))
        fw, fd = compute_rotated_xz(w, d, yaw_deg)

        name = obj.get("name") or f"{aid}_{idx + 1}"
        placement = obj.get("placement", {})
        mode = placement.get("mode", "floor")
        parent_name = placement.get("on_top_of")

        if parent_name and parent_name in by_name:
            parent = by_name[parent_name]
            px, py, pz = parent["position"]
            ph = parent["size_m"]["height_y"]
            dx = float(placement.get("offset_x", 0.0))
            dz = float(placement.get("offset_z", 0.0))
            pos = [round(px + dx, 4), round(py + ph, 4), round(pz + dz, 4)]
            support = parent_name
        elif "position" in obj:
            p = obj["position"]
            pos = [round(float(p[0]), 4), round(float(p[1]), 4), round(float(p[2]), 4)]
            support = "explicit"
        else:
            x = float(placement.get("x", 0.0))
            z = float(placement.get("z", 0.0))
            pos = [round(x, 4), 0.0, round(z, 4)]
            support = "floor"

        phys = rep["physics"]
        body_type = obj.get("body_type") or ("static" if mode == "floor_static" else "dynamic")
        opt_info = rep.get("optimization")
        glb_rel = f"assets/{aid}_optimized.glb" if opt_info else f"assets/{aid}.glb"

        entry: dict[str, Any] = {
            "name": name,
            "asset_id": aid,
            "glb_file": glb_rel,
            "position": pos,
            "rotation_y_deg": yaw_deg,
            "scale": scale,
            "support": support,
            "size_m": {"width_x": w, "height_y": h, "depth_z": d},
            "footprint_xz": [round(fw, 4), round(fd, 4)],
            "collider": {
                "type": obj.get("collider_type", "box"),
                "center_local": [0.0, round(h * 0.5, 4), 0.0],
                "size_m": [w, h, d],
            },
            "physics": {
                "body_type": body_type,
                "mass_kg": round(phys["mass_kg"] * (scale ** 3), 3),
                "static_friction": phys["static_friction"],
                "dynamic_friction": phys["dynamic_friction"],
                "restitution": phys["restitution"],
            },
            "material_override": obj.get("material_override", {}),
            "licensing": rep["licensing"],
        }
        if opt_info:
            entry["original_glb_file"] = f"assets/{aid}.glb"
            entry["optimization"] = {
                "triangles_before": opt_info["original"]["triangles"],
                "triangles_after": opt_info["optimized"]["triangles"],
                "triangle_reduction_pct": opt_info["delta"]["triangle_reduction_pct"],
                "size_mb_before": opt_info["original"]["file_size_mb"],
                "size_mb_after": opt_info["optimized"]["file_size_mb"],
                "size_reduction_pct": opt_info["delta"]["size_reduction_pct"],
            }

        # Auto-resolve horizontal collisions among siblings sharing the same support
        if placement.get("auto_avoid_overlap", True):
            siblings = [p for p in placed if p["support"] == support]
            attempts = 0
            while any(aabb_overlap_2d(entry, s) for s in siblings) and attempts < 24:
                entry["position"][0] = round(entry["position"][0] + max(fw * 0.6, 0.25), 4)
                attempts += 1

        placed.append(entry)
        by_name[name] = entry

    return placed


def write_attributions(out_dir: Path, asset_reports: dict[str, dict[str, Any]]) -> Path:
    lic_dir = out_dir / "LICENSES"
    lic_dir.mkdir(parents=True, exist_ok=True)
    lic_dst = lic_dir / "CC-BY-4.0.txt"

    lines = [
        "# 3D Asset Attributions & Licenses",
        "",
        "This 3D scene uses open-source assets from **NVIDIA SimReady Assets** (`nvidia/simready-assets`),",
        "licensed under **Creative Commons Attribution 4.0 International (CC-BY-4.0)**.",
        "",
        "| Asset ID | Package ID | License | Content SHA-256 (prefix) | Source |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for aid, rep in sorted(asset_reports.items()):
        lic = rep["licensing"]
        short_hash = (lic.get("content_hash") or "-")[:16]
        lines.append(
            f"| `{aid}` | `{lic['package_id']}` | `{lic['license']}` | `{short_hash}` | [Hugging Face]({lic['source_url']}) |"
        )
        if not lic_dst.exists() and lic.get("license_file") and Path(lic["license_file"]).exists():
            shutil.copy2(lic["license_file"], lic_dst)

    lines.extend([
        "",
        "## License Text",
        "",
        "Full license text is preserved in `LICENSES/CC-BY-4.0.txt` and embedded in each `.glb` file's `asset.copyright` header.",
        "",
    ])
    attr_path = out_dir / "ATTRIBUTIONS.md"
    attr_path.write_text("\n".join(lines), encoding="utf-8")
    return attr_path


def write_godot_scene(out_dir: Path, scene_name: str, placed: list[dict[str, Any]]) -> Path:
    ext_lines = []
    sub_lines = []
    node_lines = [f'[node name="{scene_name}" type="Node3D"]\n']

    # Floor collider
    sub_lines.append('[sub_resource type="BoxShape3D" id="FloorBox"]\nsize = Vector3(10, 0.1, 10)\n')
    node_lines.append(
        '[node name="Floor" type="StaticBody3D" parent="."]\n'
        '[node name="CollisionShape3D" type="CollisionShape3D" parent="Floor"]\n'
        'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, -0.05, 0)\n'
        'shape = SubResource("FloorBox")\n'
    )

    ext_id_map: dict[str, str] = {}
    for i, obj in enumerate(placed, 1):
        glb = obj["glb_file"]
        if glb not in ext_id_map:
            eid = f"{len(ext_id_map) + 1}_glb"
            ext_id_map[glb] = eid
            ext_lines.append(f'[ext_resource type="PackedScene" path="./{glb}" id="{eid}"]')

        eid = ext_id_map[glb]
        sx, sy, sz = obj["collider"]["size_m"]
        px, py, pz = obj["position"]
        yaw = math.radians(obj["rotation_y_deg"])
        c, s = math.cos(yaw), math.sin(yaw)
        sc = obj["scale"]
        phys = obj["physics"]
        body_cls = "StaticBody3D" if phys["body_type"] == "static" else "RigidBody3D"

        sub_lines.append(
            f'[sub_resource type="PhysicsMaterial" id="PM_{i}"]\n'
            f'friction = {phys["dynamic_friction"]}\n'
            f'bounce = {phys["restitution"]}\n'
        )
        sub_lines.append(
            f'[sub_resource type="BoxShape3D" id="Box_{i}"]\n'
            f'size = Vector3({sx:.4f}, {sy:.4f}, {sz:.4f})\n'
        )
        mass_line = f'mass = {phys["mass_kg"]}\n' if body_cls == "RigidBody3D" else ""
        node_lines.append(
            f'[node name="{obj["name"]}" type="{body_cls}" parent="."]\n'
            f'transform = Transform3D({c*sc:.4f}, 0, {s*sc:.4f}, 0, {sc:.4f}, 0, {-s*sc:.4f}, 0, {c*sc:.4f}, {px:.4f}, {py:.4f}, {pz:.4f})\n'
            f'{mass_line}'
            f'physics_material_override = SubResource("PM_{i}")\n'
            f'[node name="Visual" parent="{obj["name"]}" instance=ExtResource("{eid}")]\n'
            f'[node name="Collider" type="CollisionShape3D" parent="{obj["name"]}"]\n'
            f'transform = Transform3D(1, 0, 0, 0, 1, 0, 0, 0, 1, 0, {sy*0.5:.4f}, 0)\n'
            f'shape = SubResource("Box_{i}")\n'
        )

    load_steps = len(ext_lines) + len(sub_lines) + 1
    content = (
        f"[gd_scene load_steps={load_steps} format=3]\n\n"
        + "\n".join(ext_lines)
        + "\n\n"
        + "\n".join(sub_lines)
        + "\n"
        + "\n".join(node_lines)
    )
    p = out_dir / "scene.tscn"
    p.write_text(content, encoding="utf-8")
    return p


def write_unity_script(out_dir: Path, scene_name: str) -> Path:
    cs = f'''// Auto-generated Unity Editor Scene Builder for NVIDIA SimReady Scene: {scene_name}
// Place this file in Assets/Editor/ and run Tools -> SimReady -> Build Scene from Manifest.
#if UNITY_EDITOR
using System;
using System.IO;
using UnityEditor;
using UnityEngine;

public static class SimReadySceneBuilder
{{
    [Serializable] public class Vec3 {{ public float x, y, z; }}
    [Serializable] public class ColliderCfg {{ public string type; public float[] center_local; public float[] size_m; }}
    [Serializable] public class PhysicsCfg {{ public string body_type; public float mass_kg; public float static_friction; public float dynamic_friction; public float restitution; }}
    [Serializable] public class SceneObj {{ public string name; public string asset_id; public string glb_file; public float[] position; public float rotation_y_deg; public float scale; public ColliderCfg collider; public PhysicsCfg physics; }}
    [Serializable] public class Manifest {{ public string scene_name; public SceneObj[] objects; }}

    [MenuItem("Tools/SimReady/Build Scene from Manifest")]
    public static void BuildScene()
    {{
        string manifestPath = EditorUtility.OpenFilePanel("Select scene_manifest.json", Application.dataPath, "json");
        if (string.IsNullOrEmpty(manifestPath)) return;
        var manifest = JsonUtility.FromJson<Manifest>(File.ReadAllText(manifestPath));
        var root = new GameObject(manifest.scene_name ?? "SimReadyScene");

        foreach (var obj in manifest.objects)
        {{
            var go = new GameObject(obj.name);
            go.transform.SetParent(root.transform);
            go.transform.position = new Vector3(obj.position[0], obj.position[1], obj.position[2]);
            go.transform.rotation = Quaternion.Euler(0f, obj.rotation_y_deg, 0f);
            go.transform.localScale = Vector3.one * obj.scale;

            var bc = go.AddComponent<BoxCollider>();
            bc.center = new Vector3(obj.collider.center_local[0], obj.collider.center_local[1], obj.collider.center_local[2]);
            bc.size = new Vector3(obj.collider.size_m[0], obj.collider.size_m[1], obj.collider.size_m[2]);

            var pm = new PhysicsMaterial(obj.name + "_PhysMat")
            {{
                staticFriction = obj.physics.static_friction,
                dynamicFriction = obj.physics.dynamic_friction,
                bounciness = obj.physics.restitution
            }};
            bc.sharedMaterial = pm;

            if (obj.physics.body_type != "static")
            {{
                var rb = go.AddComponent<Rigidbody>();
                rb.mass = obj.physics.mass_kg;
            }}
        }}
        Debug.Log($"[SimReady] Built scene '{{manifest.scene_name}}' with {{manifest.objects.Length}} objects.");
    }}
}}
#endif
'''
    p = out_dir / "SimReadySceneBuilder.cs"
    p.write_text(cs, encoding="utf-8")
    return p


def write_blender_scene_script(out_dir: Path, scene_name: str) -> Path:
    py = f'''"""Auto-generated Blender 3D Scene Builder for NVIDIA SimReady Scene: {scene_name}
Run with: blender --python build_scene_blender.py
"""
import json, math
from pathlib import Path
import bpy

HERE = Path(__file__).resolve().parent
manifest = json.loads((HERE / "scene_manifest.json").read_text(encoding="utf-8"))

bpy.ops.wm.read_factory_settings(use_empty=True)
# Add floor plane with passive rigid body
bpy.ops.mesh.primitive_plane_add(size=10.0, location=(0, 0, 0))
floor = bpy.context.active_object
floor.name = "SimReady_Floor"
bpy.ops.rigidbody.object_add()
floor.rigid_body.type = "PASSIVE"

for obj in manifest["objects"]:
    glb_path = HERE / obj["glb_file"]
    bpy.ops.import_scene.gltf(filepath=str(glb_path))
    imported = list(bpy.context.selected_objects)
    parent = bpy.data.objects.new(obj["name"], None)
    bpy.context.collection.objects.link(parent)
    # Convert Y-up manifest coords (x, y, z) -> Blender Z-up (x, -z, y)
    x, y, z = obj["position"]
    parent.location = (x, -z, y)
    parent.rotation_euler = (0.0, 0.0, math.radians(obj["rotation_y_deg"]))
    sc = obj["scale"]
    parent.scale = (sc, sc, sc)
    for child in imported:
        if child.parent is None:
            child.parent = parent
        if child.type == "MESH":
            bpy.context.view_layer.objects.active = child
            bpy.ops.rigidbody.object_add()
            child.rigid_body.type = "PASSIVE" if obj["physics"]["body_type"] == "static" else "ACTIVE"
            child.rigid_body.mass = obj["physics"]["mass_kg"]
            child.rigid_body.friction = obj["physics"]["dynamic_friction"]
            child.rigid_body.restitution = obj["physics"]["restitution"]
            child.rigid_body.collision_shape = "CONVEX_HULL"

print(f"Built Blender scene '{{manifest['scene_name']}}' with {{len(manifest['objects'])}} SimReady assets.")
'''
    p = out_dir / "build_scene_blender.py"
    p.write_text(py, encoding="utf-8")
    return p


def write_threejs_viewer(
    out_dir: Path,
    manifest: dict[str, Any],
    embed_glb: bool = False,
) -> Path:
    embedded_map: dict[str, str] = {}
    if embed_glb:
        for obj in manifest["objects"]:
            rel = obj["glb_file"]
            if rel not in embedded_map:
                raw = (out_dir / rel).read_bytes()
                embedded_map[rel] = "data:model/gltf-binary;base64," + base64.b64encode(raw).decode("ascii")

    manifest_json = json.dumps(manifest, ensure_ascii=False)
    embedded_json = json.dumps(embedded_map)

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{manifest["scene_name"]} — NVIDIA SimReady 3D Scene</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f131a; color: #e6edf3; overflow: hidden; height: 100vh; display: flex;
    }}
    #viewport {{ flex: 1; position: relative; }}
    #sidebar {{
      width: 320px; background: #161b22; border-left: 1px solid #30363d;
      padding: 16px; overflow-y: auto; display: flex; flex-direction: column; gap: 12px;
      font-size: 13px;
    }}
    h1 {{ font-size: 16px; color: #76b900; }}
    h2 {{ font-size: 12px; text-transform: uppercase; letter-spacing: 0.06em; color: #8b949e; margin-top: 6px; }}
    .badge {{
      display: inline-block; background: #21262d; border: 1px solid #30363d;
      border-radius: 999px; padding: 2px 8px; font-size: 11px; color: #76b900;
    }}
    .controls {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    button {{
      background: #21262d; color: #e6edf3; border: 1px solid #30363d; border-radius: 6px;
      padding: 6px 10px; font-size: 12px; cursor: pointer;
    }}
    button:hover {{ background: #30363d; }}
    button.active {{ border-color: #76b900; color: #76b900; }}
    .card {{
      background: #0d1117; border: 1px solid #30363d; border-radius: 8px; padding: 10px;
      cursor: pointer; transition: border-color 0.15s;
    }}
    .card:hover, .card.selected {{ border-color: #76b900; }}
    .card-title {{ font-weight: 600; color: #f0f6fc; margin-bottom: 4px; }}
    .kv {{ color: #8b949e; font-size: 11px; line-height: 1.5; }}
    .kv b {{ color: #c9d1d9; }}
    #hud {{
      position: absolute; top: 12px; left: 12px; background: rgba(13,17,23,0.82);
      border: 1px solid #30363d; border-radius: 8px; padding: 8px 12px; font-size: 12px;
      backdrop-filter: blur(6px);
    }}
    #status {{ color: #76b900; font-weight: 600; }}
    .license-box {{
      font-size: 11px; color: #8b949e; background: #0d1117; border: 1px solid #30363d;
      border-radius: 8px; padding: 10px; line-height: 1.45;
    }}
    .license-box a {{ color: #58a6ff; text-decoration: none; }}
  </style>
  <script type="importmap">
  {{
    "imports": {{
      "three": "https://unpkg.com/three@0.170.0/build/three.module.js",
      "three/addons/": "https://unpkg.com/three@0.170.0/examples/jsm/"
    }}
  }}
  </script>
</head>
<body>
  <div id="viewport">
    <div id="hud">
      <div id="status">Cargando escena SimReady...</div>
      <div style="color:#8b949e;margin-top:2px;">Arrastra: rotar · Rueda: zoom · Click derecho: desplazar</div>
    </div>
  </div>
  <aside id="sidebar">
    <div>
      <h1>{manifest["scene_name"]}</h1>
      <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap;">
        <span class="badge">NVIDIA SimReady</span>
        <span class="badge">CC-BY-4.0</span>
        <span class="badge">Three.js PBR</span>
      </div>
    </div>
    <div class="controls">
      <button id="btnColliders" class="active">Colisiones: ON</button>
      <button id="btnGrid" class="active">Rejilla: ON</button>
      <button id="btnReset">Reset Cámara</button>
    </div>
    <h2>Objetos en Escena ({len(manifest["objects"])})</h2>
    <div id="objectList"></div>
    <h2>Licencia y Atribución</h2>
    <div class="license-box" id="licenseBox"></div>
  </aside>

  <script type="module">
    import * as THREE from 'three';
    import {{ OrbitControls }} from 'three/addons/controls/OrbitControls.js';
    import {{ GLTFLoader }} from 'three/addons/loaders/GLTFLoader.js';
    import {{ RoomEnvironment }} from 'three/addons/environments/RoomEnvironment.js';
    import {{ MeshoptDecoder }} from 'three/addons/libs/meshopt_decoder.module.js';

    const MANIFEST = {manifest_json};
    const EMBEDDED_GLBS = {embedded_json};

    const container = document.getElementById('viewport');
    const renderer = new THREE.WebGLRenderer({{ antialias: true }});
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.setSize(container.clientWidth, container.clientHeight);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.1;
    container.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x11161f);
    const pmrem = new THREE.PMREMGenerator(renderer);
    scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;

    const camera = new THREE.PerspectiveCamera(45, container.clientWidth / container.clientHeight, 0.05, 100);
    camera.position.set(2.2, 1.6, 2.4);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.target.set(0, 0.35, 0);

    // Studio lighting
    const hemi = new THREE.HemisphereLight(0xdce8ff, 0x262b33, 0.7);
    scene.add(hemi);
    const dir = new THREE.DirectionalLight(0xffffff, 2.0);
    dir.position.set(4, 6, 4);
    dir.castShadow = true;
    dir.shadow.mapSize.set(2048, 2048);
    dir.shadow.camera.near = 0.5;
    dir.shadow.camera.far = 20;
    const d = 3.5;
    dir.shadow.camera.left = -d; dir.shadow.camera.right = d;
    dir.shadow.camera.top = d; dir.shadow.camera.bottom = -d;
    scene.add(dir);

    // Ground plane & grid
    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(12, 12),
      new THREE.MeshStandardMaterial({{ color: 0x1b222c, roughness: 0.85, metalness: 0.05 }})
    );
    floor.rotation.x = -Math.PI / 2;
    floor.receiveShadow = true;
    scene.add(floor);

    const grid = new THREE.GridHelper(10, 20, 0x3b4656, 0x222933);
    grid.position.y = 0.002;
    scene.add(grid);

    const colliderGroup = new THREE.Group();
    scene.add(colliderGroup);

    const loader = new GLTFLoader();
    loader.setMeshoptDecoder(MeshoptDecoder);
    const listEl = document.getElementById('objectList');
    const licEl = document.getElementById('licenseBox');
    const statusEl = document.getElementById('status');

    let loadedCount = 0;
    const uniqueAssets = new Map();

    for (const obj of MANIFEST.objects) {{
      uniqueAssets.set(obj.asset_id, obj.licensing);
      const url = EMBEDDED_GLBS[obj.glb_file] || obj.glb_file;

      // Collider wireframe box
      const [cw, ch, cd] = obj.collider.size_m;
      const boxGeo = new THREE.BoxGeometry(cw, ch, cd);
      const edges = new THREE.EdgesGeometry(boxGeo);
      const wireColor = obj.physics.body_type === 'static' ? 0x58a6ff : 0x76b900;
      const wire = new THREE.LineSegments(edges, new THREE.LineBasicMaterial({{ color: wireColor }}));
      wire.position.set(obj.position[0], obj.position[1] + ch * 0.5, obj.position[2]);
      wire.rotation.y = THREE.MathUtils.degToRad(obj.rotation_y_deg);
      colliderGroup.add(wire);

      // Sidebar card
      const card = document.createElement('div');
      card.className = 'card';
      const optLine = obj.optimization
        ? `<br/><b>Opt:</b> ${{obj.optimization.triangles_after.toLocaleString('es-ES')}} tris (-${{obj.optimization.triangle_reduction_pct}}%) · ${{obj.optimization.size_mb_after}} MB (-${{obj.optimization.size_reduction_pct}}%)`
        : '';
      card.innerHTML = `
        <div class="card-title">${{obj.name}}</div>
        <div class="kv">
          <b>Asset:</b> ${{obj.asset_id}}<br/>
          <b>Dim (m):</b> ${{cw.toFixed(2)}} × ${{ch.toFixed(2)}} × ${{cd.toFixed(2)}}<br/>
          <b>Pos:</b> (${{obj.position.map(v => v.toFixed(2)).join(', ')}}) · <b>Soporte:</b> ${{obj.support}}<br/>
          <b>Física:</b> ${{obj.physics.body_type}} · ${{obj.physics.mass_kg}} kg · μ=${{obj.physics.dynamic_friction}} · e=${{obj.physics.restitution}}${{optLine}}
        </div>
      `;
      card.onclick = () => {{
        document.querySelectorAll('.card').forEach(c => c.classList.remove('selected'));
        card.classList.add('selected');
        controls.target.set(obj.position[0], obj.position[1] + ch * 0.5, obj.position[2]);
      }};
      listEl.appendChild(card);

      loader.load(url, (gltf) => {{
        const root = gltf.scene;
        root.position.set(obj.position[0], obj.position[1], obj.position[2]);
        root.rotation.y = THREE.MathUtils.degToRad(obj.rotation_y_deg);
        root.scale.setScalar(obj.scale);

        const ov = obj.material_override || {{}};
        root.traverse((child) => {{
          if (child.isMesh) {{
            child.castShadow = true;
            child.receiveShadow = true;
            if (child.material) {{
              if (typeof ov.roughness_scale === 'number') child.material.roughness *= ov.roughness_scale;
              if (typeof ov.metalness === 'number') child.material.metalness = ov.metalness;
              if (ov.tint_hex) child.material.color.multiply(new THREE.Color(ov.tint_hex));
            }}
          }}
        }});
        scene.add(root);
        loadedCount++;
        statusEl.textContent = `Escena lista: ${{loadedCount}}/${{MANIFEST.objects.length}} modelos SimReady cargados`;
      }}, undefined, (err) => {{
        console.error('Failed loading', obj.asset_id, err);
        statusEl.textContent = `Error cargando ${{obj.asset_id}}`;
      }});
    }}

    // Render license & attribution summary
    let licHtml = 'Recursos oficiales de <b>NVIDIA SimReady Assets</b> bajo licencia <b>CC-BY-4.0</b>:<br/><br/>';
    for (const [aid, lic] of uniqueAssets.entries()) {{
      licHtml += `• <a href="${{lic.source_url}}" target="_blank">${{aid}}</a> (${{lic.license}})<br/>`;
    }}
    licEl.innerHTML = licHtml;

    // UI Controls
    document.getElementById('btnColliders').onclick = (e) => {{
      colliderGroup.visible = !colliderGroup.visible;
      e.target.classList.toggle('active', colliderGroup.visible);
      e.target.textContent = `Colisiones: ${{colliderGroup.visible ? 'ON' : 'OFF'}}`;
    }};
    document.getElementById('btnGrid').onclick = (e) => {{
      grid.visible = !grid.visible;
      e.target.classList.toggle('active', grid.visible);
      e.target.textContent = `Rejilla: ${{grid.visible ? 'ON' : 'OFF'}}`;
    }};
    document.getElementById('btnReset').onclick = () => {{
      camera.position.set(2.2, 1.6, 2.4);
      controls.target.set(0, 0.35, 0);
    }};

    window.addEventListener('resize', () => {{
      camera.aspect = container.clientWidth / container.clientHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(container.clientWidth, container.clientHeight);
    }});

    function animate() {{
      requestAnimationFrame(animate);
      controls.update();
      renderer.render(scene, camera);
    }}
    animate();
  </script>
</body>
</html>
"""
    p = out_dir / "index.html"
    p.write_text(html, encoding="utf-8")
    return p


def build_scene(
    spec_path: Path,
    target: str,
    out_dir: Path,
    cache_dir: Path,
    index_path: Path,
    max_tex_size: int | None = None,
    embed_glb: bool = False,
    offline_cache: bool = False,
    *,
    optimize: bool = False,
    reduce_percent: float = 70.0,
    simplify_error: float = 0.01,
    opt_max_tex_size: int | None = None,
    crease_angle: float = 60.0,
    lock_borders: bool = False,
    quantize: bool = False,
    meshopt_compress: bool = False,
    gltfpack_cmd: str | None = None,
) -> dict[str, Any]:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    scene_name = spec.get("scene_name", spec_path.stem)
    spec_objects = spec.get("objects", [])
    if not spec_objects:
        raise ValueError("scene_spec.json has no objects.")

    # 1. Resolve all object asset IDs (explicit or natural language query)
    resolved_ids: list[str] = []
    for obj in spec_objects:
        if obj.get("asset_id"):
            aid = obj["asset_id"]
        elif obj.get("query"):
            hits = catalog.search_index(
                index_path, obj["query"],
                domain=obj.get("domain"),
                category=obj.get("category"),
                material=obj.get("material"),
                limit=1,
            )
            if not hits:
                raise RuntimeError(f"No SimReady asset matched query: {obj['query']!r}")
            aid = hits[0]["id"]
        else:
            raise ValueError(f"Scene object must specify `asset_id` or `query`: {obj}")
        obj["resolved_asset_id"] = aid
        if aid not in resolved_ids:
            resolved_ids.append(aid)

    # 2. Fetch unique assets without duplicates
    reg = fetcher.load_registry(cache_dir)
    fetch_summary: list[dict[str, Any]] = []
    local_dirs: dict[str, Path] = {}
    for aid in resolved_ids:
        res = fetcher.fetch_asset(aid, cache_dir, reg, full=False, offline_cache=offline_cache)
        fetch_summary.append({"asset_id": aid, "status": res["status"], "bytes_downloaded": res.get("bytes_downloaded", 0)})
        local_dirs[aid] = Path(res["local_dir"])

    # 3. Inspect & convert each unique asset once for target engine
    assets_out = out_dir / "assets"
    assets_out.mkdir(parents=True, exist_ok=True)
    asset_reports: dict[str, dict[str, Any]] = {}
    opt_comparisons: list[dict[str, Any]] = []
    for aid in resolved_ids:
        asset_reports[aid] = conv.convert_asset(
            local_dirs[aid],
            target=target,
            out_dir=assets_out,
            max_tex_size=max_tex_size,
            optimize=optimize,
            reduce_percent=reduce_percent,
            simplify_error=simplify_error,
            opt_max_tex_size=opt_max_tex_size,
            crease_angle=crease_angle,
            lock_borders=lock_borders,
            quantize=quantize,
            meshopt_compress=meshopt_compress,
            gltfpack_cmd=gltfpack_cmd,
        )
        if optimize and "optimization" in asset_reports[aid]:
            opt_comparisons.append(asset_reports[aid]["optimization"])

    # 4. Compute grounded, collision-free placements
    placed = resolve_scene_placements(spec_objects, asset_reports)

    # 5. Assemble universal scene manifest
    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "scene_name": scene_name,
        "target_engine": target,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "fetch_summary": fetch_summary,
        "objects": placed,
    }
    if opt_comparisons:
        tri_before = sum(c["original"]["triangles"] for c in opt_comparisons)
        tri_after = sum(c["optimized"]["triangles"] for c in opt_comparisons)
        sz_before = sum(c["original"]["file_size_bytes"] for c in opt_comparisons)
        sz_after = sum(c["optimized"]["file_size_bytes"] for c in opt_comparisons)
        manifest["optimization_summary"] = {
            "enabled": True,
            "unique_assets_optimized": len(opt_comparisons),
            "reduce_percent_requested": reduce_percent,
            "simplify_error": simplify_error,
            "total_triangles_before": tri_before,
            "total_triangles_after": tri_after,
            "triangle_reduction_pct": round((1.0 - tri_after / tri_before) * 100.0, 2) if tri_before else 0.0,
            "total_size_bytes_before": sz_before,
            "total_size_bytes_after": sz_after,
            "size_reduction_pct": round((1.0 - sz_after / sz_before) * 100.0, 2) if sz_before else 0.0,
        }
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "scene_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    # 6. Preserve license & attribution
    attr_path = write_attributions(out_dir, asset_reports)

    # 7. Generate target engine scene output
    generated_files = [str(manifest_path), str(attr_path)]
    if opt_comparisons:
        cmp_html = opt.write_comparison_html(
            opt_comparisons,
            out_dir / "compare_optimization.html",
            embed_glb=embed_glb,
            title=f"SimReady Comparador — {scene_name}",
        )
        generated_files.append(str(cmp_html))
    if target == "threejs":
        generated_files.append(str(write_threejs_viewer(out_dir, manifest, embed_glb=embed_glb)))
    elif target == "godot":
        generated_files.append(str(write_godot_scene(out_dir, scene_name, placed)))
    elif target == "unity":
        generated_files.append(str(write_unity_script(out_dir, scene_name)))
    elif target == "blender":
        generated_files.append(str(write_blender_scene_script(out_dir, scene_name)))

    result_summary: dict[str, Any] = {
        "scene_name": scene_name,
        "target_engine": target,
        "unique_assets": len(resolved_ids),
        "placed_instances": len(placed),
        "fetch_summary": fetch_summary,
        "generated_files": generated_files,
    }
    if "optimization_summary" in manifest:
        result_summary["optimization_summary"] = manifest["optimization_summary"]
    return result_summary


def main() -> int:
    parser = argparse.ArgumentParser(description="NVIDIA SimReady Automated 3D Scene Builder")
    parser.add_argument("--spec", type=Path, required=True, help="Path to scene_spec.json")
    parser.add_argument("--target", choices=list(conv.ENGINE_PROFILES.keys()), default="threejs")
    parser.add_argument("--out", type=Path, required=True, help="Output scene directory")
    parser.add_argument("--cache", type=Path, default=Path("./simready_cache"))
    parser.add_argument("--index", type=Path, default=catalog.DEFAULT_INDEX)
    parser.add_argument("--max-tex-size", type=int, default=None)
    parser.add_argument("--optimize", action="store_true", help="Export non-destructive optimized GLBs via Meshoptimizer (gltfpack) and use them in the scene")
    parser.add_argument("--reduce-percent", type=float, default=70.0, help="Target polygon reduction percentage [0-99] when --optimize is enabled (default: 70)")
    parser.add_argument("--simplify-error", type=float, default=0.01, help="Max simplification error ratio (0-1, default: 0.01)")
    parser.add_argument("--opt-max-tex-size", type=int, default=None, help="Optional separate max texture size for optimized GLBs only")
    parser.add_argument("--crease-angle", type=float, default=60.0, help="Smooth normal crease angle in degrees (default: 60)")
    parser.add_argument("--lock-borders", action="store_true", help="Lock open mesh border vertices during simplification")
    parser.add_argument("--quantize", action="store_true", help="Enable KHR_mesh_quantization in optimized GLBs")
    parser.add_argument("--meshopt-compress", action="store_true", help="Enable EXT_meshopt_compression (requires MeshoptDecoder in Three.js)")
    parser.add_argument("--gltfpack-cmd", type=str, default=None, help="Override gltfpack executable command")
    parser.add_argument("--embed-glb", action="store_true", help="Embed GLBs as base64 in Three.js HTML viewer")
    parser.add_argument("--offline-cache", action="store_true")
    parser.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args()
    summary = build_scene(
        spec_path=args.spec,
        target=args.target,
        out_dir=args.out,
        cache_dir=args.cache,
        index_path=args.index,
        max_tex_size=args.max_tex_size,
        embed_glb=args.embed_glb,
        offline_cache=args.offline_cache,
        optimize=args.optimize,
        reduce_percent=args.reduce_percent,
        simplify_error=args.simplify_error,
        opt_max_tex_size=args.opt_max_tex_size,
        crease_angle=args.crease_angle,
        lock_borders=args.lock_borders,
        quantize=args.quantize,
        meshopt_compress=args.meshopt_compress,
        gltfpack_cmd=args.gltfpack_cmd,
    )
    if args.as_json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(f"Built scene '{summary['scene_name']}' for {summary['target_engine']}:")
        print(f"  Unique assets:    {summary['unique_assets']}")
        print(f"  Placed instances: {summary['placed_instances']}")
        if "optimization_summary" in summary:
            o = summary["optimization_summary"]
            print(
                f"  Optimization:     {o['total_triangles_before']:,} -> {o['total_triangles_after']:,} tris "
                f"(-{o['triangle_reduction_pct']:.1f}%) | "
                f"{o['total_size_bytes_before']/1048576:.2f} -> {o['total_size_bytes_after']/1048576:.2f} MB "
                f"(-{o['size_reduction_pct']:.1f}%)"
            )
        for f in summary["generated_files"]:
            print(f"  Output:           {f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
