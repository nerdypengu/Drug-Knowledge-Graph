"""FastAPI backend for the RelateDB Dual-Store Polypharmacy Context Graph."""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import relate

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
FRONTEND_DIR = ROOT_DIR / "frontend"
DOCTORS_JSON_PATH = ROOT_DIR / "backend" / "doctors.json"

for _p in (str(ROOT_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend.mcp_bridge import (  # noqa: E402
    DEFAULT_DB_PATH,
    DEFAULT_GEMINI_MODEL,
    MCP_SERVER_PATH,
    PRESETS,
    MCPStdioBridge,
    run_gemini_chat,
)
from backend.schemas import (  # noqa: E402
    AuditRequest,
    ChatRequest,
    CypherRequest,
    DietaryRequest,
    K24LookupRequest,
    LoginRequest,
    MechanisticPairRequest,
    OptimizeRequest,
    PatientCreateRequest,
    PatientStateRequest,
    PresentationLiveRequest,
    RepurposeRequest,
    SubstituteRequest,
)
from eval_graphrag_report import (  # noqa: E402
    SHARED_SYSTEM_PROMPT,
    _call_gateway as _eval_call_gateway,
    _call_gemini as _eval_call_gemini,
    compute_em_f1_hit1,
    extract_primary_answer,
    retrieve_live_question_context,
)
from clinical_orchestrator import (  # noqa: E402
    check_gateway_health,
    load_dotenv,
    load_gateway_config,
    mcp_tools_to_openai,
    run_gateway_agent_turn,
)
from patient_graph_manager import PatientGraphManager  # noqa: E402


def _resolve_db_path() -> Path:
    env_p = os.environ.get("RELATE_DB_PATH", "").strip()
    if not env_p:
        return DEFAULT_DB_PATH
    p = Path(env_p)
    return p if p.is_absolute() else (ROOT_DIR / p)


@asynccontextmanager
async def lifespan(app: FastAPI):
    load_dotenv(ROOT_DIR / ".env")
    db_path = _resolve_db_path()
    bridge = MCPStdioBridge(MCP_SERVER_PATH, db_path)
    bridge.start()
    app.state.db_path = db_path
    app.state.bridge = bridge
    with relate.connect(str(db_path), read_only=True) as kb_conn:
        app.state.known_drug_names = [
            str(r["name"])
            for r in kb_conn.execute("MATCH (d:Drug) RETURN d.name AS name ORDER BY length(d.name) DESC").fetchall()
        ]
    try:
        yield
    finally:
        bridge.stop()


app = FastAPI(
    title="RelateDB Clinical Polypharmacy Auditor API",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

if (FRONTEND_DIR / "dist" / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR / "dist" / "assets")), name="assets")
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _bridge(request: Request) -> MCPStdioBridge:
    return request.app.state.bridge


def _db_path(request: Request) -> Path:
    return request.app.state.db_path


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    dist_index = FRONTEND_DIR / "dist" / "index.html"
    index_file = dist_index if dist_index.exists() else (FRONTEND_DIR / "index.html")
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="frontend/dist/index.html not found; run npm run build in frontend/")
    return FileResponse(str(index_file))


@app.get("/api/meta")
def get_meta(request: Request) -> dict[str, Any]:
    db_path = _db_path(request)
    bridge = _bridge(request)
    size_mb = round(db_path.stat().st_size / (1024 * 1024), 2) if db_path.exists() else 0.0
    gw_cfg = load_gateway_config()
    return {
        "db_name": db_path.name,
        "db_size_mb": size_mb,
        "tools": bridge.tools,
        "presets": PRESETS,
        "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "gemini_model": os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL,
        "gateway_configured": gw_cfg is not None,
        "gateway_model": gw_cfg.model if gw_cfg else None,
        "gateway_base_url": gw_cfg.base_url if gw_cfg else None,
    }


@app.get("/api/gateway/health")
def gateway_health() -> dict[str, Any]:
    gw_cfg = load_gateway_config()
    if gw_cfg is None:
        raise HTTPException(status_code=400, detail="GATEWAY_BASE_URL not configured in .env")
    return check_gateway_health(gw_cfg)


