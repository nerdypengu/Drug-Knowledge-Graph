import React, { useEffect, useMemo, useRef, useState } from "react";
import { RotateCcw, ZoomIn, ZoomOut } from "lucide-react";

const NODE_STYLES = {
  Patient: { fill: "#0f172a", stroke: "#0f172a", text: "#ffffff" },
  DrugCenter: { fill: "#0f52ba", stroke: "#0f52ba", text: "#ffffff" },
  DrugRef: { fill: "#eff6ff", stroke: "#2563eb", text: "#1e3a8a" },
  PastDrugRef: { fill: "#f8fafc", stroke: "#64748b", text: "#475569" },
  WashoutDrugRef: { fill: "#fef3c7", stroke: "#b45309", text: "#92400e" },
  SwapCandidate: { fill: "#f0fdf4", stroke: "#16a34a", text: "#166534" },
  ConditionRef: { fill: "#f5f3ff", stroke: "#7c3aed", text: "#5b21b6" },
  TherapeuticCategory: { fill: "#f5f3ff", stroke: "#7c3aed", text: "#5b21b6" },
  Disease: { fill: "#f5f3ff", stroke: "#7c3aed", text: "#5b21b6" },
  AdverseEffectRef: { fill: "#fffbeb", stroke: "#d97706", text: "#92400e" },
  Enzyme: { fill: "#fffbeb", stroke: "#d97706", text: "#92400e" },
  Target: { fill: "#fff7ed", stroke: "#ea580c", text: "#9a3412" },
  FoodOrSupplement: { fill: "#fffbeb", stroke: "#d97706", text: "#92400e" },
  AllergyRef: { fill: "#fef2f2", stroke: "#dc2626", text: "#991b1b" },
  PatientDrug: { fill: "#fef2f2", stroke: "#dc2626", text: "#991b1b" },
};

function shortText(s, max = 18) {
  const str = String(s || "");
  return str.length > max ? `${str.slice(0, max - 2)}..` : str;
}

