let LAST_TRACE = [];
let CHAT_HISTORY = [];
let PT_CHAT_HISTORY = [];
let ACTIVE_PATIENT_ID = null;
let CURRENT_PT_GRAPH = null;
let CURRENT_PARETO = null;

function switchTab(tabId) {
  document.querySelectorAll(".nav-tab").forEach(b => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-pane").forEach(p => p.classList.toggle("active", p.id === "tab-" + tabId));
}

function switchCenterSubtab(subId) {
  document.querySelectorAll("#center-subtabs .tab").forEach(b => b.classList.toggle("active", b.dataset.sub === subId));
  document.querySelectorAll(".subtab-pane").forEach(p => p.classList.toggle("active", p.id === "subtab-" + subId));
}

function openNewPatientModal() {
  document.getElementById("new-pt-error").textContent = "";
  document.getElementById("new-patient-modal").classList.add("open");
}

function closeNewPatientModal() {
  document.getElementById("new-patient-modal").classList.remove("open");
}

function splitCsv(id) {
  const el = document.getElementById(id);
  return el ? el.value.split(",").map(s => s.trim()).filter(Boolean) : [];
}

function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

function renderMarkdownLite(text) {
  let html = esc(text);
  html = html.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  return html;
}

function appendTrace(items) {
  const arr = Array.isArray(items) ? items : [items];
  const startIdx = LAST_TRACE.length;
  LAST_TRACE.push(...arr);
  if (LAST_TRACE.length > 40) LAST_TRACE = LAST_TRACE.slice(-40);
  renderTraceTabs(Math.min(startIdx, LAST_TRACE.length - 1));
  return startIdx;
}

async function init() {
  const meta = await (await fetch("/api/meta")).json();
  const gwBadge = meta.gateway_configured
    ? `<span class="badge ok">Local AI: ${esc(meta.gateway_model)}</span>`
    : "";
  document.getElementById("meta-badges").innerHTML = `
    <span class="badge ok">FastAPI + MCP (${meta.tools.length} tools)</span>
    <span class="badge accent">KB: ${esc(meta.db_name)} (${meta.db_size_mb} MB)</span>
    ${gwBadge}
  `;
  const sel = document.getElementById("model-select");
  if (meta.gateway_configured && meta.gateway_model) {
    const gwVal = "gateway:" + meta.gateway_model;
    sel.add(new Option(`Local Gateway: ${meta.gateway_model} (Orchestrated)`, gwVal), 0);
    sel.value = gwVal;
  } else if (meta.gemini_model) {
    if (![...sel.options].some(o => o.value === meta.gemini_model)) {
      sel.add(new Option(meta.gemini_model, meta.gemini_model));
    }
    sel.value = meta.gemini_model;
  }
  const gTag = document.getElementById("gemini-status-tag");
  if (meta.gateway_configured) {
    gTag.textContent = `Using local ${meta.gateway_model} + Clinical Orchestrator`;
    gTag.style.color = "#86efac";
    if (meta.gemini_configured) document.getElementById("gemini-key-input").style.display = "none";
  } else if (meta.gemini_configured) {
    gTag.textContent = "Gemini API key loaded (.env)";
    gTag.style.color = "#86efac";
    document.getElementById("gemini-key-input").style.display = "none";
  } else {
    gTag.textContent = "Enter Gemini key or configure GATEWAY_BASE_URL";
    gTag.style.color = "#fcd34d";
  }

  const row = document.getElementById("preset-row");
  if (row) {
    meta.presets.forEach((p, idx) => {
      const btn = document.createElement("button");
      btn.className = "preset-btn" + (idx === 0 ? " active" : "");
      btn.textContent = p.label;
      btn.onclick = () => {
        document.querySelectorAll("#preset-row .preset-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        document.getElementById("audit-drugs-input").value = p.drugs.join(", ");
        document.getElementById("diet-foods-input").value = p.foods.join(", ");
        document.getElementById("rep-disease-input").value = p.disease;
        document.getElementById("rep-regimen-input").value = p.drugs.join(", ");
        runStandaloneQuickAudit();
      };
      row.appendChild(btn);
    });
  }

  refreshPatients();
  runStandaloneQuickAudit();
  runSubstituteTab();
  runRepurposeTab();
}

/* ---------- TAB 1: PATIENT CLINICAL WORKSPACE ---------- */
async function refreshPatients(selectPid) {
  const res = await (await fetch("/api/patients")).json();
  const list = res.patients || [];
  const sel = document.getElementById("pt-select");
  if (!list.length) {
    sel.innerHTML = `<option value="">-- No patients yet (click + New Patient or Sample) --</option>`;
    ACTIVE_PATIENT_ID = null;
    document.getElementById("pt-chat-badge").textContent = "No patient";
    return;
  }
  sel.innerHTML = list.map(p =>
    `<option value="${esc(p.patient_id)}">${esc(p.display_name)} (${p.active_drug_count} meds${p.egfr != null ? ", eGFR " + p.egfr : ""})</option>`
  ).join("");
  const targetPid = selectPid || ACTIVE_PATIENT_ID || list[0].patient_id;
  if (list.some(p => p.patient_id === targetPid)) {
    sel.value = targetPid;
    await selectPatient(targetPid);
  }
}

async function selectPatient(pid) {
  if (!pid) return;
  ACTIVE_PATIENT_ID = pid;
  PT_CHAT_HISTORY = [];
  CURRENT_PARETO = null;
  GRAPH_UI.selectedId = null;
  GRAPH_UI.hoverNodeId = null;
  GRAPH_UI.view = {tx: 0, ty: 0, scale: 1};
  document.getElementById("pt-chat-badge").textContent = pid;
  document.getElementById("pt-pareto-panel").innerHTML = `<div class="list-item small">Click <strong>Find Safer Swaps</strong> to compute exact 1-swap, 2-swap, and optimal replacement plans for this patient.</div>`;
  const resp = await (await fetch(`/api/patients/${encodeURIComponent(pid)}/graph`)).json();
  if (resp.trace) appendTrace(resp.trace);
  if (resp.graph) {
    await applyPatientGraphUpdate(resp.graph, null);
  }
}

async function applyPatientGraphUpdate(graph, paretoData) {
  CURRENT_PT_GRAPH = graph;
  renderPatientDrawer(graph);
  renderPatientSubgraph(graph, paretoData);
  await refreshCenterPatientPanels(graph);
}

async function refreshCenterPatientPanels(graph) {
  const conflicts = graph.conflicts || [];
  document.getElementById("cnt-conflicts").textContent = String(conflicts.length);
  document.getElementById("subtab-conflicts").innerHTML = conflicts.length
    ? conflicts.map(c => {
        const isEsc = c.effective_severity === "Contraindicated (Patient-Escalated)";
        const cls = isEsc || c.severity === "Major" ? "major" : "warn";
        const trigs = (c.escalation_triggers || []).map(t => esc(t.reason)).join("; ");
        return `
          <div class="list-item">
            <div style="display:flex; justify-content:space-between; gap:8px; align-items:center;">
              <strong>${esc(c.drug_a)} + ${esc(c.drug_b)}</strong>
              <span class="pill ${cls}">${esc(c.effective_severity)}</span>
            </div>
            <div style="margin-top:4px;">${(c.mechanisms || []).map(m => `<span class="pill">${esc(m)}</span>`).join("")}</div>
            ${trigs ? `<div class="small" style="color:#fca5a5; margin-top:4px;">Escalation trigger: ${trigs}</div>` : ""}
            <div class="small" style="margin-top:4px;">${esc(c.description)}</div>
          </div>
        `;
      }).join("")
    : `<div class="small">No pairwise drug interactions detected for this patient's active medications.</div>`;

  const activeNames = ((graph.patient || {}).active_drugs || []).map(d => d.name);
  if (activeNames.length < 2) {
    document.getElementById("cnt-conv").textContent = "0";
    document.getElementById("subtab-convergence").innerHTML = `<div class="small">Add at least 2 medications to check overlapping side effects.</div>`;
  } else {
    const auditResp = await (await fetch("/api/audit", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({drugs: activeNames}),
    })).json();
    const convs = (auditResp.cq2 || {}).convergences || [];
    document.getElementById("cnt-conv").textContent = String(convs.length);
    document.getElementById("subtab-convergence").innerHTML = convs.length
      ? convs.map(c => `
          <div class="list-item">
            <div style="display:flex; justify-content:space-between;">
              <strong>${esc(c.adverse_effect)}</strong>
              <span class="pill major">${c.pair_count} overlapping pairs</span>
            </div>
            <div class="small" style="margin-top:4px;">Driven by: ${esc((c.pairs || []).join(" | "))}</div>
          </div>
        `).join("")
      : `<div class="small">No side effects converged across 2+ drug pairs.</div>`;
  }

  if (!activeNames.length) {
    document.getElementById("cnt-diet").textContent = "0";
    document.getElementById("subtab-dietary").innerHTML = `<div class="small">Add medications to check food &amp; herbal supplement risks.</div>`;
  } else {
    const dietResp = await (await fetch("/api/dietary", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({drugs: activeNames, foods: ["Grapefruit", "Alcohol", "St. John's Wort", "Vitamin K", "Potassium"]}),
    })).json();
    const flags = (dietResp.cq5 || {}).dietary_flags || [];
    document.getElementById("cnt-diet").textContent = String(flags.length);
    document.getElementById("subtab-dietary").innerHTML = flags.length
      ? flags.map(f => `
          <div class="list-item">
            <div><strong>${esc(f.drug)}</strong> + <span class="pill warn">${esc(f.food_or_supplement)}</span></div>
            <div class="small" style="margin-top:4px;">${esc(f.description)}</div>
          </div>
        `).join("")
      : `<div class="small">No common food/herbal flags (Grapefruit, Alcohol, St. John's Wort, Vitamin K) for these meds.</div>`;
  }
}

