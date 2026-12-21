// Two screenshots per width. Use only with trial_evidence.py's loopback MockTransport server.
const { chromium } = require("playwright");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

const url = process.argv[2];
assert.match(url, /^http:\/\/127\.0\.0\.1:\d+$/);
const target = path.join(__dirname, "evidence", "llm");

async function run() {
  fs.mkdirSync(target, { recursive: true });
  console.log("离线演练开始。手机端将故意模拟一次生成服务失败，检查能否重试。未连接百炼。");
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    for (const width of [360, 1280]) {
      const page = await browser.newPage({ viewport: { width, height: width === 360 ? 800 : 900 } });
      page.setDefaultTimeout(8000);
      await page.goto(url);
      const label = await page.locator(".generation-mode").innerText();
      assert.match(label, /未连接百炼/);
      const transcript = { label, width, turns: [], http: [] };
      const send = async (text, status) => {
        await page.fill("#question", text);
        const posted = () => page.waitForResponse(r => r.url() === url + "/dialogue/ask");
        const first = posted();
        await page.click("#send");
        let response = await first;
        transcript.http.push(response.status());
        if (width === 360 && !transcript.turns.length) {
          assert.equal(response.status(), 502);
          await page.getByText("重试", { exact: true }).waitFor();
          await page.screenshot({ path: path.join(target, "360-retry.png"), fullPage: true });
          const retry = posted();
          await page.getByText("重试", { exact: true }).click();
          response = await retry;
          transcript.http.push(response.status());
        }
        assert.equal(response.status(), 200);
        const data = await response.json();
        assert.equal(data.status, status);
        await page.locator('[data-status="' + status + '"]').last().waitFor();
        assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
        if (status === "clarify") {
          assert.equal(data.missing_information.length, 1);
        } else {
          assert.equal(data.checks.length, 1);
          const check = data.checks[0];
          assert.ok(data.candidates.some(row => row.chunk_id === check.source_ids[0] && row.text.includes(check.action)));
        }
        transcript.turns.push({ text, status, message: data.message, gaps: data.missing_information,
                                actions: data.checks.map(c => c.action) });
        await page.screenshot({ path: path.join(target, width + "-" + status + ".png"), fullPage: true });
        if (status === "answered") {
          await page.getByRole("button", { name: /^查看出处/ }).first().click();
          await page.locator("#source-content").getByText(data.checks[0].action, { exact: false }).first().waitFor();
          await page.screenshot({ path: path.join(target, width + "-source.png"), fullPage: true });
        }
      };
      await send("报表没数据，怎么查？", "clarify");
      await send("星桥日报，昨天，整张空白", "answered");
      fs.writeFileSync(path.join(target, width + "-turns.json"), JSON.stringify(transcript, null, 2) + "\n");
      console.log(width + "px 通过，接口状态 " + transcript.http.join(" → "));
      if (width === 360) {
        for (const turn of transcript.turns) {
          console.log("你　" + turn.text);
          console.log("模拟助手　" + [turn.message, ...turn.gaps, ...turn.actions].join(" "));
        }
      }
      await page.close();
    }
    console.log("两种宽度均通过，截图和转录已保存在 " + target);
  } finally {
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
