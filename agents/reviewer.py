"""Reviewer Agent

审查生成的测试用例。
两阶段：覆盖性检查 + 代码质量检查。
"""

import json
import logging
import os
import re
import subprocess

from agents.base import BaseAgent
from constants import (
    FORBIDDEN_TEST_FRAMEWORKS,
    TEST_CATEGORY_KEYS,
    TEST_LIB_C_INCLUDE,
    TEST_LIB_FILES,
    TIMEOUT_SHELL_SYNTAX,
    sanitize_name,
    test_file_prefix,
)
from llm_client import LLMClient
from models import ReviewIssue, ReviewReport

logger = logging.getLogger(__name__)


class ReviewerAgent(BaseAgent):
    """测试用例审查 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str):
        super().__init__(llm, prompts_dir)
        self._text_prompt = self._load_prompt("reviewer_text.md")
        self._code_prompt = self._load_prompt("reviewer_code.md")

    def run(self, interfaces: dict, test_dir: str) -> dict:
        """执行审查

        Args:
            interfaces: 接口清单
            test_dir: 测试用例目录

        Returns:
            审查报告 dict (ReviewReport.to_dict())
        """
        logger.info("[Reviewer] 开始审查测试用例...")

        all_issues: list[dict] = []

        # 阶段 1: 覆盖性检查（LLM）
        logger.info("[Reviewer] 阶段 1: 覆盖性检查")
        coverage_result = self._check_coverage(interfaces, test_dir)
        coverage_issues = coverage_result.get("issues", [])
        all_issues.extend(coverage_issues)
        logger.info(f"[Reviewer] 覆盖性检查: {len(coverage_issues)} 个问题")

        # 阶段 2: 静态语法检查
        logger.info("[Reviewer] 阶段 2: 静态语法检查")
        syntax_issues = self._check_syntax(test_dir)
        all_issues.extend(syntax_issues)
        logger.info(f"[Reviewer] 语法检查: {len(syntax_issues)} 个问题")

        # 阶段 3: 代码逻辑检查（LLM）
        logger.info("[Reviewer] 阶段 3: 代码逻辑检查")
        code_result = self._check_code_quality(test_dir)
        code_issues = code_result.get("issues", [])
        all_issues.extend(code_issues)
        logger.info(f"[Reviewer] 代码检查: {len(code_issues)} 个问题")

        # 判断是否通过：所有 high/medium 问题都需要修复
        # 防御: LLM 偶尔返回嵌套 list 而非 dict，过滤掉
        valid_issues = [i for i in all_issues if isinstance(i, dict)]
        if len(valid_issues) != len(all_issues):
            logger.warning(f"[Reviewer] 过滤掉 {len(all_issues) - len(valid_issues)} 条畸形 issue（非 dict）")
            all_issues = valid_issues
        high_medium = [
            ReviewIssue.from_dict(i) for i in all_issues
            if i.get("severity", "medium") in ("high", "medium")
        ]
        status = "pass" if len(high_medium) == 0 else "fail"

        report = ReviewReport(
            status=status,
            total_issues=len(all_issues),
            high_medium_issues=len(high_medium),
            issues=high_medium,
        )

        logger.info(
            f"[Reviewer] 审查完成: {status.upper()} "
            f"(总问题 {len(all_issues)}, 需修复 {len(high_medium)})"
        )

        # 保存审查报告
        result = report.to_dict()
        report_path = os.path.join(test_dir, "review_report.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        return result

    def _check_coverage(self, interfaces: dict, test_dir: str) -> dict:
        """覆盖性检查：纯 Python 文件名匹配，不依赖 LLM"""
        test_files = set(self._list_test_files(test_dir))
        issues = []

        for iface in interfaces.get("interfaces", []):
            iface_name = iface.get("name", "unknown")
            safe_name = sanitize_name(iface_name)

            for cat in TEST_CATEGORY_KEYS:
                # 检查是否存在该接口+类型的测试文件
                prefix = test_file_prefix(safe_name, cat)
                has_code = any(
                    f.startswith(prefix) and f.endswith((".c", ".sh"))
                    for f in test_files
                )
                if not has_code:
                    issues.append({
                        "type": "coverage_gap",
                        "severity": "high",
                        "interface": iface_name,
                        "detail": f"接口 {iface_name} 缺少 {cat} 类型测试用例",
                        "suggestion": f"为 {iface_name} 生成 {cat} 类型的测试用例",
                    })

        # 检查 .md 是否有对应的 .c/.sh
        for f in test_files:
            if f.endswith(".md"):
                base = f[:-3]  # 去掉 .md
                has_code = any(
                    (base + ext) in test_files for ext in (".c", ".sh")
                )
                if not has_code:
                    issues.append({
                        "type": "missing_pair",
                        "severity": "medium",
                        "file": f,
                        "detail": f"{f} 没有对应的 .c 或 .sh 文件",
                        "suggestion": "生成对应的自动化测试代码",
                    })

        return {"status": "pass" if not issues else "fail", "issues": issues}

    def _check_syntax(self, test_dir: str) -> list[dict]:
        """静态语法检查（bash -n for shell, 基本检查 for C）"""
        issues = []

        for filename in os.listdir(test_dir):
            filepath = os.path.join(test_dir, filename)
            if not os.path.isfile(filepath):
                continue

            if filename.endswith(".sh"):
                # bash -n 语法检查
                issue = self._check_shell_syntax(filename, filepath)
                if issue:
                    issues.append(issue)

            elif filename.endswith(".c"):
                # 基本 C 语法检查（检查常见问题）
                issue = self._check_c_basic(filename, filepath)
                if issue:
                    issues.append(issue)

        return issues

    def _check_shell_syntax(self, filename: str, filepath: str) -> dict | None:
        """用 bash -n 检查 shell 脚本语法"""
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()

            # 检查是否使用了共享测试库
            sh_lib = TEST_LIB_FILES[1]  # lib_test.sh
            if sh_lib not in content:
                if "assert_eq" in content or "test_end" in content:
                    return {
                        "type": "missing_shared_lib",
                        "severity": "high",
                        "file": filename,
                        "detail": "未使用共享测试库，自行定义了测试函数",
                        "suggestion": '删除自定义的测试函数，改为 source "$(dirname "$0")/../lib/lib_test.sh"',
                    }

            result = subprocess.run(
                ["bash", "-n", filepath],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SHELL_SYNTAX,
            )
            if result.returncode != 0:
                return {
                    "type": "syntax_error",
                    "severity": "high",
                    "file": filename,
                    "detail": f"Shell 语法错误: {result.stderr.strip()}",
                    "suggestion": "修复 shell 脚本的语法错误",
                }
        except Exception as e:
            logger.warning(f"Shell 语法检查失败 {filename}: {e}")
        return None

    def _check_c_basic(self, filename: str, filepath: str) -> dict | None:
        """基本的 C 代码检查（不依赖编译器）"""
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                content = f.read()

            # 检查是否有 main 函数
            if "main" not in content and "int main" not in content:
                return {
                    "type": "missing_main",
                    "severity": "high",
                    "file": filename,
                    "detail": "C 文件缺少 main() 函数",
                    "suggestion": "添加 int main() 函数",
                }

            # 检查是否使用了外部测试框架
            forbidden_includes = FORBIDDEN_TEST_FRAMEWORKS
            for lib in forbidden_includes:
                if lib in content:
                    return {
                        "type": "forbidden_dependency",
                        "severity": "high",
                        "file": filename,
                        "detail": f"使用了禁止的外部测试框架: {lib}",
                        "suggestion": "使用内置的 TEST_ASSERT 宏替代外部测试框架",
                    }

            # 检查是否使用了共享测试库
            if TEST_LIB_C_INCLUDE not in content:
                # 检查是否自己定义了 TEST_ASSERT（造轮子）
                if "#define TEST_ASSERT" in content or "#define TEST_START" in content:
                    return {
                        "type": "missing_shared_lib",
                        "severity": "high",
                        "file": filename,
                        "detail": "未使用共享测试库，自行定义了测试宏",
                        "suggestion": '删除自定义的测试宏，改为 #include "../lib/lib_test.h"，使用 TEST_ASSERT(cond, msg)、TEST_START(name)、TEST_END() 宏',
                    }

        except Exception as e:
            logger.warning(f"C 基本检查失败 {filename}: {e}")

        return None

    def _check_code_quality(self, test_dir: str) -> dict:
        """用 LLM 做代码逻辑审查"""
        # 收集所有代码文件内容
        code_files = {}
        for filename in sorted(os.listdir(test_dir)):
            if filename.endswith((".c", ".sh")):
                filepath = os.path.join(test_dir, filename)
                try:
                    with open(filepath, "r", encoding="utf-8") as f:
                        content = f.read()
                    code_files[filename] = content
                except Exception as e:
                    logger.warning(f"读取测试文件失败 {filename}: {e}")

        if not code_files:
            return {"status": "pass", "issues": []}

        # 分批发给 LLM（每次最多 3 个文件，避免输出截断）
        all_issues = []
        file_items = list(code_files.items())
        batch_size = 3

        for i in range(0, len(file_items), batch_size):
            batch = dict(file_items[i : i + batch_size])
            files_text = "\n\n".join(
                f"### {name}\n```{'c' if name.endswith('.c') else 'bash'}\n{content}\n```"
                for name, content in batch.items()
            )

            user_message = f"""请审查以下测试代码的质量。

{files_text}

请按照要求的 JSON 格式返回审查结果。重点检查语法、逻辑和安全问题。
"""
            messages = [
                {"role": "system", "content": self._code_prompt},
                {"role": "user", "content": user_message},
            ]

            try:
                result = self.llm.chat_json(messages)
                # LLM 可能返回 {"issues": [...]} 或直接返回 [...]
                if isinstance(result, list):
                    all_issues.extend(result)
                elif isinstance(result, dict):
                    all_issues.extend(result.get("issues", []))
            except Exception as e:
                logger.warning(f"[Reviewer] 代码审查批次失败: {e}")

        return {"status": "pass" if not all_issues else "fail", "issues": all_issues}

    def _list_test_files(self, test_dir: str) -> list[str]:
        """列出测试目录中的所有测试文件"""
        files = []
        if not os.path.isdir(test_dir):
            return files
        for filename in sorted(os.listdir(test_dir)):
            if filename.startswith("test_") and filename.endswith(
                (".md", ".c", ".sh")
            ):
                files.append(filename)
        return files
