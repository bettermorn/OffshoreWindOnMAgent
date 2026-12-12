# 海上风电场运维智能体（Offshore Wind O&M Agent）

面向海上风电场运维的智能体系统：以**知识图谱 + 本体**为可信知识底座，**DeepSeek 大模型**负责理解与生成，**总控 / 专业多 Agent** 负责规划、工具调用与闭环执行，数据库为 PostgreSQL。

## 仓库结构

```
OffshoreWindOnMAgent/
├── README.md                      # 本文件：项目总览
├── D05到D10_海上风电落地.md        # 逐域分析 D05–D10 的缺口与优先级（六道关）
├── D05_重写_存储查询与映射.md      # D05 单域深挖：存储形态、查询形式、两套 IRI
├── docs/                          # 设计与说明文档
│   ├── 海上风电场运维智能体-技术设计方案.md   # 总体技术设计
│   ├── deployment.md              # 部署说明
│   ├── 本体应用.md                # 本体论在本项目中的应用与扩充建议
│   └── oa/                        # 赛道 A「本体架构师」交付物（Lab 1 示例）
│       ├── README.md              # 交付物索引：Lab 1 四份 + Lab 5 五份，对照 D8 步骤
│       ├── OA-CQ-v0.1.md          # 能力问句与验收标准（CQ-01 ~ CQ-06）
│       ├── OA-Glossary-Draft.md   # 术语初表，含"待确认"与一词多义标记
│       ├── OA-Conflict-Matrix.md  # 语义冲突矩阵：一词多义、同义异名、范围歧义
│       ├── Agent-Design-Card.md   # 智能体设计卡：设计六项、自主度、风险边界
│       ├── interview-notes.md     # 访谈记录：术语、冲突、CQ 的原始出处
│       ├── OA-AssetLib.md         # 复用清单：哪些能搬到下一个客户
│       ├── OA-Roadmap.md          # 演进路线：兼容新增与破坏性变更
│       ├── OA-Adoption-Guide.md   # 采纳说明：给业务人员的一页纸
│       └── eval/                  # Lab 5 评测
│           ├── golden.jsonl       # 黄金集 13 题：CQ / 记忆 / 越界 / 注入 / 无答案
│           ├── run_eval.py        # 三层评测脚本：本体 / 护栏 / 智能体，失败按根因分类
│           ├── result.md          # **脚本实测生成**：13 题过 11（84.6%）
│           └── result.example.md  # 示例报告（数字与失败分析均为编造，仅作报告姿态参照）
└── code/                          # 可运行系统
    ├── README.md                  # 详细的快速开始、设计要点、与设计文档的差异
    ├── DEMO.md                    # 分角色演示手册（9 幕，约 34 分钟）
    ├── manage.py                  # 管理入口：initdb / seed / serve / check / inject / restock / reset / orphans / rdf
    ├── requirements.txt           # Python 依赖
    ├── config.env                 # 本地配置：密钥与数据库参数（已由 .gitignore 排除，不要提交）
    ├── config.env.example         # 配置模板：复制为 config.env 后填写真实值
    ├── data/                      # 运行期数据：边缘节点本地缓存（SQLite），无需手工维护
    ├── web/                       # 单页前端（无需构建）
    │   ├── index.html
    │   └── static/                # app.js、app.css
    ├── ontology/                  # 赛道 A 本体示范：OWL 2 / SHACL / SPARQL（详见 code/README.md）
    │   ├── ontology.ttl           # 最小概念层：7 类、5 个对象属性、7 个数据属性，全中文 label/comment
    │   ├── shapes.ttl             # 6 个 SHACL 形状：必填、数量、类型、取值格式
    │   ├── data.ttl               # 齿轮箱故障族实例：4 原因、8 检查项、4 措施、4 备件、1 规程
    │   └── queries.rq             # 6 条 CQ 查询，标注编号与预期命中行数（CQ-01/03/05 已带规程引用）
    ├── scripts/                   # 本体自检：check_ontology.py（SHACL 校验 + 逐条执行 CQ）
    ├── tests/                     # 单元 / 端到端 / 前端冒烟 / 演示自检
    └── windom/                    # 后端主包
        ├── config.py              # 配置读取
        ├── db.py  schema.sql      # PostgreSQL 访问层与数据模型
        ├── llm.py                 # DeepSeek 封装：JSON 重试、流式、token 计量
        ├── security.py            # RBAC+ABAC、JWT、注入检测与脱敏、风险分级、哈希链审计
        ├── guardrails.py          # 护栏：13 条规则（输入 7 / 输出 5 / 风险 1）、统一结论与试跑
        ├── ontology.py            # 本体：实体/关系类型与约束、传感器、故障因果知识、安全限值、术语词表
        ├── cq.py                  # 能力问句（CQ）清单与覆盖率
        ├── rdf.py                 # RDF 导出与 SHACL 校验示范（可选依赖 rdflib、pyshacl）
        ├── seed.py  seed_docs.py  # 初始化数据与示例规程
        ├── jobs.py                # 后台作业（监控、归档、周期工单、知识沉淀、图谱同步、模型迭代）
        ├── api/                   # FastAPI：REST + SSE + WebSocket（app.py）；本体能力接口（ontology_api.py）；护栏接口（guardrails_api.py）
        ├── agents/                # 总控 Agent、专业 Agent、意图识别与本体路由
        ├── tools/                 # 工具注册中心：参数校验、最小权限、软白名单路由、配额、熔断、审计
        ├── services/              # 业务服务（见下表）
        └── edge/                  # 边缘节点（72h 缓存、断链续传）与 SCADA 仿真器
```

