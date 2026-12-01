'''能力问句(CQ)回归测试：每条 CQ 一个用例，外加覆盖率门禁。'''
from __future__ import annotations

import pytest

from windom import cq


@pytest.mark.parametrize('cid,question,fn', cq.CQS, ids=[c[0] for c in cq.CQS])
def test_competency_question(cid, question, fn):
    ok, detail = fn()
    assert ok, f'{cid} {question} -> {detail}'


def test_cq_coverage_full():
    r = cq.run_all()
    assert r['coverage'] == 1.0, [x for x in r['results'] if not x['ok']]
