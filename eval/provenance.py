"""Describe a run without exporting provider credentials or private inputs."""

import argparse
import json
import re
import sys
from datetime import date
from hashlib import sha256
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator, model_validator

from eval.datasets.paths import DatasetName, HistoricalSuite


Commit = Annotated[str, StringConstraints(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
ModelID = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/+@-]{0,199}$")]
SECRET_ENV = re.compile(r"(?:^|_)(?:KEY|PASSWORD|PASSWD|SECRET|TOKEN|CREDENTIALS?)(?:_|$)", re.IGNORECASE)


class Provenance(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, strict=True)

    sut_commit: Commit
    eval_tool_commit: Commit
    config_sha256: Digest
    embedding_model: ModelID
    generation_model: ModelID


class Trace(Provenance):
    run_date: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    rubric_sha256: Digest
    dataset: DatasetName
    suite: HistoricalSuite | None

    @field_validator("run_date")
    @classmethod
    def validate_run_date(cls, value: str) -> str:
        date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def validate_suite(self):
        if (self.dataset == "baseline-historical") != (self.suite is not None):
            raise ValueError("A historical dataset requires its original or expanded suite")
        return self


def public_settings(settings: dict) -> dict:
    return {key: value for key, value in settings.items() if not SECRET_ENV.search(key)}


def service_settings(service: dict) -> dict:
    result = {field: service[field] for field in ("image", "command", "entrypoint", "healthcheck") if field in service}
    result["environment"] = public_settings(service.get("environment", {}))
    if "build" in service:
        result["build_args"] = public_settings(service["build"].get("args", {}))
    return result


def from_compose(compose: dict, *, sut_commit: str, eval_tool_commit: str) -> Provenance:
    services = compose["services"]
    settings = {name: service_settings(services[name]) for name in ("app", "db")}
    app_env = settings["app"]["environment"]
    encoded = json.dumps(settings, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return Provenance(
        sut_commit=sut_commit,
        eval_tool_commit=eval_tool_commit,
        config_sha256=sha256(encoded).hexdigest(),
        embedding_model=app_env["RAG_EMBEDDING_MODEL"],
        generation_model=app_env["RAG_CHAT_MODEL"],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Read resolved Compose JSON on stdin and emit safe run provenance.")
    parser.add_argument("--sut-commit", required=True)
    parser.add_argument("--eval-tool-commit", required=True)
    args = parser.parse_args()
    try:
        provenance = from_compose(json.load(sys.stdin), sut_commit=args.sut_commit, eval_tool_commit=args.eval_tool_commit)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError):
        print("-\tprovenance", file=sys.stderr)
        return 1
    print(provenance.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
