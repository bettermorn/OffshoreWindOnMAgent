#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""domain-agent-starter 环境自检。

对应课件：模块 0 开场「现在就做」第 4 步、课前准备「克隆起步仓库并通过环境检查」。

用法：
    python scripts/check_env.py              # 在当前仓库根目录检查
    python scripts/check_env.py --repo .     # 指定仓库根目录
    python scripts/check_env.py --json       # 机器可读输出，供助教批量巡场
    python scripts/check_env.py --quiet      # 只打印失败与汇总

退出码：
    0  通过（可能有警告）
    1  仓库内容有问题（目录缺失、本体语法错、语料编码错）
    2  环境阻塞（Python 版本不够、必需依赖缺失），先按提示修环境再谈内容

只依赖标准库；rdflib / pyshacl 缺失时不会崩，只会报"环境阻塞"并给出安装命令。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

MIN_PYTHON = (3, 10)
REQUIRED_PACKAGES = ("rdflib", "pyshacl")
OPTIONAL_PACKAGES = ("jieba", "rank_bm25")
REQUIRED_DIRS = ("docs/oa", "corpus", "ontology", "agent", "eval", "scripts")
EXPECTED_OA_FILES = (
    "OA-Glossary-Draft.md",
    "OA-Conflict-Matrix.md",
    "OA-CQ-v0.1.md",
    "Agent-Design-Card.md",
)
LLM_ENV_HINTS = ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "DASHSCOPE_API_KEY", "MOONSHOT_API_KEY")

PASS, WARN, FAIL, SKIP = "PASS", "WARN", "FAIL", "SKIP"


class Report:
    """按顺序收集检查结果，最后统一渲染。"""

    def __init__(self) -> None:
        self.items: list[dict] = []

    def add(self, name: str, status: str, detail: str, hint: str = "", kind: str = "content") -> None:
        self.items.append({"name": name, "status": status, "detail": detail, "hint": hint, "kind": kind})

    def count(self, status: str) -> int:
        return sum(1 for i in self.items if i["status"] == status)

    @property
    def blocked(self) -> bool:
        return any(i["status"] == FAIL and i["kind"] == "env" for i in self.items)

    @property
    def failed(self) -> bool:
        return any(i["status"] == FAIL for i in self.items)

    def exit_code(self) -> int:
        if self.blocked:
            return 2
        if self.failed:
            return 1
        return 0


def _importable(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def check_python(rep: Report) -> None:
    ver = sys.version_info
    text = f"{ver.major}.{ver.minor}.{ver.micro} ({platform.system()} {platform.machine()})"
    if (ver.major, ver.minor) >= MIN_PYTHON:
        rep.add("Python 版本", PASS, text)
    else:
        rep.add(
            "Python 版本", FAIL,
            f"{text}，低于 {'%d.%d' % MIN_PYTHON}",
            "装 Python 3.10+ 后重建虚拟环境：python3.12 -m venv .venv && source .venv/bin/activate",
            kind="env",
        )


def check_git(rep: Report) -> None:
    path = shutil.which("git")
    if not path:
        rep.add("Git", FAIL, "未找到 git", "装 Git：https://git-scm.com/downloads", kind="env")
        return
    try:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10)
        rep.add("Git", PASS, out.stdout.strip() or "git 可用")
    except (OSError, subprocess.SubprocessError) as exc:
        rep.add("Git", FAIL, f"git 无法执行：{exc}", "检查 PATH 或重装 Git", kind="env")


def check_packages(rep: Report) -> None:
    missing = [p for p in REQUIRED_PACKAGES if not _importable(p)]
    if not missing:
        versions = ", ".join(f"{p} {_version(p)}" for p in REQUIRED_PACKAGES)
        rep.add("必需依赖", PASS, versions)
    else:
        rep.add(
            "必需依赖", FAIL,
            "缺少：" + ", ".join(missing),
            "pip install rdflib pyshacl",
            kind="env",
        )
    optional_missing = [p for p in OPTIONAL_PACKAGES if not _importable(p)]
    if optional_missing:
        rep.add("可选依赖", WARN, "未装：" + ", ".join(optional_missing) + "（不影响课堂主线）", "")
    else:
        rep.add("可选依赖", PASS, ", ".join(OPTIONAL_PACKAGES))


