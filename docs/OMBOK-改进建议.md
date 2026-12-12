# OMBOK 十域覆盖 — 改进建议

> 依据：`docs/OMBOK-十域覆盖对照表.md`（逐域核对结果：2 个 ✓、7 个 △、1 个 ✗）
> 编制日期：2026-12-11
> 本文只是建议，**未修改任何代码**。
> 排序原则：先做「成本低 + 能暴露真问题」，再做「补实质能力」，最后明确「现在不做」。

> ⚠️ **核查基准已不在工作区**：`docs/OMBOK-本体知识体系-教材.md`（9472 行）已在提交 `9ef89e3` 中删除。本文与《十域覆盖对照表》的判定都基于该文件当时的章节内容；若需要复核原始依据，可用 `git show 9ef89e3^:docs/OMBOK-本体知识体系-教材.md` 取回。

## 摘要

| 优先级 | # | 事项 | 域 | 成本 | 收益 |
|---|---|---|---|---|---|
| **P0** | 1 | 业务不变量进写入门禁 | D3 | 半天 | 堵住唯一「有漏洞且已有防护机制却没用上」的口子 |
| **P0** | 2 | 词汇一致性 CI 断言 | D5 | 1 小时 | 两套 IRI 漂移立刻可见 |
| **P0** | 3 | 消除 `closeMatch` 的默认模糊性 | D7 | 半天 | 让「映射有多可信」对调用方可见 |
| **P0** | 4 | 模型迭代门禁改为相对基线 | D6/闭环 | 半天 | 门禁不再随数据累积必然破线 |
| **P1** | 5 | 会话记忆（`thread_id`） | D10 | 1–2 天 | 评测 11/13 → 13/13 |
| **P1** | 6 | 抽取质量 P/R/F1 | D9 | 1–2 天 | 「抽取准不准」从不可测变可测 |
| **P1** | 7 | 规则归属写成决策记录 | D6 | 2 小时 | 解释「为什么改阈值要发版」 |
| **P2** | — | 推理机 / SWRL / R2RML / KGE / CDC / MDM / 社区摘要 | D5–D10 | 数周 | **明确不做**，理由见第五节 |

---

## 一、P0：半天内，且指标必须能失败

### 1. 业务不变量进写入门禁（D3）

#### 问题

`code/ontology/shapes.ttl` 里有 4 个**手写业务形状**，编码的是业务红线：

| 形状 | 约束的业务规则 |
|---|---|
| `FaultShape` | 每个故障至少要有一个可能原因 |
| `CauseShape` | 先验概率须在 (0, 1] 之间；每个原因至少要有一个对应措施 |
| `ActionShape` | 每个措施至少要引用一份规程，依据须可追溯 |
| `DocumentShape` | 规程必须有版本号 |

但运行时写入走的是 `services/kg.py:22` 的 `_validate()`，它**只校验关系的起点/终点类型**：

```python
def _validate(triples):
    """按 ontology.RELATION_SPEC 校验 (起点实体, 关系, 终点实体) 的类型"""
    for s, rel, d in triples:
        msg = check_relation(types.get(s, "?"), rel, types.get(d, "?"))
        if msg: raise OntologyViolation(msg)
```

**后果**：`prior=1.7` 的原因、没有引用规程的措施、没有任何原因的故障，现在都能顺利入图，只有离线跑 `scripts/check_ontology.py` 时才会被发现。而 `check_ontology.py` 查的是 `code/ontology/data.ttl`，**不是运行时数据库**——所以线上脏数据不会被它拦住。

这是整个核查里唯一「存在漏洞 + 已有防护机制却没用上」的地方。

#### 改法

不必引入 pyshacl（对每次写入做全图校验太重），4 条规则手写断言即可，放在 `services/knowledge_eng.py` 的 `activate()` 落库前：

| 不变量 | 检查位置 | 实现要点 |
|---|---|---|
| 先验 ∈ (0,1] | 写 `possible_cause` 的 props 前 | `assert 0 < prior <= 1` |
| 措施必须有 `cites` 边 | 写 `adopted` 之后、事务提交前 | 查 `cites` 边数 > 0 |
| 故障至少一个 `possible_cause` | 故障实体创建后 | 查入边数 > 0 |
| `Document.version` 非空 | 规程入库时 | 字段非空 |

