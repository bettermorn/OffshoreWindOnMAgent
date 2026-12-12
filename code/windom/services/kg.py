"""知识图谱服务（文档 3.3）：以 PostgreSQL 关系表建模实体/关系，递归/多跳查询，时态与溯源，约束校验。

关系带 valid_from/valid_to/source/version/confidence/status；部件更换不覆盖旧数据，规程新版本发布后旧知识标记失效。
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Iterable, Optional

from .. import db
from ..db import J
from ..ontology import check_relation
from . import invariants

ACTIVE = "(r.status='active' AND (r.valid_to IS NULL OR r.valid_to > now()))"


# ----------------------------------------------------------------------------- 写入
# OntologyViolation 同时覆盖两类刚性约束：关系的起止类型（本模块 _validate）
# 与 shapes.ttl 的业务不变量（services/invariants.py）。两者对调用方是同一件事：
# 这条知识不符合本体声明，不许入图。
OntologyViolation = invariants.OntologyViolation


def _validate(triples: list[tuple[int, str, int]]) -> None:
    """按 ontology.RELATION_SPEC 校验 (起点实体, 关系, 终点实体) 的类型；违规则抛 OntologyViolation 并计数。"""
    ids = sorted({i for s, _, d in triples for i in (s, d)})
    if not ids:
        return
    types = {r["id"]: r["type"] for r in db.q("SELECT id,type FROM kg_entities WHERE id = ANY(%s)", (ids,))}
    for s, rel, d in triples:
        msg = check_relation(types.get(s, "?"), rel, types.get(d, "?"))
        if msg:
            VIOLATIONS["count"] += 1
            raise OntologyViolation(msg)
    VIOLATIONS["checked"] += len(triples)


VIOLATIONS = {"checked": 0, "count": 0}  # 刚性约束冲突率 = count / (checked + count)


def conflict_rate() -> float:
    t = VIOLATIONS["checked"] + VIOLATIONS["count"]
    return VIOLATIONS["count"] / t if t else 0.0


def upsert_entity(etype: str, key: str, name: str, props: dict | None = None, status: str = "active") -> int:
    if etype == "Document":
        invariants.assert_document_version(key, props)
    row = db.q1(
        """INSERT INTO kg_entities(type,key,name,props,status) VALUES (%s,%s,%s,%s,%s)
           ON CONFLICT (type,key) DO UPDATE SET name=EXCLUDED.name,
             props = kg_entities.props || EXCLUDED.props,
             status = CASE WHEN EXCLUDED.status='active' THEN 'active' ELSE kg_entities.status END
           RETURNING id""",
        (etype, key, name, J(props or {}), status))
    return row["id"]


def bulk_entities(rows: Iterable[tuple[str, str, str, dict]]) -> dict[tuple[str, str], int]:
    """rows: (type,key,name,props) -> {(type,key): id}"""
    rows = list(rows)
    db.bulk("INSERT INTO kg_entities(type,key,name,props) VALUES %s ON CONFLICT (type,key) DO NOTHING",
            [(t, k, n, J(p)) for t, k, n, p in rows])
    keys = {(t, k) for t, k, _, _ in rows}
    out: dict[tuple[str, str], int] = {}
    types = sorted({t for t, _ in keys})
    for t in types:
        for r in db.q("SELECT id,key FROM kg_entities WHERE type=%s", (t,)):
            if (t, r["key"]) in keys:
                out[(t, r["key"])] = r["id"]
    return out


def get_entity(etype: Optional[str], key: str) -> Optional[dict]:
    if etype:
        return db.q1("SELECT * FROM kg_entities WHERE type=%s AND key=%s", (etype, key))
    return db.q1("SELECT * FROM kg_entities WHERE key=%s ORDER BY (status='active') DESC, id LIMIT 1", (key,))


def add_relation(src: int, rel: str, dst: int, *, props: dict | None = None, source_type: str | None = None,
                 source_id: str | None = None, source_locator: str | None = None, version: str | None = None,
                 extract_model: str | None = None, reviewer: str | None = None, confidence: float = 1.0,
                 status: str = "active", valid_from: Optional[dt.datetime] = None,
                 valid_to: Optional[dt.datetime] = None) -> int:
    """同一(src,rel,dst)已有有效关系则复用并合并属性，避免重复入图。写入前按本体校验起点/终点类型与业务不变量。"""
    _validate([(src, rel, dst)])
    invariants.check_relation_props(rel, props)
    ex = db.q1("""SELECT id FROM kg_relations WHERE src=%s AND rel=%s AND dst=%s AND status<>'deprecated'
                  AND valid_to IS NULL LIMIT 1""", (src, rel, dst))
    if ex:
        if props:
            db.x("UPDATE kg_relations SET props = props || %s WHERE id=%s", (J(props), ex["id"]))
        return ex["id"]
    r = db.insert("kg_relations", {
        "src": src, "rel": rel, "dst": dst, "props": J(props or {}), "source_type": source_type,
        "source_id": source_id, "source_locator": source_locator, "version": version,
        "extract_model": extract_model, "reviewer": reviewer,
        "review_time": dt.datetime.now(dt.timezone.utc) if reviewer else None, "confidence": confidence,
        "status": status, "valid_from": valid_from or dt.datetime.now(dt.timezone.utc), "valid_to": valid_to,
    }, returning="id")
    return r["id"]


def bulk_relations(rows: Iterable[tuple]) -> int:
    """rows: (src,rel,dst,props,source_type,source_id,source_locator,version[,valid_from])"""
    now = dt.datetime.now(dt.timezone.utc)
    rows = list(rows)
    _validate([(r[0], r[1], r[2]) for r in rows])
    # 批量路径同样过业务不变量：整批先全部检查，再一次性写入，避免半批入库
    for r in rows:
        invariants.check_relation_props(r[1], r[3])
    data = []
    for r in rows:
        s, rel, d, p, st, si, sl, v = r[:8]
        vf = r[8] if len(r) > 8 and r[8] else now
        data.append((s, rel, d, J(p or {}), st, si, sl, v, 1.0, "active", vf))
    return db.bulk(
        """INSERT INTO kg_relations(src,rel,dst,props,source_type,source_id,source_locator,version,confidence,status,valid_from)
           VALUES %s""", data)


def close_relation(rel_id: int, when: Optional[dt.datetime] = None) -> None:
    db.x("UPDATE kg_relations SET valid_to=%s WHERE id=%s", (when or dt.datetime.now(dt.timezone.utc), rel_id))


def deprecate_by_source(source_type: str, source_id: str, version: Optional[str] = None) -> int:
    """规程新版本发布：来源于旧版本的知识标记失效(文档 4.7)。"""
    if version:
        return db.x("""UPDATE kg_relations SET status='deprecated', valid_to=now()
                       WHERE source_type=%s AND source_id=%s AND version=%s AND status='active'""",
                    (source_type, source_id, version))
    return db.x("""UPDATE kg_relations SET status='deprecated', valid_to=now()
                   WHERE source_type=%s AND source_id=%s AND status='active'""", (source_type, source_id))


# ----------------------------------------------------------------------------- 查询
def neighbors(eid: int, direction: str = "out", rel: Optional[str] = None, limit: int = 500) -> list[dict]:
    if direction == "out":
        sql = f"""SELECT r.id rid, r.rel, r.props rprops, r.confidence, r.source_type, r.source_id, r.source_locator,
                         r.version, r.valid_from, r.valid_to, e.id, e.type, e.key, e.name, e.props
                  FROM kg_relations r JOIN kg_entities e ON e.id=r.dst
                  WHERE r.src=%s AND {ACTIVE} AND e.status<>'deprecated'"""
    else:
        sql = f"""SELECT r.id rid, r.rel, r.props rprops, r.confidence, r.source_type, r.source_id, r.source_locator,
                         r.version, r.valid_from, r.valid_to, e.id, e.type, e.key, e.name, e.props
                  FROM kg_relations r JOIN kg_entities e ON e.id=r.src
                  WHERE r.dst=%s AND {ACTIVE} AND e.status<>'deprecated'"""
    params: list[Any] = [eid]
    if rel:
        sql += " AND r.rel=%s"
        params.append(rel)
    sql += " LIMIT %s"
    params.append(limit)
    return db.q(sql, params)


def subgraph(key: str, depth: int = 2, max_nodes: int = 300, as_of: Optional[dt.datetime] = None) -> dict:
    """以实体为中心的 BFS 子图(双向)，含时态过滤。as_of 不为空时返回历史时点的有效关系(文档 3.3.2 时态与版本)。"""
    root = get_entity(None, key)
    if not root:
        return {"nodes": [], "edges": [], "root": None}
    nodes: dict[int, dict] = {root["id"]: _node(root)}
    edges: dict[int, dict] = {}
    frontier = [root["id"]]
    for _ in range(max(1, min(depth, 5))):
        if not frontier or len(nodes) >= max_nodes:
            break
        if as_of:
            rows = db.q("""SELECT r.*, s.type st, s.key sk, s.name sn, s.props sp, d.type dtp, d.key dk, d.name dn, d.props dp
                           FROM kg_relations r JOIN kg_entities s ON s.id=r.src JOIN kg_entities d ON d.id=r.dst
                           WHERE (r.src = ANY(%s) OR r.dst = ANY(%s))
                             AND (r.valid_from IS NULL OR r.valid_from <= %s) AND (r.valid_to IS NULL OR r.valid_to > %s)
                             AND r.status IN ('active','deprecated')""", (frontier, frontier, as_of, as_of))
        else:
            rows = db.q(f"""SELECT r.*, s.type st, s.key sk, s.name sn, s.props sp, d.type dtp, d.key dk, d.name dn, d.props dp
                            FROM kg_relations r JOIN kg_entities s ON s.id=r.src JOIN kg_entities d ON d.id=r.dst
                            WHERE (r.src = ANY(%s) OR r.dst = ANY(%s)) AND {ACTIVE}""", (frontier, frontier))
        nxt: list[int] = []
        for r in rows:
            if len(nodes) >= max_nodes:
                break
            for eid, t, k, n, p in ((r["src"], r["st"], r["sk"], r["sn"], r["sp"]), (r["dst"], r["dtp"], r["dk"], r["dn"], r["dp"])):
                if eid not in nodes:
                    nodes[eid] = {"id": eid, "type": t, "key": k, "name": n, "props": p}
                    nxt.append(eid)
            edges[r["id"]] = {"id": r["id"], "source": r["src"], "target": r["dst"], "rel": r["rel"], "props": r["props"],
                              "confidence": r["confidence"], "source_type": r["source_type"], "source_id": r["source_id"],
                              "source_locator": r["source_locator"], "version": r["version"],
                              "valid_from": r["valid_from"], "valid_to": r["valid_to"], "status": r["status"]}
        frontier = nxt
    return {"root": root["id"], "nodes": list(nodes.values()), "edges": list(edges.values())}


def _node(e: dict) -> dict:
    return {"id": e["id"], "type": e["type"], "key": e["key"], "name": e["name"], "props": e["props"]}


def component_installed_history(comp_key: str) -> list[dict]:
    """部件安装履历(含已失效关系)，用于更换追溯。"""
    return db.q("""SELECT r.valid_from, r.valid_to, r.status, t.key turbine, c.key component, r.props
                   FROM kg_relations r JOIN kg_entities c ON c.id=r.src JOIN kg_entities t ON t.id=r.dst
                   WHERE r.rel='installed_on' AND c.key=%s ORDER BY r.valid_from""", (comp_key,))


def fault_knowledge(fault_key: str) -> Optional[dict]:
    """故障 → 可能原因 → 检查项/措施 → 备件/依据 的多跳因果链(仅取 active 且有效的关系)。"""
    f = get_entity("Fault", fault_key)
    if not f:
        return None
    rows = db.q(f"""
        SELECT c.id cid, c.key ckey, c.name cname, c.props cprops, r.props rprops, r.confidence, r.source_type,
               r.source_id, r.source_locator, r.version
        FROM kg_relations r JOIN kg_entities c ON c.id=r.dst
        WHERE r.src=%s AND r.rel='possible_cause' AND {ACTIVE} AND c.status<>'deprecated'""", (f["id"],))
    causes = []
    for c in rows:
        checks = [n["name"] for n in neighbors(c["cid"], "out", "check")]
        actions = []
        for a in neighbors(c["cid"], "out", "remedy"):
            parts = [{"code": p["key"], "name": p["name"]} for p in neighbors(a["id"], "out", "needs_part")]
            docs = [{"doc_no": d["key"], "title": d["name"], "section": d["rprops"].get("section") or d["source_locator"],
                     "version": d["props"].get("version")} for d in neighbors(a["id"], "out", "cites")]
            actions.append({"key": a["key"], "name": a["name"], "parts": parts, "docs": docs,
                            "hours": a["props"].get("hours"), "needs": a["props"].get("needs", []),
                            "l3": a["props"].get("l3", False)})
        causes.append({"key": c["ckey"], "short_key": c["ckey"].split(".")[-1], "name": c["cname"],
                       "prior": float(c["rprops"].get("prior", c["cprops"].get("prior", 0.1))),
                       "prior_base": float(c["rprops"].get("prior", c["cprops"].get("prior", 0.1))),
                       "freq": int(c["rprops"].get("freq", 0) or 0),
                       "signature": c["cprops"].get("signature", {}), "scenario": c["cprops"].get("scenario"),
                       "checks": checks, "actions": actions, "confidence": c["confidence"],
                       "source": {"type": c["source_type"], "id": c["source_id"], "locator": c["source_locator"],
                                  "version": c["version"]}})
    smooth_priors(causes)
    return {"fault": {"key": f["key"], "name": f["name"], "props": f["props"]}, "causes": causes}


FREQ_ALPHA = 50.0  # 先验伪计数：初始先验相当于 50 个历史样本，频次越多越以实测为准


def smooth_priors(causes: list[dict], alpha: float = FREQ_ALPHA) -> list[dict]:
    """把工单闭环累计的 freq 以平滑方式折算进先验(docs/本体应用.md 6.6)：
    prior = (alpha * prior_base + freq) / (alpha + sum(freq))。无频次时保持初始先验。"""
    total = sum(c.get("freq", 0) for c in causes)
    if total > 0:
        for c in causes:
            c["prior"] = (alpha * c["prior_base"] + c.get("freq", 0)) / (alpha + total)
    return causes


def similar_cases(fault_key: str, comp_class: Optional[str] = None, model: Optional[str] = None, limit: int = 5) -> list[dict]:
    """历史相似案例：沿 工单-根因-措施 路径检索(同一故障，优先同型号)。"""
    rows = db.q(f"""
        SELECT w.id, w.wo_no, w.asset_code, w.title, w.root_cause, w.actual_actions, w.result, w.response_minutes,
               w.repair_minutes, w.closed_at, a.model
        FROM work_orders w LEFT JOIN assets a ON a.code = w.asset_code
        WHERE w.fault_key=%s AND w.status='closed' AND w.root_cause IS NOT NULL
        ORDER BY (a.model IS NOT DISTINCT FROM %s) DESC, w.closed_at DESC NULLS LAST LIMIT %s""",
        (fault_key, model, limit))
    return rows


def orphan_entities(types: Optional[list[str]] = None, include_deprecated: bool = False,
                    limit: int = 500) -> list[dict]:
    """死节点扫描：既无有效出边也无有效入边的实体。

    孤立实体不报错、不参与检索，只会在图里安静堆积，所以需要主动扫描。
    典型成因：文档入库了但没有任何措施引用它、抽取出的实体关系没接上、资产退役后边被清空。
    """
    where = ['' if include_deprecated else "e.status <> 'deprecated'"]
    params: list = []
    if types:
        where.append('e.type = ANY(%s)')
        params.append(types)
    cond = ' AND '.join(w for w in where if w)
    params.append(limit)
    return db.q(f"""SELECT e.id, e.type, e.key, e.name, e.status, e.created_at
                    FROM kg_entities e
                    WHERE {cond}
                      AND NOT EXISTS (SELECT 1 FROM kg_relations r
                                      WHERE r.status = 'active' AND (r.src = e.id OR r.dst = e.id))
                    ORDER BY e.type, e.key
                    LIMIT %s""", tuple(params))


def stats() -> dict:
    return {
        "entities": db.q("SELECT type, count(*) n FROM kg_entities WHERE status<>'deprecated' GROUP BY type ORDER BY n DESC"),
        "relations": db.q("SELECT rel, status, count(*) n FROM kg_relations GROUP BY rel, status ORDER BY n DESC"),
        "total_entities": db.scalar("SELECT count(*) FROM kg_entities"),
        "total_relations": db.scalar("SELECT count(*) FROM kg_relations"),
    }


def search_entities(q: str, limit: int = 20) -> list[dict]:
    like = f"%{q}%"
    return db.q("""SELECT id,type,key,name,status FROM kg_entities
                   WHERE (key ILIKE %s OR name ILIKE %s) AND status<>'deprecated' ORDER BY (key ILIKE %s) DESC, type, key LIMIT %s""",
                (like, like, q, limit))


def exists_relation(src_key: str, rel: str, dst_key: str) -> bool:
    return bool(db.q1("""SELECT 1 FROM kg_relations r JOIN kg_entities s ON s.id=r.src JOIN kg_entities d ON d.id=r.dst
                         WHERE s.key=%s AND d.key=%s AND r.rel=%s AND r.status='active' AND r.valid_to IS NULL LIMIT 1""",
                      (src_key, dst_key, rel)))


def component_class_of(comp_key: str) -> Optional[str]:
    r = db.q1("""SELECT d.key FROM kg_relations r JOIN kg_entities s ON s.id=r.src JOIN kg_entities d ON d.id=r.dst
                 WHERE s.key=%s AND r.rel='instance_of' AND r.status='active' LIMIT 1""", (comp_key,))
    return r["key"] if r else None


def relink_document(doc_no: str, new_version: str, sections: set[str]) -> dict:
    """规程新版本发布(文档 4.7)：指向旧版本的“引用依据”边标记失效；新版本仍存在的章节自动重建引用，
    使问答/诊断始终引用最新有效版本；新版本已删除的章节其依据即失效。"""
    doc = db.q1("SELECT id FROM kg_entities WHERE type='Document' AND key=%s", (doc_no,))
    if not doc:
        return {"deprecated": 0, "relinked": 0}
    db.x("UPDATE kg_entities SET props = props || %s WHERE id=%s", (J({"version": new_version}), doc["id"]))
    old = db.q("""SELECT * FROM kg_relations WHERE dst=%s AND rel='cites' AND status='active'
                  AND (version IS DISTINCT FROM %s)""", (doc["id"], new_version))
    relinked = 0
    for r in old:
        db.x("UPDATE kg_relations SET status='deprecated', valid_to=now() WHERE id=%s", (r["id"],))
        sec = (r["props"] or {}).get("section")
        if sec in sections:
            add_relation(r["src"], "cites", r["dst"], props=r["props"], source_type="document", source_id=doc_no,
                         source_locator=sec, version=new_version, confidence=r["confidence"])
            relinked += 1
    return {"deprecated": len(old), "relinked": relinked}


def rebuild_doc_citations() -> dict:
    """按 ontology.FAULTS 中声明的 措施→规程章节，对照 documents 表当前有效版本重建 cites 边。
    用于测试发布临时版本后的复位：版本或章节不符的有效引用置为失效，缺失的引用补建。幂等。"""
    from ..ontology import FAULTS
    wanted: dict[tuple[str, str], set[str]] = {}
    for f in FAULTS.values():
        for c in f["causes"]:
            for a in c["actions"]:
                wanted.setdefault((a["key"], a["doc"][0]), set()).add(a["doc"][1])
    deprecated = added = 0
    for (akey, dno), secs in wanted.items():
        ae, de = get_entity("Action", akey), get_entity("Document", dno)
        doc = db.q1("SELECT version FROM documents WHERE doc_no=%s AND status='active' ORDER BY id DESC LIMIT 1", (dno,))
        if not ae or not de or not doc:
            continue
        ver = doc["version"]
        db.x("UPDATE kg_entities SET props = props || %s WHERE id=%s", (J({"version": ver}), de["id"]))
        deprecated += db.x("""UPDATE kg_relations SET status='deprecated', valid_to=now()
                              WHERE src=%s AND dst=%s AND rel='cites' AND status='active'
                                AND (version IS DISTINCT FROM %s OR NOT ((props->>'section') = ANY(%s)))""",
                             (ae["id"], de["id"], ver, sorted(secs))) or 0
        for sec in sorted(secs):
            ok = db.q1("""SELECT 1 FROM kg_relations WHERE src=%s AND dst=%s AND rel='cites' AND status='active'
                          AND valid_to IS NULL AND version=%s AND props->>'section'=%s LIMIT 1""", (ae["id"], de["id"], ver, sec))
            if not ok:
                add_relation(ae["id"], "cites", de["id"], props={"section": sec}, source_type="document", source_id=dno,
                             source_locator=sec, version=ver)
                added += 1
    return {"deprecated": deprecated, "added": added}


# ----------------------------------------------------------------------------- 设计模式 (docs/本体应用.md 6.3)
_UTC = dt.timezone.utc
_QUAL_NAME = {"offshore": "出海资质", "climb": "登塔资质", "hv_electric": "高压电工资质"}
_NEED_QUAL = {"offshore": "offshore", "climb": "climb", "hv": "hv_electric"}


_ENV_NAME = {"climb": "登塔作业环境", "offshore": "出海作业环境", "hv": "高压作业环境"}


# ----------------------------------------------------------------------------- 环境限值入图 (D05-D10 文档 D06 第 1 步)
def sync_env() -> dict:
    """把安全限值从 `ontology.SAFETY_LIMITS` 迁进图：每个作业类型一个 Env 节点（限值写在 props），
    并按动作声明的 needs 建 `constrains` 边。幂等。

    迁进图之后，「浪高 1.8 米能不能登塔」不再只能由 Python 判断：图里有限值，也有「限值约束了哪些动作」，
    可以像其他问题一样被查询、被血缘追溯、被 SHACL 校验。
    """
    from ..ontology import FAULTS, SAFETY_LIMITS
    envs: dict[str, int] = {}
    for work, lim in SAFETY_LIMITS.items():
        envs[work] = upsert_entity("Env", f"env:{work}", _ENV_NAME.get(work, work),
                                   {"work_type": work, "rule_id": f"SAFE-{work}-WAVE", **lim})
    m = 0
    for f in FAULTS.values():
        for c in f["causes"]:
            for a in c["actions"]:
                ae = get_entity("Action", a["key"])
                if not ae:
                    continue
                for need in a.get("needs") or []:
                    if need in envs:
                        add_relation(envs[need], "constrains", ae["id"], source_type="expert",
                                     source_id="SAFETY_LIMITS", source_locator=need)
                        m += 1
    return {"envs": len(envs), "constraints": m}


def env_limits(work_type: str) -> Optional[dict]:
    """从图里取某类作业的环境限值。图里没有则返回 None（不回落常量，避免掩盖同步问题）。"""
    e = get_entity("Env", f"env:{work_type}")
    if not e:
        return None
    p = dict(e.get("props") or {})
    p.pop("work_type", None)
    return p


def env_constrained_actions(work_type: str) -> list[dict]:
    """该作业类型的限值约束了哪些动作（沿 constrains 边）。前端用它显示「这条限值管着什么」。"""
    e = get_entity("Env", f"env:{work_type}")
    if not e:
        return []
    return [{"key": r["key"], "name": r["name"]} for r in db.q(
        """SELECT a.key, a.name FROM kg_relations r JOIN kg_entities a ON a.id=r.dst
           WHERE r.src=%s AND r.rel='constrains' AND r.status='active' ORDER BY a.key""", (e["id"],))]


def blocked_by_env(wave_height: Optional[float] = None, wind_speed: Optional[float] = None,
                   visibility_km: Optional[float] = None) -> list[dict]:
    """环境限值 × 动作：返回被环境阻断的 (作业类型, 动作, 规则编号, 超限项)。

    等价于文档里那条 SWRL：Env(?e) ∧ 超限(?e) ∧ constrains(?e,?a) → BlockedByEnv(?a)。
    全部从图里读，不再读 Python 常量。
    """
    out: list[dict] = []
    for e in db.q("SELECT id, key, name, props FROM kg_entities WHERE type='Env' AND status<>'deprecated' ORDER BY key"):
        p = e["props"] or {}
        over = []
        if wave_height is not None and p.get("max_wave") is not None and wave_height > float(p["max_wave"]):
            over.append(f"浪高 {wave_height} > {p['max_wave']}")
        if wind_speed is not None and p.get("max_wind") is not None and wind_speed > float(p["max_wind"]):
            over.append(f"风速 {wind_speed} > {p['max_wind']}")
        if visibility_km is not None and p.get("min_visibility_km") is not None and visibility_km < float(p["min_visibility_km"]):
            over.append(f"能见度 {visibility_km} < {p['min_visibility_km']}")
        if not over:
            continue
        acts = db.q("""SELECT a.key, a.name FROM kg_relations r JOIN kg_entities a ON a.id=r.dst
                       WHERE r.src=%s AND r.rel='constrains' AND r.status='active'""", (e["id"],))
        out.append({"work_type": p.get("work_type") or e["key"].split(":")[-1], "env": e["key"],
                    "rule_id": p.get("rule_id"), "exceeded": over,
                    "blocked_actions": [{"key": a["key"], "name": a["name"]} for a in acts]})
    return out


def descendants(root_key: str, types: Optional[list[str]] = None, min_alarm_level: Optional[int] = None,
                as_of: Optional[dt.datetime] = None, limit: int = 2000) -> list[dict]:
    """部分-整体：沿可传递关系 contains 递归取全部后代(风场→风机→子系统→部件)。
    可按实体类型过滤，也可只保留带未关闭告警(级别≥min_alarm_level)的实体，如“风场下所有带二级预警的部件”。"""
    root = get_entity(None, root_key)
    if not root:
        return []
    when = as_of or dt.datetime.now(_UTC)
    st = "('active')" if as_of is None else "('active','deprecated')"
    # 类型过滤必须下推到 SQL：先 LIMIT 再在 Python 里筛，会让「风场 → 只看部件」
    # 只拿到前 2000 个后代里的部件（实测 EH-01 只剩 3 个，而实际有 703 个）。
    type_sql, type_params = "", ()
    if types:
        type_sql = " AND e.type = ANY(%s)"
        type_params = (list(types),)
    rows = db.q("""WITH RECURSIVE tree(id, depth) AS (
                       SELECT %s::int, 0
                       UNION
                       SELECT r.dst, t.depth + 1 FROM tree t JOIN kg_relations r ON r.src = t.id
                       WHERE r.rel = 'contains' AND r.status IN """ + st + """
                         AND (r.valid_from IS NULL OR r.valid_from <= %s) AND (r.valid_to IS NULL OR r.valid_to > %s)
                         AND t.depth < 8)
                   SELECT e.id, e.type, e.key, e.name, e.props, min(tree.depth) depth
                   FROM tree JOIN kg_entities e ON e.id = tree.id
                   WHERE tree.id <> %s AND e.status <> 'deprecated'""" + type_sql + """
                   GROUP BY e.id ORDER BY depth, e.key LIMIT %s""",
                (root["id"], when, when, root["id"], *type_params, limit))
    if min_alarm_level:
        keys = [r["key"] for r in rows]
        hot = {(a["comp_code"] or a["asset_code"]): a["level"] for a in db.q(
            """SELECT asset_code, comp_code, level FROM alarms WHERE status IN ('open','acknowledged') AND level >= %s
               AND (comp_code = ANY(%s) OR asset_code = ANY(%s))""", (min_alarm_level, keys, keys))}
        rows = [{**r, "alarm_level": hot[r["key"]]} for r in rows if r["key"] in hot]
    return rows


def _link_event(ev: int, comp_code: Optional[str], asset_code: Optional[str], fault_key: Optional[str], when: dt.datetime) -> None:
    tgt = get_entity("Component", comp_code) if comp_code else None
    tgt = tgt or (get_entity(None, asset_code) if asset_code else None)
    if tgt:
        try:
            add_relation(ev, "on_asset", tgt["id"], source_type="event", valid_from=when)
        except OntologyViolation:
            pass
    fe = get_entity("Fault", fault_key) if fault_key else None
    if fe:
        add_relation(ev, "about_fault", fe["id"], source_type="event", valid_from=when)


def sync_events(days: int = 30) -> dict:
    """事件-时间：告警与工单统一建模为带发生时刻的 Event 实体，经 on_asset / about_fault 挂到资产与故障。幂等。"""
    since = dt.datetime.now(_UTC) - dt.timedelta(days=days)
    n_alarm = n_wo = 0
    for a in db.q("SELECT id, asset_code, comp_code, fault_key, title, level, raised_at, status FROM alarms WHERE raised_at >= %s", (since,)):
        ev = upsert_entity("Event", f"ALM-{a['id']}", a["title"], {"kind": "alarm", "occurred_at": a["raised_at"].isoformat(),
                                                                 "level": a["level"], "status": a["status"]})
        _link_event(ev, a["comp_code"], a["asset_code"], a["fault_key"], a["raised_at"])
        n_alarm += 1
    for w in db.q("SELECT wo_no, asset_code, comp_code, fault_key, title, status, warning_level, created_at FROM work_orders WHERE created_at >= %s", (since,)):
        ev = upsert_entity("Event", f"EVT-{w['wo_no']}", w["title"], {"kind": "workorder", "occurred_at": w["created_at"].isoformat(),
                                                                    "level": w["warning_level"], "status": w["status"], "wo_no": w["wo_no"]})
        _link_event(ev, w["comp_code"], w["asset_code"], w["fault_key"], w["created_at"])
        n_wo += 1
    return {"alarms": n_alarm, "workorders": n_wo}


def timeline(asset_key: str, days: int = 30, kinds: Optional[list[str]] = None, limit: int = 50) -> list[dict]:
    """事件-时间：某资产(含其全部部件)近 days 天的事件时间线，新的在前。需先 sync_events。"""
    root = get_entity(None, asset_key)
    if not root:
        return []
    ids = [root["id"]] + [d["id"] for d in descendants(asset_key)]
    since = dt.datetime.now(_UTC) - dt.timedelta(days=days)
    rows = db.q("""SELECT e.key, e.name, e.props, r.valid_from occurred_at, f.key fault_key
                   FROM kg_entities e
                   JOIN kg_relations r ON r.src = e.id AND r.rel = 'on_asset' AND r.status = 'active'
                   LEFT JOIN kg_relations rf ON rf.src = e.id AND rf.rel = 'about_fault' AND rf.status = 'active'
                   LEFT JOIN kg_entities f ON f.id = rf.dst
                   WHERE e.type = 'Event' AND r.dst = ANY(%s) AND r.valid_from >= %s
                   ORDER BY r.valid_from DESC LIMIT %s""", (ids, since, limit))
    if kinds:
        rows = [r for r in rows if (r["props"] or {}).get("kind") in kinds]
    return rows


def sync_people() -> dict:
    """角色-参与者：人员入图，人与角色、资质分开建模；holds_qual 关系的 valid_to 即证书到期日。
    同时按本体动作声明写入 措施→所需资质 (requires_qual)。幂等。"""
    from ..ontology import FAULTS
    quals = {q: upsert_entity("Qualification", q, name) for q, name in _QUAL_NAME.items()}
    n = 0
    for p in db.q("SELECT code, name, role, quals, cert_expire FROM personnel"):
        pe = upsert_entity("Person", p["code"], p["name"], {"role": p["role"]})
        re_ = upsert_entity("Role", p["role"], p["role"])
        add_relation(pe, "holds_role", re_, source_type="ledger", source_id="personnel")
        exp = dt.datetime.combine(p["cert_expire"], dt.time(23, 59, 59), tzinfo=_UTC) if p["cert_expire"] else None
        for q in p["quals"] or []:
            if q not in quals:
                continue
            ex = db.q1("SELECT id FROM kg_relations WHERE src=%s AND rel='holds_qual' AND dst=%s AND status='active' LIMIT 1", (pe, quals[q]))
            if ex:
                db.x("UPDATE kg_relations SET valid_to=%s WHERE id=%s", (exp, ex["id"]))
            else:
                add_relation(pe, "holds_qual", quals[q], source_type="ledger", source_id="personnel", valid_to=exp)
        n += 1
    m = 0
    for f in FAULTS.values():
        for c in f["causes"]:
            for a in c["actions"]:
                ae = get_entity("Action", a["key"])
                for need in a.get("needs") or []:
                    q = _NEED_QUAL.get(need)
                    if ae and q:
                        add_relation(ae["id"], "requires_qual", quals[q], source_type="document", source_id=a["doc"][0], source_locator=a["doc"][1])
                        m += 1
    return {"people": n, "action_requirements": m}


def qualified_people(qual: str, on_date: Optional[dt.datetime] = None) -> dict:
    """角色-参与者：谁持有某资质。返回 valid(证书在 on_date 仍有效，含到期日) 与 expired(已过期)。"""
    when = on_date or dt.datetime.now(_UTC)
    rows = db.q("""SELECT p.key, p.name, p.props, r.valid_to FROM kg_entities p
                   JOIN kg_relations r ON r.src = p.id AND r.rel = 'holds_qual' AND r.status = 'active'
                   JOIN kg_entities q ON q.id = r.dst AND q.type = 'Qualification' AND q.key = %s
                   WHERE p.type = 'Person' ORDER BY p.key""", (qual,))
    out = {"qual": qual, "valid": [], "expired": []}
    for r in rows:
        item = {"code": r["key"], "name": r["name"], "role": (r["props"] or {}).get("role"), "expires": r["valid_to"]}
        (out["expired"] if r["valid_to"] and r["valid_to"] < when else out["valid"]).append(item)
    return out


def who_can_perform(action_key: str, on_date: Optional[dt.datetime] = None) -> dict:
    """CQ-04：谁有资质执行某措施，证书何时到期。要求持有该措施声明的全部资质且均未过期。"""
    ae = get_entity("Action", action_key)
    if not ae:
        return {"action": action_key, "required": [], "people": []}
    req = [n["key"] for n in neighbors(ae["id"], "out", "requires_qual")]
    per = [qualified_people(q, on_date) for q in req]
    ok: dict[str, dict] = {}
    for i, pq in enumerate(per):
        codes = {p["code"]: p for p in pq["valid"]}
        ok = codes if i == 0 else {c: v for c, v in ok.items() if c in codes}
        for c, v in ok.items():
            exp = codes.get(c, {}).get("expires")
            if exp and (not v.get("expires") or exp < v["expires"]):
                v["expires"] = exp
    return {"action": action_key, "required": req, "people": sorted(ok.values(), key=lambda x: x["code"])}