def _version(module: str) -> str:
    try:
        mod = __import__(module)
        return getattr(mod, "__version__", "?")
    except Exception:  # noqa: BLE001 - 版本号拿不到不算错误
        return "?"


def check_dirs(root: Path, rep: Report) -> None:
    missing = [d for d in REQUIRED_DIRS if not (root / d).is_dir()]
    if missing:
        rep.add(
            "仓库目录结构", FAIL,
            "缺少：" + ", ".join(missing),
            "确认在仓库根目录执行，或 git checkout lab1-done 切到存档分支",
        )
    else:
        rep.add("仓库目录结构", PASS, f"{len(REQUIRED_DIRS)} 个目录齐全")


def check_oa_files(root: Path, rep: Report) -> None:
    oa = root / "docs/oa"
    if not oa.is_dir():
        rep.add("OA 交付物", SKIP, "docs/oa 不存在，跳过")
        return
    present = [f for f in EXPECTED_OA_FILES if (oa / f).exists()]
    if not present:
        rep.add("OA 交付物", WARN, "docs/oa 为空（Lab 1 会生成四份文件）", "")
    elif len(present) < len(EXPECTED_OA_FILES):
        missing = [f for f in EXPECTED_OA_FILES if f not in present]
        rep.add("OA 交付物", WARN, f"已有 {len(present)}/4，缺：{', '.join(missing)}", "跑完对应 Lab 后补齐")
    else:
        rep.add("OA 交付物", PASS, "四份文件齐全")


def check_shacl(rep: Report) -> None:
    """用一对正反例验证 SHACL 引擎真的在判，而不是只 import 成功。"""
    if not (_importable("rdflib") and _importable("pyshacl")):
        rep.add("SHACL 引擎", SKIP, "依赖缺失，无法自检", "先 pip install rdflib pyshacl", kind="env")
        return
    try:
        from pyshacl import validate
        from rdflib import BNode, Graph, Literal, Namespace
        from rdflib.namespace import RDF, XSD

        SH = Namespace("http://www.w3.org/ns/shacl#")

        ex = Namespace("http://example.org/")
        shapes = Graph()
        node = ex.PersonShape
        prop = BNode()
        shapes.add((node, RDF.type, SH.NodeShape))
        shapes.add((node, SH.targetClass, ex.Person))
        shapes.add((node, SH.property, prop))
        shapes.add((prop, SH.path, ex.age))
        shapes.add((prop, SH.datatype, XSD.integer))
        shapes.add((prop, SH.minCount, Literal(1)))

        good = Graph()
        good.add((ex.alice, RDF.type, ex.Person))
        good.add((ex.alice, ex.age, Literal(30)))

        bad = Graph()
        bad.add((ex.bob, RDF.type, ex.Person))
        bad.add((ex.bob, ex.age, Literal("三十")))

        ok_good, _, _ = validate(good, shacl_graph=shapes, inference="rdfs")
        ok_bad, _, _ = validate(bad, shacl_graph=shapes, inference="rdfs")
    except Exception as exc:  # noqa: BLE001 - 引擎异常本身就是检查结果
        rep.add("SHACL 引擎", FAIL, f"自检时异常：{type(exc).__name__}: {exc}", "重装：pip install -U rdflib pyshacl", kind="env")
        return

    if ok_good and not ok_bad:
        rep.add("SHACL 引擎", PASS, "正例通过、反例被判不符，引擎工作正常")
    else:
        rep.add(
            "SHACL 引擎", FAIL,
            f"行为异常（正例={ok_good}, 反例={ok_bad}）",
            "pip install -U pyshacl；仍失败请换 Python 3.10–3.12 重建环境",
            kind="env",
        )


