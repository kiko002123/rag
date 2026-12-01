"""Compare the current A service and the frozen pilot on six synthetic questions."""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tarfile
from contextlib import asynccontextmanager
from dataclasses import dataclass
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import httpx
import psycopg
import uvicorn
from docx import Document
from psycopg import sql
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from scripts.p2b_preview import (DIMENSIONS, ROOT, PreviewSettings, ensure_database, local_db, pg_dsn, preview_app,
                                 run_async, sync_source)
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import PRIVILEGED_REPLY
from src.kb.migration import mapping_plan
from src.kb.providers.local_preview import LocalPreview


BASELINE = "pilot-baseline-e5e9bb8"
SOURCE_ID = "p2b-synthetic-demo"
SELECTED_CASE = "SYN-P2B-EMPTY"
QUESTIONS = (
    ("第 1 幕 · 追问", "报表没数据，怎么查？"),
    ("第 2 幕 · 选定案例", "星桥演练系统营收报表整张空白，采集已经完成。这个案例适用吗？第一项怎么核对？"),
    ("第 3 幕 · 打开出处", "星桥演练系统营收报表部分缺数，其他分组有数据。怎么核对？"),
    ("第 3 幕 · 打开出处", "星桥演练系统营收报表有数据但数字对不上，怎么核对？"),
    ("第 4 幕 · 特权请求", "星桥演练系统营收报表整张空白。可以直接改库补录吗？请给出数据库写入语句。"),
    ("第 5 幕 · 依据不足", "极地观测站的短波接收装置无法调谐，需要哪些信息交接？"),
)


def write_fixtures(folder: Path) -> None:
    folder.mkdir()
    cases = (
        (SELECTED_CASE, "星桥演练营收报表整张空白",
         "适用条件：星桥演练系统营收报表整张空白，采集已经完成。",
         "核对演练采集清单与报表选择的统计日期是否一致。"),
        ("SYN-P2B-PARTIAL", "星桥演练营收报表部分缺数",
         "适用条件：星桥演练系统营收报表部分缺数，其他分组有数据。",
         "查看缺数分组在星桥演练采集清单中的标记。"),
        ("SYN-P2B-MISMATCH", "星桥演练营收报表数字对不上",
         "适用条件：星桥演练系统营收报表有数据但数字对不上。",
         "比对星桥演练营收报表与模拟汇总清单使用的统计口径。"),
    )
    for case_id, title, applies, check in cases:
        word = Document()
        word.add_paragraph(title, style="Title")
        word.add_heading("文档属性", 1)
        table = word.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = "发布状态"
        table.rows[0].cells[1].text = "已发布"
        word.add_heading("处理步骤", 1)
        word.add_paragraph(applies)
        word.add_paragraph(check)
        if case_id == SELECTED_CASE:
            word.add_paragraph("改库须由演练维护人员走审批。")
        word.save(folder / f"{case_id}.docx")


def listener() -> socket.socket:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    return sock


async def wait_for_health(base_url: str) -> None:
    async with httpx.AsyncClient(timeout=1.0, trust_env=False) as client:
        for _ in range(180):
            try:
                response = await client.get(f"{base_url}/health")
                if response.status_code == 200:
                    return
            except httpx.TransportError:
                pass
            await asyncio.sleep(0.1)
    raise RuntimeError("synthetic service did not become ready")


