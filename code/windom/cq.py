'''能力问句清单（Competency Questions，docs/本体应用.md 6.2 / 教材域 2）。

CQ 是“本体必须答得上来的问题”。每条 CQ 对应一个可执行检查，返回 (是否答得上, 说明)。
CQ 覆盖率 = 能正确回答的 CQ 数 / CQ 总数，可与黄金集准确率门禁并用：前者管知识全不全，后者管算法准不准。
'''
from __future__ import annotations

from typing import Callable

from . import db, ontology as ont
from .services import kg


def cq01() -> tuple[bool, str]:
    k = kg.fault_knowledge('GearboxOilTempHigh')
    if not k or not k['causes']:
        return False, '图谱中无可能原因'
    miss = [c['key'] for c in k['causes'] if not any(a['docs'] for a in c['actions'])]
    return (not miss), f"{len(k['causes'])} 个原因" + (f'，缺规程依据: {miss}' if miss else '，均带规程依据')


def cq02() -> tuple[bool, str]:
    hist = kg.component_installed_history('WT-023-GB-OLD')
    cur = db.q("""SELECT c.key FROM kg_relations r JOIN kg_entities c ON c.id=r.src JOIN kg_entities t ON t.id=r.dst
                  WHERE r.rel='installed_on' AND t.key='WT-023' AND r.valid_to IS NULL AND r.status='active'
                    AND c.props->>'comp_type'='gearbox'""")
    ok = bool(hist and hist[0]['valid_to'] is not None and cur)
    return ok, f"旧齿轮箱履历 {len(hist)} 条，现役 {[r['key'] for r in cur]}"


def cq03() -> tuple[bool, str]:
    v = ont.safety_violations(['climb', 'hv'], wave=1.8)
    ok = bool(v) and all('rule' in x and 'reason' in x for x in v)
    return ok, '；'.join(x['reason'] for x in v) or '未判出违规'


def cq04() -> tuple[bool, str]:
    kg.sync_people()
    r = kg.who_can_perform('RefillTrOil')
    ppl = r['people']
    ok = bool(ppl) and all(p['expires'] for p in ppl)
    earliest = min((p['expires'] for p in ppl), default=None)
    return ok, f"需要资质 {r['required']}，{len(ppl)} 人证书有效，最早到期 {earliest}"


# (编号, 问题, 检查函数)
CQS: list[tuple[str, str, Callable[[], tuple[bool, str]]]] = [
    ('CQ-01', '齿轮箱油温过高有哪些可能原因，各依据哪条规程？', cq01),
    ('CQ-02', 'WT-023 现在和 2024 年装的分别是哪台齿轮箱？', cq02),
    ('CQ-03', '浪高 1.8 米时，哪些措施不能执行？依据哪条限值？', cq03),
    ('CQ-04', '谁有资质执行“补充变压器油”，证书何时到期？', cq04),
]


def run_all() -> dict:
    results = []
    for cid, q, fn in CQS:
        try:
            ok, detail = fn()
        except Exception as e:  # 检查本身出错视为答不上
            ok, detail = False, f'检查异常: {e}'
        results.append({'id': cid, 'question': q, 'ok': bool(ok), 'detail': detail})
    n_ok = sum(1 for r in results if r['ok'])
    return {'total': len(results), 'passed': n_ok, 'coverage': n_ok / len(results) if results else 0.0, 'results': results}
