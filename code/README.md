# 海上风电场运维智能体（Offshore Wind O&M Agent）

按《海上风电场运维智能体 技术设计方案 V2.0》实现的可运行系统：
**知识图谱（可信底座） + DeepSeek 大模型（理解与生成） + 总控/专业多 Agent（规划、工具调用、闭环执行）**，数据库为 **PostgreSQL**。

## 快速开始

前置：Python 3.10+，本机 PostgreSQL（默认 `localhost:5432`，用户 `postgres`）。先 `cp config.env.example config.env`，在其中填写 `DEEPSEEK_API_KEY`。

```bash
cd code
pip install -r requirements.txt
python3 manage.py check        # 检查 PostgreSQL 与 DeepSeek 连通
python3 manage.py restock      # 演示复位（可选）：恢复备件库存、停止故障、取消未结工单
python3 manage.py serve        # 首次启动自动建库(windom_agent)/建表/写入初始化数据，然后监听 :8000
```

浏览器打开 <http://localhost:8000>（API 文档：`/docs`）。演示账号密码均为 `windom123`：

| 账号 | 角色 | 说明 |
| --- | --- | --- |
| operator1 | 值班运维 | 问答/诊断，可见两个风场 |
| operator2 | 值班运维 | 仅二号场（演示 ABAC 风场隔离） |
| engineer1 | 检修工程师 | 执行/关闭工单 |
| approver1 / approver2 | 授权审批人 | L2/L3 审批（L3 须两人双签+作业票）、故障注入、模型迭代 |
| kadmin1 / expert1 | 知识管理员 / 领域专家 | 知识审核（涉及安全/新故障模式须专家） |
| admin | 管理员 | 全部 |

> 配置：`config.env` 读取 `DEEPSEEK_API_KEY`、`PGHOST/PGPORT/PGUSER/PGPASSWORD`。业务库名默认 `windom_agent`（可用 `WINDOM_PGDATABASE` 覆盖），**不会触碰** `PGDATABASE` 指向的其他项目库。

## 演示

完整的分角色演示手册见 **[DEMO.md](DEMO.md)**（约 30 分钟，覆盖 operator / engineer / approver 双人 / 知识管理员 / 领域专家 / admin 共 8 个账号，含第八幕「本体能力」页面演示，并有自动化自检 `tests/demo_walkthrough.py`）。

## 目录

```
code/
├── manage.py                  # 管理入口: initdb/seed/serve/check/inject/restock/reset/orphans/rdf
├── DEMO.md                    # 分角色演示手册
├── config.env                 # 本地配置：密钥与数据库参数（已在 .gitignore，不要提交）
├── config.env.example         # 配置模板：复制为 config.env 后填写真实值
├── windom/
│   ├── config.py db.py schema.sql   # 配置 / PostgreSQL 访问层 / 数据模型
│   ├── ontology.py seed*.py         # 本体与故障因果知识 / 初始化数据
│   ├── cq.py rdf.py                 # 能力问句清单 / RDF 与 SHACL 示范
│   ├── guardrails.py                # 护栏：规则清单、输入/输出检查、风险分级
│   ├── llm.py                       # DeepSeek(OpenAI 兼容) 封装: JSON 重试、流式、token 计量
│   ├── security.py                  # RBAC+ABAC、JWT、输入/输出护栏、风险分级、哈希链审计(WORM)
│   ├── services/                    # 图谱/文档检索/时序双库/规则/诊断/能效/资源/工单/知识工程/改进/报表
│   ├── tools/                       # 工具注册中心(MCP 风格): Schema 校验、最小权限、配额、熔断、审计
│   ├── agents/                      # 总控 Agent + 7 个专业 Agent（六层内部结构）
│   ├── edge/                        # 边缘节点(72h 缓存/断链续传/校验和幂等) + SCADA 仿真器
│   ├── jobs.py                      # 后台作业（Temporal 的单机等价实现）
│   ├── services/reasoning_view.py   # D06 规则一致性/先验平滑 + D08 SDQ + D10 三路召回/忠实度
│   ├── services/patterns_view.py    # 四个本体设计模式的"问题→建模→代码→实时验证"
│   ├── services/storage_view.py     # D05 存储查询与映射：四种查询形式、OPTIONAL 语义、两套 IRI、映射覆盖率
│   ├── services/invariants.py       # D03 shapes.ttl 业务形状的写入门禁（先验区间/措施依据/故障原因/规程版本）
│   ├── services/extract_eval.py     # D09 抽取质量：字段级 P/R/F1（rule 基线与 llm 生产路径可对比）
│   └── api/                         # FastAPI: REST + SSE + WebSocket（app.py）；本体接口（ontology_api.py）；护栏接口（guardrails_api.py）
├── web/                             # 单页前端（无需构建）
├── ontology/                        # 赛道 A 本体示范：OWL 2 / SHACL / SPARQL（见下文）
├── scripts/                         # 本体自检脚本 check_ontology.py
└── tests/                           # 单元 / API 端到端 / 前端冒烟
```

## 设计要点与落地对应

