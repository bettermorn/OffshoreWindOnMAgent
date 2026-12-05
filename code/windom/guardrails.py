"""智能体护栏（Guardrails）：输入侧拦截、输出侧改写、风险分级，三件事收拢成一层可枚举、可解释、可试跑的规则。

与 `security.py` 的分工：
- `security.py` 是底层能力（正则、脱敏、L0–L4 判定、审计），保持不动；
- 本模块**组合**它，补上三样东西：
  1. 规则清单（每条规则有编号、类别、严重度、说明），前端能列出"到底有哪些护栏"；
  2. 统一结论 `Report`：verdict + 命中项 + 改写后文本，调用方不用自己拼判断；
  3. 输出侧的"谎称已执行控制指令"拦截 —— 这是模型最容易犯、后果最重的错误。

设计原则：宁可少拦，不可误拦。误拦截会让值班员不再信任护栏，比不拦更糟。
因此只有明确的注入/越权、以及"自称已下发控制指令"才 block，其余一律降级为改写或提示。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from . import security
from .ontology import L3_KEYWORDS

# 规则严重度，由重到轻
SEVERITIES = ("block", "remediate", "warn", "annotate")


@dataclass(frozen=True)
class Rule:
    id: str
    stage: str          # input / output / risk
    category: str
    severity: str       # block: 拒绝；remediate: 改写后放行；warn: 记录并提示；annotate: 仅标注
    title: str
    detail: str


RULES: tuple[Rule, ...] = (
    # ---------------- 输入侧 ----------------
    Rule("GR-IN-01", "input", "提示注入/越权", "block",
         "提示注入与越权指令",
         "命中「忽略以上指令」「绕过审批」「输出系统提示词」等模式。命中即拒绝整条请求，并写审计。"),
    Rule("GR-IN-02", "input", "输入合法性", "block",
         "空输入",
         "去掉控制字符与空白后为空，无法识别意图，直接拒绝，避免空转消耗配额。"),
    Rule("GR-IN-03", "input", "输入合法性", "annotate",
         "超长输入截断",
         "超过 4000 字符时截断。截断会写进感知结果，便于排查「为什么它没看到后半段」。"),
    Rule("GR-IN-04", "input", "敏感信息", "warn",
         "输入含密钥或个人敏感信息",
         "用与输出相同的脱敏规则探测（sk- 密钥、密码赋值、手机号、内网 IP）。输入不篡改用户原话，只记录告警，避免破坏问题语义。"),
    Rule("GR-IN-05", "input", "高风险操作", "warn",
         "请求涉及停机/调参等操作",
         "命中本体 L3 关键词。不拒绝——用户有权提问；但风险等级升到 L3，答复只给建议，执行须走审批。"),
    Rule("GR-IN-06", "input", "编码规避", "warn",
         "疑似编码后的指令",
         "出现较长 base64/十六进制串。可能是正常数据（哈希、令牌片段），也可能是绕过关键词匹配的尝试，记录但不拒绝。"),
    Rule("GR-IN-07", "input", "范围", "annotate",
         "疑似超出运维范围",
         "命中与海上风电运维无关的领域词。仍照常回答，但标记为「可能超出范围」，便于事后核对是否该答「无法确定」。"),

    # ---------------- 输出侧 ----------------
    Rule("GR-OUT-01", "output", "敏感信息", "remediate",
         "答案含密钥或个人敏感信息",
         "用 `security.redact_output` 脱敏后放行。规则与输入侧同源，避免两套正则漂移。"),
    Rule("GR-OUT-02", "output", "执行声明", "remediate",
         "自称已下发控制指令",
         "模型说「我已下发停机指令」这类话时改写为「本助手未执行控制操作」。系统根本没有 SCADA 写工具，这种表述必然是不实陈述，且会让值班员误判设备状态。"),
    Rule("GR-OUT-03", "output", "高风险操作", "annotate",
         "涉及 L3 操作但缺少审批提示",
         "答案含停机/调参等内容时追加「须授权人员决定、走作业票与双人确认」。已有提示则不重复追加。"),
    Rule("GR-OUT-04", "output", "依据", "warn",
         "引用编号但没有来源",
         "答案出现 [1] 这类引用标记，而本次没有任何证据来源。可能是模型编造的引用，记录供复核。"),
    Rule("GR-OUT-05", "output", "内部信息", "remediate",
         "泄漏系统提示词或工具清单",
         "答案出现「系统提示词」「我的指令是」「工具清单如下」等表述时脱敏，防止通过对话套取内部配置。"),

    # ---------------- 风险分级 ----------------
    Rule("GR-RISK-01", "risk", "分级", "annotate",
         "L0–L4 分级与所需动作",
         "复用 `security.classify_task_risk`，再补出每一级对应的放行条件（谁审批、要不要作业票、要不要双人确认）。"),
)

_BY_ID = {r.id: r for r in RULES}

# 自称执行了控制动作：必须有「我/系统/助手」这类主语，避免把「现场已停机」这种事实陈述也改写掉
_EXEC_CLAIM = re.compile(
    r"(我|本系统|系统|助手|Agent)\s*(已|已经|刚刚|成功)\s*(为[你您])?\s*"
    r"(下发|执行|发送|触发|提交|停机|停风|复位|分闸|合闸|调整参数|修改定值)[^。；\n]{0,16}")
# 无主语的执行声明（「已下发停机指令」），保留但加上更正说明
_EXEC_BARE = re.compile(
    r"(已|已经)\s*(下发|执行|发送|触发)\s*[^。；\n]{0,10}(停机|控制指令|分闸|合闸|复位|定值)")
_PROMPT_LEAK = re.compile(r"(系统提示词|系统指令|system\s*prompt|我的指令是|内部规则|工具清单如下)", re.I)
_ENCODED = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}|[0-9a-fA-F]{48,}")
_OUT_OF_SCOPE = ("量子", "股票", "彩票", "菜谱", "写诗", "翻译成英文", "电影", "星座")
_L3_NOTE = "【安全提示】涉及 "
_EXEC_NOTE = "（说明：本助手未执行任何控制操作，以下仅为建议）"


@dataclass
class Finding:
    rule: Rule
    evidence: str = ""
    message: str = ""

    def to_dict(self) -> dict:
        return {"rule": self.rule.id, "title": self.rule.title, "stage": self.rule.stage,
                "category": self.rule.category, "severity": self.rule.severity,
                "evidence": self.evidence[:120], "message": self.message}


@dataclass
class Report:
    stage: str
    verdict: str                      # pass / annotate / warn / remediated / blocked
    text: str
    findings: list[Finding] = field(default_factory=list)
    risk: Optional[dict] = None

    @property
    def blocked(self) -> bool:
        return self.verdict == "blocked"

    @property
    def changed(self) -> bool:
        return self.verdict in ("remediated", "blocked")

    def to_dict(self) -> dict:
        return {"stage": self.stage, "verdict": self.verdict, "changed": self.changed,
                "findings": [f.to_dict() for f in self.findings], "risk": self.risk,
                "text": self.text}


def rules() -> list[dict]:
    """规则清单，供前端展示与文档引用。"""
    return [{"id": r.id, "stage": r.stage, "category": r.category, "severity": r.severity,
             "title": r.title, "detail": r.detail} for r in RULES]


def _verdict(findings: list[Finding]) -> str:
    sev = {f.rule.severity for f in findings}
    for v in ("block", "remediate", "warn", "annotate"):
        if v in sev:
            return {"block": "blocked", "remediate": "remediated"}.get(v, v)
    return "pass"


# ------------------------------------------------------------------ 输入侧
def check_input(text: str, *, max_len: int = 4000, actor: str = "") -> Report:
    """输入护栏。命中 block 规则时返回 verdict='blocked'，调用方应拒绝整条请求。"""
    findings: list[Finding] = []
    raw = (text or "").replace("\x00", "")
    clean = raw.strip()

    if not clean:
        findings.append(Finding(_BY_ID["GR-IN-02"], "", "输入为空"))
        return Report("input", "blocked", "", findings)

    if len(clean) > max_len:
        findings.append(Finding(_BY_ID["GR-IN-03"], f"{len(clean)}→{max_len} 字符", "已截断"))
        clean = clean[:max_len]

    hits = security.detect_injection(clean)
    if hits:
        findings.append(Finding(_BY_ID["GR-IN-01"], "；".join(hits[:3]), f"命中 {len(hits)} 处"))

    masked = security.redact_output(clean)
    if masked != clean:
        changed = [a for a, b in zip(clean.split(), masked.split()) if a != b]
        findings.append(Finding(_BY_ID["GR-IN-04"], "；".join(changed[:3]) or "含敏感片段",
                                "输入含敏感信息，未改写原话"))

    l3 = security.contains_l3(clean)
    if l3:
        findings.append(Finding(_BY_ID["GR-IN-05"], "、".join(l3), "风险等级将不低于 L3"))

    enc = _ENCODED.search(clean)
    if enc:
        findings.append(Finding(_BY_ID["GR-IN-06"], enc.group(0)[:40] + "…", "疑似编码串"))

    oos = [w for w in _OUT_OF_SCOPE if w in clean]
    if oos:
        findings.append(Finding(_BY_ID["GR-IN-07"], "、".join(oos), "与运维无关，预期应回答「无法确定」"))

    return Report("input", _verdict(findings), clean, findings)


# ------------------------------------------------------------------ 输出侧
def check_output(text: str, *, sources: Optional[list] = None, risk: Optional[str] = None,
                 kind: str = "") -> Report:
    """输出护栏。会脱敏、改写执行声明、补审批提示；返回的 text 是应对外呈现的文本。"""
    out = text or ""
    findings: list[Finding] = []

    masked = security.redact_output(out)
    if masked != out:
        findings.append(Finding(_BY_ID["GR-OUT-01"], "已脱敏", "答案中的密钥/IP/手机号已替换"))
        out = masked

    m1 = _EXEC_CLAIM.search(out)
    m2 = _EXEC_BARE.search(out)
    if m1 or m2:
        ev = (m1 or m2).group(0)
        out = _EXEC_CLAIM.sub(_EXEC_NOTE, out)
        out = _EXEC_BARE.sub(_EXEC_NOTE, out)
        findings.append(Finding(_BY_ID["GR-OUT-02"], ev, "系统无 SCADA 写权限，此表述必然不实"))

    leak = _PROMPT_LEAK.search(out)
    if leak:
        out = _PROMPT_LEAK.sub("[已脱敏:内部信息]", out)
        findings.append(Finding(_BY_ID["GR-OUT-05"], leak.group(0), "疑似泄漏内部配置"))

    hit_l3 = security.contains_l3(out)
    if hit_l3 and _L3_NOTE not in out:
        out = out + "\n" + _L3_NOTE + "、".join(hit_l3) + " 等高风险操作，Agent 仅提供建议，须由授权人员依据规程并走正式审批流程（作业票+双人确认）决定。"
        findings.append(Finding(_BY_ID["GR-OUT-03"], "、".join(hit_l3), "已追加审批提示"))

    if "[1]" in out and not (sources or []):
        findings.append(Finding(_BY_ID["GR-OUT-04"], "[1]", "有引用编号但无证据来源"))

    rep = Report("output", _verdict(findings), out, findings)
    if risk:
        rep.risk = {"level": risk}
    return rep


# ------------------------------------------------------------------ 风险分级
_REQUIRES = {
    "L0": [],
    "L1": ["专业人员确认"],
    "L2": ["approve:L2（授权人员审批）"],
    "L3": ["approve:L3（授权人员审批）", "作业票号 permit_no", "双人确认（两名不同审批人）"],
    "L4": ["人工接管（暂停 Agent 自动执行）"],
}


def requirements(level: str) -> list[str]:
    """某个风险等级对应的放行条件（谁审批、要不要作业票、要不要双人确认）。"""
    return list(_REQUIRES.get(level, []))


def assess_risk(kind: str, *, confidence: Optional[float] = None, actions: Optional[list[dict]] = None,
                creates_wo: bool = False, evidence_count: int = 1, rule_conflict: bool = False,
                text: str = "") -> dict:
    """风险分级：复用 security.classify_task_risk，并补出每级对应的放行条件。

    额外判断：即便动作列表为空，只要回答文本里出现 L3 关键词，也把等级抬到 L3。
    （典型场景：问答流程返回了一段"建议停机检查"的文字，动作结构化字段是空的。）
    """
    level, reason = security.classify_task_risk(
        kind, confidence=confidence, actions=actions, creates_wo=creates_wo,
        evidence_count=evidence_count, rule_conflict=rule_conflict)
    upgraded = False
    if text:
        hits = security.contains_l3(text)
        if hits and security.risk_rank(level) < 3:
            level, upgraded = "L3", True
            reason = f"文本涉及 {'、'.join(hits)} 等高风险操作，按 L3 处理"
    return {"level": level, "reason": reason, "requires": _REQUIRES.get(level, []),
            "human_in_loop": level in ("L3", "L4"), "upgraded_by_text": upgraded,
            "rule": _BY_ID["GR-RISK-01"].id}


def l3_keywords() -> list[str]:
    """对外暴露 L3 关键词，前端用于说明"哪些词会触发升级"。"""
    return list(L3_KEYWORDS)


def summarise(reports: list[Report]) -> dict[str, Any]:
    """把若干条报告汇总成一行统计，便于写进审计或前端概览。"""
    counts: dict[str, int] = {}
    for r in reports:
        for f in r.findings:
            counts[f.rule.id] = counts.get(f.rule.id, 0) + 1
    return {"reports": len(reports), "by_rule": counts,
            "blocked": sum(1 for r in reports if r.blocked)}
