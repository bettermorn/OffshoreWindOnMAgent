"""前端 XSS 防回归：检查 app.js 里是否存在未转义的插值，以及 CSP 是否生效。

这不是完整的 XSS 扫描器，只守三类本项目真实踩过的坑：
1. 属性上下文（`data-x="${...}"`）里裸插值——一个引号就能跳出属性；
2. `bindTooltip` / `divIcon` 接受 HTML，裸插值会被 Leaflet 解析；
3. 首页与静态资源必须带 CSP，内联脚本被拦住。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

APP_JS = Path(__file__).resolve().parents[1] / "web" / "static" / "app.js"

# 允许不转义的情形：数字、内部拼接变量、已转义的表达式
SAFE_TOKENS = ("esc(", "Math.", "toFixed", "fmt(", "pct(", "tm(", "ago(", "lvTag(", "okTag(", "Date", ".length")
# 这些变量名是页面内部拼好的 HTML 片段，不是服务端数据
# 页面内部拼好的 HTML 片段，以及前端硬编码的循环变量（NAV 常量、传感器键、筛选列表）
SAFE_VARS = {"html", "body", "bodyPW", "bodyET", "bodyRP", "bodyEC", "h.join", "bg",
             "n[0]", "n[1]", "n[2]", "s", "x", "k", "v", "i", "a", "b", "t", "c", "w", "m", "p"}


def _lines() -> list[str]:
    return APP_JS.read_text(encoding="utf-8").splitlines()


def _unsafe_in(line: str) -> list[str]:
    """返回该行里进入 HTML 且未 pack 成 esc() 的插值表达式。"""
    out = []
    for m in re.finditer(r"\$\{([a-zA-Z_$][\w$]*(?:\.[\w$]+|\[[^\]]+\])*)\}", line):
        expr = m.group(1)
        if expr in SAFE_VARS or any(t in expr for t in SAFE_TOKENS):
            continue
        out.append(expr)
    return out


def test_no_unescaped_interpolation_in_html_sinks():
    """所有 innerHTML / insertAdjacentHTML 行里的字符串插值必须经过 esc()。

    数值字段（id、count、ms）不在此列——它们不来自用户输入，也不构成 HTML 注入。
    但如果某个字段是名称/编码/标题一类，就必须转义。
    """
    numeric = re.compile(r"(^|\.)(id|n|count|ms|level|depth|value|checked|tokens|tool_calls|steps|"
                         r"broken_at|triples|typed|typed_tools|total|cq_total|entity_types|relation_types|tools|"
                         r"period_key|"
                         r"alarms|people|workorders|wo_id|stage|candidate_id|wave|rules|sensors|"
                         r"critical|benign|chunks|components|events|days|valid|expired|mappings|"
                         r"realtime_rows|history_rows|edge_batches|pending|cache_span_hours|cache_hours)$")
    bad = []
    for i, line in enumerate(_lines(), 1):
        if not any(k in line for k in ("innerHTML", "insertAdjacentHTML", "divIcon")):
            continue
        for expr in _unsafe_in(line):
            if numeric.search(expr):
                continue
            bad.append(f"L{i}: ${{{expr}}}")
    assert not bad, "以下插值进入了 HTML 但未转义（应包 esc()）：\n" + "\n".join(bad[:20])


def test_tooltips_are_escaped():
    """Leaflet 的 bindTooltip / divIcon.html 会解析 HTML，插值必须转义。"""
    bad = []
    for i, line in enumerate(_lines(), 1):
        if "bindTooltip(" not in line:
            continue
        # 取出模板串里的插值
        for m in re.finditer(r"bindTooltip\(`([^`]*)`", line):
            for e in re.finditer(r"\$\{([^}]*)\}", m.group(1)):
                if "esc(" not in e.group(1) and not any(t in e.group(1) for t in SAFE_TOKENS):
                    bad.append(f"L{i}: {e.group(1)}")
        for m in re.finditer(r"bindTooltip\(([a-zA-Z_$][\w$.]*)\)", line):
            bad.append(f"L{i}: 裸变量 {m.group(1)}（应用 esc() 包裹）")
    assert not bad, "bindTooltip 里有未转义插值：\n" + "\n".join(bad[:10])


def test_esc_handles_dangerous_chars():
    """esc 必须覆盖五个 HTML 元字符。"""
    src = APP_JS.read_text(encoding="utf-8")
    m = re.search(r"const esc = s => (.*?);\n", src)
    assert m, "找不到 esc 定义"
    body = m.group(1)
    for ch in ("&", "<", ">", '"', "'"):
        assert ch in body, f"esc 未处理 {ch!r}"


C = TestClient(__import__("windom.api.app", fromlist=["app"]).app)


def test_page_has_csp_header():
    """首页与静态资源必须带 CSP；/docs 用内联脚本，应豁免。"""
    r = C.get("/")
    assert r.status_code == 200
    csp = r.headers.get("content-security-policy", "")
    assert "script-src" in csp and "'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp.split("style-src")[0], "script-src 不能允许 unsafe-inline"

    js = C.get("/static/app.js")
    assert "content-security-policy" in {k.lower() for k in js.headers}

    assert "content-security-policy" not in {k.lower() for k in C.get("/docs").headers}, \
        "/docs 用 Swagger 内联脚本，不该套这条 CSP"


def test_security_headers_present():
    h = {k.lower(): v for k, v in C.get("/").headers.items()}
    assert h.get("x-content-type-options") == "nosniff"
    assert h.get("x-frame-options") in ("DENY", "SAMEORIGIN")
