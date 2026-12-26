"""Pure RelateDB Graph Visualizer using official `relate.viz` (neo4j-viz).

Renders standalone offline HTML interactive graph visualizations directly from any
RelateDB `.rl` database file without starting the FastAPI/React portal.

Examples:
    # 1. Visualize a Layer-2 portable patient graph (opens in browser)
    python scripts/visualize_relate.py --preset patient --open

    # 2. Visualize a Layer-1 drug neighborhood (e.g. Warfarin targets, CYP, foods, K24, DDI)
    python scripts/visualize_relate.py --preset drug --drug warfarin --open

    # 3. Visualize Layer-3 Indonesia (K24) or US (openFDA) commercial catalog
    python scripts/visualize_relate.py --preset k24 --open
    python scripts/visualize_relate.py --preset us_fda --drug atorvastatin --open

    # 4. Run any custom read-only Cypher returning nodes/relationships/paths
    python scripts/visualize_relate.py --db data/polypharmacy.rl \
        --cypher "MATCH (d:Drug)-[r:INTERACTS_WITH_FOOD]->(f:FoodOrSupplement) RETURN d, r, f LIMIT 60" --open
"""

from __future__ import annotations

import argparse
import re
import webbrowser
from pathlib import Path

import relate
from relate.viz import to_visualization_graph

ROOT_DIR = Path(__file__).resolve().parent.parent

DEFAULT_NODE_CAPTIONS: dict[str, str] = {
    "Drug": "name",
    "DrugRef": "name",
    "ConditionRef": "name",
    "AdverseEffectRef": "name",
    "AllergyRef": "name",
    "Patient": "display_name",
    "LocalProduct": "product_name",
    "CountryProduct": "product_name",
    "FormularyDrug": "drug_name",
    "InteractionEvent": "severity",
    "AuditTrace": "audit_id",
}


def build_preset(preset: str, drug: str, limit: int, db_override: str | None) -> tuple[Path, str, dict]:
    """Return (db_path, cypher_query, params) for a preset or custom query."""
    if preset == "patient":
        db_path = Path(db_override) if db_override else ROOT_DIR / "data" / "patients" / "pt_indonesia_01.rl"
        return db_path, "MATCH (n)-[r]->(m) RETURN n, r, m LIMIT $limit", {"limit": limit}

    if preset == "drug":
        db_path = Path(db_override) if db_override else ROOT_DIR / "data" / "polypharmacy.rl"
        cypher = (
            "MATCH (d:Drug {norm_name: $drug})-[r]-(m) "
            "WHERE NOT (m:InteractionEvent) "
            "RETURN d, r, m LIMIT $limit"
        )
        return db_path, cypher, {"drug": drug.strip().lower(), "limit": limit}

    if preset == "drug_ddi":
        db_path = Path(db_override) if db_override else ROOT_DIR / "data" / "polypharmacy.rl"
        cypher = (
            "MATCH (d:Drug {norm_name: $drug})-[r1:PARTICIPATES_IN]->(ie:InteractionEvent)<-[r2:PARTICIPATES_IN]-(other:Drug) "
            "RETURN d, r1, ie, r2, other LIMIT $limit"
        )
        return db_path, cypher, {"drug": drug.strip().lower(), "limit": limit}

    if preset == "k24":
        db_path = Path(db_override) if db_override else ROOT_DIR / "data" / "polypharmacy.rl"
        if drug:
            cypher = (
                "MATCH (lp:LocalProduct)-[r:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug {norm_name: $drug}) "
                "RETURN lp, r, d LIMIT $limit"
            )
            return db_path, cypher, {"drug": drug.strip().lower(), "limit": limit}
        return (
            db_path,
            "MATCH (lp:LocalProduct)-[r:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug) RETURN lp, r, d LIMIT $limit",
            {"limit": limit},
        )

    if preset == "us_fda":
        db_path = Path(db_override) if db_override else ROOT_DIR / "data" / "formularies" / "us_fda.rl"
        if drug:
            cypher = (
                "MATCH (fd:FormularyDrug {drug_norm: $drug})-[r:HAS_COUNTRY_PRODUCT]->(cp:CountryProduct) "
                "RETURN fd, r, cp LIMIT $limit"
            )
            return db_path, cypher, {"drug": drug.strip().lower(), "limit": limit}
        return (
            db_path,
            "MATCH (fd:FormularyDrug)-[r:HAS_COUNTRY_PRODUCT]->(cp:CountryProduct) RETURN fd, r, cp LIMIT $limit",
            {"limit": limit},
        )

    raise ValueError(f"Unknown preset: {preset}")


def render_relate_html(
    db_path: Path,
    cypher: str,
    params: dict,
    out_path: Path,
    height: str = "95vh",
) -> tuple[int, int, Path]:
    """Execute read-only Cypher and render standalone neo4j-viz HTML."""
    if not db_path.exists():
        raise FileNotFoundError(f"Relate database not found: {db_path}")

    with relate.connect(str(db_path), read_only=True) as conn:
        cur = conn.execute(cypher, params)
        vg = to_visualization_graph(cur, node_caption=DEFAULT_NODE_CAPTIONS)

    rendered = vg.render(width="100%", height=height)
    html_str = rendered.data if hasattr(rendered, "data") else str(rendered)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_str, encoding="utf-8")
    return len(vg.nodes), len(vg.relationships), out_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Visualize any RelateDB (.rl) file using official relate.viz (neo4j-viz).")
    parser.add_argument(
        "--preset",
        choices=["patient", "drug", "drug_ddi", "k24", "us_fda"],
        default="patient",
        help="Built-in subgraph preset (ignored if --cypher is passed).",
    )
    parser.add_argument("--db", default=None, help="Path to .rl database file (overrides preset default DB).")
    parser.add_argument("--drug", default="warfarin", help="Target drug norm_name for drug/k24/us_fda presets.")
    parser.add_argument("--cypher", default=None, help="Custom read-only Cypher query returning nodes/rels/paths.")
    parser.add_argument("--limit", type=int, default=80, help="Max paths/edges to render so the browser stays fast.")
    parser.add_argument("--out", default=None, help="Output HTML path (default: results/viz/viz_<preset>.html).")
    parser.add_argument("--open", action="store_true", help="Open generated HTML in default web browser.")
    args = parser.parse_args()

    if args.cypher:
        db_path = Path(args.db) if args.db else ROOT_DIR / "data" / "polypharmacy.rl"
        cypher = args.cypher
        params: dict = {}
        slug = "custom"
    else:
        drug_arg = "" if (args.preset in {"k24", "us_fda"} and args.drug == "warfarin" and "--drug" not in __import__("sys").argv) else args.drug
        db_path, cypher, params = build_preset(args.preset, drug_arg, args.limit, args.db)
        slug = re.sub(r"[^a-z0-9_]+", "_", f"{args.preset}_{drug_arg}".strip("_").lower())

    out_path = Path(args.out) if args.out else ROOT_DIR / "results" / "viz" / f"viz_{slug}.html"
    n_nodes, n_rels, saved = render_relate_html(db_path, cypher, params, out_path)
    print(f"Rendered {n_nodes} nodes, {n_rels} relationships -> {saved}")
    if args.open:
        webbrowser.open(saved.resolve().as_uri())


if __name__ == "__main__":
    main()