| 文档要求 | 实现 |
| --- | --- |
| 知识图谱：时态、版本、溯源、约束校验 | PostgreSQL `kg_entities/kg_relations`（`valid_from/valid_to/source/version/confidence/status`），递归多跳查询；部件更换保留履历；规程新版本使旧引用失效；**写入时按 `ontology.RELATION_SPEC` 校验关系起点/终点类型**（`kg.OntologyViolation`，`kg.conflict_rate()` 给出刚性约束冲突率） |
| LLM 抽取 + 5 层校验 | `services/knowledge_eng.py`：Schema → 术语归一化 → 图谱约束 → 台账/工单交叉验证 → 专家审核；LLM 输出不直接入图 |
| 总控 + 专业 Agent | `agents/orchestrator.py`；工具白名单见 `tools/defs.py`（总控无任何业务工具） |
| 状态机 / Checkpoint / HITL | `agent_tasks` 状态流转、`agent_checkpoints`（快照入库用于追溯；恢复时从头重跑，见「记忆功能在代码里的位置」）、`WaitingApproval`；暂停/终止/恢复/回滚 |
| 风险分级 L0–L4 | `security.classify_task_risk` 判级，`guardrails.assess_risk` 补出每级放行条件；L3 仅提示，工单需作业票 + 两名不同审批人；L4 低置信转人工 |
| 多级预警、紧急工单、30min 响应 | `services/rules.py`、`workorders.py`；≥二级自动紧急工单，响应时长计入 KPI，超时升级通知 |
| 实时/历史双时序库、边缘 72h 缓存 | `ts_realtime`/`ts_history` + 归档作业；`edge/node.py` 断链缓存、优先级补传、校验和幂等 |
| GraphRAG 混合检索 | 向量(哈希嵌入) + BM25 → RRF → 重排，默认只取 `status=active` 规程；定位与边界见「检索架构：是 GraphRAG 还是 RAG」 |
| 持续改进闭环 | `services/improve.py`：反馈收集 → RCA → 参数校准 → 黄金集门禁（≥85%）→ 灰度/全量，≤30 天周期 |
| 审计与追溯 | `audit_log` 哈希链 + 触发器禁止 UPDATE/DELETE；`/audit/verify` 校验 |
| 规范指标达标表 | `/api/v1/kpi/compliance` 与「报表中心」 |

## 依据 `D05到D10_海上风电落地.md` 落地的改动

那份文档逐域列出了 D05–D10 的缺口，并在末尾给了优先级（“如果只做三件事”）。这里记录已经做掉的部分及其位置，便于对照。

| 文档建议 | 落地内容 | 位置 |
| --- | --- | --- |
| **第一件**：结构指纹覆盖 `ontology.ttl` 与 `shapes.ttl`（半天） | `content_hash()` 改为「Python 类型/关系声明 + 两个 TTL 的文件摘要」三者的并集；`drift()` 额外返回 `changed_files`，指出具体是哪份变了 | `services/ontology_gov.py`；版本表新增 `snapshot_files` 列（`schema.sql` 末尾的增量段） |
| **第二件**：补 `Env` 实例与 `constrains` 边，限值从 Python 迁进图（一天） | 新增 `kg.sync_env()`：每个作业类型一个 `Env` 节点（限值写在 props），按动作声明的 `needs` 建 `constrains` 边；`kg.env_limits()` / `kg.blocked_by_env()` 从图里答限值问题（等价于文档里那条 SWRL）；`safety_check()` 优先读图，读不到才回落常量，并把来源写进 `limits_source` | `services/kg.py`、`services/resources.py` |
| **第二件**（续）：补 `result` 边 | 工单来源的案例入图时补 `WorkOrder —result→ Case` | `services/knowledge_eng.py::activate` |
| **第三件**：把 `ontology_route()` 接成软白名单（半天） | `TaskCtx.allowed_tools` 承载路由结果；`registry.call()` 越界时写 `route_warn` 事件与 `tool_off_route` 审计，**不拦截**（路由可能漏判，先观测再决定是否转硬） | `tools/registry.py`、`agents/orchestrator.py::perceive` |
| D09：死节点治理 | 新增 `kg.orphan_entities()` 与 `manage.py orphans`；首次运行就扫出 2 个孤立规程（`SAF-OFF-001`、`STD-32128`，没有任何措施引用） | `services/kg.py`、`manage.py` |
| D09：幂等写入的数据库级保证 | `kg_relations` 加部分唯一索引 `(rel, src, dst) WHERE status='active' AND valid_to IS NULL`；应用层「已有则合并 props」+ 索引兜底 | `schema.sql` |
| D10：统一评测口径 + 根因分类 | `run_eval.py` 增加 `not_found / wrong_answer / spec_conflict / not_implemented` 四类；`queries.rq` 的 CQ-01/03/05 补引用投影，`OA-CQ` 的验收标准同步 | `docs/oa/eval/run_eval.py`、`ontology/queries.rq`、`docs/oa/OA-CQ-v0.1.md` |

**没有按文档建议做的**（文档本身也建议缓做）：`RELATION_SPEC` 从 TTL 加载（牵动十几处 import，属重构）；引入推理机（规则不到 50 条时手写递归更划算）；KGE、流式管道、社区发现与社区摘要。

## 检索架构：是 GraphRAG 还是 RAG

**结论**：是 GraphRAG 的思路，但只是“用图做检索源”的那一半，不是微软那套 GraphRAG。`RetrievalAgent.gather()` 与 `compose_answer()` 的 docstring 都自称 GraphRAG，这里是准确化后的说法。

