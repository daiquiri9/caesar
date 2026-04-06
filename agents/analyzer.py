import json
import logging
import os

from agents.base import BaseAgent
from constants import INTERFACE_TYPE_CLI, LLM_MAX_SOURCE_FILES, LLM_MAX_TOTAL_CHARS
from llm_client import LLMClient
from models import InterfaceCatalog, InterfaceInfo, schema_example
from utils.source_reader import (
    detect_cli_tools,
    extract_cli_source_context,
    extract_interfaces_structural,
    get_project_summary,
    read_project,
    scan_existing_test_coverage,
)

logger = logging.getLogger(__name__)


class AnalyzerAgent(BaseAgent):
    """接口提取 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str):
        super().__init__(llm, prompts_dir)
        raw_prompt = self._load_prompt("analyzer.md")
        # 从 dataclass 生成 JSON schema（唯一信源）
        iface_example = schema_example(InterfaceInfo)
        schema_json = json.dumps(
            {"project": "project_name", "description": "Brief project description",
             "interfaces": [iface_example]},
            indent=2, ensure_ascii=False,
        )
        self._system_prompt = raw_prompt.replace(
            "{{INTERFACE_SCHEMA}}", f"```json\n{schema_json}\n```"
        )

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
            raw = self.llm.chat_json(messages)
        except Exception as e:
            logger.error(f"[Analyzer] LLM 接口提取失败: {e}")
            raw = {"interfaces": []}

        # 6. 类型化校验 + 补充 project name
        if "project" not in raw:
            raw["project"] = project_name
        catalog = InterfaceCatalog.from_dict(raw)
        interfaces = catalog.to_dict()

        # 7. 保存结果
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, "interfaces.json")
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(interfaces, f, ensure_ascii=False, indent=2)

        # 保存 tree-sitter 结构化数据
        structural_path = os.path.join(output_dir, "structural_analysis.json")
        with open(structural_path, "w", encoding="utf-8") as f:
            json.dump(structural, f, ensure_ascii=False, indent=2)

        logger.info(f"[Analyzer] 提取完成，共 {len(catalog.interfaces)} 个接口")
        logger.info(f"[Analyzer] 接口清单已保存: {output_path}")

        # 8. 扫描自带测试覆盖（纯静态分析，0 LLM 调用）
        iface_names = [i.name for i in catalog.interfaces]
        coverage = scan_existing_test_coverage(project_path, iface_names)
        if coverage:
            for iface_dict in interfaces["interfaces"]:
                name = iface_dict.get("name", "")
                if name in coverage:
                    iface_dict["existing_coverage"] = coverage[name]
            # 覆盖信息变更后重新保存
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(interfaces, f, ensure_ascii=False, indent=2)
        # 9. CLI 工具检测 + 接口提取
        cli_tools = detect_cli_tools(structural)
        if cli_tools:
            cli_interfaces = self._extract_cli_interfaces(
                project_path, project_name, cli_tools
            )
            if cli_interfaces:
                # CLI 接口插入列表前端（优先执行，避免排在大量 API 后面）
                interfaces["interfaces"] = cli_interfaces + interfaces["interfaces"]
                logger.info(
                    f"[Analyzer] CLI 接口追加 {len(cli_interfaces)} 个，"
                    f"总计 {len(interfaces['interfaces'])} 个接口"
                )
                # 重新保存
                with open(output_path, "w", encoding="utf-8") as f:
                    json.dump(interfaces, f, ensure_ascii=False, indent=2)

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
            if len(selected) >= LLM_MAX_SOURCE_FILES:
                break
            if total_chars + len(content) > LLM_MAX_TOTAL_CHARS:
                # 截断这个文件
                remaining = LLM_MAX_TOTAL_CHARS - total_chars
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

        # 函数（source_reader 已过滤 static，这里直接使用）
        functions = structural.get("functions", [])
        if functions:
            parts.append(f"### 公开函数 ({len(functions)} 个)")
            for func in functions[:100]:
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

    def _extract_cli_interfaces(
        self,
        project_path: str,
        project_name: str,
        cli_tools: list[dict],
    ) -> list[dict]:
        """从 CLI 工具源码提取命令行接口

        1. 提取每个工具的 getopt/long_options 代码片段
        2. 发给 LLM 结构化提取选项
        3. 转换为 InterfaceInfo 格式

        Args:
            project_path: 项目根目录
            project_name: 项目名
            cli_tools: detect_cli_tools 返回的工具列表

        Returns:
            CLI 接口 dict 列表（可直接追加到 interfaces["interfaces"]）
        """
        # 收集所有工具的源码上下文
        contexts = []
        for tool in cli_tools:
            ctx = extract_cli_source_context(project_path, tool)
            if ctx:
                contexts.append(ctx)

        if not contexts:
            logger.warning("[Analyzer] CLI 工具源码中未找到 getopt 定义")
            return []

        # 加载 CLI 分析 prompt
        cli_prompt = self._load_prompt("analyzer_cli.md")
        user_message = (
            f"请分析以下 C 项目 `{project_name}` 的命令行工具源码，"
            f"提取所有 CLI 接口。\n\n"
            + "\n\n".join(contexts)
        )

        logger.info(f"[Analyzer] 调用 LLM 提取 {len(cli_tools)} 个 CLI 接口...")
        try:
            raw = self.llm.chat_json(
                [
                    {"role": "system", "content": cli_prompt},
                    {"role": "user", "content": user_message},
                ]
            )
        except Exception as e:
            logger.error(f"[Analyzer] CLI 接口提取失败: {e}")
            return []

        # LLM 可能返回 list 或 {"interfaces": list}
        if isinstance(raw, list):
            cli_list = raw
        else:
            cli_list = raw.get("interfaces", raw.get("tools", []))

        # 转换为标准格式
        results = []
        for cli in cli_list:
            if not isinstance(cli, dict):
                continue
            iface = {
                "name": cli.get("name", ""),
                "type": INTERFACE_TYPE_CLI,
                "command": cli.get("command", cli.get("name", "")),
                "description": cli.get("description", ""),
                "usage": cli.get("usage", ""),
                "options": cli.get("options", []),
                "subcommands": cli.get("subcommands", []),
            }
            # 从 cli_tools 找到对应的源文件
            for tool in cli_tools:
                if tool["name"] == iface["name"]:
                    iface["file"] = tool["source"]
                    break
            results.append(iface)

        logger.info(
            f"[Analyzer] CLI 接口提取完成: "
            f"{', '.join(r['name'] for r in results)}"
        )
        return results
