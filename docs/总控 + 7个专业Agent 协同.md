# OffshoreWindOnMAgent：总控 + 7 个专业 Agent 如何协同

> 依据本地仓库 `code/windom/agents/orchestrator.py`、`specialists.py`、`base.py`、`nlu.py` 与 `tools/defs.py` 的代码整理。

## 一、总控是唯一入口，自己不碰业务系统

- 每个任务由 `create_task()` 建一条 `agent_tasks` 记录，`run_task()` 交给 `TaskRunner` 执行。
- `orchestrator.py` 头部写明职责：意图识别 → 任务拆解 → 调度专业 Agent（串行/并行/条件路由/否决）→ 反思 → 汇总输出；总控不直接访问业务系统，只调用子 Agent。
- 这一点在代码里有强制约束：`tools/defs.py` 第 512 行 `registry.grant("orchestrator", [])`，总控一个业务工具都没授权。工具注册表 `registry.call(agent, name, args, ctx)` 会检查"这个 Agent 有没有这个工具、用户的角色有没有权限、参数是否符合 Pydantic 模型、配额和熔断"，不在白名单就抛 `PermissionDenied` 并记审计。

## 二、七个专业 Agent，各拿一份最小权限

| Agent          | 授权工具（tools/defs.py）                                                                                                | 主要职责                                                                            |
| -------------- | ------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------- |
| diagnosis 诊断   | scada_query、alarm_query、ts_diagnose、rule_eval、efficiency_eval、video_ir_query                                       | `analyze()`：规则引擎 + SCADA 窗口 + 时序模型后验 + 红外/视频，输出故障、原因排序、预警等级                     |
| retrieval 检索   | kg_query、doc_search、workorder_search                                                                               | `gather()` 取证：图谱多跳（故障→原因→措施→备件）、相似工单、最新有效规程（向量+BM25+RRF）；`answer_context()` 供问答 |
| safety 安全      | iam_check、safety_rule_eval、permit_query、weather_ais_query                                                          | `review()`：IAM 权限、作业风险与海况窗口、L3 动作识别，拥有否决权 veto                                  |
| resource 资源    | spare_query、resource_schedule、weather_ais_query、cross_farm_dispatch                                                | `plan_trip()`：备件库存（含跨场）、人员资质、出海窗口与船舶、合并已计划出海                                    |
| workorder 工单   | workorder_create_draft、workorder_track、notify、kpi_query                                                            | `draft()`：建工单草稿或紧急工单，绑定证据、备件、班组、窗口，并通知审批人                                       |
| knowledge 知识   | ocr_parse、llm_extract、kg_query、kg_upsert_candidate                                                                 | `ingest()`：解析、LLM 结构化抽取、五层校验，只写候选区                                              |
| improvement 改进 | workorder_search、ts_diagnose、kg_upsert_candidate、rca_analyze、feedback_collect、model_eval、kpi_query、report_generate | `rca()` 根因分析、`evaluate()` 模型与黄金集评估、周期报表                                         |

所有 Agent 继承同一个 `BaseAgent`，只通过 `self.tool(name, **args)` 走注册表，不能直接写 SQL；工具失败用 `try_tool()` 兜成 `{"error": ...}` 交反思层，不炸整个任务。

## 三、协同的四类方式，以诊断流程 `flow_diagnose` 为例

```mermaid
flowchart TD
    A["总控 Received"] --> B["输入护栏 check_input"]
    B -->|通过| C["Planning 感知：意图 / 实体 / 会话上文"]
    C --> D["Executing: flow_diagnose"]
    D --> E["diagnosis.analyze 规则+SCADA+时序模型"]
    E -->|健康| Z1["Completed 直接结束"]
    E -->|异常| F["retrieval.gather 图谱+规程+工单证据"]
    F --> G["总控反思：置信度 / 证据数 / 规则与模型冲突 → 风险分级"]
    G -->|L4| Z2["转人工，停止推理"]
    G --> H["resource.plan_trip 备件 / 人员 / 船舶 / 海况窗口"]
    H --> I["safety.review 权限 / 合规 / 海况 / AIS"]
    I -->|verdict=veto| Z3["Rejected：安全 Agent 否决"]
    I -->|pass| J["workorder.draft 工单草稿或紧急工单 + 通知"]
    J --> K["总控汇总 + 输出护栏"]
    K --> Z4["WaitingApproval 挂起，等人工审批"]
```

