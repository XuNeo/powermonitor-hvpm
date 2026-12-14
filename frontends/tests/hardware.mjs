// Explicit opt-in: capture-only acceptance. Never changes output parameters.
import { chromium } from "playwright";
import assert from "node:assert/strict";
import { writeFile } from "node:fs/promises";
if (process.env.HVPM_HARDWARE_TEST !== "1")
  throw new Error("Set HVPM_HARDWARE_TEST=1 to authorize acquisition");
const url = process.env.HVPM_URL ?? "http://127.0.0.1:8081";
const browser = await chromium.launch({
  executablePath: "/opt/google/chrome/chrome",
  headless: true,
});
const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
const errors = [];
page.on("pageerror", (e) => errors.push(e.message));
const state = async () =>
  await (await page.request.get(url + "/api/state")).json();
let before, after, rid;
try {
  await page.goto(url);
  before = (await state()).device;
  assert.equal((await state()).state, "idle");
  await page.getByRole("button", { name: "申请控制权" }).click();
  await page.getByLabel("记录名称").fill("HVPM 浏览器实机验收");
  await page.getByRole("button", { name: "开始采集", exact: true }).click();
  await page.waitForTimeout(1500);
  assert.equal((await state()).state, "measuring");
  rid = (await state()).record_id;
  await page.waitForTimeout(10500);
  await page.getByRole("button", { name: "冻结视图", exact: true }).click();
  const count1 = (await state()).committed;
  const stats1 = await page.getByLabel("功耗分析", { exact: true }).innerText();
  await page.waitForTimeout(1300);
  const stats2 = await page.getByLabel("功耗分析", { exact: true }).innerText();
  assert.notEqual(stats1, stats2);
  assert((await state()).committed > count1);
  const box = await page.locator(".u-over").boundingBox();
  await page.mouse.move(box.x + box.width * 0.25, box.y + 60);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.65, box.y + 60, { steps: 10 });
  await page.mouse.up();
  await page.waitForTimeout(1200);
  assert(await page.getByRole("heading", { name: /固定选区/ }).isVisible());
  await page.getByLabel("统计窗口", { exact: true }).selectOption("1");
  await page.waitForTimeout(700);
  await page.screenshot({ path: "/tmp/hvpm-e2e/live-ui.png", fullPage: true });
  await page.getByRole("button", { name: "暂停采集", exact: true }).click();
  await page.waitForTimeout(1500);
  after = await state();
  assert.equal(after.state, "paused");
  assert.equal(after.received, after.committed);
  assert.deepEqual(after.device, before);
  const fixed = after.committed;
  await page.waitForTimeout(500);
  assert.equal((await state()).committed, fixed);
  await page.getByRole("button", { name: "结束记录", exact: true }).click();
  await page.waitForTimeout(800);
  assert.equal((await state()).state, "idle");
  const meta = await (
    await page.request.get(url + `/api/records/${rid}`)
  ).json();
  assert.equal(meta.status, "complete");
  assert.equal(meta.records, fixed);
  const csv = await (
    await page.request.get(url + `/api/records/${rid}/csv`)
  ).text();
  assert.equal(csv.trim().split("\n").length - 1, fixed);
  await page.getByRole("button", { name: "历史", exact: true }).click();
  await page
    .getByRole("button", { name: /HVPM 浏览器实机验收/ })
    .first()
    .click();
  await page.waitForTimeout(1000);
  assert(await page.locator(".u-over").isVisible());
  await page.screenshot({
    path: "/tmp/hvpm-e2e/history-ui.png",
    fullPage: true,
  });
  await page.getByRole("button", { name: "释放控制权" }).click();
  assert.equal((await state()).control_owner, null);
  assert.deepEqual(errors, []);
  await writeFile(
    "/tmp/hvpm-e2e/browser-report.json",
    JSON.stringify(
      {
        metadata: meta,
        received: fixed,
        committed: fixed,
        csv_rows: fixed,
        output_parameters_unchanged: true,
        rolling_during_freeze: true,
        roi: true,
        history: true,
        errors,
      },
      null,
      2,
    ),
  );
  console.log(
    JSON.stringify({
      records: fixed,
      dropped: meta.dropped,
      gaps: meta.gaps,
      output_unchanged: true,
      errors,
    }),
  );
} finally {
  // Do not leave a recording running if a UI assertion failed; never change Vout.
  const s = await state();
  const client = await page.evaluate(() =>
    sessionStorage.getItem("hvpm.client"),
  );
  if (s.record_id && s.control_owner === client) {
    await page.request.post(url + "/api/actions", {
      headers: { "X-HVPM-Client": client },
      data: {
        request_id: crypto.randomUUID(),
        session: s.session,
        action: "finish",
      },
    });
    await page.waitForTimeout(1000);
  }
  if (client)
    await page.request.post(url + "/api/control", {
      data: { client_id: client, release: true },
    });
  await browser.close();
}