**`windom/services/` 模块**

| 分类 | 模块 | 职责 |
| --- | --- | --- |
| 知识图谱与本体 | `kg.py` | 实体/关系读写、时态与溯源、多跳因果链、设计模式（递归包含、事件时间线、资质查询、环境限值）、死节点扫描、先验折算 |
| | `ontology_gov.py` | 外部系统对齐映射、PROV-O 血缘导出、本体版本生命周期；结构指纹覆盖 Python 声明与两份 TTL |
| | `storage_view.py` | D05 观测：存储形态、四种 SPARQL 查询形式、OPTIONAL 与 INNER JOIN 的差别、两套 IRI 对照、映射覆盖率 |
| | `terms.py` | 术语归一化（精确/同义词 → 相似度 → 大模型限定候选） |
| | `knowledge_eng.py` | 大模型知识抽取与五层校验，入图与审核 |
| 检索与文档 | `documents.py` `embedding.py` | 规程版本化、章节切分、向量 + BM25 混合检索 |
| 诊断与监测 | `diagnosis_model.py` | 偏离分析、异常检测、原因排序（朴素贝叶斯）、趋势与健康评分 |
| | `rules.py` `timeseries.py` `efficiency.py` `faults.py` | 阈值规则与多级预警、实时/历史时序、发电效率、故障注入 |
| 工单与资源 | `workorders.py` `resources.py` | 工单审批流与时长统计；备件、人员资质、船舶、海况窗口、跨场调度；作业限值判定优先读图 |
| 闭环与治理 | `settle.py` `improve.py` `modelreg.py` `reports.py` | 工单关闭后的知识沉淀、参数校准与黄金集门禁、模型注册、KPI 报表 |

**`windom/agents/`**：`orchestrator.py`（总控，无业务工具）、`specialists.py`（诊断、检索、安全、资源、工单、改进等专业 Agent）、`nlu.py`（意图识别、实体识别、本体路由）、`base.py`（Agent 公共结构）。

**`code/tests/`**

