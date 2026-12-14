import { fmt, type Stats } from "./api";
import type { Range } from "./Scope";

function quality(s?: Stats) {
  if (!s) return "—";
  if (s.warming) return "窗口积累中";
  if (s.complete) return "完整";
  return s.timing_uncertain ? "时间不确定" : "非连续覆盖";
}
const amount = (v: number | null | undefined, unit: string) =>
  v == null ? "—" : `${Number(v.toPrecision(5))} ${unit}`;
const metrics: { label: string; value: (s?: Stats) => string }[] = [
  { label: "平均电流", value: (s) => fmt(s?.metrics.main_a?.mean, "A") },
  { label: "峰值电流", value: (s) => fmt(s?.metrics.main_a?.max, "A") },
  { label: "最小电流", value: (s) => fmt(s?.metrics.main_a?.min, "A") },
  { label: "标准差", value: (s) => fmt(s?.metrics.main_a?.std, "A") },
  { label: "平均功率", value: (s) => fmt(s?.metrics.main_w?.mean, "W") },
  { label: "电荷量", value: (s) => amount(s?.charge_mah, "mAh") },
  { label: "能量", value: (s) => amount(s?.energy_mwh, "mWh") },
];

export function Analysis({
  rolling,
  fixed,
  roi,
  windowS,
  onWindow,
  onClear,
  history,
}: {
  rolling?: Stats;
  fixed?: Stats;
  roi: Range | null;
  windowS: number;
  onWindow: (s: number) => void;
  onClear: () => void;
  history: boolean;
}) {
  return (
    <section id="power-analysis" className="panel analysis-panel" aria-label="功耗分析">
      <div className="analysis-title">
        <h2>功耗分析</h2>
        <span>Main · 原始数据统计</span>
      </div>
      <div className="analysis-window">
        <label>
          统计窗口{" "}
          <select
            aria-label="统计窗口"
            value={windowS}
            onChange={(e) => onWindow(Number(e.target.value))}
          >
            {![1, 10, 60].includes(windowS) && <option value={windowS}>{windowS} 秒</option>}
            {[1, 10, 60].map((s) => (
              <option key={s} value={s}>
                {s} 秒
              </option>
            ))}
          </select>
        </label>
        <label>
          自定义 / s{" "}
          <input
            aria-label="自定义统计窗口"
            type="number"
            min="0.001"
            max="86400"
            step="any"
            value={windowS}
            onChange={(e) => {
              const n = Number(e.target.value);
              if (n >= 0.001 && n <= 86400) onWindow(n);
            }}
          />
        </label>
      </div>
      <table className="comparison">
        <colgroup>
          <col className="metric-name" />
          <col />
          <col />
        </colgroup>
        <thead>
          <tr>
            <th scope="col">Main 指标</th>
            <th scope="col" className="rolling-column">
              <h2>{history ? "记录末端" : "滚动窗口"}</h2>
              <small>{history ? "末端窗口" : "独立于波形"}</small>
            </th>
            <th scope="col" className="fixed-column">
              <h2>固定选区</h2>
              {roi ? <button onClick={onClear}>清除选区</button> : <small>拖动波形框选</small>}
            </th>
          </tr>
        </thead>
        <tbody>
          <tr className="range-row">
            <th scope="row">时间范围 / s</th>
            <td>
              {rolling ? `${rolling.start.toFixed(3)} – ${rolling.end.toFixed(3)}` : "等待样本"}
            </td>
            <td>{roi ? `${roi.start.toFixed(3)} – ${roi.end.toFixed(3)}` : "尚未框选"}</td>
          </tr>
          <tr>
            <th scope="row">窗口时长</th>
            <td>{windowS} s</td>
            <td>{roi ? `${(roi.end - roi.start).toFixed(4)} s` : "—"}</td>
          </tr>
          {metrics.map(({ label, value }) => (
            <tr key={label}>
              <th scope="row">{label}</th>
              <td>{value(rolling)}</td>
              <td>{roi ? value(fixed) : "—"}</td>
            </tr>
          ))}
          <tr className="coverage-row">
            <th scope="row">有效覆盖</th>
            <td>{rolling ? `${rolling.covered_s.toFixed(3)} s` : "—"}</td>
            <td>{roi && fixed ? `${fixed.covered_s.toFixed(3)} s` : "—"}</td>
          </tr>
          <tr className="coverage-row">
            <th scope="row">有效样本</th>
            <td>{rolling?.count.toLocaleString() ?? "—"}</td>
            <td>{roi ? (fixed?.count.toLocaleString() ?? "—") : "—"}</td>
          </tr>
          <tr className="coverage-row">
            <th scope="row">完整性</th>
            <td>{quality(rolling)}</td>
            <td>{roi && !fixed ? "等待查询结果" : roi ? quality(fixed) : "—"}</td>
          </tr>
        </tbody>
      </table>
      <p className="analysis-note">框选不停止采集或滚动统计。积分仅计有效样本，不补齐缺失时间。</p>
    </section>
  );
}
