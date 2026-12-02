"""RDF / SHACL 示范的回归测试：导出、形状、校验。依赖 rdflib、pyshacl。"""
from __future__ import annotations

import pytest
from rdflib import RDF, Literal, XSD

pytest.importorskip("rdflib")
pytest.importorskip("pyshacl")

from windom import ontology as ont, rdf  # noqa: E402


def test_ontology_graph_covers_vocabulary():
    g = rdf.ontology_graph()
    assert (rdf._cls("Fault"), RDF.type, rdf.RDFS.Class) in g
    for rel in ont.RELATION_SPEC:
        assert (rdf._prop(rel), RDF.type, RDF.Property) in g
    assert rdf._prop("possible_cause") == rdf.WIND["possibleCause"]


def test_data_graph_matches_knowledge_layer():
    g = rdf.data_graph()
    assert len(set(g.subjects(RDF.type, rdf._cls("Fault")))) == len(ont.FAULTS)
    assert (rdf._node("Fault", "GearboxOilTempHigh"), rdf._prop("possible_cause"),
            rdf._node("Cause", "GearboxOilTempHigh.CoolerClogged")) in g
    # 先验与频次随原因导出
    prior = next(g.objects(rdf._node("Cause", "GearboxOilTempHigh.CoolerClogged"), rdf.WIND.prior))
    assert 0 < float(prior) <= 1


def test_real_graph_conforms():
    r = rdf.validate()
    assert r["conforms"], r["violations"][:3]


def test_shapes_have_targets_in_real_data():
    d = rdf.data_graph()
    for cls in ("Fault", "Cause", "Action", "Document"):
        assert list(d.subjects(RDF.type, rdf._cls(cls))), f"形状 {cls} 在真实数据里没有目标节点，校验会空转"


def test_bad_sample_is_caught():
    r = rdf.validate(rdf.bad_sample())
    assert not r["conforms"]
    msgs = " ".join(v["message"] for v in r["violations"])
    for must in ("至少要有一个可能原因", "至少要有一个对应措施", "先验概率须在", "必须有版本号", "至少要引用一份规程", "终点类型须为", "必须是 Cause 类型"):
        assert must in msgs, f"未检出：{must}"
    assert {"MinCountConstraintComponent", "MaxInclusiveConstraintComponent", "OrConstraintComponent"} <= {v["component"] for v in r["violations"]}


def test_perturbing_real_data_is_caught():
    d = rdf.data_graph()
    cause = rdf._node("Cause", "GearboxOilTempHigh.CoolerClogged")
    d.set((cause, rdf.WIND.prior, Literal(2.5, datatype=XSD.decimal)))
    action = rdf._node("Action", "CleanFilter")
    for t in list(d.triples((action, rdf._prop("cites"), None))):
        d.remove(t)
    r = rdf.validate(d)
    assert not r["conforms"] and r["count"] == 2


def test_export_formats():
    ttl = rdf.export("turtle", "shapes")
    assert "sh:NodeShape" in ttl and "wind:FaultShape" in ttl
    ld = rdf.export("json-ld", "ontology")
    assert '"@context"' in ld and "wind:possibleCause" in ld
    with pytest.raises(KeyError):
        rdf.export("turtle", "nope")


def test_available_and_overview():
    st = rdf.available()
    assert st["ok"] and st["rdflib"] and st["pyshacl"]
    o = rdf.overview()
    assert o["triples"] > 0 and o["classes"]["Fault"] == len(ont.FAULTS) and o["validation"]["conforms"]


def test_shape_list_distinguishes_manual_and_generated():
    shapes = {s["name"]: s for s in rdf.shape_list()}
    assert shapes["FaultShape"]["kind"] == "手写业务形状" and shapes["FaultShape"]["target"] == "Fault"
    assert shapes["PossibleCauseRangeShape"]["kind"] == "由 RELATION_SPEC 自动生成"
    assert not any("/" in n for n in shapes)  # 自动生成的 /src、/dst 子节点不单独列出
    assert all(s["rules"] for s in shapes.values())


@pytest.mark.parametrize("case", list(rdf.PERTURBATIONS))
def test_each_perturbation_is_caught(case):
    r = rdf.perturb_and_validate(case)
    assert r["conforms"] is False and r["count"] >= 1 and r["change"]
    assert rdf.validate()["conforms"]  # 扰动只发生在内存副本上，真实图谱不受影响


def test_perturb_unknown_case():
    with pytest.raises(ValueError):
        rdf.perturb_and_validate("nope")


def test_validate_turtle():
    r = rdf.validate_turtle(rdf.SAMPLE_TURTLE)
    assert not r["conforms"] and r["triples"] == 3 and r["count"] == 3
    ok = rdf.validate_turtle("@prefix wind: <urn:windom:ontology#> .\n<urn:windom:data/Fault/X> a wind:Fault ;"
                             " wind:possibleCause <urn:windom:data/Cause/Y> .\n<urn:windom:data/Cause/Y> a wind:Cause .")
    assert "至少要有一个对应措施" in str(ok["violations"])  # 原因 Y 还缺措施，故障 X 已有原因，不再报缺原因
    assert "可能原因" not in " ".join(v["message"] for v in ok["violations"] if v["focus"].endswith("/Fault/X"))
    for bad in ("", "  ", "乱写一通"):
        with pytest.raises(ValueError):
            rdf.validate_turtle(bad)
    with pytest.raises(ValueError):
        rdf.validate_turtle("x" * 20001)