async function seedDemoPatient(presetKey) {
  const presets = {
    ckd_bleed: {
      patient_id: "demo_ckd_bleed",
      display_name: "Eleanor V. (AFib + GI Bleed + CKD)",
      age: 74,
      egfr: 42,
      add_drugs: ["Warfarin", "Aspirin", "Amiodarone", "Simvastatin", "Omeprazole"],
      conditions: ["Atrial Fibrillation", "GI Bleeding"],
      prior_adverse_effects: [{name: "Bleeding", severity: "Severe", suspected_drug: "Aspirin"}],
      allergies: [{name: "Dofetilide", reaction: "QTc prolongation"}]
    },
    cardio_nsaid: {
      patient_id: "demo_cardio_nsaid",
      display_name: "Marcus T. (Heart Failure + NSAID)",
      age: 68,
      egfr: 51,
      add_drugs: ["Metformin", "Lisinopril", "Furosemide", "Ibuprofen", "Digoxin"],
      conditions: ["Heart Failure", "Hypertension"],
      prior_adverse_effects: [{name: "Nephrotoxicity", severity: "Moderate"}],
      allergies: []
    }
  };
  const payload = presets[presetKey];
  if (!payload) return;
  const resp = await (await fetch("/api/patients", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
  })).json();
  if (resp.trace) appendTrace(resp.trace);
  await refreshPatients(payload.patient_id);
}

async function createPatient() {
  const pid = document.getElementById("new-pt-id").value.trim();
  const errEl = document.getElementById("new-pt-error");
  errEl.textContent = "";
  if (!pid) { errEl.textContent = "Patient ID is required (e.g. pt_elena_01)."; return; }
  const ageVal = document.getElementById("new-pt-age").value.trim();
  const egfrVal = document.getElementById("new-pt-egfr").value.trim();
  const payload = {
    patient_id: pid,
    display_name: document.getElementById("new-pt-name").value.trim() || pid,
    age: ageVal ? parseInt(ageVal, 10) : null,
    egfr: egfrVal ? parseFloat(egfrVal) : null,
    add_drugs: splitCsv("new-pt-drugs"),
    conditions: splitCsv("new-pt-conds"),
    prior_adverse_effects: splitCsv("new-pt-ades"),
    allergies: splitCsv("new-pt-allergies"),
  };
  const respRaw = await fetch("/api/patients", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
  });
  const resp = await respRaw.json();
  if (resp.trace) appendTrace(resp.trace);
  if (!respRaw.ok || resp.detail) {
    errEl.textContent = JSON.stringify(resp.detail || resp);
    return;
  }
  closeNewPatientModal();
  ["new-pt-id", "new-pt-name", "new-pt-age", "new-pt-egfr", "new-pt-drugs", "new-pt-conds", "new-pt-ades", "new-pt-allergies"].forEach(id => {
    document.getElementById(id).value = "";
  });
  await refreshPatients(pid);
}

async function commitPatientState() {
  if (!ACTIVE_PATIENT_ID) { openNewPatientModal(); return; }
  const payload = {
    add_drugs: splitCsv("mut-drugs"),
    conditions: splitCsv("mut-conds"),
    prior_adverse_effects: splitCsv("mut-ades"),
    allergies: splitCsv("mut-allergies"),
    turn: PT_CHAT_HISTORY.length + 1,
  };
  if (!payload.add_drugs.length && !payload.conditions.length && !payload.prior_adverse_effects.length && !payload.allergies.length) {
    document.getElementById("mut-diagnostics").innerHTML = `<span style="color:#fcd34d;">Enter at least one medication, condition, side effect, or allergy above.</span>`;
    return;
  }
  const resp = await (await fetch(`/api/patients/${encodeURIComponent(ACTIVE_PATIENT_ID)}/state`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
  })).json();
  if (resp.trace) appendTrace(resp.trace);
  const gr = (resp.upsert || {}).grounding || {};
  const unres = gr.unresolved || {};
  const unresItems = [...(unres.add_drugs || []), ...(unres.conditions || []), ...(unres.prior_adverse_effects || []), ...(unres.allergies || [])];
  const blocked = (gr.blocked_by_allergy || []).map(b => b.name);
  let diag = `<span style="color:#86efac;">Saved verified updates to ${esc(ACTIVE_PATIENT_ID)}.rl.</span>`;
  if (blocked.length) diag += ` <span style="color:#fca5a5;">Blocked by allergy: ${esc(blocked.join(", "))}</span>`;
  if (unresItems.length) diag += ` <span style="color:#fcd34d;">Not found in 476-drug KB (skipped): ${esc(unresItems.join(", "))}</span>`;
  document.getElementById("mut-diagnostics").innerHTML = diag;
  ["mut-drugs", "mut-conds", "mut-ades", "mut-allergies"].forEach(id => {
    document.getElementById(id).value = "";
  });
  if (resp.graph) {
    await applyPatientGraphUpdate(resp.graph, CURRENT_PARETO);
  }
}

async function removePatientMed(drugName) {
  if (!ACTIVE_PATIENT_ID) return;
  const resp = await (await fetch(`/api/patients/${encodeURIComponent(ACTIVE_PATIENT_ID)}/state`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({remove_drugs: [drugName]}),
  })).json();
  if (resp.trace) appendTrace(resp.trace);
  CURRENT_PARETO = null;
  if (resp.graph) {
    await applyPatientGraphUpdate(resp.graph, null);
  }
}

