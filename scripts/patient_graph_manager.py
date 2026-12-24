"""Phase 1: Dual-Store Per-Patient Episodic Graph Manager.

Manages isolated per-patient Relate (.rl) stores under data/patients/{patient_id}.rl
alongside read-only queries to data/polypharmacy.rl:
  - Per-patient_id threading.Lock WAL write discipline (short-lived connections)
  - Write-Time Grounding against canonical Drug, Disease, and AdverseEffect nodes
  - Federated Context Snapshots (Python cross-store parameter injection)
  - Dynamic Severity Escalation (Moderate/Unspecified -> Contraindicated)
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import relate

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_KB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
DEFAULT_PATIENTS_DIR = ROOT_DIR / "data" / "patients"

_PATIENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Controlled clinical synonym helpers that still resolve strictly against polypharmacy.rl
_DISEASE_SYNONYMS: dict[str, str] = {
    "afib": "atrial fibrillation",
    "a-fib": "atrial fibrillation",
    "gi bleed": "hemorrhage",
    "gi bleeding": "hemorrhage",
    "gastrointestinal bleeding": "hemorrhage",
    "gastrointestinal hemorrhage": "hemorrhage",
    "bleeding": "hemorrhage",
    "peptic ulcer": "peptic ulcer disease",
    "pud": "peptic ulcer disease",
    "high blood pressure": "hypertension",
    "htn": "hypertension",
    "chf": "heart failure",
    "congestive heart failure": "heart failure",
    "t2dm": "type 2 diabetes mellitus",
    "type 2 diabetes": "type 2 diabetes mellitus",
    "t1dm": "type 1 diabetes mellitus",
    "type 1 diabetes": "type 1 diabetes mellitus",
    "diabetes": "diabetes mellitus",
    "cad": "coronary artery disease",
    "gerd": "gerd / acid reflux",
    "acid reflux": "gerd / acid reflux",
    "depression": "major depressive disorder",
    "mdd": "major depressive disorder",
    "dvt": "thromboembolism / dvt / pe",
    "pe": "thromboembolism / dvt / pe",
    "arrhythmia": "ventricular arrhythmia",
}

_ADVERSE_EFFECT_SYNONYMS: dict[str, str] = {
    "bleeding": "Bleeding / Anticoagulation",
    "gi bleed": "Bleeding / Anticoagulation",
    "gi bleeding": "Bleeding / Anticoagulation",
    "hemorrhage": "Bleeding / Anticoagulation",
    "anticoagulation": "Bleeding / Anticoagulation",
    "nephrotoxicity": "Nephrotoxicity",
    "kidney injury": "Nephrotoxicity",
    "renal toxicity": "Nephrotoxicity",
    "aki": "Nephrotoxicity",
    "hyperkalemia": "Hyperkalemia",
    "high potassium": "Hyperkalemia",
    "hypokalemia": "Hypokalemia",
    "low potassium": "Hypokalemia",
    "qtc": "QTc Prolongation",
    "qt prolongation": "QTc Prolongation",
    "qtc prolongation": "QTc Prolongation",
    "rhabdomyolysis": "Myopathy / Rhabdomyolysis",
    "myopathy": "Myopathy / Rhabdomyolysis",
    "muscle pain": "Myopathy / Rhabdomyolysis",
    "hepatotoxicity": "Hepatotoxicity",
    "liver toxicity": "Hepatotoxicity",
    "hypoglycemia": "Hypoglycemia",
    "low blood sugar": "Hypoglycemia",
    "serotonin syndrome": "Serotonin Toxicity",
    "serotonin toxicity": "Serotonin Toxicity",
    "cns depression": "CNS Depression",
    "sedation": "Sedation",
    "hypotension": "Hypotension",
    "bradycardia": "Bradycardia",
    "toxicity": "Drug Accumulation / Toxicity Risk",
    "drug accumulation": "Drug Accumulation / Toxicity Risk",
}

# Explicit Condition (Disease.norm_name) -> risky AdverseEffect.name mapping
# (polypharmacy.rl links Disease only to Drug via INDICATED_FOR, not directly to AdverseEffect)
CONDITION_RISK_EFFECTS: dict[str, set[str]] = {
    "hemorrhage": {"Bleeding / Anticoagulation"},
    "peptic ulcer disease": {"Bleeding / Anticoagulation"},
    "atrial fibrillation": {"Arrhythmia", "QTc Prolongation", "Bradycardia", "Tachycardia", "Bleeding / Anticoagulation"},
    "ventricular arrhythmia": {"Arrhythmia", "QTc Prolongation", "Cardiotoxicity", "Bradycardia", "AV Block"},
    "heart failure": {"Heart Failure", "Cardiotoxicity", "Arrhythmia", "Hypotension", "Hyperkalemia", "Nephrotoxicity"},
    "hypertension": {"Hypertension", "Loss of Antihypertensive Efficacy", "Vasoconstriction"},
    "hypotension": {"Hypotension", "Orthostatic Hypotension"},
    "diabetes mellitus": {"Hypoglycemia", "Hyperglycemia"},
    "type 1 diabetes mellitus": {"Hypoglycemia", "Hyperglycemia"},
    "type 2 diabetes mellitus": {"Hypoglycemia", "Hyperglycemia", "Nephrotoxicity"},
    "hypoglycemia": {"Hypoglycemia"},
    "epilepsy / seizures": {"Neuroexcitotoxicity", "Neurotoxicity", "CNS Depression"},
    "asthma": {"Reduced Bronchodilation Alteration Efficacy"},
    "copd": {"Reduced Bronchodilation Alteration Efficacy", "CNS Depression"},
    "coronary artery disease": {"Cardiotoxicity", "Arrhythmia", "Vasoconstriction", "Thrombosis Risk"},
    "thromboembolism / dvt / pe": {"Thrombosis Risk", "Bleeding / Anticoagulation"},
    "stroke prevention": {"Bleeding / Anticoagulation", "Thrombosis Risk"},
    "gerd / acid reflux": {"Bleeding / Anticoagulation"},
    "myopathy": {"Myopathy / Rhabdomyolysis"},
}

RENAL_IMPAIRMENT_EFFECTS: set[str] = {
    "Nephrotoxicity",
    "Hyperkalemia",
    "Drug Accumulation / Toxicity Risk",
    "Hypoglycemia",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_iso_datetime(ts: str | None) -> datetime | None:
    if not ts or not str(ts).strip():
        return None
    raw = str(ts).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _days_since_iso(
    stopped_at: str | None,
    as_of: str | datetime | None = None,
) -> float | None:
    stop_dt = _parse_iso_datetime(stopped_at)
    if stop_dt is None:
        return None
    if isinstance(as_of, datetime):
        ref_dt = as_of.replace(tzinfo=timezone.utc) if as_of.tzinfo is None else as_of.astimezone(timezone.utc)
    elif isinstance(as_of, str) and as_of.strip():
        ref_dt = _parse_iso_datetime(as_of) or datetime.now(timezone.utc)
    else:
        ref_dt = datetime.now(timezone.utc)
    return (ref_dt - stop_dt).total_seconds() / 86400.0


# Pharmacokinetic washout windows (days post-discontinuation where clinical DDI/enzyme
# persistence remains active, e.g. long half-life antiarrhythmics/SSRIs and irreversible MAOIs).
WASHOUT_WINDOW_DAYS: dict[str, int] = {
    "amiodarone": 42,
    "fluoxetine": 35,
    "chloroquine": 30,
    "hydroxychloroquine": 30,
    "leflunomide": 28,
    "phenobarbital": 21,
    "phenelzine": 14,
    "tranylcypromine": 14,
    "isocarboxazid": 14,
    "selegiline": 14,
    "rasagiline": 14,
}


def get_washout_days(drug_norm: str) -> int:
    return int(WASHOUT_WINDOW_DAYS.get(normalize_text(drug_norm), 0))


_HYPERSENSITIVITY_KEYWORDS = (
    "hypersensitiv",
    "allerg",
    "anaphylax",
    "urticaria",
    "angioedema",
    "stevens",
    "sjs",
    "rash",
    "swelling",
    "alergi",
)

_INTOLERANCE_TOXICITY_KEYWORDS = (
    "intoleran",
    "toxic",
    "adverse",
    "side effect",
    "efek samping",
    "bleed",
    "hemorrhag",
    "nephro",
    "renal",
    "kidney",
    "hepato",
    "liver",
    "myopath",
    "rhabdo",
    "myalgia",
    "qt",
    "arrhythm",
    "serotonin",
    "hypotens",
    "bradycard",
    "hyperkal",
    "hypokal",
    "cough",
    "batuk",
    "nausea",
    "mual",
    "intoksikasi",
    "accumulat",
)


def _classify_stop_consequence(stop_reason: str | None, outcome: str | None) -> str:
    combined = normalize_text(f"{outcome or ''} {stop_reason or ''}")
    if any(kw in combined for kw in _HYPERSENSITIVITY_KEYWORDS):
        return "hypersensitivity"
    if any(kw in combined for kw in _INTOLERANCE_TOXICITY_KEYWORDS):
        return "intolerance_toxicity"
    norm_out = normalize_text(outcome or "")
    if any(kw in norm_out for kw in ("switch", "substitut", "swap", "replac")):
        return "switched"
    return "completed"


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def sanitize_patient_id(patient_id: str) -> str:
    pid = patient_id.strip()
    if not _PATIENT_ID_RE.match(pid):
        raise ValueError(
            "Invalid patient_id. Use 1-64 characters matching ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$."
        )
    return pid


@dataclass
class FederatedPatientContext:
    patient_id: str
    display_name: str
    age: int | None
    egfr: float | None
    doctor_id: str | None
    doctor_name: str | None
    active_drugs: list[dict[str, Any]]
    active_drug_norms: list[str]
    conditions: list[dict[str, Any]]
    condition_norms: list[str]
    prior_adverse_effects: list[dict[str, Any]]
    prior_adverse_effect_names: list[str]
    allergies: list[dict[str, Any]]
    allergy_drug_norms: list[str]
    suspected_ade_drug_norms: list[str]
    latest_audit: dict[str, Any] | None
    past_drugs: list[dict[str, Any]] = field(default_factory=list)
    washout_drugs: list[dict[str, Any]] = field(default_factory=list)
    washout_drug_norms: list[str] = field(default_factory=list)
    interactive_drug_norms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PatientGraphManager:
    """Thread-safe manager for isolated per-patient Relate stores + KB grounding."""

    def __init__(
        self,
        kb_path: Path | str | None = None,
        patients_dir: Path | str | None = None,
    ) -> None:
        if kb_path is not None:
            self.kb_path = Path(kb_path)
        else:
            env_kb = os.environ.get("RELATE_DB_PATH")
            if env_kb:
                p = Path(env_kb)
                self.kb_path = p if p.is_absolute() else (ROOT_DIR / p)
            else:
                self.kb_path = DEFAULT_KB_PATH

        if patients_dir is not None:
            self.patients_dir = Path(patients_dir)
        else:
            env_dir = os.environ.get("RELATE_PATIENTS_DIR")
            if env_dir:
                p = Path(env_dir)
                self.patients_dir = p if p.is_absolute() else (ROOT_DIR / p)
            else:
                self.patients_dir = DEFAULT_PATIENTS_DIR

        self._registry_lock = threading.Lock()
        self._patient_locks: dict[str, threading.Lock] = {}

    def _get_patient_lock(self, patient_id: str) -> threading.Lock:
        with self._registry_lock:
            lock = self._patient_locks.get(patient_id)
            if lock is None:
                lock = threading.Lock()
                self._patient_locks[patient_id] = lock
            return lock

    def patient_db_path(self, patient_id: str) -> Path:
        pid = sanitize_patient_id(patient_id)
        return self.patients_dir / f"{pid}.rl"

    @contextmanager
    def _open_kb_readonly(self) -> Iterator[relate.Connection]:
        if not self.kb_path.exists():
            raise FileNotFoundError(f"Biomedical KB not found: {self.kb_path}")
        with relate.connect(str(self.kb_path), read_only=True) as conn:
            yield conn

    @contextmanager
    def _open_patient_conn(self, patient_id: str, *, write: bool) -> Iterator[relate.Connection]:
        pid = sanitize_patient_id(patient_id)
        db_path = self.patient_db_path(pid)
        if write:
            db_path.parent.mkdir(parents=True, exist_ok=True)
        elif not db_path.exists():
            raise FileNotFoundError(f"Patient store not found for patient_id={pid!r}")

        lock = self._get_patient_lock(pid)
        with lock:
            with relate.connect(str(db_path), read_only=not write) as conn:
                yield conn

    def _ensure_patient_schema(self, conn: relate.Connection) -> None:
        ddls = (
            "CREATE CONSTRAINT patient_id_uniq IF NOT EXISTS FOR (p:Patient) REQUIRE p.patient_id IS UNIQUE",
            "CREATE CONSTRAINT cond_norm_uniq IF NOT EXISTS FOR (c:ConditionRef) REQUIRE c.norm_name IS UNIQUE",
            "CREATE CONSTRAINT drug_norm_uniq IF NOT EXISTS FOR (d:DrugRef) REQUIRE d.norm_name IS UNIQUE",
            "CREATE CONSTRAINT eff_name_uniq IF NOT EXISTS FOR (e:AdverseEffectRef) REQUIRE e.name IS UNIQUE",
            "CREATE CONSTRAINT allergy_norm_uniq IF NOT EXISTS FOR (a:AllergyRef) REQUIRE a.norm_name IS UNIQUE",
            "CREATE CONSTRAINT audit_id_uniq IF NOT EXISTS FOR (au:AuditTrace) REQUIRE au.audit_id IS UNIQUE",
        )
        for ddl in ddls:
            conn.execute(ddl)

    # ------------------------------------------------------------------
    # Write-Time Grounding Gate
    # ------------------------------------------------------------------

    def _ground_drugs_with_conn(
        self, conn: relate.Connection, raw_drugs: list[str]
    ) -> tuple[list[dict[str, Any]], list[str]]:
        cleaned = [normalize_text(x) for x in raw_drugs if x and str(x).strip()]
        raw_nonempty = [str(x).strip() for x in raw_drugs if x and str(x).strip()]
        if not cleaned:
            return [], []

        direct_rows = conn.execute(
            """
            MATCH (d:Drug)
            WHERE d.norm_name IN $names
            OPTIONAL MATCH (d)-[:BELONGS_TO]->(c:TherapeuticCategory)
            RETURN d.norm_name AS norm_name, d.name AS name, d.drugbank_id AS drugbank_id,
                   d.status AS status, d.degree AS degree,
                   collect(DISTINCT c.name) AS categories
            LIMIT $limit
            """,
            {"names": cleaned, "limit": len(cleaned)},
        ).fetchall()
        resolved_map: dict[str, dict[str, Any]] = {str(r["norm_name"]): dict(r) for r in direct_rows}
        remaining = [n for n in cleaned if n not in resolved_map]

        alias_map: dict[str, str] = {}
        if remaining:
            alias_rows = conn.execute(
                """
                MATCH (a:DrugAlias)-[:ALIAS_OF]->(d:Drug)
                WHERE a.norm_name IN $names
                OPTIONAL MATCH (d)-[:BELONGS_TO]->(c:TherapeuticCategory)
                RETURN a.norm_name AS alias, d.norm_name AS norm_name, d.name AS name,
                       d.drugbank_id AS drugbank_id, d.status AS status, d.degree AS degree,
                       collect(DISTINCT c.name) AS categories
                LIMIT $limit
                """,
                {"names": remaining, "limit": len(remaining)},
            ).fetchall()
            for r in alias_rows:
                alias = str(r["alias"])
                canon = str(r["norm_name"])
                alias_map[alias] = canon
                if canon not in resolved_map:
                    resolved_map[canon] = {
                        "norm_name": canon,
                        "name": r["name"],
                        "drugbank_id": r["drugbank_id"],
                        "status": r["status"],
                        "degree": r["degree"],
                        "categories": r["categories"],
                    }

        # Fallback: exact drugbank_id match (e.g. DB00945) or prefix match if unique/top-degree
        still_missing = [n for n in remaining if n not in alias_map]
        for q in still_missing:
            if q.startswith("db") and q[2:].isdigit():
                db_rows = conn.execute(
                    """
                    MATCH (d:Drug)
                    WHERE toLower(d.drugbank_id) = $dbid
                    OPTIONAL MATCH (d)-[:BELONGS_TO]->(c:TherapeuticCategory)
                    RETURN d.norm_name AS norm_name, d.name AS name, d.drugbank_id AS drugbank_id,
                           d.status AS status, d.degree AS degree,
                           collect(DISTINCT c.name) AS categories
                    LIMIT 1
                    """,
                    {"dbid": q},
                ).fetchall()
                if db_rows:
                    canon = str(db_rows[0]["norm_name"])
                    alias_map[q] = canon
                    resolved_map.setdefault(canon, dict(db_rows[0]))
                    continue

            if len(q) >= 4:
                sub_rows = conn.execute(
                    """
                    MATCH (d:Drug)
                    WHERE d.norm_name STARTS WITH $q
                    OPTIONAL MATCH (d)-[:BELONGS_TO]->(c:TherapeuticCategory)
                    RETURN d.norm_name AS norm_name, d.name AS name, d.drugbank_id AS drugbank_id,
                           d.status AS status, d.degree AS degree,
                           collect(DISTINCT c.name) AS categories
                    ORDER BY size(d.norm_name) ASC, d.degree DESC
                    LIMIT 1
                    """,
                    {"q": q},
                ).fetchall()
                if sub_rows:
                    canon = str(sub_rows[0]["norm_name"])
                    alias_map[q] = canon
                    resolved_map.setdefault(canon, dict(sub_rows[0]))

        grounded: list[dict[str, Any]] = []
        unresolved: list[str] = []
        seen: set[str] = set()
        for orig, norm in zip(raw_nonempty, cleaned):
            canon = alias_map.get(norm, norm)
            if canon in resolved_map:
                if canon not in seen:
                    seen.add(canon)
                    item = dict(resolved_map[canon])
                    item["input_name"] = orig
                    grounded.append(item)
            else:
                unresolved.append(orig)
        return grounded, unresolved

    def _ground_conditions_with_conn(
        self, conn: relate.Connection, raw_conditions: list[str]
    ) -> tuple[list[dict[str, Any]], list[str]]:
        raw_nonempty = [str(x).strip() for x in raw_conditions if x and str(x).strip()]
        if not raw_nonempty:
            return [], []

        all_diseases = conn.execute(
            "MATCH (dis:Disease) RETURN dis.norm_name AS norm_name, dis.name AS name"
        ).fetchall()
        by_norm = {str(r["norm_name"]): dict(r) for r in all_diseases}

        grounded: list[dict[str, Any]] = []
        unresolved: list[str] = []
        seen: set[str] = set()

        for orig in raw_nonempty:
            norm = normalize_text(orig)
            mapped = _DISEASE_SYNONYMS.get(norm, norm)
            match: dict[str, Any] | None = by_norm.get(mapped)
            if match is None:
                # Substring match against canonical Disease.norm_name
                cands = [
                    row for d_norm, row in by_norm.items()
                    if mapped in d_norm or d_norm in mapped
                ]
                if cands:
                    cands.sort(key=lambda r: len(str(r["norm_name"])))
                    match = cands[0]
            if match is not None:
                canon = str(match["norm_name"])
                if canon not in seen:
                    seen.add(canon)
                    item = dict(match)
                    item["input_name"] = orig
                    grounded.append(item)
            else:
                unresolved.append(orig)
        return grounded, unresolved

    def _ground_effects_with_conn(
        self, conn: relate.Connection, raw_effects: list[str]
    ) -> tuple[list[dict[str, Any]], list[str]]:
        raw_nonempty = [str(x).strip() for x in raw_effects if x and str(x).strip()]
        if not raw_nonempty:
            return [], []

        all_effs = conn.execute("MATCH (e:AdverseEffect) RETURN e.name AS name").fetchall()
        by_lower = {str(r["name"]).lower(): str(r["name"]) for r in all_effs}

        grounded: list[dict[str, Any]] = []
        unresolved: list[str] = []
        seen: set[str] = set()

        for orig in raw_nonempty:
            norm = normalize_text(orig)
            syn = _ADVERSE_EFFECT_SYNONYMS.get(norm)
            canon_name: str | None = None
            if syn and syn.lower() in by_lower:
                canon_name = by_lower[syn.lower()]
            elif norm in by_lower:
                canon_name = by_lower[norm]
            else:
                cands = [
                    full_name for lower_name, full_name in by_lower.items()
                    if norm in lower_name or lower_name in norm
                ]
                if cands:
                    cands.sort(key=len)
                    canon_name = cands[0]

            if canon_name is not None:
                if canon_name not in seen:
                    seen.add(canon_name)
                    grounded.append({"name": canon_name, "input_name": orig})
            else:
                unresolved.append(orig)
        return grounded, unresolved

    def ground_clinical_entities(
        self,
        drugs: list[str] | None = None,
        conditions: list[str] | None = None,
        adverse_effects: list[str] | None = None,
    ) -> dict[str, Any]:
        """Resolve raw clinical strings against polypharmacy.rl before any patient write."""
        with self._open_kb_readonly() as kb:
            g_drugs, u_drugs = self._ground_drugs_with_conn(kb, drugs or [])
            g_conds, u_conds = self._ground_conditions_with_conn(kb, conditions or [])
            g_effs, u_effs = self._ground_effects_with_conn(kb, adverse_effects or [])
        return {
            "grounded": {
                "drugs": g_drugs,
                "conditions": g_conds,
                "adverse_effects": g_effs,
            },
            "unresolved": {
                "drugs": u_drugs,
                "conditions": u_conds,
                "adverse_effects": u_effs,
            },
        }

    # ------------------------------------------------------------------
    # Patient Lifecycle & Longitudinal Writes
    # ------------------------------------------------------------------

    def list_patients(self) -> list[dict[str, Any]]:
        """List all cached patient profiles in data/patients/*.rl."""
        if not self.patients_dir.exists():
            return []
        profiles: list[dict[str, Any]] = []
        for rl_file in sorted(self.patients_dir.glob("*.rl")):
            pid = rl_file.stem
            try:
                ctx = self.get_federated_context(pid)
                profiles.append(
                    {
                        "patient_id": ctx.patient_id,
                        "display_name": ctx.display_name,
                        "age": ctx.age,
                        "egfr": ctx.egfr,
                        "doctor_id": ctx.doctor_id,
                        "doctor_name": ctx.doctor_name,
                        "active_drug_count": len(ctx.active_drugs),
                        "past_drug_count": len(ctx.past_drugs),
                        "washout_count": len(ctx.washout_drugs),
                        "condition_count": len(ctx.conditions),
                        "prior_ade_count": len(ctx.prior_adverse_effects),
                        "allergy_count": len(ctx.allergies),
                        "active_drugs": [d["name"] for d in ctx.active_drugs],
                        "washout_drugs": [d["name"] for d in ctx.washout_drugs],
                        "conditions": [c["name"] for c in ctx.conditions],
                    }
                )
            except Exception:
                continue
        return profiles

    def create_or_load_patient(
        self,
        patient_id: str,
        display_name: str | None = None,
        age: int | None = None,
        egfr: float | None = None,
        doctor_id: str | None = None,
        doctor_name: str | None = None,
    ) -> dict[str, Any]:
        """Create or load data/patients/{patient_id}.rl and return its longitudinal state."""
        pid = sanitize_patient_id(patient_id)
        now = _utc_now()
        db_path = self.patient_db_path(pid)
        is_new = not db_path.exists()

        with self._open_patient_conn(pid, write=True) as conn:
            self._ensure_patient_schema(conn)
            existing = conn.execute(
                "MATCH (p:Patient {patient_id: $pid}) RETURN p.patient_id AS pid",
                {"pid": pid},
            ).fetchall()

            if not existing:
                conn.execute(
                    """
                    CREATE (p:Patient {
                        patient_id: $pid,
                        display_name: $name,
                        age: $age,
                        egfr: $egfr,
                        doctor_id: $doc_id,
                        doctor_name: $doc_name,
                        created_at: $ts,
                        updated_at: $ts
                    })
                    """,
                    {
                        "pid": pid,
                        "name": (display_name or pid).strip(),
                        "age": age,
                        "egfr": egfr,
                        "doc_id": (doctor_id or "").strip() or None,
                        "doc_name": (doctor_name or "").strip() or None,
                        "ts": now,
                    },
                )
            else:
                updates: dict[str, Any] = {"pid": pid, "ts": now}
                set_clauses = ["p.updated_at = $ts"]
                if display_name is not None and display_name.strip():
                    set_clauses.append("p.display_name = $name")
                    updates["name"] = display_name.strip()
                if age is not None:
                    set_clauses.append("p.age = $age")
                    updates["age"] = int(age)
                if egfr is not None:
                    set_clauses.append("p.egfr = $egfr")
                    updates["egfr"] = float(egfr)
                if doctor_id is not None and doctor_id.strip():
                    set_clauses.append("p.doctor_id = $doc_id")
                    updates["doc_id"] = doctor_id.strip()
                if doctor_name is not None and doctor_name.strip():
                    set_clauses.append("p.doctor_name = $doc_name")
                    updates["doc_name"] = doctor_name.strip()
                conn.execute(
                    f"MATCH (p:Patient {{patient_id: $pid}}) SET {', '.join(set_clauses)}",
                    updates,
                )

        ctx = self.get_federated_context(pid)
        return {
            "created": is_new,
            "patient": ctx.to_dict(),
        }

    def upsert_clinical_state(
        self,
        patient_id: str,
        add_drugs: list[str | dict[str, Any]] | None = None,
        remove_drugs: list[str | dict[str, Any]] | None = None,
        conditions: list[str] | None = None,
        remove_conditions: list[str] | None = None,
        prior_adverse_effects: list[str | dict[str, Any]] | None = None,
        allergies: list[str | dict[str, Any]] | None = None,
        egfr: float | None = None,
        age: int | None = None,
        turn: int = 1,
        drug_reason: str | None = None,
        doctor_id: str | None = None,
        doctor_name: str | None = None,
        stop_reason: str | None = None,
        stop_outcome: str | None = None,
        stopped_at: str | None = None,
    ) -> dict[str, Any]:
        """Ground free-text clinical updates against polypharmacy.rl and commit to patient store.

        Uses typed temporal separation: active medications sit on ``[:ACTIVE_MED]`` edges and
        retired or completed medications sit on multi-episode ``[:PAST_MED]`` edges.
        Discontinuations indicating intolerance, toxicity, or hypersensitivity automatically
        promote ``[:PRIOR_ADE]`` or ``[:ALLERGIC_TO]`` consequences.
        """
        pid = sanitize_patient_id(patient_id)
        if not self.patient_db_path(pid).exists():
            self.create_or_load_patient(
                pid, age=age, egfr=egfr, doctor_id=doctor_id, doctor_name=doctor_name
            )

        now = _utc_now()
        default_reason = str(drug_reason or "").strip()
        default_stop_reason = str(stop_reason or "").strip()
        default_stop_outcome = str(stop_outcome or "").strip()
        default_stopped_at = str(stopped_at or "").strip() or now
        has_explicit_stop_meta = bool(
            default_stop_reason or default_stop_outcome or (stopped_at and str(stopped_at).strip())
        )

        # Parse structured vs plain string items
        add_drug_names: list[str] = []
        add_drug_doses: dict[str, str] = {}
        add_drug_reasons: dict[str, str] = {}
        add_drug_skus: dict[str, str] = {}
        for item in add_drugs or []:
            if isinstance(item, dict):
                nm = str(item.get("name") or item.get("drug") or "").strip()
                if nm:
                    norm_nm = normalize_text(nm)
                    add_drug_names.append(nm)
                    if item.get("dose"):
                        add_drug_doses[norm_nm] = str(item["dose"]).strip()
                    rsn = str(item.get("reason") or default_reason).strip()
                    if rsn:
                        add_drug_reasons[norm_nm] = rsn
                    sku = str(item.get("local_sku") or "").strip()
                    if sku:
                        add_drug_skus[norm_nm] = sku
            else:
                nm = str(item).strip()
                if nm:
                    add_drug_names.append(nm)
                    if default_reason:
                        add_drug_reasons[normalize_text(nm)] = default_reason

        remove_drug_names: list[str] = []
        remove_drug_meta: dict[str, dict[str, Any]] = {}
        for item in remove_drugs or []:
            if isinstance(item, dict):
                nm = str(item.get("name") or item.get("drug") or "").strip()
                if nm:
                    norm_nm = normalize_text(nm)
                    remove_drug_names.append(nm)
                    item_reason = str(
                        item.get("stop_reason") or item.get("reason") or default_stop_reason
                    ).strip()
                    item_outcome = str(item.get("outcome") or default_stop_outcome).strip()
                    item_stopped = str(item.get("stopped_at") or default_stopped_at).strip()
                    item_explicit = bool(
                        item.get("stop_reason")
                        or item.get("reason")
                        or item.get("outcome")
                        or item.get("stopped_at")
                        or has_explicit_stop_meta
                    )
                    remove_drug_meta[norm_nm] = {
                        "stop_reason": item_reason,
                        "outcome": item_outcome,
                        "stopped_at": item_stopped,
                        "started_at": str(item.get("started_at") or "").strip(),
                        "dose": str(item.get("dose") or "").strip(),
                        "local_sku": str(item.get("local_sku") or "").strip(),
                        "washout_days": item.get("washout_days"),
                        "explicit": item_explicit,
                    }
            else:
                nm = str(item).strip()
                if nm:
                    remove_drug_names.append(nm)
                    remove_drug_meta[normalize_text(nm)] = {
                        "stop_reason": default_stop_reason,
                        "outcome": default_stop_outcome,
                        "stopped_at": default_stopped_at,
                        "started_at": "",
                        "dose": "",
                        "local_sku": "",
                        "washout_days": None,
                        "explicit": has_explicit_stop_meta,
                    }

        cond_names = [str(x).strip() for x in (conditions or []) if str(x).strip()]
        remove_cond_names = [str(x).strip() for x in (remove_conditions or []) if str(x).strip()]

        ade_names: list[str] = []
        ade_meta: dict[str, dict[str, str]] = {}
        for item in prior_adverse_effects or []:
            if isinstance(item, dict):
                nm = str(item.get("name") or item.get("adverse_effect") or "").strip()
                if nm:
                    ade_names.append(nm)
                    ade_meta[normalize_text(nm)] = {
                        "severity": str(item.get("severity") or "Moderate"),
                        "suspected_drug": str(item.get("suspected_drug") or "").strip(),
                    }
            else:
                nm = str(item).strip()
                if nm:
                    ade_names.append(nm)

        allergy_names: list[str] = []
        allergy_rxn: dict[str, str] = {}
        for item in allergies or []:
            if isinstance(item, dict):
                nm = str(item.get("name") or item.get("drug") or "").strip()
                if nm:
                    allergy_names.append(nm)
                    allergy_rxn[normalize_text(nm)] = str(item.get("reaction") or "Hypersensitivity").strip()
            else:
                nm = str(item).strip()
                if nm:
                    allergy_names.append(nm)

        suspected_names = [m["suspected_drug"] for m in ade_meta.values() if m.get("suspected_drug")]

        # Write-Time Grounding Gate against immutable biomedical KB + consequence ADE resolution
        rem_resolved_ades: dict[str, list[str]] = {}
        with self._open_kb_readonly() as kb:
            g_add_drugs, u_add_drugs = self._ground_drugs_with_conn(kb, add_drug_names)
            g_rem_drugs, u_rem_drugs = self._ground_drugs_with_conn(kb, remove_drug_names)
            g_conds, u_conds = self._ground_conditions_with_conn(kb, cond_names)
            g_rem_conds, u_rem_conds = self._ground_conditions_with_conn(kb, remove_cond_names)
            g_ades, u_ades = self._ground_effects_with_conn(kb, ade_names)
            g_allergies, u_allergies = self._ground_drugs_with_conn(kb, allergy_names)
            g_suspected, _ = self._ground_drugs_with_conn(kb, suspected_names)

            for d in g_rem_drugs:
                d_norm = str(d["norm_name"])
                meta = remove_drug_meta.get(normalize_text(str(d["input_name"])), {})
                s_reason = str(meta.get("stop_reason") or "")
                s_outcome = str(meta.get("outcome") or "")
                if _classify_stop_consequence(s_reason, s_outcome) == "intolerance_toxicity":
                    norm_rsn = normalize_text(s_reason)
                    candidates = [s_reason] if s_reason else []
                    for syn_key in sorted(_ADVERSE_EFFECT_SYNONYMS.keys(), key=len, reverse=True):
                        if syn_key in norm_rsn:
                            candidates.append(syn_key)
                    matched_effs, _ = self._ground_effects_with_conn(kb, candidates)
                    rem_resolved_ades[d_norm] = (
                        [str(e["name"]) for e in matched_effs] or ["Drug Accumulation / Toxicity Risk"]
                    )

        suspected_lookup = {
            normalize_text(item["input_name"]): str(item["norm_name"])
            for item in g_suspected
        }

        promoted_consequences: list[dict[str, Any]] = []
        retired_past_meds: list[dict[str, Any]] = []

        with self._open_patient_conn(pid, write=True) as conn:
            self._ensure_patient_schema(conn)

            # Update patient scalar metadata if provided
            scalar_updates: dict[str, Any] = {"pid": pid, "ts": now}
            sets = ["p.updated_at = $ts"]
            if egfr is not None:
                sets.append("p.egfr = $egfr")
                scalar_updates["egfr"] = float(egfr)
            if age is not None:
                sets.append("p.age = $age")
                scalar_updates["age"] = int(age)
            if doctor_id is not None and doctor_id.strip():
                sets.append("p.doctor_id = $doc_id")
                scalar_updates["doc_id"] = doctor_id.strip()
            if doctor_name is not None and doctor_name.strip():
                sets.append("p.doctor_name = $doc_name")
                scalar_updates["doc_name"] = doctor_name.strip()
            conn.execute(
                f"MATCH (p:Patient {{patient_id: $pid}}) SET {', '.join(sets)}",
                scalar_updates,
            )

            def _retire_to_past_med(
                d_info: dict[str, Any],
                s_reason: str,
                s_outcome: str,
                s_stopped_at: str,
                explicit_history: bool,
                override_dose: str = "",
                override_sku: str = "",
                override_started_at: str = "",
                override_washout_days: Any = None,
            ) -> bool:
                d_norm = str(d_info["norm_name"])
                active_rows = conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})-[r:ACTIVE_MED]->(d:DrugRef {norm_name: $norm})
                    RETURN r.dose AS dose, r.reason AS reason, r.local_sku AS local_sku, r.started_at AS started_at
                    LIMIT 1
                    """,
                    {"pid": pid, "norm": d_norm},
                ).fetchall()
                if not active_rows and not explicit_history:
                    return False

                prev = dict(active_rows[0]) if active_rows else {}
                conseq = _classify_stop_consequence(s_reason, s_outcome)
                final_outcome = s_outcome or (
                    "hypersensitivity"
                    if conseq == "hypersensitivity"
                    else (
                        "intolerance_toxicity"
                        if conseq == "intolerance_toxicity"
                        else ("switched" if conseq == "switched" else "completed")
                    )
                )
                w_days = (
                    int(override_washout_days)
                    if override_washout_days is not None
                    else get_washout_days(d_norm)
                )
                ep_id = f"{pid}:{d_norm}:{uuid.uuid4().hex[:8]}"
                past_row = {
                    "episode_id": ep_id,
                    "norm_name": d_norm,
                    "drugbank_id": str(d_info["drugbank_id"]),
                    "name": str(d_info["name"]),
                    "dose": override_dose or str(prev.get("dose") or "standard"),
                    "reason": str(prev.get("reason") or ""),
                    "local_sku": override_sku or str(prev.get("local_sku") or ""),
                    "started_at": override_started_at or str(prev.get("started_at") or s_stopped_at),
                    "stopped_at": s_stopped_at,
                    "outcome": final_outcome,
                    "stop_reason": s_reason,
                    "washout_days": w_days,
                    "turn_stopped": int(turn),
                }
                conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})
                    MERGE (d:DrugRef {norm_name: $row.norm_name})
                    SET d.drugbank_id = $row.drugbank_id, d.name = $row.name
                    CREATE (p)-[past:PAST_MED {
                        episode_id: $row.episode_id,
                        dose: $row.dose,
                        reason: $row.reason,
                        local_sku: $row.local_sku,
                        started_at: $row.started_at,
                        stopped_at: $row.stopped_at,
                        outcome: $row.outcome,
                        stop_reason: $row.stop_reason,
                        washout_days: $row.washout_days,
                        turn_stopped: $row.turn_stopped
                    }]->(d)
                    """,
                    {"pid": pid, "row": past_row},
                )
                if active_rows:
                    conn.execute(
                        """
                        MATCH (p:Patient {patient_id: $pid})-[r:ACTIVE_MED]->(d:DrugRef {norm_name: $norm})
                        DELETE r
                        """,
                        {"pid": pid, "norm": d_norm},
                    )
                retired_past_meds.append(past_row)

                # Consequence promotion from retirement reason / outcome
                if conseq == "hypersensitivity":
                    rxn = s_reason or s_outcome or "Hypersensitivity"
                    conn.execute(
                        """
                        MATCH (p:Patient {patient_id: $pid})
                        MERGE (a:AllergyRef {norm_name: $norm})
                        SET a.drugbank_id = $dbid, a.name = $name
                        MERGE (p)-[rel:ALLERGIC_TO]->(a)
                        SET rel.reaction = $rxn,
                            rel.promoted_from = "stop_reason",
                            rel.recorded_at = coalesce(rel.recorded_at, $ts)
                        """,
                        {
                            "pid": pid,
                            "norm": d_norm,
                            "dbid": str(d_info["drugbank_id"]),
                            "name": str(d_info["name"]),
                            "rxn": rxn,
                            "ts": s_stopped_at,
                        },
                    )
                    promoted_consequences.append(
                        {"type": "ALLERGIC_TO", "drug": str(d_info["name"]), "drug_norm": d_norm, "reaction": rxn}
                    )
                elif conseq == "intolerance_toxicity":
                    for eff_nm in rem_resolved_ades.get(d_norm, ["Drug Accumulation / Toxicity Risk"]):
                        conn.execute(
                            """
                            MATCH (p:Patient {patient_id: $pid})
                            MERGE (e:AdverseEffectRef {name: $ename})
                            MERGE (p)-[rel:PRIOR_ADE]->(e)
                            SET rel.severity = "Moderate",
                                rel.suspected_drug_norm = $dnorm,
                                rel.promoted_from = "stop_reason",
                                rel.turn_added = $turn
                            """,
                            {"pid": pid, "ename": eff_nm, "dnorm": d_norm, "turn": int(turn)},
                        )
                        promoted_consequences.append(
                            {
                                "type": "PRIOR_ADE",
                                "drug": str(d_info["name"]),
                                "drug_norm": d_norm,
                                "adverse_effect": eff_nm,
                                "stop_reason": s_reason,
                            }
                        )
                return True

            # Retire deactivated meds into typed PAST_MED episodes (+ consequence promotion)
            if g_rem_drugs:
                for d in g_rem_drugs:
                    meta = remove_drug_meta.get(normalize_text(str(d["input_name"])), {})
                    _retire_to_past_med(
                        d_info=d,
                        s_reason=str(meta.get("stop_reason") or ""),
                        s_outcome=str(meta.get("outcome") or ""),
                        s_stopped_at=str(meta.get("stopped_at") or default_stopped_at),
                        explicit_history=bool(meta.get("explicit")),
                        override_dose=str(meta.get("dose") or ""),
                        override_sku=str(meta.get("local_sku") or ""),
                        override_started_at=str(meta.get("started_at") or ""),
                        override_washout_days=meta.get("washout_days"),
                    )

            # Upsert active meds (prevent adding drugs the patient is already allergic to unless forced—reject & report)
            existing_allergies = {
                str(r["norm_name"])
                for r in conn.execute(
                    "MATCH (p:Patient {patient_id: $pid})-[:ALLERGIC_TO]->(a:AllergyRef) RETURN a.norm_name AS norm_name",
                    {"pid": pid},
                ).fetchall()
            }
            new_allergy_norms = {str(a["norm_name"]) for a in g_allergies}
            blocked_by_allergy: list[dict[str, Any]] = []
            allowed_add_drugs: list[dict[str, Any]] = []
            for d in g_add_drugs:
                if str(d["norm_name"]) in (existing_allergies | new_allergy_norms):
                    blocked_by_allergy.append(d)
                else:
                    allowed_add_drugs.append(d)

            if allowed_add_drugs:
                med_rows = [
                    {
                        "norm_name": str(d["norm_name"]),
                        "drugbank_id": str(d["drugbank_id"]),
                        "name": str(d["name"]),
                        "dose": add_drug_doses.get(normalize_text(str(d["input_name"])), "standard"),
                        "reason": add_drug_reasons.get(normalize_text(str(d["input_name"])), ""),
                        "local_sku": add_drug_skus.get(normalize_text(str(d["input_name"])), ""),
                        "ts": now,
                        "turn": int(turn),
                    }
                    for d in allowed_add_drugs
                ]
                conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})
                    UNWIND $rows AS r
                    MERGE (d:DrugRef {norm_name: r.norm_name})
                    SET d.drugbank_id = r.drugbank_id, d.name = r.name
                    MERGE (p)-[rel:ACTIVE_MED]->(d)
                    SET rel.dose = r.dose,
                        rel.reason = CASE WHEN r.reason <> '' THEN r.reason ELSE coalesce(rel.reason, '') END,
                        rel.local_sku = CASE WHEN r.local_sku <> '' THEN r.local_sku ELSE coalesce(rel.local_sku, '') END,
                        rel.started_at = coalesce(rel.started_at, r.ts),
                        rel.turn_added = r.turn
                    """,
                    {"pid": pid, "rows": med_rows},
                )

            # Remove deactivated conditions
            if g_rem_conds:
                rem_c_norms = [str(c["norm_name"]) for c in g_rem_conds]
                conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})-[r:HAS_CONDITION]->(c:ConditionRef)
                    WHERE c.norm_name IN $norms
                    DELETE r
                    """,
                    {"pid": pid, "norms": rem_c_norms},
                )

            # Upsert conditions
            if g_conds:
                cond_rows = [
                    {"norm_name": str(c["norm_name"]), "name": str(c["name"]), "ts": now}
                    for c in g_conds
                ]
                conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})
                    UNWIND $rows AS r
                    MERGE (c:ConditionRef {norm_name: r.norm_name})
                    SET c.name = r.name
                    MERGE (p)-[rel:HAS_CONDITION]->(c)
                    SET rel.status = "active", rel.recorded_at = coalesce(rel.recorded_at, r.ts)
                    """,
                    {"pid": pid, "rows": cond_rows},
                )

            # Upsert prior adverse effects
            if g_ades:
                ade_rows = []
                for e in g_ades:
                    in_norm = normalize_text(str(e["input_name"]))
                    meta = ade_meta.get(in_norm, {})
                    susp_raw = meta.get("suspected_drug", "")
                    susp_norm = suspected_lookup.get(normalize_text(susp_raw), "") if susp_raw else ""
                    ade_rows.append(
                        {
                            "name": str(e["name"]),
                            "severity": meta.get("severity", "Moderate"),
                            "suspected_drug_norm": susp_norm,
                            "turn": int(turn),
                        }
                    )
                conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})
                    UNWIND $rows AS r
                    MERGE (e:AdverseEffectRef {name: r.name})
                    MERGE (p)-[rel:PRIOR_ADE]->(e)
                    SET rel.severity = r.severity,
                        rel.suspected_drug_norm = r.suspected_drug_norm,
                        rel.turn_added = r.turn
                    """,
                    {"pid": pid, "rows": ade_rows},
                )

            # Upsert allergies (also retire active med edge to PAST_MED if newly marked allergic)
            if g_allergies:
                all_rows = [
                    {
                        "norm_name": str(a["norm_name"]),
                        "drugbank_id": str(a["drugbank_id"]),
                        "name": str(a["name"]),
                        "reaction": allergy_rxn.get(normalize_text(str(a["input_name"])), "Hypersensitivity"),
                        "ts": now,
                    }
                    for a in g_allergies
                ]
                conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})
                    UNWIND $rows AS r
                    MERGE (a:AllergyRef {norm_name: r.norm_name})
                    SET a.drugbank_id = r.drugbank_id, a.name = r.name
                    MERGE (p)-[rel:ALLERGIC_TO]->(a)
                    SET rel.reaction = r.reaction, rel.recorded_at = coalesce(rel.recorded_at, r.ts)
                    """,
                    {"pid": pid, "rows": all_rows},
                )
                for r_all in all_rows:
                    _retire_to_past_med(
                        d_info=r_all,
                        s_reason=str(r_all["reaction"] or "Hypersensitivity"),
                        s_outcome="hypersensitivity",
                        s_stopped_at=now,
                        explicit_history=False,
                    )

        ctx = self.get_federated_context(pid)
        return {
            "patient": ctx.to_dict(),
            "grounding": {
                "added_drugs": allowed_add_drugs,
                "blocked_by_allergy": blocked_by_allergy,
                "removed_drugs": g_rem_drugs,
                "retired_past_meds": retired_past_meds,
                "promoted_consequences": promoted_consequences,
                "conditions": g_conds,
                "removed_conditions": g_rem_conds,
                "prior_adverse_effects": g_ades,
                "allergies": g_allergies,
                "unresolved": {
                    "add_drugs": u_add_drugs,
                    "remove_drugs": u_rem_drugs,
                    "conditions": u_conds,
                    "remove_conditions": u_rem_conds,
                    "prior_adverse_effects": u_ades,
                    "allergies": u_allergies,
                },
            },
        }

    def record_audit_trace(
        self, patient_id: str, regimen_norms: list[str], summary: str
    ) -> dict[str, Any]:
        """Persist a compact latest AuditTrace snapshot in data/patients/{patient_id}.rl."""
        pid = sanitize_patient_id(patient_id)
        now = _utc_now()
        reg_sorted = sorted(set(regimen_norms))
        reg_hash = hashlib.sha256("|".join(reg_sorted).encode("utf-8")).hexdigest()[:16]
        audit_id = f"{pid}_latest"

        with self._open_patient_conn(pid, write=True) as conn:
            self._ensure_patient_schema(conn)
            conn.execute(
                """
                MATCH (p:Patient {patient_id: $pid})
                MERGE (au:AuditTrace {audit_id: $aid})
                SET au.timestamp = $ts, au.regimen_hash = $hash, au.summary = $summary
                MERGE (p)-[:RECORDED_AUDIT]->(au)
                """,
                {
                    "pid": pid,
                    "aid": audit_id,
                    "ts": now,
                    "hash": reg_hash,
                    "summary": summary[:600],
                },
            )
        return {"audit_id": audit_id, "timestamp": now, "regimen_hash": reg_hash, "summary": summary[:600]}

    # ------------------------------------------------------------------
    # Federated Snapshot & Dynamic Escalation
    # ------------------------------------------------------------------

    def get_federated_context(
        self,
        patient_id: str,
        as_of: str | datetime | None = None,
    ) -> FederatedPatientContext:
        """Read patient_{id}.rl and return typed canonical arrays for KB query injection."""
        pid = sanitize_patient_id(patient_id)
        with self._open_patient_conn(pid, write=False) as conn:
            p_rows = conn.execute(
                """
                MATCH (p:Patient {patient_id: $pid})
                RETURN p.patient_id AS patient_id, p.display_name AS display_name,
                       p.age AS age, p.egfr AS egfr,
                       p.doctor_id AS doctor_id, p.doctor_name AS doctor_name
                LIMIT 1
                """,
                {"pid": pid},
            ).fetchall()
            if not p_rows:
                raise ValueError(f"Patient node missing inside store for {pid!r}")
            p = p_rows[0]

            meds = [
                dict(r)
                for r in conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})-[rel:ACTIVE_MED]->(d:DrugRef)
                    RETURN d.norm_name AS norm_name, d.drugbank_id AS drugbank_id, d.name AS name,
                           rel.dose AS dose, rel.reason AS reason, rel.local_sku AS local_sku,
                           rel.started_at AS started_at, rel.turn_added AS turn_added
                    ORDER BY d.name
                    """,
                    {"pid": pid},
                ).fetchall()
            ]
            raw_past = [
                dict(r)
                for r in conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})-[rel:PAST_MED]->(d:DrugRef)
                    RETURN rel.episode_id AS episode_id, d.norm_name AS norm_name,
                           d.drugbank_id AS drugbank_id, d.name AS name,
                           rel.dose AS dose, rel.reason AS reason, rel.local_sku AS local_sku,
                           rel.started_at AS started_at, rel.stopped_at AS stopped_at,
                           rel.outcome AS outcome, rel.stop_reason AS stop_reason,
                           rel.washout_days AS washout_days, rel.turn_stopped AS turn_stopped
                    ORDER BY rel.stopped_at DESC, d.name ASC
                    """,
                    {"pid": pid},
                ).fetchall()
            ]
            conds = [
                dict(r)
                for r in conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})-[rel:HAS_CONDITION]->(c:ConditionRef)
                    RETURN c.norm_name AS norm_name, c.name AS name, rel.status AS status
                    ORDER BY c.name
                    """,
                    {"pid": pid},
                ).fetchall()
            ]
            ades = [
                dict(r)
                for r in conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})-[rel:PRIOR_ADE]->(e:AdverseEffectRef)
                    RETURN e.name AS name, rel.severity AS severity,
                           rel.suspected_drug_norm AS suspected_drug_norm, rel.turn_added AS turn_added
                    ORDER BY e.name
                    """,
                    {"pid": pid},
                ).fetchall()
            ]
            allergies = [
                dict(r)
                for r in conn.execute(
                    """
                    MATCH (p:Patient {patient_id: $pid})-[rel:ALLERGIC_TO]->(a:AllergyRef)
                    RETURN a.norm_name AS norm_name, a.drugbank_id AS drugbank_id, a.name AS name,
                           rel.reaction AS reaction
                    ORDER BY a.name
                    """,
                    {"pid": pid},
                ).fetchall()
            ]
            audits = conn.execute(
                """
                MATCH (p:Patient {patient_id: $pid})-[:RECORDED_AUDIT]->(au:AuditTrace)
                RETURN au.audit_id AS audit_id, au.timestamp AS timestamp,
                       au.regimen_hash AS regimen_hash, au.summary AS summary
                ORDER BY au.timestamp DESC
                LIMIT 1
                """,
                {"pid": pid},
            ).fetchall()

        suspected_drugs = sorted(
            {
                str(e["suspected_drug_norm"])
                for e in ades
                if e.get("suspected_drug_norm")
            }
        )
        active_norms = [str(m["norm_name"]) for m in meds]
        active_set = set(active_norms)

        past_meds: list[dict[str, Any]] = []
        washout_by_norm: dict[str, dict[str, Any]] = {}
        for row in raw_past:
            p_norm = str(row["norm_name"])
            w_days = int(row.get("washout_days") or 0) or get_washout_days(p_norm)
            days_since = _days_since_iso(row.get("stopped_at"), as_of=as_of)
            in_washout = bool(
                w_days > 0
                and days_since is not None
                and -0.01 <= days_since < float(w_days)
                and p_norm not in active_set
            )
            rem_days = (
                round(max(0.0, float(w_days) - max(0.0, days_since)), 1)
                if in_washout and days_since is not None
                else 0.0
            )
            item = {
                **row,
                "washout_days": w_days,
                "days_since_stopped": round(days_since, 2) if days_since is not None else None,
                "in_washout": in_washout,
                "washout_remaining_days": rem_days,
            }
            past_meds.append(item)
            if in_washout and p_norm not in washout_by_norm:
                washout_by_norm[p_norm] = item

        washout_meds = sorted(washout_by_norm.values(), key=lambda r: str(r.get("name") or ""))
        washout_norms = [str(w["norm_name"]) for w in washout_meds]
        interactive_norms = sorted(active_set | set(washout_norms))

        return FederatedPatientContext(
            patient_id=str(p["patient_id"]),
            display_name=str(p.get("display_name") or pid),
            age=p.get("age"),
            egfr=p.get("egfr"),
            doctor_id=(str(p["doctor_id"]) if p.get("doctor_id") else None),
            doctor_name=(str(p["doctor_name"]) if p.get("doctor_name") else None),
            active_drugs=meds,
            active_drug_norms=active_norms,
            conditions=conds,
            condition_norms=[str(c["norm_name"]) for c in conds],
            prior_adverse_effects=ades,
            prior_adverse_effect_names=[str(e["name"]) for e in ades],
            allergies=allergies,
            allergy_drug_norms=[str(a["norm_name"]) for a in allergies],
            suspected_ade_drug_norms=suspected_drugs,
            latest_audit=dict(audits[0]) if audits else None,
            past_drugs=past_meds,
            washout_drugs=washout_meds,
            washout_drug_norms=washout_norms,
            interactive_drug_norms=interactive_norms,
        )

    def evaluate_conflict_escalations(
        self,
        patient_id: str,
        conflicts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Escalate Moderate/Unspecified DDIs to Contraindicated when matching patient ADE/conditions/eGFR."""
        ctx = self.get_federated_context(patient_id)
        prior_ade_set = set(ctx.prior_adverse_effect_names)
        cond_by_norm = {c["norm_name"]: c["name"] for c in ctx.conditions}

        # Map active conditions and renal function to risky AdverseEffect names
        condition_risk_map: dict[str, list[dict[str, str]]] = {}
        for c_norm, c_name in cond_by_norm.items():
            for eff in CONDITION_RISK_EFFECTS.get(c_norm, set()):
                condition_risk_map.setdefault(eff, []).append(
                    {"type": "ConditionRef", "node": c_name, "norm_name": c_norm}
                )
        if ctx.egfr is not None and float(ctx.egfr) < 60.0:
            for eff in RENAL_IMPAIRMENT_EFFECTS:
                condition_risk_map.setdefault(eff, []).append(
                    {"type": "Patient.egfr", "node": f"eGFR={ctx.egfr} (<60)", "norm_name": "renal_impairment"}
                )

        enriched: list[dict[str, Any]] = []
        for c in conflicts:
            row = dict(c)
            base_sev = str(row.get("severity") or "Unspecified")
            effects = [str(e) for e in (row.get("adverse_effects") or []) if e]

            triggers: list[dict[str, str]] = []
            for eff in effects:
                if eff in prior_ade_set:
                    triggers.append({"type": "AdverseEffectRef", "node": eff, "reason": f"Prior ADE: {eff}"})
                for cond_trig in condition_risk_map.get(eff, []):
                    triggers.append(
                        {
                            "type": cond_trig["type"],
                            "node": cond_trig["node"],
                            "reason": f"{cond_trig['node']} + {eff}",
                        }
                    )

            # Deduplicate triggers while preserving order
            seen_trig: set[tuple[str, str]] = set()
            unique_triggers: list[dict[str, str]] = []
            for t in triggers:
                key = (t["type"], t["node"])
                if key not in seen_trig:
                    seen_trig.add(key)
                    unique_triggers.append(t)

            if unique_triggers and base_sev in ("Moderate", "Unspecified", "Minor", "Major"):
                row["escalated"] = base_sev != "Major"
                row["effective_severity"] = "Contraindicated (Patient-Escalated)"
                row["escalation_triggers"] = unique_triggers
            else:
                row["escalated"] = False
                row["effective_severity"] = base_sev
                row["escalation_triggers"] = []

            enriched.append(row)
        return enriched

    def get_patient_context_subgraph(
        self,
        patient_id: str,
        as_of: str | datetime | None = None,
    ) -> dict[str, Any]:
        """Export patient clinical nodes + federated KB conflict/escalation edges for UI visualization."""
        ctx = self.get_federated_context(patient_id, as_of=as_of)
        nodes: list[dict[str, Any]] = [
            {
                "id": f"patient:{ctx.patient_id}",
                "label": ctx.display_name,
                "kind": "Patient",
                "meta": {"age": ctx.age, "egfr": ctx.egfr},
            }
        ]
        edges: list[dict[str, Any]] = []
        drug_node_id: dict[str, str] = {}

        for m in ctx.active_drugs:
            nid = f"drug:{m['norm_name']}"
            drug_node_id[str(m["norm_name"])] = nid
            nodes.append({"id": nid, "label": m["name"], "kind": "DrugRef", "meta": m})
            rsn = str(m.get("reason") or "").strip()
            edge_lbl = f"{m.get('dose') or 'active'} | {rsn}" if rsn else (m.get("dose") or "active")
            edges.append(
                {
                    "source": f"patient:{ctx.patient_id}",
                    "target": nid,
                    "type": "ACTIVE_MED",
                    "label": edge_lbl,
                    "meta": m,
                }
            )

        past_grouped: dict[str, list[dict[str, Any]]] = {}
        for pm in ctx.past_drugs:
            past_grouped.setdefault(str(pm["norm_name"]), []).append(pm)

        for p_norm, eps in past_grouped.items():
            latest_ep = eps[0]
            in_washout = any(ep.get("in_washout") for ep in eps)
            if p_norm in drug_node_id:
                target_nid = drug_node_id[p_norm]
            else:
                target_nid = f"pastdrug:{p_norm}"
                drug_node_id[p_norm] = target_nid
                nodes.append(
                    {
                        "id": target_nid,
                        "label": latest_ep["name"],
                        "kind": ("WashoutDrugRef" if in_washout else "PastDrugRef"),
                        "meta": {
                            **latest_ep,
                            "episode_count": len(eps),
                            "episodes": eps,
                        },
                    }
                )
            if in_washout:
                rem = max(float(ep.get("washout_remaining_days") or 0) for ep in eps if ep.get("in_washout"))
                edge_lbl = f"washout ({rem:.0f}d left)"
            else:
                edge_lbl = str(latest_ep.get("outcome") or "completed")
                if len(eps) > 1:
                    edge_lbl = f"{edge_lbl} ({len(eps)} episodes)"
            edges.append(
                {
                    "source": f"patient:{ctx.patient_id}",
                    "target": target_nid,
                    "type": "PAST_MED",
                    "label": edge_lbl,
                    "meta": {**latest_ep, "episode_count": len(eps), "episodes": eps},
                }
            )

        for c in ctx.conditions:
            nid = f"cond:{c['norm_name']}"
            nodes.append({"id": nid, "label": c["name"], "kind": "ConditionRef", "meta": c})
            edges.append(
                {
                    "source": f"patient:{ctx.patient_id}",
                    "target": nid,
                    "type": "HAS_CONDITION",
                    "label": c.get("status") or "active",
                }
            )

        for e in ctx.prior_adverse_effects:
            nid = f"ade:{e['name']}"
            nodes.append({"id": nid, "label": e["name"], "kind": "AdverseEffectRef", "meta": e})
            edges.append(
                {
                    "source": f"patient:{ctx.patient_id}",
                    "target": nid,
                    "type": "PRIOR_ADE",
                    "label": e.get("severity") or "prior",
                }
            )

        for a in ctx.allergies:
            nid = f"allergy:{a['norm_name']}"
            nodes.append({"id": nid, "label": a["name"], "kind": "AllergyRef", "meta": a})
            edges.append(
                {
                    "source": f"patient:{ctx.patient_id}",
                    "target": nid,
                    "type": "ALLERGIC_TO",
                    "label": a.get("reaction") or "allergy",
                }
            )

        conflicts: list[dict[str, Any]] = []
        washout_set = set(ctx.washout_drug_norms)
        if len(ctx.interactive_drug_norms) >= 2:
            with self._open_kb_readonly() as kb:
                raw_rows = kb.execute(
                    """
                    MATCH (a:Drug)-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
                    WHERE a.norm_name IN $drugs AND b.norm_name IN $drugs AND a.norm_name < b.norm_name
                    MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
                    OPTIONAL MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
                    RETURN a.norm_name AS norm_a, a.name AS drug_a,
                           b.norm_name AS norm_b, b.name AS drug_b,
                           ie.severity AS severity,
                           collect(DISTINCT m.type) AS mechanisms,
                           collect(DISTINCT e.name) AS adverse_effects,
                           ie.description AS description
                    ORDER BY drug_a, drug_b
                    """,
                    {"drugs": ctx.interactive_drug_norms},
                ).fetchall()
            conflicts = self.evaluate_conflict_escalations(ctx.patient_id, [dict(r) for r in raw_rows])
            for c in conflicts:
                triggered = [n for n in (str(c["norm_a"]), str(c["norm_b"])) if n in washout_set]
                c["washout_triggered"] = bool(triggered)
                c["washout_drugs"] = triggered
                edge_type = (
                    "ESCALATED_RISK"
                    if c["effective_severity"] == "Contraindicated (Patient-Escalated)"
                    else "DDI_CONFLICT"
                )
                src_id = drug_node_id.get(str(c["norm_a"]), f"drug:{c['norm_a']}")
                tgt_id = drug_node_id.get(str(c["norm_b"]), f"drug:{c['norm_b']}")
                edges.append(
                    {
                        "source": src_id,
                        "target": tgt_id,
                        "type": edge_type,
                        "label": (
                            f"{c['effective_severity']} (washout)"
                            if triggered
                            else c["effective_severity"]
                        ),
                        "meta": c,
                    }
                )

        return {
            "patient": ctx.to_dict(),
            "nodes": nodes,
            "edges": edges,
            "conflicts": conflicts,
            "latest_audit": ctx.latest_audit,
        }

    def get_drug_knowledge_subgraph(
        self,
        drug_name: str,
        country: str = "ID",
        patient_id: str | None = None,
    ) -> dict[str, Any]:
        """Return pharmacology details, commercial products, and connected KG nodes/edges for any Drug."""
        from formulary_manager import lookup_country_products, normalize_country

        grounded = self.ground_clinical_entities(drugs=[drug_name])
        resolved = grounded["grounded"]["drugs"]
        if not resolved:
            raise ValueError(f"Drug {drug_name!r} not found in RelateDB knowledge graph.")
        d_info = resolved[0]
        d_norm = str(d_info["norm_name"])
        d_display = str(d_info["name"])

        with self._open_kb_readonly() as kb:
            cats = [
                str(r["name"])
                for r in kb.execute(
                    "MATCH (:Drug {norm_name: $d})-[:BELONGS_TO]->(c:TherapeuticCategory) RETURN DISTINCT c.name AS name ORDER BY name LIMIT 8",
                    {"d": d_norm},
                ).fetchall()
            ]
            diseases = [
                str(r["name"])
                for r in kb.execute(
                    "MATCH (:Drug {norm_name: $d})-[:INDICATED_FOR]->(dis:Disease) RETURN DISTINCT dis.name AS name ORDER BY name LIMIT 10",
                    {"d": d_norm},
                ).fetchall()
            ]
            enzymes = [
                str(r["eid"])
                for r in kb.execute(
                    "MATCH (:Drug {norm_name: $d})-[:METABOLIZED_BY]->(e:Enzyme) RETURN DISTINCT e.bioentity_id AS eid ORDER BY eid LIMIT 10",
                    {"d": d_norm},
                ).fetchall()
            ]
            targets = [
                str(r["tid"])
                for r in kb.execute(
                    "MATCH (:Drug {norm_name: $d})-[:TARGETS]->(t:Target) RETURN DISTINCT t.bioentity_id AS tid ORDER BY tid LIMIT 10",
                    {"d": d_norm},
                ).fetchall()
            ]
            foods = [
                {"name": str(r["name"]), "description": str(r["desc"] or "")}
                for r in kb.execute(
                    "MATCH (:Drug {norm_name: $d})-[rel:INTERACTS_WITH_FOOD]->(f:FoodOrSupplement) RETURN f.name AS name, rel.description AS desc ORDER BY name LIMIT 8",
                    {"d": d_norm},
                ).fetchall()
            ]

            regimen_ddis: list[dict[str, Any]] = []
            if patient_id:
                ctx = self.get_federated_context(patient_id)
                washout_set = set(ctx.washout_drug_norms)
                other_norms = [n for n in ctx.interactive_drug_norms if n != d_norm]
                if other_norms:
                    raw_ddis = kb.execute(
                        """
                        MATCH (a:Drug {norm_name: $d})-[:PARTICIPATES_IN]->(ie:InteractionEvent)<-[:PARTICIPATES_IN]-(b:Drug)
                        WHERE b.norm_name IN $others
                        MATCH (ie)-[:HAS_MECHANISM]->(m:Mechanism)
                        OPTIONAL MATCH (ie)-[:CAUSES_EFFECT]->(e:AdverseEffect)
                        RETURN a.norm_name AS norm_a, a.name AS drug_a,
                               b.norm_name AS norm_b, b.name AS drug_b,
                               ie.severity AS severity,
                               collect(DISTINCT m.type) AS mechanisms,
                               collect(DISTINCT e.name) AS adverse_effects,
                               ie.description AS description
                        ORDER BY drug_b
                        """,
                        {"d": d_norm, "others": other_norms},
                    ).fetchall()
                    regimen_ddis = self.evaluate_conflict_escalations(patient_id, [dict(r) for r in raw_ddis])
                    for ddi in regimen_ddis:
                        ddi["washout_triggered"] = str(ddi.get("norm_b") or "") in washout_set

        ccode = normalize_country(country)
        formulary = lookup_country_products(
            [d_display],
            country=("ID" if ccode == "GLOBAL" else ccode),
            in_stock_only=False,
            limit=6,
            kb_path=self.kb_path,
        )
        local_products = formulary.get("products_by_drug", {}).get(d_display, [])

        center_id = f"kdrug:{d_norm}"
        nodes: list[dict[str, Any]] = [
            {
                "id": center_id,
                "label": d_display,
                "kind": "DrugCenter",
                "meta": {
                    **d_info,
                    "categories": cats,
                    "indications": diseases,
                    "enzymes": enzymes,
                    "targets": targets,
                },
            }
        ]
        edges: list[dict[str, Any]] = []

        for c_name in cats[:6]:
            nid = f"cat:{c_name}"
            nodes.append({"id": nid, "label": c_name, "kind": "TherapeuticCategory", "meta": {"name": c_name}})
            edges.append({"source": center_id, "target": nid, "type": "BELONGS_TO", "label": "Therapeutic Class"})

        for dis in diseases[:6]:
            nid = f"dis:{dis}"
            nodes.append({"id": nid, "label": dis, "kind": "Disease", "meta": {"name": dis}})
            edges.append({"source": center_id, "target": nid, "type": "INDICATED_FOR", "label": "Treats Condition"})

        for enz in enzymes[:6]:
            nid = f"enz:{enz}"
            nodes.append({"id": nid, "label": enz, "kind": "Enzyme", "meta": {"bioentity_id": enz}})
            edges.append({"source": center_id, "target": nid, "type": "METABOLIZED_BY", "label": "Metabolic Enzyme"})

        for tgt in targets[:5]:
            nid = f"tgt:{tgt}"
            nodes.append({"id": nid, "label": tgt, "kind": "Target", "meta": {"bioentity_id": tgt}})
            edges.append({"source": center_id, "target": nid, "type": "TARGETS", "label": "Protein Target"})

        for fd in foods[:4]:
            nid = f"food:{fd['name']}"
            nodes.append({"id": nid, "label": fd["name"], "kind": "FoodOrSupplement", "meta": fd})
            edges.append({"source": center_id, "target": nid, "type": "INTERACTS_WITH_FOOD", "label": fd["description"]})

        for ddi in regimen_ddis:
            nid = f"ptddi:{ddi['norm_b']}"
            sev = ddi["effective_severity"]
            etype = "ESCALATED_RISK" if "Contraindicated" in sev else "DDI_CONFLICT"
            nodes.append({"id": nid, "label": ddi["drug_b"], "kind": "PatientDrug", "meta": ddi})
            edges.append({"source": center_id, "target": nid, "type": etype, "label": sev, "meta": ddi})

        return {
            "drug": d_info,
            "categories": cats,
            "indications": diseases,
            "enzymes": enzymes,
            "targets": targets,
            "foods": foods,
            "patient_regimen_ddis": regimen_ddis,
            "formulary_country": formulary.get("country"),
            "formulary_source": formulary.get("formulary_source"),
            "local_products": local_products,
            "nodes": nodes,
            "edges": edges,
        }