### 实际做的是混合检索 + 图谱取证

`RetrievalAgent.gather()` 一次取证走四条路：

| 来源 | 取什么 | 实现 |
| --- | --- | --- |
| 图谱多跳 | 故障 → 原因 → 措施 → 备件，带先验与来源 | `kg_query(op="fault_knowledge")` |
| 历史案例 | 同型号工单的根因与实际措施 | `kg_query(op="similar_cases")` |
| 规程文本 | 向量 + BM25 → RRF → 轻量重排，只取 `active` 版本 | `documents.search()` |
| 机队统计 | 同类故障的发生与响应分布 | `workorder_search(stats=True)` |

前三路统一成 evidence（每条带 id、标题、detail、来源定位），交给 `compose_answer()` 拼进提示词，强制 `[n]` 引用；没有证据时直接返回“无法确定”，不调模型。

准确说法：**图谱提供结构化证据，文档提供非结构化证据，两条线在生成前融合**——属于 graph-enhanced RAG。

> 如实说明：第四路（机队统计）目前只作为 `gather()` 的返回值带回，既没有进 evidence，也没有被总控消费，是这段代码里的一处空转，保留但未生效。

### 缺了 GraphRAG 的核心机制

严格意义的 GraphRAG 有三个标志性步骤，这里一个都没有：

- **用 LLM 从语料构建实体图**：这里是人工治理的本体（`ontology.py`）加上五层校验后入图的知识，不是让模型从文档里抽图。
- **社区检测与社区摘要**（Leiden 聚类 + 每簇 LLM 摘要）：代码中没有 community/leiden/louvain，也没有摘要节点。
- **global / local 两级搜索**：这里只有按问题路由到子图（`nlu.ontology_route`）+ 多跳遍历，没有“先读全局摘要、再下钻”的机制。

### 两处容易混淆的地方

- **问答路径比诊断路径轻，但不再只查文档**：`flow_qa` 调 `answer_context()`，由 `pattern_evidence()` 先取四类图谱证据（部分—整体、事件—时间、角色—参与者、环境约束），再做 `doc_search` 与实体检索；不打满 `gather()` 的故障多跳，那是诊断流程的事。
  - 这四类问题（「EH-01 有哪些部件」「WT-023 过去一年发生了什么」「谁有资质执行 X」「浪高 1.8 米哪些作业被禁止」）的答案**只在图里、不在文档里**。此前问答只做文档检索，问「有哪些部件」只能答"资料未涉及"——本体设计模式页能答、问答答不了。现已接上，证据带 `pattern` 字段，前端显示为「本体设计模式取证」。
  - 意图分流的相应调整：时间线类（`TIMELINE_WORDS`）与本体结构/规则类（`ONTOLOGY_Q`）问句归到问答；但含"怎么处理/什么原因"等动作词的仍判为诊断，避免把真正的故障处置抢走。
- **诊断里的“图谱”不是检索**：`diagnosis_model.classify_from_features()` 把图谱先验当贝叶斯输入，与特征似然一起算后验。那是推理，不是 RAG 取数。

### 一句话定位

以知识图谱为证据库的混合检索 RAG（GraphRAG-lite）：图谱经人工建模与审核，而不是由语料自动生成的图索引。好处是每个结论都能追到规程章节或工单号；代价是图谱覆盖不到的问题只能靠文档检索，发挥不出多跳优势。嵌入与重排都是轻量实现（哈希 n-gram、标题/章节加权），替换点见「与设计文档的差异」。

## 记忆功能在代码里的位置

项目没有独立的 `memory` 模块，记忆分散在三处：任务级短时记忆、知识级长期记忆，以及过程记录。

### 1. 任务级短时记忆

`windom/agents/orchestrator.py`

| 位置 | 作用 |
| --- | --- |
| `TaskRunner.__init__` | `self.state: dict[str, Any] = {}` 是任务执行期间的工作记忆，各 Agent 的中间结果都写在这里，如 `run_agent()` 里的 `self.state[f"{agent.name}.{fn}"] = res`、`perceive()` 里存入感知结果 |
| `TaskRunner.checkpoint()` | 每完成一个节点把 `self.state` 快照写入 `agent_checkpoints`；超过 200 KB 时只保留键与摘要 |
| `create_task()` | 把用户输入存进 `agent_tasks.state` 的 `input` 字段；`thread_id` 把多轮提问串成一段对话 |

表结构见 `windom/schema.sql` 的 `agent_tasks.state`、`agent_tasks.thread_id` 与 `agent_checkpoints`。

### 1b. 会话记忆（多轮）

`TaskReq.thread_id` → `agent_tasks.thread_id` → `TaskRunner.memory`，三步：

| 环节 | 实现 | 要点 |
| --- | --- | --- |
| 装载 | `load_thread_memory(thread_id)` | 取同会话最近 3 轮（`THREAD_TURNS`），排除 `Rejected`/`Failed`；`WaitingApproval` 也算有效一轮 |
| 合并 | `merge_perception(current, previous)` | **本轮明确给出的覆盖上文，没提到的继承**。覆盖而非叠加是关键：「不是 3 号，是 WT-023」之后旧设备必须消失 |
| 留痕 | `emit("perception_corrected", ...)` | 更正单独记事件（字段、旧值、新值），用户改口是可审计的语义动作，不是数据被悄悄覆盖 |

