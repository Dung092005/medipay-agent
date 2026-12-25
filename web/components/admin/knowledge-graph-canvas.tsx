"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { GraphEdge, GraphNode, LegalTier } from "../../lib/api";

type Props = {
  nodes: GraphNode[];
  edges: GraphEdge[];
  selectedId: string;
  focusId: string;
  hops: number;
  loading: boolean;
  onSelectNode: (docId: string) => void;
  onFocusNode: (docId: string) => void;
  onResetFocus: () => void;
  onChangeHops: (hops: number) => void;
};

type Point = { x: number; y: number };

const TIER_COLORS: Record<LegalTier, string> = {
  law: "#115e59",
  decree: "#2b7a9b",
  circular: "#5d6fa3",
  decision: "#b4742c",
  local: "#3d8b6e",
};

const TIER_LABELS: Record<LegalTier, string> = {
  law: "Luật",
  decree: "Nghị định",
  circular: "Thông tư",
  decision: "Quyết định / NQ TW",
  local: "Địa phương",
};

const VIEW_W = 1000;
const VIEW_H = 680;
const CX = VIEW_W / 2;
const CY = VIEW_H / 2;

function nodeRadius(node: GraphNode, isFocus: boolean): number {
  const base = 10 + Math.min(20, Math.sqrt(Math.max(0, node.degree)) * 4.2);
  return isFocus ? Math.max(base, 22) : base;
}

function shortNodeLabel(node: GraphNode): string {
  if (node.so_ky_hieu) return node.so_ky_hieu;
  return node.title.length > 22 ? `${node.title.slice(0, 22)}…` : node.title || node.doc_id;
}

function computeInitialLayout(nodes: GraphNode[], edges: GraphEdge[], focusId: string): Record<string, Point> {
  const positions: Record<string, Point> = {};
  if (nodes.length === 0) return positions;

  const sorted = [...nodes].sort((a, b) => {
    if (a.doc_id === focusId) return -1;
    if (b.doc_id === focusId) return 1;
    if (b.degree !== a.degree) return b.degree - a.degree;
    return a.doc_id.localeCompare(b.doc_id);
  });

  if (sorted.length === 1) {
    positions[sorted[0].doc_id] = { x: CX, y: CY };
    return positions;
  }

  // Place top hubs near the center ring, then fan other nodes in concentric rings.
  const hubCount = focusId ? 1 : Math.min(4, sorted.filter((n) => n.degree >= 6).length || Math.min(3, sorted.length));
  sorted.forEach((node, idx) => {
    if (focusId && idx === 0) {
      positions[node.doc_id] = { x: CX, y: CY };
      return;
    }
    if (!focusId && idx < hubCount) {
      const angle = (Math.PI * 2 * idx) / hubCount - Math.PI / 2;
      const r = hubCount === 1 ? 0 : 88;
      positions[node.doc_id] = {
        x: CX + Math.cos(angle) * r,
        y: CY + Math.sin(angle) * r * 0.82,
      };
      return;
    }
    const ringIndex = idx - hubCount;
    const perInner = 16;
    const ring = ringIndex < perInner ? 0 : ringIndex < perInner + 28 ? 1 : 2;
    const ringStart = ring === 0 ? 0 : ring === 1 ? perInner : perInner + 28;
    const ringSize =
      ring === 0
        ? Math.min(perInner, sorted.length - hubCount)
        : ring === 1
          ? Math.min(28, Math.max(1, sorted.length - hubCount - perInner))
          : Math.max(1, sorted.length - hubCount - perInner - 28);
    const localIdx = ringIndex - ringStart;
    const angle = (Math.PI * 2 * localIdx) / Math.max(1, ringSize) + ring * 0.31;
    const rx = ring === 0 ? 195 : ring === 1 ? 305 : 410;
    const ry = ring === 0 ? 150 : ring === 1 ? 235 : 295;
    positions[node.doc_id] = {
      x: CX + Math.cos(angle) * rx,
      y: CY + Math.sin(angle) * ry,
    };
  });

  // Gentle force-directed relaxation for readable non-overlapping clusters.
  const ids = sorted.map((n) => n.doc_id);
  const pinned = new Set<string>(focusId ? [focusId] : []);
  for (let iter = 0; iter < 55; iter += 1) {
    const disp: Record<string, Point> = {};
    for (const id of ids) disp[id] = { x: 0, y: 0 };

    // Pairwise repulsion.
    for (let i = 0; i < ids.length; i += 1) {
      for (let j = i + 1; j < ids.length; j += 1) {
        const a = ids[i];
        const b = ids[j];
        const dx = positions[a].x - positions[b].x;
        const dy = positions[a].y - positions[b].y;
        const distSq = dx * dx + dy * dy + 0.01;
        const dist = Math.sqrt(distSq);
        const minDist = 66;
        if (dist < 260) {
          const force = dist < minDist ? (minDist - dist) * 0.55 + 180 / distSq : 950 / distSq;
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          disp[a].x += fx;
          disp[a].y += fy;
          disp[b].x -= fx;
          disp[b].y -= fy;
        }
      }
    }

    // Edge springs.
    for (const edge of edges) {
      const a = positions[edge.source];
      const b = positions[edge.target];
      if (!a || !b) continue;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dist = Math.sqrt(dx * dx + dy * dy) + 0.01;
      const target = focusId ? 155 : 140;
      const pull = (dist - target) * 0.045;
      const fx = (dx / dist) * pull;
      const fy = (dy / dist) * pull;
      disp[edge.source].x += fx;
      disp[edge.source].y += fy;
      disp[edge.target].x -= fx;
      disp[edge.target].y -= fy;
    }

    // Weak centering gravity + clamp inside viewport.
    for (const id of ids) {
      if (pinned.has(id)) continue;
      const p = positions[id];
      disp[id].x += (CX - p.x) * 0.015;
      disp[id].y += (CY - p.y) * 0.015;
      const step = Math.hypot(disp[id].x, disp[id].y);
      const maxStep = 14;
      const scale = step > maxStep ? maxStep / step : 1;
      p.x = Math.max(46, Math.min(VIEW_W - 46, p.x + disp[id].x * scale));
      p.y = Math.max(42, Math.min(VIEW_H - 42, p.y + disp[id].y * scale));
    }
  }

  return positions;
}

