"""6.3 三个设计模式的回归测试：部分-整体、事件-时间、角色-参与者。"""
from __future__ import annotations

import datetime as dt

from windom import db
from windom.services import kg

UTC = dt.timezone.utc


def test_part_whole_transitive_contains():
    comps = kg.descendants("WT-023", types=["Component"])
    assert "WT-023-GB" in {c["key"] for c in comps}
    farm = kg.descendants("EH-01", types=["Component"])
    assert "WT-023-GB" in {c["key"] for c in farm}  # 风场→风机→(子系统)→部件，两跳以上也能取到
    assert all(c["type"] == "Component" for c in farm)
    assert "WT-023-GB-OLD" not in {c["key"] for c in comps}  # 旧齿轮箱只有 installed_on 履历，不属于现在的整体


def test_part_whole_filter_by_open_alarm():
    a = db.q1("SELECT farm_id FROM assets WHERE code='WT-023'")
    row = db.insert("alarms", {"farm_id": a["farm_id"], "asset_code": "WT-023", "comp_code": "WT-023-GB",
                               "fault_key": "GearboxOilTempHigh", "title": "测试告警-CQ模式", "level": 2, "status": "open"})
    try:
        hot = kg.descendants("EH-01", types=["Component"], min_alarm_level=2)
        assert [h["key"] for h in hot] == ["WT-023-GB"] and hot[0]["alarm_level"] == 2
        assert kg.descendants("EH-01", types=["Component"], min_alarm_level=3) == []
    finally:
        db.x("DELETE FROM alarms WHERE id=%s", (row["id"],))


def test_event_time_sync_idempotent_and_timeline():
    r1 = kg.sync_events(365)
    r2 = kg.sync_events(365)
    assert r1 == r2
    tl = kg.timeline("WT-023", 365)
    assert tl, "WT-023 一年内应有事件"
    times = [e["occurred_at"] for e in tl]
    assert times == sorted(times, reverse=True)
    assert all((e["props"] or {}).get("kind") in ("alarm", "workorder") for e in tl)
    only_wo = kg.timeline("WT-023", 365, kinds=["workorder"])
    assert only_wo and all(e["props"]["kind"] == "workorder" for e in only_wo)


def test_role_participant_qualification_validity():
    kg.sync_people()
    q = kg.qualified_people("climb")
    expired = {p["code"] for p in q["expired"]}
    valid = {p["code"] for p in q["valid"]}
    assert "EH-01-P05" in expired and "EH-01-P05" not in valid  # 证书过期的人员
    assert "EH-01-P01" in valid
    assert kg.sync_people() == kg.sync_people()  # 幂等


def test_cq04_who_can_perform_with_expiry():
    kg.sync_people()
    r = kg.who_can_perform("RefillTrOil")
    assert set(r["required"]) == {"offshore", "hv_electric"}
    assert r["people"] and all(p["role"] == "高压电工" for p in r["people"])  # 需高压资质，只有高压电工
    assert all(p["expires"] for p in r["people"])
    # 把查询日期推到最早到期者之后：此人应从名单中消失
    first = min(r["people"], key=lambda p: p["expires"])
    later = first["expires"] + dt.timedelta(days=1)
    r2 = kg.who_can_perform("RefillTrOil", on_date=later.astimezone(UTC))
    assert first["code"] not in {p["code"] for p in r2["people"]}
    assert kg.who_can_perform("NoSuchAction")["people"] == []


def test_env_limits_hydrated_into_graph():
    """D06 第 1 步：安全限值从 Python 常量迁进图，Env 有实例、constrains 有边。"""
    from windom.ontology import SAFETY_LIMITS
    r = kg.sync_env()
    assert r["envs"] == len(SAFETY_LIMITS) and r["constraints"] > 0
    assert kg.sync_env() == r, "sync_env 应幂等"
    for work, lim in SAFETY_LIMITS.items():
        got = kg.env_limits(work)
        assert got is not None, f"{work} 未入图"
        for f in ("max_wave", "max_wind", "min_visibility_km", "permit", "quals"):
            assert got[f] == lim[f], f"{work}.{f} 图与常量不一致"
    assert kg.env_limits("no_such_work") is None


def test_env_constrains_actions_and_blocks():
    """SWRL 等价：Env 限值 × constrains 边 → 哪些动作被环境阻断。"""
    kg.sync_env()
    blocked = kg.blocked_by_env(wave_height=1.8)
    assert {b["work_type"] for b in blocked} == {"climb", "offshore"}  # 高压作业限值 2.0m，1.8m 不阻断
    climb = next(b for b in blocked if b["work_type"] == "climb")
    assert climb["rule_id"] == "SAFE-climb-WAVE" and "浪高 1.8 > 1.5" in climb["exceeded"][0]
    assert "CleanFilter" in {a["key"] for a in climb["blocked_actions"]}
    assert kg.blocked_by_env(wave_height=1.4) == []
    assert {b["work_type"] for b in kg.blocked_by_env(wind_speed=13.5)} == {"climb", "offshore"}


