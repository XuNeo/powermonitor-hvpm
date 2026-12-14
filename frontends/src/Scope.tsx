import { useLayoutEffect, useRef, useState } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import { fields, type Field, type View } from "./api";
export type Range = { start: number; end: number };
export function Scope({
  data,
  selected,
  range,
  onRange,
  onROI,
}: {
  data: View | null;
  selected: Field[];
  range: Range;
  onRange: (r: Range, pan: boolean) => void;
  onROI: (r: Range) => void;
}) {
  const [auto, setAuto] = useState(0);
  return (
    <section className="scope">
      <div className="scope-title">
        <strong>波形</strong>
        <span>滚轮缩放时间 · Shift + 滚轮缩放当前纵轴 · 拖动框选 · Alt 拖动平移</span>
        <button onClick={() => setAuto((v) => v + 1)}>Y 自动</button>
      </div>
      {(["A", "V", "W"] as const).map((unit) => {
        const channels = selected.filter((f) => fields[f].unit === unit);
        return channels.length ? (
          <Track
            key={unit}
            channels={channels}
            unit={unit}
            data={data}
            range={range}
            onRange={onRange}
            onROI={onROI}
            reset={auto}
          />
        ) : null;
      })}
    </section>
  );
}
function Track({
  channels,
  unit,
  data,
  range,
  onRange,
  onROI,
  reset,
}: {
  channels: Field[];
  unit: string;
  data: View | null;
  range: Range;
  onRange: (r: Range, pan: boolean) => void;
  onROI: (r: Range) => void;
  reset: number;
}) {
  const host = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot>(null);
  const props = useRef({ range, onRange, onROI });
  props.current = { range, onRange, onROI };
  const fixed = useRef<[number, number] | null>(null);
  const channelKey = channels.join(",");
  useLayoutEffect(() => {
    const el = host.current!;
    fixed.current = null;
    const u = new uPlot(
      {
        width: el.clientWidth,
        height: el.clientHeight,
        legend: { show: false },
        scales: {
          x: { time: false },
          y: {
            range: (_u, min, max) => {
              if (fixed.current) return fixed.current;
              const pad = ((max ?? 0) - (min ?? 0) || Math.abs(max ?? 0) || 1) * 0.1;
              return [(min ?? 0) - pad, (max ?? 0) + pad];
            },
          },
        },
        padding: [8, 12, 0, 0],
        axes: [
          {
            stroke: "#9bb0b7",
            grid: { stroke: "#283b43" },
            size: 32,
            values: (_u, x) => x.map((v) => (v == null ? "" : v.toFixed(2))),
          },
          {
            stroke: "#9bb0b7",
            size: 92,
            space: 24,
            grid: { stroke: "#283b43" },
            values: (_u, x) => x.map((v) => (v == null ? "" : `${Number(v.toPrecision(5))}`)),
          },
        ],
        series: [
          {},
          ...channels.map((f) => ({
            stroke: fields[f].color,
            width: 1,
            spanGaps: false,
            points: { show: false },
          })),
        ],
        cursor: { drag: { x: false, y: false, setScale: false } },
        select: { show: true, left: 0, top: 0, width: 0, height: 0 },
      },
      [[], ...channels.map(() => [])],
      el,
    );
    plot.current = u;
    const resize = new ResizeObserver(() =>
      u.setSize({ width: el.clientWidth, height: el.clientHeight }),
    );
    resize.observe(el);
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const b = u.over.getBoundingClientRect();
      const factor = Math.exp(Math.max(-2, Math.min(2, (e.deltaY || e.deltaX) * 0.002)));
      if (e.shiftKey) {
        const { min, max } = u.scales.y;
        if (min == null || max == null) return;
        const frac = Math.max(0, Math.min(1, 1 - (e.clientY - b.top) / b.height));
        const anchor = min + (max - min) * frac;
        const span = Math.max(1e-14, (max - min) * factor);
        fixed.current = [anchor - span * frac, anchor + span * (1 - frac)];
        u.setScale("y", { min: fixed.current[0], max: fixed.current[1] });
      } else {
        const r = props.current.range;
        const frac = Math.max(0, Math.min(1, (e.clientX - b.left) / b.width));
        const span = Math.max(0.001, Math.min(86400, (r.end - r.start) * factor));
        const start = Math.max(0, r.start + (r.end - r.start) * frac - span * frac);
        props.current.onRange({ start, end: start + span }, false);
      }
    };
    let down: { x: number; range: Range; pan: boolean } | null = null;
    const at = (e: PointerEvent) =>
      Math.max(0, Math.min(u.over.clientWidth, e.clientX - u.over.getBoundingClientRect().left));
    const begin = (e: PointerEvent) => {
      if (e.button !== 0 && e.button !== 1) return;
      e.preventDefault();
      down = {
        x: at(e),
        range: { ...props.current.range },
        pan: e.altKey || e.button === 1,
      };
      u.over.setPointerCapture(e.pointerId);
    };
    const move = (e: PointerEvent) => {
      if (!down) return;
      const x = at(e);
      u.setSelect(
        {
          left: Math.min(x, down.x),
          width: Math.abs(x - down.x),
          top: 0,
          height: u.over.clientHeight,
        },
        false,
      );
    };
    const finish = (e: PointerEvent) => {
      if (!down) return;
      const d = down;
      down = null;
      const x = at(e);
      if (Math.abs(x - d.x) < 3) return;
      const scale = (d.range.end - d.range.start) / u.over.clientWidth;
      if (d.pan) {
        const start = Math.max(0, d.range.start + (d.x - x) * scale);
        props.current.onRange({ start, end: start + d.range.end - d.range.start }, true);
      } else
        props.current.onROI({
          start: d.range.start + Math.min(d.x, x) * scale,
          end: d.range.start + Math.max(d.x, x) * scale,
        });
    };
    el.addEventListener("wheel", wheel, { passive: false });
    u.over.addEventListener("pointerdown", begin);
    u.over.addEventListener("pointermove", move);
    u.over.addEventListener("pointerup", finish);
    u.over.addEventListener("pointercancel", () => {
      down = null;
    });
    return () => {
      resize.disconnect();
      el.removeEventListener("wheel", wheel);
      u.destroy();
      plot.current = null;
    };
  }, [channelKey]);
  useLayoutEffect(() => {
    fixed.current = null;
    plot.current?.setScale("x", { min: range.start, max: range.end });
  }, [reset]);
  useLayoutEffect(() => {
    const u = plot.current;
    if (!u || !data) return;
    const maps = channels.map((f) => new Map(data.series[f]?.points ?? []));
    const x = [...new Set(maps.flatMap((m) => [...m.keys()]))].sort((a, b) => a - b);
    u.setData([x, ...maps.map((m) => x.map((t) => m.get(t)))], false);
    u.setScale("x", { min: range.start, max: range.end });
  }, [data, range, channelKey]);
  return (
    <div className="track">
      <div className="track-label">
        {channels.map((f) => (
          <span key={f} style={{ color: fields[f].color }}>
            {fields[f].name}
          </span>
        ))}
        <b>{unit}</b>
      </div>
      <div ref={host} className="chart-host" />
    </div>
  );
}
