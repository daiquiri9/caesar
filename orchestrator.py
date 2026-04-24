"""主控制器（Orchestrator）

调度 4 个 Agent 的循环协作：
  analyzer(一次) → [designer → reviewer → runner]（循环直到全部通过或达到最大轮次）

管理状态和日志。
"""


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
    PHASE_COMPLETED,
    PHASE_RUNNER_ERROR,
    PHASE_RUNNER_FAILED,
    sanitize_name,
)
from grouper import group_interfaces
from knowledge import (
    extract_knowledge,
    load_knowledge,
    merge_knowledge,
    save_knowledge,
)
from llm_client import LLMClient
from models import InterfaceCatalog, InterfaceGroup, InterfaceInfo
from utils.coverage_manager import CoverageManager, merge_test_files
from utils.report import (
    format_report_text,
    generate_coverage_report,
    generate_run_report_from_summary,
    save_report,
)
from utils.state import StatePersister

logger = logging.getLogger(__name__)


class Orchestrator:
    """Agent 循环调度器"""

    def __init__(self, project_path: str, config: dict,
                 reuse_container: bool = False,
                 coverage_enabled: bool = False,
                 clean: bool = False,
                 llm_backend: str = "api"):
        self.project_path = os.path.abspath(project_path)
        self.project_name = os.path.basename(self.project_path)
        self.config = config
        self.max_rounds = config.get("runner", {}).get("max_rounds", 20)
        self.coverage_enabled = coverage_enabled

        # 输出目录: 在项目同级创建 [proj]_test/
        parent_dir = os.path.dirname(self.project_path)
        self.output_dir = os.path.join(parent_dir, f"{self.project_name}_test")

        # 状态持久化
        self.state = StatePersister(self.output_dir, clean=clean)

        # 初始化 LLM 客户端
        if llm_backend == "claude-cli":
            from llm_claude import ClaudeCLIClient
            self.llm = ClaudeCLIClient()
            logger.info("LLM 后端: claude-cli (subprocess)")
        elif llm_backend == "claude-sdk":
            from llm_claude import ClaudeAgentSDKClient
            self.llm = ClaudeAgentSDKClient()
            logger.info("LLM 后端: claude-agent-sdk (native)")
        else:
            self.llm = LLMClient(config)
            logger.info("LLM 后端: API (config.yaml)")

        # 初始化 Agents
        # prompts 目录在 ctest 工具自身目录下
        tool_dir = os.path.dirname(os.path.abspath(__file__))
        prompts_dir = os.path.join(tool_dir, "prompts")
        self.prompts_dir = prompts_dir
        dockerfile_path = os.path.join(tool_dir, "Dockerfile.oetest")

        self.analyzer = AnalyzerAgent(self.llm, prompts_dir)
        concurrency = config.get("designer", {}).get("concurrency", 1)
        self.designer = DesignerAgent(self.llm, prompts_dir, concurrency=concurrency)
        self.reviewer = ReviewerAgent(self.llm, prompts_dir)
        self.runner = RunnerAgent(self.llm, prompts_dir, config, dockerfile_path,
                                  reuse_container=reuse_container)

        # 覆盖率管理器
        self.coverage_mgr = CoverageManager(
            output_dir=self.output_dir,
            designer=self.designer,
            runner=self.runner,
            project_path=self.project_path,
        )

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
    # 单个接口的最大 LLM 修复轮数 (5轮保证必然触发Pigeonhole重复错误以启动自动删除)
    MAX_FIX_PER_INTERFACE = 5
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
        state = self.state.load()

        # === 阶段 0: 准备源码（仅 coverage 模式）===
        # 覆盖率编译需要 rpmbuild 打补丁后的源码在容器内 /workspace/<pkg>/
        # prepare_oe_source 是幂等的：已有 .caesar_oe_ready 标记则直接跳过
        if self.coverage_enabled:
            workspace_dir = os.path.dirname(self.output_dir)
            try:
                logger.info(f"[OE-Source] 准备 {self.project_name} 的源码（覆盖率模式）...")
                host_path = self.runner.docker.prepare_oe_source(
                    self.project_name, workspace_dir,
                )
                logger.info(f"[OE-Source] 源码就绪: {host_path}")
            except Exception as e:
                logger.warning(
                    f"[OE-Source] 源码准备失败，覆盖率编译将回退到标准模式: {e}"
                )

        catalog = self._run_analyzer(state)
        if catalog is None:
            return False

        structural = self.state.load_structural()
        completed = set(state.get("completed_interfaces", []))
        all_test_files = state.get("test_files", [])

        # === Phase 0: 接口分组 ===
        groups = self._run_grouper(catalog, state)

        # === 阶段 2 + 3: 按组/按接口闭环 → 全量验证 ===
        prev_failure_count = float("inf")

        for final_round in range(self.MAX_FINAL_RETRIES + 1):
            # 先按组生成（覆盖大部分接口）
            if groups and final_round == 0:
                self._run_per_group(
                    groups, catalog, structural, state,
                    completed, all_test_files,
                )

            # 再按接口生成（覆盖分组未覆盖的接口）
            self._run_per_interface_loop(
                catalog, structural, state, completed, all_test_files, final_round,
            )

            success, run_result, failures, failed_interfaces = (
                self._run_full_validation(
                    catalog, structural, completed, all_test_files, final_round,
                )
            )

            if success:
                return self._finalize(
                    catalog, completed, all_test_files, run_result, structural,
                    passed=True,
                )

            # 收敛检测 + 回环
            if failed_interfaces and final_round < self.MAX_FINAL_RETRIES:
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
                    continue

            # 最后一轮仍有失败
            if failed_interfaces:
                logger.info(
                    f"以下接口将在下次运行时重新进入修复循环: {failed_interfaces}"
                )
                completed -= failed_interfaces

            return self._finalize(
                catalog, completed, all_test_files, run_result, structural,
                passed=False, failures=failures,
            )

        # 不应到达这里，但作为安全兜底
        return self._finalize(
            catalog, completed, all_test_files, run_result, structural,
            passed=True,
        )

    # ------------------------------------------------------------------
    # run() 子步骤
    # ------------------------------------------------------------------

    def _run_analyzer(self, state: dict) -> InterfaceCatalog | None:
        """阶段 1: Analyzer（仅执行一次，有缓存则跳过）"""
        catalog = StatePersister.restore_catalog(state)

        if catalog is None:
            logger.info("")
            logger.info("=" * 40)
            logger.info("阶段 1: 接口分析 (Analyzer)")
            logger.info("=" * 40)

            catalog = self.analyzer.run(self.project_path, self.output_dir)

            if not catalog.interfaces:
                logger.error("未提取到任何接口，无法继续")
                return None

            logger.info(f"提取到 {len(catalog.interfaces)} 个接口")
            self.state.save({"interfaces": catalog.to_dict(), "current_round": 0})

        return catalog

    def _run_grouper(
        self,
        catalog: InterfaceCatalog,
        state: dict,
    ) -> list[InterfaceGroup]:
        """阶段 0: 接口分组（CLI 选项分组 + API CRUD 分组）"""
        cached = state.get("groups")
        if cached:
            groups = [InterfaceGroup.from_dict(g) for g in cached]
            logger.info(f"已缓存 {len(groups)} 个分组，跳过分组")
            return groups

        logger.info("")
        logger.info("=" * 40)
        logger.info("阶段 0: 接口分组")
        logger.info("=" * 40)

        groups = group_interfaces(
            catalog, self.llm, self.prompts_dir,
        )

        if groups:
            self.state.save({
                "interfaces": catalog.to_dict(),
                "groups": [g.to_dict() for g in groups],
            })

        return groups

    def _run_per_group(
        self,
        groups: list[InterfaceGroup],
        catalog: InterfaceCatalog,
        structural: dict,
        state: dict,
        completed: set,
        all_test_files: list[dict],
    ) -> None:
        """按分组生成测试用例"""
        completed_groups = set(state.get("completed_groups", []))
        self.designer.deploy_libs(self.output_dir)

        total = len(groups)
        for idx, group in enumerate(groups, 1):
            if group.name in completed_groups:
                logger.info(f"[{idx}/{total}] 分组 {group.name}: 已完成，跳过")
                # 标记组内接口为已完成
                for iface in group.interfaces:
                    completed.add(iface.name)
                continue

            logger.info("")
            logger.info("=" * 50)
            logger.info(f"  [{idx}/{total}] 分组: {group.name}  ({group.group_type})")
            logger.info("=" * 50)

            written = self.designer.generate_group(
                self.project_name, group, self.output_dir,
                structural=structural,
                project_path=self.project_path,
            )

            all_test_files.extend(written)
            completed_groups.add(group.name)

            # 标记组内接口为已完成
            for iface in group.interfaces:
                completed.add(iface.name)

            # 保存进度
            self.state.save({
                "interfaces": catalog.to_dict(),
                "groups": [g.to_dict() for g in groups],
                "completed_groups": list(completed_groups),
                "completed_interfaces": list(completed),
                "test_files": all_test_files,
                "phase": "per_group",
            })

    def _run_per_interface_loop(
        self,
        catalog: InterfaceCatalog,
        structural: dict,
        state: dict,
        completed: set,
        all_test_files: list[dict],
        final_round: int,
    ) -> None:
        """阶段 2: 逐接口闭环（Designer → AutoFix → Reviewer → Runner）"""
        # 公共测试库只部署一次
        self.designer.deploy_libs(self.output_dir)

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
            logger.info("=" * 50)
            logger.info(f"  [{idx}/{total}] 接口: {iface.name}  ({iface.type})")
            logger.info("=" * 50)

            # 从 state 中提取该接口的已有 feedback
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
            self.state.save({
                "interfaces": catalog.to_dict(),
                "current_round": 0,
                "phase": "per_interface",
                "completed_interfaces": list(completed),
                "test_files": all_test_files,
            })

    def _run_full_validation(
        self,
        catalog: InterfaceCatalog,
        structural: dict,
        completed: set,
        all_test_files: list[dict],
        final_round: int,
    ) -> tuple[bool, dict, list[dict], set[str]]:
        """阶段 3: 全量 Runner 验证

        Returns:
            (全部通过, run_result, failures, failed_interfaces)
        """
        logger.info("")
        logger.info("=" * 60)
        logger.info(f"阶段 3: 全量 Runner 验证 (第 {final_round + 1} 次)")
        logger.info("=" * 60)

        try:
            auto_fix_test_dir(self.output_dir)
            run_result = self.runner.run(self.output_dir, all_test_files, project_path=self.project_path)
        except RuntimeError as e:
            logger.error(f"Runner 执行失败: {e}")
            self.state.save({
                "interfaces": catalog.to_dict(),
                "phase": PHASE_RUNNER_ERROR,
                "completed_interfaces": list(completed),
                "test_files": all_test_files,
                "feedback": [{"type": "infra_error", "detail": str(e)}],
            })
            raise

        if run_result["status"] != "fail":
            return True, run_result, [], set()

        failures = run_result.get("failures", [])
        self._accumulate_knowledge(failures, "runner_final", final_round)

        failed_interfaces, untestable_failures = self._map_failures_to_interfaces(
            failures, catalog.interfaces
        )

        if untestable_failures:
            failures = [f for f in failures if f not in untestable_failures]
            run_result["failures"] = failures
            run_result["failed"] = len(failures)
            run_result["total"] -= len(untestable_failures)

        if not failures:
            return True, run_result, [], set()

        logger.warning(
            f"全量验证: {run_result['failed']}/{run_result['total']} 个测试失败"
        )
        return False, run_result, failures, failed_interfaces

    def _finalize(
        self,
        catalog: InterfaceCatalog,
        completed: set,
        all_test_files: list[dict],
        run_result: dict | None,
        structural: dict,
        *,
        passed: bool,
        failures: list[dict] | None = None,
    ) -> bool:
        """生成报告、保存最终状态"""
        if passed:
            logger.info("")
            logger.info("=" * 60)
            logger.info("🎉 所有测试通过!")
            logger.info("=" * 60)

        if self.coverage_enabled:
            self.coverage_mgr.run_all(catalog, all_test_files, structural)
            self.state.save({
                "interfaces": catalog.to_dict(),
                "phase": "coverage_done",
                "completed_interfaces": list(completed),
                "test_files": all_test_files,
            })

        self._generate_final_report(catalog, all_test_files, run_result)

        final_state = {
            "interfaces": catalog.to_dict(),
            "phase": PHASE_COMPLETED if passed else PHASE_RUNNER_FAILED,
            "completed_interfaces": list(completed),
            "test_files": all_test_files,
        }
        if passed:
            final_state["completed_at"] = datetime.now().isoformat()
        if failures:
            final_state["feedback"] = failures
        self.state.save(final_state)

        return passed

    def _map_failures_to_interfaces(
        self, failures: list[dict], interface_list: list[InterfaceInfo]
    ) -> tuple[set[str], list[dict]]:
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
        untestable_failures: list[dict] = []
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
                untestable_failures.extend(flist)
            else:
                failed_ifaces.add(iname)

        return failed_ifaces, untestable_failures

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
            merge_test_files(all_test_files, test_files)

        # --- AutoFix ---
        fixed = auto_fix_test_dir(self.output_dir)
        if fixed:
            logger.info(f"[AutoFix] 修正 {len(fixed)} 个文件: {', '.join(fixed)}")

        # --- Review + Run 闭环 ---
        return self._review_run_loop(
            iface_name, interface, catalog, structural, all_test_files,
            skip_llm_review=is_retry,
        )

    def _detect_and_purge_stale(
        self,
        issues: list[dict],
        stale_tracker: dict[str, set[str]],
        all_test_files: list[dict],
        label: str,
    ) -> list[dict]:
        """检测并清除连续不收敛的文件（同一文件 + 同一错误类型 → 删除）。

        返回过滤后仍需处理的 issues。
        """
        to_delete: set[str] = set()
        for iss in issues:
            fname = iss.get("file")
            t = iss.get("type", "unknown")
            if not fname:
                continue
            if t in stale_tracker.get(fname, set()):
                to_delete.add(fname)
            else:
                stale_tracker.setdefault(fname, set()).add(t)

        if not to_delete:
            return issues

        logger.warning(f"{label}连续未修复，自动丢弃文件: {to_delete}")
        all_test_files[:] = [tf for tf in all_test_files if tf["filename"] not in to_delete]

        # 将根因及源码写入 unresolved_patterns.md（必须在删除文件前调用）
        self._log_unresolved(to_delete, issues, label)

        for fname in to_delete:
            path = os.path.join(self.output_dir, fname)
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError as e:
                    logger.debug(f"删除文件失败 {fname}: {e}")

        # 持久化状态，避免崩溃后断点续跑重新加载已删除文件 (R-3)
        self.state.save({"test_files": [tf["filename"] for tf in all_test_files]})
        return [iss for iss in issues if iss.get("file") not in to_delete]

    def _log_unresolved(
        self, deleted_files: set[str], issues: list[dict], label: str,
    ) -> None:
        """将鸽巢删除的根因及源码追加入 docs/unresolved_patterns.md。"""
        from datetime import datetime
        doc_path = os.path.join(os.path.dirname(__file__), "docs", "unresolved_patterns.md")
        os.makedirs(os.path.dirname(doc_path), exist_ok=True)
        # 收集每个被删文件的最后一次错误详情
        entries: list[str] = []
        for fname in sorted(deleted_files):
            related = [iss for iss in issues if iss.get("file") == fname]

            # 读取遗留源码（此时文件还未删除）
            filepath = os.path.join(self.output_dir, fname)
            code_snippet = ""
            if os.path.exists(filepath):
                try:
                    with open(filepath, encoding="utf-8") as f:
                        code_snippet = f.read()
                except Exception:
                    pass

            entries.append(f"#### `{fname}` — {label}")
            if not related:
                # 文件已从 issues 中移除，从 tracker 中拿类型
                entries.append("- **错误**: (无详情)")
            else:
                for iss in related:
                    detail = iss.get("detail") or iss.get("message") or iss.get("description") or ""
                    entries.append(f"- **[{iss.get('type', '?')}]**: {detail}")

            if code_snippet:
                ext = fname.split(".")[-1]
                entries.append("\n<details><summary>点击查看遗留源码</summary>\n")
                entries.append(f"```{ext}\n{code_snippet}\n```\n</details>")
            entries.append("\n---")

        if not entries:
            return
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        block = f"\n### {timestamp} — {label}\n\n" + "\n".join(entries) + "\n"
        try:
            with open(doc_path, "a", encoding="utf-8") as f:
                f.write(block)
        except OSError as e:
            logger.debug(f"写入 unresolved_patterns.md 失败: {e}")

    def _review_run_loop(
        self,
        iface_name: str,
        interface: InterfaceInfo,
        catalog: InterfaceCatalog,
        structural: dict,
        all_test_files: list[dict],
        skip_llm_review: bool = False,
    ) -> bool:
        """Review → Run 闭环（最多 MAX_FIX_PER_INTERFACE 轮修复），包含连续不收敛文件自动删除"""
        is_first_gen = not skip_llm_review
        stale_reviewer: dict[str, set[str]] = {}
        stale_runner: dict[str, set[str]] = {}
        # 上一轮修复是否实际写入了文件；False 时跳过 stale 检测（防止 API 异常误删）
        last_fix_succeeded = True

        for fix_round in range(self.MAX_FIX_PER_INTERFACE + 1):
            if fix_round > 0:
                logger.info(f"  --- 修复轮 {fix_round}/{self.MAX_FIX_PER_INTERFACE} ---")
            # Review
            review = self.reviewer.review_interface(
                iface_name, interface, self.output_dir,
                is_first_gen=is_first_gen,
            )
            if review["status"] == "fail":
                issues = review.get("issues", [])
                logger.warning(f"审查发现 {len(issues)} 个问题 (修复轮 {fix_round + 1})")
                self._log_issues(issues)

                # 仅在上轮修复实际产出文件时才做 stale 检测，避免 API 故障误杀
                if last_fix_succeeded:
                    issues = self._detect_and_purge_stale(
                        issues, stale_reviewer, all_test_files, "审查反馈"
                    )

                if issues:
                    self._accumulate_knowledge(issues, "reviewer", fix_round)
                    if fix_round < self.MAX_FIX_PER_INTERFACE:
                        fix_count = self._fix_and_merge(catalog, structural, issues, all_test_files)
                        last_fix_succeeded = fix_count > 0
                        if not last_fix_succeeded:
                            logger.warning("修复未产出任何文件（可能 LLM API 异常），下轮跳过 stale 追踪")
                        is_first_gen = False
                        continue
                    else:
                        self._log_fix_exhausted(iface_name, "审查", issues)
                        return False
                else:
                    # 所有报错文件已被删，当做审查通过继续
                    pass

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
                    self.coverage_mgr.run_one(
                        iface_name, interface, all_test_files, structural
                    )
                return True

            # Run failed → 提取知识 + 交回修复
            failures = run_result.get("failures", [])
            logger.warning(
                f"Runner: {run_result['failed']}/{run_result['total']} 失败 "
                f"(修复轮 {fix_round + 1})"
            )
            self._log_issues(failures)

            # 仅在上轮修复实际产出文件时才做 stale 检测
            if last_fix_succeeded:
                failures = self._detect_and_purge_stale(
                    failures, stale_runner, all_test_files, "运行失败"
                )

            if failures:
                self._accumulate_knowledge(failures, "runner", fix_round)
                if fix_round < self.MAX_FIX_PER_INTERFACE:
                    fix_count = self._fix_and_merge(catalog, structural, failures, all_test_files)
                    last_fix_succeeded = fix_count > 0
                    if not last_fix_succeeded:
                        logger.warning("修复未产出任何文件（可能 LLM API 异常），下轮跳过 stale 追踪")
                    is_first_gen = False
                else:
                    self._log_fix_exhausted(iface_name, "运行", failures)
                    return False
            else:
                # 如果失败的文件都被删了，剩下的文件其实是成功的，进入下一轮复查确认 PASS
                continue

        return False

    @staticmethod
    def _log_issues(issues: list[dict]) -> None:
        """逐条输出 issue 详情（文件 + 类型 + 描述）"""
        for issue in issues:
            fname = issue.get("file") or issue.get("filename") or "?"
            itype = issue.get("type", "unknown")
            desc = (
                issue.get("description")
                or issue.get("error")
                or issue.get("detail")
                or ""
            )
            # 截断过长描述，保留首行
            first_line = desc.split("\n")[0][:200] if desc else ""
            logger.warning(f"  ├─ [{itype}] {fname}: {first_line}")

    def _log_fix_exhausted(
        self,
        iface_name: str, phase: str, remaining_issues: list[dict],
    ) -> None:
        """修复次数耗尽时的详细日志"""
        logger.error(
            f"接口 {iface_name} {phase}修复次数耗尽，"
            f"仍有 {len(remaining_issues)} 个未解决问题："
        )
        for issue in remaining_issues:
            fname = issue.get("file") or issue.get("filename") or "?"
            itype = issue.get("type", "unknown")
            desc = (
                issue.get("description")
                or issue.get("error")
                or issue.get("detail")
                or ""
            )
            first_line = desc.split("\n")[0][:200] if desc else ""
            logger.error(f"  ├─ [{itype}] {fname}: {first_line}")

        unresolved_files = {issue.get("file") or issue.get("filename") for issue in remaining_issues if (issue.get("file") or issue.get("filename"))}
        if unresolved_files:
            self._log_unresolved(unresolved_files, remaining_issues, f"{phase}修复次数耗尽 ({iface_name})")

    def _fix_and_merge(
        self,
        catalog: InterfaceCatalog,
        structural: dict,
        feedback: list[dict],
        all_test_files: list[dict],
    ) -> int:
        """调用 Designer 修复并合并结果到 all_test_files（含 auto_fix）。

        返回实际写入的文件数（0 表示 LLM 调用完全失败，如网络异常）。
        """
        fix_files = self.designer.fix(
            catalog, self.output_dir, feedback=feedback,
            structural=structural, project_path=self.project_path,
        )
        merge_test_files(all_test_files, fix_files)
        fixed = auto_fix_test_dir(self.output_dir)
        if fixed:
            logger.info(f"[AutoFix] 修正 {len(fixed)} 个文件: {', '.join(fixed)}")
        return len(fix_files)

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
        # run_result 已包含 total/passed/failed/failures，直接作为 run_report 使用
        run_report = generate_run_report_from_summary(run_result) if run_result else None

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
