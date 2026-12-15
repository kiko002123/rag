// Local synthetic regression for the original details element.
const {chromium}=require('playwright');
(async()=>{
 const browser=await chromium.launch({channel:'msedge'});
 try {
 for (const width of [360,1280]){
 const p=await browser.newPage({viewport:{width,height:820}});
 await p.goto(process.argv[2]);
 for(const q of ['报表没数据了，怎么办？','报表有数据，数字对不上','海棠月报']){
 await p.fill('#question',q);await p.click('#send');
 await p.locator('.turn').last().locator('[data-status]').waitFor();
 }
 const d=p.locator('.related').last();await d.locator('summary').click();
 const cards=d.locator('.case');console.log(width,await cards.count(),await cards.first().innerText());
 await p.screenshot({path:'docs/demo/B/a-'+width+'.png',fullPage:true});
 await cards.first().getByText('查看出处').click();
 await p.locator('#source-content .source-text').waitFor();
 console.log('source text length', (await p.locator('#source-content .source-text').innerText()).length);
 }
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
