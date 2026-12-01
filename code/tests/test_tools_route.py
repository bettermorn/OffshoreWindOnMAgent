"""6.5 工具参数标注本体类型与本体路由的回归测试。"""
from __future__ import annotations

import pytest

from windom.agents import nlu
from windom.ontology import FAULTS
from windom.tools import defs  # noqa: F401  触发工具注册
from windom.tools.registry import registry

FAULT_TOOLS = ["kg_query", "workorder_search", "ts_diagnose", "workorder_create_draft"]


@pytest.mark.parametrize("name", FAULT_TOOLS)
def test_fault_key_schema_carries_ontology_type(name):
    props = registry.tools[name].model.model_json_schema()["properties"]["fault_key"]
    flat = str(props)
    assert "x-ontology-type" in flat and "Fault" in flat
    assert all(k in flat for k in FAULTS)


def test_invalid_fault_key_rejected():
    m = registry.tools["ts_diagnose"].model
    with pytest.raises(Exception):
        m.model_validate({"asset": "WT-023", "fault_key": "NoSuchFault"})
    ok = m.model_validate({"asset": "WT-023", "fault_key": "GearboxOilTempHigh"})
    assert ok.fault_key == "GearboxOilTempHigh"


def test_ontology_route_multi_concept():
    r = nlu.ontology_route("WT-023齿轮箱温高，谁有资质处理，浪高1.8米能出海吗", ["WT-023"], "gearbox", "GearboxOilTempHigh")
    assert {"Fault", "ComponentClass", "Asset", "Qualification", "Env"} <= set(r["concepts"])
    assert {"fault_chain", "role_qualification", "env_limits"} <= set(r["subgraphs"])
    assert {"kg_query", "safety_rule_eval", "weather_ais_query"} <= set(r["tools"])


def test_ontology_route_spare_and_empty():
    r = nlu.ontology_route("SP-008 还有库存吗")
    assert "SparePart" in r["concepts"] and "spare_query" in r["tools"]
    e = nlu.ontology_route("你好")
    assert e["concepts"] == {} and e["tools"] == []
