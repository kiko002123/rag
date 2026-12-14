"""Deterministic checks on generated text. Never log questions, identifiers or evidence."""
import re
import unicodedata
from functools import cache

from src.kb.enrich import (PRIVILEGED, PRIVILEGED_REPLY, READ_ONLY, SENTENCES, load_processing,
                           reviewed_action_risk)


@cache
def _processing():
    return load_processing()


def _width(text: str) -> str:
    # Only width variants, not arbitrary compatibility characters (e.g. superscripts).
    return "".join(unicodedata.normalize("NFKC", c) if unicodedata.east_asian_width(c) in {"F", "H"}
                   else c for c in text)


def privileged(text: str) -> bool:
    value = re.sub(r"[\u200b-\u200f\ufeff]", "", _width(text))
    compact = re.sub(r"\s+", "", value)
    return bool(PRIVILEGED.search(value) or reviewed_action_risk(compact, _processing()) == "needs_privilege")


# "任务执行状态" is an observation. Leave "状态" in the risk input so "调整任务执行状态"
# still matches the existing change-of-state rule, and check the entire utterance.
_OBSERVATION_NOUN = re.compile(
    r"((?:任务|作业|批次|流程|查看|核对|检查|确认|查询|记录|提供|补充|包括|包含)(?:的)?)执行(状态|记录|日志)"
    r"(?=$|[\s。、,.!?;:)]|(?<=记录|日志)\(|和|与|或|是否|如何|有无|正常|异常|为|后|的)"
    # A record may list its fields in parentheses. Keep the delimiter and every
    # field, including 状态. Never discard the rest of the parenthesized text.
    r"(?:(?<=记录|日志)(\s*\(\s*(?:(?:含|包括|包含)\s*)?)执行(?=状态(?:[\s。、,.!?;:)/]|和|与|或)))?"
)


def trial_privileged(text: str) -> bool:
    return privileged(_OBSERVATION_NOUN.sub(r"\1\2\3", _width(text)) if "执行" in text else text)


def separate_observation(action: str, text: str) -> bool:
    # P3 may pack a redacted privileged line and a separate safe instruction in one chunk.
    lines = {part.strip() for part in SENTENCES.split(text)}
    return (PRIVILEGED_REPLY in lines and action in lines and bool(READ_ONLY.match(action))
            and reviewed_action_risk(action, _processing()) == "read_only")


_QUOTED = re.compile(r'“([^”]+)”|‘([^’]+)’|"([^"]+)"|\x60([^\x60]+)\x60|\'([^\']+)\'|「([^」]+)」')
_TOKEN = re.compile(
    r"(?i:HTTP)[ \t]*[1-5]\d{2}(?!\d)|"
    r"(?:[A-Za-z]:)?(?:[/\\]|\.{1,2}[/\\])?[A-Za-z0-9_]+(?:[./:\\-]+[A-Za-z0-9_]+)*"
)
_CAMEL = re.compile(r"[a-z][A-Z]|[A-Z]{2}[a-z]")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_EDGE = " \r\n\t\"'\x60“”‘’「」。，,！!？?;；:：()（）[]【】"


def _entities(text: str) -> set[str]:
    value = _width(text)
    items = {m.group(m.lastindex).strip(_EDGE) for m in _QUOTED.finditer(value)}
    chinese = bool(_CJK.search(value))
    for token in _TOKEN.findall(value):
        if (any(sign in token for sign in "_./\\-") or _CAMEL.search(token)
                or re.fullmatch(r"(?i:http\s*)?[1-5]\d{2}|[vV]\d+", token)
                or (chinese and token.isascii() and not token.isdecimal())):
            items.add(token)
    return {item.lower() for item in items if item}


def _present(entity: str, texts: list[str]) -> bool:
    # Avoid accepting a suffix, a parent path or a partial version.
    left = r"(?<![a-z0-9_./\\-])" if entity[0].isascii() else ""
    right = r"(?![a-z0-9_]|[./\\-][a-z0-9_])" if entity[-1].isascii() else ""
    pattern = re.compile(left + re.escape(entity) + right)
    return any(pattern.search(text) for text in texts)


def entity_source(action: str, evidence: list[str], messages: list[str]) -> str:
    """All identifiers must be grounded in this action's citations or this user's words."""
    entities = _entities(action)
    if not entities:
        return "evidence"
    cited = [_width(text).lower() for text in evidence]
    supplied = [_width(text).lower() for text in messages]
    origin = "evidence"
    for entity in entities:
        if not _present(entity, cited):
            if not _present(entity, supplied):
                return "unsupported"
            origin = "user"
    return origin
