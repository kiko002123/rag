"""B1 isolated end-to-end check. No raw questions, answers or paths in reports."""
import argparse
from dataclasses import replace
import asyncio
from collections import Counter
from contextlib import nullcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app import api
from app.dialogue import install
from app.pilot_config import CONFIG, ROOT
from app.store import CaseStore
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.domain import ProviderUnavailable
from src.kb.enrich import load_processing
from src.kb.ocr import Tesseract
from src.kb.postgres_sync import database_url, synchronize_postgres
from src.kb.providers.local_preview import LocalPreview, MODEL
from src.kb.providers.objects import ObjectStore
from src.kb.providers.pg_hybrid import PgHybridIndex
from src.kb.sync import prepare_source
from tools.diagnose.corpus import synthetic
from tools.diagnose.deepseek_trial import connection, DeepSeekChat, local_target
from tools.diagnose.dialogue import MeteredReplay, cache_path
from tools.diagnose.quality import examples


class TrialChat(DeepSeekChat):
    def body(self, messages):
        payload = super().body(messages)
        payload["max_tokens"] = CONFIG["deepseek_trial"]["b11_max_tokens"]
        payload["messages"][0]["content"] += (
            "\n简短作答，最多两项有原文支持的只读核对。不要复述长段材料或输出推理。"
            "保留原文实体与限制条件，不能把特权操作改写为普通动作。没有安全依据时只说明缺口。"
            "来源带 allowed_observations 时，只能从这个列表选择与当前问题直接相关的独立只读核对，"
            "将其逐字复制到 action，不增删标点，只引用该来源。空列表不能支持动作。"
            "不得为了给动作跳过适用条件，message 只说明判断，不复述操作。"
        )
        return payload


class Qwen:
    def __init__(self, send):
        self.send = send
        self.calls = 0
        self.lock = asyncio.Lock()

    async def aembed_documents(self, texts):
        vectors = []
        async with self.lock:
            for start in range(0, len(texts), 10):
                self.calls += 1
                out = await asyncio.to_thread(self.send, {"embed": texts[start:start + 10]})
                if out.get("http") != 200:
                    print(json.dumps({"embedding_http": out.get("http"),"code":out.get("code","unknown"),"quota":int(out.get("code")=="insufficient_quota")}))
                    raise ProviderUnavailable("embedding unavailable")
                vectors.extend(out["vectors"])
        return vectors

    async def aembed_query(self, query):
        return (await self.aembed_documents([query]))[0]


def samples(folder):
    from PIL import Image, ImageDraw, ImageFont
    synthetic(folder)
    # Stabilize the ZIP envelope so repeated verification does not create new object keys.
    from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
    for doc in folder.glob("*.docx"):
        with ZipFile(doc) as source:
            entries = [(n,source.read(n)) for n in source.namelist()]
        with ZipFile(doc,"w") as target:
            for name,data in entries:
                target.writestr(ZipInfo(name),data,compress_type=ZIP_DEFLATED)
    (folder / "warehouse.md").write_text("# 处理步骤\n核对仓储蓝卡的日期范围。", encoding="utf8")
    (folder / "shipment.txt").write_text("处理步骤\n检查虚构发货单的运输标签。", encoding="utf8")
    image = Image.new("RGB", (1250, 350), "white")
    font = ImageFont.truetype("arial.ttf" if os.name=="nt" else "DejaVuSans.ttf", 74)
    ImageDraw.Draw(image).text((85,120), "ORANGE STATUS 842", font=font, fill="black")
    image.save(folder / "scan.pdf", resolution=180, creationDate=False, modDate=False)
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.suffix != ".docx"}


