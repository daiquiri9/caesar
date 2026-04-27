"""报告生成模块

生成接口覆盖率报告和测试执行结果报告。
"""

import json
import logging
import os
from datetime import datetime

from constants import (
    ACTIVE_CATEGORIES,
    INTERFACE_TYPE_API,
    INTERFACE_TYPE_CLI,
    TEST_CATEGORIES,
    make_test_prefix,
    sanitize_name,
)

logger = logging.getLogger(__name__)


def generate_coverage_report(interfaces: dict, test_files: list[str]) -> dict:
    """生成接口覆盖率报告

    Args:
        interfaces: 接口清单 (interfaces.json 的内容)
        test_files: 测试文件名列表

    Returns:
        覆盖率报告 dict
    """
    interface_list = interfaces.get("interfaces", [])
    total = len(interface_list)

    # 统计各类型用例数量
    cat_counts = {}
    for cat in ACTIVE_CATEGORIES:
        cat_counts[cat] = sum(1 for f in test_files if f"_{cat}." in f)

    # 按接口检查覆盖率
    covered_by_caesar = []   # Caesar 生成的测试覆盖
    covered_by_project = []  # 项目自带测试覆盖（跳过生成的）
    uncovered = []

    for iface in interface_list:
        iface_name = iface.get("name", "unknown")
        safe_name = sanitize_name(iface_name)

        iface_type = iface.get("type", "")
        has_cats = {
            cat: any(f"{make_test_prefix(safe_name, cat, iface_type)}." in f for f in test_files)
            for cat in ACTIVE_CATEGORIES
        }

        if all(has_cats.values()):
            covered_by_caesar.append(iface_name)
        else:
            # 检查是否被项目自带测试覆盖
            existing_cov = iface.get("existing_coverage")
            if existing_cov and existing_cov.get("call_count", 0) >= 2:
                covered_by_project.append(iface_name)
            else:
                missing = [cat for cat, has in has_cats.items() if not has]
                uncovered.append({"name": iface_name, "missing": missing})

    total_covered = len(covered_by_caesar) + len(covered_by_project)

    # 统计代码覆盖率及 CLI 选项覆盖率
    cli_options_total = 0
    cli_options_covered = 0

    for iface in interface_list:
        summary = iface.get("coverage_summary")
        if summary:
            if iface.get("type") == INTERFACE_TYPE_CLI:
                cli_options_total += summary.get("total_options", 0)
                cli_options_covered += summary.get("covered_options", 0)

    # 按接口类型统计
    api_total = sum(1 for i in interface_list if i.get("type", INTERFACE_TYPE_API) == INTERFACE_TYPE_API)
    cli_total = sum(1 for i in interface_list if i.get("type") == INTERFACE_TYPE_CLI)

    report = {
        "timestamp": datetime.now().isoformat(),
        "total_interfaces": total,
        "interface_types": {
            "api": api_total,
            "cli": cli_total,
        },
        "test_cases": {
            **cat_counts,
            "total": sum(cat_counts.values()),
        },
        "coverage": {
            "covered": total_covered,
            "covered_by_caesar": len(covered_by_caesar),
            "covered_by_project": len(covered_by_project),
            "uncovered": len(uncovered),
            "rate": f"{total_covered / total * 100:.1f}%" if total > 0 else "N/A",
            "cli_options_total": cli_options_total,
            "cli_options_covered": cli_options_covered,
            "cli_options_rate": f"{cli_options_covered / cli_options_total * 100:.1f}%" if cli_options_total > 0 else "N/A",
        },
        "uncovered_details": uncovered,
    }

    return report


def generate_run_report(results: list[dict]) -> dict:
    """生成测试执行报告

    Args:
        results: docker_manager.run_tests 返回的结果列表

    Returns:
        执行报告 dict
    """
    total = len(results)
    passed = sum(1 for r in results if r.get("success", False))
    failed = total - passed

    failures = []
    for r in results:
        if not r.get("success", False):
            failures.append({
                "filename": r.get("filename", "unknown"),
                "phase": r.get("phase", "unknown"),
                "exit_code": r.get("exit_code", -1),
                "error": r.get("stderr", "") or r.get("stdout", ""),
            })

    report = {
        "timestamp": datetime.now().isoformat(),
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": f"{passed / total * 100:.1f}%" if total > 0 else "N/A",
        "failures": failures,
    }

    return report


