"""Designer Agent

基于接口分组生成全量测试用例。
生成文本用例 (.md) 和自动化用例 (.c/.sh)，一一对应。

策略：
  - 按分组生成：每个 InterfaceGroup 生成一套测试（text + code）
  - 覆盖率补充：按单接口精确补充（supplement）
  - 支持并发调用 LLM，通过 config.designer.concurrency 控制并发数
  - 避免单次返回大 JSON 被 max_tokens 截断
"""

import json
import logging
import os
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict

from agents.base import BaseAgent
from constants import (
    ACTIVE_CATEGORIES,
    DEFAULT_CONCURRENCY,
    GROUP_TYPE_CLI_OPTIONS,
    INTERFACE_TYPE_API,
    INTERFACE_TYPE_CLI,
    TEST_CATEGORIES,
    TEST_CATEGORY_KEYS,
    TEST_LIB_FILES,
    extract_category_from_filename,
    extract_interface_from_filename,
    load_skill_guide,
    make_test_prefix,
    render_template,
    sanitize_name,
)
from coverage import find_source_file
from knowledge import load_knowledge, query_knowledge
from llm_client import LLMClient
from models import InterfaceCatalog, InterfaceGroup, InterfaceInfo
from utils.context_builder import build_interface_context, format_context_for_prompt

logger = logging.getLogger(__name__)