def test_safety_check_prefers_graph_limits():
    """作业限值判定优先读图；图不可用时才回落常量，且来源可观测。"""
    from windom.services import resources
    kg.sync_env()
    now = dt.datetime.now(UTC)
    w = {"start": now, "end": now + dt.timedelta(hours=6), "max_wave": 1.2}
    r = resources.safety_check(1, ["climb"], w, {"missing_quals": []}, [])
    assert r["limits_source"] == {"climb": "graph"}
    assert r["required_permits"] == ["climb"]
    assert resources.safety_check(1, ["no_such"], w, {}, [])["limits_source"] == {}


# ------------------------------------------------------------------ 设计模式总览接口
def test_patterns_overview_has_four_patterns_with_live_data():
    """四个设计模式都取自代码里的实际实现，每个都要带实时验证数据与"能答/答不了"。"""
    from windom.services import patterns_view as pv
    r = pv.patterns()
    assert [p["id"] for p in r["patterns"]] == ["part_whole", "event_time", "role_participant", "env_constraint"]
    assert r["transitive"] == ["contains"]
    for p in r["patterns"]:
        assert p["question"] and p["model"] and p["why"] and p["code"], f"{p['name']} 缺说明"
        assert p["data"]["can"] and p["data"]["cannot"], f"{p['name']} 缺能力边界"
    by = {p["id"]: p["data"] for p in r["patterns"]}
    assert by["part_whole"]["components"] > 100, "风场级部件数不应被 LIMIT 截断成个位数"
    assert by["event_time"]["events"] > 0
    assert by["role_participant"]["required"] and by["role_participant"]["expired"]
    assert {b["work_type"] for b in by["env_constraint"]["blocked"]} == {"climb", "offshore"}


def test_descendants_type_filter_pushed_into_sql():
    """回归：类型过滤必须下推，否则「风场 → 只看部件」会被先 LIMIT 后筛选截断。"""
    allx = kg.descendants("EH-01", limit=2000)
    comps = kg.descendants("EH-01", types=["Component"], limit=2000)
    assert len(comps) < len(allx)
    assert len(comps) > 500, f"EH-01 实际有 703 个部件，只拿到 {len(comps)} 个说明过滤顺序有问题"
    assert all(c["type"] == "Component" for c in comps)
    # 子集关系：按类型筛选的结果应包含于全量结果
    assert {c["key"] for c in comps} <= {c["key"] for c in allx}


# ------------------------------------------------------------------ 设计模式问答可答（回归）
def test_pattern_evidence_part_whole_exact_count():
    """「这个风场有哪些部件」在问答里也要答得上，且数量必须精确（不能被 LIMIT 截断）。"""
    from windom.agents.specialists import pattern_evidence
    ev = pattern_evidence("EH-01 风电场下面有哪些部件？", asset="EH-01")
    assert ev and ev[0]["pattern"] == "part_whole"
    m = ev[0]["meta"]
    assert m["components"] == 703, f"应精确到 703 个部件，实得 {m['components']}"
    assert m["total"] > m["components"]
    assert "703" in ev[0]["detail"]


def test_pattern_evidence_event_time():
    from windom.agents.specialists import pattern_evidence
    ev = pattern_evidence("WT-023 过去一年发生了什么？", asset="WT-023")
    assert ev and ev[0]["pattern"] == "event_time"
    assert ev[0]["meta"]["count"] > 0 and "工单" in ev[0]["detail"]


def test_pattern_evidence_role_participant():
    from windom.agents.specialists import pattern_evidence
    ev = pattern_evidence("谁有资质执行 RefillTrOil？")
    assert ev and ev[0]["pattern"] == "role_participant"
    assert set(ev[0]["meta"]["required"]) == {"offshore", "hv_electric"}
    assert ev[0]["meta"]["people"]
    # 问资质有效期时另一路证据也要出
    ev2 = pattern_evidence("登塔作业需要什么资质？证书什么时候过期？")
    assert any(e["meta"].get("expired") for e in ev2 if e["pattern"] == "role_participant")


def test_pattern_evidence_env_constraint():
    from windom.agents.specialists import pattern_evidence
    ev = pattern_evidence("浪高 1.8 米时哪些作业被禁止？")
    assert ev and ev[0]["pattern"] == "env_constraint"
    assert set(ev[0]["meta"]["blocked"]) == {"climb", "offshore"}
    # 未超限时也应给出限值，而不是静默无证据
    ev2 = pattern_evidence("浪高 1.2 米能出海吗")
    assert ev2 and "限值" in ev2[0]["detail"]


def test_pattern_evidence_silent_on_plain_question():
    """普通规程问题不应被塞进图谱证据，避免污染原有检索路径。"""
    from windom.agents.specialists import pattern_evidence
    assert pattern_evidence("齿轮箱油温高怎么处理？", asset="WT-023") == []


def test_intent_routes_pattern_questions_to_qa():
    """设计模式能答的问题，意图分流也要走问答；但真正的诊断问句不能被抢走。"""
    from windom.agents import nlu
    for q in ("WT-023 过去一年发生了什么？", "浪高 1.8 米哪些作业被禁止", "EH-01 风电场下面有哪些部件",
              "谁有资质执行 RefillTrOil", "登塔作业需要什么资质"):
        assert nlu.classify_intent(q, True, use_llm=False)["intent"] == "qa", q
    for q in ("WT-023 齿轮箱告警怎么处理", "WT-023 油温过高是什么原因", "齿轮箱油温高怎么办"):
        assert nlu.classify_intent(q, True, use_llm=False)["intent"] == "diagnose", q
