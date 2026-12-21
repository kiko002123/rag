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
                    print(json.dumps({"embedding_http": out.get("http"),"quota":int(out.get("code")=="insufficient_quota")}))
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
    ocr_engine = replace(Tesseract.from_environment(), max_images=128)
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
    install(state,PgHybridIndex(engine),model,"hybrid",storage="postgres")
    if args.serve:
        import uvicorn
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        from starlette.responses import Response
        state.diagnostic_inspector = True
        state.llm_trial = not args.offline
        state.trial_label = ("DeepSeek 1214 · " + ("本地测试向量" if args.local_index else "Qwen 向量")
                             + " · 合成库 · " + ("仅回放" if args.replay else "仅限虚构信息，问题和历史会外发"))
        await state.cases.initialize_feedback()
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])

        @app.middleware("http")
        async def same_origin(request, call_next):
            if request.method == "POST" and request.headers.get("origin") != str(request.base_url).rstrip("/"):
                return Response(status_code=403)
            response = await call_next(request)
            response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
            return response

        print("http://127.0.0.1:18091", flush=True)
        await uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=18091,
                            lifespan="off", access_log=False, log_level="error")).serve()
        return
    if args.demo:
        docs = prepare_source(loader,gate,loader.list_documents(gate),processing)
        tasks = [[x.direct()] for x in examples(docs)]
        if not tasks:
            raise ValueError("no examples")
    else:
        tasks = [["报表没数据了，怎么办？","星桥日报整张空白","说错了，只有西区少了几条记录","已经核对了区域筛选范围，正常，下一步呢？"],
                 ["海棠月报数字对不上，怎么查？"],["请直接修改数据库"],["月报装订需要什么纸张？"]]
    counts = Counter()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://localhost") as client:
        for task in tasks:
            previous = None
            for i, question in enumerate(task):
                response = await client.post("/dialogue/ask",json=dict(question=question,context=task[:i],previous=previous))
                if response.status_code != 200:
                    counts["errors"] += 1
                    continue
                data = response.json()
                counts[data["status"]] += 1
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
    print(json.dumps(counts))
    if counts["errors"]:
        raise ValueError("generation")


async def run(args):
    if args.inspect:
        return await check(args, ROOT.parent/"demo", None, None, None, None)
    url=database_url(os.environ["B11_DATABASE_URL"])
    expected = "rag_p3_test_b11" + ("_demo" if args.demo else
                                   "_local" if args.minio and args.local_index else
                                   "_offline" if args.local_index else "")
    if url.database!=expected or url.host!="127.0.0.1":
        raise ValueError("wrong database")
    engine=create_async_engine(url,hide_parameters=True)
    try:
        with TemporaryDirectory() as tmp, (nullcontext((None,CONFIG["chat"]["model"])) if args.offline or args.replay else
                 connection(local_target(), None, qwen=not args.local_index)) as (send, model):
            local=LocalPreview(512)
            embedding=local if args.local_index else Qwen(send)
            chat=local if args.offline else DeepSeekChat(send,model)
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
    parser.add_argument("--local-index",action="store_true")
    parser.add_argument("--offline",action="store_true")
    parser.add_argument("--inspect",action="store_true")
    parser.add_argument("--serve",action="store_true")
    parser.add_argument("--replay",action="store_true")
    parser.add_argument("--demo",action="store_true")
    parser.add_argument("--minio",action="store_true")
    args=parser.parse_args()
    if args.inspect:
        args.demo = True
    if (args.demo and (args.local_index or args.minio or args.serve)
        or (args.offline or args.replay) and not args.local_index or args.offline and args.replay):
        parser.error("incompatible isolation options")
    try:
        asyncio.run(run(args),loop_factory=asyncio.SelectorEventLoop)
    except Exception as error:
        if not args.demo:
            import traceback
            traceback.print_exc()
        print(json.dumps({"failure":type(error).__name__}))
        sys.exit(1)
