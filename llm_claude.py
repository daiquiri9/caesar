"""Claude Code 后端适配器

提供两种通过 Claude Code 调用 LLM 的方式：
  - ClaudeCLIClient:  通过 `claude -p` 子进程调用
  - ClaudeSDKClient:  通过 claude-agent-sdk Python 包调用

两者都实现与 LLMClient 相同的 chat() / chat_json() 接口，
可在 Orchestrator 中无缝替换。
"""

from __future__ import annotations

import json
import logging
import subprocess
import time

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════
# 共用工具
# ═══════════════════════════════════════════════════════════════

def _build_prompt_text(messages: list[dict]) -> tuple[str, str]:
    """将 OpenAI 格式 messages 转为 system_prompt + user_prompt。

    Returns:
        (system_prompt, user_prompt)
    """
    system_parts: list[str] = []
    user_parts: list[str] = []
    for msg in messages:
        role = msg.get("role", "")
        content = msg.get("content", "")
        if role == "system":
            system_parts.append(content)
        else:
            user_parts.append(content)
    return "\n\n".join(system_parts), "\n\n".join(user_parts)


def _extract_json(text: str) -> dict:
    """从 LLM 回复中提取 JSON（兼容 markdown code block 包裹）。

    复用 LLMClient 相同的提取逻辑。
    """
    text = text.strip()
    # 去除 markdown code block
    if text.startswith("```"):
        lines = text.split("\n")
        lines = [l for l in lines if not l.strip().startswith("```")]
        text = "\n".join(lines)

    # 直接解析
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 提取 {...}
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass

    # 提取 [...]
    start = text.find("[")
    end = text.rfind("]")
    if start != -1 and end > start:
        try:
            return {"items": json.loads(text[start:end + 1])}
        except json.JSONDecodeError:
            pass

    raise ValueError(f"无法从回复中解析 JSON:\n{text[:500]}")


# ═══════════════════════════════════════════════════════════════
# CLI 模式: claude -p
# ═══════════════════════════════════════════════════════════════

class ClaudeCLIClient:
    """通过 `claude -p` 子进程调用 Claude Code

    每次 chat() 调用 spawn 一个 `claude -p` 进程，
    将 system + user prompt 通过 stdin 传入，stdout 读取回复。
    """

    MAX_RETRIES = 3

    def __init__(self, model: str = ""):
        self.model = model
        # 验证 claude CLI 是否可用
        try:
            result = subprocess.run(
                ["claude", "--version"],
                capture_output=True, text=True, timeout=10,
            )
            logger.info(f"[ClaudeCLI] claude CLI: {result.stdout.strip()}")
        except FileNotFoundError:
            raise RuntimeError(
                "claude CLI 未安装，请先安装: "
                "curl -fsSL https://claude.ai/install.sh | bash"
            ) from None

    def chat(
        self,
        messages: list[dict],
        temperature: float | None = None,
        max_tokens: int | None = None,
        expect_json: bool = False,
    ) -> tuple[str, bool]:
        """发送消息并通过 claude -p 获取回复

        Returns:
            (回复文本, 是否被截断) — 截断检测不精确，始终返回 False
        """
        system_prompt, user_prompt = _build_prompt_text(messages)

        # 构建命令
        cmd = ["claude", "-p", "--output-format", "text"]
        if system_prompt:
            cmd.extend(["--system-prompt", system_prompt])
        if self.model:
            cmd.extend(["--model", self.model])
        # --allowedTools 空 = 不允许任何工具（纯对话）
        cmd.extend(["--allowedTools", ""])

        last_error: Exception | None = None
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                logger.debug(
                    f"[ClaudeCLI] 调用 ({attempt}/{self.MAX_RETRIES}), "
                    f"prompt 长度: {len(user_prompt)}"
                )
                proc = subprocess.run(
                    cmd,
                    input=user_prompt,
                    capture_output=True,
                    text=True,
                    timeout=300,  # 5 分钟超时
                )
                if proc.returncode != 0:
                    stderr = proc.stderr.strip()
                    raise RuntimeError(
                        f"claude -p 退出码 {proc.returncode}: {stderr[:500]}"
                    )
                content = proc.stdout.strip()
                if not content:
                    raise ValueError("claude -p 返回空内容")

                logger.debug(f"[ClaudeCLI] 回复长度: {len(content)}")
                return content, False

            except Exception as e:
                last_error = e
                logger.warning(f"[ClaudeCLI] 失败 ({attempt}/{self.MAX_RETRIES}): {e}")
                if attempt < self.MAX_RETRIES:
                    time.sleep(5 * attempt)

        raise RuntimeError(
            f"claude -p 在 {self.MAX_RETRIES} 次重试后仍然失败: {last_error}"
        )

    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        """发送消息并期望 JSON 格式回复"""
        content, _ = self.chat(messages, expect_json=True, **kwargs)
        return _extract_json(content)


