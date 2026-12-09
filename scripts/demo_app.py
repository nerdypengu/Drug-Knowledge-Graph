"""Phase 3/4 Local Offline Demo Web UI wired directly to scripts/mcp_server.py over stdio MCP.

Zero external web dependencies (uses Python stdlib http.server + mcp ClientSession).
Every audit, substitute lookup, repurposing query, and Cypher fallback in the UI
executes a real MCP `call_tool` against `scripts/mcp_server.py` -> `data/polypharmacy.rl`.

Usage:
    .\.venv\Scripts\python.exe scripts\demo_app.py
    .\.venv\Scripts\python.exe scripts\demo_app.py --port 8765 --no-browser
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT_DIR = Path(__file__).resolve().parent.parent
MCP_SERVER_PATH = Path(__file__).resolve().parent / "mcp_server.py"
DEFAULT_DB_PATH = ROOT_DIR / "data" / "polypharmacy.rl"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"

SYSTEM_PROMPT = (
    "You are an offline-first clinical polypharmacy and drug repurposing auditor. "
    "You have direct read-only access to the local Relate biomedical knowledge graph via MCP tools.\n"
    "Tool selection rules:\n"
    "1. ALWAYS prefer the specialized high-level tools first (you may call several in one turn): "
    "check_direct_conflicts (CQ1), find_toxicity_convergence (CQ2), detect_regimen_bottleneck (CQ3), "
    "find_conflict_free_alternatives (CQ4), audit_dietary_conflicts (CQ5), "
    "find_shared_target_repurposing (CQ6-CQ8), and explain_enzyme_collisions (CQ9). "
    "These tools already handle drug alias resolution (e.g., Aspirin -> Acetylsalicylic acid).\n"
    "2. Only call run_readonly_cypher if none of the specialized tools can answer the question.\n"
    "3. Never invent interactions, severities, substitutes, or targets from memory. "
    "Cite resolved DrugBank names, severities, mechanisms, and note any unresolved drugs explicitly."
)


def load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE pairs from .env into os.environ without overwriting existing vars."""
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val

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
        self._ready.wait(timeout=20)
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
            result = fut.result(timeout=30)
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


FALLBACK_GEMINI_MODELS = ("gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash")


