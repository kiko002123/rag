# 运维案例问答 RAG

用运维案例帮助新同事核对现场问题。当前提供 Linux 合成语料试点，涵盖 Word 解析、向量入库、独立检索和带出处的问答。 [产品需求](PRD.md) · [技术基线](docs/technical-baseline.md) · [交互原型](prototype/index.html)

[生命周期台账](docs/lifecycle.md) · [真实业务评测方案](docs/evaluation-pilot.md) · [基线评测结果](docs/evaluation-run-001.md) · [回归与扩展结果](docs/evaluation-run-002.md) · [对话走查](docs/ui-integration.md)

## 在 Linux 复现

需要 Docker、Compose，以及可访问两个模型的阿里云百炼工作空间。复制模板，在 Linux 上填入数据库密码、兼容接口地址和密钥。连接同一工作空间时，可为两个客户端填相同的地址和密钥。默认模型是 `qwen4-max` 和 `text-embedding-v4`，向量维度固定为 512。

```sh
cp .env.example .env
chmod 600 .env
# 填写 .env 后启动
docker compose up -d --build
curl --fail --retry 20 --retry-delay 1 --retry-connrefused http://127.0.0.1:18080/health
docker compose exec -T app python scripts/smoke.py
```

脚本生成一份有分节和表格的合成 Word，导入两次，验证独立检索、源片段定位和两类回答。它会调用外部模型。完成后打开 [对话首页](http://127.0.0.1:18080/)。重复导入同名 Word 时，数据库在全部向量生成且校验后替换已有片段。模型名变化时，检索只读取当前模型生成的向量，切换前需要准备对应的索引内容。

## API

| 路由 | 用途 |
| --- | --- |
| `GET /` | A 版对话界面 |
| `GET /health` | 服务启动检查 |
| `POST /retrieve` | 接收 `question`，返回按余弦距离排序的前 3 个候选 |
| `POST /ask` | 接收 `question`。可选 `context`（此前用户描述）和 `selected_source_id`（选中的候选）。返回答复编号、回答状态、核对动作、缺失信息及本次候选。 |
| `GET /sources/{chunk_id}` | 查看引用对应的文件、章节、正文块范围和片段原文 |
| `POST /feedback/{answer_id}` | 接收 `rating`，按答复编号保存反馈 |
| `GET /docs` | Swagger UI |

```sh
curl --fail http://127.0.0.1:18080/ask \
  -H 'Content-Type: application/json' \
  --data '{"question":"虚构园区的月度营收汇总只有北楼本月应收缺数，其他楼栋均有数据，先核对什么？"}'
```

回答中的 `source_ids` 可直接查来源接口。Word 正文块从 1 开始，按文档主正文中段落与表格的顺序计数。模型输出必须符合约定格式，核对动作的引用必须来自本次候选。生成失败时 API 返回已检索的候选，便于继续查看原文。

默认只监听 Linux 本机回环地址。Windows 可通过 SSH 端口转发访问对话首页和 Swagger UI。

```sh
ssh -N -L 18080:127.0.0.1:18080 user@linux-host
```

默认试点使用合成案例。真实案例评测使用独立实例，按已确认的范围装载脱敏语料。 [数据流和验收标准](docs/technical-baseline.md) · [首轮评测方案](docs/evaluation-pilot.md)

## 本地评测

Windows 在仓库根目录运行 `.\scripts\p6a-compare.cmd`，可离线比较两份合成摘要。已有两份同题集摘要时，指定 `--scope dev` 或 `--scope test`，并用 `--baseline` 和 `--current` 传入汇总文件。Linux 命令、开发汇总导出和退出码见 [P6a 评测摘要契约](docs/contracts/P6a评测摘要契约.md)。

采集和逐题判分使用 `python -m scripts.evaluate collect` 与 `python -m scripts.evaluate finalize`。真实资料和外部模型调用按获批范围执行，原始记录留在本地。历史基线执行与交接见 [P0 本地流程](docs/evaluation-p0-local.md)。

## 本地 Word 来源体检

`python -B -m src.kb connector test local_folder` 可离线验证 P2 的本地连接器。合成 Word 的生成、来源预检、临时同步、撤回及迁移对照见 [P2 本地来源接入契约](docs/contracts/P2本地来源接入契约.md)。

## 离线安装 Python 依赖

如果虚拟机下载 PyPI 包遇到问题，在网络可用的环境下载适配目标 Linux 架构和 Python 3.12 的 wheel。将 `wheelhouse/` 和仓库的 `requirements.txt` 放在 Linux 上的单独目录。虚拟机需已有 `python:3.12-slim` 基础镜像。

```sh
docker build --network=none -t rag-python-wheelhouse -f - . <<'DOCKER'
FROM python:3.12-slim
ENV PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/requirements.txt
RUN --mount=type=bind,source=wheelhouse,target=/wheels pip install --no-cache-dir --find-links=/wheels -r /tmp/requirements.txt && pip check
DOCKER
```

回到仓库目录，从本地依赖镜像构建应用。运行时仍需访问百炼模型 API。

```sh
RAG_PYTHON_IMAGE=rag-python-wheelhouse docker compose up -d --build
```
