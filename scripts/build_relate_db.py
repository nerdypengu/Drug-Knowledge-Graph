"""Phase 2 ETL builder: compiles the cleaned high-signal subgraph into data/polypharmacy.rl.

Builds an embedded single-file Relate database (< 50 MB) with the heterogeneous
polypharmacy ontology:
  Nodes: Drug, DrugAlias, InteractionEvent, AdverseEffect, Mechanism,
         TherapeuticCategory, FoodOrSupplement
  Rels:  PARTICIPATES_IN, CAUSES_EFFECT, HAS_MECHANISM, BELONGS_TO,
         INTERACTS_WITH_FOOD, ALIAS_OF

After writing and closing, re-opens data/polypharmacy.rl with read_only=True
to verify all imported counts and run parameterized CQ1-CQ5 smoke queries.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import relate

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kgc_rules import resolve_drug_alias  # noqa: E402

MAX_DB_BYTES = 50 * 1024 * 1024

HERO_KEEP = {
    "warfarin",
    "acetylsalicylic acid",
    "amiodarone",
    "simvastatin",
    "omeprazole",
    "dexlansoprazole",
    "pantoprazole",
    "esomeprazole",
    "dofetilide",
    "ibutilide",
    "bretylium",
}


def select_induced_cohort(
    drugs: list[dict[str, object]],
    raw_dir: Path,
    holdout_path: Path,
    min_degree: int,
) -> set[str]:
    """Select high-prevalence approved drugs + all benchmark/hero drugs for an induced subgraph."""
    drug_map = {str(d["norm_name"]): d for d in drugs}

    must_keep: set[str] = set(HERO_KEEP)
    if holdout_path.exists():
        for x in json.loads(holdout_path.read_text(encoding="utf-8")):
            must_keep.add(str(x["drug_a"]))
            must_keep.add(str(x["drug_b"]))

    sev_path = raw_dir / "DDI Database.json"
    if sev_path.exists():
        sev_data = json.loads(sev_path.read_text(encoding="utf-8"))
        for bucket in sev_data["drug_interactions"].values():
            for rec in bucket:
                for k in ("drug_a", "drug_b"):
                    cand = resolve_drug_alias(rec.get(k))
                    if cand in drug_map:
                        must_keep.add(cand)

    cohort: set[str] = set()
    for norm, d in drug_map.items():
        if norm in must_keep:
            cohort.add(norm)
        elif d["status"] == "approved" and d["therapeutic_categories"] and int(d["degree"]) >= min_degree:
            cohort.add(norm)
    return cohort


def resolve_raw_dir() -> Path:
    for candidate in (Path("Dataset/Raw"), Path("data/raw")):
        if candidate.is_dir():
            return candidate
    return Path("Dataset/Raw")


def build_database(
    processed_dir: Path,
    holdout_path: Path,
    db_path: Path,
    min_degree: int,
    batch_size: int,
) -> None:
    t0 = time.time()
    drugs_all = json.loads((processed_dir / "drugs.json").read_text(encoding="utf-8"))
    aliases = json.loads((processed_dir / "aliases.json").read_text(encoding="utf-8"))
    food_all = json.loads((processed_dir / "food_interactions.json").read_text(encoding="utf-8"))

    raw_dir = resolve_raw_dir()
    cohort = select_induced_cohort(drugs_all, raw_dir, holdout_path, min_degree)
    kept_drugs = [d for d in drugs_all if d["norm_name"] in cohort]

    kept_interactions: list[dict[str, object]] = []
    with (processed_dir / "interactions.jsonl").open("r", encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            if rec["drug_a"] in cohort and rec["drug_b"] in cohort:
                kept_interactions.append(
                    {
                        "pair_key": rec["pair_key"],
                        "drug_a": rec["drug_a"],
                        "drug_b": rec["drug_b"],
                        "description": rec["descriptions"][0],
                        "severity": rec["severity"],
                        "is_generic_only": bool(rec["is_generic_only"]),
                        "mechanisms": rec["mechanisms"],
                        "adverse_effects": rec["adverse_effects"],
                    }
                )

    kept_food = [f for f in food_all if f["drug_norm"] in cohort]
    kept_aliases = [
        {"alias": alias, "target": target}
        for alias, target in aliases.items()
        if target in cohort
    ]

    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    print(
        f"Building {db_path} | cohort={len(kept_drugs):,} drugs | "
        f"interactions={len(kept_interactions):,} | food_edges={len(kept_food):,}"
    )

    with relate.connect(str(db_path)) as db:
        # Constraints / lookup indexes
        for ddl in (
            "CREATE CONSTRAINT drug_norm IF NOT EXISTS FOR (d:Drug) REQUIRE d.norm_name IS UNIQUE",
            "CREATE CONSTRAINT alias_norm IF NOT EXISTS FOR (a:DrugAlias) REQUIRE a.norm_name IS UNIQUE",
            "CREATE CONSTRAINT mech_type IF NOT EXISTS FOR (m:Mechanism) REQUIRE m.type IS UNIQUE",
            "CREATE CONSTRAINT eff_name IF NOT EXISTS FOR (e:AdverseEffect) REQUIRE e.name IS UNIQUE",
            "CREATE CONSTRAINT cat_name IF NOT EXISTS FOR (c:TherapeuticCategory) REQUIRE c.name IS UNIQUE",
            "CREATE CONSTRAINT food_name IF NOT EXISTS FOR (f:FoodOrSupplement) REQUIRE f.name IS UNIQUE",
            "CREATE CONSTRAINT target_id IF NOT EXISTS FOR (t:Target) REQUIRE t.bioentity_id IS UNIQUE",
            "CREATE CONSTRAINT enzyme_id IF NOT EXISTS FOR (e:Enzyme) REQUIRE e.bioentity_id IS UNIQUE",
            "CREATE CONSTRAINT disease_norm IF NOT EXISTS FOR (dis:Disease) REQUIRE dis.norm_name IS UNIQUE",
        ):
            db.execute(ddl)

        # 1. Drug + TherapeuticCategory, Target, Enzyme, Disease nodes & relationships
        db.execute(
            """
            UNWIND $rows AS r
            CREATE (d:Drug {
                norm_name: r.norm_name,
                name: r.name,
                drugbank_id: r.drugbank_id,
                status: r.status,
                degree: r.degree
            })
            WITH d, r
            UNWIND r.therapeutic_categories AS cat
            MERGE (c:TherapeuticCategory {name: cat})
            CREATE (d)-[:BELONGS_TO]->(c)
            """,
            {"rows": kept_drugs},
        )

        target_drugs = [d for d in kept_drugs if d.get("targets")]
        if target_drugs:
            db.execute(
                """
                UNWIND $rows AS r
                MATCH (d:Drug {norm_name: r.norm_name})
                UNWIND r.targets AS tid
                MERGE (t:Target {bioentity_id: tid})
                CREATE (d)-[:TARGETS]->(t)
                """,
                {"rows": target_drugs},
            )

        enzyme_drugs = [d for d in kept_drugs if d.get("enzymes")]
        if enzyme_drugs:
            db.execute(
                """
                UNWIND $rows AS r
                MATCH (d:Drug {norm_name: r.norm_name})
                UNWIND r.enzymes AS eid
                MERGE (e:Enzyme {bioentity_id: eid})
                CREATE (d)-[:METABOLIZED_BY]->(e)
                """,
                {"rows": enzyme_drugs},
            )

        disease_drugs = [
            {
                "norm_name": d["norm_name"],
                "diseases": [{"name": dis, "norm_name": dis.lower()} for dis in d.get("diseases", [])],
            }
            for d in kept_drugs
            if d.get("diseases")
        ]
        if disease_drugs:
            db.execute(
                """
                UNWIND $rows AS r
                MATCH (d:Drug {norm_name: r.norm_name})
                UNWIND r.diseases AS dis
                MERGE (dn:Disease {norm_name: dis.norm_name})
                ON CREATE SET dn.name = dis.name
                CREATE (d)-[:INDICATED_FOR]->(dn)
                """,
                {"rows": disease_drugs},
            )

        # 2. DrugAlias nodes & ALIAS_OF edges
        if kept_aliases:
            db.execute(
                """
                UNWIND $rows AS r
                MATCH (d:Drug {norm_name: r.target})
                CREATE (a:DrugAlias {norm_name: r.alias})
                CREATE (a)-[:ALIAS_OF]->(d)
                """,
                {"rows": kept_aliases},
            )

        # 3. FoodOrSupplement nodes & INTERACTS_WITH_FOOD edges
        if kept_food:
            db.execute(
                """
                UNWIND $rows AS r
                MATCH (d:Drug {norm_name: r.drug_norm})
                MERGE (f:FoodOrSupplement {name: r.food_or_supplement})
                CREATE (d)-[:INTERACTS_WITH_FOOD {description: r.description}]->(f)
                """,
                {"rows": kept_food},
            )

        # 4. InteractionEvent, Mechanism, AdverseEffect & edges in batches
        for start in range(0, len(kept_interactions), batch_size):
            batch = kept_interactions[start : start + batch_size]
            db.execute(
                """
                UNWIND $rows AS r
                MATCH (a:Drug {norm_name: r.drug_a}), (b:Drug {norm_name: r.drug_b})
                CREATE (ie:InteractionEvent {
                    pair_key: r.pair_key,
                    description: r.description,
                    severity: r.severity,
                    is_generic_only: r.is_generic_only
                })
                CREATE (a)-[:PARTICIPATES_IN]->(ie)
                CREATE (b)-[:PARTICIPATES_IN]->(ie)
                WITH ie, r
                UNWIND r.mechanisms AS mname
                MERGE (m:Mechanism {type: mname})
                CREATE (ie)-[:HAS_MECHANISM]->(m)
                """,
                {"rows": batch},
            )
            # Attach AdverseEffect separately so generic-only events (empty list) still persist cleanly
            eff_batch = [r for r in batch if r["adverse_effects"]]
            if eff_batch:
                db.execute(
                    """
                    UNWIND $rows AS r
                    MATCH (a:Drug {norm_name: r.drug_a})-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug {norm_name: r.drug_b})
                    UNWIND r.adverse_effects AS ename
                    MERGE (e:AdverseEffect {name: ename})
                    CREATE (ie)-[:CAUSES_EFFECT]->(e)
                    """,
                    {"rows": eff_batch},
                )

        db.commit()
        db.flush()

    size_bytes = db_path.stat().st_size
    size_mb = size_bytes / (1024 * 1024)
    print(f"Finished build in {time.time() - t0:.2f}s | File size: {size_bytes:,} bytes ({size_mb:.2f} MB)")
    if size_bytes >= MAX_DB_BYTES:
        raise RuntimeError(f"Database size {size_mb:.2f} MB exceeds 50 MB limit; raise --min-degree.")


def verify_read_only(db_path: Path) -> None:
    """Open the compiled .rl store read-only and verify counts + CQ1-CQ5 queries."""
    print("\n" + "=" * 78)
    print(f"READ-ONLY VERIFICATION: {db_path}")
    print("=" * 78)

    with relate.connect(str(db_path), read_only=True) as db:
        node_labels = (
            "Drug",
            "DrugAlias",
            "InteractionEvent",
            "AdverseEffect",
            "Mechanism",
            "TherapeuticCategory",
            "FoodOrSupplement",
            "Target",
            "Enzyme",
            "Disease",
        )
        print("Node counts:")
        for lbl in node_labels:
            cnt = db.execute(f"MATCH (n:{lbl}) RETURN count(n) AS c").fetchone()["c"]
            print(f"  - {lbl:<22} {cnt:>8,}")

        rel_types = (
            "PARTICIPATES_IN",
            "CAUSES_EFFECT",
            "HAS_MECHANISM",
            "BELONGS_TO",
            "INTERACTS_WITH_FOOD",
            "ALIAS_OF",
            "TARGETS",
            "METABOLIZED_BY",
            "INDICATED_FOR",
        )
        print("Relationship counts:")
        for rt in rel_types:
            cnt = db.execute(f"MATCH ()-[r:{rt}]->() RETURN count(r) AS c").fetchone()["c"]
            print(f"  - {rt:<22} {cnt:>8,}")

        hero_raw = ["Warfarin", "Aspirin", "Amiodarone", "Simvastatin", "Omeprazole"]
        hero_norm = [resolve_drug_alias(x) for x in hero_raw]

        # CQ1: Direct Conflict Audit
        cq1 = db.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name < b.norm_name
            MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
            RETURN a.name AS drug_a, b.name AS drug_b, ie.severity AS severity,
                   collect(DISTINCT m.type) AS mechanisms, ie.description AS description
            ORDER BY drug_a, drug_b
            LIMIT $limit
            """,
            {"drugs": hero_norm, "limit": 25},
        ).fetchall()
        print(f"\nCQ1 (Direct Conflicts in Hero Regimen): {len(cq1)} pairs")
        for r in cq1:
            print(f"  - {r['drug_a']} + {r['drug_b']} [{r['severity']}]: {r['mechanisms']}")

        # CQ2: Cumulative Toxicity Convergence (>= 2 pairs)
        cq2 = db.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name < b.norm_name
            MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
            MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
            WITH e.name AS adverse_effect,
                 collect(DISTINCT a.name + ' + ' + b.name) AS pairs,
                 collect(DISTINCT m.type) AS mechanisms
            WHERE size(pairs) >= 2
            RETURN adverse_effect, size(pairs) AS pair_count, pairs, mechanisms
            ORDER BY pair_count DESC, adverse_effect
            LIMIT $limit
            """,
            {"drugs": hero_norm, "limit": 15},
        ).fetchall()
        print(f"\nCQ2 (Cumulative Toxicity Convergence): {len(cq2)} converging effects")
        for r in cq2:
            print(f"  - {r['adverse_effect']} ({r['pair_count']} pairs): {r['pairs']} via {r['mechanisms']}")

        # CQ3: Regimen Bottleneck Detection
        cq3 = db.execute(
            """
            MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
            WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name <> b.norm_name
            RETURN a.name AS drug, count(DISTINCT b) AS regimen_conflicts, a.degree AS global_degree
            ORDER BY regimen_conflicts DESC, global_degree DESC
            LIMIT $limit
            """,
            {"drugs": hero_norm, "limit": 10},
        ).fetchall()
        print("\nCQ3 (Bottleneck Ranking):")
        for r in cq3:
            print(f"  - {r['drug']}: {r['regimen_conflicts']} regimen conflicts (global_degree={r['global_degree']})")

        # CQ4: Conflict-Free Same-Class Substitute for Amiodarone (Closed-World guarded)
        others = [d for d in hero_norm if d != "amiodarone"]
        cq4 = db.execute(
            """
            MATCH (target:Drug {norm_name: $target})-[:BELONGS_TO]->(cat:TherapeuticCategory)<-[:BELONGS_TO]-(cand:Drug)
            WHERE cand.norm_name <> $target
              AND cand.status = $status
              AND cand.degree >= $min_deg
              AND NOT EXISTS {
                  MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(o:Drug)
                  WHERE o.norm_name IN $others
              }
            RETURN cand.name AS substitute, cat.name AS category, cand.degree AS global_degree
            ORDER BY cand.degree DESC
            LIMIT $limit
            """,
            {"target": "amiodarone", "status": "approved", "min_deg": 10, "others": others, "limit": 10},
        ).fetchall()
        print(f"\nCQ4 (Conflict-Free Substitutes for Amiodarone): {len(cq4)} found")
        for r in cq4:
            print(f"  - {r['substitute']} (class={r['category']}, global_degree={r['global_degree']})")

        # CQ5: Cross-Domain Lifestyle / Dietary Audit
        cq5 = db.execute(
            """
            MATCH (d:Drug)-[rel:INTERACTS_WITH_FOOD]->(f:FoodOrSupplement)
            WHERE d.norm_name IN $drugs AND f.name IN $foods
            RETURN d.name AS drug, f.name AS food_or_supplement, rel.description AS description
            ORDER BY d.name, f.name
            LIMIT $limit
            """,
            {"drugs": hero_norm, "foods": ["Grapefruit", "Alcohol", "St. John's Wort", "Vitamin K"], "limit": 20},
        ).fetchall()
        print(f"\nCQ5 (Lifestyle / Dietary Audit): {len(cq5)} flags")
        for r in cq5:
            print(f"  - {r['drug']} + {r['food_or_supplement']}: {r['description']}")

        # CQ6: Cross-Class Shared-Target Discovery (3-hop)
        cq6 = db.execute(
            """
            MATCH (d1:Drug)-[:TARGETS]->(t:Target)<-[:TARGETS]-(d2:Drug)
            WHERE d1.norm_name < d2.norm_name
              AND d1.status = $status AND d2.status = $status
              AND NOT EXISTS {
                  MATCH (d1)-[:BELONGS_TO]->(:TherapeuticCategory)<-[:BELONGS_TO]-(d2)
              }
            RETURN d1.name AS drug_a, d2.name AS drug_b,
                   count(DISTINCT t) AS shared_targets,
                   collect(DISTINCT t.bioentity_id) AS target_ids
            ORDER BY shared_targets DESC, drug_a, drug_b
            LIMIT $limit
            """,
            {"status": "approved", "limit": 5},
        ).fetchall()
        print(f"\nCQ6 (Cross-Class Shared-Target Pairs): top {len(cq6)}")
        for r in cq6:
            print(f"  - {r['drug_a']} <-> {r['drug_b']}: {r['shared_targets']} targets {r['target_ids'][:5]}")

        # CQ7: Guilt-by-Target Drug Repurposing (4-hop) for Hypertension
        cq7 = db.execute(
            """
            MATCH (known:Drug)-[:INDICATED_FOR]->(dis:Disease {norm_name: $disease})
            MATCH (known)-[:TARGETS]->(t:Target)<-[:TARGETS]-(cand:Drug)
            WHERE cand.status = $status
              AND cand.degree >= $min_deg
              AND NOT (cand)-[:INDICATED_FOR]->(dis)
            RETURN cand.name AS candidate,
                   cand.degree AS global_degree,
                   count(DISTINCT t) AS shared_targets,
                   collect(DISTINCT known.name) AS bridge_drugs,
                   collect(DISTINCT t.bioentity_id) AS target_ids
            ORDER BY shared_targets DESC, global_degree DESC
            LIMIT $limit
            """,
            {"disease": "hypertension", "status": "approved", "min_deg": 10, "limit": 5},
        ).fetchall()
        print(f"\nCQ7 (Repurposing Candidates for Hypertension): {len(cq7)} found")
        for r in cq7:
            print(f"  - {r['candidate']} ({r['shared_targets']} targets {r['target_ids'][:4]}) via {r['bridge_drugs'][:4]}")

        # CQ8: Polypharmacy-Safe Repurposing (CQ7 filtered against hero regimen)
        cq8 = db.execute(
            """
            MATCH (known:Drug)-[:INDICATED_FOR]->(dis:Disease {norm_name: $disease})
            MATCH (known)-[:TARGETS]->(t:Target)<-[:TARGETS]-(cand:Drug)
            WHERE cand.status = $status
              AND cand.degree >= $min_deg
              AND NOT (cand)-[:INDICATED_FOR]->(dis)
              AND NOT EXISTS {
                  MATCH (cand)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(reg:Drug)
                  WHERE reg.norm_name IN $regimen
              }
            RETURN cand.name AS candidate,
                   cand.degree AS global_degree,
                   count(DISTINCT t) AS shared_targets,
                   collect(DISTINCT known.name) AS bridge_drugs
            ORDER BY shared_targets DESC, global_degree DESC
            LIMIT $limit
            """,
            {"disease": "hypertension", "status": "approved", "min_deg": 10, "regimen": hero_norm, "limit": 5},
        ).fetchall()
        print(f"\nCQ8 (Hero-Regimen-Safe Repurposing for Hypertension): {len(cq8)} found")
        for r in cq8:
            print(f"  - {r['candidate']} ({r['shared_targets']} targets) via {r['bridge_drugs'][:4]}")

        # CQ9: Shared-Enzyme PK Collision Explanation (3-hop)
        cq9 = db.execute(
            """
            MATCH (a:Drug)-[:METABOLIZED_BY]->(enz:Enzyme)<-[:METABOLIZED_BY]-(b:Drug)
            WHERE a.norm_name < b.norm_name
              AND EXISTS {
                  MATCH (a)-[:PARTICIPATES_IN]->(:InteractionEvent)<-[:PARTICIPATES_IN]-(b)
              }
            RETURN a.name AS drug_a, b.name AS drug_b,
                   count(DISTINCT enz) AS shared_enzymes,
                   collect(DISTINCT enz.bioentity_id) AS enzyme_ids
            ORDER BY shared_enzymes DESC, drug_a, drug_b
            LIMIT $limit
            """,
            {"limit": 5},
        ).fetchall()
        print(f"\nCQ9 (Shared-Enzyme PK Collisions): top {len(cq9)}")
        for r in cq9:
            print(f"  - {r['drug_a']} + {r['drug_b']}: {r['shared_enzymes']} enzymes {r['enzyme_ids'][:5]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile clean polypharmacy data into Relate .rl database.")
    parser.add_argument("--processed-dir", default="data/processed")
    parser.add_argument("--holdout-path", default="data/benchmark/ddi_holdout.json")
    parser.add_argument("--db-path", default="data/polypharmacy.rl")
    parser.add_argument("--min-degree", type=int, default=350)
    parser.add_argument("--batch-size", type=int, default=2000)
    parser.add_argument("--verify-only", action="store_true", help="Skip rebuild and verify existing .rl read-only")
    args = parser.parse_args()

    db_path = Path(args.db_path)
    if not args.verify_only:
        build_database(
            processed_dir=Path(args.processed_dir),
            holdout_path=Path(args.holdout_path),
            db_path=db_path,
            min_degree=args.min_degree,
            batch_size=args.batch_size,
        )
    verify_read_only(db_path)


if __name__ == "__main__":
    main()

