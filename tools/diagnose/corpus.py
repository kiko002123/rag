"""Synthetic DOCX source and in-memory adapter for the P2b preview."""
import math
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from docx import Document

from app import api
from app.store import CaseStore
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.domain import RankedChunk
from src.kb.enrich import load_processing
from src.kb.providers.local_preview import LocalPreview, MODEL
from app.dialogue import install, profile_from_env
from src.kb.retrieval import index_terms, step_map
from src.kb.sync import prepare_source


# All names, conditions and procedures are invented for this diagnostic run.
EXAMPLES = [
    ("星桥日报", "整张空白", "一个区域的记录都看不到", "查看星桥日报日历标记和汇总任务记录"),
    ("星桥日报", "部分缺数", "只少了西区的几条记录", "核对星桥日报西区的区域筛选范围"),
    ("星桥日报", "数字对不上", "总额与分项相加的结果不符", "比对星桥日报分项与合计的舍入位数"),
    ("海棠月报", "整张空白", "所有行都消失了", "核对海棠月报月结标记和归档日期"),
    ("海棠月报", "部分缺数", "仅北区缺了几行", "检查海棠月报北区的汇总批次"),
    ("海棠月报", "数字对不上", "合计比台账多出一截", "查询海棠月报历史结转列的统计范围"),
    ("青羽看板", "刷新超时", "转圈很久才出现错误", "检查青羽看板刷新队列的等待时间"),
    ("青羽看板", "刷新失败", "按下按钮立刻出现警告", "查看青羽看板刷新记录的校验结果"),
    ("云帆终端", "同步延迟", "几分钟后才收到新消息", "记录云帆终端最后一次同步的时间差"),
    ("云帆终端", "同步中断", "再也没有收到新消息", "查看云帆终端同步通道的连接状态"),
    ("琥珀标签机", "打印模糊", "字符像蒙了一层雾", "观察琥珀标签机测试页的边缘清晰度"),
    ("琥珀标签机", "打印偏移", "字跑到纸张外面", "核对琥珀标签机纸张边界和定位刻度"),
    ("白鹭屏幕", "画面闪烁", "画面一亮一暗", "检查白鹭屏幕的显示频率"),
    ("白鹭屏幕", "画面冻结", "画面停在上一帧", "查看白鹭屏幕最后一帧的时间戳"),
    ("月桂计时器", "计时中断", "计数走到一半停了", "检查月桂计时器的供电指示灯"),
    ("蓝莓终端", "登录失败", "始终进不去", "查看蓝莓终端的登录提示"),
]


def synthetic(folder: Path):
    for number, (name, condition, symptom, step) in enumerate(EXAMPLES, 1):
        doc = Document()
        doc.add_heading("文档属性", 1)
        table = doc.add_table(rows=0, cols=2)
        release = "已发布" if number <= 12 else "待核实" if number <= 15 else "草稿"
        for key, value in (("案例标题", name + condition), ("文档编号", f"SY-{number:02}"),
                           ("所属系统", "演练平台"), ("发布状态", release)):
            left, right = table.add_row().cells
            left.text, right.text = key, value
        doc.add_heading("问题描述", 1)
        doc.add_paragraph(f"{name}{condition}，{symptom}。")
        doc.add_heading("处理步骤", 1)
        if number % 4 != 0:
            doc.add_paragraph(f"仅适用于{name}{condition}。")
        doc.add_paragraph(step + "。")
        if number == 9:
            doc.add_paragraph("需管理员重启演练进程。")
        if number == 10:
            doc.add_paragraph("账号：synthetic_quarantine_marker")
        if number == 11:
            doc.add_heading("原因分析", 1)
            doc.add_paragraph("用于演练长章节分块的背景材料。" * 80)
        doc.save(folder / f"synthetic-{number:02}.docx")


def prepare_both(folder: Path):
    policy = SourcePolicy(id="diagnosis", type="local_folder", path=str(folder.absolute()),
                          permission_mode="all_visible", doc_type="case",
                          exclude=["~$*", "*/~$*", "test", "holdout", "field-sample",
                                   "*/test", "*/holdout", "*/field-sample"])
    connector = LocalFolder()
    refs = connector.list_documents(policy)
    if not refs:
        raise ValueError("no_documents")
    rules = load_processing(block_review=True)
    groups = {}
    for gate in ("published_only", "allow_unknown"):
        source = policy.model_copy(update={"release_gate": gate})
        groups[gate] = prepare_source(connector, source, refs, rules)
    if [doc.content_hash for doc in groups["published_only"]] != [
            doc.content_hash for doc in groups["allow_unknown"]]:
        raise ValueError("source_changed")
    return groups


def unit(vector):
    length = math.hypot(*vector)
    return {i: x / length for i, x in enumerate(vector) if x}


