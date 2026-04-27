"""缺陷定责 Agent

在测试管线收尾阶段，对经多轮修复仍失败的用例做根因归类：
  TARGET_BUG  — 被测软件自身缺陷
  TEST_ISSUE  — LLM 生成的测试代码瑕疵
  ENVIRONMENT — 容器/文件系统环境受限

Prompt 外置于 prompts/classifier_blame.md，通过 _load_prompt() 加载。
"""

import logging
import os

from agents.base import BaseAgent
from constants import render_template
from llm_client import LLMClient

logger = logging.getLogger(__name__)


class BugClassifierAgent(BaseAgent):
    """缺陷定责 Agent"""

    def __init__(self, llm: LLMClient, prompts_dir: str):
        super().__init__(llm, prompts_dir)
        self._system_prompt = self._load_prompt("classifier_blame.md")

    def classify(
        self, failures: list[dict], output_dir: str,
    ) -> None:
        """对最终仍失败的用例执行归因分析并输出 potential_bugs.md。

        按接口名分组后批量提交 LLM，减少调用次数。
        """
        failures = [f for f in failures if isinstance(f, dict)]
        if not failures:
            logger.info("[Classifier] 无积压失败，跳过定责。")
            return

        # 按接口分组
        groups: dict[str, list[dict]] = {}
        for f in failures:
            iface = f.get("interface", f.get("api", "unknown"))
            groups.setdefault(iface, []).append(f)

        logger.info(
            f"[Classifier] 对 {len(failures)} 个失败项 "
            f"({len(groups)} 个接口) 进行定责..."
        )

        all_results: list[dict] = []
        for iface, items in groups.items():
            results = self._classify_group(iface, items, output_dir)
            all_results.extend(results)

        if all_results:
            self._generate_report(all_results, output_dir)

    # ── 内部方法 ──

    def _classify_group(
        self, iface: str, items: list[dict], output_dir: str,
    ) -> list[dict]:
        """对同一接口的所有失败项做一次 LLM 调用。"""
        entries = []
        for f in items:
            filename = f.get("file", f.get("filename", "unknown"))
            error = (
                f.get("stderr", "")
                or f.get("error", "")
                or f.get("detail", "")
            )
            # 读取测试代码
            code = ""
            if filename != "unknown":
                path = os.path.join(output_dir, filename)
                try:
                    if os.path.isfile(path):
                        with open(path, encoding="utf-8") as fh:
                            code = fh.read()
                except Exception:
                    pass

            entries.append(
                f"### 文件: {filename}\n"
                f"接口: {iface}\n\n"
                f"```\n{code}\n```\n\n"
                f"终端报错:\n```\n{error}\n```\n"
            )

        failures_block = "\n---\n".join(entries)
        # 用户内容（测试代码/错误日志）可能含 {{VAR}} 残留占位符，
        # 转义以防 render_template 误判为未替换模板变量
        failures_block = failures_block.replace("{{", "{ {")
        prompt = render_template(
            self._system_prompt, FAILURES_BLOCK=failures_block,
        )

        try:
            resp = self.llm.chat_json([
                {"role": "system", "content": prompt},
                {"role": "user", "content": "请按上述格式返回 JSON 数组。"},
            ])
        except Exception as e:
            logger.error(f"[Classifier] LLM 调用失败 ({iface}): {e}")
            return []

        if not resp:
            return []

        # chat_json 可能返回 dict 或 list
        if isinstance(resp, dict):
            resp = resp.get("results", [resp])
        if not isinstance(resp, list):
            resp = [resp]

        # 补充接口信息
        for r in resp:
            r.setdefault("interface", iface)

        return resp

    def _generate_report(self, results: list[dict], output_dir: str):
        """将定责结果渲染为 potential_bugs.md。"""
        report_path = os.path.join(output_dir, "potential_bugs.md")

        target_bugs = [r for r in results if r.get("classification") == "TARGET_BUG"]
        test_issues = [r for r in results if r.get("classification") == "TEST_ISSUE"]
        envs = [r for r in results if r.get("classification") == "ENVIRONMENT"]

        lines = [
            "# 缺陷定责报告 (Bug Classification Report)",
            "",
            f"> 共分析 {len(results)} 个顽固失败项",
            "",
        ]

        def _section(title: str, emoji: str, items: list[dict]):
            if not items:
                return
            lines.append(f"## {emoji} {title} ({len(items)})\n")
            for item in items:
                lines.append(
                    f"- **`{item.get('file', '?')}`** "
                    f"(接口 `{item.get('interface', '?')}`): "
                    f"{item.get('reasoning', '无推导')}"
                )
            lines.append("")

        _section("疑似目标软件缺陷", "🔴", target_bugs)
        _section("环境/权限受限", "🟢", envs)
        _section("测试代码瑕疵/LLM 幻觉", "🟡", test_issues)

        with open(report_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        bug_count = len(target_bugs)
        if bug_count:
            logger.warning(
                f"[Classifier] ⚠️  发现 {bug_count} 处疑似目标软件缺陷！"
                f"报告: {report_path}"
            )
        else:
            logger.info(f"[Classifier] 定责报告已生成: {report_path}")
