import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.scan_repository import scan_repository, word_matcher


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


class RepositoryScanTests(unittest.TestCase):
    def test_scan_reports_old_remote_blobs_and_worktree_files_without_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote = root / "remote"
            remote.mkdir()
            git(remote, "init", "-b", "master")
            old_file = remote / "removed.txt"
            old_file.write_text("outside output MARKER payload", encoding="utf-8")
            git(remote, "add", "removed.txt")
            git(remote, "commit", "-m", "Old blob")
            historical = git(remote, "rev-parse", "HEAD")
            git(remote, "branch", "archive", historical)
            git(remote, "rm", "removed.txt")
            git(remote, "commit", "-m", "Remove old blob")
            worktree = root / "worktree"
            git(root, "clone", str(remote), str(worktree))
            (worktree / "new.txt").write_text("hex MARKER suffix", encoding="utf-16")
            (worktree / "MARKER-name-only.txt").write_text("clean text", encoding="utf-8")
            (worktree / ".gitignore").write_text("/eval/gaps.yaml\n", encoding="utf-8")
            (worktree / "eval").mkdir()
            (worktree / "eval" / "gaps.yaml").write_text("marker ignored content", encoding="utf-8")
            words = root / "wordlist.txt"
            words.write_text("marker\n", encoding="utf-8")
            rows = list(scan_repository(worktree, word_matcher(words, worktree), ()))
            self.assertEqual(rows, [(historical, "removed.txt"), ("WORKTREE", "new.txt")])

    def test_wordlist_must_remain_outside_checkout_and_private_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            repo = root / "repo"
            private = root / "private"
            for folder in (repo, private):
                with self.assertRaises(ValueError):
                    word_matcher(folder / "keywords.txt", repo, (private,))


if __name__ == "__main__":
    unittest.main()
