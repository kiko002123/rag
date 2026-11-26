# 真实评测本地运行清单

以下命令由资料持有人在本地执行。真实判分输入置于仓库外的 `KB_EVAL_REAL_DIR`，语料和完整采集留在本地。模型访问按已获批准的范围执行。 [数据边界例外](adr/ADR-A-data-boundary-exception.md) · [题集分离](adr/ADR-B-dataset-separation.md) · [知识缺口台账](adr/ADR-C-evidence-gaps.md)

## 一键检查与交接

- **先跑合成检查**。Windows 下双击仓库中的 [p0-workflow.cmd](../scripts/p0-workflow.cmd)，或在仓库根运行 `.\scripts\p0-workflow.cmd verify`。Linux 可运行 `python3 -B -m scripts.p0_workflow verify`。入口使用已安装的项目依赖，执行 `make check` 的离线检查项，并含合成摘要正常对比和故意退化两个场景。
- **有现成评测结果时**。找到结果目录下的 `summary/original.json` 和 `summary/expanded.json`。如果没有内容无关的快照标识记录，请从评测台账核实两组使用的快照，再提供标识，例如 `hist-original-r1` 和 `hist-expanded-r1`。未生成摘要时直接记录缺失。
- **打包交接**。以下为 Windows 示例，把路径和快照标识换成已核实的本机值。输出目录应是仓库外尚未创建的新目录。

```powershell
.\scripts\p0-workflow.cmd handoff --baseline D:\Aiops\p0-private\runs\baseline --original-snapshot hist-original-r1 --expanded-snapshot hist-expanded-r1 --output D:\Aiops\p0-handoff
```

将生成的交接目录提供给项目 Agent。目录包含 `report.json` 和两组基线摘要；指定候选版时也包含两组候选摘要。需要对比 P0 候选版时增加 `--current <候选版运行目录>`。旧运行目录若没有 `snapshot-ids.json`，还需分别传入 `--current-original-snapshot` 和 `--current-expanded-snapshot`。有已签收的 flaky 或相邻名次决定时，可传 `--decisions <本地裁决文件>`。报告保留比较结论与逐题字段，比较失败会写出报告且返回非零。最终签收仍由项目负责人决定。

## 1. baseline-historical（18 题，P0 签收门禁）

### 步骤 1 · 在 Windows 用自然语言确认业务口径

