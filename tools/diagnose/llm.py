"""Opt-in, process-local Bailian trial. Never open a corpus, database or credential file."""
import getpass
import logging
import os
import re
import sys
import warnings
from contextlib import asynccontextmanager

BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
SESSION_LIMIT = 6


def endpoint(value: str) -> str:
    url = value.strip().removesuffix("/") or BASE_URL
    if url == BASE_URL or re.fullmatch(
        r"https://[a-z0-9][a-z0-9-]{0,62}\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1", url
    ):
        return url
    raise ValueError("unexpected_endpoint")


def isolate():
    # Only in the launcher process. Do not inherit external SDK tracing, proxy or debug settings.
    for name in tuple(os.environ):
        if name.upper().startswith(("LANGSMITH_", "LANGCHAIN_", "OPENAI_", "OTEL_")):
            os.environ.pop(name, None)
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    logging.disable(logging.DEBUG)
    logging.getLogger("app.api").setLevel(logging.INFO)


class TrialChat:
    """Keep trial-only failures and potentially sensitive input out of external logs."""
    def __init__(self, provider):
        self.provider = provider

    async def ainvoke(self, messages):
        from src.kb.domain import ProviderUnavailable
        try:
            return await self.provider.ainvoke(messages)
        except Exception as error:
            # Parser refusals and SDK errors can carry raw response bodies. Only expose the type.
            logging.getLogger(__name__).warning("trial_generation_failed %s", type(error).__name__)
            raise ProviderUnavailable("Trial generation unavailable") from None


@asynccontextmanager
async def generation(url, key, *, transport=None):
    """SDK uses only this non-redirecting async transport. Limit also counts failed attempts."""
    import httpx
    from app import api
    from app.settings import build_chat
    from src.kb.domain import ProviderUnavailable

    url = endpoint(url)
    attempts = 0

    async def enforce(request):
        nonlocal attempts
        if request.method != "POST" or str(request.url) != url + "/chat/completions" or attempts >= SESSION_LIMIT:
            raise ProviderUnavailable("Outside trial scope")
        attempts += 1
        if transport is None:
            print(f"百炼请求 {attempts}/{SESSION_LIMIT}，本次试用不会自动重试。", flush=True)

    timeout = api.CONFIG["provider"]["timeout_seconds"]
    def reject_sync(request):
        raise ProviderUnavailable("Only the metered async trial transport is allowed")

    with httpx.Client(trust_env=False, event_hooks={"request": [reject_sync]}) as unused_sync_client:
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout,
                                     event_hooks={"request": [enforce]}) as client:
            provider = build_chat(api.Answer, model=api.CONFIG["chat"]["legacy_bailian_model"], base_url=url, api_key=key,
                                  timeout=timeout, http_async_client=client, http_client=unused_sync_client,
                                  http_socket_options=())
            yield TrialChat(provider)


def launch(serve):
    from app.pilot_config import CONFIG
    from pydantic import SecretStr

    try:
        url = endpoint(os.environ.get("RAG_CHAT_BASE_URL", ""))
    except ValueError:
        print("试用未启动。仅支持百炼北京地域的 OpenAI 兼容地址，请核对 RAG_CHAT_BASE_URL。")
        return 2
    model = CONFIG["chat"]["legacy_bailian_model"]
    print(f"合成知识库 · 百炼北京 {model} · 每次启动最多 {SESSION_LIMIT} 次请求，按量计费。")
    print("本地完成检索。发送系统提示、输出格式、你输入的模拟问题与前文、所选编号及合成证据和父段落。")
    print("请勿输入任何真实业务资料。按 Ctrl+C 退出，已发出的请求无法撤回。")
    print("仅在负责人明确授权本次外发和使用密钥后输入 YES，直接回车取消。", flush=True)
    if not sys.stdin.isatty() or sys.stdin.readline().strip() != "YES":
        print("已取消，未取用密钥，未调用模型。离线试用请运行 run.cmd try。")
        return 2
    isolate()
    # Do not pass an inherited trial key on to the browser process.
    secret = os.environ.pop("RAG_CHAT_API_KEY", "").strip()
    if not secret:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            secret = getpass.getpass("请在本机输入百炼北京 API Key（隐藏输入，直接回车取消）：").strip()
    if not secret or not secret.isascii() or any(c.isspace() or not c.isprintable() for c in secret):
        print("未取得可用密钥，未启动试用。")
        return 2
    key = SecretStr(secret)
    del secret
    label = f"百炼生成 · {model} · 合成知识库 · 问题与前文将发往云端，请只输入虚构信息（最多 {SESSION_LIMIT} 次）"
    return serve(False, chat_session=lambda: generation(url, key), label=label)
