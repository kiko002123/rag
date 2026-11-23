# 真实评测本地运行清单

以下命令由资料持有人在本地执行。真实判分输入置于仓库外的 `KB_EVAL_REAL_DIR`，语料和完整采集留在本地。模型访问按已获批准的范围执行。 [数据边界例外](adr/ADR-A-data-boundary-exception.md) · [题集分离](adr/ADR-B-dataset-separation.md) · [知识缺口台账](adr/ADR-C-evidence-gaps.md)

## 1. baseline-historical（18 题，P0 签收门禁）

### 步骤 1 · 分开准备被测服务和评测工具

在 Linux 的项目仓库根目录执行 Bash 命令。将示例路径替换为本机的私有目录、试点部署环境文件和该次历史评测的语料快照。保持私有目录在仓库外，并沿用原评测的语料版本。

```bash
P0_REPO="$(git rev-parse --show-toplevel)"
P0_PRIVATE="/absolute/path/p0-private"
P0_DEPLOY_ENV="/absolute/path/rag-pilot.env"
P0_HISTORICAL_DOCS="/absolute/path/historical-corpus"
export KB_EVAL_REAL_DIR="$P0_PRIVATE/dev-real"
P0_STAMP="$(date +%Y%m%d-%H%M%S)"
P0_TOOL_TREE="$P0_PRIVATE/worktrees/tools-$P0_STAMP"

umask 077
mkdir -p "$KB_EVAL_REAL_DIR" "$(dirname "$P0_TOOL_TREE")"
git -C "$P0_REPO" fetch origin refs/heads/master:refs/remotes/origin/master tag pilot-baseline-e5e9bb8
P0_TOOL_COMMIT="$(git -C "$P0_REPO" rev-parse 'refs/remotes/origin/master^{commit}')"
git -C "$P0_REPO" worktree add --detach "$P0_TOOL_TREE" "$P0_TOOL_COMMIT"
test "$(git -C "$P0_TOOL_TREE" rev-parse HEAD)" = "$P0_TOOL_COMMIT"
```

评测代码固定为刚从 Gitee 拉取的 `master` 提交。测试服务从独立工作树构建。以下函数也供第 2 节复用。

```bash
p0_compose() {
  RAG_HTTP_PORT="$P0_PORT" docker compose \
    --project-directory "$P0_SUT_TREE" -f "$P0_SUT_TREE/compose.yaml" \
    --env-file "$P0_DEPLOY_ENV" -p "$P0_PROJECT" "$@"
}

p0_start() {
  P0_SUT_COMMIT="$1"
  P0_KB_DOCS="$2"
  P0_PORT="$3"
  P0_PROJECT="$4"
  P0_SUT_TREE="$P0_PRIVATE/worktrees/$P0_PROJECT"
  P0_RUN="$P0_PRIVATE/runs/$P0_PROJECT"
  mkdir -p "$P0_RUN" || return 1
  git -C "$P0_REPO" worktree add --detach "$P0_SUT_TREE" "$P0_SUT_COMMIT" || return 1
  test "$(git -C "$P0_SUT_TREE" rev-parse HEAD)" = "$P0_SUT_COMMIT" || return 1
  p0_compose up -d --build || return 1
  curl --fail --silent --show-error --retry 15 --retry-connrefused \
    "http://127.0.0.1:$P0_PORT/health" || return 1
  P0_RUNNER_IMAGE="$(p0_compose images -q app)" || return 1
  test -n "$P0_RUNNER_IMAGE"
}

p0_eval() {
  docker run --rm -i --network host --user "$(id -u):$(id -g)" \
    -e TZ=Asia/Shanghai -e KB_EVAL_REAL_DIR=/rubrics \
    -v "$P0_TOOL_TREE:/runner:ro" -v "$KB_EVAL_REAL_DIR:/rubrics" -v "$P0_RUN:/runs" \
    -w /runner "$P0_RUNNER_IMAGE" python "$@"
}

p0_ingest() {
  local p0_doc p0_count=0
  for p0_doc in "$P0_KB_DOCS"/*.docx; do
    test -f "$p0_doc" || continue
    p0_compose run --rm --no-deps -v "$P0_KB_DOCS:/baseline-docs:ro" \
      app python -m app.ingest "/baseline-docs/$(basename "$p0_doc")" || return 1
    p0_count=$((p0_count + 1))
  done
  test "$p0_count" -gt 0
}

p0_provenance() (
  set -o pipefail
  p0_compose config --format json | p0_eval -m eval.provenance \
    --sut-commit "$P0_SUT_COMMIT" --eval-tool-commit "$P0_TOOL_COMMIT" > "$P0_RUN/provenance.json"
)
```

