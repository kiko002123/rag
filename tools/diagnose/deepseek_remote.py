"""Ephemeral stdio worker for the approved test host. Python 3.6+, standard library only."""
import http.client
import json
import re
import ssl
import sys
import time
from urllib.parse import urlsplit


def settings(lines, approved_base_url):
    values = {}
    for line in lines:
        match = re.match(r"^\s*(?:export\s+)?(AI_PROVIDER|AI_API_KEY|AI_MODEL|AI_CHAT_MODEL|"
                         r"AI_BASE_URL|AI_API_URL|AI_API_BASE_URL|AI_CHAT_BASE_URL)\s*=\s*(.*)$", line)
        if not match:
            continue
        name, raw = match.groups()
        if name in values:
            raise ValueError("duplicate")
        values[name] = re.split(r"\s+#", raw)[0].strip().strip("'\"")
    if values.get("AI_PROVIDER") != "deepseek":
        raise ValueError("provider")
    url = values.get("AI_BASE_URL", "").rstrip("/")
    if url != approved_base_url or not re.fullmatch(r"https://[a-z0-9.-]+(?:/[A-Za-z0-9_-]+)*", url):
        raise ValueError("endpoint")
    model = values.get("AI_MODEL", "")
    if not re.fullmatch(r"deepseek-[a-zA-Z0-9._-]{1,64}", model):
        raise ValueError("model")
    if any(values.get(name) and values[name].rstrip("/") != url for name in
           ("AI_API_URL", "AI_API_BASE_URL", "AI_CHAT_BASE_URL")) or values.get("AI_CHAT_MODEL", model) != model:
        raise ValueError("conflicting settings")
    key = values.get("AI_API_KEY", "")
    if not key or not re.fullmatch("[!-~]+", key) or key.startswith("$"):
        raise ValueError("credential")
    return key, url, model


def generate(key, url, body):
    start = time.monotonic()
    base = urlsplit(url)
    conn = http.client.HTTPSConnection(base.hostname, timeout=30, context=ssl.create_default_context())
    try:
        conn.request("POST", base.path + "/chat/completions", body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json",
                              "Accept": "application/json", "User-Agent": "Aiops-RAG/1.0"})
        response = conn.getresponse()
        if response.status != 200:
            return {"http": response.status}
        payload = json.loads(response.read(512000))
        choice = payload["choices"][0]
        content = choice["message"]["content"]
        if not isinstance(content, str) or key in content:
            return {"http": 200, "error": "unexpected_content"}
        usage = payload.get("usage") or {}
        model = payload.get("model") or ""
        return {"http": 200, "content": content, "finish": choice["finish_reason"],
                "model": model if re.fullmatch(r"deepseek-[a-zA-Z0-9._-]{1,64}", model) else "unknown",
                "upstream_ms": round((time.monotonic() - start) * 1000),
                "usage": {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                          if type(usage.get(k)) is int}}
    finally:
        conn.close()


def qwen_config(lines):
    required = {"RAG_EMBEDDING_BASE_URL", "AI_EMBEDDING_MODEL", "AI_EMBEDDING_DIMENSIONS", "EMBEDDING_API_KEY"}
    values = {}
    for line in lines:
        name, _, value = line.strip().partition("=")
        name = name.strip()
        if name in required:
            if name in values:
                raise ValueError("duplicate embedding configuration")
            values[name] = value.strip().strip("'\"")
    if set(values) != required:
        raise ValueError("incomplete embedding configuration")
    endpoint = urlsplit(values["RAG_EMBEDDING_BASE_URL"])
    if (endpoint.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com", endpoint.netloc)
            or endpoint.path.rstrip("/") != "/compatible-mode/v1" or endpoint.query or endpoint.fragment
            or values["AI_EMBEDDING_MODEL"] != "qwen3.7-text-embedding"
            or values["AI_EMBEDDING_DIMENSIONS"] != "512"
            or not re.fullmatch("[!-~]+", values["EMBEDDING_API_KEY"])):
        raise ValueError("unapproved embedding settings")
    return endpoint.netloc, values["EMBEDDING_API_KEY"], values["AI_EMBEDDING_MODEL"]


def embed(binding, texts):
    host, key, model = binding
    if not isinstance(texts, list) or not 1 <= len(texts) <= 10 or not all(type(x) is str for x in texts):
        raise ValueError("batch")
    body = {"model": model, "dimensions": 512, "input": texts, "encoding_format": "float"}
    conn = http.client.HTTPSConnection(host, timeout=30, context=ssl.create_default_context())
    try:
        conn.request("POST", "/compatible-mode/v1/embeddings", body=json.dumps(body).encode(),
                     headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            try:
                failure = json.loads(response.read(16384))
                reason = failure.get("error", failure).get("code", "")
            except Exception:
                reason = ""
            return {"http": response.status, "code": reason if re.fullmatch(r"[A-Za-z.0-9_-]{1,64}", str(reason)) else "unknown"}
        payload = json.loads(response.read(512000))
        if payload.get("model") != model:
            raise ValueError("unexpected embedding model")
        rows = sorted(payload["data"], key=lambda row: row["index"])
        if ([r["index"] for r in rows] != list(range(len(texts))) or
                any(len(r["embedding"]) != 512 or not all(type(n) in (float, int) for n in r["embedding"]) for r in rows)):
            raise ValueError("shape")
        return {"http": 200, "vectors": [r["embedding"] for r in rows]}
    finally:
        conn.close()


def main():
    try:
        handshake = json.loads(sys.stdin.buffer.readline(1024))
        with open("/opt/mw/.env", encoding="utf-8-sig") as env:
            lines = list(env)
            key, url, model = settings(lines, handshake["approved_base_url"])
        binding = qwen_config(lines) if handshake.get("qwen") is True else None
        if binding and binding[2] != handshake.get("embedding_model"):
            raise ValueError("model mismatch")
        limit = handshake["limit"]
        requested = handshake.get("requested_model", model)
        if requested != model and requested != "deepseek-v4.1-flash-1214":
            raise ValueError("model")
        model = requested
        if limit is not None and (type(limit) is not int or limit < 1):
            raise ValueError("budget")
    except Exception:
        print('{"ready":false}', flush=True)
        return
    print(json.dumps({"ready": True, "base_url": url, "model": model}), flush=True)
    while limit is None or limit > 0:
        if limit is not None:
            limit -= 1
        raw = sys.stdin.buffer.readline(262144)
        if not raw:
            break
        try:
            data = json.loads(raw)
            if binding and "embed" in data:
                result = embed(binding, data["embed"])
            elif data.get("model") != model or data.get("response_format") != {"type": "json_object"}:
                raise ValueError("outside_scope")
            else:
                result = generate(key, url, data)
        except Exception as exc:
            result = {"http": 0, "error": type(exc).__name__}
        print(json.dumps(result, ensure_ascii=True), flush=True)
        if result.get("http") != 200 or result.get("error"):
            break


if __name__ == "__main__":
    main()
