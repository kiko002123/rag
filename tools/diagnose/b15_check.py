"""Write only to the synthetic workspace. Never print secrets or document text."""
import os,secrets,time,io
from pathlib import Path
import httpx
from docx import Document

root=Path(os.environ["LOCALAPPDATA"])/"Aiops"/"b15"
base="http://127.0.0.1:"+("18095" if os.environ.get("B15_LIVE") else "18195")
def client():
    return httpx.Client(base_url=base+"/api/",headers={"origin":base},timeout=30,trust_env=False)

def check(r,code=200):
    assert r.status_code==code,(r.request.url.path,r.status_code,code)
    return r.json() if code==200 else None

def admin():
    a=client()
    info=check(a.get("auth/status"))
    assert not info["demo"]
    check(a.get("books"),401)
    form=dict(name="演练管理",password=(root/"trial.key").read_text())
    if info["setup"]:
        check(a.post("auth/register",json=dict(**form,token=(root/"synthetic.key").read_text())))
    else:
        check(a.post("auth/login",json=form))
    assert check(a.get("auth/me"))["role"]=="admin"
    return a

def main():
    a=admin()
    b=client()
    token=check(a.post("admin/invite",json=dict(role="viewer")))["token"]
    form=dict(name=secrets.token_hex(5),password=secrets.token_urlsafe(26),token=token)
    check(b.post("auth/register",json=form))
    check(client().post("auth/register",json=dict(form,name=secrets.token_hex(5))),403)
    check(b.get("jobs"),403)
    check(b.get("books",headers={"x-workspace-user":check(a.get("auth/me"))["id"]}),401)
    check(b.get("admin/users"),403)
    check(b.post("batches",json={}),403)
    uid=check(b.get("auth/me"))["id"]
    check(b.post("state",json=dict(id=uid,rev=0,data=[[],["sample"]])))
    assert "sample" not in check(a.get("state"))["data"][1]
    check(a.post("admin/users/"+uid,json=dict(role="viewer",enabled=False)))
    check(b.get("books"),401)
    check(a.post("admin/flags",headers={"origin":"https://example.invalid"},json={}),403)
    info=check(a.get("auth/me"))
    flags=info["flags"]
    rev=check(a.post("admin/flags",json=dict(flags=dict(flags,imports=False,chat=False),rev=info["rev"])))["rev"]
    try:
        check(a.post("batches",json={}),403)
        check(a.post("ask",json={"question":"测试"}),403)
    finally:
        check(a.post("admin/flags",json=dict(flags=flags,rev=rev)))
    print("auth, isolation, invite, revocation, flags, origin OK",flush=True)
    before={d["id"] for d in check(a.get("books"))["books"]}
    def batch(files):
        ids=check(a.post("batches",json=dict(kind="manual",files=[dict(path=p,size=len(data)) for p,data in files])))["ids"]
        for uid,(_,data) in zip(ids,files):
            check(a.post("uploads/"+uid,content=data))
        return ids
    def wait(ids):
        for _ in range(80):
            rows={x["id"]:x for x in check(a.get("jobs"))}
            if all(rows[i]["state"] not in ("queued","parsing","indexing") for i in ids):
                print([(rows[i]["state"],rows[i]["reason"],rows[i]["stats"].get("version")) for i in ids],flush=True)
                return [rows[i]["state"] for i in ids]
            time.sleep(1)
        raise TimeoutError
    def approve(uid):
        item=check(a.get("jobs/"+uid))
        check(a.post("jobs/"+uid+"/approve",json=dict(authorized=True,digest=item["digest"])))
        assert wait([uid])==["published"]
        return item["doc"]
    text="# 演练工作台\n\n蓝色标志表示月光模拟装置处于练习模式。\n".encode()
    if any(d["title"]=="标志说明" for d in check(a.get("books"))["books"]):
        assert wait(batch([("演练/标志说明.md",text+"绿色代表模拟完成。".encode())]))==["duplicate"]
        return
    pair=("演练/标志说明.md",text)
    doc=Document()
    doc.add_heading("合成练习",1)
    doc.add_paragraph("练习模式只展示模拟信号，紫色表示等待。")
    buf=io.BytesIO()
    doc.save(buf)
    ids=batch([pair,("格式错误.pdf",b"invalid"),("演练/练习.docx",buf.getvalue()),("练习.txt","模拟试用内容。".encode())])
    states=wait(ids)
    assert states[1:]==["failed","review","review"]
    check(a.post("jobs/"+ids[1]+"/retry",json={}))
    assert wait(ids[1:2])==["failed"]
    for i in ids[2:]:
        check(a.post("jobs/"+i+"/reject",json={}))
    if states[0]=="duplicate":
        return
    doc=approve(ids[0])
    assert wait(batch([pair]))==["duplicate"]
    uid=batch([(pair[0],text+"绿色代表模拟完成。".encode())])[0]
    assert wait([uid])==["review"]
    assert approve(uid)==doc
    assert check(a.get("books/"+doc))["version"]>=2
    after={d["id"] for d in check(a.get("books"))["books"]}
    assert after==before|{doc}
    print("preserved",len(before),"active",len(after))

if __name__=="__main__":
    main()
