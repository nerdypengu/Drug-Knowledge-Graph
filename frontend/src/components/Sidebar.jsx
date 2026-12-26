import React from "react";
import { Activity, ClipboardPlus, FlaskConical, Globe, LayoutDashboard, LogOut, Presentation, Users } from "lucide-react";

const NAV_ITEMS = [
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
  { id: "patients", label: "Governed Patients", icon: Users },
  { id: "workspace", label: "Patient Graph & AI", icon: Activity },
  { id: "prescribe", label: "Prescribe & Diagnoses", icon: ClipboardPlus },
  { id: "tools", label: "Drug Tools & MCP", icon: FlaskConical },
  { id: "presentation", label: "Demo & Benchmark", icon: Presentation },
];

export default function Sidebar({ activeTab, onSelectTab, doctor, country, onCountryChange, onLogout, meta }) {
  return (
    <aside className="sidebar">
      <div>
        <div className="brand">
          <div className="brand-mark">Rx</div>
          <div>
            <div className="brand-title">RelateDB</div>
            <div className="brand-sub">Clinical Polypharmacy</div>
          </div>
        </div>

        <nav className="nav-list">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            return (
              <button
                key={item.id}
                className={`nav-btn ${activeTab === item.id ? "active" : ""}`}
                onClick={() => onSelectTab(item.id)}
              >
                <Icon size={16} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </nav>

        <div className="field" style={{ marginTop: 18, padding: "0 4px" }}>
          <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
            <Globe size={12} /> Active Country Formulary
          </label>
          <select value={country} onChange={(e) => onCountryChange(e.target.value)}>
            <option value="ID">Indonesia (Apotek K24)</option>
            <option value="US">United States (openFDA)</option>
            <option value="GLOBAL">Global (Agnostic)</option>
          </select>
        </div>
      </div>

      <div className="sidebar-footer">
        {meta && (
          <div className="muted" style={{ padding: "0 4px", fontSize: 11 }}>
            KB: {meta.db_name} · {meta.tools?.length || 0} MCP tools
          </div>
        )}
        <div className="doc-box">
          <div style={{ fontWeight: 600, fontSize: 12.5 }}>{doctor.doctor_name}</div>
          <div className="muted mono" style={{ marginBottom: 8 }}>{doctor.doctor_id}</div>
          <button className="btn btn-sm" style={{ width: "100%" }} onClick={onLogout}>
            <LogOut size={13} /> Switch Doctor
          </button>
        </div>
      </div>
    </aside>
  );
}