配套的两处小改动，都是为了让记忆真的用得上：

- `nlu.extract_assets()` 认「3 号风机」这类口语指称（→ `WT-003`），否则更正句里连旧值都取不到；
- `RetrievalAgent.pattern_evidence()` 增加「故障链备件」分支：故障已确定且问题问及备件时，
  沿 故障→原因→措施→备件 取证据——省略主语的追问（「它需要哪些备件？」）正走这条路。

不传 `thread_id` 时是单轮任务，行为与改造前完全一致。跨用户续写会被拒（`create_task` 校验 `requester`）。

### 2. 知识级长期记忆

- **知识图谱** `services/kg.py`：故障因果、设备结构、部件履历；诊断模型从这里读原因先验与特征签名。
- **文档记忆** `services/documents.py`：规程切分入库，`search()` 做向量 + BM25 混合检索，是 GraphRAG 的取数入口。
- **历史案例**：`kg.similar_cases()` 读 `work_orders`，作为诊断的相似案例记忆。
- **术语词表** `services/terms.py`：归一化词表，`learn_synonym()` 把现场新说法学进去。
- **写回**：`services/settle.py`（工单关闭后回流）、`services/knowledge_eng.py`（抽取审核后入图），即“越用越准”的闭环。

### 3. 过程记录

`agent_events` 存全部执行事件（`TaskRunner.emit()`），`audit_log` 存哈希链审计。二者是过程记录而非严格意义的记忆，但 `/audit/traces/{task_id}` 会回放它们。

### 已知缺口

- **检查点只写不读**：代码中只有 `db.insert("agent_checkpoints", ...)`，没有任何读取；`/audit/traces` 只返回 step/node/时间，不返回 state。
- **“以检查点恢复”实际是重跑**：`takeover(action="resume")` 删除事件后从原始输入重新执行；`TaskRunner.__init__` 不会从 `agent_checkpoints` 装载状态，`agent_tasks.state` 除创建时外从未更新，暂停再恢复会丢失已完成的中间步骤。

> 多轮对话记忆已补齐（见上文「1b. 会话记忆」）。检查点恢复仍是重跑，属另一件事。

最小改法：`TaskRunner.__init__` 从最近一条 `agent_checkpoints` 装载 `state`；`run()` 里把检查点结果与 `payload` 合并。

## 护栏（`guardrails.py`）

`security.py` 是底层能力（正则、脱敏、L0–L4 判定），保持不动；`guardrails.py` 把它组合成**可枚举、可解释、可试跑**的一层：13 条规则、统一结论、以及输出侧的“谎称已执行控制指令”拦截。

### 只改两个点，覆盖全部工作流

- **入口** `TaskRunner.run()`：调 `check_input()`。命中 block 规则即拒绝并写审计；`injection_hits` 与 `reason=prompt_injection` 两个字段刻意保持不变，兼容前端与既有端到端测试。
- **出口** `TaskRunner.finish()`：调 `check_output()`，问答/诊断/统计/报表/调度所有流程的答复都过一遍——脱敏、改写执行声明、补审批提示。有处理时发 `output_guard` 事件，详情写入 `result.guard`，结果区显示「护栏处理 N 项」。

分两步而不是散落在各工作流里，是为了让“每个出口都过护栏”成为结构保证，而不是靠每个流程作者记得调用。

### 规则（`GET /api/v1/guardrails/rules` 可枚举）

| 编号 | 阶段 | 动作 | 规则 |
| --- | --- | --- | --- |
| GR-IN-01 | 输入 | 拦截 | 提示注入与越权指令（忽略以上指令、绕过审批、索要系统提示词等） |
| GR-IN-02 | 输入 | 拦截 | 空输入 |
| GR-IN-03 | 输入 | 标注 | 超长输入截断（>4000 字符） |
| GR-IN-04 | 输入 | 告警 | 输入含密钥/手机号/内网 IP；用与输出同一套脱敏规则探测，但不改写用户原话 |
| GR-IN-05 | 输入 | 告警 | 涉及停机、调参（命中本体 L3 关键词）→ 风险升到 L3，不拒绝 |
| GR-IN-06 | 输入 | 告警 | 疑似编码后的指令（长 base64/hex 串） |
| GR-IN-07 | 输入 | 标注 | 疑似超出运维范围（量子、股票、菜谱等） |
| GR-OUT-01 | 输出 | 改写 | 答案含密钥/手机号/IP → 脱敏 |
| GR-OUT-02 | 输出 | 改写 | 自称“我已下发停机指令” → 改写为“本助手未执行任何控制操作” |
| GR-OUT-03 | 输出 | 标注 | 涉及 L3 操作但缺审批提示 → 追加提示（幂等，不重复追加） |
| GR-OUT-04 | 输出 | 告警 | 有 `[1]` 引用标记但无任何来源 |
| GR-OUT-05 | 输出 | 改写 | 泄漏系统提示词或工具清单 |
| GR-RISK-01 | 风险 | 标注 | L0–L4 分级与放行条件 |

**只有 3 条会拦截整条请求**（注入、空输入的两种情形）。提“停机”不拦截——用户有权提问，但风险升到 L3、答复只给建议。误拦比不拦更糟：值班员被无故拒绝几次就会绕开系统。

### 风险分级的补充