class MemoryIndex:
    """Use the same token/index inputs as PG, without a credential or database."""
    def __init__(self, docs, provider, *, header=True):
        self.rows = {}
        self.vectors = {}
        self.terms = {}
        self.parent_text = {}
        for doc in docs:
            if not doc.eligible:
                continue
            key = doc.ref.document_id
            for block in doc.blocks:
                meta = dict(block.metadata, kb_document_id=key, source_file=doc.ref.external_id)
                self.rows[block.chunk_id] = RankedChunk(block.chunk_id, block.text, meta, None)
                text = (block.embedding_text or block.text) if header else block.text
                self.vectors[block.chunk_id] = unit(provider.vector(text))
                self.terms[block.chunk_id] = index_terms(text)
                self.parent_text[block.chunk_id] = doc.parents[meta["parent_id"]]

    def without(self, excluded):
        subset = MemoryIndex([], None)
        for key, hit in self.rows.items():
            if hit.metadata["kb_document_id"] != excluded:
                subset.rows[key] = hit
                subset.vectors[key] = self.vectors[key]
                subset.terms[key] = self.terms[key]
                subset.parent_text[key] = self.parent_text[key]
        return subset

    def ranking(self, vector):
        query = unit(vector)
        scores = [(1 - sum(x * values.get(i, 0) for i, x in query.items()), key)
                  for key, values in self.vectors.items()]
        return [replace(self.rows[key], distance=distance) for distance, key in sorted(scores)]

    @staticmethod
    def matches(row, scope):
        meta = row.metadata
        return ((not scope.model or scope.model == MODEL)
                and (not scope.system or meta.get("system") == scope.system)
                and (not scope.doc_type or meta.get("doc_type") == scope.doc_type)
                and (not scope.strict_project or not scope.project or meta.get("project_key") == scope.project))

    async def vector(self, vector, scope, limit):
        return [hit for hit in self.ranking(vector) if self.matches(hit, scope)][:limit]

    async def keyword(self, terms, scope, limit):
        # PG stores distinct encoded tokens with uniform weight. For a disjunction
        # each matching position supplies one cover to ts_rank_cd.
        tokens, exact = set(terms.tokens), set(terms.exact)
        ranked = []
        for key, stored in self.terms.items():
            count = len(tokens.intersection(stored.tokens))
            if count and self.matches(self.rows[key], scope):
                ranked.append((-len(exact.intersection(stored.exact)), -count, key))
        return [self.rows[key] for _, _, key in sorted(ranked)[:limit]]

    async def related_sections(self, anchors, scope):
        docs = {row.metadata.get("kb_document_id") for row in anchors}
        return sorted((row for row in self.rows.values() if self.matches(row, scope)
                       and row.metadata.get("kb_document_id") in docs
                       and row.metadata.get("section_kind") in ("steps", "diagnosis", "symptom")),
                      key=lambda row: (row.metadata["block_start"], row.id))

    async def related_steps(self, anchors, scope):
        eligible = [hit for hit in self.rows.values() if self.matches(hit, scope)
                    and hit.metadata.get("section_kind") == "steps"]
        eligible.sort(key=lambda hit: (hit.metadata["block_start"], hit.id))
        return list(step_map(anchors, eligible).values())

    async def parents(self, chunks):
        return {hit.id: self.parent_text[hit.id] for hit in chunks}

    async def source(self, chunk_id, model):
        hit = self.rows.get(str(chunk_id))
        if hit is None or model != MODEL:
            return None
        metadata = dict(hit.metadata)
        return dict(content=hit.page_content, source_file=metadata.pop("source_file"),
                    langchain_metadata=metadata)


class TrialCases(CaseStore):
    async def save_feedback(self, answer_id, rating):
        self.feedback = (answer_id, rating)


def attach(state, index, provider):
    settings = SimpleNamespace(embedding_model=MODEL, embedding_dimensions=provider.dimensions,
                               embeddings=lambda: provider)
    state.cases = TrialCases(None, settings)
    install(state, index, MODEL, profile_from_env(), storage="memory")
    state.local_preview = True
    state.chat = provider


def local_provider():
    return LocalPreview(api.CONFIG["embedding"]["dim"])


def trial_app(documents, provider, metrics, *, chat_session=None, label=None):
    @asynccontextmanager
    async def lifespan(app):
        attach(app.state, MemoryIndex(documents, provider), provider)
        app.state.diagnostic_inspector = True
        app.state.telemetry = metrics
        if chat_session is None:
            yield
            return
        app.state.local_preview = False
        app.state.llm_trial = True
        app.state.trial_label = label
        async with chat_session() as chat:
            app.state.chat = chat
            yield

    app = api.create_app(lifespan)
    if chat_session is not None:
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        from starlette.responses import Response

        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])

        @app.middleware("http")
        async def same_origin(request, call_next):
            if request.method == "POST" and request.headers.get("origin") != str(request.base_url).rstrip("/"):
                return Response(status_code=403)
            response = await call_next(request)
            response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
            return response
    return app
