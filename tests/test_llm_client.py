"""llm_client.LLMClient 单元测试

覆盖端点解析、无限重试、成功恢复等核心逻辑。
"""

from unittest.mock import MagicMock, patch

import pytest

from llm_client import LLMClient, _Endpoint


# ============================================================
# Fixtures
# ============================================================

def _make_config(endpoints=None):
    """构造最小 LLM 配置"""
    if endpoints is None:
        endpoints = [{"name": "ep1", "api_url": "http://fake/v1/chat/completions",
                       "api_key": "k1", "model": "m1"}]
    return {"llm": {"endpoints": endpoints}}


# ============================================================
# _parse_endpoints
# ============================================================

class TestParseEndpoints:
    """端点解析"""

    def test_new_format(self):
        cfg = _make_config([
            {"name": "a", "api_url": "http://a", "api_key": "k", "model": "m"},
            {"name": "b", "api_url": "http://b", "api_key": "k", "model": "m"},
        ])
        eps = LLMClient._parse_endpoints(cfg["llm"])
        assert len(eps) == 2
        assert eps[0].name == "a"

    def test_old_format(self):
        cfg = {"llm": {"api_url": "http://old", "api_key": "k", "model": "m"}}
        eps = LLMClient._parse_endpoints(cfg["llm"])
        assert len(eps) == 1
        assert eps[0].name == "primary"

    def test_empty_url_filtered(self):
        cfg = _make_config([{"name": "x", "api_url": "", "api_key": "", "model": ""}])
        eps = LLMClient._parse_endpoints(cfg["llm"])
        assert len(eps) == 0


# ============================================================
# chat — 无限重试
# ============================================================

class TestChatRetry:
    """chat() 无限重试直到成功"""

    def test_success_on_first_try(self):
        """第一次就成功"""
        client = LLMClient(_make_config())
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
            "usage": {},
        }
        mock_resp.raise_for_status = MagicMock()

        with patch("llm_client.requests.post", return_value=mock_resp):
            content, truncated = client.chat([{"role": "user", "content": "hi"}])
        assert content == "hello"
        assert not truncated

    def test_retry_then_success(self):
        """前两次失败，第三次成功"""
        client = LLMClient(_make_config())
        client.retry_delay = 0  # 加速测试

        import requests as req

        mock_fail = MagicMock()
        mock_fail.raise_for_status.side_effect = req.exceptions.HTTPError("429")

        mock_ok = MagicMock()
        mock_ok.json.return_value = {
            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {},
        }
        mock_ok.raise_for_status = MagicMock()

        with patch("llm_client.requests.post", side_effect=[mock_fail, mock_fail, mock_ok]):
            content, _ = client.chat([{"role": "user", "content": "hi"}])
        assert content == "ok"

    def test_no_max_full_rounds_attr(self):
        """确认 MAX_FULL_ROUNDS 已移除"""
        assert not hasattr(LLMClient, "MAX_FULL_ROUNDS")