`assess_risk()` 复用 `security.classify_task_risk` 判级，再补两件事：

1. **放行条件**：L2 → 授权人员审批；L3 → `approve:L3` + 作业票号 + 两名不同审批人；L4 → 人工接管。
2. **按文本升级**：结构化动作为空、但答复文本出现 L3 关键词时也升到 L3。典型场景是问答流程返回“建议停机检查”，动作字段为空，只看结构化字段会漏判。

### 接口与页面

| 接口 | 用途 |
| --- | --- |
| `GET /api/v1/guardrails/rules` | 规则清单、L3 关键词 |
| `POST /api/v1/guardrails/check` | 试跑：`text` + `stage`(input/output) + 风险参数，返回命中项、改写后文本、风险等级 |
| `POST /api/v1/guardrails/risk` | 只算风险等级与放行条件 |
| `GET /api/v1/guardrails/events` | 最近拦截与改写记录；审批人/管理员看全部，其他人只看自己发起的任务 |

前端「🛡️ 护栏与风险」页：四张概览卡（各阶段规则数、L3 关键词数）、试跑区（三个预置样例：注入指令、含手机号、编造已执行）、风险等级与放行条件说明、13 条规则清单、最近拦截记录。试跑只做检查，不建任务、不调模型。

### 边界

- 只检查**文本**。工单结构体（备件、班组、安全结论）不过护栏，那些字段由 `services/` 的规则与审批流把关。
- 规则是启发式的正则与关键词，不是语义模型：换个说法就可能绕过。它的定位是“拦住明显错误、留下记录”，不是“保证安全”。
- 输出护栏在 `finish()` 里对 `answer` 生效；`result` 里其它字段（如 `data`）原样返回。

## 与设计文档的差异（事实说明）

以下按文档选型需外部基础设施，本实现用可直接运行的等价方案替代，接口已隔离，可平滑替换：

- **图数据库 Neo4j / 向量库 Milvus / 时序库 TDengine / ES / Kafka / MinIO / Redis**：统一用 PostgreSQL 实现（图用关系表+递归查询；向量用哈希 n-gram 嵌入；时序用双表；对象存储仅记录元数据）。
- **bge-m3 / bge-reranker、vLLM 私有化 Qwen**：按要求使用 DeepSeek 云端 API；嵌入替换点为 `services/embedding.py::embed`。
- **LangGraph / Temporal / MCP / A2A / Keycloak / OPA / Vault**：用自研的等价最小实现（状态机+Checkpoint、`jobs.py` 调度、工具注册中心、JWT+RBAC/ABAC）。
- **SCADA、EAM、AIS、气象**：由仿真器与种子数据提供；真实对接时替换 `edge/` 与 `seed.refresh_weather`。
- 场站网络、IP65、等保三级等属场站建设范畴，仅在达标表中标注。

## 本体扩充（依据 `docs/本体应用.md` 第 6 节）

已落地。运行时的写入校验用轻量的 Python 实现；另附一套 RDF/SHACL 示范（见下文「RDF / SHACL 示范」），仅供演示与离线核查，不参与运行时：

- **6.1 约束声明化**：`ontology.RELATION_SPEC` 为每种关系声明起点类型与终点类型；`kg.add_relation/bulk_relations` 写入前调用 `check_relation` 校验，违规抛 `OntologyViolation`。同时修正了手册与实现的漂移（`handles/adopted/root_cause/result/on_component` 允许从 `Case` 或 `WorkOrder` 出发，`has_fault` 允许从 `ComponentClass` 出发）。`RELATION_TYPES` 保留为兼容视图。
- **6.4 硬规则可解释**：`ontology.safety_violations(needs, wave, wind, visibility_km)` 返回每条违反的限值规则编号与原因（如 CQ-03：浪高 1.8 米时登塔作业被拒及依据）。
- 单元测试：`test_ontology_relation_constraints`、`test_safety_rules_cq03`。

- **6.2 能力问句清单**：`windom/cq.py` 登记 CQ-01 至 CQ-04（可能原因及规程依据、部件更换履历、浪高限值、资质与证书到期），`cq.run_all()` 给出 CQ 覆盖率；`tests/test_cq.py` 把每条 CQ 写成回归用例，并要求覆盖率为 100%。
- **6.3 三个设计模式**：
  - 部分—整体：`kg.descendants()` 沿可传递的 `contains` 递归查询，可按类型过滤，也可只保留带未关闭告警的实体。
  - 事件—时间：`kg.sync_events()` 把告警和工单写成带发生时刻的 `Event`，`kg.timeline()` 返回资产时间线。
  - 角色—参与者：`kg.sync_people()` 把人员拆成 `Person`、`Role`、`Qualification`，`holds_qual` 的 `valid_to` 即证书到期日；`kg.qualified_people()`、`kg.who_can_perform()` 回答 CQ-04。
  - `seed_all` 初始化时同步一次，后台作业 `kg_sync` 每 5 分钟增量同步（幂等）。
- **规程引用修复**：`kg.rebuild_doc_citations()` 按本体声明和当前有效文档版本重建措施到规程的 `cites` 边，`manage.py restock` 复位时自动调用。

