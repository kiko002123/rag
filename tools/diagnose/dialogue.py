"""Exactly keyed synthetic DeepSeek replay and a local, cross-launch call ledger."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from app.pilot_config import CONFIG, ROOT
from src.kb.domain import ProviderUnavailable
from src.kb.providers.deepseek import request_body
from src.kb.providers.replay import request_key

POLICY = CONFIG["deepseek_trial"]



def cache_path():
    fallback = Path.home() / "AppData" / "Local" if os.name == "nt" else Path.home()
    base = Path(os.environ.get("LOCALAPPDATA") or fallback) / "Aiops" / "dialogue"
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return base / "synthetic-v1.sqlite"


class MeteredReplay:
    """Reserve before sending. Failed or interrupted calls never release a paid slot."""
    def __init__(self, chat, path, *, limit=None, ceiling=None, replay_only=False):
        if (limit is not None and limit < 1) or (ceiling is not None and ceiling < 0):
            raise ValueError("invalid trial budget")
        self.chat, self.path, self.limit, self.ceiling = chat, path, limit, ceiling
        self.replay_only = replay_only
        self.lock = asyncio.Lock()
        self.count = self.hits = 0
        self.error = None
        with closing(self.open()) as db:
            db.execute("CREATE TABLE IF NOT EXISTS attempts (digest TEXT PRIMARY KEY, result TEXT)")
            db.commit()

    def open(self):
        return sqlite3.connect(self.path, timeout=5)

    @property
    def trial_error(self):
        return self.error or getattr(self.chat, "trial_error", None)

    def used(self):
        with closing(self.open()) as db:
            return db.execute("SELECT count(*) FROM attempts").fetchone()[0]

    def reserve(self, digest):
        self.error = None
        with closing(self.open()) as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT result FROM attempts WHERE digest=?", (digest,)).fetchone()
            if old:
                if old[0] is None:
                    self.error = "相同请求已发出但没有可用录制，已阻止重复计费。"
                    raise ProviderUnavailable("Unresolved trial request")
                self.hits += 1
                return json.loads(old[0])
            if self.replay_only:
                self.error = "这条输入没有匹配的合成录制，本轮没有调用模型。"
                raise ProviderUnavailable("Replay miss")
            if ((self.limit is not None and self.count >= self.limit) or (self.ceiling is not None and self.used() >= self.ceiling)):
                self.error = "本次调用预算已用完，仍可演练已有录制。"
                raise ProviderUnavailable("Trial limit")
            if isinstance(getattr(self.chat, "trial_error", None), str) and self.chat.trial_error:
                raise ProviderUnavailable("Upstream stopped")
            db.execute("INSERT INTO attempts(digest) VALUES (?)", (digest,))
            db.commit()
            self.count += 1
        return None

    async def ainvoke(self, messages):
        body = self.chat.body(messages) if callable(getattr(type(self.chat), "body", None)) else request_body(messages, self.chat.model)
        digest = request_key("synthetic/deepseek", (POLICY["approved_base_url"], body))
        async with self.lock:
            try:
                answer = self.reserve(digest)
                if answer is not None:
                    return answer
                answer = await self.chat.ainvoke(messages)
                with closing(self.open()) as db:
                    db.execute("UPDATE attempts SET result=? WHERE digest=?",
                               (json.dumps(answer, ensure_ascii=False), digest))
                    db.commit()
                return answer
            except (ValueError, sqlite3.Error, OSError):
                raise ProviderUnavailable("Local replay unavailable") from None


def local_target():
    # A destination is optional. Never store passwords, keys or the user's SSH config here.
    target = os.getenv("DEEPSEEK_TRIAL_SSH")
    saved = ROOT / "var" / "rag" / "trial-host"
    if not target and saved.is_file():
        target = saved.read_text(encoding="utf-8-sig").strip()
    return target or input("测试机 SSH 地址（用户名@主机）：").strip()
