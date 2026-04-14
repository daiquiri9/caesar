"""LLM 客户端模块

封装 OpenAI 兼容的 Chat Completions API 调用。
支持重试、超时处理、多端点瀑布降级和 token 用量记录。
"""

import json
import logging
import re
import threading
import time
from dataclasses import dataclass

import requests

from constants import (
    LLM_FALLBACK_RECOVERY_SECONDS,
    TIMEOUT_LLM_CONNECT,
    TIMEOUT_LLM_READ,
)

logger = logging.getLogger(__name__)


@dataclass
class _Endpoint:
    """单个 LLM API 端点配置"""
    name: str
    api_url: str
    api_key: str
    model: str


class LLMClient:
    """LLM API 客户端，兼容 OpenAI /v1/chat/completions 接口

    支持多端点瀑布降级：连续超时 N 次后自动切换到下一个端点。
    降级后每隔 N 秒回探主端点，优先使用高优先级端点。
    """

    RETRIES_PER_ENDPOINT = 3   # 每个端点最多尝试次数
    MAX_FULL_ROUNDS = 3        # 所有端点轮转的最大轮数

    def __init__(self, config: dict):
        llm_cfg = config.get("llm", {})
        self.temperature = llm_cfg.get("temperature", 0.3)
        self.max_tokens = llm_cfg.get("max_tokens", 16384)
        self.retry_delay = 5  # 每次重试间隔（秒）

        # 解析端点列表（兼容旧配置: 单 api_url 字段）
        self._endpoints = self._parse_endpoints(llm_cfg)
        if not self._endpoints:
            raise ValueError("LLM 端点未配置，请检查 config.yaml 中的 llm.endpoints")

        # 端点状态（线程安全）
        self._endpoint_idx = 0
        self._degraded_at: float = 0  # 离开主端点的时间戳
        self._lock = threading.Lock()

        ep = self._endpoints[0]
        logger.info(f"[LLM] 主端点: {ep.name} ({ep.api_url}), 共 {len(self._endpoints)} 个端点")

    @staticmethod
    def _parse_endpoints(llm_cfg: dict) -> list[_Endpoint]:
        """解析端点列表，兼容旧配置格式"""
        endpoints: list[_Endpoint] = []

        # 新格式: llm.endpoints 列表
        for ep in llm_cfg.get("endpoints", []):
            endpoints.append(_Endpoint(
                name=ep.get("name", f"endpoint-{len(endpoints)}"),
                api_url=ep.get("api_url", ""),
                api_key=ep.get("api_key", ""),
                model=ep.get("model", ""),
            ))

        # 兼容旧格式: llm.api_url 单字段
        if not endpoints and llm_cfg.get("api_url"):
            endpoints.append(_Endpoint(
                name="primary",
                api_url=llm_cfg["api_url"],
                api_key=llm_cfg.get("api_key", ""),
                model=llm_cfg.get("model", ""),
            ))

        return [ep for ep in endpoints if ep.api_url]

    def _active_endpoint(self) -> _Endpoint:
        """返回当前生效的端点"""
        with self._lock:
            return self._endpoints[self._endpoint_idx]

    def _record_success(self) -> None:
        """成功后：如果在备选端点且降级超过恢复间隔，回探主端点"""
        with self._lock:
            if (self._endpoint_idx != 0
                    and self._degraded_at > 0
                    and time.time() - self._degraded_at >= LLM_FALLBACK_RECOVERY_SECONDS):
                cur_ep = self._endpoints[self._endpoint_idx]
                pri_ep = self._endpoints[0]
                self._endpoint_idx = 0
                self._degraded_at = 0
                logger.info(
                    f"降级已超过 {LLM_FALLBACK_RECOVERY_SECONDS}s，"
                    f"从 {cur_ep.name} 回探主端点 {pri_ep.name}"
                )

    def chat(
        self,
        messages: list[dict],
        temperature: float | None = None,
        max_tokens: int | None = None,
        expect_json: bool = False,
    ) -> tuple[str, bool]:
        """发送消息并获取 LLM 回复

        重试策略：依次尝试所有 endpoint，每个尝试 RETRIES_PER_ENDPOINT 次，
        如果所有 endpoint 都失败一轮，重回第一个 endpoint 继续循环，
        最多循环 MAX_FULL_ROUNDS 轮。

        Args:
            messages: OpenAI 格式的消息列表 [{"role": "system", "content": "..."}, ...]
            temperature: 覆盖默认 temperature
            max_tokens: 覆盖默认 max_tokens
            expect_json: 是否期望 JSON 格式返回（添加 response_format 参数）

        Returns:
            (回复文本, 是否被截断)
        """
        n_endpoints = len(self._endpoints)
        last_error: Exception | None = None

        for round_idx in range(self.MAX_FULL_ROUNDS):
            for ep_offset in range(n_endpoints):
                # 选择端点：从当前活跃端点开始轮转
                with self._lock:
                    ep_idx = (self._endpoint_idx + ep_offset) % n_endpoints
                ep = self._endpoints[ep_idx]

                for local_attempt in range(1, self.RETRIES_PER_ENDPOINT + 1):
                    global_desc = (
                        f"轮 {round_idx + 1}/{self.MAX_FULL_ROUNDS}, "
                        f"端点 {ep.name} ({local_attempt}/{self.RETRIES_PER_ENDPOINT})"
                    )

                    headers = {"Content-Type": "application/json"}
                    if ep.api_key:
                        headers["Authorization"] = f"Bearer {ep.api_key}"

                    payload = {
                        "model": ep.model,
                        "messages": messages,
                        "temperature": temperature if temperature is not None else self.temperature,
                        "max_tokens": max_tokens if max_tokens is not None else self.max_tokens,
                    }
                    if expect_json:
                        payload["response_format"] = {"type": "json_object"}

                    try:
                        logger.debug(f"LLM 请求 ({global_desc}), 消息数: {len(messages)}")

                        resp = requests.post(
                            ep.api_url,
                            headers=headers,
                            json=payload,
                            timeout=(TIMEOUT_LLM_CONNECT, TIMEOUT_LLM_READ),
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

                        # 检查是否被截断
                        finish_reason = choices[0].get("finish_reason", "")
                        was_truncated = finish_reason == "length"
                        if was_truncated:
                            logger.warning("LLM 输出被截断 (达到 max_tokens 限制)")

                        # 成功：如果用的不是当前活跃端点，切换过去
                        with self._lock:
                            if self._endpoint_idx != ep_idx:
                                old_ep = self._endpoints[self._endpoint_idx]
                                self._endpoint_idx = ep_idx
                                logger.info(f"切换活跃端点: {old_ep.name} → {ep.name}")
                        self._record_success()
                        return content, was_truncated

                    except requests.exceptions.RequestException as e:
                        last_error = e
                        logger.warning(f"LLM 请求失败 ({global_desc}): {e}")
                        if local_attempt < self.RETRIES_PER_ENDPOINT:
                            time.sleep(self.retry_delay * local_attempt)

                    except (ValueError, KeyError, json.JSONDecodeError) as e:
                        last_error = e
                        logger.warning(f"LLM 响应解析失败 ({global_desc}): {e}")
                        if local_attempt < self.RETRIES_PER_ENDPOINT:
                            time.sleep(self.retry_delay)

                # 该端点全部失败，记录降级
                logger.warning(
                    f"端点 {ep.name} 连续 {self.RETRIES_PER_ENDPOINT} 次失败，尝试下一个"
                )

            # 所有端点都跑完一轮还没成功
            logger.warning(
                f"所有 {n_endpoints} 个端点第 {round_idx + 1} 轮均失败，"
                f"等待 {self.retry_delay * 5}s 后重试"
            )
            time.sleep(self.retry_delay * 5)

        raise RuntimeError(
            f"LLM 请求在 {self.MAX_FULL_ROUNDS} 轮 × {n_endpoints} 端点 × "
            f"{self.RETRIES_PER_ENDPOINT} 次重试后仍然失败: {last_error}"
        )

    def chat_json(self, messages: list[dict], **kwargs) -> dict:
        """发送消息并期望 JSON 格式回复

        Returns:
            解析后的 dict，如果被截断会包含 _truncated=True
        """
        content, was_truncated = self.chat(messages, expect_json=True, **kwargs)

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
            result = json.loads(text)
            if was_truncated and isinstance(result, dict):
                result["_truncated"] = True
            return self._sanitize_json_result(result)
        except json.JSONDecodeError as e:
            logger.debug("JSON 直接解析失败: %s", e)

        # 尝试找到第一个 { 和最后一个 } 之间的内容
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                result = json.loads(text[start : end + 1])
                if was_truncated and isinstance(result, dict):
                    result["_truncated"] = True
                return self._sanitize_json_result(result)
            except json.JSONDecodeError as e:
                logger.debug("JSON {} 提取解析失败: %s", e)

        # 尝试找到第一个 [ 和最后一个 ] 之间的内容
        start = text.find("[")
        end = text.rfind("]")
        if start != -1 and end != -1 and end > start:
            try:
                return self._sanitize_json_result({"items": json.loads(text[start : end + 1])})
            except json.JSONDecodeError as e:
                logger.debug("JSON [] 提取解析失败: %s", e)

        # 最后尝试修复被截断的 JSON（max_tokens 截断场景）
        logger.warning("尝试修复截断的 JSON...")
        repaired = self._repair_truncated_json(text)
        # 截断点可能在数组元素中间，去掉最后一个不完整的元素
        repaired = re.sub(r',\s*\{[^}]*$', '', repaired)  # 去掉末尾不完整的 {...
        repaired = self._repair_truncated_json(repaired)   # 再次闭合括号
        try:
            result = json.loads(repaired)
            logger.info("截断 JSON 修复成功")
            if isinstance(result, dict):
                result["_truncated"] = True
            return self._sanitize_json_result(result)
        except json.JSONDecodeError as e:
            logger.debug("截断 JSON 修复后解析仍失败: %s", e)

        raise ValueError(f"无法从 LLM 回复中解析 JSON:\n{content[:500]}")

    @staticmethod
    def _sanitize_json_result(data) -> dict:
        """展平 LLM 返回 JSON 中的嵌套 list，过滤非 dict 元素。

        LLM 偶尔返回 {"issues": [[{...}, {...}]]} 而非 {"issues": [{...}, {...}]}，
        此方法在源头统一清洗，下游 Agent 无需各自防御。

        注意：纯标量列表（如 ["问题1", "问题2"]）保持原样，不做清洗。
        """
        if not isinstance(data, dict):
            return data
        for key, value in data.items():
            if not isinstance(value, list) or not value:
                continue
            # 纯标量列表（str/int/float）→ 保持原样
            has_complex = any(isinstance(x, (dict, list)) for x in value)
            if not has_complex:
                continue
            # 含 dict 或嵌套 list → 展平并过滤
            flat: list[dict] = []
            for item in value:
                if isinstance(item, dict):
                    flat.append(item)
                elif isinstance(item, list):
                    flat.extend(x for x in item if isinstance(x, dict))
            if len(flat) != len(value):
                logger.warning(
                    f"LLM 返回字段 '{key}' 含畸形数据，已清洗: {len(value)} → {len(flat)}"
                )
            data[key] = flat
        return data

    @staticmethod
    def _repair_truncated_json(text: str) -> str:
        """尝试修复被截断的 JSON（关闭未闭合的括号）"""
        # 统计未闭合的括号
        stack = []
        in_string = False
        escape_next = False

        for ch in text:
            if escape_next:
                escape_next = False
                continue
            if ch == '\\':
                escape_next = True
                continue
            if ch == '"' and not escape_next:
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch in ('{', '['):
                stack.append(ch)
            elif (ch == '}' and stack and stack[-1] == '{') or (ch == ']' and stack and stack[-1] == '['):
                stack.pop()

        # 如果在字符串中被截断，先关闭字符串
        repair = text.rstrip()
        if in_string:
            repair += '"'

        # 关闭所有未闭合的括号
        while stack:
            bracket = stack.pop()
            if bracket == '{':
                repair += '}'
            elif bracket == '[':
                repair += ']'

        return repair
