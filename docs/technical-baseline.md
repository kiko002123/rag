# 运维案例问答 RAG 首版 Linux 技术方案

本方案对应 [PRD v0.3](../PRD.md)。Windows 用于开发和浏览器展示，Word 入库、检索、生成、评测及服务部署在 Linux。首版采用 Haystack、PostgreSQL + pgvector、Ollama 和 FastAPI，以 Docker Compose 描述部署。对话和「查看相关案例」共享同一次检索的候选。

## 已核实的条件

- 本地资料目录有 23 份 DOCX。23 份都有可提取文字、表格和嵌入媒体，合计识别到 82 个 Word 表格与 291 个嵌入媒体条目。适用条件可能位于文档属性表，核对步骤和截图分布在正文。
- 当前可见的 VMware Workstation 虚拟机控制台显示 Anolis OS 8.10 x86_64。虚拟机配置为 4 vCPU、4 GiB 内存和 60 GiB 虚拟磁盘。控制台处于登录提示，来宾内部实际剩余磁盘、容器运行时和 GPU 可见性待核实。
- 当前开发机约 16 GiB 内存，使用 Intel Iris Xe 集显。家庭宿主机按用户提供的 32 GB 内存、10 核 10 线程及 RTX 5060 预算设计。桌面 RTX 5060 官方规格为 8 GB 显存。 [NVIDIA RTX 5060 规格](https://www.nvidia.com/en-gb/geforce/graphics-cards/50-series/rtx-5060-family/)
- 原始 Word、解析片段、向量和含内部内容的评测日志在部署环境处理和保存。仓库交付代码、配置样例、方案与可公开的评测规格或汇总。

## 框架选择

**选择 Haystack 的管线和官方集成。** 把 Word 入库、独立检索和回答生成做成可分别运行的步骤。检索返回的候选可以交给模型，也可以直接交给界面和评测。应用负责 Word 中的章节与表格映射、案例编号、适用性判断、引用校验和项目自己的验收题。框架提供嵌入、文档存储、召回和模型调用。 [Haystack 管线](https://docs.haystack.deepset.ai/docs/pipelines) · [Haystack 自定义组件](https://docs.haystack.deepset.ai/docs/custom-components)

LlamaIndex 有适合快速搭建文档问答的引用查询引擎和 PostgreSQL 向量存储。LangChain 也有基础 RAG 快速路径，LangGraph 适合需要控制复杂分支和状态的流程。本项目需要让前端浏览候选、逐题查看检索排名，并能把同一批证据原样交给生成或评测。Haystack 的显式管线和历史 PostgreSQL 运维经验符合这一要求。 [LlamaIndex 引用查询](https://developers.llamaindex.ai/python/examples/query_engine/citation_query_engine/) · [LangChain 与 LangGraph 官方指南](https://docs.langchain.com/oss/python/learn)

## 组件选型

| 环节 | 建议采用 | 用途和选择依据 |
| --- | --- | --- |
| 入库 | Python 3.12、python-docx、Haystack 文档组件 | 应用镜像提供 Python。按原顺序读取段落和表格，再将带出处的片段交给框架的向量化和写入组件。 [python-docx 文档](https://python-docx.readthedocs.io/en/latest/api/document.html) |
| 向量化 | Haystack Sentence Transformers 集成、BAAI/bge-small-zh-v1.5 | 在 Linux CPU 上为中文问题与案例片段生成 512 维向量。模型版本和输入方式记录到实验配置。 [Haystack 文档向量化](https://docs.haystack.deepset.ai/docs/sentencetransformersdocumentembedder) · [BAAI 模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5) |
| 存储与检索 | PostgreSQL 17、pgvector、Haystack PgvectorEmbeddingRetriever | 用 SQL 管理片段、出处、元数据和向量。精确余弦搜索作为基线，候选前 3 名可直接用于回答和评测。可以对明确已知的业务系统或版本过滤。 [Haystack pgvector 检索](https://docs.haystack.deepset.ai/docs/pgvectorembeddingretriever) · [pgvector 索引说明](https://github.com/pgvector/pgvector#indexing) |
| 生成 | Ollama、Qwen3-4B-Instruct-2507 Q4_K_M、Haystack OllamaChatGenerator | 第一轮约束输出为回答、追问或依据不足。模型包约 2.5 GB，实际内存和耗时以 Linux 试跑为准。 [Linux Ollama](https://docs.ollama.com/linux) · [模型版本](https://ollama.com/library/qwen3:4b-instruct-2507-q4_K_M) · [Haystack Ollama 集成](https://docs.haystack.deepset.ai/reference/integrations-ollama) |
| API 和界面 | FastAPI、现有 HTML 对话界面 | 从 Windows 浏览器访问 Linux 服务。接口返回回答和用于展示的候选与原文定位，独立的检索入口用于评测。 [FastAPI 请求模型](https://fastapi.tiangolo.com/tutorial/body/) |

## Linux 部署和资源

Compose 管理应用、PostgreSQL 与 Ollama。应用对开发机或内网浏览器提供 Web 和 API。数据库和模型端点供应用访问。文档、数据库和模型缓存使用各自的持久化数据目录。现有 Anolis OS 作为首个验证环境，先核实其可用的容器引擎和 Compose。若另建虚拟机，Ubuntu Server 24.04 LTS 是有 Docker 官方安装支持的备选。Docker 的 RHEL 8 文档对应 RHEL，Anolis 上的实际兼容性以验证为准。 [Docker Ubuntu 安装支持](https://docs.docker.com/engine/install/ubuntu/#os-requirements) · [Docker RHEL 安装支持](https://docs.docker.com/engine/install/rhel/#os-requirements)

| 环境 | 资源起点 | 用途 |
| --- | --- | --- |
| 现有 Anolis 虚拟机 | 4 vCPU、4 GiB、60 GiB 虚拟磁盘 | 先验证容器运行、Word 入库、pgvector 和独立检索。根据实测内存分阶段启动服务。 |
| 32 GB 宿主上的 Linux VM | 建议从 4–6 vCPU、12 GiB 内存起，保留宿主余量。新建时可规划 60–80 GiB SSD，已有磁盘先看可用空间 | 跑完整 CPU 基线和单用户问答，分别测冷启动、连续问答、内存峰值和首轮评测。内存有实际压力时再调整。 |
| 可访问 RTX 5060 的 Linux | 8 GB 显存。先试 4B 量化、短上下文和单路请求 | 优先降低生成耗时。4B 延迟可接受而回答质量不足时，再用相同问题和上下文试 8B 量化，记录显存和耗时。 |

现有 VMware Workstation 虚拟机按 CPU 安排。启用了虚拟 3D 显示仅说明显示配置。GPU 推理以 Linux 部署环境能识别实际 GPU、容器能使用 GPU 和 Ollama 实际加载在 GPU 上为依据。若家庭机用于 GPU 推理，推荐在能直接访问 RTX 5060 的 Linux 环境运行 Ollama。FastAPI、数据库与 Ollama 可同机部署，也可通过配置连接受控内网中的 Linux 模型服务。 [Ollama NVIDIA 支持](https://docs.ollama.com/gpu) · [Docker Compose GPU](https://docs.docker.com/compose/how-tos/gpu-support/) · [Ollama 查看模型运行设备](https://docs.ollama.com/faq#how-can-i-tell-if-my-model-was-loaded-onto-the-gpu)

## 入库与问答过程

1. **按原顺序解析 Word。** 读取段落及表格，识别标题和编号步骤。表格内容保留列名和行的关系。每段记录案例编号、标题、系统及版本、章节路径和文档内位置，已有适用条件一并保留。对截图保留所在章节及回看入口。遇到关键信息仅在图片中的情况，标注证据缺口，由评测决定是否给相关章节增加 OCR。
2. **按章节切分。** 一段尽量保留完整核对动作及其前置条件。长章节按段落或步骤边界拆分，片段附文档标题和章节路径。以向量模型的 512 token 输入上限检查文本，包含标题前缀和特殊 token，避免文本末尾被截断。以文件哈希和模型版本识别变化，重复导入时更新同一份案例。
3. **返回可核对的候选。** 将新问题和已确认的系统、报表等信息组成检索输入。通过 Haystack 在 pgvector 中按余弦相似度做精确搜索。候选包含片段编号、章节、摘要和适用范围。前 3 名用于首轮评测和回答上下文，候选排序与证据是否足以回答分别判断。
4. **按证据生成回答。** 向本地模型提供问题、已确认信息和候选片段。输出为「回答」「追问」「依据不足」三种状态，回答附片段编号。后端校验编号属于本次检索，原文名称和位置由后端填入。选中一个候选后，带着当前对话已确认的信息继续，适用性仍由案例和现场条件共同决定。 [Ollama 结构化输出接口](https://docs.ollama.com/api/chat)

## 首轮评测

先固定 PRD 的 9 道题，记录预期行为、正确案例与章节、必须覆盖的核对动作。测试用例中引用的是业务章节，即使调整切分边界，也能对照同一处依据。

| 检查 | 怎么跑 | 怎么判 |
| --- | --- | --- |
| 解析与出处 | 抽查 00018、00016、00001 的章节、表格和出处，从片段定位返回 Word 核对 | 关键文字和适用条件能从解析结果找到，出处对应真实章节 |
| 检索 | 先独立运行 2 至 5、7、9 共 6 道可直接回答的题，记录每题前 3 个片段 | 正确章节至少出现一次记命中。目标为 6/6，并保留具体名次 |
| 端到端问答 | 用真实检索结果跑全部 9 道题。按每题必答要点核对回答和出处 | 可回答题覆盖核对动作。第 1、8 题问对关键信息。第 6 题说明能核对的内容，以及定位空表原因缺少的依据 |
| 人工对照 | 针对失败题，把人工确认的正确章节直接交给同一个生成模型，再看回答 | 对照成功时检查检索路径。对照后仍失败时，检查证据是否充分、提示词或生成模型表现 |

每次保存语料版本、切分参数、模型版本、候选名次、回答结论、检索与生成耗时。首轮逐题复核。9 道题是试点验收和回归样本，后续可从更多案例补真实问法、同义表达、相似系统和依据不足的题。

## 实施顺序和优化依据

1. 在 Linux 验证容器运行环境，再实现 Word 解析和可独立运行的 Haystack + pgvector 检索。核实 23 份文档的处理结果与三篇评测来源定位，生成首份 6 道可回答题的候选记录。
2. 在有足够资源的 Linux 上试跑生成模型，分别测模型首次加载和连续问答耗时。对照人工标注看答案质量，再完成 9 道题的端到端评测。实际预算依据内存峰值、生成耗时和逐题回答结果调整。
3. 将同一套检索和回答接入原型，走查提问、追问、选候选、打开原文和反馈。

根据失败样本一次改一个环节。关键步骤没进索引时先修解析或切分。错误码、报表名等精确词找不到时测试稠密向量加关键词的混合检索。正确证据经常排在候选末位时测试重排。正确章节已经送达模型而回答仍错误时，检查证据约束与生成表现。检索确实出现规模或延迟瓶颈后，再用同一批题比较 HNSW 的召回和耗时。 [pgvector 官方文档](https://github.com/pgvector/pgvector#indexing)
