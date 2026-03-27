"""Reviewer Agent

审查生成的测试用例。
四阶段：覆盖性检查 → 静态语法 → 知识库匹配 → LLM 语义审查。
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
    TIMEOUT_SHELLCHECK,
    sanitize_name,
    test_file_prefix,
)
from knowledge import load_knowledge, query_knowledge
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

        # 阶段 1: 覆盖性检查（确定性：文件名匹配）
        logger.info("[Reviewer] 阶段 1: 覆盖性检查")
        coverage_result = self._check_coverage(interfaces, test_dir)
        coverage_issues = coverage_result.get("issues", [])
        all_issues.extend(coverage_issues)
        logger.info(f"[Reviewer] 覆盖性检查: {len(coverage_issues)} 个问题")

        # 阶段 2: 静态语法检查（确定性：正则 + bash -n + ShellCheck）
        logger.info("[Reviewer] 阶段 2: 静态语法检查")
        syntax_issues = self._check_syntax(test_dir)
        all_issues.extend(syntax_issues)
        logger.info(f"[Reviewer] 语法检查: {len(syntax_issues)} 个问题")

        # 阶段 3: 知识库匹配（确定性：已知问题回查，0 token）
        logger.info("[Reviewer] 阶段 3: 知识库匹配")
        knowledge_issues = self._check_known_issues(test_dir)
        all_issues.extend(knowledge_issues)
        logger.info(f"[Reviewer] 知识库匹配: {len(knowledge_issues)} 个问题")

        # 阶段 4: LLM 语义审查（只聚焦确定性检查无法覆盖的逻辑问题）
        logger.info("[Reviewer] 阶段 4: LLM 语义审查")
        code_result = self._check_code_quality(test_dir)
        code_issues = code_result.get("issues", [])
        all_issues.extend(code_issues)
        logger.info(f"[Reviewer] LLM 审查: {len(code_issues)} 个问题")

        # 去重 + 过滤
        all_issues = self._dedup_issues(all_issues)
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

    @staticmethod
    def _extract_interface_from_filename(filename: str) -> str:
        """从测试文件名提取目标接口名

        test_cap_set_flag_fun.001.c → cap_set_flag
        test_cap_init_abn.001.sh → cap_init
        """
        base = filename
        # 去扩展名
        for ext in (".c", ".sh", ".md"):
            if base.endswith(ext):
                base = base[:-len(ext)]
        # 去编号 .001
        base = re.sub(r'\.\d+$', '', base)
        # 去类型后缀 _fun / _abn
        for cat in TEST_CATEGORY_KEYS:
            if base.endswith(f"_{cat}"):
                base = base[:-len(cat) - 1]
                break
        # 去 test_ 前缀
        if base.startswith("test_"):
            base = base[5:]
        return base

    def _check_syntax(self, test_dir: str) -> list[dict]:
        """静态语法检查（bash -n for shell, 基本检查 for C）"""
        issues = []

        for filename in os.listdir(test_dir):
            filepath = os.path.join(test_dir, filename)
            if not os.path.isfile(filepath):
                continue

            if filename.endswith(".sh"):
                # bash -n 语法检查 + 确定性验证
                sh_issues = self._check_shell_syntax(filename, filepath)
                issues.extend(sh_issues)

            elif filename.endswith(".c"):
                # 基本 C 语法检查 + 反模式检测 + 确定性验证
                c_issues = self._check_c_basic(filename, filepath)
                issues.extend(c_issues)

        return issues

    def _check_shell_syntax(self, filename: str, filepath: str) -> list[dict]:
        """Shell 脚本：bash -n 语法检查 + 确定性验证"""
        issues: list[dict] = []
        try:
            with open(filepath, encoding="utf-8") as f:
                content = f.read()

            # 检查是否使用了共享测试库
            sh_lib = TEST_LIB_FILES[1]  # lib_test.sh
            if sh_lib not in content and ("assert_eq" in content or "test_end" in content):
                issues.append({
                    "type": "missing_shared_lib",
                    "severity": "high",
                    "file": filename,
                    "detail": "未使用共享测试库，自行定义了测试函数",
                    "suggestion": '删除自定义的测试函数，改为 source "$(dirname "$0")/../lib/lib_test.sh"',
                })

            # P1 确定性验证: 断言充分性
            assert_count = len(re.findall(r'\bassert_(?:eq|ok|fail|contains)\b', content))
            if assert_count == 0:
                issues.append({
                    "type": "no_assertion",
                    "severity": "high",
                    "file": filename,
                    "detail": "Shell 测试脚本没有任何断言（assert_eq/assert_ok/assert_fail/assert_contains）",
                    "suggestion": "添加至少一个断言来验证被测接口的行为",
                })

            # P1 确定性验证: 目标 API 调用检查
            iface_name = self._extract_interface_from_filename(filename)
            if iface_name and iface_name not in content:
                issues.append({
                    "type": "target_api_missing",
                    "severity": "high",
                    "file": filename,
                    "detail": f"Shell 测试未调用目标接口 '{iface_name}'",
                    "suggestion": f"测试应调用 {iface_name} 并验证其行为",
                })

            # bash -n 语法检查
            result = subprocess.run(
                ["bash", "-n", filepath],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SHELL_SYNTAX,
            )
            if result.returncode != 0:
                issues.append({
                    "type": "syntax_error",
                    "severity": "high",
                    "file": filename,
                    "detail": f"Shell 语法错误: {result.stderr.strip()}",
                    "suggestion": "修复 shell 脚本的语法错误",
                })

            # ShellCheck 静态分析（比 bash -n 更严格）
            issues.extend(self._run_shellcheck(filename, filepath))

        except Exception as e:
            logger.warning(f"Shell 语法检查失败 {filename}: {e}")
        return issues

    @staticmethod
    def _run_shellcheck(filename: str, filepath: str) -> list[dict]:
        """用 ShellCheck 做 Shell 脚本静态分析

        输出 JSON 格式，只报告 warning 及以上级别。
        若 shellcheck 未安装则静默跳过。
        """
        try:
            result = subprocess.run(
                ["shellcheck", "-f", "json", "-S", "warning", filepath],
                capture_output=True,
                text=True,
                timeout=TIMEOUT_SHELLCHECK,
            )
        except FileNotFoundError:
            # shellcheck 未安装，静默跳过
            return []
        except Exception as e:
            logger.warning(f"ShellCheck 执行失败 {filename}: {e}")
            return []

        if not result.stdout or not result.stdout.strip():
            return []

        issues: list[dict] = []
        try:
            findings = json.loads(result.stdout)
            for finding in findings:
                level = finding.get("level", "warning")
                severity = "high" if level == "error" else "medium"
                msg = finding.get("message", "")
                line = finding.get("line", 0)
                code = finding.get("code", 0)
                issues.append({
                    "type": "shellcheck",
                    "severity": severity,
                    "file": filename,
                    "detail": f"SC{code} (L{line}): {msg}",
                    "suggestion": f"参考 https://www.shellcheck.net/wiki/SC{code}",
                })
        except json.JSONDecodeError:
            logger.warning(f"ShellCheck JSON 解析失败 {filename}")

        return issues

    def _check_c_basic(self, filename: str, filepath: str) -> list[dict]:
        """基本 C 代码检查 + 反模式检测（纯正则，0 token 消耗）"""
        issues: list[dict] = []
        try:
            with open(filepath, encoding="utf-8") as f:
                content = f.read()

            # --- 原有检查（收集所有问题，不 early return）---
            if "main" not in content and "int main" not in content:
                issues.append({
                    "type": "missing_main",
                    "severity": "high",
                    "file": filename,
                    "detail": "C 文件缺少 main() 函数",
                    "suggestion": "添加 int main() 函数",
                })

            for lib in FORBIDDEN_TEST_FRAMEWORKS:
                if lib in content:
                    issues.append({
                        "type": "forbidden_dependency",
                        "severity": "high",
                        "file": filename,
                        "detail": f"使用了禁止的外部测试框架: {lib}",
                        "suggestion": "使用内置的 TEST_ASSERT 宏替代外部测试框架",
                    })

            if TEST_LIB_C_INCLUDE not in content:
                if "#define TEST_ASSERT" in content or "#define TEST_START" in content:
                    issues.append({
                        "type": "missing_shared_lib",
                        "severity": "high",
                        "file": filename,
                        "detail": "未使用共享测试库，自行定义了测试宏",
                        "suggestion": '删除自定义的测试宏，改为 #include "../lib/lib_test.h"',
                    })

            # --- 反模式静态检测（从 286 条 review issue 提取的 7 大模式）---
            issues.extend(self._check_anti_patterns(filename, content))

            # --- P1 确定性验证 ---

            # 断言充分性: C 测试必须有至少 1 个 TEST_ASSERT
            assert_count = len(re.findall(r'\bTEST_ASSERT\s*\(', content))
            if assert_count == 0:
                issues.append({
                    "type": "no_assertion",
                    "severity": "high",
                    "file": filename,
                    "detail": "C 测试没有任何 TEST_ASSERT 断言",
                    "suggestion": "添加至少一个 TEST_ASSERT(condition, message) 验证被测接口的行为",
                })

            # 目标 API 调用检查: 测试文件必须包含目标函数调用
            iface_name = self._extract_interface_from_filename(filename)
            if iface_name and not re.search(rf'\b{re.escape(iface_name)}\s*\(', content):
                issues.append({
                    "type": "target_api_missing",
                    "severity": "high",
                    "file": filename,
                    "detail": f"C 测试未调用目标接口 {iface_name}()",
                    "suggestion": f"测试应调用 {iface_name}() 并用 TEST_ASSERT 验证其行为",
                })

        except Exception as e:
            logger.warning(f"C 基本检查失败 {filename}: {e}")

        return issues

    @staticmethod
    def _check_anti_patterns(filename: str, content: str) -> list[dict]:
        """正则检测 C 用例中的反复出现的反模式"""
        issues: list[dict] = []

        # 7a: TEST_END() 返回值未被 return
        if re.search(r'TEST_END\(\)\s*;\s*\n\s*return\s+0', content):
            issues.append({
                "type": "logic_error",
                "severity": "high",
                "file": filename,
                "detail": "TEST_END() 返回值被忽略，main 直接 return 0 导致测试永远 PASS",
                "suggestion": "改为 return TEST_END();",
            })

        # 7d: longjmp in signal handler
        if re.search(r'void\s+\w*handler\w*.*\{[^}]*longjmp', content, re.DOTALL):
            issues.append({
                "type": "safety_issue",
                "severity": "high",
                "file": filename,
                "detail": "在信号处理函数中使用 longjmp 是未定义行为",
                "suggestion": "改用 fork() 隔离 crash 测试",
            })

        # 7e: exit() in fork child (should be _exit)
        if 'fork()' in content and re.search(r'\bexit\s*\(', content) and '_exit' not in content:
            issues.append({
                "type": "logic_error",
                "severity": "medium",
                "file": filename,
                "detail": "fork 子进程中使用 exit() 会 flush 父进程 stdio 缓冲",
                "suggestion": "改用 _exit() 避免缓冲区干扰",
            })

        # 7f: tautological assertion
        if re.search(r'TEST_ASSERT\s*\(\s*\(.*<.*\)\s*\|\|\s*\(.*==.*\)\s*\|\|\s*\(.*>.*\)', content):
            issues.append({
                "type": "logic_error",
                "severity": "high",
                "file": filename,
                "detail": "恒真断言 (x<0)||(x==0)||(x>0) 无实际检测效果",
                "suggestion": "断言应检查具体的期望值，如 TEST_ASSERT(x == 0)",
            })

        # 7g: SIGSEGC typo
        if 'SIGSEGC' in content:
            issues.append({
                "type": "syntax_error",
                "severity": "high",
                "file": filename,
                "detail": "SIGSEGC 不存在，应为 SIGSEGV（编译错误）",
                "suggestion": "将 SIGSEGC 改为 SIGSEGV",
            })

        # 7c: compare == ±1 (should check sign only)
        if re.search(r'compare.*==\s*-?1\b', content):
            issues.append({
                "type": "logic_error",
                "severity": "medium",
                "file": filename,
                "detail": "比较函数返回值不保证是 ±1（memcmp 可返回任意正/负值）",
                "suggestion": "改为检查符号: > 0 或 < 0",
            })

        # 7i: undefined macros (only TEST_ASSERT/TEST_START/TEST_END exist)
        for bad_macro in ("TEST_ASSERT_EQ", "TEST_ASSERT_NEQ", "TEST_ASSERT_NOT_NULL"):
            if bad_macro in content:
                issues.append({
                    "type": "syntax_error",
                    "severity": "high",
                    "file": filename,
                    "detail": f"{bad_macro} 未定义，lib_test.h 仅提供 TEST_ASSERT(cond, msg)",
                    "suggestion": "改用 TEST_ASSERT(condition, message)",
                })
                break  # 同一文件报一次即可

        return issues

    def _check_known_issues(self, test_dir: str) -> list[dict]:
        """知识库驱动检查：已知问题回查（0 token）

        用 knowledge.json 中的已知模式匹配当前文件，
        发现仍存在的问题直接报 issue，不需要 LLM。
        """
        knowledge = load_knowledge(test_dir)
        if not knowledge:
            return []

        issues: list[dict] = []
        for filename in os.listdir(test_dir):
            if not filename.endswith((".c", ".sh")):
                continue
            filepath = os.path.join(test_dir, filename)
            try:
                with open(filepath, encoding="utf-8") as f:
                    content = f.read()
            except Exception:
                continue

            iface_name = self._extract_interface_from_filename(filename)
            api_knowledge = query_knowledge(knowledge, api=iface_name)

            for entry in api_knowledge:
                pattern = entry.get("pattern", "")
                lesson = entry.get("lesson", "")

                # 按 pattern 做确定性匹配
                hit = False
                if pattern == "null_crash" and "longjmp" in content:
                    hit = True
                elif pattern == "framework_misuse":
                    for macro in ("TEST_ASSERT_EQ", "TEST_ASSERT_NEQ", "TEST_ASSERT_NOT_NULL"):
                        if macro in content:
                            hit = True
                            break
                elif (pattern == "assertion_logic" and re.search(r'TEST_ASSERT\s*\(\s*1\s*,', content)) or (pattern == "compile_error" and "implicit declaration" in content):
                    hit = True

                if hit:
                    issues.append({
                        "type": f"knowledge_{pattern}",
                        "severity": "high",
                        "file": filename,
                        "detail": f"[知识库] {lesson}",
                        "suggestion": lesson,
                    })

        return issues

    @staticmethod
    def _dedup_issues(issues: list[dict]) -> list[dict]:
        """按 (file, type) 去重，保留首次出现的 issue"""
        # 先过滤非 dict
        issues = [i for i in issues if isinstance(i, dict)]
        seen: set[tuple[str, str]] = set()
        deduped: list[dict] = []
        for issue in issues:
            key = (issue.get("file", ""), issue.get("type", ""))
            if key not in seen:
                seen.add(key)
                deduped.append(issue)
        return deduped

    def _check_code_quality(self, test_dir: str) -> dict:
        """用 LLM 做代码逻辑审查"""
        # 收集所有代码文件内容
        code_files = {}
        for filename in sorted(os.listdir(test_dir)):
            if filename.endswith((".c", ".sh")):
                filepath = os.path.join(test_dir, filename)
                try:
                    with open(filepath, encoding="utf-8") as f:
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
            batch_num = i // batch_size + 1
            total_batches = (len(file_items) + batch_size - 1) // batch_size
            batch_names = ", ".join(batch.keys())
            logger.info(
                f"[Reviewer] LLM 审查 [{batch_num}/{total_batches}]: {batch_names}"
            )
            files_text = "\n\n".join(
                f"### {name}\n```{'c' if name.endswith('.c') else 'bash'}\n{content}\n```"
                for name, content in batch.items()
            )

            user_message = f"""请审查以下测试代码的**语义逻辑**。

注意：以下问题已由静态检查覆盖，**不要重复报告**：
- 语法错误（括号、分号等）
- 反模式（longjmp、TEST_ASSERT_EQ、恒真断言）
- 框架误用（缺少 lib_test.h、自定义宏）
- 断言缺失（无 TEST_ASSERT）
- 目标 API 未调用

只聚焦：
1. 断言逻辑是否正确验证了期望行为
2. 边界条件是否覆盖（NULL、空、零、最大值）
3. 资源管理（malloc/free 配对、文件关闭）
4. fork 隔离是否正确（子进程测试 + 父进程验证）

{files_text}

请按照要求的 JSON 格式返回审查结果。
"""
            messages = [
                {"role": "system", "content": self._code_prompt},
                {"role": "user", "content": user_message},
            ]

            try:
                result = self.llm.chat_json(messages)
                # 防御纵深: 只接受 dict 元素，过滤嵌套 list/str 等畸形数据
                if isinstance(result, list):
                    all_issues.extend(i for i in result if isinstance(i, dict))
                elif isinstance(result, dict):
                    items = result.get("issues", [])
                    all_issues.extend(i for i in items if isinstance(i, dict))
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
