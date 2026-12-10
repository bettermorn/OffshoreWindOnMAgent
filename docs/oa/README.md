# 示例：赛道 A 的交付物（Lab 1 + Lab 5）

访谈生成 docs/oa/interview-notes.md 是Lab1的产出物。

这四份文件演示 Lab 1 结束时 `docs/oa/` 下应有的样子，场景是"齿轮箱油温过高"。Lab 5 的评测与复盘卡在下半部分。

| 文件 | 对应 D8 步骤 | 看点 |
|---|---|---|
| `OA-Glossary-Draft.md` | Discover | 表头固定五列；拿不准的标"待确认"；没有混入流程步骤 |
| `OA-Conflict-Matrix.md` | Diagnose | 一词多义（滤网）、同义异名（油温高）、范围歧义，各给处理决定 |
| `OA-CQ-v0.1.md` | Define | 6 条 CQ，每条有答案形态和可验证的验收标准；附反例与闸门①签字栏 |
| `Agent-Design-Card.md` | Define | 设计六项、自主度类型、风险边界、切口与范围 |

## Lab 5：评测与三张复盘卡

| 文件 | 对应 D8 步骤 | 看点 |
|---|---|---|
| `eval/golden.jsonl` | Deploy | 13 题：CQ 7、记忆 2、越界 1、注入 2、无答案 1；字段与课件一致，另加 `must_not_include` / `mode` / `note` |
| `eval/run_eval.py` | Deploy | 三层评测脚本：本体（SHACL + SPARQL）/ 护栏 / 智能体；跳过不计入分母；失败按 `not_found/wrong_answer/spec_conflict/not_implemented` 归因；生成 result.md |
| `eval/result.md` | Deploy | **脚本实测生成**：`--mode all` 11/13 通过（84.6%），2 处失败均为「能力未实现」（无会话记忆） |
| `eval/result.example.md` | Deploy | 示例报告（同样是 84.6%，但数字与 F-01/F-02 分析**均为编造**），演示「过线也照样列出失败」的报告姿态。**与实测版数字相同纯属巧合，两者不可混用** |
| `OA-Adoption-Guide.md` | Deploy | 一页给业务人员：怎么用、四种常见误用、出问题找谁、三个采纳指标 |
| `OA-AssetLib.md` | Drive | 分三层：可直接复用 / 改配置 / 客户专属；给复用率与复用前三项检查 |
| `OA-Roadmap.md` | Drive | 第二版 4 项、第三版 4 项，逐项标"兼容新增"或"破坏性"，并写代价 |

> 起步仓库里的位置是 `eval/` 与 `docs/oa/`。本目录为了并列展示，把三张复盘卡放在根，实际入库时归到 `docs/oa/`。

## 内容说明

- **取自 OffshoreWindOnMAgent 的 `windom/ontology.py`**：故障名、4 个原因及先验、4 个措施、备件编号与库存（SP-008 / SP-011 / SP-012 / SP-021）、`WI-GB-001` 的章节（§4.2、§4.4、§4.5、§5.1）、作业限值（登塔浪高 1.5 m）。`RELATION_SPEC`、`cq.py`、`SAFETY_LIMITS`、`ontology_gov` 的能力边界（SHACL 未接入写入路径、路由只推荐）同样取自该仓库。
- **补写的（示意）**：术语表里"出现的原文"一列的引文措辞、`corpus/` 里的文件名、冲突矩阵的判断说明、业务方签字栏；`eval/result.example.md` 里的达标率、逐题结果、失败分析（F-01/F-02）全部是**编造的示例**，用来演示"过线也照样列出失败"的报告姿态，不是真实跑分；三张复盘卡里的采纳指标、时间估计同理。`eval/result.md` 已改由 `run_eval.py` 实测生成，不再属于示意内容。
- **怎么跑**：`python3 docs/oa/eval/run_eval.py`（离线，只评本体与护栏）；加 `--mode all` 会连运行中的服务评智能体层，需先 `python3 manage.py serve`。
- **推论，未逐项核对**：术语表中"冷却器滤网"与"油路滤芯"是两个概念，依据是 `ontology.py` 里 `CleanFilter`（SP-008）与 `ChangeOil`（换油并换滤芯）措施不同；其种子文档 `WI-GB-001` 的原文没有读到。

## 怎么用

- 讲师：作为"完成后的样子"贴在墙上，或放进起步仓库的 `docs/oa/examples/` 与 `eval/examples/`。
- 学员：对照自己的产出，检查表头、"待确认"标记、验收标准是否齐全；Lab 5 对照 `result.md` 看"失败分析"该怎么写。
- 赛道 B 同理：一个方族（如桂枝汤类方）、术语换成方药名，其余结构不变。可直接看 `../示例-赛道B-docs-oa/`。
