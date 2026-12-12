"""会话记忆与更正语义（D10 / 教材第 12 章多轮应用）。

两个纯函数测试覆盖合并规则，一个集成测试覆盖落库与事件。
集成测试需要数据库；不调用 LLM。
"""
from __future__ import annotations

import datetime as dt
import uuid

import pytest

from windom import db, security
from windom.agents import nlu
from windom.agents.orchestrator import load_thread_memory, merge_perception

pytestmark = pytest.mark.skipif(not db.health()["ok"], reason="数据库未初始化 (python3 manage.py seed)")


# ------------------------------------------------------------------ 合并规则
def test_inherit_when_current_turn_omits():
    merged, corrections, inherited = merge_perception(
        {"assets": [], "component": None, "fault_key": None, "farm": None},
        {"assets": ["WT-023"], "component": "gearbox", "fault_key": "GearboxOilTempHigh", "farm": "EH-01"})
    assert merged["assets"] == ["WT-023"] and merged["fault_key"] == "GearboxOilTempHigh"
    assert set(inherited) == {"assets", "component", "fault_key", "farm"}
    assert corrections == []


def test_correction_overrides_not_appends():
    """更正必须覆盖：只 append 会让「3 号」和「WT-023」两套事实并存。"""
    merged, corrections, _ = merge_perception(
        {"assets": ["WT-023"], "component": None, "fault_key": None, "farm": None},
        {"assets": ["WT-003"], "component": "gearbox", "fault_key": "GearboxOilTempHigh", "farm": None})
    assert merged["assets"] == ["WT-023"]          # 旧值不残留
    assert corrections == [{"field": "assets", "old": ["WT-003"], "new": ["WT-023"]}]


def test_fault_dropped_when_component_changes():
    """部件换了，上文继承的故障不再成立——否则会拿齿轮箱的故障去解释发电机。"""
    merged, corrections, _ = merge_perception(
        {"assets": [], "component": "generator", "fault_key": None, "farm": None},
        {"assets": [], "component": "gearbox", "fault_key": "GearboxOilTempHigh", "farm": None})
    assert merged["fault_key"] is None
    assert any(c["field"] == "fault_key" for c in corrections)


# ------------------------------------------------------------------ 口语设备指称
def test_cn_turbine_alias_recognized():
    """「3 号风机」要能归一成 WT-003，否则更正句里连旧值都取不到。"""
    found, _ = nlu.extract_assets("3 号风机报齿轮箱油温高。")
    assert found == ["WT-003"]
    assert nlu.classify_intent("不是 3 号，是 WT-023。", True)["intent"] == "qa"


# ------------------------------------------------------------------ 装载与隔离
def test_load_thread_memory_reads_prior_turns():
    tid = f"t-mem-{uuid.uuid4().hex[:8]}"
    p = security.SYSTEM
    try:
        t1 = db.insert("agent_tasks", {"id": str(uuid.uuid4()), "trace_id": uuid.uuid4().hex, "kind": "auto",
                                       "query": "3 号风机报齿轮箱油温高。", "requester": p.username,
                                       "status": "WaitingApproval", "thread_id": tid,
                                       "intent": {"assets": ["WT-003"], "component": "gearbox",
                                                  "fault_key": "GearboxOilTempHigh"}})
        mem = load_thread_memory(tid)
        # WaitingApproval 也是有效的一轮：不能因为"还没审批"就把上文丢掉
        assert mem["perception"]["assets"] == ["WT-003"]
        assert mem["perception"]["fault_key"] == "GearboxOilTempHigh"
        assert mem["loaded"] == 1
    finally:
        db.x("DELETE FROM agent_tasks WHERE thread_id=%s", (tid,))
    assert load_thread_memory(tid)["perception"] == {}


def test_empty_thread_means_stateless():
    """不传 thread_id 时行为与改造前一致：空记忆，不影响单轮任务。"""
    mem = load_thread_memory(None)
    assert mem == {"thread_id": None, "perception": {}, "history": [], "loaded": 0}


def test_thread_owner_cannot_be_hijacked():
    """知道别人的 thread_id 也不能续写——否则会话记忆成了跨用户读通道。"""
    from windom.agents import orchestrator
    from windom.tools.registry import PermissionDenied

    tid = f"t-own-{uuid.uuid4().hex[:8]}"
    try:
        db.insert("agent_tasks", {"id": str(uuid.uuid4()), "trace_id": uuid.uuid4().hex, "kind": "auto",
                                  "query": "别人的会话", "requester": "someone-else", "status": "Completed",
                                  "thread_id": tid})
        intruder = security.Principal(username="operator1", role="operator")
        with pytest.raises(PermissionDenied):
            orchestrator.create_task("auto", "续写", intruder, thread_id=tid)
    finally:
        db.x("DELETE FROM agent_tasks WHERE thread_id=%s", (tid,))