# ═══════════════════════════════════════════════════════════════
# SDK 模式: claude-agent-sdk
# ═══════════════════════════════════════════════════════════════

class ClaudeAgentSDKClient:
    """通过 claude-agent-sdk Python 包调用 Claude Code

    使用 query() async API，通过 anyio.from_thread.run() 在同步上下文中调用。
    """

    MAX_RETRIES = 3

    def __init__(self, model: str = ""):
        self.model = model
        # 延迟导入，仅在实际使用时检查依赖
        try:
            import claude_agent_sdk  # noqa: F401
            logger.info("[ClaudeSDK] claude-agent-sdk 已加载")
        except ImportError:
            raise RuntimeError(
                "claude-agent-sdk 未安装，请先安装: "
                "pip install claude-agent-sdk"
            ) from None

    def _query_sync(self, system_prompt: str, user_prompt: str) -> str:
        """同步调用 claude-agent-sdk 的 async query()"""
        import asyncio

        from claude_agent_sdk import (
            AssistantMessage,
            ClaudeAgentOptions,
            TextBlock,
            query,
        )

        async def _run() -> str:
            # 捕获 stderr 用于调试（仅在出错时显示）
            stderr_lines: list[str] = []

            def _on_stderr(line: str) -> None:
                stripped = line.rstrip()
                if not stripped:
                    return
                # 只记录 ERROR 级别，忽略 DEBUG 噪音
                if "[ERROR]" in stripped:
                    logger.warning(f"[ClaudeSDK stderr] {stripped}")
                stderr_lines.append(stripped)

            options = ClaudeAgentOptions(
                system_prompt=system_prompt if system_prompt else None,
                max_turns=1,
                allowed_tools=[],  # 纯对话，不使用任何工具
                stderr=_on_stderr,
            )
            if self.model:
                options.model = self.model

            parts: list[str] = []
            try:
                async for message in query(prompt=user_prompt, options=options):
                    if isinstance(message, AssistantMessage):
                        for block in message.content:
                            if isinstance(block, TextBlock):
                                parts.append(block.text)
            except Exception as e:
                # 附加 stderr 信息到异常
                if stderr_lines:
                    stderr_text = "\n".join(stderr_lines[-20:])
                    raise RuntimeError(
                        f"{e}\n--- Claude CLI stderr ({len(stderr_lines)} lines) ---\n{stderr_text}"
                    ) from e
                raise
            return "\n".join(parts)

        return asyncio.run(_run())

    def chat(
        self,
        messages: list[dict],
        temperature: float | None = None,
        max_tokens: int | None = None,
        expect_json: bool = False,
    ) -> tuple[str, bool]:
        """发送消息并通过 claude-agent-sdk 获取回复

        Returns:
            (回复文本, 是否被截断)
        """
        system_prompt, user_prompt = _build_prompt_text(messages)

        last_error: Exception | None = None
        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                logger.debug(
                    f"[ClaudeSDK] 调用 ({attempt}/{self.MAX_RETRIES}), "
                    f"prompt 长度: {len(user_prompt)}"
                )
                content = self._query_sync(system_prompt, user_prompt)
                if not content:
                    raise ValueError("claude-agent-sdk 返回空内容")

                logger.debug(f"[ClaudeSDK] 回复长度: {len(content)}")
                return content, False

            except Exception as e:
                last_error = e
                err_str = str(e)
                is_rate_limit = "exit code 1" in err_str
                if is_rate_limit:
                    wait = 60 * attempt  # 速率限制：60s / 120s / 180s
                    logger.warning(
                        f"[ClaudeSDK] 疑似速率限制 ({attempt}/{self.MAX_RETRIES}), "
                        f"等待 {wait}s: {e}"
                    )
                else:
                    wait = 10 * attempt
                    logger.warning(
                        f"[ClaudeSDK] 失败 ({attempt}/{self.MAX_RETRIES}): {e}"
                    )
                if attempt < self.MAX_RETRIES:
                    time.sleep(wait)

        raise RuntimeError(
            f"claude-agent-sdk 在 {self.MAX_RETRIES} 次重试后仍然失败: {last_error}"
        )

    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        """发送消息并期望 JSON 格式回复"""
        content, _ = self.chat(messages, expect_json=True, **kwargs)
        return _extract_json(content)
