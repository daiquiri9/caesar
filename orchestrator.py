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
from agents.classifier import BugClassifierAgent
from agents.designer import DesignerAgent
from agents.reviewer import ReviewerAgent
from agents.runner import RunnerAgent
from auto_fixer import auto_fix_test_dir
from constants import (
    INTERFACE_TYPE_CLI,
    MAX_FIX_ROUNDS,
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
from models import InterfaceCatalog, InterfaceGroup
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
                 llm_backend: str = "api",
                 review_enabled: bool = False):
        self.project_path = os.path.abspath(project_path)
        self.project_name = os.path.basename(self.project_path)
        self.config = config
        self.max_rounds = config.get("runner", {}).get("max_rounds", 20)
        self.coverage_enabled = coverage_enabled
        self.review_enabled = review_enabled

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
        self.runner = RunnerAgent(self.llm, prompts_dir, config, dockerfile_path,
                                  reuse_container=reuse_container)
        self.reviewer = ReviewerAgent(self.llm, prompts_dir) if review_enabled else None
        if review_enabled:
            logger.info("已启用 Reviewer Agent (--review)")
        self.classifier = BugClassifierAgent(self.llm, prompts_dir)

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
    MAX_FIX_ROUNDS = 5
    # 全量验证失败后最多回环修复次数
    MAX_FINAL_RETRIES = 2

    def run(self) -> bool:
        """执行完整的测试生成流程（分组模式）

        流程:
            0. Analyzer（一次）→ 接口分组 (Grouper)
            1. 按组: Designer 生成 → AutoFix → Runner
            2. 全量 Runner 验证
            3. 全量验证失败 → 失败组回环修复（最多 MAX_FINAL_RETRIES 次）
            4. 覆盖率补充（按单 API 精确打击）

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
        self._project_headers = self._get_project_headers(catalog)
        self._populate_cli_help(catalog)
        completed_groups = set(state.get("completed_groups", []))
        all_test_files = state.get("test_files", [])

        # === Phase 0: 接口分组 ===
        groups = self._run_grouper(catalog, state)

        # === 阶段 2 + 3: 按组闭环 → 全量验证 ===
        prev_failure_count = float("inf")
        stale_tracker: dict[str, set[str]] = {}

        for final_round in range(self.MAX_FINAL_RETRIES + 1):
            if groups:
                self._run_per_group(
                    groups, catalog, structural, state,
                    completed_groups, all_test_files, final_round
                )

            success, run_result, failures, failed_groups = (
                self._run_full_validation(
                    catalog, structural, completed_groups, all_test_files, final_round,
                    groups=groups,
                )
            )

            if success:
                return self._finalize(
                    catalog, completed_groups, all_test_files, run_result, structural,
                    passed=True, groups=groups,
                )

            # 收敛检测 + 回环
            if failed_groups and final_round < self.MAX_FINAL_RETRIES:
                current_failures = len(failures)
                if current_failures >= prev_failure_count:
                    logger.warning(
                        f"修复未收敛（{current_failures} >= {prev_failure_count}），"
                        f"提前退出"
                    )
                else:
                    prev_failure_count = current_failures
                    # 鸽巢检测：清除连续不收敛的文件
                    failures = self._detect_and_purge_stale(
                        failures, stale_tracker, all_test_files, "全量验证"
                    )
                    completed_groups -= failed_groups
                    state["feedback"] = failures
                    logger.info(
                        f"全量验证失败，回环修复 {len(failed_groups)} 个组: "
                        f"{failed_groups}"
                    )
                    continue

            # 最后一轮仍有失败
            if failed_groups:
                logger.info(
                    f"以下组将在下次运行时重新进入修复循环: {failed_groups}"
                )
                completed_groups -= failed_groups

            return self._finalize(
                catalog, completed_groups, all_test_files, run_result, structural,
                passed=False, failures=failures, groups=groups,
            )

        # 不应到达这里，但作为安全兜底
        logger.warning("主循环意外退出（未通过正常路径返回），标记为未通过")
        return self._finalize(
            catalog, completed_groups, all_test_files, run_result, structural,
            passed=False, groups=groups,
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

    @staticmethod
    def _group_test_files(
        all_files: list[dict], group_name: str,
    ) -> list[dict]:
        """筛选属于某分组的测试文件"""
        key = sanitize_name(group_name)
        return [f for f in all_files if key in f.get("filename", "")]

    def _run_per_group(
        self,
        groups: list[InterfaceGroup],
        catalog: InterfaceCatalog,
        structural: dict,
        state: dict,
        completed_groups: set,
        all_test_files: list[dict],
        final_round: int = 0,
    ) -> None:
        """按分组生成测试用例，每组生成后立即验证 + 修复"""
        self.designer.deploy_libs(self.output_dir)

        total = len(groups)
        for idx, group in enumerate(groups, 1):
            if group.name in completed_groups:
                logger.info(f"[{idx}/{total}] 分组 {group.name}: 已完成，跳过")
                continue

            logger.info("")
            logger.info("=" * 50)
            logger.info(f"  [{idx}/{total}] 分组: {group.name}  ({group.group_type})")
            logger.info("=" * 50)

            # 检查是否有来自上轮全量验证的 feedback
            group_feedback = [
                f for f in state.get("feedback", [])
                if sanitize_name(group.name) in f.get("filename", "")
            ]

            if group_feedback:
                logger.info(
                    f"  → 包含 {len(group_feedback)} 条错误反馈"
                    f"（来自上轮 Runner 失败），进入修复模式"
                )
                self._fix_and_merge(
                    catalog, structural, group_feedback, all_test_files,
                )
            else:
                written = self.designer.generate_group(
                    self.project_name, group, self.output_dir,
                    structural=structural,
                    project_path=self.project_path,
                )
                all_test_files.extend(written)
                auto_fix_test_dir(self.output_dir, self._project_headers)

            # ---- Reviewer 审查（仅 --review 启用时）----
            if self.reviewer and not group_feedback:
                review_issues = self._run_review(group, catalog)
                if review_issues:
                    logger.info(
                        f"  [Reviewer] 发现 {len(review_issues)} 个问题，交给 Designer 修复"
                    )
                    self._fix_and_merge(
                        catalog, structural, review_issues, all_test_files,
                    )

            # ---- 组内 run-fix 循环 ----
            prev_fail_set: set[str] = set()
            for fix_round in range(MAX_FIX_ROUNDS):
                group_files = self._group_test_files(all_test_files, group.name)
                if not group_files:
                    break

                try:
                    run_result = self.runner.run(
                        self.output_dir, group_files,
                        project_path=self.project_path,
                    )
                except RuntimeError as e:
                    logger.error(f"  组内验证异常: {e}")
                    break

                if run_result["status"] != "fail":
                    passed = run_result.get("passed", len(group_files))
                    logger.info(f"  组内验证通过 ({passed}/{len(group_files)})")
                    break

                failures = run_result.get("failures", [])
                if not failures:
                    break

                # 连续相同失败提前退出（避免浪费 LLM 调用）
                cur_fail_set = {f.get("filename", "") for f in failures}
                if cur_fail_set == prev_fail_set:
                    logger.info(
                        f"  连续 2 轮失败相同 ({len(cur_fail_set)} 个)，"
                        "可能为环境限制，跳过剩余轮次"
                    )
                    break
                prev_fail_set = cur_fail_set

                logger.info(
                    f"  组内修复 ({fix_round + 1}/{MAX_FIX_ROUNDS}): "
                    f"{len(failures)} 个失败"
                )
                self._accumulate_knowledge(failures, "group_fix", fix_round)
                written_count = self._fix_and_merge(
                    catalog, structural, failures, all_test_files,
                )
                if written_count == 0:
                    logger.warning("  修复未产出文件（可能 LLM 调用失败），跳过后续轮次")
                    break
            # ---- 结束 ----

            completed_groups.add(group.name)

            # 保存进度
            self.state.save({
                "interfaces": catalog.to_dict(),
                "groups": [g.to_dict() for g in groups],
                "completed_groups": list(completed_groups),
                "test_files": all_test_files,
                "phase": "per_group",
            })

    def _run_full_validation(
        self,
        catalog: InterfaceCatalog,
        structural: dict,
        completed: set,
        all_test_files: list[dict],
        final_round: int,
        groups: list[InterfaceGroup],
    ) -> tuple[bool, dict, list[dict], set[str]]:
        """阶段 3: 全量 Runner 验证

        Returns:
            (全部通过, run_result, failures, failed_groups)
        """
        logger.info("")
        logger.info("=" * 60)
        logger.info(f"阶段 3: 全量 Runner 验证 (第 {final_round + 1} 次)")
        logger.info("=" * 60)

        try:
            auto_fix_test_dir(self.output_dir, self._project_headers)
            run_result = self.runner.run(self.output_dir, all_test_files, project_path=self.project_path)
        except RuntimeError as e:
            logger.error(f"Runner 执行失败: {e}")
            self.state.save({
                "interfaces": catalog.to_dict(),
                "phase": PHASE_RUNNER_ERROR,
                "completed_groups": list(completed),
                "test_files": all_test_files,
                "feedback": [{"type": "infra_error", "detail": str(e)}],
            })
            raise

        if run_result["status"] != "fail":
            return True, run_result, [], set()

        failures = run_result.get("failures", [])
        self._accumulate_knowledge(failures, "runner_final", final_round)

        failed_groups, untestable_failures = self._map_failures_to_groups(
            failures, groups
        )

        if untestable_failures:
            failures = [f for f in failures if f not in untestable_failures]
            run_result["failures"] = failures
            run_result["failed"] = len(failures)
            run_result["total"] -= len(untestable_failures)
            run_result["untestable_dropped"] = untestable_failures

        if not failures:
            return True, run_result, [], set()

        logger.warning(
            f"全量验证: {run_result['failed']}/{run_result['total']} 个测试失败"
        )
        return False, run_result, failures, failed_groups

    def _finalize(
        self,
        catalog: InterfaceCatalog,
        completed_groups: set,
        all_test_files: list[dict],
        run_result: dict | None,
        structural: dict,
        *,
        passed: bool,
        failures: list[dict] | None = None,
        groups: list | None = None,
    ) -> bool:
        """生成报告、保存最终状态"""
        if passed:
            logger.info("")
            logger.info("=" * 60)
            logger.info("🎉 所有测试通过!")
            logger.info("=" * 60)

        if self.coverage_enabled:
            self.coverage_mgr.run_all(catalog, all_test_files, structural, groups=groups)
            self.state.save({
                "interfaces": catalog.to_dict(),
                "phase": "coverage_done",
                "completed_groups": list(completed_groups),
                "test_files": all_test_files,
            })

        self._generate_final_report(catalog, all_test_files, run_result)

        # 对仍失败的用例做缺陷定责
        if failures:
            self.classifier.classify(failures, self.output_dir)

        final_state = {
            "interfaces": catalog.to_dict(),
            "phase": PHASE_COMPLETED if passed else PHASE_RUNNER_FAILED,
            "completed_groups": list(completed_groups),
            "test_files": all_test_files,
        }
        if passed:
            final_state["completed_at"] = datetime.now().isoformat()
        if failures:
            final_state["feedback"] = failures
        self.state.save(final_state)

        return passed

    def _map_failures_to_groups(
        self, failures: list[dict], groups: list[InterfaceGroup]
    ) -> tuple[set[str], list[dict]]:
        """从失败的测试文件名反推组名，并过滤掉环境不存在导致的不可测失败。"""
        name_map: dict[str, InterfaceGroup] = {}
        for g in groups:
            safe = sanitize_name(g.name)
            name_map[safe] = g

        # 按组名聚合失败
        # 文件名格式: test_cli_{safe}_fun.001.sh 或 test_api_{safe}_fun.001.c
        # 也兼容旧格式: test_{safe}_fun.001.c
        group_failures: dict[str, list[dict]] = {}
        for f in failures:
            filename = f.get("filename", "")
            for safe in name_map:
                if (filename.startswith(f"test_{safe}_")
                        or filename.startswith(f"test_cli_{safe}_")
                        or filename.startswith(f"test_api_{safe}_")):
                    group_failures.setdefault(safe, []).append(f)
                    break

        undef_re = re.compile(r"undefined reference to [`'](\w+)'")
        failed_groups: set[str] = set()
        untestable_failures: list[dict] = []

        for gsafe, flist in group_failures.items():
            g = name_map.get(gsafe)
            if not g:
                failed_groups.add(gsafe)
                continue

            group_iface_names = [i.name for i in g.interfaces]
            all_undef = True
            for f in flist:
                error_text = f.get("error", "") + f.get("detail", "")
                refs = undef_re.findall(error_text)
                if not refs or not any(n in refs for n in group_iface_names):
                    all_undef = False
                    break

            if all_undef:
                logger.info(
                    f"分组 {g.name} 的所有失败均为组内函数的 undefined reference，"
                    f"标记为不可测"
                )
                untestable_failures.extend(flist)
            else:
                failed_groups.add(g.name)

        return failed_groups, untestable_failures

    @staticmethod
    def _get_project_headers(catalog: InterfaceCatalog) -> dict[str, str]:
        """从 catalog 中提取接口名 → 头文件 basename 的精确映射。

        用于 auto_fixer 根据测试文件名反推需要的头文件。
        """
        mapping: dict[str, str] = {}
        for iface in catalog.interfaces:
            fpath = getattr(iface, "file", "")
            if fpath and fpath.endswith(".h"):
                mapping[iface.name] = os.path.basename(fpath)
        return mapping

    def _populate_cli_help(self, catalog: InterfaceCatalog):
        """对 CLI 接口在容器里执行 command --help，填充 usage 字段。

        让 Designer prompt 包含实际的帮助文本，避免 LLM 瞎猜 flag。
        """
        cli_ifaces = [
            i for i in catalog.interfaces
            if i.type == INTERFACE_TYPE_CLI and not i.usage
        ]
        if not cli_ifaces:
            return

        for iface in cli_ifaces:
            cmd = iface.command or iface.name
            result = self.runner.docker.run_command_in_container(
                self.output_dir,
                f"{cmd} --help 2>&1 || {cmd} -h 2>&1 || true",
                timeout=10,
            )
            help_text = result.stdout.strip()
            if help_text:
                iface.usage = help_text
                logger.info(f"[CLI-Help] {cmd}: {len(help_text)} chars")
            else:
                logger.warning(f"[CLI-Help] {cmd}: 未获取到帮助文本")

            # 同时捕获 man page（提供更详尽的选项语义说明）
            man_result = self.runner.docker.run_command_in_container(
                self.output_dir,
                f"man {cmd} 2>/dev/null | col -bx || true",
                timeout=10,
            )
            man_text = man_result.stdout.strip()
            if man_text and len(man_text) > 50:
                iface.manpage = man_text
                logger.info(f"[CLI-Man] {cmd}: {len(man_text)} chars")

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
        fixed = auto_fix_test_dir(self.output_dir, self._project_headers)
        if fixed:
            logger.info(f"[AutoFix] 修正 {len(fixed)} 个文件: {', '.join(fixed)}")
        else:
            logger.debug("[AutoFix] 无匹配规则，跳过")
        return len(fix_files)

    def _run_review(
        self, group: InterfaceGroup, catalog: InterfaceCatalog,
    ) -> list[dict]:
        """运行 Reviewer 审查当前分组的测试文件，返回可交给 Designer 修复的 issue 列表。"""
        if not self.reviewer:
            return []

        all_issues: list[dict] = []
        for iface in group.interfaces:
            result = self.reviewer.review_interface(
                iface.name, iface, self.output_dir, is_first_gen=True,
            )
            issues = result.get("issues", [])
            if issues:
                # 转为 Designer fix 接受的 feedback 格式
                for issue in issues:
                    if isinstance(issue, dict):
                        all_issues.append(issue)
                    else:
                        all_issues.append(issue.to_dict())
        return all_issues

    def _accumulate_knowledge(
        self, issues: list[dict], source: str, round_num: int
    ):
        """从 issues 中提取知识条目并持久化"""
        new_entries = extract_knowledge(issues, source, round_num, llm_client=self.llm)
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
