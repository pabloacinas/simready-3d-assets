#!/usr/bin/env python3
"""
NVIDIA SimReady Assets — Optional GLB Optimization & Before/After Comparison Stage.

Uses Meshoptimizer (`gltfpack`, native binary or `npx --yes gltfpack`) together with
existing texture-resizing utilities from `simready_inspect_convert.py` to:
  1. Reduce polygon count by a configurable percentage while preserving silhouette,
     UV coordinates, PBR materials, and smooth normals.
  2. Cap maximum embedded texture resolution (reusing `resize_pil_image`) and
     deduplicate identical embedded textures (e.g. shared/duplicated ORM maps).
  3. Export optimized `.glb` files non-destructively (never modifying originals)
     while preserving CC-BY-4.0 attribution and physics metadata in glTF headers.
  4. Compare triangles, vertices, file size, textures, attributes, and visual
     appearance (via an interactive side-by-side Three.js HTML viewer).

Usage:
  python3 simready_optimize.py optimize model.glb [--out model_optimized.glb] [--reduce-percent 70] [--max-tex-size 512]
  python3 simready_optimize.py optimize ./converted_assets --out ./optimized_assets --reduce-percent 65 --compare-html ./compare.html
  python3 simready_optimize.py compare original.glb optimized.glb [--out-html compare.html] [--embed-glb]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image
import pygltflib

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import simready_inspect_convert as conv  # noqa: E402


DEFAULT_REDUCE_PERCENT = 70.0
DEFAULT_SIMPLIFY_ERROR = 0.01
DEFAULT_CREASE_ANGLE = 60.0


def resolve_gltfpack_command(custom_cmd: str | None = None) -> list[str]:
    """Return command prefix to execute Meshoptimizer `gltfpack`."""
    if custom_cmd:
        parts = shlex.split(custom_cmd)
        if not parts:
            raise ValueError("--gltfpack-cmd cannot be empty.")
        return parts

    native = shutil.which("gltfpack")
    if native:
        return [native]

    npx = shutil.which("npx")
    if npx:
        return [npx, "--yes", "gltfpack"]

    raise RuntimeError(
        "Could not locate `gltfpack` or `npx`. Install Meshoptimizer's `gltfpack` "
        "(https://github.com/zeux/meshoptimizer/releases) or install Node.js/npm "
        "so `npx --yes gltfpack` can run automatically."
    )


def _extract_image_bytes(gltf: pygltflib.GLTF2, blob: bytes, img: pygltflib.Image) -> tuple[bytes | None, str]:
    """Extract raw image bytes and mimeType from a GLB image entry."""
    mime = img.mimeType or "image/png"
    if img.bufferView is not None and 0 <= img.bufferView < len(gltf.bufferViews):
        bv = gltf.bufferViews[img.bufferView]
        offset = bv.byteOffset or 0
        length = bv.byteLength or 0
        return blob[offset : offset + length], mime
    if img.uri and img.uri.startswith("data:"):
        header, _, b64 = img.uri.partition(",")
        if ";base64" in header:
            if ":" in header and ";" in header:
                mime = header.split(":", 1)[1].split(";", 1)[0] or mime
            return base64.b64decode(b64), mime
    return None, mime


def _primitive_triangle_count(gltf: pygltflib.GLTF2, prim: pygltflib.Primitive) -> int:
    mode = prim.mode if prim.mode is not None else pygltflib.TRIANGLES
    if prim.indices is not None and 0 <= prim.indices < len(gltf.accessors):
        count = gltf.accessors[prim.indices].count
    elif prim.attributes.POSITION is not None and 0 <= prim.attributes.POSITION < len(gltf.accessors):
        count = gltf.accessors[prim.attributes.POSITION].count
    else:
        return 0

    if mode == pygltflib.TRIANGLES:
        return count // 3
    if mode in (pygltflib.TRIANGLE_STRIP, pygltflib.TRIANGLE_FAN):
        return max(0, count - 2)
    return 0


def inspect_glb(glb_path: Path) -> dict[str, Any]:
    """Inspect geometry, texture, material, extension, and license metadata of a GLB file."""
    p = glb_path.resolve()
    gltf = pygltflib.GLTF2.load_binary(str(p))
    blob = gltf.binary_blob() or b""

    total_triangles = 0
    total_vertices = 0
    primitive_count = 0
    has_uvs = False
    has_normals = False

    for mesh in gltf.meshes or []:
        for prim in mesh.primitives or []:
            primitive_count += 1
            total_triangles += _primitive_triangle_count(gltf, prim)
            pos_idx = prim.attributes.POSITION
            if pos_idx is not None and 0 <= pos_idx < len(gltf.accessors):
                total_vertices += gltf.accessors[pos_idx].count
            if prim.attributes.TEXCOORD_0 is not None:
                has_uvs = True
            if prim.attributes.NORMAL is not None:
                has_normals = True

    textures_info: list[dict[str, Any]] = []
    unique_hashes: set[str] = set()
    max_tex_dim = 0
    total_image_bytes = 0

    for idx, img in enumerate(gltf.images or []):
        raw, mime = _extract_image_bytes(gltf, blob, img)
        if not raw:
            continue
        h = hashlib.sha256(raw).hexdigest()
        unique_hashes.add(h)
        total_image_bytes += len(raw)
        w, h_px, mode_str = 0, 0, ""
        try:
            with Image.open(io.BytesIO(raw)) as pil_im:
                w, h_px = pil_im.size
                mode_str = pil_im.mode
                max_tex_dim = max(max_tex_dim, w, h_px)
        except Exception:
            pass
        textures_info.append({
            "index": idx,
            "mime_type": mime,
            "width": w,
            "height": h_px,
            "mode": mode_str,
            "size_bytes": len(raw),
            "sha256_prefix": h[:12],
        })

    asset_copyright = gltf.asset.copyright if gltf.asset else None
    asset_extras = dict(gltf.asset.extras) if (gltf.asset and isinstance(gltf.asset.extras, dict)) else {}

    return {
        "path": str(p),
        "file_name": p.name,
        "file_size_bytes": p.stat().st_size,
        "mesh_count": len(gltf.meshes or []),
        "primitive_count": primitive_count,
        "material_count": len(gltf.materials or []),
        "triangles": int(total_triangles),
        "vertices": int(total_vertices),
        "has_uvs": has_uvs,
        "has_normals": has_normals,
        "image_count": len(gltf.images or []),
        "unique_image_count": len(unique_hashes),
        "total_image_bytes": total_image_bytes,
        "max_texture_size": max_tex_dim,
        "textures": textures_info,
        "extensions_used": list(gltf.extensionsUsed or []),
        "extensions_required": list(gltf.extensionsRequired or []),
        "copyright": asset_copyright or "",
        "extras": asset_extras,
    }


def preprocess_glb_textures(
    in_glb: Path,
    out_glb: Path,
    max_tex_size: int | None = None,
    deduplicate_images: bool = True,
) -> dict[str, Any]:
    """
    Resize oversized embedded textures (reusing `simready_inspect_convert.resize_pil_image`)
    and deduplicate identical image blobs before passing the GLB to `gltfpack`.
    """
    gltf = pygltflib.GLTF2.load_binary(str(in_glb))
    blob = bytearray(gltf.binary_blob() or b"")
    images = gltf.images or []

    if not images:
        shutil.copy2(in_glb, out_glb)
        return {"resized_count": 0, "dedup_removed": 0}

    resized_count = 0
    seen_hashes: dict[str, int] = {}
    remap: dict[int, int] = {}
    new_images: list[pygltflib.Image] = []

    for idx, img in enumerate(images):
        raw, mime = _extract_image_bytes(gltf, bytes(blob), img)
        if not raw:
            remap[idx] = len(new_images)
            new_images.append(img)
            continue

        final_bytes = raw
        final_mime = mime
        needs_new_bv = False

        if max_tex_size is not None and max_tex_size > 0:
            try:
                with Image.open(io.BytesIO(raw)) as pil_im:
                    if max(pil_im.size) > max_tex_size:
                        resized = conv.resize_pil_image(pil_im, max_tex_size)
                        buf = io.BytesIO()
                        if mime == "image/jpeg" and resized.mode == "RGB":
                            resized.save(buf, format="JPEG", quality=90, optimize=True)
                            final_mime = "image/jpeg"
                        else:
                            resized.save(buf, format="PNG", optimize=True)
                            final_mime = "image/png"
                        final_bytes = buf.getvalue()
                        resized_count += 1
                        needs_new_bv = True
            except Exception:
                pass

        h = hashlib.sha256(final_bytes).hexdigest()
        if deduplicate_images and h in seen_hashes:
            remap[idx] = seen_hashes[h]
            continue

        if needs_new_bv or img.bufferView is None:
            # Pad binary blob to 4-byte glTF alignment
            pad = (-len(blob)) % 4
            if pad:
                blob.extend(b"\x00" * pad)
            offset = len(blob)
            blob.extend(final_bytes)
            new_bv_idx = len(gltf.bufferViews)
            gltf.bufferViews.append(
                pygltflib.BufferView(
                    buffer=0,
                    byteOffset=offset,
                    byteLength=len(final_bytes),
                )
            )
            new_img = pygltflib.Image(
                bufferView=new_bv_idx,
                mimeType=final_mime,
                name=img.name,
            )
        else:
            new_img = img

        new_idx = len(new_images)
        seen_hashes[h] = new_idx
        remap[idx] = new_idx
        new_images.append(new_img)

    dedup_removed = len(images) - len(new_images)
    for tex in gltf.textures or []:
        if tex.source in remap:
            tex.source = remap[tex.source]

    gltf.images = new_images
    if gltf.buffers:
        gltf.buffers[0].byteLength = len(blob)
    gltf.set_binary_blob(bytes(blob))
    gltf.save_binary(str(out_glb))
    return {"resized_count": resized_count, "dedup_removed": dedup_removed}


def restore_gltf_metadata(
    glb_path: Path,
    original_info: dict[str, Any],
    optimization_meta: dict[str, Any],
) -> None:
    """Restore CC-BY-4.0 copyright & original extras stripped by gltfpack and attach optimization info."""
    gltf = pygltflib.GLTF2.load_binary(str(glb_path))
    if original_info.get("copyright"):
        gltf.asset.copyright = original_info["copyright"]
    gltf.asset.generator = "simready-assets-skill (OpenUSD -> glTF 2.0 + meshoptimizer/gltfpack)"

    merged_extras = dict(original_info.get("extras") or {})
    merged_extras["optimization"] = optimization_meta
    gltf.asset.extras = merged_extras
    gltf.save_binary(str(glb_path))


def _pct_change(before: int | float, after: int | float) -> float:
    if before <= 0:
        return 0.0
    return round((1.0 - (after / before)) * 100.0, 2)


def build_comparison(
    original_info: dict[str, Any],
    optimized_info: dict[str, Any],
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build structured before/after comparison metrics."""
    tri_before = original_info["triangles"]
    tri_after = optimized_info["triangles"]
    vtx_before = original_info["vertices"]
    vtx_after = optimized_info["vertices"]
    sz_before = original_info["file_size_bytes"]
    sz_after = optimized_info["file_size_bytes"]

    asset_id = (
        original_info.get("extras", {}).get("simready_asset_id")
        or Path(original_info["path"]).stem
    )

    return {
        "asset_id": asset_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "parameters": params or {},
        "original": {
            "path": original_info["path"],
            "file_size_bytes": sz_before,
            "file_size_mb": round(sz_before / (1024 * 1024), 3),
            "triangles": tri_before,
            "vertices": vtx_before,
            "mesh_count": original_info["mesh_count"],
            "material_count": original_info["material_count"],
            "image_count": original_info["image_count"],
            "unique_image_count": original_info["unique_image_count"],
            "max_texture_size": original_info["max_texture_size"],
            "has_uvs": original_info["has_uvs"],
            "has_normals": original_info["has_normals"],
            "extensions_required": original_info["extensions_required"],
            "has_copyright": bool(original_info["copyright"]),
        },
        "optimized": {
            "path": optimized_info["path"],
            "file_size_bytes": sz_after,
            "file_size_mb": round(sz_after / (1024 * 1024), 3),
            "triangles": tri_after,
            "vertices": vtx_after,
            "mesh_count": optimized_info["mesh_count"],
            "material_count": optimized_info["material_count"],
            "image_count": optimized_info["image_count"],
            "unique_image_count": optimized_info["unique_image_count"],
            "max_texture_size": optimized_info["max_texture_size"],
            "has_uvs": optimized_info["has_uvs"],
            "has_normals": optimized_info["has_normals"],
            "extensions_required": optimized_info["extensions_required"],
            "has_copyright": bool(optimized_info["copyright"]),
        },
        "delta": {
            "triangles_removed": tri_before - tri_after,
            "triangle_reduction_pct": _pct_change(tri_before, tri_after),
            "vertices_removed": vtx_before - vtx_after,
            "vertex_reduction_pct": _pct_change(vtx_before, vtx_after),
            "bytes_saved": sz_before - sz_after,
            "size_reduction_pct": _pct_change(sz_before, sz_after),
        },
        "quality_checks": {
            "uvs_preserved": (not original_info["has_uvs"]) or optimized_info["has_uvs"],
            "materials_preserved": optimized_info["material_count"] == original_info["material_count"],
            "copyright_preserved": (not original_info["copyright"]) or (optimized_info["copyright"] == original_info["copyright"]),
            "smooth_normals_available": optimized_info["has_normals"],
            "zero_decoder_required": "EXT_meshopt_compression" not in optimized_info["extensions_required"],
        },
    }