可选增强：批量入库（`bulk_relations`）时对整批跑一次 `rdf.validate()`，把 SHACL 接进批处理路径，成本约半天。

#### 验收

- 构造 `prior=1.7` 的知识候选，`activate()` 必须抛 `OntologyViolation`；
- 构造一个「措施未引用规程」的候选，必须被拒；
- 现有五层门禁测试（`test_governance.py`、`test_unit.py`）保持通过；
- 新增 4 条测试，每个不变量一条。

---

### 2. 词汇一致性 CI 断言（D5）

#### 问题

项目里存在两套本体、两套 IRI：

| | 离线示范 | 运行时导出 |
|---|---|---|
| 命名空间 | `https://windom.local/ontology#` | `urn:windom:ontology#` |
| 对象属性 | 6 个 | 22 个（`RELATION_SPEC`） |
| 同名谓词 | 只有 `possibleCause`、`needsPart` 两个碰巧撞上 | |

按 RDF 语义，两个命名空间下的同名类是**毫无关系的两个类**，直接 union 会得到两个 `Fault` 节点。目前 `services/storage_view.py::vocabularies()` 已经算出了对照表（含 `missing` 状态），但**没有任何检查消费它**。

#### 改法

在 `scripts/check_ontology.py` 末尾加 5 行：

```python
from windom.services import storage_view
missing = [r["offline"] for r in storage_view.vocabularies()["rows"] if r["status"] == "missing"]
assert not missing, f"示范本体有运行时没有的谓词: {missing}"
```

#### 验收

手工把 `rdf.py` 的 `remedy` 改名为 `fix`，CI 必须变红并指出缺哪个谓词。

> 这类「两份东西应该一致」的约束，不写成断言就等于不存在——因为它不会自己报错，只会在某天有人试图合并两个图时突然发作。

#### 现状补充：这条断言此刻会**通过**

实测当前 `vocabularies()["rows"]` 里 `status == "missing"` 的记录为 **0 条**（`same` 2 个、`renamed` 4 个、其余为数据属性）。也就是说：

- 这条断言接上去**不会立刻变红**，属于「先立规矩、防将来」；
- 它防的是后续有人改了 `RELATION_SPEC` 或 `ontology.ttl` 却忘了同步另一边；
- 如果希望它现在就有真实的检查对象，需要先把离线谓词改名为运行时的机械转换结果（`hasRemedy` → `remedy` 等），那属于改示范本体，另议。

---

### 3. 消除 `closeMatch` 的默认模糊性（D7）

#### 问题

`services/ontology_gov.py:51`：

```python
def resolve(ext_system, ext_code, exact_only=True):
```

`closeMatch` 被默认丢弃。后果是：`SCADA.GB_BEARING_TEMP` 明明有映射记录，`resolve()` 却返回空列表——调用方无法区分「没有映射」和「有但不精确」。

#### 改法（二选一）

**推荐**：加降级通道，返回二元组，让调用方自己决定怎么处理「近似」：

```python
def resolve(ext_system, ext_code, allow_close=False):
    """返回 [(record, is_exact), ...]；allow_close=True 时把 closeMatch 一并返回并标记非精确。"""
```

**次选**：维持现状，但在 docstring 与 `/api/v1/ontology/mappings` 接口上明确标注「`closeMatch` 仅供人看，不参与解析」。

#### 验收

`GB_BEARING_TEMP` 用 `allow_close=True` 能取到记录且 `is_exact=False`；默认调用行为不变（向后兼容）。

---

### 4. 模型迭代门禁改为相对基线（D6 / 持续改进闭环）

#### 问题

这里要区分**两道不同的门**，容易混淆：

| 门 | 范围 | 阈值 | 现状 |
|---|---|---|---|
| 评测闸门 | `docs/oa/eval/golden.jsonl` 13 题 | 80% | **84.6%，通过** |
| 模型迭代门禁 | 黄金集 162 题 | 85% | **83.3%，未通过** |

失败的是后者：`test_model_iteration_gate` 报 `assert 0.8333 >= 0.85`。

