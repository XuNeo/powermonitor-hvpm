export type Field = "main_a" | "usb_a" | "main_v" | "usb_v" | "main_w" | "usb_w";
export const fields: Record<Field, { name: string; unit: string; color: string }> = {
  main_a: { name: "Main 电流", unit: "A", color: "#7de1c8" },
  usb_a: { name: "USB 电流", unit: "A", color: "#e4b66b" },
  main_v: { name: "Main 电压", unit: "V", color: "#9dbdf0" },
  usb_v: { name: "USB 电压", unit: "V", color: "#d4a8dd" },
  main_w: { name: "Main 功率", unit: "W", color: "#f0a996" },
  usb_w: { name: "USB 功率", unit: "W", color: "#c1d98a" },
};
export type Device = {
  serial: string;
  model: string;
  firmware: number;
  voltage_v: number;
  startup_limit_a: number;
  runtime_limit_a: number;
  usb_mode: number;
  output_enabled: boolean | null;
  max_voltage_v: number;
};
export type Job = {
  id: string;
  status: string;
  action: string;
  error: string | null;
};
export type State = {
  session: string;
  state: string;
  record_id: string | null;
  device: Device | null;
  error: string | null;
  received: number;
  committed: number;
  dropped: number;
  gaps: number;
  uncalibrated: number;
  calibrated: boolean;
  control_owner: string | null;
  data_dir: string;
  effective_sps?: number;
  jobs: Job[];
};
export type Stats = {
  start: number;
  end: number;
  window_s: number;
  span_s: number;
  covered_s: number;
  count: number;
  complete: boolean;
  warming: boolean;
  timing_uncertain?: boolean;
  segments: number;
  record_dropped: number;
  record_gaps: number;
  charge_mah: number | null;
  energy_mwh: number | null;
  metrics: Partial<Record<Field, { mean: number; min: number; max: number; std: number }>>;
};
export type View = {
  start: number;
  end: number;
  revision: number;
  record_status: string;
  series: Partial<Record<Field, { unit: string; points: [number, number | null][] }>>;
  stats: Stats;
  totals?: Stats;
  latest: Partial<Record<Field, number>>;
};
export type RecordInfo = {
  id: string;
  name: string;
  status: string;
  records: number;
  created_ns: number;
  end: number;
  dropped: number;
  gaps: number;
};
// getRandomValues is available on trusted-LAN HTTP; randomUUID may require HTTPS.
export function requestId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
export const client = sessionStorage.getItem("hvpm.client") ?? requestId();
sessionStorage.setItem("hvpm.client", client);
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}
export async function api<T>(path: string, body?: unknown): Promise<T> {
  const r = await fetch("/api" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-HVPM-Client": client },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json();
  if (!r.ok)
    throw new ApiError(r.status === 401 ? "LOGIN" : (data.detail ?? `HTTP ${r.status}`), r.status);
  return data;
}
export function fmt(v: number | null | undefined, unit = "", digits = 5) {
  if (v == null || !Number.isFinite(v)) return "—";
  const a = Math.abs(v);
  const [scale, prefix] =
    a !== 0 && a < 0.001 ? [1e6, "u"] : a !== 0 && a < 1 ? [1e3, "m"] : [1, ""];
  return `${Number((v * scale).toPrecision(digits))} ${prefix}${unit}`;
}