function renderPatientDrawer(graph) {
  const p = graph.patient || {};
  const meds = (p.active_drugs || []).map(d =>
    `<span class="chip-x" style="border-color:rgba(56,189,248,0.45); color:#bae6fd;">${esc(d.name)} <button title="Remove medication" onclick="removePatientMed('${esc(d.name)}')">&times;</button></span>`
  ).join("") || `<span class="small">None yet</span>`;
  const conds = (p.conditions || []).map(c => `<span class="pill purple">${esc(c.name)}</span>`).join("") || `<span class="small">None</span>`;
  const ades = (p.prior_adverse_effects || []).map(e => `<span class="pill warn">${esc(e.name)}</span>`).join("") || `<span class="small">None</span>`;
  const allergies = (p.allergies || []).map(a => `<span class="pill major">${esc(a.name)} (${esc(a.reaction || "allergy")})</span>`).join("") || `<span class="small">None</span>`;

  const renalAlert = (p.egfr != null && p.egfr < 60)
    ? `<span class="pill warn" title="eGFR < 60 escalates nephrotoxic/hyperkalemic drug interactions">Reduced Kidney (eGFR ${p.egfr})</span>`
    : `<span class="pill">eGFR: ${p.egfr ?? "N/A"}</span>`;

  document.getElementById("pt-summary-badges").innerHTML = `
    <div class="list-item" style="margin-bottom:8px;">
      <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
        <strong>${esc(p.display_name || p.patient_id)}</strong>
        <span class="pill">Age ${p.age ?? "N/A"}</span>
      </div>
      <div style="margin-top:4px;">${renalAlert} <span class="pill ${(graph.conflicts || []).length ? "major" : "safe"}">${(graph.conflicts || []).length} DDIs</span></div>
    </div>
    <div class="small" style="margin-bottom:2px;">Active Medications:</div><div style="margin-bottom:6px;">${meds}</div>
    <div class="small" style="margin-bottom:2px;">Medical Conditions:</div><div style="margin-bottom:6px;">${conds}</div>
    <div class="small" style="margin-bottom:2px;">Past Side Effects:</div><div style="margin-bottom:6px;">${ades}</div>
    <div class="small" style="margin-bottom:2px;">Drug Allergies:</div><div>${allergies}</div>
  `;
  const escCount = (graph.conflicts || []).filter(c => c.effective_severity === "Contraindicated (Patient-Escalated)").length;
  document.getElementById("pt-graph-tag").textContent = `${p.patient_id} | ${(graph.conflicts || []).length} DDIs (${escCount} escalated)`;
}

const GRAPH_UI = {
  positionsByPatient: {},
  view: {tx: 0, ty: 0, scale: 1},
  filter: "all",
  selectedId: null,
  hoverNodeId: null,
  itemMap: {},
  adjacency: {},
  bound: false,
  drag: null,
};

function _svgPoint(svg, clientX, clientY) {
  const pt = svg.createSVGPoint();
  pt.x = clientX;
  pt.y = clientY;
  const ctm = svg.getScreenCTM();
  return ctm ? pt.matrixTransform(ctm.inverse()) : {x: 0, y: 0};
}

function setGraphFilter(filterVal) {
  GRAPH_UI.filter = filterVal;
  document.querySelectorAll("#graph-filter-group .graph-filter-btn").forEach(b => {
    b.classList.toggle("active", b.dataset.filter === filterVal);
  });
  if (CURRENT_PT_GRAPH) renderPatientSubgraph(CURRENT_PT_GRAPH, CURRENT_PARETO);
}

function zoomGraph(factor) {
  const cx = 380, cy = 220;
  const oldS = GRAPH_UI.view.scale;
  const newS = Math.max(0.45, Math.min(2.6, oldS * factor));
  const ratio = newS / oldS;
  GRAPH_UI.view.tx = cx - (cx - GRAPH_UI.view.tx) * ratio;
  GRAPH_UI.view.ty = cy - (cy - GRAPH_UI.view.ty) * ratio;
  GRAPH_UI.view.scale = newS;
  const vp = document.getElementById("graph-viewport");
  if (vp) vp.setAttribute("transform", `translate(${GRAPH_UI.view.tx}, ${GRAPH_UI.view.ty}) scale(${GRAPH_UI.view.scale})`);
}

function resetGraphView() {
  GRAPH_UI.view = {tx: 0, ty: 0, scale: 1};
  GRAPH_UI.selectedId = null;
  GRAPH_UI.hoverNodeId = null;
  if (ACTIVE_PATIENT_ID) delete GRAPH_UI.positionsByPatient[ACTIVE_PATIENT_ID];
  if (CURRENT_PT_GRAPH) renderPatientSubgraph(CURRENT_PT_GRAPH, CURRENT_PARETO);
}

function _applyHoverHighlight(nodeId) {
  const svg = document.getElementById("patient-svg");
  if (!svg) return;
  const neighbors = nodeId ? (GRAPH_UI.adjacency[nodeId] || new Set()) : null;
  svg.querySelectorAll("[data-node-id]").forEach(el => {
    const nid = el.getAttribute("data-node-id");
    const keep = !nodeId || nid === nodeId || neighbors.has(nid);
    el.classList.toggle("is-dimmed", !keep);
  });
  svg.querySelectorAll("[data-src][data-tgt]").forEach(el => {
    const s = el.getAttribute("data-src");
    const t = el.getAttribute("data-tgt");
    const keep = !nodeId || s === nodeId || t === nodeId;
    el.classList.toggle("is-dimmed", !keep);
  });
}

