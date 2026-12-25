"""Isolated test entry point. Bind only to loopback."""
import os
import asyncio
import json
import time
from typing import Literal
from pydantic import Field
from fastapi.responses import StreamingResponse
from app import workspace
from src.kb.edition import visible
import re
from uuid import UUID
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from asyncio import to_thread
from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from app import api
from app.dialogue import install
from app.store import CaseStore
from app.pilot_config import CONFIG
from src.kb.providers.pg_hybrid import PgHybridIndex, book_scope
from src.kb.providers.objects import ObjectStore
from tools.diagnose.deepseek_remote import embed, settings, qwen_config

source=os.environ["B12_SOURCE"]
if source not in ("b11-demo","b11-synthetic"):
    raise RuntimeError("invalid source")
cfg=Path("/run/b12/settings").read_text().splitlines()
key,url,model=settings(cfg,CONFIG["deepseek_trial"]["approved_base_url"])
binding=qwen_config(cfg)
if model!=CONFIG["chat"]["model"] or binding[2]!=CONFIG["embedding"]["model"]:
    raise RuntimeError("model mismatch")
for line in cfg:
    k,_,value=line.partition("=")
    if k.startswith("MINIO_"):
        os.environ[k]=value.strip().strip(chr(34)).strip(chr(39))
storage=ObjectStore.configured()
engine=create_async_engine(URL.create("postgresql+psycopg",host=os.getenv("DB_HOST","127.0.0.1"),port=int(os.getenv("DB_PORT","5432")),
    database="aiops_rag",username="aiops_rag_app",password=Path("/run/b12/pgpass").read_text().strip().split(":")[-1]),
    connect_args={"options":"-c aiops.source="+source},hide_parameters=True,pool_pre_ping=True,pool_size=2,max_overflow=0,pool_timeout=12)


@asynccontextmanager
async def lifespan(app):
    state=app.state
    vectors=workspace.Vectors(lambda d:embed(binding,d["embed"]))
    state.cases=CaseStore(engine,SimpleNamespace(embedding_model=binding[2],embedding_dimensions=512,
        embeddings=lambda:vectors))
    state.chat=workspace.Chat(url,key,model)
    state.guide_enabled=True
    state.local_preview=False
    state.llm_trial=True
    state.show_safe_observations=True
    install(state,PgHybridIndex(engine),binding[2],"hybrid",storage="postgres")
    state.retrieval.config=state.retrieval.config.model_copy(update={"nested_companions":CONFIG["deepseek_trial"]["nested_companions"]})
    try:
        yield
    finally:
        await state.chat.client.aclose()
        await engine.dispose()


app=FastAPI(lifespan=lifespan,openapi_url=None)
app.add_middleware(TrustedHostMiddleware,allowed_hosts=os.getenv("TRUSTED_HOSTS","localhost,127.0.0.1").split(","))


from app.access import mount,permit
guard=mount(app,engine,source,storage)


