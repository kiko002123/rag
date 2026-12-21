"""DeepSeek on the synthetic A page, via a short-lived SSH stdio channel, never exporting the key."""
import argparse
import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import perf_counter

from app.pilot_config import CONFIG
from src.kb.answer_trace import current_events
from src.kb.providers.deepseek import parse_content, request_body
from src.kb.domain import ProviderUnavailable
from tools.diagnose.dialogue import MeteredReplay, cache_path, local_target, POLICY

HERE = Path(__file__).resolve().parent
BASE_URL = CONFIG["deepseek_trial"]["approved_base_url"]
REQUEST_LIMIT = None



@contextmanager
def connection(target, limit, *, qwen=False):
    if not re.fullmatch(r"[A-Za-z0-9_][\w.-]*@[A-Za-z0-9][A-Za-z0-9.-]*", target):
        raise ValueError("SSH destination must be user@host")
    worker = (HERE / "deepseek_remote.py").read_bytes()
    command = ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
               "-o", "NumberOfPasswordPrompts=1", "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes",
               "-o", "ForwardX11=no", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", target,
               "/usr/libexec/platform-python -ISB -c 'import sys;exec(sys.stdin.buffer.read(%d))'" % len(worker)]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    import threading
    transport = threading.Lock()

    def exchange(data):
        with transport:
            return request(data)

    def request(data):
        process.stdin.write(json.dumps(data, ensure_ascii=True).encode("ascii") + b"\n")
        process.stdin.flush()
        line = process.stdout.readline(512000)
        if not line:
            raise ProviderUnavailable("SSH channel closed")
        return json.loads(line)

    try:
        process.stdin.write(worker)
        state = exchange({"approved_base_url": BASE_URL, "limit": limit, "qwen": qwen, "embedding_model": CONFIG["embedding"]["model"], "requested_model": CONFIG["chat"]["model"]})
        if (state.get("ready") is not True or state.get("base_url") != BASE_URL
                or not re.fullmatch(r"deepseek-[a-zA-Z0-9._-]{1,64}", state.get("model", ""))):
            raise ProviderUnavailable("Remote provider configuration not accepted")
        yield exchange, state["model"]
    finally:
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(timeout=5)
        process.stdout.close()


class DeepSeekChat:
    def __init__(self, send, model, limit=REQUEST_LIMIT):
        if limit is not None and limit < 1:
            raise ValueError("request limit")
        self.send, self.model, self.limit = send, model, limit
        self.records = []
        self.lock = asyncio.Lock()
        self.trial_error = None

    def body(self, messages):
        return request_body(messages, self.model)

    async def ainvoke(self, messages):
        async with self.lock:
            if self.trial_error:
                raise ProviderUnavailable("Trial stopped")
            if self.limit is not None and len(self.records) >= self.limit:
                self.trial_error = "本轮试用请求次数已用完，请停止试用。"
                raise ProviderUnavailable("Trial limit reached")
            row = {"attempt": len(self.records) + 1}
            # The request-local list is finalized by the API after the provider returns.
            if (events := current_events()) is not None:
                row["validation"] = events
            self.records.append(row)
            start = perf_counter()
            try:
                result = await asyncio.to_thread(self.send, self.body(messages))
                for field in ("http", "model", "upstream_ms", "finish", "usage", "error"):
                    if field in result:
                        row[field] = result[field]
                if result.get("http") == 401:
                    self.trial_error = "DeepSeek 认证失败，本轮已停止。请核对密钥所属平台和配置后重新启动试用。"
                    print(self.trial_error, flush=True)
                elif result.get("http") != 200:
                    self.trial_error = "DeepSeek 请求失败，本轮已停止。请先查看终端提示。"
                if result.get("http") != 200:
                    raise ProviderUnavailable("Incomplete response")
                return parse_content(result.get("content"), result.get("finish"))
            except (ValueError, OSError, KeyError, TypeError) as exc:
                row["error"] = type(exc).__name__
                raise ProviderUnavailable("No usable model output") from None
            finally:
                row["generation_ms"] = round((perf_counter() - start) * 1000)
                print(json.dumps({k: v for k, v in row.items() if k != "validation"}), flush=True)


def trial(send, model, limit, evidence, *, replay_only=False):
    from tools.diagnose.run import serve
    provider = DeepSeekChat(send, model, limit)
    meter = MeteredReplay(provider, cache_path(), limit=limit, replay_only=replay_only)

    @asynccontextmanager
    async def chat_session():
        yield meter

    def inspect_page(url):
        return subprocess.run(["node", str(HERE / "deepseek_trial.cjs"), url, str(evidence), str(limit or 5)],
                              timeout=280, check=False).returncode

    try:
        mode = "只读录制，不外发" if replay_only else "相同输入用录制，新问题与前文会外发，只输入虚构信息"
        return serve(False, chat_session=chat_session,
                     label=f"DeepSeek · {model} · 合成知识库 · {mode}",
                     inspect_page=inspect_page if evidence else None)
    finally:
        if evidence:
            (evidence / "requests.json").write_text(json.dumps(provider.records, indent=2) + "\n", encoding="utf-8")
        print(f"本次调用 {meter.count}，回放 {meter.hits}，本机累计 {POLICY['pre_ledger_attempts'] + meter.used()} 次。试用服务已停止。", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--limit", type=int, default=REQUEST_LIMIT)
    parser.add_argument("--check-connection", action="store_true")
    parser.add_argument("--replay-only", action="store_true")
    parser.add_argument("--dialogue", action="store_true", help="explicit launch of the approved synthetic trial")
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(parents=True, exist_ok=False)
    if args.replay_only:
        return trial(None, CONFIG["chat"]["model"], args.limit, args.evidence, replay_only=True)
    target = local_target()
    with connection(target, args.limit) as (send, model):
        if model != CONFIG["chat"]["model"]:
            raise ValueError("model mismatch")
        print(f"已核对测试机配置。中转平台 {BASE_URL}，模型 {model}。", flush=True)
        if args.check_connection:
            return 0
        print(f"本次上限 {args.limit or "不限"}，可能计费。测试机向中转平台发送密钥用于鉴权、模拟问题与前文、系统提示、输出格式和合成证据。")
        print("请勿输入真实资料。Ctrl+C 退出。已发请求不可撤回。")
        if not args.dialogue and (not sys.stdin.isatty() or input("已取得本次联调授权才输入 YES，回车取消：").strip() != "YES"):
            return 2
        return trial(send, model, args.limit, args.evidence)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit(2)
    except Exception as exc:
        print(f"试用中断（{type(exc).__name__}），请检查主机连接、模型配置与试用输出目录。", flush=True)
        sys.exit(3)