function _bindGraphInteractions() {
  if (GRAPH_UI.bound) return;
  const svg = document.getElementById("patient-svg");
  if (!svg) return;
  GRAPH_UI.bound = true;

  svg.addEventListener("pointerdown", evt => {
    if (evt.button !== 0) return;
    const nodeEl = evt.target.closest("[data-node-id]");
    const edgeEl = evt.target.closest("[data-inspect-key]");
    const pt = _svgPoint(svg, evt.clientX, evt.clientY);

    if (nodeEl) {
      const nid = nodeEl.getAttribute("data-node-id");
      const pid = ACTIVE_PATIENT_ID || "_default";
      const posMap = GRAPH_UI.positionsByPatient[pid] || {};
      const cur = posMap[nid] || {x: 0, y: 0};
      const worldX = (pt.x - GRAPH_UI.view.tx) / GRAPH_UI.view.scale;
      const worldY = (pt.y - GRAPH_UI.view.ty) / GRAPH_UI.view.scale;
      GRAPH_UI.drag = {
        mode: "node",
        nodeId: nid,
        inspectKey: nodeEl.getAttribute("data-inspect-key"),
        startClientX: evt.clientX,
        startClientY: evt.clientY,
        offsetX: cur.x - worldX,
        offsetY: cur.y - worldY,
        moved: false,
      };
      svg.setPointerCapture(evt.pointerId);
    } else {
      GRAPH_UI.drag = {
        mode: "pan",
        inspectKey: edgeEl ? edgeEl.getAttribute("data-inspect-key") : null,
        startClientX: evt.clientX,
        startClientY: evt.clientY,
        startPtX: pt.x,
        startPtY: pt.y,
        origTx: GRAPH_UI.view.tx,
        origTy: GRAPH_UI.view.ty,
        moved: false,
      };
      svg.classList.add("panning");
      svg.setPointerCapture(evt.pointerId);
    }
  });

  svg.addEventListener("pointermove", evt => {
    const d = GRAPH_UI.drag;
    if (d) {
      const distPx = Math.hypot(evt.clientX - d.startClientX, evt.clientY - d.startClientY);
      if (distPx > 3) d.moved = true;
      const pt = _svgPoint(svg, evt.clientX, evt.clientY);
      if (d.mode === "node" && d.moved) {
        const pid = ACTIVE_PATIENT_ID || "_default";
        const posMap = (GRAPH_UI.positionsByPatient[pid] ||= {});
        posMap[d.nodeId] = {
          x: (pt.x - GRAPH_UI.view.tx) / GRAPH_UI.view.scale + d.offsetX,
          y: (pt.y - GRAPH_UI.view.ty) / GRAPH_UI.view.scale + d.offsetY,
        };
        if (CURRENT_PT_GRAPH) renderPatientSubgraph(CURRENT_PT_GRAPH, CURRENT_PARETO);
      } else if (d.mode === "pan" && d.moved) {
        GRAPH_UI.view.tx = d.origTx + (pt.x - d.startPtX);
        GRAPH_UI.view.ty = d.origTy + (pt.y - d.startPtY);
        const vp = document.getElementById("graph-viewport");
        if (vp) vp.setAttribute("transform", `translate(${GRAPH_UI.view.tx}, ${GRAPH_UI.view.ty}) scale(${GRAPH_UI.view.scale})`);
      }
      return;
    }

    const nodeEl = evt.target.closest("[data-node-id]");
    const hoverId = nodeEl ? nodeEl.getAttribute("data-node-id") : null;
    if (hoverId !== GRAPH_UI.hoverNodeId) {
      GRAPH_UI.hoverNodeId = hoverId;
      _applyHoverHighlight(hoverId);
    }
  });

  const endDrag = evt => {
    const d = GRAPH_UI.drag;
    if (!d) return;
    GRAPH_UI.drag = null;
    svg.classList.remove("panning");
    try { svg.releasePointerCapture(evt.pointerId); } catch (_) {}
    if (!d.moved && d.inspectKey) {
      GRAPH_UI.selectedId = d.nodeId || d.inspectKey;
      const item = GRAPH_UI.itemMap[d.inspectKey];
      if (item) inspectGraphItem(item.kind, item.label, item.detail);
      if (CURRENT_PT_GRAPH) renderPatientSubgraph(CURRENT_PT_GRAPH, CURRENT_PARETO);
    }
  };
  svg.addEventListener("pointerup", endDrag);
  svg.addEventListener("pointercancel", endDrag);
  svg.addEventListener("pointerleave", () => {
    if (!GRAPH_UI.drag && GRAPH_UI.hoverNodeId) {
      GRAPH_UI.hoverNodeId = null;
      _applyHoverHighlight(null);
    }
  });

  svg.addEventListener("wheel", evt => {
    evt.preventDefault();
    const factor = evt.deltaY < 0 ? 1.12 : 1 / 1.12;
    const pt = _svgPoint(svg, evt.clientX, evt.clientY);
    const oldS = GRAPH_UI.view.scale;
    const newS = Math.max(0.45, Math.min(2.6, oldS * factor));
    const ratio = newS / oldS;
    GRAPH_UI.view.tx = pt.x - (pt.x - GRAPH_UI.view.tx) * ratio;
    GRAPH_UI.view.ty = pt.y - (pt.y - GRAPH_UI.view.ty) * ratio;
    GRAPH_UI.view.scale = newS;
    const vp = document.getElementById("graph-viewport");
    if (vp) vp.setAttribute("transform", `translate(${GRAPH_UI.view.tx}, ${GRAPH_UI.view.ty}) scale(${GRAPH_UI.view.scale})`);
  }, {passive: false});
}

function jumpToDrugLookup(drugName) {
  if (!CURRENT_PT_GRAPH || !CURRENT_PT_GRAPH.patient) return;
  const all = (CURRENT_PT_GRAPH.patient.active_drugs || []).map(d => d.name);
  const rem = all.filter(n => n.toLowerCase() !== drugName.toLowerCase());
  document.getElementById("sub-target-input").value = drugName;
  document.getElementById("sub-remaining-input").value = rem.join(", ");
  switchTab("tools");
  runSubstituteTab();
}

async function applySingleSwapFromGraph(fromDrug, toDrug) {
  if (!ACTIVE_PATIENT_ID) return;
  const resp = await (await fetch(`/api/patients/${encodeURIComponent(ACTIVE_PATIENT_ID)}/state`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({remove_drugs: [fromDrug], add_drugs: [toDrug], turn: PT_CHAT_HISTORY.length + 1}),
  })).json();
  if (resp.trace) appendTrace(resp.trace);
  CURRENT_PARETO = null;
  if (resp.graph) {
    await applyPatientGraphUpdate(resp.graph, null);
  }
  await runPatientOptimize();
}

