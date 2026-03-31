"""Reviewer Agent

审查生成的测试用例（仅检测不可自动修复的问题）。
四阶段：覆盖性检查 → 静态语法 → 知识库匹配 → LLM 语义审查。
确定性可修复问题由 auto_fixer 在审查前处理。
"""

import json
import logging
import os
import re
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from agents.base import BaseAgent
from constants import (
    TEST_CATEGORY_KEYS,
    TEST_LIB_FILES,
    TIMEOUT_SHELL_SYNTAX,
    TIMEOUT_SHELLCHECK,
    sanitize_name,
    test_file_prefix,
)
from knowledge import load_knowledge, query_knowledge
from llm_client import LLMClient
from models import ReviewIssue, ReviewReport, schema_example

logger = logging.getLogger(__name__)


class ReviewerAgent(BaseAgent):
    """测试用例审查 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str):
        super().__init__(llm, prompts_dir)
        raw_prompt = self._load_prompt("reviewer_code.md")
        # 从 dataclass 生成 JSON schema（唯一信源）
        issue_example = schema_example(ReviewIssue)
        schema_json = json.dumps({"issues": [issue_example]}, indent=2, ensure_ascii=False)
        self._code_prompt = raw_prompt.replace(
            "{{REVIEW_ISSUE_SCHEMA}}", f"```json\n{schema_json}\n```"
        )

    def run(self, interfaces: dict, test_dir: str, is_first_round: bool = True) -> dict:
        """执行审查

        Args:
            interfaces: 接口清单
            test_dir: 测试用例目录
            is_first_round: 是否为第1轮全量生成，仅第1轮执行 LLM 语义审查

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

        # 阶段 4: LLM 语义审查
        # 仅第1轮全量生成后执行；修复轮改动范围小，确定性检查已足够
        has_issues = len(all_issues) > 0
        if not is_first_round:
            logger.info(
                "[Reviewer] 阶段 4: 跳过 LLM 审查"
                "（修复轮仅依赖确定性检查）"
            )
        elif has_issues:
            logger.info(
                "[Reviewer] 阶段 4: 跳过 LLM 审查"
                f"（阶段 1-3 已有 {len(all_issues)} 个问题先修再审）"
            )
        else:
            logger.info("[Reviewer] 阶段 4: LLM 语义审查")
            code_result = self._check_code_quality(test_dir)
            code_issues = code_result.get("issues", [])
            all_issues.extend(code_issues)
            logger.info(f"[Reviewer] LLM 审查: {len(code_issues)} 个问题")

        # 去重；所有 issue 都是必须修复的确定性缺陷，无需分级
        all_issues = self._dedup_issues(all_issues)
        issues = [ReviewIssue.from_dict(i) for i in all_issues]
        status = "pass" if not issues else "fail"

        report = ReviewReport(
            status=status,
            total_issues=len(issues),
            issues=issues,
        )

        logger.info(
            f"[Reviewer] 审查完成: {status.upper()} (缺陷 {len(issues)})"
        )

        # 保存审查报告
        result = report.to_dict()
        report_path = os.path.join(test_dir, "review_report.json")
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)

        return result

    def review_interface(
        self,
        interface_name: str,
        interface_info: dict,
        test_dir: str,
        is_first_gen: bool = True,
    ) -> dict:
        """审查单个接口的测试用例（逐接口闭环模式）

        Args:
            interface_name: 接口名
            interface_info: 接口信息 dict（含 name 字段）
            test_dir: 测试用例目录
            is_first_gen: 是否为首次生成（首次做 LLM 审查，修复轮跳过）

        Returns:
            审查报告 dict (ReviewReport.to_dict())
        """
        safe_name = sanitize_name(interface_name)
        # 只处理该接口的文件
        target = set()
        for f in os.listdir(test_dir):
            if f.startswith(f"test_{safe_name}_") and f.endswith((".c", ".sh", ".md")):
                target.add(f)

        logger.info(f"[Reviewer] 审查接口 {interface_name} ({len(target)} 个文件)")

        all_issues: list[dict] = []

        # 阶段 1: 覆盖性（只检查该接口）
        single_iface = {"interfaces": [interface_info]}
        cov = self._check_coverage(single_iface, test_dir)
        all_issues.extend(cov.get("issues", []))

        # 阶段 2: 语法
        all_issues.extend(self._check_syntax(test_dir, target_files=target))

        # 阶段 3: 知识库
        all_issues.extend(self._check_known_issues(test_dir, target_files=target))

        # 阶段 4: LLM 审查（首次生成 + 无确定性问题时执行）
        if not is_first_gen:
            logger.info("[Reviewer] 跳过 LLM 审查（修复轮）")
        elif all_issues:
            logger.info(f"[Reviewer] 跳过 LLM 审查（已有 {len(all_issues)} 个确定性问题）")
        else:
            llm_result = self._check_code_quality(test_dir, target_files=target)
            all_issues.extend(llm_result.get("issues", []))

        all_issues = self._dedup_issues(all_issues)
        issues = [ReviewIssue.from_dict(i) for i in all_issues]
        status = "pass" if not issues else "fail"

        report = ReviewReport(
            status=status,
            total_issues=len(issues),
            issues=issues,
        )
        logger.info(
            f"[Reviewer] 接口 {interface_name}: {status.upper()} (缺陷 {len(issues)})"
        )
        return report.to_dict()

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
                    # 提取 interface 和 category，走 coverage_gap 同路径重新生成
                    iface_name = self._extract_interface_from_filename(f)
                    # 从文件名推断 category
                    cat = ""
                    for c in TEST_CATEGORY_KEYS:
                        if f"_{c}." in f:
                            cat = c
                            break
                    issues.append({
                        "type": "missing_pair",
                        "interface": iface_name,
                        "detail": f"接口 {iface_name} 的 {cat} 用例仅有 .md 缺少 .c/.sh（{f}）",
                        "suggestion": f"为 {iface_name} 重新生成 {cat} 类型的测试代码",
                    })
                    continue

                # .md↔.c 测试点数量一致性检查
                code_file = base + ".c" if (base + ".c") in test_files else base + ".sh"
                md_path = os.path.join(test_dir, f)
                code_path = os.path.join(test_dir, code_file)
                md_points = self._count_md_test_points(md_path)
                code_points = self._count_code_test_calls(code_path)
                if md_points > 0 and code_points > 0 and code_points < md_points:
                    issues.append({
                        "type": "design_code_mismatch",
                        "file": code_file,
                        "detail": (
                            f"{f} 设计了 {md_points} 个测试点，"
                            f"但 {code_file} 只实现了 {code_points} 个"
                        ),
                        "suggestion": "补充缺失的测试函数实现",
                    })

        return {"status": "pass" if not issues else "fail", "issues": issues}

    @staticmethod
    def _count_md_test_points(md_path: str) -> int:
        """计算 .md 中的测试点数量（支持两种格式）"""
        try:
            with open(md_path, encoding="utf-8") as f:
                content = f.read()
            # 格式 1: "### 测试点 N: ..."
            # 格式 2: "N. **...**"
            count = len(re.findall(r'^(?:### 测试点|\d+\. \*\*)', content, re.MULTILINE))
            return count
        except Exception:
            return 0

    @staticmethod
    def _count_code_test_calls(code_path: str) -> int:
        """计算 .c/.sh 中 @test_point 注解的数量"""
        try:
            with open(code_path, encoding="utf-8") as f:
                content = f.read()
            return len(re.findall(r'@test_point\s+\d+', content))
        except Exception:
            return 0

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

    def _check_syntax(self, test_dir: str, target_files: set[str] | None = None) -> list[dict]:
        """静态语法检查（bash -n for shell, 基本检查 for C）"""
        issues = []

        for filename in os.listdir(test_dir):
            if target_files and filename not in target_files:
                continue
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
                    "file": filename,
                    "detail": "未使用共享测试库，自行定义了测试函数",
                    "suggestion": '删除自定义的测试函数，改为 source "$(dirname "$0")/../lib/lib_test.sh"',
                })

            # P1 确定性验证: 断言充分性
            assert_count = len(re.findall(r'\bassert_(?:eq|ok|fail|contains)\b', content))
            if assert_count == 0:
                issues.append({
                    "type": "no_assertion",
                    "file": filename,
                    "detail": "Shell 测试脚本没有任何断言（assert_eq/assert_ok/assert_fail/assert_contains）",
                    "suggestion": "添加至少一个断言来验证被测接口的行为",
                })

            # P1 确定性验证: 目标 API 调用检查
            iface_name = self._extract_interface_from_filename(filename)
            if iface_name and iface_name not in content:
                issues.append({
                    "type": "target_api_missing",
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
                msg = finding.get("message", "")
                line = finding.get("line", 0)
                code = finding.get("code", 0)
                issues.append({
                    "type": "shellcheck",
                    "file": filename,
                    "detail": f"SC{code} (L{line}): {msg}",
                    "suggestion": f"参考 https://www.shellcheck.net/wiki/SC{code}",
                })
        except json.JSONDecodeError:
            logger.warning(f"ShellCheck JSON 解析失败 {filename}")

        return issues

    def _check_c_basic(self, filename: str, filepath: str) -> list[dict]:
        """C 代码静态检查（仅检测 auto_fixer 无法修复的问题）"""
        issues: list[dict] = []
        try:
            with open(filepath, encoding="utf-8") as f:
                content = f.read()

            # 缺 main() — 需要 LLM 生成
            if "main" not in content and "int main" not in content:
                issues.append({
                    "type": "missing_main",
                    "file": filename,
                    "detail": "C 文件缺少 main() 函数",
                    "suggestion": "添加 int main() 函数",
                })

            # 反模式检测（仅不可自动修复的模式）
            issues.extend(self._check_anti_patterns(filename, content))

            # 断言充分性: C 测试必须有至少 1 个 TEST_ASSERT
            assert_count = len(re.findall(r'\bTEST_ASSERT\s*\(', content))
            if assert_count == 0:
                issues.append({
                    "type": "no_assertion",
                    "file": filename,
                    "detail": "C 测试没有任何 TEST_ASSERT 断言",
                    "suggestion": "添加至少一个 TEST_ASSERT(condition, message) 验证被测接口的行为",
                })

            # 目标 API 调用检查（考虑文件名可能含项目名前缀）
            iface_name = self._extract_interface_from_filename(filename)
            if iface_name:
                # 逐步去掉 _ 前缀重试：libuuid_uuid_clear → uuid_clear → clear
                candidate = iface_name
                found = False
                while candidate and len(candidate) >= 4:
                    if re.search(rf'\b{re.escape(candidate)}\s*\(', content):
                        found = True
                        break
                    idx = candidate.find("_")
                    if idx == -1:
                        break
                    candidate = candidate[idx + 1:]
                if not found:
                    issues.append({
                        "type": "target_api_missing",
                        "file": filename,
                        "detail": f"C 测试未调用目标接口 {iface_name}()",
                        "suggestion": f"测试应调用 {iface_name}() 并用 TEST_ASSERT 验证其行为",
                    })

        except Exception as e:
            logger.warning(f"C 基本检查失败 {filename}: {e}")

        return issues

    @staticmethod
    def _check_anti_patterns(filename: str, content: str) -> list[dict]:
        """检测不可自动修复的反模式（可修复模式由 auto_fixer 处理）"""
        issues: list[dict] = []

        # longjmp in signal handler — 需要 fork 重写，不能自动修
        if re.search(r'void\s+\w*handler\w*.*\{[^}]*longjmp', content, re.DOTALL):
            issues.append({
                "type": "safety_issue",
                "file": filename,
                "detail": "在信号处理函数中使用 longjmp 是未定义行为",
                "suggestion": "改用 fork() 隔离 crash 测试",
            })

        # tautological assertion — 需要理解业务逻辑
        if re.search(r'TEST_ASSERT\s*\(\s*\(.*<.*\)\s*\|\|\s*\(.*==.*\)\s*\|\|\s*\(.*>.*\)', content):
            issues.append({
                "type": "logic_error",
                "file": filename,
                "detail": "恒真断言 (x<0)||(x==0)||(x>0) 无实际检测效果",
                "suggestion": "断言应检查具体的期望值，如 TEST_ASSERT(x == 0)",
            })

        # compare == ±1 — 需要理解 API 语义
        if re.search(r'compare.*==\s*-?1\b', content):
            issues.append({
                "type": "logic_error",
                "file": filename,
                "detail": "比较函数返回值不保证是 ±1（memcmp 可返回任意正/负值）",
                "suggestion": "改为检查符号: > 0 或 < 0",
            })

        # 内联测试：没有 @test_point 注解，但 main 里有 TEST_ASSERT
        # （测试逻辑应该拆成独立函数，不要内联在 main 里）
        if filename.endswith(".c"):
            has_test_point = "@test_point" in content
            has_assert_in_main = bool(re.search(
                r'int\s+main\s*\([^)]*\)\s*\{[^}]*TEST_ASSERT', content, re.DOTALL
            ))
            if not has_test_point and has_assert_in_main:
                issues.append({
                    "type": "structure_violation",
                    "file": filename,
                    "detail": "测试逻辑内联在 main() 中，缺少 @test_point 注解和独立测试函数",
                    "suggestion": "每个测试点拆成 static void test_xxx(void) 函数，"
                                  "main() 只调用这些函数",
                })

        return issues

    def _check_known_issues(self, test_dir: str, target_files: set[str] | None = None) -> list[dict]:
        """知识库驱动检查：已知问题回查（0 token）

        用 knowledge.json 中的已知模式匹配当前文件，
        发现仍存在的问题直接报 issue，不需要 LLM。
        """
        knowledge = load_knowledge(test_dir)
        if not knowledge:
            return []

        issues: list[dict] = []
        for filename in os.listdir(test_dir):
            if target_files and filename not in target_files:
                continue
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
                        "file": filename,
                        "detail": f"[知识库] {lesson}",
                        "suggestion": lesson,
                    })

        return issues

    @staticmethod
    def _dedup_issues(issues: list[dict]) -> list[dict]:
        """按 (file, type) 去重，过滤空壳 issue，保留首次出现的 issue"""
        issues = [i for i in issues if isinstance(i, dict)]
        seen: set[tuple[str, str]] = set()
        deduped: list[dict] = []
        for issue in issues:
            # 过滤空壳 issue（LLM 返回畸形嵌套结构时产生）
            if not issue.get("detail") and not issue.get("file"):
                logger.warning(f"[Reviewer] 丢弃空壳 issue: {issue}")
                continue
            key = (issue.get("file", ""), issue.get("type", ""))
            if key not in seen:
                seen.add(key)
                deduped.append(issue)
        return deduped

    def _check_code_quality(self, test_dir: str, target_files: set[str] | None = None) -> dict:
        """阶段 4: LLM 语义审查（同接口 fun+abn 配对调用，减少 LLM 调用次数）"""

        # 收集代码文件（可过滤）
        code_files: dict[str, str] = {}
        for filename in sorted(os.listdir(test_dir)):
            if target_files and filename not in target_files:
                continue
            if filename.endswith((".c", ".sh")):
                filepath = os.path.join(test_dir, filename)
                try:
                    with open(filepath, encoding="utf-8") as f:
                        code_files[filename] = f.read()
                except Exception as e:
                    logger.warning(f"读取测试文件失败 {filename}: {e}")

        if not code_files:
            return {"status": "pass", "issues": []}

        # 按接口分组：同一接口的 fun + abn 配对
        groups: dict[str, list[str]] = {}
        for name in code_files:
            iface = self._extract_interface_from_filename(name)
            groups.setdefault(iface, []).append(name)

        all_issues: list[dict] = []
        lock = threading.Lock()

        def review_group(filenames: list[str]) -> None:
            """审查一组文件（同接口的 fun+abn）"""
            # 拼接同接口测试代码
            sections = []
            for name in filenames:
                lang = "c" if name.endswith(".c") else "bash"
                sections.append(f"### {name}\n```{lang}\n{code_files[name]}\n```")

            code_block = "\n\n".join(sections)
            group_desc = " + ".join(filenames)

            user_message = f"""审查以下测试代码，**只报告 100% 确定的缺陷**。

已由静态检查覆盖，**禁止重复报告**：
- 语法错误、反模式、框架误用、断言缺失、目标 API 未调用

只报告你能**证明一定会失败**的问题：
1. 断言逻辑反转（测错误场景却 assert 成功）
2. 必然崩溃（malloc 返回 NULL 后立即解引用，无任何 check）
3. 资源泄漏导致测试无法清理（fd 未关闭阻塞后续测试）
4. fork 子进程未 _exit() 导致执行父进程代码
5. fun 和 abn 测试逻辑重复（同一接口的两个文件测了完全相同的场景）

**禁止报告**：
- "可能会"、"在某些平台上"、"一个好的 API 应该" — 这些是猜测，不是缺陷
- 缺少边界覆盖 — 那是覆盖率问题，不是代码缺陷
- 风格建议

如果你不确定，就不要报告。没有问题时返回 {{"issues": []}}

{code_block}
"""
            try:
                result = self.llm.chat_json([
                    {"role": "system", "content": self._code_prompt},
                    {"role": "user", "content": user_message},
                ])
                issues = []
                if isinstance(result, list):
                    issues = [i for i in result if isinstance(i, dict)]
                elif isinstance(result, dict):
                    issues = [i for i in result.get("issues", []) if isinstance(i, dict)]
                # 过滤空壳 issue：必须有 file + detail，否则 Designer 无法定位修复
                issues = [
                    i for i in issues
                    if i.get("file") or i.get("detail")
                ]
                # 补全 file 字段 + 打印摘要（单次遍历）
                for i in issues:
                    if not i.get("file") and len(filenames) == 1:
                        i["file"] = filenames[0]
                    logger.info(
                        f"[Reviewer] LLM 发现: {i.get('file', '?')} → {i.get('detail', '?')}"
                    )
                if issues:
                    with lock:
                        all_issues.extend(issues)
            except Exception as e:
                logger.warning(f"[Reviewer] LLM 审查 {group_desc} 失败: {e}")

        # 并发审查，每组一个 LLM 调用
        batch_groups = list(groups.values())
        logger.info(
            f"[Reviewer] LLM 审查 {len(code_files)} 个文件，"
            f"{len(batch_groups)} 组（按接口配对）"
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = {
                executor.submit(review_group, fnames): fnames
                for fnames in batch_groups
            }
            for future in as_completed(futures):
                fnames = futures[future]
                try:
                    future.result()
                except Exception as e:
                    logger.warning(f"[Reviewer] {fnames} 审查异常: {e}")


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
