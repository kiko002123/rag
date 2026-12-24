"""Backfill human editions for approved active versions. Never rewrite model inputs."""
import os,sys,json,asyncio
from collections import Counter
from dataclasses import replace
from tempfile import TemporaryDirectory
from pathlib import Path
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from app.pilot_config import ROOT
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import load_processing
from src.kb.ocr import Tesseract
from src.kb.parsing.formats import parse_document
from src.kb.providers.objects import ObjectStore
from src.kb.reader import projection
from src.kb.sync import automatic_source,prepare_source
from tools.diagnose.aiops_database import server_database
from tools.diagnose.b11 import samples


async def project(engine,folder,demo):
    gate=automatic_source(SourcePolicy(id="b11-demo" if demo else "b11-synthetic",
        type="local_folder",path=str(folder),doc_type="case",permission_mode="all_visible",
        include=["*.docx","*.md","*.txt","*.pdf"],
        exclude=["~$*","*/~$*",*[x for n in ("test","test-new","field-sample","holdout","eval") for x in (n,"*/"+n)]],
        published_hashes={} if demo else samples(folder)))
    loader=LocalFolder()
    if demo:
        from tools.diagnose.approved import approved_source
        gate=approved_source(gate,loader)
    store=ObjectStore.configured()
    processing=load_processing(ocr=replace(Tesseract.from_environment(),max_images=160 if demo else 128),auto_admission=True)
    docs=prepare_source(loader,gate,loader.list_documents(gate),processing)
    counts=Counter()
    async with engine.begin() as db:
        for d in docs:
            if not d.eligible or d.report.get("release_status")!="published":
                continue
            raw=loader.fetch(d.ref)
            if raw.content_hash!=d.content_hash:raise ValueError('source changed')
            params=dict(id=d.ref.document_id,h=d.content_hash,s=gate.id)
            v=(await db.execute(text("""select version from kb_document_version join kb_document using(document_id)
               where document_id=:id and content_hash=:h and source_id=:s and status='active'"""),params)).scalar_one()
            parsed=parse_document(raw,gate)
            paths=store.archive(raw,parsed.images)
            reading=projection(d,raw,parsed,paths)
            md,_,fmt,files=reading
            counts["images"]+=len(parsed.images)
            counts["viewable"]+=sum(files[i.digest]["allowed"] for i in parsed.images)
            counts[fmt]+=1
            counts["source_available"]+=files["source"]["allowed"]
            from src.kb.edition import persist,visible
            await persist(db,d,v)
            for role in (False,True):
                result=visible(d.edition,role)
                if "表头｜" in result["markdown"] or "需有权限人员在原系统办理" in result["markdown"]:
                    raise ValueError("projection marker")
            counts.update({k:sum(p["kind"]==k for p in d.edition["segments"])
                           for k in ("table","meta","ocr","notice","cover","omitted")})
            counts["protected"]+=sum(bool(p.get("protected")) for p in d.edition["segments"])
            counts["version"]+=bool(d.edition["edition"])
            counts["unchanged"]+=int((await db.execute(text("SELECT markdown=:m FROM kb_reading WHERE document_id=:id AND version=:v"),
                  dict(m=md,id=d.ref.document_id,v=v))).scalar_one())
    print(json.dumps(counts),flush=True)


async def main():
    with server_database(os.environ["DEEPSEEK_TRIAL_SSH"]) as url, TemporaryDirectory() as temp:
        engine=create_async_engine(url,hide_parameters=True)
        try:
            await project(engine,Path(temp),False)
            await project(engine,ROOT.parent/"demo",True)
        finally:
            await engine.dispose()

if __name__=="__main__":
    try: asyncio.run(main(),loop_factory=asyncio.SelectorEventLoop)
    except Exception as exc:
        import traceback
        print(type(exc).__name__,getattr(getattr(exc,"orig",None),"sqlstate",None),[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(exc.__traceback__)][:13])
        sys.exit(1)
