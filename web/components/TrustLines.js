"use client";
import { useMemo, useRef, useState } from "react";

// Categorical slots 1-4 from the validated palette, assigned in fixed order to
// sources sorted by name — so a source keeps its colour as others come and go.
const SLOTS = ["var(--series-1)", "var(--series-2)", "var(--series-3)", "var(--series-4)"];

/**
 * How much each source has earned the system's trust, over time.
 *
 * At most four sources are drawn and each line is named at its right-hand end,
 * so identity never rests on colour alone; the rest fold into the table below.
 */
export default function TrustLines({ history, height = 200 }) {
  const [hover, setHover] = useState(null);
  const ref = useRef(null);

  const { series, t0, t1 } = useMemo(() => {
    const by = new Map();
    for (const r of history || []) {
      const k = r.source;
      if (!by.has(k)) by.set(k, []);
      by.get(k).push({ t: new Date(r.created_at).getTime(), v: Number(r.score) });
    }
    const all = [...by.entries()]
      .map(([name, pts]) => ({ name, pts: pts.sort((a, b) => a.t - b.t) }))
      .sort((a, b) => b.pts.length - a.pts.length || a.name.localeCompare(b.name))
      .slice(0, 4)
      .sort((a, b) => a.name.localeCompare(b.name));
    const times = all.flatMap((s) => s.pts.map((p) => p.t));
    return { series: all, t0: Math.min(...times), t1: Math.max(...times) };
  }, [history]);

  if (!series.length || !Number.isFinite(t0)) {
    return (
      <div className="card">
        <div className="empty">
          No trust history yet. Every source starts at 0.500 and moves only once a
          trade that came from it has closed.
        </div>
      </div>
    );
  }

  const W = 900, H = height, padL = 30, padR = 170, padT = 14, padB = 22;
  const x = (t) => padL + ((t - t0) / (t1 - t0 || 1)) * (W - padL - padR);
  const y = (v) => padT + (1 - v) * (H - padT - padB);

  function move(e) {
    const box = ref.current.getBoundingClientRect();
    setHover(((e.clientX - box.left) / box.width) * W);
  }

  return (
    <div className="card">
      <svg ref={ref} viewBox={`0 0 ${W} ${H}`}
           style={{ width: "100%", height: "auto", display: "block" }}
           onMouseMove={move} onMouseLeave={() => setHover(null)}
           role="img" aria-label="Source trust scores over time">
        {[0, 0.5, 1].map((g) => (
          <g key={g}>
            <line x1={padL} x2={W - padR} y1={y(g)} y2={y(g)}
                  stroke="var(--border)" strokeWidth="1"
                  strokeDasharray={g === 0.5 ? "4 4" : undefined} />
            <text x={padL - 6} y={y(g) + 4} fontSize="10.5" textAnchor="end"
                  fill="var(--text-tertiary)">{g.toFixed(1)}</text>
          </g>
        ))}

        {series.map((s, i) => {
          const pts = s.pts.length === 1
            ? [s.pts[0], { ...s.pts[0], t: t1 }]   // a flat line, not a dot
            : s.pts;
          const d = pts.map((p, j) => `${j ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(" ");
          const end = pts[pts.length - 1];
          return (
            <g key={s.name}>
              <path d={d} fill="none" stroke={SLOTS[i]} strokeWidth="2"
                    strokeLinejoin="round" strokeLinecap="round" />
              <circle cx={x(end.t)} cy={y(end.v)} r="4" fill={SLOTS[i]}
                      stroke="var(--surface-1)" strokeWidth="2" />
              <text x={W - padR + 8} y={y(end.v) + 4} fontSize="11"
                    fill="var(--text-primary)">
                {s.name.length > 18 ? s.name.slice(0, 17) + "…" : s.name}
                <tspan fill="var(--text-secondary)"> {end.v.toFixed(3)}</tspan>
              </text>
            </g>
          );
        })}

        {hover !== null && hover > padL && hover < W - padR && (
          <line x1={hover} x2={hover} y1={padT} y2={H - padB}
                stroke="var(--border-strong)" strokeWidth="1" />
        )}
      </svg>
      <div className="note">
        0.500 is the opening prior. A source moves up when a trade that came from
        it closes in profit and down when it does not, weighted by how large the
        move was.
      </div>
    </div>
  );
}
