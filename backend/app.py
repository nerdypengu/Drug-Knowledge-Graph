"""FastAPI backend for the RelateDB Dual-Store Polypharmacy Context Graph."""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
FRONTEND_DIR = ROOT_DIR / "frontend"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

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
    MechanisticPairRequest,
    PatientCreateRequest,
    PatientStateRequest,
    RepurposeRequest,
    SubstituteRequest,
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

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _bridge(request: Request) -> MCPStdioBridge:
    return request.app.state.bridge


def _db_path(request: Request) -> Path:
    return request.app.state.db_path


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="frontend/index.html not found")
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
    }
    t_up = bridge.call_tool("upsert_patient_clinical_state", args)
    if t_up["is_error"]:
        raise HTTPException(status_code=400, detail=t_up["result"])
    t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": patient_id})
    return {"upsert": t_up["result"], "graph": t_sub["result"], "trace": [t_up, t_sub]}


@app.post("/api/patients/{patient_id}/optimize")
def optimize_patient(patient_id: str, request: Request) -> dict[str, Any]:
    bridge = _bridge(request)
    t_opt = bridge.call_tool("optimize_full_regimen", {"patient_id": patient_id})
    if t_opt["is_error"]:
        raise HTTPException(status_code=400, detail=t_opt["result"])
    t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": patient_id})
    return {"optimization": t_opt["result"], "graph": t_sub["result"], "trace": [t_opt, t_sub]}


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
            user_message=message,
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
            message=message,
            history=list(body.history),
            bridge=bridge,
            api_key=api_key,
            model=model,
            patient_id=patient_id,
        )

    if patient_id:
        try:
            t_sub = bridge.call_tool("get_patient_context_subgraph", {"patient_id": patient_id})
            chat_res["patient_graph"] = t_sub["result"]
        except Exception:
            chat_res["patient_graph"] = None
    return chat_res

