import os
from pathlib import Path
from typing import Literal


HistoricalSuite = Literal["original", "expanded"]
DatasetName = Literal["dev-synthetic", "baseline-historical", "dev-real-v2"]
HISTORICAL_SUITES = ("original", "expanded")
REAL_SUITES = (*HISTORICAL_SUITES, "dev-real-v2")
REAL_SUITE_SIZE = 9
PILOT_BASELINE_COMMIT = "e5e9bb8a7872b30bcd25ad9fb014b51c40a7e0f0"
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


def dataset_name(suite: str | None) -> DatasetName:
    if suite == "dev-real-v2":
        return "dev-real-v2"
    if suite in HISTORICAL_SUITES:
        return "baseline-historical"
    return "dev-synthetic"