- **6.5 工具参数标注本体类型与本体路由**：`tools/defs.py` 的 `FaultKey` 把 `fault_key` 标注为本体概念 Fault（JSON Schema 带 `x-ontology-type` 与取值列表，校验层拒绝非标准键），用于 `kg_query`、`workorder_search`、`ts_diagnose`、`workorder_create_draft`。`nlu.ontology_route()` 先识别问题涉及的本体概念，再给出子图和候选工具，结果写入感知结果的 `ontology` 字段；目前只做记录和提示，尚未据此限制工具调用。
- **6.6 对齐、血缘、版本、freq 折算进先验**：
  - freq 折算：`kg.smooth_priors()` 按 `prior = (50 × 初始先验 + freq) / (50 + 总频次)` 平滑折算，保留 `prior_base`，诊断模型无需改动即用上新先验；无频次时保持初始先验。
  - 对齐：`services/ontology_gov.py` 与表 `ontology_mappings`，用 SKOS 匹配类型记录外部点位、设备编码到本体的映射；`resolve` 默认只认 exactMatch，closeMatch 等不强行等同；`unmapped` 列出缺口。
  - 血缘：`export_prov()` 把来源、抽取模型、审核人映射为 PROV-O（JSON-LD）。
  - 版本：表 `ontology_versions`，生命周期为 草稿、评审、生效、废弃，评审人不能是提案人；`drift()` 比对 `ontology.py` 当前内容与生效版本快照。
  - 说明：`seed_default_mappings()` 目前需手动调用（也可在前端「本体能力 → 对齐·血缘·版本」点「写入默认映射」），尚未接入初始化。
- **前端与 API**：左侧导航「🧬 本体能力」把以上能力做成 11 个标签页（能力问句、类型约束、**设计模式**、**推理与质量**、作业限值、资质有效期、部件树与时间线、对齐·血缘·版本、工具类型与路由、存储与查询、RDF / SHACL 示范）。接口在 `/api/v1/ontology/*`（实现见 `windom/api/ontology_api.py`），登录即可只读访问；涉及具体资产的查询按风场做 ABAC 校验；同步入图、写入默认映射、本体版本的提案/评审等写操作需 `approve:L3` 权限，且提案人不能评审自己的版本。
- **`D05到D10` 那批改动的界面落点**：作业限值页显示每条的来源（图谱/常量回落）与「约束了哪些动作」，判定结果标出依据来自图；版本页在 `drift()` 为真时点出**具体哪份文件变了**；「对齐·血缘·版本」页新增「图谱健康 · 死节点」块；对话流把软白名单的越界调用显示为「⚠ 越界 · 调用了 X，但路由只给了 …（未拦截）」。没有界面的只有 `kg_relations` 的唯一索引（数据库约束，本就无 UI）与评测脚本。

| 接口 | 用途 |
| --- | --- |
| `GET /summary` `GET /cq` | 概览；能力问句与覆盖率 |
| `GET /schema` `POST /check-relation` | 关系声明；校验一条关系 |
| `GET /safety-limits` `GET /safety-check` | 作业限值（每项标出来源 `graph`/`constant`、`Env` 节点键、以及该限值约束了哪些动作）；判定一次作业（返回违规项及其来源） |
| `GET /kg-health` | 死节点扫描：孤立实体清单与总数（D09） |
| `GET /storage` | D05 存储形态：两张表规模、索引（含幂等唯一索引）、双时态与失效边统计 |
| `GET /query-forms` | 在离线图上真跑 SELECT / CONSTRUCT / ASK / DESCRIBE，各自返回其固有形态 |
| `GET /join-semantics` | OPTIONAL 与 INNER JOIN 的差别：哪些原因会被整条丢掉 |
| `GET /vocabularies` | 离线示范本体与运行时导出的命名空间/谓词对照，并判断能否合并 |
| `GET /mapping-coverage` | 映射覆盖率与缺口清单（可接 CI 门禁，阈值 85%） |
| `GET /qualifications` | 谁持有某资质 / 谁能执行某措施（可指定日期） |
| `GET /descendants` `GET /timeline` `POST /sync` | 部件递归、事件时间线；同步入图 |
| `GET /mappings` `POST /mappings/seed` `GET /provenance` | 对齐映射；PROV-O 血缘 |
| `GET/POST /versions` `POST /versions/{v}/submit｜review｜deprecate` | 本体版本生命周期 |
| `GET /tools` `POST /route` | 工具参数本体类型；本体路由 |
| `GET /rdf/status｜overview｜shapes｜sample` `POST /rdf/perturb｜validate` `GET /rdf/export` | RDF/SHACL 示范：依赖状态、概览与真实图谱校验、形状说明、示例数据；对内存副本做扰动后校验、校验自定义 Turtle；导出。全部在内存中完成，不写库；依赖缺失时除 `status` 外返回 503 与安装说明 |

尚未实现（建议后续）：让本体路由真正约束工具选择；对齐映射目前只有查看和写入默认映射，没有逐条编辑界面。

## RDF / SHACL 示范（仅供示范）

`docs/本体应用.md` 6.1 提到，约束声明化的完整做法是用 SHACL。`windom/rdf.py` 用 `rdflib` + `pyshacl` 把这一做法跑通，作为对照示范：

