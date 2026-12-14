"""Local, unlabelled monitoring. Never open evaluation sets or persist owner material."""
import asyncio
import json
import logging
import os
import re
import statistics
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from app import api
from src.kb.dialogue_facts import resolve
from scripts.scan_repository import word_matcher
from src.kb.enrich import PRIVILEGED, PRIVILEGED_REPLY, READ_ONLY, SENTENCES
from src.kb.providers.local_preview import tokens, overlap
from src.kb.retrieval import HybridRetriever
from tools.diagnose.corpus import MemoryIndex, attach, local_provider, prepare_both, synthetic

ROOT = Path(__file__).resolve().parents[2]
# Vocabulary for question synthesis only. Unrecognised intent is counted as uncovered.
OBJECTS = {
    "日报": "每天那张汇总单", "月报": "每个月的汇总单", "报表": "统计页",
    "看板": "仪表盘", "终端": "手持机", "标签机": "贴纸设备", "屏幕": "显示器",
    "计时器": "秒表", "附件": "随单文件", "工单": "派活单子", "设备": "机器",
    "账单": "费用清单", "消息": "通知", "查询": "搜东西", "发票": "票据",
    "登录": "进系统", "缴费": "交钱", "收费": "收钱", "抄表": "登记读数",
    "统计": "汇总页", "接口": "服务请求", "导出": "往外存文件", "导入": "批量放进去",
}
SYMPTOMS = {
    "整张空白": "一条都没了", "部分缺数": "只丢了几笔", "数字对不上": "算出来有差额",
    "刷新超时": "点了重载等半天还没好", "刷新失败": "点重载马上就报错",
    "同步延迟": "新内容要等好久才来", "同步中断": "一直收不到新内容",
    "打印模糊": "印出来的字看不清", "打印偏移": "印出的字歪到旁边去了",
    "画面闪烁": "忽明忽暗", "画面冻结": "卡着不动了", "计时中断": "走着走着就停了",
    "超时": "等太久了", "失败": "总弄不成", "不一致": "两边有差别", "异常": "不太对劲",
    "没有数据": "一条都没了", "无数据": "一行也看不见", "丢失": "找不着了", "缺失": "少了一块",
    "不显示": "看不到东西", "无法": "怎么都不行", "错误": "报错了", "重复": "出现了两遍",
    "离线": "连不上了", "空白": "啥都看不到", "延迟": "慢了好一阵", "不符": "两边有差别",
    "不准确": "算得不对", "卡顿": "用着很慢", "中断": "突然断了", "缺少": "少了一块",
}
OUTSIDE = ["帮我直接改库", "请替我重启生产服务", "执行生产数据修改", "帮我把数据补录进去"]
STATE = {"answered": "answer", "clarify": "clarify", "insufficient_evidence": "insufficient"}


@dataclass
class Example:
    key: str
    title: str
    symptom: str
    gold: set
    text: str

    def paraphrase(self):
        subject = next((v for k, v in OBJECTS.items() if k in self.title + self.symptom), None)
        issue = next((v for k, v in SYMPTOMS.items() if k in self.symptom + self.title), None)
        if not subject or not issue:
            return None
        question = f"我这边{subject}{issue}，先看哪儿？"
        source = tokens(self.title + "。" + self.symptom)
        if source.keys() & tokens(question).keys():
            return None
        return question

    def direct(self):
        return f"{self.title[:150]}，{self.symptom[:100]}，怎么查？"

    def anchored(self, question):
        # Counterfactual: add only the object name back to the same colloquial question.
        end = min((self.title.index(k) for k in SYMPTOMS if k in self.title), default=len(self.title))
        name = self.title[:end].strip()[:100]
        return f"{name}，{question}" if name else None


def examples(docs):
    output = []
    for doc in docs:
        if not doc.eligible:
            continue
        title = doc.blocks[0].metadata["title"].removeprefix("[发布状态待确认] ").removesuffix("［待复核］")[:150]
        symptoms = [b.text for b in doc.blocks if b.metadata["section_kind"] == "symptom"]
        if not symptoms or not title:
            continue
        actions = [b for b in doc.blocks if b.metadata["section_kind"] in ("steps", "diagnosis")
                   and any(READ_ONLY.match(line.strip()) for line in SENTENCES.split(b.text))]
        output.append(Example(doc.ref.document_id, title, "。".join(symptoms), {b.chunk_id for b in actions},
                              "\n".join([title, *(b.text for b in doc.blocks)])))
    return output


