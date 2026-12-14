# PowerMonitor HVPM

Monsoon HVPM 的命令行控制与浏览器功耗分析工具。新界面采用 React / uPlot，
FastAPI 服务提供实时波形、滚动统计、固定选区、完整录制和历史回放。
不再依赖 Qt 或外部硬件锁工具。输出电压统一限制为 **0.80–4.20 V，0.01 V 步进**。

## 安装与启动

源码安装（Python 3.10–3.13；Node 20.19+ 或 22.12+ 仅用于构建）：

```sh
npm --prefix frontends ci
npm --prefix frontends run build
uv sync --locked --extra test
uv run powermonitor --help
uv run powermonitor scan
uv run powermonitor serve --host 0.0.0.0 --no-auth
```

发布 wheel 已包含网页，安装后不需要 Node。
硬件访问需要系统 libusb，Linux 用户需要相应 USB 访问权限；macOS 可安装 `libusb`。
本次整合的软件验证在 Linux 进行，不冒称已完成 macOS 实机验证。

`serve` 默认监听 `127.0.0.1:8080`，数据目录为启动时的当前路径，
可用 `--data-dir PATH` 指定。省略 `--serial` 时自动发现并连接唯一的一台仪器，
只读取状态，不启动采样、不修改输出。多台仪器时用 `--serial` 指定；
未找到设备或连接失败时仍可查看历史记录，页面显示原因，接好设备后点击“重新连接仪器”。
默认对外监听需要访问 key；`--no-auth` 仅用于可信网络，网络可达用户均能取得仪器控制权。
网页支持申请、释放和确认接管控制权；已受理操作不因接管而取消。

## 命令行

仅保留五类命令：`scan`、`status`、`output`、`live`、`serve`。
`status/output/live` 可省略 `--serial`，此时必须恰有一台仪器。

```sh
powermonitor scan --json
powermonitor status --serial 36612 --json
powermonitor output on --serial 36612 --voltage 3.8
powermonitor output off --serial 36612
powermonitor live --serial 36612 --interval 0.2
powermonitor live --serial 36612 --seconds 10 --plain
powermonitor live --serial 36612 --seconds 10 --json
```

- `output on` 直接设置并开启输出，无二次确认，也不要求先 `off`。零电压用 `output off`。
- `scan/status/output` 支持 `--json`；`live --json` 每次刷新输出一行，
  包含 elapsed_s/current_a/mean_current_a/peak_current_a/sample_count/quality_warning。
  SDK 日志写 stderr。退出码为 0 成功、1 运行错误、2 参数错误；Ctrl-C 结束 live 会清理采样。
- `live` 默认以 0.2 秒刷新最近电流、窗口平均值和峰值，TTY 显示简易波形；
  `--plain` 只显示数字，`--seconds` 包含开始后的校准时间。live 不保存记录、不修改输出。
- 新 CLI 不保留 `--backend`、模拟器、`--yes` 或旧 GUI 参数。
  `capture/info/stats/export`、`--demo/--open/--screenshot` 已删除；录制、导出由网页提供。
- 原 `.pmcap` 文件不会删除或转换，但新工具不再读取它；需要旧格式时可使用历史版本。
  当前 Web 的 SQLite 记录格式保持不变，可以复用已有记录目录。

## 测量界面

- 名义固定 5 kSPS，全部有效样本和原始 USB 包落盘，没有采样率设置。
- 上方最新读数，左侧波形，右侧可折叠的“功耗分析”：滚动窗口与固定选区逐行显示。
  窄屏上下排列；折叠不停止采集或统计，选区保留。
- 最近 1/10/60 秒或自定义窗口独立滚动更新；框选不会冻结该窗口。
- 滚轮缩放时间，Shift+滚轮缩放所在纵轴，框选统计，Alt/中键拖动平移。
  电流、电压、功率分轨且共用时间轴。
- Main/USB 电流单位 A、电压 V、功率 W。AUX 校准未验证，仅保留原始包，不显示伪造数值。
- 每记录一个 SQLite 文件，原始包、接收时间、有效样本与摘要写入同一事务。
  查询输出有界包络，统计使用原始边界和汇总，而非屏幕顶点。
- 波形冻结或浏览器断网不停止采集。服务器重启将未完成记录标为 interrupted。
  网页提供完整 CSV 和 SQLite 快照下载；不要直接复制活动 SQLite 主文件而遗漏 WAL。

## 输出与数据边界

打开服务、连接、开始/停止采集均不改变输出，不复位 USB、不自动重连或自动恢复输出。
CLI 和 Web 共用设备接口及 4.2 V 校验。应用内文件锁防止同一设备被两进程并发占用，
无外部锁服务依赖；Web 持有设备时 CLI 会明确报占用，不暗中抢占设备。
使用 CLI 操作设备前应结束使用该设备的服务。

4.2 V 是软件设定上限，不是硬件瞬态钳位。校准槽不作为负载采样，缺口不连线、积分不补零。
时间按名义 200 us 观测周期推算，不是硬件绝对时间。设备 FIFO 仍可能丢样，
界面保留丢样和序号缺口计数，不宣称绝对无损。

## 验证与构建

```sh
uv run --locked --extra test python tools/validate.py
npm --prefix frontends test
npm --prefix frontends run test:browser
uv build --out-dir /tmp/powermonitor-dist
uv run --group release twine check --strict /tmp/powermonitor-dist/*
uv run python tools/check_distribution.py /tmp/powermonitor-dist
uv run python tools/server_smoke.py
```

浏览器测试使用 mock，不操作 USB。Linux 本地优先 `/opt/google/chrome/chrome`；
其他环境可设置 `CHROME_BIN` 或安装 Playwright Chromium。
实机脚本必须显式设置 `HVPM_HARDWARE_TEST=1` 才运行，整合期间不会自动执行。
历史验证文档仅作为原版本记录；当前以 `docs/web-integration.md` 的测试范围为准。
