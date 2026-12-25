"""Single durable consumer per corpus. No network model calls during inspection."""
import asyncio
import hashlib
import io
import json
import zipfile
from dataclasses import replace
from datetime import UTC,datetime
from pathlib import PurePosixPath
from types import SimpleNamespace

from app.access import sql,options
from app.intake import key,external
from src.kb.aiops_sync import publish
from src.kb.connectors import RawDocument,SourceDocumentRef
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import load_processing,PRIVILEGED_REPLY
from src.kb.ocr import Tesseract
from src.kb.parsing.formats import parse_document
from src.kb.reader import projection
from src.kb.sync import automatic_source,prepare_source

MIME={".txt":"text/plain",".md":"text/markdown",".pdf":"application/pdf",
      ".docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def inspect_file(j,data,ocr):
    if hashlib.sha256(data).hexdigest()!=j.digest or len(data)!=j.size:
        raise ValueError("digest")
    path=PurePosixPath(j.path)
    ext=path.suffix.lower()
    if ext==".docx":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if len(z.filelist)>4096 or sum(x.file_size for x in z.filelist)>160*1024**2:
                raise ValueError("archive limit")
    if ext==".pdf" and not data.startswith(b"%PDF-"):
        raise ValueError("format")
    ref=SourceDocumentRef(j.s,external(j.path),"upload:"+str(j.id),j.created,(0,0,0,0))
    raw=RawDocument(ref,data,MIME[ext],path.name,{},datetime.now(UTC),j.digest)
    source=automatic_source(SourcePolicy(id=j.s,type="local_folder",path="/nonexistent",doc_type=j.kind,
                                        permission_mode="all_visible"))
    parsed=parse_document(raw,source)
    if parsed.release_status not in ("unknown","published"):
        return None,parsed,raw
    # Private dry run against this exact digest. Only the release decision below can publish.
    gate=source.model_copy(update={"published_hashes":{ref.external_id:j.digest}})
    proc=load_processing(ocr=ocr,auto_admission=True)
    doc=prepare_source(SimpleNamespace(fetch=lambda _:raw),gate,[ref],proc,business=True)[0]
    return doc,parsed,raw


async def run(engine,s,storage,vectors,model):
    ocr=replace(Tesseract.from_environment(),max_images=160)
    async with engine.connect() as lock:
        if not (await sql(lock,"SELECT pg_try_advisory_lock(hashtext(:s))",s="worker:"+s)).scalar():
            raise RuntimeError("worker exists")
        await sql(lock,"UPDATE ws_job SET state='queued' WHERE s=:s AND state IN ('parsing','indexing')",s=s)
        await lock.commit()
        while True:
            async with engine.begin() as db:
                await sql(db,"""UPDATE ws_job SET state='waiting',reason='upload' WHERE s=:s
                    AND state='uploading' AND updated<now()-interval '5 minutes'""",s=s)
                flags=options((await sql(db,"SELECT flags FROM ws_config WHERE s=:s",s=s)).scalar_one())
                j=None
                if flags["processing"]:
                    j=(await sql(db,"""UPDATE ws_job SET state='parsing',attempts=attempts+1,updated=now()
                        WHERE id=(SELECT id FROM ws_job WHERE s=:s AND state='queued'
                        ORDER BY updated,id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *""",s=s)).first()
            # Validate the session lock on its owning connection, including after idle periods.
            await sql(lock,"SELECT 1")
            await lock.commit()
            if not j:
                await asyncio.sleep(1.5)
                continue
            try:
                await process(engine,s,storage,vectors,model,ocr,j)
            except Exception as exc:
                import traceback
                print("job_failed",type(exc).__name__,[(PurePosixPath(f.filename).name,f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-5:]],flush=True)
                async with engine.begin() as db:
                    await sql(db,"""UPDATE ws_job SET state='failed',reason=CASE WHEN state='indexing'
                        THEN 'index' ELSE 'parse' END,updated=now() WHERE id=:id AND state IN ('indexing','parsing')""",id=j.id)


async def process(engine,s,storage,vectors,model,ocr,j):
    async def mark(state,reason="",stats=None,preview=""):
        async with engine.begin() as db:
            await sql(db,"""UPDATE ws_job SET state=:st,reason=:r,stats=CAST(:stats AS jsonb),preview=:p,updated=now()
                WHERE id=:id""",st=state,r=reason,stats=json.dumps(stats or {}),p=preview,id=j.id)

    async with engine.connect() as db:
        existing=(await sql(db,"""SELECT v.document_id,v.version,v.content_hash FROM kb_document_version v
            JOIN kb_document d USING(document_id) WHERE d.source_id=:s AND v.status='active'
            AND (v.content_hash=:h OR v.document_id=:doc) ORDER BY (v.content_hash=:h) DESC LIMIT 1""",
            s=s,h=j.digest,doc=j.doc)).first()
    if existing and existing.content_hash==j.digest:
        return await mark("duplicate","identical",dict(version=existing.version))

    def load():
        f=storage.client.get_object(storage.bucket,key(s,j.id))
        try:
            return inspect_file(j,f.read(j.size+1),ocr)
        finally:
            f.close()
            f.release_conn()

    doc,parsed,raw=await asyncio.to_thread(load)
    if doc is None:
        return await mark("blocked","release")
    if not doc.eligible or not doc.blocks or doc.ref.document_id!=j.doc:
        return await mark("blocked","unsafe_or_empty")
    images=doc.report.get("image_status",{})
    stats=dict(chunks=len(doc.blocks),images=len(parsed.images),ocr=images.get("ocr_counts",{}),
               isolated=len(doc.quarantined),previous=existing.version if existing else 0,
               release=parsed.release_status,issues=len(doc.report.get("pending_issues",[])))
    preview="\n\n".join(b.text for b in doc.blocks)[:4000]
    risk=(stats["isolated"] or stats["issues"] or doc.report.get("sensitive_categories") or
          images.get("unresolved") or any(k!="auto_approved" and v for k,v in stats["ocr"].items())
          or any(PRIVILEGED_REPLY in b.text for b in doc.reading_blocks))
    async with engine.connect() as db:
        flags=options((await sql(db,"SELECT flags FROM ws_config WHERE s=:s",s=s)).scalar_one())
        valid=(await sql(db,"SELECT enabled AND role='admin' FROM ws_user WHERE id=:u",u=j.uid)).scalar()
    reason=("replace" if existing else "risk" if risk else "unknown" if parsed.release_status!="published"
            else "" if j.auto_ok and flags["auto"] and valid else "manual")
    if j.approved and stats["previous"]!=j.stats.get("previous",0):
        return await mark("review","changed",stats,preview)
    if reason and not j.approved:
        return await mark("review",reason,stats,preview)
    if not all(flags[k] for k in ("embedding","chat","processing")):
        return await mark("review","paused",stats,preview)
    await mark("indexing","",stats,preview)
    paths=await asyncio.to_thread(storage.archive,raw,parsed.images)
    reading=projection(doc,raw,parsed,paths)
    if images.get("filtered_decoration") or risk:
        reading[3]["source"]["allowed"]=False
    for item in images.get("review_items",[]):
        if item.get("ocr_status")=="sensitive" and item.get("digest") in reading[3]:
            reading[3][item["digest"]]["allowed"]=False
            reading[3]["source"]["allowed"]=False

    async def finish(db,version):
        stats["version"]=version
        await sql(db,"""UPDATE ws_job SET state='published',stats=CAST(:stats AS jsonb),preview='',
            updated=now() WHERE id=:id""",stats=json.dumps(stats),id=j.id)
        await sql(db,"INSERT INTO ws_event(s,action,target) VALUES(:s,'published',:id)",s=s,id=str(j.id))
    positions={i.digest:i.position for i in parsed.images}
    assets={k:(v,positions.get(k)) for k,v in paths.items()}
    await publish(engine,s,[doc],vectors,model,{j.doc:assets},{j.doc:reading},incremental=True,finish=finish)


if __name__=="__main__":
    from app.b12 import engine,source,storage,workspace,embed,binding
    asyncio.run(run(engine,source,storage,workspace.Vectors(lambda d:embed(binding,d["embed"])),binding[2]))
