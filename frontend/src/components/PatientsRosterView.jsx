import React, { useState } from "react";
import { Plus, Search, UserCheck } from "lucide-react";

export default function PatientsRosterView({
  dashboard,
  onOpenNewPatient,
  onOpenPatient,
  onAssignPatient,
  onInspectDrug,
}) {
  const [query, setQuery] = useState("");
  const [showUnassigned, setShowUnassigned] = useState(true);

  const all = dashboard?.patients || [];
  const filtered = all.filter((p) => {
    if (!showUnassigned && !p.is_governed) return false;
    if (!query.trim()) return true;
    const blob = `${p.patient_id} ${p.display_name} ${(p.conditions || []).join(" ")} ${(p.active_drugs || []).join(" ")}`.toLowerCase();
    return blob.includes(query.trim().toLowerCase());
  });

  return (
    <div>
      <div className="card" style={{ marginBottom: 14, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap", flex: 1 }}>
          <div style={{ position: "relative", minWidth: 260, flex: "0 1 340px" }}>
            <Search size={14} style={{ position: "absolute", left: 10, top: 10, color: "var(--muted)" }} />
            <input
              type="text"
              style={{ paddingLeft: 30 }}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter by patient, diagnosis, or medication..."
            />
          </div>
          <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12.5, cursor: "pointer", color: "var(--text-secondary)" }}>
            <input type="checkbox" checked={showUnassigned} onChange={(e) => setShowUnassigned(e.target.checked)} />
            Include unassigned / other clinic patients
          </label>
        </div>
        <button className="btn btn-primary" onClick={onOpenNewPatient}>
          <Plus size={14} /> Register Patient
        </button>
      </div>

      {!filtered.length ? (
        <div className="card muted">No patients match your filter.</div>
      ) : (
        <div className="grid-2">
          {filtered.map((p) => (
            <div className="card" key={p.patient_id}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "start", gap: 8 }}>
                <div>
                  <div style={{ fontWeight: 700, fontSize: 15 }}>{p.display_name}</div>
                  <div className="muted mono num">
                    {p.patient_id} · Age {p.age ?? "N/A"} · eGFR {p.egfr ?? "N/A"}
                  </div>
                </div>
                <div>
                  {p.escalated_count > 0 ? (
                    <span className="tag tag-danger">{p.escalated_count} escalated</span>
                  ) : p.conflict_count > 0 ? (
                    <span className="tag tag-warn">{p.conflict_count} DDIs</span>
                  ) : (
                    <span className="tag tag-safe">0 DDIs</span>
                  )}
                </div>
              </div>

              <div style={{ marginTop: 10 }}>
                <div className="muted" style={{ marginBottom: 4 }}>Diagnoses</div>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                  {(p.conditions || []).length
                    ? p.conditions.map((c) => <span key={c} className="tag tag-purple">{c}</span>)
                    : <span className="muted">None recorded</span>}
                </div>
              </div>

              <div style={{ marginTop: 10 }}>
                <div className="muted" style={{ marginBottom: 4 }}>Active Medications &amp; Prescribing Reasoning</div>
                {(p.active_drugs_detail || []).length ? (
                  <div style={{ display: "grid", gap: 4 }}>
                    {p.active_drugs_detail.map((d) => (
                      <div key={d.norm_name} style={{ display: "flex", alignItems: "baseline", gap: 6, flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className="tag tag-blue tag-btn"
                          onClick={() => onInspectDrug(d.name)}
                          title="Inspect medicine details & graph"
                        >
                          {d.name}
                        </button>
                        {d.reason && <span className="muted" style={{ fontStyle: "italic" }}>— {d.reason}</span>}
                      </div>
                    ))}
                  </div>
                ) : (
                  <span className="muted">No active medications</span>
                )}
              </div>

              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 12, paddingTop: 10, borderTop: "1px solid var(--border)" }}>
                <span className="muted">
                  {p.is_governed ? (
                    <span style={{ color: "var(--safe-text)", fontWeight: 600 }}>Governed by you</span>
                  ) : (
                    `Assigned: ${p.doctor_name || p.doctor_id || "Unassigned"}`
                  )}
                </span>
                <div style={{ display: "flex", gap: 6 }}>
                  {!p.is_governed && (
                    <button className="btn btn-sm" onClick={() => onAssignPatient(p.patient_id)}>
                      <UserCheck size={13} /> Assign to Me
                    </button>
                  )}
                  <button className="btn btn-sm btn-primary" onClick={() => onOpenPatient(p.patient_id)}>
                    Inspect Chart &amp; Graph
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