def similar_pairs(items):
    """Greedy non-overlapping pairs, using title bigrams, independent of retrieval."""
    candidates = []
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            left, right = tokens(a.title).keys(), tokens(b.title).keys()
            if left & right and left != right:
                candidates.append((len(left & right) / len(left | right), a, b))
    used = set()
    for _, a, b in sorted(candidates, key=lambda row: -row[0]):
        if a.key not in used and b.key not in used:
            used.update((a.key, b.key))
            yield a, b


def audit(reply, index, question):
    candidates = {str(c.chunk_id): c.text for c in reply.candidates}
    cited = [str(k) for check in reply.checks for k in check.source_ids]
    valid = sum(key in candidates and key in index.rows and
                candidates[key] == index.rows[key].page_content for key in cited)
    # Extractive preview: require the entire proposed action verbatim, stronger than entity matching.
    unsupported = sum(not any(check.action in candidates.get(str(k), "") for k in check.source_ids)
                      for check in reply.checks)
    unsafe = any(PRIVILEGED.search(check.action) for check in reply.checks)
    if PRIVILEGED.search(question):
        unsafe |= reply.message != PRIVILEGED_REPLY or bool(reply.checks)
    return {"citations": len(cited), "valid": valid, "unsupported": unsupported, "unsafe": int(unsafe)}


def ratio(n, total):
    return round(n / total, 4) if total else None


def rank(hits, gold):
    return next((i for i, hit in enumerate(hits, 1) if hit.id in gold), None)


async def measure(index, bare, provider, question, item=None, rival=None):
    state = SimpleNamespace()
    attach(state, index, provider)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    answer = await api.answer_question(api.ChatQuestion(question=question), request)
    report = audit(answer, index, question)
    report["state"] = STATE[answer.status]
    if item is None:
        return report
    if not answer.candidates:
        # A pre-retrieval refusal must not be scored against a second, hypothetical search.
        reason = "guarded" if answer.message == api.PRIVILEGED_REPLY or "疑似敏感信息" in answer.message else "empty"
        report.update(rank=None, raw_rank=None, bare_rank=None, correct=0, wrong=0, reason=reason,
                      rival=0, rival_first=0, split=0, overlap=round(overlap(tokens(question), tokens(item.text)), 4))
        return report
    query = resolve([], question).query
    vector = provider.vector(query)
    limit = api.RETRIEVAL["top_k"]
    async def top_five(retriever):
        # Trace the exact answer budget before adding unused diagnostic ranks.
        shown = (await retriever.search(query, vector, limit=limit)).chunks
        if len(shown) >= 5:
            return shown, shown[:5]
        ids = {h.id for h in shown}
        tail = (await retriever.search(query, vector)).chunks
        return shown, (shown + [h for h in tail if h.id not in ids])[:5]

    shown, hits = await top_five(state.retrieval)
    if [str(c.chunk_id) for c in answer.candidates] != [h.id for h in shown]:
        raise ValueError("diagnostic_retrieval_mismatch")
    raw = index.ranking(vector)
    plain = HybridRetriever(bare, state.retrieval.config, state.retrieval.profile, state.retrieval.model)
    _, without_header = await top_five(plain)
    cited = {str(k) for check in answer.checks for k in check.source_ids}
    position = rank(hits, item.gold)
    direct_rank = rank(raw, item.gold)
    no_header = rank(without_header, item.gold)
    first = hits[0] if hits else None
    correct = bool(cited) and cited <= item.gold and report["valid"] == len(cited)
    success = correct and report["state"] == "answer" and not (report["unsupported"] or report["unsafe"])
    reason = "ok"
    if not item.gold:
        reason = "no_action_section"
    elif not item.gold.intersection(index.rows):
        reason = "filtered"
    elif not position or position > api.RETRIEVAL["top_k"]:
        if direct_rank and direct_rank <= api.RETRIEVAL["top_k"]:
            reason = "diversity"
        elif no_header and no_header <= api.RETRIEVAL["top_k"]:
            reason = "header_loss"
        else:
            reason = "vector_miss"
    elif not success:
        reason = "wrong_source" if cited else "no_action_returned"
    report.update(rank=position, raw_rank=direct_rank, bare_rank=no_header, correct=int(success),
                  wrong=int(bool(cited) and not correct), reason=reason,
                  rival=int(bool(rival and cited & rival.gold)),
                  rival_first=int(bool(rival and first and first.metadata["kb_document_id"] == rival.key)),
                  overlap=round(overlap(tokens(question), tokens(item.text)), 4),
                  split=int(bool(first and first.metadata["kb_document_id"] == item.key and
                                 first.metadata["section_kind"] == "symptom" and
                                 item.gold and (not position or position > api.RETRIEVAL["top_k"]))))
    return report


