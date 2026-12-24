import React, { useEffect, useState } from "react";
import { ArrowRight, CheckCircle2, ExternalLink, Plus, X } from "lucide-react";
import { api } from "../api";

function splitCsv(val) {
  return String(val || "").split(",").map((s) => s.trim()).filter(Boolean);
}

export default function PrescribeView({
  doctor,
  patients,
  activePatientId,
  onSelectPatient,
  onOpenNewPatient,
  onInspectDrug,
  onOpenGraph,
  onAppendTrace,
  onDashboardChanged,
}) {
  const [graph, setGraph] = useState(null);
  const [drugs, setDrugs] = useState("");
  const [reason, setReason] = useState("");
  const [conditions, setConditions] = useState("");
  const [ades, setAdes] = useState("");
  const [allergies, setAllergies] = useState("");
  const [egfr, setEgfr] = useState("");
  const [age, setAge] = useState("");
  const [diag, setDiag] = useState(null);
  const [saving, setSaving] = useState(false);

  async function loadPatient(pid) {
    if (!pid) {
      setGraph(null);
      return;
    }
    const resp = await api.patientGraph(pid);
    if (resp.trace) onAppendTrace(resp.trace);
    setGraph(resp.graph);
    const pt = resp.graph?.patient || {};
    setEgfr(pt.egfr != null ? String(pt.egfr) : "");
    setAge(pt.age != null ? String(pt.age) : "");
  }

  useEffect(() => {
    setDiag(null);
    if (activePatientId) loadPatient(activePatientId);
  }, [activePatientId]);

  async function saveUpdates(openGraphAfter = false) {
    if (!activePatientId) return;
    const add_drugs = splitCsv(drugs);
    const add_conds = splitCsv(conditions);
    const prior_adverse_effects = splitCsv(ades);
    const add_allergies = splitCsv(allergies);
    const nextEgfr = egfr.trim() ? parseFloat(egfr) : null;
    const nextAge = age.trim() ? parseInt(age, 10) : null;

    if (!add_drugs.length && !add_conds.length && !prior_adverse_effects.length && !add_allergies.length && nextEgfr === null && nextAge === null) {
      setDiag({ kind: "warn", text: "Enter at least one medication, diagnosis, side effect, allergy, or lab value." });
      return;
    }

    setSaving(true);
    try {
      const resp = await api.updatePatientState(activePatientId, {
        add_drugs,
        conditions: add_conds,
        prior_adverse_effects,
        allergies: add_allergies,
        egfr: Number.isNaN(nextEgfr) ? null : nextEgfr,
        age: Number.isNaN(nextAge) ? null : nextAge,
        drug_reason: reason.trim() || null,
        doctor_id: doctor.doctor_id,
        doctor_name: doctor.doctor_name,
      });
      if (resp.trace) onAppendTrace(resp.trace);

      const gr = resp.upsert?.grounding || {};
      const unres = [
        ...(gr.unresolved?.add_drugs || []),
        ...(gr.unresolved?.conditions || []),
        ...(gr.unresolved?.prior_adverse_effects || []),
        ...(gr.unresolved?.allergies || []),
      ];
      const blocked = (gr.blocked_by_allergy || []).map((b) => b.name);
      let msg = "Saved verified clinical updates to patient chart.";
      if (blocked.length) msg += ` Blocked by documented allergy: ${blocked.join(", ")}.`;
      if (unres.length) msg += ` Skipped unrecognized entries: ${unres.join(", ")}.`;
      setDiag({ kind: blocked.length || unres.length ? "warn" : "safe", text: msg });

      setDrugs("");
      setReason("");
      setConditions("");
      setAdes("");
      setAllergies("");
      await loadPatient(activePatientId);
      onDashboardChanged();
      if (openGraphAfter) onOpenGraph(activePatientId);
    } finally {
      setSaving(false);
    }
  }

  async function removeMedication(name) {
    if (!activePatientId) return;
    const stopReasonInput = window.prompt(
      `Discontinue ${name}? Enter optional stop reason (e.g., "completed course", "GI bleeding / intolerance", or "hypersensitivity rash"):`,
      "completed course"
    );
    if (stopReasonInput === null) return;
    const resp = await api.updatePatientState(activePatientId, {
      remove_drugs: [{ name, stop_reason: stopReasonInput.trim() }],
    });
    if (resp.trace) onAppendTrace(resp.trace);
    const promos = resp.upsert?.grounding?.promoted_consequences || [];
    if (promos.length) {
      const pTxt = promos
        .map((pr) => (pr.type === "ALLERGIC_TO" ? `Allergy to ${pr.drug}` : `Prior ADE (${pr.adverse_effect})`))
        .join(", ");
      setDiag({ kind: "warn", text: `${name} moved to PAST_MED. Promoted safety rule: ${pTxt}.` });
    } else {
      setDiag({ kind: "safe", text: `${name} retired from ACTIVE_MED to PAST_MED.` });
    }
    await loadPatient(activePatientId);
    onDashboardChanged();
  }

  async function removeCondition(name) {
    if (!activePatientId) return;
    const resp = await api.updatePatientState(activePatientId, { remove_conditions: [name] });
    if (resp.trace) onAppendTrace(resp.trace);
    await loadPatient(activePatientId);
    onDashboardChanged();
  }

  const p = graph?.patient || {};
  const conflicts = graph?.conflicts || [];

  return (
    <div>
      <div className="card" style={{ marginBottom: 14, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", flex: 1 }}>
          <span style={{ fontWeight: 600, fontSize: 13 }}>Target Patient:</span>
          <select
            style={{ maxWidth: 340 }}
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
          <button className="btn btn-sm" onClick={onOpenNewPatient}>
            <Plus size={13} /> New Patient
          </button>
        </div>
        {activePatientId && (
          <button className="btn btn-sm btn-primary" onClick={() => onOpenGraph(activePatientId)}>
            View Patient Risk Graph <ArrowRight size={13} />
          </button>
        )}
      </div>

      {!graph ? (
        <div className="card muted">Select or create a patient above to prescribe medications or update diagnoses.</div>
      ) : (
        <div className="grid-12">
          {/* LEFT: CLINICAL ENTRY FORM */}
          <div className="card col-7">
            <div className="card-header">
              <h3 className="card-title">Prescribe Medication &amp; Update Diagnoses</h3>
              <span className="tag tag-blue">KB-Validated Entry</span>
            </div>
            <p className="muted" style={{ marginTop: 0, marginBottom: 14 }}>
              All entries are verified against the clinical drug and disease ontology before updating the patient graph.
            </p>

            <div className="field">
              <label>Add Medication(s) <span className="muted">(comma-separated)</span></label>
              <input
                type="text"
                value={drugs}
                onChange={(e) => setDrugs(e.target.value)}
                placeholder="e.g. Celecoxib, Tramadol, Pantoprazole"
              />
            </div>

            <div className="field">
              <label>Prescribing Reasoning / Clinical Indication</label>
              <input
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="e.g. Knee osteoarthritis analgesia while avoiding GI bleeding"
              />
            </div>

            <div className="field">
              <label>Add New Diagnosis / Condition(s) <span className="muted">(comma-separated)</span></label>
              <input
                type="text"
                value={conditions}
                onChange={(e) => setConditions(e.target.value)}
                placeholder="e.g. Peptic Ulcer Disease, Heart Failure, Hypertension"
              />
            </div>

            <div className="grid-2">
              <div className="field">
                <label>Past Adverse Effect(s)</label>
                <input
                  type="text"
                  value={ades}
                  onChange={(e) => setAdes(e.target.value)}
                  placeholder="e.g. Bleeding, Myopathy"
                />
              </div>
              <div className="field">
                <label>Documented Drug Allergy</label>
                <input
                  type="text"
                  value={allergies}
                  onChange={(e) => setAllergies(e.target.value)}
                  placeholder="e.g. Dofetilide"
                />
              </div>
              <div className="field">
                <label>Renal Function eGFR (mL/min/1.73m²)</label>
                <input
                  type="text"
                  value={egfr}
                  onChange={(e) => setEgfr(e.target.value)}
                  placeholder="e.g. 52"
                />
              </div>
              <div className="field">
                <label>Patient Age</label>
                <input
                  type="text"
                  value={age}
                  onChange={(e) => setAge(e.target.value)}
                  placeholder="e.g. 68"
                />
              </div>
            </div>

            {diag && (
              <div
                className={`row-box`}
                style={{
                  marginTop: 6,
                  marginBottom: 10,
                  borderColor: diag.kind === "safe" ? "var(--safe-border)" : "var(--warn-border)",
                  background: diag.kind === "safe" ? "var(--safe-bg)" : "var(--warn-bg)",
                  color: diag.kind === "safe" ? "var(--safe-text)" : "var(--warn-text)",
                }}
              >
                {diag.text}
              </div>
            )}

            <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap" }}>
              <button type="button" className="btn btn-primary" disabled={saving} onClick={() => saveUpdates(true)}>
                <CheckCircle2 size={14} /> {saving ? "Saving..." : "Save & Open Risk Graph"}
              </button>
              <button type="button" className="btn" disabled={saving} onClick={() => saveUpdates(false)}>
                Save Changes Only
              </button>
            </div>
          </div>

          {/* RIGHT: CURRENT ACTIVE CHART PREVIEW */}
          <div className="card col-5">
            <div className="card-header">
              <div>
                <h3 className="card-title">{p.display_name}</h3>
                <div className="muted mono num">
                  {p.patient_id} · Age {p.age ?? "N/A"} · eGFR {p.egfr ?? "N/A"}
                </div>
              </div>
              <span className={`tag ${conflicts.length ? "tag-danger" : "tag-safe"}`}>
                {conflicts.length} active DDIs
              </span>
            </div>

            <div style={{ marginBottom: 12 }}>
              <div className="muted" style={{ marginBottom: 5 }}>Current Active Medications</div>
              {(p.active_drugs || []).length ? (
                <div style={{ display: "grid", gap: 6 }}>
                  {p.active_drugs.map((d) => (
                    <div key={d.norm_name} className="row-box" style={{ marginBottom: 0, padding: "7px 10px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <button
                          type="button"
                          style={{ background: "none", border: "none", padding: 0, color: "var(--primary)", fontWeight: 600, cursor: "pointer", fontSize: 13, display: "flex", alignItems: "center", gap: 4 }}
                          onClick={() => onInspectDrug(d.name)}
                        >
                          {d.name} <ExternalLink size={11} />
                        </button>
                        <button
                          type="button"
                          style={{ background: "none", border: "none", cursor: "pointer", color: "var(--muted)" }}
                          onClick={() => removeMedication(d.name)}
                          title="Discontinue medication"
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

            <div style={{ marginBottom: 12 }}>
              <div className="muted" style={{ marginBottom: 5 }}>Past Medications &amp; Washout History</div>
              {(p.past_drugs || []).length ? (
                <div style={{ display: "grid", gap: 5 }}>
                  {p.past_drugs.slice(0, 6).map((pm) => (
                    <div key={pm.episode_id || `${pm.norm_name}-${pm.stopped_at}`} className="row-box" style={{ marginBottom: 0, padding: "6px 9px" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                        <span style={{ fontWeight: 600, fontSize: 12.5 }}>{pm.name}</span>
                        <span className={`tag ${pm.in_washout ? "tag-warn" : ""}`}>
                          {pm.in_washout ? `Washout ${pm.washout_remaining_days}d` : (pm.outcome || "completed")}
                        </span>
                      </div>
                      {pm.stop_reason && <div className="muted" style={{ fontSize: 11.5, marginTop: 2 }}>Stop reason: {pm.stop_reason}</div>}
                    </div>
                  ))}
                </div>
              ) : (
                <div className="muted">No discontinued medications recorded.</div>
              )}
            </div>

            <div style={{ marginBottom: 12 }}>
              <div className="muted" style={{ marginBottom: 5 }}>Recorded Diagnoses</div>
              {(p.conditions || []).length ? (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                  {p.conditions.map((c) => (
                    <span key={c.norm_name} className="tag tag-purple">
                      {c.name}
                      <button
                        type="button"
                        style={{ background: "none", border: "none", color: "inherit", cursor: "pointer", padding: 0, marginLeft: 3 }}
                        onClick={() => removeCondition(c.name)}
                        title="Remove condition"
                      >
                        &times;
                      </button>
                    </span>
                  ))}
                </div>
              ) : (
                <div className="muted">No diagnoses recorded.</div>
              )}
            </div>

            <div className="grid-2">
              <div>
                <div className="muted" style={{ marginBottom: 4 }}>Past Adverse Effects</div>
                {(p.prior_adverse_effects || []).length
                  ? p.prior_adverse_effects.map((e) => <span key={e.name} className="tag tag-warn">{e.name}</span>)
                  : <span className="muted">None</span>}
              </div>
              <div>
                <div className="muted" style={{ marginBottom: 4 }}>Drug Allergies</div>
                {(p.allergies || []).length
                  ? p.allergies.map((a) => <span key={a.norm_name} className="tag tag-danger">{a.name}</span>)
                  : <span className="muted">None</span>}
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