def check_ontology_files(root: Path, rep: Report) -> None:
    onto = root / "ontology"
    if not onto.is_dir():
        rep.add("本体文件", SKIP, "ontology/ 不存在，跳过")
        return
    ttl_files = sorted(onto.glob("*.ttl"))
    if not ttl_files:
        rep.add("本体文件", WARN, "还没有 .ttl 文件（Lab 2 会生成 ontology.ttl）", "")
        return
    if not _importable("rdflib"):
        rep.add("本体文件", SKIP, "rdflib 缺失，无法解析", "pip install rdflib", kind="env")
        return

    from rdflib import Graph

    broken: list[str] = []
    triples = 0
    for f in ttl_files:
        g = Graph()
        try:
            g.parse(f, format="turtle")
            triples += len(g)
        except Exception as exc:  # noqa: BLE001
            broken.append(f"{f.name}（{type(exc).__name__}: {str(exc)[:60]}）")
    if broken:
        rep.add("本体文件", FAIL, "解析失败：" + "；".join(broken), "先修语法，再跑 Lab 3 的查询")
    else:
        rep.add("本体文件", PASS, f"{len(ttl_files)} 个文件，共 {triples} 条三元组")


def check_queries(root: Path, rep: Report) -> None:
    onto = root / "ontology"
    rq_files = sorted(onto.glob("*.rq")) if onto.is_dir() else []
    if not rq_files:
        rep.add("SPARQL 查询", WARN, "还没有 .rq 文件（Lab 3 会写 queries.rq）", "")
        return
    if not _importable("rdflib"):
        rep.add("SPARQL 查询", SKIP, "rdflib 缺失，无法解析", "pip install rdflib", kind="env")
        return

    from rdflib.plugins.sparql.parser import parseQuery

    broken: list[str] = []
    for f in rq_files:
        try:
            text = f.read_text(encoding="utf-8")
            if not text.strip():
                raise ValueError("文件为空")
            parseQuery(text)
        except Exception as exc:  # noqa: BLE001
            broken.append(f"{f.name}（{type(exc).__name__}: {str(exc)[:60]}）")
    if broken:
        rep.add("SPARQL 查询", FAIL, "语法错误：" + "；".join(broken), "对着 CQ 逐条改，注释里写 CQ 编号")
    else:
        rep.add("SPARQL 查询", PASS, f"{len(rq_files)} 个文件语法通过")


def check_corpus(root: Path, rep: Report) -> None:
    corpus = root / "corpus"
    if not corpus.is_dir():
        rep.add("语料目录", SKIP, "corpus/ 不存在，跳过")
        return
    files = [p for p in sorted(corpus.rglob("*")) if p.is_file() and p.suffix.lower() in {".md", ".txt", ".csv", ".json"}]
    if not files:
        rep.add("语料目录", WARN, "corpus/ 里没有文本文件（赛道 C 学员需自备已脱敏文档）", "")
        return

    bad: list[str] = []
    for f in files[:20]:
        try:
            f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            bad.append(f.name)
        except OSError as exc:
            bad.append(f"{f.name}（{exc}）")
    if bad:
        rep.add("语料编码", FAIL, "非 UTF-8 或不可读：" + ", ".join(bad), "转码：iconv -f GB18030 -t UTF-8 原文件 > 新文件")
    else:
        rep.add("语料编码", PASS, f"抽查 {min(len(files), 20)} 个文件，均为 UTF-8")


def check_sqlite(rep: Report) -> None:
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("create table t(x)")
        conn.execute("insert into t values (1)")
        value = conn.execute("select x from t").fetchone()[0]
        conn.close()
    except Exception as exc:  # noqa: BLE001
        rep.add("SQLite", FAIL, f"不可用：{exc}", "重装 Python（sqlite3 属标准库）", kind="env")
        return
    rep.add("SQLite", PASS, f"可用（{sqlite3.sqlite_version}），用于记忆存储" if value == 1 else "可用")


def check_writable(root: Path, rep: Report) -> None:
    target_dir = root / "eval"
    if not target_dir.is_dir():
        rep.add("写权限", SKIP, "eval/ 不存在，跳过")
        return
    try:
        fd, path = tempfile.mkstemp(prefix=".env_check_", suffix=".tmp", dir=target_dir)
        os.write(fd, b"ok")
        os.close(fd)
        os.unlink(path)
    except OSError as exc:
        rep.add("写权限", FAIL, f"eval/ 不可写：{exc}", "检查目录权限或换到有写权限的路径")
        return
    rep.add("写权限", PASS, "eval/ 可写（评测结果要落盘）")


