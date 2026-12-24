// Controlled synthetic document only. No cloud generation.
const assert=require('node:assert/strict')
const {chromium}=require('playwright')
const base=process.env.B14_STAGE?'http://127.0.0.1:18195':'http://127.0.0.1:18095'
async function main(){
 const browser=await chromium.launch({channel:'msedge'})
 try{
  const p=await browser.newPage({viewport:{width:1440,height:900}})
  const errors=[]
  p.on('pageerror',e=>errors.push(e.name))
  const l=s=>p.locator(s).first(),click=s=>l(s).click()
  const shot=async name=>{await p.waitForTimeout(350);await p.screenshot({path:'docs/demo/B14/'+name+'.png'})}
  await p.goto(base)
  await l('select[aria-label="知识范围"] option:nth-child(2)').waitFor({state:'attached'})
  await click('.nav button:has-text("知识库")')
  await click('article:has-text("1 张图片") .entry')
  await l('.part img').waitFor()
  assert.equal(await l('.ocr details').evaluate(d=>d.open),false)
  await click('.ocr summary')
  await l('.ocr .prose').waitFor()
  await click('[title="返回"]')
  await p.route('**/api/books/*',async route=>{
   const response=await route.fetch(),data=await response.json()
   data.title='星桥监测平台产品使用手册'
   data.edition='V3.0';data.available=[];data.limited=false;data.restricted=false
   const parts=[
    ['notice','内部资料 · 合成示例'],['cover','2026年3月'],
    ['meta','| 字段 | 内容 |\n| --- | --- |\n| 文档名称 | 星桥监测平台产品使用手册 |\n| 产品版本 | V3.0 |','文档发布说明'],
    ['meta','| 日期 | 版本 | 修订说明 |\n| --- | --- | --- |\n| 2026年3月 | V3.0 | 补充报表说明 |','修订记录'],
    ['heading','## 1. 平台概述'],['text','星桥监测平台用于集中查看站点运行情况。本文介绍如何查看实时数据、追踪历史变化和核对日报。'],
    ['heading','### 1.1 适用范围'],['text','本手册适用于负责监测、巡检与日常报表核对的同事。'],
    ['heading','### 1.2 功能一览'],['table','| 功能 | 使用场景 |\n| --- | --- |\n| 站点概览 | 查看当前状态 |\n| 历史趋势 | 对比不同时段的监测数据 |'],
    ['heading','## 2. 报表阅读'],['text','可按日期和区域查看日报。'],
    ['heading','### 2.1 日期范围'],['text','按自然日显示数据。'],
    ['heading','## 3. 常见问题'],['text','请先核对报表统计日期与当前筛选条件。']]
   data.segments=parts.map(([kind,md,label],i)=>({kind,md,label,position:i,end:i,level:md.match(/^#+/)?.[0].length||0}))
   await route.fulfill({json:data})
  })
  await click('article .entry');await l('.meta summary').waitFor()
  await shot('手册首页')
  await click('.meta summary')
  assert.equal(await p.locator('.meta table').first().isVisible(),true)
  await shot('文档属性')
  await l('.readerBar input').fill('统计日期');await l('.matched').waitFor()
  await p.setViewportSize({width:360,height:800})
  await l('.readerBar input').fill('')
  await p.locator('.paper').evaluate(el=>el.scrollTop=0)
  await shot('手机阅读')
  assert.equal(await p.evaluate(()=>document.body.scrollWidth-innerWidth),0)
  assert.deepEqual(errors,[])
  console.log('B1.4 browser checks OK')
 }finally{await browser.close()}
}
main().catch(e=>{console.error(e);process.exitCode=1})