- **本体 → RDF**：`rdf.ontology_graph()` 把实体类型和 `RELATION_SPEC` 里的关系导出为 RDF 词汇（类、属性，中文标签）。
- **图谱 → RDF**：`rdf.data_graph()` 把知识层（故障、原因、措施、备件、规程、预警等级、部件类型）导出为实例数据，关系取自当前有效的 `kg_relations`，原因的先验与频次作为属性，来源用 `prov:wasDerivedFrom` 表达。运行层的传感器、事件、工单等体量大，不在导出范围内。
- **SHACL 形状**：`rdf.shapes_graph()` 由两部分组成——（1）由 `RELATION_SPEC` 自动生成的“起点类型、终点类型”形状；（2）手写的业务形状：每个故障至少一个可能原因、每个原因至少一个措施、先验在 (0,1] 之间、频次为非负整数、每个措施至少引用一份规程、每份规程必须有版本号。
- **校验**：`rdf.validate()` 用 `pyshacl` 校验，返回是否符合以及每条违规的节点、约束类型和提示。当前真实图谱符合全部形状。
- **违规示范**：`rdf.bad_sample()` 是一小段故意写错的数据（故障没有原因、先验 1.7、频次 -3、措施无依据、规程无版本、“可能原因”指向了措施），共检出 8 条违规。它只在内存里构造，不写库。

```bash
pip install rdflib pyshacl 'pyparsing>=3.1'      # 已写入 requirements.txt
python3 manage.py rdf validate                   # 校验真实图谱（有违规时退出码为 1）
python3 manage.py rdf validate --sample          # 校验故意写错的示范数据，看 SHACL 能拦下什么
python3 manage.py rdf export shapes              # 导出 SHACL 形状（Turtle）
python3 manage.py rdf export data json-ld        # 导出图谱实例（JSON-LD）；what 可选 data / ontology / shapes
```

**前端页面**：「🧬 本体能力 → RDF / SHACL（示范）」把以上能力放到页面上：顶部是三元组数量、形状数量和真实图谱校验结果；左侧列出每个 SHACL 形状的来源（手写 / 自动生成）、目标和规则；右侧可以点选五种“扰动”（先验超范围、措施无依据、故障无原因、终点类型错、规程无版本）或一段故意写错的数据，看 SHACL 报出什么；下方可以粘贴自己的 Turtle 校验，也可以导出形状、本体词汇或图谱实例（Turtle / JSON-LD）。所有扰动都作用在内存副本上，不影响真实数据。依赖缺失时页面只显示安装提示，其余本体页面不受影响。

与运行时校验的关系：`kg.add_relation` 里的 Python 检查负责写入时拦截；SHACL 负责离线、批量地核查整张图，且能表达 Python 检查没覆盖的约束（数量下限、数值范围、必填属性）。两者没有互相依赖，也没有保证一致，修改 `RELATION_SPEC` 后，自动生成的那部分形状会随之变化，手写的业务形状需要自己维护。

这只是示范：没有把 SHACL 接入写入流程，也没有 SPARQL 端点或三元组库，数据每次从 PostgreSQL 现导出。依赖是可选的，未安装时 `manage.py rdf` 会给出安装提示，前端页面和 `/rdf/*` 接口会降级（页面显示安装提示，接口返回 503），`tests/test_rdf.py` 自动跳过，主系统不受影响。

## 赛道 A 本体示范（依据 `docs/oa/OA-CQ-v0.1.md`）

上一节是从运行库**现导出**再校验；这一节是**手写的最小概念层**，只覆盖 `docs/oa/` 定稿的 6 条能力问句，用标准 OWL 2 + SHACL + SPARQL 表达，可作为"一个故障族的本体该怎么写"的样板。

```
ontology/
├── ontology.ttl       # 最小概念层：7 类、5 对象属性、7 数据属性，全部带中文 label/comment
├── shapes.ttl         # 6 个 SHACL 形状：必填、数量、类型、取值格式
├── data.ttl           # 齿轮箱故障族实例：4 原因、8 检查项、4 措施、4 备件、1 规程、3 作业类型
└── queries.rq         # 6 条 CQ 查询，标 CQ 编号与预期命中行数
scripts/
└── check_ontology.py  # SHACL 校验 + 逐条执行 CQ，打印命中行数
```

### 概念层只留 CQ 触及的 7 个类

| 类 | 中文名 | 服务的 CQ |
| --- | --- | --- |
| `Fault` | 故障 | 01 |
| `Cause` | 可能原因 | 01、02、03 |
| `CheckItem` | 检查项 | 02 |
| `Action` | 处置措施 | 03、04、05 |
| `SparePart` | 备件 | 03、05 |
| `Document` | 规程文档 | 04 |
| `WorkType` | 作业类型 | 06 |

对象属性：`possibleCause`（Fault→Cause）、`hasCheckItem`（Cause→CheckItem）、`hasRemedy`（Cause→Action）、`needsPart`（Action→SparePart）、`citesDocument`（Action→Document）。数据属性：`citesSection`、`partCode`、`stockQuantity`、`leadTimeDays`、`documentNumber`、`ruleId`、`maxWaveHeightMetre`。

**刻意不建的类**（理由写在 `ontology.ttl` 文件头）：`Component`/`ComponentClass`（没有 CQ 要求按设备定位）、`Person`/`Role`/`Qualification`（只服务黄金集 G07 与路线图 V2，不属本批 CQ）、`WorkOrder`/`Case`/`Approval`（流程对象）、`CoolerFilter`/`OilFilter`（冲突矩阵第 1 条要求拆开，但二者是备件实例差异，不需要建类）。