@app.middleware("http")
async def protect(req:Request,call_next):
    if req.method=="POST" and req.headers.get("origin")!=str(req.base_url).rstrip("/"):
        return Response(status_code=403)
    try:
        await guard(req)
    except HTTPException as e:
        return Response(status_code=e.status_code)
    response=await call_next(req)
    response.headers.update({"Content-Security-Policy":"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        "Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer"})
    return response


BASE=""" FROM kb_reading r JOIN kb_document_version v USING(document_id,version)
 JOIN kb_document d USING(document_id)
 LEFT JOIN kb_edition e ON (e.document_id=r.document_id AND e.version=r.version AND e.content_hash=v.content_hash)
 WHERE d.source_id=:s AND v.status='active' AND EXISTS
 (SELECT FROM rag_chunks c WHERE c.langchain_metadata->>'kb_document_id'=r.document_id
 AND c.langchain_metadata->>'source_version'=r.version::text)"""


async def rows(sql,**params):
    async with engine.connect() as db:
        return [dict(r) for r in (await db.execute(text(sql),{"s":source,**params})).mappings()]


@app.get("/api/books")
async def books():
    items=await rows("""SELECT r.document_id AS id,coalesce(e.payload->>'title',v.title) AS title,r.version,r.format,v.doc_type,v.created_at,
        (SELECT langchain_metadata->>'system' FROM rag_chunks WHERE langchain_metadata->>'kb_document_id'=r.document_id LIMIT 1) AS system,
        (SELECT count(*) FROM jsonb_each(r.attachments) a WHERE a.key!='source' AND a.value->>'allowed'='true') AS images,
        (SELECT left(p->>'md',140) FROM jsonb_array_elements(r.segments) p WHERE p->>'kind'='text' LIMIT 1) AS excerpt
        """+BASE+" ORDER BY v.created_at DESC, r.document_id")
    return {"books":items,"demo":source=="b11-demo"}


async def book(doc):
    data=await rows("SELECT r.*,v.title "+BASE+" AND r.document_id=:doc",doc=doc)
    if not data:
        raise HTTPException(404)
    return data[0]


@app.get("/api/books/{doc}")
async def read(doc:str,request:Request):
    data=await rows("SELECT r.document_id,r.version,r.format,r.attachments,e.payload "+BASE+" AND r.document_id=:doc",doc=doc)
    if not data or not data[0]["payload"]:
        raise HTTPException(404)
    row=data[0]
    elevated=getattr(request.state,"role","viewer") in ("editor","admin")
    row.update(visible(row.pop("payload"),elevated))
    row["available"]=[k for k,v in row.pop("attachments").items() if v["allowed"] and (k!="source" or (elevated and request.state.flags["download"]))]
    return row


@app.get("/api/files/{doc}/{version}/{asset}")
async def file(doc:str,version:int,asset:str,request:Request):
    if asset=="source": permit(request,"editor","download")
    if asset=="source" and getattr(request.state,"role","viewer") not in ("editor","admin"):
        raise HTTPException(404)
    r=await book(doc)
    meta=r["attachments"].get(asset,{})
    if version!=r["version"] or not meta.get("allowed") or not meta["path"].startswith(f"rag-b11/{source}/{doc}/"):
        raise HTTPException(404)
    def download():
        result=storage.client.get_object(storage.bucket,meta["path"])
        try:
            return result.read()
        finally:
            result.close()
            result.release_conn()
    data=await to_thread(download)
    headers={"Content-Disposition":"attachment; filename=document."+r["format"]} if asset=="source" else {}
    return Response(data,media_type=meta.get("mime","application/octet-stream"),headers=headers)


@app.post("/api/keyword")
async def keyword(body:api.Question):
    matches=await rows("""SELECT r.document_id AS id """+BASE+
        " AND strpos(lower(r.markdown),lower(:term))>0",term=body.question)
    return [r["id"] for r in matches]


@app.post("/api/search")
async def search(body:api.Question,request:Request):
    permit(request,"viewer","embedding")
    if api.Redaction.for_names([]).mask(body.question)[1] or re.search(r"sk-[a-zA-Z0-9_-]{12,}",body.question):
        raise HTTPException(422)
    hits,_=await api.find_candidates(request,body.question)
    return list(dict.fromkeys(h._metadata["kb_document_id"] for h in hits))


class Ask(api.DialogueQuestion):
    document:str|None=None
    mode:Literal["strict","smart"]="smart"
    last_route:str=Field(default="",max_length=30)
    last_reply:str=Field(default="",max_length=1600)
    refresh:bool=False


@app.post("/api/ask")
async def ask(body:Ask,request:Request):
    permit(request,"viewer","embedding","chat")
    if not request.state.flags["smart"]: body.mode="strict"
    start=time.monotonic()
    events=asyncio.Queue()
    async def emit(stage,refs=None):
        await events.put({"stage":stage,"refs":refs or []})
    async def run():
        result=await workspace.answer(body,request,book,legacy,emit)
        summary="\n".join([result["message"]]+[p["text"] for p in result.get("points",[])]+
                          [p["action"] for p in result.get("checks",[])])[:1500]
        request.app.state.chat.turns.put(str(request.state.uid)+result["answer_id"],(body.document,body.mode,summary,result["route"]))
        return dict(result,elapsed_ms=round((time.monotonic()-start)*1000))
    if "text/event-stream" not in request.headers.get("accept",""):
        return await run()
    async def stream():
        async def produce():
            try:
                await events.put({"answer":await run()})
            except HTTPException as exc:
                detail=exc.detail if isinstance(exc.detail,dict) else {}
                await events.put({"error":exc.status_code,"refs":detail.get("candidates",[])})
            except Exception as exc:
                print("workspace_failed",type(exc).__name__,flush=True)
                await events.put({"error":500})
        task=asyncio.create_task(produce())
        try:
            while True:
                event=await events.get()
                yield "data: "+json.dumps(event,ensure_ascii=False)+"\n\n"
                if "stage" not in event:
                    break
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
    return StreamingResponse(stream(),media_type="text/event-stream",headers={"X-Accel-Buffering":"no"})


async def legacy(body,request):
    if body.document:
        await book(body.document)
    token=book_scope.set(body.document)
    try:
        failure=None
        try:
            result=await api.ask(body,request)
            data=result.model_dump(mode="json")
        except HTTPException as exc:
            if exc.status_code!=502 or not isinstance(exc.detail,dict) or exc.detail.get("code")!="generation_unavailable":
                raise
            data=exc.detail
            failure=exc
        links=await rows("""SELECT langchain_id::text AS id,langchain_metadata->>'kb_document_id' AS doc,
            langchain_metadata->>'source_version' AS version FROM rag_chunks
            WHERE langchain_id=ANY(CAST(:ids AS uuid[]))""",ids=[UUID(r["chunk_id"]) for r in data["candidates"]])
        mapping={r["id"]:r for r in links}
        for candidate in data["candidates"]:
            candidate.update(mapping.get(candidate["chunk_id"],{}))
        if failure is not None:
            raise failure
        return data
    finally:
        book_scope.reset(token)


app.post("/api/feedback/{answer_id}",status_code=204,response_class=Response)(api.submit_feedback)
app.mount("/",StaticFiles(directory="frontend/dist",html=True))
