"""Check or refresh the two generated dashboard cells."""

import argparse
import contextlib
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = Path("docs/项目总进度与排期看板.md")
LEDGER = Path("docs/软件生命周期台账.md")
OVERVIEW = "## 1. 核心状态与统计总览"


class DashboardTestResult(unittest.TextTestResult):
    def __init__(self, stream, descriptions, verbosity):
        super().__init__(stream, descriptions, verbosity)
        self._passed = 0

    @property
    def passed(self) -> int:
        return max(0, min(self._passed, self.testsRun))

    def addSuccess(self, test):
        super().addSuccess(test)
        self._passed += 1


def git_state(root: Path) -> tuple[str, str]:
    def read(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=root, encoding="utf-8",
        ).strip()

    # The documentation commit can record its verified source revision without a self-referential SHA.
    commit = read("log", "-1", "--format=%h", "HEAD", "--", ".",
                  f":(exclude,literal){DASHBOARD.as_posix()}", f":(exclude,literal){LEDGER.as_posix()}")
    return commit or read("rev-parse", "--short", "HEAD"), read("branch", "--show-current") or "detached HEAD"


def run_tests(root: Path) -> DashboardTestResult:
    with contextlib.chdir(root):
        sys.path.insert(0, str(root))
        try:
            suite = unittest.TestLoader().discover(str(root / "tests"))
            return unittest.TextTestRunner(resultclass=DashboardTestResult).run(suite)
        finally:
            sys.path.remove(str(root))


def refresh_section(markdown: str, git_value: str, test_value: str) -> str:
    lines = markdown.splitlines(keepends=True)
    sections = [index for index, line in enumerate(lines) if line.strip() == OVERVIEW]
    if len(sections) != 1:
        raise ValueError("看板必须有且只有一个第 1 节")
    start = sections[0] + 1
    end = next((index for index in range(start, len(lines)) if lines[index].lstrip(" ").startswith("## ")), len(lines))
    for label, value in (("最新基线 Commit / 分支", git_value), ("单元测试 / 离线检查", test_value)):
        row = re.compile(rf"^[ \t]*\|[ \t]*{re.escape(label)}[ \t]*\|[ \t]*"
                         r"(?P<value>(?:\\[^\r\n]|[^\\|\r\n])*?)(?=[ \t]*\|)")
        cells = [(index, match) for index in range(start, end) if (match := row.match(lines[index]))]
        if len(cells) != 1:
            raise ValueError(f"看板第 1 节必须有且只有一行「{label}」")
        index, match = cells[0]
        left, right = match.span("value")
        lines[index] = lines[index][:left] + value + lines[index][right:]
    return "".join(lines)


def write_dashboard(path: Path, git_value: str, test_value: str, *, check: bool = False) -> bool:
    original = path.read_bytes()
    updated = refresh_section(original.decode("utf-8"), git_value, test_value).encode("utf-8")
    if updated == original:
        return False
    if check:
        return True
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".dashboard-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(updated)
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.read_bytes() != original:
            raise ValueError("看板在刷新期间已修改，请重试")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return True


def code_span(text: str) -> str:
    escaped = text.replace("|", r"\|")
    longest = max((len(run) for run in re.findall("`+", escaped)), default=0)
    delimiter = "`" * (longest + 1)
    padding = " " if longest else ""
    return f"{delimiter}{padding}{escaped}{padding}{delimiter}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail when the generated cells would change.")
    args = parser.parse_args(argv)
    try:
        commit, branch = git_state(ROOT)
        result = run_tests(ROOT)
        if not result.wasSuccessful() or result.testsRun == 0:
            print(f"单元测试未通过或未运行。通过 {result.passed}/{result.testsRun}，"
                  f"意外成功 {len(result.unexpectedSuccesses)}。", file=sys.stderr)
            return 1
        if git_state(ROOT) != (commit, branch):
            raise ValueError("测试期间 Git 提交或分支发生变化，请重试")
        tests = f"`{result.passed}/{result.testsRun}` 项通过"
        if result.skipped:
            tests += f"，{len(result.skipped)} 项跳过"
        if result.expectedFailures:
            tests += f"，{len(result.expectedFailures)} 项预期失败"
        changed = write_dashboard(ROOT / DASHBOARD, f"{code_span(commit)} / {code_span(branch)}", tests,
                                  check=args.check)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"看板未刷新。{error}", file=sys.stderr)
        return 1
    if args.check and changed:
        print("看板统计已过期。运行 make update-dashboard 刷新。", file=sys.stderr)
        return 1
    state = "updated" if changed else "up to date"
    print(f"Dashboard section 1 {state}: {commit} / {branch}, "
          f"{result.passed}/{result.testsRun} passed, {len(result.skipped)} skipped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