class DesignerAgent(BaseAgent):
    """测试用例生成 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str, concurrency: int = DEFAULT_CONCURRENCY):
        super().__init__(llm, prompts_dir)
        self.concurrency = max(1, concurrency)
        # 文本和代码的公共基座
        text_common = self._load_prompt("designer_text_common.md")

        from rules import generate_forbidden_patterns
        fix_rules = generate_forbidden_patterns()

        code_api_common = self._load_prompt("designer_code_api_common.md").replace(
            "{{FIX_RULES}}", fix_rules
        )
        self._shared_rules = code_api_common

        code_cli_common = self._load_prompt("designer_code_cli_common.md").replace(
            "{{FIX_RULES}}", fix_rules
        )

        # 初始设计两阶段
        raw_text_prompt = self._load_prompt("designer_text_raw.md")
        self._text_prompt = raw_text_prompt.replace("{{TEXT_COMMON}}", text_common)

        raw_code_api = self._load_prompt("designer_code_api_raw.md")
        self._code_api_prompt = raw_code_api.replace("{{CODE_COMMON}}", code_api_common)

        raw_code_cli = self._load_prompt("designer_code_cli_raw.md")
        self._code_cli_prompt = raw_code_cli.replace("{{CODE_CLI_COMMON}}", code_cli_common)

        # 覆盖率补充设计两阶段
        raw_sup_text = self._load_prompt("designer_text_cov.md")
        self._sup_text_prompt = raw_sup_text.replace("{{TEXT_COMMON}}", text_common)

        raw_sup_code = self._load_prompt("designer_code_api_cov.md")
        self._sup_code_prompt = raw_sup_code.replace("{{CODE_COMMON}}", code_api_common)

        # 文件写入锁（虽然文件名不同，但保护目录级操作）
        self._write_lock = threading.Lock()
        # 合法接口白名单
        self._valid_interfaces: set[str] = set()

    @staticmethod
    def _split_group_text(text_content: str, n_cases: int) -> list[str]:
        """将组级文本设计拆分为每个用例独立的文本。

        按 '# Test Case:' 分隔符切割。如果切不出 n_cases 段，
        回退到整段复制（保持兼容）。
        """
        if not text_content or n_cases <= 0:
            return [text_content] * max(n_cases, 1)

        # 用 '---' + '\n# Test Case:' 组合作为分隔符
        parts = re.split(r'\n---\s*\n(?=# Test Case:)', text_content)
        if len(parts) == n_cases:
            return [p.strip() for p in parts]

        # fallback: 只按 '# Test Case:' 切
        parts = re.split(r'(?=^# Test Case:)', text_content, flags=re.MULTILINE)
        parts = [p.strip() for p in parts if p.strip()]
        if len(parts) == n_cases:
            return parts

        # 切不出匹配数量 → 整体复制
        logger.debug(
            f"[Designer] text split: {len(parts)} parts vs {n_cases} cases, "
            f"falling back to full text"
        )
        return [text_content] * n_cases

    @staticmethod
    def _resolve_header_hint(
        interface: InterfaceInfo | None = None,
        catalog: InterfaceCatalog | None = None,
        filename: str = "",
    ) -> str:
        """从接口信息推导头文件提示，供 prompt 注入。

        两种调用方式：
        - 生成时：传 interface（精确）
        - 修复时：传 catalog + filename（反查）
        """
        if interface and interface.type == INTERFACE_TYPE_API and getattr(interface, "file", ""):
            return f"\n本接口实际声明于源文件的 `{interface.file}` 中，请务必 #include 对应的系统或项目头文件。"
        if catalog and filename:
            for iface in catalog.interfaces:
                if iface.type == INTERFACE_TYPE_API and getattr(iface, "file", ""):
                    safe = sanitize_name(iface.name)
                    if (filename.startswith(f"test_{safe}_")
                            or filename.startswith(f"test_cli_{safe}_")
                            or filename.startswith(f"test_api_{safe}_")):
                        return f"\n本接口实际声明于源文件的 `{iface.file}` 中，请务必 #include 对应的系统或项目头文件。"
        return ""

    def supplement(
        self,
        iface: InterfaceInfo,
        output_dir: str,
        coverage_gaps: list[dict],
        coverage_summary: dict | None = None,
        existing_test_files: list[dict] | None = None,
        structural: dict | None = None,
        project_path: str | None = None,
    ) -> list[dict]:
        """根据覆盖率 gaps 补充测试用例（两阶段: 文本 -> 代码）。"""
        if not coverage_gaps:
            return []

        iface_name = iface.name
        safe_name = sanitize_name(iface_name)
        self._valid_interfaces = {safe_name}

        # 确定下一个序号
        existing = existing_test_files or []
        max_seq = 1
        for tf in existing:
            fname = tf.get("filename", "")
            m = re.search(rf"test_{re.escape(safe_name)}_\w+\.(\d+)\.", fname)
            if m:
                max_seq = max(max_seq, int(m.group(1)))
        next_seq = max_seq + 1

        logger.info(f"[Designer] 覆盖率补充两阶段生成: {iface_name} ({len(coverage_gaps)} 个 gaps)")

        # 构建 api_context 一次，两个阶段共享 (R-2)
        api_context = ""
        if iface.type != INTERFACE_TYPE_CLI and structural and project_path:
            ctx = build_interface_context(iface_name, structural, project_path)
            api_context = format_context_for_prompt(ctx)

        # ── 阶段 1: 文本设计 ──
        text_content = self._supplement_text(
            iface, coverage_gaps, coverage_summary, existing,
            safe_name, structural, project_path, api_context
        )
        if not text_content:
            logger.warning(f"[Designer] 补充用例文本生成失败: {iface_name}")
            return []

        # ── 阶段 2: 代码实现 ──
        code_result = self._supplement_code(
            iface, safe_name, output_dir, existing, project_path, text_content, api_context
        )
        if not code_result:
            logger.warning(f"[Designer] 补充用例代码生成失败: {iface_name}")
            return []

        if isinstance(code_result, list):
            supplement_cases = code_result
        elif isinstance(code_result, dict):
            supplement_cases = code_result.get("cases", code_result.get("test_cases", [code_result]))
        else:
            logger.warning("[Designer] supplement: LLM 返回格式不可识别")
            return []

        # 规范化字段名，对齐 _write_test_files 的输入契约
        ext = "sh" if iface.type == INTERFACE_TYPE_CLI else "c"
        per_case_texts = self._split_group_text(text_content, len(supplement_cases))
        for i, tc in enumerate(supplement_cases):
            tc.setdefault("interface", iface_name)
            tc.setdefault("code_content", "")
            tc.setdefault("code_type", ext)
            tc.setdefault("category", "abn")
            if not tc.get("text_content"):
                tc["text_content"] = per_case_texts[i]
            # 模块 D: iface_type 从 code_type 推导
            tc["iface_type"] = INTERFACE_TYPE_CLI if tc.get("code_type") == "sh" else "api"

        os.makedirs(output_dir, exist_ok=True)
        self.deploy_libs(output_dir)
        return self._write_test_files(supplement_cases, output_dir, start_seq=next_seq)

    def _supplement_text(
        self,
        iface: InterfaceInfo,
        coverage_gaps: list[dict],
        coverage_summary: dict | None,
        existing: list[dict],
        safe_name: str,
        structural: dict | None,
        project_path: str | None,
        api_context: str = "",
    ) -> str:
        """生成补充用例的文本设计"""
        iface_name = iface.name

        # 构建各类上下文
        src_lines: dict[int, str] = {}
        if project_path and structural:
            proj_name = os.path.basename(os.path.abspath(project_path))
            src_file = find_source_file(iface_name, structural, proj_name)
            if src_file:
                src_local = src_file.replace(f"/workspace/{proj_name}", project_path)
                try:
                    with open(src_local, encoding="utf-8", errors="replace") as f:
                        for lineno, line in enumerate(f, 1):
                            src_lines[lineno] = line.rstrip()
                except OSError:
                    pass

        MAX_GAPS = 30
        branch_gaps = [g for g in coverage_gaps if g.get("type") == "branch"]
        line_gaps = [g for g in coverage_gaps if g.get("type") == "line"]
        cli_gaps = [g for g in coverage_gaps if g.get("type") not in ("branch", "line")]
        selected = cli_gaps + branch_gaps[:MAX_GAPS]
        if len(selected) < MAX_GAPS:
            selected += line_gaps[:MAX_GAPS - len(selected)]

        gaps_text = ""
        total_skipped = len(coverage_gaps) - len(selected)
        for i, gap in enumerate(selected, 1):
            if gap.get("type") in ("branch", "line"):
                lineno = gap["line"]
                code = src_lines.get(lineno, "")
                gaps_text += f"{i}. [{gap['type']}] Line {lineno}: `{code.strip()}`\n" if code else f"{i}. [{gap['type']}] Line {lineno}: {gap['detail']}\n"
            else:
                gaps_text += f"{i}. Option {gap.get('flag', '')}/{gap.get('long', '')}: {gap.get('desc', '')}\n"
        if total_skipped > 0:
            gaps_text += f"\n(... and {total_skipped} more uncovered items)\n"

        summary_text = ""
        if coverage_summary:
            lc = coverage_summary.get("lines_covered", 0)
            lt = coverage_summary.get("lines_total", 0)
            bc = coverage_summary.get("branches_covered", 0)
            bt = coverage_summary.get("branches_total", 0)
            summary_text = f"Lines: {lc}/{lt} covered. Branches: {bc}/{bt} covered."

        existing_files_text = ", ".join(
            tf["filename"] for tf in existing if tf["filename"].startswith(f"test_{safe_name}_")
        ) or "none"

        iface_type = "cli" if iface.type == INTERFACE_TYPE_CLI else "api"
        user_message = render_template(
            self._sup_text_prompt,
            IFACE_NAME=iface_name,
            IFACE_TYPE=iface_type,
            SAFE_NAME=safe_name,
            CATEGORY=TEST_CATEGORY_KEYS[0],
            EXISTING_FILES=existing_files_text,
            COVERAGE_SUMMARY=summary_text,
            COVERAGE_GAPS=gaps_text.strip(),
            API_CONTEXT=api_context,
        )

        messages = [
            {"role": "system", "content": "You are a senior test architect. Respond in markdown only."},
            {"role": "user", "content": user_message},
        ]
        logger.info(f"[Designer] 覆盖率补充 阶段1(文本设计): {iface_name}")
        content, _ = self.llm.chat(messages)
        return content

    def _supplement_code(
        self,
        iface: InterfaceInfo,
        safe_name: str,
        output_dir: str,
        existing: list[dict],
        project_path: str | None,
        text_content: str,
        api_context: str = "",
    ) -> dict | list | None:
        """基于补充文本用例生成测试代码"""
        iface_name = iface.name

        ref_code = ""
        for tf in existing:
            if tf["filename"].startswith(f"test_{safe_name}_"):
                ref_path = os.path.join(output_dir, tf["filename"])
                try:
                    with open(ref_path, encoding="utf-8") as f:
                        ref_code = f.read()
                    break
                except OSError:
                    pass

        user_message = render_template(
            self._sup_code_prompt,
            IFACE_NAME=iface_name,
            SAFE_NAME=safe_name,
            API_CONTEXT=api_context,
            REFERENCE_CODE=ref_code,
        )

        msg_content = f"{user_message}\n\n## Test Design to Implement\n\n{text_content}"
        messages = [
            {"role": "system", "content": "You are a test engineer. Return valid JSON only."},
            {"role": "user", "content": msg_content},
        ]
        logger.info(f"[Designer] 覆盖率补充 阶段2(代码生成): {iface_name}")
        return self.llm.chat_json(messages)

    def fix(
        self,
        catalog: InterfaceCatalog,
        output_dir: str,
        feedback: list[dict],
        structural: dict | None = None,
        project_path: str | None = None,
    ) -> list[dict]:
        """根据反馈修复测试用例

        Args:
            catalog: 接口清单（InterfaceCatalog）
            output_dir: 输出目录 ([proj]_test/)
            feedback: reviewer/runner 反馈的问题列表
            structural: tree-sitter 结构化分析数据（精准上下文用）
            project_path: 项目源码路径（精准上下文用）

        Returns:
            修复后的测试文件信息列表
        """
        self._structural = structural or {}
        self._project_path = project_path or ""
        self._knowledge = load_knowledge(output_dir)
        project_name = catalog.project
        self._valid_interfaces = {
            sanitize_name(i.name) for i in catalog.interfaces
        } - {""}
        os.makedirs(output_dir, exist_ok=True)

        logger.info(f"[Designer] 修复模式，{len(feedback)} 个问题需要修正")
        written_files = self._fix_test_cases(
            project_name, catalog, feedback, output_dir
        )

        logger.info(f"[Designer] 修复完成，写入 {len(written_files)} 个文件")
        return written_files

    def generate_group(
        self,
        project_name: str,
        group: InterfaceGroup,
        output_dir: str,
        structural: dict | None = None,
        project_path: str | None = None,
    ) -> list[dict]:
        """为接口分组生成测试用例

        CLI 分组：按选项组生成一个 .sh 覆盖组内所有选项
        API 分组：按生命周期生成一个 .c 覆盖组内所有 API
        """
        self._structural = structural or {}
        self._project_path = project_path or ""
        os.makedirs(output_dir, exist_ok=True)

        # 注册白名单（包括分组名和组内各接口名）
        self._valid_interfaces.add(sanitize_name(group.name))
        for iface in group.interfaces:
            self._valid_interfaces.add(sanitize_name(iface.name))

        # 选一个代表接口（用于 _generate_code 的签名/类型判断）
        primary = group.interfaces[0]

        logger.info(
            f"[Designer] 分组生成: {group.name} "
            f"({len(group.interfaces)} iface, {len(group.options)} opts)"
        )

        all_written: list[dict] = []
        for cat in ACTIVE_CATEGORIES:
            self._knowledge = load_knowledge(output_dir)
            try:
                # ── 阶段 1: 分组文本设计 ──
                text_content = self._generate_group_text(
                    project_name, group, cat,
                )
                if not text_content:
                    logger.warning(
                        f"[Designer] 分组文本生成失败: {group.name}/{cat}"
                    )
                    continue

                # ── 阶段 2: 代码生成（复用单接口的 _generate_code）──
                code_result = self._generate_code(
                    project_name, primary, cat, text_content
                )
                if not code_result:
                    logger.warning(
                        f"[Designer] 分组代码生成失败: {group.name}/{cat}，跳过"
                    )
                    continue

                # 处理 LLM 返回
                if isinstance(code_result, list):
                    test_cases = code_result
                else:
                    test_cases = code_result.get("test_cases", [])

                # 1:1 约束：每个文本设计只对应 1 个代码文件
                if len(test_cases) > 1:
                    logger.warning(
                        f"[Designer] {group.name}/{cat}: LLM 返回 "
                        f"{len(test_cases)} 个 test_case，只保留第 1 个"
                    )
                    test_cases = test_cases[:1]

                # 模块 B: 拆分组级文本为逐用例
                per_case_texts = self._split_group_text(text_content, len(test_cases))
                for i, tc in enumerate(test_cases):
                    if not tc.get("text_content"):
                        tc["text_content"] = per_case_texts[i]
                    tc["category"] = cat
                    tc["interface"] = group.name
                    # 模块 D: iface_type 从 code_type 推导
                    tc["iface_type"] = INTERFACE_TYPE_CLI if tc.get("code_type") == "sh" else "api"

                written = self._write_test_files(test_cases, output_dir)
                all_written.extend(written)
            except Exception as e:
                logger.error(
                    f"[Designer] 分组生成异常: {group.name}/{cat}: {e}"
                )

        logger.info(
            f"[Designer] 分组 {group.name} 完成，{len(all_written)} 个文件"
        )
        return all_written

    def _generate_group_text(
        self,
        project_name: str,
        group: InterfaceGroup,
        category: str,
    ) -> str:
        """为分组生成文本测试设计"""
        is_cli = group.group_type == GROUP_TYPE_CLI_OPTIONS
        primary = group.interfaces[0]
        safe_name = sanitize_name(group.name)
        cat_desc = TEST_CATEGORIES

        # 构建接口/选项文本
        if is_cli:
            # CLI 分组：列出本组覆盖的选项
            iface_text = json.dumps(asdict(primary), ensure_ascii=False, indent=2)
            opts_lines = []
            for opt in group.options:
                flag = opt.get("flag", "")
                long_opt = opt.get("long", "")
                desc = opt.get("desc", "")
                label = f"{flag}"
                if long_opt:
                    label += f", {long_opt}"
                opts_lines.append(f"- {label}: {desc}")
            interfaces_text = (
                f"## Interface\n\n{iface_text}\n\n"
                f"## Options to Cover in This Group\n\n"
                + "\n".join(opts_lines)
            )
        else:
            # API 分组：列出所有接口签名
            sigs = []
            for iface in group.interfaces:
                sig = json.dumps(asdict(iface), ensure_ascii=False, indent=2)
                sigs.append(f"### {iface.name}\n\n```json\n{sig}\n```")
            interfaces_text = "## Interfaces in This Group\n\n" + "\n\n".join(sigs)

        # CLI block
        cli_block = ""
        if is_cli:
            cmd = primary.command or primary.name
            usage = primary.usage or ""
            if usage:
                cli_block = (
                    f"\n## CLI Testing Strategy\n\n"
                    f"This is a **command-line tool** `{cmd}`. "
                    f"Tests must use **Shell scripts (.sh)**.\n\n"
                    f"### Actual Help Output (from `{cmd} --help`)\n"
                    f"```\n{usage}\n```\n\n"
                    f"**IMPORTANT**: Only use flags/options shown above. "
                    f"Do NOT assume any flag exists if it is not listed.\n"
                    f"- Test each option in this group; "
                    f"verify exit codes and stdout/stderr\n"
                )
            else:
                cli_block = (
                    f"\n## CLI Testing Strategy\n\n"
                    f"This is a **command-line tool** `{cmd}`. "
                    f"Tests must use **Shell scripts (.sh)**.\n"
                    f"- Test each option in this group at least once\n"
                    f"- Verify exit codes and stdout/stderr\n"
                    f"- Use temporary files, clean up after test\n"
                )

        # API context
        api_context = ""
        if not is_cli and self._structural and self._project_path:
            ctx = build_interface_context(
                primary.name, self._structural, self._project_path
            )
            ctx_text = format_context_for_prompt(ctx)
            if ctx_text:
                api_context = f"\n{ctx_text}\n"

        # Skill guide
        skill_block = ""
        skill_guide = load_skill_guide(category)
        if skill_guide:
            skill_block = f"\n## {cat_desc.get(category, category)} Design Guide\n\n{skill_guide}\n"

        user_message = render_template(
            self._text_prompt,
            PROJECT_NAME=project_name,
            GROUP_NAME=group.name,
            GROUP_DESC=group.description,
            GROUP_TYPE=group.group_type,
            INTERFACES_TEXT=interfaces_text,
            CLI_BLOCK=cli_block,
            API_CONTEXT=api_context,
            SKILL_BLOCK=skill_block,
            SAFE_NAME=safe_name,
            CATEGORY=category,
            CATEGORY_DESC=cat_desc.get(category, category),
            LIFECYCLE=group.lifecycle or "N/A",
            IFACE_TYPE="cli" if is_cli else "api",
            # TEXT_COMMON 中引用的占位符
            IFACE_NAME=group.name,
            IFACE_TEXT=interfaces_text,
        )

        messages = [
            {"role": "system", "content": "You are a senior test architect. Respond in markdown only."},
            {"role": "user", "content": user_message},
        ]

        try:
            logger.info(f"[Designer] 分组文本设计: {group.name}/{category}")
            content, _ = self.llm.chat(messages)
            return content
        except Exception as e:
            logger.error(f"[Designer] 分组文本设计异常: {group.name}/{category}: {e}")
            return ""


    def deploy_libs(self, output_dir: str):
        """将公共测试库文件部署到共享目录 workspace/lib/"""
        # 共享 lib 目录在 output_dir 的同级
        lib_dir = os.path.join(os.path.dirname(output_dir), "lib")
        os.makedirs(lib_dir, exist_ok=True)

        templates_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "templates"
        )
        for lib_file in TEST_LIB_FILES:
            src = os.path.join(templates_dir, lib_file)
            dst = os.path.join(lib_dir, lib_file)
            if os.path.exists(src):
                shutil.copy2(src, dst)
                if lib_file.endswith(".sh"):
                    os.chmod(dst, 0o755)
        logger.info(f"[Designer] 公共测试库已部署到 {lib_dir}")


    def _generate_code(
        self,
        project_name: str,
        interface: InterfaceInfo,
        category: str,
        text_design: str,
    ) -> dict | None:
        """阶段 2: 基于文本设计生成可执行代码

        把阶段 1 的测试方案作为 "规格说明"，让 LLM 翻译成代码。
        """
        iface_name = interface.name
        safe_name = sanitize_name(iface_name)
        cat_desc = TEST_CATEGORIES

        user_message = f"""请根据以下测试设计方案，生成可执行的自动化测试代码。项目名: {project_name}

