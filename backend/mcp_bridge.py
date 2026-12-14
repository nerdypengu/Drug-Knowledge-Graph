"""MCP stdio client bridge and Gemini / Local Gateway chat dispatchers."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

MCP_SERVER_PATH = SCRIPTS_DIR / "mcp_server.py"
DEFAULT_DB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
FALLBACK_GEMINI_MODELS = ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash")

SYSTEM_PROMPT = (
    "You are an offline-first clinical polypharmacy, patient-memory, and drug repurposing auditor. "
    "You operate over a Dual-Store Relate graph (immutable polypharmacy.rl + per-patient episodic .rl stores) via MCP tools.\n"
    "Tool selection rules:\n"
    "1. ALWAYS prefer specialized MCP tools first (you may call several in one turn): "
    "check_direct_conflicts (CQ1), find_toxicity_convergence (CQ2), detect_regimen_bottleneck (CQ3), "
    "find_conflict_free_alternatives (CQ4), audit_dietary_conflicts (CQ5), "
    "find_shared_target_repurposing (CQ6-CQ8), explain_enzyme_collisions (CQ9), "
    "create_or_load_patient_profile, upsert_patient_clinical_state, get_patient_context_subgraph, "
    "optimize_full_regimen (exact multi-slot Pareto swap solver), and score_unrecorded_pair_mechanistically (open-world risk).\n"
    "2. Only call run_readonly_cypher if none of the specialized tools can answer the question.\n"
    "3. Never invent interactions, severities, substitutes, or targets from memory. "
    "Cite resolved DrugBank names, patient-escalated contraindications, mechanisms, and note any unresolved entities explicitly."
)

_PATIENT_AWARE_TOOLS = {
    "check_direct_conflicts",
    "find_toxicity_convergence",
    "detect_regimen_bottleneck",
    "find_conflict_free_alternatives",
    "audit_dietary_conflicts",
    "find_shared_target_repurposing",
    "explain_enzyme_collisions",
    "upsert_patient_clinical_state",
    "get_patient_context_subgraph",
    "optimize_full_regimen",
}

PRESETS = [
    {
        "id": "hero",
        "label": "Hero Cardiac + Anticoagulant (5 drugs)",
        "drugs": ["Warfarin", "Aspirin", "Amiodarone", "Simvastatin", "Omeprazole"],
        "foods": ["Grapefruit", "Alcohol", "St. John's Wort", "Vitamin K"],
        "disease": "Hypertension",
    },
    {
        "id": "psych",
        "label": "Psychiatric / CNS Polypharmacy (5 drugs)",
        "drugs": ["Fluoxetine", "Amitriptyline", "Haloperidol", "Diazepam", "Tramadol"],
        "foods": ["Alcohol", "St. John's Wort", "Grapefruit"],
        "disease": "Major Depressive Disorder",
    },
    {
        "id": "cardio_metabolic",
        "label": "Cardio-Metabolic + NSAID (5 drugs)",
        "drugs": ["Metformin", "Lisinopril", "Furosemide", "Ibuprofen", "Digoxin"],
        "foods": ["Alcohol", "Potassium", "Natural Licorice"],
        "disease": "Heart Failure",
    },
]


class MCPStdioBridge:
    """Maintains a persistent stdio MCP ClientSession on a background asyncio thread."""

    def __init__(self, server_script: Path, db_path: Path) -> None:
        self.server_script = server_script
        self.db_path = db_path
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None
        self._session: ClientSession | None = None
        self._tools: list[dict[str, Any]] = []
        self._init_error: BaseException | None = None
        self._call_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=25)
        if self._init_error is not None:
            raise RuntimeError(f"Failed to start MCP stdio session: {self._init_error}")
        if self._session is None:
            raise TimeoutError("Timed out waiting for MCP stdio session initialization.")

    def stop(self) -> None:
        if self._stop_event is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._stop_event.set)
            self._thread.join(timeout=5)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except BaseException as exc:  # pragma: no cover
            self._init_error = exc
            self._ready.set()

    async def _serve(self) -> None:
        self._stop_event = asyncio.Event()
        env = dict(os.environ)
        env["RELATE_DB_PATH"] = str(self.db_path)
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(self.server_script)],
            env=env,
        )
        try:
            async with stdio_client(params) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    tools_resp = await session.list_tools()
                    self._tools = [
                        {
                            "name": t.name,
                            "description": t.description or "",
                            "input_schema": t.input_schema or {"type": "object", "properties": {}},
                        }
                        for t in tools_resp.tools
                    ]
                    self._session = session
                    self._ready.set()
                    await self._stop_event.wait()
        except BaseException as exc:
            self._init_error = exc
            self._ready.set()

    @property
    def tools(self) -> list[dict[str, Any]]:
        return self._tools

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._session is None:
            raise RuntimeError("MCP session is not active.")
        with self._call_lock:
            t0 = time.perf_counter()
            fut = asyncio.run_coroutine_threadsafe(
                self._session.call_tool(name, arguments),
                self._loop,
            )
            result = fut.result(timeout=45)
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        texts = [getattr(c, "text", "") for c in getattr(result, "content", [])]
        raw_text = "\n".join(t for t in texts if t)
        is_error = bool(getattr(result, "is_error", False))
        try:
            parsed: Any = json.loads(raw_text) if raw_text else {}
        except json.JSONDecodeError:
            parsed = {"raw_text": raw_text}

        return {
            "tool": name,
            "arguments": arguments,
            "elapsed_ms": elapsed_ms,
            "is_error": is_error,
            "result": parsed,
        }


def mcp_schema_to_gemini(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert an MCP JSON Schema dict into a Gemini FunctionDeclaration parameter schema."""
    if "anyOf" in schema:
        branches = [b for b in schema["anyOf"] if b.get("type") != "null"]
        chosen = dict(branches[0]) if branches else {"type": "string"}
        if "description" in schema and "description" not in chosen:
            chosen["description"] = schema["description"]
        return mcp_schema_to_gemini(chosen)

    raw_type = str(schema.get("type", "string")).upper()
    if raw_type == "OBJECT":
        props = schema.get("properties") or {}
        if not props:
            return {
                "type": "STRING",
                "description": schema.get("description") or "Optional JSON object string for Cypher $params",
            }
        out: dict[str, Any] = {
            "type": "OBJECT",
            "properties": {k: mcp_schema_to_gemini(v) for k, v in props.items()},
        }
        if schema.get("required"):
            out["required"] = list(schema["required"])
        return out

    if raw_type == "ARRAY":
        items = mcp_schema_to_gemini(schema.get("items") or {"type": "string"})
        out = {"type": "ARRAY", "items": items}
        if schema.get("description"):
            out["description"] = schema["description"]
        return out

    out = {"type": raw_type}
    if schema.get("description"):
        out["description"] = schema["description"]
    return out


