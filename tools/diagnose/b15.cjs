// Playwright against the synthetic instance only.
const assert=require('node:assert/strict')
const fs=require('node:fs')
const {chromium}=require('playwright')
async function main(){
 const b=await chromium.launch({channel:'msedge'})
 try{
 const p=await b.newPage({viewport:{width:1280,height:820}})
 p.setDefaultTimeout(10000)
 const root=process.env.LOCALAPPDATA+'/Aiops/b15/'
 const click=name=>p.getByRole('button',{name,exact:true}).first().click()
 const shot=async name=>{await p.waitForTimeout(400);await p.screenshot({path:root+name+'.png'})}
 const errors=[]
 p.on('pageerror',e=>errors.push(e.name))
 await p.goto('http://127.0.0.1:'+(process.env.B15_LIVE?'18095':'18195'))
 await p.locator('[autocomplete=username]').fill('演练管理')
 await p.locator('[autocomplete=current-password]').fill(fs.readFileSync(root+'trial.key','utf8'))
 await click('登录')
 await click('设置与管理')
 await click('导入中心')
 await p.locator('input[accept]').setInputFiles(['晨光','星光'].map(name=>({name:name+'.txt',mimeType:'text/plain',buffer:Buffer.from(name+'表示模拟观测模式。')})))
 await shot('导入')
 await click('开始导入 · 2')
 await p.getByText('查看全部批次',{exact:true}).waitFor()
 await p.locator('.job .review').first().waitFor({timeout:18000})
 await click('查看复核')
 await p.locator('.reviewCard').waitFor()
 await shot('复核')
 await click('关闭')
 await click('功能开关')
 assert(await p.locator('[role=switch]').count()===10)
 await shot('开关')
 await p.setViewportSize({width:360,height:780})
 await click('导入中心')
 await shot('手机')
 assert(await p.locator('.desk').evaluate(e=>e.scrollWidth<=e.clientWidth))
 await click('个人账号')
 await click('退出登录')
 await p.locator('[autocomplete=username]').waitFor()
 assert.equal(errors.length,0)
 console.log('UI OK: login, multiple upload, review, flags, 360px, logout')
 } finally {await b.close()}
}
main().catch(e=>{console.error(e.message.slice(0,280));process.exitCode=1})