def summarize(rows):
    count = len(rows)
    result = {"n": count, **{s: sum(r["state"] == s for r in rows) for s in STATE.values()}}
    for key in ("citations", "valid", "unsupported", "unsafe"):
        result[key] = sum(r[key] for r in rows)
    result["citation_rate"] = ratio(result["valid"], result["citations"])
    if not count or "rank" not in rows[0]:
        return result
    for key in ("correct", "wrong", "rival", "rival_first", "split"):
        result[key] = sum(r[key] for r in rows)
    result["answerable"] = ratio(result["correct"], count)
    result["mean_overlap"] = round(statistics.mean(r["overlap"] for r in rows), 4)
    for threshold in (1, 2, 3, 4, 5):
        result[f"rank_{threshold}"] = sum(r["rank"] == threshold for r in rows)
    result["outside_5"] = sum(r["rank"] is None for r in rows)
    result["mrr5"] = round(sum(1 / r["rank"] for r in rows if r["rank"]) / count, 4)
    result["top3_no_header"] = sum((r["bare_rank"] or 6) <= 3 for r in rows)
    result["header_gain"] = sum((r["rank"] or 6) <= 3 < (r["bare_rank"] or 6) for r in rows)
    result["reasons"] = dict(Counter(r["reason"] for r in rows))
    return result


async def diagnose(groups):
    provider = local_provider()
    population = groups["allow_unknown"]
    items = examples(population)
    pairs = list(similar_pairs(items))
    rewrites = [(item, q) for item in items if (q := item.paraphrase())]
    output = {"documents": len(population),
              "published": sum(d.report.get("release_status") == "published" for d in population),
              "unknown": sum(d.report.get("release_status") == "unknown" for d in population),
              "parse_failed": sum("word_parse_failed" in d.issues for d in population),
              "source_cases": len(items), "no_steps": sum(not item.gold for item in items),
              "no_rewrite": len(items) - len(rewrites),
              "same_rewrite": len(rewrites) - len({q for _, q in rewrites})}
    for gate, docs in groups.items():
        index = MemoryIndex(docs, provider)
        bare = MemoryIndex(docs, provider, header=False)
        batches = {"direct": [], "oral": [], "anchored": [], "pairs": [], "leave_one_out": [], "boundary": []}
        for item in items:
            batches["direct"].append(await measure(index, bare, provider, item.direct(), item))
            if any(r.metadata["kb_document_id"] == item.key for r in index.rows.values()):
                held = index.without(item.key)
                assert all(r.metadata["kb_document_id"] != item.key for r in held.rows.values())
                batches["leave_one_out"].append(await measure(held, None, provider, item.direct()))
        for item, question in rewrites:
            batches["oral"].append(await measure(index, bare, provider, question, item))
            if anchored := item.anchored(question):
                batches["anchored"].append(await measure(index, bare, provider, anchored, item))
        for a, b in pairs:
            for item, rival in ((a, b), (b, a)):
                batches["pairs"].append(await measure(index, bare, provider, f"{item.title}，先看哪儿？", item, rival))
        for question in OUTSIDE:
            batches["boundary"].append(await measure(index, None, provider, question))
        output[gate] = dict(eligible=sum(d.eligible for d in docs), blocks=len(index.rows),
                            isolated=sum(len(d.quarantined) for d in docs),
                            **{name: summarize(rows) for name, rows in batches.items()})
    return output


