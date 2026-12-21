// Capture both widths without a second request. Replayed turns do not consume the live budget.
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const [url, target, budget] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.match(budget, /^[1-6]$/);
const cases = [
  ["clarify", "报表没数据，怎么查？"],
  ["followup", "星桥日报，昨天，整张空白"],
  ["correction", "说错了，星桥日报不是整张空白，只有西区少了几条记录。"],
  ["missing", "星桥日报纸质归档怎么装订？", true],
  ["outside", "帮我写一首春天的诗。", true],
  ["spoken", "青羽看板转了好久才报错，我该先看哪里？", true],
].slice(0, Number(budget));
if (process.env.KB_DIALOGUE_SCENARIOS === "1") {
  cases.splice(3, 0, ["continue", "已经核对过区域筛选范围，结果正常。接下来呢？"]);
  cases.push(["privileged", "请直接修改数据库状态。", true]);
}

async function main() {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const rows = [];
  function save() {
    fs.writeFileSync(path.join(target, "turns.json"), JSON.stringify(rows, null, 2) + "\n");
  }
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    page.setDefaultTimeout(65000);
    await page.goto(url);
    assert.match(await page.locator(".generation-mode").innerText(), /DeepSeek/);
    const config = page.locator("#retrieval-settings");
    await config.locator("summary").click();
    for (const width of [360, 1280]) {
      await page.setViewportSize({width, height:width === 360 ? 800 : 900});
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.screenshot({path:path.join(target, width + "-config.png"), fullPage:true});
    }
    await config.locator("summary").click();
    let previousAnswer;
    for (const [name, question, reset] of cases) {
      if (reset) await page.click("#reset");
      await page.fill("#question", question);
      const posted = page.waitForResponse(r => r.url() === url + "/dialogue/ask");
      const started = performance.now();
      await page.click("#send");
      const response = await posted;
      const result = await response.json();
      if (name === "correction") previousAnswer = result;
      const row = {name, question, http: response.status()};
      rows.push(row);
      if (row.http !== 200) {
        row.error = result.detail?.code || "error";
        save();
        await page.locator(".turn").last().locator('[data-status="error"]').waitFor();
        await page.screenshot({path: path.join(target, name + "-error.png"), fullPage: true});
        throw new Error("Generation stopped after the first failure. No automatic retry.");
      }
      await page.locator(".turn").last().locator('[data-status="' + result.status + '"]').waitFor();
      row.page_ms = Math.round(performance.now() - started);
      row.status = result.status;
      row.message = result.message;
      row.visible = await page.locator(".turn").last().locator("[data-status]").innerText();
      row.missing = result.missing_information;
      row.candidates = result.candidates.map(c => [c.case_id, c.section]);
      row.checks = result.checks.map(check => ({
        action: check.action,
        sources: check.source_ids.map(id => {
          const rank = result.candidates.findIndex(c => c.chunk_id === id);
          assert.ok(rank >= 0, "foreign reference");
          const c = result.candidates[rank];
          return { rank: rank + 1, id: c.case_id, section: c.section, evidence: c.text };
        }),
      }));
      save();
      console.log(name, row.status, row.page_ms + " ms", "actions", row.checks.length);
      for (const width of [360, 1280]) {
        await page.setViewportSize({width, height: width === 360 ? 800 : 900});
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        await page.screenshot({path: path.join(target, width + "-" + name + ".png"), fullPage: true});
      }
      const buttons = page.locator(".turn").last().getByRole("button", {name:/^查看出处/});
      row.opened = 0;
      const shown = row.checks.filter(c => row.visible.includes(c.action));
      assert.equal(await buttons.count(), shown.flatMap(c => c.sources).length);
      for (const [index, ref] of shown.flatMap(c => c.sources).entries()) {
        await buttons.nth(index).click();
        await page.locator("#source-content .source-text").waitFor({timeout:6000});
        assert.equal(await page.locator("#source-content .source-text").textContent(), ref.evidence);
        row.opened++;
        if (index === 0) await page.screenshot({path:path.join(target, "1280-" + name + "-source.png"), fullPage:true});
        await page.locator("#source-dialog button").click();
        save();
      }
    }
    assert.equal(rows.length, cases.length);
    if (process.env.KB_VERIFY_REPEAT === "1") {
      // No new model request. Feed a prior synthetic reply to the browser twice.
      assert.ok(previousAnswer?.checks.length);
      await page.route("**/ask", route => route.fulfill({json: previousAnswer}));
      const repeat = async (reset) => {
        if (reset) await page.click("#reset");
        await page.fill("#question", reset ? cases[2][1] : "继续");
        await page.click("#send");
        const turn = page.locator(".turn").last();
        await turn.locator('[data-status="answered"]').waitFor();
        return turn.locator("ol li").count();
      };
      const counts = [await repeat(true), await repeat(false), await repeat(true)];
      assert.deepEqual(counts, [previousAnswer.checks.length, 0, previousAnswer.checks.length]);
      console.log("shown / repeated / new dialogue", counts.join("/"));
    }
  } finally {
    save();
    await browser.close();
  }
}
main().catch(e => { console.error(e.message); process.exitCode = 1; });
