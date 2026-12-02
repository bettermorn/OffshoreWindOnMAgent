"""RDF / SHACL 技术栈示范（docs/本体应用.md 6.1 的完整版写法，仅供示范）。

- 把图谱的知识层导出为 RDF（Turtle / JSON-LD），类与属性取自 ontology.RELATION_SPEC。
- 把约束写成 SHACL 形状：既有由 RELATION_SPEC 自动生成的“起点/终点类型”形状，也有手写的业务形状
  （每个故障至少一个可能原因、先验在 0 到 1 之间、每个措施至少引用一份规程……）。
- 用 pyshacl 校验，输出符合性报告。

定位：示范与离线核查。运行时的写入校验仍由 kg.add_relation 里的 Python 检查负责，两者不互相依赖。
依赖：rdflib、pyshacl（见 requirements.txt）。
"""
from __future__ import annotations

from typing import Optional

from rdflib import RDF, RDFS, XSD, Graph, Literal, Namespace, URIRef
from rdflib.collection import Collection
from rdflib.namespace import SH

from . import db, ontology as ont

WIND = Namespace("urn:windom:ontology#")      # 本体：类与属性
DATA = Namespace("urn:windom:data/")          # 实例
PROV = Namespace("http://www.w3.org/ns/prov#")

# 知识层：导出范围（运行层的传感器、事件、工单等体量大，示范不导出）
KNOWLEDGE_TYPES = ("Fault", "Cause", "CheckItem", "Action", "SparePart", "Document", "WarningLevel", "ComponentClass")
KNOWLEDGE_RELS = ("possible_cause", "check", "remedy", "needs_part", "cites", "warning_level", "has_fault", "requires_qual")


def _prop(rel: str) -> URIRef:
    """关系名 snake_case -> 属性 URI，如 possible_cause -> wind:possibleCause。"""
    head, *rest = rel.split("_")
    return WIND[head + "".join(w.capitalize() for w in rest)]


def _cls(t: str) -> URIRef:
    return WIND[t]


def _node(etype: str, key: str) -> URIRef:
    return DATA[f"{etype}/{key}"]


def _bind(g: Graph) -> Graph:
    g.bind("wind", WIND)
    g.bind("data", DATA)
    g.bind("sh", SH)
    g.bind("prov", PROV)
    g.bind("xsd", XSD)
    return g


# ------------------------------------------------------------------ 1 本体 -> RDF 词汇
def ontology_graph() -> Graph:
    """类、属性及其定义域/值域，直接来自 RELATION_SPEC。多个类型的并集用 owl:unionOf 的简化形式（逐个 rdfs:domain 会被解读为交集，
    故这里只在注释里列出，真正的约束交给 SHACL 形状）。"""
    g = _bind(Graph())
    for t in ont.ENTITY_TYPES:
        g.add((_cls(t), RDF.type, RDFS.Class))
        g.add((_cls(t), RDFS.label, Literal(t)))
    for rel, (name, src, dst) in ont.RELATION_SPEC.items():
        p = _prop(rel)
        g.add((p, RDF.type, RDF.Property))
        g.add((p, RDFS.label, Literal(name, lang="zh")))
        g.add((p, RDFS.comment, Literal(f"起点类型 {sorted(src)}；终点类型 {sorted(dst)}")))
    return g


# ------------------------------------------------------------------ 2 图谱 -> RDF 实例
def data_graph(limit_per_type: int = 500) -> Graph:
    """导出知识层实体与关系。关系带 status='active' 且未失效的才导出。"""
    g = _bind(Graph())
    ids: dict[int, URIRef] = {}
    for t in KNOWLEDGE_TYPES:
        for e in db.q("SELECT id, key, name, props FROM kg_entities WHERE type=%s AND status<>'deprecated' ORDER BY id LIMIT %s", (t, limit_per_type)):
            n = _node(t, e["key"])
            ids[e["id"]] = n
            g.add((n, RDF.type, _cls(t)))
            g.add((n, RDFS.label, Literal(e["name"] or e["key"])))
            if t == "Document" and (e["props"] or {}).get("version"):
                g.add((n, WIND.version, Literal(e["props"]["version"])))
    rows = db.q("""SELECT r.rel, r.src, r.dst, r.props, r.confidence, r.source_type, r.source_id, r.reviewer
                   FROM kg_relations r WHERE r.status='active' AND (r.valid_to IS NULL OR r.valid_to > now()) AND r.rel = ANY(%s)""",
                (list(KNOWLEDGE_RELS),))
    for r in rows:
        s, d = ids.get(r["src"]), ids.get(r["dst"])
        if s is None or d is None:
            continue
        g.add((s, _prop(r["rel"]), d))
        # 因果关系上的先验与频次放在受体上，示范里用属性化的简化：先验挂在“原因”节点
        if r["rel"] == "possible_cause":
            prior = (r["props"] or {}).get("prior")
            if prior is not None:
                g.add((d, WIND.prior, Literal(float(prior), datatype=XSD.decimal)))
            g.add((d, WIND.freq, Literal(int((r["props"] or {}).get("freq", 0)), datatype=XSD.integer)))
        if r["source_id"]:
            g.add((s, PROV.wasDerivedFrom, URIRef(f"urn:windom:source/{r['source_type']}/{r['source_id']}")))
    return g


