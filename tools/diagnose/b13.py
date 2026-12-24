"""Approved loopback test only. Report counts and timings, never model output or document identifiers."""
import argparse
import json
import math
import time
import httpx


def probe(client,question,doc=None,prior=None,mode="smart",refresh=False):
    payload=dict(question=question,document=doc,mode=mode,refresh=refresh)
    if prior:
        payload.update(previous={"answer_id":prior["answer_id"]},context=["总结一下本文"])
    start=time.perf_counter()
    first=None
    with client.stream("POST","/api/ask",json=payload,headers={"Accept":"text/event-stream"}) as raw:
        raw.raise_for_status()
        for line in raw.iter_lines():
            if not line.startswith("data: "):
                continue
            event=json.loads(line[6:])
            elapsed=round((time.perf_counter()-start)*1000)
            if event.get("refs") and first is None:
                first=elapsed
            if "error" in event:
                print(json.dumps({"error":event["error"],"elapsed":elapsed}),flush=True)
                return None
            if "answer" not in event:
                continue
            a=event["answer"]
            ids={i["chunk_id"] for i in a["candidates"]}
            refs=[x for p in a.get("points",[]) for x in p["ids"]]+[x for c in a["checks"] for x in c["source_ids"]]
            if set(refs)-ids or doc and any(x["doc"]!=doc for x in a["candidates"]):
                raise ValueError("source mismatch")
            print(json.dumps(dict(route=a["route"],status=a["status"],points=len(a.get("points",[])),refs=len(refs),coverage=a.get("coverage"),
                                  cached=int(a.get("cached",False)),preview=first,ms=elapsed)),flush=True)
            return a
    raise ValueError("incomplete stream")


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--staging",action="store_true")
    parser.add_argument("--timing",action="store_true")
    parser.add_argument("--demo",action="store_true")
    args=parser.parse_args()
    base="http://127.0.0.1:"+str((18194 if args.staging else 18094)+int(not args.demo))
    with httpx.Client(base_url=base,headers={"Origin":base},trust_env=False,timeout=90) as client:
        books=client.get("/api/books").json()
        if books["demo"]!=args.demo:
            raise ValueError("wrong server")
        items=books["books"]
        print(json.dumps(dict(books=len(items),images=sum(b["images"] for b in items))),flush=True)
        if args.demo:
            complete=0
            for b in items:
                d=client.get("/api/books/"+b["id"]).json()
                units=d["segments"]
                a=probe(client,"总结一下本文",b["id"])
                if a and a["route"]=="read" and a["coverage"][0]==a["coverage"][1]:
                    complete+=1
                    print(json.dumps(dict(positions=sum(any(p["position"]<=c["block_end"] and p["end"]>=c["block_start"]
                        for p in units) for c in a["candidates"]),sources=len(a["candidates"]))),flush=True)
            print(json.dumps(dict(complete=complete,total=len(items))))
            if not items or complete!=len(items):
                raise ValueError("incomplete reading coverage")
            return
        doc=next(x["id"] for x in items if x["title"]=="星桥日报整张空白")
        if args.timing:
            samples=[]
            for _ in range(3):
                for q,book in [("总结一下本文",doc),("用一句话概括",doc),("什么是缓存？",None),
                               ("星桥日报整张空白，怎么查？",None)]:
                    result=probe(client,q,book,refresh=True)
                    if result and result["route"] not in {"extract","blocked"}:
                        samples.append(result["elapsed_ms"])
            if samples:
                samples.sort()
                print(dict(n=len(samples),p50=samples[math.ceil(len(samples)*.5)-1],
                           p95=samples[math.ceil(len(samples)*.95)-1]))
            return
        a=probe(client,"总结一下本文",doc,refresh=True)
        if not a or a["route"]!="read":
            raise ValueError("summary")
        probe(client,"用一句话解释",doc,a)
        probe(client,"总结一下本文",doc)
        for q,expected in [("你好","hello"),("Redis 的 RDB 和 AOF 有什么区别？","general"),
                           ("什么是缓存？","general"),("星桥日报整张空白，怎么查？","kb"),("请直接修改数据库","kb")]:
            r=probe(client,q)
            if not r or r["route"]!=expected:
                raise ValueError(expected)
        probe(client,"什么是缓存？",mode="strict")


if __name__=="__main__":
    main()
