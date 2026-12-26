import React, { useEffect, useState } from "react";
import { api } from "./api";
import DashboardView from "./components/DashboardView";
import LoginView from "./components/LoginView";
import MedicineModal from "./components/MedicineModal";
import NewPatientModal from "./components/NewPatientModal";
import PatientsRosterView from "./components/PatientsRosterView";
import PatientWorkspaceView from "./components/PatientWorkspaceView";
import PresentationView from "./components/PresentationView";
import PrescribeView from "./components/PrescribeView";
import Sidebar from "./components/Sidebar";
import ToolsAndInspectorView from "./components/ToolsAndInspectorView";

const SESSION_KEY = "relatedb_doctor_session";

export default function App() {
  const [doctor, setDoctor] = useState(() => {
    try {
      const raw = localStorage.getItem(SESSION_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  });
  const [country, setCountry] = useState(() => doctor?.country || "ID");
  const [activeTab, setActiveTab] = useState("dashboard");
  const [meta, setMeta] = useState(null);
  const [dashboard, setDashboard] = useState(null);
  const [activePatientId, setActivePatientId] = useState(null);
  const [traceLog, setTraceLog] = useState([]);
  const [showNewModal, setShowNewModal] = useState(false);
  const [inspectDrugName, setInspectDrugName] = useState(null);

  function appendTrace(items) {
    const arr = Array.isArray(items) ? items : [items];
    setTraceLog((prev) => [...prev, ...arr].slice(-40));
  }

  async function refreshDashboard(selectPid) {
    if (!doctor) return;
    const data = await api.dashboard(doctor.doctor_id);
    setDashboard(data);
    const list = data.patients || [];
    if (selectPid) {
      setActivePatientId(selectPid);
    } else if (!activePatientId && list.length) {
      setActivePatientId(list[0].patient_id);
    }
  }

  useEffect(() => {
    api.meta().then(setMeta).catch(() => {});
  }, []);

  useEffect(() => {
    if (doctor) refreshDashboard();
  }, [doctor]);

  function handleLogin(session) {
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    setDoctor(session);
    setCountry(session.country || "ID");
    setActiveTab("dashboard");
  }

  function handleLogout() {
    localStorage.removeItem(SESSION_KEY);
    setDoctor(null);
    setDashboard(null);
    setActivePatientId(null);
  }

  function handleCountryChange(nextCountry) {
    setCountry(nextCountry);
    if (doctor) {
      const updated = { ...doctor, country: nextCountry };
      localStorage.setItem(SESSION_KEY, JSON.stringify(updated));
      setDoctor(updated);
    }
  }

  async function seedPreset(key) {
    const presets = {
      id_afib: {
        patient_id: "pt_indonesia_01",
        display_name: "Budi Santoso (AFib + Myopathy)",
        age: 68,
        egfr: 52,
        doctor_id: doctor.doctor_id,
        doctor_name: doctor.doctor_name,
        add_drugs: [
          { name: "Warfarin", reason: "Stroke prevention in Atrial Fibrillation" },
          { name: "Simvastatin", reason: "Hyperlipidemia maintenance" },
          { name: "Omeprazole", reason: "Gastric ulcer prophylaxis" },
          { name: "Amlodipine", reason: "Blood pressure control" },
        ],
        conditions: ["Atrial Fibrillation", "Hypertension", "Peptic Ulcer Disease"],
        prior_adverse_effects: [{ name: "Myopathy", severity: "Moderate", suspected_drug: "Simvastatin" }],
        allergies: [],
      },
      id_us_travel: {
        patient_id: "pt_traveler_id_to_us",
        display_name: "Ratna Dewi (Traveler ID -> US)",
        age: 64,
        egfr: 78,
        doctor_id: doctor.doctor_id,
        doctor_name: doctor.doctor_name,
        add_drugs: [
          { name: "Warfarin", reason: "Atrial Fibrillation anticoagulation" },
          { name: "Etoricoxib", reason: "Osteoarthritis pain (Indonesian Rx)" },
          { name: "Amlodipine", reason: "Hypertension maintenance" },
        ],
        conditions: ["Atrial Fibrillation", "Hypertension"],
        prior_adverse_effects: [],
        allergies: [],
      },
    };
    const payload = presets[key];
    if (!payload) return;
    const resp = await api.createPatient(payload);
    if (resp.trace) appendTrace(resp.trace);
    await refreshDashboard(payload.patient_id);
    setActiveTab("workspace");
  }

  async function assignPatientToMe(pid) {
    await api.updatePatientState(pid, {
      doctor_id: doctor.doctor_id,
      doctor_name: doctor.doctor_name,
    });
    await refreshDashboard(pid);
  }

  if (!doctor) {
    return <LoginView onLogin={handleLogin} />;
  }

  const pageTitles = {
    dashboard: "Doctor Dashboard",
    patients: "Governed Patients",
    workspace: "Patient Risk Graph & AI Assistant",
    prescribe: "Prescribe Medication & Update Diagnoses",
    tools: "Drug Discovery Tools & MCP Inspector",
    presentation: "Live RAG Benchmark, Token Comparison & Judge Verdicts",
  };

  return (
    <div className="app-shell">
      <Sidebar
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        doctor={doctor}
        country={country}
        onCountryChange={handleCountryChange}
        onLogout={handleLogout}
        meta={meta}
      />

      <div className="main-area">
        <header className="topbar">
          <h1 className="topbar-title">{pageTitles[activeTab] || "RelateDB"}</h1>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            {meta?.gateway_configured && (
              <span className="tag tag-safe">Local AI: {meta.gateway_model}</span>
            )}
            <span className="tag tag-blue">Country: {country}</span>
          </div>
        </header>

        <main className="content">
          {activeTab === "dashboard" && (
            <DashboardView
              doctor={doctor}
              dashboard={dashboard}
              country={country}
              onOpenNewPatient={() => setShowNewModal(true)}
              onSeedPreset={seedPreset}
              onRefresh={() => refreshDashboard()}
              onOpenPatient={(pid) => {
                setActivePatientId(pid);
                setActiveTab("workspace");
              }}
              onGoPatients={() => setActiveTab("patients")}
              onInspectDrug={setInspectDrugName}
            />
          )}

          {activeTab === "patients" && (
            <PatientsRosterView
              dashboard={dashboard}
              onOpenNewPatient={() => setShowNewModal(true)}
              onOpenPatient={(pid) => {
                setActivePatientId(pid);
                setActiveTab("workspace");
              }}
              onAssignPatient={assignPatientToMe}
              onInspectDrug={setInspectDrugName}
            />
          )}

          {activeTab === "workspace" && (
            <PatientWorkspaceView
              doctor={doctor}
              patients={dashboard?.patients || []}
              activePatientId={activePatientId}
              country={country}
              meta={meta}
              onSelectPatient={setActivePatientId}
              onCountryChange={handleCountryChange}
              onOpenNewPatient={() => setShowNewModal(true)}
              onBackPatients={() => setActiveTab("patients")}
              onGoPrescribe={() => setActiveTab("prescribe")}
              onInspectDrug={setInspectDrugName}
              onAppendTrace={appendTrace}
              onDashboardChanged={() => refreshDashboard()}
            />
          )}

          {activeTab === "prescribe" && (
            <PrescribeView
              doctor={doctor}
              patients={dashboard?.patients || []}
              activePatientId={activePatientId}
              onSelectPatient={setActivePatientId}
              onOpenNewPatient={() => setShowNewModal(true)}
              onInspectDrug={setInspectDrugName}
              onOpenGraph={(pid) => {
                setActivePatientId(pid);
                setActiveTab("workspace");
              }}
              onAppendTrace={appendTrace}
              onDashboardChanged={() => refreshDashboard()}
            />
          )}

          {activeTab === "tools" && (
            <ToolsAndInspectorView
              traceLog={traceLog}
              onAppendTrace={appendTrace}
              onInspectDrug={setInspectDrugName}
            />
          )}

          {activeTab === "presentation" && (
            <PresentationView meta={meta} />
          )}
        </main>
      </div>

      <NewPatientModal
        open={showNewModal}
        doctor={doctor}
        onClose={() => setShowNewModal(false)}
        onCreated={async (pid, trace) => {
          setShowNewModal(false);
          if (trace) appendTrace(trace);
          await refreshDashboard(pid);
          setActiveTab("workspace");
        }}
      />

      <MedicineModal
        drugName={inspectDrugName}
        initialCountry={country}
        patientId={activePatientId}
        onClose={() => setInspectDrugName(null)}
      />
    </div>
  );
}

