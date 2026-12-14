import { test, expect, type Page } from "@playwright/test";
async function setup(page: Page, initialOwner: string | null = null) {
  let end = 10,
    revision = 0;
  const requests: any[] = [];
  const controls: { client_id: string; release?: boolean; takeover?: boolean }[] = [];
  const actions: unknown[] = [];
  const state = {
    session: "test-session",
    state: "measuring",
    record_id: "a".repeat(32),
    received: 50000,
    committed: 50000,
    dropped: 0,
    gaps: 0,
    uncalibrated: 0,
    calibrated: true,
    jobs: [],
    control_owner: initialOwner,
    device: {
      serial: "mock",
      model: "HVPM",
      firmware: 32,
      voltage_v: 3.8,
      startup_limit_a: 2,
      runtime_limit_a: 3,
      usb_mode: 2,
      output_enabled: true,
      max_voltage_v: 4.2,
    },
    data_dir: "/test",
  };
  await page.route("**/api/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    if (path === "/api/state") return r.fulfill({ json: state });
    if (path === "/api/control") {
      const body = r.request().postDataJSON();
      controls.push(body);
      if (state.control_owner && state.control_owner !== body.client_id && !body.takeover)
        return r.fulfill({ status: 409, json: { detail: "another browser holds control" } });
      state.control_owner = body.release ? null : body.client_id;
      return r.fulfill({ json: { owner: state.control_owner } });
    }
    if (path === "/api/actions") actions.push(r.request().postDataJSON());
    if (path.endsWith("/view")) {
      const q = r.request().postDataJSON();
      requests.push(q);
      end += 0.05;
      const stop = q.rolling ? end : q.end,
        start = q.rolling ? Math.max(0, stop - q.window_s) : q.start;
      const fixed = !q.rolling && q.fields.length === 0;
      const metrics = {
        main_a: { mean: fixed ? 0.001 : 0.003, min: 0.001, max: 0.007, std: 0.002 },
        main_w: { mean: fixed ? 0.004 : 0.012, min: 0.004, max: 0.028, std: 0.008 },
      };
      return r.fulfill({
        json: {
          start,
          end: stop,
          revision: revision++,
          record_status: "recording",
          latest: { main_a: 0.003, main_w: 0.012, main_v: 4 },
          stats: {
            start,
            end: stop,
            window_s: q.window_s ?? stop - start,
            span_s: stop - start,
            covered_s: stop - start,
            count: 50000,
            segments: 1,
            complete: true,
            warming: false,
            metrics,
            charge_mah: 0.004,
            energy_mwh: 0.016,
          },
          series: Object.fromEntries(
            q.fields.map((f: string) => [
              f,
              {
                unit: f.endsWith("_a") ? "A" : f.endsWith("_v") ? "V" : "W",
                points: [
                  [start, 0.001],
                  [(start + stop) / 2, 0.007],
                  [stop - 0.001, 0.003],
                ],
              },
            ]),
          ),
        },
      });
    }
    return r.fulfill({ json: [] });
  });
  await page.goto("/");
  await expect(page.getByLabel("功耗分析", { exact: true })).toContainText("3 mA");
  return { requests, state, controls, actions };
}
test("confirmed takeover revokes the old browser without touching acquisition or output", async ({
  page,
}) => {
  const m = await setup(page, "other-pc");
  const pause = page.getByRole("button", { name: "暂停采集", exact: true });
  await expect(pause).toBeDisabled();
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.getByRole("button", { name: "接管控制权", exact: true }).click();
  expect(m.controls).toHaveLength(0);
  expect(m.state.control_owner).toBe("other-pc");

  page.once("dialog", async (dialog) => {
    expect(dialog.message()).toContain("采集和输出不变");
    await dialog.accept();
  });
  await page.getByRole("button", { name: "接管控制权", exact: true }).click();
  await expect(page.getByRole("button", { name: "释放控制权", exact: true })).toBeVisible();
  await expect(pause).toBeEnabled();
  expect(m.controls).toEqual([
    { client_id: m.state.control_owner, release: false, takeover: true },
  ]);
  expect(m.state.state).toBe("measuring");
  expect(m.state.device.voltage_v).toBe(3.8);
  expect(m.state.record_id).toBe("a".repeat(32));

  // Another PC takes over: this page becomes read-only on its next state poll.
  m.state.control_owner = "other-pc-again";
  await expect(page.getByRole("button", { name: "接管控制权", exact: true })).toBeVisible();
  await expect(pause).toBeDisabled();
  const count = m.requests.length;
  await expect.poll(() => m.requests.length).toBeGreaterThan(count + 2);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "接管控制权", exact: true }).click();
  await page.getByRole("button", { name: "释放控制权", exact: true }).click();
  await expect(page.getByRole("button", { name: "申请控制权", exact: true })).toBeVisible();
  expect(m.controls.at(-1)).toEqual({
    client_id: m.controls[0].client_id,
    release: true,
    takeover: false,
  });
  await expect(pause).toBeDisabled();
  expect(m.actions).toEqual([]);
});

