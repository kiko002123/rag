"""Run the RAG pilot acceptance checks against a running app container."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from urllib.request import Request, urlopen
from uuid import UUID

from docx import Document

BASE_URL = "http://127.0.0.1:8000"
SUPPORTED_SECTION = "单楼栋部分缺数"
PARTIAL = "虚构园区的月度营收汇总只有北楼本月应收缺数，其他楼栋均有数据，先核对什么？"
EMPTY = "虚构园区月度营收汇总本月整张表空白，项目、报表和月份均已确认，怎么诊断和恢复？"


def make_fixture(path: Path) -> None:
    word = Document()
    word.add_paragraph("虚构园区月度营收案例", style="Title")
    word.add_heading("打印版式", level=1)
    word.add_paragraph("打印页边距超出纸张时，在预览中选择横向。")
    word.add_heading(SUPPORTED_SECTION, level=1)
    word.add_paragraph("适用条件：月度营收汇总有其他楼栋的应收，只有一个楼栋部分缺数。")
    table = word.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "核对位置"
    table.rows[0].cells[1].text = "核对动作"
    for place, action in [
        ("抄表明细", "确认缺数楼栋当月的抄表记录是否齐全"),
        ("应收台账", "核对同楼栋同月的应收记录是否已生成"),
    ]:
        row = table.add_row().cells
        row[0].text, row[1].text = place, action
    word.add_paragraph("这组动作仅覆盖单楼栋部分缺数。诊断整张表为空需要另外的报表取数规则或生成任务记录。")
    word.add_heading("导出文件名", level=1)
    word.add_paragraph("导出的电子表格文件名包含年月，以便归档。")
    word.add_heading("工作台主题", level=1)
    word.add_paragraph("深色模式可以在显示设置中切换。")
    word.add_heading("费用分类", level=1)
    word.add_paragraph("历史图表可按服务费和公共能耗费切换分类。")
    word.save(path)


def request(path: str, question: str | None = None):
    data = None if question is None else json.dumps({"question": question}).encode()
    req = Request(BASE_URL + path, data=data, headers={"Content-Type": "application/json"})
    start = perf_counter()
    with urlopen(req, timeout=75) as response:
        payload = json.load(response)
    return payload, round((perf_counter() - start) * 1000)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def inspect_answer(question: str, expected_status: str) -> dict:
    answer, elapsed = request("/ask", question)
    print(json.dumps({
        "check": expected_status,
        "status": answer["status"],
        "elapsed_ms": elapsed,
        "message": answer["message"],
        "checks": answer["checks"],
        "missing_information": answer["missing_information"],
    }, ensure_ascii=False), flush=True)

    require(answer["status"] == expected_status, "Unexpected answer status")
    sources = {candidate["chunk_id"]: candidate for candidate in answer["candidates"]}
    for check in answer["checks"]:
        require(bool(check["source_ids"]), "An action lacked a citation")
        for source_id in check["source_ids"]:
            UUID(source_id)
            require(sources[source_id]["section"] == SUPPORTED_SECTION, "Action cited a distractor")
    return answer


def main() -> None:
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "SYN-001.docx"
        make_fixture(path)
        for expected_count in range(2):
            subprocess.run([sys.executable, "-m", "app.ingest", str(path)], check=True)
            candidates, elapsed = request("/retrieve", PARTIAL)
            require(len(candidates) == 3, "Expected the top three candidates")
            require(candidates[0]["section"] == SUPPORTED_SECTION, "Expected the supported section to rank first")
            ids = [candidate["chunk_id"] for candidate in candidates]
            require(len(ids) == len(set(ids)), "Search returned duplicate chunks")
            if expected_count == 0:
                first_ids = ids
            else:
                require(first_ids == ids, "Reimport changed the candidate IDs")
        source, _ = request("/sources/" + ids[0])
        require(source["source_file"] == path.name and source["section"] == SUPPORTED_SECTION, "Source mismatch")
        require((source["block_start"], source["block_end"]) == (5, 7), "Wrong Word block positions")
        require("核对位置：抄表明细" in source["text"] and "核对位置：应收台账" in source["text"],
                "Word parsing lost the table labels")
        print(json.dumps({
            "check": "retrieval",
            "rank": 1,
            "candidate_count": len(candidates),
            "section": source["section"],
            "elapsed_ms": elapsed,
            "source_file": source["source_file"],
            "word_blocks": [source["block_start"], source["block_end"]],
            "reimport_stable": True,
        }, ensure_ascii=False), flush=True)

        answered = inspect_answer(PARTIAL, "answered")
        actions = " ".join(item["action"] for item in answered["checks"])
        require("抄表" in actions and "应收" in actions, "Answer did not cover both supported checks")
        incomplete = inspect_answer(EMPTY, "insufficient_evidence")
        gaps = " ".join(incomplete["missing_information"])
        require("取数" in gaps or "生成" in gaps, "Missing data-source or report-generation evidence was not named")


if __name__ == "__main__":
    main()
