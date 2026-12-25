"""Transactional publication for the normalized B1.1 database only."""
import json
import math
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import text

from src.kb.retrieval import index_signature, index_terms


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def publish(engine, source, documents, embeddings, model, archives, readings=None, *, incremental=False, finish=None):
    if source not in {"b11-synthetic", "b11-demo"} or engine.url.database != "aiops_rag":
        raise ValueError("database or corpus")
    accepted = [d for d in documents if d.eligible and d.report.get("release_status") == "published"]
    blocks = [b for d in accepted for b in d.blocks]
    if any(b.metadata.get("release_status") != "published" for b in blocks):
        raise ValueError("release status")
    records = [(d.ref.document_id, d.content_hash, d.parents, archives.get(d.ref.document_id, {}),
                d.report.get("image_status", {}).get("ocr_counts", {}),
                [(b.chunk_id,b.text,b.embedding_text,b.metadata) for b in d.blocks]) for d in accepted]
    digest = fingerprint([model, 512, index_signature(), sorted(records)])
    async with engine.begin() as conn:
        async def query(sql, **params):
            return await conn.execute(text(sql), params)

        scope = (await query("""SELECT current_database(),current_setting('aiops.source',true),
            obj_description('rag_chunks'::regclass,'pg_class')""")).one()
        if scope[:2] != ("aiops_rag", source) or not (scope[2] or "").startswith("B1.1/001 "):
            raise ValueError("unexpected scope")
        await query("SELECT pg_advisory_xact_lock(hashtextextended(:source,0))", source=source)
        async def persist_readings():
            if readings is None:
                return
            from src.kb.reader import save_reading
            for d in accepted:
                doc = d.ref.document_id
                v = (await query("""SELECT version FROM kb_document_version WHERE document_id=:id
                     AND content_hash=:h AND status='active'""",id=doc,h=d.content_hash)).scalar_one()
                await save_reading(conn,doc,v,readings[doc])
                from src.kb.edition import persist
                await persist(conn,d,v)

        old = (await query("""SELECT b.fingerprint FROM kb_embedding_index b JOIN kb_source s USING(source_id)
            WHERE b.source_id=:source AND active AND enabled""", source=source)).scalar()
        preserved = 0
        if incremental:
            if len(accepted)!=1 or not blocks or finish is None:
                raise ValueError("single accepted upload required")
            doc = records[0][0]
            if old and not (await query("""SELECT 1 FROM kb_embedding_index WHERE active AND source_id=:s
                    AND model=:m AND dimensions=512""",s=source,m=model)).first():
                raise ValueError("model mismatch")
            preserved = (await query("""SELECT count(*) FROM rag_chunks WHERE
                langchain_metadata->>'kb_document_id'<>:doc""",doc=doc)).scalar()
            digest = fingerprint(["upload", old, digest])
        elif (await query("SELECT to_regclass('public.ws_job')")).scalar() and (await query(
                "SELECT 1 FROM ws_job WHERE s=:s AND state='published' LIMIT 1",s=source)).first():
            raise ValueError("full replacement would discard uploads")
        if not incremental and old == digest and (await query("SELECT count(*) FROM rag_chunks")).scalar() == len(blocks):
            await persist_readings()
            return 0

        vectors = await embeddings.aembed_documents([b.embedding_text or b.text for b in blocks]) if blocks else []
        if len(vectors) != len(blocks) or any(len(v) != 512 or not any(v) or
                not all(math.isfinite(x) for x in v) for v in vectors):
            raise ValueError("vector shape")
        await query("""INSERT INTO kb_source(source_id,enabled) VALUES(:source,true)
            ON CONFLICT(source_id) DO UPDATE SET enabled=true,updated_at=now()""",source=source)
        batch = uuid4()
        await query("""INSERT INTO kb_embedding_index(batch_id,source_id,model,dimensions,fingerprint)
            VALUES(:batch,:source,:model,512,:digest)""",batch=batch,source=source,model=model,digest=digest)
        if incremental:
            await query("""INSERT INTO kb_embedding SELECT :b,e.chunk_ref,e.embedding
                FROM kb_embedding e JOIN kb_embedding_index i USING(batch_id)
                JOIN kb_chunk c ON c.id=e.chunk_ref
                WHERE i.active AND i.source_id=:s AND c.document_id<>:doc""",b=batch,s=source,doc=doc)
        else:
            await query("""UPDATE kb_document_version v SET status='withdrawn' FROM kb_document d
                WHERE v.document_id=d.document_id AND d.source_id=:source AND v.status='active'
                AND NOT (d.document_id=ANY(CAST(:ids AS text[])))""",source=source,ids=[r[0] for r in records])
        it = iter(vectors)
        for doc, content_hash, parents, paths, counts, parts in records:
            await query("""INSERT INTO kb_document(document_id,source_id) VALUES(:doc,:source)
                ON CONFLICT DO NOTHING""",doc=doc,source=source)
            if (await query("SELECT source_id FROM kb_document WHERE document_id=:doc",doc=doc)).scalar() != source:
                raise ValueError("conflicting document")
            previous = (await query("""SELECT version,content_hash,parents FROM kb_document_version
                WHERE document_id=:doc AND status='active'""", doc=doc)).first()
            meta = parts[0][3]
            existing = {}
            if previous and previous.content_hash == content_hash and previous.parents == parents:
                existing = {str(r.chunk_id):r for r in await query("""SELECT id,chunk_id,content,metadata
                    FROM kb_chunk WHERE document_id=:doc AND version=:v""",doc=doc,v=previous.version)}
            reuse = len(existing)==len(parts) and all(k in existing and existing[k].content==body and
                    existing[k].metadata==info for k,body,_,info in parts)
            if reuse:
                version = previous.version
            else:
                version = (await query("""SELECT coalesce(max(version),0)+1 FROM kb_document_version
                    WHERE document_id=:doc""",doc=doc)).scalar()
                await query("""UPDATE kb_document_version SET status='superseded'
                    WHERE document_id=:doc AND status='active'""",doc=doc)
                await query("""INSERT INTO kb_document_version
                    (document_id,version,title,doc_type,content_hash,status,parents)
                    VALUES(:doc,:v,:title,:kind,:hash,'active',CAST(:parents AS jsonb))""",
                    doc=doc,v=version,title=meta["title"],kind=meta["doc_type"],hash=content_hash,parents=json.dumps(parents))
            for key,(path,position) in paths.items():
                await query("""INSERT INTO kb_asset VALUES(:doc,:v,:k,:path,:pos)
                    ON CONFLICT(document_id,version,asset_key) DO UPDATE SET object_path=excluded.object_path,
                    position=excluded.position""",doc=doc,v=version,k=key,path=path,pos=position)
            await query("DELETE FROM kb_ocr_result WHERE document_id=:doc AND version=:v",doc=doc,v=version)
            for outcome,n in counts.items():
                await query("INSERT INTO kb_ocr_result VALUES(:doc,:v,:outcome,:n)",doc=doc,v=version,outcome=outcome,n=n)
            for key,body,enriched,info in parts:
                if reuse:
                    ref = existing[key].id
                else:
                    ref = (await query("""INSERT INTO kb_chunk
                        (chunk_id,document_id,version,content,section_kind,block_start,metadata)
                        VALUES(:key,:doc,:v,:body,:section,:start,CAST(:info AS jsonb)) RETURNING id""",
                        key=UUID(key),doc=doc,v=version,body=body,section=info["section_kind"],
                        start=info["block_start"],info=json.dumps(info))).scalar()
                words = index_terms(enriched or body)
                await query("""INSERT INTO kb_chunk_term VALUES(:ref,to_tsvector('simple',:words),CAST(:ids AS text[]))
                    ON CONFLICT(chunk_ref) DO UPDATE SET terms=excluded.terms,identifiers=excluded.identifiers""",
                    ref=ref,words=" ".join(words.tokens),ids=list(words.exact))
                await query("INSERT INTO kb_embedding VALUES(:batch,:ref,CAST(:vec AS vector))",
                            batch=batch,ref=ref,vec=json.dumps(next(it)))
        await query("UPDATE kb_embedding_index SET active=false WHERE active AND source_id=:s",s=source)
        await query("UPDATE kb_embedding_index SET active=true WHERE batch_id=:b",b=batch)
        if (await query("SELECT count(*) FROM rag_chunks")).scalar()!=preserved+len(blocks):
            raise ValueError("publication count")
        await query("INSERT INTO kb_sync_job(job_id,batch_id,documents,chunks) VALUES(:job,:b,:docs,:n)",
                    job=uuid4(),b=batch,docs=len(records),n=len(blocks))
        await persist_readings()
        if incremental:
            await finish(conn, version)
        return 1
