"""Build a separate Markdown reading projection from policy-checked blocks."""
from collections import defaultdict
import re
from src.kb.enrich import PRIVILEGED_REPLY

COMMAND = re.compile(r"^(?:[$#] )?(?:docker(?:-compose)?|kubectl|systemctl|firewall-cmd|curl|ls|grep|tail|nginx|ps|netstat|ss|ping|journalctl|cat|chmod|java|npm|pip|python3?|mysql|redis-cli)\s+\S",re.I)
SQL = re.compile(r"^(select|with|show|explain|describe)\s+",re.I)


def table(lines):
    if not lines[0].startswith("表头｜"):
        return "\n".join(lines)
    head = lines[0].split("｜")[1:]
    if len(head)==1:
        return "\n\n".join([head[0]]+[r.removeprefix(head[0]+"：") for r in lines[1:]])
    def row(values):
        return "| " + " | ".join(v.replace("|",r"\|") for v in values)+" |"
    rows=[row(head), row(["---"]*len(head))]
    for item in lines[1:]:
        fields=dict(field.split("：",1) for field in item.split("｜") if "：" in field)
        if len(set(head))!=len(head) or not set(fields).issubset(head):
            return "\n\n".join(x.removeprefix("表头｜") for x in lines)
        rows.append(row([fields.get(h,"") for h in head]))
    return "\n".join(rows)


def render(blocks, headings, images, fmt, *, merge=True):
    by_pos=defaultdict(list)
    for block in blocks:
        by_pos[block.position].append(block)
    parts=[]
    def add(pos,body,kind="text",level=0):
        if not body.strip():
            return
        if merge and parts and kind=="restricted" and parts[-1]["kind"]==kind:
            parts[-1]["end"]=pos
            return
        parts.append(dict(position=pos,end=pos,md=body.strip(),kind=kind,level=level))
    titles=defaultdict(list)
    for key,(pos,name) in headings.items():
        titles[pos].append((min(6,len(key)+1),name))
    for pos in sorted(set(by_pos)|set(images)|set(titles)):
        for level,name in titles[pos]:
            add(pos,"#"*level+" "+name,"heading",level)
        lines=[]
        for block in by_pos[pos]:
            if block.text==PRIVILEGED_REPLY:
                add(pos,"> "+PRIVILEGED_REPLY,"restricted")
            elif block.kind=="ocr":
                add(pos,"> 图片识别 · 请以原图为准\n> "+block.text.replace("\n","\n> "),"ocr")
            elif block.kind=="table_row" and fmt!="md":
                lines.append(block.text)
            else:
                value=block.text
                if fmt!="md" and block.kind=="list" and not re.match(r"^([-*+]|\d+[.)])\s",value):
                    value="- "+value
                if fmt=="md" and parts and parts[-1]["kind"]=="text":
                    parts[-1]["md"]+=("\n\n" if pos>parts[-1]["end"]+1 else "\n")+value
                    parts[-1]["end"]=pos
                else:
                    add(pos,value)
        if lines:
            add(pos,table(lines),"table")
        for key in images.get(pos,[]):
            add(pos,f"![原文插图](asset:{key})","image")
    # Metadata tables can be removed during admission. Do not leave empty navigation nodes.
    kept=[]
    for part in reversed(parts):
        if part["kind"]=="heading" and (not kept or
                kept[-1]["kind"]=="heading" and kept[-1]["level"]<=part["level"]):
            continue
        kept.append(part)
    parts=kept[::-1]
    for part in parts:
        body=part["md"]
        if fmt!="md" and (SQL.match(body) or COMMAND.match(body)) and "\n\n" not in body:
            fence="~"*max(3,1+max(map(len,re.findall("~+",body)),default=0))
            part["md"]=f"{fence}{'sql' if SQL.match(body) else 'bash'}\n{body}\n{fence}"
            part["kind"]="code"
    return "\n\n".join(p["md"] for p in parts),parts


def projection(d,raw,parsed,paths):
    from pathlib import Path
    from src.kb.parsing.redaction import BusinessRedaction
    if raw.content_hash != d.content_hash or not d.eligible or d.report.get("release_status") != "published":
        raise ValueError("ineligible reading version")
    flags={i["digest"]:i.get("ocr_status","pending") for i in d.report.get("image_status",{}).get("review_items",[]) if "digest" in i}
    files={"source":{"path":paths["source"],"allowed":not d.quarantined and not d.report.get("image_status",{}).get("unresolved") and not d.report.get("sensitive_categories") and not set(flags.values())&{"sensitive","high_risk"}}}
    images=defaultdict(list)
    for im in parsed.images:
        allowed=(flags.get(im.digest)!="sensitive" if isinstance(getattr(d,"edition_redaction",None),BusinessRedaction) else flags.get(im.digest) not in {"sensitive","high_risk","pending","document_limit","failed","error"}) and im.mime in ("image/png","image/jpeg","image/gif","image/webp")
        files[im.digest]=dict(path=paths[im.digest],mime=im.mime,allowed=allowed)
        images[im.position].append(im.digest)

    fmt=Path(raw.filename).suffix[1:].lower()
    md,parts=render(d.reading_blocks,d.reading_headings,images,fmt)
    if not md:raise ValueError()
    from src.kb.edition import build
    if getattr(d,"blocks",None):
        d.edition=build(parsed.blocks,d.reading_blocks,d.reading_headings,images,
                        getattr(parsed,"reading_tables",{}),fmt,d.blocks[0].metadata["title"],d.edition_redaction)
    return md,parts,fmt,files


async def save_reading(db,doc,v,reading):
    import json
    from sqlalchemy import text
    md,parts,fmt,files=reading
    await db.execute(text("""insert into kb_reading(document_id,version,markdown,segments,format,attachments)
       values(:id,:v,:md,cast(:parts as jsonb),:fmt,cast(:files as jsonb))
       on conflict(document_id,version) do update set markdown=excluded.markdown,segments=excluded.segments,
       format=excluded.format,attachments=excluded.attachments,updated_at=now()
       where (kb_reading.markdown,kb_reading.segments,kb_reading.attachments,kb_reading.format)
          is distinct from (excluded.markdown,excluded.segments,excluded.attachments,excluded.format)"""),
       dict(id=doc,v=v,md=md,fmt=fmt,parts=json.dumps(parts),files=json.dumps(files)))
