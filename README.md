# 海上风电场运维智能体（Offshore Wind O&M Agent）

面向海上风电场运维的智能体系统：以**知识图谱 + 本体**为可信知识底座，**DeepSeek 大模型**负责理解与生成，**总控 / 专业多 Agent** 负责规划、工具调用与闭环执行，数据库为 PostgreSQL。

## 仓库结构

```
OffshoreWindOnMAgent/
├── README.md                      # 本文件：项目总览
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
│           └── result.md          # 评测结果：达标率、失败分析与修法（示例数据）
└── code/                          # 可运行系统
    ├── README.md                  # 详细的快速开始、设计要点、与设计文档的差异
    ├── DEMO.md                    # 分角色演示手册（9 幕，约 30 分钟）
    ├── manage.py                  # 管理入口：initdb / seed / serve / check / inject / restock / reset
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
    │   └── queries.rq             # 6 条 CQ 查询，标注编号与预期命中行数
    ├── scripts/                   # 本体自检：check_ontology.py（SHACL 校验 + 逐条执行 CQ）
    ├── tests/                     # 单元 / 端到端 / 前端冒烟 / 演示自检
    └── windom/                    # 后端主包
        ├── config.py              # 配置读取
        ├── db.py  schema.sql      # PostgreSQL 访问层与数据模型
        ├── llm.py                 # DeepSeek 封装：JSON 重试、流式、token 计量
        ├── security.py            # RBAC+ABAC、JWT、输入输出护栏、风险分级、哈希链审计
        ├── ontology.py            # 本体：实体/关系类型与约束、传感器、故障因果知识、安全限值、术语词表
        ├── cq.py                  # 能力问句（CQ）清单与覆盖率
        ├── rdf.py                 # RDF 导出与 SHACL 校验示范（可选依赖 rdflib、pyshacl）
        ├── seed.py  seed_docs.py  # 初始化数据与示例规程
        ├── jobs.py                # 后台作业（监控、归档、周期工单、知识沉淀、图谱同步、模型迭代）
        ├── api/                   # FastAPI：REST + SSE + WebSocket（app.py）；本体能力接口（ontology_api.py）
        ├── agents/                # 总控 Agent、专业 Agent、意图识别与本体路由
        ├── tools/                 # 工具注册中心：参数校验、最小权限、配额、熔断、审计
        ├── services/              # 业务服务（见下表）
        └── edge/                  # 边缘节点（72h 缓存、断链续传）与 SCADA 仿真器
```

**`windom/services/` 模块**

| 分类 | 模块 | 职责 |
| --- | --- | --- |
| 知识图谱与本体 | `kg.py` | 实体/关系读写、时态与溯源、多跳因果链、设计模式（递归包含、事件时间线、资质查询）、先验折算 |
| | `ontology_gov.py` | 外部系统对齐映射、PROV-O 血缘导出、本体版本生命周期 |
| | `terms.py` | 术语归一化（精确/同义词 → 相似度 → 大模型限定候选） |
| | `knowledge_eng.py` | 大模型知识抽取与五层校验，入图与审核 |
| 检索与文档 | `documents.py` `embedding.py` | 规程版本化、章节切分、向量 + BM25 混合检索 |
| 诊断与监测 | `diagnosis_model.py` | 偏离分析、异常检测、原因排序（朴素贝叶斯）、趋势与健康评分 |
| | `rules.py` `timeseries.py` `efficiency.py` `faults.py` | 阈值规则与多级预警、实时/历史时序、发电效率、故障注入 |
| 工单与资源 | `workorders.py` `resources.py` | 工单审批流与时长统计；备件、人员资质、船舶、海况窗口、跨场调度 |
| 闭环与治理 | `settle.py` `improve.py` `modelreg.py` `reports.py` | 工单关闭后的知识沉淀、参数校准与黄金集门禁、模型注册、KPI 报表 |

**`windom/agents/`**：`orchestrator.py`（总控，无业务工具）、`specialists.py`（诊断、检索、安全、资源、工单、改进等专业 Agent）、`nlu.py`（意图识别、实体识别、本体路由）、`base.py`（Agent 公共结构）。

**`code/tests/`**

