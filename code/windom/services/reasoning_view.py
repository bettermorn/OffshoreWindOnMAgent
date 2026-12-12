"""D06 语义推理与计算 + D08 数据治理的观测入口。

三件事：
1. 规则一致性检查（D06）：文章点名"阈值规则这一块没有任何一致性检查"——这里把它变成可算的。
   同一传感器上两条规则若区间重叠，某个读数会同时命中它们，而 `rule_eval` 的返回取决于遍历顺序。
2. 先验平滑（D06）：`prior_base`（专家）× `freq`（工单）→ `prior`，展示加性平滑如何修正先验。
3. 数据质量 SDQ（D08）：完整性 / 一致性 / 时效性，各给分子分母。

不改数据，只读。
"""
from __future__ import annotations

import re
from typing import Any, Optional

from .. import db
from ..ontology import FAULTS, SENSOR_NAME, WARNING_LEVELS
from . import invariants, kg, rules


# ------------------------------------------------------------------ 1 规则一致性
def _band(rule: dict) -> list[tuple[float, float, int]]:
    """把一条规则的三级阈值展开成若干区间 (下界, 上界, 等级)。

    direction=high（越高越严重）：l1..l2 为 1 级，l2..l3 为 2 级，l3..+inf 为 3 级。
    direction=low 同理反向，用负值换算避免写两套比较。
    """
    l1, l2, l3 = float(rule["l1"]), float(rule["l2"]), float(rule["l3"])
    if rule["direction"] == "high":
        return [(l1, l2, 1), (l2, l3, 2), (l3, float("inf"), 3)]
    return [(float("-inf"), l3, 3), (l3, l2, 2), (l2, l1, 1)]


def _overlap(a: tuple[float, float, int], b: tuple[float, float, int]) -> Optional[tuple[float, float]]:
    lo, hi = max(a[0], b[0]), min(a[1], b[1])
    if lo < hi:
        return (lo, hi)
    return None


def rule_conflicts() -> dict:
    """同一传感器上，不同规则的区间重叠。

    重叠本身不一定是错——同一传感器可能挂多条规则（不同故障族）——
    真正的风险是**重叠区间的等级不同**：此时 `rule_eval` 返回两个不同等级，取哪个取决于遍历顺序。
    """
    rs = rules.active_rules()
    by_sensor: dict[str, list[dict]] = {}
    for r in rs:
        by_sensor.setdefault(r["sensor_type"], []).append(r)

    conflicts = []
    for sensor, group in by_sensor.items():
        for i in range(len(group)):
            for j in range(i + 1, len(group)):
                a, b = group[i], group[j]
                for ba in _band(a):
                    for bb in _band(b):
                        ov = _overlap(ba, bb)
                        if not ov:
                            continue
                        lo, hi = ov
                        conflicts.append({
                            "sensor": sensor, "sensor_name": SENSOR_NAME.get(sensor, sensor),
                            "rule_a": a["code"], "rule_b": b["code"],
                            "fault_a": a["fault_key"], "fault_b": b["fault_key"],
                            "range": [None if lo == float("-inf") else lo, None if hi == float("inf") else hi],
                            "level_a": ba[2], "level_b": bb[2],
                            "severity": "critical" if ba[2] != bb[2] else "benign",
                            "sample": (lo + hi) / 2 if lo != float("-inf") and hi != float("inf") else None,
                        })
    conflicts.sort(key=lambda c: (c["severity"] != "critical", c["sensor"], c["rule_a"]))
    return {
        "rules": len(rs), "sensors": len(by_sensor), "conflicts": conflicts,
        "critical": sum(1 for c in conflicts if c["severity"] == "critical"),
        "benign": sum(1 for c in conflicts if c["severity"] == "benign"),
        "verdict": ("存在 %d 处等级冲突：同一读数会命中两条规则且给出不同等级，"
                    "`rule_eval` 取哪个取决于遍历顺序" % sum(1 for c in conflicts if c["severity"] == "critical"))
                   if any(c["severity"] == "critical" for c in conflicts)
                   else "未发现等级冲突（重叠区间的等级一致，结论确定）",
        "per_sensor": [{"sensor": s, "sensor_name": SENSOR_NAME.get(s, s), "rules": len(g),
                        "codes": [r["code"] for r in g],
                        "thresholds": [{"code": r["code"], "l1": r["l1"], "l2": r["l2"], "l3": r["l3"],
                                        "direction": r["direction"]} for r in g]}
                       for s, g in sorted(by_sensor.items()) if len(g) > 1],
    }


