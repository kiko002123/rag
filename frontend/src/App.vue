<script setup lang="ts">
import {ref,computed,watch,nextTick,onMounted} from 'vue'
import {defineStore} from 'pinia'
import {useRouter,useRoute} from 'vue-router'
import {Layers,PanelLeft,SquarePen,BookOpen,Star,Settings2,Search,ArrowUp,Square,ChevronRight,ArrowLeft,X,Expand,Copy,RotateCcw,ThumbsUp,ThumbsDown,FileText,Download,Trash2,Pencil,List,MessageSquare,Image,Check,Bookmark,AlertCircle,Compass,Braces,BookMarked,ArrowUpRight} from 'lucide-vue-next'
import Console from './Console.vue'
import {call} from './account'
import {UploadCloud,UserRound} from 'lucide-vue-next'
const props=defineProps<{me:any}>()
const panel=ref('')
let rev=0,writes=Promise.resolve()
async function closePanel(){
 panel.value=''
 Object.assign(lib,await api('books'))
 if(!props.me.flags.smart)mode.value='strict'
 if(!props.me.flags.history){sessions.value=[];start()}
}
import Md from './Md.vue'
const router=useRouter(),route=useRoute()
const useLibrary=defineStore("library",{state:()=>({books:[] as any[],demo:false})})
const lib=useLibrary(),current=ref<any>(null),book=ref<any>(null),focus=ref<any>(null),zoom=ref(''),toc=ref(false)
const sessions=ref<any[]>([]),favorites=ref<string[]>([]),q=ref(''),term=ref(''),filter=ref(''),system=ref(''),semantic=ref<string[]|null>(null)
const mode=ref(props.me.flags.smart?'smart':'strict'),stage=ref('正在准备回答'),preview=ref<any[]>([])
const labels:Record<string,string>={kb:'内部知识库',read:'文档解读',extract:'原文摘录',general:'通用知识 · 未引用内部资料',blocked:'隐私保护'}
function answerText(a:any){return [a.message,...(a.points||[]).map((p:any)=>p.text),...a.checks.map((x:any)=>x.action),...a.missing_information].filter(Boolean).join('\n')}
const seconds=ref(0),failed=ref<any>(null)
const busy=ref(false),note=ref(''),modal=ref(''),draft=ref(''),searching=ref(false),narrow=ref(innerWidth<800),side=ref(!narrow.value),tab=ref('chat'),scope=ref(''),box=ref(),log=ref(),reader=ref(),loaded=ref(false)
const drafts=new Map<string,string>()
const prefix=()=>props.me.id+':'
const title=(id:string)=>lib.books.find(x=>x.id==id)?.title||'全部知识'
const full=computed(()=>tab.value==='read')
const matches=ref<string[]>([])
let searchId=0
watch(term,(value,_,cancel)=>{
 const n=++searchId
 matches.value=[];semantic.value=null;searching.value=false
 if(!value.trim())return
 const id=setTimeout(async()=>{
  try{const ids=await api('keyword',{question:value.trim()});if(n===searchId)matches.value=ids}
  catch{if(n===searchId)toast('正文搜索暂不可用')}
 },220)
 cancel(()=>clearTimeout(id))
})
const filtered=computed(()=>lib.books.filter(x=>(tab.value!='star'||favorites.value.includes(x.id))&&(!filter.value||x.format==filter.value)&&(!system.value||x.system==system.value)&&(semantic.value?semantic.value.includes(x.id):(!term.value||matches.value.includes(x.id)||[x.excerpt,x.title,x.system].join(' ').toLowerCase().includes(term.value.toLowerCase())))).sort((a,b)=>semantic.value?semantic.value.indexOf(a.id)-semantic.value.indexOf(b.id):0))
let timer:any, controller:AbortController|undefined,seq=0
function toast(s:string){note.value=s;clearTimeout(timer);timer=setTimeout(()=>note.value='',3500)}
async function api(path:string,body?:any,signal?:AbortSignal){
 const r=await fetch('/api/'+path,body?{method:'POST',headers:{'X-Workspace-User':props.me.id,'Content-Type':'application/json',Accept:path==='ask'?'text/event-stream':'application/json'},body:JSON.stringify(body),signal}:{signal,headers:{'X-Workspace-User':props.me.id}})
 if(r.status===401)location.reload()
 if(r.status===403)throw Error('功能已停用或权限已变更，请刷新页面。')
 if(r.headers.get('content-type')?.includes('text/event-stream')&&r.body){
  const stream=r.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer=''
  while(true){
   const {done,value}=await stream.read()
   if(done)throw Error('连接中断，请重试。')
   buffer+=value
   const frames=buffer.split('\n\n');buffer=frames.pop()||''
   for(const frame of frames){
    if(!frame.startsWith('data: '))continue
    const event=JSON.parse(frame.slice(6))
    if(event.answer)return event.answer
    if(event.error){const e:any=new Error(event.error===404?'文档已更新或下架，请重新选择。':'暂时无法生成可验证的回答。');e.refs=event.refs;throw e}
    stage.value=event.stage
    if(event.refs?.length)preview.value=event.refs
    bottom()
   }
  }
 }
 if(r.status===502&&path==='ask'){
  const err:any=new Error('暂时无法生成可验证的回答。')
  err.refs=(await r.json()).detail?.candidates||[]
  throw err
 }
 if(!r.ok)throw Error(r.status===502?'模型暂未返回可验证的回答，请重试。':'请求未完成，请检查连接或文档版本。')
 return r.status===204?null:r.json()
}
function save(){
 if(!loaded.value)return
 const data=JSON.parse(JSON.stringify([props.me.flags.history?sessions.value:[],favorites.value]))
 writes=writes.then(async()=>{rev=(await call('state',{data,rev,id:props.me.id})).rev}).catch(()=>toast('未保存，可能有其他页面修改了记录，请刷新后重试'))
}
function go(path:string){if(narrow.value)side.value=false;router.push('/'+path)}
function favorite(id:string){favorites.value=favorites.value.includes(id)?favorites.value.filter(x=>x!==id):[id,...favorites.value];save()}
function start(id=''){failed.value=null;if(busy.value)stop();if(current.value)drafts.set(current.value.id,q.value);current.value=null;scope.value=id;q.value='';book.value=null;tab.value='chat';go('');nextTick(()=>box.value?.focus())}
function close(){seq++;if(full.value)go(focus.value&&current.value?'chat/'+current.value.id:'books');book.value=null;focus.value=null;toc.value=false}
async function read(id:string,c:any=null){
 let n=++seq;if(book.value?.document_id!==id)book.value=null
 try{let b=await api('books/'+id);if(n!==seq)return
 if(c?.version&&Number(c.version)!==b.version)return toast('引用版本已经变更，请重新提问')
 inDoc.value='';fold.value.clear();percent.value=0;active.value=-1;book.value=b;focus.value=c;toc.value=false;if(narrow.value)side.value=false
 await nextTick();reader.value?.scrollTo(0,0)
 const hit=reader.value?.querySelector('.hit');if(hit){const d=hit.querySelector('details');if(d)d.open=true;hit.scrollIntoView({block:'center'})}
 else if(full.value&&!c){const saved=Number(sessionStorage.getItem(prefix()+id+b.version)??-1);if(saved>=0)jump(saved)}
 }catch(e:any){toast(e.message)}
}
const inDoc=ref(''),index=ref(0),active=ref(-1),percent=ref(0),fold=ref(new Set<number>()),zoomScale=ref(false)
const sectionsList=computed(()=> (book.value?.segments||[]).map((p:any,i:number)=>({...p,i})).filter((p:any)=>p.level))
const tree=computed(()=>{
 const all=sectionsList.value,shown=[]
 let hide=100
 for(let j=0;j<all.length;j++){
  const p=all[j];if(p.level>hide)continue
  shown.push({...p,branch:all[j+1]?.level>p.level})
  hide=fold.value.has(p.i)?p.level:100
 }
 return shown
})
const found=computed(()=>!book.value||!inDoc.value.trim()?[]:book.value.segments.flatMap((p:any,i:number)=>p.kind!=='image'&&p.md.toLowerCase().includes(inDoc.value.trim().toLowerCase())?[i]:[]))
function findStep(n:number){if(found.value.length){index.value=(index.value+n+found.value.length)%found.value.length;jump(found.value[index.value])}}
watch(inDoc,()=>{index.value=0;if(inDoc.value)findStep(0)})
function step(n:number){
 const list=sectionsList.value
 const j=list.findIndex((p:any)=>p.i===active.value)
 const target=list[j+n];if(target)jump(target.i)
}
function progress(){
 const r=reader.value;if(!r||!book.value)return
 percent.value=Math.min(100,Math.round(100*r.scrollTop/Math.max(1,r.scrollHeight-r.clientHeight)))
 const top=r.getBoundingClientRect().top
 const list=sectionsList.value
 let lo=0,hi=list.length
 while(lo<hi){
  const mid=(lo+hi)>>1
  if((document.getElementById('part'+list[mid].i)?.getBoundingClientRect().top??Infinity)<=top+85)lo=mid+1
  else hi=mid
 }
 const selected=lo?list[lo-1].i:-1
 if(active.value!==selected){active.value=selected;nextTick(()=>document.querySelector('.toc .current')?.scrollIntoView({block:'nearest'}))}
 if(full.value&&!focus.value&&selected>=0)sessionStorage.setItem(prefix()+book.value.document_id+book.value.version,String(selected))
}
function position(p:any){return focus.value&&p.position<=focus.value.block_end&&p.end>=focus.value.block_start}
function file(k:string){return '/api/files/'+book.value.document_id+'/'+book.value.version+'/'+k}
function imageKey(p:any){return p.md.split('asset:')[1]?.split(')')[0]}
async function copy(t:string){await navigator.clipboard.writeText(t);toast('已复制')}
function bottom(){nextTick(()=>log.value?.scrollTo(0,log.value.scrollHeight))}
function resume(){if(!loaded.value)return
 let [,page,id]=route.path.split('/')
 if(page==='read'){tab.value='read';read(id,focus.value?.doc==id?focus.value:null);return}
 if(busy.value)stop()
 failed.value=null
 book.value=null;focus.value=null;toc.value=false;seq++
 tab.value=page==='books'||page==='star'?page:'chat'
 if(page==='chat'&&current.value?.id!==id){if(current.value)drafts.set(current.value.id,q.value);current.value=sessions.value.find(x=>x.id===id);mode.value=props.me.flags.smart?(current.value?.mode||'smart'):'strict';scope.value=current.value?.scope||'';q.value=drafts.get(id)||''}
 if(page==='chat')bottom()
 if(!page)current.value=null
 if(tab.value!=='chat'){term.value='';filter.value='';system.value='';semantic.value=null}
}
watch(()=>route.path,resume)
onMounted(async()=>{
 try{Object.assign(lib,await api('books'));const stored=await call('state');rev=stored.rev;[sessions.value,favorites.value]=stored.data;loaded.value=true;resume()}catch{toast('未能加载知识库，请刷新')}
 window.addEventListener('resize',()=>{const small=innerWidth<800;if(narrow.value!==small){side.value=!small;narrow.value=small;toc.value=false}})
 window.addEventListener('keydown',e=>{if(e.key==='Escape'){if(zoom.value)zoom.value='';else if(modal.value)modal.value='';else if(book.value)close();else if(narrow.value)side.value=false}
 if((e.ctrlKey||e.metaKey)&&e.key==='k'){e.preventDefault();go('books')}})
})
function stop(){if(!q.value)q.value=draft.value;controller?.abort();controller=undefined;busy.value=false}
async function send(text=q.value,redo=false){
 if(!props.me.flags.chat||!props.me.flags.embedding)return toast('在线问答已停用，仍可浏览知识库')
 const input=text.trim();if(!input||busy.value||!loaded.value)return
 if(!current.value||current.value.scope!==scope.value||current.value.mode!==mode.value){
 const session={id:crypto.randomUUID(),title:input.slice(0,26),scope:scope.value,mode:mode.value,turns:[]}
 sessions.value.unshift(session);current.value=sessions.value[0];await router.replace('/chat/'+session.id);await nextTick()}
 if(!current.value.turns.length)current.value.scope=scope.value
 const s=current.value,history=redo?s.turns.slice(0,-1):s.turns,prev=history.at(-1)?.answer
 failed.value=null;seconds.value=0;stage.value='正在准备回答';preview.value=[]
 const clock=setInterval(()=>seconds.value++,1000)
 const ctrl=new AbortController();controller=ctrl;busy.value=true;draft.value=input;q.value='';bottom()
 try{
 const answer=await api('ask',{question:input,document:s.scope||null,mode:mode.value,refresh:redo,context:history.slice(-5).map((t:any)=>t.input),
 previous:prev?{answer_id:prev.answer_id,questions:prev.missing_information.slice(0,2),given:prev.checks.slice(0,6).map((x:any)=>x.action),options:prev.options||[]}:null},ctrl.signal)
 if(ctrl.signal.aborted)return
 if(redo)s.turns.pop();s.turns.push({input,answer});save()
 }catch(e:any){if(controller===ctrl&&!redo&&!q.value)q.value=input;if(controller===ctrl&&e.name!=='AbortError'){failed.value={input,redo,refs:e.refs||[],message:e.message};bottom()}}
 finally{clearInterval(clock);if(controller===ctrl){busy.value=false;controller=undefined;bottom()}}
}
async function rate(t:any,r:string){try{await api('feedback/'+t.answer.answer_id,{rating:r});t.rating=r;save();toast('已记录反馈')}catch(e:any){toast(e.message)}}
async function related(){if(!props.me.flags.embedding)return;if(!term.value.trim())return;const n=++searchId;searching.value=true;try{const ids=await api('search',{question:term.value});if(n===searchId)semantic.value=ids}catch(e:any){toast(e.message)}finally{if(n===searchId)searching.value=false}}
function manage(s:any,del=false){if(del){if(confirm('删除这段个人对话？')){sessions.value=sessions.value.filter(x=>x.id!==s.id);if(current.value===s)start()}}else{const t=prompt('重命名',s.title);if(t?.trim())s.title=t.trim()}save()}
function clearLocal(){if(confirm('清除当前知识库在此账号保存的可见对话和收藏？')){current.value=null;drafts.clear();sessions.value=[];favorites.value=[];save();modal.value='';start()}}
function cite(a:any,key:string){return a.candidates.find((x:any)=>x.chunk_id===key)}
function jump(i:number){toc.value=false;nextTick(()=>{const el=reader.value?.querySelector('#part'+i);const d=el?.querySelector('details');if(d)d.open=true;el?.scrollIntoView()})}
function askBook(action=''){const id=book.value.document_id;start(id);q.value=action;nextTick(()=>box.value?.focus())}
function downloadMd(){
 const a=document.createElement('a')
 a.href=URL.createObjectURL(new Blob([book.value.markdown],{type:'text/markdown;charset=utf-8'}))
 a.download=book.value.title+'.md';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000)
}
function fill(text:string){q.value=text;box.value?.focus()}
</script>
<template>
<Console v-if="panel" :me="me" :initial="panel" @close="closePanel" @privacy="panel='';modal='settings'"/>
<div class="shell" v-show="!panel">
<div class="veil" v-if="side&&narrow" @click="side=false"></div>
<aside v-if="side" class="nav">
 <div class="brand"><span class="logo"><Layers/></span>知序 <small>智能运维</small><button @click="side=false" title="折叠导航"><PanelLeft/></button></div>
 <button class="new" @click="start()"><SquarePen/>新建对话<span>＋</span></button>
 <button :class="{active:tab==='books'||full}" @click="go('books')"><BookOpen/>知识库<small>Ctrl K</small></button>
 <button :class="{active:tab==='star'}" @click="go('star')"><Star/>我的收藏<small>{{favorites.length}}</small></button>
 <label>{{me.flags.history?'历史对话':'临时对话 · 不保存'}}</label>
 <div class="history"><p v-if="!sessions.length">{{me.flags.history?'对话仅在你的账号下显示':'退出页面后不再保留'}}</p>
 <div class="recent" v-for="s in sessions" :class="{active:s.id===current?.id&&tab==='chat'}"><button @click="go('chat/'+s.id)">{{s.title}}</button><button title="重命名" @click="manage(s)"><Pencil/></button><button title="删除" @click="manage(s,true)"><Trash2/></button></div></div>
 <button class="settings" @click="panel='个人账号'"><Settings2/>设置与管理</button>
 <button @click="panel='个人账号'"><UserRound/>{{me.name}}<small>{{me.role==='admin'?'管理员':me.role==='editor'?'编辑':'成员'}}</small></button>

