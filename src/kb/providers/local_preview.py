"""Offline, extractive provider for the localhost trial and synthetic comparison."""

import json
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import blake2b

from src.kb.enrich import (APPLIES, EXCLUDED, IMAGE_REVIEW_NOTICE, READ_ONLY, SENTENCES, load_processing,
                           reviewed_action_risk)
from src.kb.retrieval import normalize


MODEL = "local-preview-1"
TOKEN = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")
EXACT = re.compile(r"(?<![a-z0-9_])(?:[a-z][a-z0-9]*_[a-z0-9_]+|[a-z]+\d+[a-z0-9]*|\d{3,})(?![a-z0-9_])")
PERIOD = re.compile(
    r"(?<![a-z0-9_])(?:19|20)\d{2}(?:\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*[日号])?)?"
    r"|[-./](?:0?[1-9]|1[0-2])(?:[-./](?:0?[1-9]|[12]\d|3[01]))?(?:\s*月)?)(?![a-z0-9_])"
    r"|(?<![a-z0-9_])(?:0?[1-9]|1[0-2])\s*月(?:份|\s*\d{1,2}\s*[日号])?"
    r"|本月|上个月|上月|本周|上周|昨天|今天"
)
CLAUSES = re.compile(r"[,，。！？!?；;\r\n]+")
REPORT_NAME = re.compile(r"[a-z0-9_·()\-\u3400-\u9fff]{2,48}(?:表|日报|月报|季报|年报|汇总|明细)$")
REPORT_LEAD = re.compile(r"^(?:请问|我查的是|查的是|查的|看的是|是|关于|报表(?:名称)?\s*[:：])\s*")
GENERIC_REPORTS = {"这个报表", "这张报表", "该报表", "那张报表", "当前报表", "同一张报表", "整张报表", "整张表"}
SCENARIOS = {
    "整张空白": re.compile(r"(?:整[张份]|整表|全表|全部).{0,5}(?:空白|为空|无数据|没(?:有)?数据)"
                        r"|全空|空表|(?:数据|报表)未生成|(?:未|没(?:有)?)生成(?:数据|报表)"),
    "部分缺数": re.compile(r"(?:部分|个别).{0,8}(?:缺数|缺失|无数据|没(?:有)?数据)"
                        r"|(?:只有|仅有).{0,12}(?:缺数|缺失|无数据|没(?:有)?数据)"),
    "数字对不上": re.compile(r"(?:有数据但)?(?:数字|数值|金额|合计|汇总|数据)(?:对不上|不一致|不匹配)"),
}
LIST_PREFIX = re.compile(r"^\s*(?:[（(]?[一二三四五六七八九十0-9]+[、.．）)]|[-•])?\s*")
FOLLOW_UP = re.compile(r"^(?:请)?(?:按此情况继续|继续|这个适用吗)[。！?？]?$|^按此情况继续\s*[·：:]")


@dataclass(frozen=True)
class ReportDetails:
    name: str = ""
    period: str = ""
    scenario: str = ""


def report_details(text: str) -> ReportDetails:
    value = normalize(text)
    period = PERIOD.search(value)
    scenes = [label for label, pattern in SCENARIOS.items() if pattern.search(value)]
    name = ""
    for clause in CLAUSES.split(value):
        cuts = [found.start() for pattern in (*SCENARIOS.values(), PERIOD) if (found := pattern.search(clause))]
        label = REPORT_LEAD.sub("", clause[:min(cuts, default=len(clause))].strip()).replace(" ", "")
        if REPORT_NAME.fullmatch(label) and label not in GENERIC_REPORTS:
            name = label
            break
    return ReportDetails(name, period[0] if period else "", scenes[0] if len(scenes) == 1 else "")


def focus_query(question: str, previous: list[str]) -> tuple[str, ReportDetails]:
    follow_up = bool(previous and FOLLOW_UP.search(question))
    focus = "\n".join(reversed(previous)) if follow_up else question
    details = report_details(focus)
    if not follow_up and (details.name or details.period or details.scenario):
        for message in reversed(previous):
            if details.name and details.period and details.scenario:
                break
            older = report_details(message)
            if details.name and older.name and details.name != older.name:
                break
            details = ReportDetails(details.name or older.name, details.period or older.period,
                                    details.scenario or older.scenario)
    lookup = normalize(focus)
    if details.name or details.scenario:
        lookup = PERIOD.sub(" ", lookup)
    for term in (details.name, details.scenario):
        if term and term not in lookup:
            lookup = f"{term}\n{lookup}"
    return lookup, details


def matching_report_evidence(source: dict, text: str, details: ReportDetails) -> bool:
    scope = normalize("\n".join((source.get("title", ""), source.get("section", ""), text)))
    included, excluded = [], []
    for clause in CLAUSES.split(scope):
        (excluded if EXCLUDED.search(clause) else included).append(clause)
    report = details.name.replace("系统的", "系统")
    positive = "\n".join(included).replace("系统的", "系统").replace(" ", "")
    scene = SCENARIOS[details.scenario]
    return report in positive and any(scene.search(clause) for clause in included) and not any(
        scene.search(clause) for clause in excluded)