# ------------------------------------------------------------------ 3 SHACL 形状
def _class_or(g: Graph, node, classes: list[str]) -> None:
    """sh:or ( [sh:class A] [sh:class B] ... )"""
    items = []
    for c in sorted(classes):
        b = URIRef(f"urn:windom:shape/_{c}")  # 具名节点便于调试
        g.add((b, SH["class"], _cls(c)))
        items.append(b)
    lst = URIRef(f"urn:windom:shape/_list_{abs(hash(tuple(sorted(classes)))) % 10**8}")
    Collection(g, lst, items)
    g.add((node, SH["or"], lst))


def generated_shapes() -> Graph:
    """由 RELATION_SPEC 自动生成：每个关系的起点类型、终点类型约束（只覆盖知识层导出的关系）。"""
    g = _bind(Graph())
    for rel in KNOWLEDGE_RELS:
        name, src, dst = ont.RELATION_SPEC[rel]
        src_k = sorted(s for s in src if s in KNOWLEDGE_TYPES)
        dst_k = sorted(d for d in dst if d in KNOWLEDGE_TYPES)
        if not src_k or not dst_k:
            continue
        shape = WIND[f"{_prop(rel).split('#')[1][0].upper()}{_prop(rel).split('#')[1][1:]}RangeShape"]
        g.add((shape, RDF.type, SH.NodeShape))
        g.add((shape, SH.targetSubjectsOf, _prop(rel)))
        # 起点类型
        s_node = URIRef(f"{shape}/src")
        g.add((shape, SH.node, s_node))
        g.add((s_node, RDF.type, SH.NodeShape))
        _class_or(g, s_node, src_k)
        g.add((s_node, SH.message, Literal(f"关系 {rel}（{name}）的起点类型须为 {src_k}")))
        # 终点类型
        p_node = URIRef(f"{shape}/dst")
        g.add((shape, SH.property, p_node))
        g.add((p_node, SH.path, _prop(rel)))
        _class_or(g, p_node, dst_k)
        g.add((p_node, SH.message, Literal(f"关系 {rel}（{name}）的终点类型须为 {dst_k}")))
    return g


SHAPES_TTL = """
@prefix wind: <urn:windom:ontology#> .
@prefix sh:   <http://www.w3.org/ns/shacl#> .
@prefix xsd:  <http://www.w3.org/2001/XMLSchema#> .

# 每个故障至少要有一个可能原因，且原因必须是 Cause 类型
wind:FaultShape a sh:NodeShape ;
    sh:targetClass wind:Fault ;
    sh:property [ sh:path wind:possibleCause ; sh:minCount 1 ;
                  sh:message "每个故障至少要有一个可能原因" ] ;
    sh:property [ sh:path wind:possibleCause ; sh:class wind:Cause ;
                  sh:message "故障的可能原因必须是 Cause 类型" ] .

# 每个原因至少有一个对应措施（须为 Action 类型），且先验在 (0,1] 之间
wind:CauseShape a sh:NodeShape ;
    sh:targetClass wind:Cause ;
    sh:property [ sh:path wind:remedy ; sh:minCount 1 ;
                  sh:message "每个原因至少要有一个对应措施" ] ;
    sh:property [ sh:path wind:remedy ; sh:class wind:Action ;
                  sh:message "原因的对应措施必须是 Action 类型" ] ;
    sh:property [ sh:path wind:prior ; sh:minCount 0 ; sh:maxCount 1 ;
                  sh:minExclusive 0 ; sh:maxInclusive 1 ;
                  sh:message "先验概率须在 (0, 1] 之间" ] ;
    sh:property [ sh:path wind:freq ; sh:maxCount 1 ; sh:datatype xsd:integer ; sh:minInclusive 0 ;
                  sh:message "频次须为非负整数" ] .

# 每个措施至少引用一份规程（依据可追溯）
wind:ActionShape a sh:NodeShape ;
    sh:targetClass wind:Action ;
    sh:property [ sh:path wind:cites ; sh:minCount 1 ;
                  sh:message "每个措施至少要引用一份规程，依据须可追溯" ] ;
    sh:property [ sh:path wind:cites ; sh:class wind:Document ;
                  sh:message "措施引用的依据必须是 Document 类型" ] .

# 每份规程必须有版本号
wind:DocumentShape a sh:NodeShape ;
    sh:targetClass wind:Document ;
    sh:property [ sh:path wind:version ; sh:minCount 1 ; sh:message "规程必须有版本号" ] .
"""


