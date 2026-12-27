#!/usr/bin/env python3
"""
NVIDIA SimReady Assets — Taxonomy Builder & Bilingual Natural Language Search Index.

Usage:
  python3 simready_catalog.py build [--index PATH] [--taxonomy PATH]
  python3 simready_catalog.py search "caja de plastico negra" [--domain ...] [--category ...] [--material ...] [--limit 10] [--json]
  python3 simready_catalog.py stats [--index PATH]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HF_DATASET = "nvidia/simready-assets"
HF_TREE_API = f"https://huggingface.co/api/datasets/{HF_DATASET}/tree/main"
HF_DATASET_URL = f"https://huggingface.co/datasets/{HF_DATASET}"

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_INDEX = SKILL_ROOT / "data" / "simready_index.json"
DEFAULT_TAXONOMY = SKILL_ROOT / "references" / "taxonomy.json"

# Domain classification covering NVIDIA SimReady Asset prefixes
DOMAIN_MAP: dict[str, list[str]] = {
    "kitchen_and_food": [
        "food", "kitchenware", "dishware", "utensil", "utensils", "cookware",
        "grocery", "appliance", "refrigerator", "machine", "beverage",
    ],
    "warehouse_and_logistics": [
        "box", "warehouse", "pallet", "crate", "container", "storage",
        "storageSystem", "rack", "shelve", "drum", "pail", "ibcTank",
        "conveyor", "palletJack", "handTruck", "tiltTruck", "hopper",
        "ramp", "modular", "trolley", "cart", "bin", "barrel", "bottle",
    ],
    "tools_and_workshop": [
        "handTool", "powerTool", "serviceTool", "testingTool", "tireTool",
        "tool", "tools", "paint", "hardware", "factory", "extrusion", "pipe",
        "screw", "tape", "wire", "workshopSystem", "workstation", "ladder",
        "scaffold", "construction", "bench", "cabinet",
    ],
    "automotive_and_mechanical": [
        "bodyPart", "engineComponent", "engineAssembly", "engine", "drivetrain",
        "suspension", "brakeSystem", "brake", "coolingSystem", "electricalSystem",
        "exhaustSystem", "fuelSystem", "steeringSystem", "steering", "airSystem",
        "interiorPart", "wheelAssembly", "vehicle", "vehicleSupport", "fluid",
        "automotive", "battery", "axle",
    ],
    "furniture_and_decor": [
        "decor", "fixture", "furniture", "table", "desk", "chair", "sofa",
        "stool", "lamp", "lighting", "mirror", "textileDecor", "toy", "toys",
        "personal", "accessory", "set", "env", "environment", "structure",
        "grid", "rail", "washBasin", "sanitary", "fauset", "water",
        "facilityFurniture", "facilityEquipment", "facilitySystem", "bed", "book",
    ],
    "office_and_electronics": [
        "stationery", "stationary", "computer", "monitor", "screen",
        "digitalSystem", "pack", "paper", "paperbag", "magazines",
        "measurement", "power", "socket", "electrical", "security", "equipment",
    ],
    "medical_and_lab": [
        "Xray", "labware", "instrument", "needle", "syringe", "stethoscope",
        "ultrasound", "robot", "robotics", "medical", "facemask", "clogs",
        "device", "light", "tray", "wheelChair", "hospital",
    ],
    "safety_and_cleaning": [
        "cleaning", "consumable", "signage", "sign", "safety", "safetyBoard",
        "ppe", "fireExtinguisher", "fireProtection", "detector", "machineGuard",
        "waste", "wasteManagement", "trash", "trashCan", "climate", "hvac",
        "ventilation", "drainage", "purifier", "prop",
    ],
    "general_and_primitives": [
        "misc", "primitives",
    ],
}

PREFIX_TO_DOMAIN: dict[str, str] = {}
for _dom, _prefixes in DOMAIN_MAP.items():
    for _p in _prefixes:
        PREFIX_TO_DOMAIN[_p.lower()] = _dom

MATERIAL_HINTS = {
    "plastic", "wood", "wooden", "metal", "metallic", "steel", "stainless",
    "aluminum", "aluminium", "iron", "copper", "brass", "chrome", "glass",
    "ceramic", "porcelain", "cardboard", "paper", "fabric", "cloth", "leather",
    "vinyl", "rubber", "foam", "bamboo", "stone", "concrete", "marble",
    "fiberglass", "laminated", "painted", "acrylic", "silicone", "tin", "wicker",
}

COLOR_HINTS = {
    "black", "white", "red", "blue", "green", "yellow", "orange", "brown",
    "gray", "grey", "silver", "gold", "pink", "purple", "beige", "tan",
    "clear", "transparent", "pastel", "dark", "light", "chrome",
}

# Bilingual Spanish -> English natural language expansion dictionary
ES_TO_EN: dict[str, list[str]] = {
    # Warehouse & logistics
    "almacen": ["warehouse", "storage", "rack", "pallet", "crate", "box"],
    "caja": ["box", "crate", "container", "case"],
    "cajas": ["box", "crate", "container"],
    "cajon": ["crate", "box", "drawer"],
    "contenedor": ["container", "crate", "bin", "drum", "ibctank"],
    "palet": ["pallet"],
    "pale": ["pallet"],
    "tarima": ["pallet"],
    "estanteria": ["rack", "shelve", "shelf", "storage"],
    "estante": ["rack", "shelve", "shelf"],
    "barril": ["drum", "barrel", "pail"],
    "bidon": ["drum", "pail", "jug", "tank"],
    "cubo": ["pail", "bucket", "bin"],
    "carretilla": ["handtruck", "palletjack", "trolley", "cart"],
    "transpaleta": ["palletjack"],
    "cinta": ["conveyor", "tape"],
    "rampa": ["ramp"],
    # Kitchen & food
    "cocina": ["kitchenware", "cookware", "appliance", "utensil", "dishware"],
    "comida": ["food", "grocery"],
    "alimento": ["food", "grocery"],
    "fruta": ["food", "produce", "apple", "banana", "orange", "lemon"],
    "verdura": ["food", "produce", "cucumber", "tomato", "carrot", "pepper"],
    "tostadora": ["toaster", "appliance"],
    "microondas": ["microwave", "appliance"],
    "nevera": ["refrigerator", "fridge"],
    "frigorifico": ["refrigerator", "fridge"],
    "horno": ["oven", "stove"],
    "estufa": ["stove", "heater"],
    "cafetera": ["coffee", "kettle", "machine"],
    "hervidor": ["kettle"],
    "lavavajillas": ["dishwasher"],
    "plato": ["plate", "dishware", "bowl"],
    "taza": ["cup", "mug", "dishware"],
    "vaso": ["glass", "cup", "tumbler", "dishware"],
    "botella": ["bottle", "grocery", "kitchenware"],
    "sarten": ["pan", "skillet", "cookware"],
    "olla": ["pot", "cookware"],
    "cuchillo": ["knife", "utensil"],
    "cuchara": ["spoon", "ladle", "utensil"],
    "tenedor": ["fork", "utensil"],
    "tabla": ["board", "cutting"],
    "pastel": ["cake", "food"],
    "tarta": ["cake", "pie", "food"],
    "pan": ["bread", "food"],
    # Furniture & decor
    "mueble": ["furniture", "cabinet", "table", "chair", "desk"],
    "mesa": ["table", "desk", "countertop"],
    "escritorio": ["desk", "table", "workstation"],
    "silla": ["chair", "stool", "seat"],
    "taburete": ["stool", "chair"],
    "sofa": ["sofa", "couch"],
    "banco": ["bench", "workbench"],
    "armario": ["cabinet", "locker", "fixture"],
    "taquilla": ["locker", "cabinet"],
    "lampara": ["lamp", "lighting", "light"],
    "luz": ["lighting", "lamp", "light"],
    "espejo": ["mirror"],
    "libro": ["book", "decor"],
    "decoracion": ["decor", "textiledecor"],
    "puerta": ["door"],
    "fregadero": ["sink", "washbasin"],
    "grifo": ["fauset", "faucet"],
    # Tools & workshop
    "herramienta": ["handtool", "powertool", "servicetool", "tool", "tools"],
    "herramientas": ["handtool", "powertool", "servicetool", "tool", "tools"],
    "taller": ["workshop", "servicetool", "handtool", "workstation"],
    "llave": ["wrench", "spanner", "ratchet"],
    "martillo": ["hammer", "mallet"],
    "destornillador": ["screwdriver"],
    "alicates": ["pliers"],
    "taladro": ["drill", "powertool"],
    "sierra": ["saw", "cutting"],
    "escalera": ["ladder"],
    "andamio": ["scaffold"],
    "pintura": ["paint", "brush", "roller"],
    "brocha": ["brush", "paint"],
    "tornillo": ["screw", "bolt", "hardware"],
    "tuerca": ["nut", "bolt", "hardware"],
    "tubo": ["pipe", "tube"],
    "cable": ["cable", "wire", "electrical"],
    # Automotive & mechanical
    "coche": ["vehicle", "automotive", "engine", "wheel", "interiorpart"],
    "vehiculo": ["vehicle", "bicycle", "wheelassembly"],
    "motor": ["engine", "enginecomponent", "engineassembly"],
    "rueda": ["wheel", "tire", "wheelassembly"],
    "neumatico": ["tire", "wheel", "tiretool"],
    "freno": ["brake", "brakesystem"],
    "suspension": ["suspension", "coilover", "shock"],
    "asiento": ["seat", "bucket"],
    "bateria": ["battery", "power"],
    "bicicleta": ["bicycle", "vehicle"],
    # Office & electronics
    "oficina": ["office", "desk", "computer", "monitor", "stationery", "chair"],
    "ordenador": ["computer", "desktop", "monitor"],
    "computadora": ["computer", "desktop", "monitor"],
    "pantalla": ["monitor", "screen", "display"],
    "papeleria": ["stationery", "paper", "pen", "pencil"],
    "papel": ["paper", "paperbag", "pack"],
    "impresora": ["printer", "equipment"],
    "reloj": ["clock", "measurement"],
    # Medical & robotics
    "medico": ["medical", "hospital", "xray", "syringe", "stethoscope", "ultrasound"],
    "hospital": ["hospital", "medical", "wheelchair", "chair", "screen"],
    "laboratorio": ["labware", "beaker", "flask", "instrument"],
    "robot": ["robot", "robotics"],
    "jeringa": ["syringe", "needle"],
    # Safety & cleaning
    "seguridad": ["safety", "signage", "ppe", "fireextinguisher", "guard"],
    "extintor": ["fireextinguisher", "extinguisher", "fireprotection"],
    "senal": ["sign", "signage", "caution", "warning"],
    "limpieza": ["cleaning", "broom", "mop", "soap", "detergent"],
    "basura": ["trash", "trashcan", "waste", "recycling"],
    "papelera": ["trashcan", "waste", "bin"],
    "gafas": ["goggles", "eyeglasses", "ppe"],
    "casco": ["helmet", "hardhat", "ppe"],
    # Materials & colors
    "plastico": ["plastic", "acrylic"],
    "madera": ["wood", "wooden", "bamboo"],
    "metal": ["metal", "metallic", "steel", "aluminum", "iron"],
    "metalico": ["metal", "metallic", "steel", "stainless", "aluminum"],
    "metalica": ["metal", "metallic", "steel", "stainless", "aluminum"],
    "acero": ["steel", "stainless"],
    "aluminio": ["aluminum", "aluminium"],
    "vidrio": ["glass"],
    "cristal": ["glass", "clear"],
    "ceramica": ["ceramic", "porcelain"],
    "carton": ["cardboard", "box"],
    "tela": ["fabric", "cloth", "textile"],
    "cuero": ["leather", "vinyl"],
    "goma": ["rubber", "foam"],
    "negro": ["black"],
    "negra": ["black"],
    "blanco": ["white"],
    "blanca": ["white"],
    "rojo": ["red"],
    "roja": ["red"],
    "azul": ["blue"],
    "verde": ["green"],
    "amarillo": ["yellow"],
    "amarilla": ["yellow"],
    "naranja": ["orange"],
    "marron": ["brown"],
    "gris": ["gray", "grey"],
    "plateado": ["silver", "steel", "chrome"],
    "dorado": ["gold", "brass"],
    "transparente": ["clear", "transparent", "glass"],
    "pequeno": ["small", "mini"],
    "grande": ["large", "heavy", "bulk", "extralarge"],
    "industrial": ["industrial", "heavy", "warehouse", "factory", "steel"],
    "antiguo": ["vintage", "old", "aged"],
    "moderno": ["modern", "automatic", "digital"],
}

STOPWORDS = {
    "a", "an", "the", "of", "for", "with", "in", "on", "to", "and", "or",
    "de", "del", "la", "el", "los", "las", "un", "una", "unos", "unas",
    "para", "con", "en", "y", "o", "por", "sin", "sobre", "al",
}


def strip_accents(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def tokenize_identifier(name: str) -> list[str]:
    """Split snake_case and camelCase identifiers into lowercase tokens."""
    # Split on underscores, hyphens, spaces
    parts = re.split(r"[_\-\s/]+", name)
    tokens: list[str] = []
    for part in parts:
        if not part:
            continue
        # Split camelCase (e.g. plasticBlack -> plastic, Black; HVgenerator -> HV, generator)
        sub = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", part)
        sub = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", sub)
        for tok in sub.split():
            low = strip_accents(tok.lower())
            if low:
                tokens.append(low)
    return tokens


def classify_asset(asset_id: str) -> dict[str, Any]:
    parts = asset_id.split("_")
    category = parts[0]
    domain = PREFIX_TO_DOMAIN.get(category.lower(), "general_and_primitives")

    # Detect variant code like a01, b02, c05
    variant = ""
    core_parts = list(parts[1:])
    if core_parts and re.fullmatch(r"[a-zA-Z]\d{2,3}", core_parts[-1]):
        variant = core_parts.pop()

    subcategory = core_parts[0] if core_parts else category
    tokens = tokenize_identifier(asset_id)
    # Remove variant code from searchable tokens? Keep it too, but separate descriptive tokens
    desc_tokens = [t for t in tokens if not re.fullmatch(r"[a-z]\d{2,3}", t)]

    materials = sorted({t for t in desc_tokens if t in MATERIAL_HINTS})
    colors = sorted({t for t in desc_tokens if t in COLOR_HINTS})

    return {
        "id": asset_id,
        "domain": domain,
        "category": category,
        "subcategory": subcategory,
        "variant": variant,
        "tokens": sorted(set(desc_tokens)),
        "materials": materials,
        "colors": colors,
        "license": "CC-BY-4.0",
        "hf_url": f"{HF_DATASET_URL}/tree/main/{asset_id}",
    }


def fetch_all_asset_ids() -> list[str]:
    url: str | None = HF_TREE_API
    asset_ids: list[str] = []
    while url:
        req = urllib.request.Request(url, headers={"User-Agent": "simready-assets-skill/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for item in data:
                if item.get("type") == "directory":
                    asset_ids.append(item["path"])
            link = resp.headers.get("Link", "")
            m = re.search(r'<([^>]+)>;\s*rel="next"', link)
            url = m.group(1) if m else None
    return sorted(set(asset_ids))


def build_index(index_path: Path, taxonomy_path: Path) -> dict[str, Any]:
    asset_ids = fetch_all_asset_ids()
    assets = [classify_asset(aid) for aid in asset_ids]

    # Build taxonomy summary
    domain_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"count": 0, "categories": Counter()}
    )
    df: Counter[str] = Counter()
    for a in assets:
        d = domain_stats[a["domain"]]
        d["count"] += 1
        d["categories"][a["category"]] += 1
        for tok in set(a["tokens"] + [a["domain"], a["category"].lower()]):
            df[tok] += 1

    taxonomy = {
        "dataset": HF_DATASET,
        "dataset_url": HF_DATASET_URL,
        "license": "CC-BY-4.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_assets": len(assets),
        "domains": {
            dom: {
                "count": info["count"],
                "categories": dict(sorted(info["categories"].items(), key=lambda x: (-x[1], x[0]))),
            }
            for dom, info in sorted(domain_stats.items(), key=lambda x: -x[1]["count"])
        },
    }

    index_obj = {
        "schema_version": "1.0",
        "dataset": HF_DATASET,
        "dataset_url": HF_DATASET_URL,
        "license": "CC-BY-4.0",
        "generated_at": taxonomy["generated_at"],
        "total_assets": len(assets),
        "avg_doc_len": round(
            sum(len(a["tokens"]) for a in assets) / max(len(assets), 1), 3
        ),
        "doc_freq": dict(df),
        "assets": assets,
    }

    index_path.parent.mkdir(parents=True, exist_ok=True)
    taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(index_obj, indent=2, ensure_ascii=False), encoding="utf-8")
    taxonomy_path.write_text(json.dumps(taxonomy, indent=2, ensure_ascii=False), encoding="utf-8")
    return taxonomy


def expand_query(query: str) -> tuple[list[str], list[str]]:
    """Return (direct_tokens, expanded_tokens) supporting Spanish & English."""
    raw = tokenize_identifier(query)
    direct = [t for t in raw if t not in STOPWORDS]
    expanded: list[str] = []
    for tok in direct:
        expanded.append(tok)
        # Singularize simple English/Spanish plurals
        if tok.endswith("es") and len(tok) > 4:
            singular = tok[:-2]
            if singular in ES_TO_EN:
                expanded.extend(ES_TO_EN[singular])
        if tok.endswith("s") and len(tok) > 3:
            singular = tok[:-1]
            expanded.append(singular)
            if singular in ES_TO_EN:
                expanded.extend(ES_TO_EN[singular])
        if tok in ES_TO_EN:
            expanded.extend(ES_TO_EN[tok])
    # Deduplicate preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for t in expanded:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return direct, uniq


def search_index(
    index_path: Path,
    query: str,
    domain: str | None = None,
    category: str | None = None,
    material: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assets = data["assets"]
    n_docs = max(data["total_assets"], 1)
    avgdl = data.get("avg_doc_len", 5.0)
    df: dict[str, int] = data.get("doc_freq", {})

    direct_tokens, expanded_tokens = expand_query(query)
    k1, b = 1.5, 0.75

    mat_filter = strip_accents(material.lower()) if material else None
    if mat_filter and mat_filter in ES_TO_EN:
        mat_filter_set = set(ES_TO_EN[mat_filter]) | {mat_filter}
    elif mat_filter:
        mat_filter_set = {mat_filter}
    else:
        mat_filter_set = set()

    scored: list[tuple[float, dict[str, Any]]] = []
    for asset in assets:
        if domain and asset["domain"].lower() != domain.lower():
            continue
        if category and asset["category"].lower() != category.lower():
            continue
        if mat_filter_set:
            asset_mats = set(asset.get("materials", [])) | set(asset.get("tokens", []))
            if not (asset_mats & mat_filter_set):
                continue

        doc_tokens = asset["tokens"] + [asset["category"].lower(), asset["domain"]]
        tf = Counter(doc_tokens)
        dl = len(doc_tokens)
        score = 0.0

        # Exact asset ID match boost
        if query.strip().lower() == asset["id"].lower():
            score += 100.0
        elif query.strip().lower() in asset["id"].lower():
            score += 15.0

        for tok in expanded_tokens:
            weight = 1.4 if tok in direct_tokens else 1.0
            f = tf.get(tok, 0)
            if f > 0:
                doc_f = df.get(tok, 1)
                idf = math.log((n_docs - doc_f + 0.5) / (doc_f + 0.5) + 1.0)
                score += weight * idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * dl / avgdl))
            else:
                # Prefix / substring soft match for compound terms
                for dt in asset["tokens"]:
                    if len(tok) >= 4 and (dt.startswith(tok) or tok.startswith(dt) and len(dt) >= 4):
                        score += 0.45 * weight
                        break

        if score > 0:
            res = dict(asset)
            res["score"] = round(score, 3)
            scored.append((score, res))

    scored.sort(key=lambda x: (-x[0], x[1]["id"]))
    return [item for _, item in scored[:limit]]


def main() -> int:
    parser = argparse.ArgumentParser(description="NVIDIA SimReady Assets Catalog & Search")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Fetch catalog from Hugging Face and build index")
    p_build.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    p_build.add_argument("--taxonomy", type=Path, default=DEFAULT_TAXONOMY)

    p_search = sub.add_parser("search", help="Search assets using natural language (ES/EN)")
    p_search.add_argument("query", type=str)
    p_search.add_argument("--domain", type=str, default=None)
    p_search.add_argument("--category", type=str, default=None)
    p_search.add_argument("--material", type=str, default=None)
    p_search.add_argument("--limit", type=int, default=10)
    p_search.add_argument("--index", type=Path, default=DEFAULT_INDEX)
    p_search.add_argument("--json", action="store_true", dest="as_json")

    p_stats = sub.add_parser("stats", help="Print catalog taxonomy stats")
    p_stats.add_argument("--index", type=Path, default=DEFAULT_INDEX)

    args = parser.parse_args()
    if args.cmd == "build":
        tax = build_index(args.index, args.taxonomy)
        print(f"Indexed {tax['total_assets']} assets across {len(tax['domains'])} domains.")
        print(f"  Index:    {args.index}")
        print(f"  Taxonomy: {args.taxonomy}")
        return 0

    if args.cmd == "search":
        if not args.index.exists():
            print(f"Index not found at {args.index}. Run `build` first.", file=sys.stderr)
            return 1
        results = search_index(
            args.index, args.query,
            domain=args.domain, category=args.category,
            material=args.material, limit=args.limit,
        )
        if args.as_json:
            print(json.dumps(results, indent=2, ensure_ascii=False))
        else:
            print(f"Query: {args.query!r} -> {len(results)} result(s)")
            for i, r in enumerate(results, 1):
                mats = ",".join(r["materials"]) or "-"
                print(f"  {i:2d}. {r['id']:45s} [{r['domain']}/{r['category']}] mat={mats} score={r['score']}")
        return 0

    if args.cmd == "stats":
        data = json.loads(args.index.read_text(encoding="utf-8"))
        doms = Counter(a["domain"] for a in data["assets"])
        print(f"Dataset: {data['dataset']} | Total: {data['total_assets']} | License: {data['license']}")
        for d, c in doms.most_common():
            print(f"  {d:28s}: {c:4d}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
