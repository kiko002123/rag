import contextlib
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import update_dashboard as dashboard


MARKDOWN = (
    "\ufeff# 项目总进度与排期看板\r\n\r\n"
    "## 1. 核心状态与统计总览\r\n"
    "| 统计项 | 当前数值 / 状态 | 数据来源 |\r\n"
    "| :--- | :--- | :--- |\r\n"
    "| 最新基线 Commit / 分支 | 旧数据  | `git log` |\r\n"
    "| 单元测试 / 离线检查 | 旧结果 | `make check` |\r\n"
    "| 目标首版试运行日期（DDL） | 2026-12-24 | 手工 |\r\n"
    "## 2. 工程包与业务阶段映射表（对齐两套口径）\r\n"
    "| 最新基线 Commit / 分支 | 其他段落的人工数据 | 手工 |"
)


class DashboardTests(unittest.TestCase):
    def test_preserves_all_other_bytes_and_a_missing_final_newline(self):
        result = dashboard.refresh_section(MARKDOWN, "`aa12345` / `master`", "`4/4` 项通过")
        self.assertEqual(
            result,
            MARKDOWN.replace("旧数据", "`aa12345` / `master`").replace("旧结果", "`4/4` 项通过"),
        )

    def test_rejects_an_ambiguous_or_missing_managed_row(self):
        variants = [
            MARKDOWN.replace("| 单元测试 / 离线检查 |", "| 单元测试 |"),
            MARKDOWN.replace("## 2.", "| 单元测试 / 离线检查 | 另一行 | 测试 |\r\n## 2."),
            MARKDOWN.replace("## 1.", "## 9."),
        ]
        for malformed in variants:
            with self.subTest(malformed=malformed), self.assertRaises(ValueError):
                dashboard.refresh_section(malformed, "unused", "unused")

    def test_failed_checks_leave_dashboard_file_untouched(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / dashboard.DASHBOARD
            path.parent.mkdir()
            original = MARKDOWN.encode("utf-8")
            path.write_bytes(original)
            failed = dashboard.DashboardTestResult(io.StringIO(), True, 1)
            failed.testsRun = 1
            failed.failures = [(None, "failure")]
            with (patch.object(dashboard, "ROOT", root),
                  patch.object(dashboard, "git_state", return_value=("aa12345", "master")),
                  patch.object(dashboard, "run_tests", return_value=failed),
                  contextlib.redirect_stderr(io.StringIO())):
                self.assertEqual(dashboard.main(), 1)
            self.assertEqual(path.read_bytes(), original)

    def test_counts_passes_without_counting_skips_as_successes(self):
        suite = unittest.TestSuite([
            unittest.FunctionTestCase(lambda: None),
            unittest.FunctionTestCase(lambda: self.skipTest("not executed")),
        ])
        result = unittest.TextTestRunner(
            stream=io.StringIO(), resultclass=dashboard.DashboardTestResult,
        ).run(suite)
        self.assertEqual((result.passed, result.testsRun, len(result.skipped)), (1, 2, 1))


if __name__ == "__main__":
    unittest.main()