def optimize_glb(
    input_glb: Path,
    output_glb: Path | None = None,
    *,
    reduce_percent: float = DEFAULT_REDUCE_PERCENT,
    simplify_error: float = DEFAULT_SIMPLIFY_ERROR,
    max_tex_size: int | None = None,
    crease_angle: float = DEFAULT_CREASE_ANGLE,
    lock_borders: bool = False,
    quantize: bool = False,
    meshopt_compress: bool = False,
    deduplicate_textures: bool = True,
    gltfpack_cmd: str | None = None,
    write_report: bool = True,
    report_path: Path | None = None,
) -> dict[str, Any]:
    """
    Optimize a GLB model non-destructively using Meshoptimizer (`gltfpack`).
    Never modifies `input_glb`. Returns a full before/after comparison report.
    """
    src = input_glb.resolve()
    if not src.exists():
        raise FileNotFoundError(f"Input GLB not found: {src}")
    if not (0.0 <= reduce_percent < 100.0):
        raise ValueError(f"reduce_percent must be in [0, 100), got {reduce_percent}")
    if not (0.0 < simplify_error <= 1.0):
        raise ValueError(f"simplify_error must be in (0, 1], got {simplify_error}")

    if output_glb is None:
        dst = src.with_name(f"{src.stem}_optimized.glb")
    else:
        dst = output_glb.resolve()
        if dst.is_dir():
            dst = dst / f"{src.stem}_optimized.glb"

    if dst == src:
        raise ValueError(
            f"Output path matches input path ({src}). Refusing to overwrite original GLB."
        )

    dst.parent.mkdir(parents=True, exist_ok=True)
    original_info = inspect_glb(src)
    cmd_prefix = resolve_gltfpack_command(gltfpack_cmd)

    with tempfile.TemporaryDirectory(prefix="simready_opt_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        staged_in = tmp_dir / "staged_in.glb"
        gp_report = tmp_dir / "gltfpack_report.json"

        tex_stats = preprocess_glb_textures(
            src,
            staged_in,
            max_tex_size=max_tex_size,
            deduplicate_images=deduplicate_textures,
        )

        cmd = list(cmd_prefix) + ["-i", str(staged_in), "-o", str(dst)]
        keep_ratio = max(0.01, min(1.0, 1.0 - (reduce_percent / 100.0)))
        if reduce_percent > 0.0:
            cmd.extend(["-si", f"{keep_ratio:.4f}", "-se", f"{simplify_error:.4f}", "-sv"])
            if lock_borders:
                cmd.append("-slb")

        if crease_angle > 0.0:
            cmd.extend(["-gn", f"{crease_angle:g}"])

        cmd.extend(["-kn", "-km", "-ke", "-kv"])

        if meshopt_compress:
            cmd.append("-c")
        elif not quantize:
            cmd.append("-noq")

        cmd.extend(["-r", str(gp_report)])

        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(
                f"gltfpack failed (exit {proc.returncode}):\n"
                f"CMD: {' '.join(cmd)}\n"
                f"STDERR: {proc.stderr.strip()}\n"
                f"STDOUT: {proc.stdout.strip()}"
            )

    # First pass inspect before restoring metadata so we know exact output stats
    raw_opt_info = inspect_glb(dst)
    params = {
        "tool": "meshoptimizer/gltfpack",
        "reduce_percent_requested": round(float(reduce_percent), 2),
        "keep_ratio_requested": round(float(keep_ratio), 4),
        "simplify_error": round(float(simplify_error), 4),
        "max_tex_size": max_tex_size,
        "crease_angle_deg": crease_angle,
        "lock_borders": lock_borders,
        "quantize": bool(quantize or meshopt_compress),
        "meshopt_compress": meshopt_compress,
        "deduplicate_textures": deduplicate_textures,
        "textures_resized": tex_stats["resized_count"],
        "duplicate_images_removed": tex_stats["dedup_removed"],
    }

    opt_extras = {
        **params,
        "triangles_before": original_info["triangles"],
        "triangles_after": raw_opt_info["triangles"],
        "triangle_reduction_pct": _pct_change(original_info["triangles"], raw_opt_info["triangles"]),
        "size_bytes_before": original_info["file_size_bytes"],
        "size_bytes_after": raw_opt_info["file_size_bytes"],
    }
    restore_gltf_metadata(dst, original_info, opt_extras)

    # Re-inspect final GLB (exact byte size & restored copyright)
    optimized_info = inspect_glb(dst)
    comparison = build_comparison(original_info, optimized_info, params=params)

    if write_report:
        rp = report_path.resolve() if report_path else dst.with_name(f"{dst.stem}_report.json")
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(comparison, indent=2, ensure_ascii=False), encoding="utf-8")
        comparison["report_path"] = str(rp)

    return comparison


