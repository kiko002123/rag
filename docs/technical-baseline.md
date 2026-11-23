# 运维案例问答 RAG 首版 Linux 技术基线

本方案对应 [PRD v0.3](../PRD.md)。Windows 用于开发和浏览器访问。Linux 运行 FastAPI、Word 解析、检索和 PostgreSQL + pgvector。LangChain 负责串接检索和生成，大模型调用统一走阿里云百炼。对话和「查看相关案例」共享同一次检索的候选。

## 组件选型

| 环节 | 采用 | 用法 |
| --- | --- | --- |
| 解析 | Python 3.12、python-docx | 由应用镜像提供 Python。按原顺序提取段落和表格，记录案例编号、适用条件和原文位置。 [python-docx 文档](https://python-docx.readthedocs.io/en/latest/api/document.html) |
| 框架 | LangChain | 采用先检索、后按证据生成的流程。检索可以单独调用，便于评测召回、复用界面候选和定位失败环节。应用负责业务状态、出处校验和验收标准。 |
| 向量化 | `langchain-openai` 的 `OpenAIEmbeddings`、百炼 `text-embedding-v4` | 使用 `/embeddings`，显式指定 512 维和浮点输出，每批最多 10 个文本。入库和查询使用相同的模型与维度。 [百炼向量接口](https://help.aliyun.com/zh/model-studio/text-embedding-synchronous-api) · [LangChain 向量模型参考](https://reference.langchain.com/python/langchain-openai/embeddings/base/OpenAIEmbeddings) |
| 检索 | PostgreSQL 17、pgvector、`langchain-postgres` 的 `PGVectorStore` | 使用 `vector(512)` 和精确余弦搜索。首轮保留前 3 个片段，可按明确的业务系统或版本过滤。 [LangChain PGVectorStore](https://docs.langchain.com/oss/python/integrations/vectorstores/pgvectorstore) · [pgvector 检索](https://github.com/pgvector/pgvector#indexing) |
| 生成 | `langchain-openai` 的 `ChatOpenAI`、百炼 `qwen4-max` | 通过环境变量指定模型和百炼兼容端点。使用 `/chat/completions` 的 JSON Schema 输出，应用再校验业务状态和引用编号。 [百炼结构化输出](https://help.aliyun.com/zh/model-studio/qwen-structured-output) · [LangChain 对话模型](https://docs.langchain.com/oss/python/integrations/chat/openai) |
| API 和界面 | FastAPI、A 版 HTML 对话界面 | 回传业务状态、候选片段和原文位置。对话补充与候选选择可随问答提交，用户反馈写入 PostgreSQL。独立检索入口供评测使用。 [对话走查](ui-integration.md) · [FastAPI 请求模型](https://fastapi.tiangolo.com/tutorial/body/) |

## 模型配置与数据流

- 生成和向量客户端分别配置 `RAG_CHAT_BASE_URL`、`RAG_CHAT_API_KEY`、`RAG_CHAT_MODEL` 和 `RAG_EMBEDDING_BASE_URL`、`RAG_EMBEDDING_API_KEY`、`RAG_EMBEDDING_MODEL`、`RAG_EMBEDDING_DIMENSIONS`。试点可以给两个客户端配置同一个已授权的百炼工作空间和密钥。应用从 Linux 部署环境读取配置，仓库记录变量名和可公开的默认参数。
- 入库时，向量接口接收获准处理的案例文字片段和用于检索的标题、章节。问答时，向量接口接收问题及必要的已确认条件，生成接口接收问题、必要的对话上下文和命中的证据。原始 Word 文件、截图和案例的存储位置由部署环境管理。真实案例的外发范围确认后再导入。
- 入库切分保留动作和前置条件，保证送出的文本符合向量接口的输入上限。对每批结果检查数量、输入顺序和向量维度，校验通过后写入。替换向量模型或维度时，用同一套新配置重新生成全部文档向量，再切换查询配置。
- 给两个接口设定超时，记录请求阶段、耗时和错误类别。向量请求失败时提示暂时无法检索。生成请求失败时，界面仍可展示已经检索到的候选和出处。应用日志保留可定位问题的诊断信息，密钥和含内部内容的请求正文留在受控环境中。

## Linux 部署和资源

现有 Anolis OS 8.10 虚拟机配置为 4 vCPU、4 GiB 内存和 60 GiB 虚拟磁盘，作为单用户试点起点。Compose 管理 FastAPI 应用和 PostgreSQL 两个服务。Windows 浏览器访问应用，数据库供应用访问。Word 文件和数据库使用各自的持久化目录。两个模型的推理由百炼承担，虚拟机的重点是可用磁盘、数据库和应用内存，以及到百炼的 HTTPS 连通性。

部署前核实 Anolis 中的容器运行时、Compose、实际剩余磁盘和服务端口。单用户试点记录入库及连续问答时的内存峰值和各阶段耗时，按实测调整资源。若另建 Linux 来宾，可用 Docker 官方支持的 Ubuntu Server 24.04 LTS。 [Docker Ubuntu 安装支持](https://docs.docker.com/engine/install/ubuntu/#os-requirements)

## 入库与问答过程

1. **按原顺序解析 Word。** 当前资料清单有 23 份 DOCX，均有文字、表格及嵌入媒体，已识别 82 个 Word 表格与 291 个嵌入媒体条目。表格保留列名和行的关系。每个片段保留案例编号、标题、已知系统及版本、章节路径和文档内位置。截图保留在原文位置，关键信息仅在截图中时标注证据缺口。
2. **按章节切分和向量化。** 优先保留完整核对动作和适用条件。长章节沿段落或步骤边界拆分。以文件哈希、切分配置、向量模型和维度识别变化，重复导入更新同一份案例。
3. **检索同一套案例库。** 用问题和已确认的报表、系统等条件请求查询向量，在 pgvector 中返回最接近的 3 个片段，带上片段编号、章节和适用范围。界面、生成和评测复用这些候选。按适用条件进一步判断证据是否足以回答。
4. **按证据回答或追问。** 输出「回答」「追问」「依据不足」三种状态。回复引用片段编号，后端校验编号来自本次候选，再填入文档和原文位置。「营收报表没有数据」先区分整张空表和部分缺数。只有部分异常案例时，说明适用的检查和定位整张空表还缺的依据。用户选中案例后，沿用当前已确认的条件继续核对。

## 首轮评测

先固定 PRD 的 9 道题，记录期望状态、正确案例及章节、必须覆盖的核对动作。评测以业务章节定位证据，方便比较不同切分参数。

| 检查 | 怎么跑 | 怎么判 |
| --- | --- | --- |
| 模型联通 | 从 Linux 用合成数据各请求一次对话和向量接口，检查 HTTP 响应及响应体 | 对话返回预期文本。两条测试文本各返回一个 512 维浮点向量 |
| 解析与出处 | 抽查 00018、00016、00001 的章节、表格和出处，沿候选定位回原文 | 关键步骤和适用条件可从解析结果找到，引用位置与原文一致 |
| 检索 | 独立运行第 2 至 5、7、9 题，记录每题前 3 个片段 | 正确章节至少出现一次记命中。目标为 6/6，保留具体名次 |
| 端到端问答 | 用实际检索结果跑全部 9 题，按必答要点复核答案和出处 | 可回答题覆盖核对动作。第 1、8 题问对关键信息。第 6 题说明能检查什么，以及定位整张空表还缺什么 |
| 人工对照 | 把失败题的正确章节直接交给同一个生成模型 | 对照成功则查检索路径。对照仍失败则查证据充分性、提示词和生成表现 |

每次记录语料版本、切分参数、调用的模型标识、候选名次、回答结论和阶段耗时。首轮逐题复核，之后从更多案例补充真实问法、同义表达、相似系统和依据不足题。

### 模型接口联通记录

2026-11-22 从现有 Linux 虚拟机读取百炼配置，以 HTTPS 直接调用兼容接口。请求只使用合成文本。表中为单次模型接口耗时。

| 接口 | 实际模型 | 结果 | 单次耗时 |
| --- | --- | --- | --- |
| `/chat/completions` | `qwen4-max` | HTTP 200，返回预期短文本 | 2,615 ms |
| `/embeddings` | `text-embedding-v4` | HTTP 200，两条输入各返回 512 维浮点向量 | 413 ms |

### 合成案例端到端记录

2026-11-22 在现有 Anolis OS 虚拟机用独立 Compose 项目运行。应用镜像使用 Python 3.12.16，数据库使用 PostgreSQL 17.12 和 pgvector 0.8.7。虚拟机内下载 PyPI 依赖遇到问题，验收采用离线 wheel 构建的应用依赖镜像。 [运行与复现](../README.md)

| 检查 | 结果 | 单次请求耗时 |
| --- | --- | --- |
| Word 段落、表格和重复导入 | `SYN-001.docx` 导入两次后共 5 个片段，均为 512 维向量，重复检索的候选 ID 保持一致 | — |
| 独立检索和出处 | 「单楼栋部分缺数」在 3 个候选中排第 1，来源接口定位到 Word 正文块 5–7，保留表格列名和核对动作 | 485 ms |
| 部分缺数 | 返回 `answered`，给出抄表明细和应收台账两项核对动作，两项均引用适用章节 | 5,874 ms |
| 整张空表 | 返回 `insufficient_evidence`，说明缺少报表取数规则和生成任务记录等依据，核对动作列表为空 | 6,557 ms |

本次耗时是两道合成问答和独立检索的单次观测值。真实案例效果仍按 PRD 的 9 道题单独验收。

## 实施顺序

1. 已在 Linux 用合成案例验证容器、LangChain 客户端和 pgvector，跑通解析、入库、独立检索、生成与出处定位。
2. 按首轮评测方案确认外部模型调用范围、准备脱敏片段和出处映射。先拿到 6 道可直接回答题的召回记录，再用同一份索引完成全部 9 道题的问答评测。 [真实业务评测方案](evaluation-pilot.md)
3. 已将同一套检索和生成接入对话引导界面，用合成案例走查提问、追问、候选选择、定位出处和反馈。 [对话走查](ui-integration.md)

按失败样本一次改一个环节。关键步骤未进索引时修解析或切分。报表名、错误码等精确词经常漏召回时比较向量与关键词混合检索。正确证据经常排在候选末位时测试重排。正确证据送达后仍答错时，优先对照生成约束和模型表现。出现实测规模或延迟瓶颈后，再用同一批题比较 HNSW 的召回和耗时。
