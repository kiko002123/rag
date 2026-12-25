<script setup lang="ts">
import {ref,computed,onMounted,onUnmounted} from 'vue'
import {ArrowLeft,UploadCloud,FolderOpen,RefreshCw,UserRound,SlidersHorizontal,FileClock,Inbox} from 'lucide-vue-next'
import {call} from './account'
const props=defineProps<{me:any,initial:string}>()
const emit=defineEmits(['close','privacy'])
const admin=props.me.role==='admin',editor=props.me.role!=='viewer'
const roles:any={admin:'管理员',editor:'编辑',viewer:'成员'}
const tabs=[...(editor?[['导入中心',UploadCloud],['复核收件箱',Inbox]]:[]),...(admin?[['成员管理',UserRound],['功能开关',SlidersHorizontal],['操作记录',FileClock]]:[]),['个人账号',UserRound]] as const
const labels:any={imports:'文档导入',batch:'多文件与文件夹导入',processing:'后台处理新任务',auto:'允许管理员按批次启用自动发布',embedding:'百炼向量化与语义检索',chat:'DeepSeek 在线问答',smart:'智能模式与通用回答',history:'保存并显示个人对话历史',download:'编辑和管理员下载合规原件',feedback:'回答反馈'}
const states:any={waiting:'待上传',uploading:'上传中',queued:'排队中',parsing:'解析与 OCR',indexing:'向量化',review:'待复核',published:'已发布',failed:'失败',duplicate:'已跳过',cancelled:'已取消',rejected:'已驳回',blocked:'已隔离'}
const reasons:any={changed:'在复核期间版本已变化，请重新确认',upload:'传输中断，请重选文件',parse:'格式或解析失败，请检查文件',index:'索引或存储失败，可重试',identical:'内容相同',release:'草稿或已归档',unsafe_or_empty:'正文不完整或无法安全解析，请核对原件',manual:'等待授权',unknown:'发布状态未知',replace:'同路径新版本',risk:'存在需复核的内容',paused:'相关功能已停用'}
const tab=ref(props.initial),items=ref<any[]>([]),users=ref<any[]>([]),audit=ref<any[]>([]),detail=ref<any>(),allowed=ref(false),flags=ref({...props.me.flags}),note=ref(''),busy=ref(false),invite=ref(''),role=ref('viewer'),old=ref(''),password=ref('')
const files=ref<{file:File,path:string}[]>([]),kind=ref('manual'),auto=ref(false),offset=ref(0),status=ref(''),batch=ref(''),progress=ref(''),drag=ref(false)
const filtered=computed(()=>items.value.filter(x=>tab.value==='复核收件箱'?x.state==='review':(!status.value||x.state===status.value)&&(!batch.value||x.batch===batch.value)))
let timer:any
async function run(fn:()=>Promise<void>){
 if(busy.value)return
 busy.value=true;note.value=''
 try{await fn()}catch(e:any){note.value=e.message}finally{busy.value=false}
}
async function refresh(){
 if(['导入中心','复核收件箱'].includes(tab.value))items.value=await call('jobs?offset='+offset.value+'&review='+(tab.value==='复核收件箱'))
 if(tab.value==='成员管理')users.value=await call('admin/users')
 if(tab.value==='操作记录')audit.value=await call('admin/audit')
}
onMounted(()=>{run(refresh);timer=setInterval(()=>{if(!busy.value&&['导入中心','复核收件箱'].includes(tab.value))refresh().catch(()=>note.value='任务刷新失败')},3500)})
onUnmounted(()=>clearInterval(timer))
const registration=computed({
 get:()=>!flags.value.registration?'closed':flags.value.invite_only?'invite':flags.value.approval?'review':'open',
 set:(v:string)=>Object.assign(flags.value,{registration:v!=='closed',invite_only:v==='invite',approval:v==='review'})
})
function open(name:string){if(busy.value)return;items.value=[];auto.value=false;tab.value=name;offset.value=0;batch.value='';status.value='';detail.value=null;invite.value='';run(refresh)}
function pick(file:File,path:string){
 auto.value=false
 if(!/\.(docx|md|txt|pdf)$/i.test(path)||!file.size||file.size>52428800||/(^|\/)(\.|~\$|(?:test|holdout|test-new|field-sample|eval)\/)/i.test(path)){note.value='已排除不支持、受限、为空或过大的文件，请核对列表';return}
 if(files.value.some(x=>x.path.toLowerCase()===path.toLowerCase())){note.value='同路径文件已忽略';return}
 if(files.value.length>=(props.me.flags.batch?100:1)||files.value.reduce((s,x)=>s+x.file.size,file.size)>524288000){note.value='已达到批次限制，其余已忽略';return}
 files.value.push({file,path})
}
function choose(e:Event){const el=e.target as HTMLInputElement;note.value='';for(const f of Array.from(el.files||[]))pick(f,f.webkitRelativePath||f.name);el.value=''}
async function walk(entry:any,prefix=''){
 if(entry.isFile){const file=await new Promise<File>((ok,no)=>entry.file(ok,no));pick(file,prefix+file.name);return}
 const dir=entry.createReader()
 for(;;){const list=await new Promise<any[]>((ok,no)=>dir.readEntries(ok,no));if(!list.length)return
 for(const child of list)await walk(child,prefix+entry.name+'/')}
}
function drop(e:DragEvent){
 drag.value=false
 if(!e.dataTransfer||busy.value)return
 const entries=[...e.dataTransfer.items].map(x=>x.webkitGetAsEntry?.()).filter(Boolean)
 if(entries.length)run(async()=>{for(const entry of entries)await walk(entry)})
 else for(const f of e.dataTransfer.files)pick(f,f.name)
}
function upload(){
 run(async()=>{
 const queue=files.value.slice();items.value=[]
 const b=await call('batches',{kind:kind.value,auto:auto.value,files:queue.map(x=>({path:x.path,size:x.file.size}))})
 offset.value=0;batch.value=b.batch;status.value='';auto.value=false
 let failed=0
 for(const [i,item] of queue.entries()){
 progress.value='上传 '+(i+1)+' / '+queue.length
 try{await call('uploads/'+b.ids[i],item.file)}catch{failed++}
 }
 files.value=[];progress.value='';note.value=failed?failed+' 份传输中断，可在下方重新选择':'上传完成，后台将继续处理'
 await refresh()
 })
}
function action(j:any,a:string){run(async()=>{
 await call('jobs/'+j.id+'/'+a,a==='approve'?{authorized:allowed.value,digest:detail.value.digest}:{})
 detail.value=null;allowed.value=false;await refresh()
})}
function show(j:any){run(async()=>{allowed.value=false;detail.value={...j,...await call('jobs/'+j.id)}})}
function retryUpload(j:any,e:Event){const el=e.target as HTMLInputElement;const f=el.files?.[0];el.value=''
 if(f)run(async()=>{if(f.name!==j.path.split('/').pop()||f.size!==j.size)throw Error('请选择同名同大小文件');await call('uploads/'+j.id,f);await refresh()})}