## 测试设计方案（必须严格遵循）

{text_design}

## 代码规范
"""
        # 注入跨轮次知识（已知问题）
        api_knowledge = query_knowledge(self._knowledge, api=iface_name)
        if api_knowledge:
            lessons = "\n".join(f"- {k['lesson']}" for k in api_knowledge)
            user_message += f"\n## 已知问题（来自前序轮次，必须避免）\n\n{lessons}\n\n"
            logger.info(f"[Designer] 注入 {len(api_knowledge)} 条已知问题到生成 prompt")

        # Phase 2 也注入 CLI help 文本，防止 LLM 幻觉不存在的 flag
        if interface.type == INTERFACE_TYPE_CLI and interface.usage:
            cmd = interface.command or interface.name
            user_message += (
                f"\n## CLI Help Output (from `{cmd} --help`)\n"
                f"```\n{interface.usage}\n```\n\n"
                f"**IMPORTANT**: Only use flags/options shown above. "
                f"Do NOT assume any flag exists if it is not listed.\n"
            )

        # manpage 注入（提供选项的详细语义说明，补充 --help 不够详尽的部分）
        if interface.type == INTERFACE_TYPE_CLI and interface.manpage:
            cmd = interface.command or interface.name
            user_message += (
                f"\n## Man Page (from `man {cmd}`)\n"
                f"```\n{interface.manpage}\n```\n\n"
                f"**Use the man page above to understand the precise semantics "
                f"of each option. Do NOT guess option behavior.**\n"
            )

        header_hint = ""
        hint = self._resolve_header_hint(interface=interface)
        if hint:
            header_hint = f"\n8.{hint}"

        user_message += f"""

