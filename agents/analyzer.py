import json
import logging
import os

from agents.base import BaseAgent
from constants import INTERFACE_TYPE_API, INTERFACE_TYPE_CLI
from llm_client import LLMClient
from models import InterfaceCatalog, InterfaceInfo
from utils.source_reader import (
    detect_cli_tools,
    extract_interfaces_structural,
    parse_cli_options,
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

        # 5. CLI 工具检测 + 接口提取（纯 regex 解析 getopt，零 LLM 调用）
        cli_tools = detect_cli_tools(structural)
        if cli_tools:
            cli_interfaces = self._extract_cli_interfaces(project_path, cli_tools)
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
        cli_tools: list[dict],
    ) -> list[InterfaceInfo]:
        """从 CLI 工具源码直接解析命令行接口（纯 regex，零 LLM 调用）"""
        results = []
        for tool in cli_tools:
            parsed = parse_cli_options(project_path, tool)
            if not parsed:
                logger.warning(f"[Analyzer] CLI 工具 {tool['name']} 未解析出选项")
                continue
            iface = InterfaceInfo(
                name=parsed["name"],
                type=INTERFACE_TYPE_CLI,
                file=tool["source"],
                command=parsed["command"],
                description=parsed["description"],
                usage=parsed["usage"],
                options=parsed["options"],
            )
            results.append(iface)

        if results:
            logger.info(
                f"[Analyzer] CLI 接口提取完成: "
                f"{', '.join(r.name for r in results)}"
            )
        return results