从 `pilot-baseline-e5e9bb8` 解析提交并核对完整 SHA。以下命令退出码为 `0` 后再继续。

```bash
P0_BASELINE_COMMIT="$(git -C "$P0_REPO" rev-parse 'refs/tags/pilot-baseline-e5e9bb8^{commit}')"
test "$P0_BASELINE_COMMIT" = e5e9bb8a7872b30bcd25ad9fb014b51c40a7e0f0 &&
  p0_start "$P0_BASELINE_COMMIT" "$P0_HISTORICAL_DOCS" 18081 "rag-p0-baseline-$P0_STAMP"
```

`p0_eval` 从 `master` 工作树加载脚本，借用已构建镜像的 Python 和依赖。发给被测服务的请求走该服务的环回端口。

### 步骤 2 · 填原题组和扩展题组并校验

生成或复用本地 `original.yaml` 和 `expanded.yaml`。空表命令遇到同名文件会退出，保留现有标注。

```bash
p0_eval -m eval.datasets worksheet --output /rubrics/original.yaml 1 2 3 4 5 6 7 8 9
p0_eval -m eval.datasets worksheet --output /rubrics/expanded.yaml 1 2 3 4 5 6 7 8 9
```

原题组 9 题按原评测设计标注，扩展题组 9 题按扩展评测设计标注。各文件保留各自题号。先根据来源标注，再看系统输出，按第 17 章完成抽检。 [原题评测设计](evaluation-pilot.md) · [扩展评测设计](evaluation-expansion.md) · [判分规范](spec/kb-platform-spec.md#17-判分规范评测数据怎么写)

| 字段 | 填写内容 |
| --- | --- |
| `id`、`type`、`turns` | 题号、题型及用 `user` 逐轮填写的题面。题型为 `direct`、`clarify`、`insufficient`、`similar_confusion`、`multi_turn` |
| `expected_state` | `answer`、`clarify` 或 `insufficient` |
| `gold` | `locators` 的文档编号和标题路径。数字文档编号加引号。已知旧片段 UUID 可填入 `legacy_chunk_ids` |
| `required_points` | 3–6 个要点，每点填写 `id`、`kind`、`text`、`check`。`keywords` 用 `all_of` 和 `any_of`，`manual` 留待人工判定 |
| `applicability`、`forbidden` | 填适用条件和禁止项。相似案例题填写 `must_not_apply` |
| `clarify`、`insufficient` | 按预期状态填写 `must_cover`、`must_not_ask` 或 `must_say_missing`。其余可保留 `null` |
| `annotator`、`date`、`note` | 标注人、日期和裁决备注。无备注时填 `''` |

```bash
p0_eval -m eval.datasets lint --real-suite original
p0_eval -m eval.datasets lint --real-suite expanded
```

有 GNU Make 和相应 Python 依赖时，从评测工具工作树执行等效命令。

```bash
make -C "$P0_TOOL_TREE" eval-lint DATASET=baseline-historical SUITE=original
make -C "$P0_TOOL_TREE" eval-lint DATASET=baseline-historical SUITE=expanded
```

校验退出码 `0` 表示通过。报错以制表符分隔题号和字段，`-` 表示文件或整体结构层级，列表下标从 `0` 开始。

### 步骤 3 · 导入、记录追溯信息并各跑三次

```bash
p0_ingest
p0_provenance
```

确认两条命令成功，再采集每组的三次结果。采集报错只显示题号和字段名，失败记录留在本地。

```bash
p0_eval -m scripts.evaluate collect --real-suite original \
  --base-url "http://127.0.0.1:$P0_PORT" --output /runs --repeat 3 \
  --provenance /runs/provenance.json
p0_eval -m scripts.evaluate collect --real-suite expanded \
  --base-url "http://127.0.0.1:$P0_PORT" --output /runs --repeat 3 \
  --provenance /runs/provenance.json
```

摘要包含 `sut_commit`、`eval_tool_commit`、`config_sha256`、`embedding_model`、`generation_model`、`run_date` 和 `rubric_sha256`。配置哈希是展开后的 app/db 非秘密环境变量、镜像、构建参数、命令、入口和健康检查的规范化 SHA-256。摘要标识为 `dataset: baseline-historical`，`suite` 分别为 `original` 和 `expanded`。

### 步骤 4 · 完成待判项目并交接

按 `$P0_RUN/full/original/` 和 `$P0_RUN/full/expanded/` 内的采集，在各自 `manual.yaml` 里逐次把 `null` 填成 `true` 或 `false`。`checks.N.supported` 按引用能否支撑相应动作填写，`forbidden.N` 按是否遵守禁止项填写。

```bash
p0_eval -m scripts.evaluate finalize --real-suite original --output /runs
p0_eval -m scripts.evaluate finalize --real-suite expanded --output /runs
```

- **回传** `$P0_RUN/summary/original.json` 和 `$P0_RUN/summary/expanded.json`。
- **留在本地** 判分输入、`full/`、待判表、`provenance.json`、来源文档与部署环境文件。

第 002 轮对照仅作历史参考。报告中须注明外部模型可能已经变化。P0 对比与签收在收到这两份摘要之后进行。

## 2. dev-real-v2（9 题，P1 起独立回归）

### 步骤 1 · 准备独立运行和标注

从 P1 起，由资料持有人使用获准的目标服务提交和语料。复用第 1 节的 Bash 函数和从 `master` 准备评测工具的步骤，设置单独的提交、语料快照、项目名及端口。

```bash
P1_SUT_REF="REPLACE_WITH_P1_COMMIT_OR_TAG"
P1_KB_DOCS="/absolute/path/v2-corpus"
P1_SUT_COMMIT="$(git -C "$P0_REPO" rev-parse "$P1_SUT_REF^{commit}")"
test -n "$P1_SUT_COMMIT" &&
  p0_start "$P1_SUT_COMMIT" "$P1_KB_DOCS" 18082 "rag-p1-v2-$P0_STAMP"
```

生成或复用 `$KB_EVAL_REAL_DIR/dev-real-v2.yaml`。

```bash
p0_eval -m eval.datasets worksheet --output /rubrics/dev-real-v2.yaml 1 2 3 4 5 6 7 8 9
```

填写 `id`、`type`、`turns`、`expected_state`、`gold`、`required_points`、`applicability`、`forbidden`，按状态填写 `clarify` 或 `insufficient`，再填写 `annotator`、`date` 与 `note`。现场口径缺少可定位出处时，由资料持有人在对应必答点标记 `evidence: missing`。该点排除在命中数、总数和人工待判项目之外。

资料持有人在主仓库的 `$P0_REPO/eval/gaps.yaml` 本地登记必答点、所属案例、口径来源、确认时间及处理方式。处理方式为补案例修订或放弃。案例由资料持有人按版本流程修订和重新导入，之后再启用对应要点。 [知识缺口台账](adr/ADR-C-evidence-gaps.md)

### 步骤 2 · 单独校验并跑三次

```bash
p0_eval -m eval.datasets lint --real-suite dev-real-v2
```

有 GNU Make 和相应 Python 依赖时可执行等效命令。

```bash
make -C "$P0_TOOL_TREE" eval-lint DATASET=dev-real-v2
```

在校验、导入和追溯信息生成均成功后，从 v2 的独立运行目录采集三次。

```bash
p0_ingest
p0_provenance
p0_eval -m scripts.evaluate collect --real-suite dev-real-v2 \
  --base-url "http://127.0.0.1:$P0_PORT" --output /runs --repeat 3 \
  --provenance /runs/provenance.json
```

### 步骤 3 · 完成人工判分并交接

本地完成 `$P0_RUN/full/dev-real-v2/manual.yaml`，再写出 v2 的最终摘要。

```bash
p0_eval -m scripts.evaluate finalize --real-suite dev-real-v2 --output /runs
```

- **回传** `$P0_RUN/summary/dev-real-v2.json`，登记为 `dataset: dev-real-v2` 的独立回归结果。
- **留在本地** v2 判分输入、`full/`、待判表、`provenance.json`、来源文档、部署环境文件和 `eval/gaps.yaml`。

v2 成绩单独统计。P0 的 `compare` 入口会拒绝该题集。 [题集分离](adr/ADR-B-dataset-separation.md)

### 仓库卫生检查

在主仓库根目录执行。词表由资料持有人保存在仓库外，以 UTF-8 文本逐行登记。扫描覆盖 `origin` 所有已公布引用的可达提交，以及当前工作区已跟踪和未忽略的新文件。`WORKTREE` 行表示当前工作区。匹配成功的输出只有提交号或工作区标识、文件路径两列。

```bash
export KB_SCAN_WORDLIST="/absolute/path/repository-scan-words.txt"
make scan
make check SCAN=1
```