def write_comparison_html(
    comparisons: list[dict[str, Any]],
    out_html: Path,
    *,
    embed_glb: bool = False,
    title: str = "SimReady — Comparador Visual de Optimización GLB",
) -> Path:
    """
    Generate a standalone Three.js interactive HTML viewer comparing Original vs Optimized
    GLBs side-by-side (or overlaid A/B) with wireframe toggle and live metrics.
    """
    if not comparisons:
        raise ValueError("comparisons list cannot be empty.")

    out_html = out_html.resolve()
    out_html.parent.mkdir(parents=True, exist_ok=True)

    items_payload: list[dict[str, Any]] = []
    for comp in comparisons:
        orig_path = Path(comp["original"]["path"])
        opt_path = Path(comp["optimized"]["path"])

        if embed_glb:
            orig_url = "data:model/gltf-binary;base64," + base64.b64encode(orig_path.read_bytes()).decode("ascii")
            opt_url = "data:model/gltf-binary;base64," + base64.b64encode(opt_path.read_bytes()).decode("ascii")
        else:
            orig_url = os.path.relpath(orig_path, out_html.parent).replace("\\", "/")
            opt_url = os.path.relpath(opt_path, out_html.parent).replace("\\", "/")

        items_payload.append({
            "asset_id": comp["asset_id"],
            "original_url": orig_url,
            "optimized_url": opt_url,
            "comparison": comp,
        })

    items_json = json.dumps(items_payload, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title}</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f131a; color: #e6edf3; overflow: hidden; height: 100vh; display: flex;
    }}
    #viewport {{ flex: 1; position: relative; }}
    #sidebar {{
      width: 360px; background: #161b22; border-left: 1px solid #30363d;
      padding: 16px; overflow-y: auto; display: flex; flex-direction: column; gap: 12px;
      font-size: 13px;
    }}
    h1 {{ font-size: 15px; color: #76b900; }}
    h2 {{ font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: #8b949e; margin-top: 4px; }}
    .controls {{ display: flex; flex-wrap: wrap; gap: 6px; }}
    button {{
      background: #21262d; color: #e6edf3; border: 1px solid #30363d; border-radius: 6px;
      padding: 6px 10px; font-size: 12px; cursor: pointer;
    }}
    button:hover {{ background: #30363d; }}
    button.active {{ border-color: #76b900; color: #76b900; }}
    .asset-list {{ display: flex; flex-direction: column; gap: 6px; }}
    .asset-btn {{
      text-align: left; padding: 8px 10px; border-radius: 8px; background: #0d1117;
      border: 1px solid #30363d; color: #e6edf3; cursor: pointer;
    }}
    .asset-btn.selected {{ border-color: #76b900; background: #131c15; }}
    .asset-btn .sub {{ font-size: 11px; color: #8b949e; margin-top: 2px; }}
    table.metrics {{ width: 100%; border-collapse: collapse; font-size: 12px; background: #0d1117; border-radius: 8px; overflow: hidden; }}
    table.metrics th, table.metrics td {{ padding: 6px 8px; border-bottom: 1px solid #21262d; text-align: right; }}
    table.metrics th:first-child, table.metrics td:first-child {{ text-align: left; color: #8b949e; }}
    table.metrics thead th {{ background: #161b22; color: #c9d1d9; font-weight: 600; }}
    .good {{ color: #76b900; font-weight: 600; }}
    .badge {{
      display: inline-block; background: #21262d; border: 1px solid #30363d;
      border-radius: 999px; padding: 2px 8px; font-size: 11px; color: #c9d1d9;
    }}
    .badge.ok {{ border-color: #2ea043; color: #7ee787; }}
    .badge.warn {{ border-color: #d29922; color: #e3b341; }}
    #hud {{
      position: absolute; top: 12px; left: 12px; background: rgba(13,17,23,0.86);
      border: 1px solid #30363d; border-radius: 8px; padding: 8px 12px; font-size: 12px;
      backdrop-filter: blur(6px);
    }}
    #labels {{
      position: absolute; bottom: 16px; left: 50%; transform: translateX(-50%);
      display: flex; gap: 18px; pointer-events: none;
    }}
    .pill {{
      background: rgba(13,17,23,0.88); border: 1px solid #30363d; border-radius: 999px;
      padding: 6px 14px; font-size: 12px; font-weight: 600;
    }}
    .pill.orig {{ border-color: #58a6ff; color: #58a6ff; }}
    .pill.opt {{ border-color: #76b900; color: #76b900; }}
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
      <div id="status" style="color:#76b900;font-weight:600;">Cargando comparador...</div>
      <div style="color:#8b949e;margin-top:2px;">Arrastra: rotar · Rueda: zoom · Click derecho: desplazar</div>
    </div>
    <div id="labels">
      <div class="pill orig" id="labelLeft">IZQUIERDA: ORIGINAL</div>
      <div class="pill opt" id="labelRight">DERECHA: OPTIMIZADO</div>
    </div>
  </div>
  <aside id="sidebar">
    <div>
      <h1>{title}</h1>
      <div style="color:#8b949e;font-size:11px;margin-top:4px;">Three.js PBR · Meshoptimizer (gltfpack) · CC-BY-4.0</div>
    </div>
    <div class="controls">
      <button id="btnWireframe">Wireframe: OFF</button>
      <button id="btnMode">Vista: Lado a lado</button>
      <button id="btnAB" style="display:none;">Mostrar: Optimizado</button>
      <button id="btnReset">Reset Cámara</button>
    </div>
    <h2>Assets ({len(items_payload)})</h2>
    <div class="asset-list" id="assetList"></div>
    <h2>Métricas Antes / Después</h2>
    <div id="metricsBox"></div>
    <h2>Verificación de Integridad</h2>
    <div id="checksBox" style="display:flex;flex-wrap:wrap;gap:6px;"></div>
  </aside>

  <script type="module">
    import * as THREE from 'three';
    import {{ OrbitControls }} from 'three/addons/controls/OrbitControls.js';
    import {{ GLTFLoader }} from 'three/addons/loaders/GLTFLoader.js';
    import {{ RoomEnvironment }} from 'three/addons/environments/RoomEnvironment.js';
    import {{ MeshoptDecoder }} from 'three/addons/libs/meshopt_decoder.module.js';

    const ITEMS = {items_json};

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

    const camera = new THREE.PerspectiveCamera(42, container.clientWidth / container.clientHeight, 0.02, 100);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;

    scene.add(new THREE.HemisphereLight(0xdce8ff, 0x262b33, 0.75));
    const dir = new THREE.DirectionalLight(0xffffff, 2.0);
    dir.position.set(4, 6, 4);
    dir.castShadow = true;
    dir.shadow.mapSize.set(2048, 2048);
    scene.add(dir);

    const floor = new THREE.Mesh(
      new THREE.PlaneGeometry(16, 16),
      new THREE.MeshStandardMaterial({{ color: 0x1b222c, roughness: 0.85, metalness: 0.05 }})
    );
    floor.rotation.x = -Math.PI / 2;
    floor.receiveShadow = true;
    scene.add(floor);

    const grid = new THREE.GridHelper(12, 24, 0x3b4656, 0x222933);
    grid.position.y = 0.001;
    scene.add(grid);

    const loader = new GLTFLoader();
    loader.setMeshoptDecoder(MeshoptDecoder);

    const stageGroup = new THREE.Group();
    scene.add(stageGroup);

    let currentOrig = null;
    let currentOpt = null;
    let wireframeOn = false;
    let overlayMode = false;
    let showingOptInAB = true;
    let currentSpan = 1.0;
    let currentHeight = 0.5;

    const statusEl = document.getElementById('status');
    const listEl = document.getElementById('assetList');
    const metricsEl = document.getElementById('metricsBox');
    const checksEl = document.getElementById('checksBox');
    const labelLeft = document.getElementById('labelLeft');
    const labelRight = document.getElementById('labelRight');
    const btnAB = document.getElementById('btnAB');

    function applyDisplayState() {{
      if (!currentOrig || !currentOpt) return;
      const offset = Math.max(currentSpan * 0.65, 0.35);
      if (overlayMode) {{
        currentOrig.position.x = 0;
        currentOpt.position.x = 0;
        currentOrig.visible = !showingOptInAB;
        currentOpt.visible = showingOptInAB;
        labelLeft.style.display = showingOptInAB ? 'none' : 'block';
        labelRight.style.display = showingOptInAB ? 'block' : 'none';
        labelLeft.textContent = 'MODO A/B: ORIGINAL';
        labelRight.textContent = 'MODO A/B: OPTIMIZADO';
      }} else {{
        currentOrig.position.x = -offset;
        currentOpt.position.x = offset;
        currentOrig.visible = true;
        currentOpt.visible = true;
        labelLeft.style.display = 'block';
        labelRight.style.display = 'block';
        labelLeft.textContent = 'IZQUIERDA: ORIGINAL';
        labelRight.textContent = 'DERECHA: OPTIMIZADO';
      }}
      for (const root of [currentOrig, currentOpt]) {{
        root.traverse((c) => {{
          if (c.isMesh && c.material) {{
            const mats = Array.isArray(c.material) ? c.material : [c.material];
            for (const m of mats) m.wireframe = wireframeOn;
          }}
        }});
      }}
    }}

    function frameCamera() {{
      const dist = Math.max(currentSpan * 2.1, currentHeight * 2.4, 0.9);
      camera.position.set(0, Math.max(currentHeight * 0.95, 0.45) + dist * 0.35, dist * 1.35);
      controls.target.set(0, currentHeight * 0.5, 0);
      controls.update();
    }}

    function fmtInt(n) {{ return Number(n).toLocaleString('es-ES'); }}
    function fmtKB(b) {{
      return b >= 1048576 ? (b / 1048576).toFixed(2) + ' MB' : (b / 1024).toFixed(1) + ' KB';
    }}

    function renderMetrics(comp) {{
      const o = comp.original, p = comp.optimized, d = comp.delta, q = comp.quality_checks;
      metricsEl.innerHTML = `
        <table class="metrics">
          <thead><tr><th>Métrica</th><th>Original</th><th>Optimizado</th><th>Cambio</th></tr></thead>
          <tbody>
            <tr><td>Triángulos</td><td>${{fmtInt(o.triangles)}}</td><td>${{fmtInt(p.triangles)}}</td><td class="good">-${{d.triangle_reduction_pct}}%</td></tr>
            <tr><td>Vértices</td><td>${{fmtInt(o.vertices)}}</td><td>${{fmtInt(p.vertices)}}</td><td class="good">-${{d.vertex_reduction_pct}}%</td></tr>
            <tr><td>Tamaño GLB</td><td>${{fmtKB(o.file_size_bytes)}}</td><td>${{fmtKB(p.file_size_bytes)}}</td><td class="good">-${{d.size_reduction_pct}}%</td></tr>
            <tr><td>Texturas (únicas)</td><td>${{o.image_count}} (${{o.unique_image_count}})</td><td>${{p.image_count}} (${{p.unique_image_count}})</td><td>${{p.max_texture_size ? p.max_texture_size + 'px' : '-'}}</td></tr>
            <tr><td>Materiales</td><td>${{o.material_count}}</td><td>${{p.material_count}}</td><td>${{q.materials_preserved ? 'OK' : 'Dif.'}}</td></tr>
          </tbody>
        </table>
      `;
      const badges = [
        ['UVs', q.uvs_preserved],
        ['Materiales', q.materials_preserved],
        ['Normales suaves', q.smooth_normals_available],
        ['Licencia CC-BY-4.0', q.copyright_preserved],
        ['Sin decoder extra', q.zero_decoder_required],
      ];
      checksEl.innerHTML = badges.map(([lbl, ok]) =>
        `<span class="badge ${{ok ? 'ok' : 'warn'}}">${{ok ? '✓' : '!'}} ${{lbl}}</span>`
      ).join('');
    }}

    async function loadAsset(index) {{
      document.querySelectorAll('.asset-btn').forEach((b, i) => b.classList.toggle('selected', i === index));
      const item = ITEMS[index];
      statusEl.textContent = `Cargando ${{item.asset_id}}...`;
      renderMetrics(item.comparison);

      while (stageGroup.children.length) stageGroup.remove(stageGroup.children[0]);
      currentOrig = null; currentOpt = null;

      try {{
        const [gOrig, gOpt] = await Promise.all([
          loader.loadAsync(item.original_url),
          loader.loadAsync(item.optimized_url),
        ]);
        currentOrig = gOrig.scene;
        currentOpt = gOpt.scene;
        for (const root of [currentOrig, currentOpt]) {{
          root.traverse((c) => {{
            if (c.isMesh) {{ c.castShadow = true; c.receiveShadow = true; }}
          }});
          stageGroup.add(root);
        }}
        const box = new THREE.Box3().setFromObject(currentOrig);
        const sz = new THREE.Vector3();
        box.getSize(sz);
        currentSpan = Math.max(sz.x, sz.z, 0.25);
        currentHeight = Math.max(sz.y, 0.2);
        applyDisplayState();
        frameCamera();
        const d = item.comparison.delta;
        statusEl.textContent = `${{item.asset_id}} · Triángulos -${{d.triangle_reduction_pct}}% · Tamaño -${{d.size_reduction_pct}}%`;
      }} catch (err) {{
        console.error(err);
        statusEl.textContent = `Error cargando ${{item.asset_id}}: ${{err.message || err}}`;
      }}
    }}

    ITEMS.forEach((it, i) => {{
      const btn = document.createElement('button');
      btn.className = 'asset-btn';
      btn.innerHTML = `
        <div style="font-weight:600;">${{it.asset_id}}</div>
        <div class="sub">${{fmtInt(it.comparison.original.triangles)}} → ${{fmtInt(it.comparison.optimized.triangles)}} tris (-${{it.comparison.delta.triangle_reduction_pct}}%) · -${{it.comparison.delta.size_reduction_pct}}% tamaño</div>
      `;
      btn.onclick = () => loadAsset(i);
      listEl.appendChild(btn);
    }});

    document.getElementById('btnWireframe').onclick = (e) => {{
      wireframeOn = !wireframeOn;
      e.target.classList.toggle('active', wireframeOn);
      e.target.textContent = `Wireframe: ${{wireframeOn ? 'ON' : 'OFF'}}`;
      applyDisplayState();
    }};
    document.getElementById('btnMode').onclick = (e) => {{
      overlayMode = !overlayMode;
      e.target.classList.toggle('active', overlayMode);
      e.target.textContent = overlayMode ? 'Vista: Superpuesta A/B' : 'Vista: Lado a lado';
      btnAB.style.display = overlayMode ? 'inline-block' : 'none';
      applyDisplayState();
    }};
    btnAB.onclick = (e) => {{
      showingOptInAB = !showingOptInAB;
      e.target.textContent = showingOptInAB ? 'Mostrar: Optimizado' : 'Mostrar: Original';
      applyDisplayState();
    }};
    document.getElementById('btnReset').onclick = frameCamera;

    window.addEventListener('resize', () => {{
      camera.aspect = container.clientWidth / container.clientHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(container.clientWidth, container.clientHeight);
    }});

    loadAsset(0);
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
    out_html.write_text(html, encoding="utf-8")
    return out_html


def format_comparison_text(comp: dict[str, Any]) -> str:
    o = comp["original"]
    p = comp["optimized"]
    d = comp["delta"]
    q = comp["quality_checks"]
    return (
        f"Asset:      {comp['asset_id']}\n"
        f"  Original:  {o['path']}\n"
        f"  Optimized: {p['path']}\n"
        f"  Triangles: {o['triangles']:,} -> {p['triangles']:,} (-{d['triangle_reduction_pct']:.2f}%)\n"
        f"  Vertices:  {o['vertices']:,} -> {p['vertices']:,} (-{d['vertex_reduction_pct']:.2f}%)\n"
        f"  File size: {o['file_size_mb']:.3f} MB -> {p['file_size_mb']:.3f} MB (-{d['size_reduction_pct']:.2f}%)\n"
        f"  Textures:  {o['image_count']} ({o['unique_image_count']} unique, max {o['max_texture_size']}px)"
        f" -> {p['image_count']} ({p['unique_image_count']} unique, max {p['max_texture_size']}px)\n"
        f"  Checks:    UVs={q['uvs_preserved']} Materials={q['materials_preserved']}"
        f" Normals={q['smooth_normals_available']} CC-BY-4.0={q['copyright_preserved']}"
        f" ZeroDecoder={q['zero_decoder_required']}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="NVIDIA SimReady Optional GLB Optimizer & Before/After Comparator (Meshoptimizer/gltfpack)"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_opt = sub.add_parser("optimize", help="Optimize one GLB file or all GLBs in a directory non-destructively")
    p_opt.add_argument("input", type=Path, help="Input .glb file or directory containing .glb files")
    p_opt.add_argument("--out", type=Path, default=None, help="Output .glb path (for single file) or output directory")
    p_opt.add_argument("--reduce-percent", type=float, default=DEFAULT_REDUCE_PERCENT, help="Target polygon reduction percentage [0-99] (default: 70)")
    p_opt.add_argument("--simplify-error", type=float, default=DEFAULT_SIMPLIFY_ERROR, help="Max geometric deviation ratio (0-1, default: 0.01)")
    p_opt.add_argument("--max-tex-size", type=int, default=None, help="Cap max embedded texture dimension in px (reuses resize_pil_image)")
    p_opt.add_argument("--crease-angle", type=float, default=DEFAULT_CREASE_ANGLE, help="Smooth normal crease angle in degrees when normals absent (default: 60; 0 to disable)")
    p_opt.add_argument("--lock-borders", action="store_true", help="Lock open mesh border vertices during simplification (-slb)")
    p_opt.add_argument("--quantize", action="store_true", help="Enable KHR_mesh_quantization (smaller geometry; native in Three.js r112+)")
    p_opt.add_argument("--meshopt-compress", action="store_true", help="Enable EXT_meshopt_compression (-c; requires MeshoptDecoder in Three.js)")
    p_opt.add_argument("--no-dedup-textures", action="store_true", help="Disable deduplication of identical embedded images")
    p_opt.add_argument("--gltfpack-cmd", type=str, default=None, help="Override gltfpack executable command")
    p_opt.add_argument("--compare-html", type=Path, default=None, help="Generate interactive Three.js before/after comparison HTML")
    p_opt.add_argument("--embed-glb", action="store_true", help="Embed GLBs as base64 in comparison HTML")
    p_opt.add_argument("--report", type=Path, default=None, help="Custom JSON report output path")
    p_opt.add_argument("--json", action="store_true", dest="as_json")

    p_cmp = sub.add_parser("compare", help="Compare an original GLB and an optimized GLB")
    p_cmp.add_argument("original", type=Path)
    p_cmp.add_argument("optimized", type=Path)
    p_cmp.add_argument("--out-html", type=Path, default=None, help="Write interactive Three.js comparison HTML")
    p_cmp.add_argument("--embed-glb", action="store_true")
    p_cmp.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args()

    if args.cmd == "optimize":
        inp = args.input.resolve()
        if inp.is_dir():
            glbs = sorted(
                p for p in inp.glob("*.glb")
                if not p.stem.endswith("_optimized")
            )
            if not glbs:
                print(f"No source .glb files found in {inp}", file=sys.stderr)
                return 1
            out_dir = args.out.resolve() if args.out else inp
            out_dir.mkdir(parents=True, exist_ok=True)
            results: list[dict[str, Any]] = []
            for glb in glbs:
                out_file = out_dir / f"{glb.stem}_optimized.glb"
                res = optimize_glb(
                    glb,
                    out_file,
                    reduce_percent=args.reduce_percent,
                    simplify_error=args.simplify_error,
                    max_tex_size=args.max_tex_size,
                    crease_angle=args.crease_angle,
                    lock_borders=args.lock_borders,
                    quantize=args.quantize,
                    meshopt_compress=args.meshopt_compress,
                    deduplicate_textures=not args.no_dedup_textures,
                    gltfpack_cmd=args.gltfpack_cmd,
                    write_report=True,
                )
                results.append(res)
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
            html_out = None
            if args.compare_html:
                html_out = write_comparison_html(results, args.compare_html, embed_glb=args.embed_glb)
            if args.as_json:
                print(json.dumps({"results": results, "compare_html": str(html_out) if html_out else None}, indent=2, ensure_ascii=False))
            else:
                for r in results:
                    print(format_comparison_text(r))
                if html_out:
                    print(f"Comparison HTML: {html_out}")
            return 0

        res = optimize_glb(
            inp,
            args.out,
            reduce_percent=args.reduce_percent,
            simplify_error=args.simplify_error,
            max_tex_size=args.max_tex_size,
            crease_angle=args.crease_angle,
            lock_borders=args.lock_borders,
            quantize=args.quantize,
            meshopt_compress=args.meshopt_compress,
            deduplicate_textures=not args.no_dedup_textures,
            gltfpack_cmd=args.gltfpack_cmd,
            write_report=True,
            report_path=args.report,
        )
        html_out = None
        if args.compare_html:
            html_out = write_comparison_html([res], args.compare_html, embed_glb=args.embed_glb)
        if args.as_json:
            payload = dict(res)
            if html_out:
                payload["compare_html"] = str(html_out)
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(format_comparison_text(res))
            if html_out:
                print(f"Comparison HTML: {html_out}")
        return 0

    if args.cmd == "compare":
        orig_info = inspect_glb(args.original)
        opt_info = inspect_glb(args.optimized)
        comp = build_comparison(orig_info, opt_info)
        html_out = None
        if args.out_html:
            html_out = write_comparison_html([comp], args.out_html, embed_glb=args.embed_glb)
        if args.as_json:
            payload = dict(comp)
            if html_out:
                payload["compare_html"] = str(html_out)
            print(json.dumps(payload, indent=2, ensure_ascii=False))
        else:
            print(format_comparison_text(comp))
            if html_out:
                print(f"Comparison HTML: {html_out}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