1. CLI 相关测试优先使用 shell 脚本 (.sh)
2. API/库函数测试使用 C 代码 (.c)
3. C 代码必须 `#include "../lib/lib_test.h"`，使用 TEST_ASSERT(cond, msg)、TEST_START(name)、TEST_END() 宏，不要自己定义这些宏
4. Shell 脚本必须 `source "$(dirname "$0")/../lib/lib_test.sh"`，使用 test_start、assert_eq、assert_succ、assert_fail、test_end 函数
5. 用例编号: 使用 test_api_ 或 test_cli_ 前缀 + 接口名 + 类别
6. 必须覆盖上面测试设计方案中列出的所有测试点
7. 每个测试点对应设计方案中的一个步骤{header_hint}
"""
        # 根据接口类型选择对应的 prompt
        is_cli = interface.type == INTERFACE_TYPE_CLI
        code_type_hint = "sh" if is_cli else "c"
        system_prompt = self._code_cli_prompt if is_cli else self._code_api_prompt
        # CLI prompt 模板中 {{COMMAND}} 替换为实际命令名，防止 LLM 原样抄出
        if is_cli:
            cmd = interface.command or interface.name
            system_prompt = system_prompt.replace("{{COMMAND}}", cmd)
        user_message += f"""
**重要**: 上面的测试设计方案视为一个整体，请生成且仅生成 **1 个** test_case，将所有测试步骤合并到同一个代码文件中。