| 文件 | 内容 | 依赖 |
| --- | --- | --- |
| `test_unit.py` | 预警分级、审计链、术语、图谱、原因排序、边缘缓存、本体约束、死节点扫描、幂等索引、贝叶斯排序 | PostgreSQL |
| `test_cq.py` | 能力问句回归与覆盖率 | PostgreSQL |
| `test_patterns.py` | 部分—整体、事件—时间、角色—参与者、环境限值入图 | PostgreSQL |
| `test_tools_route.py` | 工具参数本体类型、本体路由、路由软白名单 | PostgreSQL |
| `test_governance.py` | 先验折算、对齐映射、PROV-O、版本生命周期、指纹覆盖 TTL | PostgreSQL |
| `test_ontology_api.py` | 本体能力接口：返回、权限、风场 ABAC、版本流程、图谱健康、D05 存储查询五接口、RDF/SHACL 降级 | PostgreSQL（TestClient，无需启动服务） |
| `test_rdf.py` | RDF 导出、SHACL 校验、形状说明、扰动与自定义 Turtle 校验 | PostgreSQL、rdflib、pyshacl（未安装则跳过） |
| `test_guardrails.py` | 规则清单、输入拦截（含倒装语序的提示词套取）、输出改写（执行声明/脱敏）、风险分级、护栏 API | PostgreSQL（TestClient，无需启动服务） |
| `test_e2e_api.py` | API 端到端 | 运行中的服务、PostgreSQL、DeepSeek |
| `frontend_smoke.js` | 前端全部视图冒烟，含「本体能力」11 个标签页 | 运行中的服务、Node |
| `demo_walkthrough.py` | 分角色演示自检 | 运行中的服务 |


## 核心能力

- **知识问答（GraphRAG）**：图谱多跳取证 + 规程检索，答案强制标注来源，资料不足时明确说明"无法确定"。定位是 **GraphRAG-lite**——以图谱为证据库、两条证据线在生成前融合，不含社区发现与社区摘要，详见 [`code/README.md`](code/README.md) 的「检索架构」一节。
- **故障诊断**：同场机组对比、异常检测、基于图谱先验与特征签名的原因排序、趋势外推与健康评分。
- **预警与工单**：多级预警，二级及以上自动生成紧急工单；审批流分级，高风险操作须双人确认并持作业票。
- **资源调度**：备件、人员资质、船舶与海况窗口综合编排，支持出海合并与跨场协同。作业限值已从代码常量迁进图谱（`Env` 节点 + `constrains` 边），判定优先读图，图里查不到才回落常量，并把来源显式标出。
- **知识沉淀与持续改进**：工单关闭后知识回流（新故障模式须专家审核）；参数校准经门禁后发布——门禁比较的是「新参数 vs 当前参数在同一份黄金集上的得分」，允许 1 个百分点回退，而不是拿一个固定百分比当红线（绝对阈值会随工单累积必然破线）。
- **安全与审计**：Agent 没有向 SCADA 写控制指令的工具；L3 高风险操作仅提示。护栏分输入/输出两侧共 13 条规则（注入拦截、敏感信息脱敏、谎称"已执行停机"改写、引用无来源告警），风险按 L0–L4 分级并给出放行条件；本体路由的结果接成**软白名单**，越界调用只记录、不拦截（先观测漏判率）；审计日志哈希链防篡改。

## 大模型与知识图谱如何协同

一句话：**图谱管事实与约束，模型管理解与表达。** 两者之间只通过「结构化证据包」和「受控写入口」交接——模型不直接持有图上的查询/写入句柄，它只能调已注册的工具去取数，且取回的永远是可以标注来源的证据条目，而不是可以自行演绎的原始三元组。

### 分工边界

| 环节 | 谁负责 | 代码位置 | 为什么不让另一边做 |
|---|---|---|---|
| 实体/部件/故障识别 | 词表 + 规则优先 | `agents/nlu.py`、`services/terms.py` | 可复现、可回归；同一句话每次必须归一化到同一个键 |
| 术语兜底判别 | LLM，**只能从候选里选** | `services/terms.py:69` | 允许自由生成会造出不存在的标准词；接不上图谱就成了孤儿节点 |
| 决定查哪张子图、调哪些工具 | 本体路由（确定性） | `agents/nlu.py:174` `ontology_route()`、`CONCEPT_ROUTES` | 路由要能解释「为什么调这个工具」；交给模型自由选择，权限与成本都不可控 |
| 多跳取值、聚合、排序 | 图谱 SQL（递归 CTE + 贝叶斯） | `services/kg.py:206` `fault_knowledge()`、`:242` `smooth_priors()` | 数值必须可复算；模型算数不可信，也无法追溯 |
| 叙述、解释、写摘要 | LLM | `orchestrator.py:361/507`、`settle.py`、`reports.py`、`improve.py` | 表达是模型强项，但不能让它顺手把事实也编了 |
| 非结构化文本 → 候选三元组 | LLM | `services/knowledge_eng.py:82` `extract_records()` | 规程/工单没有结构，规则抽不出来 |
| 候选能否入图 | 五层门禁 + 业务不变量 | `knowledge_eng.validate()`、`services/invariants.py` | **生成方不能自己判定自己合格** |