在资源管理器中打开项目仓库的 `scripts` 文件夹，双击 [open-baseline-annotation.cmd](../scripts/open-baseline-annotation.cmd)。本地页面会按题组带出历史题面和判分参考。原题组按原评测设计标注，扩展题组按扩展评测设计标注，分别保留各自题号。 [原题评测设计](evaluation-pilot.md) · [扩展评测设计](evaluation-expansion.md) · [判分规范](spec/kb-platform-spec.md#17-判分规范评测数据怎么写)

1. 选题组和题号，读原题和参考，选择你希望助手采用的答法。
2. 用自己的话写每个必答点，并填写对应出处。已在 Word 或文本中整理的要点可以批量粘贴。需要区分适用条件、禁项和后续轮次时，展开其他判分要求。
3. 填写本组标注人，确认日期与裁决备注。可以随时保存草稿。按第 17 章完成抽检。
4. 点击「检查并生成本组文件」。需要补充的内容按题号和字段显示。通过后，工具在页面显示的目录自动保存 `original.yaml` 或 `expanded.yaml`。若你选择替换已有文件，工具会先留备份。

标注页使用本机运行环境，在 `127.0.0.1` 上打开。工具以你明确填写的内容生成评测文件。已有明确关键词规则时，可以在要点中写出词组，其余要点列入人工判分。草稿、标注和备份留在本机私有目录。Windows 默认目录为 `D:\Aiops\p0-private\dev-real`，已有 `KB_EVAL_REAL_DIR` 时沿用该目录。

### 步骤 2 · 分开准备被测服务和评测工具

在 Linux 的项目仓库根目录执行 Bash 命令。将示例路径替换为本机的私有目录、试点部署环境文件和该次历史评测的语料快照。保持私有目录在仓库外，并沿用原评测的语料版本。

```bash
P0_REPO="$(git rev-parse --show-toplevel)"
P0_PRIVATE="/absolute/path/p0-private"
P0_DEPLOY_ENV="/absolute/path/rag-pilot.env"
P0_ORIGINAL_DOCS="/absolute/path/original-historical-corpus"
P0_EXPANDED_DOCS="/absolute/path/expanded-historical-corpus"
export KB_EVAL_REAL_DIR="$P0_PRIVATE/dev-real"
P0_STAMP="$(date +%Y%m%d-%H%M%S)"
P0_TOOL_TREE="$P0_PRIVATE/worktrees/tools-$P0_STAMP"

umask 077
mkdir -p "$KB_EVAL_REAL_DIR" "$(dirname "$P0_TOOL_TREE")"
git -C "$P0_REPO" fetch origin refs/heads/master:refs/remotes/origin/master tag pilot-baseline-e5e9bb8
P0_TOOL_REF="REPLACE_WITH_APPROVED_TOOL_COMMIT"
P0_TOOL_COMMIT="$(git -C "$P0_REPO" rev-parse "$P0_TOOL_REF^{commit}")"
git -C "$P0_REPO" worktree add --detach "$P0_TOOL_TREE" "$P0_TOOL_COMMIT"
test "$(git -C "$P0_TOOL_TREE" rev-parse HEAD)" = "$P0_TOOL_COMMIT"
```

`P0_TOOL_REF` 使用含一键工具且已确认的完整提交号。测试服务从独立工作树构建。以下函数也供第 2 节复用。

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

分别准备原题库和扩展题库的历史快照及不含内容的标识。先核验现存摘要；确实缺失且已确认真实资料、字段、提供方、用途及本地评测环境后，再执行下列命令。两个 Compose 项目和端口必须专用于本次评测。

### 步骤 3 · 准备两组评测服务

从 `pilot-baseline-e5e9bb8` 解析并核对提交。分别启动两组评测服务，导入各组已批准的语料。下面每条命令均需成功，再进入采集。

```bash
P0_BASELINE_COMMIT="$(git -C "$P0_REPO" rev-parse 'refs/tags/pilot-baseline-e5e9bb8^{commit}')"
test "$P0_BASELINE_COMMIT" = e5e9bb8a7872b30bcd25ad9fb014b51c40a7e0f0 &&
  p0_start "$P0_BASELINE_COMMIT" "$P0_ORIGINAL_DOCS" 18081 "rag-p0-original-$P0_STAMP" &&
  p0_ingest && p0_provenance
P0_ORIGINAL_PROVENANCE="$P0_RUN/provenance.json"

p0_start "$P0_BASELINE_COMMIT" "$P0_EXPANDED_DOCS" 18082 "rag-p0-expanded-$P0_STAMP" &&
  p0_ingest && p0_provenance
P0_EXPANDED_PROVENANCE="$P0_RUN/provenance.json"
```

### 步骤 4 · 一键校验并采集两组

在装有项目 Python 依赖的本机执行，保持 `KB_EVAL_REAL_DIR` 指向资料持有人目录。入口先校验两组输入，再从两个本地评测地址各采集三次，并写入快照标识。把下面示例标识替换为已经核实的标识。`--authorized` 表示本次评测已获得前述授权。

```bash
P0_BASELINE_RUN="$P0_PRIVATE/runs/baseline-$P0_STAMP"
cd "$P0_TOOL_TREE"
python3 -B -m scripts.p0_workflow collect --kind baseline --authorized \
  --run-dir "$P0_BASELINE_RUN" \
  --original-url http://127.0.0.1:18081 --original-provenance "$P0_ORIGINAL_PROVENANCE" \
  --original-snapshot hist-original-r1 \
  --expanded-url http://127.0.0.1:18082 --expanded-provenance "$P0_EXPANDED_PROVENANCE" \
  --expanded-snapshot hist-expanded-r1
```

摘要记录被测提交、工具提交、各组配置哈希、模型、日期和判分输入哈希。快照标识写在运行目录的 `snapshot-ids.json`。采集成功只证明请求完成。失败时先按输出的组别、题号和字段排查；保留本次运行，必要时用新的运行目录重试。

### 步骤 5 · 完成人工待判并交接

按两组各自的 `full/<组别>/manual.yaml` 在本地完成待判。`checks.N.supported` 表示引用能否支撑该动作；`forbidden.N` 表示答复是否遵守该禁项。填写后运行下列命令。`findings.json` 在各组 `full/` 下，只列题号、轮次、字段和结论，用于本地定位。待判补齐后可重跑 `finalize`。

```bash
python3 -B -m scripts.p0_workflow finalize --run-dir "$P0_BASELINE_RUN"
python3 -B -m scripts.p0_workflow handoff --baseline "$P0_BASELINE_RUN" \
  --output "$P0_PRIVATE/handoffs/baseline-$P0_STAMP"
```

P0 候选版按步骤 3 准备该提交对应的两个独立评测实例，沿用相同的两组快照和判分输入。用 `collect --kind current` 采集到新的目录后执行 `finalize`，交接时再传 `--current <候选版运行目录>`。自动交接只读取和导出结构化摘要，语料、判分文件、原始采集和部署环境文件保留在本地。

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

资料持有人在仓库外的本地 Markdown 或 Excel 台账登记必答点、所属案例、口径来源、确认时间及处理方式。处理方式为补案例修订或放弃。案例由资料持有人按版本流程修订和重新导入，之后再启用对应要点。 [知识缺口台账](adr/ADR-C-evidence-gaps.md)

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