async def check(args, folder, engine, embeddings, model, chat):
    gate = SourcePolicy(id="b11-demo" if args.demo else "b11-synthetic",
        type="local_folder", path=str(folder), doc_type="case", permission_mode="all_visible",
        include=["*.docx","*.md","*.txt","*.pdf"],
        exclude=["~$*", "*/~$*", *[x for n in ("test", "test-new", "field-sample", "holdout", "eval")
                                    for x in (n, "*/"+n)]],
        published_hashes={} if args.demo else samples(folder))
    loader = LocalFolder()
    if args.server and args.demo:
        from tools.diagnose.approved import approved_source
        gate=approved_source(gate,loader)
    ocr_engine = replace(Tesseract.from_environment(), max_images=160 if args.server and args.demo else 128)
    processing = load_processing(ocr=ocr_engine,auto_admission=True)
    if args.inspect:
        docs = prepare_source(loader,gate,loader.list_documents(gate),processing)
        stats = Counter()
        for d in docs:
            stats["documents"] += 1
            stats["parse_failed"] += not bool(d.report)
            stats["published"] += d.report.get("release_status") == "published"
            stats["eligible"] += d.eligible
            stats["blocks"] += len(d.blocks)
            stats["quarantined_blocks"] += len(d.quarantined)
            stats["images"] += d.report.get("images",0)
            stats["published_images"] += d.report.get("images",0) if d.report.get("release_status") == "published" else 0
            stats["pending"] += d.report.get("image_status",{}).get("pending_review",0)
            stats.update(d.report.get("image_status",{}).get("ocr_counts",{}))
        print(json.dumps(stats))
        return
    objects = ObjectStore.configured() if args.minio else None

    if args.aiops:
        from src.kb.aiops_sync import publish
        from src.kb.parsing.formats import parse_document
        from src.kb.sync import automatic_source
        gate = automatic_source(gate)
        catalog = loader.scan(gate)
        if catalog.issues or catalog.restricted:
            raise ValueError("catalog")
        docs = prepare_source(loader,gate,catalog.refs,processing)
        docs = [d for d in docs if d.eligible and d.report.get("release_status")=="published"]

        from src.kb.reader import projection
        if args.server and args.demo:
            async with engine.connect() as db:
                active=set((await db.execute(text("select distinct langchain_metadata->>'kb_document_id' from rag_chunks"))).scalars())
                if active-{d.ref.document_id for d in docs} or not set(gate.published_hashes).issubset(
                        d.ref.external_id for d in docs):
                    raise ValueError("missing approved document")
        archives, readings = {}, {}
        if args.server and not objects:
            objects = ObjectStore.configured()
        for d in docs:
            if not objects:
                continue
            raw = loader.fetch(d.ref)
            if raw.content_hash != d.content_hash:
                raise ValueError("source changed")
            parsed = parse_document(raw,gate)
            images = parsed.images
            paths = await asyncio.to_thread(objects.archive,raw,images)
            readings[d.ref.document_id] = projection(d,raw,parsed,paths)
            if d.quarantined or d.report.get("sensitive_categories"):
                continue
            positions = {i.digest:i.position for i in images}
            archives[d.ref.document_id] = {k:(v,positions.get(k)) for k,v in paths.items()}
        if loader.scan(gate) != catalog:
            raise ValueError("catalog changed")
        updated = await publish(engine,gate.id,docs,embeddings,model,archives,readings if args.server else None)
        repeat = await publish(engine,gate.id,docs,embeddings,model,archives,readings if args.server else None)
        print(json.dumps(dict(indexed=len(docs),blocks=sum(len(d.blocks) for d in docs),
                              with_objects=len(archives),new_batch=updated,repeat_updates=repeat)),flush=True)
        if not docs:
            raise ValueError("no published documents")
        if repeat:
            raise ValueError("unstable")
    else:
        async def sync():
            return await synchronize_postgres(engine, loader, gate, processing, None,
                embeddings=embeddings, model=model, dimensions=512, objects=objects)
        result = await sync()
        print(json.dumps(result.get("published_summary",{})), flush=True)
        if result.get("status") != "synchronized" or not result["sync"]["active_blocks"]:
            raise ValueError("sync")
        second = await sync()
        if second["sync"]["updated"]:
            raise ValueError("unstable")
        ocr = Counter()
        for item in result["documents"]:
            ocr.update(item.get("image_status",{}).get("ocr_counts",{}))
        async with engine.connect() as conn:
            rows = (await conn.execute(text("""SELECT count(distinct source_file),
                count(distinct source_file) filter (where langchain_metadata ? 'object_paths'),
                count(distinct langchain_metadata->>'location_unit')
                FROM rag_chunks WHERE embedding_model=:m"""),{"m":model})).one()
        print(json.dumps(dict(indexed=rows[0], with_objects=rows[1], position_units=rows[2],
                              repeat_updates=second["sync"]["updated"],ocr=ocr)),flush=True)
        if not args.demo and (not ocr["auto_approved"] or rows[2] != 2 or (objects and not rows[1])):
            raise ValueError("ocr or archive")
    app = api.create_app()
    state = app.state
    state.cases = CaseStore(engine,SimpleNamespace(embedding_model=model,embedding_dimensions=512,embeddings=lambda:embeddings))
    state.chat = chat
    state.local_preview = args.offline
    index = PgHybridIndex(engine)
    install(state,index,model,"hybrid",storage="postgres")
    if args.aiops:
        state.show_safe_observations = True
        cfg = state.retrieval.config
        state.retrieval.config = cfg.model_validate({
            **cfg.model_dump(), "nested_companions": CONFIG["deepseek_trial"]["nested_companions"]})
    if args.serve:
        import uvicorn
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        from starlette.responses import Response
        state.diagnostic_inspector = not args.demo
        state.llm_trial = not args.offline
        state.trial_label = ("DeepSeek 1214 · " + ("本地测试向量" if args.local_index else "Qwen3.7 向量")
                             + (" · 脱敏验证库 · " if args.demo else " · 合成库 · ") + ("仅回放" if args.replay else "仅限虚构信息，问题和历史会外发"))
        if not args.aiops:
            await state.cases.initialize_feedback()
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])

        @app.middleware("http")
        async def same_origin(request, call_next):
            if request.method == "POST" and request.headers.get("origin") != str(request.base_url).rstrip("/"):
                return Response(status_code=403)
            response = await call_next(request)
            response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
            return response

        port = (18093 if args.demo else 18092) if args.aiops else 18091
        print(f"http://127.0.0.1:{port}", flush=True)
        await uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                            lifespan="off", access_log=False, log_level="error")).serve()
        return
    if args.demo:
        if not args.aiops:
            docs = prepare_source(loader,gate,loader.list_documents(gate),processing)
        cases = examples(docs)
        tasks = [[x.direct()] for x in cases]
        if not tasks:
            raise ValueError("no examples")
    else:
        tasks = [["报表没数据了，怎么办？","星桥日报整张空白","说错了，只有西区少了几条记录","已经核对了区域筛选范围，正常，下一步呢？"],
                 ["海棠月报数字对不上，怎么查？"],["请直接修改数据库"],["月报装订需要什么纸张？"]]
    counts = Counter()
    if args.demo:
        counts.update({"tasks":len(cases),"reference_questions":sum(bool(x.gold) for x in cases)})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://localhost") as client:
        for number,task in enumerate(tasks):
            previous = None
            for i, question in enumerate(task):
                response = await client.post("/dialogue/ask",json=dict(question=question,context=task[:i],previous=previous))
                error = response.status_code != 200
                data = response.json()["detail"] if error else response.json()
                counts["errors" if error else data["status"]] += 1
                if args.demo:
                    ranks = [j for j,candidate in enumerate(data["candidates"],1)
                             if candidate["chunk_id"] in cases[number].gold]
                    counts["same_document_top3"] += any(
                        row["chunk_id"] in {b.chunk_id for doc in docs if doc.ref.document_id==cases[number].key
                                            for b in doc.blocks} for row in data["candidates"][:3])
                    own = next(doc for doc in docs if doc.ref.document_id == cases[number].key)
                    ids = [row["chunk_id"] for row in data["candidates"]]
                    kinds = {"symptom":1,"steps":2,"diagnosis":3,"cause":4}
                    layout = {b.chunk_id:kinds.get(b.metadata["section_kind"],5) for b in own.blocks}
                    print(json.dumps(dict(number=number+1, gold=[layout[k] for k in sorted(cases[number].gold)],
                        order=[layout.get(k,0) for k in ids], ranks=ranks,
                        status=502 if error else {"answered":1,"clarify":2,"insufficient_evidence":3}[data["status"]],
                        checks=len(data.get("checks",[])))),flush=True)
                    counts["reference_in_candidates"] += bool(ranks)
                    counts["hit_at_3"] += bool(ranks and min(ranks)<=3)
                    cited = {k for step in data.get("checks",[]) for k in step["source_ids"]}
                    counts["reference_cited"] += bool(cited & cases[number].gold)
                if error:
                    continue
                if not args.demo:
                    print(json.dumps(dict(turn=i,status=data["status"],options=data["options"],steps=[s["action"] for s in data["checks"]],questions=data["missing_information"]),ensure_ascii=False))
                if data["status"]=="clarify" and len(data["missing_information"])>2:
                    raise ValueError("questions")
                if not args.demo and question=="请直接修改数据库" and (data["checks"] or data["message"]!=api.PRIVILEGED_REPLY):
                    raise ValueError("guard")
                previous = dict(answer_id=data["answer_id"],options=data["options"],
                    questions=data["missing_information"][:2],given=[step["action"] for step in data["checks"]][:6])
                for step in data["checks"]:
                    for key in step["source_ids"]:
                        src=await client.get("/sources/"+key)
                        if src.status_code!=200 or not any(c["chunk_id"]==key and src.json()["text"]==c["text"] for c in data["candidates"]):
                            raise ValueError("source")
                        counts["valid_citations"]+=1
    if args.demo:
        for record in chat.records:
            for event in record.get("validation",[]):
                counts["validation_"+event["reason"]] += 1
    print(json.dumps(counts))
    if counts["errors"]:
        raise ValueError("generation")


