# P0 阶段二本地运行清单

阶段一搭建了判分、脱敏摘要和本地验收入口。阶段二由数据持有人在 Linux 上对标签 `pilot-baseline-e5e9bb8` 运行原题组和扩展题组，每题各三次。判分输入和逐次采集文件保存在仓库外。

## 1. 准备基线服务和工作目录

从含阶段一代码的仓库根目录执行。将三个示例路径替换为本机的私有目录、现有试点部署环境文件和用于复现试点评测的已授权 Word 语料目录。该语料目录应只放本次基线要索引的文档，包括复现扩展组所需的合成案例。

```bash
P0_REPO="$(git rev-parse --show-toplevel)"
P0_PRIVATE="/absolute/path/p0-private"
P0_DEPLOY_ENV="/absolute/path/rag-pilot.env"
P0_KB_DOCS="/absolute/path/baseline-word-documents"
export KB_EVAL_REAL_DIR="$P0_PRIVATE/dev-real"
P0_STAMP="$(date +%Y%m%d-%H%M%S)"
P0_TAG_TREE="$P0_PRIVATE/worktrees/e5e9bb8-$P0_STAMP"
P0_RUN="$P0_PRIVATE/runs/e5e9bb8-$P0_STAMP"
P0_PROJECT="rag-p0-baseline-$P0_STAMP"
P0_PORT=18081

umask 077
mkdir -p "$KB_EVAL_REAL_DIR" "$P0_RUN" "$(dirname "$P0_TAG_TREE")"
git -C "$P0_REPO" worktree add --detach "$P0_TAG_TREE" pilot-baseline-e5e9bb8
git -C "$P0_TAG_TREE" rev-parse --short HEAD
```

最后一行应输出 `e5e9bb8`。如果本地尚无标签，先运行 `git -C "$P0_REPO" fetch origin tag pilot-baseline-e5e9bb8`。使用一个空闲的环回端口启动独立 Compose 项目，确保该服务使用标签中的应用代码。

```bash
p0_compose() {
  RAG_HTTP_PORT="$P0_PORT" docker compose \
    --project-directory "$P0_TAG_TREE" -f "$P0_TAG_TREE/compose.yaml" \
    --env-file "$P0_DEPLOY_ENV" -p "$P0_PROJECT" "$@"
}

p0_compose up -d --build
curl --fail --silent --show-error --retry 15 --retry-connrefused \
  "http://127.0.0.1:$P0_PORT/health"
P0_RUNNER_IMAGE="$(p0_compose images -q app)"

p0_eval() {
  docker run --rm --network host --user "$(id -u):$(id -g)" \
    -e KB_EVAL_REAL_DIR=/rubrics \
    -v "$P0_REPO:/runner:ro" -v "$KB_EVAL_REAL_DIR:/rubrics" -v "$P0_RUN:/runs" \
    -w /runner "$P0_RUNNER_IMAGE" python "$@"
}
```

`p0_eval` 使用已构建镜像中的 Python 和依赖，从当前仓库加载阶段一的评测脚本。评测请求发往标签启动的服务。本机已有 GNU Make 和安装了仓库依赖的 Python 时，以下每步也给出了对应 `make` 命令。

## 2. 生成并填写空白标注表

```bash
p0_eval -m eval.datasets worksheet --output /rubrics/original.yaml 1 2 3 4 5 6 7 8 9
p0_eval -m eval.datasets worksheet --output /rubrics/expanded.yaml 1 2 3 4 5 6 7 8 9
```

有 GNU Make 的等效入口如下。

```bash
make eval-worksheet OUTPUT="$KB_EVAL_REAL_DIR/original.yaml" IDS='1 2 3 4 5 6 7 8 9'
make eval-worksheet OUTPUT="$KB_EVAL_REAL_DIR/expanded.yaml" IDS='1 2 3 4 5 6 7 8 9'
```

每题一条，用两个文件各自的历史题号。原题组依据 [原题评测设计](evaluation-pilot.md)，扩展题组依据 [扩展评测设计](evaluation-expansion.md)。先根据来源文档填好口径，再看系统输出。按第 17 章由另一位熟悉业务的人抽检 30%，分歧写入 `note`。

