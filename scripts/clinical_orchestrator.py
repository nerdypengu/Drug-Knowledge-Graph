"""OpenAI-Compatible Local Gateway Client & Deterministic Clinical Orchestrator.

Supports local/hosted OpenAI-compatible endpoints (e.g., GATEWAY_BASE_URL=https://ollama.ikti.dev/v1,
GATEWAY_MODEL=qwen3.5:9b) with:
  - /health check (stripping trailing /v1)
  - OpenAI-format /v1/chat/completions with function tool calling
  - Schema simplification + argument coercion for smaller 7B-9B local models
  - Optional Deterministic Clinical Orchestrator ensuring state grounding,
    patient-escalated DDI checks, toxicity convergence, and allergy-safe Pareto swaps
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) RelateDB/1.0"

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

_LIST_ARG_FIELDS = {
    "drug_names",
    "drugs",
    "remaining_drugs",
    "foods_or_supplements",
    "safe_for_regimen",
    "add_drugs",
    "remove_drugs",
    "conditions",
    "remove_conditions",
    "prior_adverse_effects",
    "allergies",
}

_OPTIMIZE_INTENT_RE = re.compile(
    r"\b(optimi[sz]e|swap|replace|alternative|substitute|safer|remediat|reduce\s+(?:risk|conflict))\b",
    re.IGNORECASE,
)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def load_dotenv(env_path: Path | None = None) -> None:
    path = env_path or (ROOT_DIR / ".env")
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


@dataclass
class GatewayConfig:
    base_url: str
    api_key: str
    model: str

    @property
    def health_url(self) -> str:
        b = self.base_url.rstrip("/")
        root = b[:-3] if b.endswith("/v1") else b
        return f"{root}/health"

    @property
    def chat_url(self) -> str:
        b = self.base_url.rstrip("/")
        return f"{b}/chat/completions"


def load_gateway_config(
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> GatewayConfig | None:
    load_dotenv()
    url = (base_url or os.environ.get("GATEWAY_BASE_URL") or "").strip()
    if not url:
        return None
    key = (api_key or os.environ.get("GATEWAY_API_KEY") or "").strip()
    mdl = (model or os.environ.get("GATEWAY_MODEL") or "qwen3.5:9b").strip()
    return GatewayConfig(base_url=url, api_key=key, model=mdl)


def check_gateway_health(cfg: GatewayConfig, timeout: int = 8) -> dict[str, Any]:
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    req = urllib.request.Request(cfg.health_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", errors="replace").strip()
            return {"ok": resp.status == 200, "status": resp.status, "body": text, "url": cfg.health_url}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "url": cfg.health_url}


def _simplify_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Flatten FastMCP JSON Schemas (anyOf/null) into clean OpenAI tool parameter schemas."""
    if not isinstance(schema, dict):
        return {"type": "string"}
    if "anyOf" in schema:
        non_null = [b for b in schema["anyOf"] if isinstance(b, dict) and b.get("type") != "null"]
        chosen = dict(non_null[0]) if non_null else {"type": "string"}
        if "description" in schema and "description" not in chosen:
            chosen["description"] = schema["description"]
        return _simplify_json_schema(chosen)

    t = schema.get("type", "string")
    if t == "object":
        props = schema.get("properties") or {}
        if not props:
            return {"type": "object", "additionalProperties": True}
        out: dict[str, Any] = {
            "type": "object",
            "properties": {k: _simplify_json_schema(v) for k, v in props.items()},
        }
        if schema.get("required"):
            out["required"] = list(schema["required"])
        return out
    if t == "array":
        out = {
            "type": "array",
            "items": _simplify_json_schema(schema.get("items") or {"type": "string"}),
        }
        if schema.get("description"):
            out["description"] = schema["description"]
        return out

    out = {"type": t}
    if schema.get("description"):
        out["description"] = schema["description"]
    return out