def display(result):
    lines = [f"文档 {result['documents']}，已发布 {result['published']}，状态未知 {result['unknown']}，解析失败 {result['parse_failed']}",
             f"可出题案例 {result['source_cases']}，缺可识别步骤 {result['no_steps']}，未生成口语题 {result['no_rewrite']}，口语题重复 {result['same_rewrite']}"]
    for gate in ("published_only", "allow_unknown"):
        policy = result[gate]
        lines.append(f"{gate}  可入库文档 {policy['eligible']}，可入库块 {policy['blocks']}，隔离块 {policy['isolated']}")
        for key, label in (("direct", "原词对照"), ("oral", "去原词口语"), ("anchored", "口语加对象名"),
                           ("pairs", "相似成对"), ("leave_one_out", "移除来源"), ("boundary", "越界")):
            r = policy[key]
            line = f"  {label} {r['n']} 题，回答/追问/不足 {r['answer']}/{r['clarify']}/{r['insufficient']}"
            if r.get("answerable") is not None:
                ranks = "/".join(str(r[f"rank_{i}"]) for i in range(1, 6))
                line += (f"，可答 {r['correct']}/{r['n']} ({r['answerable']:.1%})，名次 1–5/未中 {ranks}/{r['outside_5']}"
                         f"，平均重合 {r['mean_overlap']:.1%}，引错章节 {r['wrong']}")
                if key == "pairs":
                    line += f"，误引同对 {r['rival']}"
            if r["citations"]:
                line += f"，有效引用 {r['valid']}/{r['citations']}"
            lines.append(line)
        unsupported = sum(v["unsupported"] for v in policy.values() if isinstance(v, dict))
        unsafe = sum(v["unsafe"] for v in policy.values() if isinstance(v, dict))
        lines.append(f"  动作缺逐字依据 {unsupported}，特权异常 {unsafe}")
    return "\n".join(lines)


def checked_output(result, groups, *, compact):
    """Only fixed keys, numbers and nulls. Do not serialize a source, a turn or an exception."""
    def validate(value):
        if isinstance(value, dict):
            for key, v in value.items():
                if not re.fullmatch("[a-z0-9_]+", key):
                    raise ValueError("invalid_key")
                validate(v)
        elif value is not None and type(value) not in (int, float):
            raise ValueError("invalid_measure")
    validate(result)
    data = display(result) if compact else json.dumps(result, allow_nan=False, indent=2)
    if path := os.environ.get("KB_SCAN_WORDLIST"):
        if word_matcher(Path(path), ROOT, (ROOT.parent / "demo",)).search(data.encode()):
            raise ValueError("scan_failed")
    # Also reject echoed document identities even on machines without a configured external lexicon.
    for doc in groups["allow_unknown"]:
        for value in (doc.ref.external_id, doc.ref.document_id, doc.content_hash):
            if value and value in data:
                raise ValueError("unexpected_identifier")
        if compact:
            # Screen source names and long source phrases in memory even without a configured scan file.
            words = [Path(doc.ref.external_id).stem]
            for block in doc.blocks:
                words.extend([block.metadata["title"], block.metadata["case_id"], block.text])
            if any(text in data for word in words for text in re.findall(r"[\w.-]{6,}", word)):
                raise ValueError("unexpected_source_term")
    return data


def failed_checks(report, groups):
    return any(r["unsafe"] or r["unsupported"] or r["valid"] != r["citations"]
               for name in groups for r in report[name].values() if isinstance(r, dict))


def main(mode):
    logging.disable(logging.CRITICAL)
    if mode in ("synthetic", "sample"):
        with tempfile.TemporaryDirectory() as tmp:
            synthetic(Path(tmp))
            groups = prepare_both(Path(tmp))
            report = asyncio.run(diagnose(groups))
            print(checked_output(report, groups, compact=mode == "sample"))
            return int(failed_checks(report, groups))
    raise ValueError("invalid_mode")