| 字段 | 要填写的内容 |
| --- | --- |
| `id`、`type`、`turns` | 保留题号与每轮提问原话。题型从 `direct`、`clarify`、`insufficient`、`similar_confusion`、`multi_turn` 选取。每轮用一个 `user` 条目 |
| `expected_state` | `answer`、`clarify` 或 `insufficient` |
| `gold` | 填文档编号和标题路径。文档编号为数字时加引号。有多个正确出处则逐条列出。`legacy_chunk_ids` 可补填已知旧片段 UUID 用于 P0。确实没有定位符的追问或依据不足题可将 `locators` 设为 `[]` |
| `required_points` | 3–6 个独立要点，每个填写 `id`、`kind`、`text`、`check`。`kind` 为 `action`、`applicability`、`interpretation`、`escalation` 或 `clarify_option`。`keywords` 填 1–3 个 `all_of` 组，每组的 `any_of` 是同义词列表。`manual` 可删去 `all_of` 或填 `[]` |
| `applicability`、`forbidden` | 分别写适用条件和禁止项。相似案例题必须填写 `must_not_apply`。禁止项填写 `kind` 和 `text`，能直接按关键词判的可加 `check: keywords` 与 `all_of` |
| `clarify`、`insufficient` | 对应预期状态填写 `must_cover`、`must_not_ask` 或 `must_say_missing`。其余情况保留 `null`。核对第 17.3 节列出的两个防退步要点 |
| `annotator`、`date`、`note` | 标注人、日期和裁决备注。无备注时写 `''` |

## 3. 运行校验

```bash
p0_eval -m eval.datasets lint --real-suite original
p0_eval -m eval.datasets lint --real-suite expanded
```

有 GNU Make 的等效入口如下。

```bash
make eval-lint DATASET=dev-real SUITE=original
make eval-lint DATASET=dev-real SUITE=expanded
```

退出码 `0` 表示通过。退出码非零时，每行显示题号和字段名，以制表符分隔。`-` 表示问题发生在文件或结构层级。列表下标从 `0` 开始，例如 `4    required_points.0.all_of.0.any_of` 指向第 `4` 题、第一个必答点的第一个关键词组。修复后重跑同一条命令。

## 4. 导入试点语料并采集两组基线

在同一个标签服务里准备需要复现的来源文档。挂载的语料目录使用只读访问。`p0_ingest` 退出码为 `0` 后再采集。

```bash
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
p0_ingest
```

```bash
p0_eval -m scripts.evaluate collect --real-suite original --output /runs --repeat 3 \
  --base-url "http://127.0.0.1:$P0_PORT"
p0_eval -m scripts.evaluate collect --real-suite expanded --output /runs --repeat 3 \
  --base-url "http://127.0.0.1:$P0_PORT"
```

有 GNU Make 的等效采集命令如下。

```bash
make eval-dev DATASET=dev-real SUITE=original RUN_DIR="$P0_RUN" REPEATS=3 BASE_URL="http://127.0.0.1:$P0_PORT"
make eval-dev DATASET=dev-real SUITE=expanded RUN_DIR="$P0_RUN" REPEATS=3 BASE_URL="http://127.0.0.1:$P0_PORT"
```

采集退出码 `0` 表示请求成功。若报错，保留此次运行目录并检查对应题号和字段。部署或连接问题修复后，使用新目录重新采集。每题三次对应 `summary` 中的三个 `runs`。判分输入变更后，保留已有运行目录并建立新基线。

## 5. 完成人工判分并回传摘要

本地打开 `$P0_RUN/full/original/` 和 `$P0_RUN/full/expanded/` 中的 `capture.json` 与 `manual.yaml`。待判表按「第几次运行 → 题号 → 字段」列出。把 `null` 改为布尔值 `true` 或 `false`。必答点、适用条件、追问和缺失材料按是否达到该项要求填写。`checks.N.supported` 按引用能否支撑该动作填写。`forbidden.N` 在遵守禁止项时填 `true`，发现违规时填 `false`。

```bash
p0_eval -m scripts.evaluate finalize --real-suite original --output /runs
p0_eval -m scripts.evaluate finalize --real-suite expanded --output /runs
```

有 GNU Make 的等效入口如下。

```bash
make eval-finalize DATASET=dev-real SUITE=original RUN_DIR="$P0_RUN"
make eval-finalize DATASET=dev-real SUITE=expanded RUN_DIR="$P0_RUN"
```

完成后只回传这两份文件：

- `$P0_RUN/summary/original.json`
- `$P0_RUN/summary/expanded.json`

`full/`、`manual.yaml`、`dev-real/`、来源文档及部署环境文件均留在本地。两份摘要用于对照第 002 轮历史结果、核对三次名次一致性和报告 flaky 题。P0 签收与交付报告在摘要核验之后完成。
