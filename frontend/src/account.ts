export let identity=''
export function identify(id:string){identity=id}
export async function call(path:string,body?:any){
 const r=await fetch('/api/'+path,body===undefined?{headers:identity?{'X-Workspace-User':identity}:{}}:{method:'POST',body:body instanceof File?body:JSON.stringify(body),headers:{...(identity?{'X-Workspace-User':identity}:{}),...(body instanceof File?{}:{'Content-Type':'application/json'})}})
 if(r.status===401&&!path.startsWith('auth/'))location.reload()
 if(!r.ok)throw Error(({401:'账号或密码不正确，请重新输入',403:'没有权限、功能已关闭或邀请已失效',409:'记录已变化或账号已被使用，请刷新后重试',413:'内容过大',422:'请检查输入、文件类型及大小',429:'操作过于频繁，请稍后重试'} as any)[r.status]||'请求未完成，请检查连接后重试')
 return r.json()
}
