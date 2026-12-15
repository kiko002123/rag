'use strict';
// Offline UX fixture only. Never used to answer production requests.
const $=s=>document.querySelector(s);
const paths={
 layers:'M2 8l10-5 10 5-10 5z M2 12l10 5 10-5M2 16l10 5 10-5',
 plus:'M5 12h14M12 5v14',close:'M6 6l12 12M6 18L18 6',up:'M12 20V4m-7 7 7-7 7 7',
 book:'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
 panel:'M3 4h18v16H3zM9 4v16',down:'M6 9l6 6 6-6',search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0M15 15l6 6',
 arrow:'M6 18 18 6M7 6h11v11',stop:'M6 6h12v12H6z',
 file:'M5 2h9l5 5v15H5zM14 2v6h5M9 12h6M9 16h5',
 compare:'M3 6h18M3 18h18M8 3v6M16 15v6M3 12h18',
 grid:'M3 4h18v16H3zM3 9h18M9 9v11M9 14h12',
 chart:'M4 3v17h17M9 15v-4m5 4V5m5 10V8',
 copy:'M8 8h12v13H8zM16 5V3H4v13h1',
 chat:'M4 4h16v13H9l-5 4z',like:'M3 10h4v10H3zM7 10l5-8q3 0 2 6h6q2 0 1 4l-2 8H7',
 flag:'M5 22V3q4-2 8 0t7 0v11q-4 2-7 0t-8 0'
};
function icon(name){
 const el=document.createElementNS('http://www.w3.org/2000/svg','svg');
 for(const [key,v] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':1.75,'stroke-linejoin':'round','stroke-linecap':'round','aria-hidden':true}))el.setAttribute(key,v);
 const path=document.createElementNS(el.namespaceURI,'path');path.setAttribute('d',paths[name]);el.append(path);return el;
}
document.querySelectorAll('[data-icon]').forEach(b=>b.prepend(icon(b.dataset.icon)));
function el(tag,text='',cls=''){const e=document.createElement(tag);e.className=cls;e.textContent=text;return e}
function button(text,fn,symbol,cls=''){
 const b=el('button',text,cls);b.type='button';b.onclick=fn;if(symbol)b.prepend(icon(symbol));return b
}
const ask=$('#ask'),thread=$('#thread'),reader=$('#reader'),dialog=$('dialog');
let current,mode='',pending,toast;
const sessions=[],names=[...new Set(library.map(c=>c.name))],kinds=[...new Set(library.map(c=>c.kind))];
const step=c=>c.blocks.at(-1).text.split('\n').at(-1);
const byId=id=>library.find(c=>c.id===id);
function notify(t){clearTimeout(toast);$('#toast').textContent=t;toast=setTimeout(()=>$('#toast').textContent='',2100)}
function menu(open){
 const wasOpen=!$('#shade').hidden;
 document.body.classList.toggle('menu',open);$('#shade').hidden=!open;$('main').inert=open;
 if(open)$('#hide').focus();else if(wasOpen)$('#toggle').focus()
}
$('#toggle').onclick=()=>matchMedia('(max-width:800px)').matches?menu(true):document.body.classList.toggle('fold');
$('#hide').onclick=$('#shade').onclick=()=>menu(false);
onkeydown=e=>{if(e.key==='Escape'&&!$('#shade').hidden)menu(false)};
matchMedia('(max-width:800px)').onchange=()=>menu(false);
function panel(title){
 menu(false);$('#heading').textContent=title;reader.replaceChildren();
 if(!dialog.open)dialog.showModal();dialog.scrollTop=0;$('#close').focus()
}
$('#close').onclick=()=>dialog.close();
dialog.onclick=e=>{if(e.clientX<dialog.getBoundingClientRect().left)dialog.close()};
function source(c){
 panel('案例原文');
 reader.append(el('small',c.id+'  /  合成 Word  /  '+c.file),el('h3',c.title));
 for(const block of c.blocks){
  const range=block.start===block.end?block.start:block.start+'–'+block.end;
  reader.append(el('h4',block.heading+'  ·  正文块 '+range));
  const p=el('p');
  if(block===c.blocks.at(-1))p.append(block.text.slice(0,-step(c).length),el('mark',step(c)));
  else p.textContent=block.text;
  reader.append(p);
 }
 reader.append(el('p','以上为本篇案例的完整排障正文。黄色部分是处理步骤。','tip'),
 button('按这个案例继续',()=>{dialog.close();send('选择'+c.name+'，'+c.kind)},'chat','solid'),
 button('浏览全部案例',()=>catalog(),'book'));
}
function catalog(focus){
 panel(focus?'相关案例':'案例库');
 const list=focus?[focus,...library.filter(c=>c!==focus&&(c.kind===focus.kind||c.name===focus.name))]:library;
 reader.append(el('p',list.length+' 篇合成案例 · 选择文章查看完整正文','tip'));
 for(const c of list){
  const b=button('',()=>source(c),null,'item');
  b.append(el('small',focus?(c===focus?'本轮引用':c.kind===focus.kind?'现象相同 · 报表不同':'同一报表 · 现象不同'):c.id),
   el('strong',c.title),el('span',c.blocks[0].text),el('span',step(c)));
  reader.append(b)
 }
}
$('#catalog').onclick=$('#scope').onclick=()=>catalog();
$('#settings').onclick=()=>{
 panel('演练设置');reader.append(el('p','本页仅用 6 篇合成报表案例模拟对话。不会调用云模型或保存到服务器。下一条消息可演练以下状态。'));
 for(const name of ['正常响应','慢响应','请求失败','模拟离线'])reader.append(button(name,()=>{mode=name;dialog.close();notify('下一条消息 · '+name)},null,'item'));
 reader.append(button('查看 A 版对照截图',()=>window.open('../../docs/demo/B/a-'+(innerWidth<800?360:1280)+'.png','_blank','noopener'),'panel','solid'));
};
function session(){return {name:'',kind:'',draft:'',title:'新建对话',turns:[],given:new Set(),checked:new Set()}}
function historyList(){
 const h=$('#history');h.replaceChildren();
 for(const s of sessions.filter(s=>s.title.includes($('.search input').value.trim()))){
  const b=button('',()=>select(s),'chat',s===current?'on':'');b.append(el('span',s.title));h.append(b)
 }
 if(!h.children.length)h.append(el('small',sessions.length?'没有匹配的对话':'暂无对话'));
}
$('.search input').oninput=historyList;
function select(s){
 if(pending)cancel();
 if(current)current.draft=ask.value;
 current=s;menu(false);ask.value=s.draft;$('#title').textContent=s.title;
 ask.style.height='';thread.replaceChildren(...s.turns);$('.search input').value='';historyList();refresh();thread.scrollTop=thread.scrollHeight
}
$('#new').onclick=$('#mobileNew').onclick=()=>{select(session());ask.focus()};
function refresh(){
 $('#space').classList.toggle('active',!!thread.childElementCount);
 $('#send').hidden=!!pending;$('#stop').hidden=!pending;ask.readOnly=!!pending;
 $('#send').disabled=!ask.value.trim();$('#hint').textContent=pending?'可随时停止':'Enter 发送';
}
ask.oninput=()=>{refresh();ask.style.height='';if(ask.value)ask.style.height=Math.min(130,ask.scrollHeight)+'px'};
ask.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){e.preventDefault();$('#form').requestSubmit()}};
$('#form').onsubmit=e=>{e.preventDefault();send(ask.value)};
function reply(){
 const r=el('div','','reply'),logo=el('span','','bot'),content=el('div','','content');
 logo.append(icon('layers'));r.append(logo,content);thread.append(r);return content
}
function choices(box,opts){
 const group=el('div','','options');
 for(const [label,value] of opts)group.append(button(label,()=>{if(typeof value==='function')value();else send(value||label)}));
 box.append(group)
}
async function copy(text,b){
 try{await navigator.clipboard.writeText(text);notify('已复制到剪贴板')}
 catch{const t=el('textarea');t.setAttribute('aria-label','复制内容');t.value=text;b.after(t);t.select();notify('请手动复制已选中的文字')}
}
function tools(box,text,c){
 const row=el('div','','actions');
 if(c)row.append(button('相关案例',()=>catalog(c),'book'));
 row.append(button('复制',e=>copy(text,e.currentTarget),'copy'));
 for(const [label,ico] of [['有用','like'],['不适用','flag']]){
  const b=button(label,()=>{for(const item of row.querySelectorAll('[aria-pressed]')){item.setAttribute('aria-pressed',item===b);item.classList.toggle('picked',item===b)}notify('反馈已在本页标记')},ico);
  b.setAttribute('aria-pressed','false');row.append(b)
 }
 box.append(row)
}
function handoff(box,s,q,reason){
 const checked=s.checked.has(s.last)?'已核对 '+step(byId(s.last)):'尚未确认';
 const text=['现场描述：'+q,'报表：'+(s.name||'待确认'),'现象：'+(s.kind||'待确认'),'已做核对：'+checked,
 '待补充：统计期间、差异明细与对应处理记录','建议对接：原系统有权限的运维人员'].join('\n');
 box.append(el('p',reason),el('blockquote',text),button('复制交接信息',e=>copy(text,e.currentTarget),'copy','solid'))
}
function answer(box,q,s){
 const say=t=>box.append(el('p',t));
 if(/改库|改数据库|修改数据库|改表|删库|重启|删数据|执行.*sql|改.*状态/i.test(q))
  return handoff(box,s,q,'这项操作需要有权限的人员在原系统办理。我可以帮你整理交接信息。');
 if(/写诗|写.*诗|天气|旅游|讲笑话|股票|菜谱/.test(q)){
  say('这里仅支持报表排障。你可以说出报表名称和异常表现，或先看看有哪些案例。');
  return choices(box,[['浏览案例',()=>catalog()]])
 }
 if(/装订|归档方式|纸质|其他报表|打印|工资|发票/.test(q)||
   (/[\u4e00-\u9fa5]{2,}(日报|月报|年报)/.test(q)&&!names.some(n=>q.includes(n))&&!/报表/.test(q)))
  return handoff(box,s,q,'这六篇报表案例没有覆盖这个问题。请补充对应的操作规范，或把问题交给业务负责人。');
 const positive=q.split(/不是|并非/).map((part,i)=>i?part.replace(/^[^，,。]*?(?:而是|，|,|。|$)/,''):part).join(' ');
 const name=names.find(n=>positive.includes(n));
 let kind=/对不上|差额|不符|数值|不一致|差异|数字不对/.test(positive)?kinds[2]:
  /部分|少了|缺了|几条|漏了|西区|北区/.test(positive)?kinds[1]:
  /空表|空白|全空|都没有|全部|一条都/.test(positive)?kinds[0]:'';
 if(!name&&!kind&&!/报表|没数据|月报|日报|常见|核对|查过|查了|正常|下一步|继续|确认|然后|还有|看过|没有问题|不对/.test(q))
  return handoff(box,s,q,'这句话还无法对应到演练案例。可以补充报表名称和异常表现，或交给运维同事确认。');
 if(name && s.name && name!==s.name && !kind)s.kind='';
 if(name)s.name=name;if(kind)s.kind=kind;
 if(/不是|并非/.test(q)&&!kind)s.kind='';
 if(/^(?:按|选)/.test(q)&&name&&kind)s.given.delete(library.find(c=>c.name===name&&c.kind===kind).id);
 const other=()=>{ask.value='其他报表：';ask.focus();ask.oninput()};
 if(q.includes('最常见')){
  say('目前没有故障频次统计，先按「整张空白」演练。如果不符，可以直接改口。');s.kind=kinds[0]
 }
 if(!s.kind){
  say('你看到的是哪种情况？');
  return choices(box,[['整张报表空白'],['部分数据缺失'],['有数据但数字对不上'],['先按最常见情况给我']])
 }
 if(!s.name){
  say('具体是哪张报表？也可以直接输入其他报表名。');
  return choices(box,[...names.map(n=>[n]),['其他报表',other]])
 }
 const c=library.find(c=>c.name===s.name&&c.kind===s.kind);
 if((s.kind===kinds[1])&&((q.includes('西区')&&c.name===names[1])||(q.includes('北区')&&c.name===names[0])))
  return handoff(box,s,q,'案例中的区域和你说的不一致，现有步骤不能直接套用。请提供对应区域的取数规则。');
 if(/已.*核对|查过|看过|查了|已.*检查|正常|没有问题/.test(q)&&!/(未|没|还没)(核对|查|检查|看)/.test(q))s.checked.add(c.id);
 s.last=c.id;
 if(s.checked.has(c.id))return handoff(box,s,q,'这一步已经核对过了。案例没有记载后续处理办法，建议把核对结果和差异明细一起交给原系统运维人员。');
 if(s.given.has(c.id)){
  say('上一步核对的结果怎么样？');
  return choices(box,[['已核对，结果正常'],['发现差异',()=>{ask.value='已核对，发现差异：';ask.oninput();ask.focus()}],['查看原文',()=>source(c)]])
 }
 s.given.add(c.id);
 const condition=c.blocks[0].text.split('，')[1].replace(/。$/,'');
 const intro='如果'+c.name+(/^(合计|总额)/.test(condition)?'的':'里')+condition+'，先核对这一项。';
 say(intro);const action=el('p');action.append(el('strong',step(c)));box.append(action);
 box.append(button(c.title+' · 处理步骤',()=>source(c),'file','ref'));
 say('核对后把结果告诉我，我们再看下一步。');
 tools(box,intro+'\n'+step(c)+'\n出处：'+c.title+' · 处理步骤',c)
}
function cancel(){
 if(!pending)return;clearTimeout(pending.timer);pending.node.remove();pending.box.parentNode.remove();
 ask.value=pending.q;pending=null;ask.oninput();ask.focus()
}
$('#stop').onclick=cancel;
function send(value,instant=false){
 const q=value.trim();if(!q||pending)return;
 thread.querySelectorAll('.failed').forEach(b=>b.parentNode.remove());
 const node=el('div',q,'user');thread.append(node);
 const box=reply();box.textContent='正在查找本地演练案例…';
 const state=mode;mode='';ask.value='';ask.style.height='';
 function finish(){
  pending=null;box.replaceChildren();
  if(state==='请求失败'||state==='模拟离线'){
   node.remove();ask.value=q;box.classList.add('failed');box.append(el('p',state+' · 演练未完成，已保留输入。'),button('重试',()=>{box.parentNode.remove();send(ask.value)},null,'solid'));
  }else{
   for(const b of thread.querySelectorAll('.options button'))b.disabled=true;
   answer(box,q,current);
   if(!current.turns.length){current.title=q.slice(0,25);$('#title').textContent=current.title;sessions.unshift(current);historyList()}
   current.turns.push(node,box.parentNode)
  }
  refresh();thread.scrollTop=thread.scrollHeight
 }
 pending={q,node,box};refresh();thread.scrollTop=thread.scrollHeight;
 if(instant)finish();else pending.timer=setTimeout(finish,state==='慢响应'?7000:150)
}
const demos=[
 ['grid','报表没有数据','从异常表现开始排查','报表没数据了，怎么办？'],
 ['compare','月报数字对不上','核对月报与台账的差异','海棠月报数字对不上'],
 ['chart','日报缺少部分记录','检查区域筛选范围','星桥日报只有西区少了几条记录']
];
for(const [name,title,sub,q] of demos){
 const tile=el('span','','tile');tile.append(icon(name));const b=button('',()=>send(q));
 b.append(tile,title,el('small',sub),icon('arrow'));$('#questions').append(b)
}
for(const [label,questions] of [['海棠月报差异',['报表没数据了，怎么办？','报表有数据，数字对不上','海棠月报']],['星桥日报改口',['星桥日报，昨天，整张空白','说错了，星桥日报不是整张空白，只有西区少了几条记录。']]]){
 $('#samples').append(button(label,()=>{select(session());for(const q of questions)send(q,true)},'chat'))
}
select(session());