function inspectGraphItem(kind, label, detailHtml) {
  document.getElementById("pt-node-inspector").innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
      <strong>${esc(label)}</strong>
      <span class="pill mcp">${esc(kind)}</span>
    </div>
    <div class="small">${detailHtml}</div>
  `;
}

function _edgeLabelBadge(x, y, text, borderColor, textColor, inspectKey, srcId, tgtId) {
  const w = Math.max(48, text.length * 6.2 + 12);
  return `
    <g class="svg-edge-label" data-inspect-key="${inspectKey}" data-src="${esc(srcId)}" data-tgt="${esc(tgtId)}">
      <rect x="${x - w / 2}" y="${y - 9}" width="${w}" height="18" rx="6" fill="#0b1120" stroke="${borderColor}" stroke-width="1.2" opacity="0.96" />
      <text x="${x}" y="${y + 3.5}" text-anchor="middle" fill="${textColor}" font-size="9.5" font-weight="600">${esc(text)}</text>
    </g>
  `;
}

function renderPatientSubgraph(graph, optData) {
  _bindGraphInteractions();
  const svg = document.getElementById("patient-svg");
  const nodes = graph.nodes || [];
  const edges = graph.edges || [];
  if (!nodes.length) { svg.innerHTML = ""; return; }

  const showLabelsEl = document.getElementById("toggle-edge-labels");
  const showLabels = showLabelsEl ? showLabelsEl.checked : true;

  const pid = ACTIVE_PATIENT_ID || "_default";
  const savedPos = (GRAPH_UI.positionsByPatient[pid] ||= {});

  const cx = 380, cy = 220;
  const pos = {};
  const ptNode = nodes.find(n => n.kind === "Patient");
  if (ptNode) {
    pos[ptNode.id] = savedPos[ptNode.id] || (savedPos[ptNode.id] = {x: cx, y: cy});
  }

  const ringNodes = nodes.filter(n => n.kind !== "Patient");
  ringNodes.forEach((n, idx) => {
    if (savedPos[n.id]) {
      pos[n.id] = savedPos[n.id];
    } else {
      const angle = (2 * Math.PI * idx) / Math.max(1, ringNodes.length) - Math.PI / 2;
      const rx = 265, ry = 152;
      pos[n.id] = savedPos[n.id] = {x: cx + rx * Math.cos(angle), y: cy + ry * Math.sin(angle)};
    }
  });

  const candSwaps = [];
  if (optData && optData.pareto_plans && optData.pareto_plans.length) {
    const best = optData.pareto_plans[optData.pareto_plans.length - 1];
    (best.swaps || []).forEach(s => {
      const fromId = `drug:${s.from_norm}`;
      const fromPos = pos[fromId];
      if (fromPos) {
        const candId = `swap:${s.to_norm}`;
        const centerPos = pos[ptNode ? ptNode.id : ""] || {x: cx, y: cy};
        if (!savedPos[candId]) {
          const dx = fromPos.x - centerPos.x, dy = fromPos.y - centerPos.y;
          const len = Math.max(1, Math.hypot(dx, dy));
          savedPos[candId] = {
            x: fromPos.x + (dx / len) * 74,
            y: fromPos.y + (dy / len) * 56,
          };
        }
        candSwaps.push({...s, candId, fromId, fromPos, ...savedPos[candId]});
      }
    });
  }

  const defs = `
    <defs>
      <marker id="arr-med" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><polygon points="0 0, 7 3.5, 0 7" fill="#0284c7" /></marker>
      <marker id="arr-cond" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><polygon points="0 0, 7 3.5, 0 7" fill="#8b5cf6" /></marker>
      <marker id="arr-ade" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><polygon points="0 0, 7 3.5, 0 7" fill="#f97316" /></marker>
      <marker id="arr-allergy" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><polygon points="0 0, 7 3.5, 0 7" fill="#e11d48" /></marker>
      <marker id="arr-swap" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><polygon points="0 0, 7 3.5, 0 7" fill="#22c55e" /></marker>
    </defs>
  `;

  let edgesLayer = "";
  let labelsLayer = "";
  let nodesLayer = "";
  const itemMap = {};
  const adj = {};
  const addAdj = (a, b) => {
    (adj[a] ||= new Set()).add(b);
    (adj[b] ||= new Set()).add(a);
  };

  let ddiIdx = 0;
  edges.forEach((e, idx) => {
    const p1 = pos[e.source], p2 = pos[e.target];
    if (!p1 || !p2) return;

    const isEsc = e.type === "ESCALATED_RISK";
    const isDdi = isEsc || e.type === "DDI_CONFLICT";
    if (GRAPH_UI.filter === "escalated" && !isEsc) return;
    if (GRAPH_UI.filter === "ddi" && !isDdi) return;
    if (GRAPH_UI.filter === "patient" && isDdi) return;

    addAdj(e.source, e.target);
    const eKey = `edge_${idx}`;

    if (!isDdi) {
      let stroke = "#0284c7", textCol = "#7dd3fc", marker = "url(#arr-med)", dash = "", shortRel = e.type;
      if (e.type === "HAS_CONDITION") { stroke = "#8b5cf6"; textCol = "#ddd6fe"; marker = "url(#arr-cond)"; }
      else if (e.type === "PRIOR_ADE") { stroke = "#f97316"; textCol = "#fed7aa"; marker = "url(#arr-ade)"; }
      else if (e.type === "ALLERGIC_TO") { stroke = "#e11d48"; textCol = "#fecdd3"; marker = "url(#arr-allergy)"; dash = "4 2"; }

      const dx = p2.x - p1.x, dy = p2.y - p1.y;
      const dist = Math.max(1, Math.hypot(dx, dy));
      const ex = p2.x - (dx / dist) * 44;
      const ey = p2.y - (dy / dist) * 18;

      itemMap[eKey] = {
        kind: `Relation: ${e.type}`,
        label: `${e.source} -> ${e.target}`,
        detail: `Relationship type: <code>${esc(e.type)}</code> &bull; Attribute: <strong>${esc(e.label || "")}</strong>`,
      };

      const isSel = GRAPH_UI.selectedId === eKey;
      edgesLayer += `<g class="svg-edge" data-inspect-key="${eKey}" data-src="${esc(e.source)}" data-tgt="${esc(e.target)}"><line x1="${p1.x}" y1="${p1.y}" x2="${ex}" y2="${ey}" stroke="${stroke}" stroke-width="${isSel ? 3 : 1.6}" ${dash ? `stroke-dasharray="${dash}"` : ""} marker-end="${marker}" opacity="0.82" /></g>`;
      if (showLabels) {
        const lx = p1.x + dx * 0.54;
        const ly = p1.y + dy * 0.54;
        labelsLayer += _edgeLabelBadge(lx, ly, shortRel, stroke, textCol, eKey, e.source, e.target);
      }
    } else {
      const stroke = isEsc ? "#ef4444" : "#f59e0b";
      const textCol = isEsc ? "#fca5a5" : "#fde68a";
      const dash = isEsc ? "6 3" : "";
      const mx = (p1.x + p2.x) / 2, my = (p1.y + p2.y) / 2;
      const centerPos = pos[ptNode ? ptNode.id : ""] || {x: cx, y: cy};
      const vx = mx - centerPos.x, vy = my - centerPos.y;
      const vlen = Math.max(1, Math.hypot(vx, vy));
      const bow = 42 + (ddiIdx % 3) * 16;
      const qx = mx + (vx / vlen) * bow;
      const qy = my + (vy / vlen) * bow;
      ddiIdx++;

      const meta = e.meta || {};
      const mechs = (meta.mechanisms || []).join(", ");
      const effs = (meta.adverse_effects || []).join(", ");
      const trigs = (meta.escalation_triggers || []).map(t => t.reason).join("; ");
      const shortRel = isEsc ? "ESCALATED" : (meta.severity === "Major" ? "MAJOR DDI" : "DDI");

      itemMap[eKey] = {
        kind: isEsc ? "ESCALATED_RISK" : "DDI_CONFLICT",
        label: `${meta.drug_a || e.source} <-> ${meta.drug_b || e.target}`,
        detail: `Severity: <strong>${esc(e.label)}</strong><br/>` +
          (mechs ? `Mechanism: ${esc(mechs)}<br/>` : "") +
          (effs ? `Adverse Effects: ${esc(effs)}<br/>` : "") +
          (trigs ? `<span style="color:#fca5a5;">Patient Trigger: ${esc(trigs)}</span><br/>` : "") +
          `<div style="margin-top:4px;">${esc(meta.description || "")}</div>`,
      };

      const isSel = GRAPH_UI.selectedId === eKey;
      edgesLayer += `<g class="svg-edge" data-inspect-key="${eKey}" data-src="${esc(e.source)}" data-tgt="${esc(e.target)}"><path d="M ${p1.x} ${p1.y} Q ${qx} ${qy} ${p2.x} ${p2.y}" fill="none" stroke="${stroke}" stroke-width="${isSel ? 3.8 : (isEsc ? 2.6 : 1.7)}" ${dash ? `stroke-dasharray="${dash}"` : ""} opacity="0.82" /></g>`;
      if (showLabels) {
        const bx = 0.25 * p1.x + 0.5 * qx + 0.25 * p2.x;
        const by = 0.25 * p1.y + 0.5 * qy + 0.25 * p2.y;
        labelsLayer += _edgeLabelBadge(bx, by, shortRel, stroke, textCol, eKey, e.source, e.target);
      }
    }
  });

  // Pareto Swap Arrows + Emerald Nodes
  candSwaps.forEach((s, idx) => {
    addAdj(s.fromId, s.candId);
    const skey = `swap_edge_${idx}`;
    itemMap[skey] = {
      kind: "Relation: SWAP",
      label: `${s.from_drug} -> ${s.to_drug}`,
      detail: `Recommended same-class swap (${esc((s.shared_categories || []).join(", "))}). ${esc(s.reason)}.` +
        `<div style="margin-top:6px;"><button class="primary" style="padding:4px 10px; font-size:11.5px;" onclick="applySingleSwapFromGraph('${esc(s.from_drug)}','${esc(s.to_drug)}')">Apply Swap to Chart</button></div>`,
    };
    edgesLayer += `<g class="svg-edge" data-inspect-key="${skey}" data-src="${esc(s.fromId)}" data-tgt="${esc(s.candId)}"><line x1="${s.fromPos.x}" y1="${s.fromPos.y}" x2="${s.x}" y2="${s.y}" stroke="#22c55e" stroke-width="2.1" stroke-dasharray="4 3" marker-end="url(#arr-swap)" /></g>`;
    if (showLabels) {
      labelsLayer += _edgeLabelBadge((s.fromPos.x + s.x) / 2, (s.fromPos.y + s.y) / 2, "SWAP", "#22c55e", "#86efac", skey, s.fromId, s.candId);
    }

    const nkey = `cand_${idx}`;
    itemMap[nkey] = {
      kind: "Recommended Substitute",
      label: `${s.to_drug} (replaces ${s.from_drug})`,
      detail: `Shared class: ${esc((s.shared_categories || []).join(", "))}. Reason: ${esc(s.reason)}.` +
        `<div style="margin-top:6px;"><button class="primary" style="padding:4px 10px; font-size:11.5px;" onclick="applySingleSwapFromGraph('${esc(s.from_drug)}','${esc(s.to_drug)}')">Apply Swap to Chart</button></div>`,
    };
    const isSel = GRAPH_UI.selectedId === s.candId;
    const short = s.to_drug.length > 15 ? s.to_drug.slice(0, 13) + ".." : s.to_drug;
    nodesLayer += `<g class="svg-node" data-node-id="${esc(s.candId)}" data-inspect-key="${nkey}">`;
    nodesLayer += `<rect x="${s.x - 58}" y="${s.y - 13}" width="116" height="26" rx="13" fill="#052e16" stroke="#22c55e" stroke-width="${isSel ? 3 : 1.8}" />`;
    nodesLayer += `<text x="${s.x}" y="${s.y + 4}" text-anchor="middle" fill="#86efac" font-size="10.5" font-weight="600">+ ${esc(short)}</text>`;
    nodesLayer += `</g>`;
  });

  // Main Nodes
  nodes.forEach((n, idx) => {
    const p = pos[n.id];
    if (!p) return;
    let fill = "#0f172a", stroke = "#38bdf8", textFill = "#e0f2fe";
    if (n.kind === "Patient") { fill = "#1e293b"; stroke = "#e2e8f0"; textFill = "#f8fafc"; }
    else if (n.kind === "ConditionRef") { fill = "#2e1065"; stroke = "#a78bfa"; textFill = "#ede9fe"; }
    else if (n.kind === "AdverseEffectRef") { fill = "#431407"; stroke = "#fb923c"; textFill = "#ffedd5"; }
    else if (n.kind === "AllergyRef") { fill = "#4c0519"; stroke = "#fb7185"; textFill = "#ffe4e6"; }

    const relConflicts = (graph.conflicts || []).filter(c => `drug:${c.norm_a}` === n.id || `drug:${c.norm_b}` === n.id);
    const hasEscalated = relConflicts.some(c => c.effective_severity === "Contraindicated (Patient-Escalated)");
    if (n.kind === "DrugRef" && hasEscalated) { stroke = "#ef4444"; }

    let detail = "";
    if (n.kind === "Patient") {
      detail = `Patient ID: <code>${esc(graph.patient.patient_id)}</code> &bull; Age: ${n.meta.age ?? "N/A"} &bull; eGFR: ${n.meta.egfr ?? "N/A"}`;
    } else if (n.kind === "DrugRef") {
      detail = `DrugBank ID: <code>${esc(n.meta.drugbank_id)}</code> &bull; Dose: ${esc(n.meta.dose || "standard")}<br/>` +
        (relConflicts.length
          ? relConflicts.map(c => `<div><span class="pill ${c.effective_severity.includes("Contraindicated") ? "major" : "warn"}">${esc(c.effective_severity)}</span> ${esc(c.drug_a)} + ${esc(c.drug_b)} (${esc((c.mechanisms || []).join(", "))})</div>`).join("")
          : "No intra-regimen DDI conflicts.") +
        `<div style="margin-top:8px; display:flex; gap:6px; flex-wrap:wrap;">` +
        `<button class="secondary" style="padding:3px 9px; font-size:11px;" onclick="jumpToDrugLookup('${esc(n.label)}')">Find Safer Same-Class Peer</button>` +
        `<button class="secondary" style="padding:3px 9px; font-size:11px; color:#fca5a5;" onclick="removePatientMed('${esc(n.label)}')">Remove from Chart</button>` +
        `</div>`;
    } else if (n.kind === "ConditionRef") {
      detail = `Grounded condition: <code>${esc(n.meta.norm_name)}</code>`;
    } else if (n.kind === "AdverseEffectRef") {
      detail = `Past adverse effect severity: <strong>${esc(n.meta.severity)}</strong>` + (n.meta.suspected_drug_norm ? ` (suspected: <code>${esc(n.meta.suspected_drug_norm)}</code>)` : "");
    } else if (n.kind === "AllergyRef") {
      detail = `Allergy reaction: <strong>${esc(n.meta.reaction)}</strong> (excluded from swap suggestions)`;
    }

    const key = `node_${idx}`;
    itemMap[key] = {kind: n.kind, label: n.label, detail};
    const isSel = GRAPH_UI.selectedId === n.id;
    const short = n.label.length > 18 ? n.label.slice(0, 16) + ".." : n.label;
    nodesLayer += `<g class="svg-node" data-node-id="${esc(n.id)}" data-inspect-key="${key}">`;
    nodesLayer += `<rect x="${p.x - 66}" y="${p.y - 15}" width="132" height="30" rx="15" fill="${fill}" stroke="${isSel ? "#ffffff" : stroke}" stroke-width="${isSel ? 3 : (hasEscalated ? 2.4 : 1.6)}" />`;
    nodesLayer += `<text x="${p.x}" y="${p.y + 4}" text-anchor="middle" fill="${textFill}" font-size="11" font-weight="600">${esc(short)}</text>`;
    nodesLayer += `</g>`;
  });

  GRAPH_UI.itemMap = itemMap;
  GRAPH_UI.adjacency = adj;

  svg.innerHTML = `${defs}<g id="graph-viewport" transform="translate(${GRAPH_UI.view.tx}, ${GRAPH_UI.view.ty}) scale(${GRAPH_UI.view.scale})">${edgesLayer}${nodesLayer}${labelsLayer}</g>`;
  if (GRAPH_UI.hoverNodeId) _applyHoverHighlight(GRAPH_UI.hoverNodeId);
}

