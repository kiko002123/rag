"""Loopback SSH tunnel for the dedicated B1.1 role. Never persist a DSN or print credentials."""
from contextlib import contextmanager
import re
import socket
import subprocess

from sqlalchemy.engine import URL


@contextmanager
def server_database(target):
    if not re.fullmatch(r"[\w.-]+@192\.168\.233\.11", target):
        raise ValueError("unexpected test host")
    with socket.socket() as local:
        local.bind(("127.0.0.1", 0))
        port = local.getsockname()[1]
    command = ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
               "-o", "NumberOfPasswordPrompts=1", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
               "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15", "-L",
               f"127.0.0.1:{port}:127.0.0.1:5432", target,
               "test $(stat -c %a /opt/mw/.aiops-rag/pgpass) = 600 && "
               "cat /opt/mw/.aiops-rag/pgpass && cat >/dev/null"]
    tunnel = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        line = tunnel.stdout.readline(200).strip()
        match = re.fullmatch(rb"127\.0\.0\.1:5432:aiops_rag:aiops_rag_app:([0-9a-f]{64})", line)
        if not match:
            raise RuntimeError("application connection not configured")
        yield URL.create("postgresql+psycopg", host="127.0.0.1", port=port,
                         username="aiops_rag_app", password=match[1].decode("ascii"), database="aiops_rag")
    finally:
        tunnel.stdin.close()
        tunnel.stdout.close()
        try:
            tunnel.wait(timeout=5)
        except subprocess.TimeoutExpired:
            tunnel.terminate()
            tunnel.wait(timeout=5)