test("takeover failure stays visible and does not grant local write access", async ({ page }) => {
  await setup(page, "other-pc");
  await page.route("**/api/control", (r) =>
    r.fulfill({ status: 409, json: { detail: "control unavailable" } }),
  );
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "接管控制权", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("control unavailable");
  await expect(page.getByRole("button", { name: "接管控制权", exact: true })).toBeEnabled();
  await expect(page.getByRole("button", { name: "暂停采集", exact: true })).toBeDisabled();
});
test("rolling statistics continue while the waveform is frozen, zoomed and selected", async ({
  page,
}) => {
  const m = await setup(page);
  await expect(page.getByRole("combobox", { name: /采样率/ })).toHaveCount(0);
  await page.getByRole("button", { name: "冻结视图", exact: true }).click();
  const count = m.requests.filter((r) => r.rolling && r.fields.length === 0).length;
  await expect
    .poll(() => m.requests.filter((r) => r.rolling && r.fields.length === 0).length)
    .toBeGreaterThan(count + 2);
  const box = (await page.locator(".u-over").boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.2, box.y + box.height * 0.5);
  await page.mouse.wheel(0, -200);
  await expect
    .poll(
      () =>
        m.requests.filter((r) => !r.rolling && r.fields.length).at(-1)?.end -
        m.requests.filter((r) => !r.rolling && r.fields.length).at(-1)?.start,
    )
    .toBeLessThan(10);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.5, {
    steps: 5,
  });
  await page.mouse.up();
  await expect(page.getByRole("heading", { name: /固定选区/ })).toBeVisible();
  await page.getByLabel("统计窗口", { exact: true }).selectOption("60");
  await expect
    .poll(() => m.requests.filter((r) => r.rolling && !r.fields.length).at(-1)?.window_s)
    .toBe(60);
  await page.screenshot({ path: "/tmp/hvpm-e2e/ui-mock.png", fullPage: true });
});
test("settings keep 4.2-volt bound and cannot write during acquisition", async ({ page }) => {
  const m = await setup(page);
  await page.getByRole("button", { name: "申请控制权" }).click();
  await page.getByRole("button", { name: "仪器", exact: true }).click();
  await expect(page.getByRole("button", { name: "应用电压", exact: true })).toBeDisabled();
  await expect(page.getByLabel("输出电压 / V")).toHaveAttribute("max", "4.2");
  await expect(page.getByRole("button", { name: "关闭输出", exact: true })).toBeDisabled();
  m.state.state = "paused";
  await expect(page.getByRole("button", { name: "应用电压", exact: true })).toBeEnabled();
  await page.getByLabel("输出电压 / V").fill("4.21");
  expect(
    await page.getByLabel("输出电压 / V").evaluate((el: HTMLInputElement) => el.checkValidity()),
  ).toBe(false);
  await page.getByLabel("输出电压 / V").fill("4.2");
  expect(
    await page.getByLabel("输出电压 / V").evaluate((el: HTMLInputElement) => el.checkValidity()),
  ).toBe(true);
});
test("three units have separate synchronized tracks", async ({ page }) => {
  await setup(page);
  await page.getByLabel("Main 电压", { exact: true }).check();
  await page.getByLabel("Main 功率", { exact: true }).check();
  await expect(page.locator(".chart-host")).toHaveCount(3);
  await expect(page.locator(".track-label b")).toHaveText(["A", "V", "W"]);
});