def call_gemini_api(
    payload: dict[str, Any],
    api_key: str,
    model: str,
) -> tuple[dict[str, Any], str]:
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
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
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
    max_rounds: int = 10,
) -> dict[str, Any]:
    """Run a multi-turn Gemini <-> MCP stdio tool-calling loop."""
    declarations = build_gemini_declarations(bridge.tools)
    contents: list[dict[str, Any]] = list(history)
    contents.append({"role": "user", "parts": [{"text": message}]})

    trace: list[dict[str, Any]] = []
    final_text = ""
    used_model = model

    for _ in range(max_rounds):
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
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
        # Force a final natural-language summary from collected tool responses without allowing more tool calls
        contents.append(
            {
                "role": "user",
                "parts": [{"text": "Summarize the findings from the tool outputs above clearly and concisely."}],
            }
        )
        summary_resp, used_model = call_gemini_api(
            {
                "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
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
        "trace": trace,
        "history": contents,
    }


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Relate Polypharmacy & Repurposing MCP Auditor</title>
<style>
  :root {
    --bg: #0b1120;
    --panel: #111827;
    --panel2: #162033;
    --border: #24324d;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --green: #22c55e;
    --amber: #f59e0b;
    --red: #ef4444;
    --purple: #a78bfa;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    line-height: 1.5;
  }
  header {
    padding: 14px 24px;
    border-bottom: 1px solid var(--border);
    background: linear-gradient(90deg, #0f172a 0%, #131f38 100%);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  h1 { margin: 0; font-size: 18px; font-weight: 700; letter-spacing: -0.01em; }
  .subtitle { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .badges { display: flex; flex-wrap: wrap; gap: 8px; }
  .badge {
    font-size: 12px; padding: 4px 10px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--panel2); color: var(--text);
  }
  .badge.ok { border-color: rgba(34,197,94,0.45); color: #86efac; }
  .badge.accent { border-color: rgba(56,189,248,0.45); color: #7dd3fc; }
  .nav-bar {
    background: #0e1628;
    border-bottom: 1px solid var(--border);
    padding: 0 24px;
    display: flex;
    gap: 4px;
    overflow-x: auto;
  }
  .nav-tab {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    color: var(--muted);
    padding: 11px 14px;
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
  }
  .nav-tab:hover { color: var(--text); }
  .nav-tab.active { color: #7dd3fc; border-bottom-color: var(--accent); }
  .container { max-width: 1360px; margin: 0 auto; padding: 18px 24px 36px; }
  .tab-pane { display: none; }
  .tab-pane.active { display: block; }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 16px;
    margin-bottom: 14px;
  }
  .grid { display: grid; grid-template-columns: repeat(12, 1fr); gap: 14px; }
  .span-5 { grid-column: span 5; }
  .span-6 { grid-column: span 6; }
  .span-7 { grid-column: span 7; }
  .span-12 { grid-column: span 12; }
  @media (max-width: 1020px) { .span-5, .span-6, .span-7 { grid-column: span 12; } }
  .card-title {
    display: flex; justify-content: space-between; align-items: center; gap: 8px;
    margin: 0 0 12px 0; font-size: 14px; font-weight: 600;
  }
  .cq-tag {
    font-size: 11px; padding: 2px 8px; border-radius: 6px;
    background: rgba(56,189,248,0.12); color: #7dd3fc; border: 1px solid rgba(56,189,248,0.3);
  }
  .preset-row { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; align-items: center; }
  .preset-btn {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 6px 11px; font-size: 12px; cursor: pointer;
  }
  .preset-btn:hover, .preset-btn.active { border-color: var(--accent); color: #7dd3fc; }
  .form-row { display: flex; gap: 10px; flex-wrap: wrap; align-items: end; }
  .field { flex: 1; min-width: 220px; }
  label { display: block; font-size: 11px; color: var(--muted); margin-bottom: 4px; text-transform: uppercase; letter-spacing: 0.04em; }
  input[type="text"], input[type="password"], select {
    width: 100%; background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 9px 11px; font-size: 13px; font-family: inherit;
  }
  button.primary {
    background: linear-gradient(135deg, #0284c7, #2563eb);
    color: white; border: none; border-radius: 8px; padding: 10px 18px;
    font-size: 13px; font-weight: 600; cursor: pointer; white-space: nowrap;
  }
  button.primary:hover { filter: brightness(1.1); }
  button.primary:disabled { opacity: 0.6; cursor: wait; }
  button.secondary {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 6px; padding: 7px 12px; font-size: 12px; cursor: pointer; white-space: nowrap;
  }
  button.secondary:hover { border-color: var(--accent); }
  .pill {
    display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 999px;
    margin: 2px 4px 2px 0; background: var(--panel2); border: 1px solid var(--border);
  }
  .pill.major { background: rgba(239,68,68,0.14); border-color: rgba(239,68,68,0.45); color: #fca5a5; }
  .pill.warn { background: rgba(245,158,11,0.14); border-color: rgba(245,158,11,0.45); color: #fcd34d; }
  .pill.safe { background: rgba(34,197,94,0.14); border-color: rgba(34,197,94,0.45); color: #86efac; }
  .pill.purple { background: rgba(167,139,250,0.14); border-color: rgba(167,139,250,0.45); color: #ddd6fe; }
  .pill.mcp { background: rgba(56,189,248,0.12); border-color: rgba(56,189,248,0.4); color: #7dd3fc; cursor: pointer; }
  .list-item {
    border: 1px solid var(--border); background: var(--panel2); border-radius: 8px;
    padding: 10px 12px; margin-bottom: 8px; font-size: 13px;
  }
  .bar-row { display: flex; align-items: center; gap: 10px; margin-bottom: 9px; font-size: 13px; }
  .bar-label { width: 155px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .bar-track { flex: 1; height: 10px; background: var(--bg); border-radius: 999px; overflow: hidden; border: 1px solid var(--border); }
  .bar-fill { height: 100%; background: linear-gradient(90deg, #f59e0b, #ef4444); }
  .small { font-size: 12px; color: var(--muted); }
  svg { width: 100%; height: 290px; background: var(--bg); border: 1px solid var(--border); border-radius: 8px; }
  pre {
    margin: 0; background: var(--bg); border: 1px solid var(--border); border-radius: 8px;
    padding: 12px; font-size: 12px; overflow: auto; max-height: 360px; color: #cbd5e1;
  }
  .tabs { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
  .tab {
    font-size: 11px; padding: 5px 10px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--panel2); color: var(--muted); cursor: pointer;
  }
  .tab.active { color: #7dd3fc; border-color: var(--accent); }
  .split { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
  @media (max-width: 820px) { .split { grid-template-columns: 1fr; } }

  /* AI Chat home layout */
  .chat-shell {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 16px; display: flex; flex-direction: column; height: calc(100vh - 170px); min-height: 480px;
  }
  .chat-log {
    flex: 1; background: var(--bg); border: 1px solid var(--border); border-radius: 10px;
    padding: 14px; overflow-y: auto; margin-bottom: 12px;
  }
  .chat-msg { margin-bottom: 12px; padding: 11px 14px; border-radius: 10px; font-size: 13.5px; }
  .chat-user { background: #172554; border: 1px solid #1e3a8a; margin-left: 16%; }
  .chat-bot { background: var(--panel2); border: 1px solid var(--border); margin-right: 6%; }
  .chat-body { white-space: pre-wrap; }
  .chat-input-bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .chat-input-bar input[type="text"] { flex: 1; min-width: 240px; }
</style>
</head>
<body>
<header>
  <div>
    <h1>Offline Polypharmacy &amp; Repurposing Auditor</h1>
    <div class="subtitle">Embedded Relate (.rl) Cypher Graph + Local Python MCP Server (stdio)</div>
  </div>
  <div class="badges" id="meta-badges">
    <span class="badge ok">Loading MCP status...</span>
  </div>
</header>

<nav class="nav-bar">
  <button class="nav-tab active" data-tab="chat" onclick="switchTab('chat')">AI Chat (Home)</button>
  <button class="nav-tab" data-tab="audit" onclick="switchTab('audit')">Regimen Risk Check</button>
  <button class="nav-tab" data-tab="substitutes" onclick="switchTab('substitutes')">Safer Alternatives</button>
  <button class="nav-tab" data-tab="dietary" onclick="switchTab('dietary')">Food &amp; Herb Risks</button>
  <button class="nav-tab" data-tab="repurpose" onclick="switchTab('repurpose')">Repurposing &amp; Enzymes</button>
  <button class="nav-tab" data-tab="trace" onclick="switchTab('trace')">MCP Inspector &amp; Cypher</button>
</nav>

<div class="container">
  <!-- TAB 1: AI CHAT (HOME) -->
  <section id="tab-chat" class="tab-pane active">
    <div class="chat-shell">
      <div class="card-title" style="margin-bottom:8px;">
        <span>AI Clinical Assistant (Google AI Studio + Local Relate MCP)</span>
        <div style="display:flex; gap:8px; align-items:center;">
          <select id="model-select" style="width:185px; padding:5px 8px; font-size:12px;">
            <option value="gemini-2.5-flash">gemini-2.5-flash</option>
            <option value="gemini-2.5-flash-lite">gemini-2.5-flash-lite</option>
            <option value="gemini-2.0-flash">gemini-2.0-flash</option>
          </select>
          <span class="cq-tag" id="gemini-status-tag">Checking GEMINI_API_KEY...</span>
        </div>
      </div>

      <div class="preset-row">
        <span class="small">Prompts:</span>
        <button class="preset-btn" onclick="askSample(this.dataset.q)" data-q="Audit Warfarin, Aspirin, Amiodarone, Simvastatin, and Omeprazole with Grapefruit and St. John's Wort. Find converging toxicities, the bottleneck drug, a safer same-class substitute, and dietary risks.">Full Hero Audit + Swap</button>
        <button class="preset-btn" onclick="askSample(this.dataset.q)" data-q="For a patient taking Warfarin, Aspirin, Amiodarone, Simvastatin, and Omeprazole, find a Hypertension drug repurposing candidate that has zero DDI conflicts with their current regimen.">Safe Repurposing (CQ8)</button>
        <button class="preset-btn" onclick="askSample(this.dataset.q)" data-q="Why do Ketoconazole, Phenobarbital, and Rifampicin collide metabolically? Check shared enzymes and direct interactions.">Enzyme Collisions (CQ9)</button>
        <button class="preset-btn" onclick="askSample(this.dataset.q)" data-q="Check dietary and herbal risks for Warfarin, Aspirin, and Simvastatin with Alcohol, Grapefruit, and Vitamin K.">Dietary Audit (CQ5)</button>
      </div>

      <div class="chat-log" id="chat-log">
        <div class="chat-msg chat-bot">
          <div class="chat-body">Ask any clinical question about polypharmacy risks, bottleneck drugs, safer substitutes, food/supplement interactions, or target-based drug repurposing. Gemini calls your local Relate MCP tools over <code>stdio</code> (click any tool badge to inspect its raw JSON trace).</div>
        </div>
      </div>

      <div class="chat-input-bar">
        <input id="chat-input" type="text" placeholder="Ask about drug interactions, bottlenecks, substitutes, dietary conflicts, or repurposing..." onkeydown="if(event.key==='Enter') sendChat()" />
        <input id="gemini-key-input" type="password" style="width:210px;" placeholder="Optional AI Studio key" />
        <button class="primary" id="chat-btn" onclick="sendChat()">Send</button>
        <button class="secondary" onclick="resetChat()">Clear</button>
      </div>
    </div>
  </section>

  <!-- TAB 2: REGIMEN AUDIT (CQ1-CQ3) -->
  <section id="tab-audit" class="tab-pane">
    <div class="card">
      <div class="card-title" style="margin-bottom:6px;">
        <span>Full Medication Regimen Check</span>
        <span class="cq-tag">Live Relate MCP Query (CQ1-CQ3)</span>
      </div>
      <div class="small" style="margin-bottom:10px;">Checks all pairwise drug interactions, overlapping side effects driven by multiple pairs, and which single drug causes the most conflicts.</div>
      <div class="preset-row" id="preset-row"><span class="small">Presets:</span></div>
      <div class="form-row">
        <div class="field">
          <label>Patient's Medications (comma-separated)</label>
          <input id="audit-drugs-input" type="text" value="Warfarin, Aspirin, Amiodarone, Simvastatin, Omeprazole" />
        </div>
        <button class="primary" id="audit-btn" onclick="runAuditTab()">Check Regimen</button>
      </div>
    </div>

    <div class="grid">
      <div class="card span-7" style="margin-bottom:0;">
        <div class="card-title">
          <span>Interaction &amp; Side-Effect Network</span>
          <span class="cq-tag">Visual Map</span>
        </div>
        <svg id="graph-svg" viewBox="0 0 700 290"></svg>
        <div class="small" style="margin-top:6px;">Blue nodes: medications. Amber center boxes: side effects triggered by 2+ drug pairs. Red lines: Major severity conflicts.</div>
      </div>

      <div class="card span-5" style="margin-bottom:0;">
        <div class="card-title">
          <span>Highest-Risk Drug to Swap First</span>
          <span class="cq-tag">CQ3 Bottleneck</span>
        </div>
        <div id="unresolved-banner"></div>
        <div id="bottleneck-panel"></div>
      </div>

      <div class="card span-6" style="margin-bottom:0;">
        <div class="card-title">
          <span>Overlapping Side-Effect Risks (2+ Pairs)</span>
          <span class="cq-tag">CQ2 Convergence</span>
        </div>
        <div id="convergence-panel"></div>
      </div>

      <div class="card span-6" style="margin-bottom:0;">
        <div class="card-title">
          <span>All Pairwise Drug Interactions</span>
          <span class="cq-tag">CQ1 Direct</span>
        </div>
        <div id="direct-panel"></div>
      </div>
    </div>
  </section>

  <!-- TAB 3: SAFE SUBSTITUTES (CQ4) -->
  <section id="tab-substitutes" class="tab-pane">
    <div class="card">
      <div class="card-title" style="margin-bottom:6px;">
        <span>Find a Safer Same-Class Replacement</span>
        <span class="cq-tag">Live Relate MCP Query (CQ4)</span>
      </div>
      <div class="small" style="margin-bottom:10px;">
        Searches <code>data/polypharmacy.rl</code> in real time for FDA-approved drugs in the same therapeutic class that have zero conflicts with the patient's other medications (nothing is hardcoded).
      </div>
      <div class="preset-row">
        <span class="small">Example regimens:</span>
        <button class="preset-btn" onclick="fillSub('Amiodarone', 'Warfarin, Aspirin, Simvastatin, Omeprazole')">Replace Amiodarone (0-conflict options exist)</button>
        <button class="preset-btn" onclick="fillSub('Omeprazole', 'Warfarin, Aspirin, Amiodarone, Simvastatin')">Replace Omeprazole (shows fewest-conflict options)</button>
      </div>
      <div class="form-row">
        <div class="field" style="max-width:260px;">
          <label>Drug to Replace</label>
          <input id="sub-target-input" type="text" value="Amiodarone" />
        </div>
        <div class="field">
          <label>Other Medications Patient Is Taking (to avoid conflicts with)</label>
          <input id="sub-remaining-input" type="text" value="Warfarin, Aspirin, Simvastatin, Omeprazole" />
        </div>
        <button class="primary" onclick="runSubstituteTab()">Find Safer Alternatives</button>
      </div>
    </div>
    <div class="card">
      <div id="substitute-panel"></div>
    </div>
  </section>

  <!-- TAB 4: DIETARY AUDIT (CQ5) -->
  <section id="tab-dietary" class="tab-pane">
    <div class="card">
      <div class="card-title" style="margin-bottom:6px;">
        <span>Food, Drink &amp; Herbal Supplement Check</span>
        <span class="cq-tag">Live Relate MCP Query (CQ5)</span>
      </div>
      <div class="small" style="margin-bottom:10px;">Flags foods, drinks, and herbal supplements (e.g., Grapefruit, Alcohol, St. John's Wort, Vitamin K) that interfere with the patient's medications.</div>
      <div class="form-row">
        <div class="field">
          <label>Patient's Medications (comma-separated)</label>
          <input id="diet-drugs-input" type="text" value="Warfarin, Aspirin, Amiodarone, Simvastatin, Omeprazole" />
        </div>
        <div class="field">
          <label>Specific Foods / Herbs to Check (leave blank for all)</label>
          <input id="diet-foods-input" type="text" value="Grapefruit, Alcohol, St. John's Wort, Vitamin K" />
        </div>
        <button class="primary" onclick="runDietaryTab()">Check Food &amp; Herb Risks</button>
      </div>
    </div>
    <div class="card">
      <div id="dietary-panel"></div>
    </div>
  </section>

  <!-- TAB 5: REPURPOSING & ENZYMES (CQ6-CQ9) -->
  <section id="tab-repurpose" class="tab-pane">
    <div class="card">
      <div class="card-title" style="margin-bottom:6px;">
        <span>Drug Repurposing &amp; Shared Metabolic Enzymes</span>
        <span class="cq-tag">Live Relate MCP Query (CQ6-CQ9)</span>
      </div>
      <div class="small" style="margin-bottom:10px;">Finds existing drugs that share protein targets with treatments for a target condition, then filters out any candidate that collides with the patient's current regimen.</div>
      <div class="form-row">
        <div class="field" style="max-width:260px;">
          <label>Condition to Treat (Repurposing Target)</label>
          <input id="rep-disease-input" type="text" value="Hypertension" />
        </div>
        <div class="field">
          <label>Patient's Current Meds (used for safety filtering &amp; enzyme check)</label>
          <input id="rep-regimen-input" type="text" value="Warfarin, Aspirin, Amiodarone, Simvastatin, Omeprazole" />
        </div>
        <div class="field" style="max-width:220px;">
          <label>Drug for Cross-Class Target Check</label>
          <input id="rep-target-drug-input" type="text" value="Aripiprazole" />
        </div>
        <button class="primary" onclick="runRepurposeTab()">Search Candidates</button>
      </div>
    </div>
    <div class="grid">
      <div class="card span-7" style="margin-bottom:0;">
        <div class="card-title"><span>Target-Matched Candidates: All vs. Safe With Current Meds</span><span class="cq-tag">CQ7 vs CQ8</span></div>
        <div id="repurpose-panel"></div>
      </div>
      <div class="card span-5" style="margin-bottom:0;">
        <div class="card-title"><span>Cross-Class Shared Targets &amp; Metabolic Enzymes</span><span class="cq-tag">CQ6 + CQ9</span></div>
        <div id="enzyme-target-panel"></div>
      </div>
    </div>
  </section>

  <!-- TAB 6: MCP TRACE & CYPHER -->
  <section id="tab-trace" class="tab-pane">
    <div class="grid">
      <div class="card span-7" style="margin-bottom:0;">
        <div class="card-title">
          <span>Live MCP stdio JSON Trace</span>
          <span class="cq-tag" id="trace-count-tag">0 calls</span>
        </div>
        <div class="tabs" id="trace-tabs"></div>
        <pre id="trace-json">Run any chat prompt or tab action to inspect raw MCP stdio JSON payloads.</pre>
      </div>
      <div class="card span-5" style="margin-bottom:0;">
        <div class="card-title">
          <span>Read-Only Cypher Console</span>
          <span class="cq-tag">read_only=True</span>
        </div>
        <div class="preset-row">
          <button class="preset-btn" onclick="setCypher(this.dataset.c)" data-c="MATCH (d:Drug) WHERE d.status = 'approved' RETURN d.name AS drug, d.degree AS degree ORDER BY degree DESC">Top Degree Drugs</button>
          <button class="preset-btn" onclick="setCypher(this.dataset.c)" data-c="CREATE (x:Drug {norm_name: 'test'}) RETURN x">Test Write Block</button>
        </div>
        <div class="form-row" style="margin-bottom:10px;">
          <div class="field">
            <input id="cypher-input" type="text" value="MATCH (d:Drug) WHERE d.status = 'approved' RETURN d.name AS drug, d.degree AS degree ORDER BY degree DESC" />
          </div>
          <button class="primary" onclick="runCypher()">Execute</button>
        </div>
        <pre id="cypher-output">Read-only Cypher fallback ready (mutations blocked by Relate).</pre>
      </div>
    </div>
  </section>
</div>

<script>
let LAST_TRACE = [];
let CHAT_HISTORY = [];

function switchTab(tabId) {
  document.querySelectorAll(".nav-tab").forEach(b => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-pane").forEach(p => p.classList.toggle("active", p.id === "tab-" + tabId));
}

function splitCsv(id) {
  return document.getElementById(id).value.split(",").map(s => s.trim()).filter(Boolean);
}

function esc(s) {
  return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;");
}

function renderMarkdownLite(text) {
  let html = esc(text);
  html = html.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  return html;
}

function appendTrace(items) {
  const arr = Array.isArray(items) ? items : [items];
  const startIdx = LAST_TRACE.length;
  LAST_TRACE.push(...arr);
  if (LAST_TRACE.length > 40) LAST_TRACE = LAST_TRACE.slice(-40);
  renderTraceTabs(Math.min(startIdx, LAST_TRACE.length - 1));
  return startIdx;
}

async function init() {
  const meta = await (await fetch("/api/meta")).json();
  document.getElementById("meta-badges").innerHTML = `
    <span class="badge ok">MCP stdio (${meta.tools.length} tools)</span>
    <span class="badge accent">${esc(meta.db_name)} (${meta.db_size_mb} MB, read_only=True)</span>
  `;
  const sel = document.getElementById("model-select");
  if (meta.gemini_model) {
    if (![...sel.options].some(o => o.value === meta.gemini_model)) {
      sel.add(new Option(meta.gemini_model, meta.gemini_model));
    }
    sel.value = meta.gemini_model;
  }
  const gTag = document.getElementById("gemini-status-tag");
  if (meta.gemini_configured) {
    gTag.textContent = "AI Studio key loaded (.env)";
    gTag.style.borderColor = "rgba(34,197,94,0.45)";
    gTag.style.color = "#86efac";
    document.getElementById("gemini-key-input").style.display = "none";
  } else {
    gTag.textContent = "Set GEMINI_API_KEY in .env or paste key";
    gTag.style.borderColor = "rgba(245,158,11,0.45)";
    gTag.style.color = "#fcd34d";
  }

  const row = document.getElementById("preset-row");
  meta.presets.forEach((p, idx) => {
    const btn = document.createElement("button");
    btn.className = "preset-btn" + (idx === 0 ? " active" : "");
    btn.textContent = p.label;
    btn.onclick = () => {
      document.querySelectorAll("#preset-row .preset-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("audit-drugs-input").value = p.drugs.join(", ");
      document.getElementById("diet-drugs-input").value = p.drugs.join(", ");
      document.getElementById("diet-foods-input").value = p.foods.join(", ");
      document.getElementById("rep-disease-input").value = p.disease;
      document.getElementById("rep-regimen-input").value = p.drugs.join(", ");
      runAuditTab();
    };
    row.appendChild(btn);
  });

  // Preload initial functional tabs in background
  runAuditTab();
  runSubstituteTab();
  runDietaryTab();
  runRepurposeTab();
}

/* ---------- TAB 1: AI CHAT ---------- */
function askSample(promptText) {
  document.getElementById("chat-input").value = promptText;
  sendChat();
}

function resetChat() {
  CHAT_HISTORY = [];
  document.getElementById("chat-log").innerHTML = `<div class="chat-msg chat-bot"><div class="chat-body">Chat cleared. Ask a new clinical question.</div></div>`;
}

function inspectTraceAt(idx) {
  switchTab("trace");
  renderTraceTabs(idx);
}

function appendChatMessage(role, text, toolTrace, modelUsed) {
  const log = document.getElementById("chat-log");
  const div = document.createElement("div");
  div.className = "chat-msg " + (role === "user" ? "chat-user" : "chat-bot");
  let headerHtml = "";
  if (toolTrace && toolTrace.length) {
    const baseIdx = appendTrace(toolTrace);
    const pills = toolTrace.map((t, off) =>
      `<span class="pill mcp" onclick="inspectTraceAt(${baseIdx + off})" title="Click to inspect JSON payload">MCP: ${esc(t.tool)} (${t.elapsed_ms}ms)</span>`
    ).join("");
    const mPill = modelUsed ? `<span class="pill safe">${esc(modelUsed)}</span>` : "";
    headerHtml = `<div style="margin-bottom:8px;">${mPill}${pills}</div>`;
  }
  div.innerHTML = headerHtml + `<div class="chat-body">${role === "user" ? esc(text) : renderMarkdownLite(text)}</div>`;
  log.appendChild(div);
  log.scrollTop = log.scrollHeight;
}

async function sendChat() {
  const inp = document.getElementById("chat-input");
  const msg = inp.value.trim();
  if (!msg) return;
  const apiKey = document.getElementById("gemini-key-input").value.trim();
  const model = document.getElementById("model-select").value;
  const btn = document.getElementById("chat-btn");
  inp.value = "";
  appendChatMessage("user", msg, [], null);
  btn.disabled = true;
  btn.textContent = "Querying MCP...";
  try {
    const resp = await (await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({message: msg, history: CHAT_HISTORY, api_key: apiKey || null, model}),
    })).json();
    if (resp.error) {
      appendChatMessage("bot", "Error: " + resp.error, [], null);
      return;
    }
    CHAT_HISTORY = resp.history || [];
    appendChatMessage("bot", resp.reply, resp.trace || [], resp.model);
  } finally {
    btn.disabled = false;
    btn.textContent = "Send";
  }
}

/* ---------- TAB 2: REGIMEN AUDIT ---------- */
async function runAuditTab() {
  const btn = document.getElementById("audit-btn");
  btn.disabled = true;
  try {
    const drugs = splitCsv("audit-drugs-input");
    const resp = await (await fetch("/api/audit", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({drugs}),
    })).json();
    renderBottleneck(resp.cq3, drugs);
    renderConvergence(resp.cq2);
    renderDirect(resp.cq1);
    renderSvg(resp.cq1, resp.cq2);
    appendTrace(resp.trace || []);
  } finally {
    btn.disabled = false;
  }
}

function goSwapFromAudit(drugName) {
  const drugs = splitCsv("audit-drugs-input");
  const rem = drugs.filter(d => d.toLowerCase() !== drugName.toLowerCase());
  document.getElementById("sub-target-input").value = drugName;
  document.getElementById("sub-remaining-input").value = rem.join(", ");
  switchTab("substitutes");
  runSubstituteTab();
}

function renderBottleneck(cq3, inputDrugs) {
  const unres = cq3.unresolved || [];
  document.getElementById("unresolved-banner").innerHTML = unres.length
    ? `<div class="list-item" style="border-color:rgba(245,158,11,0.5); color:#fcd34d;">Unresolved outside 476-drug cohort: ${esc(unres.join(", "))}</div>`
    : "";
  const resolved = cq3.resolved || [];
  const aliasHtml = resolved.filter(r => r.input_name.toLowerCase() !== r.name.toLowerCase())
    .map(r => `<span class="pill purple">Alias: ${esc(r.input_name)} &rarr; ${esc(r.name)}</span>`).join("");

  const ranking = cq3.ranking || [];
  const maxC = Math.max(1, ...ranking.map(r => r.regimen_conflicts));
  const bars = ranking.map(r => `
    <div class="bar-row">
      <div class="bar-label" title="${esc(r.drug)}"><strong>${esc(r.drug)}</strong></div>
      <div class="bar-track"><div class="bar-fill" style="width:${(r.regimen_conflicts / maxC) * 100}%"></div></div>
      <span class="small">${r.regimen_conflicts} pairs (deg ${r.global_degree})</span>
      <button class="secondary" onclick="goSwapFromAudit('${esc(r.drug)}')">Find Swap &rarr;</button>
    </div>
  `).join("");
  document.getElementById("bottleneck-panel").innerHTML = (aliasHtml ? `<div style="margin-bottom:8px;">${aliasHtml}</div>` : "") + (bars || `<div class="small">No conflicts found.</div>`);
}

function renderConvergence(cq2) {
  const list = cq2.convergences || [];
  document.getElementById("convergence-panel").innerHTML = list.length
    ? list.map(c => `
        <div class="list-item">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <strong>${esc(c.adverse_effect)}</strong>
            <span class="pill major">${c.pair_count} overlapping pairs</span>
          </div>
          <div style="margin-top:6px;">${(c.mechanisms || []).map(m => `<span class="pill warn">${esc(m)}</span>`).join("")}</div>
          <div class="small" style="margin-top:6px;">Pairs: ${esc((c.pairs || []).join(" | "))}</div>
        </div>
      `).join("")
    : `<div class="small">No adverse effects converged across &ge; 2 pairs.</div>`;
}

function renderDirect(cq1) {
  const c1 = (cq1.conflicts || []).map(c => `
    <div class="list-item">
      <div style="display:flex; justify-content:space-between;">
        <strong>${esc(c.drug_a)} + ${esc(c.drug_b)}</strong>
        <span class="pill ${c.severity === 'Major' ? 'major' : ''}">${esc(c.severity)}</span>
      </div>
      <div style="margin-top:4px;">${(c.mechanisms || []).map(m => `<span class="pill">${esc(m)}</span>`).join("")}</div>
      <div class="small" style="margin-top:4px;">${esc(c.description)}</div>
    </div>
  `).join("");
  document.getElementById("direct-panel").innerHTML = c1 || `<div class="small">No direct conflicts found.</div>`;
}

function renderSvg(cq1, cq2) {
  const svg = document.getElementById("graph-svg");
  const drugs = (cq1.resolved || []).map(d => d.name);
  const convs = (cq2.convergences || []).slice(0, 4);
  const cx = 350, cy = 145;
  if (!drugs.length) { svg.innerHTML = ""; return; }
  const drugPos = {};
  drugs.forEach((name, i) => {
    const angle = (2 * Math.PI * i) / drugs.length - Math.PI / 2;
    const rx = drugs.length > 2 ? 245 : 180, ry = 105;
    drugPos[name] = { x: cx + rx * Math.cos(angle), y: cy + ry * Math.sin(angle) };
  });
  let out = "";
  (cq1.conflicts || []).forEach(c => {
    const p1 = drugPos[c.drug_a], p2 = drugPos[c.drug_b];
    if (!p1 || !p2) return;
    out += `<line x1="${p1.x}" y1="${p1.y}" x2="${p2.x}" y2="${p2.y}" stroke="${c.severity === 'Major' ? '#ef4444' : '#334155'}" stroke-width="${c.severity === 'Major' ? 2.4 : 1.3}" opacity="0.75" />`;
  });
  convs.forEach((cv, idx) => {
    const y = convs.length === 1 ? cy : (cy - 36 + idx * (72 / Math.max(1, convs.length - 1)));
    const involved = new Set();
    (cv.pairs || []).forEach(ps => ps.split(" + ").forEach(d => involved.add(d.trim())));
    involved.forEach(d => {
      const p = drugPos[d];
      if (p) out += `<line x1="${p.x}" y1="${p.y}" x2="${cx}" y2="${y}" stroke="#f59e0b" stroke-width="1.8" stroke-dasharray="4 3" opacity="0.85" />`;
    });
    const label = cv.adverse_effect.length > 26 ? cv.adverse_effect.slice(0, 24) + "..." : cv.adverse_effect;
    out += `<rect x="${cx - 108}" y="${y - 15}" width="216" height="30" rx="8" fill="#451a03" stroke="#f59e0b" stroke-width="1.6" />`;
    out += `<text x="${cx}" y="${y + 4}" text-anchor="middle" fill="#fde68a" font-size="11" font-weight="600">${esc(label)} (${cv.pair_count})</text>`;
  });
  drugs.forEach(name => {
    const p = drugPos[name];
    const short = name.length > 18 ? name.slice(0, 16) + ".." : name;
    out += `<rect x="${p.x - 66}" y="${p.y - 15}" width="132" height="30" rx="15" fill="#0f172a" stroke="#38bdf8" stroke-width="1.6" />`;
    out += `<text x="${p.x}" y="${p.y + 4}" text-anchor="middle" fill="#e0f2fe" font-size="11" font-weight="600">${esc(short)}</text>`;
  });
  svg.innerHTML = out;
}

/* ---------- TAB 3: SAFE SUBSTITUTES ---------- */
function fillSub(target, remaining) {
  document.getElementById("sub-target-input").value = target;
  document.getElementById("sub-remaining-input").value = remaining;
  runSubstituteTab();
}

async function runSubstituteTab() {
  const target_drug = document.getElementById("sub-target-input").value.trim();
  const remaining_drugs = splitCsv("sub-remaining-input");
  const resp = await (await fetch("/api/substitute", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({target_drug, remaining_drugs}),
  })).json();
  appendTrace(resp.trace);
  const cq4 = resp.cq4;
  if (!cq4 || !cq4.target_resolved) {
    document.getElementById("substitute-panel").innerHTML = `<div class="small">Target drug not found in graph.</div>`;
    return;
  }
  const t = cq4.target_resolved;
  const zero = cq4.zero_conflict_substitutes || [];
  const fb = cq4.lowest_conflict_fallback || [];
  const remNames = (cq4.remaining_resolved || []).map(r => r.name);
  const checkedAgainst = remNames.length
    ? `Checked against other meds: <strong>${esc(remNames.join(", "))}</strong>`
    : `<span style="color:#fcd34d;">No other medications entered above — showing all approved drugs in the same class. Add the patient's other drugs to filter out conflicts.</span>`;
  const guard = `
    <div class="list-item">
      <div><strong>Replacing: ${esc(t.name)}</strong> &bull; Drug Class: ${esc((t.categories || []).join(", ") || "None")}</div>
      <div class="small" style="margin-top:4px;">${checkedAgainst}</div>
      <div class="small" style="margin-top:4px;">Quality Filter: FDA-approved drugs with &ge; ${cq4.closed_world_guard.min_global_degree} known DrugBank interactions (prevents recommending undocumented stub drugs)</div>
    </div>
  `;
  if (zero.length) {
    document.getElementById("substitute-panel").innerHTML = guard + zero.map(s => `
      <div class="list-item">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <strong>${esc(s.substitute)}</strong>
          <span class="pill safe">${remNames.length ? "0 conflicts with other meds" : "Approved same-class peer"} &bull; ${s.global_degree} known DDIs</span>
        </div>
        <div class="small" style="margin-top:4px;">Same therapeutic class: ${esc((s.shared_categories || []).join(", "))}</div>
      </div>
    `).join("");
  } else if (fb.length) {
    document.getElementById("substitute-panel").innerHTML = guard + `<div class="small" style="color:#fcd34d; margin-bottom:8px;">Every drug in this class has at least 1 conflict with the patient's other meds. Showing lowest-conflict options:</div>` + fb.map(s => `
      <div class="list-item">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <strong>${esc(s.substitute)}</strong>
          <span class="pill warn">${s.conflict_count} conflict(s) with other meds &bull; ${s.global_degree} known DDIs</span>
        </div>
        <div class="small" style="margin-top:4px;">Conflicts with: ${esc((s.conflicting_drugs || []).join(", "))}</div>
      </div>
    `).join("");
  } else {
    document.getElementById("substitute-panel").innerHTML = guard + `<div class="small">No approved same-class substitutes met the data quality filter.</div>`;
  }
}

/* ---------- TAB 4: DIETARY AUDIT ---------- */
async function runDietaryTab() {
  const drugs = splitCsv("diet-drugs-input");
  const foods = splitCsv("diet-foods-input");
  const resp = await (await fetch("/api/dietary", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({drugs, foods}),
  })).json();
  appendTrace(resp.trace);
  const flags = (resp.cq5 || {}).dietary_flags || [];
  document.getElementById("dietary-panel").innerHTML = flags.length
    ? flags.map(f => `
        <div class="list-item">
          <div><strong>${esc(f.drug)}</strong> + <span class="pill warn">${esc(f.food_or_supplement)}</span></div>
          <div class="small" style="margin-top:4px;">${esc(f.description)}</div>
        </div>
      `).join("")
    : `<div class="small">No dietary or supplement conflicts flagged.</div>`;
}

/* ---------- TAB 5: REPURPOSING & ENZYMES ---------- */
async function runRepurposeTab() {
  const disease = document.getElementById("rep-disease-input").value.trim();
  const regimen = splitCsv("rep-regimen-input");
  const target_drug = document.getElementById("rep-target-drug-input").value.trim();
  const resp = await (await fetch("/api/repurpose", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({disease, regimen, target_drug}),
  })).json();
  appendTrace(resp.trace || []);

  const cq7 = resp.cq7 || {}, cq8 = resp.cq8 || {};
  const c7 = (cq7.candidates || []).map(c => `
    <div class="list-item">
      <div style="display:flex; justify-content:space-between;">
        <strong>${esc(c.candidate)}</strong>
        <span class="pill purple">${c.shared_targets} targets</span>
      </div>
      <div class="small" style="margin-top:4px;">Via: ${esc((c.bridge_drugs || []).slice(0,3).join(", "))}</div>
    </div>
  `).join("") || `<div class="small">No candidates found.</div>`;

  const c8 = (cq8.candidates || []).map(c => `
    <div class="list-item">
      <div style="display:flex; justify-content:space-between;">
        <strong>${esc(c.candidate)}</strong>
        <span class="pill safe">${c.shared_targets} targets &bull; 0 DDI</span>
      </div>
      <div class="small" style="margin-top:4px;">Via: ${esc((c.bridge_drugs || []).slice(0,3).join(", "))}</div>
    </div>
  `).join("") || `<div class="small">No regimen-safe candidates found.</div>`;

  document.getElementById("repurpose-panel").innerHTML = `
    <div class="split">
      <div><div class="small" style="margin-bottom:6px;"><strong>CQ7 Unfiltered (${esc(disease)})</strong></div>${c7}</div>
      <div><div class="small" style="margin-bottom:6px;"><strong>CQ8 Safe for Regimen</strong></div>${c8}</div>
    </div>
  `;

  const c6 = ((resp.cq6 || {}).matches || []).map(m => `
    <div class="list-item">
      <div style="display:flex; justify-content:space-between;">
        <strong>${esc(target_drug)} &harr; ${esc(m.peer_drug)}</strong>
        <span class="pill purple">${m.shared_targets} shared targets</span>
      </div>
      <div class="small">${esc((m.target_ids || []).slice(0,4).join(", "))}</div>
    </div>
  `).join("");
  const c9 = ((resp.cq9 || {}).collisions || []).map(e => `
    <div class="list-item">
      <strong>${esc(e.drug_a)} + ${esc(e.drug_b)}</strong>
      <span class="pill warn">${e.shared_enzymes} shared enzymes (${esc((e.enzyme_ids || []).slice(0,4).join(", "))})</span>
    </div>
  `).join("");
  document.getElementById("enzyme-target-panel").innerHTML =
    `<div class="small" style="margin-bottom:6px;"><strong>CQ6 Cross-Class Shared Targets (${esc(target_drug)}):</strong></div>${c6 || '<div class="small">None</div>'}` +
    `<div class="small" style="margin:10px 0 6px;"><strong>CQ9 Shared Metabolic Enzymes in Regimen:</strong></div>${c9 || '<div class="small">No shared-enzyme DDI pairs in this regimen.</div>'}`;
}

/* ---------- TAB 6: TRACE & CYPHER ---------- */
function setCypher(c) {
  document.getElementById("cypher-input").value = c;
  runCypher();
}

async function runCypher() {
  const cypher = document.getElementById("cypher-input").value;
  const resp = await (await fetch("/api/cypher", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({cypher}),
  })).json();
  document.getElementById("cypher-output").textContent = JSON.stringify(resp.result, null, 2);
  appendTrace(resp.trace);
}

function renderTraceTabs(activeIdx) {
  document.getElementById("trace-count-tag").textContent = `${LAST_TRACE.length} calls`;
  const tabs = document.getElementById("trace-tabs");
  if (!LAST_TRACE.length) { tabs.innerHTML = ""; return; }
  const idx = Math.max(0, Math.min(activeIdx, LAST_TRACE.length - 1));
  tabs.innerHTML = LAST_TRACE.map((t, i) => `
    <button class="tab ${i === idx ? 'active' : ''}" onclick="renderTraceTabs(${i})">
      #${i+1} ${esc(t.tool)} (${t.elapsed_ms}ms)
    </button>
  `).join("");
  document.getElementById("trace-json").textContent = JSON.stringify(LAST_TRACE[idx], null, 2);
}

init();
</script>
</body>
</html>
"""


def make_handler(bridge: MCPStdioBridge, db_path: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return  # keep console clean during video recording

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/" or self.path.startswith("/?"):
                body = HTML_PAGE.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/meta":
                size_mb = round(db_path.stat().st_size / (1024 * 1024), 2) if db_path.exists() else 0.0
                self._send_json(
                    {
                        "db_name": db_path.name,
                        "db_size_mb": size_mb,
                        "tools": bridge.tools,
                        "presets": PRESETS,
                        "gemini_configured": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
                        "gemini_model": os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL,
                    }
                )
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            try:
                data = self._read_json()
                if self.path == "/api/audit":
                    drugs = [str(x) for x in data.get("drugs", [])]
                    foods = [str(x) for x in data.get("foods", [])]
                    disease = str(data.get("disease") or "").strip()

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
                        t_cq7 = bridge.call_tool(
                            "find_shared_target_repurposing",
                            {"disease_query": disease, "limit": 5},
                        )
                        t_cq8 = bridge.call_tool(
                            "find_shared_target_repurposing",
                            {"disease_query": disease, "safe_for_regimen": drugs, "limit": 5},
                        )
                        cq7_result = t_cq7["result"]
                        cq8_result = t_cq8["result"]
                        trace.extend([t_cq7, t_cq8])

                    self._send_json(
                        {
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
                    )
                    return

                if self.path == "/api/substitute":
                    t_cq4 = bridge.call_tool(
                        "find_conflict_free_alternatives",
                        {
                            "target_drug": str(data.get("target_drug", "")),
                            "remaining_drugs": [str(x) for x in data.get("remaining_drugs", [])],
                            "limit": 10,
                        },
                    )
                    self._send_json({"cq4": t_cq4["result"], "trace": t_cq4})
                    return

                if self.path == "/api/dietary":
                    drugs = [str(x) for x in data.get("drugs", [])]
                    foods = [str(x) for x in data.get("foods", [])]
                    t_cq5 = bridge.call_tool(
                        "audit_dietary_conflicts",
                        {"drugs": drugs, "foods_or_supplements": foods or None, "limit": 50},
                    )
                    self._send_json({"cq5": t_cq5["result"], "trace": t_cq5})
                    return

                if self.path == "/api/repurpose":
                    disease = str(data.get("disease") or "").strip()
                    regimen = [str(x) for x in data.get("regimen", [])]
                    target_drug = str(data.get("target_drug") or "").strip()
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
                    self._send_json({"cq6": cq6_res, "cq7": cq7_res, "cq8": cq8_res, "cq9": cq9_res, "trace": trace})
                    return

                if self.path == "/api/cypher":
                    t_cyp = bridge.call_tool(
                        "run_readonly_cypher",
                        {"cypher": str(data.get("cypher", "")), "limit": 25},
                    )
                    self._send_json({"result": t_cyp["result"], "trace": t_cyp})
                    return

                if self.path == "/api/chat":
                    message = str(data.get("message") or "").strip()
                    if not message:
                        self._send_json({"error": "Message cannot be empty."}, status=HTTPStatus.BAD_REQUEST)
                        return
                    api_key = str(data.get("api_key") or os.environ.get("GEMINI_API_KEY") or "").strip()
                    if not api_key:
                        self._send_json(
                            {"error": "GEMINI_API_KEY is not set. Add it to .env or paste an AI Studio key in the optional box."},
                            status=HTTPStatus.BAD_REQUEST,
                        )
                        return
                    model = str(data.get("model") or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
                    history = list(data.get("history") or [])
                    chat_res = run_gemini_chat(message=message, history=history, bridge=bridge, api_key=api_key, model=model)
                    self._send_json(chat_res)
                    return

                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    return Handler


def main() -> None:
    load_dotenv(ROOT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Run local offline Relate + MCP demo web app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db-path", default=str(DEFAULT_DB_PATH))
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser tab")
    args = parser.parse_args()

    db_path = Path(args.db_path)
    bridge = MCPStdioBridge(MCP_SERVER_PATH, db_path)
    bridge.start()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(bridge, db_path))
    url = f"http://{args.host}:{args.port}"
    print(f"Relate + MCP Offline Demo running at {url} (db={db_path}, tools={len(bridge.tools)})")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down demo server...")
    finally:
        server.server_close()
        bridge.stop()


if __name__ == "__main__":
    main()