async function runPatientOptimize() {
  if (!ACTIVE_PATIENT_ID) { openNewPatientModal(); return; }
  const btn = document.getElementById("opt-btn");
  btn.disabled = true;
  btn.textContent = "Optimizing...";
  try {
    const resp = await (await fetch(`/api/patients/${encodeURIComponent(ACTIVE_PATIENT_ID)}/optimize`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: "{}",
    })).json();
    if (resp.trace) appendTrace(resp.trace);
    const opt = resp.optimization || {};
    CURRENT_PARETO = opt;
    if (resp.graph) {
      await applyPatientGraphUpdate(resp.graph, opt);
    }
    const base = opt.baseline || {};
    const plans = opt.pareto_plans || [];
    if (!plans.length) {
      document.getElementById("pt-pareto-panel").innerHTML = `<div class="list-item small">${esc(opt.note || "No safer swaps needed.")}</div>`;
      return;
    }
    document.getElementById("pt-pareto-panel").innerHTML =
      `<div class="small" style="margin-bottom:6px;">Current regimen: <strong>${base.conflict_count}</strong> conflicts (${base.escalated_conflict_count} escalated)</div>` +
      plans.map((p, idx) => {
        const swapList = (p.swaps || []).map(s => `<strong>${esc(s.from_drug)} &rarr; ${esc(s.to_drug)}</strong>`).join("<br/>") || "Keep current regimen";
        const label = p.budget_label === "max_1_swap" ? "1 Drug Change" : (p.budget_label === "max_2_swap" ? "2 Drug Changes" : "Optimal Plan");
        return `
          <div class="list-item" style="padding:8px 10px;">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
              <span class="pill safe">${esc(label)} (-${p.risk_reduction_pct}% risk)</span>
              ${p.swaps_used ? `<button class="secondary" style="padding:3px 9px; font-size:11px;" onclick="applyParetoPlan(${idx})">Apply Swap to Chart</button>` : ""}
            </div>
            <div class="small" style="margin-top:5px;">${swapList}</div>
            <div class="small" style="margin-top:3px;">After swap: ${p.conflict_count} conflicts (${p.escalated_conflict_count} escalated)</div>
          </div>
        `;
      }).join("");
  } finally {
    btn.disabled = false;
    btn.textContent = "Find Safer Swaps";
  }
}

