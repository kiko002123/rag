const {chromium} = require("playwright");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const base = process.argv.includes("--aiops") ? "http://127.0.0.1:18092" : "http://127.0.0.1:18091";
const dir = process.argv.includes("--aiops") ? "docs/demo/B11-Qwen37" : "docs/demo/B11";
fs.mkdirSync(dir, {recursive:true});
(async () => {
  const browser = await chromium.launch({channel:"msedge"});
  try {
    for (const width of [360,1280]) {
      const p = await browser.newPage({bypassCSP:true,viewport:{width,height:850}});
      await p.goto(base);
      assert.match(await p.locator(".generation-mode").innerText(), /合成库/);
      const turn = async q => {
        const wait = p.waitForResponse(r=>r.url() === base+"/dialogue/ask", {timeout:60000});
        await p.fill("#question",q);
        await p.click("#send");
        const res = await wait;
        assert.equal(res.status(),200);
        const result=await res.json();
        await p.locator(".turn").last().locator("[data-status]").waitFor();
        console.log(width,result.status,result.options,result.checks.map(x=>x.action));
        return result;
      };
      const snap = async label => {
        assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        await p.screenshot({path:dir+"/"+width+"-"+label+".png",fullPage:true});
      };
      const first=await turn("报表没数据了，怎么办？");
      await snap("clarify");
      assert(first.options.length>=2);
      const next=p.waitForRequest(r=>r.url().endsWith("/dialogue/ask"));
      await turn("第二种");
      assert.equal((await next).postDataJSON().question,first.options[1]);
      await p.click("#reset");
      await turn("报表没数据了，怎么办？");
      await turn("星桥日报整张空白");
      const fixed=await turn("说错了，只有西区少了几条记录");
      assert(fixed.checks.some(x=>x.action.includes("西区")));
      await p.locator(".turn").last().locator("li button").first().click();
      await p.locator("#source-content .source-text").waitFor();
      assert.match(await p.locator("#source-content").innerText(),/西区/);
      await snap("source");
      await p.keyboard.press("Escape");
      const continued=await turn("已经核对了区域筛选范围，正常，下一步呢？");
      assert(!continued.checks.some(x=>x.action.includes("区域筛选")));
      await snap("continue");
      await p.addScriptTag({path:require.resolve("axe-core")});
      console.log("axe",await p.evaluate(async()=> (await axe.run()).violations.filter(x=>["critical","serious"].includes(x.impact)).map(x=>x.id)));
      await p.route("**/dialogue/ask",async r=>{await new Promise(resolve=>setTimeout(resolve,900));await r.abort().catch(()=>{});});
      await p.fill("#question","停止保留草稿");
      await p.click("#send");
      await p.click("#stop");
      assert.equal(await p.inputValue("#question"),"停止保留草稿");
      await p.close();
    }
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