def probe_value(value: float, sensor: str) -> dict:
    """给一个读数，看它同时命中哪些规则——冲突的直观演示。"""
    hits = [r for r in rules.rule_eval({sensor: value})]
    return {
        "sensor": sensor, "sensor_name": SENSOR_NAME.get(sensor, sensor), "value": value,
        "hits": [{"rule": h["rule"], "level": h["level"],
                  "level_name": WARNING_LEVELS[h["level"]][0] if h["level"] else "正常",
                  "fault_key": h["fault_key"]} for h in hits],
        "distinct_levels": sorted({h["level"] for h in hits}),
        "ambiguous": len({h["level"] for h in hits}) > 1,
    }


# ------------------------------------------------------------------ 2 先验平滑
def prior_smoothing(fault_key: str = "GearboxOilTempHigh") -> dict:
    """展示 `prior_base`（专家演绎）如何被 `freq`（工单归纳）修正。"""
    k = kg.fault_knowledge(fault_key)
    if not k:
        return {"error": f"未知故障 {fault_key}"}
    raw = [{c["short_key"]: None} for c in []]  # 占位，避免空列表歧义
    base = [{"cause": c["name"], "key": c["short_key"], "prior_base": c.get("prior_base"),
             "freq": c.get("freq", 0), "prior": c.get("prior")} for c in k["causes"]]
    # 无频次时的先验（用于对照）
    for row in base:
        row["delta"] = (round((row["prior"] or 0) - (row["prior_base"] or 0), 4)
                        if row["prior"] is not None and row["prior_base"] is not None else None)
    total_freq = sum(r["freq"] or 0 for r in base)
    return {
        "fault": fault_key, "fault_name": FAULTS.get(fault_key, {}).get("name", fault_key),
        "alpha": kg.FREQ_ALPHA, "total_freq": total_freq, "rows": base,
        "note": "prior = (alpha × prior_base + freq) / (alpha + Σfreq)。"
                "prior_base 是专家写进本体的（演绎产物），freq 是工单闭环攒出来的（归纳证据），"
                "分母用 Σfreq 保证平滑后各原因先验仍和为 1。",
        "sum_prior": round(sum(r["prior"] or 0 for r in base), 6),
    }


# ------------------------------------------------------------------ 3 数据质量 SDQ
def data_quality() -> dict:
    """完整性 / 一致性 / 时效性，各给分子分母。"""
    # 完整性：必填属性（name）缺失的实体
    ent_total = db.scalar("SELECT count(*) FROM kg_entities WHERE status<>'deprecated'") or 0
    ent_noname = db.scalar(
        "SELECT count(*) FROM kg_entities WHERE status<>'deprecated' AND (name IS NULL OR name='')") or 0
    # 一致性：关系起止类型冲突
    conflict_rate = kg.conflict_rate()
    # 时效性：valid_to 已过期但 status 仍为 active 的边
    rel_total = db.scalar("SELECT count(*) FROM kg_relations WHERE status='active'") or 0
    stale = db.scalar(
        "SELECT count(*) FROM kg_relations WHERE status='active' AND valid_to IS NOT NULL AND valid_to < now()") or 0
    # 来源可追溯：缺 source_type 的边
    no_source = db.scalar(
        "SELECT count(*) FROM kg_relations WHERE status='active' AND (source_type IS NULL OR source_type='')") or 0

    def ratio(bad: int, total: int) -> dict:
        return {"bad": bad, "total": total,
                "rate": round(bad / total, 4) if total else 0.0,
                "good_rate": round(1 - bad / total, 4) if total else 1.0}

    return {
        "completeness": ratio(ent_noname, ent_total),
        "consistency": {"conflict_rate": round(conflict_rate, 4), "good_rate": round(1 - conflict_rate, 4),
                        "note": "写入时按 RELATION_SPEC 校验起止类型，这里是已入库数据的表现"},
        # 教材 5.5.1：刚性约束冲突率 = 违反硬约束的实例数 ÷ 总实例数。
        # 起止类型只是其中一半；shapes.ttl 的四条业务不变量由写入断言守住，两本账都摆出来。
        "business_invariants": {**invariants.stats(),
                                "note": "shapes.ttl 业务形状的写入拦截计数（先验区间、措施依据、故障原因、规程版本）"},
        "timeliness": ratio(stale, rel_total),
        "lineage": ratio(no_source, rel_total),
        "note": "四个指标都来自当前库，可复算。完整性看实体，其余看关系——"
                "关系是图的骨架，它的质量决定多跳查询可不可信。",
    }