async function applyParetoPlan(planIdx) {
  if (!ACTIVE_PATIENT_ID || !CURRENT_PARETO) return;
  const plan = (CURRENT_PARETO.pareto_plans || [])[planIdx];
  if (!plan || !plan.swaps || !plan.swaps.length) return;
  const removeDrugs = plan.swaps.map(s => s.from_drug);
  const addDrugs = plan.swaps.map(s => s.to_drug);
  const resp = await (await fetch(`/api/patients/${encodeURIComponent(ACTIVE_PATIENT_ID)}/state`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({remove_drugs: removeDrugs, add_drugs: addDrugs, turn: PT_CHAT_HISTORY.length + 1}),
  })).json();
  if (resp.trace) appendTrace(resp.trace);
  CURRENT_PARETO = null;
  if (resp.graph) {
    await applyPatientGraphUpdate(resp.graph, null);
  }
  await runPatientOptimize();
}

function askPatientSample(text) {
  document.getElementById("pt-chat-input").value = text;
  sendPatientChat();
}

async function sendPatientChat() {
  if (!ACTIVE_PATIENT_ID) { openNewPatientModal(); return; }
  const inp = document.getElementById("pt-chat-input");
  const msg = inp.value.trim();
  if (!msg) return;
  const apiKey = document.getElementById("gemini-key-input").value.trim();
  const model = document.getElementById("model-select").value;
  const btn = document.getElementById("pt-chat-btn");
  inp.value = "";
  const log = document.getElementById("pt-chat-log");
  log.innerHTML += `<div class="chat-msg chat-user"><div class="chat-body">${esc(msg)}</div></div>`;
  log.scrollTop = log.scrollHeight;
  btn.disabled = true;
  btn.textContent = "...";
  try {
    const resp = await (await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        message: msg,
        history: PT_CHAT_HISTORY,
        patient_id: ACTIVE_PATIENT_ID,
        api_key: apiKey || null,
        model,
      }),
    })).json();
    if (resp.error || resp.detail) {
      log.innerHTML += `<div class="chat-msg chat-bot"><div class="chat-body">Error: ${esc(resp.error || resp.detail)}</div></div>`;
      return;
    }
    PT_CHAT_HISTORY = resp.history || [];
    let pills = "";
    if (resp.trace && resp.trace.length) {
      const baseIdx = appendTrace(resp.trace);
      pills = `<div style="margin-bottom:4px;">` + resp.trace.map((t, off) =>
        `<span class="pill mcp" onclick="inspectTraceAt(${baseIdx + off})" title="Click to inspect raw MCP JSON">${esc(t.tool)}</span>`
      ).join("") + `</div>`;
    }
    log.innerHTML += `<div class="chat-msg chat-bot">${pills}<div class="chat-body">${renderMarkdownLite(resp.reply)}</div></div>`;
    log.scrollTop = log.scrollHeight;
    if (resp.patient_graph) {
      await applyPatientGraphUpdate(resp.patient_graph, CURRENT_PARETO);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "Send";
  }
}

/* ---------- TAB 2: STANDALONE LOOKUP & DISCOVERY ---------- */
function syncToolsFromPatient() {
  if (!CURRENT_PT_GRAPH || !CURRENT_PT_GRAPH.patient) {
    alert("Select or create a patient in Tab 1 first.");
    return;
  }
  const names = (CURRENT_PT_GRAPH.patient.active_drugs || []).map(d => d.name);
  if (!names.length) return;
  document.getElementById("audit-drugs-input").value = names.join(", ");
  document.getElementById("rep-regimen-input").value = names.join(", ");
  document.getElementById("sub-target-input").value = names[0];
  document.getElementById("sub-remaining-input").value = names.slice(1).join(", ");
  runStandaloneQuickAudit();
  runSubstituteTab();
  runRepurposeTab();
}

async function runMechanisticPair() {
  const a = document.getElementById("mech-drug-a").value.trim();
  const b = document.getElementById("mech-drug-b").value.trim();
  if (!a || !b) return;
  const resp = await (await fetch("/api/mechanistic", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({drug_a: a, drug_b: b}),
  })).json();
  if (resp.trace) appendTrace(resp.trace);
  const m = resp.mechanistic || {};
  if (m.error) {
    document.getElementById("mech-result").innerHTML = `<span style="color:#fca5a5;">${esc(m.error)}</span>`;
    return;
  }
  const cls = m.verdict === "UNRECORDED_MECHANISTICALLY_DISTINCT" ? "safe" : "major";
  document.getElementById("mech-result").innerHTML = `
    <span class="pill ${cls}">${esc(m.verdict)} (risk p=${m.mechanistic_risk_probability})</span>
    <div style="margin-top:4px;">${esc(m.explanation)}</div>
  `;
}

async function runStandaloneQuickAudit() {
  const btn = document.getElementById("audit-btn");
  if (btn) btn.disabled = true;
  try {
    const drugs = splitCsv("audit-drugs-input");
    const foods = splitCsv("diet-foods-input");
    const resp = await (await fetch("/api/audit", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({drugs, foods}),
    })).json();
    renderBottleneck(resp.cq3, drugs);
    renderConvergence(resp.cq2);
    renderDirect(resp.cq1);
    const flags = (resp.cq5 || {}).dietary_flags || [];
    document.getElementById("dietary-panel").innerHTML = flags.length
      ? flags.map(f => `
          <div class="list-item">
            <div><strong>${esc(f.drug)}</strong> + <span class="pill warn">${esc(f.food_or_supplement)}</span></div>
            <div class="small" style="margin-top:4px;">${esc(f.description)}</div>
          </div>
        `).join("")
      : `<div class="small">No dietary or supplement conflicts flagged.</div>`;
    appendTrace(resp.trace || []);
  } finally {
    if (btn) btn.disabled = false;
  }
}

function goSwapFromAudit(drugName) {
  const drugs = splitCsv("audit-drugs-input");
  const rem = drugs.filter(d => d.toLowerCase() !== drugName.toLowerCase());
  document.getElementById("sub-target-input").value = drugName;
  document.getElementById("sub-remaining-input").value = rem.join(", ");
  runSubstituteTab();
}

function renderBottleneck(cq3) {
  const unres = (cq3 || {}).unresolved || [];
  document.getElementById("unresolved-banner").innerHTML = unres.length
    ? `<div class="list-item" style="border-color:rgba(245,158,11,0.5); color:#fcd34d;">Unresolved outside 476-drug cohort: ${esc(unres.join(", "))}</div>`
    : "";
  const ranking = (cq3 || {}).ranking || [];
  const maxC = Math.max(1, ...ranking.map(r => r.regimen_conflicts));
  document.getElementById("bottleneck-panel").innerHTML = ranking.map(r => `
    <div class="bar-row">
      <div class="bar-label" title="${esc(r.drug)}"><strong>${esc(r.drug)}</strong></div>
      <div class="bar-track"><div class="bar-fill" style="width:${(r.regimen_conflicts / maxC) * 100}%"></div></div>
      <span class="small">${r.regimen_conflicts} conflicts</span>
      <button class="secondary" onclick="goSwapFromAudit('${esc(r.drug)}')">Replace &rarr;</button>
    </div>
  `).join("") || `<div class="small">No conflicts found.</div>`;
}