根因不是模型退化，而是**绝对阈值遇到持续累积的数据**：`CoolerClogged` 被 38 张已关闭工单把先验从 0.45 推到 0.617，排序随之偏移。只读实验验证过：去掉 freq 折算或把 `FREQ_ALPHA` 提到 100+，top1 都能回到 87.0%。

**关键判断**：这不是「数据脏了要重置」，而是**门禁设计不适合会漂移的系统**。工单会持续累积，今天调好参数明天还会破线。

#### 改法

把绝对阈值改为相对基线 + 允许回退：

```python
# 当前：passed = golden_top1 >= 0.85
# 建议：
passed = golden_top1 >= (baseline.top1 - 0.01)   # 允许 1% 回退
```

`baseline` 取「上一生效版本的黄金集得分」，存在 `model_versions.metrics` 里已有字段。

#### 验收

- 连续跑三次 `/models/iterate`，门禁结果稳定，不再随机破线；
- 用当前数据重放，能复现 83.3% 但判为通过（因为有基线）；
- 人为把某个原因先验调坏，top1 掉到 75% 时门禁必须变红。

---

## 二、P1：1–2 天，补实质能力

### 5. 会话记忆（D10）

#### 问题

`TaskReq` 只有 `query`，两轮对话是两次完全独立的任务。评测 G08/G09 因此失败：

- G08「齿轮箱油温过高怎么处理？」→「它需要哪些备件？」——第二轮丢失指代
- G09「3 号风机报齿轮箱油温高」→「不是 3 号，是 WT-023」→「那它要换油吗？」——**更正语义**根本无从谈起

这是当前 11/13 → 13/13 的唯一阻碍。

#### 改法

1. `agent_tasks` 加 `thread_id` 列，`TaskReq` 加可选 `thread_id`；
2. 建任务时装载上轮 `perception`（`assets`/`fault_key`/`component`）与最近 3 轮问答作为上下文；
3. **更正语义单独处理**：`perception` 做覆盖而非叠加，并在事件流里记一条 `perception_corrected`（旧值 → 新值）。

第 3 点是关键——只 append 会让「3 号」和「WT-023」两套事实并存，这正是 G09 要测的。

#### 验收

`python3 docs/oa/eval/run_eval.py --mode all` 从 11/13 → 13/13，且 G09 的答案里不再同时出现两台设备的数据。

---

### 6. 抽取质量 P/R/F1（D9）

#### 问题

五层抽取门禁很完整（L1 格式 → L2 术语 → L3 图谱约束 → L4 交叉验证 → L5 专家），但**没有任何指标说明抽取准不准**——只能看「门禁放行了多少条」，放行 ≠ 正确。

#### 改法

1. 从 `seed_docs.py` 的规程文本里手工标注 30–50 条，标出应有的 `fault` / `cause` / `action`；
2. 字段级 P/R/F1：抽取结果与标注比对；
3. 接进 `run_eval.py`，作为第 4 层（现为 本体/护栏/智能体 三层）。

#### 验收

输出形如：

```
fault   P=0.92  R=0.88  F1=0.90
cause   P=0.78  R=0.71  F1=0.74
action  P=0.85  R=0.80  F1=0.82
```

换模型或改 prompt 时，数字要能看到变化；否则这个指标没长在会失败的检查上。

---

### 7. 规则归属写成决策记录（D6）

#### 问题

阈值规则在 `services/rules.py` 里是命令式 if-else（`level_of()`），本体里没有 SWRL 声明。这意味着：

- 改限值要发版；
- 规则与本体可能不一致（`reasoning_view.rule_conflicts()` 是当前唯一的一致性检查，能发现阈值区间重叠，但发现不了「规则与本体声明不符」）。

#### 改法

**不搬规则**（牵动十几处 import，属重构），但写一份 200 字的 ADR：

- 为什么规则留在代码里（规则 10 条、阈值 3 档，手写比推理机更直观；改限值频率低）；
- 当前的一致性保障是什么（`rule_conflicts()` 检阈值重叠与等级冲突）；
- 什么条件下才值得搬进本体（规则数超过 50 条，或需要非技术人员维护）。

#### 验收

新人问「为什么改个报警阈值要发版」时，有据可查。

---

