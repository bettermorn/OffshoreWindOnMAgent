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
