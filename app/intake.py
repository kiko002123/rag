"""Private staging. Queue mutations are conditional on the previous state."""
import asyncio
import hashlib
import io
from uuid import UUID, uuid4
from fastapi import HTTPException, Request
from app.access import sql, permit, require, manifest
from src.kb.connectors import stable_id


def key(s,uid):
    return f"rag-staging/{s}/{uid}"


def external(path):
    return "upload/"+path.casefold()


def routes(app,engine,s,storage,audit):
    @app.post("/api/batches")
    async def batch(req:Request,body:dict):
        permit(req,"editor","imports")
        try:
            files=manifest(body.get("files"))
        except (KeyError,ValueError,TypeError):
            raise HTTPException(422)
        if len(files)>1:
            permit(req,"editor","batch")
        kind=body.get("kind")
        require(kind in ("manual","case","faq","sop","other"),422)
        auto=body.get("auto") is True
        if auto:
            permit(req,"admin","auto","embedding","chat")
        bid=uuid4()
        ids=[]
        async with engine.begin() as db:
            for path,size in files:
                uid=uuid4()
                await sql(db,"""INSERT INTO ws_job(id,s,uid,batch,path,kind,size,doc,auto_ok)
                    VALUES(:id,:s,:u,:b,:p,:k,:n,:doc,:auto)""",id=uid,s=s,u=req.state.uid,b=bid,p=path,
                    k=kind,n=size,doc=stable_id(s,external(path)),auto=auto)
                ids.append(uid)
            await audit(db,req,"batch",bid)
        return dict(batch=bid,ids=ids)

    @app.post("/api/uploads/{uid}")
    async def upload(uid:UUID,req:Request):
        permit(req,"editor","imports")
        async with engine.begin() as db:
            size=(await sql(db,"""UPDATE ws_job SET state='uploading',updated=now()
                WHERE id=:id AND s=:s AND uid=:u AND state='waiting' RETURNING size""",
                id=uid,s=s,u=req.state.uid)).scalar()
            require(size,409)
        data=io.BytesIO()
        try:
            async with asyncio.timeout(180):
                async for chunk in req.stream():
                    require(data.tell()+len(chunk)<=size,413)
                    data.write(chunk)
            require(data.tell()==size,422)
            digest=hashlib.sha256(data.getbuffer()).hexdigest()
            data.seek(0)
            await asyncio.to_thread(storage.client.put_object,storage.bucket,key(s,uid),data,size)
        except BaseException:
            async with engine.begin() as db:
                await sql(db,"UPDATE ws_job SET state='waiting',reason='upload' WHERE id=:id AND state='uploading'",id=uid)
            raise
        async with engine.begin() as db:
            require((await sql(db,"""UPDATE ws_job SET state='queued',digest=:d,reason='',updated=now()
                WHERE id=:id AND state='uploading' RETURNING id""",id=uid,d=digest)).first(),409)
        return {}

    @app.get("/api/jobs")
    async def jobs(req:Request,offset:int=0,review:bool=False):
        permit(req,"editor")
        require(offset>=0,422)
        async with engine.connect() as db:
            return (await sql(db,"""SELECT j.id,batch,path,kind,size,state,reason,stats,attempts,created,updated,auto_ok,
                uid=:u AS mine FROM ws_job j WHERE s=:s AND (uid=:u OR :admin) AND (NOT :review OR state='review')
                ORDER BY created DESC,id LIMIT 100 OFFSET :off""",s=s,u=req.state.uid,
                admin=req.state.role=="admin",off=offset,review=review)).mappings().all()

    @app.get("/api/jobs/{uid}")
    async def detail(uid:UUID,req:Request):
        permit(req,"editor")
        async with engine.connect() as db:
            row=(await sql(db,"""SELECT preview,digest,doc FROM ws_job WHERE id=:id AND s=:s AND (uid=:u OR :admin)""",
                id=uid,s=s,u=req.state.uid,admin=req.state.role=="admin")).mappings().first()
            require(row,404)
            versions=(await sql(db,"""SELECT version,status,created_at FROM kb_document_version
                WHERE document_id=:d ORDER BY version DESC""",d=row["doc"])).mappings().all()
            return dict(**row,versions=versions)

    @app.post("/api/jobs/{uid}/{action}")
    async def change(uid:UUID,action:str,req:Request,body:dict):
        permit(req,"editor")
        states={"retry":(["failed"],"queued"),"cancel":(["waiting","queued","failed","review"],"cancelled"),
                "approve":(["review"],"queued"),"reject":(["review"],"rejected")}
        require(action in states,422)
        if action in ("approve","reject"):
            permit(req,"admin")
        if action=="approve":
            permit(req,"admin","embedding","chat")
            require(body.get("authorized") is True)
        old,new=states[action]
        async with engine.begin() as db:
            row=(await sql(db,"""UPDATE ws_job SET state=:n,reason='',updated=now(),
                approved=CASE WHEN :a THEN true WHEN :n='queued' THEN approved ELSE false END
                WHERE id=:id AND s=:s AND (uid=:u OR :admin) AND state=ANY(CAST(:old AS text[]))
                AND (NOT :a OR digest=:h) RETURNING id""",id=uid,s=s,u=req.state.uid,
                admin=req.state.role=="admin",n=new,old=old,a=action=="approve",h=body.get("digest"))).first()
            require(row,409)
            await audit(db,req,action,uid)
        return {}