test("Shift wheel changes the numeric Y ticks without changing the rolling window", async ({
  page,
}) => {
  await page.addInitScript(() => {
    const original = CanvasRenderingContext2D.prototype.fillText;
    const clear = CanvasRenderingContext2D.prototype.clearRect;
    const labels = new WeakMap<HTMLCanvasElement, string[]>();
    CanvasRenderingContext2D.prototype.clearRect = function (...args) {
      labels.set(this.canvas, []);
      return clear.apply(this, args);
    };
    CanvasRenderingContext2D.prototype.fillText = function (text, x, y, width) {
      const list = labels.get(this.canvas) ?? [];
      if (x < 92 * devicePixelRatio && /^[-+\d.]+(?:e[-+]?\d+)?$/.test(text)) list.push(text);
      labels.set(this.canvas, list);
      return width === undefined
        ? original.call(this, text, x, y)
        : original.call(this, text, x, y, width);
    };
    Object.assign(window, { axisLabels: (c: HTMLCanvasElement) => labels.get(c) ?? [] });
  });
  const m = await setup(page);
  const ticks = () =>
    page
      .locator(".u-wrap canvas")
      .evaluate((c) =>
        (window as unknown as { axisLabels: (c: HTMLCanvasElement) => string[] }).axisLabels(
          c as HTMLCanvasElement,
        ),
      );
  await expect.poll(ticks).not.toEqual([]);
  const before = await ticks();
  const box = (await page.locator(".u-over").boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.keyboard.down("Shift");
  await page.mouse.wheel(0, -250);
  await page.keyboard.up("Shift");
  await expect.poll(ticks).not.toEqual(before);
  const zoomed = await ticks();
  const n = m.requests.length;
  await expect.poll(() => m.requests.length).toBeGreaterThan(n + 5);
  expect(await ticks()).toEqual(zoomed);
  expect(m.requests.filter((r) => r.rolling && !r.fields.length).at(-1)?.window_s).toBe(10);
  await page.getByRole("button", { name: "Y 自动" }).click();
  await expect.poll(ticks).toEqual(before);
});

test("time zoom keeps follow span even when the recording initially covers less time", async ({
  page,
}) => {
  const m = await setup(page);
  const plot = (await page.locator(".u-over").boundingBox())!;
  await page.mouse.move(plot.x + plot.width / 2, plot.y + 50);
  await page.mouse.wheel(0, -250);
  await expect
    .poll(() => m.requests.filter((r) => r.rolling && r.fields.length).at(-1)?.window_s)
    .toBeLessThan(10);
  const span = m.requests.filter((r) => r.rolling && r.fields.length).at(-1).window_s;
  await page.getByRole("button", { name: "冻结视图", exact: true }).click();
  await page.getByRole("button", { name: "跟随", exact: true }).click();
  await expect
    .poll(() => m.requests.filter((r) => r.rolling && r.fields.length).at(-1)?.window_s)
    .toBe(span);
});

for (const size of [
  { width: 1366, height: 768 },
  { width: 1440, height: 900 },
]) {
  test(`waveform and rolling/selection comparison fit together at ${size.width}x${size.height}`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    const m = await setup(page);
    const plot = (await page.locator(".u-over").boundingBox())!;
    await page.mouse.move(plot.x + plot.width * 0.2, plot.y + plot.height * 0.45);
    await page.mouse.down();
    await page.mouse.move(plot.x + plot.width * 0.6, plot.y + plot.height * 0.45, { steps: 5 });
    await page.mouse.up();
    await expect(page.getByRole("heading", { name: /固定选区/ })).toBeVisible();
    const regions = await page.locator(".readings, .scope, .analysis-panel").evaluateAll((nodes) =>
      nodes.map((n) => {
        const r = n.getBoundingClientRect();
        return { top: r.top, bottom: r.bottom, width: r.width, height: r.height };
      }),
    );
    expect(regions).toHaveLength(3);
    for (const r of regions) {
      expect(r.top).toBeGreaterThanOrEqual(0);
      expect(r.bottom).toBeLessThanOrEqual(size.height);
    }
    expect(regions[1].width).toBeGreaterThan(700);
    const exports = (await page.locator(".record-exports").boundingBox())!;
    expect(exports.y).toBeGreaterThanOrEqual(regions[1].bottom);
    expect(await page.evaluate(() => document.documentElement.scrollHeight)).toBeLessThanOrEqual(
      size.height,
    );
    const mean = page.getByRole("row", { name: /^平均电流/ });
    await expect(mean.getByRole("cell")).toHaveText(["3 mA", "1 mA"]);
    const bounds = m.requests.filter((r) => !r.rolling && !r.fields.length).at(-1);
    const count = m.requests.filter((r) => r.rolling && !r.fields.length).length;
    await expect
      .poll(() => m.requests.filter((r) => r.rolling && !r.fields.length).length)
      .toBeGreaterThan(count + 2);
    expect(m.requests.filter((r) => !r.rolling && !r.fields.length).at(-1)).toEqual(bounds);
    await expect(mean.getByRole("cell")).toHaveText(["3 mA", "1 mA"]);
    await page.screenshot({ path: `/tmp/hvpm-e2e/analysis-${size.width}.png`, fullPage: true });
    await page.getByLabel("Main 电压", { exact: true }).check();
    await page.getByLabel("Main 功率", { exact: true }).check();
    await expect(page.locator(".chart-host")).toHaveCount(3);
    const last = (await page.locator(".chart-host").last().boundingBox())!;
    expect(last.y + last.height).toBeLessThan(size.height);
    expect(last.height).toBeGreaterThanOrEqual(100);
    await page.screenshot({
      path: `/tmp/hvpm-e2e/analysis-three-${size.width}.png`,
      fullPage: true,
    });
    expect(m.actions).toEqual([]);
  });
}

