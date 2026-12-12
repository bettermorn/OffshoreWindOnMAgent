"""抽取质量 P/R/F1（D9 / 教材 11.5.1）。

要点不是"能算出数字"，而是**数字会长在会失败的检查上**：
  - 指标必须是纯函数 → 可回归、可对比；
  - 换一个更差的抽取器，数字必须变差（否则这个指标没在测任何东西）；
  - 空集不能被粉饰成 1.0。
"""
from __future__ import annotations

import pytest

from windom import db
from windom.services import extract_eval as ee

pytestmark = pytest.mark.skipif(not db.health()["ok"], reason="数据库未初始化 (python3 manage.py seed)")


# ------------------------------------------------------------------ 指标口径
def test_prf_basic_arithmetic():
    assert ee.prf(tp=3, fp=1, fn=1)["precision"] == pytest.approx(0.75)
    assert ee.prf(tp=3, fp=1, fn=1)["recall"] == pytest.approx(0.75)
    assert ee.prf(tp=2, fp=2, fn=2)["f1"] == pytest.approx(0.5)


def test_prf_does_not_dress_up_empty_sets():
    """没有金标就没有召回可言。报 1.0 是最容易犯的粉饰错误。"""
    empty = ee.prf(tp=0, fp=0, fn=0)
    assert empty["precision"] is None and empty["recall"] is None and empty["f1"] is None
    only_fp = ee.prf(tp=0, fp=3, fn=0)
    assert only_fp["precision"] == 0.0 and only_fp["recall"] is None
    only_fn = ee.prf(tp=0, fp=0, fn=3)
    assert only_fn["recall"] == 0.0 and only_fn["precision"] is None


def test_score_case_counts_are_set_based():
    """同一实体抽两次算一次：抽取器重复输出不该被记成两次命中或两次误报。"""
    gold = {"fault": ["A"], "cause": [], "action": []}
    pred = {"fault": ["A", "A", "B"], "cause": [], "action": []}
    s = ee.score_case(gold, pred)
    assert s["fault"] == {"tp": 1, "fp": 1, "fn": 0}


# ------------------------------------------------------------------ 数据集与执行
def test_gold_set_is_substantial_and_well_formed():
    gold = ee.load_gold()
    assert 30 <= len(gold) <= 60, "教材建议标注 30–50 条；太少不足以估计 P/R"
    ids = [g["id"] for g in gold]
    assert len(ids) == len(set(ids))
    for g in gold:
        assert g["doc_no"] and g["section"] and g["text"]
        # 金标的键必须真实存在于本体，否则指标在测一个不存在的目标
        from windom.ontology import FAULTS
        assert set(g["fault"]) <= set(FAULTS)
        for c in g["cause"]:
            fk, _, ck = c.partition(".")
            assert fk in FAULTS and any(x["key"] == ck for x in FAULTS[fk]["causes"]), c


def test_rule_baseline_produces_real_numbers():
    r = ee.run(persist=False)
    assert r["n_gold"] >= 30 and r["extractor"] == "rule-baseline"
    for f in ("fault", "cause", "action"):
        m = r["fields"][f]
        assert m["f1"] is not None and 0.0 <= m["f1"] <= 1.0
    # 基线是有缺陷的（原因/措施要靠语义推断，规则法抽不全）。它必须如实反映这一点，
    # 而不是靠放宽匹配把数字做漂亮。
    assert r["cases_with_error"] > 0
    assert r["fields"]["action"]["recall"] < r["fields"]["fault"]["recall"]


def test_metric_moves_when_extractor_changes():
    """换抽取器，数字必须跟着变——否则这个指标不可用。

    这是整组测试里最重要的一条：一个对实现变化无感的指标，长什么样都没意义。
    """
    gold = ee.load_gold()

    def perfect(text, doc_no="", section=""):
        g = next(x for x in gold if x["text"] == text)
        return {f: list(g.get(f) or []) for f in ee.FIELDS}

    def blind(text, doc_no="", section=""):
        return {f: [] for f in ee.FIELDS}

    best = ee.run(extractor=perfect, gold=gold, persist=False, label="perfect")
    worst = ee.run(extractor=blind, gold=gold, persist=False, label="blind")
    baseline = ee.run(persist=False)
    assert all(best["fields"][f]["f1"] == 1.0 for f in ee.FIELDS)
    assert all(worst["fields"][f]["recall"] == 0.0 for f in ee.FIELDS)
    # 真实基线必须落在两者之间——既不是满分（否则说明金标就是抽取器的输出），
    # 也不是全零（否则说明匹配逻辑根本没生效）
    for f in ee.FIELDS:
        b = baseline["fields"][f]
        if b["f1"] is not None:
            assert 0.0 <= b["f1"] < 1.0, f"{f} 基线 F1={b['f1']}，金标与抽取器可能同源"


def test_run_persists_for_comparison():
    r = ee.run(persist=True, mode="rule")
    try:
        assert r["run_id"]
        rows = ee.history(5)
        assert any(x["id"] == r["run_id"] for x in rows)
        assert rows[0]["metrics"]["fault"]["f1"] is not None
    finally:
        if r.get("run_id"):
            db.x("DELETE FROM extract_eval_runs WHERE id=%s", (r["run_id"],))