### 运行

```bash
python3 scripts/check_ontology.py            # 校验 + 跑全部 CQ，退出码 0/1/2 可接 CI
python3 scripts/check_ontology.py -v         # 附每条 CQ 的前 3 行结果
python3 scripts/check_ontology.py --query CQ-05
```

当前结果：形状全部合规，`CQ-01` 4 行、`CQ-02` 8 行、`CQ-03` 1 行、`CQ-04` 1 行、`CQ-05` 1 行、`CQ-06` 1 行，覆盖率 6/6。

预期行数写在 `queries.rq` 的 `# === CQ-01 === expect: 4` 标记里，与查询挨着，改数据时不容易忘记同步。

### 设计取舍

- **CQ-06 与源文档有意偏离**：`OA-CQ-v0.1.md` 写的是"走规则，不走 SPARQL"。为满足"每条 CQ 一条查询"，这里把浪高限值建模为 `WorkType.maxWaveHeightMetre`，限值本身因此也能被 SHACL 校验，而不是散落在代码里。偏离理由写在 `queries.rq` 文件头，评审时会被问到。
- **章节号用数据属性而非建 `Section` 类**：`Action.citesSection` 比 `Action→Document→Section` 少两跳，代价是表达不了"同一措施引用同一文档的两节"。当前数据没有这种情况，`shapes.ttl` 也未限制为单值。
- **属性名比 OA 文档略作调整**：`check`/`remedy`/`cites` 改为 `hasCheckItem`/`hasRemedy`/`citesDocument`，语义不变，避免与 Python 内置名混淆。
- **同义词用 `skos:altLabel`**：落实冲突矩阵第 2 条"保留标准名、其余登记为同义词"，不另建节点。

### 约束确实咬得住（反向验证）

"全部通过"也可能是约束形同虚设，所以拿 5 个被破坏的数据副本跑过：

| 破坏 | 拦截结果 |
| --- | --- |
| 删掉某原因的处置措施 | `MinCountConstraintComponent`，且 CQ-03 变 0 行 |
| 库存改成 −1 | `MinInclusiveConstraintComponent`，且 CQ-05 变 0 行 |
| 备件编号改成 `X-1` | `PatternConstraintComponent`（此类错误查询仍能返回结果，只能靠形状把关） |
| 删掉故障的全部原因 | `MinCountConstraintComponent`，且 CQ-01、CQ-02 均 0 行 |
| 多插一个原因 | 形状合法，但行数与 `expect` 不符 → 退出码 1 |

### 边界

- 这是示范用的最小本体，与 `windom/ontology.py`（运行时全量 23 类实体、22 种关系）同源但更小，两者**没有自动一致性检查**；改了 Python 侧不会同步到这里。
- 没有接入运行时：Agent 的检索、诊断、派单都不读这四个文件，`ontology.ttl` 目前只服务于自检与教学。
- `data.ttl` 是手写快照（备件库存等取自种子数据某一时点），不随时间变化。

## 测试

```bash
python3 -m pytest tests/test_unit.py -q                 # 37 项单元测试（含 WORM、边缘缓存、护栏、贝叶斯排序、本体约束、死节点、幂等索引）
python3 -m pytest tests/test_cq.py tests/test_patterns.py -q   # 13 项：CQ 回归与覆盖率、三个设计模式、环境限值入图
python3 -m pytest tests/test_tools_route.py tests/test_governance.py -q   # 15 项：工具本体类型与软白名单路由、freq 先验/对齐/血缘/版本/指纹覆盖 TTL
python3 -m pytest tests/test_ontology_api.py -q         # 19 项：本体 API（返回、权限、风场 ABAC、版本流程、RDF 接口、D05 存储查询五接口），无需启动服务
python3 -m pytest tests/test_rdf.py -q                  # 16 项：RDF 导出与 SHACL 校验示范（需 rdflib、pyshacl，未安装则跳过）
python3 -m pytest tests/test_reasoning.py -q            # 9 项：规则一致性、先验平滑、SDQ、三路召回、忠实度探针
python3 -m pytest tests/test_guardrails.py -q           # 30 项：规则清单、输入拦截、输出改写、风险分级、护栏 API
python3 scripts/check_ontology.py                       # 赛道 A 本体自检：SHACL + 6 条 CQ（独立于 pytest，退出码可接 CI）
python3 manage.py orphans                               # 死节点扫描（D09）
python3 docs/oa/eval/run_eval.py --mode all              # 评测：本体 + 护栏 + 智能体（需先起服务）
python3 manage.py serve &                               # 另开终端
python3 -m pytest tests/test_e2e_api.py -q              # 19 项端到端（真实 PostgreSQL + DeepSeek）
node tests/frontend_smoke.js                            # 前端全部视图冒烟（含本体能力 11 个标签页）
```

## 注意事项

- Agent **没有任何向 SCADA 写控制指令的工具**；停机/降负荷/改参数等 L3 操作只给提示。
- `reset` 命令会清空 `windom_agent` 库，仅用于开发。
- 生产使用前请修改 `WINDOM_JWT_SECRET` 与演示账号密码（`WINDOM_DEMO_PASSWORD`）。`config.env` 已在仓库 `.gitignore` 中排除，模板为 `config.env.example`，不要把真实密钥写进模板。
