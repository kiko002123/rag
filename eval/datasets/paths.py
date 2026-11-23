import os
from pathlib import Path


REAL_SUITES = ("original", "expanded")
REPO = Path(__file__).resolve().parents[2]


def outside_repo(path: Path) -> Path:
    resolved = path.resolve()
    if resolved.is_relative_to(REPO):
        raise ValueError("Private paths must be outside the checkout")
    return resolved


def real_rubric(suite: str) -> Path:
    raw = os.environ.get("KB_EVAL_REAL_DIR")
    if not raw or suite not in REAL_SUITES:
        raise ValueError("Invalid private dataset selection")
    root = outside_repo(Path(raw))
    rubric = outside_repo(root / f"{suite}.yaml")
    if not rubric.is_relative_to(root):
        raise ValueError("Private rubric must remain inside its dataset directory")
    return rubric
