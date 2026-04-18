"""主控制器（Orchestrator）

调度 4 个 Agent 的循环协作：
  analyzer(一次) → [designer → reviewer → runner]（循环直到全部通过或达到最大轮次）

管理状态和日志。
"""

import json
import logging
import os
import re
from datetime import datetime
from logging.handlers import RotatingFileHandler

from agents.analyzer import AnalyzerAgent
from agents.designer import DesignerAgent
from agents.reviewer import ReviewerAgent
from agents.runner import RunnerAgent
from auto_fixer import auto_fix_test_dir
from constants import (
    INTERFACE_TYPE_CLI,
    PHASE_COMPLETED,
    PHASE_RUNNER_ERROR,
    PHASE_RUNNER_FAILED,
    sanitize_name,
)
from coverage import compute_cli_option_coverage
from knowledge import (
    extract_knowledge,
    load_knowledge,
    merge_knowledge,
    save_knowledge,
)
from llm_client import LLMClient
from models import InterfaceCatalog, InterfaceInfo
from utils.report import (
    format_report_text,
    generate_coverage_report,
    generate_run_report,
    save_report,
)

logger = logging.getLogger(__name__)


class Orchestrator:
    """Agent 循环调度器"""

    def __init__(self, project_path: str, config: dict,
                 reuse_container: bool = False,
                 coverage_enabled: bool = False,
                 clean: bool = False):
        self.project_path = os.path.abspath(project_path)
        self.project_name = os.path.basename(self.project_path)
        self.config = config
        self.max_rounds = config.get("runner", {}).get("max_rounds", 20)
        self.coverage_enabled = coverage_enabled

        # 输出目录: 在项目同级创建 [proj]_test/
        parent_dir = os.path.dirname(self.project_path)
        self.output_dir = os.path.join(parent_dir, f"{self.project_name}_test")

        # 状态文件
        self.state_file = os.path.join(self.output_dir, "state.json")

        # --clean: 备份并清除旧状态，从头开始
        if clean and os.path.isfile(self.state_file):
            import shutil
            bak = self.state_file + ".bak"
            shutil.copy2(self.state_file, bak)
            os.remove(self.state_file)
            # 同时删除 .bak，避免 _load_state 自动恢复把 --clean 抵消
            if os.path.isfile(bak):
                os.remove(bak)
            logger.info("--clean: 已备份 state.json → .bak 并清除，从头开始")

        # 初始化 LLM 客户端
        self.llm = LLMClient(config)

        # 初始化 Agents
        # prompts 目录在 ctest 工具自身目录下
        tool_dir = os.path.dirname(os.path.abspath(__file__))
        prompts_dir = os.path.join(tool_dir, "prompts")
        dockerfile_path = os.path.join(tool_dir, "Dockerfile.oetest")

        self.analyzer = AnalyzerAgent(self.llm, prompts_dir)
        concurrency = config.get("designer", {}).get("concurrency", 1)
        self.designer = DesignerAgent(self.llm, prompts_dir, concurrency=concurrency)
        self.reviewer = ReviewerAgent(self.llm, prompts_dir)
        self.runner = RunnerAgent(self.llm, prompts_dir, config, dockerfile_path,
                                  reuse_container=reuse_container)

        # 项目级日志: 所有 pipeline 输出写到 {output_dir}/caesar_{project}.log
        self._setup_project_log()

    def _setup_project_log(self):
        """为当前项目添加独立日志文件（不影响全局日志）"""
        os.makedirs(self.output_dir, exist_ok=True)
        log_path = os.path.join(self.output_dir, f"caesar_{self.project_name}.log")
        handler = RotatingFileHandler(
            log_path, maxBytes=10 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        ))
        # 挂到根 logger，捕获所有子模块日志
        logging.getLogger().addHandler(handler)
        logger.info(f"项目日志: {log_path}")

    # 每接口最大修复轮次
    MAX_FIX_PER_INTERFACE = 3
    # 全量验证失败后最多回环修复次数
    MAX_FINAL_RETRIES = 2

    def run(self) -> bool:
        """执行完整的测试生成流程（逐接口闭环模式）

        流程:
            1. Analyzer（一次）
            2. 逐接口: Designer → AutoFix → Reviewer → Runner → 提取 knowledge
            3. 全量 Runner 验证
            4. 全量验证失败 → 失败接口回环修复（最多 MAX_FINAL_RETRIES 次）

        Returns:
            是否所有测试全部通过
        """
        logger.info("=" * 60)
        logger.info("Caesar 启动")
        logger.info(f"项目: {self.project_name}")
        logger.info(f"源码: {self.project_path}")
        logger.info(f"输出: {self.output_dir}")
        logger.info("=" * 60)

        os.makedirs(self.output_dir, exist_ok=True)

        # 尝试恢复状态
        state = self._load_state()
        catalog = self._restore_catalog(state)

        # === 阶段 1: Analyzer（仅执行一次）===
        if catalog is None:
            logger.info("")
            logger.info("=" * 40)
            logger.info("阶段 1: 接口分析 (Analyzer)")
            logger.info("=" * 40)

            catalog = self.analyzer.run(self.project_path, self.output_dir)

            if not catalog.interfaces:
                logger.error("未提取到任何接口，无法继续")
                return False

            logger.info(f"提取到 {len(catalog.interfaces)} 个接口")
            self._save_state({"interfaces": catalog.to_dict(), "current_round": 0})

        # 加载结构化分析数据（供 designer 精准上下文注入）
        structural = self._load_structural()

        # === 阶段 2 + 3: 逐接口闭环 → 全量验证（失败则回环修复）===
        completed = set(state.get("completed_interfaces", []))
        all_test_files = state.get("test_files", [])
        prev_failure_count = float("inf")

        for final_round in range(self.MAX_FINAL_RETRIES + 1):
            # --- 阶段 2: 逐接口闭环 ---
            total = len(catalog.interfaces)
            for idx, iface in enumerate(catalog.interfaces, 1):
                if iface.name in completed:
                    logger.info(f"[{idx}/{total}] 接口 {iface.name}: 已完成，跳过")
                    continue

                # 自带测试已覆盖 → 跳过生成
                existing_cov = iface.existing_coverage
                if existing_cov and existing_cov.get("call_count", 0) >= 2:
                    cov_files = existing_cov.get("test_files", [])
                    logger.info(
                        f"[{idx}/{total}] 接口 {iface.name}: "
                        f"自带测试已覆盖 ({existing_cov['call_count']} 次调用, "
                        f"{len(cov_files)} 个文件)，跳过"
                    )
                    completed.add(iface.name)
                    continue

                logger.info("")
                logger.info("=" * 40)
                logger.info(f"[{idx}/{total}] 接口: {iface.name}")
                logger.info("=" * 40)

                # 从 state 中提取该接口的已有 feedback（全量验证失败时保存的）
                saved_feedback = [
                    f for f in state.get("feedback", [])
                    if f.get("filename", "").startswith(
                        f"test_{sanitize_name(iface.name)}_"
                    )
                ]

                passed = self._process_one_interface(
                    iface, catalog, structural, all_test_files,
                    prior_feedback=saved_feedback,
                    is_retry=(final_round > 0),
                )

                if passed:
                    completed.add(iface.name)
                else:
                    logger.warning(f"接口 {iface.name} 未通过，继续下一个")
                    completed.add(iface.name)  # 标记为已处理，避免死循环

                # 保存进度
                self._save_state({
                    "interfaces": catalog.to_dict(),
                    "current_round": 0,
                    "phase": "per_interface",
                    "completed_interfaces": list(completed),
                    "test_files": all_test_files,
                })

            # --- 阶段 3: 全量 Runner 验证 ---
            logger.info("")
            logger.info("=" * 60)
            logger.info(f"阶段 3: 全量 Runner 验证 (第 {final_round + 1} 次)")
            logger.info("=" * 60)

            try:
                auto_fix_test_dir(self.output_dir)
                run_result = self.runner.run(self.output_dir, all_test_files, project_path=self.project_path)
            except RuntimeError as e:
                logger.error(f"Runner 执行失败: {e}")
                self._save_state({
                    "interfaces": catalog.to_dict(),
                    "phase": PHASE_RUNNER_ERROR,
                    "completed_interfaces": list(completed),
                    "test_files": all_test_files,
                    "feedback": [{"type": "infra_error", "detail": str(e)}],
                })
                raise

            if run_result["status"] != "fail":
                break  # 全部通过，跳出循环

            failures = run_result.get("failures", [])
            logger.warning(
                f"全量验证: {run_result['failed']}/{run_result['total']} 个测试失败"
            )
            self._accumulate_knowledge(failures, "runner_final", final_round)

            # 从失败文件名反推接口名，将其从 completed 移除
            failed_interfaces = self._map_failures_to_interfaces(
                failures, catalog.interfaces
            )

            if failed_interfaces and final_round < self.MAX_FINAL_RETRIES:
                # M-5: 收敛检测——如果失败数不减少则提前退出
                current_failures = len(failures)
                if current_failures >= prev_failure_count:
                    logger.warning(
                        f"修复未收敛（{current_failures} >= {prev_failure_count}），"
                        f"提前退出"
                    )
                else:
                    prev_failure_count = current_failures
                    completed -= failed_interfaces
                    state["feedback"] = failures
                    logger.info(
                        f"全量验证失败，回环修复 {len(failed_interfaces)} 个接口: "
                        f"{failed_interfaces}"
                    )
                    continue  # 回到阶段 2 只修失败接口

            # 最后一轮仍有失败，保存并退出
            if failed_interfaces:
                logger.info(
                    f"以下接口将在下次运行时重新进入修复循环: {failed_interfaces}"
                )
                completed -= failed_interfaces

            self._run_all_coverage_supplements(catalog, all_test_files, structural, completed)
            self._generate_final_report(catalog, all_test_files, run_result)
            self._save_state({
                "interfaces": catalog.to_dict(),
                "phase": PHASE_RUNNER_FAILED,
                "completed_interfaces": list(completed),
                "test_files": all_test_files,
                "feedback": failures,
            })
            return False

        # === 全部通过 ===
        logger.info("")
        logger.info("=" * 60)
        logger.info("🎉 所有测试通过!")
        logger.info("=" * 60)

        self._run_all_coverage_supplements(catalog, all_test_files, structural, completed)
        self._generate_final_report(catalog, all_test_files, run_result)
        self._save_state({
            "interfaces": catalog.to_dict(),
            "phase": PHASE_COMPLETED,
            "completed_interfaces": list(completed),
            "test_files": all_test_files,
            "completed_at": datetime.now().isoformat(),
        })
        return True

    def _map_failures_to_interfaces(
        self, failures: list[dict], interface_list: list[InterfaceInfo]
    ) -> set[str]:
        """从失败的测试文件名反推接口名

        文件名格式: test_{sanitize_name}_{category}.NNN.c
        通过匹配 interface_list 中各接口的 sanitize_name 前缀来定位。

        排除「undefined reference to 接口名」的失败——
        这类错误说明函数在项目源码和系统库中都不存在，重跑修复也解决不了。
        """

        # 构建 sanitized_name → interface_name 映射（长名优先，保证最长前缀匹配）
        name_map: list[tuple[str, str]] = []
        for iface in interface_list:
            safe = sanitize_name(iface.name)
            name_map.append((safe, iface.name))
        name_map.sort(key=lambda x: len(x[0]), reverse=True)

        # 按接口分组失败
        iface_failures: dict[str, list[dict]] = {}
        for f in failures:
            filename = f.get("filename", "")
            stem = filename.removeprefix("test_")
            for safe, iname in name_map:
                if stem.startswith(f"{safe}_"):
                    iface_failures.setdefault(iname, []).append(f)
                    break

        # 过滤：如果接口的所有失败都是 "undefined reference to '接口名'"，
        # 说明函数在环境中不存在，标记为不可测，不重进修复循环
        undef_re = re.compile(r"undefined reference to [`'](\w+)'")
        failed_ifaces: set[str] = set()
        for iname, flist in iface_failures.items():
            all_undef = True
            for f in flist:
                error_text = f.get("error", "") + f.get("detail", "")
                refs = undef_re.findall(error_text)
                if not refs or iname not in refs:
                    all_undef = False
                    break
            if all_undef:
                logger.info(
                    f"接口 {iname} 的所有失败均为 undefined reference，"
                    f"函数在环境中不存在，标记为不可测"
                )
            else:
                failed_ifaces.add(iname)

        return failed_ifaces

    def _process_one_interface(
        self,
        interface: InterfaceInfo,
        catalog: InterfaceCatalog,
        structural: dict,
        all_test_files: list[dict],
        prior_feedback: list[dict] | None = None,
        is_retry: bool = False,
    ) -> bool:
        """处理单个接口的完整闭环: 生成 → 审查 → 执行 → 修复

        Args:
            prior_feedback: 全量验证失败时保存的错误反馈。
                有值时跳过初次生成，直接走修复循环。
            is_retry: 是否是全量验证失败后的回环重试。
                True 时跳过 LLM 审查（失败是编译/运行错误，不是语义问题）。

        Returns:
            该接口是否通过
        """
        iface_name = interface.name
        safe_name = sanitize_name(iface_name)

        # 检测已有测试文件
        existing_files = [
            tf for tf in all_test_files
            if tf["filename"].startswith(f"test_{safe_name}_")
        ]

        if existing_files and prior_feedback:
            # 已有文件 + 全量验证失败反馈 → 跳过生成，直接修复
            logger.info(
                f"检测到 {len(existing_files)} 个已有文件 + "
                f"{len(prior_feedback)} 条反馈，跳过生成直接修复"
            )
            self._fix_and_merge(
                catalog, structural, prior_feedback, all_test_files,
            )
        else:
            # 首次生成
            try:
                test_files = self.designer.generate_interface(
                    self.project_name, interface, self.output_dir,
                    structural=structural, project_path=self.project_path,
                )
            except Exception as e:
                logger.error(f"Designer 异常 ({iface_name}): {e}")
                return False
            self._merge_test_files(all_test_files, test_files)

        # --- AutoFix ---
        fixed = auto_fix_test_dir(self.output_dir)
        if fixed > 0:
            logger.info(f"Auto-Fix: 修复 {fixed} 个文件")

        # --- Review + Run 闭环 ---
        return self._review_run_loop(
            iface_name, interface, catalog, structural, all_test_files,
            skip_llm_review=is_retry,
        )

    def _review_run_loop(
        self,
        iface_name: str,
        interface: InterfaceInfo,
        catalog: InterfaceCatalog,
        structural: dict,
        all_test_files: list[dict],
        skip_llm_review: bool = False,
    ) -> bool:
        """Review → Run 闭环（最多 MAX_FIX_PER_INTERFACE 轮修复）"""
        is_first_gen = not skip_llm_review
        for fix_round in range(self.MAX_FIX_PER_INTERFACE + 1):
            # Review
            review = self.reviewer.review_interface(
                iface_name, interface, self.output_dir,
                is_first_gen=is_first_gen,
            )
            if review["status"] == "fail":
                issues = review.get("issues", [])
                logger.warning(f"审查发现 {len(issues)} 个问题 (修复轮 {fix_round + 1})")
                self._accumulate_knowledge(issues, "reviewer", fix_round)
                if fix_round < self.MAX_FIX_PER_INTERFACE:
                    self._fix_and_merge(
                        catalog, structural, issues, all_test_files,
                    )
                    is_first_gen = False
                    continue
                else:
                    logger.warning(f"接口 {iface_name} 审查修复次数耗尽")
                    return False

            # Review PASS → Run
            iface_test_files = [
                tf for tf in all_test_files
                if tf["filename"].startswith(f"test_{sanitize_name(iface_name)}_")
            ]
            if not iface_test_files:
                logger.warning(f"接口 {iface_name} 无可执行文件")
                return False

            try:
                run_result = self.runner.run(self.output_dir, iface_test_files, project_path=self.project_path)
            except RuntimeError as e:
                logger.error(f"Runner 异常 ({iface_name}): {e}")
                return False

            if run_result["status"] == "pass":
                logger.info(f"✅ 接口 {iface_name} 通过")
                # 覆盖率补充（--coverage 模式）
                if self.coverage_enabled:
                    self._run_coverage_supplement(
                        iface_name, interface, all_test_files, structural
                    )
                return True

            # Run failed → 提取知识 + 交回修复
            failures = run_result.get("failures", [])
            logger.warning(
                f"Runner: {run_result['failed']}/{run_result['total']} 失败 "
                f"(修复轮 {fix_round + 1})"
            )
            self._accumulate_knowledge(failures, "runner", fix_round)

            if fix_round < self.MAX_FIX_PER_INTERFACE:
                self._fix_and_merge(
                    catalog, structural, failures, all_test_files,
                )
                is_first_gen = False
            else:
                logger.warning(f"接口 {iface_name} 运行修复次数耗尽")
                return False

        return False

    def _fix_and_merge(
        self,
        catalog: InterfaceCatalog,
        structural: dict,
        feedback: list[dict],
        all_test_files: list[dict],
    ) -> None:
        """调用 Designer 修复并合并结果到 all_test_files（含 auto_fix）"""
        fix_files = self.designer.fix(
            catalog, self.output_dir, feedback=feedback,
            structural=structural, project_path=self.project_path,
        )
        self._merge_test_files(all_test_files, fix_files)
        auto_fix_test_dir(self.output_dir)

    @staticmethod
    def _merge_test_files(all_files: list[dict], new_files: list[dict]):
        """合并新文件到全局列表（去重，更新已有）"""
        existing = {f["filename"]: i for i, f in enumerate(all_files)}
        for tf in new_files:
            name = tf["filename"]
            if name in existing:
                all_files[existing[name]] = tf
            else:
                all_files.append(tf)
                existing[name] = len(all_files) - 1


    def _accumulate_knowledge(
        self, issues: list[dict], source: str, round_num: int
    ):
        """从 issues 中提取知识条目并持久化"""
        new_entries = extract_knowledge(issues, source, round_num)
        if not new_entries:
            return
        existing = load_knowledge(self.output_dir)
        merged = merge_knowledge(existing, new_entries)
        save_knowledge(self.output_dir, merged)
        logger.info(
            f"[Knowledge] 从 {source} 提取 {len(new_entries)} 条新知识"
            f"（总计 {len(merged)} 条）"
        )

    def _generate_final_report(
        self, catalog: InterfaceCatalog, test_files: list[dict], run_result: dict | None
    ):
        """生成最终报告"""
        test_filenames = [f["filename"] for f in test_files]

        coverage = generate_coverage_report(catalog.to_dict(), test_filenames)
        run_report = generate_run_report(run_result.get("results", [])) if run_result else None

        report_text = format_report_text(coverage, run_report)
        logger.info(f"\n{report_text}")

        # 保存报告
        final_report = {"coverage": coverage, "run": run_report}
        save_report(final_report, os.path.join(self.output_dir, "final_report.json"))

        # 保存文本报告
        report_text_path = os.path.join(self.output_dir, "final_report.txt")
        with open(report_text_path, "w", encoding="utf-8") as f:
            f.write(report_text)
        logger.info(f"最终报告已保存: {report_text_path}")

    def _load_state(self) -> dict:
        """加载上次运行状态（支持断点续跑）

        优先加载 state.json，如果不存在则尝试从 state.json.bak 恢复。
        """
        target = self.state_file
        bak = self.state_file + ".bak"

        if not os.path.isfile(target) and os.path.isfile(bak):
            logger.warning("state.json 不存在，从 .bak 自动恢复")
            import shutil
            shutil.copy2(bak, target)

        if os.path.isfile(target):
            try:
                with open(target, encoding="utf-8") as f:
                    state = json.load(f)
                logger.info(
                    f"恢复上次状态: 第 {state.get('current_round', 0)} 轮, "
                    f"阶段: {state.get('phase', 'unknown')}"
                )
                return state
            except Exception as e:
                logger.warning(f"状态文件加载失败，将从头开始: {e}")
        return {}

    @staticmethod
    def _restore_catalog(state: dict) -> InterfaceCatalog | None:
        """从 state dict 还原 InterfaceCatalog（断点续跑兼容）"""
        raw = state.get("interfaces")
        if raw is None:
            return None
        return InterfaceCatalog.from_dict(raw)

    def _save_state(self, state: dict):
        """保存当前运行状态（原子写入 + 自动备份）

        写入前自动将现有 state.json 备份为 state.json.bak，
        防止误删或损坏时无法恢复。
        """
        os.makedirs(os.path.dirname(self.state_file) or ".", exist_ok=True)
        # 备份上一份 state（覆盖旧 .bak）
        if os.path.isfile(self.state_file):
            bak_path = self.state_file + ".bak"
            try:
                import shutil
                shutil.copy2(self.state_file, bak_path)
            except OSError:
                pass  # 备份失败不影响主流程
        # 原子写入：先写临时文件再 rename，防止中途 kill 导致损坏
        tmp_path = self.state_file + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.state_file)

    def _run_all_coverage_supplements(
        self,
        catalog: InterfaceCatalog,
        all_test_files: list[dict],
        structural: dict,
        completed: set[str] | None = None,
    ) -> None:
        """覆盖率补充阶段：对所有有通过测试的接口采集覆盖率并补充用例"""
        if not self.coverage_enabled:
            return

        logger.info("")
        logger.info("=" * 40)
        logger.info("阶段 4: 覆盖率补充")
        logger.info("=" * 40)

        for iface in catalog.interfaces:
            safe_name = sanitize_name(iface.name)
            has_passed_tests = any(
                tf["filename"].startswith(f"test_{safe_name}_")
                for tf in all_test_files
            )
            if not has_passed_tests:
                continue
            try:
                self._run_coverage_supplement(
                    iface.name, iface, all_test_files, structural
                )
            except Exception as e:
                logger.warning(f"[Coverage] {iface.name} 覆盖率补充异常: {e}")

        # M-4: 覆盖率阶段后保存 state（补充用例可能改了 all_test_files）
        self._save_state({
            "interfaces": catalog.to_dict(),
            "phase": "coverage_done",
            "completed_interfaces": list(completed) if completed else [],
            "test_files": all_test_files,
        })

    def _load_structural(self) -> dict:
        """加载 tree-sitter 结构化分析数据（供 context_builder 精准上下文注入）"""
        structural_path = os.path.join(self.output_dir, "structural_analysis.json")
        if os.path.isfile(structural_path):
            try:
                with open(structural_path, encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"加载结构化分析数据失败: {e}")
        return {}

    def _run_coverage_supplement(
        self,
        iface_name: str,
        interface: InterfaceInfo,
        all_test_files: list[dict],
        structural: dict,
    ) -> None:
        """覆盖率分析 + 用例补充（--coverage 模式专用）。

        API 接口：用 llvm-cov 收集函数/分支覆盖率
        CLI 接口：计算选项覆盖率
        有 gaps 时调用 Designer.supplement 生成补充用例并执行验证。
        """
        safe_name = sanitize_name(iface_name)
        iface_test_files = [
            tf for tf in all_test_files
            if tf["filename"].startswith(f"test_{safe_name}_")
        ]
        is_cli = interface.type == INTERFACE_TYPE_CLI

        coverage_gaps: list[dict] = []
        coverage_summary: dict = {}

        if is_cli:
            # CLI：选项覆盖率（静态分析 .sh 文件内容）
            sh_files = [
                tf for tf in iface_test_files if tf.get("type") == "sh"
            ]
            sh_contents = []
            for tf in sh_files:
                path = os.path.join(self.output_dir, tf["filename"])
                try:
                    with open(path, encoding="utf-8") as f:
                        sh_contents.append(f.read())
                except OSError:
                    pass
            coverage_gaps = compute_cli_option_coverage(interface, sh_contents)

            total_opts = len(interface.options or [])
            coverage_summary = {
                "total_options": total_opts,
                "covered_options": total_opts - len(coverage_gaps),
            }

            if coverage_gaps:
                logger.info(
                    f"[Coverage] CLI {iface_name}: "
                    f"{len(coverage_gaps)} 个未覆盖选项: "
                    f"{[g.get('flag') or g.get('long') for g in coverage_gaps]}"
                )
        else:
            # API：llvm-cov 分支覆盖率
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

        self._merge_test_files(all_test_files, new_files)
        auto_fix_test_dir(self.output_dir)

        # H-2: 移除验证失败的补充文件（避免拖累后续全量验证通过率）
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

            # 清理失败文件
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
