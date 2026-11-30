"""Owner-run local editor for the two historical evaluation suites."""

import argparse
import os
import secrets
import socket
import threading
import time
import webbrowser
from pathlib import Path
from tempfile import NamedTemporaryFile

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from eval.annotation_forms import IDS, SuiteDraft, compile_suite, historical_reference
from eval.datasets.paths import REPO, HistoricalSuite, outside_repo


ASSETS = Path(__file__).with_name("annotation_ui")


def local_output(directory: Path, name: str) -> Path:
    path = directory / name
    if path.is_symlink() or not path.resolve().is_relative_to(directory):
        raise ValueError("Invalid local output path")
    return path


def atomic_write(path: Path, data: bytes) -> None:
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".annotation-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def create_app(private_directory: Path, *, source_root: Path = REPO, token: str | None = None) -> FastAPI:
    directory = outside_repo(private_directory)
    if directory.is_relative_to(REPO.parent / "demo"):
        raise ValueError("Use a separate annotation directory")
    token = token or secrets.token_urlsafe(24)
    lock = threading.Lock()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    def require_owner(value: str = Header(default="", alias="X-Annotation-Token")) -> None:
        if not secrets.compare_digest(value.encode(), token.encode()):
            raise HTTPException(403, detail="session")

    owner_only = [Depends(require_owner)]

    @app.middleware("http")
    async def restrict_page(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def hide_request_values(_request: Request, _error: RequestValidationError):
        return JSONResponse({"detail": "request"}, status_code=422)

    @app.exception_handler(OSError)
    async def hide_file_error(_request: Request, _error: OSError):
        return JSONResponse({"detail": "local_file"}, status_code=400)

    @app.exception_handler(ValueError)
    async def hide_invalid_data(_request: Request, _error: ValueError):
        return JSONResponse({"detail": "local_file"}, status_code=400)

    @app.get("/", response_class=HTMLResponse)
    def home():
        return (ASSETS / "index.html").read_text(encoding="utf-8").replace("__SESSION_TOKEN__", token)

    def references(suite: HistoricalSuite) -> dict[str, dict[str, str]]:
        try:
            return historical_reference(source_root, suite)
        except (OSError, ValueError):
            raise HTTPException(409, detail="historical_source") from None

    @app.get("/api/{suite}", dependencies=owner_only)
    def open_suite(suite: HistoricalSuite):
        path = local_output(directory, f"{suite}.draft.json")
        draft = SuiteDraft.model_validate_json(path.read_bytes()) if path.is_file() else SuiteDraft()
        return {
            "ids": IDS, "reference": references(suite), "draft": draft.model_dump(),
            "directory": str(directory), "exists": local_output(directory, f"{suite}.yaml").is_file(),
        }

    @app.post("/api/{suite}/draft", dependencies=owner_only)
    def save_draft(suite: HistoricalSuite, draft: SuiteDraft):
        if set(draft.cases) - set(IDS):
            raise HTTPException(422, detail="request")
        directory.mkdir(parents=True, exist_ok=True)
        with lock:
            atomic_write(local_output(directory, f"{suite}.draft.json"), draft.model_dump_json().encode("utf-8"))
        return {"saved": True}

    @app.post("/api/{suite}/validate", dependencies=owner_only)
    def validate(suite: HistoricalSuite, draft: SuiteDraft):
        _, issues = compile_suite(draft, references(suite))
        return {"issues": issues}

    @app.post("/api/{suite}/export", dependencies=owner_only)
    def export(suite: HistoricalSuite, draft: SuiteDraft, replace: bool = False):
        data, issues = compile_suite(draft, references(suite))
        if issues:
            return JSONResponse({"issues": issues}, status_code=422)
        directory.mkdir(parents=True, exist_ok=True)
        with lock:
            path = local_output(directory, f"{suite}.yaml")
            previous = path.read_bytes() if path.exists() and replace else None
            if path.exists() and not replace:
                raise HTTPException(409, detail="output_exists")
            backup = None
            if previous is not None and previous != data:
                backup = f"{suite}.backup-{secrets.token_hex(8)}.yaml"
                atomic_write(local_output(directory, backup), previous)
            if previous != data:
                atomic_write(path, data)
        return {"path": str(path), "backup": backup}

    app.mount("/assets", StaticFiles(directory=ASSETS), name="assets")
    return app


def open_browser_when_ready(server: uvicorn.Server, address: str) -> None:
    for _ in range(100):
        if server.started:
            webbrowser.open(address)
            return
        if server.should_exit:
            return
        time.sleep(0.05)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=os.environ.get("KB_EVAL_REAL_DIR") or REPO.parent / "p0-private" / "dev-real")
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    try:
        app = create_app(args.directory)
    except (ValueError, OSError):
        print("Choose a valid private annotation directory with --directory.")
        return 1
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        print(address, flush=True)
        if not args.no_open:
            threading.Thread(target=open_browser_when_ready, args=(server, address), daemon=True).start()
        server.run(sockets=[listener])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
