"""主控制器（Orchestrator）

调度 4 个 Agent 的循环协作：
  analyzer(一次) → [designer → reviewer → runner]（循环直到全部通过或达到最大轮次）

管理状态和日志。
"""

import json
import logging
import os
from datetime import datetime
from logging.handlers import RotatingFileHandler

from agents.analyzer import AnalyzerAgent
from agents.designer import DesignerAgent
from agents.reviewer import ReviewerAgent
from agents.runner import RunnerAgent
from auto_fixer import auto_fix_test_dir
from constants import (
    PHASE_COMPLETED,
    PHASE_DESIGNER_ERROR,
    PHASE_MAX_ROUNDS,
    PHASE_REVIEW_FAILED,
    PHASE_REVIEWED,
    PHASE_RUNNER_ERROR,
    PHASE_RUNNER_FAILED,
)
from knowledge import (
    extract_knowledge,
    load_knowledge,
    merge_knowledge,
    save_knowledge,
)
from llm_client import LLMClient
from utils.report import (
    format_report_text,
    generate_coverage_report,
    generate_run_report,
    save_report,
)

logger = logging.getLogger(__name__)


class Orchestrator:
    """Agent 循环调度器"""

    def __init__(self, project_path: str, config: dict):
        self.project_path = os.path.abspath(project_path)
        self.project_name = os.path.basename(self.project_path)
        self.config = config
        self.max_rounds = config.get("runner", {}).get("max_rounds", 20)

        # 输出目录: 在项目同级创建 [proj]_test/
        parent_dir = os.path.dirname(self.project_path)
        self.output_dir = os.path.join(parent_dir, f"{self.project_name}_test")

        # 状态文件
        self.state_file = os.path.join(self.output_dir, "state.json")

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
        self.runner = RunnerAgent(self.llm, prompts_dir, config, dockerfile_path)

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

    def run(self) -> bool:
        """执行完整的测试生成流程

        Returns:
            是否所有测试全部通过
        """
        logger.info("=" * 60)
        logger.info("Caesar 启动")
        logger.info(f"项目: {self.project_name}")
        logger.info(f"源码: {self.project_path}")
        logger.info(f"输出: {self.output_dir}")
        logger.info(f"最大轮次: {self.max_rounds}")
        logger.info("=" * 60)

        os.makedirs(self.output_dir, exist_ok=True)

        # 尝试恢复状态
        state = self._load_state()
        start_round = state.get("current_round", 0)
        interfaces = state.get("interfaces")

        # === 阶段 1: Analyzer（仅执行一次）===
        if interfaces is None:
            logger.info("")
            logger.info("=" * 40)
            logger.info("阶段 1: 接口分析 (Analyzer)")
            logger.info("=" * 40)

            interfaces = self.analyzer.run(self.project_path, self.output_dir)
            interface_count = len(interfaces.get("interfaces", []))

            if interface_count == 0:
                logger.error("未提取到任何接口，无法继续")
                return False

            logger.info(f"提取到 {interface_count} 个接口")
            self._save_state({"interfaces": interfaces, "current_round": 0})

        # 加载结构化分析数据（供 designer 精准上下文注入）
        structural = self._load_structural()

        # === 阶段 2: 循环 designer → reviewer → runner ===
        feedback = state.get("feedback")
        # 基础设施错误（如 Docker 构建失败）不应传回 Designer
        # 防御: state.json 中的 feedback 可能含非 dict 元素（旧数据残留）
        if feedback:
            feedback = [f for f in feedback if isinstance(f, dict) and f.get("type") != "infra_error"]
            feedback = feedback or None
        all_test_files = state.get("test_files", [])

        # 从 reviewed/runner_error 恢复时，跳过 Reviewer 直接进 Runner
        restored_phase = state.get("phase", "")
        skip_reviewer = restored_phase in (PHASE_REVIEWED, PHASE_RUNNER_ERROR) and not feedback

        for round_num in range(start_round + 1, self.max_rounds + 1):
            logger.info("")
            logger.info("=" * 40)
            logger.info(f"=== 第 {round_num}/{self.max_rounds} 轮 ===")
            logger.info("=" * 40)

            # --- Designer ---
            # 检查磁盘上是否已有测试文件，如果有则跳过生成
            existing_c_files = [
                f for f in os.listdir(self.output_dir)
                if f.startswith("test_") and f.endswith(".c")
            ]

            if existing_c_files and not feedback:
                logger.info("")
                logger.info("-" * 30)
                logger.info(f"Designer: 跳过（已有 {len(existing_c_files)} 个测试文件）")
                logger.info("-" * 30)
                # 从磁盘文件构建 test_files 列表
                test_files = []
                for filename in existing_c_files:
                    md_file = filename.replace(".c", ".md")
                    ext = os.path.splitext(filename)[1]
                    file_type = "c" if ext == ".c" else "sh" if ext == ".sh" else "unknown"
                    test_files.append({
                        "filename": filename,
                        "type": file_type,
                        "md_file": md_file if os.path.exists(os.path.join(self.output_dir, md_file)) else None,
                        "dependencies": [],
                    })
            else:
                logger.info("")
                logger.info("-" * 30)
                logger.info("Designer: 生成/修复测试用例")
                logger.info("-" * 30)

                try:
                    test_files = self.designer.run(
                        interfaces, self.output_dir, feedback=feedback,
                        structural=structural, project_path=self.project_path,
                    )
                except Exception as e:
                    logger.error(f"Designer 异常: {e}")
                    logger.info("将在下一轮重试...")
                    feedback = [{"type": PHASE_DESIGNER_ERROR, "detail": str(e)}]
                    self._save_checkpoint(
                        PHASE_DESIGNER_ERROR, interfaces, round_num, all_test_files,
                        feedback=feedback,
                    )
                    continue

            # 合并测试文件列表（去重）
            existing_names = {f["filename"] for f in all_test_files}
            for tf in test_files:
                if tf["filename"] not in existing_names:
                    all_test_files.append(tf)
                else:
                    # 更新已有文件信息
                    for i, existing in enumerate(all_test_files):
                        if existing["filename"] == tf["filename"]:
                            all_test_files[i] = tf
                            break

            # --- Auto-Fix（确定性修复，0 token）---
            fixed_count = auto_fix_test_dir(self.output_dir)
            if fixed_count > 0:
                logger.info(f"Auto-Fix: 自动修复 {fixed_count} 个文件")

            # --- Reviewer ---
            if skip_reviewer:
                logger.info("")
                logger.info("-" * 30)
                logger.info("Reviewer: 跳过（从 reviewed/runner_error 恢复，用例未变更）")
                logger.info("-" * 30)
                skip_reviewer = False  # 仅首轮跳过，后续轮正常审查
            else:
                logger.info("")
                logger.info("-" * 30)
                logger.info("Reviewer: 审查测试用例")
                logger.info("-" * 30)

                # 备份上一轮的审查报告（供人工对比）
                prev_report = os.path.join(self.output_dir, "review_report.json")
                if os.path.isfile(prev_report):
                    backup = f"{prev_report}.{round_num - 1}"
                    os.replace(prev_report, backup)
                    logger.info(f"上一轮审查报告已备份: {os.path.basename(backup)}")

                review_result = self.reviewer.run(
                    interfaces, self.output_dir,
                    is_first_round=(round_num == 1),
                )

                if review_result["status"] == "fail":
                    issues = review_result.get("issues", [])
                    logger.warning(
                        f"Reviewer 发现 {len(issues)} 个问题需修复，交回 Designer"
                    )
                    # 写入知识库
                    self._accumulate_knowledge(issues, "reviewer", round_num)
                    feedback = issues
                    self._save_checkpoint(
                        PHASE_REVIEW_FAILED, interfaces, round_num, all_test_files,
                        feedback=feedback,
                    )
                    continue

                logger.info("Reviewer 审查通过")

            # --- Runner ---
            logger.info("")
            logger.info("-" * 30)
            logger.info("Runner: 编译并执行测试")
            logger.info("-" * 30)

            try:
                run_result = self.runner.run(self.output_dir, all_test_files)
            except RuntimeError as e:
                logger.error(f"Runner 执行失败: {e}")
                logger.error("这是基础设施错误（如镜像构建失败），不是用例问题，终止流程")
                self._save_checkpoint(
                    PHASE_RUNNER_ERROR, interfaces, round_num, all_test_files,
                    feedback=[{"type": "infra_error", "detail": str(e)}],
                )
                raise  # 终止流程，不交回 Designer

            if run_result["status"] == "fail":
                failures = run_result.get("failures", [])
                logger.warning(
                    f"Runner: {run_result['failed']}/{run_result['total']} 个测试失败，"
                    f"交回 Designer 修复"
                )
                # 写入知识库
                self._accumulate_knowledge(failures, "runner", round_num)
                feedback = failures
                self._save_checkpoint(
                    PHASE_RUNNER_FAILED, interfaces, round_num, all_test_files,
                    feedback=feedback,
                )
                continue

            # === 全部通过 ===
            logger.info("")
            logger.info("=" * 60)
            logger.info("🎉 所有测试通过!")
            logger.info("=" * 60)

            # 生成最终报告
            self._generate_final_report(interfaces, all_test_files, run_result)

            self._save_checkpoint(
                PHASE_COMPLETED, interfaces, round_num, all_test_files,
                completed_at=datetime.now().isoformat(),
            )

            return True

        # 达到最大轮次
        logger.error("")
        logger.error("=" * 60)
        logger.error(f"达到最大轮次 ({self.max_rounds})，仍有测试未通过")
        logger.error("请手动检查问题并调整")
        logger.error("=" * 60)

        self._generate_final_report(interfaces, all_test_files, None)
        self._save_checkpoint(
            PHASE_MAX_ROUNDS, interfaces, self.max_rounds, all_test_files,
            feedback=feedback,
        )

        return False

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
        self, interfaces: dict, test_files: list[dict], run_result: dict | None
    ):
        """生成最终报告"""
        test_filenames = [f["filename"] for f in test_files]

        coverage = generate_coverage_report(interfaces, test_filenames)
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
        """加载上次运行状态（支持断点续跑）"""
        if os.path.isfile(self.state_file):
            try:
                with open(self.state_file, encoding="utf-8") as f:
                    state = json.load(f)
                logger.info(
                    f"恢复上次状态: 第 {state.get('current_round', 0)} 轮, "
                    f"阶段: {state.get('phase', 'unknown')}"
                )
                return state
            except Exception as e:
                logger.warning(f"状态文件加载失败，将从头开始: {e}")
        return {}

    def _save_state(self, state: dict):
        """保存当前运行状态（原子写入：先写临时文件再 rename，防止中途 kill 导致损坏）"""
        os.makedirs(os.path.dirname(self.state_file) or ".", exist_ok=True)
        tmp_path = self.state_file + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self.state_file)

    def _save_checkpoint(
        self,
        phase: str,
        interfaces: dict,
        round_num: int,
        test_files: list,
        feedback: list | None = None,
        **extra,
    ):
        """保存检查点状态（封装重复的 _save_state 参数模式）"""
        state = {
            "interfaces": interfaces,
            "current_round": round_num,
            "test_files": test_files,
            "phase": phase,
        }
        if feedback is not None:
            state["feedback"] = feedback
        state.update(extra)
        self._save_state(state)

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
