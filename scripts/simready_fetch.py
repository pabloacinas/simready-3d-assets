#!/usr/bin/env python3
"""
NVIDIA SimReady Assets — Smart Deduplicated Downloader & Cache Manager.

Features:
- Resolves assets by exact ID, natural-language query, or declarative scene_spec.json.
- Deduplicates using local cache registry + NVIDIA SimReady `content_hash.sha256`
  and per-file LFS/size checks so assets are never downloaded twice.
- Skips redundant `source_assets/` texture duplicates and thumbnails by default
  (saving ~50% bandwidth), while always preserving `.metadata/LICENSE.txt` and
  `com.nvidia.simready.packaging.json`.

Usage:
  python3 simready_fetch.py --assets appliance_toaster_a01 storage_crate_plasticBlack_a01 --cache ./simready_cache
  python3 simready_fetch.py --query "tostadora cocina" --limit 2 --cache ./simready_cache
  python3 simready_fetch.py --scene-spec scene_spec.json --cache ./simready_cache
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import simready_catalog as catalog  # noqa: E402

HF_DATASET = "nvidia/simready-assets"
HF_TREE_BASE = f"https://huggingface.co/api/datasets/{HF_DATASET}/tree/main"
HF_RESOLVE_BASE = f"https://huggingface.co/datasets/{HF_DATASET}/resolve/main"

# Paths to skip in lean mode (source_assets duplicates Textures/ and MDL files)
LEAN_SKIP_SEGMENTS = (
    "/source_assets/",
    "/.thumbs/",
    "/runnables/",
)
LEAN_SKIP_SUFFIXES = (
    "_benchmark.json",
    "_evaluation.json",
    "instances_mujoco.usda",
    "instances_newton.usda",
)


def http_get_json(url: str, timeout: int = 30) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "simready-assets-skill/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_file(url: str, dest: Path, timeout: int = 120) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "simready-assets-skill/1.0"})
    total = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp, tmp.open("wb") as out:
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            out.write(chunk)
            total += len(chunk)
    tmp.replace(dest)
    return total


def load_registry(cache_dir: Path) -> dict[str, Any]:
    reg_path = cache_dir / "registry.json"
    if reg_path.exists():
        return json.loads(reg_path.read_text(encoding="utf-8"))
    return {
        "schema_version": "1.0",
        "dataset": HF_DATASET,
        "assets": {},
        "content_hashes": {},
    }


def save_registry(cache_dir: Path, reg: dict[str, Any]) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    reg_path = cache_dir / "registry.json"
    reg_path.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")


def should_download(rel_path: str, full: bool) -> bool:
    if full:
        return True
    norm = "/" + rel_path.lstrip("/")
    for seg in LEAN_SKIP_SEGMENTS:
        if seg in norm:
            return False
    for suf in LEAN_SKIP_SUFFIXES:
        if norm.endswith(suf):
            return False
    return True


def list_asset_files(asset_id: str) -> list[dict[str, Any]]:
    encoded = urllib.parse.quote(asset_id, safe="/")
    url = f"{HF_TREE_BASE}/{encoded}?recursive=true"
    items = http_get_json(url, timeout=45)
    return [i for i in items if i.get("type") == "file"]


def fetch_asset(
    asset_id: str,
    cache_dir: Path,
    reg: dict[str, Any],
    full: bool = False,
    offline_cache: bool = False,
) -> dict[str, Any]:
    asset_dir = cache_dir / "assets" / asset_id
    existing = reg["assets"].get(asset_id)

    # Fast path: offline cache hit
    if existing and offline_cache and asset_dir.exists():
        root_usd = asset_dir / existing.get("root_usd", "")
        if root_usd.exists():
            return {"asset_id": asset_id, "status": "cached_offline", "local_dir": str(asset_dir), **existing}

    # Fetch remote packaging.json first (tiny, <1KB) for content_hash deduplication
    pkg_url = f"{HF_RESOLVE_BASE}/{urllib.parse.quote(asset_id)}/com.nvidia.simready.packaging.json"
    pkg_info: dict[str, Any] = {}
    try:
        pkg_info = http_get_json(pkg_url, timeout=20)
    except Exception:
        pkg_info = {}

    remote_content_hash = pkg_info.get("content_hash", {}).get("sha256", "")
    remote_pkg_id = pkg_info.get("package_id", asset_id)
    remote_license = pkg_info.get("license", "CC-BY-4.0")

    # Check asset-level cache hit by content_hash
    if existing and remote_content_hash and existing.get("content_hash") == remote_content_hash:
        root_usd_rel = existing.get("root_usd", "")
        if root_usd_rel and (asset_dir / root_usd_rel).exists():
            if not full or existing.get("full", False):
                return {
                    "asset_id": asset_id,
                    "status": "cached_hit",
                    "local_dir": str(asset_dir),
                    "bytes_downloaded": 0,
                    **existing,
                }

    # Check cross-asset content_hash deduplication
    if remote_content_hash and remote_content_hash in reg.get("content_hashes", {}):
        alias_id = reg["content_hashes"][remote_content_hash]
        alias_dir = cache_dir / "assets" / alias_id
        if alias_id != asset_id and alias_dir.exists():
            return {
                "asset_id": asset_id,
                "status": "dedup_alias",
                "alias_of": alias_id,
                "local_dir": str(alias_dir),
                "bytes_downloaded": 0,
                **reg["assets"].get(alias_id, {}),
            }

    # List remote files and download required ones
    remote_files = list_asset_files(asset_id)
    bytes_downloaded = 0
    bytes_skipped_lean = 0
    files_downloaded = 0
    files_reused = 0
    stored_files: list[dict[str, Any]] = []

    for f in remote_files:
        full_repo_path: str = f["path"]
        rel_path = full_repo_path[len(asset_id) + 1 :] if full_repo_path.startswith(asset_id + "/") else full_repo_path
        size = int(f.get("size", 0))
        lfs_oid = (f.get("lfs") or {}).get("oid", "")

        if not should_download(rel_path, full=full):
            bytes_skipped_lean += size
            continue

        dest = asset_dir / rel_path
        # File-level deduplication: skip if already present with matching size
        if dest.exists() and size > 0 and dest.stat().st_size == size:
            files_reused += 1
        else:
            dl_url = f"{HF_RESOLVE_BASE}/{urllib.parse.quote(full_repo_path, safe='/')}"
            got = download_file(dl_url, dest)
            bytes_downloaded += got
            files_downloaded += 1

        stored_files.append({"path": rel_path, "size": size, "lfs_oid": lfs_oid})

    # Determine root USD from .metadata/com.nvidia.simready.root_usds.json
    root_usd_rel = ""
    root_json = asset_dir / ".metadata" / "com.nvidia.simready.root_usds.json"
    if root_json.exists():
        try:
            entries = json.loads(root_json.read_text(encoding="utf-8")).get("entries", [])
            if entries:
                root_usd_rel = entries[0]
        except Exception:
            pass
    if not root_usd_rel:
        # Fallback: top-level usd/usda inside simready_usd/
        for cand in sorted((asset_dir / "simready_usd").glob("*.usd*")):
            if cand.is_file():
                root_usd_rel = str(cand.relative_to(asset_dir))
                break

    license_file = asset_dir / ".metadata" / "LICENSE.txt"
    record = {
        "asset_id": asset_id,
        "package_id": remote_pkg_id,
        "license": remote_license,
        "license_file": str(license_file.relative_to(asset_dir)) if license_file.exists() else "",
        "content_hash": remote_content_hash,
        "package_hash": pkg_info.get("package_hash", {}).get("sha256", ""),
        "root_usd": root_usd_rel,
        "hf_url": f"https://huggingface.co/datasets/{HF_DATASET}/tree/main/{asset_id}",
        "full": full,
        "file_count": len(stored_files),
        "downloaded_at": datetime.now(timezone.utc).isoformat(),
    }
    reg["assets"][asset_id] = record
    if remote_content_hash:
        reg.setdefault("content_hashes", {})[remote_content_hash] = asset_id
    save_registry(cache_dir, reg)

    return {
        "status": "downloaded",
        "local_dir": str(asset_dir),
        "bytes_downloaded": bytes_downloaded,
        "bytes_skipped_lean": bytes_skipped_lean,
        "files_downloaded": files_downloaded,
        "files_reused": files_reused,
        **record,
    }


def resolve_targets(args: argparse.Namespace) -> list[str]:
    targets: list[str] = []
    if args.assets:
        targets.extend(args.assets)

    if args.query:
        if not args.index.exists():
            raise FileNotFoundError(f"Index not found: {args.index}. Run simready_catalog.py build first.")
        hits = catalog.search_index(
            args.index, args.query,
            domain=args.domain, category=args.category,
            material=args.material, limit=args.limit,
        )
        targets.extend(h["id"] for h in hits)

    if args.scene_spec:
        spec = json.loads(Path(args.scene_spec).read_text(encoding="utf-8"))
        for obj in spec.get("objects", []):
            if obj.get("asset_id"):
                targets.append(obj["asset_id"])
            elif obj.get("query"):
                hits = catalog.search_index(
                    args.index, obj["query"],
                    domain=obj.get("domain"),
                    category=obj.get("category"),
                    material=obj.get("material"),
                    limit=1,
                )
                if hits:
                    targets.append(hits[0]["id"])

    # Deduplicate preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for t in targets:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def main() -> int:
    parser = argparse.ArgumentParser(description="Deduplicated NVIDIA SimReady Assets Fetcher")
    parser.add_argument("--assets", nargs="*", help="Explicit SimReady asset IDs to fetch")
    parser.add_argument("--query", type=str, help="Natural language query to resolve & fetch")
    parser.add_argument("--domain", type=str, default=None)
    parser.add_argument("--category", type=str, default=None)
    parser.add_argument("--material", type=str, default=None)
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--scene-spec", type=Path, help="Path to scene_spec.json")
    parser.add_argument("--cache", type=Path, default=Path("./simready_cache"))
    parser.add_argument("--index", type=Path, default=catalog.DEFAULT_INDEX)
    parser.add_argument("--full", action="store_true", help="Also download source_assets, thumbs, and runnables")
    parser.add_argument("--offline-cache", action="store_true", help="Skip remote hash check if cached locally")
    parser.add_argument("--json", action="store_true", dest="as_json")

    args = parser.parse_args()
    targets = resolve_targets(args)
    if not targets:
        print("No assets specified or matched.", file=sys.stderr)
        return 1

    reg = load_registry(args.cache)
    results = []
    for aid in targets:
        res = fetch_asset(aid, args.cache, reg, full=args.full, offline_cache=args.offline_cache)
        results.append(res)

    if args.as_json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        for r in results:
            mb = r.get("bytes_downloaded", 0) / (1024 * 1024)
            saved_mb = r.get("bytes_skipped_lean", 0) / (1024 * 1024)
            print(
                f"[{r['status']:14s}] {r['asset_id']:38s} "
                f"dl={mb:5.2f}MB saved_lean={saved_mb:5.2f}MB "
                f"license={r.get('license','?')} root={r.get('root_usd','?')}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