</aside>
<main v-if="!full" :class="{covered:book&&narrow}">
<header><button v-if="!side" @click="side=true" title="导航"><PanelLeft/></button><strong>{{tab==='chat'?'运维助手':tab==='star'?'我的收藏':'知识库'}}</strong><span class="pill"><i></i>{{lib.demo?'内部知识库':'合成演练'}}</span><button title="新对话" @click="start()"><SquarePen/></button></header>
<template v-if="tab==='chat'">
<div class="thread" ref="log" :class="{empty:!current?.turns.length&&!busy&&!failed}">
<div class="wrap">
<div v-if="!current?.turns.length&&!busy&&!failed" class="welcome">
 <div class="mark"><Layers/></div><h1>今天想排查什么问题？</h1><p>{{scope?'围绕《'+title(scope)+'》提问':mode==='strict'?'只依据已发布的内部文档回答。':'问技术原理、描述故障，或选一篇文档让我总结。'}}</p>
</div>
<div v-for="(t,n) in current?.turns" class="turn">
 <div class="question">{{t.input}}</div>
 <div class="reply"><div class="author"><Layers/>知序</div>
 <div class="kind" v-if="labels[t.answer.route]">{{labels[t.answer.route]}}<span v-if="t.answer.cached"> · 已复用核验结果</span></div>
 <Md v-if="t.answer.message" :text="t.answer.message"/>
 <div v-for="(point,j) in t.answer.points" class="insight">
 <span v-if="t.answer.points.length>1">{{Number(j)+1}}</span><div><Md :text="point.text"/>
 <div class="links"><button v-for="key in point.ids" class="source" @click="read(cite(t.answer,key).doc,cite(t.answer,key))"><FileText/>{{cite(t.answer,key)?.section}}<ChevronRight/></button></div></div></div>
 <ol><li v-for="step in t.answer.checks"><Md :text="step.action"/>
 <button class="source" v-for="key in step.source_ids" @click="read(cite(t.answer,key)?.doc,cite(t.answer,key))"><FileText/>{{cite(t.answer,key)?.title?.replace(/［待复核］$/,'')}} · {{cite(t.answer,key)?.section.split(' / ').at(-1)}}<ChevronRight/></button></li></ol>
 <p v-for="x in t.answer.missing_information">{{x}}</p>
 <div class="options"><button v-for="x in t.answer.options" @click="send(x)">{{x}}</button><button v-if="t.answer.status==='clarify'" @click="send('先按最常见情况给我有依据的核对建议')">先按最常见情况给我</button></div>
 <details v-if="t.answer.candidates.length"><summary>相关出处 · {{t.answer.candidates.length}}</summary><button v-for="x in t.answer.candidates" class="ref" @click="read(x.doc,x)"><b>{{x.title.replace(/［待复核］$/,'')}} · {{x.section.split(' / ').at(-1)}}</b><span>{{x.text.slice(0,120)}}</span></button></details>
 <div class="actions"><button title="复制" @click="copy(answerText(t.answer))"><Copy/></button><button title="重新生成" v-if="n===current.turns.length-1" @click="send(t.input,true)"><RotateCcw/></button><template v-if="me.flags.feedback"><button title="有用" :class="{active:t.rating==='helpful'}" @click="rate(t,'helpful')"><ThumbsUp/></button><button title="不适用" :class="{active:t.rating==='not_applicable'}" @click="rate(t,'not_applicable')"><ThumbsDown/></button><button title="步骤不完整" :class="{active:t.rating==='incomplete'}" @click="rate(t,'incomplete')"><AlertCircle/></button></template></div>
 </div></div>
 <template v-if="busy"><div class="question">{{draft}}</div><div class="author waiting"><Layers/>{{stage}} · {{seconds}} 秒</div>
 <div class="preview" v-if="preview.length"><small>原文预览 · 尚未生成回答</small>
 <button v-for="x in preview" class="ref" @click="read(x.doc,x)"><b>{{x.section}}</b><span>{{x.text.slice(0,110)}}</span></button></div></template>
 <div class="failure" role="alert" v-if="failed">
 <strong>{{failed.message}}</strong>
 <p v-if="failed.refs.length">可以先查阅相关原文，以下内容未经模型判断。</p>
 <button class="ref" v-for="x in failed.refs" @click="read(x.doc,x)">{{x.title}} · {{x.section.split(' / ').at(-1)}}</button>
 <div class="options"><button @click="send(failed.input,failed.redo)">重试原问题</button><button @click="failed=null">关闭</button></div>
 </div>
