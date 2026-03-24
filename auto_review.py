#!/usr/bin/env python3
"""自动代码检视 Agent

定期检视 ctest-gen 框架代码，识别优化空间并自动提交到 dev 分支。
可通过 launchd/cron 定时触发，或手动运行。

用法:
  python auto_review.py                 # 检视并输出报告
  python auto_review.py --auto-fix      # 检视 + 自动修复 + 提交到 dev 分支
"""

import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import datetime

import yaml

from llm_client import LLMClient

logger = logging.getLogger(__name__)

# 检视范围（相对于项目根目录）
REVIEW_GLOBS = [
    "*.py",
    "agents/*.py",
    "utils/*.py",
]

# 排除
EXCLUDE_DIRS = {".venv", "__pycache__", "workspace"}

REVIEW_PROMPT = """\
你是一位 Python 高级架构师，负责审查以下代码。
请从以下维度逐文件检查，只报告**确实需要修改的问题**（不要报告风格偏好或无害的写法）。

## 检视维度
1. **Bug**: 逻辑错误、边界条件未处理、数据竞争
2. **健壮性**: 异常处理缺失/过宽、资源泄露、超时保护
3. **DRY违规**: 同一逻辑在 2+ 处重复实现
4. **常量散落**: 同一字面量在 2+ 个文件中硬编码
5. **性能**: 不必要的重复 I/O、O(n²) 算法

## 输出格式 (JSON)
```json
{
  "issues": [
    {
      "file": "agents/designer.py",
      "line": 42,
      "severity": "high|medium|low",
      "category": "bug|robustness|dry|constants|performance",
      "description": "问题描述",
      "suggestion": "修复建议",
      "fix_code": "如果能直接修复，给出修复后的代码片段（可选）"
    }
  ],
  "summary": "整体评价（1-2句话）"
}
```

如果没有发现问题，返回 `{"issues": [], "summary": "代码质量良好，未发现需修复的问题"}`。

## 要审查的代码

"""


def collect_source_files(project_dir: str) -> dict[str, str]:
    """收集所有需要检视的源文件"""
    files = {}
    for root, dirs, filenames in os.walk(project_dir):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        rel_root = os.path.relpath(root, project_dir)
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            rel_path = os.path.join(rel_root, fname) if rel_root != "." else fname
            full_path = os.path.join(root, fname)
            with open(full_path, "r", encoding="utf-8") as f:
                files[rel_path] = f.read()
    return files


def run_review(llm: LLMClient, files: dict[str, str]) -> dict:
    """调用 LLM 执行代码检视"""
    # 拼接所有文件内容
    code_block = []
    for path, content in sorted(files.items()):
        code_block.append(f"### {path}\n```python\n{content}\n```\n")

    user_msg = REVIEW_PROMPT + "\n".join(code_block)

    messages = [
        {"role": "system", "content": "你是 Python 高级架构师，擅长发现代码中的 bug 和设计问题。只报告真正需要修改的问题。输出严格 JSON 格式。"},
        {"role": "user", "content": user_msg},
    ]

    result = llm.chat_json(messages)
    return result


def git_operations(project_dir: str, review_result: dict) -> bool:
    """将检视结果提交到 dev 分支"""
    issues = review_result.get("issues", [])
    if not issues:
        logger.info("无问题需修复，跳过 git 操作")
        return False

    # 保存检视报告
    report_path = os.path.join(project_dir, "review_report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(review_result, f, ensure_ascii=False, indent=2)

    # 切换到 dev 分支
    try:
        # 保存当前分支
        current = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, cwd=project_dir, timeout=10,
        ).stdout.strip()

        # 创建/切换 dev 分支
        subprocess.run(
            ["git", "checkout", "-B", "dev"],
            capture_output=True, text=True, cwd=project_dir, timeout=10,
        )

        # 提交报告
        subprocess.run(
            ["git", "add", "review_report.json"],
            cwd=project_dir, timeout=10,
        )
        timestamp = datetime.now().strftime("%Y%m%d_%H%M")
        subprocess.run(
            ["git", "commit", "-m", f"review: 自动检视报告 {timestamp}\n\n发现 {len(issues)} 个问题"],
            capture_output=True, text=True, cwd=project_dir, timeout=10,
        )

        logger.info(f"检视报告已提交到 dev 分支 ({len(issues)} 个问题)")

        # 切回原分支
        subprocess.run(
            ["git", "checkout", current],
            capture_output=True, text=True, cwd=project_dir, timeout=10,
        )
        return True

    except Exception as e:
        logger.error(f"git 操作失败: {e}")
        return False


def main():
    parser = argparse.ArgumentParser(description="ctest-gen 自动代码检视 Agent")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--auto-fix", action="store_true", help="自动提交检视结果到 dev 分支")
    parser.add_argument("--verbose", action="store_true", help="详细输出")
    args = parser.parse_args()

    # 日志
    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    # 项目目录
    project_dir = os.path.dirname(os.path.abspath(__file__))

    # 加载配置
    config_path = os.path.join(project_dir, args.config)
    if not os.path.isfile(config_path):
        logger.error(f"配置文件不存在: {config_path}")
        sys.exit(1)
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    llm = LLMClient(config)

    # 收集源文件
    files = collect_source_files(project_dir)
    total_lines = sum(content.count("\n") for content in files.values())
    logger.info(f"收集到 {len(files)} 个文件 ({total_lines} 行)")

    # 执行检视
    logger.info("调用 LLM 执行代码检视...")
    result = run_review(llm, files)

    # 输出结果
    issues = result.get("issues", [])
    summary = result.get("summary", "")

    print()
    print("=" * 60)
    print(f"自动检视报告  {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print("=" * 60)
    print(f"文件数: {len(files)}  |  代码行: {total_lines}  |  问题数: {len(issues)}")
    print(f"总评: {summary}")
    print()

    if issues:
        for i, issue in enumerate(issues, 1):
            sev = issue.get("severity", "?")
            sev_icon = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(sev, "⚪")
            print(f"{sev_icon} [{i}] {issue.get('file', '?')}:{issue.get('line', '?')}  ({issue.get('category', '?')})")
            print(f"   {issue.get('description', '')}")
            if issue.get("suggestion"):
                print(f"   → {issue['suggestion']}")
            print()
    else:
        print("✅ 未发现需修复的问题")

    # 自动提交
    if args.auto_fix and issues:
        git_operations(project_dir, result)

    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())