def _load_doctors() -> list[dict[str, Any]]:
    if not DOCTORS_JSON_PATH.is_file():
        return []
    data = json.loads(DOCTORS_JSON_PATH.read_text(encoding="utf-8"))
    return list(data.get("doctors") or [])


@app.get("/api/auth/demo-accounts")
def get_demo_accounts() -> dict[str, Any]:
    """Return example clinician login accounts from backend/doctors.json for quick testing."""
    return {"doctors": _load_doctors()}


@app.post("/api/auth/login")
def login_doctor(body: LoginRequest) -> dict[str, Any]:
    uname = body.username.strip().lower()
    pw = body.password
    for doc in _load_doctors():
        if str(doc.get("username") or "").strip().lower() == uname and str(doc.get("password") or "") == pw:
            chosen_country = (body.country or "").strip().upper() or str(doc.get("country") or "ID")
            return {
                "doctor": {
                    "username": doc["username"],
                    "doctor_id": doc["doctor_id"],
                    "doctor_name": doc["doctor_name"],
                    "specialty": doc.get("specialty") or "Clinician",
                    "country": chosen_country,
                }
            }
    raise HTTPException(status_code=401, detail="Invalid username or password. Use one of the example clinician accounts from backend/doctors.json.")


@app.get("/api/dashboard")
def get_dashboard(
    request: Request,
    doctor_id: str | None = None,
) -> dict[str, Any]:
    mgr = PatientGraphManager(kb_path=_db_path(request))
    raw_list = mgr.list_patients()
    doc_norm = (doctor_id or "").strip().lower()
    patients_out: list[dict[str, Any]] = []
    high_risk_cnt = 0
    total_conflicts = 0
    governed_cnt = 0

    for item in raw_list:
        pid = str(item["patient_id"])
        try:
            sub = mgr.get_patient_context_subgraph(pid)
            conflicts = sub.get("conflicts") or []
            p_info = sub.get("patient") or {}
        except Exception:
            conflicts = []
            p_info = item

        conflict_cnt = len(conflicts)
        esc_cnt = sum(1 for c in conflicts if c.get("effective_severity") == "Contraindicated (Patient-Escalated)")
        item_doc = str(item.get("doctor_id") or "").strip().lower()
        is_governed = bool(doc_norm and item_doc == doc_norm)
        if is_governed or not doc_norm:
            governed_cnt += 1
        if esc_cnt > 0 or conflict_cnt >= 3:
            high_risk_cnt += 1
        total_conflicts += conflict_cnt

        patients_out.append(
            {
                **item,
                "active_drugs_detail": p_info.get("active_drugs") or [],
                "past_drug_count": len(p_info.get("past_drugs") or []),
                "washout_count": len(p_info.get("washout_drugs") or []),
                "conflict_count": conflict_cnt,
                "escalated_count": esc_cnt,
                "is_governed": is_governed,
                "is_unassigned": not bool(item_doc),
            }
        )

    patients_out.sort(key=lambda x: (-x["escalated_count"], -x["conflict_count"], x["patient_id"]))
    return {
        "doctor_id": doctor_id,
        "summary": {
            "total_patients": len(patients_out),
            "governed_patients": governed_cnt,
            "high_risk_patients": high_risk_cnt,
            "total_active_conflicts": total_conflicts,
        },
        "patients": patients_out,
    }