# ------------------------------------------------------------------ 4 三路召回对照
def recall_compare(query: str, top_k: int = 5) -> dict:
    """同一 query，纯向量 / 纯 BM25 / RRF 融合三路的 top-k 对照。

    文章说"纯向量检索错在哪"——错在专有名词（`WI-GB-001`、`SP-008`）上，
    向量把语义相近但编号不同的文档排在前面；BM25 正好相反。RRF 融合两者。
    """
    from . import documents, embedding as emb

    rows = db.q("""SELECT c.id chunk_id, c.text, c.vec, c.section, d.doc_no, d.title
                   FROM doc_chunks c JOIN documents d ON d.id=c.doc_id WHERE d.status='active'""")
    if not rows:
        return {"query": query, "error": "文档库为空", "vector": [], "bm25": [], "rrf": []}
    qv, qt = emb.embed(query), emb.tokens(query)
    vec = [emb.cosine(qv, r["vec"]) if r["vec"] else 0.0 for r in rows]
    bm = documents._bm25(qt, [emb.tokens(f"{r['title']} {r['text']}") for r in rows])

    def top(scores: list[float]) -> list[dict]:
        order = sorted(range(len(rows)), key=lambda i: scores[i], reverse=True)[:top_k]
        return [{"doc_no": rows[i]["doc_no"], "section": rows[i]["section"], "title": rows[i]["title"],
                 "score": round(scores[i], 4), "text": (rows[i]["text"] or "")[:90]} for i in order]

    fused = documents.search(query, top_k=top_k)
    return {
        "query": query, "chunks": len(rows),
        "vector": top(vec), "bm25": top(bm),
        "rrf": [{"doc_no": r["doc_no"], "section": r["section"], "title": r["title"],
                 "score": r["score"], "vec_score": r["vec_score"], "bm25": r["bm25"],
                 "text": (r["text"] or "")[:90]} for r in fused],
        "note": "RRF 只按名次加权（1/(60+rank)），不依赖分数量纲——余弦与 BM25 的分数不可比，"
                "但名次可比。最后再按标题/章节命中做一次轻量重排。",
    }


# ------------------------------------------------------------------ 5 Faithfulness 探针
_STOP = set("的了是在和与或及等这那有为对以于之其个中上下不也都就而但")


def _keywords(sentence: str) -> list[str]:
    """切关键词：中文按 2-gram，英文/编号按原样。"""
    import re
    out = []
    for tok in re.findall(r"[A-Za-z]+[-\d]*|\d+\.\d+|\d+|[\u4e00-\u9fff]+", sentence):
        if tok.isascii():
            if len(tok) > 1:
                out.append(tok)
        else:
            out.extend(tok[i:i + 2] for i in range(max(1, len(tok) - 1)) if tok[i] not in _STOP)
    return [t for t in out if len(t) >= 2]


