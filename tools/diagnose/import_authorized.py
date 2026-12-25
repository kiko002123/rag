"""Offline operator import. Requires exact pre-authorized corpus digest. Aggregate output only."""
import os,hashlib,asyncio,zipfile,json,traceback
from collections import Counter
from datetime import datetime,UTC
from pathlib import PurePosixPath
from dataclasses import replace
from types import SimpleNamespace
from app.b12 import engine,source,storage,binding,workspace,embed
from app.worker import sql,projection,publish,Tesseract,parse_document,automatic_source,SourcePolicy,prepare_source,SourceDocumentRef,RawDocument,MIME
from app.intake import external

class Existing(SourceDocumentRef):
    @property
    def document_id(self):
        return self.uri

async def main():
    assert source=="b11-demo"
    path="/input/demo16.zip"
    with open(path,"rb") as f:
        if hashlib.file_digest(f,"sha256").hexdigest()!=os.environ["APPROVED_SHA256"]:
            raise ValueError("scope")
    ocr=replace(Tesseract.from_environment(),max_images=160)
    vectors=workspace.Vectors(lambda d:embed(binding,d["embed"]))
    counts=Counter()
    async with engine.connect() as db:
        active={r.content_hash:r.document_id for r in await sql(db,"""select content_hash,document_id from kb_document_version
            join kb_document using(document_id) where source_id=:s and status='active'""",s=source)}
    with zipfile.ZipFile(path) as z:
        for i,name in enumerate(z.namelist()):
            try:
                data=z.read(name)
                digest=hashlib.sha256(data).hexdigest()
                if PurePosixPath(name).suffix.lower()!=".docx": raise ValueError()
                now=datetime.now(UTC)
                prior=active.get(digest)
                cls=Existing if prior else SourceDocumentRef
                ref=cls(source,external(name),prior or "upload",now,(0,0,0,0))
                doc=ref.document_id
                raw=RawDocument(ref,data,MIME[".docx"],PurePosixPath(name).name,{},now,digest)
                gate=automatic_source(SourcePolicy(id=source,type="local_folder",path="/input",doc_type="case",
                    permission_mode="all_visible",published_hashes={ref.external_id:digest}))
                parsed=parse_document(raw,gate)
                if parsed.release_status!="published":
                    counts["draft_or_archived"]+=1
                    continue
                from src.kb.enrich import load_processing
                d=prepare_source(SimpleNamespace(fetch=lambda _:raw),gate,[ref],
                                 load_processing(ocr=ocr,auto_admission=True),business=True)[0]
                if not d.eligible:
                    counts.update(d.issues)
                    counts["blocked"]+=1
                    continue
                paths=storage.archive(raw,parsed.images)
                reading=projection(d,raw,parsed,paths)
                if d.quarantined or d.report["image_status"].get("pending_review"):
                    reading[3]["source"]["allowed"]=False
                pos={im.digest:im.position for im in parsed.images}
                async def finish(conn,version):
                    await sql(conn,"INSERT INTO ws_event(s,action,target) VALUES(:s,'authorized_import',:id)",s=source,id=doc)
                await publish(engine,source,[d],vectors,binding[2],{doc:{k:(p,pos.get(k)) for k,p in paths.items()}},
                              {doc:reading},incremental=True,finish=finish)
                counts["refreshed" if prior else "added"]+=1
                counts["chunks"]+=len(d.blocks)
                counts["images"]+=len(parsed.images)
                counts["isolated"]+=len(d.quarantined)
                counts.update(d.report["image_status"].get("ocr_counts",{}))
            except Exception as exc:
                counts["failed"]+=1
                print(i,type(exc).__name__,[(PurePosixPath(f.filename).name,f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-4:]])
            print(i,json.dumps(counts),flush=True)
    print(json.dumps(counts),vectors.calls)
    if counts["failed"]:raise SystemExit(1)

if __name__=="__main__":
    asyncio.run(main())