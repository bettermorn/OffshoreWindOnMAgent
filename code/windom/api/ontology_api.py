"""本体能力 API（docs/本体应用.md 第 6 节在前端的入口），路径前缀 /api/v1/ontology。

只读接口登录即可访问；涉及具体资产的查询按风场做 ABAC 校验；会写库的操作须 approve:L3 权限。
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import cq, db, ontology as ont, security
from ..agents import nlu
from ..services import kg, ontology_gov as gov, patterns_view, reasoning_view, resources, storage_view
from ..tools import defs  # noqa: F401  触发工具注册
from ..tools.registry import PermissionDenied, registry

router = APIRouter(prefix="/api/v1/ontology", tags=["ontology"])
UTC = dt.timezone.utc


def J(o: Any) -> JSONResponse:
    return JSONResponse(jsonable_encoder(o, custom_encoder={dt.datetime: lambda d: d.isoformat()}))


def current(request: Request) -> security.Principal:
    h = request.headers.get("authorization", "")
    token = h[7:] if h.lower().startswith("bearer ") else request.query_params.get("access_token", "")
    if not token:
        raise security.AuthError("未登录")
    return security.principal_from_token(token)


def need_l3(p: security.Principal = Depends(current)) -> security.Principal:
    if not p.can("approve:L3"):
        raise PermissionDenied(f"当前角色({p.role})缺少权限 approve:L3")
    return p


def _asset_guard(p: security.Principal, code: str) -> str:
    """台账中的资产/风场按所属风场做 ABAC 校验；非台账实体不校验。"""
    row = db.q1("SELECT f.code FROM assets a JOIN wind_farms f ON f.id=a.farm_id WHERE a.code=%s", (code,))
    if row is None:
        row = db.q1("SELECT code FROM wind_farms WHERE code=%s", (code,))
    if row and not p.can_farm(row["code"]):
        raise PermissionDenied(f"无权访问风场 {row['code']}")
    return code


def _typed_params(model: type[BaseModel]) -> list[dict]:
    out = []
    for name, spec in model.model_json_schema().get("properties", {}).items():
        for alt in [spec, *spec.get("anyOf", [])]:
            if "x-ontology-type" in alt:
                out.append({"param": name, "ontology_type": alt["x-ontology-type"], "allowed": alt.get("x-allowed", [])})
                break
    return out


# ------------------------------------------------------------------ 总览
@router.get("/summary")
def summary(p: security.Principal = Depends(current)):
    ver = gov.current()
    return J({
        "entity_types": len(ont.ENTITY_TYPES), "relation_types": len(ont.RELATION_SPEC),
        "cq_total": len(cq.CQS), "version": ver["version"] if ver else None,
        "conflict_rate": kg.conflict_rate(), "violations": dict(kg.VIOLATIONS),
        "typed_tools": sum(1 for t in registry.tools.values() if _typed_params(t.model)),
        "tools": len(registry.tools),
    })


# ------------------------------------------------------------------ 1 能力问句
@router.get("/cq")
def cq_run(p: security.Principal = Depends(current)):
    return J(cq.run_all())


# ------------------------------------------------------------------ 2 本体类型约束
class CheckReq(BaseModel):
    src_type: str = Field(..., max_length=40)
    rel: str = Field(..., max_length=40)
    dst_type: str = Field(..., max_length=40)


@router.get("/schema")
def schema(p: security.Principal = Depends(current)):
    return J({"entity_types": ont.ENTITY_TYPES, "transitive": sorted(ont.TRANSITIVE_RELATIONS),
              "relations": [{"rel": k, "name": v[0], "src": sorted(v[1]), "dst": sorted(v[2])} for k, v in ont.RELATION_SPEC.items()],
              "conflict_rate": kg.conflict_rate(), "violations": dict(kg.VIOLATIONS)})


@router.post("/check-relation")
def check_relation(req: CheckReq, p: security.Principal = Depends(current)):
    msg = ont.check_relation(req.src_type, req.rel, req.dst_type)
    return J({"ok": msg is None, "reason": msg})


# ------------------------------------------------------------------ 3 作业限值
@router.get("/safety-limits")
def safety_limits(p: security.Principal = Depends(current)):
    """限值优先取图里的 Env 节点（D06 已把限值迁进图），并标出每条的来源与它约束了哪些动作。"""
    limits: dict[str, dict] = {}
    for k, v in ont.SAFETY_LIMITS.items():
        g = kg.env_limits(k)
        lim = dict(g) if g else dict(v)
        lim["source"] = "graph" if g else "constant"
        lim["env_key"] = f"env:{k}" if g else None
        lim["constrained_actions"] = kg.env_constrained_actions(k)
        limits[k] = lim
    return J({"limits": limits, "l3_keywords": ont.L3_KEYWORDS,
              "graph_synced": all(v["source"] == "graph" for v in limits.values())})


@router.get("/safety-check")
def safety_check(needs: str, wave: Optional[float] = None, wind: Optional[float] = None, visibility_km: Optional[float] = None,
                 p: security.Principal = Depends(current)):
    lst = [n for n in needs.split(",") if n]
    bad = [n for n in lst if n not in ont.SAFETY_LIMITS]
    if not lst or bad:
        raise HTTPException(400, f"作业类型无效{bad or ''}，可选 {list(ont.SAFETY_LIMITS)}")
    r = resources.env_violations(lst, wave, wind, visibility_km)
    return J({"needs": lst, "allowed": not r["violations"], "violations": r["violations"], "sources": r["sources"]})


# ------------------------------------------------------------------ 3b 图谱健康
@router.get("/kg-health")
def kg_health(p: security.Principal = Depends(current)):
    """死节点扫描（D09）：既无有效出边也无有效入边的实体。"""
    rows = kg.orphan_entities(limit=500)
    return J({"orphans": rows, "orphan_count": len(rows),
              "total": db.scalar("SELECT count(*) FROM kg_entities WHERE status<>'deprecated'")})


# ------------------------------------------------------------------ 10 推理与质量（D06 + D08）
@router.get("/rule-conflicts")
def rule_conflicts(p: security.Principal = Depends(current)):
    """规则一致性检查：同一传感器上不同规则的阈值区间重叠。

    文章点名"阈值规则这一块没有任何一致性检查"。重叠本身不一定是错，
    真正的风险是**重叠区间的等级不同**——此时 rule_eval 返回两个等级，取哪个取决于遍历顺序。
    """
    return J(reasoning_view.rule_conflicts())


@router.get("/rule-probe")
def rule_probe(value: float, sensor: str = "gearbox_oil_temp", p: security.Principal = Depends(current)):
    """给一个读数，看它同时命中哪些规则。"""
    return J(reasoning_view.probe_value(value, sensor))


@router.get("/prior-smoothing")
def prior_smoothing(fault_key: str = "GearboxOilTempHigh", p: security.Principal = Depends(current)):
    """先验平滑：prior_base（专家）× freq（工单）→ prior。"""
    return J(reasoning_view.prior_smoothing(fault_key))


@router.get("/data-quality")
def data_quality(p: security.Principal = Depends(current)):
    """SDQ 三维 + 血缘可追溯：完整性 / 一致性 / 时效性 / 来源。"""
    return J(reasoning_view.data_quality())


@router.get("/recall-compare")
def recall_compare(query: str = "齿轮箱油温过高怎么处理", p: security.Principal = Depends(current)):
    """三路召回对照：纯向量 / 纯 BM25 / RRF 融合。"""
    return J(reasoning_view.recall_compare(query))


@router.get("/faithfulness")
def faithfulness(task_id: str, p: security.Principal = Depends(current)):
    """Faithfulness 探针：答案逐句核对是否有来源依据。"""
    return J(reasoning_view.faithfulness(task_id))


# ------------------------------------------------------------------ 9 设计模式（docs/本体应用.md 6.3）
@router.get("/patterns")
def patterns(asset: str = "EH-01", wave: float = 1.8, p: security.Principal = Depends(current)):
    """四个设计模式：问题 → 建模 → 代码位置 → 实时验证数据。

    部分—整体、事件—时间、角色—参与者、环境约束。第四个是本轮新迁入图的（限值从常量变数据）。
    """
    return J(patterns_view.patterns(asset, wave))


# ------------------------------------------------------------------ 9b D05 存储查询与映射
# 对应 D05_重写_存储查询与映射.md：存储形态、四种查询形式、OPTIONAL 语义、两套 IRI、映射覆盖率。
@router.get("/storage")
def storage_overview(p: security.Principal = Depends(current)):
    return J(storage_view.storage())


@router.get("/query-forms")
def query_forms(fault_key: str = "GearboxOilTempHigh", p: security.Principal = Depends(current)):
    """在离线图（rdflib）上真跑 SELECT / CONSTRUCT / ASK / DESCRIBE。"""
    return J(storage_view.query_forms(fault_key))


@router.get("/join-semantics")
def join_semantics(fault_key: str = "GeneratorWindingTempHigh", p: security.Principal = Depends(current)):
    """OPTIONAL 与 INNER JOIN 的语义差别：哪些原因会被整条丢掉。"""
    return J(storage_view.join_semantics(fault_key))


@router.get("/vocabularies")
def vocabularies(p: security.Principal = Depends(current)):
    """离线示范本体与运行时导出的谓词/命名空间对照。"""
    return J(storage_view.vocabularies())


@router.get("/mapping-coverage")
def mapping_coverage(system: str = "SCADA", p: security.Principal = Depends(current)):
    return J(storage_view.mapping_coverage(system))


# ------------------------------------------------------------------ 4 资质与证书有效期
@router.get("/qualifications")
def qualifications(qual: Optional[str] = None, action: Optional[str] = None, on_date: Optional[str] = None,
                   p: security.Principal = Depends(current)):
    try:
        when = dt.datetime.fromisoformat(on_date).replace(tzinfo=UTC) if on_date else None
    except ValueError:
        raise HTTPException(400, "on_date 格式应为 YYYY-MM-DD")
    if action:
        return J(kg.who_can_perform(action, when))
    if qual:
        if qual not in kg._QUAL_NAME:
            raise HTTPException(400, f"未知资质 {qual}，可选 {list(kg._QUAL_NAME)}")
        return J(kg.qualified_people(qual, when))
    return J({"qualifications": kg._QUAL_NAME,
              "actions": sorted({a["key"] for f in ont.FAULTS.values() for c in f["causes"] for a in c["actions"]})})


# ------------------------------------------------------------------ 5 部件递归与事件时间线
@router.get("/descendants")
def descendants(root: str, types: Optional[str] = None, min_alarm_level: Optional[int] = None, limit: int = 300,
                p: security.Principal = Depends(current)):
    _asset_guard(p, root)
    rows = kg.descendants(root, types.split(",") if types else None, min_alarm_level, limit=2000)
    return J({"root": root, "total": len(rows), "items": rows[:max(1, min(limit, 1000))]})


@router.get("/timeline")
def timeline(asset: str, days: int = 30, kinds: Optional[str] = None, limit: int = 50, p: security.Principal = Depends(current)):
    _asset_guard(p, asset)
    return J({"asset": asset, "items": kg.timeline(asset, max(1, min(days, 365)), kinds.split(",") if kinds else None, max(1, min(limit, 200)))})


@router.post("/sync")
def sync(p: security.Principal = Depends(need_l3)):
    return J({**kg.sync_people(), **kg.sync_events(30), **kg.sync_env()})


# ------------------------------------------------------------------ 6 对齐 / 血缘 / 版本
@router.get("/mappings")
def mappings(ext_system: Optional[str] = None, unmapped: Optional[str] = None, p: security.Principal = Depends(current)):
    """映射表与缺口清单。

    **语义约定**：`match_kind` 只有 `exactMatch` 可以做等值替换；`closeMatch` 及
    `broadMatch`/`narrowMatch` 只是"有关系但不相等"，仅供人看与提示，不参与解析。
    要看某个外部编码到底解析成什么，用 `/mappings/resolve`，它会明说 `exact`/`close`/`unmapped`。
    """
    rows = db.q("SELECT * FROM ontology_mappings WHERE (%s::text IS NULL OR ext_system=%s) ORDER BY ext_system, ext_code", (ext_system, ext_system))
    out: dict = {"items": rows, "total": len(rows),
                 "match_semantics": {"exactMatch": "可等同替换，参与解析与推理",
                                     "closeMatch": "近似，仅供人看与提示，不参与解析",
                                     "broadMatch": "上位概念，不可等同",
                                     "narrowMatch": "下位概念，不可等同"}}
    if unmapped and ext_system:
        out["unmapped"] = gov.unmapped(ext_system, [c.strip() for c in unmapped.split(",") if c.strip()])
    return J(out)


@router.get("/mappings/resolve")
def resolve_mapping(system: str, code: str, p: security.Principal = Depends(current)):
    """解析一个外部编码，显式区分「精确」「近似」「无映射」三种结论。

    这条路由存在的理由：`resolve()` 默认丢掉 closeMatch，调用方只能看到空列表，
    无法区分"点位没接"和"接了但只敢记近似"。返回里的 `usable` 直接告诉调用方能不能拿去算。
    """
    return J(gov.resolve_one(system, code))


@router.post("/mappings/seed")
def seed_mappings(p: security.Principal = Depends(need_l3)):
    return J(gov.seed_default_mappings())


@router.get("/provenance")
def provenance(limit: int = 20, source_type: Optional[str] = None, p: security.Principal = Depends(current)):
    return J(gov.export_prov(max(1, min(limit, 200)), source_type))


@router.get("/versions")
def versions(p: security.Principal = Depends(current)):
    return J({"items": db.q("SELECT * FROM ontology_versions ORDER BY id DESC"), "drift": gov.drift(), "current": gov.current()})


class ProposeReq(BaseModel):
    version: str = Field(..., min_length=2, max_length=40)
    changes: list[str] = Field(default_factory=list, max_length=50)


class ReviewReq(BaseModel):
    decision: str = Field(..., pattern="^(approve|reject)$")
    reason: str = Field("", max_length=300)


@router.post("/versions")
def propose(req: ProposeReq, p: security.Principal = Depends(need_l3)):
    return J(gov.propose(req.version, p.username, req.changes))


@router.post("/versions/{version}/submit")
def submit(version: str, p: security.Principal = Depends(need_l3)):
    return J(gov.submit_review(version))


@router.post("/versions/{version}/review")
def review(version: str, req: ReviewReq, p: security.Principal = Depends(need_l3)):
    if req.decision == "approve":
        return J(gov.approve(version, p.username))
    return J(gov.reject(version, p.username, req.reason or "评审驳回"))


@router.post("/versions/{version}/deprecate")
def deprecate(version: str, p: security.Principal = Depends(need_l3)):
    return J(gov.deprecate(version))


# ------------------------------------------------------------------ 7 工具参数本体类型与本体路由
@router.get("/tools")
def tools(p: security.Principal = Depends(current)):
    out = [{"name": t.name, "desc": t.desc, "mode": t.mode, "typed_params": _typed_params(t.model)} for t in registry.tools.values()]
    out.sort(key=lambda x: (not x["typed_params"], x["name"]))
    return J({"tools": out, "typed": sum(1 for x in out if x["typed_params"])})


class RouteReq(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)


@router.post("/route")
def route(req: RouteReq, p: security.Principal = Depends(current)):
    assets, missing = nlu.extract_assets(req.text)
    for a in assets:
        _asset_guard(p, a)
    comp = nlu.extract_component(req.text)
    fault = nlu.resolve_fault(req.text, comp)
    intent = nlu.classify_intent(req.text, bool(assets), use_llm=False)
    return J({"intent": intent["intent"], "assets": assets, "missing_assets": missing,
              "ontology": nlu.ontology_route(req.text, assets, comp, fault)})


# ------------------------------------------------------------------ 8 RDF / SHACL 示范（仅供示范；全部在内存中完成，不写库）
def _rdf():
    """惰性导入 windom.rdf；rdflib/pyshacl 未安装或版本冲突时返回 503 和说明，而不是 500。"""
    try:
        from .. import rdf
    except Exception as e:
        raise HTTPException(503, "RDF/SHACL 示范需要 rdflib、pyshacl 和 pyparsing>=3.1："
                                 f"pip install rdflib pyshacl 'pyparsing>=3.1'（{type(e).__name__}）")
    st = rdf.available()
    if not st["ok"]:
        raise HTTPException(503, f"RDF/SHACL 依赖不可用：{st}")
    return rdf


@router.get("/rdf/status")
def rdf_status(p: security.Principal = Depends(current)):
    try:
        from .. import rdf
        return J(rdf.available())
    except Exception:
        return J({"rdflib": None, "pyshacl": None, "ok": False})


@router.get("/rdf/overview")
def rdf_overview(p: security.Principal = Depends(current)):
    return J(_rdf().overview())


@router.get("/rdf/shapes")
def rdf_shapes(p: security.Principal = Depends(current)):
    r = _rdf()
    return J({"shapes": r.shape_list(), "perturbations": [{"case": k, "title": v[0]} for k, v in r.PERTURBATIONS.items()]})


@router.get("/rdf/sample")
def rdf_sample(p: security.Principal = Depends(current)):
    r = _rdf()
    return J({"sample_turtle": r.SAMPLE_TURTLE, "bad_sample": r.validate(r.bad_sample())})


class PerturbReq(BaseModel):
    case: str = Field(..., max_length=30)


@router.post("/rdf/perturb")
def rdf_perturb(req: PerturbReq, p: security.Principal = Depends(current)):
    return J(_rdf().perturb_and_validate(req.case))


class TurtleReq(BaseModel):
    text: str = Field(..., max_length=20000)


@router.post("/rdf/validate")
def rdf_validate(req: TurtleReq, p: security.Principal = Depends(current)):
    return J(_rdf().validate_turtle(req.text))


@router.get("/rdf/export")
def rdf_export(what: str = "shapes", fmt: str = "turtle", p: security.Principal = Depends(current)):
    if what not in ("data", "ontology", "shapes") or fmt not in ("turtle", "json-ld"):
        raise HTTPException(400, "what 可选 data/ontology/shapes，fmt 可选 turtle/json-ld")
    text = _rdf().export(fmt, what)
    cap = 60000
    return J({"what": what, "fmt": fmt, "size": len(text), "truncated": len(text) > cap, "text": text[:cap]})
