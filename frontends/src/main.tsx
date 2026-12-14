import React from "react";
import { createRoot } from "react-dom/client";
import { Activity, Archive, Settings, Power, Pause, Play, Square } from "lucide-react";
import {
  api,
  requestId,
  ApiError,
  client,
  fields,
  fmt,
  type Field,
  type State,
  type View,
  type RecordInfo,
  type Job,
} from "./api";
import { Scope, type Range } from "./Scope";
import { Analysis } from "./Analysis";
import "./style.css";
const { useEffect, useState, useRef } = React;
function App() {
  const [page, setPage] = useState("measure"),
    [state, setState] = useState<State | null>(null),
    [error, setError] = useState(""),
    [online, setOnline] = useState(false),
    [controlBusy, setControlBusy] = useState(false),
    [login, setLogin] = useState(false),
    [key, setKey] = useState("");
  const [name, setName] = useState("功耗记录"),
    [records, setRecords] = useState<RecordInfo[]>([]),
    [history, setHistory] = useState<RecordInfo | null>(null);
  const [selected, setSelected] = useState<Field[]>(["main_a"]),
    [analysisOpen, setAnalysisOpen] = useState(true),
    [windowS, setWindow] = useState(10),
    [following, setFollow] = useState(true),
    [viewWindow, setViewWindow] = useState(10),
    [range, setRange] = useState<Range>({ start: 0, end: 10 }),
    [roi, setROI] = useState<Range | null>(null);
  const [wave, setWave] = useState<View | null>(null),
    [rolling, setRolling] = useState<View | null>(null),
    [roiStats, setROIStats] = useState<View | null>(null),
    [updated, setUpdated] = useState(0);
  const [voltage, setVoltage] = useState(""),
    [startup, setStartup] = useState(""),
    [runtime, setRuntime] = useState(""),
    [usb, setUSB] = useState("");
  const [pending, setPending] = useState<{ id: string; body: unknown } | null>(() => {
    try {
      return JSON.parse(sessionStorage.getItem("hvpm.pending") ?? "null");
    } catch {
      return null;
    }
  });
  useEffect(() => {
    if (pending) sessionStorage.setItem("hvpm.pending", JSON.stringify(pending));
    else sessionStorage.removeItem("hvpm.pending");
  }, [pending]);
  const config = state?.device;
  const owner = state?.control_owner === client;
  const controlLabel = owner ? "释放控制权" : state?.control_owner ? "接管控制权" : "申请控制权";
  const busy =
    !!pending || state?.jobs.some((j) => j.status === "queued" || j.status === "running");
  const recordId = page === "history" ? history?.id : state?.record_id;
  const measuring = state?.state === "measuring";
  const view = useRef({
    recordId,
    range,
    selected,
    following,
    measuring,
    page,
    windowS,
    viewWindow,
  });
  view.current = {
    recordId,
    range,
    selected,
    following,
    measuring,
    page,
    windowS,
    viewWindow,
  };
  useEffect(() => {
    let stop = false;
    async function poll() {
      try {
        const s = await api<State>("/state");
        if (stop) return;
        setState(s);
        setOnline(true);
        setLogin(false);
      } catch (e) {
        if (stop) return;
        setOnline(false);
        if (String(e).includes("LOGIN")) setLogin(true);
      }
      if (!stop) setTimeout(poll, 800);
    }
    void poll();
    return () => {
      stop = true;
    };
  }, []);
  useEffect(() => {
    if (!pending || !state) return;
    const j = state.jobs.find((j) => j.id === pending.id);
    if (j && j.status !== "queued" && j.status !== "running") {
      setPending(null);
      if (j.error) setError(j.error);
    }
  }, [state, pending]);
  useEffect(() => {
    if (config) {
      setVoltage(String(config.voltage_v));
      setStartup(String(config.startup_limit_a));
      setRuntime(String(config.runtime_limit_a));
      setUSB(String(config.usb_mode));
    }
  }, [
    config?.serial,
    config?.voltage_v,
    config?.startup_limit_a,
    config?.runtime_limit_a,
    config?.usb_mode,
  ]);
  useEffect(() => {
    if (page === "history")
      api<RecordInfo[]>("/records")
        .then(setRecords)
        .catch((e) => setError(String(e)));
  }, [page, state?.record_id]);
  useEffect(() => {
    setWave(null);
    setRolling(null);
    setROI(null);
    setROIStats(null);
    setUpdated(0);
  }, [recordId]);
  // Independent loop: rolling statistics continue during zoom, ROI and frozen view.
  useEffect(() => {
    if (!recordId) return;
    let stopped = false;
    let timer: number;
    async function poll() {
      const q = view.current;
      if (q.recordId !== recordId) return;
      try {
        const result = await api<View>(`/records/${recordId}/view`, {
          rolling: true,
          window_s: q.windowS,
          fields: [],
          pixels: 16,
        });
        if (!stopped) {
          setRolling(result);
          setUpdated(Date.now());
        }
      } catch (e) {
        if (!stopped) setError(String(e));
      }
      if (!stopped) timer = window.setTimeout(poll, 250);
    }
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [recordId, windowS]);
  // One view in flight. Browser latency never enters acquisition or disk queues.
  useEffect(() => {
    if (!recordId) return;
    let stopped = false;
    let timer: number;
    async function poll() {
      const q = view.current;
      const live = q.page === "measure" && q.following && q.measuring;
      try {
        const result = await api<View>(`/records/${recordId}/view`, {
          start: q.range.start,
          end: q.range.end,
          rolling: live,
          window_s: q.viewWindow,
          fields: q.selected,
          pixels: Math.min(1800, Math.max(200, window.innerWidth - 130)),
        });
        if (!stopped) {
          setWave(result);
          if (live) setRange({ start: result.start, end: result.end });
        }
      } catch (e) {
        if (!stopped) setError(String(e));
      }
      if (!stopped) timer = window.setTimeout(poll, live ? 30 : 500);
    }
    void poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [recordId, selected, following, measuring, page]);
  useEffect(() => {
    if (!roi || !recordId) {
      setROIStats(null);
      return;
    }
    setROIStats(null);
    let cancel = false;
    api<View>(`/records/${recordId}/view`, { ...roi, fields: [], pixels: 16 })
      .then((r) => {
        if (!cancel) setROIStats(r);
      })
      .catch((e) => setError(String(e)));
    return () => {
      cancel = true;
    };
  }, [roi, recordId]);
  async function command(action: string, extra: object = {}) {
    const body = {
      action,
      session: state?.session,
      request_id: requestId(),
      ...extra,
    };
    setError("");
    setPending({ id: body.request_id, body });
    try {
      const job = await api<Job>("/actions", body);
      if (job.status === "failed") {
        setPending(null);
        setError(job.error ?? "操作失败");
      }
    } catch (e) {
      if (e instanceof ApiError) {
        setPending(null);
        setError(e.message);
      } else setError(`操作未确认：${String(e)}。请用原请求重试，不要重复输出操作。`);
    }
  }
  async function control() {
    const takeover = !owner && !!state?.control_owner;
    if (
      takeover &&
      !window.confirm(
        "接管此仪器的控制权？另一浏览器将只能查看数据。采集和输出不变，已受理的操作继续完成。",
      )
    )
      return;
    setControlBusy(true);
    setError("");
    try {
      await api("/control", { client_id: client, release: owner, takeover });
      setState(await api<State>("/state"));
    } catch (e) {
      setError(String(e));
    } finally {
      setControlBusy(false);
    }
  }
  function changeRange(r: Range, pan: boolean) {
    if (pan) setFollow(false);
    setViewWindow(r.end - r.start);
    setRange(r);
  }
  const freshness =
    !online || Date.now() - updated > 2500
      ? "数据陈旧"
      : measuring
        ? "滚动更新"
        : "保持值 · 未采集";
  return (
    <>
      <header>
        <strong className="brand">
          HVPM <small>功耗工作台</small>
        </strong>
        <nav>
          {[
            ["measure", "测量", Activity],
            ["settings", "仪器", Settings],
            ["history", "历史", Archive],
          ].map(([id, label, Icon]) => (
            <button key={String(id)} aria-pressed={page === id} onClick={() => setPage(String(id))}>
              {React.createElement(Icon as typeof Activity, { size: 16 })}
              {String(label)}
            </button>
          ))}
        </nav>
        <span className="badge">
          {online ? (config ? `HVPM ${config.serial}` : "设备离线") : "服务断开"}
        </span>
        <button disabled={!online || controlBusy} onClick={() => void control()}>
          {controlBusy ? "正在更新控制权…" : controlLabel}
        </button>
      </header>
      {login ? (
        <main className="login">
          <h2>访问工作台</h2>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              api("/login", { token: key })
                .then(() => {
                  setKey("");
                  setLogin(false);
                })
                .catch((e) => setError(String(e)));
            }}
          >
            <input
              aria-label="访问 key"
              type="password"
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
            <button>登录</button>
          </form>
        </main>
      ) : (
        <main>
          {pending && (
            <div className="notice">
              操作等待确认：{pending.id}
              <button
                onClick={() =>
                  api<Job>("/actions", pending.body)
                    .then((j) => {
                      if (j.status === "succeeded" || j.status === "failed") {
                        setPending(null);
                        if (j.error) setError(j.error);
                      }
                    })
                    .catch((e) => setError(String(e)))
                }
              >
                查询／重试原请求
              </button>
              <button
                onClick={() => {
                  if (confirm("仅放弃界面等待，不撤销设备操作。请先检查当前设备状态。"))
                    setPending(null);
                }}
              >
                放弃等待
              </button>
            </div>
          )}
          {(error || state?.error) && (
            <div role="alert" className="error">
              {error || state?.error}
              <button onClick={() => setError("")}>收起提示</button>
            </div>
          )}
          {state?.state === "offline" && (
            <button disabled={!owner || busy} onClick={() => command("connect")}>
              重新连接仪器（不修改输出）
            </button>
          )}
          {state?.state === "error" && !state.record_id && (
            <button disabled={!owner || busy} onClick={() => command("finish")}>
              确认采集停止并刷新状态
            </button>
          )}
          <div className="output-strip">
            <Power size={16} />
            <b>
              输出{" "}
              {config?.output_enabled == null
                ? "状态未知"
                : config.output_enabled
                  ? "开启"
                  : "关闭"}
            </b>
            <span>设定 {config ? fmt(config.voltage_v, "V") : "—"}</span>
            <span>安全上限 4.20 V</span>
            <span>运行限流 {config ? fmt(config.runtime_limit_a, "A") : "—"}</span>
            <span className="muted">采集暂停不关闭供电</span>
            <button
              className="danger"
              disabled={!owner || !config || busy || measuring}
              onClick={() => {
                if (confirm("确认关闭输出？被测设备将断电。"))
                  void command("configure", { settings: { voltage_v: 0 } });
              }}
            >
              关闭输出
            </button>
          </div>
          {page === "settings" ? (
            <section className="panel settings">
              <h2>仪器输出设置</h2>
              <p>
                仅暂停采集后可修改；设置电压会开启输出，0 V
                表示关闭。不会自动恢复输出或执行电压校准。
              </p>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (confirm(`将输出设置为 ${voltage} V？当前连接的设备会受到影响。`))
                    void command("configure", {
                      settings: { voltage_v: Number(voltage) },
                    });
                }}
              >
                <label>
                  输出电压 / V
                  <input
                    required
                    type="number"
                    min="0"
                    max="4.2"
                    step="0.01"
                    value={voltage}
                    onChange={(e) => setVoltage(e.target.value)}
                  />
                </label>
                <button disabled={!owner || measuring || busy}>应用电压</button>
              </form>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (confirm("确认修改启动和运行电流限制？"))
                    void command("configure", {
                      settings: {
                        startup_limit_a: Number(startup),
                        runtime_limit_a: Number(runtime),
                      },
                    });
                }}
              >
                <label>
                  启动限流 / A
                  <input
                    required
                    type="number"
                    min="0"
                    max="15"
                    step="any"
                    value={startup}
                    onChange={(e) => setStartup(e.target.value)}
                  />
                </label>
                <label>
                  运行限流 / A
                  <input
                    required
                    type="number"
                    min="0"
                    max="15"
                    step="any"
                    value={runtime}
                    onChange={(e) => setRuntime(e.target.value)}
                  />
                </label>
                <button disabled={!owner || measuring || busy}>应用限流</button>
              </form>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (confirm("确认改变 USB passthrough？可能改变被测设备的 USB 供电/连接。"))
                    void command("configure", {
                      settings: { usb_mode: Number(usb) },
                    });
                }}
              >
                <label>
                  USB passthrough
                  <select value={usb} onChange={(e) => setUSB(e.target.value)}>
                    <option value="0">关闭</option>
                    <option value="1">开启</option>
                    <option value="2">自动</option>
                  </select>
                </label>
                <button disabled={!owner || measuring || busy}>应用 USB 模式</button>
              </form>
              <p>AUX 需要独立外部校准，当前仅保存其原始 ADC 数据，不展示未经验证的电流或功率。</p>
            </section>
          ) : (
            <>
              {page === "history" && (
                <section className="panel">
                  <h2>历史记录</h2>
                  <div className="history-list">
                    {records.map((r) => (
                      <button
                        key={r.id}
                        aria-pressed={history?.id === r.id}
                        onClick={() => {
                          setHistory(r);
                          setFollow(false);
                          setRange({ start: 0, end: Math.max(0.01, r.end) });
                        }}
                      >
                        {r.name} · {r.records.toLocaleString()} 点 · {r.status}
                      </button>
                    ))}
                  </div>
                </section>
              )}
              <section className="readings">
                {(["main_a", "main_w", "main_v"] as Field[]).map((f) => (
                  <div key={f}>
                    <label>{fields[f].name}</label>
                    <strong>
                      {fmt((page === "history" ? wave : rolling)?.latest[f], fields[f].unit, 7)}
                    </strong>
                  </div>
                ))}
                <small>
                  {updated ? freshness : "等待样本"} ·{" "}
                  {page === "history" ? "历史视窗末样本" : "最新已存有效样本"}
                </small>
              </section>
              {page === "measure" && (
                <div className="controls">
                  <input
                    aria-label="记录名称"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                  />
                  <button
                    disabled={!owner || busy || state?.state !== "idle" || !name.trim()}
                    onClick={() => command("start", { name })}
                  >
                    <Play size={15} />
                    开始采集
                  </button>
                  <button disabled={!owner || busy || !measuring} onClick={() => command("pause")}>
                    <Pause size={15} />
                    暂停采集
                  </button>
                  <button
                    disabled={!owner || busy || state?.state !== "paused"}
                    onClick={() => command("resume")}
                  >
                    <Play size={15} />
                    继续
                  </button>
                  <button
                    disabled={!owner || busy || !state?.record_id}
                    onClick={() => command("finish")}
                  >
                    <Square size={15} />
                    结束记录
                  </button>
                  <span>
                    全量保存 · {state?.calibrated ? "已获得校准样本" : "等待设备校准样本"}
                  </span>
                </div>
              )}
              <div className={`measurement-workspace${analysisOpen ? "" : " analysis-collapsed"}`}>
                <div className="wave-pane">
                  <div className="view-tools">
                    {Object.entries(fields).map(([f, label]) => (
                      <label key={f}>
                        <input
                          type="checkbox"
                          checked={selected.includes(f as Field)}
                          onChange={() =>
                            setSelected((v) =>
                              v.includes(f as Field)
                                ? v.length > 1
                                  ? v.filter((x) => x !== f)
                                  : v
                                : [...v, f as Field],
                            )
                          }
                        />
                        {label.name}
                      </label>
                    ))}
                    <button aria-pressed={following} onClick={() => setFollow(true)}>
                      跟随
                    </button>
                    <button aria-pressed={!following} onClick={() => setFollow(false)}>
                      冻结视图
                    </button>
                    <button
                      className="analysis-toggle"
                      aria-expanded={analysisOpen}
                      aria-controls="power-analysis"
                      onClick={() => setAnalysisOpen((open) => !open)}
                    >
                      {analysisOpen ? "收起功耗分析" : "展开功耗分析"}
                    </button>
                  </div>
                  {recordId ? (
                    <Scope
                      data={wave}
                      selected={selected}
                      range={range}
                      onRange={changeRange}
                      onROI={(r) => {
                        setFollow(false);
                        setROI(r);
                      }}
                    />
                  ) : (
                    <div className="empty">开始采集后显示真实波形，不生成演示数据。</div>
                  )}
                </div>
                {analysisOpen && (
                  <Analysis
                    rolling={rolling?.stats}
                    fixed={roiStats?.stats}
                    roi={roi}
                    windowS={windowS}
                    onWindow={setWindow}
                    onClear={() => setROI(null)}
                    history={page === "history"}
                  />
                )}
              </div>
              {recordId && (
                <div className="record-exports">
                  <a href={`/api/records/${recordId}/csv`}>导出全量 CSV</a>
                  <a href={`/api/records/${recordId}/download`}>备份记录（含原始包）</a>
                </div>
              )}
            </>
          )}
          <footer>
            <span>
              整次记录累计{" "}
              {rolling?.totals
                ? `${rolling.totals.charge_mah?.toPrecision(5) ?? "—"} mAh / ${rolling.totals.energy_mwh?.toPrecision(5) ?? "—"} mWh`
                : "—"}
            </span>
            <span>
              接收 {state?.received.toLocaleString() ?? 0} · 落盘{" "}
              {state?.committed.toLocaleString() ?? 0} · 设备丢样 {state?.dropped ?? 0} · 序号缺口{" "}
              {state?.gaps ?? 0}
            </span>
            <details>
              <summary>诊断与最近操作</summary>
              <p>
                有效接收 {state?.effective_sps?.toFixed(1) ?? "—"} SPS · 原生 5 kSPS（无设置项）
              </p>
              <p>数据目录：{state?.data_dir}</p>
              <p>时间轴由 200 us 观测周期推算，不是硬件时间戳。校准槽与丢样不作为负载测量积分。</p>
              {state?.jobs.map((j) => (
                <p key={j.id}>
                  {j.action} · {j.status} {j.error}
                </p>
              ))}
            </details>
          </footer>
        </main>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
