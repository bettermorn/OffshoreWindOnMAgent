"""6.6 对齐、血缘、版本与 freq 折算进先验的回归测试。"""
from __future__ import annotations

import time

import pytest

from windom import db
from windom.services import kg, ontology_gov as g


def test_freq_smoothing_prior():
    causes = [{'prior_base': 0.6, 'freq': 0, 'prior': 0.6}, {'prior_base': 0.4, 'freq': 0, 'prior': 0.4}]
    kg.smooth_priors(causes)
    assert causes[0]['prior'] == 0.6 and causes[1]['prior'] == 0.4  # 无频次时保持初始先验
    causes = [{'prior_base': 0.5, 'freq': 90, 'prior': 0.5}, {'prior_base': 0.5, 'freq': 10, 'prior': 0.5}]
    kg.smooth_priors(causes)
    assert causes[0]['prior'] > causes[1]['prior']
    assert abs(sum(c['prior'] for c in causes) - 1) < 1e-9
    k = kg.fault_knowledge('GearboxOilTempHigh')
    assert abs(sum(c['prior'] for c in k['causes']) - 1) < 1e-6
    assert all('prior_base' in c and 'freq' in c for c in k['causes'])


def test_alignment_mappings():
    g.seed_default_mappings()
    assert g.resolve('SCADA', 'SCADA.GEARBOX_OIL_TEMP')[0]['onto_key'] == 'gearbox_oil_temp'
    assert g.resolve('SCADA', 'SCADA.GB_BEARING_TEMP') == []  # closeMatch 不算精确等价
    assert len(g.resolve('SCADA', 'SCADA.GB_BEARING_TEMP', exact_only=False)) == 1
    assert g.unmapped('SCADA', ['SCADA.GEARBOX_OIL_TEMP', 'SCADA.UNKNOWN_POINT']) == ['SCADA.UNKNOWN_POINT']
    with pytest.raises(ValueError):
        g.add_mapping('SCADA', 'X', 'SensorType', 'no_such_sensor')
    with pytest.raises(ValueError):
        g.add_mapping('SCADA', 'X', 'SensorType', 'gearbox_oil_temp', 'sameAs')


def test_prov_export():
    rid = db.q1("SELECT id FROM kg_relations WHERE rel='possible_cause' AND source_id IS NOT NULL LIMIT 1")['id']
    n = g.prov_of_relation(rid)
    assert n['@type'] == 'prov:Entity' and 'prov:wasDerivedFrom' in n
    assert g.prov_of_relation(-1) is None
    out = g.export_prov(3)
    assert out['@context']['prov'] and len(out['@graph']) == 3


def test_ontology_version_lifecycle():
    ver = f'TEST-{int(time.time())}'
    try:
        g.propose(ver, 'alice', ['新增 Event 类型'])
        with pytest.raises(ValueError):
            g.approve(ver, 'bob')  # 草稿不能直接生效
        g.submit_review(ver)
        with pytest.raises(PermissionError):
            g.approve(ver, 'alice')  # 评审人不能是提案人
        assert g.approve(ver, 'bob')['status'] == 'effective'
        assert g.current()['version'] == ver
        assert g.drift()['drift'] is False
        assert g.deprecate(ver)['status'] == 'deprecated'
        with pytest.raises(ValueError):
            g.deprecate(ver)
    finally:
        db.x('DELETE FROM ontology_versions WHERE version=%s', (ver,))


def test_content_hash_covers_ttl_files():
    """D08：结构指纹必须覆盖 ontology.ttl 与 shapes.ttl，否则「只改 TTL 绕过评审」检不出来。"""
    import pathlib

    base = g.content_hash()
    assert set(g._file_digests()) == {"ontology.ttl", "shapes.ttl"}
    for name in ("ontology.ttl", "shapes.ttl"):
        p = pathlib.Path(g.ONTOLOGY_DIR) / name
        bak = p.read_text(encoding="utf-8")
        try:
            p.write_text(bak + "\n# 评审外改动\n", encoding="utf-8")
            assert g.content_hash() != base, f"只改 {name} 时指纹未变化"
        finally:
            p.write_text(bak, encoding="utf-8")
    assert g.content_hash() == base, "还原后指纹应回到原值"


def test_drift_reports_changed_file():
    """drift() 不只说「不一致」，还要指出是哪份文件变了。"""
    import pathlib

    ver = f'TEST-DRIFT-{int(time.time())}'
    p = pathlib.Path(g.ONTOLOGY_DIR) / "shapes.ttl"
    try:
        g.propose(ver, 'alice', ['测试快照文件摘要'])
        g.submit_review(ver)
        g.approve(ver, 'bob')
        assert g.drift()['drift'] is False
        bak = p.read_text(encoding="utf-8")
        try:
            p.write_text(bak + "\n# 只改 SHACL\n", encoding="utf-8")
            d = g.drift()
            assert d['drift'] is True and d['changed_files'] == ['shapes.ttl']
        finally:
            p.write_text(bak, encoding="utf-8")
        assert g.drift()['drift'] is False
    finally:
        db.x('DELETE FROM ontology_versions WHERE version=%s', (ver,))
