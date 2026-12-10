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


def test_route_tools_are_soft_whitelist():
    """路由结果接成软白名单：越界调用记录 route_warn 与审计，但不拦截（可观测，不误伤）。"""
    from windom import security
    from windom.tools.registry import TaskCtx

    events = []
    ctx = TaskCtx(task_id=None, trace_id="t-route", principal=security.SYSTEM, farm_code="EH-01",
                  emit=lambda agent, typ, payload: events.append((typ, payload)),
                  allowed_tools={"kg_query", "safety_rule_eval"})
    # 越界：doc_search 不在路由给的集合内，仍应成功
    out = registry.call("retrieval", "doc_search", {"query": "齿轮箱油温"}, ctx)
    assert out is not None
    warns = [p for t, p in events if t == "route_warn"]
    assert warns and warns[-1]["tool"] == "doc_search" and warns[-1]["allowed"] == ["kg_query", "safety_rule_eval"]
    assert "未拦截" in warns[-1]["reason"]

    # 在白名单内：不应产生 warn
    events.clear()
    ctx.allowed_tools = {"doc_search"}
    registry.call("retrieval", "doc_search", {"query": "齿轮箱油温"}, ctx)
    assert [t for t, _ in events if t == "route_warn"] == []


def test_no_route_no_warn():
    """路由为空时不设白名单，避免把正常请求当成越界（ontology_route('你好') 返回空）。"""
    from windom import security
    from windom.tools.registry import TaskCtx

    events = []
    ctx = TaskCtx(task_id=None, trace_id="t-route2", principal=security.SYSTEM,
                  emit=lambda agent, typ, payload: events.append((typ, payload)))
    assert ctx.allowed_tools is None
    registry.call("retrieval", "doc_search", {"query": "齿轮箱油温"}, ctx)
    assert [t for t, _ in events if t == "route_warn"] == []
