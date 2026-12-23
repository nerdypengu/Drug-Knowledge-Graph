import React, { useState } from "react";
import { ArrowRight, Plus, RefreshCw, Search } from "lucide-react";

const COUNTRY_NAMES = {
  ID: "Indonesia · Apotek K24",
  US: "United States · openFDA",
  GLOBAL: "Global · No Country Filter",
};

export default function DashboardView({
  doctor,
  dashboard,
  country,
  onOpenNewPatient,
  onSeedPreset,
  onRefresh,
  onOpenPatient,
  onGoPatients,
  onInspectDrug,
}) {
  const [medSearch, setMedSearch] = useState("");
  const sum = dashboard?.summary || {};
  const list = dashboard?.patients || [];
  const governed = list.filter((p) => p.is_governed);
  const triage = (governed.length ? governed : list).slice(0, 7);

  function submitSearch(e) {
    e.preventDefault();
    if (medSearch.trim()) onInspectDrug(medSearch.trim());
  }

  return (
    <div>
      <div className="card" style={{ marginBottom: 14, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: 17 }}>Welcome back, {doctor.doctor_name}</h2>
          <div className="muted">Review high-risk polypharmacy interactions across your patient panel.</div>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button className="btn btn-primary" onClick={onOpenNewPatient}>
            <Plus size={14} /> New Patient
          </button>
          <button className="btn" onClick={() => onSeedPreset("id_afib")}>
            Sample: Indonesia AFib
          </button>
          <button className="btn" onClick={() => onSeedPreset("id_us_travel")}>
            Sample: ID to US Traveler
          </button>
          <button className="btn" onClick={onRefresh} title="Refresh">
            <RefreshCw size={13} /> Refresh
          </button>
        </div>
      </div>

      <div className="kpi-row">
        <div className="kpi-card">
          <div className="kpi-label">Governed Patients</div>
          <div className="kpi-value num">{sum.governed_patients ?? 0}</div>
          <div className="muted num">{sum.total_patients ?? list.length} total in clinic</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">High-Risk Escalations</div>
          <div className="kpi-value num" style={{ color: (sum.high_risk_patients || 0) > 0 ? "var(--danger-text)" : "var(--text)" }}>
            {sum.high_risk_patients ?? 0}
          </div>
          <div className="muted">Escalated or &ge;3 DDI conflicts</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Total Active DDI Pairs</div>
          <div className="kpi-value num" style={{ color: "var(--warn-text)" }}>{sum.total_active_conflicts ?? 0}</div>
          <div className="muted">Across all patient graphs</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">Active Country Formulary</div>
          <div className="kpi-value" style={{ fontSize: 16, marginTop: 8, color: "var(--primary)" }}>{country}</div>
          <div className="muted">{COUNTRY_NAMES[country] || country}</div>
        </div>
      </div>

      <div className="grid-12">
        <div className="card col-7">
          <div className="card-header">
            <h3 className="card-title">Priority Patient Risk Triage</h3>
            <button className="btn btn-sm" onClick={onGoPatients}>
              All Patients <ArrowRight size={13} />
            </button>
          </div>
          {!triage.length ? (
            <div className="muted">No patients loaded yet. Register a patient or load a sample above.</div>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Patient</th>
                    <th>Diagnoses</th>
                    <th>Meds</th>
                    <th>Risk</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {triage.map((p) => (
                    <tr key={p.patient_id}>
                      <td>
                        <div style={{ fontWeight: 600 }}>{p.display_name}</div>
                        <div className="muted mono">{p.patient_id}</div>
                      </td>
                      <td>
                        {(p.conditions || []).length ? (
                          p.conditions.map((c) => (
                            <span key={c} className="tag tag-purple" style={{ marginRight: 4, marginBottom: 3 }}>
                              {c}
                            </span>
                          ))
                        ) : (
                          <span className="muted">None</span>
                        )}
                      </td>
                      <td className="num">{p.active_drug_count}</td>
                      <td>
                        {p.escalated_count > 0 ? (
                          <span className="tag tag-danger">{p.escalated_count} escalated</span>
                        ) : p.conflict_count > 0 ? (
                          <span className="tag tag-warn">{p.conflict_count} DDIs</span>
                        ) : (
                          <span className="tag tag-safe">Low risk</span>
                        )}
                      </td>
                      <td style={{ textAlign: "right" }}>
                        <button className="btn btn-sm btn-primary" onClick={() => onOpenPatient(p.patient_id)}>
                          Open Graph
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        <div className="card col-5">
          <div className="card-header">
            <h3 className="card-title">Medicine Knowledge Explorer</h3>
            <span className="tag tag-blue">KG + Formulary</span>
          </div>
          <p className="muted" style={{ marginTop: 0 }}>
            Inspect any drug's therapeutic classes, indications, CYP enzymes, targets, and commercial availability in {country}.
          </p>
          <form onSubmit={submitSearch} style={{ display: "flex", gap: 8, marginBottom: 12 }}>
            <input
              type="text"
              value={medSearch}
              onChange={(e) => setMedSearch(e.target.value)}
              placeholder="e.g. Atorvastatin, Dexlansoprazole, Warfarin"
            />
            <button type="submit" className="btn btn-primary">
              <Search size={14} /> Inspect
            </button>
          </form>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
            <span className="muted">Quick lookup:</span>
            {["Atorvastatin", "Dexlansoprazole", "Etoricoxib", "Warfarin", "Simvastatin"].map((dn) => (
              <button key={dn} type="button" className="btn btn-sm" onClick={() => onInspectDrug(dn)}>
                {dn}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

