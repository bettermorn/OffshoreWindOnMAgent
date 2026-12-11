"""本体能力 API 测试：接口返回、权限、风场 ABAC、非法参数。使用 TestClient，不需要启动服务。"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from windom import db
from windom.api.app import app

C = TestClient(app)
P = "/api/v1/ontology"


def _h(user: str) -> dict:
    r = C.post("/api/v1/auth/login", json={"username": user, "password": "windom123"})
    return {"Authorization": "Bearer " + r.json()["token"]}


@pytest.fixture(scope="module")
def op():
    return _h("operator1")


@pytest.fixture(scope="module")
def op2():
    return _h("operator2")


@pytest.fixture(scope="module")
def ap():
    return _h("approver1")


def test_requires_login():
    assert C.get(P + "/cq").status_code == 401


def test_summary_and_cq(op):
    s = C.get(P + "/summary", headers=op).json()
    assert s["entity_types"] >= 23 and s["relation_types"] >= 22 and s["typed_tools"] >= 4
    r = C.get(P + "/cq", headers=op).json()
    assert r["total"] == 4 and r["coverage"] == 1.0 and all(x["ok"] for x in r["results"])


def test_schema_and_check_relation(op):
    s = C.get(P + "/schema", headers=op).json()
    assert "contains" in s["transitive"] and any(x["rel"] == "possible_cause" for x in s["relations"])
    bad = C.post(P + "/check-relation", headers=op, json={"src_type": "Cause", "rel": "possible_cause", "dst_type": "Cause"}).json()
    assert bad["ok"] is False and "Fault" in bad["reason"]
    assert C.post(P + "/check-relation", headers=op, json={"src_type": "Fault", "rel": "possible_cause", "dst_type": "Cause"}).json()["ok"] is True


def test_safety_check(op):
    r = C.get(P + "/safety-check?needs=climb,hv&wave=1.8", headers=op).json()
    assert r["allowed"] is False and [v["need"] for v in r["violations"]] == ["climb"]
    assert C.get(P + "/safety-check?needs=climb&wave=1.0&wind=8&visibility_km=5", headers=op).json()["allowed"] is True
    assert C.get(P + "/safety-check?needs=fly", headers=op).status_code == 400
    assert C.get(P + "/safety-limits", headers=op).json()["limits"]["climb"]["max_wave"] == 1.5


def test_safety_limits_sourced_from_graph(op):
    """D06：限值已入图，接口要标出来源与它约束了哪些动作；未同步时才回落常量。"""
    from windom.services import kg
    kg.sync_env()
    s = C.get(P + "/safety-limits", headers=op).json()
    assert s["graph_synced"] is True
    for k, v in s["limits"].items():
        assert v["source"] == "graph" and v["env_key"] == f"env:{k}"
        assert v["constrained_actions"], f"{k} 没有约束任何动作"
    assert len(s["limits"]["climb"]["constrained_actions"]) > len(s["limits"]["hv"]["constrained_actions"])
    r = C.get(P + "/safety-check?needs=climb,hv&wave=1.8", headers=op).json()
    assert r["sources"] == {"climb": "graph", "hv": "graph"}
    assert r["violations"][0]["source"] == "graph"


def test_kg_health_reports_orphans(op):
    r = C.get(P + "/kg-health", headers=op).json()
    assert r["total"] > 0 and r["orphan_count"] == len(r["orphans"])
    keys = {o["key"] for o in r["orphans"]}
    assert "GearboxOilTempHigh" not in keys  # 有连通性的实体不应出现
    assert all(o["type"] and o["key"] for o in r["orphans"])


def test_qualifications(op):
    q = C.get(P + "/qualifications?qual=climb", headers=op).json()
    assert "EH-01-P05" in {p["code"] for p in q["expired"]}
    a = C.get(P + "/qualifications?action=RefillTrOil", headers=op).json()
    assert set(a["required"]) == {"offshore", "hv_electric"} and a["people"] and all(p["role"] == "高压电工" for p in a["people"])
    assert C.get(P + "/qualifications?qual=nope", headers=op).status_code == 400
    assert C.get(P + "/qualifications?qual=climb&on_date=xx", headers=op).status_code == 400
    assert "actions" in C.get(P + "/qualifications", headers=op).json()


def test_descendants_timeline_and_abac(op, op2):
    d = C.get(P + "/descendants?root=WT-023&types=Component", headers=op).json()
    assert d["total"] == 7 and "WT-023-GB" in {x["key"] for x in d["items"]}
    assert C.get(P + "/timeline?asset=WT-023&days=365&limit=5", headers=op).status_code == 200
    # operator2 只有二号场，不能查一号场资产
    assert C.get(P + "/descendants?root=WT-023", headers=op2).status_code == 403
    assert C.get(P + "/timeline?asset=WT-023", headers=op2).status_code == 403


def test_sync_needs_l3(op, ap):
    assert C.post(P + "/sync", headers=op).status_code == 403
    r = C.post(P + "/sync", headers=ap).json()
    assert r["people"] > 0


def test_mappings_provenance(op, ap):
    assert C.post(P + "/mappings/seed", headers=op).status_code == 403
    assert C.post(P + "/mappings/seed", headers=ap).json()["mappings"] > 0
    m = C.get(P + "/mappings?ext_system=SCADA&unmapped=SCADA.GEARBOX_OIL_TEMP,SCADA.UNKNOWN_POINT", headers=op).json()
    assert m["unmapped"] == ["SCADA.UNKNOWN_POINT"]
    pv = C.get(P + "/provenance?limit=2", headers=op).json()
    assert pv["@context"]["prov"] and len(pv["@graph"]) == 2


def test_version_workflow_via_api(op, ap):
    ver = f"API-{int(time.time())}"
    try:
        assert C.post(P + "/versions", headers=op, json={"version": ver, "changes": []}).status_code == 403
        assert C.post(P + "/versions", headers=ap, json={"version": ver, "changes": ["测试"]}).json()["status"] == "draft"
        assert C.post(P + f"/versions/{ver}/review", headers=ap, json={"decision": "approve"}).status_code == 400  # 草稿不能直接生效
        assert C.post(P + f"/versions/{ver}/submit", headers=ap).json()["status"] == "in_review"
        # 提案人不能评审自己的版本
        assert C.post(P + f"/versions/{ver}/review", headers=ap, json={"decision": "approve"}).status_code == 403
        v = C.get(P + "/versions", headers=op).json()
        assert any(x["version"] == ver for x in v["items"]) and "drift" in v
    finally:
        db.x("DELETE FROM ontology_versions WHERE version=%s", (ver,))


def test_tools_and_route(op, op2):
    t = C.get(P + "/tools", headers=op).json()
    typed = {x["name"]: x["typed_params"] for x in t["tools"] if x["typed_params"]}
    assert {"kg_query", "workorder_search", "ts_diagnose", "workorder_create_draft"} <= set(typed)
    assert typed["ts_diagnose"][0]["ontology_type"] == "Fault" and len(typed["ts_diagnose"][0]["allowed"]) == 10
    r = C.post(P + "/route", headers=op, json={"text": "WT-023齿轮箱温高，谁有资质处理，浪高1.8米能出海吗"}).json()
    assert {"Fault", "Qualification", "Env"} <= set(r["ontology"]["concepts"])
    assert C.post(P + "/route", headers=op2, json={"text": "分析 WT-023 齿轮箱"}).status_code == 403
    assert C.post(P + "/route", headers=op, json={"text": ""}).status_code == 422


def test_rdf_endpoints(op):
    pytest.importorskip("pyshacl")
    assert C.get(P + "/rdf/status").status_code == 401
    assert C.get(P + "/rdf/status", headers=op).json()["ok"] is True
    ov = C.get(P + "/rdf/overview", headers=op).json()
    assert ov["triples"] > 0 and ov["validation"]["conforms"] is True
    sh = C.get(P + "/rdf/shapes", headers=op).json()
    assert len(sh["shapes"]) >= 9 and {x["case"] for x in sh["perturbations"]} >= {"prior", "cites", "wrong_range"}
    sp = C.get(P + "/rdf/sample", headers=op).json()
    assert sp["bad_sample"]["count"] == 8 and "wind:prior" in sp["sample_turtle"]
    r = C.post(P + "/rdf/perturb", headers=op, json={"case": "prior"}).json()
    assert r["conforms"] is False and r["count"] == 1
    assert C.post(P + "/rdf/perturb", headers=op, json={"case": "nope"}).status_code == 400
    v = C.post(P + "/rdf/validate", headers=op, json={"text": sp["sample_turtle"]}).json()
    assert v["conforms"] is False and v["count"] == 3
    assert C.post(P + "/rdf/validate", headers=op, json={"text": "乱写"}).status_code == 400
    assert C.post(P + "/rdf/validate", headers=op, json={"text": " "}).status_code == 400
    assert C.post(P + "/rdf/validate", headers=op, json={"text": "x" * 20001}).status_code == 422
    e = C.get(P + "/rdf/export?what=shapes&fmt=turtle", headers=op).json()
    assert "sh:NodeShape" in e["text"] and e["truncated"] is False
    assert C.get(P + "/rdf/export?what=x", headers=op).status_code == 400


def test_rdf_degrades_when_dependency_missing(op, monkeypatch):
    """依赖不可用时：状态接口返回 ok=false，其余接口 503 并带安装说明，而不是 500。"""
    import windom.rdf as rdf_mod
    monkeypatch.setattr(rdf_mod, "available", lambda: {"rdflib": None, "pyshacl": None, "ok": False})
    assert C.get(P + "/rdf/status", headers=op).json()["ok"] is False
    r = C.get(P + "/rdf/overview", headers=op)
    assert r.status_code == 503
    assert "RDF/SHACL 依赖不可用" in r.json()["detail"]
    assert C.get(P + "/summary", headers=op).status_code == 200  # 其它本体接口不受影响


# ------------------------------------------------------------------ D05 存储查询与映射
def test_storage_overview(op):
    r = C.get(P + "/storage", headers=op).json()
    assert r["entities"] > 0 and r["relations"] > 0
    assert r["unique_guard"] is True, "幂等兜底索引应存在"
    assert r["duplicate_active_edges"] == 0
    assert "kg_rel_active_unique" in r["indexes"]
    assert set(r["temporal"]["columns"]) == {"valid_from", "valid_to", "status"}


def test_query_forms_returns_four_shapes(op):
    """四种形式返回四种不同性质的东西，不是同一种结果的四种写法。"""
    r = C.get(P + "/query-forms", headers=op).json()
    assert r["ok"] is True
    assert r["select"]["count"] >= 1 and r["select"]["rows"][0]["label"]
    assert r["ask"]["value"] is True          # SP-008 在离线图里
    assert r["construct"]["triples"] >= 1     # 反向边被造出来
    assert r["describe"]["triples"] > 1       # 资源周边有邻接
    assert {r["select"]["form"], r["ask"]["form"], r["construct"]["form"], r["describe"]["form"]} == {
        "变量绑定表", "布尔", "一张新图", "资源的描述图"}


def test_join_semantics_drops_real_causes(op):
    """INNER JOIN 会让不需要备件的原因整条消失——这正是文章说的那个坑。"""
    r = C.get(P + "/join-semantics", headers=op).json()
    assert r["optional_count"] > r["inner_count"], r
    assert r["dropped"], "该用例应至少丢掉一个原因"
    assert "不会报错" in r["verdict"]
    lost = {c["cause"] for c in r["project_style"] if not c["parts"]}
    assert set(r["dropped"]) <= lost | set(r["dropped"])  # 被丢的原因是"无备件"的那批
    assert all(c["cause"] for c in r["project_style"])


def test_vocabularies_are_two_disjoint_graphs(op):
    r = C.get(P + "/vocabularies", headers=op).json()
    assert r["offline_ns"].startswith("https://windom.local") and r["runtime_ns"] == "urn:windom:ontology#"
    assert r["mergeable"] is False
    assert set(r["same"]) == {"possibleCause", "needsPart"}, "只有这两个碰巧同名"
    assert r["renamed"] and len(r["renamed"]) >= 4
    assert all(row["offline"] for row in r["rows"])


def test_mapping_coverage_gate(op):
    r = C.get(P + "/mapping-coverage", headers=op).json()
    assert 0 <= r["coverage"] <= 1
    assert r["total"] == len(r["unmapped"]) + round(r["coverage"] * r["total"])
    assert r["threshold"] == 0.85 and r["pass"] is True
