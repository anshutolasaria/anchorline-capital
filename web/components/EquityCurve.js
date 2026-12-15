"use client";
import { useMemo, useRef, useState } from "react";

const money = (n) =>
  (Number(n) || 0).toLocaleString("en-US", { style: "currency", currency: "USD",
    maximumFractionDigits: 0 });

/**
 * The portfolio against its $100,000 starting line.
 *
 * One series, so no legend: the line is named in the heading above it and the
 * baseline is labelled directly. A crosshair and tooltip follow the pointer,
 * and the same numbers are in the table beneath, so nothing here is carried by
 * colour alone.
 */
export default function EquityCurve({ points, start = 100000, height = 190 }) {
  const [hover, setHover] = useState(null);
  const ref = useRef(null);

  const data = useMemo(
    () => (points || []).map((p) => ({ t: new Date(p.at).getTime(), v: Number(p.equity) }))
      .filter((p) => Number.isFinite(p.v)).sort((a, b) => a.t - b.t),
    [points]
  );

  if (data.length < 2) {
    return (
      <div className="card">
        <div className="empty">
          The equity curve needs at least two readings. The first points are
          recorded as the trading cycles run.
        </div>
      </div>
    );
  }

  const W = 900, H = height, padL = 8, padR = 58, padT = 14, padB = 22;
  const xs = data.map((d) => d.t);
  const ys = data.map((d) => d.v);
  const minY = Math.min(...ys, start), maxY = Math.max(...ys, start);
  const span = maxY - minY || 1;
  const lo = minY - span * 0.14, hi = maxY + span * 0.14;
  const x = (t) => padL + ((t - xs[0]) / (xs[xs.length - 1] - xs[0] || 1)) * (W - padL - padR);
  const y = (v) => padT + (1 - (v - lo) / (hi - lo)) * (H - padT - padB);

  const line = data.map((d, i) => `${i ? "L" : "M"}${x(d.t).toFixed(1)},${y(d.v).toFixed(1)}`).join(" ");
  const area = `${line} L${x(xs[xs.length - 1]).toFixed(1)},${y(lo).toFixed(1)} L${x(xs[0]).toFixed(1)},${y(lo).toFixed(1)} Z`;
  const last = data[data.length - 1];
  const up = last.v >= start;

  function move(e) {
    const box = ref.current.getBoundingClientRect();
    const px = ((e.clientX - box.left) / box.width) * W;
    let best = 0, bd = Infinity;
    data.forEach((d, i) => {
      const dist = Math.abs(x(d.t) - px);
      if (dist < bd) { bd = dist; best = i; }
    });
    setHover(best);
  }

  const h = hover !== null ? data[hover] : null;

  return (
    <div className="card">
      <svg
        ref={ref}
        viewBox={`0 0 ${W} ${H}`}
        style={{ width: "100%", height: "auto", display: "block", touchAction: "none" }}
        onMouseMove={move}
        onMouseLeave={() => setHover(null)}
        role="img"
        aria-label={`Portfolio value over time, now ${money(last.v)} against a ${money(start)} start`}
      >
        <defs>
          <linearGradient id="eqfill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor="var(--series-1)" stopOpacity="0.17" />
            <stop offset="100%" stopColor="var(--series-1)" stopOpacity="0" />
          </linearGradient>
        </defs>

        {/* the $100,000 starting line, labelled directly */}
        <line x1={padL} x2={W - padR} y1={y(start)} y2={y(start)}
              stroke="var(--border-strong)" strokeWidth="1" strokeDasharray="4 4" />
        <text x={W - padR + 6} y={y(start) + 4} fontSize="11" fill="var(--text-secondary)">
          {money(start)} start
        </text>

        <path d={area} fill="url(#eqfill)" />
        <path d={line} fill="none" stroke="var(--series-1)" strokeWidth="2"
              strokeLinejoin="round" strokeLinecap="round" />

        {/* the current value, direct-labelled at the end of the line */}
        <circle cx={x(last.t)} cy={y(last.v)} r="4.5" fill="var(--series-1)"
                stroke="var(--surface-1)" strokeWidth="2" />
        <text x={W - padR + 6} y={y(last.v) + 4} fontSize="11.5" fontWeight="600"
              fill="var(--text-primary)">
          {money(last.v)}
        </text>

        {h && (
          <g>
            <line x1={x(h.t)} x2={x(h.t)} y1={padT} y2={H - padB}
                  stroke="var(--border-strong)" strokeWidth="1" />
            <circle cx={x(h.t)} cy={y(h.v)} r="5" fill="var(--series-1)"
                    stroke="var(--surface-1)" strokeWidth="2" />
          </g>
        )}
      </svg>

      <div style={{ display: "flex", justifyContent: "space-between",
                    fontSize: 12.5, color: "var(--text-secondary)", marginTop: 6 }}>
        <span>
          {h
            ? `${new Date(h.t).toLocaleString("en-GB", { timeZone: "Asia/Kolkata",
                day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })} IST`
            : `${data.length} readings`}
        </span>
        <span className={up ? "good" : "bad"}>
          {h
            ? `${money(h.v)}  (${(((h.v - start) / start) * 100).toFixed(2)}%)`
            : `${(((last.v - start) / start) * 100).toFixed(2)}% against the start`}
        </span>
      </div>
    </div>
  );
}
