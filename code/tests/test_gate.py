"""模型迭代门禁（D6 / 持续改进闭环）。

门禁的问题不是"阈值定高了"，而是**绝对阈值遇到会漂移的系统**：
工单持续累积 → freq 折算把先验推走 → 同一份参数黄金集 Top-1 从 87.0% 掉到 83.3%。
拿常数当门禁，等于让它随数据增长必然破线。

这三条测试锁住三件事：
  1. 参数没变时，门禁必须通过（不得因数据漂移而误判为退化）
  2. 模型被做坏时，门禁必须变红（否则只是把阈值调松，没在做质量把关）
  3. 门禁的比较对象是「同一份黄金集上的当前参数」，不是陈旧的历史登记值
"""
from __future__ import annotations

import pytest

from windom.services import improve

GOLDEN_N = 162


def _g(top1: float, n: int = GOLDEN_N) -> dict:
    return {"n": n, "top1": top1, "top3": min(1.0, top1 + 0.15)}


def test_same_params_pass_even_below_absolute_target():
    """同一份参数、同一份黄金集：得分 83.3% 低于 85% 的绝对目标，但门禁应通过。

    这是原失败用例的场景——失败的是阈值设计，不是模型。
    """
    g = _g(0.8333)
    gate = improve.evaluate_gate(g, g, {"top1": 0.95}, {"top1": 0.948})
    assert gate["passed"] is True
    assert gate["target_met"] is False          # 参考线没达到，如实报出来
    assert gate["delta"] == 0.0 and gate["floor"] == pytest.approx(0.8233, abs=1e-6)


def test_degraded_model_fails_gate():
    """人为把原因先验调坏，Top-1 掉到 75%：门禁必须变红。"""
    gate = improve.evaluate_gate(_g(0.75), _g(0.8333), {"top1": 0.95}, {"top1": 0.948})
    assert gate["passed"] is False
    assert gate["golden_ok"] is False and gate["reasons"]


def test_allowance_is_inclusive_boundary():
    """回退幅度刚好等于 allowance 时算通过，再多一点就失败。"""
    base = _g(0.8333)
    ok = improve.evaluate_gate(_g(0.8333 - 0.01), base, {"top1": 0.95}, {"top1": 0.948})
    bad = improve.evaluate_gate(_g(0.8333 - 0.02), base, {"top1": 0.95}, {"top1": 0.948})
    assert ok["passed"] is True
    assert bad["passed"] is False


def test_workorder_regression_blocks_even_if_golden_ok():
    """工单侧变差也必须拦：黄金集是合成样本，闭环工单才是真实分布。"""
    gate = improve.evaluate_gate(_g(0.85), _g(0.8333), {"top1": 0.90}, {"top1": 0.95})
    assert gate["passed"] is False and gate["not_worse_than_current"] is False


def test_baseline_is_recomputed_not_historical():
    """历史登记值只作参考：它是在旧数据上量的，直接拿来比会把数据漂移误判为模型退化。"""
    gate = improve.evaluate_gate(_g(0.8333), _g(0.8333), {"top1": 0.95}, {"top1": 0.948},
                                 historical={"top1": 0.8704})
    assert gate["baseline_source"] == "recomputed_current_params_same_golden_set"
    assert gate["baseline_top1"] == pytest.approx(0.8333)
    assert gate["historical_baseline"] == {"top1": 0.8704}
    # 若误用历史值当基线，83.3% < 87.04% - 1% 会误判为退化
    assert gate["passed"] is True
