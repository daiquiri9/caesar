"""覆盖率收集与分析模块

提供两种覆盖率维度：
  - API 接口：llvm-cov source-based coverage（函数/分支覆盖率）
  - CLI 接口：选项覆盖率（对比 Analyzer 提取的 options 与 .sh 实际使用的 flag）

公共函数：
    find_source_file(iface_name, structural)  → 函数定义所在的 .c 文件（容器内路径）
    parse_lcov(lcov_text, src_file)           → 未覆盖分支列表
    compute_cli_option_coverage(iface, sh_contents) → 未覆盖选项列表
"""

from __future__ import annotations

import contextlib
import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import InterfaceInfo

logger = logging.getLogger(__name__)


# ─── API 覆盖率 ────────────────────────────────────────────────────────────────

def find_source_file(iface_name: str, structural: dict, project_name: str = "") -> str | None:
    """从 tree-sitter all_functions 中找到函数定义所在的 .c 文件。

    Args:
        iface_name: 函数名
        structural: tree-sitter 结构化数据
        project_name: 项目名（如 "attr"），用于构建容器内绝对路径

    Returns:
        容器内路径，如 /workspace/attr/libattr/attr.c。找不到返回 None。
    """
    for func in structural.get("all_functions", []):
        if func.get("name") == iface_name:
            rel = func.get("file", "")
            if rel.endswith(".c"):
                return f"/workspace/{project_name}/{rel}" if project_name else rel
    return None


def _iter_target_lines(lcov_text: str, src_file: str):
    """Yield lines within the target source file's lcov section.

    Handles SF:/end_of_record state machine in one place (DRY).
    """
    in_target = False
    for raw_line in lcov_text.splitlines():
        line = raw_line.strip()
        if line.startswith("SF:"):
            path = line[3:]
            in_target = path.endswith(src_file) or src_file.endswith(path)
        elif line == "end_of_record":
            in_target = False
        elif in_target:
            yield line


def parse_lcov(lcov_text: str, src_file: str) -> list[dict]:
    """解析 llvm-cov 导出的 lcov 格式，提取未覆盖的行/分支。

    Args:
        lcov_text: lcov 内容字符串
        src_file: 关注的源文件路径（只提取该文件的覆盖数据）

    Returns:
        未覆盖条目列表，每条：
        {
            "line": int,
            "type": "branch" | "line",
            "detail": str,   # 分支描述或代码片段
        }
    """
    gaps: list[dict] = []

    for line in _iter_target_lines(lcov_text, src_file):
        # DA:行号,执行次数
        if line.startswith("DA:"):
            parts = line[3:].split(",")
            if len(parts) >= 2 and parts[1] == "0":
                with contextlib.suppress(ValueError):
                    gaps.append({"line": int(parts[0]), "type": "line", "detail": f"line {parts[0]} not executed"})
        # BRDA:行号,block,branch,执行次数
        elif line.startswith("BRDA:"):
            parts = line[5:].split(",")
            if len(parts) >= 4 and parts[3] in ("0", "-"):
                try:
                    lineno = int(parts[0])
                    branch = parts[2]
                    gaps.append({
                        "line": lineno,
                        "type": "branch",
                        "detail": f"branch {branch} at line {lineno} not taken",
                    })
                except ValueError:
                    pass

    # 去重（同一行可能有多个 DA + BRDA 条目）
    seen: set[tuple] = set()
    unique: list[dict] = []
    for g in gaps:
        key = (g["line"], g["type"], g["detail"])
        if key not in seen:
            seen.add(key)
            unique.append(g)

    return unique


def summarize_coverage(lcov_text: str, src_file: str) -> dict:
    """从 lcov 提取覆盖率汇总数字。

    Returns:
        {"lines_covered": int, "lines_total": int,
         "branches_covered": int, "branches_total": int}
    """
    lh = lf = bh = bf = 0
    for line in _iter_target_lines(lcov_text, src_file):
        if line.startswith("LH:"):
            lh = int(line[3:])
        elif line.startswith("LF:"):
            lf = int(line[3:])
        elif line.startswith("BRH:"):
            bh = int(line[4:])
        elif line.startswith("BRF:"):
            bf = int(line[4:])
    return {
        "lines_covered": lh, "lines_total": lf,
        "branches_covered": bh, "branches_total": bf,
    }


# ─── CLI 覆盖率（选项覆盖率）──────────────────────────────────────────────────

def compute_cli_option_coverage(
    iface: InterfaceInfo, sh_contents: list[str]
) -> list[dict]:
    """计算 CLI 选项覆盖率，返回未覆盖的选项列表。

    Args:
        iface: CLI 接口（InterfaceInfo，含 options 列表）
        sh_contents: 已生成的 .sh 测试文件内容列表

    Returns:
        未覆盖选项列表，每条：
        {"flag": "-h", "long": "--help", "desc": "..."}
    """
    options: list[dict] = iface.options or []
    if not options:
        return []

    # 合并所有 sh 内容
    all_sh = "\n".join(sh_contents)

    uncovered = []
    for opt in options:
        short = opt.get("flag", "")   # e.g. "-n"
        long_ = opt.get("long", "")   # e.g. "--name"

        # 检查是否出现在测试文件中（简单字符串匹配）
        used = (
            (short and re.search(rf'(?<!\w){re.escape(short)}(?:\s|=|")', all_sh))
            or (long_ and re.search(rf'(?<!\w){re.escape(long_)}(?:\s|=|")', all_sh))
        )
        if not used:
            uncovered.append({
                "flag": short,
                "long": long_,
                "desc": opt.get("desc", ""),
                "arg": opt.get("arg"),
            })

    return uncovered


def collect_cli_coverage(
    iface: InterfaceInfo,
    test_files: list[dict],
    test_dir: str,
) -> dict:
    """CLI 覆盖率收集入口（与 Runner.run_with_coverage 对称）。

    读取 .sh 测试文件内容，计算选项覆盖率。

    Args:
        iface: CLI 接口信息
        test_files: 该接口的测试文件列表
        test_dir: 测试文件目录

    Returns:
        {
            "coverage_gaps": [...],     # 未覆盖选项列表
            "coverage_summary": {...},  # 覆盖率汇总
        }
    """
    import os

    sh_contents: list[str] = []
    for tf in test_files:
        if tf.get("type") != "sh":
            continue
        path = os.path.join(test_dir, tf["filename"])
        try:
            with open(path, encoding="utf-8") as f:
                sh_contents.append(f.read())
        except OSError:
            pass

    coverage_gaps = compute_cli_option_coverage(iface, sh_contents)
    total_opts = len(iface.options or [])

    return {
        "coverage_gaps": coverage_gaps,
        "coverage_summary": {
            "total_options": total_opts,
            "covered_options": total_opts - len(coverage_gaps),
        },
    }