def tokens(value: str) -> Counter:
    words = Counter()
    for match in TOKEN.finditer(normalize(value)):
        word = match[0]
        if word.isascii() or len(word) == 1:
            words[word] += 1
        else:
            for width in (2, 3):
                words.update(word[offset:offset + width] for offset in range(len(word) - width + 1))
    return words


def overlap(left: Counter, right: Counter) -> float:
    if not left or not right:
        return 0.0
    return sum(len(term) for term in left.keys() & right.keys()) / sum(len(term) for term in left)


def insufficient(details: ReportDetails) -> dict:
    message = "依据不足。可将以下信息交给原系统的运维负责人继续核对。"
    missing = [
        "项目、系统版本和故障发生时间。", "异常原话、影响范围和已完成的核对。", "适用的处理文档或任务日志。",
    ]
    if details.name and details.scenario:
        confirmed = "，".join(filter(None, (details.name, details.period, details.scenario)))
        message = f"已确认{confirmed}。本次检索的正文不足以支持核对步骤，可将以下材料交给原系统的运维负责人。"
        missing = ["该报表的取数规则，包括数据来源和筛选条件。",
                   "对应统计期间的生成任务执行记录，包括执行状态、报错或日志。"]
    return {"status": "insufficient_evidence", "message": message, "checks": [], "missing_information": missing}


class LocalPreview:
    def __init__(self, dimensions: int):
        self.dimensions = dimensions
        self.processing = load_processing()

    def vector(self, value: str) -> list[float]:
        output = [0.0] * self.dimensions
        for word, count in tokens(value).items():
            hashed = int.from_bytes(blake2b(word.encode(), digest_size=4).digest(), "little")
            output[hashed % self.dimensions] += (1 if hashed & 0x80000000 else -1) * (1 + min(count, 2))
        if not any(output):
            output[0] = 1.0
        return output

    async def aembed_query(self, text: str) -> list[float]:
        return self.vector(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.vector(value) for value in texts]

    @staticmethod
    def retrieval_query(question: str, previous: list[str]) -> str:
        return focus_query(question, previous)[0]

    async def ainvoke(self, messages) -> dict:
        from app.api import VAGUE_REPORT

        data = json.loads(messages[-1][1].split("\n", 2)[1])
        question = data["question"]
        context = data.get("earlier_user_messages", [])
        selected = data.get("selected_source_id")
        if not context and selected is None and VAGUE_REPORT.fullmatch(question):
            return {"status": "clarify", "message": "请补充异常表现。", "checks": [],
                    "missing_information": ["请确认异常类型。"]}

        query, details = focus_query(question, context)
        query_tokens = tokens(query)
        exact = set(EXACT.findall(query))
        options = []
        image_hint = False
        for source in data["sources"]:
            report_text = source["text"]
            body = report_text.replace(IMAGE_REVIEW_NOTICE, "").strip()
            if not body or (details.name and details.scenario and not matching_report_evidence(source, body, details)):
                continue
            score_text = "\n".join((source.get("title", ""), source.get("section", ""), body))
            score = overlap(query_tokens, tokens(score_text))
            image_hint |= score >= 0.12 and IMAGE_REVIEW_NOTICE in report_text
            # A caption or an enclosing parent alone never substantiates a check.
            if not exact <= set(TOKEN.findall(normalize(body))):
                continue
            lines = [LIST_PREFIX.sub("", sentence.strip()) for sentence in SENTENCES.split(body)]
            read_only = [line for line in lines if READ_ONLY.match(line) and not EXCLUDED.search(line)
                         and reviewed_action_risk(line, self.processing) == "read_only"]
            if score >= 0.12 and read_only:
                options.append((source, score, read_only))

        if not options:
            result = insufficient(details)
            if image_hint:
                result["message"] += f"{IMAGE_REVIEW_NOTICE}。"
            return result
        source, _, checks = max(options, key=lambda option: (option[0]["id"] == selected, option[1]))
        lines = [sentence.strip() for sentence in SENTENCES.split(source["text"])]
        excluded = [line for line in lines if EXCLUDED.search(line)]
        applicable = [line for line in lines if APPLIES.search(line) and line not in excluded]
        message = "找到可核对的出处。请先确认现场符合该出处的适用范围。"
        if applicable:
            message = "适用条件：" + "。".join(line.removeprefix("适用条件：") for line in applicable)
        if excluded:
            message += "。不适用：" + "；".join(excluded)
        return {"status": "answered", "message": message,
                "checks": [{"action": line, "source_ids": [source["id"]]} for line in dict.fromkeys(checks[:3])],
                "missing_information": []}
