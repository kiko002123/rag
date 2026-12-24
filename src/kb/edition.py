"""Human-readable projection. Never use this projection to construct prompts."""
from collections import defaultdict
import re
from src.kb.reader import render
from src.kb.enrich import PRIVILEGED_REPLY
from src.kb.parsing.redaction import Redaction

VERSION=re.compile(r"^[（(]?\s*[vV]\d+(?:\.\d+)*\s*[）)]?$")
COVER=re.compile(r"^(?:\d{4}年\d+月(?:\d+日)?|[（(]?\s*[vV]\d+(?:\.\d+)*\s*[）)]?)$")
NOTICE=re.compile(r"仅限.{0,60}内部使用|内部资料|禁止外传|内部使用|机密文件")
MASK=Redaction.for_names([])


def grid(rows):
    rows=[r[:] for r in rows if any(r)]
    if not rows:
        return "",""
    n=max(map(len,rows))
    if n==1:
        return "","\n\n".join(r[0] for r in rows)
    caption=""
    if len(rows)>1 and len(set(rows[0]))==1:
        caption=rows.pop(0)[0]
    if n==2 and (re.search("发布说明|文档信息|文档属性",caption) or rows[0][0] in {"文档名称","文档标题","产品名称","文档编号"}):
        rows.insert(0,["字段","内容"])
    def line(values):
        return "| "+" | ".join(v.replace("|",r"\|").replace("\n"," ") for v in values+[""]*(n-len(values)))+" |"
    return caption,"\n".join([line(rows[0]),line(["---"]*n),*(line(row) for row in rows[1:])])


def build(raw,masked,headings,images,tables,fmt,title,redaction=None):
    mask=redaction or MASK
    _,parts=render(masked,headings,images,fmt,merge=False)
    original=defaultdict(list)
    approved=defaultdict(list)
    for b in raw:
        original[b.position].append(b)
    for b in masked:
        if b.kind!="ocr":
            approved[b.position].append(b)
    # Rejoin only rows with a one-to-one admitted counterpart. Never resurrect quarantine.
    expanded=[]
    seen=set()
    version=""
    for p in parts:
        pos=p["position"]
        if p["kind"] in {"table","restricted"} and pos in tables:
            if pos in seen:
                continue
            seen.add(pos)
            rows=tables[pos]
            allowed=approved[pos]
            if len(rows)!=len(allowed) or len(original[pos])!=len(allowed):
                expanded.append(dict(p,kind="omitted",md="",level=0))
                continue
            clean=[]
            risk=False
            for row,a in zip(rows,allowed):
                if any(mask.mask(cell)[1] for cell in row):
                    continue
                risk|=a.text==PRIVILEGED_REPLY
                clean.append(row)
            if not clean:
                continue
            label,md=grid(clean)
            if label and re.search("发布说明|文档属性|文档信息",label):
                for row in clean[1:]:
                    if len(row)==2 and row[0].strip("：:") in {"文档名称","文档标题"} and not risk:
                        title=row[1] or title
                    if len(row)==2 and VERSION.fullmatch(row[1]) and not risk:
                        version=row[1]
            kind="meta" if re.search("发布说明|文档属性|文档信息|修订记录|版本记录|修订历史",label) else "table"
            expanded.append(dict(p,level=0,kind=kind,md=md,label=label,protected=risk))
            continue
        if p["kind"]=="restricted":
            for k in range(pos,p["end"]+1):
                if k in tables:
                    if k!=pos:
                        expanded.append(dict(p,position=k,end=k,kind="omitted",md=""))
                    continue
                lines=original[k]
                if len(lines)!=1 or len(approved[k])!=1 or approved[k][0].text!=PRIVILEGED_REPLY:
                    continue
                text,hits=mask.mask(lines[0].text)
                if not hits and text.strip() and text!=PRIVILEGED_REPLY:
                    expanded.append(dict(p,position=k,end=k,md=text,protected=True))
            continue
        value=p["md"].lstrip("# ").strip()
        if pos<24 and COVER.fullmatch(value):
            if VERSION.fullmatch(value):
                version=value.strip("（）()")
            expanded.append(dict(p,kind="cover",md=value,level=0))
        elif len(value)<90 and NOTICE.search(value):
            expanded.append(dict(p,kind="notice",md=value,level=0))
        else:
            expanded.append(p)
    return dict(title=title,edition=version,segments=expanded)


def visible(edition,elevated):
    items=[]
    restricted=False
    for p in edition["segments"]:
        if p["kind"]=="omitted" or (p.get("protected") and not elevated):
            if not items or items[-1]["kind"]!="hidden":
                items.append(dict(position=p["position"],end=p["end"],kind="hidden",level=0,
                                  md="…"))
            else:
                items[-1]["end"]=p["end"]
            continue
        if p.get("protected"):
            restricted=True
        items.append(p)
    title=edition["title"]
    md=["# "+title]
    limited=any(p["kind"]=="hidden" for p in items)
    if limited:
        md.append("> 本文含受限段落，省略处以 … 标识。")
    if restricted:
        md.append("> 含受限操作记录，仅供授权阅读，请按所在单位的操作流程办理。")
    for p in items:
        if p.get("label"):
            md.append("## "+p["label"])
        md.append(p["md"])
    return dict(title=title,edition=edition["edition"],segments=items,markdown="\n\n".join(md),restricted=restricted,limited=limited)



async def persist(db,d,version):
    from sqlalchemy import text
    import json
    if not d.edition:
        raise ValueError("no edition")
    await db.execute(text("""INSERT INTO kb_edition(document_id,version,content_hash,payload)
        VALUES(:doc,:version,:digest,cast(:payload as jsonb))
        ON CONFLICT(document_id,version) DO UPDATE SET
        payload=excluded.payload,updated_at=now(),content_hash=excluded.content_hash
        WHERE kb_edition.payload IS DISTINCT FROM excluded.payload OR kb_edition.content_hash<>excluded.content_hash"""),
        dict(doc=d.ref.document_id,version=version,digest=d.content_hash,payload=json.dumps(d.edition)))