def generate_run_report_from_summary(run_result: dict) -> dict:
    """从 Runner 的返回 dict 生成执行报告

    Args:
        run_result: Runner.run() 返回值（含 total/passed/failed/failures）

    Returns:
        执行报告 dict（与 generate_run_report 同格式）
    """
    total = run_result.get("total", 0)
    passed = run_result.get("passed", 0)
    failed = run_result.get("failed", 0)

    return {
        "timestamp": datetime.now().isoformat(),
        "total": total,
        "passed": passed,
        "failed": failed,
        "pass_rate": f"{passed / total * 100:.1f}%" if total > 0 else "N/A",
        "failures": run_result.get("failures", []),
        "untestable_dropped": run_result.get("untestable_dropped", []),
    }


def format_report_text(coverage: dict, run_report: dict | None = None) -> str:
    """将报告格式化为可读文本

    Args:
        coverage: 覆盖率报告
        run_report: 执行报告（可选）

    Returns:
        格式化的报告文本
    """
    lines = []
    lines.append("=" * 60)
    lines.append("  Caesar 测试报告")
    lines.append("=" * 60)
    lines.append("")

    # API 接口覆盖率
    tc = coverage.get("test_cases", {})
    cv = coverage.get("coverage", {})
    total_ifaces = coverage.get('total_interfaces', 0)
    by_caesar = cv.get('covered_by_caesar', cv.get('covered', 0))
    by_project = cv.get('covered_by_project', 0)

    lines.append(f"API 接口总数:     {total_ifaces}")
    for cat_key, cat_label in TEST_CATEGORIES.items():
        lines.append(f"  {cat_key} 用例:       {tc.get(cat_key, 0)}  ({cat_label})")
    lines.append(f"  用例总数:       {tc.get('total', 0)}")
    lines.append(f"API 接口用例生成: {cv.get('rate', 'N/A')}  "
                 f"(Caesar {by_caesar} + 项目自带 {by_project})")

    if cv.get("cli_options_total", 0) > 0:
        lines.append(f"CLI 选项测试覆盖: {cv.get('cli_options_rate', 'N/A')}  "
                     f"({cv.get('cli_options_covered', 0)}/{cv.get('cli_options_total', 0)})")

    lines.append("")

    if run_report:
        lines.append("-" * 40)
        lines.append(f"执行总数:   {run_report.get('total', 0)}")
        lines.append(f"通过:       {run_report.get('passed', 0)}")
        lines.append(f"失败:       {run_report.get('failed', 0)}")
        lines.append(f"通过率:     {run_report.get('pass_rate', 'N/A')}")

        failures = run_report.get("failures", [])
        if failures:
            lines.append("")
            lines.append("失败用例:")
            for f in failures:
                lines.append(f"  ✗ {f['filename']} [{f['phase']}] exit={f['exit_code']}")
                if f.get("error"):
                    for err_line in f["error"].split("\n")[:3]:
                        lines.append(f"      {err_line}")

        untestable = run_report.get("untestable_dropped", [])
        if untestable:
            lines.append("")
            lines.append("=" * 40)
            lines.append(f"⚠️  放弃测试项 (不可测,需人工确认): {len(untestable)} 个")
            for u in untestable:
                file_name = u.get("filename", "unknown")
                phase = u.get("phase", "unknown")
                err_head = (u.get("error") or "未知错误").split('\n')[0][:80]
                lines.append(f"  - {file_name} [{phase}]")
                lines.append(f"    放弃原因: {err_head}")

    lines.append("")
    lines.append("=" * 60)
    return "\n".join(lines)


def save_report(report_data: dict, output_path: str):
    """保存 JSON 报告"""
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report_data, f, ensure_ascii=False, indent=2)
    logger.info(f"报告已保存: {output_path}")
