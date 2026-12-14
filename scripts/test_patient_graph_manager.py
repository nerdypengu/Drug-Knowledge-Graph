"""Unit tests for Phase 1 PatientGraphManager (WAL locking, grounding, escalation)."""

from __future__ import annotations

import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from patient_graph_manager import PatientGraphManager, sanitize_patient_id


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

        print("[PASS] PatientGraphManager tests: grounding, allergy gate, escalation, WAL thread safety, AuditTrace")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    run_tests()

