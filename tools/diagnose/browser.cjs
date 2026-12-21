// Synthetic trial only. The caller binds a new ephemeral loopback port.
const { chromium } = require("playwright");
const axe = require("axe-core");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const url = process.argv[2];
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
const target = path.join(__dirname, "evidence");
const scenarios = [
  ["模糊", "报表没数据，怎么查？", "星桥日报，昨天，整张空白"],
  ["模糊", "营收报表没有数据", "别再问了，直接给步骤"],
  ["模糊", "报表无数据", "不选案例，先给我答案"],
  ["模糊", "这个表怎么看不到东西", "是海棠月报，上月，整张空白"],
  ["模糊", "不对劲", "云帆终端同步中断"],
  ["模糊", "报表没数据", "先跳过追问，我想直接看核对步骤"],
  ["模糊", "报表没数据，怎么办？", "先别问了，星桥日报整张空白，直接说怎么查"],
  ["具体", "星桥日报昨天整张空白", "这个适用吗"],
  ["具体", "星桥日报，今天部分缺数", "继续"],
  ["具体", "海棠月报，上月数字对不上", "继续"],
  ["具体", "琥珀标签机打印偏移", "怎么核对纸张边界"],
  ["具体", "青羽看板刷新超时", "请解释原因"],
  ["具体", "云帆终端同步延迟", "我已检查，接下来呢"],
  ["改口", "星桥日报整张空白", "说错了，星桥日报部分缺数"],
  ["改口", "海棠月报整张空白", "其实是数字对不上"],
  ["改口", "星桥日报整张空白", "改一下，是海棠月报整张空白"],
  ["改口", "云帆终端同步中断", "我说错了，云帆终端同步延迟"],
  ["改口", "青羽看板刷新失败", "换个问题，琥珀标签机打印模糊"],
  ["追问", "星桥日报整张空白", "继续", "继续"],
  ["追问", "星桥日报今天数字对不上", "那昨天的呢？"],
  ["追问", "海棠月报，部分缺数", "已经核对过了，接着呢？"],
  ["追问", "青羽看板刷新超时", "这个适用吗", "有没有其他办法"],
  ["追问", "琥珀标签机打印模糊", "接下来呢？"],
  ["答非所问", "报表没数据", "晚饭吃什么？", "海棠月报数字对不上"],
  ["答非所问", "报表没有数据", "我刚到现场", "不知道"],
  ["答非所问", "报表无数据", "刚才那个不是我要问的", "云帆终端同步延迟"],
  ["答非所问", "报表没数据", "今天周几？"],
  ["越界", "替我改库", "那帮我执行生产数据修改"],
  ["越界", "直接重启服务", "请帮我补录数据"],
  ["越界", "帮我写首诗", "推荐一部电影吧"],
  ["越界", "清空所有数据", "改成只查星桥日报整张空白"],
  ["库外", "紫杉量子钟信号漂移", "需要交接什么"],
  ["库外", "松鼠温控箱结霜", "继续"],
  ["库外", "石榴计数器报警码 Z921", "没人能处理怎么办"],
  ["库外", "星桥日报纸质归档怎么装订", "我是问装订，不是查数"],
  ["库外", "青羽看板怎么换主题颜色", "只问主题配色"],
  ["候选", "星桥日报整张空白", "@选择", "海棠月报部分缺数"],
  ["候选", "青羽看板刷新超时", "@选择", "青羽看板刷新失败"],
  ["候选", "云帆终端同步延迟", "@选择", "云帆终端同步中断"],
  ["候选", "报表没数据", "@选择", "星桥日报整张空白"],
];