def _is_boilerplate(s: str) -> bool:
    """标题行与固定模板句不声称具体事实，不该计入忠实度分母。

    这类句子由系统拼接（`**xxx**：` 标题、`【安全提示】…`、`说明：…`），
    它们不来自检索，也就不存在"有没有依据"的问题。
    """
    t = s.strip()
    if not t:
        return True
    if t.startswith(("**", "#", "【", "说明", "- **")) and len(t) < 90:
        return True
    if re.search(r"^#+\s|^\*\*[^*]{0,40}\*\*[：:]?$", t):
        return True
    # 以冒号结尾的总起句（"可参考的相关规程要求："）不陈述具体事实，只引出下文
    if t.endswith(("：", ":")) and len(t) < 60:
        return True
    # 粗体标记不配对，说明分句切断了 Markdown 格式，是碎片而不是完整句子
    if t.count("**") % 2 == 1:
        return True
    return bool(re.search(r"【安全提示】|须由授权人员|由授权人员决定|仅提供建议|本回答仅说明", t))


def faithfulness(task_id: str) -> dict:
    """把答案切句，逐句检查能否在 sources 里找到依据。

    判定：该句关键词中有足够比例（默认 50%）出现在任一来源的 title/detail 中，即视为"有依据"。
    这是**探针**不是证明——它只能发现"这句话完全无中生有"，不能证明"这句话是对的"。
    """
    import uuid as _uuid
    try:
        _uuid.UUID(str(task_id))
    except (ValueError, AttributeError, TypeError):
        return {"error": f"task_id 不是合法 UUID: {task_id}"}
    t = db.q1("SELECT id, query, result FROM agent_tasks WHERE id=%s", (task_id,))
    if not t:
        return {"error": f"任务不存在: {task_id}"}
    res = t.get("result") or {}
    answer = str(res.get("answer") or "")
    sources = res.get("sources") or []
    if not answer:
        return {"error": "该任务没有答案（可能被拒绝或失败）", "task_id": task_id}
    corpus = " ".join(f"{s.get('title') or ''} {s.get('detail') or ''}" for s in sources)
    corpus_l = corpus.lower()

    import re
    sentences = [s.strip() for s in re.split(r"[。；\n]+|(?<=[.!?])\s+", answer) if len(s.strip()) >= 8]
    checked, skipped = [], 0
    for s in sentences:
        if _is_boilerplate(s):
            skipped += 1
            continue
        kws = _keywords(s)
        if not kws:
            continue
        hit = [k for k in kws if k.lower() in corpus_l]
        ratio = len(hit) / len(kws)
        has_cite = bool(re.search(r"\[\d+\]", s))
        # 明确的"查不到/无法确定"不算无依据——它本来就不声称事实，硬判它不忠实会压低分数。
        disclaim = bool(re.search(r"未涉及|无法确定|查不到|未找到|没有相关|资料不足|无法判断", s))
        checked.append({"sentence": s[:200], "keywords": len(kws), "hit": len(hit),
                        "ratio": round(ratio, 3), "has_cite": has_cite, "disclaim": disclaim,
                        "grounded": ratio >= 0.5 or disclaim})
    scored = [c for c in checked if not c["disclaim"]]
    grounded = sum(1 for c in scored if c["grounded"])
    # 统计/报表类答案的数据来自 API 而非文档，关键词对不上属于探针的已知局限，要标出来
    data_driven = bool(re.search(r"统计|报表|KPI|效率|发电量|MTTR|派发率|平均响应|排名", str(t["query"] or "")))
    return {
        "task_id": task_id, "query": t["query"], "sources": len(sources),
        "sentences": len(scored), "grounded": grounded,
        "rate": round(grounded / len(scored), 4) if scored else 0.0,
        "disclaimed": sum(1 for c in checked if c["disclaim"]), "boilerplate_skipped": skipped,
        "data_driven": data_driven,
        "ungrounded": [c for c in scored if not c["grounded"]][:8],
        "detail": checked[:20],
        "note": ("**本题是统计/报表类**，答案数据来自 API 而非文档，关键词匹配必然偏低——这不是幻觉，是探针的已知局限。"
                 if data_driven else
                 "关键词匹配只能发现『整句无中生有』，不能证明『这句是对的』。"
                 "声明式句子（『资料中未涉及』）单独计数、不计入分母——它不声称事实，不应被判为不忠实。"),
    }