function renderConvergence(cq2) {
  const list = (cq2 || {}).convergences || [];
  document.getElementById("convergence-panel").innerHTML = list.length
    ? list.map(c => `
        <div class="list-item">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <strong>${esc(c.adverse_effect)}</strong>
            <span class="pill major">${c.pair_count} overlapping pairs</span>
          </div>
          <div class="small" style="margin-top:4px;">Pairs: ${esc((c.pairs || []).join(" | "))}</div>
        </div>
      `).join("")
    : `<div class="small">No adverse effects converged across &ge; 2 pairs.</div>`;
}

function renderDirect(cq1) {
  const c1 = ((cq1 || {}).conflicts || []).map(c => `
    <div class="list-item">
      <div style="display:flex; justify-content:space-between;">
        <strong>${esc(c.drug_a)} + ${esc(c.drug_b)}</strong>
        <span class="pill ${c.severity === "Major" ? "major" : ""}">${esc(c.severity)}</span>
      </div>
      <div class="small" style="margin-top:4px;">${esc(c.description)}</div>
    </div>
  `).join("");
  document.getElementById("direct-panel").innerHTML = c1 || `<div class="small">No direct conflicts found.</div>`;
}

async function runSubstituteTab() {
  const target_drug = document.getElementById("sub-target-input").value.trim();
  const remaining_drugs = splitCsv("sub-remaining-input");
  const resp = await (await fetch("/api/substitute", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({target_drug, remaining_drugs}),
  })).json();
  appendTrace(resp.trace);
  const cq4 = resp.cq4;
  if (!cq4 || !cq4.target_resolved) {
    document.getElementById("substitute-panel").innerHTML = `<div class="small">Target drug not found in graph.</div>`;
    return;
  }
  const zero = cq4.zero_conflict_substitutes || [];
  const fb = cq4.lowest_conflict_fallback || [];
  if (zero.length) {
    document.getElementById("substitute-panel").innerHTML = zero.map(s => `
      <div class="list-item">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <strong>${esc(s.substitute)}</strong>
          <span class="pill safe">0 conflicts &bull; ${s.global_degree} DDIs</span>
        </div>
        <div class="small" style="margin-top:4px;">Class: ${esc((s.shared_categories || []).join(", "))}</div>
      </div>
    `).join("");
  } else if (fb.length) {
    document.getElementById("substitute-panel").innerHTML = `<div class="small" style="color:#fcd34d; margin-bottom:6px;">No zero-conflict peer found. Lowest-conflict options:</div>` + fb.map(s => `
      <div class="list-item">
        <div style="display:flex; justify-content:space-between;">
          <strong>${esc(s.substitute)}</strong>
          <span class="pill warn">${s.conflict_count} conflict(s)</span>
        </div>
        <div class="small">Conflicts with: ${esc((s.conflicting_drugs || []).join(", "))}</div>
      </div>
    `).join("");
  } else {
    document.getElementById("substitute-panel").innerHTML = `<div class="small">No approved same-class substitutes met the quality filter.</div>`;
  }
}

async function runRepurposeTab() {
  const disease = document.getElementById("rep-disease-input").value.trim();
  const regimen = splitCsv("rep-regimen-input");
  const target_drug = document.getElementById("rep-target-drug-input").value.trim();
  const resp = await (await fetch("/api/repurpose", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({disease, regimen, target_drug}),
  })).json();
  appendTrace(resp.trace || []);
  const cq7 = resp.cq7 || {}, cq8 = resp.cq8 || {};
  const c7 = (cq7.candidates || []).map(c => `<div class="list-item"><strong>${esc(c.candidate)}</strong> <span class="pill purple">${c.shared_targets} targets</span></div>`).join("") || `<div class="small">None</div>`;
  const c8 = (cq8.candidates || []).map(c => `<div class="list-item"><strong>${esc(c.candidate)}</strong> <span class="pill safe">${c.shared_targets} targets &bull; 0 DDI</span></div>`).join("") || `<div class="small">None</div>`;
  document.getElementById("repurpose-panel").innerHTML = `<div class="split"><div><div class="small" style="margin-bottom:6px;"><strong>All Candidates (${esc(disease)})</strong></div>${c7}</div><div><div class="small" style="margin-bottom:6px;"><strong>Safe With Regimen</strong></div>${c8}</div></div>`;

  const c6 = ((resp.cq6 || {}).matches || []).map(m => `<div class="list-item"><strong>${esc(target_drug)} &harr; ${esc(m.peer_drug)}</strong> <span class="pill purple">${m.shared_targets} shared targets</span></div>`).join("");
  const c9 = ((resp.cq9 || {}).collisions || []).map(e => `<div class="list-item"><strong>${esc(e.drug_a)} + ${esc(e.drug_b)}</strong> <span class="pill warn">${e.shared_enzymes} shared CYP enzymes</span></div>`).join("");
  document.getElementById("enzyme-target-panel").innerHTML = `<div class="small" style="margin-bottom:6px;"><strong>Cross-Class Shared Targets (${esc(target_drug)})</strong></div>${c6 || '<div class="small">None</div>'}<div class="small" style="margin:10px 0 6px;"><strong>Shared Metabolic Enzymes in Regimen</strong></div>${c9 || '<div class="small">None</div>'}`;
}

/* ---------- TAB 3: DEVELOPER / MCP INSPECTOR ---------- */
function inspectTraceAt(idx) {
  switchTab("trace");
  renderTraceTabs(idx);
}

async function checkGatewayHealth() {
  const out = document.getElementById("gw-health-out");
  out.textContent = "Checking gateway /health...";
  const resp = await (await fetch("/api/gateway/health")).json();
  out.innerHTML = resp.ok
    ? `<span style="color:#86efac;">Gateway healthy (${esc(resp.url)}): ${esc(resp.body)}</span>`
    : `<span style="color:#fca5a5;">Gateway error: ${esc(resp.error || resp.detail)}</span>`;
}

function setCypher(c) {
  document.getElementById("cypher-input").value = c;
  runCypher();
}

async function runCypher() {
  const cypher = document.getElementById("cypher-input").value;
  const resp = await (await fetch("/api/cypher", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({cypher}),
  })).json();
  document.getElementById("cypher-output").textContent = JSON.stringify(resp.result, null, 2);
  appendTrace(resp.trace);
}

function renderTraceTabs(activeIdx) {
  document.getElementById("trace-count-tag").textContent = `${LAST_TRACE.length} calls`;
  const tabs = document.getElementById("trace-tabs");
  if (!LAST_TRACE.length) { tabs.innerHTML = ""; return; }
  const idx = Math.max(0, Math.min(activeIdx, LAST_TRACE.length - 1));
  tabs.innerHTML = LAST_TRACE.map((t, i) => `
    <button class="tab ${i === idx ? "active" : ""}" onclick="renderTraceTabs(${i})">
      #${i + 1} ${esc(t.tool)} (${t.elapsed_ms}ms)
    </button>
  `).join("");
  document.getElementById("trace-json").textContent = JSON.stringify(LAST_TRACE[idx], null, 2);
}

init();