</div></div>
<div class="composer wrap">
 <div class="box"><textarea v-model="q" ref="box" rows="2" maxlength="1000" placeholder="描述遇到的问题，或继续追问…" @keydown.enter.exact="!$event.isComposing&&($event.preventDefault(),send())"></textarea>
 <div class="row"><select v-if="!scope" aria-label="回答模式" v-model="mode" :disabled="busy"><option v-if="me.flags.smart" value="smart">智能模式</option><option value="strict">严格知识库</option></select><BookOpen/><select v-model="scope" :disabled="busy" aria-label="知识范围"><option value="">全部知识</option><option v-for="b in lib.books" :value="b.id">{{b.title}}</option></select>
 <button class="send" :disabled="!busy&&!q.trim()" @click="busy?stop():send()" :title="busy?'停止生成':'发送'"><Square v-if="busy"/><ArrowUp v-else/></button></div></div>
 <div class="prompts" v-if="!current?.turns.length&&!busy&&!failed">
 <button @click="fill('我遇到的故障现象是：')"><Compass/>故障排查</button><button @click="fill('请根据操作手册帮我核对：')"><Braces/>操作指导</button><button @click="go('books')"><Search/>查找知识</button><button @click="go('star')"><Bookmark/>查看收藏</button></div>
 <small class="foot" v-if="current?.turns.length&&(scope!==current.scope||mode!==current.mode)">已切换范围，发送后开启新对话。</small><small class="foot">回答依据可点击查看，请核对关键操作。</small>
