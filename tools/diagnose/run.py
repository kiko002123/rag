"""Launch the synthetic trial, or run local aggregates in a separate, non-serving process."""
import asyncio
import contextlib
import io
import json
import logging
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from unittest.mock import patch


def owner_summary(*, trial=False):
    """Return only approved aggregates or a fixed failure code, including on import failure."""
    logging.disable(logging.CRITICAL)
    stage = "dependencies"
    reasons = {
        "invalid_source_root", "source_listing_failed", "restricted_entries", "source_changed",
        "ambiguous_source_paths", "no_documents", "scan_failed", "unexpected_identifier",
        "unexpected_source_term", "invalid_measure", "invalid_key",
    }
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            from tools.diagnose import quality

            stage = "source"
            groups = quality.prepare_both(quality.ROOT.parent / "demo")
            stage = "evaluation"
            if trial:
                from tools.diagnose.answer_demo import validate
                report = asyncio.run(validate(groups))
            else:
                report = asyncio.run(quality.diagnose(groups))
            stage = "output_scan"
            summary = quality.checked_output(report, groups, compact=not trial)
            inspected = {gate: {"trial": row} for gate, row in report.items()} if trial else report
            failed = quality.failed_checks(inspected, groups)
        stage = "output"
        print(summary, flush=True)
        if failed:
            print('{"diagnostic_failed":1,"stage":"checks","reason":"hard_check_failed"}')
            return 4
        return 0
    except Exception as error:
        reason = next((code for code in reasons if code == str(error)), None)
        if reason is None:
            types = {ImportError: "import_error", PermissionError: "permission_denied",
                     FileNotFoundError: "file_missing", UnicodeError: "encoding_error",
                     ValueError: "invalid_input", OSError: "io_error"}
            reason = next((label for cls, label in types.items() if isinstance(error, cls)), "internal_error")
        print(json.dumps({"diagnostic_failed": 1, "stage": stage, "reason": reason}), flush=True)
        return 3


def serve(browser, *, chat_session=None, label=None, inspect_page=None):
    import uvicorn
    from app import api
    from src.kb.domain import ProviderUnavailable
    from src.kb.providers.local_preview import LocalPreview
    from tools.diagnose.corpus import prepare_both, synthetic, trial_app
    from tools.diagnose.quality import audit

    active = ContextVar("active")
    timings = []

    class Provider(LocalPreview):
        async def ainvoke(self, messages):
            if not browser or not active.get(None):
                return await super().ainvoke(messages)
            row = active.get()
            started = time.perf_counter()
            try:
                if row["fault"] == "generation":
                    raise ProviderUnavailable("simulated")
                if row["fault"] == "slow":
                    await asyncio.sleep(1.2)
                return await super().ainvoke(messages)
            finally:
                row["generation"] = (time.perf_counter() - started) * 1000

    class Metrics:
        def record_ask(self, question, status, profile, metrics, duration):
            active.get().update(retrieval=metrics.retrieval_ms, backend=duration, status=status)

    with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock, contextlib.ExitStack() as stack:
        synthetic(Path(tmp))
        docs = prepare_both(Path(tmp))["published_only"]
        provider = Provider(api.CONFIG["embedding"]["dim"])
        app = trial_app(docs, provider, Metrics() if browser else None, chat_session=chat_session, label=label)
        if browser:
            # Time the original validators, and independently audit the actual returned checks.
            original_check = api.Answer.verify_citations
            original_validate = api.Answer.model_validate
            original_question = api.answer_question

            def timed(function):
                def wrapper(*args, **kwargs):
                    start = time.perf_counter()
                    try:
                        return function(*args, **kwargs)
                    finally:
                        active.get()["validation"] += (time.perf_counter() - start) * 1000
                return wrapper

            async def measured(body, request, metrics=None):
                reply = await original_question(body, request, metrics)
                active.get().update(audit(reply, app.state.retrieval.index, body.question))
                return reply

            stack.enter_context(patch.object(api.Answer, "model_validate", staticmethod(timed(original_validate))))
            stack.enter_context(patch.object(api.Answer, "verify_citations", timed(original_check)))
            stack.enter_context(patch.object(api, "answer_question", measured))

            @app.middleware("http")
            async def observe(request, call_next):
                if request.url.path not in ("/ask", "/dialogue/ask"):
                    return await call_next(request)
                row = {"validation": 0, "fault": request.headers.get("x-synthetic-fault", "")}
                token = active.set(row)
                try:
                    response = await call_next(request)
                    row["http"] = response.status_code
                    timings.append(row)
                    return response
                finally:
                    active.reset(token)

        sock.bind(("127.0.0.1", 0))
        url = "http://127.0.0.1:" + str(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                if not thread.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("preview_not_started")
                time.sleep(0.05)
            if inspect_page:
                return inspect_page(url)
            if not browser:
                import webbrowser
                print(label or "本地规则演练，未调用大模型。", flush=True)
                print(f"合成试用页已启动，按 Ctrl+C 关闭。若浏览器未打开，请访问 {url}", flush=True)
                with contextlib.suppress(webbrowser.Error, OSError):
                    webbrowser.open(url)
                try:
                    while thread.is_alive():
                        # Ctrl+C during Thread.join can mark a live worker as stopped
                        # on Windows. Keep the socket alive until the final join.
                        time.sleep(0.3)
                except KeyboardInterrupt:
                    return 0
                raise RuntimeError("preview_stopped")
            target = Path(__file__).with_name("evidence")
            target.mkdir(exist_ok=True)
            subprocess.run(["node", str(Path(__file__).with_name("browser.cjs")), url], check=True, timeout=240)
            (target / "timings.json").write_text(json.dumps(timings, indent=2), encoding="utf-8")
            assert all(row.get("valid") == row.get("citations") and not row.get("unsafe")
                       and not row.get("unsupported") for row in timings)
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    mode, = sys.argv[1:]
    if mode == "llm":
        from tools.diagnose.llm import launch
        try:
            sys.exit(launch(serve))
        except (EOFError, KeyboardInterrupt):
            sys.exit(2)
        except Exception:
            print("百炼试用启动失败，未切换为本地规则。请检查运行环境和配置。")
            sys.exit(3)
    if mode in ("owner", "answer-demo"):
        from tools.diagnose.answer_demo import local_only
        sys.addaudithook(local_only)
        sys.exit(owner_summary(trial=mode == "answer-demo"))
    if mode in ("browser", "try"):
        sys.exit(serve(mode == "browser"))
    from tools.diagnose.quality import main
    sys.exit(main(mode))
