"""D05 存储查询与映射：把"知识住在哪儿"做成可观测的四件事。

对应 `D05_重写_存储查询与映射.md` 的四个论点：
1. 存储在 PostgreSQL 的两张表（属性图），双时态、幂等、完整性下沉到数据库；
2. 四种 SPARQL 查询形式（SELECT/CONSTRUCT/ASK/DESCRIBE）各自返回什么——用离线图真跑一遍；
3. `OPTIONAL` 与 `INNER JOIN` 的语义差别会让"真实存在的原因"整条消失——用两条 SQL 对比；
4. 两套本体用了两套 IRI，按 RDF 语义是不可合并的两个图——把词汇对照表摆出来。

这里只做读取与演示，不写库、不改图。
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import db, ontology as ont
from ..db import J
from . import kg, ontology_gov as gov

ONT_DIR = Path(__file__).resolve().parents[2] / "ontology"
WIND_OFFLINE = "https://windom.local/ontology#"   # 离线示范本体的命名空间（类与属性）
DATA_OFFLINE = "https://windom.local/data#"       # 离线示范实例的命名空间
WIND_RUNTIME = "urn:windom:ontology#"             # rdf.py 现场导出的命名空间

# 离线示范词 -> 运行时词。左边是手写 TTL 里的对象属性，右边是 RELATION_SPEC 的键。
# 这张表就是文章说的"那个不存在的等价声明"——现在它存在了，只不过用于展示与断言，不参与运行时。
VOCAB_ALIGN = {
    "possibleCause": "possible_cause",   # 两边碰巧同名
    "needsPart": "needs_part",           # 两边碰巧同名
    "hasRemedy": "remedy",               # 改名
    "hasCheckItem": "check",             # 改名
    "citesDocument": "cites",            # 合并：文档与章节合成一条边
    "citesSection": "cites",             # 合并：章节存进 props/locator
}
# 离线 TTL 里另外还有一组"数据属性"（直接挂字面量）。运行时不用谓词表达，放 JSONB props。
OFFLINE_DATA_PROPS = {
    "stockQuantity": "props.stock_qty", "leadTimeDays": "props.lead_days", "partCode": "key/name 或 props",
    "documentNumber": "Document.key", "section": "props.section", "ruleId": "props.rule_id",
    "maxWaveHeightMetre": "props.max_wave",
}
SKIP_PREDICATES = {"type", "label", "comment", "domain", "range", "versionInfo", "subClassOf", "altLabel"}


# ------------------------------------------------------------------ 1 存储
def storage() -> dict:
    """两张表 + 索引 + 双时态：说明"知识住在哪儿"。"""
    ent = db.q("SELECT type, count(*) n FROM kg_entities WHERE status<>'deprecated' GROUP BY type ORDER BY n DESC")
    rel = db.q("SELECT rel, count(*) n FROM kg_relations WHERE status='active' GROUP BY rel ORDER BY n DESC")
    return {
        "entities": db.scalar("SELECT count(*) FROM kg_entities"),
        "relations": db.scalar("SELECT count(*) FROM kg_relations"),
        "entity_types": len(ent), "relation_types": len(rel),
        "top_entities": ent[:8], "top_relations": rel[:8],
        "indexes": [r["indexname"] for r in db.q(
            "SELECT indexname FROM pg_indexes WHERE tablename IN ('kg_entities','kg_relations') ORDER BY indexname")],
        "unique_guard": db.scalar(
            "SELECT count(*) FROM pg_indexes WHERE indexname='kg_rel_active_unique'") == 1,
        "duplicate_active_edges": db.scalar(
            """SELECT count(*) FROM (SELECT rel, src, dst FROM kg_relations
               WHERE status='active' AND valid_to IS NULL GROUP BY rel, src, dst HAVING count(*)>1) t"""),
        "temporal": {
            "columns": ["valid_from", "valid_to", "status"],
            "expired_edges": db.scalar("SELECT count(*) FROM kg_relations WHERE valid_to IS NOT NULL"),
            "sources": [r["source_type"] for r in db.q(
                "SELECT DISTINCT source_type FROM kg_relations WHERE source_type IS NOT NULL ORDER BY 1")],
        },
        "note": "热数据（传感器采样）不进图，走 ts_realtime/ts_history；图里只放几千条冷知识边。",
    }


# ------------------------------------------------------------------ 2 四种查询形式
def query_forms(fault_key: str = "GearboxOilTempHigh", asset: str = "WT-023") -> dict:
    """在离线图（rdflib）上真跑 SELECT / CONSTRUCT / ASK / DESCRIBE，各自返回其固有形态。"""
    from rdflib import Graph, URIRef

    g = Graph()
    for f in ("ontology.ttl", "data.ttl"):
        p = ONT_DIR / f
        if p.exists():
            g.parse(str(p), format="turtle")
    base = DATA_OFFLINE

    # SELECT：变量绑定表（故障 → 原因）
    row_q = f"""
