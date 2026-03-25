#!/usr/bin/env python3
"""ctest-gen: C 项目自动化测试生成工具

通过 LLM 驱动的 4 个 Agent（analyzer → designer → reviewer → runner）
闭环协作，自动为 C 项目提取对外接口并生成全量测试用例。
"""

import argparse
import logging
import sys
import os
import yaml

from orchestrator import Orchestrator


def load_config(config_path: str) -> dict:
    """加载 YAML 配置文件"""
    if not os.path.isfile(config_path):
        print(f"错误: 配置文件不存在: {config_path}")
        sys.exit(1)
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def setup_logging(config: dict):
    """配置日志"""
    log_cfg = config.get("logging", {})
    level = getattr(logging, log_cfg.get("level", "INFO").upper(), logging.INFO)
    log_dir = log_cfg.get("dir", "logs")
    os.makedirs(log_dir, exist_ok=True)

    from logging.handlers import RotatingFileHandler

    # 同时输出到文件和控制台
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            RotatingFileHandler(
                os.path.join(log_dir, "ctest-gen.log"),
                maxBytes=10 * 1024 * 1024,  # 10MB
                backupCount=5,
                encoding="utf-8",
            ),
            logging.StreamHandler(sys.stdout),
        ],
    )


def main():
    parser = argparse.ArgumentParser(
        description="ctest-gen: C 项目自动化测试生成工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--project",
        required=True,
        help="目标 C 项目源码路径，例如 ./workspace/sudo",
    )
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="配置文件路径 (默认: config.yaml)",
    )
    args = parser.parse_args()

    # 验证项目路径
    project_path = os.path.abspath(args.project)
    if not os.path.isdir(project_path):
        print(f"错误: 项目路径不存在: {project_path}")
        sys.exit(1)

    # 加载配置
    config = load_config(args.config)
    setup_logging(config)

    logger = logging.getLogger("ctest-gen")
    logger.info(f"目标项目: {project_path}")
    logger.info(f"配置文件: {args.config}")

    # 启动编排器
    orchestrator = Orchestrator(project_path, config)
    try:
        success = orchestrator.run()
    except Exception:
        logger.exception("Pipeline 异常退出")
        sys.exit(2)

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
