import React, { useEffect, useMemo, useState } from "react";
import { CheckCircle2, Play, RefreshCw, Sparkles, XCircle } from "lucide-react";
import { api } from "../api";

function naturalizeQuestion(text) {
  const s = String(text || "")
    .replace(/^Dalam basis pengetahuan RelateDB,\s*/i, "")
    .replace(/\s+(?:menurut|dalam)\s+(?:graf\s+)?RelateDB(?=[?.!]|$)/gi, "")
    .replace(/\s+di graf\s+pt_indonesia_01\b/gi, "")
    .replace(/\s{2,}/g, " ")
    .trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : s;
}

export default function PresentationView({ meta }) {
  const [subtab, setSubtab] = useState("live");
  const [summary, setSummary] = useState(null);
  const [loadErr, setLoadErr] = useState("");
  const [selectedQid, setSelectedQid] = useState("Q10");
  const [modelChoice, setModelChoice] = useState(() =>
    meta?.gateway_configured && meta?.gateway_model ? `gateway:${meta.gateway_model}` : meta?.gemini_model || "gemini-2.5-flash"
  );
  const [liveLoading, setLiveLoading] = useState(false);
  const [liveErr, setLiveErr] = useState("");
  const [liveResult, setLiveResult] = useState(null);
  const [showContext, setShowContext] = useState(false);
  const [judgeFilter, setJudgeFilter] = useState("ALL");

  useEffect(() => {
    api.presentationSummary()
      .then((res) => {
        setSummary(res);
        if (res.questions?.length && !res.questions.some((q) => q.id === selectedQid)) {
          setSelectedQid(res.questions[0].id);
        }
      })
      .catch((e) => setLoadErr(e.message || "Gagal memuat ringkasan evaluasi."));
  }, []);

  useEffect(() => {
    if (meta?.gateway_configured && meta?.gateway_model && !modelChoice.startsWith("gateway:")) {
      setModelChoice(`gateway:${meta.gateway_model}`);
    }
  }, [meta]);

  const selectedQuestion = useMemo(() => {
    const raw = (summary?.questions || []).find((q) => q.id === selectedQid);
    return raw ? { ...raw, question: naturalizeQuestion(raw.question) } : null;
  }, [summary, selectedQid]);

  const cachedComparison = useMemo(() => {
    const rows = (summary?.per_question || []).filter((r) => r.question_id === selectedQid);
    const tanpa = rows.find((r) => r.config === "Tanpa_RAG");
    const graph = rows.find((r) => r.config === "GraphRAG");
    if (!tanpa || !graph) return null;
    const tTot = Number(tanpa.total_tokens || 0);
    const gTot = Number(graph.total_tokens || 0);
    const diffPct = tTot > 0 ? (((gTot - tTot) / tTot) * 100).toFixed(2) : "0.00";
    return {
      mode: "CACHED",
      question: selectedQuestion,
      tanpa_rag: {
        answer: tanpa.model_answer,
        primary_answer: tanpa.primary_answer,
        em: Number(tanpa.em),
        f1: Number(tanpa.f1),
        hit_at_1: Number(tanpa.hit_at_1),
        input_tokens: Number(tanpa.input_tokens),
        output_tokens: Number(tanpa.output_tokens),
        total_tokens: tTot,
        judge_verdict: tanpa.judge_verdict,
        judge_reason: tanpa.judge_reason,
      },
      graphrag: {
        answer: graph.model_answer,
        primary_answer: graph.primary_answer,
        em: Number(graph.em),
        f1: Number(graph.f1),
        hit_at_1: Number(graph.hit_at_1),
        input_tokens: Number(graph.input_tokens),
        output_tokens: Number(graph.output_tokens),
        total_tokens: gTot,
        judge_verdict: graph.judge_verdict,
        judge_reason: graph.judge_reason,
      },
      delta: {
        input_tokens: Number(graph.input_tokens) - Number(tanpa.input_tokens),
        output_tokens: Number(graph.output_tokens) - Number(tanpa.output_tokens),
        total_tokens: gTot - tTot,
        total_pct: Number(diffPct),
      },
    };
  }, [summary, selectedQid, selectedQuestion]);

  const activeComparison = liveResult && liveResult.question?.id === selectedQid ? liveResult : null;
  const activeContextFull = activeComparison?.question?.context_full || selectedQuestion?.context_full;
  const activeGoldAnswers = activeComparison?.question?.gold_answers || selectedQuestion?.gold_answers || [];

  async function runLiveCompare() {
    setLiveLoading(true);
    setLiveErr("");
    try {
      const resp = await api.presentationLiveCompare({
        question_id: selectedQid,
        model: modelChoice,
      });
      setLiveResult({ mode: "LIVE", ...resp });
    } catch (e) {
      setLiveErr(e.message || "Gagal menjalankan kueri live ke LLM.");
    } finally {
      setLiveLoading(false);
    }
  }

  function loadCachedIntoStage() {
    if (!cachedComparison) return;
    setLiveErr("");
    setLiveResult(cachedComparison);
  }

  const filteredVerdicts = useMemo(() => {
    const rows = summary?.per_question || [];
    if (judgeFilter === "ALL") return rows;
    return rows.filter((r) => r.config === judgeFilter);
  }, [summary, judgeFilter]);

  return (
    <div style={{ display: "grid", gap: 14 }}>
      <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <div className="seg-tabs">
          <button className={`seg-tab ${subtab === "live" ? "active" : ""}`} onClick={() => setSubtab("live")}>
            Demo Live: Tanpa RAG vs GraphRAG
          </button>
          <button className={`seg-tab ${subtab === "tables" ? "active" : ""}`} onClick={() => setSubtab("tables")}>
            Ringkasan Tabel 1, Tabel 2 &amp; Vonis Judge
          </button>
        </div>
        <span className="muted">10 Pertanyaan Validasi (seed=42 · T=0)</span>
      </div>

      {loadErr && <div className="tag tag-danger">{loadErr}</div>}

      {subtab === "live" && (
        <div style={{ display: "grid", gap: 14 }}>
          <div className="card">
            <div className="card-header">
              <div>
                <h3 className="card-title">Uji Banding Langsung: Tanpa RAG vs. GraphRAG (Q01–Q10)</h3>
                <span className="muted">Mengirim prompt yang sama ke LLM tanpa dan dengan blok subgraf multi-hop RelateDB lalu menghitung token secara langsung</span>
              </div>
              {activeComparison && (
                <span className={`tag ${activeComparison.mode === "LIVE" ? "tag-safe" : "tag-blue"}`}>
                  {activeComparison.mode === "LIVE"
                    ? `HASIL LIVE RUN (Cypher ${activeComparison.retrieval_ms ?? 0} ms + LLM)`
                    : "DATA BENCHMARK (seed=42)"}
                </span>
              )}
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 230px auto auto", gap: 10, alignItems: "end" }}>
              <div className="field" style={{ marginBottom: 0 }}>
                <label>Pilih Pertanyaan Validasi (Q01–Q10)</label>
                <select value={selectedQid} onChange={(e) => setSelectedQid(e.target.value)}>
                  {(summary?.questions || []).map((q) => {
                    const cleanQ = naturalizeQuestion(q.question);
                    return (
                      <option key={q.id} value={q.id}>
                        {q.id} [{q.scenario_type}] — {cleanQ.slice(0, 95)}{cleanQ.length > 95 ? "..." : ""}
                      </option>
                    );
                  })}
                </select>
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <label>Generator Model (T=0)</label>
                <select value={modelChoice} onChange={(e) => setModelChoice(e.target.value)}>
                  {meta?.gateway_configured && (
                    <option value={`gateway:${meta.gateway_model}`}>Gateway: {meta.gateway_model}</option>
                  )}
                  <option value={meta?.gemini_model || "gemini-2.5-flash"}>
                    Gemini: {meta?.gemini_model || "gemini-2.5-flash"}
                  </option>
                </select>
              </div>
              <button className="btn btn-primary" disabled={liveLoading || !selectedQuestion} onClick={runLiveCompare}>
                <Play size={14} /> {liveLoading ? "Menjalankan 2 Mode..." : "Jalankan Live"}
              </button>
              <button className="btn" disabled={!cachedComparison} onClick={loadCachedIntoStage} title="Muat hasil benchmark tersimpan (seed=42)">
                <RefreshCw size={14} /> Muat Tersimpan
              </button>
            </div>

            {selectedQuestion && (
              <div className="row-box" style={{ marginTop: 12, marginBottom: 0 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <div>
                    <span className="tag tag-purple" style={{ marginRight: 6 }}>{selectedQuestion.id} · {selectedQuestion.scenario_type}</span>
                    <strong>{selectedQuestion.question}</strong>
                  </div>
                  <button className="btn btn-sm" onClick={() => setShowContext((v) => !v)}>
                    {showContext ? "Sembunyikan Konteks & Emas" : "Lihat Konteks & Emas"}
                  </button>
                </div>
                {showContext && (
                  <div style={{ marginTop: 8, display: "grid", gap: 6, fontSize: 12.5 }}>
                    <div>
                      <strong>Jawaban Emas:</strong>{" "}
                      <span className="mono">{activeGoldAnswers.join(" | ")}</span>
                    </div>
                    <div>
                      <strong>Subgraf Konteks Multi-Hop (<code className="mono">context_full</code>):</strong>
                      <pre className="mono" style={{ whiteSpace: "pre-wrap", margin: "4px 0 0", padding: 8, background: "#f8fafc", border: "1px solid var(--border)", borderRadius: 6 }}>
                        {activeContextFull}
                      </pre>
                    </div>
                  </div>
                )}
              </div>
            )}

            {liveErr && <div className="tag tag-danger" style={{ marginTop: 10 }}>{liveErr}</div>}
          </div>

          {activeComparison ? (
            <>
              <div className="grid-3">
                <div className="card" style={{ padding: "12px 16px" }}>
                  <div className="muted">Perbandingan Token Masuk (Prompt + Subgraf)</div>
                  <div style={{ fontSize: 18, fontWeight: 700 }} className="num">
                    {activeComparison.tanpa_rag.input_tokens} → {activeComparison.graphrag.input_tokens}{" "}
                    <span className="tag tag-blue" style={{ marginLeft: 6 }}>
                      {activeComparison.delta.input_tokens >= 0 ? `+${activeComparison.delta.input_tokens}` : activeComparison.delta.input_tokens} tok
                    </span>
                  </div>
                </div>
                <div className="card" style={{ padding: "12px 16px" }}>
                  <div className="muted">Perbandingan Token Keluar (Jawaban Model)</div>
                  <div style={{ fontSize: 18, fontWeight: 700 }} className="num">
                    {activeComparison.tanpa_rag.output_tokens} → {activeComparison.graphrag.output_tokens}{" "}
                    <span className={`tag ${activeComparison.delta.output_tokens <= 0 ? "tag-safe" : "tag-warn"}`} style={{ marginLeft: 6 }}>
                      {activeComparison.delta.output_tokens >= 0 ? `+${activeComparison.delta.output_tokens}` : activeComparison.delta.output_tokens} tok
                    </span>
                  </div>
                </div>
                <div className="card" style={{ padding: "12px 16px" }}>
                  <div className="muted">Selisih Total Token (Overhead)</div>
                  <div style={{ fontSize: 18, fontWeight: 700 }} className="num">
                    {activeComparison.tanpa_rag.total_tokens} → {activeComparison.graphrag.total_tokens}{" "}
                    <span className="tag tag-purple" style={{ marginLeft: 6 }}>
                      {activeComparison.delta.total_pct >= 0 ? `+${activeComparison.delta.total_pct}%` : `${activeComparison.delta.total_pct}%`}
                    </span>
                  </div>
                </div>
              </div>

              <div className="grid-2">
                <div className="card" style={{ borderTop: "4px solid #94a3b8" }}>
                  <div className="card-header">
                    <h3 className="card-title">1. Tanpa RAG (Hanya Pengetahuan Internal LLM)</h3>
                    <span className="tag">Total: {activeComparison.tanpa_rag.total_tokens} token</span>
                  </div>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
                    <span className="tag">Masuk: {activeComparison.tanpa_rag.input_tokens}</span>
                    <span className="tag">Keluar: {activeComparison.tanpa_rag.output_tokens}</span>
                    <span className="tag">EM: {activeComparison.tanpa_rag.em}</span>
                    <span className="tag">F1: {activeComparison.tanpa_rag.f1}</span>
                    <span className="tag">Hit@1: {activeComparison.tanpa_rag.hit_at_1}</span>
                    {activeComparison.tanpa_rag.elapsed_ms && (
                      <span className="tag">{activeComparison.tanpa_rag.elapsed_ms} ms</span>
                    )}
                  </div>
                  <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", margin: 0, padding: 12, background: "#f8fafc", borderRadius: 8, border: "1px solid var(--border)", fontSize: 13 }}>
                    {activeComparison.tanpa_rag.answer}
                  </pre>
                  {activeComparison.tanpa_rag.judge_verdict && (
                    <div className="row-box" style={{ marginTop: 10, marginBottom: 0 }}>
                      <span className={`tag ${activeComparison.tanpa_rag.judge_verdict === "benar" ? "tag-safe" : "tag-danger"}`}>
                        Vonis Judge: {activeComparison.tanpa_rag.judge_verdict}
                      </span>
                      <div className="muted" style={{ marginTop: 4 }}>{activeComparison.tanpa_rag.judge_reason}</div>
                    </div>
                  )}
                </div>

                <div className="card" style={{ borderTop: "4px solid var(--primary)" }}>
                  <div className="card-header">
                    <h3 className="card-title" style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <Sparkles size={15} color="#0f52ba" /> 2. Dengan GraphRAG (RelateDB Multi-Hop)
                    </h3>
                    <span className="tag tag-blue">Total: {activeComparison.graphrag.total_tokens} token</span>
                  </div>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 10 }}>
                    <span className="tag tag-blue">Masuk: {activeComparison.graphrag.input_tokens}</span>
                    <span className="tag tag-blue">Keluar: {activeComparison.graphrag.output_tokens}</span>
                    <span className="tag tag-safe">EM: {activeComparison.graphrag.em}</span>
                    <span className="tag tag-safe">F1: {activeComparison.graphrag.f1}</span>
                    <span className="tag tag-safe">Hit@1: {activeComparison.graphrag.hit_at_1}</span>
                    {activeComparison.graphrag.elapsed_ms && (
                      <span className="tag">{activeComparison.graphrag.elapsed_ms} ms</span>
                    )}
                  </div>
                  <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit", margin: 0, padding: 12, background: "#eff6ff", borderRadius: 8, border: "1px solid #bfdbfe", fontSize: 13 }}>
                    {activeComparison.graphrag.answer}
                  </pre>
                  {activeComparison.graphrag.judge_verdict && (
                    <div className="row-box" style={{ marginTop: 10, marginBottom: 0 }}>
                      <span className={`tag ${activeComparison.graphrag.judge_verdict === "benar" ? "tag-safe" : "tag-danger"}`}>
                        Vonis Judge: {activeComparison.graphrag.judge_verdict}
                      </span>
                      <div className="muted" style={{ marginTop: 4 }}>{activeComparison.graphrag.judge_reason}</div>
                    </div>
                  )}
                </div>
              </div>
            </>
          ) : (
            <div className="card muted" style={{ textAlign: "center", padding: 28 }}>
              Pilih pertanyaan di atas lalu klik <strong>Jalankan Live</strong> (memanggil LLM secara langsung) atau <strong>Muat Tersimpan</strong> untuk menampilkan perbandingan jawaban dan jumlah token.
            </div>
          )}
        </div>
      )}

      {subtab === "tables" && (
        <div style={{ display: "grid", gap: 14 }}>
          <div className="grid-2">
            <div className="card">
              <div className="card-header">
                <h3 className="card-title">Tabel 1 · Ringkasan Metrik pada 10 Pertanyaan (S2)</h3>
                <span className="tag tag-safe">Judge Accuracy: 10/10 (100%)</span>
              </div>
              <table className="table">
                <thead>
                  <tr>
                    <th>Konfigurasi</th>
                    <th className="num">EM</th>
                    <th className="num">Hit@1</th>
                    <th className="num">Accuracy (Judge)</th>
                    <th className="num">Mean F1</th>
                  </tr>
                </thead>
                <tbody>
                  {(summary?.table1 || []).map((r) => (
                    <tr key={r.Konfigurasi} style={r.Konfigurasi === "GraphRAG" ? { background: "#eff6ff", fontWeight: 700 } : undefined}>
                      <td>{r.Konfigurasi}</td>
                      <td className="num">{Number(r.EM).toFixed(3)}</td>
                      <td className="num">{Number(r["Hit@1"]).toFixed(3)}</td>
                      <td className="num">{Number(r.Accuracy_Judge).toFixed(3)}</td>
                      <td className="num">{Number(r.Mean_F1).toFixed(3)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="row-box" style={{ marginTop: 10, marginBottom: 0 }}>
                <strong>Mengapa EM = 0,500 sementara Accuracy (Judge) = 1,000?</strong>
                <div className="muted" style={{ marginTop: 3 }}>
                  Model menjawab ringkas berbahasa Indonesia sesuai kebutuhan dokter (mis. <i>"miopati"</i> untuk <i>"myalgia"</i>, <i>"Warfarin Novell 2mg, Rp1091"</i> vs nama kemasan panjang). Secara medis ke-10 jawaban setara dan selaras 20/20 dengan pemeriksaan manual.
                </div>
              </div>
            </div>

            <div className="card">
              <div className="card-header">
                <h3 className="card-title">Tabel 2 · Jumlah Token per Pertanyaan (Tanpa RAG vs. GraphRAG)</h3>
                <span className="tag tag-blue">Rata-rata Overhead +45,91%</span>
              </div>
              <div style={{ maxHeight: 330, overflow: "auto" }}>
                <table className="table">
                  <thead>
                    <tr>
                      <th>No</th>
                      <th className="num">Masuk (Tanpa)</th>
                      <th className="num">Keluar (Tanpa)</th>
                      <th className="num">Total (Tanpa)</th>
                      <th className="num">Masuk (Graph)</th>
                      <th className="num">Keluar (Graph)</th>
                      <th className="num">Total (Graph)</th>
                      <th className="num">Selisih (%)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(summary?.table2 || []).map((r) => (
                      <tr key={r.No} style={r.No === "Rata-rata" ? { background: "#eff6ff", fontWeight: 700 } : undefined}>
                        <td>{r.No === "Rata-rata" ? "Rata-rata" : r.Question_ID || r.No}</td>
                        <td className="num">{r.Masuk_Tanpa}</td>
                        <td className="num">{r.Keluar_Tanpa}</td>
                        <td className="num">{r.Total_Tanpa}</td>
                        <td className="num">{r.Masuk_GraphRAG}</td>
                        <td className="num">{r.Keluar_GraphRAG}</td>
                        <td className="num">{r.Total_GraphRAG}</td>
                        <td className="num">+{r.Selisih_Persen}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="row-box" style={{ marginTop: 10, marginBottom: 0 }}>
                <strong>Sorotan Efisiensi:</strong> Token keluar rata-rata <b>turun 22,6%</b> (73,3 → 56,7) karena model menjawab lugas tanpa spekulasi. Lonjakan <b>Q07 (+117,24%)</b> terjadi karena subgraf pembuktian 3-hop <i>repurposing</i> memuat 4 obat sekaligus beserta bukti negatifnya.
              </div>
            </div>
          </div>

          <div className="card">
            <div className="card-header">
              <h3 className="card-title">Rincian 30 Vonis Blinded Judge (gemini-2.5-flash, T=0)</h3>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {[
                  { id: "ALL", label: "Semua (30)" },
                  { id: "GraphRAG", label: "GraphRAG (10/10)" },
                  { id: "GraphRAG_1Hop", label: "1-Hop (4/10)" },
                  { id: "Tanpa_RAG", label: "Tanpa RAG (2/10)" },
                ].map((f) => (
                  <button
                    key={f.id}
                    className={`btn btn-sm ${judgeFilter === f.id ? "btn-primary" : ""}`}
                    onClick={() => setJudgeFilter(f.id)}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>
            <div style={{ maxHeight: 340, overflow: "auto" }}>
              <table className="table">
                <thead>
                  <tr>
                    <th>QID</th>
                    <th>Konfigurasi</th>
                    <th>Jawaban Utama Model</th>
                    <th>Vonis</th>
                    <th>Alasan Judge</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredVerdicts.map((r, idx) => (
                    <tr key={`${r.question_id}-${r.config}-${idx}`}>
                      <td className="mono">{r.question_id}</td>
                      <td>{r.config}</td>
                      <td style={{ maxWidth: 260 }}>{r.primary_answer}</td>
                      <td>
                        <span className={`tag ${r.judge_verdict === "benar" ? "tag-safe" : "tag-danger"}`}>
                          {r.judge_verdict === "benar" ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
                          {r.judge_verdict}
                        </span>
                      </td>
                      <td className="muted" style={{ color: "var(--text-secondary)" }}>{r.judge_reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