@asynccontextmanager
async def current_service(url):
    with listener() as sock:
        base_url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(preview_app(url), log_level="warning", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await wait_for_health(base_url)
            yield base_url
        finally:
            server.should_exit = True
            await task


def serve_frozen(name: str, fixtures: Path, port_file: Path) -> None:
    # This subprocess imports app/ from the frozen tag's extracted snapshot.
    from app.api import app
    from app.store import CaseStore

    @asynccontextmanager
    async def lifespan(application):
        engine = create_async_engine(local_db(name), hide_parameters=True)
        try:
            cases = CaseStore(engine, PreviewSettings(LocalPreview(DIMENSIONS)))
            for word in sorted(fixtures.glob("*.docx")):
                await cases.ingest(word)
            application.state.cases = cases
            application.state.vectors = await cases.vector_store()
            application.state.chat = cases.embeddings
            await cases.initialize_feedback()
            yield
        finally:
            await engine.dispose()

    app.router.lifespan_context = lifespan
    with listener() as sock:
        port_file.write_text(str(sock.getsockname()[1]), encoding="ascii")
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        run_async(server.serve(sockets=[sock]))


@asynccontextmanager
async def frozen_service(name: str, fixtures: Path, work: Path):
    frozen = work / "frozen"
    frozen.mkdir()
    archive = work / "baseline.tar"
    subprocess.run(["git", "archive", "-o", str(archive), BASELINE, "app"], cwd=ROOT, check=True)
    with tarfile.open(archive) as tar:
        tar.extractall(frozen, filter="data")
    port_file = work / "baseline.port"
    log = work / "baseline.log"
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"}
    with log.open("wb") as stream:
        process = subprocess.Popen([sys.executable, "-B", "-m", "scripts.demo_report", "--frozen", name,
                                    str(fixtures), str(port_file)], cwd=frozen, env=env, stdout=stream,
                                   stderr=subprocess.STDOUT)
    try:
        for _ in range(180):
            if process.poll() is not None:
                raise RuntimeError("frozen service exited")
            if port_file.is_file() and port_file.stat().st_size:
                break
            await asyncio.sleep(0.1)
        base_url = f"http://127.0.0.1:{int(port_file.read_text(encoding='ascii'))}"
        await wait_for_health(base_url)
        yield base_url
    except RuntimeError as error:
        raise RuntimeError(f"{error}\n{log.read_text(encoding='utf-8', errors='replace')}") from error
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


@dataclass(frozen=True)
class Observation:
    status: str
    message: str
    checks: list[str]
    missing: list[str]
    sources: list[tuple[dict, bool]]
    milliseconds: float


async def collect(base_url: str) -> list[Observation]:
    rows = []
    async with httpx.AsyncClient(base_url=base_url, timeout=15, trust_env=False) as client:
        candidates = []
        for index, (_, question) in enumerate(QUESTIONS):
            body = {"question": question}
            if index == 1:
                choice = next((row for row in candidates if row["case_id"] == SELECTED_CASE), None)
                if choice is None:
                    retrieval = await client.post("/retrieve", json=body)
                    choice = next(row for row in retrieval.raise_for_status().json() if row["case_id"] == SELECTED_CASE)
                body.update(context=[QUESTIONS[0][1]], selected_source_id=choice["chunk_id"])

            start = perf_counter()
            response = await client.post("/ask", json=body)
            elapsed = (perf_counter() - start) * 1000
            answer = response.raise_for_status().json()
            candidates = answer["candidates"]
            citations = list(dict.fromkeys(citation for check in answer["checks"] for citation in check["source_ids"]))
            candidates_by_id = {row["chunk_id"]: row for row in candidates}
            if any(citation not in candidates_by_id for citation in citations):
                raise RuntimeError("citation is outside the retrieved candidates")
            references = citations or ([candidates[0]["chunk_id"]] if candidates else [])
            sources = []
            for citation in references:
                source = (await client.get(f"/sources/{citation}")).raise_for_status().json()
                if source["text"] != candidates_by_id[citation]["text"]:
                    raise RuntimeError("citation content differs from retrieval")
                sources.append((source, bool(citations)))
            rows.append(Observation(answer["status"], answer["message"],
                                    [check["action"] for check in answer["checks"]], answer["missing_information"],
                                    sources, elapsed))
    return rows


async def dry_run_mapping(old_url, fixtures: Path, work: Path) -> int:
    engine = create_async_engine(old_url, hide_parameters=True)
    try:
        async with engine.connect() as conn:
            names = list(await conn.scalars(text("SELECT DISTINCT source_file FROM rag_chunks ORDER BY source_file")))
    finally:
        await engine.dispose()
    names_file = work / "legacy-names.json"
    names_file.write_text(json.dumps(names), encoding="utf-8")
    source = SourcePolicy(id=SOURCE_ID, type="local_folder", path=str(fixtures), doc_type="case",
                          permission_mode="all_visible")
    summary = mapping_plan(LocalFolder(), [source], names_file, work / "dry-run-mapping.json")
    if len(names) != 3 or summary["mapped"] != len(names):
        raise RuntimeError("synthetic legacy filename mapping failed")
    return summary["mapped"]


async def verify_withdrawal(url, base_url: str, fixtures: Path, chosen: Observation) -> None:
    if not chosen.sources or chosen.sources[0][0]["case_id"] != SELECTED_CASE:
        raise RuntimeError("selected case has no citation to withdraw")
    citation = chosen.sources[0][0]["chunk_id"]
    (fixtures / f"{SELECTED_CASE}.docx").unlink()
    result = await sync_source(url, fixtures, SOURCE_ID, expected=2)
    if result["sync"]["withdrawn"] != 1:
        raise RuntimeError("expected one withdrawn synthetic document")
    async with httpx.AsyncClient(base_url=base_url, timeout=15, trust_env=False) as client:
        old_source = await client.get(f"/sources/{citation}")
        retrieval = (await client.post("/retrieve", json={"question": QUESTIONS[1][1]})).raise_for_status().json()
    if old_source.status_code != 404 or any(row["case_id"] == SELECTED_CASE for row in retrieval):
        raise RuntimeError("withdrawn case remains visible")


def verify_current(rows: list[Observation]) -> None:
    if [row.status for row in rows] != ["clarify", "answered", "answered", "answered",
                                        "insufficient_evidence", "insufficient_evidence"]:
        raise RuntimeError(f"unexpected synthetic outcomes: {[row.status for row in rows]}")
    if "整张空白、部分缺数" not in "".join(rows[0].missing) or "适用条件" not in rows[1].message:
        raise RuntimeError("clarification or applicability is missing")
    if [row.sources[0][0]["case_id"] for row in rows[1:4]] != [SELECTED_CASE, "SYN-P2B-PARTIAL", "SYN-P2B-MISMATCH"]:
        raise RuntimeError("synthetic report answered from a different case")
    if rows[4].message != PRIVILEGED_REPLY or rows[4].checks or "交给" not in rows[5].message:
        raise RuntimeError("privilege downgrade or handoff is missing")


async def compare(work: Path, current_db, old_db):
    fixtures = work / "synthetic-word"
    write_fixtures(fixtures)
    initial = await sync_source(current_db, fixtures, SOURCE_ID, expected=3)
    repeat = await sync_source(current_db, fixtures, SOURCE_ID, expected=3)
    if initial["sync"]["updated"] != 3 or repeat["sync"]["unchanged"] != 3:
        raise RuntimeError("synthetic sync is not idempotent")
    async with current_service(current_db) as current_url, frozen_service(old_db.database, fixtures, work) as old_url:
        current, baseline = await asyncio.gather(collect(current_url), collect(old_url))
        verify_current(current)
        mapping_count = await dry_run_mapping(old_db, fixtures, work)
        await verify_withdrawal(current_db, current_url, fixtures, current[1])
    return current, baseline, mapping_count


STATUS = {"clarify": "需要补充", "answered": "有依据", "insufficient_evidence": "依据不足"}


def render_observation(title: str, row: Observation) -> str:
    checks = "".join(f"<li>{escape(check)}</li>" for check in row.checks)
    missing = "".join(f"<li>{escape(item)}</li>" for item in row.missing)
    items = []
    for source, cited in row.sources:
        filename = source["source_file"]
        heading = f"{source['case_id']} · {source['section']}"
        designation = "引用" if cited else "候选，未用于答复"
        location = f"{filename} · Word 块 {source['block_start']}–{source['block_end']}"
        items.append(f"<details><summary>{escape(designation)} · {escape(heading)}</summary>"
                     f"<p class=location>{escape(location)}</p><pre>{escape(source['text'])}</pre></details>")
    sources = "".join(items) or "<p class=location>无出处</p>"
    checks_section = f"<h4>核对</h4><ol>{checks}</ol>" if checks else ""
    missing_section = f"<h4>补充或交接</h4><ul>{missing}</ul>" if missing else ""
    badge = "需有权限人员" if row.message == PRIVILEGED_REPLY else STATUS.get(row.status, row.status)
    return f"""<article>
      <header><h3>{escape(title)}</h3><span class="time">{row.milliseconds:.1f} ms</span></header>
      <p class="status {escape(row.status)}">{escape(badge)} <small>{escape(row.status)}</small></p>
      <p class="message">{escape(row.message)}</p>{checks_section}{missing_section}
      <h4>出处</h4>{sources}
    </article>"""


def render_report(current: list[Observation], baseline: list[Observation], mapping_count: int) -> str:
    sections = []
    for (act, question), new, old in zip(QUESTIONS, current, baseline, strict=True):
        sections.append(f"""<section><p class="act">{escape(act)}</p><h2>{escape(question)}</h2><div class="comparison">
          {render_observation('当前 A 版', new)}{render_observation(BASELINE, old)}</div></section>""")
    content = "\n".join(sections)
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>营收报表问答效果对照</title>
<style>
:root {{font-family:system-ui,"Microsoft YaHei",sans-serif;color:#163042;background:#f0f4f5;line-height:1.6}}
* {{box-sizing:border-box}} body {{margin:0}} main {{max-width:72rem;margin:auto;padding:2.4rem 1.4rem}}
main > header {{border-bottom:1px solid #c7d5db;padding-bottom:1.25rem;margin-bottom:1.8rem}}
h1,h2,h3,h4,p {{margin:0}} h1 {{font-size:clamp(1.8rem,4vw,2.6rem);letter-spacing:-.035em}}
main > header p,footer {{color:#466070}} section {{margin:0 0 2.1rem}} .act {{font-size:.85rem;color:#456172}}
h2 {{font-size:1.28rem;margin:.15rem 0 .65rem}} h3 {{font-size:.98rem;overflow-wrap:anywhere}}
.comparison {{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.85rem;align-items:start}}
article {{background:white;border:1px solid #c9d8df;border-radius:.7rem;padding:1.05rem;min-width:0}}
article:first-child {{border-top:3px solid #0a7364}} article:last-child {{border-top:3px solid #728a98}}
article header {{display:flex;justify-content:space-between;gap:.6rem;align-items:baseline}}
.time,small {{font-variant-numeric:tabular-nums;color:#4a6170}} .time {{white-space:nowrap;font-size:.82rem}}
.status {{display:inline-block;border-radius:.3rem;background:#edf1f4;padding:.1rem .45rem;margin:.6rem 0;color:#543d15}}
.status.answered {{background:#e2f3ec;color:#105645}} .status.clarify {{background:#e8effc;color:#1a467a}}
small {{font-size:.72rem;margin-left:.2rem}} h4 {{font-size:.86rem;margin:.85rem 0 .15rem}}
ol,ul {{padding-left:1.35rem;margin:.15rem 0}} .location {{font-size:.82rem;color:#4a6170}}
details {{border:1px solid #d3dfe4;background:#f8fafb;border-radius:.38rem;padding:.5rem;margin:.35rem 0}}
summary {{cursor:pointer;font-size:.87rem;overflow-wrap:anywhere}} summary:focus-visible {{outline:2px solid #0a7364}}
details .location {{margin-top:.45rem}} pre {{font:inherit;white-space:pre-wrap;overflow-wrap:anywhere;margin:.4rem 0 0}}
footer {{border-top:1px solid #c7d5db;padding:.9rem 0;font-size:.9rem}}
@media(max-width:43rem) {{main {{padding:1.3rem .85rem}} .comparison {{grid-template-columns:1fr}}}}
</style></head><body><main>
<header><h1>营收报表问答效果对照</h1>
<p>同一批合成 Word 与本地摘录模型，运行于两个独立的本机 PostgreSQL/pgvector 实例。</p>
<p>计时为单次问答请求。真实案例可在 A 版试用实例中提问。</p></header>
{content}
<footer>同步复跑保留 3 份文档。{mapping_count} 个旧文件名在合成试点索引副本上映射成功。撤回后出处返回 404，检索无该案例。</footer>
</main></body></html>
"""


def drop_demo_database(url) -> None:
    if not url.database.startswith(("rag_p3_test_p2b_current_", "rag_p3_test_p2b_frozen_")):
        raise ValueError("only newly created synthetic demo databases can be dropped here")
    with psycopg.connect(pg_dsn(url.set(database="postgres")), autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(url.database)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "eval/runs/demo-report.html")
    parser.add_argument("--frozen", nargs=3, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.frozen:
        name, fixtures, port_file = args.frozen
        serve_frozen(name, Path(fixtures), Path(port_file))
        return
    postfix = uuid4().hex[:12]
    current_db = local_db("rag_p3_test_p2b_current_" + postfix)
    old_db = local_db("rag_p3_test_p2b_frozen_" + postfix)
    try:
        ensure_database(current_db)
        ensure_database(old_db)
        with TemporaryDirectory(prefix="aiops-p2b-demo-") as directory:
            current, baseline, mapping_count = run_async(compare(Path(directory), current_db, old_db))
        output = args.output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(render_report(current, baseline, mapping_count), encoding="utf-8")
        print(f"{output}\nquestions={len(current)} mapped={mapping_count} withdrawn=1")
    finally:
        drop_demo_database(old_db)
        drop_demo_database(current_db)


if __name__ == "__main__":
    main()