请返回 JSON:
```json
{{
  "test_cases": [
    {{
      "id": "test_{'cli' if is_cli else 'api'}_{safe_name}_{category}.001",
      "category": "{category}",
      "interface": "{iface_name}",
      "description": "{cat_desc.get(category, category)}",
      "code_type": "{code_type_hint}",
      "code_content": "完整的可执行代码（覆盖设计方案的所有测试步骤）"
    }}
  ]
}}
```
"""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        try:
            return self.llm.chat_json(messages)
        except Exception as e:
            logger.error(f"[Designer] 代码生成异常: {iface_name}/{category}: {e}")
            return None


    def _fix_test_cases(
        self,
        project_name: str,
        catalog: InterfaceCatalog,
        feedback: list[dict],
        output_dir: str,
    ) -> list[dict]:
        """根据反馈修复测试用例，支持并发"""
        # 按文件分组
        files_to_fix: dict[str, list[dict]] = {}
        generic_issues = []
        # 防御: feedback 可能含非 dict 元素（LLM 畸形数据或旧 state.json 残留）
        feedback = [i for i in feedback if isinstance(i, dict)]
        for issue in feedback:
            filename = issue.get("file", issue.get("filename", ""))
            if filename:
                files_to_fix.setdefault(filename, []).append(issue)
            else:
                generic_issues.append(issue)

        all_written: list[dict] = []
        all_written_lock = threading.Lock()

        # 并发修复文件
        if self.concurrency > 1 and len(files_to_fix) > 1:
            logger.info(f"[Designer] 并发修复 {len(files_to_fix)} 个文件，线程数: {self.concurrency}")
            with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                futures = {
                    executor.submit(
                        self._fix_one_file,
                        fn, issues, project_name, catalog, output_dir,
                        all_written, all_written_lock,
                    ): fn
                    for fn, issues in files_to_fix.items()
                }
                for future in as_completed(futures):
                    try:
                        future.result()
                    except Exception as e:
                        fn = futures[future]
                        logger.error(f"[Designer] 未预期异常修复 {fn}: {e}")
        else:
            # 串行模式
            for filename, issues in files_to_fix.items():
                self._fix_one_file(
                    filename, issues, project_name, catalog, output_dir,
                    all_written, all_written_lock,
                )

        # 处理通用问题（无特定文件的反馈，如覆盖性 gap）
        if generic_issues and not files_to_fix:
            logger.warning(
                f"[Designer] {len(generic_issues)} 个通用问题无法定位到具体文件，"
                f"将在下一轮组重试中处理。"
                f"详情: {[i.get('detail','') for i in generic_issues]}"
            )

        return all_written

    def _fix_one_file(
        self,
        filename: str,
        issues: list[dict],
        project_name: str,
        catalog: InterfaceCatalog,
        output_dir: str,
        all_written: list[dict],
        all_written_lock: threading.Lock,
    ) -> None:
        """修复单个文件（线程安全，可独立测试）"""
        logger.info(f"[Designer] 修复文件: {filename} ({len(issues)} 个问题)")
        filepath = os.path.join(output_dir, filename)
        existing = ""
        if os.path.isfile(filepath):
            with open(filepath, encoding="utf-8") as f:
                existing = f.read()

        issues_text = json.dumps(issues, ensure_ascii=False, indent=2)

        header_hint = ""
        hint = self._resolve_header_hint(catalog=catalog, filename=filename)
        if hint:
            header_hint = f"\n4.{hint}"

        # 注入精准上下文（函数签名、实现体、结构体定义、调用示例）
        ctx_block = ""
        iface_name = self._extract_interface_from_filename(filename)
        if iface_name and self._structural and self._project_path:
            ctx = build_interface_context(iface_name, self._structural, self._project_path)
            ctx_text = format_context_for_prompt(ctx)
            if ctx_text:
                ctx_block = f"\n{ctx_text}\n"

        # 注入跨轮次知识（修复阶段也需要知道已知陷阱）
        knowledge_block = ""
        if iface_name and self._knowledge:
            api_knowledge = query_knowledge(self._knowledge, api=iface_name)
            if api_knowledge:
                lessons = "\n".join(f"- {k['lesson']}" for k in api_knowledge)
                knowledge_block = f"\n## 已知问题（来自前序轮次，必须避免）\n\n{lessons}\n"
                logger.info(f"[Designer] 注入 {len(api_knowledge)} 条已知问题到修复 prompt")

        # 注入 CLI --help 文本（防止修复阶段幻觉不存在的 flag）
        # 分组文件名 (test_cli_setfattr_core_ops_...) 无法精确匹配单个接口，
        # 所以用 sanitize_name 子串匹配，收集组内所有接口的 usage
        usage_block = ""
        if iface_name and catalog:
            safe_iface = sanitize_name(iface_name)
            usage_parts = []
            for iface in catalog.interfaces:
                if not getattr(iface, "usage", ""):
                    continue
                safe = sanitize_name(iface.name)
                # 精确匹配 或 组名包含接口名
                if safe == safe_iface or safe in safe_iface:
                    usage_parts.append(
                        f"### `{iface.name} --help`\n```\n{iface.usage}\n```"
                    )
            if usage_parts:
                usage_block = (
                    "\n## CLI Help Output\n"
                    + "\n".join(usage_parts)
                    + "\n**ONLY use flags listed above. Using unlisted flags "
                    "will cause test failure.**\n"
                )

        user_message = f"""Fix the following test case. Project: {project_name}

