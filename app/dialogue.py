"""Shared retrieval binding and a public, allow-listed description of an active dialogue."""
import os
from html import escape

from app.pilot_config import CONFIG
from src.kb.retrieval import HybridRetriever, PROFILES, load_retrieval


def profile_from_env():
    profile = os.getenv("RAG_RETRIEVAL_PROFILE") or CONFIG["retrieval"]["profile"]
    if profile not in PROFILES:
        raise ValueError("invalid retrieval profile")
    return profile


def install(state, index, model, profile, *, storage, reranker=None):
    """Only the storage, embeddings and generation adapters vary between entries."""
    if profile not in PROFILES:
        raise ValueError("invalid retrieval profile")
    state.dialogue = True
    state.storage = storage
    state.retrieval = HybridRetriever(index, load_retrieval(), profile, model, reranker)


def effective(state=None):
    # CLI reports this process's settings, never claims to inspect a remote service.
    retrieval = getattr(state, "retrieval", None)
    if state is None:
        profile = profile_from_env()
        storage = "postgres"
        rerank = bool(os.getenv("RAG_RERANK_URL"))
    else:
        profile = retrieval.profile if retrieval else "vector"
        storage = state.storage
        rerank = bool(retrieval and retrieval.reranker)
    cfg = retrieval.config if retrieval else load_retrieval()
    ask = CONFIG["retrieval"]["top_k"]
    legacy = storage == "postgres" and profile == "vector" and not retrieval
    return {"status": "effective", "origin": "startup" if state is None else "runtime",
            "storage": storage, "profile": profile, "keyword": profile != "vector",
            "candidate_limit": ask if legacy else cfg.candidate_limit,
            "result_limit": ask if legacy else cfg.result_limit,
            "answer_limit": ask if legacy else min(ask, cfg.result_limit, cfg.candidate_limit),
            "per_case": None if legacy else max(cfg.per_case, 1 + cfg.nested_companions),
            "case_backfill": cfg.case_backfill if profile != "vector" else "off",
            "parent_context": not legacy and cfg.parent_context,
            "rerank": profile in {"filtered", "rerank"} and rerank}


def inspector(state):
    info = effective(state)
    unit = " 个案例" if info["case_backfill"] == "steps" else " 条"
    return ('<details id="retrieval-settings">'
            '<summary>检索配置 · ' + escape(info["profile"]) + ' · 最多 '
            + str(info["answer_limit"]) + unit + '</summary>'
            + f'索引 {escape(info["storage"])} · 每路召回上限 {info["candidate_limit"]} · '
              f'融合返回上限 {info["result_limit"]} · 每案例上限 {info["per_case"]} · '
              f'步骤回填 {"开" if info["case_backfill"] == "steps" else "关"} · '
              f'父块 {"开" if info["parent_context"] else "关"} · 重排 {"开" if info["rerank"] else "关"}'
            + '</details>')
