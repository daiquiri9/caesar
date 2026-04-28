#!/usr/bin/env python3
"""Caesar: C 项目自动化测试生成工具

通过 LLM 驱动的 4 个 Agent（analyzer → designer → reviewer → runner）
闭环协作，自动为 C 项目提取对外接口并生成全量测试用例。
"""

# ruff: noqa: E402
# 补全 PATH：子进程可能不继承用户 shell 配置（.zshrc 等），
# 导致 docker / clang 等工具找不到
import os as _os

_EXTRA_PATHS = ["/opt/homebrew/bin", "/usr/local/bin", _os.path.expanduser("~/.docker/bin")]
_current = _os.environ.get("PATH", "")
for _p in _EXTRA_PATHS:
    if _os.path.isdir(_p) and _p not in _current:
        _current = f"{_p}:{_current}"
_os.environ["PATH"] = _current
del _EXTRA_PATHS, _current, _p

import argparse
import faulthandler
import logging
import os
import signal
import sys
from logging.handlers import RotatingFileHandler

import yaml

from orchestrator import Orchestrator


def load_config(config_path: str) -> dict:
    """加载 YAML 配置文件"""
    if not os.path.isfile(config_path):
        print(f"错误: 配置文件不存在: {config_path}")
        sys.exit(1)
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def setup_logging(config: dict):
    """配置日志"""
    log_cfg = config.get("logging", {})
    level = getattr(logging, log_cfg.get("level", "INFO").upper(), logging.INFO)
    log_dir = log_cfg.get("dir", "logs")
    os.makedirs(log_dir, exist_ok=True)


    # 同时输出到文件和控制台
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            RotatingFileHandler(
                os.path.join(log_dir, "caesar.log"),
                maxBytes=10 * 1024 * 1024,  # 10MB
                backupCount=5,
                encoding="utf-8",
            ),
            logging.StreamHandler(sys.stdout),
        ],
    )


def main():
    parser = argparse.ArgumentParser(
        description="Caesar: C 项目自动化测试生成工具",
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
    parser.add_argument(
        "--reuse-container",
        action="store_true",
        help="复用已有容器（跳过重复 yum 安装，加速迭代）",
    )
    parser.add_argument(
        "--coverage",
        action="store_true",
        help="启用覆盖率模式：测试通过后收集覆盖率，自动补充未覆盖分支的测试用例",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="清除上次运行状态，从头开始（自动备份旧 state.json）",
    )
    parser.add_argument(
        "--review",
        action="store_true",
        help="启用 Reviewer Agent：Designer 生成后先审查再交给 Runner",
    )

    # Claude Code 后端（与默认 API 模式互斥）
    claude_group = parser.add_mutually_exclusive_group()
    claude_group.add_argument(
        "--claude-cli",
        action="store_true",
        help="使用 claude -p 命令行作为 LLM 后端（需安装 Claude Code CLI）",
    )
    claude_group.add_argument(
        "--claude-sdk",
        action="store_true",
        help="使用 claude-agent-sdk 作为 LLM 后端（需 pip install claude-agent-sdk）",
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

    # 启用 faulthandler: SIGSEGV/SIGABRT 等致命信号时输出 Python 栈
    crash_log = os.path.join(
        config.get("logging", {}).get("dir", "logs"), "crash.log"
    )
    crash_fd = open(crash_log, "a", encoding="utf-8")  # noqa: SIM115
    faulthandler.enable(file=crash_fd)
    # SIGTERM (kill 默认信号) 也输出栈再退出
    faulthandler.register(signal.SIGUSR1, file=crash_fd, all_threads=True)

    def _sigterm_handler(signum, frame):
        faulthandler.dump_traceback(file=crash_fd, all_threads=True)
        crash_fd.flush()
        logging.getLogger("Caesar").critical(
            f"收到信号 {signum}，已转储调用栈到 {crash_log}"
        )
        sys.exit(128 + signum)

    signal.signal(signal.SIGTERM, _sigterm_handler)

    logger = logging.getLogger("Caesar")
    logger.info(f"目标项目: {project_path}")
    logger.info(f"配置文件: {args.config}")
    logger.info(f"崩溃日志: {crash_log}")

    # 确定 LLM 后端
    if args.claude_cli:
        llm_backend = "claude-cli"
    elif args.claude_sdk:
        llm_backend = "claude-sdk"
    else:
        llm_backend = "api"

    # 启动编排器
    orchestrator = Orchestrator(project_path, config,
                                reuse_container=args.reuse_container,
                                coverage_enabled=args.coverage,
                                clean=args.clean,
                                llm_backend=llm_backend,
                                review_enabled=args.review)
    try:
        success = orchestrator.run()
    except Exception:
        logger.exception("Pipeline 异常退出")
        faulthandler.dump_traceback(file=crash_fd, all_threads=True)
        crash_fd.close()
        sys.exit(2)

    crash_fd.close()
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
