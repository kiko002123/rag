"""Report literal content matches as Git revision and path pairs."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def absolute(path: str | Path) -> Path:
    return Path(os.path.abspath(path))


def within(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def private_roots(repo: Path) -> tuple[Path, ...]:
    paths = [repo / "eval" / "gaps.yaml"]
    if os.name == "nt":
        paths.append(Path(r"D:\Aiops\demo"))
    if private := os.environ.get("KB_EVAL_REAL_DIR"):
        paths.append(absolute(private))
    return tuple(paths)


def word_matcher(path: Path, repo: Path, denied: tuple[Path, ...] = ()) -> re.Pattern[bytes]:
    excluded = (repo, *denied)
    path = absolute(path)
    if within(path, excluded):
        raise ValueError("Wordlist must be outside excluded roots")
    path = path.resolve(strict=True)
    if within(path, excluded):
        raise ValueError("Wordlist must be outside excluded roots")

    words = [word.strip() for word in re.split(r"[\r\n、]+", path.read_text(encoding="utf-8-sig"))]
    encodings = ("utf-8", "utf-16-le", "utf-16-be", "gb18030")
    encoded = {re.escape(word.encode(encoding)) for word in words if word for encoding in encodings}
    if not encoded:
        raise ValueError("Wordlist must contain a term")
    return re.compile(b"|".join(sorted(encoded)), re.IGNORECASE)


def git(root: Path, *args: str) -> bytes:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never"}
    return subprocess.run(["git", "-C", str(root), *args], env=env, check=True, capture_output=True).stdout


def history_hits(mirror: Path, matcher: re.Pattern[bytes]):
    matches = {}
    for entry in git(mirror, "rev-list", "--all").splitlines():
        commit = entry.decode("ascii")
        tree = git(mirror, "ls-tree", "-r", "-z", "--full-tree", commit)
        for item in tree.split(b"\0"):
            if not item:
                continue
            attributes, path = item.split(b"\t", 1)
            _, kind, blob = attributes.split()
            if kind != b"blob":
                continue
            if blob not in matches:
                matches[blob] = matcher.search(git(mirror, "cat-file", "blob", blob.decode("ascii"))) is not None
            if matches[blob]:
                yield commit, display_path(path)


def worktree_bytes(repo: Path, relative: str, denied: tuple[Path, ...]) -> bytes | None:
    relative_path = Path(relative)
    if relative_path.anchor or ".." in relative_path.parts:
        return None
    file = repo / relative_path
    if within(absolute(file), denied):
        return None
    path = repo
    for part in relative_path.parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            return None
    try:
        return file.read_bytes() if file.is_file() else None
    except FileNotFoundError:
        return None


def display_path(raw: bytes) -> str:
    return "".join(character if character.isprintable() else f"\\u{ord(character):04x}"
                   for character in raw.decode("utf-8", errors="backslashreplace"))


def scan_repository(repo: Path, matcher: re.Pattern[bytes], denied: tuple[Path, ...]):
    origin = git(repo, "remote", "get-url", "origin").decode("utf-8").strip()
    with TemporaryDirectory(prefix="rag-origin-scan-") as temporary:
        mirror = Path(temporary) / "mirror.git"
        git(repo, "clone", "--quiet", "--mirror", "--no-local", "--", origin, str(mirror))
        yield from history_hits(mirror, matcher)

    files = git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    for path in sorted(set(files.split(b"\0")) - {b""}):
        relative = path.decode("utf-8", errors="surrogateescape")
        if (data := worktree_bytes(repo, relative, denied)) is not None and matcher.search(data):
            yield "WORKTREE", display_path(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        repo = args.repo.resolve(strict=True)
        denied = private_roots(repo)
        matcher = word_matcher(Path(os.environ["KB_SCAN_WORDLIST"]), repo, denied)
    except (KeyError, OSError, ValueError):
        print("-\tKB_SCAN_WORDLIST", file=sys.stderr)
        return 1
    try:
        for revision, path in scan_repository(repo, matcher, denied):
            print(f"{revision}\t{path}")
    except (OSError, ValueError, subprocess.CalledProcessError):
        print("-\tscan", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