export function KnowledgeGraphCanvas({
  nodes,
  edges,
  selectedId,
  focusId,
  hops,
  loading,
  onSelectNode,
  onFocusNode,
  onResetFocus,
  onChangeHops,
}: Props) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState<Point>({ x: 0, y: 0 });
  const [hoveredId, setHoveredId] = useState<string>("");
  const [dragState, setDragState] = useState<{ mode: "pan" | "node"; id?: string; startX: number; startY: number; origX: number; origY: number } | null>(null);
  const [customPos, setCustomPos] = useState<Record<string, Point>>({});

  const basePos = useMemo(
    () => computeInitialLayout(nodes, edges, focusId),
    [nodes, edges, focusId],
  );

  useEffect(() => {
    setCustomPos({});
    setPan({ x: 0, y: 0 });
    setZoom(1);
  }, [focusId, nodes.length, edges.length]);

  const positions = useMemo(() => ({ ...basePos, ...customPos }), [basePos, customPos]);
  const nodeMap = useMemo(() => new Map(nodes.map((n) => [n.doc_id, n])), [nodes]);
  const activeId = hoveredId || selectedId;

  const incidentSet = useMemo(() => {
    const set = new Set<string>();
    if (!activeId) return set;
    set.add(activeId);
    for (const edge of edges) {
      if (edge.source === activeId) set.add(edge.target);
      if (edge.target === activeId) set.add(edge.source);
    }
    return set;
  }, [activeId, edges]);

  function clientToSvgDelta(dx: number, dy: number): Point {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || rect.width === 0 || rect.height === 0) return { x: dx, y: dy };
    return {
      x: (dx / rect.width) * VIEW_W / zoom,
      y: (dy / rect.height) * VIEW_H / zoom,
    };
  }

  function handlePointerMove(event: React.PointerEvent<SVGSVGElement>) {
    if (!dragState) return;
    const dx = event.clientX - dragState.startX;
    const dy = event.clientY - dragState.startY;
    if (dragState.mode === "pan") {
      setPan({ x: dragState.origX + dx / zoom, y: dragState.origY + dy / zoom });
    } else if (dragState.mode === "node" && dragState.id) {
      const d = clientToSvgDelta(dx, dy);
      setCustomPos((prev) => ({
        ...prev,
        [dragState.id!]: { x: dragState.origX + d.x, y: dragState.origY + d.y },
      }));
    }
  }

  function handlePointerUp() {
    setDragState(null);
  }

  function handleWheel(event: React.WheelEvent<SVGSVGElement>) {
    event.preventDefault();
    const factor = event.deltaY < 0 ? 1.12 : 0.89;
    setZoom((z) => Math.max(0.45, Math.min(2.6, Number((z * factor).toFixed(2)))));
  }

  const hoveredNode = hoveredId ? nodeMap.get(hoveredId) : undefined;

  return (
    <>
      <div className="kg-canvas-toolbar">
        <div className="kg-toolbar-group">
          <button
            className={`kg-mini-btn${!focusId ? " is-active" : ""}`}
            type="button"
            onClick={onResetFocus}
          >
            Toàn cục
          </button>
          <button
            className={`kg-mini-btn${focusId && hops === 1 ? " is-active" : ""}`}
            type="button"
            disabled={!selectedId && !focusId}
            onClick={() => {
              onChangeHops(1);
              if (selectedId) onFocusNode(selectedId);
            }}
          >
            1-hop
          </button>
          <button
            className={`kg-mini-btn${focusId && hops === 2 ? " is-active" : ""}`}
            type="button"
            disabled={!selectedId && !focusId}
            onClick={() => {
              onChangeHops(2);
              if (selectedId) onFocusNode(selectedId);
            }}
          >
            2-hop
          </button>
        </div>
        <div className="kg-toolbar-group">
          <button className="kg-mini-btn" type="button" onClick={() => setZoom((z) => Math.max(0.45, Number((z * 0.85).toFixed(2))))} aria-label="Thu nhỏ">−</button>
          <span style={{ fontSize: 11, fontWeight: 700, color: "#475569", minWidth: 38, textAlign: "center" }}>{Math.round(zoom * 100)}%</span>
          <button className="kg-mini-btn" type="button" onClick={() => setZoom((z) => Math.min(2.6, Number((z * 1.18).toFixed(2))))} aria-label="Phóng to">+</button>
          <button className="kg-mini-btn" type="button" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }); setCustomPos({}); }}>Đặt lại</button>
        </div>
      </div>

      <div className="kg-canvas-wrap">
        {loading && nodes.length === 0 ? (
          <div className="kg-empty">Đang tải đồ thị tri thức từ Neo4j...</div>
        ) : nodes.length === 0 ? (
          <div className="kg-empty">Không có nút nào phù hợp bộ lọc hiện tại.</div>
        ) : (
          <svg
            ref={svgRef}
            className={`kg-svg${dragState?.mode === "pan" ? " is-panning" : ""}`}
            viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
            onPointerDown={(event) => {
              if ((event.target as Element).tagName === "svg") {
                setDragState({ mode: "pan", startX: event.clientX, startY: event.clientY, origX: pan.x, origY: pan.y });
              }
            }}
            onPointerMove={handlePointerMove}
            onPointerUp={handlePointerUp}
            onPointerLeave={handlePointerUp}
            onWheel={handleWheel}
          >
            <defs>
              <marker id="kg-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#9fb4b2" />
              </marker>
              <marker id="kg-arrow-active" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#156b67" />
              </marker>
              <marker id="kg-arrow-adverse" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 1 L 10 5 L 0 9 z" fill="#b84a4e" />
              </marker>
            </defs>

            <g transform={`translate(${CX + pan.x}, ${CY + pan.y}) scale(${zoom}) translate(${-CX}, ${-CY})`}>
              {edges.map((edge) => {
                const s = positions[edge.source];
                const t = positions[edge.target];
                const targetNode = nodeMap.get(edge.target);
                if (!s || !t || !targetNode) return null;
                const isIncident = activeId && (edge.source === activeId || edge.target === activeId);
                const dx = t.x - s.x;
                const dy = t.y - s.y;
                const dist = Math.hypot(dx, dy) || 1;
                const padEnd = nodeRadius(targetNode, edge.target === focusId) + 5;
                const x2 = t.x - (dx / dist) * padEnd;
                const y2 = t.y - (dy / dist) * padEnd;
                const nx = -dy / dist;
                const ny = dx / dist;
                const curveOffset = Math.min(28, dist * 0.12);
                const cx = (s.x + x2) / 2 + nx * curveOffset;
                const cy = (s.y + y2) / 2 + ny * curveOffset;
                const midX = 0.25 * s.x + 0.5 * cx + 0.25 * x2;
                const midY = 0.25 * s.y + 0.5 * cy + 0.25 * y2;
                const stroke = edge.adverse ? "#b84a4e" : isIncident ? "#156b67" : "#a8bcb8";
                const opacity = activeId ? (isIncident ? 0.92 : 0.12) : 0.48;
                return (
                  <g key={edge.id} style={{ opacity }}>
                    <path
                      d={`M ${s.x} ${s.y} Q ${cx} ${cy} ${x2} ${y2}`}
                      fill="none"
                      stroke={stroke}
                      strokeWidth={isIncident ? 2.1 : 1.15}
                      markerEnd={edge.adverse ? "url(#kg-arrow-adverse)" : isIncident ? "url(#kg-arrow-active)" : "url(#kg-arrow)"}
                    />
                    {isIncident && edge.label ? (
                      <text className="kg-edge-label" x={midX} y={midY - 3} textAnchor="middle">
                        {edge.label.length > 20 ? `${edge.label.slice(0, 20)}…` : edge.label}
                      </text>
                    ) : null}
                  </g>
                );
              })}

              {nodes.map((node) => {
                const pos = positions[node.doc_id];
                if (!pos) return null;
                const isSelected = node.doc_id === selectedId;
                const isFocus = node.doc_id === focusId;
                const r = nodeRadius(node, isFocus);
                const dimmed = Boolean(activeId) && !incidentSet.has(node.doc_id);
                const showLabel = isSelected || isFocus || hoveredId === node.doc_id || node.degree >= 4 || nodes.length <= 28;
                return (
                  <g
                    key={node.doc_id}
                    transform={`translate(${pos.x}, ${pos.y})`}
                    style={{ cursor: "pointer", opacity: dimmed ? 0.22 : 1, transition: "opacity 160ms ease" }}
                    onMouseEnter={() => setHoveredId(node.doc_id)}
                    onMouseLeave={() => setHoveredId((prev) => (prev === node.doc_id ? "" : prev))}
                    onPointerDown={(event) => {
                      event.stopPropagation();
                      setDragState({ mode: "node", id: node.doc_id, startX: event.clientX, startY: event.clientY, origX: pos.x, origY: pos.y });
                    }}
                    onClick={(event) => {
                      event.stopPropagation();
                      onSelectNode(node.doc_id);
                    }}
                    onDoubleClick={(event) => {
                      event.stopPropagation();
                      onFocusNode(node.doc_id);
                    }}
                  >
                    {isSelected || isFocus ? (
                      <circle
                        r={r + 6}
                        fill="none"
                        stroke={isFocus ? "rgba(180, 116, 44, 0.35)" : "rgba(21, 107, 103, 0.28)"}
                        strokeWidth={4}
                      />
                    ) : null}
                    <circle
                      className={`kg-node-circle${isSelected ? " is-selected" : ""}${isFocus ? " is-focus" : ""}`}
                      r={r}
                      fill={TIER_COLORS[node.tier] || "#567073"}
                    />
                    {showLabel ? (
                      <text className="kg-node-label" y={r + 13} textAnchor="middle">
                        {shortNodeLabel(node)}
                      </text>
                    ) : null}
                  </g>
                );
              })}
            </g>
          </svg>
        )}

        {hoveredNode ? (
          <div className="kg-tooltip" role="tooltip">
            <strong>{hoveredNode.so_ky_hieu || hoveredNode.doc_id}</strong>
            <div>{hoveredNode.title}</div>
            <div style={{ marginTop: 4, color: "#cbd5e1" }}>
              {hoveredNode.issuing_body || hoveredNode.pham_vi || "—"} · {hoveredNode.degree} liên kết · {hoveredNode.chunks_count} chunks
            </div>
          </div>
        ) : null}
      </div>

      <div className="kg-legend">
        <div className="kg-legend-items">
          {(Object.keys(TIER_COLORS) as LegalTier[]).map((tier) => (
            <span className="kg-legend-dot" key={tier}>
              <i style={{ background: TIER_COLORS[tier] }} />
              {TIER_LABELS[tier]}
            </span>
          ))}
        </div>
        <span>Click để xem · Double-click để tập trung · Kéo để di chuyển</span>
      </div>
    </>
  );
}
