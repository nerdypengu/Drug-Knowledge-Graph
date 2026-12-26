export async function apiRequest(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || data || res.statusText));
  }
  return data;
}

export const api = {
  meta: () => apiRequest("/api/meta"),
  demoAccounts: () => apiRequest("/api/auth/demo-accounts"),
  login: (payload) => apiRequest("/api/auth/login", { method: "POST", body: JSON.stringify(payload) }),
  gatewayHealth: () => apiRequest("/api/gateway/health"),
  dashboard: (doctorId) =>
    apiRequest(doctorId ? `/api/dashboard?doctor_id=${encodeURIComponent(doctorId)}` : "/api/dashboard"),
  createPatient: (payload) =>
    apiRequest("/api/patients", { method: "POST", body: JSON.stringify(payload) }),
  patientGraph: (pid) => apiRequest(`/api/patients/${encodeURIComponent(pid)}/graph`),
  updatePatientState: (pid, payload) =>
    apiRequest(`/api/patients/${encodeURIComponent(pid)}/state`, { method: "POST", body: JSON.stringify(payload) }),
  optimizePatient: (pid, country) =>
    apiRequest(`/api/patients/${encodeURIComponent(pid)}/optimize`, {
      method: "POST",
      body: JSON.stringify({ country, prefer_k24_available: country === "ID" }),
    }),
  drugGraph: (drugName, country = "ID", patientId = null) => {
    const q = new URLSearchParams({ country });
    if (patientId) q.set("patient_id", patientId);
    return apiRequest(`/api/drugs/${encodeURIComponent(drugName)}/graph?${q.toString()}`);
  },
  audit: (payload) => apiRequest("/api/audit", { method: "POST", body: JSON.stringify(payload) }),
  dietary: (payload) => apiRequest("/api/dietary", { method: "POST", body: JSON.stringify(payload) }),
  substitute: (payload) => apiRequest("/api/substitute", { method: "POST", body: JSON.stringify(payload) }),
  repurpose: (payload) => apiRequest("/api/repurpose", { method: "POST", body: JSON.stringify(payload) }),
  mechanistic: (payload) => apiRequest("/api/mechanistic", { method: "POST", body: JSON.stringify(payload) }),
  cypher: (cypher) => apiRequest("/api/cypher", { method: "POST", body: JSON.stringify({ cypher }) }),
  chat: (payload) => apiRequest("/api/chat", { method: "POST", body: JSON.stringify(payload) }),
  presentationSummary: () => apiRequest("/api/presentation/summary"),
  presentationLiveCompare: (payload) =>
    apiRequest("/api/presentation/live-compare", { method: "POST", body: JSON.stringify(payload) }),
};

