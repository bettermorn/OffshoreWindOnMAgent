#!/usr/bin/env python3
"""本体自检：加载 ontology.ttl、shapes.ttl、data.ttl，做 SHACL 校验，再逐条执行 queries.rq。

用法（在 code/ 目录或任意位置均可）：
    python3 scripts/check_ontology.py             # 校验 + 跑全部 CQ
    python3 scripts/check_ontology.py -v          # 附每条 CQ 的前 3 行结果
    python3 scripts/check_ontology.py --data ontology/data.ttl
    python3 scripts/check_ontology.py --query CQ-05   # 只跑某一条
    python3 scripts/check_ontology.py --skip-vocab    # 不检查两套本体的词汇一致性

退出码：
    0  形状全部合规，词汇一致，且每条 CQ 命中行数 ≥ 1 并等于 expect
    1  存在违规、词汇漂移、查询失败，或命中行数与 expect 不符
    2  文件缺失或依赖未安装
"""
from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
ONT_DIR = CODE_DIR / "ontology"

# 分隔标记：# === CQ-01 === expect: 4
MARKER = re.compile(r"^#\s*={3,}\s*(CQ-\d+)\s*={3,}\s*(?:expect:\s*(\d+))?\s*$", re.M)


# ---------------------------------------------------------------- 输出辅助
def dwidth(s: str) -> int:
    """按东亚字符宽度计算显示宽度，保证中文列对齐。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


def pad(s: str, n: int) -> str:
    return s + " " * max(0, n - dwidth(s))


def rel(p: Path) -> str:
    """尽量显示相对 code/ 的路径；文件在仓库外时退回绝对路径。"""
    try:
        return str(p.resolve().relative_to(CODE_DIR))
    except ValueError:
        return str(p)


def load(path: Path):
    from rdflib import Graph
    if not path.exists():
        print(f"找不到文件：{path}", file=sys.stderr)
        sys.exit(2)
    g = Graph()
    g.parse(str(path), format="turtle")
    return g


# ---------------------------------------------------------------- SHACL
def run_shacl(data, shapes, onto) -> bool:
    """返回是否合规；不合规时逐条打印焦点节点、路径与提示。"""
    from rdflib import RDF
    from rdflib.namespace import SH

    conforms, report, _ = shacl_validate(data, shapes, onto)
    if conforms:
        print("  ✓ 通过：数据符合全部形状")
        return True

    results = list(report.subjects(RDF.type, SH.ValidationResult))
    print(f"  ✗ 不合规：{len(results)} 条违规")
    for r in results:
        focus = report.value(r, SH.focusNode)
        path = report.value(r, SH.resultPath)
        msg = report.value(r, SH.resultMessage)
        comp = report.value(r, SH.sourceConstraintComponent)
        comp_name = str(comp).rsplit("#", 1)[-1] if comp else "?"
        focus_name = str(focus).rsplit("#", 1)[-1] if focus else "?"
        path_name = str(path).rsplit("#", 1)[-1] if path else ""
        line = f"    - [{comp_name}] {focus_name}"
        if path_name:
            line += f" · {path_name}"
        if msg:
            line += f"：{msg}"
        print(line)
    return False


def shacl_validate(data, shapes, onto):
    """调用 pyshacl；把本体作为 ont_graph 传入，使 sh:class 能利用类型声明。"""
    from pyshacl import validate
    return validate(
        data,
        shacl_graph=shapes,
        ont_graph=onto,
        inference="rdfs",
        abort_on_first=False,
        allow_warnings=False,
        meta_shacl=False,
        debug=False,
    )


# ---------------------------------------------------------------- 查询
def split_queries(text: str) -> list[tuple[str, int | None, str]]:
    parts = MARKER.split(text)
    out = []
    for i in range(1, len(parts), 3):
        cid, expect, body = parts[i], parts[i + 1], parts[i + 2]
        out.append((cid, int(expect) if expect else None, body.strip()))
    return out


def run_queries(data, path: Path, only: str | None, verbose: bool) -> bool:
    queries = split_queries(path.read_text(encoding="utf-8"))
    if not queries:
        print(f"  ✗ {path.name} 中没有找到 # === CQ-xx === 分隔标记", file=sys.stderr)
        return False
    if only:
        queries = [q for q in queries if q[0] == only]
        if not queries:
            print(f"  ✗ 没有编号为 {only} 的查询", file=sys.stderr)
            return False

    print(f"  {pad('CQ 编号', 9)}{pad('命中行数', 10)}{pad('预期', 6)}结论")
    print("  " + "-" * 40)
    ok_count = 0
    all_ok = True
    for cid, expect, body in queries:
        try:
            res = data.query(body)
            rows = list(res)
        except Exception as e:  # 语法错误、前缀缺失等
            print(f"  {pad(cid, 9)}{pad('—', 10)}{pad(str(expect or '—'), 6)}✗ 执行失败：{str(e)[:80]}")
            all_ok = False
            continue

        n = len(rows)
        if n == 0:
            verdict = "✗ 无答案"
        elif expect is not None and n != expect:
            verdict = f"✗ 与预期不符（应 {expect} 行）"
        else:
            verdict = "✓"
        print(f"  {pad(cid, 9)}{pad(str(n), 10)}{pad(str(expect if expect is not None else '—'), 6)}{verdict}")

        if n and verdict == "✓":
            ok_count += 1
        else:
            all_ok = False
        if verbose and n:
            cols = [str(v) for v in res.vars] if res.vars else []
            for row in rows[:3]:
                cells = [str(x) for x in row]
                if cols and len(cols) == len(cells):
                    print("      " + "；".join(f"{c}={v}" for c, v in zip(cols, cells)))
                else:
                    print("      " + "；".join(cells))
    print("  " + "-" * 40)
    print(f"  CQ 覆盖率 {ok_count}/{len(queries)}")
    return all_ok


# ---------------------------------------------------------------- 词汇一致性
def vocab_check() -> tuple[bool, list[str], list[str]]:
    """两套本体（离线示范 TTL / 运行时 RELATION_SPEC）的谓词必须能逐一对上。

    为什么这条断言值得写：两个命名空间下的同名类按 RDF 语义毫无关系，直接 union 会得到
    两个 Fault 节点。目前两边能对上，靠的是 `storage_view.VOCAB_ALIGN` 这张人工映射表——
    它不会自己报错，只会在某天有人试图合并两个图时突然发作。写成断言才等于存在。

    检查项：
      1. 离线对象属性必须都能映射到仍存在的运行时关系（missing / broken_align 均为空）
      2. 反过来，运行时关系也应被离线本体覆盖，否则"运行时能写、离线查不到"
    """
    sys.path.insert(0, str(CODE_DIR))
    from windom import ontology as ont
    from windom.services import storage_view

    v = storage_view.vocabularies()
    problems: list[str] = []
    for row in v["rows"]:
        if row["status"] == "missing":
            problems.append(f"离线谓词 {row['offline']} 在运行时没有对应（{row.get('reason', '未映射')}）")
    # 反向：运行时的关系若一条都不在离线本体里，说明离线示范已经跟不上
    covered = {storage_view.VOCAB_ALIGN.get(r["offline"]) for r in v["rows"] if r["status"] != "missing"}
    runtime_only = sorted(k for k in ont.RELATION_SPEC if k not in covered)
    if len(runtime_only) == len(ont.RELATION_SPEC):
        problems.append("运行时关系与离线本体完全没有交集，两套本体已彻底脱钩")
    return not problems, problems, runtime_only


def print_vocab(ok: bool, problems: list[str], runtime_only: list[str]) -> None:
    from windom import ontology as ont
    if ok:
        print("  ✓ 通过：离线谓词均能映射到运行时关系")
    else:
        print(f"  ✗ 不一致：{len(problems)} 处")
        for p in problems:
            print(f"    - {p}")
    # 运行时独有是常态（22 个关系 vs 离线 6 个对象属性），列数量即可，不算失败
    print(f"    （运行时独有 {len(runtime_only)}/{len(ont.RELATION_SPEC)} 个关系，属预期差异）")


# ---------------------------------------------------------------- 主流程
def main() -> int:
    ap = argparse.ArgumentParser(description="本体自检：SHACL 校验 + 词汇一致性 + 逐条 CQ 查询")
    ap.add_argument("--ontology", type=Path, default=ONT_DIR / "ontology.ttl")
    ap.add_argument("--shapes", type=Path, default=ONT_DIR / "shapes.ttl")
    ap.add_argument("--data", type=Path, default=ONT_DIR / "data.ttl")
    ap.add_argument("--queries", type=Path, default=ONT_DIR / "queries.rq")
    ap.add_argument("--query", help="只跑指定 CQ，如 CQ-05")
    ap.add_argument("--skip-vocab", action="store_true", help="跳过两套本体的词汇一致性检查")
    ap.add_argument("-v", "--verbose", action="store_true", help="打印每条 CQ 的前 3 行结果")
    args = ap.parse_args()

    try:
        import pyshacl  # noqa: F401
        import rdflib  # noqa: F401
    except ImportError as e:
        print(f"缺少依赖：{e}。请先 pip install rdflib pyshacl 'pyparsing>=3.1'", file=sys.stderr)
        return 2

    print("=" * 62)
    print("本体自检")
    print("=" * 62)

    onto = load(args.ontology)
    shapes = load(args.shapes)
    data = load(args.data)
    print(f"  本体 {rel(args.ontology)}  {len(onto):>4} 三元组")
    print(f"  约束 {rel(args.shapes)}    {len(shapes):>4} 三元组")
    print(f"  数据 {rel(args.data)}      {len(data):>4} 三元组")
    print()

    print("[1/3] SHACL 校验")
    shapes_ok = run_shacl(data, shapes, onto)
    print()

    print("[2/3] 词汇一致性（离线示范本体 ↔ 运行时 RELATION_SPEC）")
    vocab_ok = True
    if args.skip_vocab:
        print("  — 已跳过（--skip-vocab）")
    else:
        vocab_ok, problems, runtime_only = vocab_check()
        print_vocab(vocab_ok, problems, runtime_only)
    print()

    print("[3/3] CQ 查询")
    try:
        queries_ok = run_queries(data, args.queries, args.query, args.verbose)
    except Exception as e:
        print(f"  ✗ 读取查询文件失败：{e}", file=sys.stderr)
        return 2
    print()

    if shapes_ok and vocab_ok and queries_ok:
        print("结果：通过")
        return 0
    print("结果：未通过")
    return 1


if __name__ == "__main__":
    sys.exit(main())
