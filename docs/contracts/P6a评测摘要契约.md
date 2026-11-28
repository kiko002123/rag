# P6a 评测摘要契约

比较器只接收两个已完成的 JSON 汇总。开发和独立测试分别比较，每份摘要的题集、判分口径和语料快照必须可追溯。

| 字段 | 含义 |
| --- | --- |
| `schema_version` | 固定为 `p6a-1` |
| `dataset` | `dev-synthetic`、`dev-real-v2` 或 `test` |
| `rubric_sha256` | 判分输入的 SHA-256。独立测试由持有人计算 |
| `snapshot_sha256` | 同一份语料快照清单的 SHA-256，由运行方记录 |
| `eval_tool_commit`、`sut_commit` | 评测工具与受测系统的完整 Git 提交 |
| `repeats` | 同一批题目重复运行 1 或 3 轮 |
| `counts.observations`、`counts.answerable` | 全部观测数和其中预期可直接回答的观测数 |
| `counts.state_correct` | 回答状态正确的观测数 |
| `counts.evidence_rank_1`、`counts.evidence_top_3` | 可答题的正确证据在第 1 名和前 3 名的观测数 |
| `counts.required_points_hit`、`counts.required_points_total` | 命中和纳入判分的必答要点数 |
| `counts.citation_invalid`、`counts.entity_whitelist_invalid` | 发生引用失败或实体白名单失败的观测数 |

计数为非负整数。观测数大于 0，和可答题数、纳入判分的要点数都须能按轮数等分。引用与实体计数都必须提供，零表示运行方已检查且没有发现失败。缺项、额外字段、重复 JSON 键和矛盾计数会触发输入错误。

同一次比较要求两个输入的题集、判分摘要、语料快照、评测工具提交、轮数和各项分母相同。受测系统提交可以不同。选择 `--scope dev` 时只接受同一开发题集的摘要。选择 `--scope test` 时只接受独立测试摘要。

| 退出码 | 输出状态 | 含义 |
| --- | --- | --- |
| 0 | `passed` | 所测指标无下降，引用与实体硬检查无失败 |
| 1 | `regressed` | 至少一项所测指标计数下降，报告基线值和当前值 |
| 1 | `hard_check_failed` | 至少一份摘要存在引用或实体白名单失败。同步列出可比较的指标变化 |
| 2 | `invalid_input` | 摘要缺失、格式错误或口径不一致。报告字段与原因 |

JSON 输出中的 `hard_checks`、`regressions` 和 `input_issues` 分别记录安全失败、指标下降和输入错误。有效的比较输出两边的计数及差值。`regressed` 用于报告观测到的下降。阶段验收仍按现行规范和负责人批准的口径执行。

真实独立测试由持有人或 CI 在自己的环境中完成。开发侧接收通过审核的汇总 JSON，字段限于上述枚举、计数和标识。摘要校验能验证结构与可比性。实际来源、授权范围和完整性由交付方确认。汇总可能掩盖相互抵消的逐题变化，P0 历史结果继续使用原逐题比较器。合成样例只验证工具行为。

## 本地一键验证

在仓库根目录用 PowerShell 运行以下命令。它比较两份仓库内的合成摘要，预期返回 `passed` 和退出码 0。

```powershell
.\scripts\p6a-compare.cmd
```

在 Linux 上，用已安装项目依赖的 Python 3.12 运行同一比较。

```sh
python -B -m eval.p6a --scope test \
  --baseline fixtures/synthetic/p6a/test-baseline.json \
  --current fixtures/synthetic/p6a/test-current.json
```

用 `--scope dev` 和两份开发摘要可比较开发回归。测试侧只将持有人审核过的汇总文件交给比较器。`--scope` 通过类型匹配来拒绝混用，数据的保存位置和访问控制由各自运行环境管理。

## 导出开发摘要

完成本地开发采集并核完人工待判字段后，给现有 `finalize` 增加 `--p6a-snapshot-sha256`。两次评测使用同一份语料清单时，应填写该清单相同的 SHA-256 小写十六进制字符串。`RUN_DIR` 是原采集输出目录。

```sh
python -B -m scripts.evaluate finalize --rubric eval/datasets/dev-synthetic.yaml \
  --output "$RUN_DIR" --p6a-snapshot-sha256 "$SNAPSHOT_SHA256"
```

成功时新增 `summary/p6a/dev-synthetic.json`。逐题摘要仍保存在原位置。引用和实体统计来自同一轮现有判分器的结果。检索或问答采集缺失、人工尚有待判时无法生成 P6a 摘要。每份 P6a 摘要按运行归档，已有摘要的输出目录应保留。`dev-real-v2` 在取得资料授权后可使用 `--real-suite dev-real-v2`，并作为独立的开发回归组比较。

## 合成核验记录

| 操作 | 观察结果 | 退出码 |
| --- | --- | ---: |
| 正常比较 | 状态正确 2/3 → 3/3，必答点 7/9 → 8/9，首位证据 1/2、前三证据 2/2，无硬检查失败 | 0 |
| 混入开发摘要 | 拒绝输入，定位到 `dataset` | 2 |
| 注入排序退步 | 首位证据 1/2 → 0/2，返回 `regressed` | 1 |
| 注入失效引用 | 引用失败观测 0 → 1，返回 `hard_check_failed` | 1 |
| 注入实体白名单失败 | 实体白名单失败观测 0 → 1，返回 `hard_check_failed` | 1 |

Windows `.\scripts\p0-workflow.cmd verify` 完成 512 维配置检查、合成输入校验和 76 项测试。比较器、导出流程和硬检查均使用合成资料验证。真实独立测试、正式用户验收、CI 接入和目标环境部署未执行。P6a 的结果用于复核评测工具链。
