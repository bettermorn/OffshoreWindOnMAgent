"""业务不变量写入门禁（D3 / 教材第 5 章 5.3 形状、5.5.1 刚性约束冲突率）。

四个形状各一条测试，验证「构造违规数据 → 写入必须被拒」。
测试都在临时实体上做，结束后清理，不动种子知识。
"""
from __future__ import annotations

import pytest

from windom import db
from windom.services import invariants, kg, knowledge_eng

pytestmark = pytest.mark.skipif(not db.health()["ok"], reason="数据库未初始化 (python3 manage.py seed)")


def _cleanup(*keys: tuple[str, str]) -> None:
    for etype, key in keys:
        eid = db.scalar("SELECT id FROM kg_entities WHERE type=%s AND key=%s", (etype, key))
        if eid:
            db.x("DELETE FROM kg_relations WHERE src=%s OR dst=%s", (eid, eid))
            db.x("DELETE FROM kg_entities WHERE id=%s", (eid,))


def _candidate(fault_key: str, action_keys: list[str], component_code: str) -> dict:
    """最小可写入的候选结构（payload 的字段与 validate() 产出一致）。"""
    return {"id": 999999, "confidence": 0.9, "source_type": "test", "source_id": "ZZ-INVARIANT",
            "source_locator": "T", "extract_model": "test",
            "payload": {"fault": {"std_key": fault_key, "std_name": fault_key},
                        "component_code": component_code, "cause_keys": [], "action_keys": action_keys,
                        "raw": {"equipment": None, "result": None, "condition": None}, "time": None}}


# ------------------------------------------------------------------ CauseShape
@pytest.mark.parametrize("prior", [1.7, 0, -0.2, 1.0001, "abc"])
def test_prior_out_of_range_rejected(prior):
    f = kg.upsert_entity("Fault", "ZZ.TmpFault", "临时故障")
    c = kg.upsert_entity("Cause", "ZZ.TmpCause", "临时原因")
    try:
        with pytest.raises(kg.OntologyViolation):
            kg.add_relation(f, "possible_cause", c, props={"prior": prior})
        with pytest.raises(kg.OntologyViolation):
            kg.bulk_relations([(f, "possible_cause", c, {"prior": prior}, "test", "t", None, None)])
        assert invariants.stats()["blocked"] > 0
    finally:
        _cleanup(("Fault", "ZZ.TmpFault"), ("Cause", "ZZ.TmpCause"))


def test_prior_in_range_accepted():
    f = kg.upsert_entity("Fault", "ZZ.TmpFault2", "临时故障2")
    c = kg.upsert_entity("Cause", "ZZ.TmpCause2", "临时原因2")
    c2 = kg.upsert_entity("Cause", "ZZ.TmpCause3", "临时原因3")
    try:
        rid = kg.add_relation(f, "possible_cause", c, props={"prior": 0.5, "freq": 2})
        assert rid
        # 频次必须是非负整数
        with pytest.raises(kg.OntologyViolation):
            kg.add_relation(f, "possible_cause", c, props={"freq": -1})
        # 批量路径同样放行合法先验
        assert kg.bulk_relations([(f, "possible_cause", c2, {"prior": 1.0}, "test", "t", None, None)]) == 1
    finally:
        _cleanup(("Fault", "ZZ.TmpFault2"), ("Cause", "ZZ.TmpCause2"), ("Cause", "ZZ.TmpCause3"))


# ------------------------------------------------------------------ ActionShape
def test_action_without_document_rejected():
    """措施没有 cites 边 → 候选不允许入图，且事务内不留下半个案例。"""
    comp = db.q1("SELECT key FROM kg_entities WHERE type='Component' LIMIT 1")["key"]
    before = db.scalar("SELECT count(*) FROM kg_entities WHERE type='Case'")
    kg.upsert_entity("Action", "ZZ.NoCiteAction", "无依据措施")
    try:
        with pytest.raises(kg.OntologyViolation):
            knowledge_eng.activate(_candidate("GearboxOilTempHigh", ["ZZ.NoCiteAction"], comp), "tester")
        assert db.scalar("SELECT count(*) FROM kg_entities WHERE type='Case'") == before
    finally:
        _cleanup(("Action", "ZZ.NoCiteAction"))


# ------------------------------------------------------------------ FaultShape
def test_fault_without_cause_rejected():
    comp = db.q1("SELECT key FROM kg_entities WHERE type='Component' LIMIT 1")["key"]
    kg.upsert_entity("Fault", "ZZ.NoCauseFault", "没有原因的故障")
    try:
        with pytest.raises(kg.OntologyViolation):
            knowledge_eng.activate(_candidate("ZZ.NoCauseFault", ["CleanFilter"], comp), "tester")
        with pytest.raises(kg.OntologyViolation):
            invariants.assert_fault_has_cause(
                kg.get_entity("Fault", "ZZ.NoCauseFault")["id"])
    finally:
        _cleanup(("Fault", "ZZ.NoCauseFault"))


# ------------------------------------------------------------------ DocumentShape
def test_document_without_version_rejected():
    with pytest.raises(kg.OntologyViolation):
        kg.upsert_entity("Document", "ZZ-DOC-001", "无版本规程")
    assert kg.upsert_entity("Document", "ZZ-DOC-002", "有版本规程", {"version": "V1.0"})
    try:
        # 已有版本时，再用空 props 更新不算违规
        assert kg.upsert_entity("Document", "ZZ-DOC-002", "有版本规程")
    finally:
        _cleanup(("Document", "ZZ-DOC-002"))