| 文件 | 内容 | 依赖 |
| --- | --- | --- |
| `test_unit.py` | 预警分级、护栏、审计链、术语、图谱、原因排序、边缘缓存、本体约束 | PostgreSQL |
| `test_cq.py` | 能力问句回归与覆盖率 | PostgreSQL |
| `test_patterns.py` | 部分—整体、事件—时间、角色—参与者 | PostgreSQL |
| `test_tools_route.py` | 工具参数本体类型、本体路由 | PostgreSQL |
| `test_governance.py` | 先验折算、对齐映射、PROV-O、版本生命周期 | PostgreSQL |
| `test_ontology_api.py` | 本体能力接口（含 RDF/SHACL 接口及依赖缺失降级）：返回、权限、风场 ABAC、版本流程 | PostgreSQL（TestClient，无需启动服务） |
| `test_rdf.py` | RDF 导出、SHACL 校验、形状说明、扰动与自定义 Turtle 校验 | PostgreSQL、rdflib、pyshacl（未安装则跳过） |
| `test_guardrails.py` | 规则清单、输入拦截、输出改写（执行声明/脱敏）、风险分级、护栏 API | PostgreSQL（TestClient，无需启动服务） |
| `test_e2e_api.py` | API 端到端 | 运行中的服务、PostgreSQL、DeepSeek |
| `frontend_smoke.js` | 前端全部视图冒烟，含「本体能力」8 个标签页 | 运行中的服务、Node |
| `demo_walkthrough.py` | 分角色演示自检 | 运行中的服务 |


## 核心能力

- **知识问答（GraphRAG）**：图谱多跳取证 + 规程检索，答案强制标注来源，资料不足时明确说明"无法确定"。
- **故障诊断**：同场机组对比、异常检测、基于图谱先验与特征签名的原因排序、趋势外推与健康评分。
- **预警与工单**：多级预警，二级及以上自动生成紧急工单；审批流分级，高风险操作须双人确认并持作业票。
- **资源调度**：备件、人员资质、船舶与海况窗口综合编排，支持出海合并与跨场协同。
- **知识沉淀与持续改进**：工单关闭后知识回流（新故障模式须专家审核）；参数校准经黄金集门禁（准确率不低于 85%）后发布。
- **安全与审计**：Agent 没有向 SCADA 写控制指令的工具；L3 高风险操作仅提示。护栏分输入/输出两侧共 13 条规则（注入拦截、敏感信息脱敏、谎称“已执行停机”改写、引用无来源告警），风险按 L0–L4 分级并给出放行条件；审计日志哈希链防篡改。

## 本体与知识治理

本体是智能体的"岗位手册"，规定有哪些概念、概念之间的关系，以及哪些话不能乱说。本项目已落地：

- 关系起点与终点类型的声明式校验，写入图谱时拦截违规
- 能力问句（CQ）清单及覆盖率回归测试
- 部分—整体、事件—时间、角色—参与者三个设计模式（含资质有效期）
- 工具参数的本体类型标注与本体路由
- 外部系统对齐映射、PROV-O 血缘导出、本体版本生命周期
- 工单频次平滑折算进原因先验
- RDF / SHACL 示范：把知识层导出为 RDF，用 SHACL 形状校验整张图，可在前端页面或命令行（`python3 manage.py rdf validate`）运行，仅供示范，不参与运行时

以上能力在前端左侧导航「🧬 本体能力」中以 8 个标签页展示（含 RDF / SHACL 示范页），接口在 `/api/v1/ontology/*`。

另有一套面向 `docs/oa/` 那 6 条 CQ 的手写最小本体（`code/ontology/`，OWL 2 + SHACL + SPARQL），与运行时本体同源但更小，用于示范"标准技术栈怎么写"，自检命令 `python3 scripts/check_ontology.py`。

详见 [`docs/本体应用.md`](docs/本体应用.md) 与 [`code/README.md`](code/README.md)。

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
```

端到端测试（`tests/test_e2e_api.py`）需先启动服务并连通真实的 PostgreSQL 与 DeepSeek。

## 注意事项

- `manage.py reset` 会清空 `windom_agent` 库，仅用于开发。
- 生产使用前请修改 `WINDOM_JWT_SECRET` 与演示账号密码。`code/config.env` 已在 `.gitignore` 中排除，若曾被提交过，请轮换其中的密钥。
- 部分外部基础设施（Neo4j、Milvus、TDengine、Kafka 等）用 PostgreSQL 与自研最小实现替代，差异说明见 [`code/README.md`](code/README.md)。