## Filename
{filename}

## Error Report
{issues_text}

## Current Code
```
{existing}
```
{ctx_block}{knowledge_block}{usage_block}## Instructions

### Step 1: Diagnose Root Cause
Before writing any code, analyze the error output and determine the ROOT CAUSE:
- **Wrong flag/option?** Check the CLI help output above. Only use flags that actually exist.
- **Wrong API usage?** Check the function signature and parameters in the context above.
- **Assertion logic error?** The test expectation may be wrong, not the code under test.
- **Output format mismatch?** Compare expected vs actual output in the error. The command may return decorated output (headers, byte counts, metadata) instead of raw values. Parse or grep the output correctly.
- **Environment limitation?** (e.g. Operation not permitted) → Redesign the test to avoid the limitation.
- **Compilation error?** Check #include paths and function signatures.

### Step 2: Fix
Based on your diagnosis, rewrite the test. Do NOT just retry the same approach.
1. Fix all reported problems
2. Return the complete fixed code
3. C code must #include "../lib/lib_test.h", Shell must source "../lib/lib_test.sh"{header_hint}

Return JSON:
```json
{{
  "test_cases": [
    {{
      "id": "test_id",
      "category": "{'/'.join(TEST_CATEGORY_KEYS)}",
      "interface": "interface_name",
      "description": "diagnosis and what was changed",
      "code_type": "c or sh",
      "text_content": "updated md content (if any)",
      "code_content": "complete fixed code"
    }}
  ]
}}
```
"""
        messages = [
            {"role": "system", "content": self._code_api_prompt},
            {"role": "user", "content": user_message},
        ]

        try:
            result = self.llm.chat_json(messages)
            # LLM 偶尔直接返回 [{...}] 而非 {"test_cases": [{...}]}
            if isinstance(result, list):
                test_cases = result
            else:
                test_cases = result.get("test_cases", [])
            # 修复单个文件时只取第一个 test_case，多余的是 LLM 幻觉
            # （LLM 常把 abn+fun 塞在一次返回里，导致畸形文件名）
            if len(test_cases) > 1:
                logger.warning(
                    f"[Designer] 修复 {filename} 时 LLM 返回 "
                    f"{len(test_cases)} 个 test_case，只保留第 1 个"
                )
                test_cases = test_cases[:1]
            # 从原文件名推导 interface/category，强制覆写（BP-008 防护）
            orig_iface = self._extract_interface_from_filename(filename)
            orig_cat = self._extract_category_from_filename(filename)
            for tc in test_cases:
                if orig_iface:
                    tc["interface"] = orig_iface
                    self._valid_interfaces.add(sanitize_name(orig_iface))
                if orig_cat:
                    tc["category"] = orig_cat
            written = self._write_test_files(test_cases, output_dir)
            with all_written_lock:
                all_written.extend(written)
        except Exception as e:
            logger.error(f"[Designer] 修复 {filename} 失败: {e}")

    def _write_test_files(
        self, test_cases: list[dict], output_dir: str, start_seq: int = 1,
    ) -> list[dict]:
        """将测试用例写入文件（线程安全）

        Args:
            test_cases: LLM 返回的测试用例列表
            output_dir: 输出目录
            start_seq: 起始序号（默认 1，覆盖率补充时传入下一个可用序号）

        Returns:
            写入的文件信息列表
        """
        written = []
        seq = start_seq

        for tc in test_cases:
            tc_id = tc.get("id", "")
            category = tc.get("category", TEST_CATEGORY_KEYS[0])
            code_type = tc.get("code_type", "sh")
            text_content = tc.get("text_content", "")
            code_content = tc.get("code_content", "")

            # 规范化 tc_id：从 interface+category 重新推导，不信任 LLM 编的名字
            iface_name = tc.get("interface") or ""
            if not iface_name:
                logger.warning(
                    f"[Designer] 跳过: test_case 缺少 interface 字段, "
                    f"id={tc_id!r}"
                )
                continue
            safe_name = sanitize_name(iface_name)
            # 白名单校验：阻止 LLM 编造不在测试目标中的接口
            if self._valid_interfaces and safe_name not in self._valid_interfaces:
                logger.warning(
                    f"[Designer] 跳过: interface={iface_name!r} "
                    f"不在合法接口列表中（LLM 幻觉）"
                )
                continue
            iface_type = tc.get("iface_type", "")
            tc_id = make_test_prefix(safe_name, category, iface_type) + f".{seq:03d}"

            # 写入自动化用例
            code_ext = ".c" if code_type == "c" else ".sh"
            code_filename = f"{tc_id}{code_ext}"
            code_path = os.path.join(output_dir, code_filename)

            # 写入文本用例（始终保留设计文档）
            md_filename = f"{tc_id}.md"
            md_path = os.path.join(output_dir, md_filename)
            if text_content:
                with self._write_lock, open(md_path, "w", encoding="utf-8") as f:
                    f.write(text_content)
                written.append({"filename": md_filename, "type": "md"})

            # 写入代码（空时仅 warning，不阻断）
            if code_content:
                with self._write_lock:
                    with open(code_path, "w", encoding="utf-8") as f:
                        f.write(code_content)
                    if code_type == "sh":
                        os.chmod(code_path, 0o755)
                written.append({
                    "filename": code_filename,
                    "type": code_type,
                    "dependencies": tc.get("dependencies", []),
                })
            else:
                avail_keys = [k for k in tc if k not in ("interface", "category", "text_content")]
                logger.warning(
                    f"[Designer] {tc_id}: code_content 为空，仅写入 .md。"
                    f" LLM 返回的 keys: {avail_keys}"
                )
            seq += 1

        # 模块 C: md/code 配对校验
        md_ids = {w["filename"].rsplit(".", 1)[0] for w in written if w["type"] == "md"}
        code_ids = {w["filename"].rsplit(".", 1)[0] for w in written if w["type"] != "md"}
        orphan_md = md_ids - code_ids
        orphan_code = code_ids - md_ids
        if orphan_md:
            logger.warning(f"[Designer] 孤儿 .md (无代码): {orphan_md}")
        if orphan_code:
            logger.warning(f"[Designer] 孤儿代码 (无 .md): {orphan_code}")

        if written:
            names = ", ".join(w["filename"] for w in written)
            logger.info(f"[Designer] 写入 {len(written)} 个文件: {names}")
        return written

    _extract_interface_from_filename = staticmethod(extract_interface_from_filename)
    _extract_category_from_filename = staticmethod(extract_category_from_filename)

