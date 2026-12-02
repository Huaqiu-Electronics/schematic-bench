# 报告合同与计算

量表版本固定为 `schematic-readability-v1.0`。所有 ID 使用字符串：`1, 2, 3, 4, 5, 6, 8, 17, 18, 19`。JSON 禁止重复键，数字分数只接受整数 0～3，不接受布尔值、小数或字符串数字。N/A 使用字符串 `"N/A"`；待评使用 `null`，不增加第五档分数。

## 任务适用性：applicability.json

由出题者/评测流程在查看候选输出前制定，作为审阅报告之外的输入。文件需要：

| 字段 | 约束 |
|---|---|
| `rubric_version` | 固定版本标识 |
| `task_id` | 非空任务标识，与报告一致 |
| `criteria` | 精确包含十个 ID；每个值为 `{ "applicable": true/false/null, "reason": "判定依据" }` |

`true` 表示适用，`false` 表示不适用，`null` 表示资料不足、尚待确定。每项均需非空理由；不适用理由必须符合 `rubric.md`。存在 `null` 时不发布正式总分。正式 benchmark 应预先消除待定项并冻结此文件。

例如，对无反馈、无重复通道的单通道滤波片段，第 4 和 17 项可以为 false；具体以实际目标电路为准，不能从这段示例推定真实题目的适用性。

## 审阅报告：review.json

| 字段 | 约束 |
|---|---|
| `rubric_version`、`task_id` | 与适用性文件一致 |
| `review_status` | 可读性审阅状态 `completed` / `incomplete` / `evaluator_error` |
| `reviewer` | `{ "model": "实际模型标识或 human", "settings": {} }`，记录已知设置，不捏造模型版本 |
| `inputs` | 非空字符串数组，记录实际查看的文件/页面/视图标识；可附文件摘要以辅助审计 |
| `limitations` | 字符串数组；无局限时为 `[]`；未完成或评测故障时必须解释原因 |
| `hard_checks` | 硬指标结果字典。缺项由脚本补为 `not_run`。可用 `--hard-checks` 导入四项实测结果 |
| `criteria` | 精确包含十个 ID，每项按下表填写 |
| `summary` | 可省略；校验工具会重新计算并覆盖，不信任模型自算总分 |

每项：

| 字段 | 约束 |
|---|---|
| `score` | 适用且已评：整数 0～3；不适用：`"N/A"`；待评：`null` |
| `location` | 字符串数组，例如 `["第1页 U2.FB", "R7/R8 分压支路"]`；已评分适用项至少一个定位 |
| `evidence` | 非空文字，描述可观察现象；N/A 写不适用依据，待评写缺少什么证据 |
| `impact` | 非空文字，说明有助于或妨碍何种理解/核对；N/A 写明无评价对象，待评说明限制 |
| `suggestion` | 0～2 分必须有具体建议；3 分、N/A、待评可为 `null` |

示例单项（只是结构示例，完整报告仍需十项）：

```json
{
  "score": 1,
  "location": ["第1页 U2.FB", "R7/R8"],
  "evidence": "反馈分压支路位于页面另一端，需通过 FB 标签往返搜索。",
  "impact": "增加采样点、分压网络和返回端的核对负担。",
  "suggestion": "将分压支路与反馈引脚集中表达。"
}
```

四项必检键为 `netlist_equivalence`、`no_wire_through_symbols`、`no_symbol_overlap`、`symbols_within_sheet`。单项结构为 `{ "status": "passed|failed|not_run|unknown", "source": "检查报告位置或 null" }`，可附差异、定位及不可判定原因。 `passed` 和 `failed` 均须提供来源。额外检查可沿用同一结构。整体判定只使用这四个固定键。

## 状态

- `completed`：全部适用项已评分，无待定适用性。固定不适用项全部为 N/A。
- `incomplete`：缺少必要上下文，或还有未评项；可保留已评项，但正式总分为空。
- `evaluator_error`：渲染、图片传递或评测环境故障；正式总分为空，修复后重评。

提交图自身质量差并且确实能够判断其影响，不属于评测故障，按量表评分。若所有项目在任务上均不适用，可以 completed，但正式总分仍为空，不能表示完美通过。

## 汇总字段

脚本输出适用/不适用/待定/已评数量、原始分、满分、0～3 平均分、百分制总分、最低分、0 分项、最低分项和 `formal_score_available`。只有 completed、无待定适用性且至少一项适用时发布正式分数。0 分项在部分报告中也可列出，但不代表最终审阅完成。

满分为 `3 × 适用项目数`。百分制为 `100 × 原始分 / 满分`。保留全精度数值，展示时可保留两位小数。

`summary.overall_status` 由硬指标重算。任何一项为 `failed` 时输出 `failed`，即使还有缺项。全部为 `passed` 时输出 `passed`。其余情况输出 `incomplete`。 `failed_hard_check_ids` 和 `pending_hard_check_ids` 列出失败项和待完成项。可读性分数与 `review_status` 按十项量表单独计算。

## 运行

从 skill 根目录运行，或将脚本路径替换为绝对路径：

```text
python scripts/score_report.py review.json --applicability applicability.json --hard-checks checks/hard-checks.json --output verified-review.json
python -m unittest discover -s tests -v
```

不带 `--output` 时向标准输出写入校验后的 JSON。工具拒绝覆盖输入文件。退出码 0 表示报告格式和汇总校验成功，整体任务状态见 `summary.overall_status`。退出码 2 表示报告校验失败。图面判断和外部证据需要按原始产物核对。
