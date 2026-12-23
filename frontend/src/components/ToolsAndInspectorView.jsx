import React, { useState } from "react";
import { api } from "../api";

export default function ToolsAndInspectorView({ traceLog, onAppendTrace, onInspectDrug }) {
  const [subtab, setSubtab] = useState("tools");
  const [drugA, setDrugA] = useState("Metformin");
  const [drugB, setDrugB] = useState("Lisinopril");
  const [mechRes, setMechRes] = useState(null);

  const [targetDrug, setTargetDrug] = useState("Amiodarone");
  const [remDrugs, setRemDrugs] = useState("Warfarin, Aspirin, Simvastatin, Omeprazole");
  const [subRes, setSubRes] = useState(null);

  const [cypher, setCypher] = useState(
    "MATCH (d:Drug) WHERE d.status = 'approved' RETURN d.name AS drug, d.degree AS degree ORDER BY degree DESC"
  );
  const [cypherOut, setCypherOut] = useState(null);
  const [gwHealth, setGwHealth] = useState(null);
  const [activeTraceIdx, setActiveTraceIdx] = useState(0);

  async function runMech() {
    const r = await api.mechanistic({ drug_a: drugA, drug_b: drugB });
    if (r.trace) onAppendTrace(r.trace);
    setMechRes(r.mechanistic);
  }

  async function runSub() {
    const r = await api.substitute({
      target_drug: targetDrug,
      remaining_drugs: remDrugs.split(",").map((s) => s.trim()).filter(Boolean),
    });
    if (r.trace) onAppendTrace(r.trace);
    setSubRes(r.cq4);
  }

  async function runCypher() {
    const r = await api.cypher(cypher);
    if (r.trace) onAppendTrace(r.trace);
    setCypherOut(r.result);
  }

  async function checkGw() {
    try {
      const r = await api.gatewayHealth();
      setGwHealth(r);
    } catch (e) {
      setGwHealth({ ok: false, error: e.message });
    }
  }

  return (
    <div>
      <div className="card" style={{ marginBottom: 14, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <div className="seg-tabs">
          <button className={`seg-tab ${subtab === "tools" ? "active" : ""}`} onClick={() => setSubtab("tools")}>
            Pharmacology Sandbox
          </button>
          <button className={`seg-tab ${subtab === "mcp" ? "active" : ""}`} onClick={() => setSubtab("mcp")}>
            MCP Trace &amp; Cypher Console ({traceLog.length})
          </button>
        </div>
        <a href="/docs" target="_blank" rel="noreferrer" className="btn btn-sm">
          OpenAPI /docs
        </a>
      </div>

      {subtab === "tools" ? (
        <div className="grid-2">
          <div className="card">
            <div className="card-header">
              <h3 className="card-title">Hidden Risk Checker (Unrecorded Pair Scorer)</h3>
              <span className="tag tag-blue">ML Non-DDI Scorer</span>
            </div>
            <div className="grid-2">
              <div className="field">
                <label>Drug A</label>
                <input type="text" value={drugA} onChange={(e) => setDrugA(e.target.value)} />
              </div>
              <div className="field">
                <label>Drug B</label>
                <input type="text" value={drugB} onChange={(e) => setDrugB(e.target.value)} />
              </div>
            </div>
            <button className="btn btn-primary" onClick={runMech}>Check Biological Overlap</button>
            {mechRes && (
              <div className="row-box" style={{ marginTop: 10 }}>
                <span className={`tag ${mechRes.verdict === "UNRECORDED_MECHANISTICALLY_DISTINCT" ? "tag-safe" : "tag-danger"}`}>
                  {mechRes.verdict} (p={mechRes.mechanistic_risk_probability})
                </span>
                <div className="muted" style={{ marginTop: 4 }}>{mechRes.explanation}</div>
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-header">
              <h3 className="card-title">Single-Drug Class Replacement (CQ4)</h3>
              <span className="tag tag-purple">Same-Class Filter</span>
            </div>
            <div className="field">
              <label>Drug to Replace</label>
              <input type="text" value={targetDrug} onChange={(e) => setTargetDrug(e.target.value)} />
            </div>
            <div className="field">
              <label>Remaining Regimen</label>
              <input type="text" value={remDrugs} onChange={(e) => setRemDrugs(e.target.value)} />
            </div>
            <button className="btn btn-primary" onClick={runSub}>Find Zero-Conflict Peers</button>
            {subRes && (
              <div style={{ marginTop: 10, maxHeight: 220, overflowY: "auto" }}>
                {(subRes.zero_conflict_substitutes || subRes.lowest_conflict_fallback || []).map((s) => (
                  <div key={s.substitute} className="row-box" style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <div>
                      <strong>{s.substitute}</strong>
                      <div className="muted">{(s.shared_categories || []).join(", ")}</div>
                    </div>
                    <button className="btn btn-sm" onClick={() => onInspectDrug(s.substitute)}>View Graph</button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="grid-12">
          <div className="card col-7">
            <div className="card-header">
              <h3 className="card-title">Live MCP stdio Trace</h3>
            </div>
            {traceLog.length > 0 && (
              <div style={{ display: "flex", flexWrap: "wrap", gap: 4, marginBottom: 10 }}>
                {traceLog.map((t, i) => (
                  <button
                    key={i}
                    className={`btn btn-sm ${i === activeTraceIdx ? "btn-primary" : ""}`}
                    onClick={() => setActiveTraceIdx(i)}
                  >
                    #{i + 1} {t.tool} ({t.elapsed_ms}ms)
                  </button>
                ))}
              </div>
            )}
            <pre className="code-box">
              {traceLog.length ? JSON.stringify(traceLog[Math.min(activeTraceIdx, traceLog.length - 1)], null, 2) : "Run any action to inspect MCP tool calls."}
            </pre>
          </div>
          <div className="card col-5">
            <div className="card-header">
              <h3 className="card-title">Read-Only Cypher &amp; Gateway</h3>
              <button className="btn btn-sm" onClick={checkGw}>Check /health</button>
            </div>
            {gwHealth && (
              <div className={`tag ${gwHealth.ok ? "tag-safe" : "tag-danger"}`} style={{ marginBottom: 8 }}>
                {gwHealth.ok ? `Gateway OK (${gwHealth.url})` : `Error: ${gwHealth.error}`}
              </div>
            )}
            <div className="field">
              <label>Cypher Query (read-only)</label>
              <input type="text" value={cypher} onChange={(e) => setCypher(e.target.value)} />
            </div>
            <button className="btn btn-primary" style={{ marginBottom: 10 }} onClick={runCypher}>Execute</button>
            <pre className="code-box">{cypherOut ? JSON.stringify(cypherOut, null, 2) : "Ready."}</pre>
          </div>
        </div>
      )}
    </div>
  );
}

