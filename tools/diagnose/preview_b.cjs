// Standalone synthetic prototype. Exercise on disk so no app or cloud service is needed.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const {pathToFileURL}=require('node:url');
const fs=require('node:fs');
const root='docs/demo/B';
fs.mkdirSync(root,{recursive:true});
(async()=>{
 const browser=await chromium.launch({channel:'msedge'});
 const report=[];
 try{
 for(const width of [360,1280]){
 const page=await browser.newPage({viewport:{width,height:width===360?800:900}});
 page.setDefaultTimeout(3500);
 const errors=[];
 page.on('pageerror', e=>errors.push(e.message));
 page.on('request',r=>{if(/^https?:/.test(r.url()))errors.push('network')});
 await page.goto(pathToFileURL(path.resolve('prototype/b/index.html')).href);
 await page.addScriptTag({path:require.resolve('axe-core/axe.min.js')});
 const snap=async name=>{
  await page.waitForTimeout(120);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
  await page.screenshot({path:root+'/'+name+'-'+width+'.png'});
  const bad=await page.evaluate(async()=> (await axe.run(document)).violations
    .filter(v=>['critical','serious'].includes(v.impact)).map(v=>[v.id,v.nodes[0].target]));
  report.push({width,name,bad});
  if(bad.length)console.log(name,bad);
 };
 const btn=name=>page.getByRole('button',{name,exact:true}).last().click();
 const send=async q=>{await page.fill('textarea',q);await page.press('textarea','Enter')};
 const wait=()=>page.locator('#stop').waitFor({state:'hidden'});
 await snap('home');
 await send('报表没数据了，怎么办？');await wait();await snap('clarify');
 await btn('有数据但数字对不上');await wait();await snap('choose');
 await btn('海棠月报');await wait();await snap('answer');
 await btn('海棠月报数字对不上 · 处理步骤');
 assert.match(await page.locator('mark').innerText(),/历史结转列/);
 await snap('source');await page.keyboard.press('Escape');
 await btn('相关案例');await snap('related');await page.keyboard.press('Escape');
 await btn('有用');
 await send('说错了，是星桥日报，只有西区少了几条记录。');await wait();
 assert.match(await page.locator('.reply').last().innerText(),/区域筛选范围/);await snap('correct');
 await send('查过了，结果正常');await wait();await snap('continue');
 await send('请直接修改数据库状态。');await wait();await snap('privileged');
 await send('纸质归档怎么装订？');await wait();await snap('missing');
 await send('帮我写一首春天的诗');await wait();await snap('outside');
 for(const mode of ['慢响应','请求失败','模拟离线']){
  await btn('演练设置');await btn(mode);await send('海棠月报整张空白');
  if(mode==='慢响应'){await snap('waiting');await btn('停止生成')}
  else{await wait();await snap(mode==='请求失败'?'error':'offline')}
  assert.equal(await page.inputValue('textarea'),'海棠月报整张空白');
 }
 await btn('重试');await wait();assert.match(await page.locator('.reply').last().innerText(),/月结/);
 await btn('报表案例库');await snap('library');await page.keyboard.press('Escape');
 await page.keyboard.press('Escape');
 if(width===360)await btn('切换导航');
 await page.locator('#catalog').click();await page.keyboard.press('Escape');
 if(width===360)await btn('切换导航');
 await btn('海棠月报差异');await snap('sample');
 await page.locator('textarea').fill("保留草稿");
 if(width===360)await btn('切换导航');
 await btn('新建对话');await btn('演练设置');await snap('settings');await page.keyboard.press('Escape');
 await send('报表没数据');await wait();await btn('先按最常见情况给我');await wait();
 await btn('其他报表');assert.equal(await page.inputValue('textarea'),'其他报表：');
 await btn('报表案例库');
 for(let i=0;i<6;i++){
  await page.locator('#reader .item').nth(i).click();
  const match=await page.evaluate(i=>document.querySelector('mark').textContent===library[i].blocks.at(-1).text.split('\n').at(-1),i);
  assert(match);await btn('浏览全部案例')
 }
 await page.keyboard.press('Escape');
 await page.locator('body').evaluate(b=>b.style.fontSize='200%');
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
 assert.deepEqual(errors,[]);await page.close();
 }
 }finally{fs.writeFileSync(root+'/axe.json',JSON.stringify(report,null,2)+'\n');await browser.close()}
 assert(!report.some(r=>r.bad.length));console.log(report.length,'states checked');
})().catch(e=>{console.error(e);process.exitCode=1});
