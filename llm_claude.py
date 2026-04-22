"""Claude Code 后端适配器

提供两种通过 Claude Code 调用 LLM 的方式：
  - ClaudeCLIClient:  通过 `claude -p` 子进程调用
  - ClaudeSDKClient:  通过 claude-agent-sdk Python 包调用

两者都实现 LLMBackend Protocol 的 chat() / chat_json() 接口，
可在 Orchestrator 中无缝替换。
"""

from __future__ import annotations

import logging
import subprocess

from constants import (
    extract_json_from_response,
    llm_retry,
)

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


# ═══════════════════════════════════════════════════════════════
# 共同基类
# ═══════════════════════════════════════════════════════════════

class _ClaudeBaseClient:
    """两种 Claude 后端的公共基类，提供 chat_json 的唯一定义。"""

    def chat(self, messages: list[dict], **kwargs) -> tuple[str, bool]:
        raise NotImplementedError

    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        """发送消息并期望 JSON 格式回复"""
        content, _ = self.chat(messages, expect_json=True, **kwargs)
        return extract_json_from_response(content)


# ═══════════════════════════════════════════════════════════════
# CLI 模式: claude -p
# ═══════════════════════════════════════════════════════════════

class ClaudeCLIClient(_ClaudeBaseClient):
    """通过 `claude -p` 子进程调用 Claude Code

    每次 chat() 调用 spawn 一个 `claude -p` 进程，
    将 system + user prompt 通过 stdin 传入，stdout 读取回复。
    """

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

    def _call_once(self, cmd: list[str], user_prompt: str) -> str:
        """单次 claude -p 调用"""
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
        return content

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

        content = llm_retry(
            lambda: self._call_once(cmd, user_prompt),
            label="ClaudeCLI",
        )
        return content, False



# ═══════════════════════════════════════════════════════════════
# SDK 模式: claude-agent-sdk
# ═══════════════════════════════════════════════════════════════

class ClaudeAgentSDKClient(_ClaudeBaseClient):
    """通过 claude-agent-sdk Python 包调用 Claude Code

    使用 query() async API，通过 asyncio.run() 在同步上下文中调用。
    """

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

            content = "\n".join(parts)
            if not content:
                raise ValueError("claude-agent-sdk 返回空内容")
            return content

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
        content = llm_retry(
            lambda: self._query_sync(system_prompt, user_prompt),
            label="ClaudeSDK",
        )
        return content, False