def mcp_tools_to_openai(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert MCP list_tools metadata to OpenAI function tool definitions."""
    out = []
    for t in tools:
        schema = _simplify_json_schema(t.get("input_schema") or {"type": "object", "properties": {}})
        out.append(
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": (t.get("description") or t["name"])[:512],
                    "parameters": schema,
                },
            }
        )
    return out


def normalize_tool_args(
    tool_name: str,
    raw_args: Any,
    patient_id: str | None = None,
) -> dict[str, Any]:
    """Coerce local-LLM argument quirks (stringified JSON, CSV lists, missing patient_id)."""
    if isinstance(raw_args, str):
        try:
            args = json.loads(raw_args) if raw_args.strip() else {}
        except json.JSONDecodeError:
            args = {}
    elif isinstance(raw_args, dict):
        args = dict(raw_args)
    else:
        args = {}

    # Drop explicit nulls so FastMCP default values apply cleanly
    args = {k: v for k, v in args.items() if v is not None}

    for field in _LIST_ARG_FIELDS:
        if field in args:
            val = args[field]
            if isinstance(val, str):
                s = val.strip()
                if s.startswith("["):
                    try:
                        parsed = json.loads(s)
                        if isinstance(parsed, list):
                            args[field] = parsed
                            continue
                    except json.JSONDecodeError:
                        pass
                args[field] = [x.strip() for x in s.split(",") if x.strip()]
            elif isinstance(val, dict):
                args[field] = [val]

    if tool_name == "run_readonly_cypher" and isinstance(args.get("params"), str):
        p_str = args["params"].strip()
        try:
            args["params"] = json.loads(p_str) if p_str else None
        except json.JSONDecodeError:
            args["params"] = None

    if patient_id and tool_name in _PATIENT_AWARE_TOOLS:
        args.setdefault("patient_id", patient_id)

    return args


def call_gateway_chat(
    messages: list[dict[str, Any]],
    cfg: GatewayConfig,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str | None = None,
    temperature: float = 0.1,
    max_tokens: int = 1200,
    timeout: int = 120,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Call OpenAI-compatible POST /v1/chat/completions with retry."""
    payload: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if reasoning_effort is not None:
        payload["reasoning_effort"] = reasoning_effort
    if tools:
        payload["tools"] = tools
        if tool_choice:
            payload["tool_choice"] = tool_choice

    headers = {
        "Content-Type": "application/json",
        "User-Agent": DEFAULT_USER_AGENT,
    }
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"

    last_err: Exception | None = None
    for attempt in range(3):
        req = urllib.request.Request(
            cfg.chat_url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            detail = err.read().decode("utf-8", errors="replace")
            last_err = RuntimeError(f"Gateway HTTP {err.code}: {detail[:400]}")
            if err.code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise last_err from err
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(1.0)
                continue
            raise

    assert last_err is not None
    raise last_err


def _strip_think(text: str | None) -> str:
    if not text:
        return ""
    return _THINK_BLOCK_RE.sub("", text).strip()


def build_orchestrator_system_prompt(patient_id: str | None = None) -> str:
    base = (
        "You are an offline-first clinical polypharmacy and drug repurposing auditor backed by a Dual-Store Relate graph.\n"
        "Strict rules:\n"
        "1. NEVER guess drug interactions, severities, adverse effects, or substitutes from memory—always use the MCP tools.\n"
        "2. When updating patient facts (meds, conditions, prior adverse effects, allergies), call upsert_patient_clinical_state. "
        "When discontinuing a medication via remove_drugs, pass stop_reason/stop_outcome if the patient stopped due to intolerance, toxicity, or allergy so PAST_MED and safety edges promote automatically.\n"
        "3. When auditing risks, call check_direct_conflicts and find_toxicity_convergence.\n"
        "4. When optimizing or replacing drugs, call optimize_full_regimen.\n"
        "5. Closed-world faithfulness: cite ONLY DrugBank names, conflict pairs, non-conflicting drugs, adverse effects, and local commercial products "
        "explicitly returned by the tools. Do NOT invent interactions or contraindications for drugs listed as safe/non-conflicting.\n"
        "6. Clinician-friendly commercial formatting: when mentioning commercial products, state the clean medicine name (`medicine_name`), "
        "packaging/formulation (`pack_detail`), and exact unit price or FDA status (`price_display`, e.g. 'Atorvastatin Dipa 10mg, available in 1 strip of 10 kaplet at Rp 1.477 per Tablet') clearly instead of dumping raw parentheses."
    )
    if patient_id:
        base += (
            f"\n\nACTIVE PATIENT SESSION: patient_id='{patient_id}'. "
            f"Always pass patient_id='{patient_id}' to patient and CQ tools."
        )
    return base


def run_gateway_agent_turn(
    user_message: str,
    history: list[dict[str, Any]],
    cfg: GatewayConfig,
    openai_tools: list[dict[str, Any]],
    call_tool_fn: Callable[[str, dict[str, Any]], dict[str, Any]],
    patient_id: str | None = None,
    orchestrate: bool = True,
    system_prompt: str | None = None,
    max_rounds: int = 5,
) -> dict[str, Any]:
    """Execute one user turn against an OpenAI-compatible gateway + optional Clinical Orchestrator."""
    sys_text = system_prompt or build_orchestrator_system_prompt(patient_id=patient_id)
    messages: list[dict[str, Any]] = [{"role": "system", "content": sys_text}]
    messages.extend(history)
    messages.append({"role": "user", "content": user_message})

    trace: list[dict[str, Any]] = []
    prompt_tokens: list[int] = []
    final_text = ""

    called_tools_this_turn: list[str] = []
    mutated_this_turn = False
    audited_after_mutation = False
    optimized_this_turn = False

    for _ in range(max_rounds):
        resp = call_gateway_chat(
            messages=messages,
            cfg=cfg,
            tools=openai_tools if openai_tools else None,
        )
        usage = resp.get("usage") or {}
        if usage.get("prompt_tokens"):
            prompt_tokens.append(int(usage["prompt_tokens"]))

        choice = (resp.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        tool_calls = msg.get("tool_calls") or []
        assistant_entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if tool_calls:
            assistant_entry["tool_calls"] = tool_calls
        messages.append(assistant_entry)

        if not tool_calls:
            final_text = _strip_think(msg.get("content"))
            break

        for tc in tool_calls:
            fn = tc.get("function") or {}
            tname = str(fn.get("name") or "")
            raw_args = fn.get("arguments")
            targs = (
                normalize_tool_args(tname, raw_args, patient_id=patient_id)
                if orchestrate
                else (json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else (raw_args or {}))
            )
            exec_res = call_tool_fn(tname, targs)
            trace.append(exec_res)
            called_tools_this_turn.append(tname)

            if tname in ("upsert_patient_clinical_state", "create_or_load_patient_profile"):
                mutated_this_turn = True
                audited_after_mutation = False
            elif tname == "check_direct_conflicts":
                audited_after_mutation = True
            elif tname == "optimize_full_regimen":
                optimized_this_turn = True

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id") or f"call_{len(trace)}",
                    "name": tname,
                    "content": json.dumps(exec_res.get("result")),
                }
            )

    # Deterministic Clinical Orchestrator guardrails for local 7B-9B models:
    # Ensure mutated clinical state is audited for escalations & convergence,
    # and optimization intents always invoke the exact Pareto solver.
    if orchestrate and patient_id and openai_tools:
        tool_name_set = {t["function"]["name"] for t in openai_tools}
        injected_blocks: list[str] = []

        if mutated_this_turn and not audited_after_mutation:
            if "check_direct_conflicts" in tool_name_set:
                r_cq1 = call_tool_fn("check_direct_conflicts", {"patient_id": patient_id})
                trace.append(r_cq1)
                injected_blocks.append(f"[Orchestrator CQ1 Escalation Audit]\n{json.dumps(r_cq1['result'])}")
            if "find_toxicity_convergence" in tool_name_set and "find_toxicity_convergence" not in called_tools_this_turn:
                r_cq2 = call_tool_fn("find_toxicity_convergence", {"patient_id": patient_id, "min_pairs": 2})
                trace.append(r_cq2)
                injected_blocks.append(f"[Orchestrator CQ2 Convergence Audit]\n{json.dumps(r_cq2['result'])}")

        if _OPTIMIZE_INTENT_RE.search(user_message) and not optimized_this_turn and "optimize_full_regimen" in tool_name_set:
            r_opt = call_tool_fn("optimize_full_regimen", {"patient_id": patient_id})
            trace.append(r_opt)
            injected_blocks.append(f"[Orchestrator Exact Pareto Optimization]\n{json.dumps(r_opt['result'])}")

        if injected_blocks or not final_text:
            synth_prompt = (
                "Using ONLY the verified graph/orchestrator outputs below, provide a concise, doctor-ready clinical summary "
                "citing exact DrugBank names, escalated contraindications, converging toxicities, and recommended local swaps. "
                "Format local products in clear natural phrasing (medicine name, pack form from `pack_detail`, and exact price/status from `price_display`). "
                "Do NOT invent or infer interactions for drugs not listed in the verified conflict outputs:\n\n"
                + ("\n\n".join(injected_blocks) if injected_blocks else "Summarize the tool outputs above concisely.")
            )
            messages.append({"role": "user", "content": synth_prompt})
            s_resp = call_gateway_chat(messages=messages, cfg=cfg, tools=None)
            s_usage = s_resp.get("usage") or {}
            if s_usage.get("prompt_tokens"):
                prompt_tokens.append(int(s_usage["prompt_tokens"]))
            s_msg = ((s_resp.get("choices") or [{}])[0]).get("message") or {}
            final_text = _strip_think(s_msg.get("content")) or "Completed orchestrated clinical audit."
            messages.append({"role": "assistant", "content": final_text})

    # Return conversation history without the leading system message
    out_history = [m for m in messages[1:]]
    return {
        "reply": final_text or "Completed tool calls, but the model returned no text summary.",
        "model": cfg.model,
        "provider": "gateway",
        "trace": trace,
        "history": out_history,
        "prompt_tokens": prompt_tokens,
    }

