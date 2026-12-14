"""Reconstruct the active facts from the current request. No shared conversation store."""
import re
from dataclasses import dataclass

from src.kb.retrieval import normalize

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


CORRECTION = re.compile(r"^(?:我?说错了?|更正(?:一下)?|纠正(?:一下)?|刚才说错了|改成|其实是?|实际上是?|不对)[：:\s]*")
NEGATIVE = re.compile(r"(?<!是)(?:并不是|并非|不是)(?!否)")
PARTIAL = re.compile(r"(?:只|仅|部分|个别).{0,15}(?:少了?|漏了?|缺了?|丢了?).{0,6}(?:条|笔|行|记录|数据)")
CONTINUE = re.compile(r"^(?:接下来|下一步|然后|还有|继续|之后)(?:呢|吗|怎么办|怎么查|查什么|怎么做|看什么|要查什么|还有什么)?$")
DONE = re.compile(r"^(?:我|我们)?(?:已经?|刚刚)?(?:核对|检查|查看|比对|查|看)(?:了|过|完)+(.+?)$"
                  r"|^(?:我|我们)?已经?(?:核对|检查|查看|比对|查|看)(.+?)$"
                  r"|^(.+?)(?:已经?|都已)(?:核对|检查|查看|比对|查|看)(?:了|过|完)*$")
RESULT = re.compile(r"(?:是|都|结果)?(?:正常|没问题|无异常|没有问题|一致)$")
ACTION = re.compile(r"^(?:请|再|先|继续)*(?:核对|检查|查看|比对|查|看)(?:一下|下)?")
VAGUE = re.compile(r"^(?:报表|数据)(?:没数据|无数据|没有数据|没了)$|^(?:怎么查|怎么办|如何排查)$")
SWITCH = re.compile(r"^(?:换个问题|另一个问题|换个话题|重新开始)")


@dataclass(frozen=True)
class Facts:
    confirmed: tuple[str, ...]
    withdrawn: tuple[str, ...]
    checked: tuple[str, ...]
    changed: bool
    query: str

    def already_checked(self, action: str) -> bool:
        # An extra qualifier or second operation can be a distinct, useful step.
        core = ACTION.sub("", normalize(action)).strip(" 。.")
        return any(core == topic or (len(topic) >= 4 and core.endswith(topic)
                   and not re.search(r"[和与及、,，]", core[:-len(topic)])) for topic in self.checked)


def resolve(history: list[str], question: str) -> Facts:
    facts, withdrawn, checked = [], [], []
    changed = False
    for message in [*history, question]:
        changed = False
        replacing = False
        prior_checks = len(checked)
        for clause in CLAUSES.split(message.strip()):
            clause = clause.strip()
            if not clause:
                continue
            if SWITCH.search(clause):
                withdrawn.extend(facts)
                facts.clear()
                checked.clear()
                prior_checks = 0
                changed = True
                clause = SWITCH.sub("", clause).strip()
            if CORRECTION.match(clause):
                replacing = True
                clause = CORRECTION.sub("", clause)
            if not clause or CONTINUE.fullmatch(clause):
                continue
            done = DONE.fullmatch(normalize(clause))
            if done:
                topic = RESULT.sub("", next(v for v in done.groups() if v)).strip()
                if topic:
                    checked.append(topic)
                continue
            if checked and RESULT.fullmatch(clause):
                continue
            negative = NEGATIVE.search(clause)
            if negative:
                prefix, removed = clause[:negative.start()], clause[negative.end():]
                removed, _, replacement = removed.partition("而是")
                if removed:
                    withdrawn.append(removed)
                    facts = [v.replace(removed, "").strip() for v in facts]
                    facts = [v for v in facts if v]
                replacing = changed = True
                clause = prefix + replacement
            if replacing:
                clause = re.sub(r"^(?:而是|应该是|是)", "", clause)
            if not clause:
                continue
            detail = report_details(clause)
            scene = detail.scenario or ("部分缺数" if PARTIAL.search(clause) else "")
            if scene or detail.name or detail.period or replacing:
                kept = []
                for value in facts:
                    old = report_details(value)
                    old_scene = old.scenario or ("部分缺数" if PARTIAL.search(value) else "")
                    if detail.period and old.period and old.period != detail.period:
                        withdrawn.append(old.period)
                        value = value.replace(old.period, "")
                        changed = True
                    if detail.name and old.name and detail.name != old.name:
                        withdrawn.append(old.name)
                        value = value.replace(old.name, "")
                        changed = True
                    if (scene and old_scene and scene != old_scene) or (replacing and not detail.period and
                            not detail.name and not scene and not old.period and not old.name):
                        withdrawn.append(value)
                        kept.extend(v for v in (old.name, old.period) if v and v in value)
                        changed = True
                    elif value and not VAGUE.fullmatch(value):
                        kept.append(value)
                facts = kept
            facts.append(clause)
            if scene and scene not in clause:
                facts.append(scene)
            if scene or detail.period or detail.name:
                replacing = False
        if changed:
            del checked[:prior_checks]
    confirmed = tuple(dict.fromkeys(facts))
    # Keep single-turn wording intact. A correction or continuation searches only active facts.
    query = "\n".join(confirmed) if history or withdrawn else question
    return Facts(confirmed, tuple(withdrawn), tuple(checked), changed, query)
