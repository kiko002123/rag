"""Apply deterministic local redaction and count unresolved categories."""

import ipaddress
import re
from collections import Counter
from dataclasses import dataclass


MATCHES = (
    ("credentials", re.compile(
        r"(?:账号|用户名|密码|口令|password|passwd|user(?:name)?|api[_ -]?key|secret|token)"
        r"\s*[:：|｜=]\s*[^\s|｜，；;,。]{1,256}", re.IGNORECASE)),
    ("customer_project", re.compile(
        r"(?:客户(?:名称|名)?|项目(?:名称|名)?|customer|project)"
        r"\s*[:：|｜=]\s*(?!\[NAME\])[^\s|｜，；;,。]{1,128}", re.IGNORECASE)),
    ("identity_number", re.compile(r"(?<![0-9])(?:[1-9][0-9]{16}[0-9Xx]|[1-9][0-9]{14})(?![0-9])")),
    ("mobile_number", re.compile(r"(?<![0-9])1[3-9][0-9]{9}(?![0-9])")),
    ("ip", re.compile(r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])"
                      r"|(?<![\w:])(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}(?![\w:])")),
    ("domain", re.compile(
        r"(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+"
        r"(?:com|cn|org|net|gov|edu|local|internal|test|example|lan)(?![\w-])", re.IGNORECASE)),
)
DETERMINISTIC = {"configured_name", "identity_number", "mobile_number", "ip", "domain"}


@dataclass
class Redaction:
    names: re.Pattern | None

    @classmethod
    def for_names(cls, names: list[str]) -> "Redaction":
        ordered = sorted(set(names), key=len, reverse=True)
        return cls(re.compile("|".join(map(re.escape, ordered)), re.IGNORECASE) if ordered else None)

    def mask(self, text: str, field: str = "") -> tuple[str, Counter]:
        counts: Counter = Counter()
        if self.names is not None:
            text, matches = self.names.subn("[NAME]", text)
            if matches:
                counts["configured_name"] = matches
        if field in {"project", "customer"} and text.strip() not in {"", "[NAME]"}:
            return "[REVIEW]", counts + Counter({"customer_project": 1})
        for category, rule in MATCHES:
            def replace(match):
                if category == "ip":
                    try:
                        ipaddress.ip_address(match[0])
                    except ValueError:
                        return match[0]
                counts[category] += 1
                return "[" + category.upper() + "]"

            text = rule.sub(replace, text)
        return text, counts


class BusinessRedaction(Redaction):
    """Explicitly authorized workspace inputs only."""
    def mask(self,text,field=""):
        counts=Counter()
        for pattern in (MATCHES[0][1],re.compile(r"(?i)sk-[a-z0-9_-]{12,}|bearer\s+\S+|-----BEGIN [^\n]*PRIVATE KEY-----|://[^/\s:]+:[^/\s@]+@")):
            text,n=pattern.subn("[CREDENTIALS]",text)
            if n:
                counts["credentials"]+=n
        return text,counts