test("comparison stacks on narrow screens and clearing ROI never displays stale fixed values", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const m = await setup(page);
  const mean = page.getByRole("row", { name: /^平均电流/ });
  await expect(mean.getByRole("cell")).toHaveText(["3 mA", "—"]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.locator(".u-over").scrollIntoViewIfNeeded();
  const box = (await page.locator(".u-over").boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.2, box.y + box.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.7, box.y + box.height * 0.5, { steps: 5 });
  await page.mouse.up();
  await expect(mean.getByRole("cell")).toHaveText(["3 mA", "1 mA"]);
  await page.getByRole("button", { name: "清除选区", exact: true }).click();
  await expect(mean.getByRole("cell")).toHaveText(["3 mA", "—"]);
  await expect(page.getByText("尚未框选", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  expect(m.actions).toEqual([]);
});

test("resizing from desktop keeps real plot visible through responsive breakpoints", async ({
  page,
}) => {
  await setup(page);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  for (const width of [1200, 1100, 1099, 1000, 800, 600, 390, 1366]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(250);
    const sizes = await page
      .locator(".measurement-workspace, .wave-pane, .scope, .chart-host, .u-over")
      .evaluateAll((nodes) =>
        nodes.map((n) => {
          const r = n.getBoundingClientRect();
          return { name: n.className, w: r.width, h: r.height, top: r.top, bottom: r.bottom };
        }),
      );

    const plot = sizes.at(-1)!;
    expect(plot.w).toBeGreaterThan(100);
    expect(plot.h).toBeGreaterThan(80);
    const scope = sizes.find((r) => r.name === "scope")!;
    expect(plot.top).toBeGreaterThanOrEqual(scope.top);
    expect(plot.bottom).toBeLessThanOrEqual(scope.bottom);
    await page.locator(".u-over").scrollIntoViewIfNeeded();
    await expect(page.locator(".u-over")).toBeInViewport();
  }
  await page.getByLabel("Main 电压", { exact: true }).check();
  await page.getByLabel("Main 功率", { exact: true }).check();
  for (const width of [1099, 600, 1366]) {
    await page.setViewportSize({ width, height: 900 });
    await page.waitForTimeout(250);
    const scope = (await page.locator(".scope").boundingBox())!;
    const tracks = await page.locator(".u-over").evaluateAll((nodes) =>
      nodes.map((n) => {
        const r = n.getBoundingClientRect();
        return { top: r.top, bottom: r.bottom, height: r.height };
      }),
    );
    expect(tracks).toHaveLength(3);
    for (const r of tracks) {
      expect(r.top).toBeGreaterThanOrEqual(scope.y);
      expect(r.bottom).toBeLessThanOrEqual(scope.y + scope.height);
      expect(r.height).toBeGreaterThan(60);
    }
  }
  expect(errors).toEqual([]);
});

test("analysis folds without resetting plots, selection or rolling updates", async ({ page }) => {
  const m = await setup(page);
  const plot = page.locator(".u-over");
  const box = (await plot.boundingBox())!;
  await page.mouse.move(box.x + box.width * 0.2, box.y + box.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.6, box.y + box.height * 0.5, { steps: 5 });
  await page.mouse.up();
  const mean = page.getByRole("row", { name: /^平均电流/ });
  await expect(mean.getByRole("cell")).toHaveText(["3 mA", "1 mA"]);
  const fixed = m.requests.filter((r) => !r.rolling && !r.fields.length).at(-1);
  const count = m.requests.filter((r) => r.rolling && !r.fields.length).length;
  const canvas = await page.locator(".chart-host canvas").elementHandle();
  await page.getByRole("button", { name: "收起功耗分析", exact: true }).click();
  await expect(page.getByRole("button", { name: "展开功耗分析", exact: true })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await expect(page.getByRole("region", { name: "功耗分析", exact: true })).toHaveCount(0);
  await expect.poll(async () => (await plot.boundingBox())!.width).toBeGreaterThan(box.width + 300);
  expect(await canvas!.evaluate((c) => c.isConnected)).toBe(true);
  await expect
    .poll(() => m.requests.filter((r) => r.rolling && !r.fields.length).length)
    .toBeGreaterThan(count + 2);
  expect(m.requests.filter((r) => !r.rolling && !r.fields.length).at(-1)).toEqual(fixed);
  for (const width of [1099, 800, 390, 1366]) {
    await page.setViewportSize({ width, height: 900 });
    await page.getByRole("button", { name: "展开功耗分析", exact: true }).click();
    await expect(page.getByRole("heading", { name: "功耗分析", exact: true })).toBeVisible();
    await expect(mean.getByRole("cell")).toHaveText(["3 mA", "1 mA"]);
    await page.getByRole("button", { name: "收起功耗分析", exact: true }).click();
    await expect(page.getByRole("button", { name: "展开功耗分析", exact: true })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    await plot.scrollIntoViewIfNeeded();
    const b = (await plot.boundingBox())!;
    expect(b.height).toBeGreaterThan(80);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
      width,
    );
  }
  expect(m.actions).toEqual([]);
});
