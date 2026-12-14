"""Offline demonstration using fixed synthetic provider events. Never loads a key or a user corpus."""
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
import subprocess

from tools.diagnose.deepseek_trial import DeepSeekChat
from tools.diagnose.run import serve

HERE = Path(__file__).resolve().parent


def generated(status, message, gaps):
    return {"status": status, "message": message, "missing_information": gaps, "checks": []}


def run(target, *, baseline=False):
    replies = iter([
        generated("insufficient_evidence", "还缺少适用于部分缺数的核对记录。", ["请提供汇总任务的执行状态和报错记录。"]),
        generated("insufficient_evidence", "缺少适用的依据。", []),
        generated("out_of_scope", "该请求不属于运维排障。", []),
        {"status": "answered", "message": "缺少必要字段的模拟输出"},
        generated("clarify", "先确认缺数范围。", ["是所有区域都缺数，还是只有一个区域？"]),
    ])

    def send(_payload):
        return {"http": 200, "finish": "stop", "content": json.dumps(next(replies), ensure_ascii=False)}

    provider = DeepSeekChat(send, "synthetic")

    @asynccontextmanager
    async def session():
        yield provider

    def inspect(url):
        target.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        home = Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())
        # MSYS make can omit the Windows profile and Program Files variables Playwright looks up.
        if os.name == "nt":
            drive = env.get("SYSTEMDRIVE", home.drive)
            env.setdefault("USERPROFILE", str(home))
            env.setdefault("LOCALAPPDATA", str(home / "AppData" / "Local"))
            env.setdefault("PROGRAMFILES", drive + r"\Program Files")
            env.setdefault("PROGRAMFILES(X86)", drive + r"\Program Files (x86)")
            env.setdefault("TEMP", str(Path(env["LOCALAPPDATA"]) / "Temp"))
        runtime = home / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node"
        if (runtime / "node_modules/playwright").is_dir():
            env["NODE_PATH"] = os.pathsep.join(filter(None, [str(runtime / "node_modules"), env.get("NODE_PATH")]))
            env["PATH"] = str(runtime / "bin") + os.pathsep + env.get("PATH", "")
        node = runtime / "bin" / "node.exe"
        print("开始离线合成演练。第 4 次故意返回残缺格式，预期页面提示重试并保留候选。", flush=True)
        return subprocess.run([str(node) if node.is_file() else "node", str(HERE / "answer_check.cjs"), url, str(target),
                               "before" if baseline else "after"], env=env, timeout=90, check=False).returncode

    rc = serve(False, chat_session=session, label="离线合成演练 · 预设回复 · 不调用云模型", inspect_page=inspect)
    (target / "diagnostics.json").write_text(json.dumps(provider.records, indent=2) + "\n", encoding="utf-8")
    if rc or len(provider.records) != 5:
        return 1
    print(f"已演练 5 次合成回复、1 次本地权限拦截。截图与诊断保存在 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(run(HERE / "evidence" / "answer-check" / "after"))