def build_gemini_declarations(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build Gemini functionDeclarations from MCP list_tools() metadata."""
    declarations = []
    for t in tools:
        params = mcp_schema_to_gemini(t.get("input_schema") or {"type": "object", "properties": {}})
        declarations.append(
            {
                "name": t["name"],
                "description": t.get("description") or t["name"],
                "parameters": params,
            }
        )
    return declarations


def call_gemini_api(payload: dict[str, Any], api_key: str, model: str) -> tuple[dict[str, Any], str]:
    """Invoke Google AI Studio generateContent with retry and model fallback on 503/429 spikes."""
    candidates = [model] + [m for m in FALLBACK_GEMINI_MODELS if m != model]
    last_err: Exception | None = None

    for idx, cand_model in enumerate(candidates):
        attempts = 2 if idx == 0 else 1
        for attempt in range(attempts):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{cand_model}:generateContent"
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=45) as resp:
                    return json.loads(resp.read().decode("utf-8")), cand_model
            except urllib.error.HTTPError as err:
                detail = err.read().decode("utf-8", errors="replace")
                last_err = RuntimeError(f"Google AI Studio API error ({err.code}, model={cand_model}): {detail}")
                if err.code in (429, 500, 503, 504):
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise last_err from err
            except urllib.error.URLError as err:
                last_err = RuntimeError(f"Network error calling Google AI Studio: {err.reason}")
                time.sleep(0.8)

    assert last_err is not None
    raise last_err


def run_gemini_chat(
    message: str,
    history: list[dict[str, Any]],
    bridge: MCPStdioBridge,
    api_key: str,
    model: str,
    patient_id: str | None = None,
    max_rounds: int = 10,
) -> dict[str, Any]:
    """Run a multi-turn Gemini <-> MCP stdio tool-calling loop."""
    declarations = build_gemini_declarations(bridge.tools)
    contents: list[dict[str, Any]] = list(history)
    contents.append({"role": "user", "parts": [{"text": message}]})

    effective_system_prompt = SYSTEM_PROMPT
    if patient_id:
        effective_system_prompt += (
            f"\n\nACTIVE PATIENT SESSION: patient_id='{patient_id}'. "
            f"When the clinician reports new medications, removed medications, conditions, allergies, eGFR, or prior adverse effects, "
            f"persist them via upsert_patient_clinical_state(patient_id='{patient_id}', ...). "
            f"Always pass patient_id='{patient_id}' to CQ tools and optimize_full_regimen."
        )

    trace: list[dict[str, Any]] = []
    final_text = ""
    used_model = model

    for _ in range(max_rounds):
        payload = {
            "systemInstruction": {"parts": [{"text": effective_system_prompt}]},
            "contents": contents,
            "tools": [{"functionDeclarations": declarations}],
        }
        resp, used_model = call_gemini_api(payload, api_key=api_key, model=used_model)
        candidates = resp.get("candidates") or []
        if not candidates:
            raise RuntimeError(f"Empty response from Gemini: {resp}")

        model_content = candidates[0].get("content") or {"role": "model", "parts": []}
        parts = model_content.get("parts") or []
        contents.append({"role": "model", "parts": parts})

        fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not fn_calls:
            final_text = "\n".join(p["text"] for p in parts if "text" in p).strip()
            break

        response_parts: list[dict[str, Any]] = []
        for fc in fn_calls:
            tool_name = str(fc["name"])
            args = dict(fc.get("args") or {})
            if tool_name == "run_readonly_cypher" and isinstance(args.get("params"), str):
                raw_params = args["params"].strip()
                args["params"] = json.loads(raw_params) if raw_params else None
            if patient_id and tool_name in _PATIENT_AWARE_TOOLS and not args.get("patient_id"):
                args["patient_id"] = patient_id
            tool_exec = bridge.call_tool(tool_name, args)
            trace.append(tool_exec)
            response_parts.append(
                {
                    "functionResponse": {
                        "name": tool_name,
                        "response": {"output": tool_exec["result"], "is_error": tool_exec["is_error"]},
                    }
                }
            )
        contents.append({"role": "user", "parts": response_parts})

    if not final_text:
        contents.append(
            {
                "role": "user",
                "parts": [{"text": "Summarize the findings from the tool outputs above clearly and concisely."}],
            }
        )
        summary_resp, used_model = call_gemini_api(
            {
                "systemInstruction": {"parts": [{"text": effective_system_prompt}]},
                "contents": contents,
                "tools": [{"functionDeclarations": declarations}],
                "toolConfig": {"functionCallingConfig": {"mode": "NONE"}},
            },
            api_key=api_key,
            model=used_model,
        )
        s_cands = summary_resp.get("candidates") or []
        if s_cands:
            s_parts = (s_cands[0].get("content") or {}).get("parts") or []
            final_text = "\n".join(p["text"] for p in s_parts if "text" in p).strip()
        if not final_text:
            final_text = "Completed tool calls, but the model returned no text summary."

    return {
        "reply": final_text,
        "model": used_model,
        "provider": "gemini",
        "trace": trace,
        "history": contents,
    }