PREFIX wind: <{WIND_OFFLINE}>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?cause ?label WHERE {{
  ?f a wind:Fault ; rdfs:label "{ont.FAULTS[fault_key]['name']}"@zh ; wind:possibleCause ?cause .
  ?cause rdfs:label ?label .
}}"""
    try:
        rows = [{"cause": str(r.cause).split("#")[-1], "label": str(r.label)} for r in g.query(row_q)]
    except Exception as e:  # 图缺失时不炸，返回错误说明
        rows = []
        return {"ok": False, "error": str(e)[:160]}

    # ASK：存在性判断（SP-008 有没有入库记录）
    ask_q = f"""
PREFIX wind: <{WIND_OFFLINE}>
ASK {{ ?p a wind:SparePart ; wind:partCode "SP-008" . }}"""
    ask = bool(g.query(ask_q).askAnswer)

    # CONSTRUCT：造一张新图（把 possibleCause 反向补成 causedBy）
    cons_q = f"""
PREFIX wind: <{WIND_OFFLINE}>
CONSTRUCT {{ ?cause wind:causedBy ?f }}
WHERE {{ ?f wind:possibleCause ?cause . }}"""
    cons = g.query(cons_q)
    constructed = len(cons)
    sample = []
    for s, p, o in list(cons)[:2]:
        sample.append(f"{str(s).split('#')[-1]} causedBy {str(o).split('#')[-1]}")

    # DESCRIBE：抓某资源周边（两跳展开，语义等价于"描述图"）。
    # 注意实例在 data# 命名空间、类与属性在 ontology#，两者都要跟。
    targets = [f"{base}fault-{fault_key}", f"{base}{asset}"]
    best = {"triples": 0, "node": None, "seen": []}
    for node in targets:
        seen: set = set()
        frontier = {URIRef(node)}          # 必须是 URIRef，传 str 匹配不到任何三元组
        triples = 0
        for _ in range(2):
            nxt = set()
            for s in frontier:
                for p, o in list(g.predicate_objects(s)) + list(g.subject_predicates(s)):
                    triples += 1
                    for cand in (o, p):
                        u = str(cand)
                        if (u.startswith(base) or u.startswith(WIND_OFFLINE)) and u not in seen:
                            seen.add(u)
                            nxt.add(cand)
            frontier = nxt
        if triples > best["triples"]:
            best = {"triples": triples, "node": str(node).split("#")[-1], "seen": sorted(
                {u.split("#")[-1] for u in seen})[:6]}
    return {
        "ok": True, "namespace": WIND_OFFLINE,
        "select": {"rows": rows, "count": len(rows), "form": "变量绑定表"},
        "ask": {"value": ask, "form": "布尔"},
        "construct": {"triples": constructed, "sample": sample, "form": "一张新图"},
        "describe": {"triples": best["triples"], "node": best["node"], "peers": best["seen"], "form": "资源的描述图"},
        "note": "同一个图、同一套数据，四种形式返回四种不同性质的东西——CONSTRUCT 是通往物化推理的桥。",
    }


# ------------------------------------------------------------------ 3 OPTIONAL vs INNER JOIN
def join_semantics(fault_key: str = "GeneratorWindingTempHigh") -> dict:
    """同一个问题两种写法：原因必须带措施带备件（INNER）vs 原因可以没措施（LEFT）。

    这就是文章里那个"会让真实原因整条消失"的坑，在 SQL 里的等价物。
    默认用 `GeneratorWindingTempHigh`：它有 3 个原因，其中 2 个的措施不需要备件，
    INNER JOIN 后只剩 1 个——差异一眼可见。
    """
    inner = db.q("""
        SELECT c.key, c.name FROM kg_entities f
        JOIN kg_relations r1 ON r1.src=f.id AND r1.rel='possible_cause' AND r1.status='active'
        JOIN kg_entities c ON c.id=r1.dst
        JOIN kg_relations r2 ON r2.src=c.id AND r2.rel='remedy' AND r2.status='active'
        JOIN kg_relations r3 ON r3.src=r2.dst AND r3.rel='needs_part' AND r3.status='active'
        WHERE f.type='Fault' AND f.key=%s GROUP BY c.key, c.name ORDER BY c.key""", (fault_key,))
    left = db.q("""
        SELECT c.key, c.name FROM kg_entities f
        JOIN kg_relations r1 ON r1.src=f.id AND r1.rel='possible_cause' AND r1.status='active'
        JOIN kg_entities c ON c.id=r1.dst
        WHERE f.type='Fault' AND f.key=%s GROUP BY c.key, c.name ORDER BY c.key""", (fault_key,))
    inner_keys = {r["key"] for r in inner}
    dropped = [r for r in left if r["key"] not in inner_keys]

    # 对照：项目实际的做法——逐层取，允许取空（等价于 LEFT JOIN / OPTIONAL 语义）
    k = kg.fault_knowledge(fault_key) or {}
    per_cause = []
    for c in k.get("causes", []):
        parts = [p.get("code") for a in c.get("actions", []) for p in (a.get("parts") or [])]
        per_cause.append({"cause": c["name"], "actions": len(c.get("actions") or []), "parts": parts})
    return {
        "fault": fault_key, "fault_name": (ont.FAULTS.get(fault_key) or {}).get("name", fault_key),
        "optional_rows": [r["name"] for r in left], "optional_count": len(left),
        "inner_rows": [r["name"] for r in inner], "inner_count": len(inner),
        "dropped": [r["name"] for r in dropped],
        "verdict": (f"INNER JOIN 少返回 {len(dropped)} 个原因，且不会报错" if dropped
                    else "本用例两种写法结果一致"),
        "project_style": per_cause,
        "note": "项目用『逐层取、允许取空』实现 OPTIONAL 语义：原因必须有，检查项/措施/备件可以没有。"
                "CQ-01 要求返回 4 个原因，少一个就失败——而报错信息会指向查询，不指向数据。",
    }


# ------------------------------------------------------------------ 4 两套本体的词汇对照
def vocabularies() -> dict:
    """离线 TTL 与运行时导出的谓词/命名空间对照，并给出"能不能合并"的判断。

    `status` 的四种取值：
      same      两边谓词同名，仍不能直接 union（命名空间不同），但至少能机械对齐
      renamed   概念在、谓词名不同，靠 VOCAB_ALIGN 建立对应
      data_prop 离线是数据属性（挂字面量），运行时放在 JSONB props 里，不是谓词
      missing   离线有、运行时没有——这是需要 CI 断言的唯一状态

    `renamed` 必须验证目标关系仍存在于 RELATION_SPEC。否则有人把 `remedy` 改名成 `fix`
    之后，`_prop("remedy")` 依旧算得出 "remedy" 这个名字，断言就永远绿灯——
    那正是这类"两份东西应该一致"的约束最典型的失效方式。
    """
    from rdflib import Graph
    from rdflib.namespace import OWL, RDF, RDFS

    g = Graph()
    for f in ("ontology.ttl", "data.ttl"):
        p = ONT_DIR / f
        if p.exists():
            g.parse(str(p), format="turtle")
    offline = {str(p).split("#")[-1] for p in set(g.predicates())} - SKIP_PREDICATES

    from ..rdf import _prop
    runtime = {str(_prop(k)).split("#")[-1] for k in ont.RELATION_SPEC}

    rows, unmapped, dropped = [], [], []
    for name in sorted(offline):
        target = VOCAB_ALIGN.get(name)
        if target and target in ont.RELATION_SPEC:
            rt_name = str(_prop(target)).split("#")[-1]
            # 同名：转换后与离线名一致；改名：概念在，但谓词名不同
            rows.append({"offline": name, "runtime": rt_name, "kind": "object",
                         "status": "same" if rt_name == name else "renamed"})
        elif target:
            # 映射表里写了目标，但 RELATION_SPEC 里已经没有这个关系：谓词被改名或删掉了
            rows.append({"offline": name, "runtime": None, "kind": "object", "status": "missing",
                         "reason": f"VOCAB_ALIGN 期望 {target!r}，但 ontology.RELATION_SPEC 中不存在"})
            unmapped.append(name)
            dropped.append(f"{name} → {target}")
        elif name in OFFLINE_DATA_PROPS:
            rows.append({"offline": name, "runtime": OFFLINE_DATA_PROPS[name],
                         "status": "data_prop", "kind": "data"})
        else:
            rows.append({"offline": name, "runtime": None, "status": "missing", "kind": "?",
                         "reason": "既不在 VOCAB_ALIGN，也不在 OFFLINE_DATA_PROPS"})
            unmapped.append(name)

    offline_classes = len({str(c).split("#")[-1] for c in g.subjects(RDF.type, OWL.Class)} |
                          {str(c).split("#")[-1] for c in g.subjects(RDF.type, RDFS.Class)})
    return {
        "offline_ns": WIND_OFFLINE, "runtime_ns": WIND_RUNTIME,
        "offline_classes": offline_classes, "runtime_classes": len(ont.ENTITY_TYPES),
        "offline_objects": sum(1 for r in rows if r["kind"] == "object"),
        "runtime_objects": len(ont.RELATION_SPEC),
        "rows": rows,
        "same": [r["offline"] for r in rows if r["offline"] == r["runtime"]],
        "renamed": [r["offline"] for r in rows if r["status"] == "renamed"],
        "unmapped": unmapped,
        "broken_align": dropped,
        "mergeable": False,
        "note": "按 RDF 语义，两个命名空间下的同名类毫无关系；直接 union 会得到两个 Fault 节点，"
                "SHACL 随后报『每个故障至少要有一个可能原因』。这是映射层的缺陷，不是文档问题。",
    }


# ------------------------------------------------------------------ 5 映射覆盖率
def mapping_coverage(system: str = "SCADA", codes: Optional[list[str]] = None) -> dict:
    """映射覆盖率 = (|C| - |unmapped(S,C)|) / |C|。文章建议把它接成门禁（≥85%）。"""
    if not codes:
        codes = [r["ext_code"] for r in db.q(
            "SELECT ext_code FROM ontology_mappings WHERE ext_system=%s ORDER BY ext_code", (system,))]
        codes += ["SCADA.UNKNOWN_POINT"]  # 演示：一个确实没有映射的点位
    gap = gov.unmapped(system, codes)
    total = len(codes)
    cov = (total - len(gap)) / total if total else 0.0
    return {"system": system, "total": total, "unmapped": gap,
            "coverage": round(cov, 4), "threshold": 0.85, "pass": cov >= 0.85,
            "note": "指标只有长在一条会失败的检查上才会被真的看——这条可以接进 CI。"}
