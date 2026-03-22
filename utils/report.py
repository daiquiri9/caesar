"""报告生成模块

生成接口覆盖率报告和测试执行结果报告。
"""

import json
import logging
import os
from datetime import datetime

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
    fun_count = sum(1 for f in test_files if "_fun." in f)
    abn_count = sum(1 for f in test_files if "_abn." in f)
    sec_count = sum(1 for f in test_files if "_sec." in f)

    # 检查每个接口是否有对应用例
    covered = []
    uncovered = []

    for iface in interface_list:
        iface_name = iface.get("name", "unknown")
        # 简单检查：用例名称中是否包含接口相关关键词
        has_fun = any("_fun." in f for f in test_files)
        has_abn = any("_abn." in f for f in test_files)
        has_sec = any("_sec." in f for f in test_files)

        if has_fun and has_abn and has_sec:
            covered.append(iface_name)
        else:
            missing = []
            if not has_fun:
                missing.append("fun")
            if not has_abn:
                missing.append("abn")
            if not has_sec:
                missing.append("sec")
            uncovered.append({"name": iface_name, "missing": missing})

    report = {
        "timestamp": datetime.now().isoformat(),
        "total_interfaces": total,
        "test_cases": {
            "fun": fun_count,
            "abn": abn_count,
            "sec": sec_count,
            "total": fun_count + abn_count + sec_count,
        },
        "coverage": {
            "covered": len(covered),
            "uncovered": len(uncovered),
            "rate": f"{len(covered) / total * 100:.1f}%" if total > 0 else "N/A",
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
                "error": (r.get("stderr", "") or r.get("stdout", ""))[:500],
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


def format_report_text(coverage: dict, run_report: dict = None) -> str:
    """将报告格式化为可读文本

    Args:
        coverage: 覆盖率报告
        run_report: 执行报告（可选）

    Returns:
        格式化的报告文本
    """
    lines = []
    lines.append("=" * 60)
    lines.append("  ctest-gen 测试报告")
    lines.append("=" * 60)
    lines.append("")

    # 覆盖率
    tc = coverage.get("test_cases", {})
    cv = coverage.get("coverage", {})
    lines.append(f"接口总数:   {coverage.get('total_interfaces', 0)}")
    lines.append(f"fun 用例:   {tc.get('fun', 0)}")
    lines.append(f"abn 用例:   {tc.get('abn', 0)}")
    lines.append(f"sec 用例:   {tc.get('sec', 0)}")
    lines.append(f"用例总数:   {tc.get('total', 0)}")
    lines.append(f"覆盖率:     {cv.get('rate', 'N/A')}")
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

    lines.append("")
    lines.append("=" * 60)
    return "\n".join(lines)


def save_report(report_data: dict, output_path: str):
    """保存 JSON 报告"""
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(report_data, f, ensure_ascii=False, indent=2)
    logger.info(f"报告已保存: {output_path}")
