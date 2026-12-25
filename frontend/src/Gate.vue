<script setup lang="ts">
import {ref,onMounted} from 'vue'
import {Layers} from 'lucide-vue-next'
import {call,identify} from './account'
import App from './App.vue'
const me=ref<any>(),status=ref<any>(),name=ref(''),password=ref(''),error=ref(''),busy=ref(false)
const gate=defineProps<{bootstrap:RegExpMatchArray|null}>()
const match=gate.bootstrap
const useInvite=ref(false)
const token=ref(match?.[2]||''),signup=ref(!!match)
onMounted(async()=>{
 try{
  status.value=await call('auth/status')
  if(!match){
   me.value=await call('auth/me')
   identify(me.value.id)
   const verify=()=>call('auth/me').then(a=>{if(a.role!==me.value.role)location.reload()}).catch(()=>location.reload())
   window.addEventListener('focus',verify)
   setInterval(verify,60000)
  }
 }catch(e:any){if(!status.value)error.value='服务未连接，请刷新重试'}
})
async function submit(){
 busy.value=true;error.value=''
 try{
  const result=await call(signup.value?'auth/register':'auth/login',{name:name.value,password:password.value,token:token.value.trim()})
  if(result.pending){signup.value=false;password.value='';error.value='注册已提交，管理员启用账号后即可登录';return}
  password.value='';token.value='';history.replaceState(null,'','/');location.reload()
 }catch(e:any){error.value=e.message}finally{busy.value=false}
}
</script>
<template>
<App v-if="me" :me="me"/>
<div v-else class="auth">
<form @submit.prevent="submit">
<div class="brand"><span class="logo"><Layers/></span>知序 <small>智能运维知识库</small></div>
<template v-if="status">
<h1>{{signup?(status.setup?'设置首位管理员':'注册账号'):'登录工作空间'}}</h1>
<p>{{status.demo?'内部知识库':'合成演练'}} · {{status.setup?'仅可使用本机初始化凭据':signup?(status.mode==='review'?'注册后等待管理员启用':'新账号默认为普通成员'):'使用你的个人账号继续'}}</p>
<label>账号<input required v-model="name" autocomplete="username" minlength="2" maxlength="40" placeholder="2–40 位中文、字母、数字或 . _ -"></label>
<label>密码<input required v-model="password" type="password" :autocomplete="signup?'new-password':'current-password'" minlength="12" maxlength="128" placeholder="至少 12 个字符"></label>
<label v-if="signup&&!match&&!status.setup&&status.mode!=='invite'"><input type="checkbox" style="display:inline;width:auto" v-model="useInvite" @change="token=''"> 我有邀请码</label>
<label v-if="signup&&!match&&(useInvite||status.setup||status.mode==='invite')">{{status.setup?'初始化凭据':'邀请码'}}<input required v-model="token" type="password" autocomplete="off"></label>
<button class="enter" :disabled="busy">{{busy?'正在验证…':signup?(status.mode==='review'&&!token?'提交注册申请':'创建账号并登录'):'登录'}}</button>
<button v-if="!match&&(status.registration||status.setup)" type="button" @click="signup=!signup;error=''">{{signup?'已有账号，返回登录':status.setup?'初始化管理员':'注册账号'}}</button>
</template>
<p role="alert">{{error}}</p>
</form></div>
</template>
<style scoped>
.auth{display:grid;place-items:center;min-height:100dvh;background:linear-gradient(145deg,#f0f5ff,#f9fafc 60%,#edf4f3);padding:16px}
form{width:min(100%,400px);padding:34px;background:white;border:1px solid #e3e8f2;border-radius:24px;box-shadow:0 18px 65px #1c3d7410}
h1{font-weight:650;font-size:23px;margin-top:28px}p{color:#718097;margin:6px 0 28px}
label,input{display:block;width:100%}input{border:1px solid #d6ddea;padding:12px;border-radius:10px;margin:7px 0 19px}
button{justify-content:center;width:100%;margin-top:12px}.enter{padding:12px;background:#315dd4;color:white}
[role=alert]{color:#a94028;margin:10px 0 0}
</style>
