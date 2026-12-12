"""词汇一致性断言（D5 / 教材第 7 章）：两套本体应该一致，这件事得自己会报错。

离线示范本体（`ontology/ontology.ttl` + `data.ttl`，命名空间 `https://windom.local/ontology#`）
与运行时导出（`rdf._prop()` 从 `RELATION_SPEC` 机械转换，命名空间 `urn:windom:ontology#`）
是两份独立的声明。按 RDF 语义，两个命名空间下的同名类毫无关系——直接 union 会得到两个
Fault 节点。目前两边能对上，靠的是 `storage_view.VOCAB_ALIGN` 这张人工表。

人工表不会自己报错。所以这里有两条测试：一条守住当前状态，一条把 RELATION_SPEC 改坏，
验证断言真的会红——**一条永远绿着的断言等于没有断言**。
"""
from __future__ import annotations

import pytest

from windom import db, ontology as ont
from windom.services import storage_view

pytestmark = pytest.mark.skipif(not db.health()["ok"], reason="数据库未初始化 (python3 manage.py seed)")


def test_vocabularies_have_no_missing():
    """离线本体里的每个对象属性都必须在运行时找到对应关系。"""
    v = storage_view.vocabularies()
    missing = [r for r in v["rows"] if r["status"] == "missing"]
    assert not missing, f"离线谓词在运行时缺失: {missing}"
    assert v["unmapped"] == [] and v["broken_align"] == []
    # 两边同名与改名的都应有记录，否则对照表本身就是空的
    assert v["same"] and v["renamed"]


def test_vocab_assertion_fails_when_relation_renamed(monkeypatch):
    """把 remedy 改名成 fix：断言必须变红，并指出缺哪个谓词。

    这是验收条件本身——如果不改名也能红，那这条断言检查的不是它声称的东西。
    """
    patched = {("fix" if k == "remedy" else k): val for k, val in ont.RELATION_SPEC.items()}
    monkeypatch.setattr(ont, "RELATION_SPEC", patched)
    v = storage_view.vocabularies()
    missing = {r["offline"] for r in v["rows"] if r["status"] == "missing"}
    # hasRemedy 与 citesDocument 之外，hasRemedy 对应的 remedy 已不存在
    assert "hasRemedy" in missing
    assert any("remedy" in b for b in v["broken_align"])


def test_offline_class_count_matches_declaration():
    """离线 TTL 里的类数量要与在线声明的示范规模一致，避免"文档写 7 个实际 6 个"。"""
    v = storage_view.vocabularies()
    assert v["offline_classes"] == 7
    assert v["runtime_classes"] == len(ont.ENTITY_TYPES)
