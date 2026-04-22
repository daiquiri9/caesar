"""Runner Agent

在 openEuler 容器内编译并执行测试用例。
自动识别依赖，构建测试镜像。
"""

import json
import logging
import os
import re

from agents.base import BaseAgent
from constants import DOCKER_BASE_PACKAGES, STANDARD_C_HEADERS, SYS_HEADER_DIRS
from coverage import find_source_file, parse_lcov, summarize_coverage
from llm_client import LLMClient
from models import InterfaceInfo, RunReport, TestResult
from utils.docker_manager import DockerManager

logger = logging.getLogger(__name__)


class RunnerAgent(BaseAgent):
    """测试执行 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str, config: dict,
                 dockerfile_path: str, reuse_container: bool = False):
        super().__init__(llm, prompts_dir)
        self.docker = DockerManager(config, reuse_container=reuse_container)
        self.dockerfile_path = dockerfile_path
        self._image_ready = False
        self._extra_packages: list[str] = []

    def run(self, test_dir: str, test_files: list[dict], project_path: str | None = None) -> dict:
        """在容器内编译并执行测试

        Args:
            test_dir: 测试用例目录
            test_files: 测试文件列表 [{"filename": "...", "type": "c|sh", "dependencies": [...]}]
            project_path: 项目源码目录

        Returns:
            执行报告 dict (RunReport.to_dict())
        """
        logger.info(f"[Runner] 开始执行测试，共 {len(test_files)} 个文件")

        # 1. 确保测试镜像就绪
        if not self._image_ready:
            self._prepare_image(test_dir, test_files, project_path)

        # 2. 筛选可执行文件（排除 .md 文件）
        executable_files = [
            tf for tf in test_files
            if tf.get("type") in ("c", "sh")
        ]

        if not executable_files:
            logger.warning("[Runner] 没有可执行的测试文件")
            return RunReport(status="pass").to_dict()

        # 3. 执行测试
        logger.info(f"[Runner] 执行 {len(executable_files)} 个测试文件...")
        raw_results = self.docker.run_tests(
            test_dir, executable_files,
            extra_packages=self._extra_packages or None,
            project_path=project_path,
        )

        # 4. 汇总结果
        results = [TestResult.from_dict(r) for r in raw_results]
        raw_failures = [r for r in raw_results if not r.get("success", False)]
        status = "pass" if not raw_failures else "fail"

        report = RunReport(status=status, results=results)

        # 返回结构化 dict：消费者（Orchestrator）只需 status/total/passed/failed/failures
        result = {
            "status": status,
            "total": len(results),
            "passed": report.passed,
            "failed": report.failed,
            "failures": self._format_failures(raw_failures),
        }

        logger.info(
            f"[Runner] 执行完成: {status.upper()} "
            f"({report.passed}/{len(results)} 通过)"
        )
        for f in result["failures"]:
            logger.info(f"  ✗ [{f.get('phase','')}] {f.get('filename','')} — {f.get('detail','')[:300]}")

        # 保存执行报告（含完整 results 用于诊断）
        full_report = report.to_dict()
        full_report.update(result)
        report_path = os.path.join(test_dir, "run_report.json")
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(full_report, fh, ensure_ascii=False, indent=2)

        return result

    def run_with_coverage(
        self,
        test_dir: str,
        test_files: list[dict],
        iface: InterfaceInfo,
        structural: dict,
        project_path: str | None = None,
    ) -> dict:
        """覆盖率模式执行：编译库源文件 + 测试文件，收集 llvm-cov 数据。

        Args:
            test_files: 只传当前接口的 .c 测试文件
            iface: 接口信息（InterfaceInfo）
            structural: tree-sitter 结构化数据（含 all_functions）
            project_path: 项目源码目录

        Returns:
            {
                "run_result": {...},          # 标准 run() 返回格式
                "coverage_gaps": [...],       # 未覆盖分支列表
                "coverage_summary": {...},    # 函数/分支覆盖数字
            }
        """
        iface_name = iface.name
        project_name = os.path.basename(os.path.abspath(project_path)) if project_path else ""

        # 找到函数定义的 .c 源文件（容器内绝对路径）
        src_file = find_source_file(iface_name, structural, project_name)
        if src_file:
            coverage_src_files = [src_file]
            logger.info(f"[Runner][Coverage] 源文件: {src_file}")
        else:
            logger.warning(f"[Runner][Coverage] 未找到 {iface_name} 的源文件，跳过覆盖率")
            coverage_src_files = None

        # 只对 .c 文件做覆盖率
        c_files = [tf for tf in test_files if tf.get("type", "c") == "c"]
        if not c_files:
            run_result = self.run(test_dir, test_files, project_path=project_path)
            return {"run_result": run_result, "coverage_gaps": [], "coverage_summary": {}}

        # 覆盖率编译并执行
        if not self._image_ready:
            self._prepare_image(test_dir, test_files, project_path)

        raw_results = self.docker.run_tests(
            test_dir, c_files,
            extra_packages=self._extra_packages or None,
            project_path=project_path,
            coverage_mode=True,
            coverage_src_files=coverage_src_files,
        )

        # 解析 .lcov 文件（每个 .c 测试一个）
        all_gaps: list[dict] = []
        summary: dict = {}
        lcov_found = False
        for tf in c_files:
            basename = os.path.splitext(tf["filename"])[0]
            lcov_path = os.path.join(os.path.abspath(test_dir), f"{basename}.lcov")
            if not os.path.exists(lcov_path):
                logger.warning(f"[Runner][Coverage] 未找到 {lcov_path}")
                continue
            lcov_found = True
            with open(lcov_path, encoding="utf-8", errors="replace") as f:
                lcov_text = f.read()
            # 用相对路径后缀匹配
            src_rel = src_file.split("/workspace/")[1].split("/", 1)[-1] if src_file else ""
            gaps = parse_lcov(lcov_text, src_rel)
            sm = summarize_coverage(lcov_text, src_rel)
            all_gaps.extend(gaps)
            summary = sm  # 取最后一个（通常只有一个 .c 测试）
            logger.info(
                f"[Runner][Coverage] {basename}.lcov: "
                f"行覆盖 {sm.get('lines_covered',0)}/{sm.get('lines_total',0)}, "
                f"分支覆盖 {sm.get('branches_covered',0)}/{sm.get('branches_total',0)}, "
                f"未覆盖条目 {len(gaps)} 个"
            )

        if not lcov_found:
            logger.warning(
                f"[Runner][Coverage] {len(c_files)} 个测试文件均未产生 .lcov，"
                "覆盖率编译可能失败"
            )

        # 标准模式结果（用于 orchestrator 决策）
        results = [TestResult.from_dict(r) for r in raw_results]
        raw_failures = [r for r in raw_results if not r.get("success", False)]
        status = "pass" if not raw_failures else "fail"
        report = RunReport(status=status, results=results)
        run_result = {
            "status": status,
            "total": len(results),
            "passed": report.passed,
            "failed": report.failed,
            "failures": self._format_failures(raw_failures),
        }

        return {
            "run_result": run_result,
            "coverage_gaps": all_gaps,
            "coverage_summary": summary,
            "no_data": not lcov_found,
        }

    def _prepare_image(self, test_dir: str, test_files: list[dict],
                       project_path: str | None = None):
        """准备测试镜像（识别依赖并构建）"""
        # 收集项目特定依赖（运行时安装，不烘焙到镜像）
        all_deps = set()
        for tf in test_files:
            deps = tf.get("dependencies", [])
            all_deps.update(deps)

        # 从项目名推导 -devel 包候选（先 lib 前缀再无前缀）
        # attr → libattr-devel ✓, attr-devel ✗ (yum --skip-broken 自动选)
        # libcap → libcap-devel ✓
        if project_path:
            project_name = os.path.basename(os.path.abspath(project_path))
            if project_name.startswith("lib"):
                devel_candidates = [f"{project_name}-devel"]
            else:
                devel_candidates = [f"lib{project_name}-devel", f"{project_name}-devel"]
            all_deps.update(devel_candidates)
            logger.info(f"[Runner] 项目依赖: {', '.join(devel_candidates)}")

        logger.info("[Runner] 分析测试依赖...")
        extra_deps = self._analyze_dependencies(test_dir, test_files)
        all_deps.update(extra_deps)

        # 过滤：去除基础镜像已有的 + Debian 风格包名（LLM 常混淆发行版）
        self._extra_packages = [
            p for p in all_deps
            if p and p not in DOCKER_BASE_PACKAGES
            and not p.endswith("-dev")  # Debian: libfoo-dev → openEuler: libfoo-devel
            and ":" not in p            # 排除 apt 格式 lib:amd64
        ]

        if self._extra_packages:
            logger.info(f"[Runner] 容器运行时将安装: {self._extra_packages}")

        # 构建基础镜像（已存在则跳过）
        success = self.docker.build_image(self.dockerfile_path)

        if not success:
            raise RuntimeError("测试镜像构建失败")

        self._image_ready = True

    def _analyze_dependencies(self, test_dir: str, test_files: list[dict]) -> set:
        """从测试文件的 #include 推断系统依赖

        非标准头文件返回 yum file-provides 模式（如 '*/uuid.h'），
        让 yum 自动解析正确的 -devel 包，不再手动维护映射表。
        """
        include_re = re.compile(r'#include\s*<([^>]+)>')

        headers: set[str] = set()
        for tf in test_files:
            if tf.get("type") != "c":
                continue
            filepath = os.path.join(test_dir, tf.get("filename", ""))
            try:
                with open(filepath, encoding="utf-8") as f:
                    content = f.read()
            except Exception:
                continue
            headers.update(include_re.findall(content))

        # 过滤：标准 C/POSIX 头文件 + 项目自身头文件（用引号 include）
        # 注意: sys/X.h, linux/X.h 等不生成 yum provides 模式
        # （yum install '*/sys/capability.h' 会装错包如 dietlibc-devel）
        # 这些头文件由项目的 -devel 包提供，已在 _prepare_image 中处理
        _sys_prefixes = tuple(f"{d}/" for d in SYS_HEADER_DIRS)
        deps = set()
        for h in headers:
            if h not in STANDARD_C_HEADERS and not h.startswith(_sys_prefixes):
                deps.add(f"*/{h}")
        return deps

    def _format_failures(self, failures: list[dict]) -> list[dict]:
        """格式化失败信息（供 designer 修复使用）"""
        formatted = []
        for f in failures:
            formatted.append({
                "filename": f.get("filename", "unknown"),
                "phase": f.get("phase", "unknown"),
                "exit_code": f.get("exit_code", -1),
                "error": (f.get("stderr", "") or f.get("stdout", ""))[:1000],
                "type": "compile_error" if f.get("phase") == "compile" else "runtime_error",
                "detail": self._summarize_error(f),
                "suggestion": "请修复代码中的错误",
            })
        return formatted

    def _summarize_error(self, failure: dict) -> str:
        """生成错误摘要（shell 测试只保留 FAIL 行，避免 PASS 行占满截断空间）"""
        phase = failure.get("phase", "unknown")
        filename = failure.get("filename", "unknown")
        raw = failure.get("stderr", "") or failure.get("stdout", "")

        if phase != "compile":
            # 无论是 .sh 还是 .c，运行阶段都优先提取关键报错行
            lines = raw.split("\n")
            important = [
                ln for ln in lines
                if ln.startswith("FAIL:") or "通过" in ln or ln.startswith("===") or 
                   "Assertion" in ln or "Segmentation fault" in ln or "Aborted" in ln
            ]
            if important:
                error = "\n".join(important)[:1000]
            else:
                # 如果没有特殊标记，取最后 500 字符（运行结果总是在最后），而不是最前面的编译警告
                error = raw[-500:] if len(raw) > 500 else raw
        else:
            # 编译阶段，取最前面的错误原因
            error = raw[:1000]

        if phase == "compile":
            return f"编译失败 ({filename}): {error}"
        else:
            return f"执行失败 ({filename}, exit={failure.get('exit_code', -1)}): {error}"

    def rebuild_image(self):
        """强制重新构建镜像（例如依赖变化后）"""
        self._image_ready = False
        # 清理旧镜像
        self.docker.cleanup()