def shapes_graph() -> Graph:
    g = _bind(Graph())
    g.parse(data=SHAPES_TTL, format="turtle")
    g += generated_shapes()
    return g


# ------------------------------------------------------------------ 4 校验
def validate(data: Optional[Graph] = None, shapes: Optional[Graph] = None) -> dict:
    """运行 SHACL 校验，返回 {conforms, violations:[{focus, path, message, shape}], count}。"""
    from pyshacl import validate as shacl_validate
    data = data if data is not None else data_graph()
    shapes = shapes if shapes is not None else shapes_graph()
    conforms, report_graph, _ = shacl_validate(data, shacl_graph=shapes, inference="none", abort_on_first=False, meta_shacl=False)
    items = []
    for r in report_graph.subjects(RDF.type, SH.ValidationResult):
        def val(p):
            v = next(report_graph.objects(r, p), None)
            return str(v) if v is not None else None
        items.append({"focus": val(SH.focusNode), "path": val(SH.resultPath), "message": val(SH.resultMessage),
                      "shape": val(SH.sourceShape), "component": (val(SH.sourceConstraintComponent) or "").split("#")[-1]})
    items.sort(key=lambda x: (x["focus"] or "", x["message"] or ""))
    return {"conforms": bool(conforms), "count": len(items), "violations": items}


# ------------------------------------------------------------------ 5 示范：故意写错的数据
def bad_sample() -> Graph:
    """一小段故意违规的数据，演示 SHACL 能拦下什么。不会写入数据库。"""
    g = _bind(Graph())
    f = _node("Fault", "DemoFaultNoCause")                                  # 故障没有任何原因
    g.add((f, RDF.type, _cls("Fault")))
    c = _node("Cause", "DemoCauseBadPrior")                                 # 先验超范围、没有措施
    g.add((c, RDF.type, _cls("Cause")))
    g.add((c, WIND.prior, Literal(1.7, datatype=XSD.decimal)))
    g.add((c, WIND.freq, Literal(-3, datatype=XSD.integer)))
    a = _node("Action", "DemoActionNoDoc")                                  # 措施没有规程依据
    g.add((a, RDF.type, _cls("Action")))
    d = _node("Document", "DEMO-DOC-001")                                   # 规程没有版本号
    g.add((d, RDF.type, _cls("Document")))
    wrong = _node("Fault", "DemoFaultWrongRange")                           # 故障的“可能原因”指向了措施（终点类型错）
    g.add((wrong, RDF.type, _cls("Fault")))
    g.add((wrong, _prop("possible_cause"), a))
    return g


def export(fmt: str = "turtle", which: str = "data") -> str:
    g = {"data": data_graph, "ontology": ontology_graph, "shapes": shapes_graph}[which]()
    if fmt in ("json-ld", "jsonld"):
        ctx = {"wind": str(WIND), "data": str(DATA), "sh": str(SH), "prov": str(PROV), "rdfs": str(RDFS), "xsd": str(XSD)}
        return g.serialize(format="json-ld", context=ctx, indent=2)
    return g.serialize(format=fmt)


# ------------------------------------------------------------------ 6 前端页面所需（均在内存中完成，不写库）
def available() -> dict:
    """依赖是否可用。rdflib、pyshacl 未安装时前端据此提示，而不是报错。"""
    out = {"rdflib": None, "pyshacl": None}
    for name in out:
        try:
            mod = __import__(name)
            out[name] = getattr(mod, "__version__", "?")
        except Exception:  # 未安装，或版本冲突（如 pyparsing 过旧）都视为不可用
            out[name] = None
    return {**out, "ok": all(out.values())}


def shape_list() -> list[dict]:
    """列出每个形状的来源（手写业务形状 / 由 RELATION_SPEC 自动生成）、目标与约束数，便于在页面上说明“校验了什么”。"""
    out = []
    g = shapes_graph()
    manual = set(_manual_shapes())
    for s in sorted(set(g.subjects(RDF.type, SH.NodeShape)), key=str):
        name = str(s).split("#")[-1] if "#" in str(s) else str(s).rsplit("/", 1)[-1]
        if "/" in str(s).split("#")[-1]:  # 自动生成形状里的子节点（/src、/dst）不单独列出
            continue
        msgs = [str(m) for m in g.objects(s, SH.message)]
        for p in g.objects(s, SH.property):
            msgs += [str(m) for m in g.objects(p, SH.message)]
        for n in g.objects(s, SH.node):
            msgs += [str(m) for m in g.objects(n, SH.message)]
        target = next(g.objects(s, SH.targetClass), None) or next(g.objects(s, SH.targetSubjectsOf), None)
        out.append({"name": name, "kind": "手写业务形状" if s in manual else "由 RELATION_SPEC 自动生成",
                    "target": str(target).split("#")[-1] if target else None,
                    "target_kind": "类" if next(g.objects(s, SH.targetClass), None) else "属性的使用者",
                    "rules": sorted(set(msgs))})
    return out