def check_llm(rep: Report) -> None:
    found = [k for k in LLM_ENV_HINTS if os.environ.get(k)]
    if found:
        masked = ", ".join(f"{k}=***{os.environ[k][-4:]}" for k in found)
        rep.add("大模型凭据", PASS, masked)
    else:
        rep.add(
            "大模型凭据", WARN,
            "未发现 API Key（Lab 4 会回退到模板回答，能跑通但不代表真实效果）",
            "export DEEPSEEK_API_KEY=...",
        )


def check_agent_skeleton(root: Path, rep: Report) -> None:
    agent = root / "agent"
    if not agent.is_dir():
        rep.add("智能体骨架", SKIP, "agent/ 不存在，跳过")
        return
    expected = ("kg.py", "rag.py", "memory.py", "guardrails.py", "tools.py", "agent.py")
    present = [f for f in expected if (agent / f).exists()]
    if len(present) == len(expected):
        rep.add("智能体骨架", PASS, "六个模块齐全")
    elif present:
        missing = [f for f in expected if f not in present]
        rep.add("智能体骨架", WARN, f"已有 {len(present)}/6，缺：{', '.join(missing)}", "git checkout lab2-done 可拿到完整骨架")
    else:
        rep.add("智能体骨架", WARN, "agent/ 为空（Lab 2 起逐步补齐）", "")


def run_checks(root: Path) -> Report:
    rep = Report()
    check_python(rep)
    check_git(rep)
    check_packages(rep)
    check_dirs(root, rep)
    check_oa_files(root, rep)
    check_ontology_files(root, rep)
    check_queries(root, rep)
    check_corpus(root, rep)
    check_agent_skeleton(root, rep)
    check_shacl(rep)
    check_sqlite(rep)
    check_writable(root, rep)
    check_llm(rep)
    return rep


ICON = {PASS: "✓", WARN: "!", FAIL: "✗", SKIP: "-"}


def render_text(rep: Report, root: Path, quiet: bool) -> None:
    print(f"环境自检 · {root}")
    print("-" * 62)
    for item in rep.items:
        if quiet and item["status"] in (PASS, SKIP):
            continue
        print(f"[{ICON[item['status']]} {item['status']:<4}] {item['name']}：{item['detail']}")
        if item["hint"] and item["status"] in (FAIL, WARN):
            print(f"         → {item['hint']}")
    print("-" * 62)
    print(f"通过 {rep.count(PASS)} · 警告 {rep.count(WARN)} · 失败 {rep.count(FAIL)} · 跳过 {rep.count(SKIP)}")

    if rep.exit_code() == 0:
        print("环境可用，可以开始 Lab 1。" if rep.count(WARN) == 0 else "环境基本可用；警告项不影响主线，可按提示补齐。")
    elif rep.exit_code() == 2:
        print("环境阻塞：先修上面的环境项（多半是 pip install rdflib pyshacl），修完重跑本脚本。")
        print("助教提示：没通过的组先切到讲师备用环境，不要占用 Lab 时间。")
    else:
        print("仓库内容有问题：按提示逐条修，或 git checkout 到对应 lab*-done 存档分支。")


def render_json(rep: Report, root: Path) -> None:
    payload = {
        "ok": rep.exit_code() == 0,
        "exit": rep.exit_code(),
        "repo": str(root),
        "python": platform.python_version(),
        "summary": {s: rep.count(s) for s in (PASS, WARN, FAIL, SKIP)},
        "checks": rep.items,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    # Windows 的 cmd/PowerShell 默认不是 UTF-8，输出中文与 ✓✗ 会抛 UnicodeEncodeError。
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001 - 老版本解释器或已重定向时忽略
            pass

    parser = argparse.ArgumentParser(description="检查 domain-agent-starter 的运行环境与仓库骨架")
    parser.add_argument("--repo", default=None, help="仓库根目录，默认取本脚本的上一级目录")
    parser.add_argument("--json", action="store_true", help="输出 JSON，便于助教批量巡场")
    parser.add_argument("--quiet", action="store_true", help="只显示警告与失败")
    args = parser.parse_args(argv)

    root = Path(args.repo).resolve() if args.repo else Path(__file__).resolve().parent.parent
    rep = run_checks(root)

    if args.json:
        render_json(rep, root)
    else:
        render_text(rep, root, args.quiet)
    return rep.exit_code()


if __name__ == "__main__":
    sys.exit(main())