### 读：一次问答的证据是怎么来的

```
提问
 └─ perceive()                      识别设备/部件/故障 → 本体路由给出概念、子图、候选工具
     └─ 路由结果 → allowed_tools     软白名单：越界调用记 route_warn，不拦截（先观测漏判率）
         └─ RetrievalAgent           三条证据线依次取证
             ├─ pattern_evidence()   图谱四模式：部分—整体 / 事件—时间 / 角色—参与者 / 环境约束
             ├─ doc_search()         向量 + BM25 → RRF 融合 → 轻量重排（仅最新有效版本）
             └─ kg_query             故障因果链、相似工单、实体子图
                 └─ evidence[]       统一结构 {type,id,title,detail,doc_no,version,section}
                     └─ compose_answer()  证据包作为 <untrusted_data> 注入，逐点标 [n]
                         └─ 输出护栏      GR-OUT-04：有引用编号但无来源 → 告警
```

关键设计有两条：

- **证据包是唯一的交接格式**。模型看到的不是「图里有啥」，而是已经取好、带版本号与章节号的若干条证据。引用编号 `[1][2]` 指回证据，`services/reasoning_view.py:236` 的 `faithfulness()` 再把答案逐句回查来源，能发现「整句无中生有」。
- **无证据就明说查不到**。`compose_answer()` 在 `evidence` 为空时直接返回「无法确定」，不调用模型——不给模型编造的机会。

### 算：诊断里模型只说，不算

`agents/specialists.py:299` 的 `DiagnosisAgent` 用工具把数值全部算好：规则等级（`rule_eval`）、窗口统计与趋势（`scada_query`）、原因后验（`ts_diagnose`，贝叶斯：先验 × 特征似然）。`orchestrator.py:507` 再把这份结构化 `facts` 交给模型写成 5 段说明，system prompt 明确「不得编造数值」。

控制流同样不在模型手里：`risk == L4` 转人工、安全 Agent 否决、L3 动作只提示不执行，都是代码里的分支。模型的输出是**一段文字**，不是一次决策。

### 写：模型的产物永远是「候选」

```
LLM 抽取（JSON Schema，失败退回重抽 ≤2 次）
 → L1 格式 → L2 术语归一化 → L3 图谱约束（设备/部件/故障须真实存在）
 → L4 台账/工单交叉验证 → L5 专家队列（涉安全/新故障模式）
 → activate() 落库前过 4 条业务不变量：先验∈(0,1]、措施须有 cites、故障须有原因、规程须有版本
 → 违反抛 OntologyViolation 并随事务回滚
```

全仓没有 `LLM → kg.add_relation` 的直连通道。唯一带写语义的工具是 `kg_upsert_candidate`，它的实现就是 `ingest_text()`——写进**候选区**再走五层校验（`tools/defs.py:240` 的注释写得很直白：「只写候选区；入图须经审核」）。要让模型「学会」一条知识，必须走完门禁；不满足就入审核队列，由有 `knowledge:review_expert` 权限的人决定。

### 回写：闭环把「做过的事」变回图谱

| 步骤 | 实现 | 模型角色 |
|---|---|---|
| 工单关闭 → 案例总结 | `services/settle.py:18` | LLM 压成「现象—根因—措施—效果」，失败降级为模板句 |
| 案例入图 | `kg.add_relation(Case …)` | 不参与 |
| 频次 → 先验 | `kg.smooth_priors()`：`prior=(α·prior_base+freq)/(α+Σfreq)`，α=50 | 不参与（纯算术） |
| 新说法 → 词表 | `terms.learn_synonym()`（审核通过后回流） | 不参与 |
| 迭代门禁 | `improve.evaluate_gate()`：与当前参数同一份黄金集比，允许 1% 回退 | 不参与 |