def _manual_shapes() -> list:
    g = Graph()
    g.parse(data=SHAPES_TTL, format="turtle")
    return list(g.subjects(RDF.type, SH.NodeShape))


def overview() -> dict:
    """数据规模与校验结果概览。"""
    d = data_graph()
    classes: dict[str, int] = {}
    for t in KNOWLEDGE_TYPES:
        classes[t] = len(set(d.subjects(RDF.type, _cls(t))))
    return {"triples": len(d), "ontology_triples": len(ontology_graph()), "shape_triples": len(shapes_graph()),
            "classes": classes, "properties": len(ont.RELATION_SPEC), "validation": validate(d)}


def perturb_and_validate(case: str) -> dict:
    """对“当前真实图谱”的内存副本做一处破坏再校验，演示 SHACL 能发现什么。case 见 PERTURBATIONS。不写库。"""
    if case not in PERTURBATIONS:
        raise ValueError(f"未知扰动 {case}，可选 {list(PERTURBATIONS)}")
    d = data_graph()
    desc = PERTURBATIONS[case][1](d)
    r = validate(d)
    return {"case": case, "title": PERTURBATIONS[case][0], "change": desc, **r}


def _p_prior(d: Graph) -> str:
    c = _node("Cause", "GearboxOilTempHigh.CoolerClogged")
    d.set((c, WIND.prior, Literal(2.5, datatype=XSD.decimal)))
    return "把“冷却器堵塞/积尘”的先验改成 2.5"


def _p_cites(d: Graph) -> str:
    a = _node("Action", "CleanFilter")
    for t in list(d.triples((a, _prop("cites"), None))):
        d.remove(t)
    return "删掉“清理冷却器滤网”引用的规程"


def _p_cause(d: Graph) -> str:
    f = _node("Fault", "GearboxOilTempHigh")
    for t in list(d.triples((f, _prop("possible_cause"), None))):
        d.remove(t)
    return "删掉“齿轮箱油温过高”的全部可能原因"


def _p_range(d: Graph) -> str:
    f = _node("Fault", "GearboxOilTempHigh")
    d.add((f, _prop("possible_cause"), _node("Action", "CleanFilter")))
    return "让“齿轮箱油温过高”的可能原因指向一个措施（终点类型错）"


def _p_version(d: Graph) -> str:
    doc = _node("Document", "WI-GB-001")
    for t in list(d.triples((doc, WIND.version, None))):
        d.remove(t)
    return "抹掉《齿轮箱维护规程》的版本号"


# 编号 -> (标题, 扰动函数)
PERTURBATIONS = {
    "prior": ("先验超出范围", _p_prior),
    "cites": ("措施没有规程依据", _p_cites),
    "no_cause": ("故障没有可能原因", _p_cause),
    "wrong_range": ("关系终点类型错误", _p_range),
    "no_version": ("规程没有版本号", _p_version),
}


def validate_turtle(text: str) -> dict:
    """校验用户提供的一段 Turtle 数据（只用内置形状，数据在内存里解析，不写库）。解析失败抛 ValueError。"""
    if len(text) > 20000:
        raise ValueError("数据过长（上限 20000 字符）")
    if not text.strip():
        raise ValueError("请先输入 Turtle 数据")
    g = _bind(Graph())
    try:
        g.parse(data=text, format="turtle")
    except Exception as e:
        lines = [x.strip() for x in str(e).splitlines() if x.strip()]
        where = lines[0] if lines else ""
        what = next((x for x in lines if x.startswith("Bad syntax")), lines[1] if len(lines) > 1 else "")
        raise ValueError(f"Turtle 解析失败：{where} {what.split(' at ^')[0]}".strip())
    return {"triples": len(g), **validate(g)}


SAMPLE_TURTLE = """@prefix wind: <urn:windom:ontology#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .

# 一个先验超范围、又没有对应措施的原因
<urn:windom:data/Cause/MyCause> a wind:Cause ;
    wind:prior "1.7"^^xsd:decimal .

# 一个没有任何可能原因的故障
<urn:windom:data/Fault/MyFault> a wind:Fault .
"""