- 串行：后一步依赖前一步的结果（先诊断才知故障，措施出来了才能排资源，资源方案出来了才能做安全评审）。安全评审排在最后、拿得到资源方案和海况，这是"安全 Agent 能否决"的前提。
- 并行：检索理论上与诊断独立，代码里用线程池 `_pool.submit(ctxv.run, ...)` 提交，不过紧接着 `.result()` 取结果，实际执行顺序仍是诊断先、检索后，属于"设计上想并行、实现上还是等待"。
- 条件路由：意图不同就换 handler。`flow_qa` 只调 retrieval.answer_context；`flow_stats` 用 workorder 的 kpi_query；`flow_efficiency` 用 diagnosis.efficiency；`flow_report` 用 improvement 的 report_generate；`flow_schedule` 用 resource.cross_farm_dispatch；`flow_improve` 用 improvement.rca 或 evaluate；`flow_knowledge` 用 knowledge.ingest，且要有 `knowledge:ingest` 权限。不相关的工作流不会拉起全部七个 Agent。
- 否决：`safety.review` 返回 `verdict=veto` 时，总控走 `Rejected`，带"安全 Agent 否决：……"的理由返回，后面的工单 Agent 根本不执行。
- 人在回路：风险 L1/L2 生成工单后状态为 `WaitingApproval` 挂起，审批在工单中心完成，结果回写任务；L3 走双人确认加作业票号；L4 在总控反思阶段直接转人工并停止推理；人工还能 `takeover`（pause/cancel/resume/rollback），配额超限则安全熔断进 `HumanTakeover`。

## 四、它们靠什么"协同"而不是各跑各的

- 同一个任务上下文：总控把 `TaskCtx`（task_id、trace_id、用户 Principal、风场 code、emit 回调、取消检查）传给每个 Agent 实例，工单号、告警 id、风场权限都从这份上下文里来。
- 共享状态与检查点：`run_agent()` 每调一次子 Agent，就把结果写进 `self.state["{agent}.{fn}"]`，并 `checkpoint()` 落库到 `agent_checkpoints`，同时 `emit()` 一条 `dispatch` 和一条 `agent_done` 到 `agent_events`，前端能逐步回放。
- 证据汇总：各 Agent 返回的 evidence 经 `add_sources()` 去重合并，最终统一随结果给出。
- 状态机收口：Received → Planning → Executing → Reflecting → SafetyCheck → WaitingApproval / Completed / Rejected / HumanTakeover / Failed，所有出口都走 `finish()`，在出口处再跑一遍输出护栏 `check_output` 并写审计。
- 感知与记忆：`nlu.py` 做规则优先、LLM 兜底的意图识别和实体抽取，`load_thread_memory()` 读同一 thread 的上文，`merge_perception()` 按"本轮明确给出的覆盖上文、没提到的继承"合并，这样"它需要哪些备件？"这类省略主语的追问才有指向。
- 分工原则：专业 Agent 负责确定性取证和计算（调工具、算后验、查库存），大模型主要在总控这一层用于把结构化事实讲成人话（`compose_answer`、统计/报告解读），并强制标注来源、无证据就说"无法确定"。

## 附：状态机一览

| 状态              | 触发时机                                    |
| --------------- | --------------------------------------- |
| Received        | 任务开始，过输入护栏；命中注入或空输入直接 Rejected（risk=L4） |
| Planning        | 感知层识别意图、实体，并与同一 thread 的上文合并            |
| Executing       | 按意图选一个 flow handler，开始调度专业 Agent        |
| Reflecting      | 证据充分性、规则与模型一致性、置信度检查，算风险等级              |
| SafetyCheck     | 安全 Agent 评审结果落地，否决则 Rejected            |
| WaitingApproval | 已生成待审批工单（L1/L2），挂起等审批回写                 |
| Completed       | 正常结束（含健康无需处置、L4 转人工说明）                  |
| Rejected        | 输入被拒、权限不足、安全 Agent 否决、人工取消              |
| HumanTakeover   | 人工暂停、配额熔断                               |
| Failed          | 不支持的任务类型、LLM 不可用、未预期异常                  |
