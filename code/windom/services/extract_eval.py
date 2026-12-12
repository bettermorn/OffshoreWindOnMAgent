"""抽取质量评估：字段级 Precision / Recall / F1（教材 11.5.1 实体抽取质量评估；D9）。

**为什么需要这个模块**：五层门禁（L1 格式→L2 术语→L3 图谱约束→L4 交叉验证→L5 专家）
衡量的是"放行了多少条"，而放行 ≠ 正确。没有标注集，就没有任何数字能说明抽取准不准，
换模型或改 prompt 时也无从判断是变好还是变坏。

**口径**（与教材一致，别自行发明）：
    Precision = 抽出的实体中正确的比例      「抽得准」
    Recall    = 应抽的实体中被抽出的比例    「抽得全」
    F1        = 2PR / (P + R)              二者调和均值
按字段分别统计 fault / cause / action，因为三者的抽取难度完全不同：
故障名有强信号（温度词+部件词），措施名几乎全靠语义理解，用一个平均分会把它们的差异抹平。

**与 LLM 的关系**：指标计算是纯函数，金标注集固定，所以这条指标可回归、可对比。
`run()` 默认用 `_rule_extractor()`（基于词表的确定性抽取）——它既是基线，也让
"换模型后数字要变"这件事在没有 API key 的环境里也能验证。生产抽取器通过参数注入。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Iterable, Optional

from .. import db
from ..db import J
from ..ontology import FAULTS
from . import terms

FIELDS = ("fault", "cause", "action")
GOLD_FILE = Path(__file__).resolve().parents[3] / "docs" / "oa" / "eval" / "extract_gold.jsonl"


# ------------------------------------------------------------------ 指标计算
def prf(tp: int, fp: int, fn: int) -> dict:
    """单字段的 P/R/F1。空集的处理要显式：没有金标就没有召回可谈，不能报 1.0 粉饰。"""
    p = tp / (tp + fp) if (tp + fp) else None
    r = tp / (tp + fn) if (tp + fn) else None
    if p is None or r is None or (p + r) == 0:
        f1 = None if (p is None and r is None) else (0.0 if (p is not None and r is not None) else None)
    else:
        f1 = 2 * p * r / (p + r)
    return {"tp": tp, "fp": fp, "fn": fn,
            "precision": round(p, 4) if p is not None else None,
            "recall": round(r, 4) if r is not None else None,
            "f1": round(f1, 4) if f1 is not None else None}


def score_case(gold: dict, pred: dict) -> dict:
    """单条样本的字段级混淆计数。预测与金标都按集合比较（同一实体抽两次算一次）。"""
    out = {}
    for f in FIELDS:
        g = set(gold.get(f) or [])
        p = set(pred.get(f) or [])
        out[f] = {"tp": len(g & p), "fp": len(p - g), "fn": len(g - p)}
    return out


def aggregate(scored: Iterable[dict]) -> dict:
    """把逐条混淆计数汇总成字段级 P/R/F1。"""
    total = {f: {"tp": 0, "fp": 0, "fn": 0} for f in FIELDS}
    n = 0
    for s in scored:
        n += 1
        for f in FIELDS:
            for k in ("tp", "fp", "fn"):
                total[f][k] += s[f][k]
    return {"n": n, "fields": {f: prf(**total[f]) for f in FIELDS}}


# ------------------------------------------------------------------ 基准抽取器
def _text_signals(text: str) -> set[str]:
    """从一段规程正文里识别出间接提到的故障信号（部件 × 指标）。

    规程正文很少写全「齿轮箱油温过高」，而是写「油温达到二级预警 85℃」「绕组温度一级预警」。
    直接拿故障名去匹配只能命中少数几条，基线会低到没有参考价值。所以先抽信号再映射。
    """
    t = terms.n(text)
    sig: set[str] = set()
    comp_hit = {
        "Gearbox": ("齿轮箱", "齿轮油", "齿轮"),
        "Generator": ("发电机", "绕组", "定子"),
        "Converter": ("变流器", "igbt", "模块"),
        "Hydraulic": ("液压",),
        "MainBearing": ("主轴承",),
        "Tower": ("塔筒",),
        "Cable": ("海缆", "导体"),
        "Transformer": ("主变", "变压器"),
    }
    metric_hit = {
        "Temp": ("油温", "温度", "温升", "过热", "发烫"),
        "Vib": ("振动", "mm/s", "频谱"),
        "Pressure": ("压力", "油压", "bar"),
    }
    for comp, words in comp_hit.items():
        if not any(w in t for w in words):
            continue
        for metric, mwords in metric_hit.items():
            if any(w in t for w in mwords):
                sig.add(f"{comp}|{metric}")
    return sig


# 信号 -> 故障键。只映明确成立的组合，不做"猜测式"扩展。
_SIGNAL_FAULT = {
    "Gearbox|Temp": "GearboxOilTempHigh",
    "Gearbox|Vib": "GearboxVibrationHigh",
    "Generator|Temp": "GeneratorWindingTempHigh",
    "Generator|Vib": "GeneratorBearingTempHigh",
    "Converter|Temp": "ConverterIGBTTempHigh",
    "Hydraulic|Pressure": "HydraulicPressureLow",
    "MainBearing|Temp": "MainBearingTempHigh",
    "Tower|Vib": "TowerVibrationHigh",
    "Cable|Temp": "CableConductorTempHigh",
    "Transformer|Temp": "TransformerOilTempHigh",
}


def llm_extractor(text: str, doc_no: str = "", section: str = "") -> dict:
    """生产抽取器：LLM 抽取（L1）+ 术语归一化（L2），与 `knowledge_eng.ingest_text` 同一条路径。

    喂给模型的是「文档标题 + 章节标题 + 正文」——真实管线里整篇文档就是这么进 `ingest_text`
    的。只给一句孤立条款时，模型连"这是哪个部件"都无从判断，只能返回空记录；
    那样测出来的不是抽取能力，而是"上下文被砍掉以后有多差"。

    指标要长在会失败的地方：只有走这条路径，换模型或改 prompt 才会真的改变数字。
    规则基线（`_rule_extractor`）是它的对照组——两者差距就是"语义理解"值多少钱。
    """
    from . import knowledge_eng

    heading = _section_heading(doc_no, section)
    payload = f"{heading}\n{text}" if heading else text
    recs = knowledge_eng.extract_records(payload, f"{doc_no or 'gold'}#{section or '-'}")
    pred = {"fault": [], "cause": [], "action": []}
    for rec in recs:
        comp = terms.normalize(rec.component, "component", use_llm=False, record=False)
        fault = knowledge_eng._resolve_fault(rec, comp["std_key"])
        if fault["std_key"]:
            pred["fault"].append(fault["std_key"])
        for c in rec.possible_cause:
            r = knowledge_eng._scoped_cause(c, fault["std_key"])
            if r["std_key"]:
                pred["cause"].append(r["std_key"])
        for a in rec.action:
            r = terms.normalize(a, "action", use_llm=False, record=False)
            if r["std_key"]:
                pred["action"].append(r["std_key"])
    return {k: sorted(set(v)) for k, v in pred.items()}


def _section_heading(doc_no: str, section: str) -> str:
    """查出某章节的标题，作为抽取上下文。

    这是真实抽取管线的标准做法而不是"作弊"：规程正文常写「油温达到二级预警时…」，
    部件信息只出现在章节标题「4.2 油温过高处置」与文档标题「齿轮箱维护规程」里。
    把标题一并给抽取器，等价于把"这段文字属于齿轮箱章节"这个事实告诉它。
    """
    if not doc_no:
        return ""
    from .. import seed_docs
    doc = seed_docs.DOCS.get(doc_no)
    if not doc:
        return ""
    title, _type, _ver, _model, secs = doc
    head = next((h for s, h, _ in secs if s == section), "")
    return f"{title} {head}".strip()


def _rule_extractor(text: str, doc_no: str = "", section: str = "") -> dict:
    """基于词表与信号的确定性抽取，作为可复现的基线。

    做四件事：
      1. 故障名/同义词直接命中——最可靠；
      2. 用「文档标题 + 章节标题」补上下文，再抽「部件 × 指标」信号映射到故障；
      3. 在该故障族的原因与措施里逐个比对名称与同义写法；
      4. 文本自身带部件线索时，允许扩充原因范围。

    这不是"好的抽取器"，而是"能跑出稳定数字、用来对照 LLM 抽取器"的对照组。
    一个连基线都过不了的 LLM 抽取器，问题多半不在模型而在 prompt 或术语表。
    """
    heading = _section_heading(doc_no, section)
    body = terms.n(text)
    t = body + terms.n(heading)
    pred = {"fault": [], "cause": [], "action": []}

    # 1) 故障名直接命中（正文优先，标题只作补充）
    for fk, spec in FAULTS.items():
        names = [spec["name"], *spec.get("synonyms", [])]
        if any(n and len(terms.n(n)) >= 3 and terms.n(n) in body for n in names):
            pred["fault"].append(fk)
    sig = set()
    for line in t.replace("；", "\n").replace("。", "\n").replace("，", "\n").splitlines():
        sig |= _text_signals(line)
    # 2) 信号映射补足正文没写全故障名的情况
    for s in sorted(sig):
        fk = _SIGNAL_FAULT.get(s)
        if fk and fk not in pred["fault"]:
            pred["fault"].append(fk)
    # 标题指明了具体故障时，信号映射可能多出同部件的相邻故障（如"塔筒振动"带出"齿轮箱振动"），
    # 以标题/正文能唯一确定的那一个为准
    if len(pred["fault"]) > 1 and heading:
        title_hit = [fk for fk in pred["fault"]
                     if any(n and len(terms.n(n)) >= 3 and terms.n(n) in terms.n(heading)
                            for n in [FAULTS[fk]["name"], *FAULTS[fk].get("synonyms", [])])]
        if title_hit:
            pred["fault"] = title_hit

    # 3) 原因与措施
    scope = set(pred["fault"])
    for fk in scope:
        spec = FAULTS.get(fk)
        if not spec:
            continue
        for c in spec["causes"]:
            names = [c["name"], *c["name"].split("/")]
            if any(n and len(terms.n(n)) >= 3 and terms.n(n) in body for n in names):
                pred["cause"].append(f"{fk}.{c['key']}")
            for a in c["actions"]:
                if a["name"] and len(terms.n(a["name"])) >= 3 and terms.n(a["name"]) in body:
                    pred["action"].append(a["key"])
    for k in pred:
        pred[k] = sorted(set(pred[k]))
    return pred


# ------------------------------------------------------------------ 数据与执行
def load_gold(path: Optional[Path] = None) -> list[dict]:
    p = Path(path) if path else GOLD_FILE
    if not p.exists():
        raise FileNotFoundError(f"找不到抽取金标注集：{p}")
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rows.append(json.loads(line))
    return rows


EXTRACTORS = {"rule": (_rule_extractor, "rule-baseline"),
              "llm": (llm_extractor, "llm+terms")}


def run(extractor: Optional[Callable[..., dict]] = None, gold: Optional[list[dict]] = None,
        *, persist: bool = True, label: Optional[str] = None, mode: str = "rule") -> dict:
    """跑一遍抽取质量评估。返回字段级 P/R/F1，并可落 `extract_eval_runs` 供看板比对。

    `mode`：`rule`（默认，确定性基线）或 `llm`（生产路径，需 API key）。
    两种模式跑同一个金标注集，数字可直接对比——这就是"换模型后能看到变化"的实现方式。
    """
    if extractor is None:
        extractor, default_label = EXTRACTORS[mode]
        label = label or default_label
    label = label or "custom"
    gold = gold if gold is not None else load_gold()
    scored, details = [], []
    for g in gold:
        pred = extractor(g["text"], g.get("doc_no", ""), g.get("section", ""))
        s = score_case(g, pred)
        scored.append(s)
        missing = {f: sorted(set(g.get(f) or []) - set(pred.get(f) or [])) for f in FIELDS}
        extra = {f: sorted(set(pred.get(f) or []) - set(g.get(f) or [])) for f in FIELDS}
        if any(missing.values()) or any(extra.values()):
            details.append({"id": g["id"], "doc": f"{g.get('doc_no')}/{g.get('section')}",
                            "missed": {k: v for k, v in missing.items() if v},
                            "spurious": {k: v for k, v in extra.items() if v}})
    agg = aggregate(scored)
    result = {"extractor": label, "mode": mode, "n_gold": len(gold), **agg, "cases_with_error": len(details),
              "errors": details[:20],
              "note": "P=抽出的对的占比，R=应抽的抽到的占比。按字段分开看："
                      "fault 有强信号，action 靠语义理解，合成一个平均分会抹平差异。"}
    if persist and db.health()["ok"]:
        try:
            result["run_id"] = db.insert("extract_eval_runs", {
                "extractor": label, "gold_file": str(GOLD_FILE), "n_gold": len(gold),
                "metrics": J({f: agg["fields"][f] for f in FIELDS})}, returning="id")["id"]
        except Exception:      # 表未建（未跑 initdb）时不影响指标本身
            result["run_id"] = None
    return result


def history(limit: int = 10) -> list[dict]:
    """历次抽取质量结果，用于看"换模型/prompt 后数字有没有变"。"""
    return db.q("SELECT id, ts, extractor, n_gold, metrics FROM extract_eval_runs ORDER BY id DESC LIMIT %s", (limit,))


def format_report(result: dict) -> str:
    """按教材 11.5.1 的形态输出，便于贴进报告。"""
    lines = [f"抽取质量（{result['extractor']}，金标注 {result['n_gold']} 条）", ""]
    for f in FIELDS:
        m = result["fields"][f]
        p = "  —  " if m["precision"] is None else f"{m['precision']:.2f}"
        r = "  —  " if m["recall"] is None else f"{m['recall']:.2f}"
        f1 = " —  " if m["f1"] is None else f"{m['f1']:.2f}"
        lines.append(f"{f:<7} P={p}  R={r}  F1={f1}   (tp={m['tp']} fp={m['fp']} fn={m['fn']})")
    return "\n".join(lines)