@app.get("/api/drugs/{drug_name}/graph")
def get_drug_graph(
    drug_name: str,
    request: Request,
    country: str = "ID",
    patient_id: str | None = None,
) -> dict[str, Any]:
    mgr = PatientGraphManager(kb_path=_db_path(request))
    try:
        return mgr.get_drug_knowledge_subgraph(
            drug_name=drug_name,
            country=country,
            patient_id=(patient_id or "").strip() or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/patients")
def list_patients(request: Request) -> dict[str, Any]:
    mgr = PatientGraphManager(kb_path=_db_path(request))
    return {"patients": mgr.list_patients()}


@app.post("/api/patients")
def create_patient(body: PatientCreateRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    pid = body.patient_id.strip()
    trace: list[dict[str, Any]] = []

    t_prof = bridge.call_tool(
        "create_or_load_patient_profile",
        {
            "patient_id": pid,
            "display_name": body.display_name or pid,
            "age": body.age,
            "egfr": body.egfr,
            "doctor_id": body.doctor_id,
            "doctor_name": body.doctor_name,
        },
    )
    trace.append(t_prof)
    if t_prof["is_error"]:
        raise HTTPException(status_code=400, detail=t_prof["result"])

    if any((body.add_drugs, body.conditions, body.prior_adverse_effects, body.allergies)):
        t_up = bridge.call_tool(
            "upsert_patient_clinical_state",
            {
                "patient_id": pid,
                "add_drugs": body.add_drugs,
                "conditions": body.conditions,
                "prior_adverse_effects": body.prior_adverse_effects,
                "allergies": body.allergies,
                "turn": 1,
            },
        )
        trace.append(t_up)

    t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": pid})
    trace.append(t_sub)
    return {"graph": t_sub["result"], "trace": trace}


@app.get("/api/patients/{patient_id}/graph")
def get_patient_graph(patient_id: str, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": patient_id})
    if t_sub["is_error"]:
        raise HTTPException(status_code=400, detail=t_sub["result"])
    return {"graph": t_sub["result"], "trace": t_sub}


@app.post("/api/patients/{patient_id}/state")
def update_patient_state(patient_id: str, body: PatientStateRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    args = {
        "patient_id": patient_id,
        "add_drugs": body.add_drugs,
        "remove_drugs": body.remove_drugs,
        "conditions": body.conditions,
        "remove_conditions": body.remove_conditions,
        "prior_adverse_effects": body.prior_adverse_effects,
        "allergies": body.allergies,
        "egfr": body.egfr,
        "age": body.age,
        "turn": body.turn,
        "drug_reason": body.drug_reason,
        "doctor_id": body.doctor_id,
        "doctor_name": body.doctor_name,
        "stop_reason": body.stop_reason,
        "stop_outcome": body.stop_outcome,
        "stopped_at": body.stopped_at,
    }
    t_up = bridge.call_tool("upsert_patient_clinical_state", args)
    if t_up["is_error"]:
        raise HTTPException(status_code=400, detail=t_up["result"])
    t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": patient_id})
    return {"upsert": t_up["result"], "graph": t_sub["result"], "trace": [t_up, t_sub]}


@app.post("/api/patients/{patient_id}/optimize")
def optimize_patient(
    patient_id: str,
    request: Request,
    body: OptimizeRequest | None = None,
) -> dict[str, Any]:
    bridge = _bridge(request)
    prefer_k24 = bool(body.prefer_k24_available) if body else False
    country = body.country if body else None
    t_opt = bridge.call_tool(
        "optimize_full_regimen",
        {"patient_id": patient_id, "prefer_k24_available": prefer_k24, "country": country},
    )
    if t_opt["is_error"]:
        raise HTTPException(status_code=400, detail=t_opt["result"])
    t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": patient_id})
    return {"optimization": t_opt["result"], "graph": t_sub["result"], "trace": [t_opt, t_sub]}


@app.post("/api/formulary")
def lookup_formulary(body: K24LookupRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_res = bridge.call_tool(
        "lookup_country_products",
        {
            "drug_names": body.drug_names,
            "country": body.country,
            "in_stock_only": body.in_stock_only,
            "limit": body.limit,
        },
    )
    return {"formulary": t_res["result"], "trace": t_res}


@app.post("/api/k24")
def lookup_k24(body: K24LookupRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_k24 = bridge.call_tool(
        "lookup_indonesian_k24_products",
        {
            "drug_names": body.drug_names,
            "in_stock_only": body.in_stock_only,
            "limit": body.limit,
        },
    )
    return {"k24": t_k24["result"], "trace": t_k24}


@app.post("/api/mechanistic")
def score_mechanistic(body: MechanisticPairRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_mech = bridge.call_tool(
        "score_unrecorded_pair_mechanistically",
        {"drug_a": body.drug_a, "drug_b": body.drug_b, "threshold": body.threshold},
    )
    return {"mechanistic": t_mech["result"], "trace": t_mech}


@app.post("/api/audit")
def audit_regimen(body: AuditRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    drugs = body.drugs
    foods = body.foods
    disease = body.disease.strip()

    trace: list[dict[str, Any]] = []
    t_cq1 = bridge.call_tool("check_direct_conflicts", {"drugs": drugs, "limit": 50})
    t_cq2 = bridge.call_tool("find_toxicity_convergence", {"drugs": drugs, "min_pairs": 2, "limit": 25})
    t_cq3 = bridge.call_tool("detect_regimen_bottleneck", {"drugs": drugs, "limit": 10})
    t_cq5 = bridge.call_tool(
        "audit_dietary_conflicts",
        {"drugs": drugs, "foods_or_supplements": foods or None, "limit": 50},
    )
    t_cq9 = bridge.call_tool("explain_enzyme_collisions", {"drugs": drugs, "limit": 25})
    trace.extend([t_cq1, t_cq2, t_cq3, t_cq5, t_cq9])

    cq4_result = None
    top_b = (t_cq3["result"] or {}).get("top_bottleneck")
    if top_b:
        target = top_b["drug"]
        rem = [d for d in drugs if d.lower() != str(top_b["norm_name"]).lower() and d.lower() != str(target).lower()]
        t_cq4 = bridge.call_tool(
            "find_conflict_free_alternatives",
            {"target_drug": target, "remaining_drugs": rem, "limit": 10},
        )
        cq4_result = t_cq4["result"]
        trace.append(t_cq4)

    cq7_result = None
    cq8_result = None
    if disease:
        t_cq7 = bridge.call_tool("find_shared_target_repurposing", {"disease_query": disease, "limit": 5})
        t_cq8 = bridge.call_tool(
            "find_shared_target_repurposing",
            {"disease_query": disease, "safe_for_regimen": drugs, "limit": 5},
        )
        cq7_result = t_cq7["result"]
        cq8_result = t_cq8["result"]
        trace.extend([t_cq7, t_cq8])

    return {
        "cq1": t_cq1["result"],
        "cq2": t_cq2["result"],
        "cq3": t_cq3["result"],
        "cq4": cq4_result,
        "cq5": t_cq5["result"],
        "cq7": cq7_result,
        "cq8": cq8_result,
        "cq9": t_cq9["result"],
        "trace": trace,
    }


@app.post("/api/substitute")
def find_substitutes(body: SubstituteRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_cq4 = bridge.call_tool(
        "find_conflict_free_alternatives",
        {"target_drug": body.target_drug, "remaining_drugs": body.remaining_drugs, "limit": 10},
    )
    return {"cq4": t_cq4["result"], "trace": t_cq4}


@app.post("/api/dietary")
def audit_dietary(body: DietaryRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_cq5 = bridge.call_tool(
        "audit_dietary_conflicts",
        {"drugs": body.drugs, "foods_or_supplements": body.foods or None, "limit": 50},
    )
    return {"cq5": t_cq5["result"], "trace": t_cq5}


@app.post("/api/repurpose")
def repurpose_drugs(body: RepurposeRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    disease = body.disease.strip()
    regimen = body.regimen
    target_drug = body.target_drug.strip()

    trace: list[dict[str, Any]] = []
    cq7_res, cq8_res, cq6_res, cq9_res = None, None, None, None
    if disease:
        t_cq7 = bridge.call_tool("find_shared_target_repurposing", {"disease_query": disease, "limit": 5})
        cq7_res = t_cq7["result"]
        trace.append(t_cq7)
        if regimen:
            t_cq8 = bridge.call_tool(
                "find_shared_target_repurposing",
                {"disease_query": disease, "safe_for_regimen": regimen, "limit": 5},
            )
            cq8_res = t_cq8["result"]
            trace.append(t_cq8)
    if target_drug:
        t_cq6 = bridge.call_tool("find_shared_target_repurposing", {"target_drug": target_drug, "limit": 5})
        cq6_res = t_cq6["result"]
        trace.append(t_cq6)
    if len(regimen) >= 2:
        t_cq9 = bridge.call_tool("explain_enzyme_collisions", {"drugs": regimen, "limit": 10})
        cq9_res = t_cq9["result"]
        trace.append(t_cq9)
    return {"cq6": cq6_res, "cq7": cq7_res, "cq8": cq8_res, "cq9": cq9_res, "trace": trace}


@app.post("/api/cypher")
def execute_cypher(body: CypherRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_cyp = bridge.call_tool("run_readonly_cypher", {"cypher": body.cypher, "limit": 25})
    return {"result": t_cyp["result"], "trace": t_cyp}


@app.post("/api/chat")
def chat_endpoint(body: ChatRequest, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    patient_id = (body.patient_id or "").strip() or None
    country = (body.country or "").strip().upper() or None
    effective_message = (
        f"[Active Patient Country Formulary: {country}] {message}" if country in ("ID", "US") else message
    )
    gw_cfg = load_gateway_config()
    req_model = (body.model or "").strip()
    use_gateway = req_model.startswith("gateway:") or (
        not req_model and gw_cfg is not None and not os.environ.get("GEMINI_API_KEY", "").strip()
    )

    if use_gateway:
        if gw_cfg is None:
            raise HTTPException(status_code=400, detail="GATEWAY_BASE_URL is not configured in .env.")
        if req_model.startswith("gateway:"):
            gw_cfg.model = req_model.split(":", 1)[1].strip() or gw_cfg.model
        openai_tools = mcp_tools_to_openai(bridge.tools)
        chat_res = run_gateway_agent_turn(
            user_message=effective_message,
            history=list(body.history),
            cfg=gw_cfg,
            openai_tools=openai_tools,
            call_tool_fn=lambda n, a: bridge.call_tool(n, a),
            patient_id=patient_id,
            orchestrate=body.orchestrate,
        )
    else:
        api_key = (body.api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
        if not api_key:
            raise HTTPException(
                status_code=400,
                detail="GEMINI_API_KEY is not set. Add it to .env or select the Local Gateway model.",
            )
        model = req_model or (os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
        chat_res = run_gemini_chat(
            message=effective_message,
            history=list(body.history),
            bridge=bridge,
            api_key=api_key,
            model=model,
            patient_id=patient_id,
        )

    reply_txt = str(chat_res.get("reply") or "")
    known_names = getattr(request.app.state, "known_drug_names", [])
    ref_drugs: list[str] = []
    if reply_txt and known_names:
        low_reply = reply_txt.lower()
        for dn in known_names:
            if len(dn) >= 4 and re.search(rf"\b{re.escape(dn.lower())}\b", low_reply):
                ref_drugs.append(dn)
                if len(ref_drugs) >= 8:
                    break
    chat_res["referenced_drugs"] = ref_drugs

    if patient_id:
        try:
            t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": patient_id})
            chat_res["patient_graph"] = t_sub["result"]
        except Exception:
            chat_res["patient_graph"] = None
    return chat_res


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _naturalize_demo_question(text: str) -> str:
    """Strip explicit internal DB/graph mentions so live demo prompts read naturally."""
    s = re.sub(r"^Dalam basis pengetahuan RelateDB,\s*", "", text, flags=re.IGNORECASE)
    s = re.sub(r"\s+(?:menurut|dalam)\s+(?:graf\s+)?RelateDB(?=[?.!]|$)", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+di graf\s+pt_indonesia_01\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s[0].upper() + s[1:] if s else s


@app.get("/api/presentation/summary")
def presentation_summary(request: Request) -> dict[str, Any]:
    """Return benchmark questions, evaluation tables, judge verdicts, and live store counts."""
    db_path = _db_path(request)
    us_db_path = ROOT_DIR / "data" / "formularies" / "us_fda.rl"
    bench_path = ROOT_DIR / "data" / "benchmark" / "graphrag_10q.json"
    results_dir = ROOT_DIR / "results"

    questions: list[dict[str, Any]] = []
    if bench_path.is_file():
        questions = [
            {**q, "question": _naturalize_demo_question(str(q.get("question") or ""))}
            for q in (json.loads(bench_path.read_text(encoding="utf-8")).get("questions") or [])
        ]

    with relate.connect(str(db_path), read_only=True) as conn:
        l1_nodes = int(conn.execute("MATCH (n) RETURN count(n) AS c").fetchone()["c"])
        l1_edges = int(conn.execute("MATCH ()-[r]->() RETURN count(r) AS c").fetchone()["c"])
        l1_drugs = int(conn.execute("MATCH (d:Drug) RETURN count(d) AS c").fetchone()["c"])
        l1_events = int(conn.execute("MATCH (ie:InteractionEvent) RETURN count(ie) AS c").fetchone()["c"])
        l1_targets = int(conn.execute("MATCH (t:Target) RETURN count(t) AS c").fetchone()["c"])
        l1_enzymes = int(conn.execute("MATCH (e:Enzyme) RETURN count(e) AS c").fetchone()["c"])
        l1_k24_skus = int(conn.execute("MATCH (lp:LocalProduct) RETURN count(lp) AS c").fetchone()["c"])
        l1_k24_links = int(
            conn.execute("MATCH (:LocalProduct)-[r:CONTAINS_ACTIVE_INGREDIENT]->(:Drug) RETURN count(r) AS c").fetchone()["c"]
        )
        l1_k24_drugs = int(
            conn.execute("MATCH (:LocalProduct)-[:CONTAINS_ACTIVE_INGREDIENT]->(d:Drug) RETURN count(DISTINCT d) AS c").fetchone()["c"]
        )

    us_drugs, us_products = 0, 0
    if us_db_path.is_file():
        with relate.connect(str(us_db_path), read_only=True) as uconn:
            us_drugs = int(uconn.execute("MATCH (fd:FormularyDrug) RETURN count(fd) AS c").fetchone()["c"])
            us_products = int(uconn.execute("MATCH (cp:CountryProduct) RETURN count(cp) AS c").fetchone()["c"])

    patients_dir = PatientGraphManager().patients_dir
    patient_files = sorted(patients_dir.glob("*.rl")) if patients_dir.is_dir() else []

    repo_tree = [
        {"path": "backend/", "role": "FastAPI REST API, MCP stdio bridge & Pydantic schemas"},
        {"path": "frontend/", "role": "React + Vite clinical portal, InteractiveGraphCanvas & Presentation Studio"},
        {"path": "scripts/", "role": "ETL, deterministic KG builder, RegimenOptimizer, PatientGraphManager & S2 eval"},
        {"path": "data/", "role": "Compiled RelateDB stores (polypharmacy.rl, patients/*.rl, us_fda.rl) & ML scorer"},
        {"path": "results/", "role": "Exported S2 benchmark CSVs, Token Table 2, Judge verdicts & K24 linking audit"},
    ]

    return {
        "layer_stats": {
            "l1_size_mb": round(db_path.stat().st_size / (1024 * 1024), 2) if db_path.exists() else 0.0,
            "l1_nodes": l1_nodes,
            "l1_edges": l1_edges,
            "l1_drugs": l1_drugs,
            "l1_events": l1_events,
            "l1_targets": l1_targets,
            "l1_enzymes": l1_enzymes,
            "l1_k24_skus": l1_k24_skus,
            "l1_k24_links": l1_k24_links,
            "l1_k24_drugs": l1_k24_drugs,
            "l2_patient_count": len(patient_files),
            "l3_us_size_mb": round(us_db_path.stat().st_size / (1024 * 1024), 2) if us_db_path.is_file() else 0.0,
            "l3_us_drugs": us_drugs,
            "l3_us_products": us_products,
        },
        "repo_tree": repo_tree,
        "questions": questions,
        "table1": _read_csv_rows(results_dir / "table1_metrics.csv"),
        "table2": _read_csv_rows(results_dir / "table2_tokens.csv"),
        "per_question": _read_csv_rows(results_dir / "per_question.csv"),
        "portability": _read_csv_rows(results_dir / "portability_eval.csv"),
        "kg_ddi": _read_csv_rows(results_dir / "kg_ddi_eval.csv"),
        "kg_repurposing": _read_csv_rows(results_dir / "kg_repurposing_eval.csv"),
    }


@app.post("/api/presentation/live-compare")
def presentation_live_compare(body: PresentationLiveRequest, request: Request) -> dict[str, Any]:
    """Run live RelateDB retrieval + live LLM inference in both Tanpa_RAG and GraphRAG modes."""
    t_ret0 = time.perf_counter()
    try:
        q = retrieve_live_question_context(body.question_id, db_path=_db_path(request))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Validation question '{body.question_id}' not found.") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Live RelateDB retrieval failed: {exc}") from exc
    retrieval_ms = round((time.perf_counter() - t_ret0) * 1000, 1)
    q = {**q, "question": _naturalize_demo_question(str(q.get("question") or ""))}

    req_model = (body.model or "").strip()
    gw_cfg = load_gateway_config()
    api_key = (body.api_key or os.environ.get("GEMINI_API_KEY") or "").strip()

    use_gateway = req_model.startswith("gateway:") or (not req_model and gw_cfg is not None)
    if use_gateway:
        if gw_cfg is None:
            raise HTTPException(status_code=400, detail="GATEWAY_BASE_URL is not configured in .env.")
        gw_model = req_model.split(":", 1)[1].strip() if req_model.startswith("gateway:") else gw_cfg.model

        def _run_llm(prompt_txt: str) -> tuple[str, int, int, str]:
            return _eval_call_gateway(prompt_txt, SHARED_SYSTEM_PROMPT, model_override=gw_model)
    else:
        if not api_key:
            raise HTTPException(status_code=400, detail="Neither Local Gateway nor GEMINI_API_KEY is configured.")
        gem_model = req_model or (os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

        def _run_llm(prompt_txt: str) -> tuple[str, int, int, str]:
            return _eval_call_gemini(prompt_txt, SHARED_SYSTEM_PROMPT, api_key, gem_model)

    def _run_mode(prompt_txt: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        ans, in_tok, out_tok, used_mdl = _run_llm(prompt_txt)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        em, f1, hit1 = compute_em_f1_hit1(ans, q["gold_answers"])
        return {
            "model_used": used_mdl,
            "answer": ans,
            "primary_answer": extract_primary_answer(ans),
            "em": em,
            "f1": f1,
            "hit_at_1": hit1,
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "total_tokens": in_tok + out_tok,
            "elapsed_ms": elapsed_ms,
        }

    tanpa_prompt = q["question"]
    graph_prompt = f"Konteks Graf (Subgraf Multi-Hop RelateDB):\n{q['context_full']}\n\nPertanyaan: {q['question']}"
    try:
        tanpa_res = _run_mode(tanpa_prompt)
        graph_res = _run_mode(graph_prompt)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Live LLM call failed: {exc}") from exc

    t_tot = max(1, tanpa_res["total_tokens"])
    g_tot = graph_res["total_tokens"]
    diff_pct = round(((g_tot - tanpa_res["total_tokens"]) / t_tot) * 100, 2)

    return {
        "question": q,
        "retrieval_ms": retrieval_ms,
        "tanpa_rag": tanpa_res,
        "graphrag": graph_res,
        "delta": {
            "input_tokens": graph_res["input_tokens"] - tanpa_res["input_tokens"],
            "output_tokens": graph_res["output_tokens"] - tanpa_res["output_tokens"],
            "total_tokens": g_tot - tanpa_res["total_tokens"],
            "total_pct": diff_pct,
        },
    }

