import React, { useState } from "react";
import { X } from "lucide-react";
import { api } from "../api";

export default function NewPatientModal({ open, doctor, onClose, onCreated }) {
  const [pid, setPid] = useState("");
  const [name, setName] = useState("");
  const [age, setAge] = useState("");
  const [egfr, setEgfr] = useState("");
  const [drugs, setDrugs] = useState("");
  const [conds, setConds] = useState("");
  const [ades, setAdes] = useState("");
  const [allergies, setAllergies] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  if (!open) return null;

  const splitCsv = (s) => s.split(",").map((x) => x.trim()).filter(Boolean);

  async function submit(e) {
    e.preventDefault();
    if (!pid.trim()) {
      setErr("Patient ID is required.");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      const resp = await api.createPatient({
        patient_id: pid.trim(),
        display_name: name.trim() || pid.trim(),
        age: age.trim() ? parseInt(age, 10) : null,
        egfr: egfr.trim() ? parseFloat(egfr) : null,
        doctor_id: doctor?.doctor_id || null,
        doctor_name: doctor?.doctor_name || null,
        add_drugs: splitCsv(drugs),
        conditions: splitCsv(conds),
        prior_adverse_effects: splitCsv(ades),
        allergies: splitCsv(allergies),
      });
      setPid(""); setName(""); setAge(""); setEgfr(""); setDrugs(""); setConds(""); setAdes(""); setAllergies("");
      onCreated(pid.trim(), resp.trace);
    } catch (ex) {
      setErr(ex.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <form className="modal-panel" onSubmit={submit}>
        <div className="card-header">
          <h3 className="card-title">Register New Governed Patient</h3>
          <button type="button" className="btn btn-sm" onClick={onClose}>
            <X size={14} /> Close
          </button>
        </div>
        <div className="grid-2">
          <div className="field">
            <label>Patient ID *</label>
            <input type="text" value={pid} onChange={(e) => setPid(e.target.value)} placeholder="e.g. pt_budi_02" />
          </div>
          <div className="field">
            <label>Display Name</label>
            <input type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Budi Santoso" />
          </div>
          <div className="field">
            <label>Age</label>
            <input type="text" value={age} onChange={(e) => setAge(e.target.value)} placeholder="e.g. 68" />
          </div>
          <div className="field">
            <label>Kidney Function eGFR</label>
            <input type="text" value={egfr} onChange={(e) => setEgfr(e.target.value)} placeholder="e.g. 52" />
          </div>
        </div>
        <div className="field">
          <label>Initial Medications (comma-separated)</label>
          <input type="text" value={drugs} onChange={(e) => setDrugs(e.target.value)} placeholder="Warfarin, Simvastatin, Omeprazole" />
        </div>
        <div className="field">
          <label>Diagnoses / Conditions (comma-separated)</label>
          <input type="text" value={conds} onChange={(e) => setConds(e.target.value)} placeholder="Atrial Fibrillation, Hypertension" />
        </div>
        <div className="grid-2">
          <div className="field">
            <label>Past Side Effects</label>
            <input type="text" value={ades} onChange={(e) => setAdes(e.target.value)} placeholder="Myopathy, Bleeding" />
          </div>
          <div className="field">
            <label>Drug Allergies</label>
            <input type="text" value={allergies} onChange={(e) => setAllergies(e.target.value)} placeholder="Dofetilide" />
          </div>
        </div>
        {err && <div style={{ color: "var(--danger-text)", fontSize: 12, marginBottom: 8 }}>{err}</div>}
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
          <button type="submit" className="btn btn-primary" disabled={busy}>{busy ? "Creating..." : "Create Patient Chart"}</button>
        </div>
      </form>
    </div>
  );
}

