"""本体设计模式（docs/本体应用.md 6.3）：把四个模式讲成"问题 → 建模 → 代码 → 实时验证"。

四个模式来自代码里的实际实现，不是文档里的清单：
1. 部分—整体：`contains` 声明为可传递，沿它递归取后代（`kg.descendants`，递归 CTE）
2. 事件—时间：告警/工单/案例统一建模为带时间的事件（`kg.timeline`）
3. 角色—参与者：人与角色/资质分开，资质带有效期（`kg.who_can_perform`）
4. 环境约束：限值建模成 `Env` 节点，`constrains` 边指向动作（`kg.blocked_by_env`）

每个都给出 can/cannot：能答什么、不能答什么，以及一句话说明为什么这样建模。
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Optional

from .. import db, ontology as ont
from . import kg

UTC = dt.timezone.utc


def _part_whole(root: str = "EH-01") -> dict:
    LIMIT = 1000
    comps = kg.descendants(root, types=["Component"], limit=LIMIT)
    levels: dict[int, int] = {}
    for c in comps:
        levels[c["depth"]] = levels.get(c["depth"], 0) + 1
    total = kg.descendants(root, limit=2000)
    types: dict[str, int] = {}
    for t in total:
        types[t["type"]] = types.get(t["type"], 0) + 1
    hot = kg.descendants(root, types=["Component"], min_alarm_level=2, limit=200)
    return {
        "root": root,
        "components": len(comps),
        "truncated": len(comps) >= LIMIT,     # 达到上限说明还有更多，前端要标出来
        "total_descendants": len(total),
        "by_depth": [{"depth": d, "n": n} for d, n in sorted(levels.items())],
        "by_type": [{"type": t, "n": n} for t, n in sorted(types.items(), key=lambda kv: -kv[1])[:6]],
        "hot_components": [{"key": h["key"], "name": h["name"], "alarm_level": h["alarm_level"]} for h in hot[:6]],
        "can": ["这个风场下所有部件（跨 3 层，两跳以上也能取到）",
                "某个子系统的全部下级", "只挑带二级及以上未关闭告警的部件"],
        "cannot": ["部件之间的电连接关系（那是另一条边，不是 contains）"],
    }


def _event_time(asset: str = "WT-023", days: int = 365) -> dict:
    items = kg.timeline(asset, days, limit=40)
    by_kind: dict[str, int] = {}
    for e in items:
        k = (e.get("props") or {}).get("kind") or "other"
        by_kind[k] = by_kind.get(k, 0) + 1
    return {
        "asset": asset, "days": days, "events": len(items),
        "by_kind": [{"kind": k, "n": n} for k, n in sorted(by_kind.items(), key=lambda kv: -kv[1])],
        "recent": [{"name": e["name"], "occurred_at": e["occurred_at"], "kind": (e.get("props") or {}).get("kind"),
                    "status": (e.get("props") or {}).get("status")} for e in items[:8]],
        "can": ["这台风机一年内发生过什么（告警与工单混排，新的在前）",
                "按时间复盘一次故障的前后因果"],
        "cannot": ["精确到秒的并发关系（同一时刻的多事件只按时间戳排序）"],
    }


def _role_participant(action: str = "RefillTrOil", qual: str = "climb") -> dict:
    w = kg.who_can_perform(action)
    q = kg.qualified_people(qual)
    return {
        "action": action, "required": w.get("required", []),
        "people": [{"code": p["code"], "role": p.get("role"), "expires": p.get("expires")} for p in w.get("people", [])[:6]],
        "qual": qual, "valid": len(q.get("valid", [])), "expired": [p["code"] for p in q.get("expired", [])],
        "expired_detail": [{"code": p["code"], "expires": p.get("expires")} for p in q.get("expired", [])[:4]],
        "can": ["谁能执行某措施（沿 requires_qual 求交集，且证书未过期）",
                "某人证书何时到期、那一天之后谁掉出名单"],
        "cannot": ["一个人的实际技能水平（资质只证明持证）"],
    }


def _env_constraint(wave: float = 1.8) -> dict:
    blocked = kg.blocked_by_env(wave_height=wave)
    limits = []
    for k in ont.SAFETY_LIMITS:
        lim = kg.env_limits(k) or {}
        acts = kg.env_constrained_actions(k)
        limits.append({"work": k, "max_wave": lim.get("max_wave"), "max_wind": lim.get("max_wind"),
                       "min_vis": lim.get("min_visibility_km"), "rule_id": lim.get("rule_id"),
                       "actions": len(acts), "source": "graph" if lim else "constant"})
    return {
        "wave": wave, "blocked": blocked,
        "limits": limits,
        "can": [f"浪高 {wave} 米时哪些作业被禁、依据哪条限值", "这条限值约束了哪些具体动作"],
        "cannot": ["实时海况（限值判定只看传入值，海况来自气象接口）"],
    }


def patterns(asset: str = "EH-01", wave: float = 1.8) -> dict:
    """四个设计模式的总览：每个模式的建模方式、代码位置与实时验证数据。"""
    return {
        "generated_at": dt.datetime.now(UTC).isoformat(),
        "transitive": sorted(ont.TRANSITIVE_RELATIONS),
        "patterns": [
            {
                "id": "part_whole", "name": "部分—整体", "rel": "contains",
                "question": "这个风场下面有哪些部件？其中哪些在告警？",
                "model": "风场 → 风机 → 子系统 → 部件，逐层 `contains`；把该关系声明为**可传递**，"
                         "查询只需说『取全部后代』，不必写死层数。",
                "code": "`kg.descendants()`，SQL `WITH RECURSIVE`，`depth < 8` 防环",
                "why": "层数会变（有的机型多一层变桨系统），写死 JOIN 层数的查询一改机型就错。",
                "data": _part_whole(asset),
            },
            {
                "id": "event_time", "name": "事件—时间", "rel": "on_asset",
                "question": "这台风机过去一年发生了什么？先告警还是先工单？",
                "model": "告警、工单、案例都是『带时间的事件』，统一挂到 `Event` 上并记录 `occurred_at`。",
                "code": "`kg.timeline()`，按 `occurred_at` 倒序，可按 kind 过滤",
                "why": "复盘要看的是时间序，而不是按表分别查三遍再在应用层拼。",
                "data": _event_time("WT-023"),
            },
            {
                "id": "role_participant", "name": "角色—参与者", "rel": "holds_qual / requires_qual",
                "question": "谁有资质执行这项措施？他的证书过期了吗？",
                "model": "『人』与『角色』『资质』分成三类节点；`holds_qual` 的 `valid_to` 就是证书到期日。",
                "code": "`kg.who_can_perform()` / `kg.qualified_people()`，按有效期过滤",
                "why": "把证书到期日塞进人的属性里，就只能查『当前有效』，查不了『那天谁有效』。",
                "data": _role_participant(),
            },
            {
                "id": "env_constraint", "name": "环境约束", "rel": "constrains",
                "question": "浪高 1.8 米时哪些作业被禁？这条限值管着哪些动作？",
                "model": "限值建模成 `Env` 节点（值写在 props），`constrains` 边指向被约束的 `Action`。",
                "code": "`kg.sync_env()` 入图；`kg.env_limits()` / `kg.blocked_by_env()` 查询",
                "why": "限值写在代码里，改限值就要发版；写进图，它是数据，可查询、可溯源、可被 SHACL 校验。",
                "data": _env_constraint(wave),
            },
        ],
    }