</div></template>
<section class="library" v-else>
<div class="heading"><h1>{{tab==='star'?'收藏的文档':'知识文档'}}</h1><button v-if="me.role!=='viewer'&&tab==='books'" @click="panel='导入中心'"><UploadCloud/>导入文档</button><span>{{filtered.length}} 篇</span></div>
<div class="search"><Search/><input v-model="term" @input="semantic=null" @keydown.enter="related" placeholder="搜索标题或正文，回车执行语义检索"><button @click="related" :disabled="searching||!me.flags.embedding">{{searching?'检索中':'语义检索'}}</button></div>
<small class="muted">输入关键词在库内查找。语义检索将搜索词发送至百炼。</small><div class="filters"><select v-model="filter"><option value="">全部格式</option><option v-for="f in new Set(lib.books.map(b=>b.format))" :value="f">{{f.toUpperCase()}}</option></select><select v-model="system"><option value="">全部系统</option><option v-for="f in new Set(lib.books.map(b=>b.system).filter(Boolean))">{{f}}</option></select><button v-if="term||filter||system" @click="term=filter=system='';semantic=null">重置</button></div>
<p v-if="!filtered.length" class="muted">还没有匹配的文档</p>
<article v-for="b in filtered"><div class="file"><FileText/></div><button class="entry" @click="go('read/'+b.id)"><strong>{{b.title}}</strong><span>{{b.excerpt}}</span><small>{{b.format.toUpperCase()}}　·　{{b.system||'知识文档'}}　·　{{b.images}} 张图片　·　V{{b.version}}</small></button><button title="收藏" @click="favorite(b.id)"><Star :class="{gold:favorites.includes(b.id)}"/></button></article>
</section>
</main>
<section v-if="book" class="book" :class="{full}">
<header><button @click="close" title="返回"><ArrowLeft v-if="full"/><X v-else/></button><strong>{{full?'文档阅读':'引用原文'}}</strong><button v-if="!full||narrow" title="目录" @click="toc=!toc"><List/></button><button title="收藏" @click="favorite(book.document_id)"><Star :class="{gold:favorites.includes(book.document_id)}"/></button><button v-if="!full" @click="go('read/'+book.document_id)" title="打开完整文档"><Expand/></button><button @click="askBook()" class="primary"><MessageSquare/>问本文</button></header>
<div class="reading">
<nav v-show="toc||(full&&!narrow)" class="toc"><b>文档目录</b>
<div v-for="p in tree" :key="p.i" :style="{paddingLeft:Math.max(0,p.level-2)*10+'px'}" :class="['branch',{current:p.i===active}]">
<button v-if="p.branch" @click="fold.has(p.i)?fold.delete(p.i):fold.add(p.i)" title="展开或折叠">{{fold.has(p.i)?'＋':'−'}}</button>
<button @click="jump(p.i)">{{p.md.replace(/^#+ /,'')}}</button></div>
<p v-if="!tree.length">文档没有标题</p></nav>
<div class="pageColumn"><div class="readerBar"><Search/><input v-model="inDoc" placeholder="查找本文" aria-label="查找本文" @keydown.enter="findStep(1)">
<template v-if="inDoc"><small>{{found.length?index+1:0}}/{{found.length}}</small><button @click="findStep(-1)">上处</button><button @click="findStep(1)">下处</button><button @click="inDoc=''"><X/></button></template>
<template v-else><button @click="step(-1)" :disabled="active<=sectionsList[0]?.i">上一章</button><button @click="step(1)" :disabled="!tree.length||active===sectionsList.at(-1)?.i">下一章</button><small>{{percent}}%</small></template>
<i :style="{width:percent+'%'}"></i></div>
<div class="paper" ref="reader" @scroll.passive="progress"><div class="sheet"><small>知识库　/　{{book.format.toUpperCase()}}　/　归档版本 {{book.version}}</small><h1>{{book.title}}</h1>
<div class="facts" v-if="book.edition||book.segments.some((p:any)=>p.kind==='notice'||p.kind==='cover')">
<span v-if="book.edition">{{book.edition}}</span><template v-for="p in book.segments"><span v-if="p.kind==='notice'||(p.kind==='cover'&&!p.md.includes(book.edition||'∞'))">{{p.md}}</span></template>
</div>
<p class="limitNote" v-if="book.limited">部分段落已按阅读权限省略，以 … 标识。</p>
<p class="warning" v-if="book.restricted">本文含受限操作记录，仅供授权阅读。请按所在单位的操作流程办理。</p>
<div class="options"><a v-if="book.available.includes('source')" :href="file('source')"><Download/>原件</a><small v-else title="原件未获下载授权或仍在复核">阅读版</small><button @click="copy(book.markdown)">复制 Markdown</button><button @click="downloadMd">下载 .md</button><button @click="askBook('总结一下本文')">全文总结</button><button @click="askBook('请根据本文分析原因')">原因分析</button><button @click="askBook('本文有哪些可执行的只读核对步骤？')">提取步骤</button><button @click="askBook('本文有哪些需要注意的风险？')">查看风险</button></div>
<div v-for="(p,i) in book.segments" :id="'part'+i" :key="book.document_id+i" :class="['part',p.kind,{hit:position(p),matched:found[index]===Number(i),controlled:p.protected}]">
<span v-if="p.kind==='hidden'" title="此段不在当前阅读权限内" aria-label="受限段落">•••</span>
<details v-else-if="p.kind==='meta'||p.kind==='ocr'"><summary>{{p.label||'图片识别文字'}}<small>展开查看</small></summary><Md :text="p.md"/></details>
<template v-else-if="p.kind==='image'"><img @error="($event.target as HTMLImageElement).alt='图片加载失败，请稍后重试'" v-if="book.available.includes(imageKey(p))" :src="file(imageKey(p))" loading="lazy" @click="zoomScale=false;zoom=file(imageKey(p))" alt="原文插图，点击放大"></template><template v-else><strong v-if="p.label">{{p.label}}</strong><Md :text="p.md"/></template>
</div></div></div></div></div></section>
<button v-if="full&&!book" @click="go('books')">返回知识库</button>
<div v-if="zoom" class="overlay" @click="zoom=''"><img :src="zoom" :class="{enlarged:zoomScale}" @click.stop="zoomScale=!zoomScale"><button>关闭 ×</button></div>
<div v-if="modal" class="overlay" @click.self="modal=''"><div class="dialog"><button class="float-right" @click="modal=''"><X/></button><h2>设置与隐私</h2><p>当前资料 · {{lib.demo?'内部知识库':'合成演练'}}，共 {{lib.books.length}} 篇文档。</p><p>百炼 Qwen3.7 用于检索，DeepSeek 负责生成。仅输入已获准的脱敏信息。收藏按账号保存。{{me.flags.history?"对话历史已开启。":"对话历史已关闭。"}}</p><button class="danger" @click="clearLocal">清除可见对话与收藏</button></div></div>
<div v-if="note" class="toast">{{note}}</div>
</div></template>
