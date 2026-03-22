"""LLM 客户端模块

封装 OpenAI 兼容的 Chat Completions API 调用。
支持重试、超时处理和 token 用量记录。
"""

import json
import logging
import time

import requests

logger = logging.getLogger(__name__)


class LLMClient:
    """LLM API 客户端，兼容 OpenAI /v1/chat/completions 接口"""

    def __init__(self, config: dict):
        llm_cfg = config.get("llm", {})
        self.api_url = llm_cfg.get("api_url", "")
        self.api_key = llm_cfg.get("api_key", "")
        self.model = llm_cfg.get("model", "")
        self.temperature = llm_cfg.get("temperature", 0.3)
        self.max_tokens = llm_cfg.get("max_tokens", 16384)
        self.max_retries = 3
        self.retry_delay = 5  # 秒

        if not self.api_url:
            raise ValueError("LLM API URL 未配置，请检查 config.yaml 中的 llm.api_url")

    def chat(
        self,
        messages: list[dict],
        temperature: float | None = None,
        max_tokens: int | None = None,
        expect_json: bool = False,
    ) -> str:
        """发送消息并获取 LLM 回复

        Args:
            messages: OpenAI 格式的消息列表 [{"role": "system", "content": "..."}, ...]
            temperature: 覆盖默认 temperature
            max_tokens: 覆盖默认 max_tokens
            expect_json: 是否期望 JSON 格式返回（添加 response_format 参数）

        Returns:
            LLM 回复的文本内容
        """
        headers = {
            "Content-Type": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature if temperature is not None else self.temperature,
            "max_tokens": max_tokens if max_tokens is not None else self.max_tokens,
        }

        if expect_json:
            payload["response_format"] = {"type": "json_object"}

        for attempt in range(1, self.max_retries + 1):
            try:
                logger.debug(f"LLM 请求 (尝试 {attempt}/{self.max_retries}), "
                             f"消息数: {len(messages)}")

                resp = requests.post(
                    self.api_url,
                    headers=headers,
                    json=payload,
                    timeout=300,  # 5 分钟超时
                )
                resp.raise_for_status()
                data = resp.json()

                # 记录 token 用量
                usage = data.get("usage", {})
                if usage:
                    logger.info(
                        f"Token 用量 - prompt: {usage.get('prompt_tokens', '?')}, "
                        f"completion: {usage.get('completion_tokens', '?')}, "
                        f"total: {usage.get('total_tokens', '?')}"
                    )

                # 提取回复文本
                choices = data.get("choices", [])
                if not choices:
                    raise ValueError("LLM 返回空 choices")

                content = choices[0].get("message", {}).get("content", "")
                if not content:
                    raise ValueError("LLM 返回空 content")

                return content

            except requests.exceptions.RequestException as e:
                logger.warning(f"LLM 请求失败 (尝试 {attempt}/{self.max_retries}): {e}")
                if attempt < self.max_retries:
                    time.sleep(self.retry_delay * attempt)
                else:
                    raise RuntimeError(f"LLM 请求在 {self.max_retries} 次重试后仍然失败: {e}")

            except (ValueError, KeyError, json.JSONDecodeError) as e:
                logger.warning(f"LLM 响应解析失败 (尝试 {attempt}/{self.max_retries}): {e}")
                if attempt < self.max_retries:
                    time.sleep(self.retry_delay)
                else:
                    raise RuntimeError(f"LLM 响应解析在 {self.max_retries} 次重试后仍然失败: {e}")

    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        """发送消息并期望 JSON 格式回复

        Returns:
            解析后的 dict
        """
        content = self.chat(messages, expect_json=True, **kwargs)

        # 尝试从回复中提取 JSON
        # LLM 可能返回 ```json ... ``` 包裹的内容
        text = content.strip()
        if text.startswith("```"):
            # 去除 markdown 代码块标记
            lines = text.split("\n")
            # 去掉第一行 (```json) 和最后一行 (```)
            lines = [l for l in lines if not l.strip().startswith("```")]
            text = "\n".join(lines)

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # 尝试找到第一个 { 和最后一个 } 之间的内容
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                try:
                    return json.loads(text[start : end + 1])
                except json.JSONDecodeError:
                    pass

            # 尝试找到第一个 [ 和最后一个 ] 之间的内容
            start = text.find("[")
            end = text.rfind("]")
            if start != -1 and end != -1 and end > start:
                try:
                    return {"items": json.loads(text[start : end + 1])}
                except json.JSONDecodeError:
                    pass

            raise ValueError(f"无法从 LLM 回复中解析 JSON:\n{content[:500]}")