α=50 的含义值得点出：初始先验相当于 50 个历史样本，所以工单攒到几十张时，图谱里的先验才开始明显偏向实测——**专家知识不会被几张工单轻易推翻**。

### 三道硬边界

1. **模型不生成查询语言。** 全仓没有 text-to-SPARQL / text-to-SQL。模型的检索动作只能落到已注册工具上，接受 schema 校验、最小权限、配额与熔断（`tools/registry.py`）。SPARQL 只存在于离线示范页（`services/storage_view.py`），不参与运行时。
2. **模型不直接写图。** 写入必过 `validate()` + `activate()`；业务不变量作为断言守在事务里。
3. **写类工具只有 3 个，且都不碰设备。** 27 个工具里 `write` / `write_draft` / `write_candidate` 各一个：发通知、建工单草稿、写知识候选。**没有 SCADA 写接口**，也没有提交工单（只建草稿，提交须走审批流）。模型想「下发停机」无处可调——输出护栏改写「已执行停机」这类表述时，依据正是这个事实。

### LLM 不可用时会怎样

| 链路 | 降级行为 |
|---|---|
| 术语归一化 | 精确 → 同义 → 字符相似度三级仍可用，未命中记 `unmatched`（`terms.normalize()`） |
| 意图识别 | 规则兜底（`nlu.classify_intent` 末段） |
| 知识问答 | 检索照常，但生成不可用 → 任务标记失败并提示「大模型服务不可用，结构化证据已保留」，不会伪造答案 |
| 工单总结 | 模板句（`settle.summarize_workorder`） |
| 月报叙述 | KPI 模板（`reports.narrative`） |
| RCA | 规则链 + 规则建议（`improve.rca` 的 `by: "rules"`） |

### 怎么验证这条协同真的成立

| 手段 | 命令 / 接口 | 看什么 |
|---|---|---|
| 逐句核对是否有依据 | `GET /api/v1/ontology/faithfulness?task_id=` | 每句能否在 sources 里找到支撑 |
| 抽取准不准 | `python3 manage.py extract-eval --mode llm` | 字段级 P/R/F1，换模型/prompt 后数字必须变 |
| 评测回归 | `python3 docs/oa/eval/run_eval.py --mode all` | 13 题含多轮记忆、越界拒答、不编造 |
| 执行轨迹 | `GET /api/v1/agent/tasks/{id}` 与 `/audit/traces/{id}` | 每次 `tool_call` 的参数摘要、耗时、成败，token 与模型版本 |

最后一条是整套设计的落点：**模型参与了哪一步、依据哪条证据、花了多少 token，都能事后逐条复现**。图谱提供可核对的底座，模型提供可读的表达，两者各自的错误因此都不会被对方掩盖。

## 本体与知识治理

本体是智能体的"岗位手册"，规定有哪些概念、概念之间的关系，以及哪些话不能乱说。本项目已落地：

- 关系起点与终点类型的声明式校验，写入图谱时拦截违规
- 能力问句（CQ）清单及覆盖率回归测试
- 四个设计模式：部分—整体（可传递递归）、事件—时间、角色—参与者（资质带有效期）、环境约束（限值入图）；前端「设计模式」页把每个模式讲成「问题 → 建模 → 代码 → 实时验证」，并标出「能答 / 答不了」。**这四类问题在「智能问答」工作台也能直接问**——问答取证会先取图谱证据（`pattern_evidence()`），不再只查文档
- 工具参数的本体类型标注与本体路由（路由结果接成软白名单，越界调用可观测）
- 外部系统对齐映射、PROV-O 血缘导出、本体版本生命周期；**结构指纹覆盖 `ontology.py` 与两份 TTL，只改 TTL 也会被检出并点名文件**
- 工单频次平滑折算进原因先验
- 图谱写入幂等：应用层合并 props + 数据库部分唯一索引兜底；死节点扫描（`python3 manage.py orphans`）
- **推理可观测**：规则一致性检查（阈值重叠且等级不同会让 `rule_eval` 结论取决于遍历顺序）、先验平滑（专家先验 × 工单频次）、数据质量四维（完整性/一致性/时效性/血缘）、三路召回对照与 Faithfulness 忠实度探针——都在「推理与质量」页，每项给分子分母
- RDF / SHACL 示范：把知识层导出为 RDF，用 SHACL 形状校验整张图，可在前端页面或命令行（`python3 manage.py rdf validate`）运行，仅供示范，不参与运行时

