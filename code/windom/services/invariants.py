"""刚性业务约束的写入门禁（教材第 5 章 D3 形式化表达与约束；对应 `ontology/shapes.ttl`）。

教材 5.3 把 OWL 表达不了的业务红线交给 SHACL 形状（形状模型 + 约束构件），5.5.1 又要求
把「刚性约束冲突率」摆上治理看板。本项目此前只做了一半：`ontology/shapes.ttl` 写了 4 个
手写业务形状、能离线校验，但运行时写图走的是 `kg._validate()`，它只查关系的起止类型。
于是「先验 1.7 的原因」「没有规程依据的措施」「没有任何原因的故障」都能直接进库，
只有跑 `scripts/check_ontology.py` 时才会暴露——而它校验的是 `ontology/data.ttl`，
不是运行时数据库。

**有约束，但约束不在关键路径上**，等于没有。本模块把 4 条形状翻译成写入时的断言：

| shapes.ttl 形状 | 不变量 | 接入点 |
|---|---|---|
| `CauseShape` | 先验 ∈ (0, 1]，频次为非负整数 | `kg.add_relation` / `kg.bulk_relations` 写 `possible_cause` 时 |
| `ActionShape` | 每个措施至少有一条 `cites` 边 | `knowledge_eng.activate()` 写入 `adopted` 之后 |
| `FaultShape` | 每个故障至少有一个 `possible_cause` | `knowledge_eng.activate()` 落库前 |
| `DocumentShape` | 规程必须有版本号 | `kg.upsert_entity()` 写 `Document` 时 |

不用 pyshacl 做在线校验，是规模上的取舍：每次写入都把全图序列化成 RDF 再校验是几百
毫秒量级，而这里只需要 4 条 SQL 断言。全量离线校验仍由 `scripts/check_ontology.py` 负责，
两层各司其职：断言守关键路径，SHACL 守数据快照。

冲突计数分两本账：类型冲突仍记在 `kg.VIOLATIONS`（`kg.conflict_rate()`），业务不变量
记在本模块的 `GATE`（`stats()`），两者一起构成教材 5.5.1 的刚性约束冲突率。
"""
from __future__ import annotations

from typing import Any, Optional

from .. import db

# 业务不变量门禁的计数：blocked / (checked + blocked) = 业务规则冲突率
GATE = {"checked": 0, "blocked": 0}


class OntologyViolation(ValueError):
    """写入违反本体声明（关系的类型或业务不变量）。"""


def stats() -> dict:
    """业务不变量门禁的放行/拦截统计，供数据质量看板使用。"""
    total = GATE["checked"] + GATE["blocked"]
    return {"checked": GATE["checked"], "blocked": GATE["blocked"],
            "conflict_rate": round(GATE["blocked"] / total, 6) if total else 0.0,
            "rules": ["prior_range", "action_cited", "fault_has_cause", "document_version"]}


def _reject(msg: str) -> None:
    GATE["blocked"] += 1
    raise OntologyViolation(msg)


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ 不变量 1：先验与频次
def check_relation_props(rel: str, props: Optional[dict]) -> None:
    """写 `possible_cause` 的 props 前校验：先验 ∈ (0, 1]，频次为非负整数。

    对应 `CauseShape` 的 `sh:minExclusive 0 ; sh:maxInclusive 1` 与 `sh:minInclusive 0`。
    先验是会直接乘进贝叶斯排序的权重，越界不是"难看"，是排序结论被反转。
    """
    if rel != "possible_cause":
        return
    props = props or {}
    if "prior" in props:
        prior = _num(props.get("prior"))
        if prior is None:
            _reject(f"原因先验必须是数值，收到 {props.get('prior')!r}")
        if not (0 < prior <= 1):
            _reject(f"原因先验须在 (0, 1] 之间，收到 {prior}（shapes.ttl CauseShape）")
    if "freq" in props:
        freq = _num(props.get("freq"))
        if freq is None or freq < 0 or int(freq) != freq:
            _reject(f"原因频次须为非负整数，收到 {props.get('freq')!r}")
    GATE["checked"] += 1


# ------------------------------------------------------------------ 不变量 2：措施须有依据
def assert_action_cited(action_ids: list[int]) -> None:
    """措施至少要引用一份规程（`ActionShape`：`wind:citesDocument ; sh:minCount 1`）。

    依据不可追溯的措施，在问答里只能给出"该怎么做"而说不出"凭哪条规程第几节"，
    正是 CQ-04 要求的那一环。
    """
    ids = sorted({i for i in action_ids if i})
    if not ids:
        return
    cited = {r["src"] for r in db.q(
        """SELECT DISTINCT r.src FROM kg_relations r
           WHERE r.src = ANY(%s) AND r.rel='cites' AND r.status='active'
             AND (r.valid_to IS NULL OR r.valid_to > now())""", (ids,))}
    bare = [i for i in ids if i not in cited]
    if bare:
        names = {r["id"]: r["key"] for r in db.q("SELECT id,key FROM kg_entities WHERE id = ANY(%s)", (bare,))}
        _reject(f"措施缺少规程依据（cites 边）：{', '.join(names.get(i, str(i)) for i in bare)}（shapes.ttl ActionShape）")
    GATE["checked"] += len(ids)


# ------------------------------------------------------------------ 不变量 3：故障须有原因
def assert_fault_has_cause(fault_id: int) -> None:
    """故障至少要有一个可能原因（`FaultShape`：`wind:possibleCause ; sh:minCount 1`）。

    没有原因的故障在诊断时只能给出空排序，前端会显示"无候选"，看起来像模型没算，
    实际是图里缺知识。
    """
    if not fault_id:
        return
    n = db.scalar("""SELECT count(*) FROM kg_relations
                     WHERE src=%s AND rel='possible_cause' AND status='active'
                       AND (valid_to IS NULL OR valid_to > now())""", (fault_id,))
    if not n:
        row = db.q1("SELECT key FROM kg_entities WHERE id=%s", (fault_id,)) or {}
        _reject(f"故障 {row.get('key', fault_id)} 没有任何可能原因（shapes.ttl FaultShape）")
    GATE["checked"] += 1


# ------------------------------------------------------------------ 不变量 4：规程须有版本
def assert_document_version(key: str, props: Optional[dict]) -> None:
    """规程必须有版本号（`DocumentShape`）。版本是"这条知识依据哪一版规程"的唯一线索，
    缺失后新旧版本的知识无法区分，失效传播也就无从谈起。
    """
    if not key:
        return
    props = props or {}
    if str(props.get("version") or "").strip():
        GATE["checked"] += 1
        return
    ex = db.q1("SELECT props FROM kg_entities WHERE type='Document' AND key=%s", (key,))
    if ex and str((ex["props"] or {}).get("version") or "").strip():
        GATE["checked"] += 1
        return
    _reject(f"规程 {key} 缺少版本号（shapes.ttl DocumentShape）")
