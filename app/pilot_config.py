import os
import re
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG = yaml.safe_load((ROOT / "config" / "pilot.yaml").read_bytes())
VECTOR_COLUMN = re.compile(r"^\s*embedding\s+vector\(\s*([0-9]+)\s*\)", re.IGNORECASE | re.MULTILINE)


def check_embedding_dimension(effective: str | None = None) -> int:
    declared = VECTOR_COLUMN.findall((ROOT / "db" / "init.sql").read_text(encoding="utf-8"))
    if len(declared) != 1:
        raise ValueError("Expected a single embedding vector declaration in db/init.sql")
    sql_dim = int(declared[0])
    config_dim = CONFIG["embedding"]["dim"]
    if type(config_dim) is not int or config_dim != sql_dim:
        raise ValueError(f"embedding.dim={config_dim} disagrees with vector({sql_dim}) in db/init.sql")
    if effective is not None and effective != str(sql_dim):
        raise ValueError(f"RAG_EMBEDDING_DIMENSIONS must be {sql_dim}")
    return sql_dim


def main() -> int:
    try:
        dimension = check_embedding_dimension(os.environ.get("RAG_EMBEDDING_DIMENSIONS"))
    except (OSError, ValueError) as error:
        print(f"vector_dimension: {error}")
        return 1
    print(f"vector_dimension: {dimension}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
