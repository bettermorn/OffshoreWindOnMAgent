"""D06 推理 + D08 治理 + D10 检索质量的观测接口测试。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from windom import db
from windom.api.app import app
from windom.services import reasoning_view as rv

C = TestClient(app)
P = "/api/v1/ontology"


@pytest.fixture(scope="module")
def op():
    r = C.post("/api/v1/auth/login", json={"username": "operator1", "password": "windom123"})
    return {"Authorization": "Bearer " + r.json()["token"]}


# ------------------------------------------------------------------ 规则一致性
def test_rule_conflict_detection_finds_real_conflict():
    """默认数据无重叠时应报"无冲突"；插入一条重叠规则后必须能检出等级冲突。

    这条测试是文章那句"阈值规则这一块没有任何一致性检查"的反面证据：
    检测逻辑必须能真的失败，否则它等于没写。
    """
    assert rv.rule_conflicts()["critical"] == 0, "默认数据不应有等级冲突"

    db.insert("rules", {"code": "TEST-OVERLAP", "name": "测试重叠规则", "asset_kind": "turbine",
                        "sensor_type": "gearbox_oil_temp", "fault_key": "GearboxOilTempHigh",
                        "direction": "high", "l1": 80, "l2": 90, "l3": 100, "window_s": 300,
                        "doc_no": "WI-GB-001", "doc_section": "4.2", "status": "active", "version": "v1"})
    try:
        r = rv.rule_conflicts()
        assert r["critical"] >= 1, "应检出等级冲突"
        crit = [c for c in r["conflicts"] if c["severity"] == "critical"]
        # 重叠区间两端的等级必须不同，这正是"取哪个取决于遍历顺序"的根源
        assert all(c["level_a"] != c["level_b"] for c in crit)
        assert all(c["range"][0] is not None for c in crit)
        assert "遍历顺序" in r["verdict"]
        # 92℃ 落在 [90,95]，两条规则给出的等级相同，因此不歧义
        p = rv.probe_value(92, "gearbox_oil_temp")
        assert len(p["hits"]) == 2 and not p["ambiguous"]
        # 87℃ 落在 [85,90]，R-GB-OILT 判 2 级、测试规则判 1 级 → 歧义
        p2 = rv.probe_value(87, "gearbox_oil_temp")
        assert p2["ambiguous"] and len(p2["distinct_levels"]) > 1
    finally:
        db.x("DELETE FROM rules WHERE code='TEST-OVERLAP'")
    assert rv.rule_conflicts()["critical"] == 0, "清理后应回到无冲突"


def test_rule_conflict_api(op):
    r = C.get(P + "/rule-conflicts", headers=op).json()
    assert r["rules"] > 0 and "verdict" in r
    p = C.get(P + "/rule-probe?value=92", headers=op).json()
    assert p["sensor"] == "gearbox_oil_temp" and p["hits"]


# ------------------------------------------------------------------ 先验平滑
def test_prior_smoothing_sums_to_one():
    r = rv.prior_smoothing()
    assert abs(r["sum_prior"] - 1) < 1e-6, "平滑后各原因先验必须和为 1"
    assert r["rows"] and all(x["prior"] is not None for x in r["rows"])
    # freq 高的原因，其 prior 应高于 prior_base
    hot = max(r["rows"], key=lambda x: x["freq"] or 0)
    if (hot["freq"] or 0) > 0:
        assert hot["prior"] > hot["prior_base"]
    assert rv.prior_smoothing("NoSuchFault").get("error")


# ------------------------------------------------------------------ SDQ
def test_data_quality_has_numerator_denominator():
    r = rv.data_quality()
    for k in ("completeness", "timeliness", "lineage"):
        assert r[k]["total"] > 0 and 0 <= r[k]["rate"] <= 1
    assert 0 <= r["consistency"]["conflict_rate"] <= 1
    assert "note" in r


# ------------------------------------------------------------------ 三路召回
def test_recall_compare_three_routes_differ():
    r = rv.recall_compare("齿轮箱油温过高怎么处理", top_k=3)
    assert r["chunks"] > 0 and len(r["vector"]) == 3 and len(r["bm25"]) == 3 and len(r["rrf"]) == 3
    # 两路排序不应完全一致（否则融合没意义）——同分情况除外
    v = [(x["doc_no"], x["section"]) for x in r["vector"]]
    b = [(x["doc_no"], x["section"]) for x in r["bm25"]]
    assert v != b or len(set(v)) == 1, "纯向量与纯 BM25 的排序完全一致，说明两路没有差异"


# ------------------------------------------------------------------ Faithfulness
def test_faithfulness_flags_ungrounded_sentences():
    tid = db.scalar("SELECT id FROM agent_tasks WHERE status='Completed' AND result IS NOT NULL "
                    "ORDER BY id DESC LIMIT 1")
    if not tid:
        pytest.skip("没有可复盘的已完成任务")
    r = rv.faithfulness(str(tid))
    assert 0 <= r["rate"] <= 1
    assert r["sentences"] + r["boilerplate_skipped"] + r["disclaimed"] > 0
    # 无依据的句子必须给出原文，否则无法人工复核
    for x in r["ungrounded"]:
        assert x["sentence"] and x["keywords"] >= x["hit"]


def test_faithfulness_skips_boilerplate():
    """标题、总起句、安全模板、Markdown 碎片都不该计入分母。"""
    from windom.services.reasoning_view import _is_boilerplate
    for s in ("**关于 WT-999 油温的分析：**", "可参考的相关规程要求（适用于齿轮箱油温）：",
              "【安全提示】涉及 停机 等高风险操作", "正常范围与监测要求**"):
        assert _is_boilerplate(s), s
    assert not _is_boilerplate("油温达到二级预警 85℃ 时立即检查冷却器滤网")


def test_faithfulness_api(op):
    tid = db.scalar("SELECT id FROM agent_tasks WHERE status='Completed' ORDER BY id DESC LIMIT 1")
    if not tid:
        pytest.skip("没有可复盘的已完成任务")
    r = C.get(P + f"/faithfulness?task_id={tid}", headers=op).json()
    assert "rate" in r or "error" in r
    assert C.get(P + "/faithfulness?task_id=no-such-task", headers=op).status_code in (200, 422)


def test_reasoning_endpoints_require_login():
    for ep in ("rule-conflicts", "prior-smoothing", "data-quality", "recall-compare"):
        assert C.get(P + "/" + ep).status_code == 401
