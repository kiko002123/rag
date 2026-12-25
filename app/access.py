"""Account and feature policy for the loopback workspace."""
import asyncio
import hashlib
import json
import re
import secrets
import unicodedata
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from fastapi import HTTPException, Request, Response
from sqlalchemy import text

DEFAULT = dict(invite_only=False,approval=False,registration=True, imports=True, batch=True, processing=True, auto=False,
               embedding=True, chat=True, smart=True, history=True, download=True, feedback=True)
ROLES = ("viewer", "editor", "admin")
M = 1024**2


def options(values):
    return {k: values.get(k, v) is True for k, v in DEFAULT.items()}


def signup_mode(flags):
    f=options(flags)
    if not f["registration"]:return "closed"
    if f["invite_only"]:return "invite"
    return "review" if f["approval"] else "open"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def encode(value, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + "." + hashlib.pbkdf2_hmac("sha256", value.encode(), bytes.fromhex(salt), 600000).hex()


def matches(value, expected):
    return secrets.compare_digest(encode(value, expected.split(".")[0]), expected)


def manifest(files):
    result = {}
    if not isinstance(files, list) or not 1 <= len(files) <= 100:
        raise ValueError
    for item in files:
        path = unicodedata.normalize("NFC", item["path"])
        size = item["size"]
        if (not 1 <= len(path) <= 420 or re.search(r'[\x00-\x1f\\:*?"<>|\x7f]', path)
                or any(p.strip() != p or p.casefold() in {"", ".", "..", "test", "test-new", "eval", "field-sample", "holdout"}
                       or p.startswith(("~$", ".")) for p in path.split("/"))
                or PurePosixPath(path).suffix.lower() not in (".docx", ".pdf", ".md", ".txt")
                or type(size) != int or not 0 < size <= 50*M or path.casefold() in result):
            raise ValueError
        result[path.casefold()] = (path, size)
    if sum(size for _, size in result.values()) > 500*M:
        raise ValueError
    return list(result.values())


def require(ok, code=403):
    if not ok:
        raise HTTPException(code)


def permit(req, level="viewer", *flags):
    require(ROLES.index(req.state.role) >= ROLES.index(level))
    require(all(req.state.flags[k] for k in flags))


async def sql(db, stmt, **args):
    return await db.execute(text(stmt), args)


def mount(app, engine, s, storage):
    cookie = "ws_" + s
    limit = asyncio.Semaphore(3)
    public = {"/api/auth/" + k for k in ("login", "register", "status")}

    async def audit(db, req, action, target=None):
        await sql(db, "INSERT INTO ws_event(s,actor,action,target) VALUES(:s,:u,:a,:t)",
                  s=s,u=getattr(req.state,"uid",None),a=action,t=str(target) if target else None)

    async def guard(req):
        path = req.url.path
        if req.method=="POST":
            cap=50*M if path.startswith("/api/uploads/") else 6*M if path=="/api/state" else 512*1024
            length=req.headers.get("content-length","")
            require(length.isdecimal() and len(length)<12 and int(length)<=cap,413)
        if not path.startswith("/api/") or path in public:
            return
        async with engine.connect() as db:
            row = (await sql(db, """SELECT u.id,u.role,u.name,c.flags,c.rev FROM ws_session t
                JOIN ws_user u ON u.id=t.uid JOIN ws_config c ON c.s=t.s
                WHERE t.s=:s AND t.token=:t AND t.expires>now() AND u.enabled""",
                s=s,t=digest(req.cookies.get(cookie,"")))).first()
        require(row,401)
        req.state.uid,req.state.role,req.state.name,flags,req.state.rev = row
        require(req.headers.get("x-workspace-user",str(req.state.uid))==str(req.state.uid),401)
        req.state.flags = options(flags)
        if path.startswith("/api/admin/"):
            permit(req,"admin")
        if path.startswith("/api/feedback/"):
            permit(req,"viewer","feedback")

    @app.get("/api/auth/status")
    async def status():
        async with engine.connect() as db:
            row=(await sql(db,"SELECT bootstrap IS NOT NULL,flags FROM ws_config WHERE s=:s",s=s)).one()
            return dict(setup=row[0],mode=signup_mode(row.flags), registration=options(row.flags)["registration"], demo=s=="b11-demo")

    @app.get("/api/auth/me")
    async def me(req:Request):
        a=req.state
        return dict(name=a.name,role=a.role,id=a.uid,flags=a.flags,rev=a.rev)

    @app.post("/api/auth/register")
    @app.post("/api/auth/login")
    async def login(req:Request, body:dict, response:Response):
        name=str(body.get("name","")).strip().casefold()
        password=body.get("password")
        require(re.fullmatch(r"[\w.-]{2,40}",name) and isinstance(password,str) and 12<=len(password)<=128,422)
        register=req.url.path.endswith("register")
        async with engine.begin() as db:
            await sql(db,"SELECT pg_advisory_xact_lock(hashtext(:s))",s=s+"login")
            count=(await sql(db,"""SELECT count(*) FROM ws_event WHERE s=:s AND action='attempt'
                AND created>now()-interval '5 minutes' AND target=:n""",s=s,n=digest(name))).scalar()
            require(count<10,429)
            await audit(db,req,"attempt",digest(name))
        async with limit,engine.begin() as db:
            if register:
                cfg=(await sql(db,"SELECT * FROM ws_config WHERE s=:s FOR UPDATE",s=s)).one()
                token=digest(str(body.get("token","")))
                pending=False
                if cfg.bootstrap and secrets.compare_digest(token,cfg.bootstrap):
                    require(not (await sql(db,"SELECT 1 FROM ws_user WHERE s=:s",s=s)).first())
                    await sql(db,"UPDATE ws_config SET bootstrap=NULL WHERE s=:s",s=s)
                    role="admin"
                elif not body.get("token"):
                    mode=signup_mode(cfg.flags)
                    require(not cfg.bootstrap and mode in ("open","review"))
                    require((await sql(db,"SELECT 1 FROM ws_user WHERE s=:s AND role='admin' AND enabled",s=s)).first())
                    pending=mode=="review"
                    role="viewer"
                else:
                    require(not cfg.bootstrap and options(cfg.flags)["registration"])
                    role=(await sql(db,"""DELETE FROM ws_invite WHERE s=:s AND token=:t AND expires>now()
                        AND issuer IN (SELECT id FROM ws_user WHERE enabled AND role='admin' AND s=:s)
                        RETURNING role""",s=s,t=token)).scalar()
                    require(role)
                uid=(await sql(db,"""INSERT INTO ws_user(id,s,name,role,secret)
                    VALUES(:id,:s,:n,:r,:p) ON CONFLICT DO NOTHING RETURNING id""",id=uuid4(),s=s,n=name,r=role,
                    p=await asyncio.to_thread(encode,password))).scalar()
                require(uid,409)
                if pending:
                    await sql(db,"UPDATE ws_user SET enabled=false WHERE id=:id",id=uid)
                    req.state.uid=uid
                    await audit(db,req,"pending")
                    return {"pending":True}
            else:
                u=(await sql(db,"SELECT * FROM ws_user WHERE s=:s AND name=:n FOR UPDATE",s=s,n=name)).first()
                good=await asyncio.to_thread(matches,password,u.secret if u else "00"*16+".")
                require(good and u and u.enabled,401)
                uid=u.id
            raw=secrets.token_urlsafe(32)
            await sql(db,"DELETE FROM ws_session WHERE s=:s AND expires<=now()",s=s)
            await sql(db,"INSERT INTO ws_session VALUES(:t,:s,:u,now()+interval '8 hours')",s=s,t=digest(raw),u=uid)
            req.state.uid=uid
            await audit(db,req,"register" if register else "login")
        response.set_cookie(cookie,raw,httponly=True,samesite="strict",max_age=28800,secure=req.url.scheme=="https")
        return {"ok":True}

    @app.post("/api/auth/logout")
    async def logout(req:Request,response:Response):
        async with engine.begin() as db:
            await sql(db,"DELETE FROM ws_session WHERE s=:s AND token=:t",s=s,t=digest(req.cookies[cookie]))
            await audit(db,req,"logout")
        response.delete_cookie(cookie)
        return {}

    @app.post("/api/auth/password")
    async def password(req:Request,body:dict):
        uid=req.state.uid
        new=body.get("password")
        require(isinstance(new,str) and 12<=len(new)<=128,422)
        async with limit,engine.begin() as db:
            old=(await sql(db,"SELECT secret FROM ws_user WHERE id=:u FOR UPDATE",u=uid)).scalar_one()
            require(await asyncio.to_thread(matches,str(body.get("old","")),old))
            await sql(db,"UPDATE ws_user SET secret=:p WHERE id=:u",p=await asyncio.to_thread(encode,new),u=uid)
            await sql(db,"DELETE FROM ws_session WHERE uid=:u",u=uid)
            await audit(db,req,"password")
        return {}

    @app.get("/api/state")
    async def personal(req:Request):
        async with engine.connect() as db:
            data,rev=(await sql(db,"SELECT data,revision FROM ws_user WHERE id=:u",u=req.state.uid)).one()
            return dict(data=data if req.state.flags["history"] else [[],data[1]],rev=rev)

    @app.post("/api/state")
    async def save(req:Request,body:dict):
        data=body.get("data")
        require(str(req.state.uid)==body.get("id") and isinstance(data,list) and len(data)==2 and
                all(isinstance(part,list) for part in data),422)
        payload=json.dumps(data,ensure_ascii=False)
        require(len(payload.encode())<=5*M,413)
        async with engine.begin() as db:
            rev=(await sql(db,"""UPDATE ws_user SET data=CASE WHEN :history THEN CAST(:p AS jsonb)
                ELSE jsonb_set(data,'{1}',CAST(:p AS jsonb)->1) END,revision=revision+1
                WHERE id=:u AND revision=:rev RETURNING revision""",u=req.state.uid,rev=body.get("rev"),
                history=req.state.flags["history"],p=payload)).scalar()
            require(rev,409)
            return dict(rev=rev)

    @app.get("/api/admin/users")
    async def users():
        async with engine.connect() as db:
            return (await sql(db,"SELECT id,name,role,enabled FROM ws_user WHERE s=:s ORDER BY name",s=s)).mappings().all()

    @app.post("/api/admin/invite")
    async def invite(req:Request,body:dict):
        permit(req,"admin","registration")
        role=body.get("role")
        require(role in ROLES[:2],422)
        raw=secrets.token_urlsafe(32)
        async with engine.begin() as db:
            await sql(db,"INSERT INTO ws_invite VALUES(:t,:s,:u,:r,now()+interval '24 hours')",
                      s=s,t=digest(raw),u=req.state.uid,r=role)
            await audit(db,req,"invite",role)
        return dict(token=raw)

    @app.post("/api/admin/users/{uid}")
    async def modify(uid:UUID,req:Request,body:dict):
        role=body.get("role")
        enabled=body.get("enabled")
        require(uid!=req.state.uid and role in ROLES and type(enabled)==bool,422)
        async with engine.begin() as db:
            await sql(db,"SELECT s FROM ws_config WHERE s=:s FOR UPDATE",s=s)
            require((await sql(db,"SELECT 1 FROM ws_user WHERE id=:u AND enabled AND role='admin'",u=req.state.uid)).first())
            require((await sql(db,"UPDATE ws_user SET enabled=:e,role=:r WHERE id=:u AND s=:s RETURNING id",
                               u=uid,s=s,e=enabled,r=role)).first(),404)
            await sql(db,"DELETE FROM ws_session WHERE uid=:u",u=uid)
            await sql(db,"DELETE FROM ws_invite WHERE issuer=:u",u=uid)
            await audit(db,req,"user:"+role+":"+str(enabled),uid)
        return {}

    @app.post("/api/admin/flags")
    async def flags(req:Request,body:dict):
        values=body.get("flags")
        require(isinstance(values,dict) and values.keys()==DEFAULT.keys() and all(type(v)==bool for v in values.values()),422)
        async with engine.begin() as db:
            rev=(await sql(db,"""UPDATE ws_config SET flags=CAST(:f AS jsonb),rev=rev+1
                WHERE s=:s AND rev=:v RETURNING rev""",s=s,v=body.get("rev"),f=json.dumps(values))).scalar()
            require(rev,409)
            for k,v in values.items():
                if v!=req.state.flags[k]:
                    await audit(db,req,"flag:"+k+":"+str(v))
        return dict(rev=rev)

    @app.get("/api/admin/audit")
    async def events():
        async with engine.connect() as db:
            return (await sql(db,"""SELECT created,name,action,target FROM ws_event e LEFT JOIN ws_user u ON u.id=e.actor
                WHERE e.s=:s AND action!='attempt' ORDER BY created DESC LIMIT 100""",s=s)).mappings().all()

    from app.intake import routes
    routes(app,engine,s,storage,audit)
    return guard