function retryFailed(){run(async()=>{
 const jobs=filtered.value.filter(j=>j.state==='failed')
 let n=0
 for(const j of jobs){try{await call('jobs/'+j.id+'/retry',{});n++}catch{}}
 note.value='已重新排队 '+n+' / '+jobs.length+' 份';await refresh()
})}
function report(){const a=document.createElement('a');a.download='导入报告.json';a.href=URL.createObjectURL(new Blob([JSON.stringify(filtered.value.map(({id,batch,state,reason,stats,attempts})=>({id,batch,state,reason,stats,attempts})),null,2)]));a.click();URL.revokeObjectURL(a.href)}
function getInvite(){run(async()=>{invite.value=(await call('admin/invite',{role:role.value})).token})}
function update(u:any){run(async()=>{await call('admin/users/'+u.id,{role:u.role,enabled:u.enabled});await refresh();note.value='已生效，该成员需要重新登录'})}
function eventName(value:string){
 const [name,key,v]=value.split(':')
 if(name==='flag')return (labels[key]||key)+' · '+(v==='True'?'开启':'关闭')
 if(name==='user')return roles[key]+' · '+(v==='True'?'启用':'停用')
 if(name==='password')return '修改密码'
 return ({pending:'注册待审核',operator_batch:'批量接入',authorized_import:'文档入库',invite:'生成邀请',login:'登录',logout:'退出',register:'注册',approve:'批准发布',reject:'驳回',cancel:'取消',retry:'重试',batch:'创建批次',published:'发布完成'} as any)[value]||value
}
function apply(){run(async()=>{const r=await call('admin/flags',{flags:flags.value,rev:props.me.rev});props.me.rev=r.rev;Object.assign(props.me.flags,flags.value);auto.value=false;note.value='已保存。下一次请求或领取任务时生效'})}
function leave(){history.replaceState(null,'','/');location.reload()}
function logout(){run(async()=>{await call('auth/logout',{});leave()})}
function change(){run(async()=>{await call('auth/password',{old:old.value,password:password.value});leave()})}
</script>
<template>
<div class="desk">
<div class="bar"><button :disabled="busy" @click="emit('close')"><ArrowLeft/>返回工作空间</button><span>{{me.name}} · {{roles[me.role]}}</span></div>
<div class="layout">
<nav><button v-for="[name,icon] in tabs" :class="{chosen:tab===name}" @click="open(String(name))"><component :is="icon"/>{{name}}</button></nav>
<div class="body">
<div class="line"><h1>{{tab}}</h1><button v-if="tab!=='个人账号'" @click="run(refresh)"><RefreshCw/>刷新</button></div>
<p v-if="editor&&!me.flags.processing">后台处理已暂停，已提交的文件将保留在队列中。</p>
<p v-if="note" role="status">{{note}}</p>
<template v-if="tab==='导入中心'||tab==='复核收件箱'">
<template v-if="tab==='导入中心'">
<div class="card" v-if="me.flags.imports">
<div class="drop" :class="{over:drag}" @dragover.prevent="drag=true" @dragleave="drag=false" @drop.prevent="drop">
<UploadCloud/><b>拖入文档{{me.flags.batch?'或文件夹':''}}</b>
<p>DOCX、PDF、Markdown、TXT · 单份 50 MiB{{me.flags.batch?' · 每批 100 份 / 500 MiB':''}}</p>
<div class="line"><label class="primary">选择文件<input hidden type="file" accept=".docx,.pdf,.txt,.md" :multiple="me.flags.batch" :disabled="busy" @change="choose"></label>
<label v-if="me.flags.batch" class="btn"><FolderOpen/>选择文件夹<input type="file" hidden webkitdirectory multiple :disabled="busy" @change="choose"></label></div>
</div>
<div v-if="files.length" class="pending"><div class="line" v-for="(f,i) in files"><span>{{f.path}}</span><button :disabled="busy" @click="files.splice(i,1)">移除</button></div></div>
<div class="line"><select v-model="kind"><option value="manual">手册</option><option value="case">运维案例</option><option value="faq">常见问题</option><option value="sop">操作规程</option><option value="other">其他</option></select>
<button class="primary" :disabled="!files.length||busy" @click="upload">{{progress||'开始导入 · '+files.length}}</button></div>
<p>请确认有权上传资料，发布后合规内容可供成员阅读，并可能发送至百炼和 DeepSeek，请勿上传密码、密钥或未获授权的信息。</p>
<label v-if="admin&&me.flags.auto&&me.flags.chat&&me.flags.embedding"><input type="checkbox" v-model="auto"> 本批已获准使用百炼和 DeepSeek，允许自动发布已标明发布且检查通过的文档</label>
</div>
<p v-else>管理员已暂停接收新文件。</p>
</template>
<p v-else>逐份核对文件版本和可用正文。被隔离的块不参与问答。{{admin?'':'请联系管理员完成复核。'}}</p>
<div class="line"><b>任务 · {{filtered.length}}</b>
<select v-if="tab==='导入中心'" v-model="status"><option value="">全部状态</option><option v-for="(v,k) in states" :value="k">{{v}}</option></select>
<button v-if="batch" @click="batch=''">查看全部批次</button><button v-if="filtered.some(j=>j.state==='failed')" @click="retryFailed">重试本页失败项</button><button @click="report">导出当前页摘要</button></div>
<div class="card">
<p v-if="!filtered.length">本页暂无符合条件的任务</p>
<div class="job" v-for="j in filtered" :key="j.id">
<div class="line"><b>{{j.path}}</b><span :class="j.state">{{states[j.state]}}</span></div>
<p>{{new Date(j.created).toLocaleString()}} · {{Math.ceil(j.size/1024)}} KiB · 处理 {{j.attempts}} 次 {{reasons[j.reason]||''}}</p>
<div class="line"><button :disabled="busy" @click="show(j)">{{j.state==='review'?'查看复核':'查看详情'}}</button>
<button v-if="tab==='导入中心'" @click="batch=j.batch">同批次</button>
<label class="btn" v-if="j.mine&&j.state==='waiting'">重新上传<input type="file" hidden @change="retryUpload(j,$event)"></label>
<button v-if="j.state==='failed'" @click="action(j,'retry')">重试</button>
<button v-if="['waiting','queued','failed','review'].includes(j.state)" @click="action(j,'cancel')">取消</button></div>
</div></div>
<div class="line"><button :disabled="!offset" @click="offset-=100;run(refresh)">上一页</button>第 {{offset/100+1}} 页<button :disabled="items.length<100" @click="offset+=100;run(refresh)">下一页</button></div>
<div class="overlay" v-if="detail" @click.self="detail=null"><div class="reviewCard">
<div class="line"><h2>{{detail.path}}</h2><button @click="detail=null">关闭</button></div>
<p>{{states[detail.state]}} · {{reasons[detail.reason]||'处理详情'}} · {{({manual:'手册',case:'案例',sop:'操作规程',faq:'常见问题',other:'其他'} as any)[detail.kind]}}</p>
<p>可入库 {{detail.stats.chunks||0}} 块 · 图片 {{detail.stats.images||0}} 张 · 隔离 {{detail.stats.isolated||0}} 块</p>
<p v-for="(v,k) in detail.stats.ocr">OCR · {{k}} {{v}}</p>
<p v-for="v in detail.versions">版本 {{v.version}} · {{v.status==='active'?'当前生效':'历史版本'}} · {{new Date(v.created_at).toLocaleString()}}</p>
<p v-if="detail.stats.release==='draft'">原件标记为草稿，请上传已发布的版本。</p><p>文件摘要 {{detail.digest}}</p><p v-if="detail.stats.previous">将替换 V{{detail.stats.previous}}，旧版在发布成功前仍然生效。</p>
<div class="excerpt" v-if="detail.preview">{{detail.preview}}</div>
<template v-if="admin&&detail.state==='review'">
<p>上方为可用片段预览，最多 4000 字符。请核实完整文件，发布后所有成员可阅读，编辑可查看受限操作原文。</p>
<label><input type="checkbox" v-model="allowed"> 已核实此版本可发布，授权合规内容用于百炼向量化和 DeepSeek 问答</label>
<div class="line"><button @click="action(detail,'reject')">驳回</button><button class="primary" :disabled="!allowed||busy||!me.flags.embedding||!me.flags.chat" @click="action(detail,'approve')">确认发布</button></div>
</template>
<p v-if="note">{{note}}</p>
</div></div>
</template>
<template v-if="tab==='成员管理'">
<div class="card"><div class="line"><select v-model="role"><option value="viewer">成员 · 阅读与问答</option><option value="editor">编辑 · 原文与导入</option></select><button class="primary" :disabled="!me.flags.registration" @click="getInvite">生成邀请码</button></div>
<p>一次有效，24 小时后失效。仅通过可信渠道交给受邀人。</p>
<input v-if="invite" readonly :value="invite" @click="($event.target as HTMLInputElement).select()"></div>
<div class="card"><div class="job" v-for="u in users"><div class="line"><b>{{u.name}}</b>
<template v-if="u.id!==me.id"><select v-model="u.role"><option v-for="(v,k) in roles" :value="k">{{v}}</option></select><label><input type="checkbox" v-model="u.enabled"> 启用</label><button @click="update(u)">保存</button></template><span v-else>当前管理员</span></div></div></div>
</template>
<template v-if="tab==='功能开关'">
<p>关闭后台处理只暂停领取新任务。关闭历史会隐藏已有对话，保留收藏。安全校验始终开启。</p>
<div class="card"><label class="line">注册方式<select v-model="registration"><option value="open">自主注册</option><option value="review">审核注册</option><option value="invite">邀请注册</option><option value="closed">关闭注册</option></select></label>
<p>自主注册后即可阅读全部已发布的成员资料。审核注册需在成员管理中启用账号。</p>
<label class="job line" v-for="(name,k) in labels">{{name}}<input type="checkbox" role="switch" v-model="flags[k]"></label></div>
<button class="primary" @click="apply">保存开关</button>
</template>
<div class="card" v-if="tab==='操作记录'"><div class="job" v-for="r in audit"><b>{{r.name||'系统'}} · {{eventName(r.action)}}</b><p>{{new Date(r.created).toLocaleString()}} {{r.target}}</p></div></div>
<template v-if="tab==='个人账号'">
<div class="card"><div class="line"><b>{{me.name}} · {{roles[me.role]}}</b><button @click="logout">退出登录</button></div></div>
<div class="card"><h2>隐私与历史</h2><p>个人收藏按账号保存。{{me.flags.history?'已开启对话历史':'对话不会保存'}}。问答使用百炼和 DeepSeek。</p><button @click="emit('privacy')">管理个人记录</button></div>
<form class="card" @submit.prevent="change"><h2>修改密码</h2><input type="password" v-model="old" autocomplete="current-password" placeholder="当前密码" required><input type="password" v-model="password" minlength="12" maxlength="128" autocomplete="new-password" placeholder="新密码，至少 12 个字符" required><button class="primary">保存并重新登录</button></form>
</template>
</div></div></div>
</template>
<style scoped>
.desk{position:fixed;inset:0;z-index:90;overflow:auto;background:#f6f8fc;overflow-wrap:anywhere}
.bar,.line,.btn,.primary{display:flex;align-items:center;gap:10px;flex-wrap:wrap;justify-content:space-between}
.bar{background:white;border-bottom:1px solid var(--line);padding:12px 4%}
.layout{max-width:1100px;margin:32px auto;display:grid;grid-template-columns:190px minmax(0,1fr);gap:30px;padding:0 16px}
nav button{width:100%;margin-bottom:5px;padding:12px;white-space:nowrap}
.chosen,[role=status]{background:#e6eeff;color:#2454c7;padding:12px;border-radius:10px}
.card,.reviewCard{background:white;border:1px solid var(--line);border-radius:16px;padding:20px;margin:15px 0;box-shadow:0 3px 10px #17376703}
h1{font-size:24px;font-weight:650}h2{font-size:17px;font-weight:bold}
.drop{padding:28px 12px;border:1px dashed #a7bad8;border-radius:13px;background:#f8faff;display:grid;justify-items:center;text-align:center;margin-bottom:16px;gap:7px}
.drop>svg{height:32px;width:32px;color:var(--blue)}.over{background:#eaf0ff}
p{color:#687993;line-height:1.7;margin:9px 0}
.btn,.primary,select,input:not([type=checkbox]):not([type=file]){border:1px solid #d6dfef;border-radius:9px;padding:8px 14px;cursor:pointer}
.primary{background:#305dd4;color:white;border-color:transparent;justify-content:center}
button:disabled{opacity:.48;cursor:default}
.job{padding:13px 0;border-bottom:1px solid var(--line)}.job:last-child{border:0}
.job .line:last-child{justify-content:flex-start}.job button{color:#315ed4;padding:4px 7px}
.job span{background:#f2f5f9;border-radius:8px;padding:4px 9px;font-size:13px}
.job .published{color:#157451;background:#e6f7f1}.job .review{color:#875514;background:#fff5df}.job .failed,.job .blocked{color:#ac372b;background:#fff0ed}
.reviewCard{width:min(660px,95vw);max-height:90dvh;overflow:auto}
.excerpt,.pending{max-height:230px;overflow:auto;padding:12px;white-space:pre-wrap;background:#f4f7fb;margin:12px 0}
input:not([type=checkbox]):not([type=file]){display:block;width:100%;margin:14px 0;cursor:text}
input[type=checkbox]{accent-color:var(--blue);width:17px;height:17px;vertical-align:middle}
input[role=switch]{appearance:none;background:#c1cad9;border-radius:20px;width:38px;height:22px;padding:3px;cursor:pointer}
input[role=switch]:after{content:'';display:block;width:16px;height:16px;border-radius:50%;background:white}
input[role=switch]:checked{background:#315dd4}input[role=switch]:checked:after{margin-left:16px}
@media(max-width:740px){.layout{display:block;margin:10px auto}nav{display:flex;overflow:auto;margin-bottom:18px}.card{padding:14px}.bar{font-size:13px}}
</style>
