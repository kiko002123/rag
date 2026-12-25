"""Record one explicitly authorized archive as an operator batch. Never change publish decisions."""
import asyncio,os,hashlib,zipfile,io,json
from uuid import uuid5,NAMESPACE_URL
from collections import Counter
from datetime import datetime,UTC
from pathlib import PurePosixPath
from app.b12 import engine,storage,source
from app.worker import sql,SourceDocumentRef,RawDocument,MIME,external,parse_document,SourcePolicy,key

async def reconcile():
    path="/input/demo16.zip"
    with open(path,"rb") as f:
        fingerprint=hashlib.file_digest(f,"sha256").hexdigest()
    if source!="b11-demo" or fingerprint!=os.environ["APPROVED_SHA256"]:
        raise ValueError("scope")
    batch=uuid5(NAMESPACE_URL,source+fingerprint)
    totals=Counter()
    async with engine.begin() as db:
        owner=(await sql(db,"SELECT id FROM ws_user WHERE s=:s AND enabled AND role='admin'",s=source)).scalar_one()
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                uid=uuid5(batch,name)
                data=z.read(name)
                digest=hashlib.sha256(data).hexdigest()
                row=(await sql(db,"""SELECT v.document_id,version,doc_type,
                        (SELECT count(*) FROM kb_chunk c WHERE c.document_id=v.document_id AND c.version=v.version) AS chunks
                        FROM kb_document_version v JOIN kb_document USING(document_id)
                        WHERE source_id=:s AND status='active' AND content_hash=:h""",s=source,h=digest)).first()
                if row:
                    doc,version,kind,chunks=row
                    state,reason,stats="published","",dict(version=version,chunks=chunks)
                    totals["active"]+=1
                else:
                    now=datetime.now(UTC)
                    ref=SourceDocumentRef(source,external(name),"upload",now,(0,0,0,0))
                    gate=SourcePolicy(id=source,type="local_folder",path="/input",doc_type="case",permission_mode="all_visible")
                    parsed=parse_document(RawDocument(ref,data,MIME[".docx"],PurePosixPath(name).name,{},now,digest),gate)
                    release=parsed.release_status
                    totals[release]+=1
                    state,kind,doc="blocked","case",ref.document_id
                    reason="release" if release in ("draft","archived") else "unsafe_or_empty"
                    stats=dict(release=release,images=len(parsed.images),issues=len(parsed.report.issues))
                    storage.client.put_object(storage.bucket,key(source,uid),io.BytesIO(data),len(data))
                await sql(db,"""INSERT INTO ws_job(id,s,uid,batch,path,kind,size,digest,doc,auto_ok,state,reason,stats,attempts)
                       VALUES(:id,:s,:u,:b,:p,:k,:n,:h,:d,false,:st,:r,CAST(:j AS jsonb),1)
                       ON CONFLICT(id) DO NOTHING""",id=uid,s=source,u=owner,b=batch,p=name,k=kind,n=len(data),h=digest,
                       d=doc,st=state,r=reason,j=json.dumps(stats))
        await sql(db,"INSERT INTO ws_event(s,action,target) VALUES(:s,'operator_batch',:id)",s=source,id=str(batch))
    print(json.dumps(totals))
if __name__=="__main__":
    asyncio.run(reconcile())