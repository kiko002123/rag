<script setup lang="ts">
import MarkdownIt from 'markdown-it'
import clean from 'dompurify'
import {ref,computed,onMounted} from 'vue'
const props=defineProps<{text:string}>()
const loaded=ref(false),copied=ref(false)
const md=new MarkdownIt({html:false,breaks:true,linkify:false})
md.disable(['image','link','autolink'])
let high:any
onMounted(async()=>{
 if(!/(~~~|```)/.test(props.text))return
 const {createHighlighterCore}=await import('shiki/core')
 const {createJavaScriptRegexEngine}=await import('shiki/engine/javascript')
 const target=window as any
 high=await (target.syntax??=createHighlighterCore({engine:createJavaScriptRegexEngine(),
  themes:[import('shiki/themes/github-light.mjs')],langs:[import('shiki/langs/bash.mjs'),import('shiki/langs/sql.mjs'),import('shiki/langs/json.mjs')]}))
 loaded.value=true
})
md.options.highlight=(s,l)=>loaded.value&&['bash','sql','json'].includes(l)?high.codeToHtml(s,{lang:l,theme:'github-light'}):''
const html=computed(()=>clean.sanitize(md.render(props.text),{FORBID_TAGS:['img','a','iframe','svg','form']}))
async function copy(e:MouseEvent){
 const pre=(e.target as HTMLElement).closest('pre')
 if(pre){await navigator.clipboard.writeText(pre.innerText);copied.value=true;setTimeout(()=>copied.value=false,1500)}
}
</script>
<template><div class="prose" @click="copy" v-html="html"></div><small v-if="copied">已复制代码</small></template>
