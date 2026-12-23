import React, { useEffect, useState } from "react";
import { X } from "lucide-react";
import { api } from "../api";
import InteractiveGraphCanvas from "./InteractiveGraphCanvas";

export default function MedicineModal({ drugName, initialCountry = "ID", patientId = null, onClose }) {
  const [country, setCountry] = useState(initialCountry === "GLOBAL" ? "ID" : initialCountry);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [selectedItem, setSelectedItem] = useState(null);

  useEffect(() => {
    setCountry(initialCountry === "GLOBAL" ? "ID" : initialCountry);
  }, [initialCountry]);

  useEffect(() => {
    if (!drugName) return;
    setError("");
    setData(null);
    setSelectedItem(null);
    api.drugGraph(drugName, country, patientId).then(setData).catch((e) => setError(e.message));
  }, [drugName, country, patientId]);

  if (!drugName) return null;

  return (
    <div className="modal-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="modal-panel wide">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, marginBottom: 10, flexWrap: "wrap" }}>
          <div>
            <h3 style={{ margin: 0, fontSize: 17 }}>
              {data?.drug ? `${data.drug.name} (${data.drug.drugbank_id})` : `Medicine Explorer: ${drugName}`}
            </h3>
            {data && (
              <div style={{ marginTop: 4, display: "flex", flexWrap: "wrap", gap: 5 }}>
                <span className="tag tag-safe">Status: {data.drug.status}</span>
                <span className="tag num">{data.drug.degree} DDIs</span>
                {(data.categories || []).slice(0, 3).map((c) => (
                  <span key={c} className="tag tag-purple">{c}</span>
                ))}
              </div>
            )}
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <select style={{ width: 195 }} value={country} onChange={(e) => setCountry(e.target.value)}>
              <option value="ID">Indonesia (Apotek K24)</option>
              <option value="US">United States (openFDA)</option>
            </select>
            <button className="btn btn-sm" onClick={onClose}>
              <X size={14} /> Close
            </button>
          </div>
        </div>

        {error && <div className="tag tag-danger">{error}</div>}
        {!data && !error && <div className="muted">Loading medicine pharmacology graph &amp; commercial availability...</div>}

        {data && (
          <div className="grid-2" style={{ alignItems: "start" }}>
            <div>
              <InteractiveGraphCanvas
                graphKey={`med:${data.drug.norm_name}:${country}:${patientId || "none"}`}
                nodes={data.nodes || []}
                edges={data.edges || []}
                height={330}
                showFilters={false}
                selectedId={selectedItem?.id}
                onSelectItem={setSelectedItem}
              />
              <div className="row-box" style={{ marginTop: 8, marginBottom: 0 }}>
                {!selectedItem ? (
                  <span className="muted">Click any connected node or edge above (Indications, CYP Enzymes, Targets, Foods, or Patient DDIs).</span>
                ) : selectedItem.kind === "node" ? (
                  <div>
                    <strong>{selectedItem.data.label}</strong>{" "}
                    <span className="tag">{selectedItem.data.kind}</span>
                    {selectedItem.data.meta?.description && (
                      <div className="muted" style={{ marginTop: 4 }}>{selectedItem.data.meta.description}</div>
                    )}
                  </div>
                ) : (
                  <div>
                    <strong>{selectedItem.data.type}: {selectedItem.data.label}</strong>
                    {selectedItem.data.meta?.description && (
                      <div className="muted" style={{ marginTop: 4 }}>{selectedItem.data.meta.description}</div>
                    )}
                  </div>
                )}
              </div>
            </div>

            <div>
              <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 6 }}>
                Commercial Products — {data.formulary_source}
              </div>
              <div style={{ maxHeight: 205, overflowY: "auto", marginBottom: 12 }}>
                {(data.local_products || []).length ? (
                  data.local_products.map((p, idx) => (
                    <div key={idx} className="row-box">
                      <div style={{ display: "flex", justifyContent: "space-between", gap: 6, flexWrap: "wrap" }}>
                        <strong>{p.medicine_name || p.product_name}</strong>
                        <span className="tag tag-safe num">{p.price_display}</span>
                      </div>
                      <div className="muted" style={{ marginTop: 3 }}>
                        {p.pack_detail ? `Form/Pack: ${p.pack_detail}` : ""}
                        {p.brand ? ` · ${p.brand}` : ""}
                        {p.dosage && !p.pack_detail?.includes(p.dosage) ? ` · Dose: ${p.dosage}` : ""}
                      </div>
                    </div>
                  ))
                ) : (
                  <div className="row-box muted">No commercial products found in {data.formulary_source}.</div>
                )}
              </div>

              <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 6 }}>
                Patient Regimen DDIs &amp; Food Warnings
              </div>
              <div style={{ maxHeight: 165, overflowY: "auto" }}>
                {(data.patient_regimen_ddis || []).map((ddi, i) => (
                  <div key={`ddi-${i}`} className="row-box">
                    <span className={`tag ${ddi.effective_severity.includes("Contraindicated") ? "tag-danger" : "tag-warn"}`}>
                      {ddi.effective_severity}
                    </span>{" "}
                    with <strong>{ddi.drug_b}</strong>
                    <div className="muted" style={{ marginTop: 3 }}>{ddi.description}</div>
                  </div>
                ))}
                {(data.foods || []).map((f, i) => (
                  <div key={`fd-${i}`} className="row-box">
                    <span className="tag tag-warn">{f.name}</span>{" "}
                    <span className="muted">{f.description}</span>
                  </div>
                ))}
                {!(data.patient_regimen_ddis || []).length && !(data.foods || []).length && (
                  <div className="muted">No patient regimen DDIs or dietary warnings recorded.</div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

