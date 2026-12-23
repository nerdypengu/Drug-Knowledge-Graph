import React, { useEffect, useState } from "react";
import { ArrowRight, KeyRound, Stethoscope } from "lucide-react";
import { api } from "../api";

export default function LoginView({ onLogin }) {
  const [demoAccounts, setDemoAccounts] = useState([]);
  const [username, setUsername] = useState("dr_sari");
  const [password, setPassword] = useState("password123");
  const [country, setCountry] = useState("ID");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    api.demoAccounts()
      .then((res) => setDemoAccounts(res.doctors || []))
      .catch(() => {});
  }, []);

  async function doLogin(u, p, c) {
    if (!u.trim() || !p) {
      setErr("Please enter both username and password.");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      const resp = await api.login({ username: u.trim(), password: p, country: c });
      onLogin(resp.doctor);
    } catch (ex) {
      setErr(ex.message || "Authentication failed.");
    } finally {
      setBusy(false);
    }
  }

  function submit(e) {
    e.preventDefault();
    doLogin(username, password, country);
  }

  function fillAccount(acc) {
    setUsername(acc.username);
    setPassword(acc.password);
    setCountry(acc.country || "ID");
    setErr("");
  }

  return (
    <div className="login-page">
      <div className="login-aside">
        <div>
          <span className="tag" style={{ background: "#1e293b", borderColor: "#334155", color: "#93c5fd" }}>
            <Stethoscope size={13} /> Clinical Decision Support
          </span>
          <h1>RelateDB Clinical Portal</h1>
          <p>
            A clinical prescribing workspace built for physicians to catch harmful drug interactions early,
            document treatment rationale alongside patient diagnoses, and check local pharmacy availability
            when patients are treated at home or abroad.
          </p>
          <div className="layer-list">
            <div className="layer-item">
              <strong>Patient-Specific Safety Screening</strong>
              <span>Evaluates drug interactions against each patient's diagnoses, kidney function (eGFR), allergies, and adverse reaction history.</span>
            </div>
            <div className="layer-item">
              <strong>Documented Prescribing Rationale</strong>
              <span>Records why each medication was prescribed alongside evolving diagnoses and updates risk alerts in real time.</span>
            </div>
            <div className="layer-item">
              <strong>Local Pharmacy &amp; Formulary Awareness</strong>
              <span>Matches safer medication alternatives to real product availability in Indonesia (Apotek K24) and the United States (FDA).</span>
            </div>
          </div>
        </div>
        <div className="muted" style={{ color: "#64748b" }}>
          Clinical Polypharmacy &amp; Prescribing Support System
        </div>
      </div>

      <div className="login-main">
        <form className="login-card" onSubmit={submit}>
          <h2>Clinician Sign-In</h2>
          <p className="muted" style={{ marginTop: 0, marginBottom: 14 }}>
            Sign in with your clinician credentials to open your governed patient panel.
          </p>

          {demoAccounts.length > 0 && (
            <div className="field">
              <label style={{ display: "flex", alignItems: "center", gap: 5 }}>
                <KeyRound size={12} /> Demo Clinician Accounts (click to fill &amp; test)
              </label>
              <div style={{ display: "grid", gap: 6 }}>
                {demoAccounts.map((acc) => (
                  <button
                    type="button"
                    key={acc.username}
                    className="btn"
                    style={{ justifyContent: "space-between", fontWeight: 500 }}
                    onClick={() => fillAccount(acc)}
                  >
                    <span style={{ textAlign: "left" }}>
                      <strong>{acc.doctor_name}</strong>{" "}
                      <span className="muted">({acc.specialty} · {acc.country})</span>
                      <div className="muted mono" style={{ fontSize: 11 }}>
                        user: {acc.username} / pass: {acc.password}
                      </div>
                    </span>
                    <ArrowRight size={14} />
                  </button>
                ))}
              </div>
            </div>
          )}

          <div style={{ borderTop: "1px solid var(--border)", margin: "14px 0" }} />

          <div className="field">
            <label>Username</label>
            <input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="e.g. dr_sari"
              autoComplete="username"
            />
          </div>
          <div className="field">
            <label>Password</label>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter password"
              autoComplete="current-password"
            />
          </div>
          <div className="field">
            <label>Practice Location / Pharmacy Formulary</label>
            <select value={country} onChange={(e) => setCountry(e.target.value)}>
              <option value="ID">Indonesia (Apotek K24 Catalog)</option>
              <option value="US">United States (FDA Approved Products)</option>
              <option value="GLOBAL">Global (Formulary-Agnostic)</option>
            </select>
          </div>

          {err && <div style={{ color: "var(--danger-text)", fontSize: 12, marginBottom: 8 }}>{err}</div>}
          <button type="submit" className="btn btn-primary" disabled={busy} style={{ width: "100%", padding: "10px 14px", marginTop: 4 }}>
            {busy ? "Signing In..." : "Sign In to Clinical Dashboard"}
          </button>
        </form>
      </div>
    </div>
  );
}
