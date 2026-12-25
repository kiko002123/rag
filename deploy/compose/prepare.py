from pathlib import Path
import os,secrets,hashlib
os.umask(0o077)
p=Path(".env")
values=dict(line.split("=",1) for line in p.read_text().splitlines() if line and not line.startswith("#"))
if not all(values.get(k) for k in ("AI_API_KEY","EMBEDDING_API_KEY","RAG_EMBEDDING_BASE_URL")):
    raise SystemExit("请先填写模型配置")
if "PG_ADMIN" not in values:
    if Path("bootstrap.sql").exists():raise SystemExit("请找回原配置")
    new={k:secrets.token_hex(24) for k in ["PG_ADMIN","APP_PASS","OBJECT_PASS"]}
    new["OBJECT_USER"]="zhixu"+secrets.token_hex(6)
    values.update(new)
    with p.open("a") as f:
        for k,v in new.items():print("\n"+k+"="+v,file=f)
    token=secrets.token_urlsafe(32)
    Path("setup.url").write_text("http://127.0.0.1:"+values['PORT']+"/#/setup/"+token+"\n")
    Path("bootstrap.sql").write_text("UPDATE ws_config SET bootstrap='"+hashlib.sha256(token.encode()).hexdigest()+"' WHERE s='b11-demo';\n")
os.chmod("bootstrap.sql",0o644)
os.chmod(p,0o600)
Path("private").mkdir(exist_ok=True)
Path("private/pgpass").write_text(values["APP_PASS"])
settings={k:v for k,v in values.items() if k.startswith(("AI_","EMBEDDING_","RAG_EMBEDDING_"))}
settings.update(MINIO_ENDPOINT="http://objects:9000",MINIO_BUCKET="zhixu",MINIO_ACCESS_KEY=values["OBJECT_USER"],MINIO_SECRET_KEY=values["OBJECT_PASS"])
Path("private/settings").write_text("".join(k+"="+v+"\n" for k,v in settings.items()))
