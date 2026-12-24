"""Unit tests for Phase 1 PatientGraphManager (WAL locking, grounding, escalation)."""

from __future__ import annotations

import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from patient_graph_manager import PatientGraphManager, sanitize_patient_id
from regimen_optimizer import RegimenOptimizer


def run_tests() -> None:
    tmp_dir = Path(tempfile.mkdtemp(prefix="relate_patients_test_"))
    try:
        mgr = PatientGraphManager(patients_dir=tmp_dir)

        # 1. Patient ID validation
        assert sanitize_patient_id("demo_patient-01") == "demo_patient-01"
        try:
            sanitize_patient_id("../escape")
            raise AssertionError("Should reject path traversal")
        except ValueError:
            pass

        # 2. Create patient & verify grounding
        created = mgr.create_or_load_patient("pt_test_1", display_name="Test Patient", age=71, egfr=42.0)
        assert created["created"] is True
        assert created["patient"]["egfr"] == 42.0

        res = mgr.upsert_clinical_state(
            patient_id="pt_test_1",
            add_drugs=["Warfarin", "Aspirin", "FakeDrugXYZ"],
            conditions=["GI Bleeding", "FakeDiseaseXYZ"],
            prior_adverse_effects=[
                {"name": "Bleeding", "severity": "Severe", "suspected_drug": "Aspirin"}
            ],
            allergies=[{"name": "Ibuprofen", "reaction": "Bronchospasm"}],
            turn=1,
        )
        gr = res["grounding"]
        added_norms = {d["norm_name"] for d in gr["added_drugs"]}
        assert added_norms == {"warfarin", "acetylsalicylic acid"}, added_norms
        assert gr["unresolved"]["add_drugs"] == ["FakeDrugXYZ"]
        assert gr["conditions"][0]["norm_name"] == "hemorrhage"
        assert gr["unresolved"]["conditions"] == ["FakeDiseaseXYZ"]
        assert gr["prior_adverse_effects"][0]["name"] == "Bleeding / Anticoagulation"
        assert gr["allergies"][0]["norm_name"] == "ibuprofen"

        # 3. Allergy block check
        res_allergy = mgr.upsert_clinical_state(
            patient_id="pt_test_1",
            add_drugs=["Ibuprofen"],
            turn=2,
        )
        assert len(res_allergy["grounding"]["blocked_by_allergy"]) == 1
        assert "ibuprofen" not in res_allergy["patient"]["active_drug_norms"]

        # 4. Dynamic severity escalation via Federated Context Subgraph
        sub = mgr.get_patient_context_subgraph("pt_test_1")
        assert len(sub["conflicts"]) >= 1
        warfarin_asa = sub["conflicts"][0]
        assert warfarin_asa["effective_severity"] == "Contraindicated (Patient-Escalated)", warfarin_asa
        trigger_types = {t["type"] for t in warfarin_asa["escalation_triggers"]}
        assert "AdverseEffectRef" in trigger_types
        assert "ConditionRef" in trigger_types

        # 5. Concurrent per-patient WAL write safety
        def worker(i: int) -> None:
            drug = "Simvastatin" if i % 2 == 0 else "Omeprazole"
            mgr.upsert_clinical_state(patient_id="pt_test_1", add_drugs=[drug], turn=3 + i)

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(worker, range(10)))

        ctx = mgr.get_federated_context("pt_test_1")
        assert {"warfarin", "acetylsalicylic acid", "simvastatin", "omeprazole"}.issubset(
            set(ctx.active_drug_norms)
        ), ctx.active_drug_norms

        # 6. AuditTrace persistence
        audit = mgr.record_audit_trace("pt_test_1", ctx.active_drug_norms, "Escalated bleeding risk detected.")
        ctx2 = mgr.get_federated_context("pt_test_1")
        assert ctx2.latest_audit is not None
        assert ctx2.latest_audit["regimen_hash"] == audit["regimen_hash"]

        # 7. Temporal Medication Partitioning: completed PAST_MED triggers zero false-positive DDIs
        #    and supports multiple independent episodes of the same drug.
        mgr.create_or_load_patient("pt_temporal", display_name="Temporal Partition Patient", age=62)
        mgr.upsert_clinical_state("pt_temporal", add_drugs=["Warfarin", "Aspirin"], turn=1)
        sub_live = mgr.get_patient_context_subgraph("pt_temporal")
        assert len(sub_live["conflicts"]) == 1, f"Expected live DDI while both active, got {sub_live['conflicts']}"

        # Episode 1 stopped as normal completed course
        t_ep1 = (datetime.now(timezone.utc) - timedelta(days=90)).replace(microsecond=0).isoformat()
        mgr.upsert_clinical_state(
            "pt_temporal",
            remove_drugs=[{"name": "Aspirin", "stop_reason": "Completed dental prophylaxis", "outcome": "completed", "stopped_at": t_ep1}],
            turn=2,
        )
        sub_after_stop = mgr.get_patient_context_subgraph("pt_temporal")
        assert sub_after_stop["patient"]["active_drug_norms"] == ["warfarin"], sub_after_stop["patient"]["active_drug_norms"]
        assert len(sub_after_stop["conflicts"]) == 0, f"Completed PAST_MED leaked into live DDI check: {sub_after_stop['conflicts']}"

        # Restart Aspirin (Episode 2) and discontinue again later -> both PAST_MED episodes must persist cleanly
        t_ep2 = (datetime.now(timezone.utc) - timedelta(days=30)).replace(microsecond=0).isoformat()
        mgr.upsert_clinical_state("pt_temporal", add_drugs=["Aspirin"], turn=3)
        mgr.upsert_clinical_state(
            "pt_temporal",
            remove_drugs=[{"name": "Aspirin", "stop_reason": "Switched therapy", "outcome": "switched", "stopped_at": t_ep2}],
            turn=4,
        )
        ctx_temp = mgr.get_federated_context("pt_temporal")
        asa_episodes = [pm for pm in ctx_temp.past_drugs if pm["norm_name"] == "acetylsalicylic acid"]
        assert len(asa_episodes) == 2, f"Expected 2 distinct PAST_MED episodes, got {asa_episodes}"
        assert len({ep["episode_id"] for ep in asa_episodes}) == 2

        # 8. Consequence Promotion: intolerance/toxicity -> PRIOR_ADE; hypersensitivity -> ALLERGIC_TO
        mgr.upsert_clinical_state("pt_temporal", add_drugs=["Simvastatin", "Digoxin"], turn=5)
        promo_ade_res = mgr.upsert_clinical_state(
            "pt_temporal",
            remove_drugs=[{"name": "Simvastatin", "stop_reason": "Severe myopathy intolerance"}],
            turn=6,
        )
        promos_ade = promo_ade_res["grounding"]["promoted_consequences"]
        assert any(pr["type"] == "PRIOR_ADE" and "Myopathy" in pr["adverse_effect"] for pr in promos_ade), promos_ade
        assert "Myopathy / Rhabdomyolysis" in promo_ade_res["patient"]["prior_adverse_effect_names"]
        assert "simvastatin" not in promo_ade_res["patient"]["active_drug_norms"]

        promo_all_res = mgr.upsert_clinical_state(
            "pt_temporal",
            remove_drugs=[{"name": "Digoxin", "stop_reason": "Hypersensitivity urticaria rash"}],
            turn=7,
        )
        promos_all = promo_all_res["grounding"]["promoted_consequences"]
        assert any(pr["type"] == "ALLERGIC_TO" and pr["drug_norm"] == "digoxin" for pr in promos_all), promos_all
        assert "digoxin" in promo_all_res["patient"]["allergy_drug_norms"]
        re_add_blocked = mgr.upsert_clinical_state("pt_temporal", add_drugs=["Digoxin"], turn=8)
        assert len(re_add_blocked["grounding"]["blocked_by_allergy"]) == 1

        # 9. Pharmacokinetic Washout Window (Amiodarone = 42 days): active during washout, silent after expiry
        mgr.create_or_load_patient("pt_washout", display_name="Washout Patient", age=70)
        mgr.upsert_clinical_state("pt_washout", add_drugs=["Warfarin", "Metformin", "Amiodarone"], turn=1)
        stopped_5d_ago = (datetime.now(timezone.utc) - timedelta(days=5)).replace(microsecond=0).isoformat()
        mgr.upsert_clinical_state(
            "pt_washout",
            remove_drugs=[{"name": "Amiodarone", "outcome": "switched", "stop_reason": "Switching rhythm control", "stopped_at": stopped_5d_ago}],
            turn=2,
        )
        sub_wash_active = mgr.get_patient_context_subgraph("pt_washout")
        assert sub_wash_active["patient"]["active_drug_norms"] == ["metformin", "warfarin"]
        assert sub_wash_active["patient"]["washout_drug_norms"] == ["amiodarone"]
        assert any(c.get("washout_triggered") and "amiodarone" in c.get("washout_drugs", []) for c in sub_wash_active["conflicts"]), sub_wash_active["conflicts"]

        # Optimizer keeps only active slots (2), while penalizing washout Amiodarone conflicts cleanly
        opt = RegimenOptimizer(patients_dir=tmp_dir)
        opt_res = opt.optimize_regimen(patient_id="pt_washout", record_audit=False)
        assert len(opt_res["baseline"]["regimen"]) == 2
        assert any(rc.get("washout_triggered") for rc in opt_res["baseline"]["remaining_conflicts"]), opt_res["baseline"]

        # Evaluate same patient 50 days later (outside Amiodarone 42d washout window) -> 0 washout conflicts
        future_as_of = datetime.now(timezone.utc) + timedelta(days=50)
        sub_wash_expired = mgr.get_patient_context_subgraph("pt_washout", as_of=future_as_of)
        assert sub_wash_expired["patient"]["washout_drug_norms"] == []
        assert not any(c.get("washout_triggered") for c in sub_wash_expired["conflicts"])

        print(
            "[PASS] PatientGraphManager tests: grounding, allergy gate, escalation, WAL, AuditTrace, "
            "PAST_MED separation, multi-episode history, consequence promotion, and washout windows"
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    run_tests()

