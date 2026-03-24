"""Analyzer Agent

分析 C 项目源码，提取所有对外接口。
结合 tree-sitter 结构化解析和 LLM 语义理解。
"""

import json
import logging
import os

from llm_client import LLMClient
from utils.source_reader import (
    extract_interfaces_structural,
    get_project_summary,
    read_project,
)

logger = logging.getLogger(__name__)

# 发送给 LLM 的源码文件数量上限
MAX_SOURCE_FILES_FOR_LLM = 30
# 发给 LLM 的源码总字符上限
MAX_TOTAL_CHARS_FOR_LLM = 120000


class AnalyzerAgent:
    """接口提取 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str):
        self.llm = llm
        self.prompts_dir = prompts_dir
        self._system_prompt = self._load_prompt("analyzer.md")

    def _load_prompt(self, filename: str) -> str:
        path = os.path.join(self.prompts_dir, filename)
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    def run(self, project_path: str, output_dir: str) -> dict:
        """执行接口分析

        Args:
            project_path: 项目源码路径
            output_dir: 输出目录（[proj]_test/）

        Returns:
            接口清单 dict
        """
        project_name = os.path.basename(os.path.abspath(project_path))
        logger.info(f"[Analyzer] 开始分析项目: {project_name}")

        # 1. tree-sitter 结构化解析
        logger.info("[Analyzer] 执行 tree-sitter 结构化分析...")
        structural = extract_interfaces_structural(project_path)

        # 2. 读取源码文件
        logger.info("[Analyzer] 读取项目源文件...")
        files = read_project(project_path)
        project_summary = get_project_summary(project_path, files)

        # 3. 筛选最重要的文件发给 LLM
        selected_files = self._select_key_files(files)

        # 4. 构造 LLM 消息
        messages = self._build_messages(
            project_name, project_summary, structural, selected_files
        )

        # 5. 调用 LLM
        logger.info("[Analyzer] 调用 LLM 提取接口...")
        try:
            interfaces = self.llm.chat_json(messages)
        except Exception as e:
            logger.error(f"[Analyzer] LLM 接口提取失败: {e}")
            interfaces = {"interfaces": []}

        # 6. 补充 project name
        if "project" not in interfaces:
            interfaces["project"] = project_name

        # 7. 保存结果
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, "interfaces.json")
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(interfaces, f, ensure_ascii=False, indent=2)

        # 保存 tree-sitter 结构化数据
        structural_path = os.path.join(output_dir, "structural_analysis.json")
        with open(structural_path, "w", encoding="utf-8") as f:
            json.dump(structural, f, ensure_ascii=False, indent=2)

        interface_count = len(interfaces.get("interfaces", []))
        logger.info(f"[Analyzer] 提取完成，共 {interface_count} 个接口")
        logger.info(f"[Analyzer] 接口清单已保存: {output_path}")

        return interfaces

    def _select_key_files(self, files: dict) -> dict:
        """选取最重要的源文件发给 LLM（控制总量）"""
        selected = {}
        total_chars = 0

        # 按优先级排序：头文件 > main.c > 其他.c > 构建文件
        def priority(path):
            if path.endswith(".h"):
                return 0
            if "main" in path.lower():
                return 1
            if path.endswith(".c"):
                return 2
            return 3

        sorted_files = sorted(files.items(), key=lambda x: priority(x[0]))

        for rel_path, content in sorted_files:
            if len(selected) >= MAX_SOURCE_FILES_FOR_LLM:
                break
            if total_chars + len(content) > MAX_TOTAL_CHARS_FOR_LLM:
                # 截断这个文件
                remaining = MAX_TOTAL_CHARS_FOR_LLM - total_chars
                if remaining > 1000:
                    content = content[:remaining] + "\n/* ... 截断 ... */"
                else:
                    break
            selected[rel_path] = content
            total_chars += len(content)

        logger.info(
            f"[Analyzer] 选取 {len(selected)}/{len(files)} 个文件发给 LLM "
            f"({total_chars} 字符)"
        )
        return selected

    def _build_messages(
        self,
        project_name: str,
        project_summary: str,
        structural: dict,
        files: dict,
    ) -> list[dict]:
        """构造 LLM 消息"""
        # 格式化结构化数据摘要
        structural_summary = self._format_structural_summary(structural)

        # 格式化源码内容
        source_content = []
        for rel_path, content in files.items():
            source_content.append(f"### {rel_path}\n```c\n{content}\n```")
        source_text = "\n\n".join(source_content)

        user_message = f"""请分析以下 C 项目并提取所有公开 API 接口。

## 项目概览
{project_summary}

## tree-sitter 结构化分析结果

{structural_summary}

## 源码内容

{source_text}

请按照要求的 JSON 格式返回公开 API 的接口清单。
注意：
- 只提取在 **公开头文件(.h)** 中声明的非 static 函数
- 不要包含 CLI 工具（如 main 函数所在的可执行程序）
- 不要包含配置文件路径
- 不要包含 syscall 包装函数（如 capget/capset）
- 不要包含属于其他独立库的函数（如 psx_* 属于 libpsx，不是 libcap）
"""
        return [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": user_message},
        ]

    def _format_structural_summary(self, structural: dict) -> str:
        """格式化 tree-sitter 结构化数据为可读文本"""
        parts = []

        # 函数
        functions = structural.get("functions", [])
        if functions:
            # 过滤掉 static 函数，只展示公开函数
            public_funcs = [
                f for f in functions
                if not f.get("signature", "").lstrip().startswith("static")
            ]
            parts.append(f"### 公开函数 ({len(public_funcs)}/{len(functions)} 个，已过滤 static）")
            for func in public_funcs[:100]:
                sig = func.get("signature", func.get("name", ""))
                parts.append(f"  - `{sig}` ({func.get('file', '')}:{func.get('line', '')})")

        # 结构体
        structs = structural.get("structs", [])
        if structs:
            parts.append(f"\n### 结构体 ({len(structs)} 个)")
            for s in structs[:50]:
                parts.append(f"  - `{s.get('name', '')}` ({s.get('file', '')})")

        # 宏
        macros = structural.get("macros", [])
        if macros:
            parts.append(f"\n### 宏定义 ({len(macros)} 个)")
            for m in macros[:80]:
                parts.append(f"  - `{m.get('name', '')}` = `{m.get('value', '')[:60]}`")

        # 枚举
        enums = structural.get("enums", [])
        if enums:
            parts.append(f"\n### 枚举 ({len(enums)} 个)")
            for e in enums[:30]:
                parts.append(f"  - `{e.get('name', '')}`")

        return "\n".join(parts)
