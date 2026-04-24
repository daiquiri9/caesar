"""覆盖率管理模块

封装覆盖率补充阶段的编排逻辑：
  - 遍历接口决定是否需要补充
  - 调度 Runner + Designer 生成/验证补充用例
  - 清理失败文件

从 orchestrator.py 拆分出来，职责单一化。
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING

from auto_fixer import auto_fix_test_dir
from constants import INTERFACE_TYPE_CLI, sanitize_name
from coverage import collect_cli_coverage

if TYPE_CHECKING:
    from agents.designer import DesignerAgent
    from agents.runner import RunnerAgent
    from models import InterfaceCatalog, InterfaceInfo

logger = logging.getLogger(__name__)


class CoverageManager:
    """覆盖率补充阶段的编排器

    职责：
      - 遍历接口，决定是否需要覆盖率补充
      - CLI → collect_cli_coverage, API → Runner.run_with_coverage
      - 调用 Designer.supplement 生成补充用例
      - 验证补充用例，清理失败文件
    """

    def __init__(
        self,
        output_dir: str,
        designer: DesignerAgent,
        runner: RunnerAgent,
        project_path: str,
    ):
        self.output_dir = output_dir
        self.designer = designer
        self.runner = runner
        self.project_path = project_path

    def run_all(
        self,
        catalog: InterfaceCatalog,
        all_test_files: list[dict],
        structural: dict,
        groups: list | None = None,
    ) -> None:
        """覆盖率补充阶段：对所有有通过测试的接口采集覆盖率并补充用例"""
        logger.info("")
        logger.info("=" * 40)
        logger.info("阶段 4: 覆盖率补充")
        logger.info("=" * 40)

        # 构建接口→组名映射
        iface_to_group: dict[str, str] = {}
        if groups:
            for g in groups:
                for iface in g.interfaces:
                    iface_to_group[iface.name] = g.name

        for iface in catalog.interfaces:
            safe_name = sanitize_name(iface.name)
            group_name = iface_to_group.get(iface.name)
            group_safe = sanitize_name(group_name) if group_name else None

            # 检查是否有已通过的测试（组级或接口级）
            has_passed_tests = any(
                tf["filename"].startswith(f"test_{safe_name}_") or
                (group_safe and tf["filename"].startswith(f"test_{group_safe}_"))
                for tf in all_test_files
            )
            if not has_passed_tests:
                continue
            try:
                self.run_one(
                    iface.name, iface, all_test_files, structural,
                    group_name=group_name,
                )
            except Exception as e:
                logger.warning(f"[Coverage] {iface.name} 覆盖率补充异常: {e}")

    def run_one(
        self,
        iface_name: str,
        interface: InterfaceInfo,
        all_test_files: list[dict],
        structural: dict,
        group_name: str | None = None,
    ) -> None:
        """单个接口的覆盖率分析 + 用例补充。

        API 接口：用 llvm-cov 收集函数/分支覆盖率
        CLI 接口：计算选项覆盖率
        有 gaps 时调用 Designer.supplement 生成补充用例并执行验证。
        """
        safe_name = sanitize_name(iface_name)
        group_safe = sanitize_name(group_name) if group_name else None

        # 扩展搜索范围：组级文件 + 接口级文件
        iface_test_files = []
        for tf in all_test_files:
            fn = tf["filename"]
            if fn.startswith(f"test_{safe_name}_"):
                iface_test_files.append(tf)
            elif group_safe and fn.startswith(f"test_{group_safe}_"):
                iface_test_files.append(tf)

        if group_safe and group_safe != safe_name:
            logger.info(
                f"[Coverage] API {iface_name}: "
                f"从组 {group_name} 借用 {len(iface_test_files)} 个测试文件"
            )

        is_cli = interface.type == INTERFACE_TYPE_CLI

        coverage_gaps: list[dict] = []
        coverage_summary: dict = {}

        if is_cli:
            cov_result = collect_cli_coverage(
                interface, iface_test_files, self.output_dir
            )
            coverage_gaps = cov_result["coverage_gaps"]
            coverage_summary = cov_result["coverage_summary"]

            if coverage_gaps:
                logger.info(
                    f"[Coverage] CLI {iface_name}: "
                    f"{len(coverage_gaps)} 个未覆盖选项: "
                    f"{[g.get('flag') or g.get('long') for g in coverage_gaps]}"
                )
        else:
            c_files = [tf for tf in iface_test_files if tf.get("type") == "c"]
            if not c_files:
                return
            try:
                cov_result = self.runner.run_with_coverage(
                    self.output_dir, c_files,
                    iface=interface, structural=structural,
                    project_path=self.project_path,
                )
                coverage_gaps = cov_result.get("coverage_gaps", [])
                coverage_summary = cov_result.get("coverage_summary", {})

                if cov_result.get("no_data"):
                    logger.warning(
                        f"[Coverage] API {iface_name}: "
                        "覆盖率数据不可用（lcov 未生成），跳过补充"
                    )
                    return

                if coverage_gaps:
                    logger.info(
                        f"[Coverage] API {iface_name}: "
                        f"{len(coverage_gaps)} 个未覆盖分支/行"
                    )
            except Exception as e:
                logger.warning(f"[Coverage] 覆盖率收集失败 ({iface_name}): {e}")
                return

        if not coverage_gaps:
            logger.info(f"[Coverage] {iface_name}: 覆盖率已满足，无需补充")
            return

        # 补充用例
        try:
            new_files = self.designer.supplement(
                iface=interface,
                output_dir=self.output_dir,
                coverage_gaps=coverage_gaps,
                coverage_summary=coverage_summary or None,
                existing_test_files=iface_test_files,
                structural=structural,
                project_path=self.project_path,
            )
        except Exception as e:
            logger.warning(f"[Coverage] 补充用例生成失败 ({iface_name}): {e}")
            return

        if not new_files:
            return

        merge_test_files(all_test_files, new_files)
        auto_fix_test_dir(self.output_dir)

        # H-2: 移除验证失败的补充文件
        self._verify_and_cleanup(new_files, all_test_files)

    def _verify_and_cleanup(
        self,
        new_files: list[dict],
        all_test_files: list[dict],
    ) -> None:
        """验证补充用例，清理失败文件（避免拖累后续全量验证通过率）"""
        try:
            run_result = self.runner.run(
                self.output_dir, new_files,
                project_path=self.project_path,
            )
            passed = run_result.get("passed", 0)
            total = run_result.get("total", 0)
            logger.info(
                f"[Coverage] 补充用例验证: {passed}/{total} 通过"
            )

            failed_names = set()
            for f in run_result.get("failures", []):
                fname = f.get("filename", "")
                if fname:
                    failed_names.add(fname)
            if failed_names:
                for fname in failed_names:
                    fpath = os.path.join(self.output_dir, fname)
                    if os.path.isfile(fpath):
                        os.remove(fpath)
                all_test_files[:] = [
                    tf for tf in all_test_files
                    if tf["filename"] not in failed_names
                ]
                logger.info(
                    f"[Coverage] 清理 {len(failed_names)} 个失败补充文件"
                )
        except Exception as e:
            logger.warning(f"[Coverage] 补充用例验证失败: {e}")


def merge_test_files(all_files: list[dict], new_files: list[dict]):
    """合并新文件到全局列表（去重，更新已有）"""
    existing = {f["filename"]: i for i, f in enumerate(all_files)}
    for tf in new_files:
        name = tf["filename"]
        if name in existing:
            all_files[existing[name]] = tf
        else:
            all_files.append(tf)
            existing[name] = len(all_files) - 1
