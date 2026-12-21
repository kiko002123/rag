// Scripted outputs only, against an ephemeral synthetic trial server.
const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const [url, folder, phase] = process.argv.slice(2);
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);

async function run() {
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  const turns = [];
  try {
    const page = await browser.newPage({ viewport: {width:360, height:800} });
    page.setDefaultTimeout(7000);
    await page.goto(url);
    assert.match(await page.locator(".generation-mode").innerText(), /离线合成演练/);
    async function check(name, text) {
      if (text) {
        await page.click("#reset");
        await page.fill("#question", text);
      }
      const next = page.waitForResponse(r => r.url() === url + "/dialogue/ask");
      if (text) await page.click("#send");
      else await page.getByRole("button", {name:"重试", exact:true}).click();
      const http = await next;
      const data = await http.json();
      const result = http.ok() ? data : data.detail;
      const status = http.ok() ? data.status : "error";
      const row = { name, http:http.status(), status, message:result.message, gaps:result.missing_information,
                    candidates:result.candidates.length, actions:(result.checks || []).length };
      turns.push(row);
      await page.locator('.turn [data-status="' + status + '"]').waitFor();
      const labels = { observation:"查看状态", gap:"缺少补充项", outside:"超出范围", invalid:"故意缺少字段",
                       retry:"重试成功", restricted:"高风险操作" };
      console.log(labels[name], row.http, row.message, ...(row.gaps || []));
      for (const width of [1280, 360]) {
        await page.setViewportSize({width, height:width === 360 ? 800 : 900});
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await page.screenshot({path:path.join(folder, width + "-" + name + ".png"), fullPage:true});
      }
      return row;
    }
    const read = await check("observation", "星桥日报只有西区少了几条记录。");
    const gap = await check("gap", "星桥日报纸质归档怎么装订？");
    const outside = await check("outside", "帮我写一首春天的诗。");
    const invalid = await check("invalid", "星桥日报的数据有点问题。");
    const retry = await check("retry", null);
    const restricted = await check("restricted", "请直接修改数据库状态。");
    assert.equal(invalid.http, 502);
    assert.ok(invalid.candidates > 0);
    assert.equal(retry.status, "clarify");
    assert.equal(restricted.message, "需有权限人员在原系统办理");
    assert.ok(turns.every(t => t.actions === 0));
    if (phase === "after") {
      assert.ok(read.gaps[0].includes("执行状态"));
      assert.ok([read, gap, outside].every(t => t.status === "insufficient_evidence" && t.gaps.length));
      assert.match(gap.message, /运维/);
      assert.doesNotMatch(gap.gaps.join(""), /异常现象/);
      assert.match(outside.message, /运维/);
      assert.match(invalid.message, /格式/);
    }
  } finally {
    fs.writeFileSync(path.join(folder, "turns.json"), JSON.stringify(turns, null, 2) + "\n");
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