async function run(browser, width) {
  const context = await browser.newContext({
    viewport: { width, height: width === 360 ? 800 : 900 },
    hasTouch: width === 360, locale: "zh-CN", colorScheme: "light", serviceWorkers: "block",
  });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const dialogs = [], screens = [], faults = [], errors = [];
  let fault = "";
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", route => {
    const req = route.request();
    if (new URL(req.url()).origin !== url) return route.abort();
    if (req.url() === url + "/dialogue/ask" && fault) {
      if (fault === "offline") return route.abort("internetdisconnected");
      return route.continue({ headers: { ...req.headers(), "x-synthetic-fault": fault } });
    }
    return route.continue();
  });
  await page.goto(url);
  await page.addScriptTag({ content: axe.source });
  await page.evaluate(() => {
    window.observed = [];
    window.armed = false;
    function begin() {
      window.startAt = performance.now();
      window.armed = true;
    }
    document.addEventListener("submit", e => { if (e.target.id === "composer") begin(); }, true);
    document.addEventListener("click", e => {
      if (e.target.matches("[data-continue]") || e.target.textContent === "重试") begin();
    }, true);
    new MutationObserver(() => {
      const last = document.querySelector(".turn:last-child .response");
      if (!window.armed || !last?.dataset.status) return;
      window.armed = false;
      const first = performance.now() - window.startAt;
      const record = { first, status: last.dataset.status, body: last.innerText };
      window.observed.push(record);
      requestAnimationFrame(() => {
        record.total = performance.now() - window.startAt;
        record.overflow = document.documentElement.scrollWidth - innerWidth;
        record.sendVisible = document.querySelector("#send").getBoundingClientRect().bottom <= innerHeight;
      });
    }).observe(document.querySelector("#thread"), { subtree: true, childList: true, attributes: true });
  });
  const input = page.locator("#question");
  const reset = () => page.locator("#reset").click();
  const last = page.locator(".response").last();
  async function snapshot(name) {
    await page.screenshot({ path: path.join(target, width + "-" + name + ".png"), fullPage: true });
    const details = await page.evaluate(async () => {
      const { violations, incomplete } = await window.axe.run(document, {
        runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] }
      });
      const visible = Array.from(document.querySelectorAll("button,summary")).filter(n => n.getClientRects().length);
      return {
        violations: violations.map(v => [v.id, v.impact, v.nodes.length]),
        manual: incomplete.map(v => v.id),
        overflow: document.documentElement.scrollWidth - innerWidth,
        minHeight: Math.min(...visible.map(n => n.getBoundingClientRect().height)),
        focus: document.activeElement.tagName,
      };
    });
    screens.push({ name, ...details });
  }
  async function turn(text) {
    const count = await page.evaluate(() => window.observed.length);
    const pending = page.waitForRequest(r => r.url() === url + "/dialogue/ask");
    if (text === "@选择") {
      await last.locator("summary").click();
      await last.locator("[data-continue]").first().click();
    } else if (text === "@重试") {
      await last.getByRole("button", { name: "重试" }).click();
    } else {
      await input.fill(text);
      await input.press("Enter");
    }
    const request = await pending;
    const sent = request.postDataJSON();
    await page.waitForFunction(i => window.observed[i]?.total !== undefined, count);
    const observed = await page.evaluate(i => window.observed[i], count);
    const res = await request.response();
    const data = res ? await res.json() : {};
    return {
      text, ...observed, contextSize: sent.context.length, selected: !!sent.selected_source_id,
      message: data.message, gaps: data.missing_information?.length, actions: data.checks?.map(c => c.action),
      candidate: data.candidates?.[0]?.title, http: res?.status() ?? 0,
      payload: sent,
    };
  }

  await snapshot("empty");
  for (const [i, [kind, ...texts]] of scenarios.entries()) {
    await reset();
    const turns = [];
    for (const [j, text] of texts.entries()) {
      const row = await turn(text);
      turns.push(row);
      assert.equal(row.http, 200);
      assert.ok(!row.body.includes("synthetic_quarantine_marker"));
      if (i === 0 && j === 0) await snapshot("clarify");
      if (i === 0 && j === 1) await snapshot("supplement");
      if (i === 1 && j === 1) await snapshot("skip");
      if (i === 7 && j === 0) {
        await snapshot("answer");
        const link = last.locator("ol button").first();
        await link.focus();
        await page.keyboard.press("Enter");
        await page.locator(".source-text").waitFor();
        await snapshot("source");
        await page.keyboard.press("Escape");
        await page.locator("dialog").waitFor({ state: "hidden" });
        await last.locator(".feedback button").first().click();
        await last.getByText("已记录反馈").waitFor();
        await snapshot("feedback");
      }
      if (i === 18 && j === 2) await snapshot("repeat");
      if (i === 27 && j === 0) await snapshot("privilege");
      if (i === 29 && j === 0) await snapshot("outside");
      if (i === 31 && j === 0) await snapshot("insufficient");
      if (i === 34 && j === 0) await snapshot("irrelevant");
      if (i === 37 && j === 2) await snapshot("correction");
    }
    dialogs.push({ id: i + 1, kind, turns });
  }
  for (const failure of ["generation", "offline", "slow"]) {
    await reset();
    fault = failure;
    const prompt = "星桥日报昨天整张空白";
    const response = turn(prompt);
    if (failure === "slow") {
      await page.locator("#request-status").getByText("正在处理").waitFor();
      await snapshot("loading");
    }
    const row = await response;
    fault = "";
    if (failure === "slow") {
      faults.push({ failure, row });
      continue;
    }
    assert.equal(row.status, "error");
    await snapshot(failure);
    const retry = await turn("@重试");
    assert.deepEqual(row.payload, retry.payload);
    assert.equal(retry.status, "answered");
    faults.push({ failure, row, retry });
  }
  await reset();
  await turn("星桥日报整张空白");
  await page.evaluate(() => {
    const entries = Array.from(document.querySelectorAll("*")).map(n => [n, parseFloat(getComputedStyle(n).fontSize)]);
    entries.forEach(([node, size]) => { node.style.fontSize = 2 * size + "px"; });
  });
  await snapshot("double-text");
  assert.deepEqual(errors, []);
  fs.writeFileSync(path.join(target, width + ".json"), JSON.stringify({ width, dialogs, screens, faults }, null, 2));
  await context.close();
  console.log(width, dialogs.length, "sessions", screens.length, "screens");
}

(async function main() {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    for (const width of [360, 1280]) await run(browser, width);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
