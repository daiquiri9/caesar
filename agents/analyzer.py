import json
import logging
import os

from agents.base import BaseAgent
from constants import INTERFACE_TYPE_API, INTERFACE_TYPE_CLI
from llm_client import LLMClient
from models import InterfaceCatalog, InterfaceInfo
from utils.source_reader import (
    detect_cli_tools,
    extract_cli_source_context,
    extract_interfaces_structural,
    scan_existing_test_coverage,
)

logger = logging.getLogger(__name__)


class AnalyzerAgent(BaseAgent):
    """接口提取 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str):
        super().__init__(llm, prompts_dir)

    def run(self, project_path: str, output_dir: str) -> dict:
        """执行接口分析

        Args:
            project_path: 项目源码路径
            output_dir: 输出目录（[proj]_test/）

        Returns:
            接口清单 InterfaceCatalog
        """
        project_name = os.path.basename(os.path.abspath(project_path))
        logger.info(f"[Analyzer] 开始分析项目: {project_name}")

        # 1. tree-sitter 结构化解析
        logger.info("[Analyzer] 执行 tree-sitter 结构化分析...")
        structural = extract_interfaces_structural(project_path)

        # 2. 直接从 tree-sitter 结果构建接口清单（零 LLM 调用）
        interfaces = self._structural_to_interfaces(structural)
        catalog = InterfaceCatalog(
            project=project_name,
            description=f"{project_name} 公开 API",
            interfaces=interfaces,
        )

        # 3. 保存结果
        os.makedirs(output_dir, exist_ok=True)
        output_path = os.path.join(output_dir, "interfaces.json")
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(catalog.to_dict(), f, ensure_ascii=False, indent=2)

        # 保存 tree-sitter 结构化数据
        structural_path = os.path.join(output_dir, "structural_analysis.json")
        with open(structural_path, "w", encoding="utf-8") as f:
            json.dump(structural, f, ensure_ascii=False, indent=2)

        logger.info(f"[Analyzer] 提取完成，共 {len(catalog.interfaces)} 个接口")
        logger.info(f"[Analyzer] 接口清单已保存: {output_path}")

        # 4. 扫描自带测试覆盖（纯静态分析，0 LLM 调用）
        iface_names = [i.name for i in catalog.interfaces]
        coverage = scan_existing_test_coverage(project_path, iface_names)
        if coverage:
            for iface in catalog.interfaces:
                if iface.name in coverage:
                    iface.existing_coverage = coverage[iface.name]
            # 覆盖信息变更后重新保存
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(catalog.to_dict(), f, ensure_ascii=False, indent=2)

        # 5. CLI 工具检测 + 接口提取（CLI 仍需 LLM 解析 getopt）
        cli_tools = detect_cli_tools(structural)
        if cli_tools:
            cli_interfaces = self._extract_cli_interfaces(
                project_path, project_name, cli_tools
            )
            if cli_interfaces:
                # CLI 接口插入列表前端
                catalog.interfaces = cli_interfaces + catalog.interfaces
                logger.info(
                    f"[Analyzer] CLI 接口追加 {len(cli_interfaces)} 个，"
                    f"总计 {len(catalog.interfaces)} 个接口"
                )
                with open(output_path, "w", encoding="utf-8") as f:
                    json.dump(catalog.to_dict(), f, ensure_ascii=False, indent=2)

        return catalog

    def _structural_to_interfaces(self, structural: dict) -> list[InterfaceInfo]:
        """将 tree-sitter 提取的公开函数直接转为 InterfaceInfo 列表（零 LLM 调用）"""
        interfaces = []
        for func in structural.get("functions", []):
            iface = InterfaceInfo(
                name=func["name"],
                type=INTERFACE_TYPE_API,
                file=func.get("file", ""),
                return_type=func.get("return_type", ""),
                description=func.get("signature", ""),
            )
            interfaces.append(iface)
        return interfaces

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
            CLI 接口 InterfaceInfo 列表（可直接追加到 catalog.interfaces）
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
            results.append(InterfaceInfo.from_dict(iface))

        logger.info(
            f"[Analyzer] CLI 接口提取完成: "
            f"{', '.join(r.name for r in results)}"
        )
        return results