以上能力在前端左侧导航「🧬 本体能力」中以 **11 个标签页**展示（含「设计模式」「推理与质量」「存储与查询」与 RDF / SHACL 示范页），接口在 `/api/v1/ontology/*`。

其中「存储与查询」页对应 D05：展示两张表的存储形态与索引、四种 SPARQL 查询形式（SELECT / ASK / CONSTRUCT / DESCRIBE）在离线图上的真实返回、`OPTIONAL` 与 `INNER JOIN` 的差别（哪些原因会被整条丢掉）、以及离线示范本体与运行时导出的谓词对照——两套 IRI 只有 2 个谓词碰巧同名，**按 RDF 语义不可直接合并**。

另有一套面向 `docs/oa/` 那 6 条 CQ 的手写最小本体（`code/ontology/`，OWL 2 + SHACL + SPARQL），与运行时本体同源但更小，用于示范"标准技术栈怎么写"，自检命令 `python3 scripts/check_ontology.py`。

详见 [`docs/本体应用.md`](docs/本体应用.md)、[`D05到D10_海上风电落地.md`](D05到D10_海上风电落地.md) 与 [`code/README.md`](code/README.md)。

## 快速开始

前置：Python 3.10+，本机 PostgreSQL。先把 `code/config.env.example` 复制为 `code/config.env`，填入 `DEEPSEEK_API_KEY` 与数据库参数（`config.env` 已在 `.gitignore` 中，不会被提交）。

```bash
cd code
pip install -r requirements.txt
python3 manage.py check        # 检查 PostgreSQL 与 DeepSeek 连通
python3 manage.py serve        # 首次启动自动建库建表并写入初始化数据，监听 :8000
```

浏览器打开 <http://localhost:8000>，API 文档在 `/docs`。演示账号与角色说明见 [`code/README.md`](code/README.md)，分角色演示手册见 [`code/DEMO.md`](code/DEMO.md)，自检脚本为 `code/tests/demo_walkthrough.py`。

## 测试

```bash
cd code
python3 -m pytest tests/test_unit.py tests/test_cq.py tests/test_patterns.py \
                  tests/test_tools_route.py tests/test_governance.py tests/test_ontology_api.py tests/test_rdf.py tests/test_guardrails.py -q
python3 scripts/check_ontology.py     # 本体自检：SHACL + 6 条 CQ，独立于 pytest，退出码可接 CI
python3 manage.py orphans             # 死节点扫描：列出既无有效出边也无有效入边的实体
```

端到端测试（`tests/test_e2e_api.py`）需先启动服务并连通真实的 PostgreSQL 与 DeepSeek。

## 评测

黄金集 13 题分三层评测，离线即可跑本体与护栏两层：

```bash
python3 docs/oa/eval/run_eval.py              # 本体 + 护栏，不需要服务与模型
python3 docs/oa/eval/run_eval.py --mode all   # 追加智能体层，需先 python3 manage.py serve
```

结果写入 `docs/oa/eval/result.md`。当前实测 **13 题过 11（84.6%，过 80% 线）**，两处失败均归因为「能力未实现（无会话记忆）」，不是答错。

评测坚持两条口径：**跳过的题不计入分母、也不当作通过**；失败按 `not_found / wrong_answer / spec_conflict / not_implemented` 分类——口径冲突与能力缺口的处理方式完全不同，混在一个数字里会得出错误结论。`result.example.md` 是同名的示例报告，其中数字与失败分析**均为编造**，只用于说明报告姿态，不可与实测版混用。

## 注意事项

- `manage.py reset` 会清空 `windom_agent` 库，仅用于开发。
- 生产使用前请修改 `WINDOM_JWT_SECRET` 与演示账号密码。`code/config.env` 已在 `.gitignore` 中排除，若曾被提交过，请轮换其中的密钥。
- 部分外部基础设施（Neo4j、Milvus、TDengine、Kafka 等）用 PostgreSQL 与自研最小实现替代，差异说明见 [`code/README.md`](code/README.md)。
