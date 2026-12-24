import React, { useEffect, useState } from "react";
import { AlertTriangle, ArrowLeft, ExternalLink, Maximize2, MessageSquare, Plus, Send, Sparkles, X } from "lucide-react";
import { api } from "../api";
import InteractiveGraphCanvas from "./InteractiveGraphCanvas";
import MarkdownMessage from "./MarkdownMessage";

function splitCsv(val) {
  return val.split(",").map((s) => s.trim()).filter(Boolean);
}

function FormularyBadge({ item }) {
  if (!item) return null;
  if (item.formulary_country === "US") {
    if (!item.formulary_available) {
      return <span className="tag tag-warn">US FDA: Not marketed</span>;
    }
    const samples = (item.formulary_samples || []).slice(0, 2);
    return (
      <div style={{ marginTop: 4 }}>
        <span className="tag tag-safe">
          US FDA ({item.formulary_marketing_statuses || "Rx/OTC"}): {item.formulary_product_count} products
        </span>
        {samples.map((s, i) => (
          <div key={i} className="muted" style={{ marginTop: 2 }}>
            {s.formatted_summary || s.product_name}
          </div>
        ))}
      </div>
    );
  }
  if (!item.k24_available) {
    return <span className="tag tag-warn">K24 Indonesia: Not stocked</span>;
  }
  const samples = (item.k24_samples || []).slice(0, 2);
  return (
    <div style={{ marginTop: 4 }}>
      <span className="tag tag-safe">
        K24 Indonesia: {item.k24_product_count} products
        {item.k24_lowest_price_idr ? ` (from Rp ${Number(item.k24_lowest_price_idr).toLocaleString("id-ID")})` : ""}
      </span>
      {samples.map((s, i) => (
        <div key={i} className="muted" style={{ marginTop: 2 }}>
          {s.formatted_summary || s.product_name}
        </div>
      ))}
    </div>
  );
}