## 三、P2：明确不做（附理由）

这些不是「能力不足」，是**当前规模下的正确取舍**。

| 能力 | 教材域 | 不做的理由 |
|---|---|---|
| 推理机（HermiT / ELK / OWL 2 RL） | D3/D6 | 规则 10 条、阈值 3 档，手写递归更快；引入需处理物化时机与增量维护，收益为负 |
| SWRL 规则 | D6 | 同上。`kg.blocked_by_env()` 已实现 SWRL 等价语义，只是用 Python 表达 |
| R2RML / RML / VKG（Ontop） | D5 | 没有外部 BI 或 SPARQL 消费方；`storage_view` 已能演示四种查询形式 |
| SPARQL 端点 | D5 | 对外全是 REST + JSON，没有查询语言的消费场景 |
| KGE（知识图谱嵌入） | D9 | 几千条边，嵌入无法训练出有效表示 |
| 批流一体 / CDC | D9 | 图规模小、变更频率低，按需轮询足够 |
| 社区发现 + 社区摘要 | D10 | 目前 0 条 CQ 属于「全局性问题」，做了没处用 |
| MDM / 黄金记录 | D8 | 单客户单台账，无多源主数据冲突可裁 |
| 二义性自动检测 | D1 | 6 条 CQ 的歧义已被人工冲突矩阵覆盖 |

**触发条件**：等出现「需要变长路径模式的问题」或「多源系统接入」的真实需求再动。没有 CQ 要的能力，先不建。

---

## 四、卫生问题

### 1. 教材文件已被删除（先确认再动手）

`docs/OMBOK-本体知识体系-教材.md` 已在提交 `9ef89e3` 中删除。这份教材是《十域覆盖对照表》与本文的**唯一核查基准**。

两种可能，处理方式不同：

- **如果是有意移除**（教材另存他处或不再随仓库分发）：建议在 `docs/` 留一个 README 指路，否则后人看到"覆盖对照表"却找不到对照的东西；
- **如果是误删**：`git checkout 9ef89e3^ -- docs/OMBOK-本体知识体系-教材.md` 即可恢复。

在基准归位之前，本文的判定无法被独立复核——这不影响建议本身的可行性（第 1、2、4 项的证据都直接来自代码，不依赖教材）。

### 2. 源码卫生

之前列的四个未跟踪文件（`test_reasoning.py`、`test_frontend_xss.py`、`reasoning_view.py`、`OA-Frontend-Coverage.md`）现已全部纳入版本控制，此项已解决。

### 3. CSP 的 `style-src 'unsafe-inline'`

`windom/api/app.py` 的 CSP 对 `style-src` 保留了 `'unsafe-inline'`，因为前端大量使用内联 `style="width:${x}%"` 画概率条。这是有意识的取舍（样式注入危害远低于脚本，且字符串来源已通过 `esc()` 堵住），已在注释中说明。

若将来把概率条改成 CSS 类，可顺手收紧为 `style-src 'self'`。

---

## 五、如果只做一件事

**做第 1 项：业务不变量进写入门禁。**

理由是它是唯一「存在漏洞 + 已有防护机制却没用上」的地方：

- 项目已经写了 4 个 SHACL 形状；
- 已经建了五层门禁、双签评审、结构指纹；
- 整套治理体系就是为了防「不合规的知识入图」；
- 但运行时只查关系类型，那 4 条业务规则**不在关键路径上**。

补这一处，整条防护链才真正闭环。而且成本只有半天——4 条手写断言，4 条测试。

---

## 附：如何复现本次核查

```bash
cd code
python3 -c "from windom import rdf; [print(s['kind'], s['name']) for s in rdf.shape_list()]"   # 看 4 个手写形状
sed -n '22,32p' windom/services/kg.py                                                          # 看运行时只校验类型
python3 -c "from windom.services import improve, modelreg; print(improve.evaluate_golden(modelreg.params('cause_ranker'))['top1'])"   # 复现 0.8333
python3 docs/oa/eval/run_eval.py --mode all                                                    # 评测 11/13
```

**注意**：`run_eval.py --mode all` 需要服务已启动（`python3 manage.py serve`）；离线部分（本体 + 护栏）不需要。