export default function InteractiveGraphCanvas({
  graphKey,
  nodes = [],
  edges = [],
  paretoSwaps = [],
  conflicts = [],
  height = 420,
  showFilters = true,
  onSelectItem,
  selectedId,
}) {
  const svgRef = useRef(null);
  const [filter, setFilter] = useState("all");
  const [showLabels, setShowLabels] = useState(true);
  const [view, setView] = useState({ tx: 0, ty: 0, scale: 1 });
  const [positions, setPositions] = useState({});
  const [hoverNodeId, setHoverNodeId] = useState(null);
  const [dragState, setDragState] = useState(null);

  const vw = 760;
  const vh = height;
  const cx = vw / 2;
  const cy = vh / 2;

  const { allNodes, defaultPositions, adjacency } = useMemo(() => {
    const posMap = {};
    const center = nodes.find((n) => n.kind === "Patient" || n.kind === "DrugCenter");
    if (center) posMap[center.id] = { x: cx, y: cy };

    const ring = nodes.filter((n) => n !== center);
    const rx = vw * 0.34;
    const ry = vh * 0.35;
    ring.forEach((n, idx) => {
      const ang = (2 * Math.PI * idx) / Math.max(1, ring.length) - Math.PI / 2;
      posMap[n.id] = { x: cx + rx * Math.cos(ang), y: cy + ry * Math.sin(ang) };
    });

    const extraNodes = [];
    (paretoSwaps || []).forEach((s) => {
      const fromId = `drug:${s.from_norm}`;
      const fromPos = posMap[fromId];
      if (!fromPos) return;
      const candId = `swap:${s.to_norm}`;
      const dx = fromPos.x - cx;
      const dy = fromPos.y - cy;
      const len = Math.max(1, Math.hypot(dx, dy));
      posMap[candId] = { x: fromPos.x + (dx / len) * 78, y: fromPos.y + (dy / len) * 58 };
      extraNodes.push({
        id: candId,
        label: `+ ${s.to_drug}`,
        kind: "SwapCandidate",
        meta: s,
      });
    });

    const combinedNodes = [...nodes, ...extraNodes];
    const adj = {};
    const addAdj = (a, b) => {
      (adj[a] ||= new Set()).add(b);
      (adj[b] ||= new Set()).add(a);
    };
    edges.forEach((e) => addAdj(e.source, e.target));
    (paretoSwaps || []).forEach((s) => addAdj(`drug:${s.from_norm}`, `swap:${s.to_norm}`));

    return { allNodes: combinedNodes, defaultPositions: posMap, adjacency: adj };
  }, [nodes, paretoSwaps, edges, cx, cy, vw, vh]);

  useEffect(() => {
    setPositions(defaultPositions);
    setView({ tx: 0, ty: 0, scale: 1 });
    setHoverNodeId(null);
  }, [graphKey, defaultPositions]);

  function getPos(id) {
    return positions[id] || defaultPositions[id] || { x: cx, y: cy };
  }

  function svgPoint(clientX, clientY) {
    const svg = svgRef.current;
    if (!svg) return { x: 0, y: 0 };
    const pt = svg.createSVGPoint();
    pt.x = clientX;
    pt.y = clientY;
    const ctm = svg.getScreenCTM();
    return ctm ? pt.matrixTransform(ctm.inverse()) : { x: 0, y: 0 };
  }

  function zoom(factor, anchorX = cx, anchorY = cy) {
    setView((prev) => {
      const nextScale = Math.max(0.45, Math.min(2.5, prev.scale * factor));
      const r = nextScale / prev.scale;
      return {
        tx: anchorX - (anchorX - prev.tx) * r,
        ty: anchorY - (anchorY - prev.ty) * r,
        scale: nextScale,
      };
    });
  }

  const filteredEdges = edges.filter((e) => {
    const isEsc = e.type === "ESCALATED_RISK";
    const isDdi = isEsc || e.type === "DDI_CONFLICT";
    if (filter === "escalated") return isEsc;
    if (filter === "ddi") return isDdi;
    if (filter === "patient") return !isDdi;
    return true;
  });

  const activeNeighbors = hoverNodeId ? adjacency[hoverNodeId] || new Set() : null;

  function onPointerDown(e) {
    if (e.button !== 0) return;
    const nodeTarget = e.target.closest("[data-node-id]");
    const pt = svgPoint(e.clientX, e.clientY);
    if (nodeTarget) {
      const nid = nodeTarget.getAttribute("data-node-id");
      const cur = getPos(nid);
      const wx = (pt.x - view.tx) / view.scale;
      const wy = (pt.y - view.ty) / view.scale;
      setDragState({
        mode: "node",
        nodeId: nid,
        startX: e.clientX,
        startY: e.clientY,
        offX: cur.x - wx,
        offY: cur.y - wy,
        moved: false,
      });
      e.currentTarget.setPointerCapture(e.pointerId);
    } else {
      const edgeTarget = e.target.closest("[data-edge-idx]");
      const swapTarget = e.target.closest("[data-swap-idx]");
      setDragState({
        mode: "pan",
        edgeIdx: edgeTarget ? Number(edgeTarget.getAttribute("data-edge-idx")) : null,
        swapIdx: swapTarget ? Number(swapTarget.getAttribute("data-swap-idx")) : null,
        startX: e.clientX,
        startY: e.clientY,
        ptX: pt.x,
        ptY: pt.y,
        origTx: view.tx,
        origTy: view.ty,
        moved: false,
      });
      e.currentTarget.setPointerCapture(e.pointerId);
    }
  }

  function onPointerMove(e) {
    if (!dragState) {
      const nodeEl = e.target.closest("[data-node-id]");
      const hid = nodeEl ? nodeEl.getAttribute("data-node-id") : null;
      if (hid !== hoverNodeId) setHoverNodeId(hid);
      return;
    }
    const moved = dragState.moved || Math.hypot(e.clientX - dragState.startX, e.clientY - dragState.startY) > 3;
    const pt = svgPoint(e.clientX, e.clientY);
    if (dragState.mode === "node" && moved) {
      setDragState((d) => ({ ...d, moved: true }));
      setPositions((prev) => ({
        ...prev,
        [dragState.nodeId]: {
          x: (pt.x - view.tx) / view.scale + dragState.offX,
          y: (pt.y - view.ty) / view.scale + dragState.offY,
        },
      }));
    } else if (dragState.mode === "pan" && moved) {
      setDragState((d) => ({ ...d, moved: true }));
      setView((prev) => ({
        ...prev,
        tx: dragState.origTx + (pt.x - dragState.ptX),
        ty: dragState.origTy + (pt.y - dragState.ptY),
      }));
    }
  }

  function onPointerUp(e) {
    if (!dragState) return;
    try { e.currentTarget.releasePointerCapture(e.pointerId); } catch (_) {}
    if (!dragState.moved && onSelectItem) {
      if (dragState.mode === "node") {
        const nodeObj = allNodes.find((n) => n.id === dragState.nodeId);
        if (nodeObj) onSelectItem({ kind: "node", id: nodeObj.id, data: nodeObj });
      } else if (dragState.edgeIdx !== null && !Number.isNaN(dragState.edgeIdx)) {
        const edgeObj = filteredEdges[dragState.edgeIdx];
        if (edgeObj) onSelectItem({ kind: "edge", id: `edge_${dragState.edgeIdx}`, data: edgeObj });
      } else if (dragState.swapIdx !== null && !Number.isNaN(dragState.swapIdx)) {
        const sw = paretoSwaps[dragState.swapIdx];
        if (sw) onSelectItem({ kind: "swap", id: `swap_${dragState.swapIdx}`, data: sw });
      }
    }
    setDragState(null);
  }

  let ddiCounter = 0;

  return (
    <div>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
        {showFilters ? (
          <div className="seg-tabs">
            {[
              ["all", "All"],
              ["escalated", "Escalated"],
              ["ddi", "DDIs"],
              ["patient", "Patient Links"],
            ].map(([val, lbl]) => (
              <button
                key={val}
                type="button"
                className={`seg-tab ${filter === val ? "active" : ""}`}
                onClick={() => setFilter(val)}
              >
                {lbl}
              </button>
            ))}
          </div>
        ) : (
          <span className="muted">Drag nodes to inspect relationships</span>
        )}
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <label style={{ display: "flex", alignItems: "center", gap: 4, fontSize: 12, color: "var(--text-secondary)", cursor: "pointer" }}>
            <input type="checkbox" checked={showLabels} onChange={(e) => setShowLabels(e.target.checked)} />
            Labels
          </label>
          <button type="button" className="btn btn-sm" onClick={() => zoom(1.18)} title="Zoom in">
            <ZoomIn size={13} />
          </button>
          <button type="button" className="btn btn-sm" onClick={() => zoom(1 / 1.18)} title="Zoom out">
            <ZoomOut size={13} />
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => {
              setPositions(defaultPositions);
              setView({ tx: 0, ty: 0, scale: 1 });
            }}
            title="Reset layout"
          >
            <RotateCcw size={13} /> Reset
          </button>
        </div>
      </div>

      <svg
        ref={svgRef}
        className={`graph-surface ${dragState?.mode === "pan" ? "panning" : ""}`}
        style={{ height }}
        viewBox={`0 0 ${vw} ${vh}`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onPointerLeave={() => { if (!dragState) setHoverNodeId(null); }}
        onWheel={(e) => {
          e.preventDefault();
          const pt = svgPoint(e.clientX, e.clientY);
          zoom(e.deltaY < 0 ? 1.12 : 1 / 1.12, pt.x, pt.y);
        }}
      >
        <defs>
          <marker id="arr-blue" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
            <polygon points="0 0, 6 3, 0 6" fill="#2563eb" />
          </marker>
          <marker id="arr-purple" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
            <polygon points="0 0, 6 3, 0 6" fill="#7c3aed" />
          </marker>
          <marker id="arr-amber" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
            <polygon points="0 0, 6 3, 0 6" fill="#d97706" />
          </marker>
          <marker id="arr-red" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
            <polygon points="0 0, 6 3, 0 6" fill="#dc2626" />
          </marker>
          <marker id="arr-green" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">
            <polygon points="0 0, 6 3, 0 6" fill="#16a34a" />
          </marker>
        </defs>

        <g transform={`translate(${view.tx}, ${view.ty}) scale(${view.scale})`}>
          {filteredEdges.map((e, idx) => {
            const p1 = getPos(e.source);
            const p2 = getPos(e.target);
            const dimmed = hoverNodeId && e.source !== hoverNodeId && e.target !== hoverNodeId;
            const isEsc = e.type === "ESCALATED_RISK";
            const isDdi = isEsc || e.type === "DDI_CONFLICT";

            if (!isDdi) {
              let col = "#2563eb";
              let marker = "url(#arr-blue)";
              let dash = "";
              if (e.type === "HAS_CONDITION" || e.type === "BELONGS_TO" || e.type === "INDICATED_FOR") {
                col = "#7c3aed";
                marker = "url(#arr-purple)";
              } else if (e.type === "PRIOR_ADE" || e.type === "METABOLIZED_BY" || e.type === "TARGETS" || e.type === "INTERACTS_WITH_FOOD") {
                col = "#d97706";
                marker = "url(#arr-amber)";
              } else if (e.type === "ALLERGIC_TO") {
                col = "#dc2626";
                marker = "url(#arr-red)";
                dash = "4 2";
              } else if (e.type === "PAST_MED") {
                col = e.meta?.in_washout ? "#b45309" : "#64748b";
                marker = e.meta?.in_washout ? "url(#arr-amber)" : "";
                dash = "4 3";
              }
              const dx = p2.x - p1.x;
              const dy = p2.y - p1.y;
              const dist = Math.max(1, Math.hypot(dx, dy));
              const ex = p2.x - (dx / dist) * 44;
              const ey = p2.y - (dy / dist) * 18;
              const lx = p1.x + dx * 0.54;
              const ly = p1.y + dy * 0.54;
              const isSel = selectedId === `edge_${idx}`;
              const lblText =
                e.type === "ACTIVE_MED" && e.meta?.reason
                  ? `MED: ${shortText(e.meta.reason, 16)}`
                  : e.type === "PAST_MED"
                  ? e.meta?.in_washout
                    ? `WASHOUT: ${Math.round(e.meta.washout_remaining_days || 0)}d`
                    : `PAST: ${shortText(e.meta?.outcome || "completed", 12)}`
                  : e.type;
              const bw = Math.max(54, lblText.length * 5.8 + 12);

              return (
                <g key={`e-${idx}`} className={`g-edge ${dimmed ? "g-dim" : ""}`} data-edge-idx={idx}>
                  <line
                    x1={p1.x}
                    y1={p1.y}
                    x2={ex}
                    y2={ey}
                    stroke={col}
                    strokeWidth={isSel ? 3 : 1.6}
                    strokeDasharray={dash || undefined}
                    markerEnd={marker || undefined}
                    opacity={e.type === "PAST_MED" && !e.meta?.in_washout ? 0.65 : 0.85}
                  />
                  {showLabels && (
                    <g>
                      <rect x={lx - bw / 2} y={ly - 9} width={bw} height={18} rx={5} fill="#ffffff" stroke={col} strokeWidth={1} />
                      <text x={lx} y={ly + 3} textAnchor="middle" fill={col} fontSize="9.5" fontWeight="600">
                        {lblText}
                      </text>
                    </g>
                  )}
                </g>
              );
            }

            const stroke = isEsc ? "#dc2626" : "#d97706";
            const dash = isEsc ? "6 3" : "";
            const mx = (p1.x + p2.x) / 2;
            const my = (p1.y + p2.y) / 2;
            const vx = mx - cx;
            const vy = my - cy;
            const vlen = Math.max(1, Math.hypot(vx, vy));
            const bow = 42 + (ddiCounter % 3) * 16;
            ddiCounter += 1;
            const qx = mx + (vx / vlen) * bow;
            const qy = my + (vy / vlen) * bow;
            const bx = 0.25 * p1.x + 0.5 * qx + 0.25 * p2.x;
            const by = 0.25 * p1.y + 0.5 * qy + 0.25 * p2.y;
            const baseRel = isEsc ? "ESCALATED" : e.meta?.severity === "Major" ? "MAJOR DDI" : "DDI";
            const relText = e.meta?.washout_triggered ? `${baseRel} (WASHOUT)` : baseRel;
            const bw = Math.max(54, relText.length * 6.2 + 12);
            const isSel = selectedId === `edge_${idx}`;

            return (
              <g key={`ddi-${idx}`} className={`g-edge ${dimmed ? "g-dim" : ""}`} data-edge-idx={idx}>
                <path
                  d={`M ${p1.x} ${p1.y} Q ${qx} ${qy} ${p2.x} ${p2.y}`}
                  fill="none"
                  stroke={stroke}
                  strokeWidth={isSel ? 3.5 : isEsc ? 2.4 : 1.7}
                  strokeDasharray={dash || undefined}
                  opacity={0.85}
                />
                {showLabels && (
                  <g>
                    <rect x={bx - bw / 2} y={by - 9} width={bw} height={18} rx={5} fill="#ffffff" stroke={stroke} strokeWidth={1.1} />
                    <text x={bx} y={by + 3} textAnchor="middle" fill={stroke} fontSize="9.5" fontWeight="700">
                      {relText}
                    </text>
                  </g>
                )}
              </g>
            );
          })}

          {(paretoSwaps || []).map((s, idx) => {
            const p1 = getPos(`drug:${s.from_norm}`);
            const p2 = getPos(`swap:${s.to_norm}`);
            const dimmed = hoverNodeId && `drug:${s.from_norm}` !== hoverNodeId && `swap:${s.to_norm}` !== hoverNodeId;
            return (
              <g key={`sw-${idx}`} className={`g-edge ${dimmed ? "g-dim" : ""}`} data-swap-idx={idx}>
                <line
                  x1={p1.x}
                  y1={p1.y}
                  x2={p2.x}
                  y2={p2.y}
                  stroke="#16a34a"
                  strokeWidth={2}
                  strokeDasharray="4 3"
                  markerEnd="url(#arr-green)"
                />
                {showLabels && (
                  <g>
                    <rect x={(p1.x + p2.x) / 2 - 22} y={(p1.y + p2.y) / 2 - 9} width={44} height={18} rx={5} fill="#f0fdf4" stroke="#16a34a" strokeWidth={1} />
                    <text x={(p1.x + p2.x) / 2} y={(p1.y + p2.y) / 2 + 3} textAnchor="middle" fill="#15803d" fontSize="9.5" fontWeight="700">
                      SWAP
                    </text>
                  </g>
                )}
              </g>
            );
          })}

          {allNodes.map((n) => {
            const p = getPos(n.id);
            const dimmed = hoverNodeId && n.id !== hoverNodeId && !activeNeighbors?.has(n.id);
            let st = NODE_STYLES[n.kind] || NODE_STYLES.DrugRef;
            if (n.kind === "DrugRef") {
              const hasEsc = (conflicts || []).some(
                (c) => (`drug:${c.norm_a}` === n.id || `drug:${c.norm_b}` === n.id) && c.effective_severity === "Contraindicated (Patient-Escalated)"
              );
              if (hasEsc) st = { fill: "#fef2f2", stroke: "#dc2626", text: "#991b1b" };
            }
            const isSel = selectedId === n.id;
            const label = shortText(n.label, 18);

            return (
              <g key={n.id} className={`g-node ${dimmed ? "g-dim" : ""}`} data-node-id={n.id}>
                <rect
                  x={p.x - 66}
                  y={p.y - 15}
                  width={132}
                  height={30}
                  rx={8}
                  fill={st.fill}
                  stroke={isSel ? "#0f172a" : st.stroke}
                  strokeWidth={isSel ? 2.6 : 1.5}
                />
                <text x={p.x} y={p.y + 4} textAnchor="middle" fill={st.text} fontSize="11" fontWeight="600">
                  {label}
                </text>
              </g>
            );
          })}
        </g>
      </svg>
    </div>
  );
}