export default function PatientWorkspaceView({
  doctor,
  patients,
  activePatientId,
  country,
  meta,
  onSelectPatient,
  onCountryChange,
  onOpenNewPatient,
  onBackPatients,
  onGoPrescribe,
  onInspectDrug,
  onAppendTrace,
  onDashboardChanged,
}) {
  const [graph, setGraph] = useState(null);
  const [optimization, setOptimization] = useState(null);
  const [optLoading, setOptLoading] = useState(false);
  const [centerSubtab, setCenterSubtab] = useState("conflicts");
  const [convs, setConvs] = useState([]);
  const [dietFlags, setDietFlags] = useState([]);
  const [selectedGraphItem, setSelectedGraphItem] = useState(null);

  // Chat State
  const [model, setModel] = useState(() =>
    meta?.gateway_configured && meta?.gateway_model ? `gateway:${meta.gateway_model}` : meta?.gemini_model || "gemini-2.5-flash"
  );
  const [apiKey, setApiKey] = useState("");
  const [chatHistory, setChatHistory] = useState([]);
  const [chatLog, setChatLog] = useState([]);
  const [chatInput, setChatInput] = useState("");
  const [chatLoading, setChatLoading] = useState(false);
  const [expandedNote, setExpandedNote] = useState(null);

  useEffect(() => {
    if (meta?.gateway_configured && meta?.gateway_model && !model.startsWith("gateway:")) {
      setModel(`gateway:${meta.gateway_model}`);
    }
  }, [meta]);

  async function loadPatient(pid, preserveOpt = false) {
    if (!pid) {
      setGraph(null);
      return;
    }
    if (!preserveOpt) {
      setOptimization(null);
      setSelectedGraphItem(null);
    }
    const resp = await api.patientGraph(pid);
    if (resp.trace) onAppendTrace(resp.trace);
    const g = resp.graph;
    setGraph(g);

    const names = (g?.patient?.active_drugs || []).map((d) => d.name);
    if (names.length >= 2) {
      api.audit({ drugs: names }).then((r) => setConvs(r.cq2?.convergences || [])).catch(() => setConvs([]));
    } else {
      setConvs([]);
    }
    if (names.length >= 1) {
      api.dietary({ drugs: names, foods: ["Grapefruit", "Alcohol", "St. John's Wort", "Vitamin K", "Potassium"] })
        .then((r) => setDietFlags(r.cq5?.dietary_flags || []))
        .catch(() => setDietFlags([]));
    } else {
      setDietFlags([]);
    }
  }

  useEffect(() => {
    setChatHistory([]);
    setChatLog([]);
    if (activePatientId) loadPatient(activePatientId);
  }, [activePatientId]);

  async function removeMed(drugName) {
    if (!activePatientId) return;
    const stopReason = window.prompt(
      `Discontinue ${drugName}? Optional stop reason (e.g., "completed course", "bleeding intolerance", or "hypersensitivity rash"):`,
      "completed course"
    );
    if (stopReason === null) return;
    const resp = await api.updatePatientState(activePatientId, {
      remove_drugs: [{ name: drugName, stop_reason: stopReason.trim() }],
    });
    if (resp.trace) onAppendTrace(resp.trace);
    setOptimization(null);
    await loadPatient(activePatientId);
    onDashboardChanged();
  }

  async function runOptimize(targetCountry = country) {
    if (!activePatientId) return;
    setOptLoading(true);
    try {
      const resp = await api.optimizePatient(activePatientId, targetCountry);
      if (resp.trace) onAppendTrace(resp.trace);
      setOptimization(resp.optimization);
      await loadPatient(activePatientId, true);
    } finally {
      setOptLoading(false);
    }
  }

  async function applySwap(swaps) {
    if (!activePatientId || !swaps?.length) return;
    const resp = await api.updatePatientState(activePatientId, {
      remove_drugs: swaps.map((s) => ({
        name: s.from_drug,
        outcome: "switched",
        stop_reason: s.reason || `Swapped to ${s.to_drug}`,
      })),
      add_drugs: swaps.map((s) => ({ name: s.to_drug, reason: `Swapped from ${s.from_drug}: ${s.reason}` })),
      turn: chatHistory.length + 1,
    });
    if (resp.trace) onAppendTrace(resp.trace);
    await loadPatient(activePatientId);
    await runOptimize(country);
    onDashboardChanged();
  }

  async function sendChat(textOverride) {
    const msg = (textOverride ?? chatInput).trim();
    if (!msg || !activePatientId) return;
    if (!textOverride) setChatInput("");
    setChatLog((prev) => [...prev, { role: "user", text: msg }]);
    setChatLoading(true);
    try {
      const resp = await api.chat({
        message: msg,
        history: chatHistory,
        patient_id: activePatientId,
        country,
        api_key: apiKey.trim() || null,
        model,
      });
      if (resp.trace?.length) onAppendTrace(resp.trace);
      setChatHistory(resp.history || []);
      setChatLog((prev) => [
        ...prev,
        {
          role: "bot",
          text: resp.reply,
          tools: (resp.trace || []).map((t) => t.tool),
          referenced_drugs: resp.referenced_drugs || [],
        },
      ]);
      if (resp.patient_graph) {
        await loadPatient(activePatientId, true);
        onDashboardChanged();
      }
    } catch (err) {
      setChatLog((prev) => [...prev, { role: "bot", text: `Error: ${err.message}` }]);
    } finally {
      setChatLoading(false);
    }
  }

  const p = graph?.patient || {};
  const conflicts = graph?.conflicts || [];
  const paretoSwaps = optimization?.pareto_plans?.length
    ? optimization.pareto_plans[optimization.pareto_plans.length - 1]?.swaps || []
    : [];

  return (
    <div>
      <div className="card" style={{ marginBottom: 14, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", flex: 1 }}>
          <button className="btn btn-sm" onClick={onBackPatients}>
            <ArrowLeft size={13} /> Patients
          </button>
          <select
            style={{ maxWidth: 320 }}
            value={activePatientId || ""}
            onChange={(e) => onSelectPatient(e.target.value)}
          >
            {!patients.length && <option value="">-- No patients yet --</option>}
            {patients.map((pt) => (
              <option key={pt.patient_id} value={pt.patient_id}>
                {pt.display_name} ({pt.active_drug_count} meds{pt.egfr != null ? `, eGFR ${pt.egfr}` : ""})
              </option>
            ))}
          </select>
          <button className="btn btn-sm btn-primary" onClick={onOpenNewPatient}>
            <Plus size={13} /> New Patient
          </button>
        </div>
        <div className="muted">
          1. Prescribe &amp; diagnose &rarr; 2. Inspect graph &rarr; 3. Review alternatives or ask AI
        </div>
      </div>

      {!graph ? (
        <div className="card muted">Select or register a patient to open their clinical workspace.</div>
      ) : (
        <div className="workspace-grid">
          {/* LEFT PANE: CHART & PRESCRIBING */}
          <div className="card">
            <div className="card-header">
              <div>
                <h3 className="card-title">{p.display_name}</h3>
                <div className="muted mono num">
                  {p.patient_id} · Age {p.age ?? "N/A"} · eGFR {p.egfr ?? "N/A"}
                </div>
              </div>
              <span className={`tag ${conflicts.length ? "tag-danger" : "tag-safe"}`}>
                {conflicts.length} DDIs
              </span>
            </div>

            <div style={{ marginBottom: 10 }}>
              <div className="muted" style={{ marginBottom: 4 }}>Active Medications (click to inspect graph)</div>
              {(p.active_drugs || []).length ? (
                <div style={{ display: "grid", gap: 5 }}>
                  {p.active_drugs.map((d) => (
                    <div key={d.norm_name} className="row-box" style={{ marginBottom: 0, padding: "6px 9px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                        <button
                          type="button"
                          style={{ background: "none", border: "none", padding: 0, color: "var(--primary)", fontWeight: 600, cursor: "pointer", fontSize: 12.5, display: "flex", alignItems: "center", gap: 4 }}
                          onClick={() => onInspectDrug(d.name)}
                        >
                          {d.name} <ExternalLink size={11} />
                        </button>
                        <button
                          type="button"
                          style={{ background: "none", border: "none", cursor: "pointer", color: "var(--muted)", padding: 0 }}
                          onClick={() => removeMed(d.name)}
                          title="Remove medication"
                        >
                          <X size={13} />
                        </button>
                      </div>
                      {d.reason && <div className="muted" style={{ fontStyle: "italic", marginTop: 2 }}>Reason: {d.reason}</div>}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="muted">No active medications.</div>
              )}
            </div>

            <div style={{ marginBottom: 10 }}>
              <div className="muted" style={{ marginBottom: 4 }}>Past Medications &amp; Washout</div>
              {(p.past_drugs || []).length ? (
                <div style={{ display: "grid", gap: 4 }}>
                  {p.past_drugs.slice(0, 5).map((pm) => (
                    <div key={pm.episode_id || `${pm.norm_name}-${pm.stopped_at}`} className="row-box" style={{ marginBottom: 0, padding: "5px 8px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                        <span style={{ fontWeight: 600, fontSize: 12 }}>{pm.name}</span>
                        <span className={`tag ${pm.in_washout ? "tag-warn" : ""}`}>
                          {pm.in_washout ? `Washout ${pm.washout_remaining_days}d` : (pm.outcome || "completed")}
                        </span>
                      </div>
                      {pm.stop_reason && <div className="muted" style={{ fontSize: 11, marginTop: 2 }}>Stopped: {pm.stop_reason}</div>}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="muted">No past medications.</div>
              )}
            </div>

            <div style={{ marginBottom: 10 }}>
              <div className="muted" style={{ marginBottom: 4 }}>Diagnoses</div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                {(p.conditions || []).length
                  ? p.conditions.map((c) => <span key={c.norm_name} className="tag tag-purple">{c.name}</span>)
                  : <span className="muted">None</span>}
              </div>
            </div>

            <div className="grid-2" style={{ marginBottom: 12 }}>
              <div>
                <div className="muted" style={{ marginBottom: 3 }}>Past ADEs</div>
                {(p.prior_adverse_effects || []).length
                  ? p.prior_adverse_effects.map((e) => <span key={e.name} className="tag tag-warn">{e.name}</span>)
                  : <span className="muted">None</span>}
              </div>
              <div>
                <div className="muted" style={{ marginBottom: 3 }}>Allergies</div>
                {(p.allergies || []).length
                  ? p.allergies.map((a) => <span key={a.norm_name} className="tag tag-danger">{a.name}</span>)
                  : <span className="muted">None</span>}
              </div>
            </div>

            <div style={{ borderTop: "1px solid var(--border)", paddingTop: 12 }}>
              <button type="button" className="btn btn-primary" style={{ width: "100%" }} onClick={onGoPrescribe}>
                <Plus size={14} /> Prescribe Medicine / Add Diagnosis
              </button>
              <div className="muted" style={{ marginTop: 6 }}>
                Opens the dedicated charting form to add medications, prescribing rationale, or diagnoses.
              </div>
            </div>
          </div>

          {/* CENTER PANE: INTERACTIVE PATIENT GRAPH */}
          <div className="card">
            <div className="card-header">
              <h3 className="card-title">Patient Clinical &amp; Risk Graph</h3>
              <span className="tag">
                {conflicts.filter((c) => c.effective_severity === "Contraindicated (Patient-Escalated)").length} escalated
              </span>
            </div>

            <InteractiveGraphCanvas
              graphKey={`${p.patient_id}:${(graph.nodes || []).length}:${(graph.edges || []).length}:${paretoSwaps.length}`}
              nodes={graph.nodes || []}
              edges={graph.edges || []}
              paretoSwaps={paretoSwaps}
              conflicts={conflicts}
              height={410}
              selectedId={selectedGraphItem?.id}
              onSelectItem={setSelectedGraphItem}
            />

            <div className="row-box" style={{ marginTop: 10, marginBottom: 12 }}>
              {!selectedGraphItem ? (
                <div className="muted">
                  Click any node or link above to inspect DrugBank IDs, prescribing reasoning, or open that medicine's full knowledge graph.
                </div>
              ) : selectedGraphItem.kind === "node" ? (
                <div>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                    <strong>{selectedGraphItem.data.label}</strong>
                    <span className="tag">{selectedGraphItem.data.kind}</span>
                  </div>
                  {(selectedGraphItem.data.kind === "DrugRef" ||
                    selectedGraphItem.data.kind === "SwapCandidate" ||
                    selectedGraphItem.data.kind === "PastDrugRef" ||
                    selectedGraphItem.data.kind === "WashoutDrugRef") && (
                    <div style={{ marginTop: 6, display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                      {selectedGraphItem.data.meta?.reason && (
                        <span className="muted">Reason: <strong>{selectedGraphItem.data.meta.reason}</strong></span>
                      )}
                      {selectedGraphItem.data.meta?.stop_reason && (
                        <span className="muted">Stop Reason: <strong>{selectedGraphItem.data.meta.stop_reason}</strong></span>
                      )}
                      {selectedGraphItem.data.meta?.in_washout && (
                        <span className="tag tag-warn">
                          Active Washout ({selectedGraphItem.data.meta.washout_remaining_days}d of {selectedGraphItem.data.meta.washout_days}d left)
                        </span>
                      )}
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => onInspectDrug(selectedGraphItem.data.meta?.to_drug || selectedGraphItem.data.label)}
                      >
                        <ExternalLink size={12} /> View Medicine &amp; Connected Graph
                      </button>
                    </div>
                  )}
                  {selectedGraphItem.data.kind === "Patient" && (
                    <div className="muted">Age {selectedGraphItem.data.meta?.age ?? "N/A"} · eGFR {selectedGraphItem.data.meta?.egfr ?? "N/A"}</div>
                  )}
                </div>
              ) : selectedGraphItem.kind === "swap" ? (
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                  <div>
                    <strong>{selectedGraphItem.data.from_drug} &rarr; {selectedGraphItem.data.to_drug}</strong>
                    <div className="muted">{selectedGraphItem.data.reason}</div>
                  </div>
                  <div style={{ display: "flex", gap: 6 }}>
                    <button className="btn btn-sm" onClick={() => onInspectDrug(selectedGraphItem.data.to_drug)}>
                      Inspect {selectedGraphItem.data.to_drug}
                    </button>
                    <button className="btn btn-sm btn-primary" onClick={() => applySwap([selectedGraphItem.data])}>
                      Apply Swap
                    </button>
                  </div>
                </div>
              ) : (
                <div>
                  <strong>{selectedGraphItem.data.type}: {selectedGraphItem.data.label}</strong>
                  {selectedGraphItem.data.meta?.reason && (
                    <div className="muted">Prescribing Reasoning: <strong>{selectedGraphItem.data.meta.reason}</strong></div>
                  )}
                  {selectedGraphItem.data.meta?.description && (
                    <div className="muted" style={{ marginTop: 3 }}>{selectedGraphItem.data.meta.description}</div>
                  )}
                </div>
              )}
            </div>

            <div className="seg-tabs" style={{ marginBottom: 10 }}>
              <button className={`seg-tab ${centerSubtab === "conflicts" ? "active" : ""}`} onClick={() => setCenterSubtab("conflicts")}>
                Interactions ({conflicts.length})
              </button>
              <button className={`seg-tab ${centerSubtab === "convergence" ? "active" : ""}`} onClick={() => setCenterSubtab("convergence")}>
                Toxicity Convergence ({convs.length})
              </button>
              <button className={`seg-tab ${centerSubtab === "dietary" ? "active" : ""}`} onClick={() => setCenterSubtab("dietary")}>
                Food &amp; Herbs ({dietFlags.length})
              </button>
            </div>

            <div style={{ maxHeight: 240, overflowY: "auto" }}>
              {centerSubtab === "conflicts" &&
                (conflicts.length ? (
                  conflicts.map((c, idx) => (
                    <div key={idx} className="row-box">
                      <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                        <strong>{c.drug_a} + {c.drug_b}</strong>
                        <span className={`tag ${c.effective_severity.includes("Contraindicated") || c.severity === "Major" ? "tag-danger" : "tag-warn"}`}>
                          {c.effective_severity}
                        </span>
                      </div>
                      <div className="muted" style={{ marginTop: 4 }}>{c.description}</div>
                    </div>
                  ))
                ) : (
                  <div className="muted">No pairwise DDI conflicts detected.</div>
                ))}

              {centerSubtab === "convergence" &&
                (convs.length ? (
                  convs.map((c, idx) => (
                    <div key={idx} className="row-box">
                      <div style={{ display: "flex", justifyContent: "space-between" }}>
                        <strong>{c.adverse_effect}</strong>
                        <span className="tag tag-danger">{c.pair_count} pairs</span>
                      </div>
                      <div className="muted" style={{ marginTop: 3 }}>{(c.pairs || []).join(" · ")}</div>
                    </div>
                  ))
                ) : (
                  <div className="muted">No side effects converged across 2+ pairs.</div>
                ))}

              {centerSubtab === "dietary" &&
                (dietFlags.length ? (
                  dietFlags.map((f, idx) => (
                    <div key={idx} className="row-box">
                      <div>
                        <strong>{f.drug}</strong> + <span className="tag tag-warn">{f.food_or_supplement}</span>
                      </div>
                      <div className="muted" style={{ marginTop: 3 }}>{f.description}</div>
                    </div>
                  ))
                ) : (
                  <div className="muted">No common dietary conflicts detected.</div>
                ))}
            </div>
          </div>

          {/* RIGHT PANE: FORMULARY ALTERNATIVES + TALK TO PATIENT GRAPH */}
          <div className="card">
            <div className="card-header">
              <h3 className="card-title">Safer Alternatives</h3>
              <button className="btn btn-sm btn-primary" disabled={optLoading} onClick={() => runOptimize(country)}>
                <Sparkles size={13} /> {optLoading ? "Optimizing..." : "Find Safer Swaps"}
              </button>
            </div>
            <div className="field">
              <label>Current Country Formulary</label>
              <select
                value={country}
                onChange={(e) => {
                  onCountryChange(e.target.value);
                  if (optimization) runOptimize(e.target.value);
                }}
              >
                <option value="ID">Indonesia (Apotek K24 Catalog)</option>
                <option value="US">United States (openFDA Drugs@FDA)</option>
                <option value="GLOBAL">Global (No Country Filter)</option>
              </select>
            </div>

            {optimization?.unavailable_in_country?.length > 0 && (
              <div className="tag tag-danger" style={{ display: "flex", padding: "6px 10px", borderRadius: 8, marginBottom: 8 }}>
                <AlertTriangle size={14} /> Not marketed in {optimization.country}:{" "}
                {optimization.unavailable_in_country.map((x) => x.name).join(", ")}
              </div>
            )}

            {!optimization ? (
              <div className="row-box muted">
                Click <strong>Find Safer Swaps</strong> to compute Pareto-optimal substitutes available in {country}.
              </div>
            ) : (
              <div style={{ marginBottom: 12 }}>
                {(optimization.pareto_plans || []).map((plan, idx) => (
                  <div key={idx} className="row-box">
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                      <span className="tag tag-safe">
                        {plan.budget_label === "max_1_swap" ? "1-Swap Plan" : plan.budget_label === "max_2_swap" ? "2-Swap Plan" : "Optimal"} (-{plan.risk_reduction_pct}%)
                      </span>
                      {plan.swaps_used > 0 && (
                        <button className="btn btn-sm" onClick={() => applySwap(plan.swaps)}>
                          Apply Swap
                        </button>
                      )}
                    </div>
                    {(plan.swaps || []).map((s, si) => (
                      <div key={si} style={{ marginTop: 8, paddingTop: 6, borderTop: "1px solid var(--border)" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                          <strong>{s.from_drug} &rarr; {s.to_drug}</strong>
                          <button className="btn btn-sm" onClick={() => onInspectDrug(s.to_drug)}>
                            Details &amp; Graph
                          </button>
                        </div>
                        <div className="muted" style={{ marginTop: 2 }}>{s.reason}</div>
                        <FormularyBadge item={s} />
                      </div>
                    ))}
                  </div>
                ))}
              </div>
            )}

            <div style={{ borderTop: "1px solid var(--border)", paddingTop: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 6, gap: 6 }}>
                <span style={{ fontWeight: 600, fontSize: 13, display: "flex", alignItems: "center", gap: 5 }}>
                  <MessageSquare size={14} /> Talk to Patient Graph
                </span>
                <select value={model} onChange={(e) => setModel(e.target.value)} style={{ width: 185, padding: "4px 6px", fontSize: 11.5 }}>
                  {meta?.gateway_configured && meta?.gateway_model && (
                    <option value={`gateway:${meta.gateway_model}`}>Gateway: {meta.gateway_model}</option>
                  )}
                  <option value="gemini-2.5-flash">gemini-2.5-flash</option>
                  <option value="gemini-2.5-flash-lite">gemini-2.5-flash-lite</option>
                </select>
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", gap: 5, marginBottom: 8 }}>
                {[
                  ["Explain Patient Risks", "Explain this patient's diagnoses, active medicines, and top interaction risks."],
                  ["Local Alternatives", "Suggest safer locally available alternatives for this patient and explain why."],
                  ["Food & Herbs", "What foods or supplements should this patient avoid?"],
                ].map(([lbl, prompt]) => (
                  <button key={lbl} type="button" className="btn btn-sm" onClick={() => sendChat(prompt)}>
                    {lbl}
                  </button>
                ))}
              </div>

              <div className="chat-box">
                {!chatLog.length && (
                  <div className="muted">
                    Ask about the patient's diagnoses, why medicines interact, or request local alternatives. Referenced drugs become clickable graph buttons.
                  </div>
                )}
                {chatLog.map((m, idx) => (
                  <div key={idx} className={`chat-msg ${m.role}`}>
                    {m.role === "bot" && (
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 6 }}>
                        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                          {(m.tools || []).map((t, ti) => (
                            <span key={ti} className="tag mono">{t}</span>
                          ))}
                        </div>
                        <button
                          type="button"
                          className="btn btn-sm"
                          style={{ padding: "2px 6px", fontSize: 11 }}
                          onClick={() => setExpandedNote(m)}
                          title="Expand clinical summary"
                        >
                          <Maximize2 size={11} /> Expand
                        </button>
                      </div>
                    )}
                    {m.role === "bot" ? (
                      <MarkdownMessage content={m.text} />
                    ) : (
                      <div className="chat-text">{m.text}</div>
                    )}
                    {m.referenced_drugs?.length > 0 && (
                      <div style={{ marginTop: 8, paddingTop: 6, borderTop: "1px solid var(--border)", display: "flex", flexWrap: "wrap", gap: 4, alignItems: "center" }}>
                        <span className="muted">Inspect referenced medicine:</span>
                        {m.referenced_drugs.map((dn) => (
                          <button key={dn} type="button" className="tag tag-blue tag-btn" onClick={() => onInspectDrug(dn)}>
                            {dn} · Graph
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>

              <div style={{ display: "flex", gap: 6 }}>
                <input
                  type="text"
                  value={chatInput}
                  onChange={(e) => setChatInput(e.target.value)}
                  onKeyDown={(e) => { if (e.key === "Enter") sendChat(); }}
                  placeholder="Ask about this patient or add a med..."
                />
                {!meta?.gemini_configured && !model.startsWith("gateway:") && (
                  <input
                    type="password"
                    style={{ width: 115 }}
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="Gemini Key"
                  />
                )}
                <button className="btn btn-primary" disabled={chatLoading} onClick={() => sendChat()}>
                  <Send size={13} />
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {expandedNote && (
        <div className="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) setExpandedNote(null); }}>
          <div className="modal-panel wide" style={{ maxWidth: 780 }}>
            <div className="card-header">
              <h3 className="card-title">Clinical Summary &amp; Consultation Note</h3>
              <button type="button" className="btn btn-sm" onClick={() => setExpandedNote(null)}>
                <X size={14} /> Close
              </button>
            </div>
            <MarkdownMessage content={expandedNote.text} />
            {expandedNote.referenced_drugs?.length > 0 && (
              <div style={{ marginTop: 14, paddingTop: 10, borderTop: "1px solid var(--border)", display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
                <span className="muted">Inspect referenced medicine:</span>
                {expandedNote.referenced_drugs.map((dn) => (
                  <button
                    key={dn}
                    type="button"
                    className="tag tag-blue tag-btn"
                    onClick={() => {
                      setExpandedNote(null);
                      onInspectDrug(dn);
                    }}
                  >
                    {dn} · Graph
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