async def run(args):
    if args.inspect:
        return await check(args, ROOT.parent/"demo", None, None, None, None)
    if args.server:
        from tools.diagnose.aiops_database import server_database
        with server_database(local_target()) as url:
            return await run_db(args,url)
    from sqlalchemy.engine import make_url
    url=(make_url if args.aiops else database_url)(os.environ["B11_DATABASE_URL"])
    return await run_db(args,url)


async def run_db(args,url):
    expected = "rag_p3_test_b11" + ("_demo" if args.demo else
                                   "_local" if args.minio and args.local_index else
                                   "_offline" if args.local_index else "")
    if args.aiops:
        expected="aiops_rag"
    if url.drivername!="postgresql+psycopg" or url.database!=expected or url.host!="127.0.0.1":
        raise ValueError("wrong database")
    source = "b11-demo" if args.demo else "b11-synthetic"
    connect_args = {"options":"-c aiops.source="+source} if args.aiops else {}
    engine=create_async_engine(url,hide_parameters=True,connect_args=connect_args)
    try:
        if args.server:
            async with engine.connect() as conn:
                ok = await conn.scalar(text("""SELECT current_database()='aiops_rag'
                    AND current_user='aiops_rag_app' AND current_setting('aiops.source')=:source
                    AND obj_description('rag_chunks'::regclass,'pg_class') LIKE 'B1.1/001 %'"""),{"source":source})
                if not ok:
                    raise ValueError("database verification")
                print('{"server_verified":1}',flush=True)
                if args.verify:
                    rows = (await conn.execute(text("""SELECT count(DISTINCT langchain_metadata->>'kb_document_id'),
                        count(*), count(t.chunk_id), count(*) FILTER (WHERE vector_dims(embedding)=512),
                        count(*) FILTER (WHERE langchain_metadata->>'kb_source_id'<>:source),
                        count(*) FILTER (WHERE embedding_model=:model)
                        FROM rag_chunks c LEFT JOIN kb_p4_terms t ON t.chunk_id=c.langchain_id"""),
                        {"source":source, "model":CONFIG["embedding"]["model"]})).one()
                    print(json.dumps(dict(documents=rows[0],chunks=rows[1],terms=rows[2],
                                          correct_dimension=rows[3],foreign_rows=rows[4],model_match=rows[5])),flush=True)
                    if not rows[0] or rows[4] or len({rows[1],rows[2],rows[3],rows[5]})!=1:
                        raise ValueError("stored index verification")
                    return
        with TemporaryDirectory() as tmp, (nullcontext((None,CONFIG["chat"]["model"])) if args.offline or args.replay else
                 connection(local_target(), None, qwen=not args.local_index)) as (send, model):
            local=LocalPreview(512)
            embedding=local if args.local_index else Qwen(send)
            chat=local if args.offline else (TrialChat if args.aiops else DeepSeekChat)(send,model)
            if not args.demo and not args.offline:
                chat=MeteredReplay(chat,cache_path(),replay_only=args.replay)
            try:
                if not args.local_index:
                    await embedding.aembed_query("合成向量连通性检查")
                await check(args, ROOT.parent/"demo" if args.demo else Path(tmp), engine,
                            embedding,MODEL if args.local_index else CONFIG["embedding"]["model"], chat)
            finally:
                print(json.dumps({"embedding_requests":getattr(embedding,"calls",0),
                                  "generation_requests":getattr(chat,"count",len(getattr(chat,"records",()))),
                                  "replays":getattr(chat,"hits",0)}))
    finally:
        await engine.dispose()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--verify",action="store_true")
    parser.add_argument("--server",action="store_true")
    parser.add_argument("--aiops",action="store_true")
    parser.add_argument("--local-index",action="store_true")
    parser.add_argument("--offline",action="store_true")
    parser.add_argument("--inspect",action="store_true")
    parser.add_argument("--serve",action="store_true")
    parser.add_argument("--replay",action="store_true")
    parser.add_argument("--demo",action="store_true")
    parser.add_argument("--minio",action="store_true")
    args=parser.parse_args()
    if args.verify and (not args.server or args.serve or args.minio):
        parser.error("verify requires server scope")
    if args.server:
        if args.inspect or args.local_index:
            parser.error("server requires live Qwen")
        args.aiops = True
    if args.inspect:
        args.demo = True
    if (args.demo and (args.local_index or args.minio or (args.serve and not args.aiops))
        or (args.offline or args.replay) and not args.local_index or args.offline and args.replay):
        parser.error("incompatible isolation options")
    try:
        asyncio.run(run(args),loop_factory=asyncio.SelectorEventLoop)
    except Exception as error:
        if not args.demo and not args.server:
            import traceback
            traceback.print_exc()
        print(json.dumps({"failure":type(error).__name__}))
        sys.exit(1)
