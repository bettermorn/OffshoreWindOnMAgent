"""护栏 API：规则清单、试跑（输入/输出/风险）、最近拦截记录。

鉴权沿用 `ontology_api` 的 `current` / `need_l3`，避免与 `app.py` 形成循环导入。
拦截记录按可见性过滤：审批人与管理员看全部，其他人只看自己发起的任务。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from .. import db, guardrails, security
from .ontology_api import J, current

router = APIRouter(prefix="/api/v1/guardrails", tags=["guardrails"])


@router.get("/rules")
def rules(p: security.Principal = Depends(current)):
    return J({"rules": guardrails.rules(), "l3_keywords": guardrails.l3_keywords(),
              "stages": ["input", "output"], "severities": list(guardrails.SEVERITIES)})


class CheckReq(BaseModel):
    text: str = Field(..., min_length=1, max_length=20000)
    stage: str = Field("input", pattern="^(input|output)$")
    sources: int = Field(0, ge=0, le=100, description="输出模式下模拟的证据条数")
    kind: str = Field("qa", max_length=30)
    confidence: Optional[float] = Field(None, ge=0, le=1)
    actions: list[str] = Field(default_factory=list, max_length=20)
    creates_wo: bool = False
    evidence_count: int = Field(1, ge=0, le=100)
    rule_conflict: bool = False


@router.post("/check")
def check(req: CheckReq, p: security.Principal = Depends(current)):
    """试跑一次护栏：返回命中规则、改写后文本，以及按同一场景算出的风险等级。"""
    if req.stage == "input":
        rep = guardrails.check_input(req.text)
    else:
        rep = guardrails.check_output(req.text, sources=[{}] * req.sources)
    risk = guardrails.assess_risk(req.kind, confidence=req.confidence,
                                  actions=[{"name": a} for a in req.actions],
                                  creates_wo=req.creates_wo, evidence_count=req.evidence_count,
                                  rule_conflict=req.rule_conflict, text=req.text)
    if rep.blocked:
        # 与总控一致：被护栏拒绝的请求按 L4 记录，不进流程
        risk = {**risk, "level": "L4", "requires": guardrails.requirements("L4"), "human_in_loop": True,
                "reason": "请求已被护栏拒绝：" + "；".join(f.rule.title for f in rep.findings if f.rule.severity == "block")}
    return J({"report": rep.to_dict(), "risk": risk})


class RiskReq(BaseModel):
    kind: str = Field("qa", max_length=30)
    confidence: Optional[float] = Field(None, ge=0, le=1)
    actions: list[str] = Field(default_factory=list, max_length=20)
    creates_wo: bool = False
    evidence_count: int = Field(1, ge=0, le=100)
    rule_conflict: bool = False
    text: str = Field("", max_length=4000)


@router.post("/risk")
def risk(req: RiskReq, p: security.Principal = Depends(current)):
    return J(guardrails.assess_risk(req.kind, confidence=req.confidence,
                                    actions=[{"name": a} for a in req.actions],
                                    creates_wo=req.creates_wo, evidence_count=req.evidence_count,
                                    rule_conflict=req.rule_conflict, text=req.text))


@router.get("/events")
def events(limit: int = Query(20, ge=1, le=100), p: security.Principal = Depends(current)):
    wide = p.role in ("admin", "approver")
    rows = db.q("""SELECT e.id, e.ts, e.type, e.payload, t.requester, t.id AS task_id, t.query
                   FROM agent_events e JOIN agent_tasks t ON t.id = e.task_id
                   WHERE e.type IN ('input_guard', 'output_guard') AND (%s OR t.requester = %s)
                   ORDER BY e.id DESC LIMIT %s""", (wide, p.username, limit))
    return J({"items": rows, "scope": "all" if wide else "own"})
